import copy
import logging
from collections import defaultdict
from typing import List, Dict, Any, Callable, Iterable, Optional, Tuple




from sqlmodel import Session
from app.platforms.constants import (
    PLATFORM_DINGTALK,
    PLATFORM_FEISHU,
    PLATFORM_LARK,
    PLATFORM_WECOM,
)
from app.core.config import settings
from app.core.db import savepoint
from app.services.visit_record_push_recipients import (
    filter_recipient_list_by_active_open_ids,
)
from app.services.notification_deliveries import (
    ENTITY_VISIT,
    STATUS_SENT,
    STATUS_SKIPPED,
    SUPPRESSED_BY_DUPLICATE,
    SUPPRESSED_BY_REVIEW_GROUP,
    DeliveryBatch,
    visit_trigger_key,
)
from app.services.notification_recipient_identity import collapse_to_latest_platform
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
    CARD_RECAP_LITE,
    DEFAULT_VISIT_RECORD_PUSH_POLICY,
    VisitRecordPushPolicy,
    filter_recipients_by_policy,
    load_visit_record_push_policy,
)
from app.services.visit_record_recap_card import (
    RecapLiteCard,
    build_visit_basic_wecom_template_card,
)
from app.services.visit_record_insight_reader import (
    PERFORMANCE_VIEW_LEADER,
    PERFORMANCE_VIEW_SALES,
    RECAP_VIEW_LEADER,
    RECAP_VIEW_SALES,
    recap_view_for_role,
)

logger = logging.getLogger("app.services.platform_notification_service")


from app.services.platform_notification._compat import pns_module
from app.services.platform_notification.helpers import (
    _report_groups,
    _record_failed_recipient,
    _legacy_visit_presentation,
    _push_policy_from_presentation,
)


class NotificationVisitRecordMixin:
    _VISIT_RECORD_RECIPIENT_TYPE_PRIORITY = {
        "recorder": 0,
        "leader": 1,
        "configured_cc": 2,
        "collaborative_participant": 3,
    }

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
        cc_recipients_by_platform = pns_module().resolve_visit_record_cc_recipients(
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
        active_open_ids = pns_module().user_profile_repo.get_active_open_ids(db_session, open_ids)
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
        elif NotificationVisitRecordMixin._is_customer_upload_path(url):
            detail_url = build_visit_record_page_url(record_id or "")
            if detail_url:
                filename = url.rstrip("/").rsplit("/", 1)[-1] or url
                # #bottom：前端详情页打开后滚到底部（会议资料区域）
                content = f"[{filename}]({detail_url}#bottom)"
            else:
                content = "--"
        else:
            content = url
        return NotificationVisitRecordMixin._wrap_dingtalk_font(content)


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
        policy = pns_module().load_visit_record_push_policy()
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
            insights = pns_module().load_visit_record_insights_by_view(db_session, record_id)
            extract_links = None
            if pns_module().has_visit_recap_insight(insights):
                extract_links = (
                    pns_module().load_visit_record_extract_response(db_session, record_id).get("card_links")
                    or []
                )
            sales_insight = insights.get(RECAP_VIEW_SALES)
            leader_insight = insights.get(RECAP_VIEW_LEADER)
            sales_performance = insights.get(PERFORMANCE_VIEW_SALES)
            leader_performance = insights.get(PERFORMANCE_VIEW_LEADER)
            sales_card = pns_module().build_recap_lite_card(
                record_id,
                visit_record,
                recorder_name=recorder_name,
                is_revised=is_revised,
                insight=sales_insight,
                performance_insight=sales_performance,
            )
            leader_card = pns_module().build_recap_lite_card(
                record_id,
                visit_record,
                recorder_name=recorder_name,
                is_revised=is_revised,
                insight=leader_insight,
            )
            recorder_card = (
                pns_module().build_recap_lite_card(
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
            if pns_module().performance_summary_text(leader_performance):
                recap_cards_by_view["leader_personal"] = pns_module().build_recap_lite_card(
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

