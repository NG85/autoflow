"""一线销售处理自己的结构化抽取：赞踩和忽略写在抽取行上。"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Mapping, Optional, Sequence
from zoneinfo import ZoneInfo

from sqlmodel import Session, select

from app.models.crm_skill_extract_items import CRMSkillExtractItem
from app.services.leader_intervention_actions import (
    STATUS_ADOPTED,
    interaction_fields,
)
from app.services.todo_proposal_client import query_todo_proposals
from app.services.sales_today_highlights import (
    AUDIENCE_SALES,
    ITEM_IMMEDIATE,
    ITEM_KEY_FINDING,
    ITEM_RISK,
    STATUS_SUPERSEDED,
    SUBJECT_USER,
    _text,
)

logger = logging.getLogger(__name__)

STATUS_REJECTED = "REJECTED"
DECISION_ADOPT = "adopt"
DECISION_REJECT = "reject"
_DECISION_BATCH_MAX = 100
_REJECT_REASON_MAX = 1000
# 下周待确认已下线：销售可操作的只剩立即处理（仅赞踩）和关键发现（含历史 OPEN_RISK）。
READABLE_ITEM_TYPES = frozenset({ITEM_IMMEDIATE, ITEM_KEY_FINDING, ITEM_RISK})
DECISION_ITEM_TYPES = frozenset({ITEM_IMMEDIATE, ITEM_KEY_FINDING, ITEM_RISK})
_V2_SOURCES = frozenset({"todo", "proposal", "suggestion"})


def _now() -> datetime:
    return datetime.now(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None)


def _decision_patch(item: Mapping[str, Any]) -> dict[str, Any]:
    action = _text(item.get("action"))
    if action not in (DECISION_ADOPT, DECISION_REJECT):
        raise ValueError(f"unsupported decision: {action}")
    adopted_todo_id = _text(item.get("adopted_todo_id")) or None
    reject_reason = _text(item.get("reject_reason")) or None
    if reject_reason:
        reject_reason = reject_reason[:_REJECT_REASON_MAX]
    if action == DECISION_ADOPT:
        return {
            "unique_id": _text(item.get("unique_id")),
            "status": STATUS_ADOPTED,
            "adopted_todo_id": adopted_todo_id,
            "reject_reason": None,
        }
    return {
        "unique_id": _text(item.get("unique_id")),
        "status": STATUS_REJECTED,
        "adopted_todo_id": None,
        "reject_reason": reject_reason,
    }


def _item_type(row: Any) -> str:
    return _text(getattr(row, "item_type", None))


def _is_readable(row: Any) -> bool:
    return _item_type(row) in READABLE_ITEM_TYPES


def _payload(row: Any) -> dict[str, Any]:
    raw = getattr(row, "payload", None)
    return raw if isinstance(raw, dict) else {}


def _v2_source(row: Any) -> str:
    source = _text(_payload(row).get("source")).lower()
    return source if source in _V2_SOURCES else ""


def _is_decidable(row: Any) -> bool:
    item_type = _item_type(row)
    if item_type not in DECISION_ITEM_TYPES:
        return False
    source = _v2_source(row)
    if item_type == ITEM_IMMEDIATE and not source:
        return False
    if source == "todo" and (
        _text(getattr(row, "adopted_todo_id", None))
        or _text(getattr(row, "status", None)).upper() == "ADOPTED"
    ):
        return False
    if source in {"proposal", "suggestion"} and (
        _text(getattr(row, "adopted_todo_id", None))
        or _text(getattr(row, "status", None)).upper() == "ADOPTED"
        or _text(_payload(row).get("proposal_status")).upper() == "ACCEPTED"
    ):
        return False
    return True


def _accepted_suggestion_refs(rows: Sequence[Any], authorization: Optional[str]) -> set[str]:
    """Auto-promoted suggestion proposals are task-bound; reject ignore/convert writes."""
    refs: list[str] = []
    for row in rows:
        if _v2_source(row) != "suggestion":
            continue
        unique_id = _text(getattr(row, "unique_id", None))
        if unique_id and unique_id not in refs:
            refs.append(unique_id)
    if not refs:
        return set()
    token = _text(authorization)
    if not token:
        logger.warning("查询建议提案状态缺少登录态 refs=%s", refs)
        return set(refs)
    try:
        data = query_todo_proposals(
            {
                "source_ref_ids": refs,
                "proposal_source": ["EXTRACT_ADOPT"],
                "proposal_statuses": ["CANDIDATE", "ACCEPTED"],
                "page": 1,
                "page_size": max(100, len(refs)),
            },
            authorization=token,
        )
    except Exception as exc:
        logger.warning("查询建议提案状态失败 refs=%s: %s", refs, exc)
        return set(refs)
    items = data.get("items") if isinstance(data, Mapping) else None
    if not isinstance(items, list):
        logger.warning("查询建议提案状态返回异常 refs=%s", refs)
        return set(refs)
    accepted: set[str] = set()
    for entry in items:
        if not isinstance(entry, Mapping):
            continue
        if _text(entry.get("proposal_status")).upper() != "ACCEPTED":
            continue
        source_ref_id = _text(entry.get("source_ref_id"))
        if source_ref_id:
            accepted.add(source_ref_id)
    return accepted


def _is_own_extract(row: Any, oauth_user_id: str) -> bool:
    owner = _text(oauth_user_id)
    if not owner or row is None:
        return False
    if int(getattr(row, "is_deleted", 0) or 0) != 0:
        return False
    if _text(getattr(row, "status", None)).upper() == STATUS_SUPERSEDED:
        return False
    if _text(getattr(row, "subject_type", None)).upper() != SUBJECT_USER:
        return False
    if _text(getattr(row, "audience", None)).lower() != AUDIENCE_SALES:
        return False
    return _text(getattr(row, "subject_id", None)) == owner


def load_own_highlight_item(
    session: Session,
    oauth_user_id: str,
    unique_id: str,
) -> Optional[CRMSkillExtractItem]:
    """当前用户自己的、可操作的销售抽取（立即处理、关键发现）。下周待确认已下线。否则 None。"""
    item_id = _text(unique_id)
    owner = _text(oauth_user_id)
    if not item_id or not owner:
        return None
    row = session.exec(
        select(CRMSkillExtractItem).where(CRMSkillExtractItem.unique_id == item_id)
    ).first()
    if not _is_own_extract(row, owner) or not _is_readable(row):
        return None
    return row


def save_sales_highlight_decisions(
    session: Session,
    oauth_user_id: str,
    user_id: Any,
    items: Sequence[Mapping[str, Any]],
    *,
    authorization: Optional[str] = None,
) -> dict[str, Any]:
    """批量采纳或拒绝本地状态。正式任务走转任务。旧立即处理、已绑定任务、已转正提案/suggestion，以及不是自己的条目，ok 为 false。"""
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
    accepted_suggestions = _accepted_suggestion_refs(found_rows, authorization)
    results: list[dict[str, Any]] = []
    writable: list[tuple[dict[str, Any], Any]] = []
    for item in normalized:
        current = found.get(item["unique_id"])
        if (
            current is None
            or not _is_own_extract(current, oauth_user_id)
            or not _is_decidable(current)
            or item["unique_id"] in accepted_suggestions
        ):
            results.append({"unique_id": item["unique_id"], "ok": False})
            continue
        writable.append((item, current))
    applied = False
    for item, current in writable:
        before = interaction_fields(current)
        # 无预建提案走 base-api 创建任务后，可通过 adopt + adopted_todo_id 回绑；未传时保留原值
        if item["status"] == STATUS_ADOPTED:
            current.status = STATUS_ADOPTED
            if item["adopted_todo_id"]:
                current.adopted_todo_id = item["adopted_todo_id"]
            current.reject_reason = None
        else:
            current.status = item["status"]
            current.adopted_todo_id = None
            current.reject_reason = item["reject_reason"]
        current.updated_at = _now()
        session.add(current)
        applied = True
        after = interaction_fields(current)
        logger.info(
            "销售抽取决定 unique_id=%s user_id=%s before=%s after=%s",
            item["unique_id"],
            user_id,
            before,
            after,
        )
        results.append({"unique_id": item["unique_id"], "ok": True, **after})
    if applied:
        session.commit()
    return {"results": results}
