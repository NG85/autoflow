import logging
from typing import List, Dict, Any, Optional




from app.platforms.constants import (
    PLATFORM_DINGTALK,
    PLATFORM_FEISHU,
    PLATFORM_WECOM,
)
from app.core.config import settings
from app.utils.im_applink import rewrite_im_content_urls

logger = logging.getLogger("app.services.platform_notification_service")


from app.services.platform_notification._compat import pns_module
from app.services.platform_notification.helpers import (
    _parse_ops_cc_provider,
    _parse_demo_cc_provider,
    ops_cc_scene_allowed,
    _ops_cc_log_source,
    _demo_cc_event_allowed,
)


class NotificationCCMixin:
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
            token = pns_module().feishu_client.get_tenant_access_token(
                app_id=feishu_app_id, app_secret=feishu_app_secret
            )
            adapted = rewrite_im_content_urls(card_content, target_platform)

            for oid in open_ids:
                try:
                    pns_module().feishu_client.send_message(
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
                    pns_module().feishu_client.send_message(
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
            token = pns_module().dingtalk_client.get_tenant_access_token(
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
                    pns_module().dingtalk_client.send_message(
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
                    pns_module().dingtalk_client.send_message(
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
            if not pns_module().wecom_push_client.is_configured(base_url=sia_base):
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
                    pns_module().wecom_push_client.send_message(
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

