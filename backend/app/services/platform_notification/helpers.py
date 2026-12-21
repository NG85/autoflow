import logging
import re
from typing import Dict, Any, Callable, Iterable, Optional




from app.platforms.constants import (
    PLATFORM_DINGTALK,
    PLATFORM_FEISHU,
    PLATFORM_LARK,
    PLATFORM_WECOM,
)
from app.core.config import settings
from app.services.notification_deliveries import (
    STATUS_FAILED,
    DeliveryBatch,
)
from app.services.visit_record_push_policy import (
    CARD_LEGACY,
    RECIPIENT_TYPES,
    VALID_CARDS,
    VisitRecordPushPolicy,
    parse_visit_record_push_policy,
)
from app.platforms.notification_types import (
    PERM_DAILY_REPORT_COMPANY_RECEIVE,
    PERM_WEEKLY_REPORT_COMPANY_RECEIVE,
)

logger = logging.getLogger("app.services.platform_notification_service")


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


