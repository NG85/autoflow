import copy
import logging
import re
from collections import defaultdict
from typing import List, Dict, Any, Callable, Iterable, Optional, Tuple

import requests

from uuid import UUID

from app.utils.redis_client import redis_client

from sqlmodel import Session
from app.models.user_oauth_account import (
    oauth_push_receive_id,
    select_latest_oauth_account,
)
from app.repositories.user_profile import user_profile_repo
from app.repositories.department_mirror import department_mirror_repo
from app.platforms.constants import (
    PLATFORM_DINGTALK,
    PLATFORM_FEISHU,
    PLATFORM_LARK,
    PLATFORM_WECOM,
)
from app.site_settings import SiteSetting
from app.platforms.feishu.client import feishu_client
from app.platforms.lark.client import lark_client
from app.platforms.dingtalk.client import dingtalk_client
from app.platforms.wecom.push_client import wecom_push_client
from app.core.config import settings
from app.core.db import savepoint
from app.services.oauth_service import oauth_client
from app.services.visit_record_push_recipients import (
    filter_recipient_list_by_active_open_ids,
    log_skip_inactive_visit_recipient,
)
from app.services.notification_group_bindings import entry_usable_by_current_app
from app.services.notification_deliveries import (
    ENTITY_VISIT,
    STATUS_FAILED,
    STATUS_SENT,
    STATUS_SKIPPED,
    SUPPRESSED_BY_DUPLICATE,
    SUPPRESSED_BY_REVIEW_GROUP,
    DeliveryBatch,
    visit_trigger_key,
)
from app.services.notification_recipient_identity import collapse_to_latest_platform
from app.services.visit_record_cc_resolver import resolve_visit_record_cc_recipients
from app.services.visit_record_card_push_status import (
    resolve_card_push_status_after_retry,
    resolve_card_push_status_from_notification_result,
)
from app.services.visit_record_push_errors import split_failed_recipients_by_retryable
from app.services.notification_policy_store import (
    CUTOVER_LEGACY,
    CUTOVER_PIPELINE,
    CUTOVER_SHADOW,
    get_cutover_mode,
)
from app.services.visit_record_push_policy import (
    CARD_LEGACY,
    CARD_RECAP_LITE,
    DEFAULT_VISIT_RECORD_PUSH_POLICY,
    RECIPIENT_TYPES,
    VALID_CARDS,
    VisitRecordPushPolicy,
    filter_recipients_by_policy,
    load_visit_record_push_policy,
    parse_visit_record_push_policy,
)
from app.services.visit_record_recap_card import (
    RecapLiteCard,
    build_recap_lite_card,
    build_visit_basic_wecom_template_card,
    performance_summary_text,
)
from app.services.visit_record_extract_reader import load_visit_record_extract_response
from app.services.visit_record_insight_reader import (
    PERFORMANCE_VIEW_LEADER,
    PERFORMANCE_VIEW_SALES,
    RECAP_VIEW_LEADER,
    RECAP_VIEW_SALES,
    has_visit_recap_insight,
    load_visit_record_insights_by_view,
    recap_view_for_role,
)
from app.platforms.notification_types import (
    PERM_DAILY_REPORT_COMPANY_RECEIVE,
    PERM_DAILY_REPORT_PERSONAL_RECEIVE,
    PERM_DAILY_REPORT_TEAM_RECEIVE,
    PERM_WEEKLY_REPORT_COMPANY_RECEIVE,
    PERM_WEEKLY_REPORT_TEAM_RECEIVE,
)
from app.utils.im_applink import rewrite_im_content_urls

logger = logging.getLogger(__name__)


def _report_groups(
    on_result: Optional[Callable[[Dict[str, Any], Optional[str]], None]],
    groups: Iterable[Dict[str, Any]],
    error: Optional[str],
) -> None:
    if on_result is None:
        return
    for group in groups:
        if group.get("chat_id"):
            on_result(group, error)


def _record_failed_recipient(
    deliveries: Optional[DeliveryBatch],
    recipient: Dict[str, Any],
    platform: str,
    failed_record: Dict[str, Any],
) -> None:
    if deliveries is None:
        return
    deliveries.add_user(
        recipient,
        status=STATUS_FAILED,
        platform=platform,
        error=failed_record.get("error"),
        retryable=bool(failed_record.get("retryable", True)),
    )


_FULL_LINE_MD_LINK = re.compile(r"^\[([^\]]*)\]\((https?://[^)\s]+)\)$")
_COMMENT_QUOTE_PREFIXES = ("评论：", "回复：")

_INVALID_TENANT_TOKEN_API_CODES = frozenset({99991663})
_INVALID_TENANT_TOKEN_MARKERS = (
    "invalid access token",
    "access token is invalid",
    "tenant_access_token is invalid",
)


def _is_invalid_tenant_token_error(exc: Exception) -> bool:
    """判断平台 API 错误是否由 tenant_access_token 失效引起。"""
    response = getattr(exc, "response", None)
    if response is None:
        return False
    try:
        body = response.text or ""
    except Exception:
        body = ""
    lower_body = body.lower()
    if any(marker in lower_body for marker in _INVALID_TENANT_TOKEN_MARKERS):
        return True
    try:
        data = response.json()
    except Exception:
        return False
    code = data.get("code")
    if code in _INVALID_TENANT_TOKEN_API_CODES:
        return True
    err = data.get("error") or {}
    msg = str(data.get("msg") or err.get("message") or "").lower()
    return any(marker in msg for marker in _INVALID_TENANT_TOKEN_MARKERS)


# department_group_chats.notification_type：部门 review 群按推送内容细分
_DEPARTMENT_REVIEW_VISIT_TYPES = frozenset(
    {"department_review", "department_review_visits", "all"}
)
_DEPARTMENT_REVIEW_REPORT_TYPES = frozenset(
    {"department_review", "department_review_reports", "all"}
)


def _department_group_entry_matches_notification_type(
    entry: Dict[str, Any],
    notification_type: str,
    review_scope: Optional[str] = None,
) -> bool:
    """
    判断群配置是否匹配请求的 notification_type。
    review_scope 仅在请求 department_review 时使用：
      visit — 收拜访上级卡片（含 department_review_visits，不含 department_review_reports）
      report — 收部门日/周报（含 department_review_reports，不含 department_review_visits）
    """
    entry_type = (entry.get("notification_type") or "all").strip().lower()
    requested = notification_type.strip().lower()
    if review_scope == "report" and requested == "department_review":
        return entry_type in _DEPARTMENT_REVIEW_REPORT_TYPES
    if review_scope == "visit" and requested == "department_review":
        return entry_type in _DEPARTMENT_REVIEW_VISIT_TYPES
    return entry_type == "all" or entry_type == requested


def _parse_cc_provider(provider_raw: Optional[str]) -> tuple[Optional[str], str]:
    """
    将 CC provider 配置解析为平台常量。
    返回 (platform, state)，state 为 disabled | ok | invalid。
    """
    provider = (provider_raw or "").strip().lower()
    if provider in ("", "off", "none", "disabled", "false"):
        return None, "disabled"
    if provider in ("feishu", PLATFORM_FEISHU):
        return PLATFORM_FEISHU, "ok"
    if provider in ("dingtalk", PLATFORM_DINGTALK):
        return PLATFORM_DINGTALK, "ok"
    if provider in ("wecom", "wechat", "weixin", PLATFORM_WECOM):
        return PLATFORM_WECOM, "ok"
    return None, "invalid"


# OPS_CC_SCENES 未配置时的默认白名单（与历史硬编码行为一致）
OPS_CC_DEFAULT_SCENES: tuple[str, ...] = (
    "company_daily",
    "company_weekly",
    "company_highlights.today_highlights",
)


def _parse_ops_cc_provider() -> tuple[Optional[str], str]:
    """将 OPS_CC_PROVIDER 解析为用于 Ops 抄送的平台常量。"""
    return _parse_cc_provider(getattr(settings, "OPS_CC_PROVIDER", None))


def _parse_demo_cc_provider() -> tuple[Optional[str], str]:
    """将 DEMO_CC_PROVIDER 解析为用于演示抄送的平台常量。"""
    return _parse_cc_provider(getattr(settings, "DEMO_CC_PROVIDER", None))


def _parse_ops_cc_scene_entry(raw: str) -> tuple[Optional[str], Optional[str]]:
    """解析 `scene` 或 `scene.variant`；非法则 (None, None)。"""
    from app.services.notification_scene_catalog import normalize_scene

    text = (raw or "").strip().lower()
    if not text:
        return None, None
    if "." in text:
        scene_raw, variant_raw = text.split(".", 1)
        scene = normalize_scene(scene_raw.strip())
        variant = variant_raw.strip()
        if not scene or not variant:
            return None, None
        return scene, variant
    scene = normalize_scene(text)
    return (scene, None) if scene else (None, None)


def _configured_ops_cc_scenes() -> list[tuple[str, Optional[str]]]:
    raw_items = getattr(settings, "OPS_CC_SCENES", None)
    if not raw_items:
        raw_items = list(OPS_CC_DEFAULT_SCENES)
    out: list[tuple[str, Optional[str]]] = []
    for item in raw_items:
        scene, variant = _parse_ops_cc_scene_entry(str(item))
        if scene:
            out.append((scene, variant))
    return out


def ops_cc_scene_allowed(scene: Optional[str], variant: Optional[str] = None) -> bool:
    """OPS_CC_SCENES：配 scene 则该 scene 下所有 variant 放行；配 scene.variant 则精确匹配。"""
    from app.services.notification_scene_catalog import normalize_scene

    scene_key = normalize_scene(scene)
    if not scene_key:
        return False
    variant_key = (variant or "").strip().lower() or None
    for cfg_scene, cfg_variant in _configured_ops_cc_scenes():
        if cfg_scene != scene_key:
            continue
        if cfg_variant is None:
            return True
        if variant_key and cfg_variant == variant_key:
            return True
    return False


def _ops_cc_log_source(scene: str, variant: Optional[str] = None) -> str:
    variant_key = (variant or "").strip()
    return f"{scene}.{variant_key}" if variant_key else scene


def _demo_cc_event_allowed(source: str) -> bool:
    """DEMO_CC_EVENTS 为空或含 all 时放行；否则按 source 精确匹配（大小写不敏感）。"""
    events = getattr(settings, "DEMO_CC_EVENTS", None) or []
    normalized = {
        str(item).strip().lower()
        for item in events
        if item is not None and str(item).strip()
    }
    if not normalized or "all" in normalized:
        return True
    return (source or "").strip().lower() in normalized


# 站点未配置或缺失键时的默认卡片模板 ID（与 default_settings.yml 中 notification.card_templates 一致）
_DEFAULT_CARD_TEMPLATES: Dict[str, Dict[str, str]] = {
    "sales_daily_report": {
        PLATFORM_FEISHU: "AAqtGR7vr9ezt",
        PLATFORM_LARK: "AAqtGR7vr9ezt",
        PLATFORM_DINGTALK: "e94991d3-1d40-4c9e-aec6-b748f6b787dd.schema",
    },
    "department_daily_report": {
        PLATFORM_FEISHU: "AAqWNdowg4GU3",
        PLATFORM_LARK: "AAqWNdowg4GU3",
        PLATFORM_DINGTALK: "0d852b70-8c61-481c-884a-c2c03b6bb633.schema",
    },
    "company_daily_report": {
        PLATFORM_FEISHU: "AAqWNIpUKn2Yk",
        PLATFORM_LARK: "AAqWNIpUKn2Yk",
        PLATFORM_DINGTALK: "a6bd2900-fd9b-48ba-9d94-808440565f02.schema",
    },
    "department_weekly_report": {
        PLATFORM_FEISHU: "AAqX5j2jPq2Cn",
        PLATFORM_LARK: "AAqX5j2jPq2Cn",
        PLATFORM_DINGTALK: "349394d8-33ad-4be5-9f7e-bac33494ee42.schema",
    },
    "company_weekly_report": {
        PLATFORM_FEISHU: "AAqvMFGD8n8bZ",
        PLATFORM_LARK: "AAqvMFGD8n8bZ",
        PLATFORM_DINGTALK: "daa13a1a-f064-4512-968c-0a1f101d3222.schema",
    },
    "sales_task": {
        PLATFORM_FEISHU: "AAqXTV4URg1ib",
        PLATFORM_LARK: "AAqXTV4URg1ib",
        PLATFORM_DINGTALK: "6e587206-a1fb-418f-9980-b67cd94d2e31.schema",
    },
}

# 拜访记录卡片默认模板（与 default_settings.yml 中 notification.visit_record_templates 一致）
_DEFAULT_VISIT_RECORD_TEMPLATES: Dict[str, Dict[str, str]] = {
    PLATFORM_DINGTALK: {
        "form_recorder": "2d99d72b-b851-45a8-a018-1d5e263fc71d.schema",
        "form_leader": "9b90a9d3-5cfe-42e4-ad57-05d73a9c9a0b.schema",
        "link": "13cff095-f623-4c91-963b-65da703adaa9.schema",
    },
    PLATFORM_FEISHU: {
        "form_simple_recorder": "AAqzQK6iUiK2k",
        "form_simple_leader": "AAqzQKvKzOW1z",
        "form_complete_recorder": "AAqp5E4ketCfS",
        "form_complete_leader": "AAqp5Ej54nXHy",
        "link": "AAqp5EHXFduey",
    },
    PLATFORM_LARK: {
        "form_simple_recorder": "AAqzQK6iUiK2k",
        "form_simple_leader": "AAqzQKvKzOW1z",
        "form_complete_recorder": "AAqp5E4ketCfS",
        "form_complete_leader": "AAqp5Ej54nXHy",
        "link": "AAqp5EHXFduey",
    },
}


def _legacy_visit_presentation(policy: VisitRecordPushPolicy, role: Any) -> str:
    """现行拜访卡片路径对某个身份或群实际用的呈现，与 compile_legacy_policy 的写法一致。"""
    if role == "review_group":
        return policy.group_card("review")
    if role == "brief_group":
        card = policy.group_card("brief")
        return "text" if card == CARD_LEGACY else card
    return policy.recipient_card(role)


def _push_policy_from_presentation(active: Any) -> VisitRecordPushPolicy:
    """流水线已经定好了发给谁，这里只把各目的地的呈现换回发送函数用的卡片配置。"""
    from app.services.notification_pipeline import GROUP_ROLES

    def card(dest: str) -> str:
        value = active.presentation(dest)
        return value if value in VALID_CARDS else CARD_LEGACY

    return parse_visit_record_push_policy(
        {
            "recipients": {role: {"enabled": True, "card": card(role)} for role in RECIPIENT_TYPES},
            "groups": {
                group_type: {"enabled": True, "card": card(role)} for group_type, role in GROUP_ROLES.items()
            },
        }
    )


def _iso_text(value: Any) -> str:
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value or "").strip()


def _card_bypass_kwargs(scene: str, variant: str, path: str) -> Dict[str, Any]:
    """_send_notifications_by_platform 的旁路参数，取自场景登记册。"""
    from app.services.notification_stages import bypass_params

    params = bypass_params(scene, variant, path)
    return {
        "ops_cc_scene": params["ops_cc_scene"],
        "ops_cc_variant": params["ops_cc_variant"],
        "demo_cc_source": params["demo_cc_source"],
        "mirror_demo": bool(params["demo_cc_source"]),
    }


def _text_bypass_kwargs(scene: str, variant: str, path: str) -> Dict[str, Any]:
    """send_text_notification_to_recipients 的旁路参数：文本只做演示抄送。"""
    from app.services.notification_stages import bypass_params

    source = bypass_params(scene, variant, path)["demo_cc_source"]
    return {"demo_cc_source": source, "mirror_demo": bool(source)}


# 公司级接收权限 → (接收人 type, department)
_COMPANY_PERMISSION_RECIPIENT: Dict[str, tuple] = {
    PERM_DAILY_REPORT_COMPANY_RECEIVE: ("company_executive", None),
    PERM_WEEKLY_REPORT_COMPANY_RECEIVE: ("weekly_report_recipient", "管理团队"),
}


