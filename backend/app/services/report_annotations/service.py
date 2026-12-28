"""报告划词评论和任务的读写。存 crm_subject_interactions，scene 固定 report_annotation。

主评论和任务各存自己的 anchor，回复的 anchor 为空，原文取根评论。
评论 id 由前端生成，重复提交按内容判断是返回原评论还是 409。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping, Optional, Sequence
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.models.crm_subject_interaction import CRMSubjectInteraction
from app.models.crm_todo_item import CRMTodoItem
from app.services.report_annotations.adapters import (
    Report,
    ReportAccess,
    ReportAnnotationUnavailable,
    resolve_reports,
)
from app.utils.crm_comments import _user_id_key, fill_missing_comment_authors

logger = logging.getLogger(__name__)

SCENE_REPORT_ANNOTATION = "report_annotation"
KIND_COMMENT = "comment"
KIND_TASK = "task"
_ANCHOR_KEYS = ("field", "quote", "prefix", "suffix", "start_offset", "end_offset")


class ReportAnnotationNotFound(LookupError):
    """报告或评论不存在，或当前用户看不到这份报告。"""


class ReportAnnotationForbidden(PermissionError):
    """改他人的评论，或挂不是自己创建、负责的任务。"""


class ReportAnnotationConflict(RuntimeError):
    """评论 id 已存在，但内容与这次提交不同。"""


class ReportAnnotationInvalid(ValueError):
    """字段不合法。"""


@dataclass
class SavedComment:
    item: dict[str, Any]
    row: CRMSubjectInteraction
    report: Report
    access: ReportAccess
    parent: Optional[CRMSubjectInteraction]
    root: Optional[CRMSubjectInteraction]
    notify: bool
    edited: bool = False


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _now() -> datetime:
    return datetime.now(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None)


def _iso(value: Any) -> Optional[str]:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return _text(value) or None


def _same_user(left: Any, right: Any) -> bool:
    a = _user_id_key(left)
    return bool(a) and a == _user_id_key(right)


def public_anchor(anchor: Any) -> Optional[dict[str, Any]]:
    """接口返回的 anchor。不返回 source_ref 和未知键。"""
    if not isinstance(anchor, Mapping):
        return None
    return {
        "field": _text(anchor.get("field")),
        "quote": str(anchor.get("quote") or ""),
        "prefix": str(anchor.get("prefix") or ""),
        "suffix": str(anchor.get("suffix") or ""),
        "start_offset": anchor.get("start_offset"),
        "end_offset": anchor.get("end_offset"),
    }


def normalize_anchor(report: Report, anchor: Mapping[str, Any]) -> dict[str, Any]:
    """校验 field 属于这类报告，补全缺省值，写入 source_ref。"""
    field = _text(anchor.get("field"))
    if field not in report.fields:
        raise ReportAnnotationInvalid(f"field 不支持：{field}")
    stored = {key: anchor.get(key) for key in _ANCHOR_KEYS}
    stored["field"] = field
    stored["quote"] = _text(anchor.get("quote"))
    stored["prefix"] = str(anchor.get("prefix") or "")
    stored["suffix"] = str(anchor.get("suffix") or "")
    stored["source_ref"] = report.ref
    return stored


def normalize_mentions(mentions: Optional[Sequence[Mapping[str, Any]]]) -> Optional[list[dict[str, str]]]:
    """按 user_id 去重，保持顺序。没有人时为 None，库里存 SQL NULL。"""
    picked: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in mentions or []:
        user_id = _text(item.get("user_id"))
        key = _user_id_key(user_id)
        if not key or key in seen:
            continue
        seen.add(key)
        picked.append({"user_id": user_id, "name": _text(item.get("name"))})
    return picked or None


def _mention_keys(mentions: Any) -> frozenset[str]:
    return frozenset(
        _user_id_key(item.get("user_id")) for item in mentions or [] if isinstance(item, Mapping)
    ) - {""}


def _root_of(row: CRMSubjectInteraction, by_id: Mapping[str, CRMSubjectInteraction]) -> CRMSubjectInteraction:
    """沿 reply_to_id 上溯到没有父评论的那条。父评论缺失时取能找到的最上层；成环时取环内 id 最小的一条，保证同一环结果一致。"""
    path = [row]
    index = {_text(row.id): 0}
    current = row
    while True:
        parent_id = _text(current.reply_to_id)
        parent = by_id.get(parent_id) if parent_id else None
        if parent is None:
            return current
        parent_key = _text(parent.id)
        if parent_key in index:
            cycle = path[index[parent_key] :]
            return min(cycle, key=lambda item: _text(item.id))
        path.append(parent)
        index[parent_key] = len(path) - 1
        current = parent


def comment_item(row: CRMSubjectInteraction, root_id: str) -> dict[str, Any]:
    return {
        "id": _text(row.id),
        "reply_to_id": _text(row.reply_to_id) or None,
        "root_comment_id": root_id or _text(row.id),
        "author_id": _text(row.author_id),
        "author": _text(row.author),
        "content": _text(row.content),
        "created_at": _iso(row.created_at),
        "mentions": [dict(item) for item in row.mentions or [] if isinstance(item, Mapping)],
        "anchor": public_anchor(row.anchor),
    }


def _task_item(row: CRMSubjectInteraction, todo: Any) -> dict[str, Any]:
    deleted = todo is None or bool(getattr(todo, "is_deleted", False))
    status = None
    if not deleted:
        status = _text(getattr(todo, "status", None)) or _text(getattr(todo, "ai_status", None)) or None
    return {
        "unique_id": _text(row.todo_id),
        "title": None if deleted else (_text(getattr(todo, "title", None)) or None),
        "owner_id": None if deleted else (_text(getattr(todo, "owner_id", None)) or None),
        "owner_name": None if deleted else (_text(getattr(todo, "owner_name", None)) or None),
        "due_date": None if deleted else _iso(getattr(todo, "due_date", None)),
        "status": status,
        "ai_status": None if deleted else (_text(getattr(todo, "ai_status", None)) or None),
        "is_deleted": deleted,
        "created_at": _iso(row.created_at),
        "anchor": public_anchor(row.anchor),
    }


def _load_rows(session: Session, subject_type: str, subject_ids: Sequence[str]) -> list[CRMSubjectInteraction]:
    if not subject_ids:
        return []
    try:
        return list(
            session.exec(
                select(CRMSubjectInteraction)
                .where(
                    CRMSubjectInteraction.subject_type == subject_type,
                    CRMSubjectInteraction.subject_id.in_(list(subject_ids)),
                    CRMSubjectInteraction.scene == SCENE_REPORT_ANNOTATION,
                )
                .order_by(CRMSubjectInteraction.created_at, CRMSubjectInteraction.id)
            ).all()
        )
    except Exception as exc:
        raise ReportAnnotationUnavailable("读取评论失败") from exc


def _load_todos(session: Session, todo_ids: Sequence[str]) -> dict[str, Any]:
    """含已删除的任务。查询失败抛出，不当作已删除。"""
    ids = list(dict.fromkeys(_text(item) for item in todo_ids if _text(item)))
    if not ids:
        return {}
    try:
        rows = session.exec(select(CRMTodoItem).where(CRMTodoItem.unique_id.in_(ids))).all()
    except Exception as exc:
        raise ReportAnnotationUnavailable("读取任务失败") from exc
    return {_text(row.unique_id): row for row in rows}


def _recipient_entries(session: Session, user_ids: Sequence[str]) -> list[dict[str, str]]:
    if not user_ids:
        return []
    try:
        from app.repositories.user_profile import user_profile_repo

        names = user_profile_repo.get_names_by_user_ids(session, list(user_ids)) or {}
    except Exception as exc:
        logger.warning("读取默认接收人姓名失败: %s", type(exc).__name__)
        raise ReportAnnotationUnavailable("读取默认接收人失败") from exc
    return [
        {"user_id": user_id, "name": _text(names.get(user_id) or names.get(_user_id_key(user_id)))}
        for user_id in user_ids
    ]


def _viewable_report(
    session: Session,
    access: ReportAccess,
    subject_type: str,
    ref: str,
    user_id: Any,
) -> Report:
    report = resolve_reports(session, subject_type, [ref]).get(_text(ref))
    if report is None or not access.can_view(report, user_id):
        raise ReportAnnotationNotFound("报告不存在或无权限")
    return report


def load_annotations(
    session: Session,
    *,
    subject_type: str,
    refs: Sequence[str],
    user_id: Any,
) -> dict[str, Any]:
    """读取多份报告的评论和任务。看不到或不存在的 ref 不出现在结果里。"""
    access = ReportAccess(session)
    resolved = resolve_reports(session, subject_type, refs)
    reports: list[Report] = []
    seen_subjects: set[str] = set()
    for ref in dict.fromkeys(_text(item) for item in refs if _text(item)):
        report = resolved.get(ref)
        if report is None or report.subject_id in seen_subjects:
            continue
        if not access.can_view(report, user_id):
            continue
        seen_subjects.add(report.subject_id)
        reports.append(report)

    rows = _load_rows(session, subject_type, [report.subject_id for report in reports])
    by_subject: dict[str, list[CRMSubjectInteraction]] = {}
    for row in rows:
        by_subject.setdefault(_text(row.subject_id), []).append(row)
    todos = _load_todos(
        session,
        [row.todo_id for row in rows if _text(row.kind) == KIND_TASK and _text(row.todo_id)],
    )

    result: list[dict[str, Any]] = []
    all_comments: list[dict[str, Any]] = []
    for report in reports:
        subject_rows = by_subject.get(report.subject_id, [])
        comment_rows = [row for row in subject_rows if _text(row.kind) == KIND_COMMENT]
        by_id = {_text(row.id): row for row in comment_rows}
        comments = [comment_item(row, _text(_root_of(row, by_id).id)) for row in comment_rows]
        all_comments.extend(comments)
        tasks = [
            _task_item(row, todos.get(_text(row.todo_id)))
            for row in subject_rows
            if _text(row.kind) == KIND_TASK and _text(row.todo_id)
        ]
        result.append(
            {
                "ref": report.ref,
                "default_recipients": _recipient_entries(session, access.default_recipient_ids(report, user_id)),
                "task_context": access.task_context(report),
                "comments": comments,
                "tasks": tasks,
            }
        )
    try:
        fill_missing_comment_authors(session, all_comments, strict=True)
    except Exception as exc:
        raise ReportAnnotationUnavailable("读取评论作者失败") from exc
    return {"reports": result}


def _subject_comments(session: Session, report: Report) -> dict[str, CRMSubjectInteraction]:
    rows = _load_rows(session, report.subject_type, [report.subject_id])
    return {_text(row.id): row for row in rows if _text(row.kind) == KIND_COMMENT}


def _get_row(session: Session, row_id: str) -> Optional[CRMSubjectInteraction]:
    try:
        return session.get(CRMSubjectInteraction, row_id)
    except Exception as exc:
        raise ReportAnnotationUnavailable("读取评论失败") from exc


def _same_submission(
    row: CRMSubjectInteraction,
    *,
    report: Report,
    actor: str,
    reply_to_id: Optional[str],
    content: str,
    mentions: Optional[list[dict[str, str]]],
    anchor: Optional[dict[str, Any]],
) -> bool:
    return (
        _text(row.kind) == KIND_COMMENT
        and _text(row.subject_type) == report.subject_type
        and _text(row.subject_id) == report.subject_id
        and _same_user(row.author_id, actor)
        and (_text(row.reply_to_id) or None) == reply_to_id
        and _text(row.content) == content
        and _mention_keys(row.mentions) == _mention_keys(mentions)
        and public_anchor(row.anchor) == public_anchor(anchor)
    )


def _author_name(session: Session, user_id: Any) -> str:
    try:
        from app.repositories.user_profile import user_profile_repo

        profile = user_profile_repo.get_by_user_id(session, UUID(_text(user_id)))
    except Exception as exc:
        logger.warning("读取评论人姓名失败 user_id=%s: %s", user_id, exc)
        return ""
    return _text(getattr(profile, "name", None)) if profile else ""


def create_comment(
    session: Session,
    *,
    user_id: Any,
    comment_id: str,
    subject_type: str,
    ref: str,
    content: str,
    reply_to_id: Optional[str] = None,
    anchor: Optional[Mapping[str, Any]] = None,
    mentions: Optional[Sequence[Mapping[str, Any]]] = None,
) -> SavedComment:
    """写主评论或回复。重复 id 且内容相同时返回原评论，不再通知。"""
    actor = _text(user_id)
    access = ReportAccess(session)
    report = _viewable_report(session, access, subject_type, ref, actor)
    text = _text(content)
    reply_id = _text(reply_to_id) or None
    if reply_id and anchor is not None:
        raise ReportAnnotationInvalid("回复不能带 anchor")
    if not reply_id and anchor is None:
        raise ReportAnnotationInvalid("主评论必须带 anchor")
    stored_anchor = normalize_anchor(report, anchor) if anchor is not None else None
    stored_mentions = normalize_mentions(mentions)

    comments = _subject_comments(session, report)
    parent = comments.get(reply_id) if reply_id else None
    if reply_id and parent is None:
        raise ReportAnnotationInvalid("reply_to_id 不是这份报告里的评论")

    def existing_or_conflict(row: CRMSubjectInteraction) -> SavedComment:
        if not _same_submission(
            row,
            report=report,
            actor=actor,
            reply_to_id=reply_id,
            content=text,
            mentions=stored_mentions,
            anchor=stored_anchor,
        ):
            raise ReportAnnotationConflict("评论 id 已存在")
        return _saved(session, access, report, row, comments, notify=False)

    existing = _get_row(session, comment_id)
    if existing is not None:
        return existing_or_conflict(existing)

    row = CRMSubjectInteraction(
        id=comment_id,
        subject_type=report.subject_type,
        subject_id=report.subject_id,
        kind=KIND_COMMENT,
        scene=SCENE_REPORT_ANNOTATION,
        reply_to_id=reply_id,
        author_id=actor,
        author=_author_name(session, actor),
        content=text,
        anchor=stored_anchor,
        mentions=stored_mentions,
        created_at=_now(),
    )
    session.add(row)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        existing = _get_row(session, comment_id)
        if existing is None:
            raise
        return existing_or_conflict(existing)
    comments[_text(row.id)] = row
    return _saved(session, access, report, row, comments, notify=True)


def update_comment(
    session: Session,
    *,
    user_id: Any,
    comment_id: str,
    subject_type: str,
    ref: str,
    content: str,
    mentions: Optional[Sequence[Mapping[str, Any]]] = None,
) -> SavedComment:
    """改本人评论的正文和 @ 名单，原文不变。都没变时不保存也不通知。"""
    actor = _text(user_id)
    access = ReportAccess(session)
    report = _viewable_report(session, access, subject_type, ref, actor)
    comments = _subject_comments(session, report)
    row = comments.get(_text(comment_id))
    if row is None:
        raise ReportAnnotationNotFound("评论不存在")
    if not _same_user(row.author_id, actor):
        raise ReportAnnotationForbidden("只能修改本人的评论")
    text = _text(content)
    stored_mentions = normalize_mentions(mentions)
    same_content = _text(row.content) == text
    same_people = _mention_keys(row.mentions) == _mention_keys(stored_mentions)
    if same_content and same_people and normalize_mentions(row.mentions) == stored_mentions:
        return _saved(session, access, report, row, comments, notify=False)
    row.content = text
    row.mentions = stored_mentions
    session.add(row)
    session.commit()
    should_notify = not (same_content and same_people)
    return _saved(session, access, report, row, comments, notify=should_notify, edited=should_notify)


def _saved(
    session: Session,
    access: ReportAccess,
    report: Report,
    row: CRMSubjectInteraction,
    comments: Mapping[str, CRMSubjectInteraction],
    *,
    notify: bool,
    edited: bool = False,
) -> SavedComment:
    root = _root_of(row, comments)
    item = comment_item(row, _text(root.id))
    fill_missing_comment_authors(session, [item])
    parent = comments.get(_text(row.reply_to_id)) if _text(row.reply_to_id) else None
    return SavedComment(
        item=item,
        row=row,
        report=report,
        access=access,
        parent=parent,
        root=root,
        notify=notify,
        edited=edited,
    )


def _owns_task(session: Session, todo: Any, user_id: Any) -> bool:
    from app.services.department_today_highlights import leader_oauth_id

    mine = {_user_id_key(user_id)}
    try:
        mine.add(_user_id_key(leader_oauth_id(session, user_id)))
    except Exception as exc:
        logger.warning("读取用户 oauth id 失败 user_id=%s: %s", user_id, exc)
    mine.discard("")
    holders = {
        _user_id_key(getattr(todo, "creator_id", None)),
        _user_id_key(getattr(todo, "owner_id", None)),
    }
    return bool(mine & holders)


def _find_task_link(session: Session, report: Report, todo_id: str) -> Optional[CRMSubjectInteraction]:
    try:
        return session.exec(
            select(CRMSubjectInteraction).where(
                CRMSubjectInteraction.subject_type == report.subject_type,
                CRMSubjectInteraction.subject_id == report.subject_id,
                CRMSubjectInteraction.todo_id == todo_id,
                CRMSubjectInteraction.kind == KIND_TASK,
            )
        ).first()
    except Exception as exc:
        raise ReportAnnotationUnavailable("读取任务关联失败") from exc


def attach_task(
    session: Session,
    *,
    user_id: Any,
    subject_type: str,
    ref: str,
    todo_id: str,
    anchor: Mapping[str, Any],
) -> dict[str, Any]:
    """把已建好的任务挂到报告。同一任务在同一报告只挂一次，重复挂返回第一次的记录。"""
    actor = _text(user_id)
    access = ReportAccess(session)
    report = _viewable_report(session, access, subject_type, ref, actor)
    stored_anchor = normalize_anchor(report, anchor)
    task_id = _text(todo_id)
    todo = _load_todos(session, [task_id]).get(task_id)
    if todo is None or bool(getattr(todo, "is_deleted", False)):
        raise ReportAnnotationInvalid("任务不存在或已删除")
    if not _owns_task(session, todo, actor):
        raise ReportAnnotationForbidden("只能挂自己创建或负责的任务")

    existing = _find_task_link(session, report, task_id)
    if existing is not None:
        return _task_item(existing, todo)
    row = CRMSubjectInteraction(
        id=str(uuid4()),
        subject_type=report.subject_type,
        subject_id=report.subject_id,
        kind=KIND_TASK,
        scene=SCENE_REPORT_ANNOTATION,
        author_id=actor,
        todo_id=task_id,
        anchor=stored_anchor,
        created_at=_now(),
    )
    session.add(row)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        existing = _find_task_link(session, report, task_id)
        if existing is None:
            raise
        return _task_item(existing, todo)
    return _task_item(row, todo)
