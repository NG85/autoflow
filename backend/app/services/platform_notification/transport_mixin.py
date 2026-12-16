import logging
from typing import List, Dict, Any, Callable, Optional



from app.utils.redis_client import redis_client

from sqlmodel import Session
from app.repositories.department_mirror import department_mirror_repo
from app.platforms.constants import (
    PLATFORM_DINGTALK,
    PLATFORM_FEISHU,
    PLATFORM_LARK,
    PLATFORM_WECOM,
)
from app.core.config import settings
from app.services.notification_group_bindings import entry_usable_by_current_app
from app.utils.im_applink import rewrite_im_content_urls

logger = logging.getLogger("app.services.platform_notification_service")


from app.services.platform_notification._compat import pns_module
from app.services.platform_notification.helpers import (
    _report_groups,
    _is_invalid_tenant_token_error,
    _DEPARTMENT_REVIEW_REPORT_TYPES,
    _department_group_entry_matches_notification_type,
    _parse_ops_cc_provider,
    _parse_demo_cc_provider,
    _DEFAULT_CARD_TEMPLATES,
    _DEFAULT_VISIT_RECORD_TEMPLATES,
)


class NotificationTransportMixin:
    # tenant_access_token 有效期约 2 小时（飞书/钉钉文档），Redis 缓存 110 分钟，多进程/多实例共享
    _TOKEN_CACHE_TTL_SECONDS = 110 * 60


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
            val = pns_module().SiteSetting.get_setting("department_group_chats")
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
            ct = pns_module().SiteSetting.get_setting("card_templates")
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
            vrt = pns_module().SiteSetting.get_setting("visit_record_templates")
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
            if not pns_module().wecom_push_client.is_configured():
                raise ValueError("wecom push is not configured")
            return (getattr(settings, "WECOM_PUSH_TOKEN", "") or "").strip()
        if force_refresh:
            self._invalidate_tenant_access_token(platform)
        else:
            token = redis_client.get_tenant_access_token(platform)
            if token:
                return token
        if platform == PLATFORM_FEISHU:
            token = pns_module().feishu_client.get_tenant_access_token()
        elif platform == PLATFORM_LARK:
            token = pns_module().lark_client.get_tenant_access_token()
        elif platform == PLATFORM_DINGTALK:
            token = pns_module().dingtalk_client.get_tenant_access_token()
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
            return pns_module().feishu_client.send_message(open_id, token, content, receive_id_type, **kwargs)
        if platform == PLATFORM_LARK:
            return pns_module().lark_client.send_message(open_id, token, content, receive_id_type, **kwargs)
        if platform == PLATFORM_DINGTALK:
            return pns_module().dingtalk_client.send_message(open_id, token, content, receive_id_type, **kwargs)
        if platform == PLATFORM_WECOM:
            return pns_module().wecom_push_client.send_message(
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
            return pns_module().wecom_push_client.is_configured()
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