class PlatformNotificationService:
    """多平台推送服务 - 基于用户档案进行消息推送，支持飞书和Lark"""

    # tenant_access_token 有效期约 2 小时（飞书/钉钉文档），Redis 缓存 110 分钟，多进程/多实例共享
    _TOKEN_CACHE_TTL_SECONDS = 110 * 60

    def _cc_platform_card(
        self,
        card_content: Dict[str, Any],
        *,
        source: str,
        label: str,
        target_platform: str,
        feishu_app_id: Optional[str],
        feishu_app_secret: Optional[str],
        feishu_open_ids: Optional[List[str]],
        feishu_chat_ids: Optional[List[str]],
        dingtalk_app_id: Optional[str],
        dingtalk_app_secret: Optional[str],
        dingtalk_user_ids: Optional[List[str]],
        dingtalk_chat_ids: Optional[List[str]],
        dingtalk_text: Optional[str] = None,
        wecom_user_ids: Optional[List[str]] = None,
        wecom_chat_ids: Optional[List[str]] = None,
        wecom_base_url: Optional[str] = None,
        wecom_token: Optional[str] = None,
    ) -> None:
        """
        共享旁路发送：把同一张卡/文案再发到配置的人或群。
        失败不影响主流程（仅记录日志）。
        dingtalk_text 非空时，钉钉改发 Markdown 文本；飞书仍发 card_content。
        企微：必须显式传 wecom_base_url（固定 Sia，不回落当前环境 WECOM_PUSH_*）；
        card_content 带 card_type 时发 template_card，否则 dingtalk_text 作 markdown。
        """
        success = 0
        total = 0
        if target_platform == PLATFORM_FEISHU:
            open_ids = feishu_open_ids or []
            chat_ids = feishu_chat_ids or []
            total = len(open_ids) + len(chat_ids)
            if total <= 0:
                return

            if not feishu_app_id or not feishu_app_secret:
                logger.warning(
                    "%s enabled but missing Feishu app credentials, skip. source=%s",
                    label,
                    source,
                )
                return
            token = feishu_client.get_tenant_access_token(
                app_id=feishu_app_id, app_secret=feishu_app_secret
            )
            adapted = rewrite_im_content_urls(card_content, target_platform)

            for oid in open_ids:
                try:
                    feishu_client.send_message(
                        oid,
                        token,
                        adapted,
                        receive_id_type="open_id",
                        msg_type="interactive",
                    )
                    success += 1
                except Exception as e:
                    logger.error(
                        "%s Feishu send failed. source=%s, open_id=%s, error=%s",
                        label,
                        source,
                        oid,
                        e,
                    )

            for cid in chat_ids:
                try:
                    feishu_client.send_message(
                        cid,
                        token,
                        adapted,
                        receive_id_type="chat_id",
                        msg_type="interactive",
                    )
                    success += 1
                except Exception as e:
                    logger.error(
                        "%s Feishu send failed. source=%s, chat_id=%s, error=%s",
                        label,
                        source,
                        cid,
                        e,
                    )
        elif target_platform == PLATFORM_DINGTALK:
            user_ids = dingtalk_user_ids or []
            chat_ids = dingtalk_chat_ids or []
            total = len(user_ids) + len(chat_ids)
            if total <= 0:
                return

            if not dingtalk_app_id or not dingtalk_app_secret:
                logger.warning(
                    "%s enabled but missing DingTalk app credentials, skip. source=%s",
                    label,
                    source,
                )
                return
            token = dingtalk_client.get_tenant_access_token(
                app_id=dingtalk_app_id, app_secret=dingtalk_app_secret
            )
            if dingtalk_text is not None:
                adapted = rewrite_im_content_urls(dingtalk_text, target_platform)
                cc_msg_type = "text"
            else:
                adapted = rewrite_im_content_urls(card_content, target_platform)
                cc_msg_type = "interactive"
            for uid in user_ids:
                try:
                    dingtalk_client.send_message(
                        uid,
                        token,
                        adapted,
                        receive_id_type="user_id",
                        msg_type=cc_msg_type,
                        robot_code=dingtalk_app_id,
                    )
                    success += 1
                except Exception as e:
                    logger.error(
                        "%s DingTalk send failed. source=%s, user_id=%s, error=%s",
                        label,
                        source,
                        uid,
                        e,
                    )

            for cid in chat_ids:
                try:
                    dingtalk_client.send_message(
                        cid,
                        token,
                        adapted,
                        receive_id_type="chat_id",
                        msg_type=cc_msg_type,
                        robot_code=dingtalk_app_id,
                    )
                    success += 1
                except Exception as e:
                    logger.error(
                        "%s DingTalk send failed. source=%s, chat_id=%s, error=%s",
                        label,
                        source,
                        cid,
                        e,
                    )
        elif target_platform == PLATFORM_WECOM:
            targets = list(wecom_user_ids or []) + list(wecom_chat_ids or [])
            total = len(targets)
            if total <= 0:
                return
            sia_base = (wecom_base_url or "").strip()
            if not wecom_push_client.is_configured(base_url=sia_base):
                logger.warning(
                    "%s enabled but WeCom Sia BASE_URL missing, skip. source=%s",
                    label,
                    source,
                )
                return
            token = (wecom_token or "").strip()
            use_template_card = isinstance(card_content, dict) and bool(
                card_content.get("card_type")
            )
            if use_template_card:
                adapted = rewrite_im_content_urls(card_content, target_platform)
                cc_msg_type = "template_card"
            elif dingtalk_text is not None:
                adapted = rewrite_im_content_urls(dingtalk_text, target_platform)
                cc_msg_type = "markdown"
            else:
                logger.warning(
                    "%s WeCom needs template_card or markdown text, skip. source=%s",
                    label,
                    source,
                )
                return
            for chatid in targets:
                try:
                    wecom_push_client.send_message(
                        chatid,
                        token,
                        adapted,
                        receive_id_type="open_id",
                        msg_type=cc_msg_type,
                        base_url=sia_base,
                    )
                    success += 1
                except Exception as e:
                    logger.error(
                        "%s WeCom send failed. source=%s, chatid=%s, error=%s",
                        label,
                        source,
                        chatid,
                        e,
                    )
        else:
            logger.warning(
                "%s unsupported platform=%s, skip. source=%s",
                label,
                target_platform,
                source,
            )
            return

        logger.info(
            "%s done. source=%s, platform=%s, success=%s/%s",
            label,
            source,
            target_platform,
            success,
            total,
        )

    def _ops_cc_platform_card(
        self,
        card_content: Dict[str, Any],
        *,
        scene: str,
        variant: Optional[str] = None,
        dingtalk_text: Optional[str] = None,
        source: Optional[str] = None,
    ) -> None:
        """
        运维抄送：按 OPS_CC_PROVIDER 选择飞书/钉钉/企微形态，抄送到指定接收者。
        - 白名单由 OPS_CC_SCENES（scene / scene.variant）配置，默认见 OPS_CC_DEFAULT_SCENES
        - 每次事件抄送一次（调用方控制）
        - 失败不影响主流程（仅记录日志）
        - dingtalk_text 非空时，钉钉/企微可发 Markdown；飞书仍发 card_content
        """
        log_source = source or _ops_cc_log_source(scene, variant)
        try:
            if not ops_cc_scene_allowed(scene, variant):
                return

            target_platform, cc_state = _parse_ops_cc_provider()
            if cc_state == "disabled":
                return
            if cc_state == "invalid":
                raw = (getattr(settings, "OPS_CC_PROVIDER", "") or "").strip()
                logger.warning(
                    "Invalid OPS_CC_PROVIDER=%s, skip. scene=%s variant=%s",
                    raw,
                    scene,
                    variant,
                )
                return

            self._cc_platform_card(
                card_content,
                source=log_source,
                label="Ops CC",
                target_platform=target_platform,
                feishu_app_id=settings.OPS_CC_APP_ID,
                feishu_app_secret=settings.OPS_CC_APP_SECRET,
                feishu_open_ids=settings.OPS_CC_USER_IDS,
                feishu_chat_ids=settings.OPS_CC_CHAT_IDS,
                dingtalk_app_id=settings.OPS_CC_APP_ID,
                dingtalk_app_secret=settings.OPS_CC_APP_SECRET,
                dingtalk_user_ids=settings.OPS_CC_USER_IDS,
                dingtalk_chat_ids=settings.OPS_CC_CHAT_IDS,
                dingtalk_text=dingtalk_text,
                wecom_user_ids=settings.OPS_CC_USER_IDS,
                wecom_chat_ids=settings.OPS_CC_CHAT_IDS,
                wecom_base_url=settings.OPS_CC_BASE_URL,
                wecom_token=settings.OPS_CC_TOKEN,
            )
        except Exception as e:
            logger.error(
                "Ops CC unexpected error. scene=%s variant=%s error=%s",
                scene,
                variant,
                e,
            )

    def _demo_cc_platform_card(
        self,
        card_content: Dict[str, Any],
        *,
        source: str,
        dingtalk_text: Optional[str] = None,
    ) -> None:
        """
        演示抄送：按 DEMO_CC_* 把推送镜像到指定群/人。
        - 与 OPS_CC_* 配置、白名单完全独立
        - 不覆盖拜访卡（拜访演示走 department_group_chats）
        - 失败不影响主流程、不计费
        """
        try:
            if not _demo_cc_event_allowed(source):
                return

            target_platform, cc_state = _parse_demo_cc_provider()
            if cc_state == "disabled":
                return
            if cc_state == "invalid":
                raw = (getattr(settings, "DEMO_CC_PROVIDER", "") or "").strip()
                logger.warning("Invalid DEMO_CC_PROVIDER=%s, skip. source=%s", raw, source)
                return

            self._cc_platform_card(
                card_content,
                source=source,
                label="Demo CC",
                target_platform=target_platform,
                feishu_app_id=settings.DEMO_CC_APP_ID,
                feishu_app_secret=settings.DEMO_CC_APP_SECRET,
                feishu_open_ids=settings.DEMO_CC_USER_IDS,
                feishu_chat_ids=settings.DEMO_CC_CHAT_IDS,
                dingtalk_app_id=settings.DEMO_CC_APP_ID,
                dingtalk_app_secret=settings.DEMO_CC_APP_SECRET,
                dingtalk_user_ids=settings.DEMO_CC_USER_IDS,
                dingtalk_chat_ids=settings.DEMO_CC_CHAT_IDS,
                dingtalk_text=dingtalk_text,
                wecom_user_ids=settings.DEMO_CC_USER_IDS,
                wecom_chat_ids=settings.DEMO_CC_CHAT_IDS,
                wecom_base_url=settings.DEMO_CC_BASE_URL,
                wecom_token=settings.DEMO_CC_TOKEN,
            )
        except Exception as e:
            logger.error("Demo CC unexpected error. source=%s, error=%s", source, e)

    def mirror_demo_cc(
        self,
        *,
        source: str,
        feishu_card: Optional[Dict[str, Any]] = None,
        wecom_card: Optional[Dict[str, Any]] = None,
        markdown_text: Optional[str] = None,
        title: Optional[str] = None,
    ) -> None:
        """
        演示旁路统一入口：按 DEMO_CC_PROVIDER 选飞书卡 / 企微卡 / Markdown。
        DEMO_CC_PROVIDER=off 时立即返回。拜访卡请勿调用（走 department_group_chats）。
        """
        target_platform, cc_state = _parse_demo_cc_provider()
        if cc_state != "ok" or not target_platform:
            return
        if not _demo_cc_event_allowed(source):
            return
        try:
            text = markdown_text
            if target_platform == PLATFORM_FEISHU:
                card = feishu_card
                if card is None and text is not None:
                    card = self.build_feishu_markdown_card(text, title=title)
                if not card:
                    logger.debug("Demo CC skip empty feishu payload source=%s", source)
                    return
                self._demo_cc_platform_card(card, source=source)
                return
            if target_platform == PLATFORM_DINGTALK:
                if text is None and isinstance(feishu_card, dict):
                    # 无 markdown 时仍尝试发飞书形态内容（钉钉 interactive 适配）
                    self._demo_cc_platform_card(feishu_card, source=source)
                    return
                if text is None:
                    logger.debug("Demo CC skip empty dingtalk payload source=%s", source)
                    return
                card = feishu_card or self.build_feishu_markdown_card(text, title=title)
                self._demo_cc_platform_card(card, source=source, dingtalk_text=text)
                return
            if target_platform == PLATFORM_WECOM:
                if wecom_card:
                    self._demo_cc_platform_card(wecom_card, source=source)
                    return
                if text is not None:
                    card = feishu_card or self.build_feishu_markdown_card(text, title=title)
                    self._demo_cc_platform_card(
                        card or {"type": "template"},
                        source=source,
                        dingtalk_text=text,
                    )
                    return
                logger.debug("Demo CC skip empty wecom payload source=%s", source)
                return
            logger.warning("Demo CC unsupported platform=%s source=%s", target_platform, source)
        except Exception as exc:
            logger.error("Demo CC mirror failed source=%s error=%s", source, exc)

    def _build_cc_card_content_for_platform(
        self,
        *,
        target_platform: Optional[str],
        card_content: Optional[Dict[str, Any]] = None,
        card_content_by_platform: Optional[Dict[str, Dict[str, Any]]] = None,
        template_id: Optional[str] = None,
        template_id_by_platform: Optional[Dict[str, str]] = None,
        template_vars: Optional[Dict[str, Any]] = None,
        notification_type: str = "",
    ) -> Optional[Dict[str, Any]]:
        """按目标平台挑选旁路要用的卡片内容（Ops / Demo 共用）。"""
        if not target_platform:
            return None
        if card_content_by_platform:
            selected = card_content_by_platform.get(target_platform)
            if selected:
                return selected
        if target_platform == PLATFORM_WECOM:
            if isinstance(card_content, dict) and card_content.get("card_type"):
                return card_content
            from app.platforms.wecom.kpi_notice import build_kpi_report_wecom_basic_card

            kpi = build_kpi_report_wecom_basic_card(notification_type, template_vars)
            if kpi:
                return kpi
            return None
        if card_content:
            return card_content
        if not template_vars:
            return None
        selected_template_id = None
        if template_id_by_platform:
            selected_template_id = template_id_by_platform.get(target_platform)
        if not selected_template_id:
            selected_template_id = template_id
        if not selected_template_id:
            return None
        return {
            "type": "template",
            "data": {
                "template_id": selected_template_id,
                "template_variable": template_vars,
            },
        }

    def _get_current_app_id(self, platform: Optional[str]) -> Optional[str]:
        """按平台返回当前应用使用的 client_id（用于部门群配置 client_id 过滤）。"""
        if not platform:
            return None
        p = (platform or "").strip().lower()
        if p == PLATFORM_FEISHU:
            return getattr(settings, "FEISHU_APP_ID", None) or None
        if p == PLATFORM_LARK:
            return getattr(settings, "LARK_APP_ID", None) or None
        if p == PLATFORM_DINGTALK:
            return getattr(settings, "DINGTALK_APP_ID", None) or None
        return None

    def _get_department_group_chats_config(
        self, db_session: Optional[Session] = None
    ) -> List[Dict[str, Any]]:
        """部门群绑定（notification_group_bindings），按旧配置格式返回。

        传入的会话不是真实数据库会话（单测替身），或绑定表读不到（迁移未执行）时，
        回退为站点配置 department_group_chats。
        """
        from app.services.notification_group_bindings import load_group_entries

        if db_session is None or isinstance(db_session, Session):
            try:
                return load_group_entries(db_session)
            except Exception as exc:
                logger.warning(
                    "notification_group_bindings not readable, fall back to department_group_chats: %s",
                    exc,
                )
        return self._get_legacy_department_group_chats()

    def _get_legacy_department_group_chats(self) -> List[Dict[str, Any]]:
        try:
            val = SiteSetting.get_setting("department_group_chats")
            if isinstance(val, list):
                return val
        except Exception as e:
            logger.debug("department_group_chats not from site settings: %s", e)
        return []

    def get_department_names_with_review_group(
        self, db_session: Optional[Session] = None
    ) -> List[str]:
        """
        返回配置了 department_review、department_review_reports（或 all）群的部门名称列表，用于部门日报/周报：有群则无论是否有负责人都要推送。
        配置中仅有 department_id 时通过 department_mirror 解析为名称。
        """
        department_group_chats = self._get_department_group_chats_config(db_session)
        if not department_group_chats:
            return []
        names: List[str] = []
        for entry in department_group_chats:
            if not entry_usable_by_current_app(entry):
                continue
            entry_type = (entry.get("notification_type") or "all").strip().lower()
            if entry_type not in _DEPARTMENT_REVIEW_REPORT_TYPES:
                continue
            entry_dept_name = (entry.get("department_name") or "").strip()
            if entry_dept_name:
                names.append(entry_dept_name)
                continue
            entry_dept_id = (entry.get("department_id") or "").strip()
            if entry_dept_id and db_session:
                resolved = department_mirror_repo.get_department_name_by_id(
                    db_session, entry_dept_id
                )
                if resolved:
                    names.append(resolved)
        return list(dict.fromkeys(names))

    def _get_template_id_by_platform(self, report_type: str) -> Dict[str, str]:
        """
        从站点配置 notification.card_templates 读取指定报告类型的各平台模板 ID。
        优先级：站点配置 > 代码默认值。
        """
        try:
            ct = SiteSetting.get_setting("card_templates")
            if not isinstance(ct, dict):
                ct = {}
        except Exception:
            ct = {}
        by_type = ct.get(report_type) or {}
        defaults = _DEFAULT_CARD_TEMPLATES.get(report_type) or {}

        def _get(platform: str) -> str:
            key = "feishu" if platform == PLATFORM_FEISHU else "lark" if platform == PLATFORM_LARK else "dingtalk" if platform == PLATFORM_DINGTALK else None
            val = by_type.get(key) if key else None
            if val:
                return val
            return defaults.get(platform) or ""

        return {
            PLATFORM_FEISHU: _get(PLATFORM_FEISHU),
            PLATFORM_LARK: _get(PLATFORM_LARK),
            PLATFORM_DINGTALK: _get(PLATFORM_DINGTALK),
        }

    def _get_visit_record_templates_config(self) -> Dict[str, Dict[str, str]]:
        """从站点配置 notification.visit_record_templates 读取拜访记录模板，缺失键用代码默认值。"""
        try:
            vrt = SiteSetting.get_setting("visit_record_templates")
            if not isinstance(vrt, dict):
                vrt = {}
        except Exception:
            vrt = {}
        result: Dict[str, Dict[str, str]] = {}
        for platform in (PLATFORM_DINGTALK, PLATFORM_FEISHU, PLATFORM_LARK):
            result[platform] = dict(_DEFAULT_VISIT_RECORD_TEMPLATES.get(platform, {}))
            if isinstance(vrt.get(platform), dict):
                result[platform].update(vrt[platform])
        return result

    def _get_group_chats_by_department(
        self,
        department_id: Optional[str] = None,
        department_name: Optional[str] = None,
        notification_type: Optional[str] = None,
        db_session: Optional[Session] = None,
        review_scope: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        按部门解析要推送的群列表。优先用 department_id 匹配，否则用 department_name。
        只返回当前应用（client_id）可用的群。
        notification_type 用于区分消息类型，仅返回配置了该类型或 "all" 的群：
          "visit_record" - 部门简报群（收文本，部门leader+销售）
          "department_review" - 部门 review 群；配合 review_scope 区分拜访卡片与日/周报：
            review_scope="visit" — department_review、department_review_visits、all（拜访上级卡片）
            review_scope="report" — department_review、department_review_reports、all（部门日/周报）
          "department_review_visits" - 仅收拜访上级卡片，不收部门日/周报
          "department_review_reports" - 仅收部门日/周报，不收拜访卡片（拜访仍按汇报上级推送给个人）
        若配置项含 include_children=true 且传入 db_session，则填写人所在部门为配置部门的任意子部门时也会匹配该群（父部门一个群包住所有子部门）。
        数据来源：站点配置 department_group_chats（每家客户可独立配置）。
        """
        department_group_chats = self._get_department_group_chats_config(db_session)
        if not department_group_chats:
            logger.debug(
                "No department_group_chats configured when matching groups: dept_id=%s, dept_name=%s, type=%s",
                department_id,
                department_name,
                notification_type,
            )
            return []
        dept_id = (department_id or "").strip() if department_id else ""
        dept_name = (department_name or "").strip() if department_name else ""
        if not dept_id and not dept_name:
            logger.debug(
                "Skip department group matching due to empty dept_id and dept_name, type=%s",
                notification_type,
            )
            return []
        if dept_id == "UNKNOWN" and not dept_name:
            logger.debug(
                "Skip department group matching due to UNKNOWN dept_id and empty dept_name, type=%s",
                notification_type,
            )
            return []

        # 用于 include_children：填写人部门的祖先链 id 集合（含自身），仅当提供 db_session 时计算
        ancestor_ids: set = set()
        if db_session:
            if dept_id:
                chains = department_mirror_repo.get_ancestor_chains_bulk(db_session, [dept_id])
                for (aid, _) in chains.get(dept_id, []):
                    ancestor_ids.add(aid)
            elif dept_name:
                resolved_ids = department_mirror_repo.get_department_ids_by_name(db_session, dept_name)
                if resolved_ids:
                    chains = department_mirror_repo.get_ancestor_chains_bulk(db_session, resolved_ids)
                    for did, chain in chains.items():
                        for (aid, _) in chain:
                            ancestor_ids.add(aid)

        seen_key: set = set()
        matching: List[Dict[str, Any]] = []
        for entry in department_group_chats:
            if not entry_usable_by_current_app(entry):
                continue
            if notification_type:
                if not _department_group_entry_matches_notification_type(
                    entry, notification_type, review_scope=review_scope
                ):
                    continue
            entry_dept_id = (entry.get("department_id") or "").strip()
            entry_dept_name = (entry.get("department_name") or "").strip()
            include_children = entry.get("include_children") is True

            matched = False
            if include_children and db_session and ancestor_ids and entry_dept_id:
                if entry_dept_id in ancestor_ids:
                    matched = True
            if not matched and dept_id and entry_dept_id == dept_id:
                matched = True
            if not matched and dept_name and entry_dept_name == dept_name:
                matched = True

            if matched:
                key = (entry.get("chat_id"), entry.get("platform"))
                if key not in seen_key:
                    seen_key.add(key)
                    matching.append(dict(entry))
        logger.info(
            "Matched department group chats: count=%s, dept_id=%s, dept_name=%s, type=%s, platforms=%s",
            len(matching),
            dept_id,
            dept_name,
            notification_type,
            sorted({(g.get('platform') or '') for g in matching}),
        )
        return matching

    def _send_card_to_group_chats(
        self,
        platform: str,
        group_chats: List[Dict[str, Any]],
        template_id: str,
        template_vars: Dict[str, Any],
        msg_type: str = "interactive",
        *,
        notification_type: str = "",
        on_result: Optional[Callable[[Dict[str, Any], Optional[str]], None]] = None,
    ) -> int:
        """
        向群列表发送卡片。每个 chat_id 发一条；失败仅打日志，不抛错。
        返回成功发送的群数量。

        企微无飞书 interactive 模板：按 notification_type 组装 KPI 精简 text_notice。
        """
        if not group_chats:
            return 0
        if platform == PLATFORM_WECOM:
            from app.platforms.wecom.kpi_notice import build_kpi_report_wecom_basic_card

            wecom_card = build_kpi_report_wecom_basic_card(
                notification_type, template_vars or {}
            )
            if not wecom_card:
                logger.info(
                    "_send_card_to_group_chats: no wecom card for notification_type=%s",
                    notification_type or "(empty)",
                )
                return 0
            return self._send_content_to_group_chats(
                platform=platform,
                group_chats=group_chats,
                content=wecom_card,
                msg_type="template_card",
                on_result=on_result,
            )
        if not template_id:
            _report_groups(on_result, group_chats, "missing template_id")
            return 0
        if not self._validate_platform_support(platform):
            logger.warning("_send_card_to_group_chats: unsupported platform %s", platform)
            _report_groups(on_result, group_chats, f"Unsupported platform: {platform}")
            return 0
        try:
            token = self._get_tenant_access_token(platform)
        except Exception as e:
            logger.warning("_send_card_to_group_chats: get token failed for %s: %s", platform, e)
            _report_groups(on_result, group_chats, f"Failed to get token: {e}")
            return 0
        platform_tokens = {platform: token}
        card_content = {
            "type": "template",
            "data": {"template_id": template_id, "template_variable": template_vars},
        }
        success = 0
        for group in group_chats:
            chat_id = group.get("chat_id")
            name = group.get("name") or chat_id or "group"
            if not chat_id:
                continue
            try:
                self._send_message(
                    chat_id,
                    platform_tokens[platform],
                    card_content,
                    platform,
                    receive_id_type="chat_id",
                    msg_type=msg_type,
                    platform_tokens=platform_tokens,
                )
                success += 1
                logger.info("Sent card to group %s on %s", name, platform)
                _report_groups(on_result, [group], None)
            except Exception as e:
                logger.warning("Failed to send card to group %s on %s: %s", name, platform, e)
                _report_groups(on_result, [group], str(e) or type(e).__name__)
        return success

    def _send_text_to_group_chats(
        self,
        platform: str,
        group_chats: List[Dict[str, Any]],
        text: str,
        *,
        on_result: Optional[Callable[[Dict[str, Any], Optional[str]], None]] = None,
    ) -> int:
        """
        向群列表发送文本消息。每个 chat_id 发一条；失败仅打日志，不抛错。
        返回成功发送的群数量。
        """
        if not group_chats or not (text or "").strip():
            return 0
        if not self._validate_platform_support(platform):
            logger.warning("_send_text_to_group_chats: unsupported platform %s", platform)
            _report_groups(on_result, group_chats, f"Unsupported platform: {platform}")
            return 0
        try:
            token = self._get_tenant_access_token(platform)
        except Exception as e:
            logger.warning("_send_text_to_group_chats: get token failed for %s: %s", platform, e)
            _report_groups(on_result, group_chats, f"Failed to get token: {e}")
            return 0
        platform_tokens = {platform: token}
        success = 0
        for group in group_chats:
            chat_id = group.get("chat_id")
            name = group.get("name") or chat_id or "group"
            if not chat_id:
                continue
            try:
                self._send_message(
                    chat_id,
                    platform_tokens[platform],
                    text,
                    platform,
                    receive_id_type="chat_id",
                    msg_type="text",
                    platform_tokens=platform_tokens,
                )
                success += 1
                logger.info("Sent text to group %s on %s", name, platform)
                _report_groups(on_result, [group], None)
            except Exception as e:
                logger.warning("Failed to send text to group %s on %s: %s", name, platform, e)
                _report_groups(on_result, [group], str(e) or type(e).__name__)
        return success

    def _format_visit_record_group_message(
        self,
        recorder_name: Optional[str],
        visit_record: Optional[Dict[str, Any]],
        *,
        is_revised: bool = False,
    ) -> str:
        """
        格式化拜访记录群推送的文本消息。
        模板：【销售姓名】完成了一次【跟进方式】的客户跟进，并提交了跟进记录。
        """
        rec = visit_record or {}
        sales_name = (recorder_name or rec.get("recorder") or "").strip() or "--"
        method = (rec.get("visit_communication_method") or "").strip() or "--"
        # 记录质量来自跟进记录质量 followup_quality，计划质量来自 next_steps_quality
        followup_quality = (rec.get("followup_quality_level_zh") or "").strip() or "--"
        next_step_quality = (rec.get("next_steps_quality_level_zh") or "").strip() or "--"
        prefix = ""
        if is_revised:
            from app.crm.save_engine import VISIT_RECORD_REVISED_NOTICE

            prefix = f"{VISIT_RECORD_REVISED_NOTICE}"
        return (
            f"{prefix}{sales_name}完成了一次{method}的客户跟进，并提交了跟进记录，AI质检结果为【记录质量：{followup_quality}｜计划质量：{next_step_quality}】。"
        )
    
    def _invalidate_tenant_access_token(self, platform: str) -> None:
        redis_client.delete_tenant_access_token(platform)

    def _get_tenant_access_token(
        self,
        platform: str = PLATFORM_FEISHU,
        external: bool = False,
        *,
        force_refresh: bool = False,
    ) -> str:
        """
        获取指定平台的租户访问令牌。
        优先从 Redis 读取（key: notification:tenant_token:{platform}，TTL 110 分钟）；
        未命中则请求平台 API 并写入 Redis，多进程/多实例共享同一 token。
        """
        if platform == PLATFORM_WECOM:
            # 转发鉴权 token，不是企微应用 gettoken；不走 Redis 缓存。
            if not wecom_push_client.is_configured():
                raise ValueError("wecom push is not configured")
            return (getattr(settings, "WECOM_PUSH_TOKEN", "") or "").strip()
        if force_refresh:
            self._invalidate_tenant_access_token(platform)
        else:
            token = redis_client.get_tenant_access_token(platform)
            if token:
                return token
        if platform == PLATFORM_FEISHU:
            token = feishu_client.get_tenant_access_token()
        elif platform == PLATFORM_LARK:
            token = lark_client.get_tenant_access_token()
        elif platform == PLATFORM_DINGTALK:
            token = dingtalk_client.get_tenant_access_token()
        else:
            raise ValueError(f"Unsupported platform: {platform}")
        redis_client.set_tenant_access_token(platform, token, self._TOKEN_CACHE_TTL_SECONDS)
        return token

    def _dispatch_platform_message(
        self,
        open_id: str,
        token: str,
        content: Dict[str, Any],
        platform: str,
        receive_id_type: str = "open_id",
        **kwargs,
    ) -> Dict[str, Any]:
        content = rewrite_im_content_urls(content, platform)
        if platform == PLATFORM_FEISHU:
            return feishu_client.send_message(open_id, token, content, receive_id_type, **kwargs)
        if platform == PLATFORM_LARK:
            return lark_client.send_message(open_id, token, content, receive_id_type, **kwargs)
        if platform == PLATFORM_DINGTALK:
            return dingtalk_client.send_message(open_id, token, content, receive_id_type, **kwargs)
        if platform == PLATFORM_WECOM:
            return wecom_push_client.send_message(
                open_id, token, content, receive_id_type, **kwargs
            )
        raise ValueError(f"Unsupported platform: {platform}")

    @staticmethod
    def _raise_for_platform_send_error(platform: str, result: Any) -> Dict[str, Any]:
        """校验平台发送返回值，避免 errcode/code 非 0 的业务失败被静默记为成功。"""
        if isinstance(result, dict):
            errcode = result.get("errcode")
            if errcode is not None and errcode != 0:
                errmsg = result.get("errmsg") or result.get("message") or "unknown error"
                raise RuntimeError(
                    f"{platform} send_message failed: errcode={errcode}, errmsg={errmsg}"
                )
            code = result.get("code")
            if code is not None and code != 0:
                msg = result.get("msg") or result.get("message") or "unknown error"
                raise RuntimeError(
                    f"{platform} send_message failed: code={code}, msg={msg}"
                )
        return result

    def _send_message(
        self,
        open_id: str,
        token: str,
        content: Dict[str, Any],
        platform: str = PLATFORM_FEISHU,
        receive_id_type: str = "open_id",
        *,
        _allow_token_retry: bool = True,
        platform_tokens: Optional[Dict[str, str]] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        """发送消息到指定平台；tenant token 失效时清缓存并自动重试一次。"""
        try:
            result = self._dispatch_platform_message(
                open_id, token, content, platform, receive_id_type, **kwargs
            )
            return self._raise_for_platform_send_error(platform, result)
        except Exception as exc:
            if not _allow_token_retry or not _is_invalid_tenant_token_error(exc):
                raise
            logger.warning(
                "Tenant access token invalid for %s, invalidating cache and retrying once",
                platform,
            )
            self._invalidate_tenant_access_token(platform)
            fresh_token = self._get_tenant_access_token(platform, force_refresh=True)
            if platform_tokens is not None:
                platform_tokens[platform] = fresh_token
            result = self._dispatch_platform_message(
                open_id,
                fresh_token,
                content,
                platform,
                receive_id_type,
                **kwargs,
            )
            return self._raise_for_platform_send_error(platform, result)

    def _group_recipients_by_platform(self, recipients: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
        """将接收者列表按平台分组"""
        recipients_by_platform = {}
        for recipient in recipients:
            # 不兜底默认平台：platform 为空/不支持时直接丢弃，并记录日志（便于排查数据源）
            raw_platform = recipient.get("platform")
            platform = (str(raw_platform).strip() if raw_platform is not None else "")
            if not platform:
                logger.warning(
                    "Skip recipient without platform: name=%s type=%s open_id=%s platform=%s",
                    recipient.get("name"),
                    recipient.get("type"),
                    recipient.get("open_id"),
                    raw_platform,
                )
                continue
            if not self._validate_platform_support(platform):
                logger.warning(
                    "Skip recipient with unsupported platform: name=%s type=%s open_id=%s platform=%s",
                    recipient.get("name"),
                    recipient.get("type"),
                    recipient.get("open_id"),
                    platform,
                )
                continue
            if platform not in recipients_by_platform:
                recipients_by_platform[platform] = []
            recipients_by_platform[platform].append(recipient)
        return recipients_by_platform

    def _get_platform_tokens(self, platforms: List[str]) -> Dict[str, str]:
        """批量获取多个平台的访问令牌"""
        platform_tokens = {}
        for platform in platforms:
            if not platform:
                continue
            if not self._validate_platform_support(platform):
                continue
            if platform not in platform_tokens:
                try:
                    platform_tokens[platform] = self._get_tenant_access_token(platform)
                    logger.info(f"Successfully obtained token for platform: {platform}")
                except Exception as e:
                    logger.error(f"Failed to get {platform} tenant access token: {e}")
                    # 不在这里抛出异常，让调用方处理
        return platform_tokens
    
    def _validate_platform_support(self, platform: str) -> bool:
        """验证平台是否支持。企微未配置推送时视为不可达，避免进发送队列空转。"""
        if platform in (PLATFORM_FEISHU, PLATFORM_LARK, PLATFORM_DINGTALK):
            return True
        if platform == PLATFORM_WECOM:
            return wecom_push_client.is_configured()
        return False
    
    def _create_failed_recipient_record(
        self, recipient: Dict[str, Any], platform: str, error: str | Exception
    ) -> Dict[str, Any]:
        """创建失败接收者记录（含重推所需 open_id / receive_id_type / retryable）。"""
        from app.services.visit_record_push_errors import classify_delivery_error

        classified = classify_delivery_error(error)
        return {
            "open_id": recipient.get("open_id"),
            "name": recipient["name"],
            "type": recipient["type"],
            "platform": platform,
            "receive_id_type": recipient.get("receive_id_type", "open_id"),
            "retryable": classified["retryable"],
            "error_code": classified.get("error_code"),
            "skip_reason": classified.get("skip_reason"),
            "error": classified["error"],
        }
    
    def _send_messages_to_platform(
        self,
        platform: str,
        platform_recipients: List[Dict[str, Any]],
        platform_tokens: Dict[str, str],
        card_content: Dict[str, Any],
        template_id: str = None,
        template_vars: Dict[str, Any] = None
    ) -> tuple[int, List[Dict[str, Any]]]:
        """
        向指定平台的所有接收者发送消息
        
        Args:
            platform: 平台名称
            platform_recipients: 该平台的接收者列表
            platform_tokens: 各平台 token 池；刷新后会原地更新，供同批后续发送复用
            card_content: 卡片内容（如果提供，直接使用）
            template_id: 模板ID（如果提供，会构建card_content）
            template_vars: 模板变量（如果提供，会构建card_content）
            
        Returns:
            (成功数量, 失败接收者列表)
        """
        success_count = 0
        failed_recipients = []
        
        # 如果提供了模板信息，构建卡片内容
        if template_id and template_vars and not card_content:
            card_content = {
                "type": "template",
                "data": {
                    "template_id": template_id,
                    "template_variable": template_vars
                }
            }

        # 企微 bot 不接飞书 interactive/template；专用路径应直接传 text_notice。
        if platform == PLATFORM_WECOM:
            is_wecom_card = (
                isinstance(card_content, dict)
                and card_content.get("card_type") == "text_notice"
            )
            if not is_wecom_card:
                reason = (
                    "WeCom does not support Feishu interactive/template cards; "
                    "use bot text_notice / markdown path"
                )
                logger.info(
                    "_send_messages_to_platform: skip %s wecom recipient(s): %s",
                    len(platform_recipients),
                    reason,
                )
                for recipient in platform_recipients:
                    failed_recipients.append(
                        self._create_failed_recipient_record(
                            recipient, platform, reason
                        )
                    )
                return 0, failed_recipients
            msg_type = "template_card"
        else:
            msg_type = "interactive"
        
        for recipient in platform_recipients:
            try:
                # 确定接收者ID类型
                receive_id_type = recipient.get("receive_id_type", "open_id")
                
                self._send_message(
                    recipient["open_id"],
                    platform_tokens[platform],
                    card_content,
                    platform,
                    receive_id_type=receive_id_type,
                    msg_type=msg_type,
                    platform_tokens=platform_tokens,
                )
                
                logger.info(
                    f"Successfully pushed message to {recipient['name']} "
                    f"({recipient['type']}) on {platform}"
                )
                success_count += 1
                
            except Exception as e:
                logger.error(f"向{recipient['name']}发送{platform}通知失败: {e}")
                failed_recipients.append(
                    self._create_failed_recipient_record(recipient, platform, e)
                )
        
        return success_count, failed_recipients
    
    def _send_notifications_by_platform(
        self,
        recipients_by_platform: Dict[str, List[Dict[str, Any]]],
        card_content: Dict[str, Any] = None,
        card_content_by_platform: Dict[str, Dict[str, Any]] | None = None,
        template_id: str = None,
        template_id_by_platform: Dict[str, str] | None = None,
        template_vars: Dict[str, Any] = None,
        notification_type: str = "notification",
        *,
        ops_cc_scene: Optional[str] = None,
        ops_cc_variant: Optional[str] = None,
        demo_cc_source: Optional[str] = None,
        mirror_demo: bool = True,
    ) -> Dict[str, Any]:
        """
        按平台分组发送通知的核心方法
        
        Args:
            recipients_by_platform: 按平台分组的接收者字典
            card_content: 卡片内容（如果提供，直接使用）
            template_id: 模板ID（如果提供，会构建card_content）
            template_vars: 模板变量（如果提供，会构建card_content）
            notification_type: 通知类型，用于日志 / Demo CC source
            ops_cc_scene / ops_cc_variant: 传入则尝试运维抄送（由 OPS_CC_SCENES 过滤）
            demo_cc_source / mirror_demo: 演示抄送的来源（默认用 notification_type）与是否抄送
            
        Returns:
            推送结果
        """
        if not recipients_by_platform:
            return {
                "success": False,
                "message": f"No recipients found for {notification_type}",
                "recipients_count": 0,
                "success_count": 0,
                "platforms_used": [],
                "failed_recipients": []
            }
        
        total_success_count = 0
        total_failed_recipients = []

        # Ops / Demo 旁路：各抄一次（best-effort，不影响主流程）。不含拜访卡。
        if ops_cc_scene:
            try:
                ops_platform, ops_state = _parse_ops_cc_provider()
                if ops_state == "ok":
                    ops_card = self._build_cc_card_content_for_platform(
                        target_platform=ops_platform,
                        card_content=card_content,
                        card_content_by_platform=card_content_by_platform,
                        template_id=template_id,
                        template_id_by_platform=template_id_by_platform,
                        template_vars=template_vars,
                        notification_type=notification_type,
                    )
                    if ops_card:
                        self._ops_cc_platform_card(
                            ops_card,
                            scene=ops_cc_scene,
                            variant=ops_cc_variant,
                        )
            except Exception as e:
                logger.error(
                    "Ops CC prepare/send failed. scene=%s variant=%s error=%s",
                    ops_cc_scene,
                    ops_cc_variant,
                    e,
                )

        demo_source = demo_cc_source or notification_type
        try:
            demo_platform, demo_state = _parse_demo_cc_provider()
            if mirror_demo and demo_state == "ok":
                demo_card = self._build_cc_card_content_for_platform(
                    target_platform=demo_platform,
                    card_content=card_content,
                    card_content_by_platform=card_content_by_platform,
                    template_id=template_id,
                    template_id_by_platform=template_id_by_platform,
                    template_vars=template_vars,
                    notification_type=notification_type,
                )
                if demo_card:
                    self._demo_cc_platform_card(demo_card, source=demo_source)
        except Exception as e:
            logger.error("Demo CC prepare/send failed. source=%s, error=%s", demo_source, e)
        
        # 获取所有需要的平台token
        platforms = [p for p in recipients_by_platform.keys() if p]
        platform_tokens = self._get_platform_tokens(platforms)
        
        for platform, platform_recipients in recipients_by_platform.items():
            # 验证平台支持
            if not self._validate_platform_support(platform):
                logger.warning(f"Skipping unsupported platform: {platform}")
                # 记录该平台所有接收人的失败
                for recipient in platform_recipients:
                    total_failed_recipients.append(
                        self._create_failed_recipient_record(
                            recipient, platform, f"Unsupported platform: {platform}"
                        )
                    )
                continue
            
            # 检查是否有token
            if platform not in platform_tokens:
                logger.error(f"No token available for platform: {platform}")
                # 记录该平台所有接收人的失败
                for recipient in platform_recipients:
                    total_failed_recipients.append(
                        self._create_failed_recipient_record(
                            recipient, platform, "Failed to get token"
                        )
                    )
                continue
            
            # 发送消息到当前平台
            platform_card_content = (
                (card_content_by_platform or {}).get(platform) if card_content_by_platform else card_content
            )
            platform_template_id = (
                (template_id_by_platform or {}).get(platform) if template_id_by_platform else template_id
            )
            # 部门/公司日周报：企微无飞书模板，改为精简 text_notice 跳转报告页。
            if platform == PLATFORM_WECOM and not (
                isinstance(platform_card_content, dict)
                and platform_card_content.get("card_type") == "text_notice"
            ):
                from app.platforms.wecom.kpi_notice import build_kpi_report_wecom_basic_card

                wecom_kpi = build_kpi_report_wecom_basic_card(
                    notification_type, template_vars
                )
                if wecom_kpi:
                    platform_card_content = wecom_kpi
                    platform_template_id = None
            success_count, failed_recipients = self._send_messages_to_platform(
                platform,
                platform_recipients,
                platform_tokens,
                platform_card_content,
                platform_template_id,
                template_vars,
            )
            
            total_success_count += success_count
            total_failed_recipients.extend(failed_recipients)
        
        # 统计各平台的结果
        platforms_used = [str(p) for p in recipients_by_platform.keys() if p]
        total_recipients_count = sum(len(recipients) for recipients in recipients_by_platform.values())
        
        return {
            "success": total_success_count > 0,
            "message": f"{notification_type} sent to {total_success_count}/{total_recipients_count} recipients across platforms: {', '.join(platforms_used)}",
            "recipients_count": total_recipients_count,
            "success_count": total_success_count,
            "platforms_used": platforms_used,
            "failed_recipients": total_failed_recipients
        }

    def send_text_notification_to_recipients(
        self,
        *,
        recipients: List[Dict[str, Any]],
        message_text: str,
        notification_type: str = "text notification",
        demo_cc_source: Optional[str] = None,
        mirror_demo: bool = True,
    ) -> Dict[str, Any]:
        """
        向 recipients 列表发送“文本消息”（跨平台），不依赖卡片模板。

        recipients 元素结构沿用本服务内部约定：
        - open_id / platform 必填
        - receive_id_type 可选，默认 open_id
        """
        recipients_by_platform = self._group_recipients_by_platform(recipients or [])
        if not recipients_by_platform:
            return {
                "success": False,
                "message": f"No recipients found for {notification_type}",
                "recipients_count": 0,
                "success_count": 0,
                "platforms_used": [],
                "failed_recipients": [],
            }

        if mirror_demo:
            self.mirror_demo_cc(
                source=demo_cc_source or notification_type,
                markdown_text=message_text,
            )

        total_success_count = 0
        total_failed_recipients: List[Dict[str, Any]] = []

        platforms = [p for p in recipients_by_platform.keys() if p]
        platform_tokens = self._get_platform_tokens(platforms)

        for platform, platform_recipients in recipients_by_platform.items():
            if not self._validate_platform_support(platform):
                for recipient in platform_recipients:
                    total_failed_recipients.append(
                        self._create_failed_recipient_record(recipient, platform, f"Unsupported platform: {platform}")
                    )
                continue

            if platform not in platform_tokens:
                for recipient in platform_recipients:
                    total_failed_recipients.append(
                        self._create_failed_recipient_record(recipient, platform, "Failed to get token")
                    )
                continue

            for recipient in platform_recipients:
                try:
                    receive_id_type = recipient.get("receive_id_type", "open_id")
                    self._send_message(
                        recipient["open_id"],
                        platform_tokens[platform],
                        message_text,
                        platform,
                        receive_id_type=receive_id_type,
                        msg_type="text",
                        platform_tokens=platform_tokens,
                    )
                    total_success_count += 1
                except Exception as e:
                    total_failed_recipients.append(
                        self._create_failed_recipient_record(recipient, platform, e)
                    )

        platforms_used = [str(p) for p in recipients_by_platform.keys() if p]
        total_recipients_count = sum(len(v) for v in recipients_by_platform.values())
        return {
            "success": total_success_count > 0,
            "message": (
                f"{notification_type} sent to {total_success_count}/{total_recipients_count} "
                f"recipients across platforms: {', '.join(platforms_used)}"
            ),
            "recipients_count": total_recipients_count,
            "success_count": total_success_count,
            "platforms_used": platforms_used,
            "failed_recipients": total_failed_recipients,
        }
    
    def _get_reporting_chain_leaders(
        self,
        base_user_id: str,
        max_levels: int = 1,
        include_leader_identity: bool = True,
    ) -> List[Dict[str, Any]]:
        """
        调用 OAuth 服务查询用户的汇报链，并返回精简后的领导信息列表。

        max_levels=1（拜访卡片等场景）：优先主部门 leader；主部门无 leader 时
        OAuth 会 fallback 到上级部门主管（仅上探一级），不会在有本部门 leader 时再推上级。
        """
        if not base_user_id:
            return []

        return oauth_client.get_reporting_chain_leaders(
            base_user_id=base_user_id,
            max_levels=max_levels,
            include_leader_identity=include_leader_identity,
        )
    
    def _get_card_permission_receivers(self, permission: str, role_codes: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """
        调用 OAuth 服务查询具有指定权限和角色代码的用户列表
        
        对应接口：
        POST /permission/users/by-permission
        {
            "permission": permission,
            "roleCodes": role_codes,
            "includeIdentity": true
        }
        """
        return oauth_client.get_users_by_permission(
            permission=permission,
            role_codes=role_codes,
            include_identity=True,
        )

    def _parse_recipient_user_id(self, recipient: Dict[str, Any]) -> Optional[UUID]:
        """从接收者字典解析系统 user_id（兼容 userId / user_id）。"""
        raw = recipient.get("user_id") or recipient.get("userId")
        if not raw:
            return None
        try:
            return UUID(str(raw))
        except (TypeError, ValueError):
            logger.warning(
                "Invalid recipient user_id for receive-permission gate: name=%s raw=%s",
                recipient.get("name"),
                raw,
            )
            return None

    def _user_has_receive_permission(self, user_id: UUID, permission: str) -> bool:
        result = oauth_client.check_function_permission(
            user_id=user_id,
            permission=permission,
        )
        return bool(result.get("function_allowed") or result.get("allowed"))

    def _filter_recipients_by_receive_permission(
        self,
        db_session: Session,
        recipients: Optional[List[Dict[str, Any]]],
        permission: str,
        *,
        report_kind: str,
    ) -> List[Dict[str, Any]]:
        """
        对个人接收者做卡片 receive 资格过滤。
        群推送不走此过滤；无 user_id 的接收者跳过并打日志。
        """
        _ = db_session
        if not recipients:
            return []

        filtered: List[Dict[str, Any]] = []
        for recipient in recipients:
            user_id = self._parse_recipient_user_id(recipient)
            if not user_id:
                logger.warning(
                    "Skip %s recipient without resolvable user_id for permission=%s: name=%s open_id=%s",
                    report_kind,
                    permission,
                    recipient.get("name"),
                    recipient.get("open_id"),
                )
                continue
            if not self._user_has_receive_permission(user_id, permission):
                logger.info(
                    "Skip %s recipient lacking receive permission=%s: name=%s user_id=%s",
                    report_kind,
                    permission,
                    recipient.get("name"),
                    user_id,
                )
                continue
            filtered.append(recipient)
        return filtered

    def get_recipients_for_recorder(
        self, 
        db_session: Session, 
        recorder_name: str = None,
        recorder_id: str = None,
        recorder_profile=None,
    ) -> Dict[str, List[Dict[str, Any]]]:
        """
        获取记录人相关的推送接收者，按平台分组
        包括：记录人本人（多平台绑定时只推 oauth_accounts 中 update_time 较新的 provider）
        + OAuth 汇报链返回的管理层 leader（max_levels=1，含无本部门 leader 时上级 fallback）。
        抄送（notification_cc_rules：user / department / global）由 visit_record_cc_resolver 独立解析。
        返回按平台分组的接收者字典
        """
        recipients_by_platform: Dict[str, List[Dict[str, Any]]] = {}
        
        # 1. 查找记录人的档案（调用方已解析时可传入 recorder_profile，避免重复查询）
        if recorder_profile is None:
            recorder_profile = self._resolve_recorder_profile(
                db_session, recorder_name=recorder_name, recorder_id=recorder_id
            )
        
        if not recorder_profile:
            logger.warning(f"No profile found for recorder: name={recorder_name}, id={recorder_id}")
            return recipients_by_platform
        
        # 2. 获取记录人 OAuth 账号；双绑时只取较新的受支持平台
        oauth_accounts = list(recorder_profile.oauth_users or [])
        if not oauth_accounts:
            logger.warning(
                f"Recorder {recorder_name} (profile: {recorder_profile.name}) has no oauth_user, "
                f"cannot resolve notification recipients via reporting chain"
            )
            return recipients_by_platform
        
        oauth_account = select_latest_oauth_account(oauth_accounts)
        if oauth_account:
            platform = oauth_account.provider
            if platform not in recipients_by_platform:
                recipients_by_platform[platform] = []
            receive_id = oauth_push_receive_id(oauth_account)
            recorder_recipient = {
                "open_id": receive_id,
                "name": recorder_profile.name or recorder_name or "Unknown",
                "type": "recorder",
                "department": recorder_profile.department,
                "receive_id_type": "open_id",
                "platform": platform,
            }
            if recorder_profile.user_id:
                recorder_recipient["user_id"] = str(recorder_profile.user_id)
            recipients_by_platform[platform].append(recorder_recipient)
        else:
            logger.warning(
                "Recorder %s (profile: %s) has no supported oauth_user with receive id, "
                "skipping recorder push",
                recorder_name,
                recorder_profile.name,
            )
        
        # 4. 调用 OAuth 查询管理层 leader（max_levels=1：本部门 leader；无则 fallback 上级部门主管）
        # 使用系统用户ID（user_id），而不是OAuth平台的用户ID
        base_user_id = None
        if recorder_profile.user_id:
            # 将UUID转换为字符串
            base_user_id = str(recorder_profile.user_id)
        else:
            for oauth_account in oauth_accounts:
                if oauth_account.user_id:
                    base_user_id = str(oauth_account.user_id)
                    break
        
        if not base_user_id:
            logger.warning(
                f"Recorder {recorder_name} (profile: {recorder_profile.name}) "
                f"has no system user_id for reporting-chain query"
            )
        else:
            # max_levels=1：有本部门 leader 时仅返回本部门；无 leader 时 OAuth fallback 上级部门主管
            leaders = self._get_reporting_chain_leaders(base_user_id, max_levels=1)
            if not leaders:
                logger.info(
                    f"No leaders found from reporting chain for recorder: "
                    f"name={recorder_name}, id={recorder_id}, base_user_id={base_user_id}"
                )
            else:
                # 5. 将汇报链领导加入接收者列表，仅保留 is_active 的档案
                leader_candidates: List[Dict[str, Any]] = []
                for leader in leaders:
                    platform = leader.get("platform")
                    if not platform:
                        continue

                    if not self._validate_platform_support(platform):
                        logger.warning(f"Leader platform {platform} not supported, skipping")
                        continue

                    open_id = leader.get("open_id")
                    if not open_id:
                        logger.warning(f"Leader missing open_id after normalization: {leader}")
                        continue

                    leader_candidates.append(leader)

                active_leader_open_ids = user_profile_repo.get_active_open_ids(
                    db_session,
                    [str(leader["open_id"]) for leader in leader_candidates],
                )
                for leader in leader_candidates:
                    platform = leader["platform"]
                    open_id = leader["open_id"]
                    if str(open_id) not in active_leader_open_ids:
                        log_skip_inactive_visit_recipient(
                            leader, recipient_type="leader"
                        )
                        continue

                    if platform not in recipients_by_platform:
                        recipients_by_platform[platform] = []

                    existing_open_ids = {r["open_id"] for r in recipients_by_platform[platform]}
                    if open_id in existing_open_ids:
                        continue

                    recipients_by_platform[platform].append(
                        {
                            "open_id": open_id,
                            "name": leader.get("name") or "Unknown",
                            "type": "leader",
                            "department": leader.get("department") or "部门团队",
                            "receive_id_type": "open_id",
                            "platform": platform,
                        }
                    )

        return recipients_by_platform
    
    def get_recipients_for_sales_daily_report(
        self,
        db_session: Session,
        recorder_name: str = None,
        recorder_id: str = None,
        department_name: str = None,
        required_permission: Optional[str] = PERM_DAILY_REPORT_PERSONAL_RECEIVE,
    ) -> List[Dict[str, Any]]:
        """获取销售个人日报推送的接收者 - 只推送给销售本人。required_permission 为空时不查接收权限。"""
        
        recipients = []
        
        # 1. 查找记录人的档案
        recorder_profile = None
        
        if recorder_id:
            # 优先使用recorder_id查找
            recorder_profile = user_profile_repo.get_by_recorder_id(db_session, recorder_id)
            if recorder_profile:
                logger.info(f"Found profile by recorder_id: {recorder_id} -> {recorder_profile.name}")
        
        if not recorder_profile and recorder_name:
            # 如果recorder_id没找到，使用姓名和部门组合查找（更精确）
            if department_name:
                recorder_profile = user_profile_repo.get_by_name_and_department(
                    db_session, recorder_name, department_name
                )
                if recorder_profile:
                    logger.info(f"Found profile by name+department: {recorder_name} in {department_name} -> {recorder_profile.name}")
            else:
                # 如果没有部门信息，只按姓名查找
                recorder_profile = user_profile_repo.get_by_name(db_session, recorder_name)
                if recorder_profile:
                    logger.info(f"Found profile by name only: {recorder_name} -> {recorder_profile.name}")
        
        if not recorder_profile:
            logger.warning(f"No profile found for daily report recipient: name={recorder_name}, id={recorder_id}, department={department_name}")
            # 记录详细信息以便调试
            logger.warning(f"Available profiles with similar names:")
            try:
                all_profiles = user_profile_repo.get_all_active_profiles(db_session)
                if recorder_name:
                    similar_names = [p.name for p in all_profiles if recorder_name == p.name]
                    if similar_names:
                        logger.warning(f"Exact name matches found: {similar_names}")
                    else:
                        logger.warning(f"No exact name matches found. Available names: {[p.name for p in all_profiles[:10]]}")
            except Exception as e:
                logger.error(f"Error checking available profiles: {e}")
            return recipients
        
        # 2. 只添加记录人本人（需具备个人日报 receive 权限）
        if not recorder_profile.user_id:
            logger.warning(
                "Recorder %s (profile: %s) has no user_id, cannot gate personal daily report",
                recorder_name,
                recorder_profile.name,
            )
            return recipients

        if required_permission and not self._user_has_receive_permission(
            recorder_profile.user_id,
            required_permission,
        ):
            logger.info(
                "Skip personal daily report: recorder lacks permission=%s name=%s user_id=%s",
                required_permission,
                recorder_profile.name,
                recorder_profile.user_id,
            )
            return recipients

        oauth_account = recorder_profile.oauth_user
        receive_id = oauth_push_receive_id(oauth_account)
        platform = getattr(oauth_account, "provider", None) if oauth_account else None
        if receive_id and platform and self._validate_platform_support(platform):
            recipients.append({
                "open_id": receive_id,
                "name": recorder_profile.name or recorder_name or "Unknown",
                "type": "recorder",
                "department": recorder_profile.department,
                "receive_id_type": "open_id",
                "platform": platform,
                "user_id": str(recorder_profile.user_id),
            })
            logger.info(
                "Found daily report recipient: %s (%s) on %s receive_id=%s",
                recorder_profile.name,
                recorder_profile.department,
                platform,
                receive_id,
            )
        else:
            logger.warning(
                "Recorder %s (profile: %s) has no deliverable push id on %s, cannot send daily report",
                recorder_name,
                recorder_profile.name,
                platform or "unknown",
            )

        return recipients

    def _resolve_recorder_profile(
        self,
        db_session: Session,
        recorder_name: Optional[str],
        recorder_id: Optional[str],
    ):
        recorder_profile = None
        if recorder_id:
            recorder_profile = user_profile_repo.get_by_recorder_id(db_session, recorder_id)
        if not recorder_profile and recorder_name:
            recorder_profile = user_profile_repo.get_by_name(db_session, recorder_name)
        return recorder_profile

    @staticmethod
    def _flatten_by_platform(
        recipients_by_platform: Optional[Dict[str, List[Dict[str, Any]]]],
    ) -> List[Dict[str, Any]]:
        return [
            {**r, "platform": r.get("platform") or platform}
            for platform, recipients in (recipients_by_platform or {}).items()
            for r in recipients
            if r.get("open_id")
        ]

    def _supported_cc_recipients(
        self, cc_recipients_by_platform: Dict[str, List[Dict[str, Any]]]
    ) -> List[Dict[str, Any]]:
        supported: Dict[str, List[Dict[str, Any]]] = {}
        for platform, cc_recipients in (cc_recipients_by_platform or {}).items():
            if not self._validate_platform_support(platform):
                for recipient in cc_recipients:
                    logger.warning(
                        "Visit record CC platform %s not supported, skipping %s",
                        platform,
                        recipient.get("name"),
                    )
                continue
            supported[platform] = cc_recipients
        return self._flatten_by_platform(supported)

    def _collapse_visit_recipients(
        self,
        db_session: Session,
        recipients: List[Dict[str, Any]],
    ) -> Dict[str, List[Dict[str, Any]]]:
        collapsed = collapse_to_latest_platform(
            db_session,
            recipients,
            is_supported=self._validate_platform_support,
            priority=self._VISIT_RECORD_RECIPIENT_TYPE_PRIORITY,
        )
        by_platform: Dict[str, List[Dict[str, Any]]] = {}
        for recipient in collapsed:
            by_platform.setdefault(recipient["platform"], []).append(recipient)
        return by_platform

    def _kept_despite_review_group(
        self, recipient: Dict[str, Any], replaces: Iterable[str]
    ) -> bool:
        """review 群接替名单之外的人仍发个人。按人抄送始终单独收。"""
        recipient_type = recipient.get("type")
        if recipient_type == "configured_cc" and recipient.get("cc_scope") == "user":
            return True
        return recipient_type not in set(replaces)

    def _collect_visit_record_recipients_and_groups(
        self,
        db_session: Session,
        recorder_name: Optional[str],
        recorder_id: Optional[str],
        visit_record: Optional[Dict[str, Any]],
        policy: Optional[VisitRecordPushPolicy] = None,
        suppressed: Optional[List[Dict[str, Any]]] = None,
    ) -> Tuple[Dict[str, List[Dict[str, Any]]], List[Dict[str, Any]], List[Dict[str, Any]]]:
        """
        汇总拜访记录推送的接收者与部门群配置。
        传入 suppressed 时，被 review 群接替的个人追加到这个列表。
        同一人命中多个身份时只收一张，按 记录人 > 上级 > 抄送 > 协同人 取身份，
        发到此人最新绑定的平台。协同人同时命中抄送规则时按抄送身份收卡。
        若配置了会收拜访卡片的群（department_review / department_review_visits / all），
        且 groups.review 开着，则按 replaces 从个人接收者中移除被接替的角色。
        缺省接替 leader 与 cc_scope=global / department 的 configured_cc。
        cc_scope=user 的个性化抄送始终推个人。replaces 为空则不接替任何人。
        群关闭时不拿掉个人。department_review_reports 群不参与拜访推送。
        返回 (recipients_by_platform, department_groups_review, department_groups_brief)。
        """
        recorder_profile = self._resolve_recorder_profile(
            db_session, recorder_name=recorder_name, recorder_id=recorder_id
        )
        recipients_by_platform = self.get_recipients_for_recorder(
            db_session,
            recorder_name=recorder_name,
            recorder_id=recorder_id,
            recorder_profile=recorder_profile,
        )
        candidates = self._flatten_by_platform(recipients_by_platform)
        collaborative = self._get_collaborative_participants_recipients(db_session, visit_record)
        candidates.extend(self._flatten_by_platform(collaborative))

        recorder_dept_id = (visit_record or {}).get("recorder_department_id")
        recorder_dept_name = (visit_record or {}).get("recorder_department_name")
        recorder_user_id = recorder_profile.user_id if recorder_profile and recorder_profile.user_id else None
        cc_recipients_by_platform = resolve_visit_record_cc_recipients(
            db_session,
            recorder_user_id=recorder_user_id,
            recorder_department_id=recorder_dept_id,
        )
        candidates.extend(self._supported_cc_recipients(cc_recipients_by_platform))
        recipients_by_platform = self._collapse_visit_recipients(db_session, candidates)

        department_groups_review = self._get_group_chats_by_department(
            department_id=recorder_dept_id,
            department_name=recorder_dept_name,
            notification_type="department_review",
            db_session=db_session,
            review_scope="visit",
        )
        department_groups_brief = self._get_group_chats_by_department(
            department_id=recorder_dept_id,
            department_name=recorder_dept_name,
            notification_type="visit_record",
            db_session=db_session,
        )

        policy = policy or load_visit_record_push_policy()
        replaces = policy.review_replaces() if department_groups_review else frozenset()
        if department_groups_review and replaces:
            for platform in list(recipients_by_platform.keys()):
                kept = []
                for r in recipients_by_platform[platform]:
                    if self._kept_despite_review_group(r, replaces):
                        kept.append(r)
                    elif suppressed is not None:
                        suppressed.append(r)
                recipients_by_platform[platform] = kept
            recipients_by_platform = {p: rs for p, rs in recipients_by_platform.items() if rs}

        return recipients_by_platform, department_groups_review, department_groups_brief

    def _filter_recipients_by_active_profiles(
        self,
        db_session: Session,
        recipients_by_platform: Dict[str, List[Dict[str, Any]]],
    ) -> Dict[str, List[Dict[str, Any]]]:
        """仅保留 open_id 在 oauth_accounts 中且 user_profiles.is_active=true 的接收者。"""
        if not recipients_by_platform:
            return {}
        open_ids = [
            str(r.get("open_id"))
            for recipients in recipients_by_platform.values()
            for r in recipients
            if r.get("open_id")
        ]
        active_open_ids = user_profile_repo.get_active_open_ids(db_session, open_ids)
        filtered: Dict[str, List[Dict[str, Any]]] = {}
        for platform, recipients in recipients_by_platform.items():
            kept = filter_recipient_list_by_active_open_ids(
                recipients, active_open_ids, platform=platform
            )
            if kept:
                filtered[platform] = kept
        return filtered

    @staticmethod
    def _is_customer_upload_path(visit_url: str) -> bool:
        """本地上传文档路径（非公网 URL）。

        常见形态：
        - {tenant}/data/customer-uploads/xxx.docx（如 aptsell/data/customer-uploads/...）
        - data/customer-uploads/xxx.docx
        - settings.STORAGE_PATH_PREFIX 前缀路径
        """
        url = (visit_url or "").strip()
        if not url or url.startswith(("http://", "https://")):
            return False
        if url.startswith(settings.STORAGE_PATH_PREFIX):
            return True
        return "customer-uploads/" in url

    @staticmethod
    def _wrap_dingtalk_font(content: str) -> str:
        """钉钉卡片自定义字号；与 meeting_notes 一致，仅在配置 CUSTOM_FONT_SIZE_TOKEN 时生效。"""
        if settings.CUSTOM_FONT_SIZE_TOKEN:
            return f"<font sizeToken={settings.CUSTOM_FONT_SIZE_TOKEN}>{content}</font>"
        return content

    @staticmethod
    def _build_visit_url_md(visit_url: Optional[str], record_id: Optional[str] = None) -> str:
        """
        将 visit_url 转为飞书/钉钉卡片 Markdown 超链接文案（visit_url_md）。

        展示文案：
        - http/https：保持原 URL 文本，跳转原链接
        - 本地上传路径：展示文件名（路径最后一段），跳转跟进记录详情页并带 #bottom 锚点
        - 其它（如钉钉会议号）：原样展示

        若配置了 CUSTOM_FONT_SIZE_TOKEN（主要用于钉钉卡片），会像 meeting_notes 一样包裹 font 标签。
        """
        from app.utils.push_page_urls import build_visit_record_page_url

        url = (visit_url or "").strip()
        if not url:
            content = "--"
        elif url.startswith(("http://", "https://")):
            content = f"[{url}]({url})"
        # 创建时本地文件写入 visit_url，见 DocumentProcessingService._handle_local_document
        elif PlatformNotificationService._is_customer_upload_path(url):
            detail_url = build_visit_record_page_url(record_id or "")
            if detail_url:
                filename = url.rstrip("/").rsplit("/", 1)[-1] or url
                # #bottom：前端详情页打开后滚到底部（会议资料区域）
                content = f"[{filename}]({detail_url}#bottom)"
            else:
                content = "--"
        else:
            content = url
        return PlatformNotificationService._wrap_dingtalk_font(content)

    def _prepare_visit_record_template_vars(
        self,
        record_id: str,
        recorder_name: Optional[str],
        visit_record: Optional[Dict[str, Any]],
        meeting_notes: Optional[str],
        risk_info: Optional[str],
        is_revised: bool = False,
    ) -> Dict[str, Any]:
        """
        准备拜访记录卡片/文案的公共模板变量；会原地格式化 visit_record 中的协同人、动态字段等。
        """
        if visit_record:
            from app.utils.participants_utils import format_collaborative_participants_names
            text = format_collaborative_participants_names(visit_record.get("collaborative_participants")) or "--"
            visit_record["collaborative_participants"] = text
            logger.info("Replaced collaborative participants: %s -> %s", visit_record.get("collaborative_participants"), text)
            # visit_url 原字段保留；新增 visit_url_md 供卡片 Markdown 组件展示超链接
            visit_record["visit_url_md"] = self._build_visit_url_md(
                visit_record.get("visit_url"),
                record_id=record_id,
            )

        dynamic_fields = []
        if visit_record:
            from app.crm.save_engine import generate_dynamic_fields_for_visit_record
            dynamic_fields = generate_dynamic_fields_for_visit_record(visit_record)

        revision_notice = ""
        if is_revised:
            from app.crm.save_engine import VISIT_RECORD_REVISED_NOTICE

            revision_notice = VISIT_RECORD_REVISED_NOTICE
        from app.utils.push_page_urls import build_visit_record_add_comment_page_url

        return {
            "visit_date": (visit_record or {}).get("last_modified_time", "--"),
            "recorder": recorder_name or "--",
            "department": (visit_record or {}).get("department", "--"),
            "sales_visit_records": [visit_record] if visit_record else [],
            "meeting_notes": meeting_notes,
            "risk_info": risk_info or "--",
            "dynamic_fields": dynamic_fields,
            "comment_page_url": build_visit_record_add_comment_page_url(record_id),
            "is_revised": is_revised,
            "revision_notice": revision_notice,
        }

    def _get_visit_record_template_id(
        self,
        recipient_type: str,
        platform: str,
        visit_type: str,
        form_type: Optional[str] = None,
    ) -> Optional[str]:
        """按接收者类型、平台、拜访类型与表单类型返回拜访记录卡片模板 ID，优先从站点配置读取。"""
        if platform not in (PLATFORM_FEISHU, PLATFORM_LARK, PLATFORM_DINGTALK):
            logger.warning("Unsupported platform: %s", platform)
            return None
        templates = self._get_visit_record_templates_config()
        platform_tpl = templates.get(platform) or {}
        is_recorder_card = recipient_type in ("recorder", "collaborative_participant")
        if visit_type != "form":
            return platform_tpl.get("link")
        if platform == PLATFORM_DINGTALK:
            key = "form_recorder" if is_recorder_card else "form_leader"
            return platform_tpl.get(key)
        if platform in (PLATFORM_FEISHU, PLATFORM_LARK):
            form_type = form_type or settings.CRM_VISIT_RECORD_FORM_TYPE.value
            prefix = "form_simple_" if form_type == "simple" else "form_complete_"
            key = prefix + ("recorder" if is_recorder_card else "leader")
            return platform_tpl.get(key)
        return None

    _VISIT_RECORD_RECIPIENT_TYPE_PRIORITY = {
        "recorder": 0,
        "leader": 1,
        "configured_cc": 2,
        "collaborative_participant": 3,
    }

    def _recap_card_for_role(
        self,
        role: Optional[str],
        *,
        recap_cards_by_view: Optional[Dict[str, RecapLiteCard]] = None,
        recap_card: Optional[RecapLiteCard] = None,
        is_group: bool = False,
    ) -> Optional[RecapLiteCard]:
        if recap_cards_by_view:
            # 抽取入口只挂在记录人卡上。纯协同人用销售复盘卡。
            # 同一人已是汇报上级时，收集阶段保留 leader，这里不会再走到销售卡。
            # 上级视角表现评价只进汇报上级个人卡。抄送和群仍用 leader 复盘卡。
            if role == "recorder" and "recorder" in recap_cards_by_view:
                return recap_cards_by_view["recorder"]
            if role == "leader" and not is_group and "leader_personal" in recap_cards_by_view:
                return recap_cards_by_view["leader_personal"]
            return recap_cards_by_view.get(recap_view_for_role(role, is_group=is_group))
        return recap_card

    def _recap_lite_send_payload(
        self,
        platform: str,
        recap_card: RecapLiteCard,
    ) -> Tuple[Any, str]:
        """按平台返回轻量复盘卡的消息体与 msg_type。"""
        if platform in (PLATFORM_FEISHU, PLATFORM_LARK):
            extra_sections = [recap_card.feishu_summary] if recap_card.feishu_summary else None
            return (
                self.build_feishu_markdown_card(
                    recap_card.feishu_body,
                    title=recap_card.title,
                    header_template=recap_card.header_template,
                    extra_sections=extra_sections,
                    footer=recap_card.feishu_action_links or None,
                    footer_text_size="normal",
                    footer_buttons=list(recap_card.feishu_extract_actions) or None,
                ),
                "interactive",
            )
        if platform == PLATFORM_WECOM:
            from app.services.visit_record_recap_card import (
                build_visit_recap_wecom_template_card,
            )

            return build_visit_recap_wecom_template_card(recap_card), "template_card"
        return recap_card.dingtalk_text, "text"

    def _visit_record_card_payload_for_recipient(
        self,
        recipient_type: str,
        platform: str,
        visit_type: str,
        form_type: Optional[str],
        base_template_vars: Dict[str, Any],
        policy: VisitRecordPushPolicy,
        recap_card: Optional[RecapLiteCard],
        recap_cards_by_view: Optional[Dict[str, RecapLiteCard]] = None,
        *,
        record_id: str = "",
        visit_record: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Any, str, Optional[str]]:
        """返回 (content, msg_type, error)。error 非空表示无法构建该角色的卡片。"""
        card = policy.recipient_card(recipient_type)
        lite_card = self._recap_card_for_role(
            recipient_type,
            recap_cards_by_view=recap_cards_by_view,
            recap_card=recap_card,
        )
        # 企微无飞书 legacy 模板：
        # - policy=recap_lite → 完整 lite 卡
        # - policy=legacy（或 lite 缺失）→ 精简卡：基础信息 + 跟进详情
        if platform == PLATFORM_WECOM:
            if card == CARD_RECAP_LITE and lite_card is not None:
                content, msg_type = self._recap_lite_send_payload(platform, lite_card)
                return content, msg_type, None
            recorder_name = None
            if isinstance(base_template_vars, dict):
                raw_recorder = base_template_vars.get("recorder")
                if raw_recorder and raw_recorder != "--":
                    recorder_name = str(raw_recorder)
            is_revised = bool(
                isinstance(base_template_vars, dict)
                and base_template_vars.get("is_revised")
            )
            basic = build_visit_basic_wecom_template_card(
                record_id or (visit_record or {}).get("record_id") or "",
                visit_record,
                recorder_name=recorder_name,
                is_revised=is_revised,
            )
            if basic:
                return basic, "template_card", None
            return (
                None,
                "template_card",
                "WeCom visit basic card requires record_id",
            )
        if card == CARD_RECAP_LITE and lite_card is not None:
            content, msg_type = self._recap_lite_send_payload(platform, lite_card)
            return content, msg_type, None
        if card == CARD_RECAP_LITE and lite_card is None:
            logger.warning(
                "Visit record recap_lite requested for %s on %s but card payload missing; fall back to legacy",
                recipient_type,
                platform,
            )
        template_id = self._get_visit_record_template_id(recipient_type, platform, visit_type, form_type)
        if not template_id:
            return None, "interactive", "No template available for platform"
        content = {
            "type": "template",
            "data": {"template_id": template_id, "template_variable": base_template_vars},
        }
        return content, "interactive", None

    def _send_visit_record_to_individual_recipients(
        self,
        recipients_by_platform: Dict[str, List[Dict[str, Any]]],
        base_template_vars: Dict[str, Any],
        visit_type: str,
        visit_record: Optional[Dict[str, Any]],
        *,
        record_id: str = "",
        policy: Optional[VisitRecordPushPolicy] = None,
        recap_card: Optional[RecapLiteCard] = None,
        recap_cards_by_view: Optional[Dict[str, RecapLiteCard]] = None,
        deliveries: Optional[DeliveryBatch] = None,
    ) -> Tuple[int, List[Dict[str, Any]]]:
        """向个人接收者发送拜访记录卡片，返回 (成功数, 失败列表)。"""
        if not recipients_by_platform:
            return 0, []
        policy = policy or DEFAULT_VISIT_RECORD_PUSH_POLICY
        platforms = [p for p in recipients_by_platform.keys() if p]
        platform_tokens = self._get_platform_tokens(platforms)
        success_count = 0
        failed_recipients: List[Dict[str, Any]] = []
        form_type = (visit_record or {}).get("form_type") if visit_record else None

        for platform, platform_recipients in recipients_by_platform.items():
            if not self._validate_platform_support(platform):
                for r in platform_recipients:
                    failed_record = self._create_failed_recipient_record(r, platform, f"Unsupported platform: {platform}")
                    failed_recipients.append(failed_record)
                    _record_failed_recipient(deliveries, r, platform, failed_record)
                continue
            if platform not in platform_tokens:
                for r in platform_recipients:
                    failed_record = self._create_failed_recipient_record(r, platform, "Failed to get token")
                    failed_recipients.append(failed_record)
                    _record_failed_recipient(deliveries, r, platform, failed_record)
                continue

            sorted_recipients = sorted(
                platform_recipients,
                key=lambda r: self._VISIT_RECORD_RECIPIENT_TYPE_PRIORITY.get(r.get("type"), 99),
            )
            sent_recipient_keys: set[tuple[str, str]] = set()
            for recipient in sorted_recipients:
                card_content, msg_type, payload_error = self._visit_record_card_payload_for_recipient(
                    recipient["type"],
                    platform,
                    visit_type,
                    form_type,
                    base_template_vars,
                    policy,
                    recap_card,
                    recap_cards_by_view,
                    record_id=record_id,
                    visit_record=visit_record,
                )
                if payload_error:
                    failed_record = self._create_failed_recipient_record(recipient, platform, payload_error)
                    failed_recipients.append(failed_record)
                    _record_failed_recipient(deliveries, recipient, platform, failed_record)
                    continue
                dedup_key = (platform, recipient["open_id"])
                if dedup_key in sent_recipient_keys:
                    logger.info(
                        "Skip duplicate visit record push to %s (%s) on %s, "
                        "higher-priority card already sent to open_id=%s",
                        recipient.get("name"),
                        recipient.get("type"),
                        platform,
                        recipient["open_id"],
                    )
                    if deliveries is not None:
                        deliveries.add_user(
                            recipient,
                            status=STATUS_SKIPPED,
                            platform=platform,
                            suppressed_by=SUPPRESSED_BY_DUPLICATE,
                        )
                    continue
                try:
                    self._send_message(
                        recipient["open_id"],
                        platform_tokens[platform],
                        card_content,
                        platform,
                        receive_id_type=recipient.get("receive_id_type", "open_id"),
                        msg_type=msg_type,
                        platform_tokens=platform_tokens,
                    )
                    sent_recipient_keys.add(dedup_key)
                    success_count += 1
                    if deliveries is not None:
                        deliveries.add_user(recipient, status=STATUS_SENT, platform=platform)
                    logger.info(
                        "Pushed visit record to %s (%s/%s) on %s",
                        recipient.get("name"),
                        recipient.get("type"),
                        policy.recipient_card(recipient.get("type")),
                        platform,
                    )
                except Exception as e:
                    failed_record = self._create_failed_recipient_record(recipient, platform, e)
                    if not failed_record.get("retryable", True):
                        logger.warning(
                            "Skip non-retryable visit record push to %s (%s) on %s: %s",
                            recipient.get("name"),
                            recipient.get("type"),
                            platform,
                            failed_record.get("error"),
                        )
                    else:
                        logger.error(
                            "Failed to push visit record to %s on %s: %s",
                            recipient.get("name"),
                            platform,
                            failed_record.get("error"),
                        )
                    failed_recipients.append(failed_record)
                    _record_failed_recipient(deliveries, recipient, platform, failed_record)

        return success_count, failed_recipients

    def _send_visit_record_to_review_groups(
        self,
        department_groups_review: List[Dict[str, Any]],
        base_template_vars: Dict[str, Any],
        visit_type: str,
        visit_record: Optional[Dict[str, Any]],
        *,
        record_id: str = "",
        policy: Optional[VisitRecordPushPolicy] = None,
        recap_card: Optional[RecapLiteCard] = None,
        recap_cards_by_view: Optional[Dict[str, RecapLiteCard]] = None,
        deliveries: Optional[DeliveryBatch] = None,
    ) -> None:
        """将上级/管理层卡片推送到部门 review 群。"""
        if not department_groups_review:
            return
        policy = policy or DEFAULT_VISIT_RECORD_PUSH_POLICY
        if not policy.group_enabled("review"):
            return
        lite_card = self._recap_card_for_role(
            "leader",
            recap_cards_by_view=recap_cards_by_view,
            recap_card=recap_card,
            is_group=True,
        )
        by_platform = defaultdict(list)
        for g in department_groups_review:
            p = g.get("platform")
            if p:
                by_platform[p].append(g)
        form_type = (visit_record or {}).get("form_type") if visit_record else None
        use_recap_lite = policy.group_card("review") == CARD_RECAP_LITE and lite_card is not None
        on_result = deliveries.group_reporter("review_group") if deliveries is not None else None
        for platform, group_chats in by_platform.items():
            if not self._validate_platform_support(platform):
                _report_groups(on_result, group_chats, f"Unsupported platform: {platform}")
                continue
            if platform == PLATFORM_WECOM:
                if use_recap_lite and lite_card is not None:
                    content, msg_type = self._recap_lite_send_payload(platform, lite_card)
                else:
                    recorder_name = None
                    raw_recorder = (base_template_vars or {}).get("recorder")
                    if raw_recorder and raw_recorder != "--":
                        recorder_name = str(raw_recorder)
                    content = build_visit_basic_wecom_template_card(
                        record_id
                        or str((visit_record or {}).get("record_id") or "")
                        or str((visit_record or {}).get("id") or ""),
                        visit_record,
                        recorder_name=recorder_name,
                        is_revised=bool((base_template_vars or {}).get("is_revised")),
                    )
                    msg_type = "template_card"
                    if not content:
                        logger.warning(
                            "Visit record review group: wecom basic card missing record_id"
                        )
                        _report_groups(on_result, group_chats, "missing record_id")
                        continue
                n = self._send_content_to_group_chats(
                    platform=platform,
                    group_chats=group_chats,
                    content=content,
                    msg_type=msg_type,
                    on_result=on_result,
                )
                if n:
                    logger.info(
                        "Visit record review group push: sent wecom card to %s groups",
                        n,
                    )
                continue
            if use_recap_lite:
                content, msg_type = self._recap_lite_send_payload(platform, lite_card)
                n = self._send_content_to_group_chats(
                    platform=platform,
                    group_chats=group_chats,
                    content=content,
                    msg_type=msg_type,
                    on_result=on_result,
                )
                if n:
                    logger.info("Visit record review group push: sent recap_lite card to %s groups on %s", n, platform)
                continue
            template_id = self._get_visit_record_template_id("leader", platform, visit_type, form_type)
            if template_id:
                n = self._send_card_to_group_chats(
                    platform=platform,
                    group_chats=group_chats,
                    template_id=template_id,
                    template_vars=base_template_vars,
                    msg_type="interactive",
                    on_result=on_result,
                )
                if n:
                    logger.info("Visit record review group push: sent leader card to %s groups on %s", n, platform)
            else:
                _report_groups(on_result, group_chats, "missing template_id")

    def _send_content_to_group_chats(
        self,
        platform: str,
        group_chats: List[Dict[str, Any]],
        content: Any,
        msg_type: str,
        *,
        on_result: Optional[Callable[[Dict[str, Any], Optional[str]], None]] = None,
    ) -> int:
        """向群列表发送已构建好的消息体。失败仅打日志。"""
        if not group_chats:
            return 0
        if not self._validate_platform_support(platform):
            logger.warning("_send_content_to_group_chats: unsupported platform %s", platform)
            _report_groups(on_result, group_chats, f"Unsupported platform: {platform}")
            return 0
        try:
            token = self._get_tenant_access_token(platform)
        except Exception as e:
            logger.warning("_send_content_to_group_chats: get token failed for %s: %s", platform, e)
            _report_groups(on_result, group_chats, f"Failed to get token: {e}")
            return 0
        platform_tokens = {platform: token}
        success = 0
        for group in group_chats:
            chat_id = group.get("chat_id")
            name = group.get("name") or chat_id or "group"
            if not chat_id:
                continue
            try:
                self._send_message(
                    chat_id,
                    platform_tokens[platform],
                    content,
                    platform,
                    receive_id_type="chat_id",
                    msg_type=msg_type,
                    platform_tokens=platform_tokens,
                )
                success += 1
                logger.info("Sent content to group %s on %s", name, platform)
                _report_groups(on_result, [group], None)
            except Exception as e:
                logger.warning("Failed to send content to group %s on %s: %s", name, platform, e)
                _report_groups(on_result, [group], str(e) or type(e).__name__)
        return success

    def _send_visit_record_to_brief_groups(
        self,
        department_groups_brief: List[Dict[str, Any]],
        recorder_name: Optional[str],
        visit_record: Optional[Dict[str, Any]],
        *,
        is_revised: bool = False,
        policy: Optional[VisitRecordPushPolicy] = None,
        recap_card: Optional[RecapLiteCard] = None,
        recap_cards_by_view: Optional[Dict[str, RecapLiteCard]] = None,
        deliveries: Optional[DeliveryBatch] = None,
    ) -> None:
        """向部门简报群发送拜访记录文本。"""
        if not department_groups_brief:
            return
        policy = policy or DEFAULT_VISIT_RECORD_PUSH_POLICY
        if not policy.group_enabled("brief"):
            return
        lite_card = self._recap_card_for_role(
            "leader",
            recap_cards_by_view=recap_cards_by_view,
            recap_card=recap_card,
            is_group=True,
        )
        by_platform = defaultdict(list)
        for g in department_groups_brief:
            p = g.get("platform")
            if p:
                by_platform[p].append(g)
        use_recap_lite = policy.group_card("brief") == CARD_RECAP_LITE and lite_card is not None
        message_text = None
        if not use_recap_lite:
            message_text = self._format_visit_record_group_message(
                recorder_name, visit_record, is_revised=is_revised
            )
        on_result = deliveries.group_reporter("brief_group") if deliveries is not None else None
        for platform, group_chats in by_platform.items():
            if not self._validate_platform_support(platform):
                _report_groups(on_result, group_chats, f"Unsupported platform: {platform}")
                continue
            if use_recap_lite:
                content, msg_type = self._recap_lite_send_payload(platform, lite_card)
                n = self._send_content_to_group_chats(
                    platform=platform,
                    group_chats=group_chats,
                    content=content,
                    msg_type=msg_type,
                    on_result=on_result,
                )
            else:
                n = self._send_text_to_group_chats(
                    platform=platform,
                    group_chats=group_chats,
                    text=message_text,
                    on_result=on_result,
                )
            if n:
                logger.info("Visit record group push: sent %s to %s groups on %s", "recap_lite" if use_recap_lite else "text", n, platform)

    # 发送拜访记录通知 - 实时推送给记录人、直属上级、部门负责人
    def _resolve_visit_record_via_pipeline(
        self,
        db_session: Session,
        record_id: str,
        visit_record: Dict[str, Any],
        deliveries: DeliveryBatch,
    ) -> Tuple[
        Dict[str, List[Dict[str, Any]]],
        List[Dict[str, Any]],
        List[Dict[str, Any]],
        VisitRecordPushPolicy,
    ]:
        """流水线解析拜访卡片的人和群；卡片按策略的呈现，换算成发送函数认的推送策略。"""
        from app.services.notification_pipeline import (
            add_suppressed,
            build_visit_subject,
            resolve_visit_audience,
        )
        from app.services.notification_policy_store import load_active_policy
        from app.services.notification_scene_catalog import SCENE_VISIT_RECORD

        active = load_active_policy(db_session, SCENE_VISIT_RECORD)
        subject = build_visit_subject(db_session, str(record_id or ""), visit_record or {})
        result = resolve_visit_audience(db_session, active, subject, variant=deliveries.variant)
        deliveries.policy_version = active.version
        deliveries.audience_id = active.audience_id
        deliveries.audience_version = active.audience_version
        add_suppressed(deliveries, result)
        review = [g for g in result.groups if g.get("role") == "review_group"]
        brief = [g for g in result.groups if g.get("role") == "brief_group"]
        return result.users_by_platform(), review, brief, _push_policy_from_presentation(active)

    def _resolve_visit_record_via_pipeline_or_none(
        self,
        db_session: Session,
        record_id: str,
        visit_record: Dict[str, Any],
        deliveries: DeliveryBatch,
    ):
        """流水线解析失败时退回现行路径，与公司类场景一致；卡片不因策略问题整张失败。"""
        try:
            with savepoint(db_session):
                return self._resolve_visit_record_via_pipeline(db_session, record_id, visit_record, deliveries)
        except Exception as exc:
            logger.error(
                "visit_record pipeline resolve failed, fall back to legacy record_id=%s: %s",
                record_id,
                exc,
                exc_info=True,
            )
            deliveries.rows.clear()
            deliveries.policy_version = deliveries.audience_id = deliveries.audience_version = None
            return None

    def _visit_record_pipeline_push_policy(self, db_session: Session) -> Optional[VisitRecordPushPolicy]:
        from app.services.notification_policy_store import load_active_policy
        from app.services.notification_scene_catalog import SCENE_VISIT_RECORD

        try:
            with savepoint(db_session):
                return _push_policy_from_presentation(load_active_policy(db_session, SCENE_VISIT_RECORD))
        except Exception as exc:
            logger.error("visit_record pipeline policy unavailable for retry, use legacy: %s", exc, exc_info=True)
            return None

    def _run_visit_record_shadow(
        self,
        db_session: Session,
        deliveries: DeliveryBatch,
        visit_record: Optional[Dict[str, Any]],
        policy: VisitRecordPushPolicy,
    ) -> None:
        from app.services.notification_pipeline import run_shadow

        run_shadow(
            db_session,
            deliveries,
            visit_record or {},
            legacy_presentation=lambda role: _legacy_visit_presentation(policy, role),
        )

    def send_visit_record_notification(
        self,
        db_session: Session,
        record_id: str,
        recorder_name: str = None,
        recorder_id: str = None,
        visit_record: Dict[str, Any] = None,
        visit_type: str = "form",
        meeting_notes: str = None,
        risk_info: str = None,
        is_revised: bool = False,
        *,
        recipients_by_platform_override: Optional[Dict[str, List[Dict[str, Any]]]] = None,
        skip_group_notifications: bool = False,
        total_recipients_count_override: Optional[int] = None,
        previously_failed_count: Optional[int] = None,
        trigger_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        发送拜访记录通知。
        支持通过 recorder_name 或 recorder_id 查找记录人；link 类型会包含会议纪要总结。
        recipients_by_platform_override：仅向指定接收者推送（用于 partial_pushed 定向重推）。
        trigger_key：发送记录的批次键，重推沿用原推送的值。
        """
        from app.services.notification_scene_catalog import SCENE_VISIT_RECORD, VARIANT_VISIT_CARD

        is_retry = recipients_by_platform_override is not None
        policy = load_visit_record_push_policy()
        deliveries = DeliveryBatch(
            scene=SCENE_VISIT_RECORD,
            variant=VARIANT_VISIT_CARD,
            entity_type=ENTITY_VISIT,
            entity_id=str(record_id or ""),
            trigger_key=trigger_key or visit_trigger_key(None),
        )
        suppressed: List[Dict[str, Any]] = []
        mode = get_cutover_mode(db_session, SCENE_VISIT_RECORD)
        # 重推沿用原批次的接收人，不再影子比对
        cutover = CUTOVER_LEGACY if is_retry else mode
        legacy_policy = policy
        # 模板变量准备会原地改写协同人等字段，影子要用发送前的记录
        shadow_record = copy.deepcopy(visit_record or {}) if cutover == CUTOVER_SHADOW else None
        resolved = None
        if cutover == CUTOVER_PIPELINE:
            resolved = self._resolve_visit_record_via_pipeline_or_none(
                db_session, record_id, visit_record, deliveries
            )
            if resolved is None:
                cutover = CUTOVER_LEGACY
        if is_retry:
            recipients_by_platform = recipients_by_platform_override or {}
            department_groups_review: List[Dict[str, Any]] = []
            department_groups_brief: List[Dict[str, Any]] = []
            if mode == CUTOVER_PIPELINE:
                # 原批次按生效策略发出，过滤角色和选卡也要按它，否则旧配置关掉的角色会被漏推
                policy = self._visit_record_pipeline_push_policy(db_session) or policy
        elif resolved is not None:
            recipients_by_platform, department_groups_review, department_groups_brief, policy = resolved
        else:
            recipients_by_platform, department_groups_review, department_groups_brief = (
                self._collect_visit_record_recipients_and_groups(
                    db_session,
                    recorder_name,
                    recorder_id,
                    visit_record,
                    policy=policy,
                    suppressed=suppressed,
                )
            )
        recipients_by_platform = filter_recipients_by_policy(recipients_by_platform, policy)
        for recipient in suppressed:
            if policy.recipient_enabled(recipient.get("type")):
                deliveries.add_user(
                    recipient,
                    status=STATUS_SKIPPED,
                    suppressed_by=SUPPRESSED_BY_REVIEW_GROUP,
                )
        if not policy.group_enabled("review"):
            department_groups_review = []
        if not policy.group_enabled("brief"):
            department_groups_brief = []
        recap_cards_by_view: Optional[Dict[str, RecapLiteCard]] = None
        if policy.uses_recap_lite():
            insights = load_visit_record_insights_by_view(db_session, record_id)
            extract_links = None
            if has_visit_recap_insight(insights):
                extract_links = (
                    load_visit_record_extract_response(db_session, record_id).get("card_links")
                    or []
                )
            sales_insight = insights.get(RECAP_VIEW_SALES)
            leader_insight = insights.get(RECAP_VIEW_LEADER)
            sales_performance = insights.get(PERFORMANCE_VIEW_SALES)
            leader_performance = insights.get(PERFORMANCE_VIEW_LEADER)
            sales_card = build_recap_lite_card(
                record_id,
                visit_record,
                recorder_name=recorder_name,
                is_revised=is_revised,
                insight=sales_insight,
                performance_insight=sales_performance,
            )
            leader_card = build_recap_lite_card(
                record_id,
                visit_record,
                recorder_name=recorder_name,
                is_revised=is_revised,
                insight=leader_insight,
            )
            recorder_card = (
                build_recap_lite_card(
                    record_id,
                    visit_record,
                    recorder_name=recorder_name,
                    is_revised=is_revised,
                    insight=sales_insight,
                    extract_links=extract_links,
                    performance_insight=sales_performance,
                )
                if extract_links is not None
                else sales_card
            )
            recap_cards_by_view = {
                RECAP_VIEW_SALES: sales_card,
                RECAP_VIEW_LEADER: leader_card,
                "recorder": recorder_card,
            }
            if performance_summary_text(leader_performance):
                recap_cards_by_view["leader_personal"] = build_recap_lite_card(
                    record_id,
                    visit_record,
                    recorder_name=recorder_name,
                    is_revised=is_revised,
                    insight=leader_insight,
                    performance_insight=leader_performance,
                )
        base_template_vars = self._prepare_visit_record_template_vars(
            record_id,
            recorder_name,
            visit_record,
            meeting_notes,
            risk_info,
            is_revised=is_revised,
        )

        if not recipients_by_platform and not department_groups_review and not department_groups_brief:
            logger.warning(
                "No recipients and no department groups for recorder: name=%s, id=%s retry=%s",
                recorder_name, recorder_id, is_retry,
            )
            if cutover == CUTOVER_PIPELINE and deliveries.rows:
                deliveries.save(db_session)
            if cutover == CUTOVER_SHADOW:
                self._run_visit_record_shadow(db_session, deliveries, shadow_record, legacy_policy)
            return {
                "success": False,
                "message": "No recipients found",
                "recipients_count": 0,
                "success_count": 0,
                "failed_recipients": [],
                "card_push_status": resolve_card_push_status_from_notification_result(
                    success_count=0,
                    recipients_count=0,
                ),
            }

        total_success_count, total_failed_recipients = self._send_visit_record_to_individual_recipients(
            recipients_by_platform,
            base_template_vars,
            visit_type,
            visit_record,
            record_id=record_id,
            policy=policy,
            recap_cards_by_view=recap_cards_by_view,
            deliveries=deliveries,
        )
        if not skip_group_notifications:
            self._send_visit_record_to_review_groups(
                department_groups_review,
                base_template_vars,
                visit_type,
                visit_record,
                record_id=record_id,
                policy=policy,
                recap_cards_by_view=recap_cards_by_view,
                deliveries=deliveries,
            )
            self._send_visit_record_to_brief_groups(
                department_groups_brief,
                recorder_name,
                visit_record,
                is_revised=is_revised,
                policy=policy,
                recap_cards_by_view=recap_cards_by_view,
                deliveries=deliveries,
            )
        deliveries.save(db_session)
        if cutover == CUTOVER_SHADOW:
            self._run_visit_record_shadow(db_session, deliveries, shadow_record, legacy_policy)

        platforms_used = [str(p) for p in recipients_by_platform.keys() if p]
        retry_recipient_count = sum(len(rs) for rs in recipients_by_platform.values())
        if is_retry and total_recipients_count_override is not None:
            total_recipients_count = total_recipients_count_override
            prev_failed = (
                previously_failed_count
                if previously_failed_count is not None
                else retry_recipient_count
            )
            merged_success_count = max(
                0, total_recipients_count - prev_failed
            ) + total_success_count
            card_push_status = resolve_card_push_status_after_retry(
                total_recipients=total_recipients_count,
                previously_failed_count=prev_failed,
                retry_success_count=total_success_count,
                retry_failed_recipients=total_failed_recipients,
            )
        else:
            total_recipients_count = sum(len(rs) for rs in recipients_by_platform.values())
            merged_success_count = total_success_count
            card_push_status = resolve_card_push_status_from_notification_result(
                success_count=total_success_count,
                recipients_count=total_recipients_count,
                failed_recipients=total_failed_recipients,
            )
        retryable_failed, skipped_recipients = split_failed_recipients_by_retryable(
            total_failed_recipients
        )
        result = {
            "success": merged_success_count > 0,
            "message": (
                f"Retried {total_success_count}/{retry_recipient_count} "
                f"failed recipients; overall {merged_success_count}/{total_recipients_count}"
                if is_retry
                else f"Pushed to {total_success_count}/{total_recipients_count} recipients across platforms: {', '.join(platforms_used)}"
            ),
            "recipients_count": total_recipients_count,
            "success_count": merged_success_count,
            "platforms_used": platforms_used,
            "failed_recipients": retryable_failed,
            "skipped_recipients": skipped_recipients,
            "card_push_status": card_push_status,
            "is_retry": is_retry,
        }
        logger.info("Visit record notification result: %s", result)
        return result

    def send_sales_daily_report_notification(
        self,
        db_session: Session,
        daily_report_data: Dict[str, Any]
    ) -> Dict[str, Any]:
        """发送CRM销售个人日报飞书卡片通知"""
        
        recorder_id = daily_report_data.get("recorder_id")
        recorder_name = daily_report_data.get("recorder")
        if not recorder_name:
            logger.warning("Daily report data missing recorder name")
            return {
                "success": False,
                "message": "Missing recorder name in daily report data",
                "recipients_count": 0,
                "success_count": 0
            }
        
        # 从日报数据中提取部门信息
        department_name = daily_report_data.get("department_name")

        from app.services.notification_delivery_preference import filter_opted_out_recipients
        from app.services.notification_personal import PersonalRun
        from app.services.notification_registry import ROLE_SELF
        from app.services.notification_scene_catalog import SCENE_SALES_DAILY, VARIANT_KPI_CARD

        scene_run, skipped = self._start_company_kpi_run(
            db_session, SCENE_SALES_DAILY, daily_report_data.get("report_date")
        )
        if skipped:
            logger.info("Skip sales daily report push: kpi_card disabled")
            return skipped

        # 先取未经权限筛的本人：现行模式按个人日报接收权限判断，流水线按生效受众判断
        owners = self.get_recipients_for_sales_daily_report(
            db_session=db_session,
            recorder_name=recorder_name,
            recorder_id=recorder_id,
            department_name=department_name,
            required_permission=None,
        )
        owner = owners[0] if owners else None
        run = PersonalRun.for_owner(
            scene_run, str((owner or {}).get("user_id") or ""), role=ROLE_SELF
        )
        recipient, _reason = run.resolve(
            owner,
            legacy_admits=lambda r: bool(
                self._filter_recipients_by_receive_permission(
                    db_session, [r], PERM_DAILY_REPORT_PERSONAL_RECEIVE, report_kind="sales daily report"
                )
            ),
            legacy_opt_out=lambda items: filter_opted_out_recipients(
                db_session,
                items,
                scene=SCENE_SALES_DAILY,
                variant=VARIANT_KPI_CARD,
                department_ids=[""],
            ),
        )
        recipients = [recipient] if recipient else []

        if not recipients:
            if owner is not None:
                run.finish([])
            logger.warning(f"No recipients found for sales daily report of {recorder_name}")
            return {
                "success": False,
                "message": f"No recipients found for sales daily report of {recorder_name}",
                "recipients_count": 0,
                "success_count": 0
            }
        
        template_vars = self._convert_daily_report_data_for_feishu(db_session, daily_report_data)
        template_id_by_platform = self._get_template_id_by_platform("sales_daily_report")
        recipients_by_platform = self._group_recipients_by_platform(recipients)
        result = self._send_notifications_by_platform(
            recipients_by_platform=recipients_by_platform,
            template_id_by_platform=template_id_by_platform,
            template_vars=template_vars,
            notification_type="sales daily report"
        )
        run.finish(recipients, result.get("failed_recipients") or [])
        return result
    
    def get_recipients_for_department_report_from_profile(
        self,
        db_session: Session,
        department_name: str
    ) -> List[Dict[str, Any]]:
        """获取部门日报/周报推送的接收者 - 从profile中获取部门负责人"""
        recipients = []
        
        # 查找部门负责人
        dept_manager = user_profile_repo.get_department_manager(
            db_session, department_name
        )
        
        if dept_manager:
            oauth_account = dept_manager.oauth_user
            receive_id = oauth_push_receive_id(oauth_account)
            platform = getattr(oauth_account, "provider", None) if oauth_account else None
            if receive_id and platform and self._validate_platform_support(platform):
                recipient = {
                    "open_id": receive_id,
                    "name": dept_manager.name or dept_manager.direct_manager_name,
                    "type": "department_manager",
                    "department": department_name,
                    "receive_id_type": "open_id",
                    "platform": platform,
                }
                if dept_manager.user_id:
                    recipient["user_id"] = str(dept_manager.user_id)
                recipients.append(recipient)
                logger.info(
                    "Found department manager for %s on %s: %s",
                    department_name,
                    platform,
                    dept_manager.name,
                )
            else:
                logger.warning(
                    "Department manager %s has no deliverable push id on %s",
                    dept_manager.name,
                    platform or "unknown",
                )
        else:
            logger.warning(f"No department manager found for department: {department_name}")
        
        return recipients

    def resolve_department_report_recipients(
        self,
        db_session: Session,
        department_name: str,
        recipients: Optional[List[Dict[str, Any]]] = None,
    ) -> List[Dict[str, Any]]:
        """部门日/周报个人资格：调用方传入优先，否则 OAuth 部门负责人，再回退档案负责人。"""
        if recipients:
            return self._collapse_personal_recipients(db_session, recipients)
        try:
            oauth_map = oauth_client.get_departments_with_leaders() or {}
            oauth_recipients = oauth_map.get(department_name)
            if oauth_recipients:
                return self._collapse_personal_recipients(db_session, oauth_recipients)
        except Exception as exc:
            logger.warning(
                "OAuth departments/leaders failed for %s, fallback to profile: %s",
                department_name,
                exc,
            )
        return self.get_recipients_for_department_report_from_profile(
            db_session, department_name
        )

    def _collapse_personal_recipients(
        self,
        db_session: Session,
        recipients: Iterable[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """一人多平台只发最新绑定的平台。"""
        return collapse_to_latest_platform(
            db_session,
            recipients,
            is_supported=self._validate_platform_support,
        )

    def recipients_from_user_ids(
        self,
        db_session: Session,
        user_ids: List[str],
        *,
        recipient_type: str = "variant_override",
    ) -> List[Dict[str, Any]]:
        """按 user_id 解析可推送个人（覆盖资格集）。"""
        uuids: List[UUID] = []
        seen: set[str] = set()
        ordered: List[str] = []
        for raw in user_ids or []:
            uid = str(raw or "").strip()
            if not uid or uid in seen:
                continue
            seen.add(uid)
            ordered.append(uid)
            try:
                uuids.append(UUID(uid))
            except (TypeError, ValueError):
                continue
        profiles = user_profile_repo.get_by_user_ids(db_session, uuids)
        by_uid = {str(p.user_id): p for p in profiles if p.user_id}
        out: List[Dict[str, Any]] = []
        for uid in ordered:
            profile = by_uid.get(uid)
            if not profile:
                continue
            oauth_account = select_latest_oauth_account(list(profile.oauth_users or []))
            receive_id = oauth_push_receive_id(oauth_account)
            if not oauth_account or not receive_id or not oauth_account.provider:
                continue
            if not self._validate_platform_support(oauth_account.provider):
                continue
            out.append(
                {
                    "open_id": receive_id,
                    "name": profile.name or "Unknown",
                    "type": recipient_type,
                    "department": profile.department,
                    "receive_id_type": "open_id",
                    "platform": oauth_account.provider,
                    "user_id": uid,
                    "userId": uid,
                }
            )
        return out

    def _send_report_to_department_review_groups_or_recipients(
        self,
        db_session: Session,
        department_name: str,
        recipients: Optional[List[Dict[str, Any]]],
        template_id_by_platform: Dict[str, str],
        template_vars: Dict[str, Any],
        notification_type: str,
        report_kind: str = "department report",
        *,
        groups: Optional[List[Dict[str, Any]]] = None,
        on_group: Optional[Callable[[Dict[str, Any], Optional[str]], None]] = None,
    ) -> Dict[str, Any]:
        """
        部门类报告推送：优先 department_review 群；有群则只打群（飞书/钉钉/企微同一规则），
        未配置群才推个人。notification_type 用于日志；report_kind 用于无接收人文案。

        调用方传了 groups 表示受众已解析好（含“有群只发群”），群和个人都照发。
        """
        recipients, groups = self._department_report_destinations(db_session, department_name, recipients, groups)
        if not recipients and not groups:
            return self._no_department_report_recipients(department_name, report_kind)
        group_result = None
        if groups:
            by_platform = defaultdict(list)
            for g in groups:
                p = g.get("platform")
                if p:
                    by_platform[p].append(g)
            success_count = 0
            for platform, group_chats in by_platform.items():
                if not self._validate_platform_support(platform):
                    continue
                template_id = template_id_by_platform.get(platform) or ""
                # 企微群：无飞书 template_id 也可发 KPI 精简卡
                if platform == PLATFORM_WECOM or template_id:
                    n = self._send_card_to_group_chats(
                        platform=platform,
                        group_chats=group_chats,
                        template_id=template_id,
                        template_vars=template_vars,
                        msg_type="interactive",
                        notification_type=notification_type,
                        on_result=on_group,
                    )
                    success_count += n
            group_result = self._department_group_result(success_count, report_kind)
        if not recipients:
            return group_result
        recipients_by_platform = self._group_recipients_by_platform(recipients)
        user_result = self._send_notifications_by_platform(
            recipients_by_platform=recipients_by_platform,
            template_id_by_platform=template_id_by_platform,
            template_vars=template_vars,
            notification_type=notification_type,
        )
        return self._merge_department_results(group_result, user_result)

    def _department_report_destinations(
        self,
        db_session: Session,
        department_name: str,
        recipients: Optional[List[Dict[str, Any]]],
        groups: Optional[List[Dict[str, Any]]],
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        if groups is not None:
            return list(recipients or []), list(groups)
        found = self._department_review_report_groups(db_session, department_name)
        return ([] if found else list(recipients or [])), found

    def _department_review_report_groups(self, db_session: Session, department_name: str) -> List[Dict[str, Any]]:
        return self._get_group_chats_by_department(
            department_id=None,
            department_name=department_name,
            notification_type="department_review",
            db_session=db_session,
            review_scope="report",
        )

    @staticmethod
    def _no_department_report_recipients(department_name: str, report_kind: str) -> Dict[str, Any]:
        logger.warning("No recipients and no review group for %s of %s", report_kind, department_name)
        return {
            "success": False,
            "message": f"No recipients found for {report_kind} of {department_name}",
            "recipients_count": 0,
            "success_count": 0,
        }

    @staticmethod
    def _department_group_result(success_count: int, report_kind: str, *, text: bool = False) -> Dict[str, Any]:
        what = f"{report_kind} text" if text else report_kind
        return {
            "success": success_count > 0,
            "message": (
                f"Pushed {what} to {success_count} review group(s)"
                if success_count
                else "No review groups sent"
            ),
            "recipients_count": success_count,
            "success_count": success_count,
        }

    @staticmethod
    def _merge_department_results(
        group_result: Optional[Dict[str, Any]], user_result: Dict[str, Any]
    ) -> Dict[str, Any]:
        if group_result is None:
            return user_result
        success_count = int(group_result.get("success_count") or 0) + int(user_result.get("success_count") or 0)
        return {
            **user_result,
            "success": success_count > 0,
            "message": f"{group_result.get('message')}; {user_result.get('message')}",
            "recipients_count": int(group_result.get("recipients_count") or 0)
            + int(user_result.get("recipients_count") or 0),
            "success_count": success_count,
        }

    @staticmethod
    def _format_empty_daily_report_text(
        *,
        report_date: Any,
        department_name: Optional[str] = None,
        summary_missing: bool = False,
    ) -> str:
        """部门/公司日报短文本：无跟进 vs 汇总表无记录（任务未写入）。"""
        if hasattr(report_date, "isoformat"):
            date_str = report_date.isoformat()
        else:
            date_str = str(report_date or "").strip() or "--"
        if summary_missing:
            suffix = "未查询到当日统计数据，可能是统计任务延迟或异常。"
        else:
            suffix = "当日无跟进记录。"
        if department_name:
            return f"【部门日报】{department_name}（{date_str}）：{suffix}"
        return f"【公司日报】（{date_str}）：{suffix}"

    @staticmethod
    def _format_report_date_value(value: Any) -> str:
        if hasattr(value, "isoformat"):
            try:
                return value.isoformat()
            except Exception:
                return str(value).strip()
        return str(value or "").strip()

    @staticmethod
    def _format_ungenerated_weekly_report_text(
        *,
        start_date: Any = None,
        end_date: Any = None,
        department_name: Optional[str] = None,
    ) -> str:
        """部门/公司周报短文本：Aldebaran has_data=false（本周未生成 KPI）。"""
        start = PlatformNotificationService._format_report_date_value(start_date)
        end = PlatformNotificationService._format_report_date_value(end_date)
        if start and end:
            period = f"{start} ~ {end}"
        else:
            period = start or end or "--"
        if department_name:
            return f"【部门周报】{department_name}（{period}）：未查询到周报数据，可能是任务延迟或异常。"
        return f"【公司周报】（{period}）：未查询到周报数据，可能是任务延迟或异常。"

    def _send_report_text_to_department_review_groups_or_recipients(
        self,
        db_session: Session,
        department_name: str,
        recipients: Optional[List[Dict[str, Any]]],
        message_text: str,
        report_kind: str = "department daily report",
        *,
        groups: Optional[List[Dict[str, Any]]] = None,
        on_group: Optional[Callable[[Dict[str, Any], Optional[str]], None]] = None,
    ) -> Dict[str, Any]:
        """
        部门类报告文本推送：与卡片同一规则——有 review 群只打群（各渠道一致），否则个人。
        调用方传了 groups 表示受众已解析好，群和个人都照发。
        """
        recipients, groups = self._department_report_destinations(db_session, department_name, recipients, groups)
        if not recipients and not groups:
            return self._no_department_report_recipients(department_name, report_kind)
        group_result = None
        if groups:
            by_platform = defaultdict(list)
            for g in groups:
                p = g.get("platform")
                if p:
                    by_platform[p].append(g)
            success_count = 0
            for platform, group_chats in by_platform.items():
                if not self._validate_platform_support(platform):
                    continue
                n = self._send_text_to_group_chats(
                    platform=platform,
                    group_chats=group_chats,
                    text=message_text,
                    on_result=on_group,
                )
                success_count += n
            group_result = self._department_group_result(success_count, report_kind, text=True)
        if not recipients:
            return group_result
        user_result = self.send_text_notification_to_recipients(
            recipients=recipients,
            message_text=message_text,
            notification_type=f"{report_kind} empty text",
        )
        return self._merge_department_results(group_result, user_result)

    def send_department_daily_report_notification(
        self,
        db_session: Session,
        department_report_data: Dict[str, Any],
        recipients: Optional[List[Dict[str, Any]]] = None
    ) -> Dict[str, Any]:
        """发送部门日报通知：有跟进发卡片；有汇总记录但全 0 发无跟进短文本；无汇总记录发任务未写入短文本。"""
        from app.services.crm_statistics_service import CRMStatisticsService

        department_name = department_report_data.get("department_name")
        if not department_name:
            logger.warning("Department report data missing department name")
            return {
                "success": False,
                "message": "Missing department name in department report data",
                "recipients_count": 0,
                "success_count": 0
            }
        from app.services.notification_scene_catalog import SCENE_DEPARTMENT_DAILY

        run, skipped = self._start_department_kpi_run(
            db_session, SCENE_DEPARTMENT_DAILY, department_name, recipients, department_report_data.get("report_date")
        )
        if skipped:
            logger.info("Skip department daily report push: kpi_card disabled")
            return skipped

        recipients, groups = self._department_kpi_audience(
            db_session, run, PERM_DAILY_REPORT_TEAM_RECEIVE, "department daily report"
        )
        if not CRMStatisticsService.daily_report_has_follow_up(department_report_data):
            summary_missing = CRMStatisticsService.daily_report_summary_missing(department_report_data)
            message_text = self._format_empty_daily_report_text(
                report_date=department_report_data.get("report_date"),
                department_name=department_name,
                summary_missing=summary_missing,
            )
            logger.info(
                "Department daily report sending text instead of card: %s reason=%s",
                department_name,
                "summary_missing" if summary_missing else "no_follow_up",
            )
            result = self._send_report_text_to_department_review_groups_or_recipients(
                db_session=db_session,
                department_name=department_name,
                recipients=recipients,
                message_text=message_text,
                report_kind="department daily report",
                groups=groups,
                on_group=run.on_group,
            )
            run.finish(recipients, result.get("failed_recipients") or [], groups=groups)
            return result
        template_vars = self._convert_daily_report_data_for_feishu(db_session, department_report_data)
        if "report_date" in template_vars and hasattr(template_vars["report_date"], "isoformat"):
            template_vars["report_date"] = template_vars["report_date"].isoformat()
        template_id_by_platform = self._get_template_id_by_platform("department_daily_report")
        result = self._send_report_to_department_review_groups_or_recipients(
            db_session=db_session,
            department_name=department_name,
            recipients=recipients,
            template_id_by_platform=template_id_by_platform,
            template_vars=template_vars,
            notification_type="department report",
            report_kind="department daily report",
            groups=groups,
            on_group=run.on_group,
        )
        run.finish(recipients, result.get("failed_recipients") or [], groups=groups)
        return result

    def _start_department_kpi_run(
        self,
        db_session: Session,
        scene: str,
        department_name: str,
        leaders: Optional[List[Dict[str, Any]]],
        trigger: Any,
    ):
        """部门 kpi_card：变体开关在流水线模式读生效策略。返回 (run, 跳过结果)。"""
        from app.services.notification_department import DepartmentRun, DepartmentSubject
        from app.services.notification_scene_catalog import VARIANT_KPI_CARD
        from app.services.report_push_policy import kpi_card_disabled_result, skip_kpi_card_result

        subject = DepartmentSubject(
            department_name=department_name,
            group_department_id=None,
            opt_out_department_ids=department_mirror_repo.get_department_ids_by_name(db_session, department_name),
            leaders=leaders,
        )
        run = DepartmentRun.for_department(db_session, scene, VARIANT_KPI_CARD, _iso_text(trigger), subject)
        skipped = skip_kpi_card_result(scene)
        if run.uses_pipeline:
            skipped = None if run.variant_enabled(skipped is None) else kpi_card_disabled_result()
        return run, skipped

    def _department_kpi_audience(self, db_session: Session, run, permission: str, report_kind: str):
        """返回 (个人, 群)。个人负责人需过 team receive 资格；department_review 群不校验。"""
        from app.services.notification_delivery_preference import filter_opted_out_recipients

        subject = run.subject
        return run.resolve(
            lambda: self._filter_recipients_by_receive_permission(
                db_session,
                self.resolve_department_report_recipients(db_session, subject.department_name, subject.leaders),
                permission,
                report_kind=report_kind,
            ),
            lambda: self._department_review_report_groups(db_session, subject.department_name),
            lambda items: filter_opted_out_recipients(
                db_session,
                items,
                scene=run.scene,
                variant=run.variant,
                department_ids=subject.opt_out_department_ids,
            ),
        )
    
    def get_recipients_for_company_daily_report(self, db_session: Session) -> List[Dict[str, Any]]:
        """
        获取公司日报推送的接收者
        
        规则：
        - 调用 OAuth 权限服务，查询拥有
          permission = notification:daily_report_company:receive
          的用户作为接收人
        """
        return self.company_permission_recipients(db_session, PERM_DAILY_REPORT_COMPANY_RECEIVE)

    def company_permission_recipients(self, db_session: Session, permission: str) -> List[Dict[str, Any]]:
        """公司级报告：持有 permission 的用户，去掉没账号或平台不支持的，同一人只留一个账号。"""
        recipient_type, department = _COMPANY_PERMISSION_RECIPIENT.get(
            permission, ("permission_recipient", None)
        )
        recipients: List[Dict[str, Any]] = []
        for user in self._get_card_permission_receivers(permission=permission):
            platform = user.get("platform")
            open_id = user.get("open_id")
            name = user.get("name") or "Unknown"

            if not platform or not open_id:
                logger.warning(f"Skip {permission} card-permission user without platform/open_id: {user}")
                continue

            if not self._validate_platform_support(platform):
                logger.warning(f"{permission} user platform {platform} not supported, skipping")
                continue

            uid = str(user.get("userId") or user.get("user_id") or "").strip()
            recipient = {
                "open_id": open_id,
                "name": name,
                "type": recipient_type,
                "receive_id_type": "open_id",
                "platform": platform,
                "userId": uid,
                "user_id": uid,
            }
            if department:
                recipient["department"] = department
            recipients.append(recipient)
            logger.info(f"Added {permission} recipient from card-permission: {name} on {platform}")

        if not recipients:
            logger.warning(f'No recipients found via card-permission (permission="{permission}")')

        return self._collapse_personal_recipients(db_session, recipients)

    def get_recipients_for_company_highlights(self, db_session: Session) -> List[Dict[str, Any]]:
        """公司今日重点：优先策略名单；没配名单时走公司日报接收人。"""
        from app.services.notification_scene_catalog import (
            SCENE_COMPANY_HIGHLIGHTS,
            VARIANT_TODAY_HIGHLIGHTS,
        )
        from app.services.report_push_policy import load_report_push_policy

        user_ids = load_report_push_policy().override_user_ids(
            SCENE_COMPANY_HIGHLIGHTS, VARIANT_TODAY_HIGHLIGHTS
        )
        if user_ids:
            return self.recipients_from_user_ids(
                db_session, user_ids, recipient_type="named_recipient"
            )
        return self.get_recipients_for_company_daily_report(db_session)
    
    def send_company_daily_report_notification(
        self,
        db_session: Session,
        company_report_data: Dict[str, Any]
    ) -> Dict[str, Any]:
        """发送公司日报通知：有跟进发卡片；有汇总记录但全 0 发无跟进短文本；无汇总记录发任务未写入短文本。"""
        from app.services.crm_statistics_service import CRMStatisticsService
        
        from app.services.notification_scene_catalog import SCENE_COMPANY_DAILY, VARIANT_KPI_CARD
        from app.services.notification_registry import PATH_CARD, PATH_EMPTY_TEXT

        run, skipped = self._start_company_kpi_run(
            db_session, SCENE_COMPANY_DAILY, company_report_data.get("report_date")
        )
        if skipped:
            logger.info("Skip company daily report push: kpi_card disabled")
            return skipped

        recipients = self._company_kpi_recipients(
            db_session, run, lambda: self.get_recipients_for_company_daily_report(db_session)
        )

        if not recipients:
            run.finish([])
            logger.warning(f"No recipients found for company daily report")
            return {
                "success": False,
                "message": f"No recipients found for company daily report",
                "recipients_count": 0,
                "success_count": 0,
                "operator_user_id": None,
            }

        first = recipients[0] if recipients else None
        operator_user_id = (
            (first.get("userId") or first.get("user_id") or None)
            if isinstance(first, dict)
            else None
        )

        if not CRMStatisticsService.daily_report_has_follow_up(company_report_data):
            summary_missing = CRMStatisticsService.daily_report_summary_missing(company_report_data)
            message_text = self._format_empty_daily_report_text(
                report_date=company_report_data.get("report_date"),
                summary_missing=summary_missing,
            )
            logger.info(
                "Company daily report sending text instead of card: reason=%s",
                "summary_missing" if summary_missing else "no_follow_up",
            )
            result = self.send_text_notification_to_recipients(
                recipients=recipients,
                message_text=message_text,
                notification_type="company daily report empty text",
                **_text_bypass_kwargs(SCENE_COMPANY_DAILY, VARIANT_KPI_CARD, PATH_EMPTY_TEXT),
            )
            run.finish(recipients, result.get("failed_recipients") or [])
            result["operator_user_id"] = operator_user_id
            return result
        
        template_vars = self._convert_daily_report_data_for_feishu(db_session, company_report_data)
        if "report_date" in template_vars and hasattr(template_vars["report_date"], "isoformat"):
            template_vars["report_date"] = template_vars["report_date"].isoformat()
        template_id_by_platform = self._get_template_id_by_platform("company_daily_report")
        recipients_by_platform = self._group_recipients_by_platform(recipients)
        result = self._send_notifications_by_platform(
            recipients_by_platform=recipients_by_platform,
            template_id_by_platform=template_id_by_platform,
            template_vars=template_vars,
            notification_type="company daily report",
            **_card_bypass_kwargs(SCENE_COMPANY_DAILY, VARIANT_KPI_CARD, PATH_CARD),
        )
        run.finish(recipients, result.get("failed_recipients") or [])
        result["operator_user_id"] = operator_user_id
        return result

    def _start_company_kpi_run(self, db_session: Session, scene: str, trigger: Any):
        """kpi_card 的变体开关：流水线模式读生效策略，否则读现行配置。返回 (run, 跳过结果)。"""
        from app.services.notification_company import CompanyRun
        from app.services.notification_scene_catalog import VARIANT_KPI_CARD
        from app.services.report_push_policy import kpi_card_disabled_result, skip_kpi_card_result

        run = CompanyRun.start(db_session, scene, VARIANT_KPI_CARD, _iso_text(trigger))
        skipped = skip_kpi_card_result(scene)
        if run.uses_pipeline:
            skipped = None if run.variant_enabled(skipped is None) else kpi_card_disabled_result()
        return run, skipped

    def _company_kpi_recipients(self, db_session: Session, run, legacy) -> List[Dict[str, Any]]:
        from app.services.notification_delivery_preference import filter_opted_out_recipients

        recipients = run.recipients(legacy) or []
        return run.filter_preference(
            recipients,
            lambda items: filter_opted_out_recipients(
                db_session, items, scene=run.scene, variant=run.variant, department_ids=[""]
            ),
        )
    
    def send_weekly_report_notification(
        self,
        db_session: Session,
        department_report_data: Dict[str, Any],
        recipients: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """发送部门周报：has_data 发卡片；未生成发短文本。"""
        from app.services.crm_statistics_service import CRMStatisticsService

        department_name = department_report_data.get("department_name")
        if not department_name:
            logger.warning("Department weekly report data missing department name")
            return {
                "success": False,
                "message": "Missing department name in department weekly report data",
                "recipients_count": 0,
                "success_count": 0
            }
        from app.services.notification_scene_catalog import SCENE_DEPARTMENT_WEEKLY

        run, skipped = self._start_department_kpi_run(
            db_session, SCENE_DEPARTMENT_WEEKLY, department_name, recipients, department_report_data.get("end_date")
        )
        if skipped:
            logger.info("Skip department weekly report push: kpi_card disabled")
            return skipped

        recipients, groups = self._department_kpi_audience(
            db_session, run, PERM_WEEKLY_REPORT_TEAM_RECEIVE, "department weekly report"
        )
        if not CRMStatisticsService.weekly_report_has_data(department_report_data):
            message_text = self._format_ungenerated_weekly_report_text(
                start_date=department_report_data.get("start_date"),
                end_date=department_report_data.get("end_date"),
                department_name=department_name,
            )
            logger.info(
                "Department weekly report sending text instead of card: %s reason=not_generated",
                department_name,
            )
            result = self._send_report_text_to_department_review_groups_or_recipients(
                db_session=db_session,
                department_name=department_name,
                recipients=recipients,
                message_text=message_text,
                report_kind="department weekly report",
                groups=groups,
                on_group=run.on_group,
            )
            run.finish(recipients, result.get("failed_recipients") or [], groups=groups)
            return result
        template_vars = self._convert_weekly_report_data_for_feishu(db_session, department_report_data)
        template_id_by_platform = self._get_template_id_by_platform("department_weekly_report")
        result = self._send_report_to_department_review_groups_or_recipients(
            db_session=db_session,
            department_name=department_name,
            recipients=recipients,
            template_id_by_platform=template_id_by_platform,
            template_vars=template_vars,
            notification_type="weekly report",
            report_kind="department weekly report",
            groups=groups,
            on_group=run.on_group,
        )
        run.finish(recipients, result.get("failed_recipients") or [], groups=groups)
        return result
    
    def get_recipients_for_company_weekly_report(
        self,
        db_session: Session
    ) -> List[Dict[str, Any]]:
        """
        获取公司周报推送的接收者

        规则：
        - 调用 OAuth 权限服务，查询拥有
          permission = notification:weekly_report_company:receive
          的用户作为接收人
        """
        return self.company_permission_recipients(db_session, PERM_WEEKLY_REPORT_COMPANY_RECEIVE)
    
    def send_company_weekly_report_notification(
        self,
        db_session: Session,
        company_weekly_report_data: Dict[str, Any]
    ) -> Dict[str, Any]:
        """发送公司周报：has_data 发卡片；未生成发短文本。"""
        from app.services.crm_statistics_service import CRMStatisticsService

        from app.services.notification_scene_catalog import SCENE_COMPANY_WEEKLY, VARIANT_KPI_CARD
        from app.services.notification_registry import PATH_CARD, PATH_EMPTY_TEXT

        run, skipped = self._start_company_kpi_run(
            db_session, SCENE_COMPANY_WEEKLY, company_weekly_report_data.get("end_date")
        )
        if skipped:
            logger.info("Skip company weekly report push: kpi_card disabled")
            return skipped

        all_recipients = self._company_kpi_recipients(
            db_session, run, lambda: self.get_recipients_for_company_weekly_report(db_session)
        )

        if not all_recipients:
            run.finish([])
            logger.warning(f"No recipients found for company weekly report")
            return {
                "success": False,
                "message": f"No recipients found for company weekly report",
                "recipients_count": 0,
                "success_count": 0
            }

        if not CRMStatisticsService.weekly_report_has_data(company_weekly_report_data):
            message_text = self._format_ungenerated_weekly_report_text(
                start_date=company_weekly_report_data.get("start_date"),
                end_date=company_weekly_report_data.get("end_date"),
            )
            logger.info("Company weekly report sending text instead of card: reason=not_generated")
            result = self.send_text_notification_to_recipients(
                recipients=all_recipients,
                message_text=message_text,
                notification_type="company weekly report empty text",
                **_text_bypass_kwargs(SCENE_COMPANY_WEEKLY, VARIANT_KPI_CARD, PATH_EMPTY_TEXT),
            )
            run.finish(all_recipients, result.get("failed_recipients") or [])
            return result
        
        template_vars = self._convert_weekly_report_data_for_feishu(db_session, company_weekly_report_data)
        template_id_by_platform = self._get_template_id_by_platform("company_weekly_report")
        recipients_by_platform = self._group_recipients_by_platform(all_recipients)
        result = self._send_notifications_by_platform(
            recipients_by_platform=recipients_by_platform,
            template_id_by_platform=template_id_by_platform,
            template_vars=template_vars,
            notification_type="company weekly report",
            **_card_bypass_kwargs(SCENE_COMPANY_WEEKLY, VARIANT_KPI_CARD, PATH_CARD),
        )
        run.finish(all_recipients, result.get("failed_recipients") or [])
        return result

    def send_weekly_followup_comment_notification(
        self,
        db_session: Session,
        *,
        recipient_user_id: str,
        message_text: str,
    ) -> Dict[str, Any]:
        """
        周跟进总结评论提醒。不走飞书卡片模板。
        飞书 / Lark 用无模板 markdown 卡片：首行当标题，评论/回复正文用引用，整行链接做成按钮。
        企微用 bot template_card（hub horizontal 超链）；钉钉仍走 sampleMarkdown 文本。
        自家链接按收件人平台改成侧栏协议（企微保持 https）。
        失败不应影响主业务流程，调用方可自行 try/except。
        """
        try:
            user_uuid = UUID(str(recipient_user_id))
        except Exception:
            return {"success": False, "message": "invalid recipient_user_id", "recipients_count": 0, "success_count": 0}

        profile = user_profile_repo.get_by_user_id(db_session, user_uuid)
        receive_id = oauth_push_receive_id(profile.oauth_user) if profile else ""
        if not profile or not profile.oauth_user or not receive_id or not profile.oauth_user.provider:
            return {"success": False, "message": "recipient has no oauth open_id", "recipients_count": 0, "success_count": 0}

        platform = profile.oauth_user.provider
        open_id = receive_id
        if platform == PLATFORM_WECOM and not wecom_push_client.is_configured():
            return {
                "success": False,
                "message": "wecom push is not configured",
                "recipients_count": 0,
                "success_count": 0,
            }
        token = self._get_tenant_access_token(platform)
        title, body, buttons = self._layout_comment_style_message(message_text or "")
        body = rewrite_im_content_urls(body, platform)
        buttons = [
            (label, rewrite_im_content_urls(url, platform))
            for label, url in buttons
        ]
        feishu_card = None
        wecom_card = None
        dingtalk_text = None
        if platform in (PLATFORM_FEISHU, PLATFORM_LARK):
            feishu_card = self.build_feishu_markdown_card(
                body,
                title=title,
                header_template="orange" if "编辑过" in title else "blue",
                footer_buttons=buttons or None,
            )
            self._send_message(
                open_id,
                token,
                feishu_card,
                platform,
                receive_id_type="open_id",
                msg_type="interactive",
            )
        elif platform == PLATFORM_WECOM:
            from app.platforms.wecom.text_notice import build_link_notice_card

            wecom_card = build_link_notice_card(
                title=title,
                body=body,
                links=buttons,
                desc="通知",
                task_prefix="cmt",
            )
            self._send_message(
                open_id,
                token,
                wecom_card,
                platform,
                receive_id_type="open_id",
                msg_type="template_card",
            )
        else:
            lines = [title]
            if body:
                lines.append(body.replace("\n\n", "\n"))
            for label, url in buttons:
                lines.append(f"[{label}]({url})")
            dingtalk_text = rewrite_im_content_urls("\n".join(lines), platform)
            self._send_message(
                open_id,
                token,
                dingtalk_text,
                platform,
                receive_id_type="open_id",
                msg_type="text",
            )
        # 评论族（周跟进/拜访/今日重点/例会/任务创建/无跟进提醒）共用此入口
        from app.platforms.wecom.text_notice import build_link_notice_card

        if feishu_card is None:
            feishu_card = self.build_feishu_markdown_card(
                body,
                title=title,
                header_template="orange" if "编辑过" in title else "blue",
                footer_buttons=buttons or None,
            )
        if wecom_card is None:
            wecom_card = build_link_notice_card(
                title=title,
                body=body,
                links=buttons,
                desc="通知",
                task_prefix="cmt",
            )
        if dingtalk_text is None:
            lines = [title]
            if body:
                lines.append(body.replace("\n\n", "\n"))
            for label, url in buttons:
                lines.append(f"[{label}]({url})")
            dingtalk_text = "\n".join(lines)
        self.mirror_demo_cc(
            source="comment notification",
            feishu_card=feishu_card,
            wecom_card=wecom_card,
            markdown_text=dingtalk_text,
            title=title,
        )
        return {"success": True, "message": "ok", "recipients_count": 1, "success_count": 1}

    @staticmethod
    def _layout_comment_style_message(
        message_text: str,
    ) -> Tuple[str, str, List[Tuple[str, str]]]:
        """把评论类三行文案拆成标题、正文（引用）、整行链接按钮。"""
        lines = [ln.strip() for ln in (message_text or "").splitlines() if ln.strip()]
        title = lines[0] if lines else "通知"
        buttons: List[Tuple[str, str]] = []
        body_parts: List[str] = []
        context: List[str] = []
        quotes: List[str] = []

        def flush_context() -> None:
            if context:
                body_parts.append("\n\n".join(context))
                context.clear()

        def flush_quotes() -> None:
            if not quotes:
                return
            quoted_lines: List[str] = []
            for block in quotes:
                for row in block.splitlines() or [block]:
                    quoted_lines.append(f"> {row}" if row else ">")
            body_parts.append("\n".join(quoted_lines))
            quotes.clear()

        for line in lines[1:]:
            link = _FULL_LINE_MD_LINK.match(line)
            if link:
                buttons.append((link.group(1).strip() or "查看详情", link.group(2)))
                continue
            quoted = ""
            for prefix in _COMMENT_QUOTE_PREFIXES:
                if line.startswith(prefix):
                    quoted = line[len(prefix):].strip() or "--"
                    break
            if not quoted and line.startswith("> "):
                quoted = line[2:]
            if quoted:
                flush_context()
                quotes.append(quoted)
                continue
            flush_quotes()
            context.append(line)
        flush_context()
        flush_quotes()
        return title, "\n\n".join(body_parts), buttons

    def send_visit_record_comment_notification(
        self,
        db_session: Session,
        *,
        recipient_user_id: str,
        message_text: str,
    ) -> Dict[str, Any]:
        """
        拜访记录评论提醒。链接按收件人平台改成飞书 / Lark / 钉钉侧栏协议。
        复用 send_weekly_followup_comment_notification 的通用发送逻辑。
        """
        return self.send_weekly_followup_comment_notification(
            db_session,
            recipient_user_id=recipient_user_id,
            message_text=message_text,
        )

    def send_leader_meeting_review_comment_notification(
        self,
        db_session: Session,
        *,
        recipient_user_id: str,
        message_text: str,
    ) -> Dict[str, Any]:
        """例会复盘评论提醒。链接按收件人平台改成飞书 / Lark / 钉钉侧栏协议。"""
        return self.send_weekly_followup_comment_notification(
            db_session,
            recipient_user_id=recipient_user_id,
            message_text=message_text,
        )

    def send_today_highlight_comment_notification(
        self,
        db_session: Session,
        *,
        recipient_user_id: str,
        message_text: str,
    ) -> Dict[str, Any]:
        """
        今日需介入评论提醒。链接按收件人平台改成飞书 / Lark / 钉钉侧栏协议。
        复用 send_weekly_followup_comment_notification 的通用发送逻辑。
        """
        return self.send_weekly_followup_comment_notification(
            db_session,
            recipient_user_id=recipient_user_id,
            message_text=message_text,
        )

    def send_review_session_notification(
        self,
        db_session: Session,
        *,
        recipient_user_id: str,
        message_text: str,
    ) -> Dict[str, Any]:
        """
        review session 通知：给 review session 的接收者发一条「文本消息」。
        复用 send_weekly_followup_comment_notification 的通用发送逻辑。
        """
        return self.send_weekly_followup_comment_notification(
            db_session,
            recipient_user_id=recipient_user_id,
            message_text=message_text,
        )
    
    def send_sales_task_created_notification(
        self,
        db_session: Session,
        *,
        recipient_user_id: str,
        message_text: str,
    ) -> Dict[str, Any]:
        """
        销售任务创建提醒：给任务负责人发一条「文本消息」。
        复用 send_weekly_followup_comment_notification 的通用发送逻辑。
        """
        return self.send_weekly_followup_comment_notification(
            db_session,
            recipient_user_id=recipient_user_id,
            message_text=message_text,
        )

    def send_daily_no_followup_reminder_notification(
        self,
        db_session: Session,
        *,
        recipient_user_id: str,
        message_text: str,
    ) -> Dict[str, Any]:
        """
        当日无跟进提醒：给当日（visit_communication_date）尚无拜访记录的销售发一条「文本消息」。
        复用 send_weekly_followup_comment_notification 的通用发送逻辑。
        """
        return self.send_weekly_followup_comment_notification(
            db_session,
            recipient_user_id=recipient_user_id,
            message_text=message_text,
        )

    @staticmethod
    def build_feishu_markdown_card(
        content: str,
        *,
        title: Optional[str] = None,
        header_template: Optional[str] = None,
        extra_sections: Optional[List[str]] = None,
        divide_extra_sections: bool = False,
        footer: Optional[str] = None,
        footer_text_size: str = "notation",
        footer_buttons: Optional[List[Tuple[str, str]]] = None,
    ) -> Dict[str, Any]:
        """
        飞书 / Lark 无模板 markdown 卡片（Card JSON 2.0）。

        标题 / 表格等语法仅 2.0 支持；1.0 会把 # 与 | 表格当纯文本显示。
        header 优先用 title，否则取正文首行；为空则回退「通知」。
        header_template 为飞书色板（green/blue/orange 等），缺省 blue。
        extra_sections 追加为正文字号 markdown（与首块同间距）。
        divide_extra_sections 为真时，每块追加内容前加一条分隔线。
        footer 可选，另起一块 markdown（默认 notation≈12px）；轻量卡主操作用 normal。
        footer_buttons 为 (文案, url) 列表时，在 footer 之后追加 default 小按钮 + open_url。
        """
        body = (content or "").strip()
        header = (title or "").strip()
        if not header:
            header = body.split("\n", 1)[0].strip() if body else ""
        header = (header or "通知")[:50]
        color = (header_template or "blue").strip() or "blue"
        elements: List[Dict[str, Any]] = [{"tag": "markdown", "content": body or "--"}]
        for section in extra_sections or []:
            section_body = (section or "").strip()
            if not section_body:
                continue
            if divide_extra_sections:
                elements.append({"tag": "hr"})
            elements.append({"tag": "markdown", "content": section_body})
        footer_body = (footer or "").strip()
        if footer_body:
            size = (footer_text_size or "notation").strip() or "notation"
            elements.append(
                {
                    "tag": "markdown",
                    "content": footer_body,
                    "text_size": size,
                }
            )
        button_columns: List[Dict[str, Any]] = []
        for raw_label, raw_url in footer_buttons or []:
            label = (raw_label or "").strip()
            url = (raw_url or "").strip()
            if not label or not url:
                continue
            button_columns.append(
                {
                    "tag": "column",
                    "width": "auto",
                    "elements": [
                        {
                            "tag": "button",
                            "type": "default",
                            "size": "small",
                            "text": {"tag": "plain_text", "content": label},
                            "behaviors": [
                                {
                                    "type": "open_url",
                                    "default_url": url,
                                    "pc_url": url,
                                    "ios_url": url,
                                    "android_url": url,
                                }
                            ],
                        }
                    ],
                }
            )
        if button_columns:
            elements.append(
                {
                    "tag": "column_set",
                    "flex_mode": "flow",
                    "columns": button_columns,
                }
            )
        return {
            "schema": "2.0",
            "config": {
                "wide_screen_mode": True,
                "width_mode": "fill",
            },
            "header": {
                "template": color,
                "title": {"tag": "plain_text", "content": header},
            },
            "body": {
                # meta / 摘要 / 操作链 / 按钮统一元素间距。
                "vertical_spacing": "12px",
                "elements": elements,
            },
        }

    @staticmethod
    def build_feishu_post_markdown(
        content: str,
        *,
        title: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        飞书 / Lark 富文本 post：用独占段落的 md 标签承载 Markdown。

        官方推荐发 Markdown 时用 msg_type=post + tag=md（CommonMark + GFM）。
        """
        body = (content or "").strip() or "--"
        header = (title or "").strip()
        if not header:
            header = body.split("\n", 1)[0].strip()
        header = (header or "通知")[:50]
        return {
            "zh_cn": {
                "title": header,
                "content": [[{"tag": "md", "text": body}]],
            }
        }

    @staticmethod
    def build_feishu_post_text(
        content: str,
        *,
        title: Optional[str] = None,
    ) -> Dict[str, Any]:
        """飞书 / Lark 富文本 post：纯文本段落（tag=text）。"""
        body = (content or "").strip() or "--"
        header = (title or "").strip()
        if not header:
            header = body.split("\n", 1)[0].strip()
        header = (header or "通知")[:50]
        # post 的 text 标签按行拆段，保留换行观感
        paragraphs = [
            [{"tag": "text", "text": line}]
            for line in body.split("\n")
        ] or [[{"tag": "text", "text": "--"}]]
        return {
            "zh_cn": {
                "title": header,
                "content": paragraphs,
            }
        }

    def send_platform_notification(
        self,
        db_session: Session,
        *,
        recipient_user_id: str,
        content: str,
        content_type: str = "text",
        title: Optional[str] = None,
        delivery: str = "card",
    ) -> Dict[str, Any]:
        """
        平台通知：向单个用户推送纯文本或 Markdown。

        飞书 / Lark：
        - content_type=markdown + delivery=card：无模板 interactive 卡片（schema 2.0）
        - content_type=markdown + delivery=post：富文本 post + md
        - content_type=text + delivery=post：富文本 post + text
        - content_type=text + delivery=card：普通 text 消息

        钉钉：delivery 忽略；text/markdown 均走 sampleMarkdown 文本通道。
        企微：经 Sia bot 转发；有超链或 markdown 时发 template_card，纯文本仍 markdown。
        """
        try:
            user_uuid = UUID(str(recipient_user_id))
        except Exception:
            return {
                "success": False,
                "message": "invalid recipient_user_id",
                "recipients_count": 0,
                "success_count": 0,
            }

        profile = user_profile_repo.get_by_user_id(db_session, user_uuid)
        receive_id = oauth_push_receive_id(profile.oauth_user) if profile else ""
        if (
            not profile
            or not profile.oauth_user
            or not receive_id
            or not profile.oauth_user.provider
        ):
            return {
                "success": False,
                "message": "recipient has no oauth open_id",
                "recipients_count": 0,
                "success_count": 0,
            }

        platform = profile.oauth_user.provider
        open_id = receive_id
        if platform == PLATFORM_WECOM and not wecom_push_client.is_configured():
            return {
                "success": False,
                "message": "wecom push is not configured",
                "recipients_count": 0,
                "success_count": 0,
            }
        message_text = (content or "").strip()
        if not message_text:
            return {
                "success": False,
                "message": "content is empty",
                "recipients_count": 0,
                "success_count": 0,
            }
        token = self._get_tenant_access_token(platform)

        delivery_mode = (delivery or "card").strip().lower()
        if delivery_mode not in {"card", "post"}:
            delivery_mode = "card"

        is_feishu_family = platform in (PLATFORM_FEISHU, PLATFORM_LARK)
        delivery_result = delivery_mode if is_feishu_family else "text"
        if is_feishu_family and delivery_mode == "post":
            if content_type == "markdown":
                payload = self.build_feishu_post_markdown(message_text, title=title)
            else:
                payload = self.build_feishu_post_text(message_text, title=title)
            self._send_message(
                open_id,
                token,
                payload,
                platform,
                receive_id_type="open_id",
                msg_type="post",
            )
        elif is_feishu_family and content_type == "markdown":
            card = self.build_feishu_markdown_card(message_text, title=title)
            self._send_message(
                open_id,
                token,
                card,
                platform,
                receive_id_type="open_id",
                msg_type="interactive",
            )
        elif platform == PLATFORM_WECOM:
            from app.platforms.wecom.text_notice import (
                build_link_notice_from_markdown,
                extract_markdown_links,
            )

            has_links = bool(extract_markdown_links(message_text))
            if has_links or content_type == "markdown":
                card = build_link_notice_from_markdown(
                    message_text,
                    title=title or "",
                    desc=(title or "通知")[:16],
                    task_prefix="pn",
                )
                self._send_message(
                    open_id,
                    token,
                    card,
                    platform,
                    receive_id_type="open_id",
                    msg_type="template_card",
                )
                delivery_result = "template_card"
            else:
                self._send_message(
                    open_id,
                    token,
                    message_text,
                    platform,
                    receive_id_type="open_id",
                    msg_type="text",
                )
        else:
            # 钉钉 sampleMarkdown 文本通道
            self._send_message(
                open_id,
                token,
                message_text,
                platform,
                receive_id_type="open_id",
                msg_type="text",
            )
        return {
            "success": True,
            "message": "ok",
            "recipients_count": 1,
            "success_count": 1,
            "content_type": content_type,
            "delivery": delivery_result,
            "platform": platform,
        }
    
    def _convert_weekly_report_data_for_feishu(self, db_session: Session, report_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        将周报数据转换为飞书卡片所需的格式（所有数值和日期转换为字符串）
        
        Args:
            db_session: 数据库会话
            report_data: 原始周报数据
            
        Returns:
            转换后的数据，所有数值和日期字段都转换为字符串
        """
        def _deep_convert(obj: Any) -> Any:
            """递归把数值/date/datetime 转为字符串，适配嵌套结构的周报接口返回。"""
            if isinstance(obj, (int, float)) and not isinstance(obj, bool):
                return str(obj)
            if hasattr(obj, "isoformat"):
                # date/datetime
                try:
                    return obj.isoformat()
                except Exception:
                    return str(obj)
            if isinstance(obj, dict):
                return {k: _deep_convert(v) for k, v in obj.items()}
            if isinstance(obj, list):
                return [_deep_convert(v) for v in obj]
            return obj

        converted_data = _deep_convert(report_data)
        
        # 添加字段名映射，用于卡片展示
        from app.services.crm_config_service import add_field_mapping_to_data
        converted_data = add_field_mapping_to_data(converted_data, db_session, "周报")
        
        return converted_data
    
    def _convert_daily_report_data_for_feishu(self, db_session: Session, report_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        将日报数据转换为飞书卡片所需的格式（所有数值和日期转换为字符串）
        
        Args:
            db_session: 数据库会话
            report_data: 原始日报数据
            
        Returns:
            转换后的数据，所有数值和日期字段都转换为字符串
        """
        import copy

        converted_data = copy.deepcopy(report_data)
        
        # 处理statistics数组中的数值字段
        if 'statistics' in converted_data and isinstance(converted_data['statistics'], list):
            for stats in converted_data['statistics']:
                if isinstance(stats, dict):
                    for key, value in stats.items():
                        # 将所有数值转换为字符串（跳过 bool）
                        if isinstance(value, (int, float)) and not isinstance(value, bool):
                            stats[key] = str(value)
        
        # 处理其他可能的数值和日期字段
        for key, value in converted_data.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool) and key not in ['statistics']:
                converted_data[key] = str(value)
            elif hasattr(value, 'isoformat'):  # 处理date对象
                converted_data[key] = value.isoformat()
        
        # 添加字段名映射，用于卡片展示
        from app.services.crm_config_service import add_field_mapping_to_data
        converted_data = add_field_mapping_to_data(converted_data, db_session, "日报")
        
        return converted_data
    
    def _get_user_platform_for_notification(
        self,
        db_session: Session,
        recorder_name: str = None,
        recorder_id: str = None
    ) -> Optional[str]:
        """
        根据记录人信息获取推送平台
        
        Args:
            db_session: 数据库会话
            recorder_name: 记录人姓名
            recorder_id: 记录人ID
            
        Returns:
            推送平台名称 (feishu/lark) 或 None
        """
        try:
            # 1. 优先通过recorder_id查找用户档案
            recorder_profile = None
            
            if recorder_id:
                recorder_profile = user_profile_repo.get_by_recorder_id(db_session, recorder_id)
                if recorder_profile:
                    logger.info(f"Found profile by recorder_id: {recorder_id} -> {recorder_profile.name} (platform: {recorder_profile.oauth_user.provider})")
            
            # 2. 如果recorder_id没找到，再尝试通过姓名查找
            if not recorder_profile and recorder_name:
                recorder_profile = user_profile_repo.get_by_name(db_session, recorder_name)
                if recorder_profile:
                    logger.info(f"Found profile by name: {recorder_name} -> {recorder_profile.name} (platform: {recorder_profile.oauth_user.provider})")
            
            # 3. 获取用户的平台信息
            if recorder_profile and recorder_profile.oauth_user.provider:
                platform = recorder_profile.oauth_user.provider
                logger.info(f"Using user's platform for notification: {platform}")
                return platform
            else:
                logger.warning(f"No platform found for recorder: name={recorder_name}, id={recorder_id}")
                return None
                
        except Exception as e:
            logger.error(f"Error getting user platform for notification: {e}")
            return None

    def _get_collaborative_participants_recipients(
        self, 
        db_session: Session, 
        visit_record: Dict[str, Any]
    ) -> Dict[str, List[Dict[str, Any]]]:
        """
        获取协同参与人的推送接收者，按平台分组
        通过 ask_id 查 user_profiles 关联 oauth_accounts，取 platform 与 open_id
        
        Args:
            db_session: 数据库会话
            visit_record: 拜访记录数据
            
        Returns:
            按平台分组的协同参与人接收者列表
        """
        if not visit_record or not visit_record.get("collaborative_participants"):
            return {}
        
        collaborative_participants = visit_record.get("collaborative_participants", [])
        
        # 解析协同参与人数据
        from app.utils.participants_utils import parse_collaborative_participants_list
        try:
            collaborative_participants = parse_collaborative_participants_list(collaborative_participants)
        except Exception as e:
            logger.warning(f"Failed to parse collaborative participants: {collaborative_participants}, error: {e}")
            return {}
        
        if not collaborative_participants:
            return {}
        
        ask_ids: List[str] = []
        participants_by_ask_id: Dict[str, Dict[str, Any]] = {}
        for participant in collaborative_participants:
            if not isinstance(participant, dict):
                logger.warning(f"Invalid participant format: {participant}")
                continue
            name = participant.get("name")
            ask_id = participant.get("ask_id")
            if not name:
                logger.warning(f"Missing name field in participant: {participant}")
                continue
            if not ask_id:
                logger.info(f"Skipping external participant (no ask_id): {name}")
                continue
            ask_id = str(ask_id)
            ask_ids.append(ask_id)
            participants_by_ask_id[ask_id] = participant

        if not ask_ids:
            return {}

        profiles = user_profile_repo.get_by_oauth_user_ids(db_session, ask_ids)
        profile_by_ask_id = {
            str(profile.oauth_user_id): profile
            for profile in profiles
            if profile.oauth_user_id
        }

        recipients_by_platform = {}
        for ask_id in dict.fromkeys(ask_ids):
            participant = participants_by_ask_id.get(ask_id) or {}
            name = participant.get("name")
            try:
                user_profile = profile_by_ask_id.get(ask_id)
                if not user_profile:
                    logger.warning(f"No user profile found for ask_id: {ask_id}, name: {name}")
                    continue
                
                oauth_user = user_profile.oauth_user
                if not oauth_user:
                    logger.warning(f"User profile missing oauth_user for ask_id: {ask_id}, name: {name}")
                    continue

                platform = oauth_user.provider
                open_id = oauth_push_receive_id(oauth_user)
                
                if not all([platform, open_id]):
                    logger.warning(f"User profile missing platform or open_id for ask_id: {ask_id}, name: {name}")
                    continue
                
                if platform not in [PLATFORM_FEISHU, PLATFORM_LARK, PLATFORM_DINGTALK, PLATFORM_WECOM]:
                    logger.warning(f"Unsupported platform for collaborative participant: {platform}")
                    continue
                
                recipient = {
                    "name": name,
                    "open_id": open_id,
                    "type": "collaborative_participant",
                    "platform": platform,
                    "receive_id_type": "open_id"
                }
                if user_profile.user_id:
                    recipient["user_id"] = str(user_profile.user_id)
                
                if platform not in recipients_by_platform:
                    recipients_by_platform[platform] = []
                recipients_by_platform[platform].append(recipient)
                
                logger.info(f"Added collaborative participant {name} ({platform}) to recipients")
                
            except Exception as e:
                logger.error(f"Error processing collaborative participant {participant}: {e}")
                continue
        
        return recipients_by_platform

    def get_recipients_for_sales_task(
        self,
        db_session: Session,
        task_assignee_name: str = None,
        task_assignee_id: str = None
    ) -> List[Dict[str, Any]]:
        """获取销售任务卡片推送的接收者 - 目前只推送给任务负责人"""
        
        recipients = []
        
        # 1. 查找任务负责人的档案
        assignee_profile = None
        
        if task_assignee_id:
            # 优先使用task_assignee_id查找
            assignee_profile = user_profile_repo.get_by_recorder_id(db_session, task_assignee_id)
            if assignee_profile:
                logger.info(f"Found profile by task_assignee_id: {task_assignee_id} -> {assignee_profile.name}")
        
        if not assignee_profile and task_assignee_name:
            # 如果task_assignee_id没找到，使用姓名查找
            assignee_profile = user_profile_repo.get_by_name(db_session, task_assignee_name)
            if assignee_profile:
                logger.info(f"Found profile by name: {task_assignee_name} -> {assignee_profile.name}")
        
        if not assignee_profile:
            logger.warning(f"No profile found for sales task assignee: name={task_assignee_name}, id={task_assignee_id}")
            return recipients
        
        # 2. 只添加任务负责人本人
        assignee_open_id = oauth_push_receive_id(assignee_profile.oauth_user)
        if assignee_open_id:
            recipients.append({
                "open_id": assignee_open_id,
                "name": assignee_profile.name or task_assignee_name or "Unknown",
                "type": "task_assignee",
                "department": assignee_profile.department,
                "receive_id_type": "open_id",
                "platform": assignee_profile.oauth_user.provider
            })
            logger.info(f"Found sales task assignee: {assignee_profile.name} ({assignee_profile.department}) with {assignee_profile.oauth_user.provider} open_id: {assignee_open_id}")
        else:
            logger.warning(f"Task assignee {task_assignee_name} (profile: {assignee_profile.name}) has no {assignee_profile.oauth_user.provider} open_id, cannot send sales task notification")
        
        return recipients

    def send_sales_task_notification(
        self,
        db_session: Session,
        task_data: Dict[str, Any]
    ) -> Dict[str, Any]:
        """发送销售任务卡片通知"""
        
        task_assignee_id = task_data.get("assignee_id")
        task_assignee_name = task_data.get("assignee_name")
        if not task_assignee_name and not task_assignee_id:
            logger.warning("Sales task data missing assignee name and id")
            return {
                "success": False,
                "message": "Missing assignee name and id in sales task data",
                "recipients_count": 0,
                "success_count": 0
            }
        
        # 获取推送对象 - 销售任务只推送给任务负责人
        recipients = self.get_recipients_for_sales_task(
            db_session=db_session,
            task_assignee_name=task_assignee_name,
            task_assignee_id=task_assignee_id
        )
        
        if not recipients:
            logger.warning(f"No recipients found for sales task of {task_assignee_name}")
            return {
                "success": False,
                "message": f"No recipients found for {task_assignee_name}",
                "recipients_count": 0,
                "success_count": 0
            }
        
        template_vars = self._convert_sales_task_data_for_feishu(db_session, task_data)
        template_id_by_platform = self._get_template_id_by_platform("sales_task")
        recipients_by_platform = self._group_recipients_by_platform(recipients)
        return self._send_notifications_by_platform(
            recipients_by_platform=recipients_by_platform,
            template_id_by_platform=template_id_by_platform,
            template_vars=template_vars,
            notification_type="sales task"
        )

    def _convert_sales_task_data_for_feishu(self, db_session: Session, task_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        将销售任务数据转换为飞书卡片所需的格式（所有数值和日期转换为字符串）
        
        Args:
            db_session: 数据库会话
            task_data: 原始销售任务数据
            
        Returns:
            转换后的数据，所有数值和日期字段都转换为字符串
        """
        converted_data = task_data.copy()
        
        # 处理数值字段
        for key, value in converted_data.items():
            if isinstance(value, (int, float)):
                converted_data[key] = str(value)
            elif hasattr(value, 'isoformat'):  # 处理date对象
                converted_data[key] = value.isoformat()
        
        # 添加字段名映射，用于卡片展示
        from app.services.crm_config_service import add_field_mapping_to_data
        converted_data = add_field_mapping_to_data(converted_data, db_session, "销售任务")
        
        return converted_data


# 创建默认的平台通知服务实例
platform_notification_service = PlatformNotificationService()
