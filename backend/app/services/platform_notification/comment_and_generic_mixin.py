import logging
from typing import List, Dict, Any, Optional, Tuple


from uuid import UUID


from sqlmodel import Session
from app.models.user_oauth_account import (
    oauth_push_receive_id,
)
from app.platforms.constants import (
    PLATFORM_FEISHU,
    PLATFORM_LARK,
    PLATFORM_WECOM,
)
from app.utils.im_applink import rewrite_im_content_urls

logger = logging.getLogger("app.services.platform_notification_service")


from app.services.platform_notification._compat import pns_module
from app.services.platform_notification.helpers import (
    _FULL_LINE_MD_LINK,
    _COMMENT_QUOTE_PREFIXES,
)


class NotificationCommentAndGenericMixin:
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

        profile = pns_module().user_profile_repo.get_by_user_id(db_session, user_uuid)
        receive_id = oauth_push_receive_id(profile.oauth_user) if profile else ""
        if not profile or not profile.oauth_user or not receive_id or not profile.oauth_user.provider:
            return {"success": False, "message": "recipient has no oauth open_id", "recipients_count": 0, "success_count": 0}

        platform = profile.oauth_user.provider
        open_id = receive_id
        if platform == PLATFORM_WECOM and not pns_module().wecom_push_client.is_configured():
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


    def send_report_annotation_comment_notification(
        self,
        db_session: Session,
        *,
        recipient_user_id: str,
        message_text: str,
    ) -> Dict[str, Any]:
        """报告正文划词评论提醒。不在通知登记册里，不计费。"""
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

        profile = pns_module().user_profile_repo.get_by_user_id(db_session, user_uuid)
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
        if platform == PLATFORM_WECOM and not pns_module().wecom_push_client.is_configured():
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

