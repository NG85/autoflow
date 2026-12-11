"""例会复盘抽取的赞踩、采纳和任务。经营事项只赞踩，员工待办还可以采纳和挂任务。

管理评价抽取走同一套写入，但只有 CXO 今日重点的接收人能看、能改。被评价的人只要也是 CXO，一样能看。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Mapping, Optional, Sequence

from sqlalchemy import text
from sqlmodel import Session, select

from app.models.crm_skill_extract_items import CRMSkillExtractItem
from app.services.extract_todo_proposals import SCENE_MEETING, proposal_eligible
from app.services.leader_intervention_actions import (
    STATUS_ADOPTED,
    _decision_patch,
    _now,
    interaction_fields,
    require_active_todo,
    save_feedback,
)
from app.services.subject_interaction import (
    SCENE_LEADER_MEETING_REVIEW,
    SUBJECT_LEADER_MEETING_REVIEW,
    append_todo_id,
    load_task_summaries,
    load_threads,
    save_subject_comments,
)
from app.utils.crm_comments import (
    comment_message_tail,
    comment_notify_lines,
    comment_subject_label,
    resolve_comment_notify_recipients,
)

logger = logging.getLogger(__name__)

ITEM_EVENT = "MANAGEMENT_EVENT"
ITEM_TODO = "EMPLOYEE_TODO_CANDIDATE"
_CXO_ITEM_TYPES = frozenset({"LEADER_BEHAVIOR_COACHING"})
_CXO_SECTIONS = {"LEADER_BEHAVIOR_COACHING": "leader_behavior_coaching"}
_DECISION_BATCH_MAX = 100


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


# 例会一般是本部门的，最多再上一级。再往上不插手这类管理细节。
_REPORTING_CHAIN_LEVELS = 2
# 公司级管理人员：经营层、业务管理员、系统管理员。可以看，不能改。
# 例会复盘还没有 data-scope 实体和策略，先按角色认，不查 global。
_COMPANY_MANAGER_ROLES = frozenset({"biz_admin", "executive", "sys_admin"})


def _identity_tokens(*values: Any) -> set[str]:
    tokens: set[str] = set()
    for value in values:
        if isinstance(value, (list, tuple, set)):
            tokens.update(_identity_tokens(*value))
            continue
        text = _text(value).lower()
        if not text:
            continue
        tokens.add(text)
        compact = text.replace("-", "")
        if compact:
            tokens.add(compact)
    return tokens


def reporting_leader_tokens(session: Session, uploader_oauth_id: str) -> set[str]:
    """上传人汇报链上上级的 open_id。查不到或失败时为空，不因此放行。"""
    from app.repositories.user_profile import user_profile_repo
    from app.services.oauth_service import oauth_client

    profile = user_profile_repo.get_by_oauth_user_id(session, uploader_oauth_id)
    user_id = _text(getattr(profile, "user_id", None)) if profile is not None else ""
    if not user_id:
        return set()
    try:
        leaders = oauth_client.get_reporting_chain_leaders(
            base_user_id=user_id,
            max_levels=_REPORTING_CHAIN_LEVELS,
        )
    except Exception as exc:
        logger.warning("例会复盘查询汇报链失败 owner=%s: %s", uploader_oauth_id, exc)
        return set()
    return _identity_tokens(*(leader.get("open_id") for leader in leaders or []))


def viewer_is_company_manager(user_id: Any) -> bool:
    """公司级管理人员。角色查询失败时不放开。"""
    from uuid import UUID

    from app.services.oauth_service import oauth_client

    if isinstance(user_id, UUID):
        uid = user_id
    else:
        try:
            uid = UUID(str(user_id)) if user_id else None
        except (TypeError, ValueError):
            return False
    if uid is None:
        return False
    try:
        found = oauth_client.query_user_roles_and_permissions(user_id=uid)
    except Exception as exc:
        logger.warning("查询公司级角色失败 user_id=%s: %s", uid, exc)
        return False
    roles = found.get("roles") if isinstance(found, Mapping) else None
    codes = {
        _text(role.get("code")).lower()
        for role in roles or []
        if isinstance(role, Mapping) and _text(role.get("code"))
    }
    return bool(codes & _COMPANY_MANAGER_ROLES)


def can_manage_uploader(
    session: Session,
    viewer_oauth_id: str,
    uploader_oauth_id: str,
    viewer_open_ids: Sequence[str] = (),
    cache: Optional[dict[str, set[str]]] = None,
) -> bool:
    """上传人本人，或其汇报链上的上级。"""
    owner = _text(uploader_oauth_id)
    viewer = _text(viewer_oauth_id)
    if not owner or not viewer:
        return False
    if _identity_tokens(viewer) & _identity_tokens(owner):
        return True
    remembered = cache if cache is not None else {}
    if owner not in remembered:
        remembered[owner] = reporting_leader_tokens(session, owner)
    return bool(_identity_tokens(viewer, viewer_open_ids) & remembered[owner])


def report_submitter_id(
    session: Session,
    report_id: str,
    cache: Optional[dict[str, str]] = None,
) -> str:
    """提交人是 bi_reports.created_by。读不到时为空，不因此放行。"""
    rid = _text(report_id)
    remembered = cache if cache is not None else {}
    if not rid:
        return ""
    if rid in remembered:
        return remembered[rid]
    submitter = ""
    try:
        found = session.execute(
            text(
                "SELECT created_by FROM bi_reports "
                "WHERE report_id = :report_id "
                "ORDER BY updated_at DESC, id DESC LIMIT 1"
            ),
            {"report_id": rid},
        ).first()
        raw = found[0] if found is not None else None
        if isinstance(raw, str):
            submitter = raw.strip()
    except Exception as exc:
        logger.warning("例会复盘读取提交人失败 report_id=%s: %s", rid, exc)
        submitter = ""
    remembered[rid] = submitter
    return submitter


def _is_live_review_row(row: Any, *, todo_only: bool) -> bool:
    if row is None:
        return False
    if int(getattr(row, "is_deleted", 0) or 0) != 0:
        return False
    if _text(getattr(row, "status", None)).upper() == "SUPERSEDED":
        return False
    if _text(getattr(row, "subject_type", None)).upper() != "USER":
        return False
    item_type = _text(getattr(row, "item_type", None))
    if item_type in _CXO_ITEM_TYPES:
        return True
    allowed = (ITEM_TODO,) if todo_only else (ITEM_EVENT, ITEM_TODO)
    return item_type in allowed


def _source_report_id(session: Session, row: Any) -> str:
    """提交人挂在原例会复盘上。管理评价行的来源是洞察，先换成 period_key。"""
    source = _text(getattr(row, "source_report_unique_id", None))
    if _text(getattr(row, "item_type", None)) not in _CXO_ITEM_TYPES or not source:
        return source
    from app.models.crm_entity_insight import CRMEntityInsight

    found = session.exec(
        select(CRMEntityInsight).where(CRMEntityInsight.unique_id == source)
    ).first()
    return _text(getattr(found, "period_key", None))


def viewer_can_read_cxo_extracts(
    session: Session,
    rows: Sequence[Any],
    *,
    user_id: Any,
    oauth_id: str,
    open_ids: Sequence[str] = (),
) -> bool:
    """管理评价抽取给三类公司管理员，以及评价卡生效名单里的人。

    单独配置评价卡名单后，名单外的人不能靠 CXO 今日重点名单进来。
    经营层、业务管理员、系统管理员仍然能看，不一定收到评价卡。
    """
    del rows
    from app.services.company_today_highlights import viewer_is_company_highlight_recipient
    from app.services.notification_registry import SCENE_LEADER_MEETING_REVIEW_CXO_CARD

    if viewer_is_company_manager(user_id):
        return True
    return viewer_is_company_highlight_recipient(
        session, user_id, oauth_id, open_ids, scene=SCENE_LEADER_MEETING_REVIEW_CXO_CARD
    )


def _matches(
    session: Session,
    row: Optional[CRMSkillExtractItem],
    viewer_oauth_id: str,
    viewer_open_ids: Sequence[str],
    *,
    todo_only: bool,
    cache: dict[str, set[str]],
    submitter_cache: Optional[dict[str, str]] = None,
    viewer_user_id: str = "",
) -> bool:
    if not _is_live_review_row(row, todo_only=todo_only):
        return False
    if _text(getattr(row, "item_type", None)) in _CXO_ITEM_TYPES:
        return viewer_can_read_cxo_extracts(
            session,
            [row],
            user_id=viewer_user_id,
            oauth_id=viewer_oauth_id,
            open_ids=viewer_open_ids,
        )
    if not _text(viewer_oauth_id):
        return False
    if can_manage_uploader(
        session,
        viewer_oauth_id,
        _text(getattr(row, "subject_id", None)),
        viewer_open_ids,
        cache,
    ):
        return True
    submitter = report_submitter_id(
        session,
        _source_report_id(session, row),
        submitter_cache,
    )
    if not submitter:
        return False
    return bool(_identity_tokens(viewer_oauth_id, viewer_open_ids) & _identity_tokens(submitter))


def select_visible_rows(
    session: Session,
    rows: Sequence[Any],
    viewer_oauth_id: str,
    viewer_open_ids: Sequence[str] = (),
    *,
    company_manager: bool = False,
) -> tuple[list[Any], bool]:
    """返回未作废的抽取，以及当前用户能不能改。查看不看身份。"""
    del company_manager
    live = [row for row in rows if _is_live_review_row(row, todo_only=False)]
    cache: dict[str, set[str]] = {}
    submitter_cache: dict[str, str] = {}
    manageable = [
        row
        for row in live
        if _matches(
            session,
            row,
            viewer_oauth_id,
            viewer_open_ids,
            todo_only=False,
            cache=cache,
            submitter_cache=submitter_cache,
        )
    ]
    visible = live
    visible_ids = {_text(getattr(row, "unique_id", None)) for row in visible}
    manageable_ids = {_text(getattr(row, "unique_id", None)) for row in manageable}
    can_manage = bool(visible_ids) and visible_ids <= manageable_ids
    return visible, can_manage


def load_meeting_review_item(
    session: Session,
    oauth_id: str,
    unique_id: str,
    *,
    todo_only: bool = False,
    open_ids: Sequence[str] = (),
    viewer_user_id: str = "",
) -> Optional[CRMSkillExtractItem]:
    """负责人、提交人或汇报链上级的经营事项、员工待办。管理评价抽取只给 CXO。todo_only 时经营事项不算。"""
    item_id = _text(unique_id)
    if not item_id:
        return None
    if not _text(oauth_id) and not _text(viewer_user_id):
        return None
    row = session.exec(
        select(CRMSkillExtractItem).where(CRMSkillExtractItem.unique_id == item_id)
    ).first()
    if not _matches(
        session,
        row,
        oauth_id,
        open_ids,
        todo_only=todo_only,
        cache={},
        submitter_cache={},
        viewer_user_id=viewer_user_id,
    ):
        return None
    return row


def save_meeting_review_feedback(
    session: Session,
    row: CRMSkillExtractItem,
    *,
    user_id: str,
    feedback: Optional[str],
    feedback_comment: Optional[str],
) -> dict[str, Any]:
    """经营事项和员工待办都能赞踩。不改采纳状态。"""
    return save_feedback(
        session,
        row,
        user_id=user_id,
        feedback=feedback,
        feedback_comment=feedback_comment,
    )


def save_meeting_review_decisions(
    session: Session,
    oauth_id: str,
    items: Sequence[Mapping[str, Any]],
    open_ids: Sequence[str] = (),
    viewer_user_id: str = "",
) -> dict[str, Any]:
    """只采纳或拒绝本地状态。正式任务走转任务。经营事项、无权限的条目 ok 为 false。"""
    if not items or len(items) > _DECISION_BATCH_MAX:
        raise ValueError("decision batch size must be 1..100")
    normalized = [_decision_patch(item) for item in items]
    ids = [item["unique_id"] for item in normalized]
    if any(not item_id for item_id in ids) or len(ids) != len(set(ids)):
        raise ValueError("unique_id must be present and unique")
    found_rows = session.exec(
        select(CRMSkillExtractItem).where(CRMSkillExtractItem.unique_id.in_(ids))
    ).all()
    if not isinstance(found_rows, list):
        found_rows = []
    found = {_text(getattr(row, "unique_id", None)): row for row in found_rows}
    results: list[dict[str, Any]] = []
    writable: list[tuple[dict[str, Any], Any]] = []
    applied = False
    cache: dict[str, set[str]] = {}
    submitter_cache: dict[str, str] = {}
    for item in normalized:
        current = found.get(item["unique_id"])
        if current is None or not _matches(
            session,
            current,
            oauth_id,
            open_ids,
            todo_only=True,
            cache=cache,
            submitter_cache=submitter_cache,
            viewer_user_id=viewer_user_id,
        ):
            results.append({"unique_id": item["unique_id"], "ok": False})
            continue
        writable.append((item, current))
    for item, current in writable:
        # decision 前端只用于忽略；adopt 仅改本地 status，不写 adopted_todo_id
        if item["status"] == STATUS_ADOPTED and (
            proposal_eligible(SCENE_MEETING, current)
            or _text(getattr(current, "item_type", None)) == ITEM_TODO
        ):
            current.status = STATUS_ADOPTED
            current.reject_reason = None
        else:
            current.status = item["status"]
            current.adopted_todo_id = None
            current.reject_reason = item["reject_reason"]
        current.updated_at = _now()
        session.add(current)
        applied = True
        results.append({"unique_id": item["unique_id"], "ok": True, **interaction_fields(current)})
    if applied:
        session.commit()
    return {"results": results}


def link_meeting_review_task(
    session: Session,
    row: CRMSkillExtractItem,
    *,
    user_id: str,
    todo_id: str,
    adopt: bool,
) -> dict[str, Any]:
    """把已建好的任务挂到员工待办上。adopt 为 true 时同时标为已采纳。"""
    task_id = require_active_todo(session, todo_id)
    append_todo_id(
        session,
        subject_type=SUBJECT_LEADER_MEETING_REVIEW,
        subject_id=_text(getattr(row, "unique_id", None)),
        scene=SCENE_LEADER_MEETING_REVIEW,
        actor_user_id=_text(user_id),
        todo_id=task_id,
    )
    if adopt:
        row.status = STATUS_ADOPTED
        row.adopted_todo_id = task_id
        row.reject_reason = None
        row.updated_at = _now()
        session.add(row)
    session.commit()
    logger.info(
        "例会复盘关联任务 unique_id=%s todo_id=%s user_id=%s adopt=%s",
        row.unique_id,
        task_id,
        user_id,
        adopt,
    )
    return {
        "unique_id": _text(row.unique_id),
        "todo_id": task_id,
        "adopted": bool(adopt),
        "status": interaction_fields(row)["status"],
    }


def local_user_id_for_oauth(session: Session, oauth_user_id: str) -> str:
    """抽取行上的 subject_id 是 oauth id，评论提醒用本地 user id。"""
    from app.repositories.user_profile import user_profile_repo

    oauth_id = _text(oauth_user_id)
    if not oauth_id:
        return ""
    profile = user_profile_repo.get_by_oauth_user_id(session, oauth_id)
    return _text(getattr(profile, "user_id", None)) if profile is not None else ""


def _row_payload(row: Any) -> dict[str, Any]:
    raw = getattr(row, "payload", None)
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8")
    if isinstance(raw, str) and raw.strip():
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return {}
    return raw if isinstance(raw, dict) else {}


def _comment_link_text(row: Any) -> str:
    payload = _row_payload(row)
    if _text(getattr(row, "item_type", None)) == ITEM_EVENT:
        parts = [
            _text(payload.get("business_object")),
            _text(payload.get("management_issue")),
        ]
        text = comment_subject_label(*parts, separator=" · ")
    else:
        text = comment_subject_label(payload.get("assignee_name"), payload.get("action"), separator=" ")
    return text or comment_subject_label(payload.get("claim")) or "例会复盘"


def _comment_preview(content: Any) -> str:
    preview = _text(content)
    if len(preview) > 200:
        return preview[:197] + "..."
    return preview


def notify_meeting_review_comments(
    session: Session,
    row: CRMSkillExtractItem,
    *,
    current_user_id: str,
    author: str,
    comments: Sequence[Mapping[str, Any]],
    saved_comments: Sequence[Mapping[str, Any]],
    recipient_user_ids: Optional[Sequence[Any]] = None,
) -> None:
    """保存成功后推送。失败不影响已保存的评论。

    未指定接收人时，顶层评论发给上传人，回复发给被回复作者。
    指定了非空名单则只发给这些人。点名写在正文里，名单不落库。
    """
    try:
        from app.services.platform_notification_service import platform_notification_service
        from app.utils.push_page_urls import build_leader_meeting_review_section_url

        saved_by_id: dict[str, Mapping[str, Any]] = {}
        for raw in saved_comments or []:
            if not isinstance(raw, Mapping):
                continue
            comment_id = _text(raw.get("id"))
            if comment_id:
                saved_by_id[comment_id] = raw

        author_name = _text(author) or "有人"
        actor = _text(current_user_id)
        uploader_user_id = local_user_id_for_oauth(session, getattr(row, "subject_id", None))
        item_type = _text(getattr(row, "item_type", None))
        section = _CXO_SECTIONS.get(item_type)
        if section is None:
            section = "management_events" if item_type == ITEM_EVENT else "employee_todo_candidates"
        report_day = getattr(row, "report_date", None)
        day = report_day.isoformat() if hasattr(report_day, "isoformat") else _text(report_day)[:10]
        source_id = _text(getattr(row, "source_report_unique_id", None))
        if item_type in _CXO_ITEM_TYPES:
            from app.utils.push_page_urls import build_leader_meeting_cxo_section_url

            url = build_leader_meeting_cxo_section_url(source_id, section)
            scene_name = "例会管理评价"
            uploader_user_id = ""
        else:
            url = build_leader_meeting_review_section_url(source_id, day, section)
            scene_name = "例会复盘"
        link_text = _comment_link_text(row)

        for item in comments or []:
            if not isinstance(item, Mapping):
                continue
            comment_id = _text(item.get("id"))
            saved = saved_by_id.get(comment_id) if comment_id else None
            edited = saved is not None
            reply_to_id = _text(item.get("reply_to_id"))
            if not reply_to_id and saved is not None:
                reply_to_id = _text(saved.get("reply_to_id"))
            preview = _comment_preview(item.get("content")) or "--"
            suffix = "（编辑过）" if edited else ""
            parent_content = ""
            if reply_to_id:
                parent = saved_by_id.get(reply_to_id) or {}
                default_recipient = _text(parent.get("author_id"))
                parent_content = _text(parent.get("content"))
                label = "回复"
            else:
                default_recipient = uploader_user_id
                label = "评论"
            tail = comment_message_tail(
                content=preview,
                parent_content=parent_content,
                include_parent=bool(reply_to_id),
                label=label,
            )
            recipients = resolve_comment_notify_recipients(
                specified=recipient_user_ids,
                default_user_id=default_recipient,
                current_user_id=actor,
            )
            if not recipients:
                logger.info(
                    "leader_meeting_review_comment notify skipped: unique_id=%s, reply_to_id=%s, reason=invalid_recipient_or_self_notification",
                    getattr(row, "unique_id", None),
                    reply_to_id or None,
                )
                continue
            for recipient_user_id in recipients:
                header, sentence = comment_notify_lines(
                    author_name=author_name,
                    scene=scene_name,
                    entity_name=link_text,
                    recipient_user_id=recipient_user_id,
                    addressed_user_id=default_recipient,
                    is_reply=bool(reply_to_id),
                    suffix=suffix,
                )
                lines = [header, sentence]
                if url:
                    lines.append(f"[{link_text}]({url})")
                lines.extend(tail)
                text = "\n".join(lines) + "\n"
                platform_notification_service.send_leader_meeting_review_comment_notification(
                    session,
                    recipient_user_id=recipient_user_id,
                    message_text=text,
                )
                logger.info(
                    "leader_meeting_review_comment notify sent: unique_id=%s, kind=%s, recipient_user_id=%s, author_name=%s",
                    getattr(row, "unique_id", None),
                    "reply" if reply_to_id else "comment",
                    recipient_user_id,
                    author_name,
                )
    except Exception as exc:
        logger.warning("发送例会复盘评论提醒失败（不影响保存评论）：%s", exc)


def save_meeting_review_comments(
    session: Session,
    row: CRMSkillExtractItem,
    *,
    user_id: str,
    author: str,
    comments: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """经营事项和员工待办都能评论、回复。带 id 时只改本人那条的正文。"""
    return save_subject_comments(
        session,
        subject_type=SUBJECT_LEADER_MEETING_REVIEW,
        subject_id=_text(getattr(row, "unique_id", None)),
        scene=SCENE_LEADER_MEETING_REVIEW,
        actor_user_id=_text(user_id),
        author=author,
        comments=comments,
    )


def attach_todo_tasks(session: Session, rows: Sequence[Any], assembled: dict[str, Any]) -> None:
    """评论写进两类条目。已挂上的任务摘要只写进员工待办。"""
    grouped = assembled.get("items") or {}
    items = [item for section in grouped.values() if isinstance(section, list) for item in section]
    if not items:
        return
    known = {_text(getattr(row, "unique_id", None)) for row in rows}
    paired: list[tuple[dict[str, Any], str]] = []
    subject_ids: list[str] = []
    for item in items:
        subject_id = _text(item.get("unique_id"))
        if subject_id not in known:
            subject_id = ""
        paired.append((item, subject_id))
        if subject_id:
            subject_ids.append(subject_id)
    threads = load_threads(session, SUBJECT_LEADER_MEETING_REVIEW, subject_ids)
    todo_ids: list[str] = []
    for thread in threads.values():
        todo_ids.extend(thread.get("todo_ids") or [])
    summaries = load_task_summaries(session, todo_ids)
    for item, subject_id in paired:
        thread = threads.get(subject_id) or {}
        item["comments"] = list(thread.get("comments") or [])
        if "tasks" not in item:
            continue
        item["tasks"] = [
            summaries.get(task_id)
            or {
                "unique_id": task_id,
                "title": None,
                "owner_id": None,
                "owner_name": None,
                "due_date": None,
                "status": None,
                "ai_status": None,
            }
            for task_id in thread.get("todo_ids") or []
        ]
