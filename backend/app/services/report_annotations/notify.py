"""报告划词评论的提醒。保存成功后在同一请求内逐个发送，失败只记日志。

回复通知被回复的人和 @ 的人；主评论 @ 了人只通知被 @ 的人，没 @ 时通知默认接收人。
收件人能看这份报告时才带「查看报告」链接。日志不写原文和评论内容。
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

from sqlmodel import Session

from app.services.report_annotations.adapters import ReportAccess, Report
from app.services.report_annotations.service import SavedComment
from app.utils.crm_comments import (
    _user_id_key,
    comment_message_tail,
    comment_notify_lines,
    resolve_comment_notify_recipients,
)

logger = logging.getLogger(__name__)

BUTTON_LABEL = "查看报告"
EDITED_SUFFIX = "（编辑过）"
_QUOTE_MAX = 80
_PREVIEW_MAX = 200
_SPACES = re.compile(r"\s+")


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def quote_line(anchor: Any) -> str:
    """「原文：…」，合并空白后截到 80 字。没有原文时为空。"""
    if not isinstance(anchor, dict):
        return ""
    quote = _SPACES.sub(" ", str(anchor.get("quote") or "")).strip()
    return f"原文：{_clip(quote, _QUOTE_MAX)}" if quote else ""


def comment_recipients(
    access: ReportAccess,
    report: Report,
    *,
    actor_user_id: str,
    mentions: Any,
    parent_author_id: Optional[str],
    is_reply: bool,
    default_recipient_ids: Optional[list[str]] = None,
) -> list[str]:
    """先去掉评论人自己，回复再并入被回复人；主评论名单为空时取默认接收人。"""
    actor_key = _user_id_key(actor_user_id)
    mentioned = [
        _text(item.get("user_id"))
        for item in mentions or []
        if isinstance(item, dict) and _user_id_key(item.get("user_id")) not in ("", actor_key)
    ]
    if is_reply:
        specified = [_text(parent_author_id), *mentioned]
        return resolve_comment_notify_recipients(specified=specified, current_user_id=actor_user_id)
    defaults = (
        default_recipient_ids
        if default_recipient_ids is not None
        else access.default_recipient_ids(report, actor_user_id)
    )
    return resolve_comment_notify_recipients(
        specified=mentioned,
        current_user_id=actor_user_id,
        default_user_ids=defaults,
    )


def _can_view(access: ReportAccess, report: Report, user_id: str) -> bool:
    try:
        return access.can_view(report, user_id)
    except Exception as exc:
        logger.warning("报告评论提醒判断收件人权限失败 recipient=%s: %s", user_id, exc)
        return False


def notify_comment(session: Session, saved: SavedComment, *, author_name: str) -> None:
    """按 FSD 5.1 的规则给每位收件人发一条。单人失败不影响其他人。"""
    if not saved.notify:
        return
    try:
        _notify(session, saved, author_name=author_name)
    except Exception as exc:
        logger.warning("报告评论提醒失败 comment_id=%s: %s", saved.item.get("id"), type(exc).__name__)


def _notify(session: Session, saved: SavedComment, *, author_name: str) -> None:
    from app.services.platform_notification_service import platform_notification_service

    row = saved.row
    report = saved.report
    access = saved.access
    actor = _text(row.author_id)
    is_reply = bool(_text(row.reply_to_id))
    parent_author = _text(saved.parent.author_id) if saved.parent is not None else ""
    default_ids = [] if is_reply else access.default_recipient_ids(report, actor)
    recipients = comment_recipients(
        access,
        report,
        actor_user_id=actor,
        mentions=row.mentions,
        parent_author_id=parent_author,
        is_reply=is_reply,
        default_recipient_ids=default_ids,
    )
    if not recipients:
        logger.info("报告评论提醒跳过 comment_id=%s reason=no_recipient", row.id)
        return
    default_keys = {_user_id_key(uid) for uid in default_ids}
    scene = access.scene(report)
    entity_name = access.display_name(report) or scene
    root = saved.root if saved.root is not None else row
    original = quote_line(root.anchor)
    tail = comment_message_tail(
        content=_clip(_text(row.content), _PREVIEW_MAX),
        parent_content=_clip(_text(saved.parent.content), _PREVIEW_MAX) if saved.parent is not None else "",
        include_parent=is_reply,
        label="评论",
    )
    for recipient in recipients:
        try:
            if is_reply:
                addressed = parent_author
            else:
                addressed = recipient if _user_id_key(recipient) in default_keys else ""
            header, sentence = comment_notify_lines(
                author_name=author_name or "有人",
                scene=scene,
                entity_name=entity_name,
                recipient_user_id=recipient,
                addressed_user_id=addressed,
                is_reply=is_reply,
                suffix=EDITED_SUFFIX if saved.edited else "",
            )
            lines = [header, sentence]
            if original:
                lines.append(original)
            lines.extend(tail)
            if _can_view(access, report, recipient):
                url = access.build_url(report, _text(row.id))
                if url:
                    lines.append(f"[{BUTTON_LABEL}]({url})")
            result = platform_notification_service.send_report_annotation_comment_notification(
                session,
                recipient_user_id=recipient,
                message_text="\n".join(lines) + "\n",
            )
            if not isinstance(result, dict) or not result.get("success"):
                message = result.get("message") if isinstance(result, dict) else ""
                logger.warning(
                    "报告评论提醒未发送 comment_id=%s recipient=%s reason=%s",
                    row.id,
                    recipient,
                    message or "unknown",
                )
                continue
            logger.info(
                "报告评论提醒已发送 comment_id=%s kind=%s recipient=%s",
                row.id,
                "reply" if is_reply else "comment",
                recipient,
            )
        except Exception as exc:
            logger.warning(
                "报告评论提醒发送失败 comment_id=%s recipient=%s: %s",
                row.id,
                recipient,
                type(exc).__name__,
            )
