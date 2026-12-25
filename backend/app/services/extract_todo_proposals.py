"""抽取转任务：接受 Aldebaran 抽取时预建的候选提案。

候选提案由 Aldebaran 在落抽取时创建。本服务不兜底新建提案。
有候选时：按 source_ref_id query → 可选 update → accept，回写 extract。
无候选时：返回明确错误，由前端改走 base-api 建任务；介入/例会再经挂任务回绑。
列表 enrich 会返回 ``todo_proposals_status``（ok / skipped / failed），仅 ``ok`` 时
``todo_proposal: null`` 才表示确认无提案。
拜访复盘来源是 EXTRACT_ADOPT_POSTVISIT，其余抽取是 EXTRACT_ADOPT。
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any, Mapping, Optional
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.services.todo_proposal_client import (
    ProposalAuthError,
    TodoProposalError,
    accept_todo_proposals,
    query_todo_proposals,
    update_todo_proposals,
)


class ProposalMissingError(ValueError):
    """抽取上没有可转正的候选提案。路由映射为 HTTP 409，前端应改走 base-api 建任务。"""

logger = logging.getLogger(__name__)

SCENE_VISIT = "visit_recap"
SCENE_SALES = "sales_highlight"
SCENE_INTERVENTION = "leader_intervention"
SCENE_MEETING = "leader_meeting_review"

_PROPOSAL_IDENTITY = {
    SCENE_VISIT: {
        "proposal_source": "EXTRACT_ADOPT_POSTVISIT",
        "sub_source": "USER_ADOPT",
        "source_ref_type": "postvisit_extract_item",
    },
    SCENE_SALES: {
        "proposal_source": "EXTRACT_ADOPT",
        "sub_source": "USER_ADOPT",
        "source_ref_type": "skill_extract_item",
    },
    SCENE_INTERVENTION: {
        "proposal_source": "EXTRACT_ADOPT",
        "sub_source": "USER_ADOPT",
        "source_ref_type": "skill_extract_item",
    },
    SCENE_MEETING: {
        "proposal_source": "EXTRACT_ADOPT",
        "sub_source": "USER_ADOPT",
        "source_ref_type": "skill_extract_item",
    },
}

# 与 Aldebaran extract_todo_proposal_bridge 入池范围对齐。
_POSTVISIT_ELIGIBLE = frozenset(
    {"SUGGESTED_ACTION", "NEXT_VISIT_PLAN", "KEY_GAP", "BUSINESS_CHANGE"}
)
_SALES_ELIGIBLE = frozenset({"KEY_FINDING", "OPEN_RISK", "IMMEDIATE_ACTION"})
_V2_SOURCES = frozenset({"todo", "proposal", "suggestion"})
_INTERVENTION_ELIGIBLE = frozenset({"TODAY_INTERVENTION"})
_MEETING_ELIGIBLE = frozenset({"EMPLOYEE_TODO_CANDIDATE"})

_PRIORITY = {
    "P0": "HIGH",
    "URGENT": "HIGH",
    "HIGH": "HIGH",
    "P1": "MEDIUM",
    "MEDIUM": "MEDIUM",
    "P2": "LOW",
    "LOW": "LOW",
}
_DUE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2})?)?$")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_CANDIDATE = "CANDIDATE"
_ACCEPTED = "ACCEPTED"
_QUERY_STATUSES = [_CANDIDATE, _ACCEPTED]

TODO_PROPOSALS_STATUS_OK = "ok"
TODO_PROPOSALS_STATUS_SKIPPED = "skipped"
TODO_PROPOSALS_STATUS_FAILED = "failed"


class ProposalPromoteRequest(BaseModel):
    """转任务时可选的覆盖。不传就按抽取时写入的提案接受。"""

    title: Optional[str] = Field(default=None, max_length=500)
    description: Optional[str] = Field(default=None, max_length=4000)
    due_date: Optional[str] = Field(default=None, max_length=40)
    priority: Optional[str] = Field(default=None, max_length=16)
    owners: Optional[list[dict[str, str]]] = None
    owner_ids: Optional[list[str]] = None


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if value is None or isinstance(value, (dict, list)):
        return ""
    return str(value).strip()


def _now() -> datetime:
    return datetime.now(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None)


def _payload(row: Any) -> dict[str, Any]:
    raw = getattr(row, "payload", None)
    return raw if isinstance(raw, dict) else {}


def _row_item_type(row: Any) -> str:
    if isinstance(row, Mapping):
        return _text(row.get("item_type")).upper()
    return _text(getattr(row, "item_type", None)).upper()


def _row_payload(row: Any) -> dict[str, Any]:
    if isinstance(row, Mapping):
        raw = row.get("payload")
        if isinstance(raw, dict):
            return raw
        return dict(row)
    return _payload(row)


def _v2_source(row: Any) -> str:
    source = _text(_row_payload(row).get("source")).lower()
    return source if source in _V2_SOURCES else ""


def _bound_todo(row: Any) -> bool:
    payload = _row_payload(row)
    adopted = ""
    if isinstance(row, Mapping):
        adopted = _text(row.get("adopted_todo_id"))
        status = _text(row.get("status")).upper()
    else:
        adopted = _text(getattr(row, "adopted_todo_id", None))
        status = _text(getattr(row, "status", None)).upper()
    if adopted:
        return True
    if _v2_source(row) == "todo" and status == "ADOPTED":
        return True
    return False


def _person_id_variants(owner_id: str) -> list[str]:
    raw = _text(owner_id)
    if not raw:
        return []
    variants = [raw]
    compact = raw.replace("-", "")
    if compact and compact != raw:
        variants.append(compact)
    return variants


def _owner_matches(proposal: Any, subject_id: str) -> bool:
    """Only the primary owner_id is trusted; owner_ids/owners do not widen."""
    owner_value = (
        proposal.get("owner_id") if isinstance(proposal, Mapping) else proposal
    )
    owner = _text(owner_value)
    subject = _text(subject_id)
    if not owner or not subject:
        return False
    return bool(set(_person_id_variants(owner)) & set(_person_id_variants(subject)))


def proposal_eligible(scene: str, row: Any) -> bool:
    """销售侧：新三枚举可转任务行，以及历史关键发现。已对上任务的 todo 不转。"""
    item_type = _row_item_type(row)
    if scene == SCENE_VISIT:
        return item_type in _POSTVISIT_ELIGIBLE
    if scene == SCENE_SALES:
        source = _v2_source(row)
        if item_type in {"IMMEDIATE_ACTION", "KEY_FINDING"} and source:
            if source == "todo" and _bound_todo(row):
                return False
            return source in {"todo", "proposal", "suggestion"}
        if item_type == "IMMEDIATE_ACTION":
            return False
        return item_type in {"KEY_FINDING", "OPEN_RISK"}
    if scene == SCENE_MEETING:
        return item_type in _MEETING_ELIGIBLE
    if scene == SCENE_INTERVENTION:
        return item_type in _INTERVENTION_ELIGIBLE
    return False


def enrich_grouped_items_with_todo_proposals(
    grouped_items: Mapping[str, Any],
    *,
    scene: str,
    authorization: Optional[str],
    subject_id: str = "",
) -> str:
    """给列表里的可转任务条目挂上 ``todo_proposal``（摘要或 null）。

    返回 ``todo_proposals_status``：
    - ``ok``：已成功查询；此时 ``todo_proposal: null`` 表示确认无提案，可走 base-api
    - ``skipped``：无用户鉴权，未查询
    - ``failed``：提案服务失败；此时行上的 null **不能**当成无提案

    有 ``proposal_id`` → 前端走 promote。
    """
    if not isinstance(grouped_items, Mapping) or scene not in _PROPOSAL_IDENTITY:
        return TODO_PROPOSALS_STATUS_OK
    candidates: list[dict[str, Any]] = []
    for section in grouped_items.values():
        if not isinstance(section, list):
            continue
        for item in section:
            if not isinstance(item, dict):
                continue
            if not proposal_eligible(scene, item):
                item.pop("todo_proposal", None)
                continue
            candidates.append(item)
            item["todo_proposal"] = None
    if not candidates:
        return TODO_PROPOSALS_STATUS_OK
    token = _text(authorization)
    if not token:
        return TODO_PROPOSALS_STATUS_SKIPPED
    proposal_ids = [
        pid
        for pid in (_text(item.get("proposal_id")) for item in candidates)
        if pid
    ]
    unique_ids = [
        uid
        for item in candidates
        if not _text(item.get("proposal_id"))
        for uid in [_text(item.get("unique_id"))]
        if uid
    ]
    try:
        by_id = (
            _query_proposals_by_ids(proposal_ids, authorization=token)
            if proposal_ids
            else {}
        )
        by_ref = (
            _query_proposals_by_source_refs(
                unique_ids,
                proposal_source=_PROPOSAL_IDENTITY[scene]["proposal_source"],
                authorization=token,
            )
            if unique_ids
            else {}
        )
    except (ProposalAuthError, TodoProposalError) as exc:
        logger.warning("列表挂载提案失败 scene=%s: %s", scene, exc)
        return TODO_PROPOSALS_STATUS_FAILED
    owner = _text(subject_id)
    for item in candidates:
        proposal_id = _text(item.get("proposal_id"))
        summary = by_id.get(proposal_id) if proposal_id else by_ref.get(_text(item.get("unique_id")))
        if summary is None:
            if proposal_id:
                item["proposal_id"] = None
                item["proposal_source"] = None
            continue
        status = _text(summary.get("proposal_status")).upper()
        if status not in {_CANDIDATE, _ACCEPTED}:
            item["proposal_id"] = None
            item["proposal_source"] = None
            continue
        if owner and not _owner_matches(summary, owner):
            item["proposal_id"] = None
            item["proposal_source"] = None
            continue
        item["todo_proposal"] = summary
        if _v2_source(item) == "suggestion":
            item["proposal_id"] = summary.get("proposal_id")
            item["proposal_source"] = summary.get("proposal_source")
        if status == _ACCEPTED:
            item["status"] = None
    return TODO_PROPOSALS_STATUS_OK


def _query_proposals_by_source_refs(
    source_ref_ids: list[str],
    *,
    proposal_source: str,
    authorization: str,
) -> dict[str, dict[str, Any]]:
    """批量 query，每个 source_ref_id 优先 CANDIDATE，否则 ACCEPTED。"""
    # 去重保序
    ordered: list[str] = []
    seen: set[str] = set()
    for ref in source_ref_ids:
        if ref and ref not in seen:
            seen.add(ref)
            ordered.append(ref)
    found: dict[str, dict[str, Any]] = {}
    page_size = 100
    for start in range(0, len(ordered), page_size):
        chunk = ordered[start : start + page_size]
        data = query_todo_proposals(
            {
                "source_ref_ids": chunk,
                "proposal_source": [proposal_source],
                "proposal_statuses": list(_QUERY_STATUSES),
                "page": 1,
                "page_size": max(page_size, len(chunk)),
            },
            authorization=authorization,
        )
        items = data.get("items") if isinstance(data, Mapping) else None
        if not isinstance(items, list):
            continue
        for entry in items:
            if not isinstance(entry, Mapping):
                continue
            ref = _text(entry.get("source_ref_id"))
            if not ref or ref not in seen:
                continue
            status = _text(entry.get("proposal_status")).upper()
            summary = _proposal_summary(entry)
            if status == _CANDIDATE:
                found[ref] = summary
            elif status == _ACCEPTED and ref not in found:
                found[ref] = summary
    return found


def _proposal_summary(proposal: Mapping[str, Any]) -> dict[str, Any]:
    owners = proposal.get("owners")
    if not isinstance(owners, list):
        owners = []
    return {
        "proposal_id": _text(proposal.get("proposal_id")) or None,
        "proposal_status": _text(proposal.get("proposal_status")).upper() or None,
        "title": _text(proposal.get("title")) or None,
        "description": proposal.get("description")
        if isinstance(proposal.get("description"), str)
        else None,
        "due_date": _text(proposal.get("due_date")) or None,
        "priority": _text(proposal.get("priority")).upper() or None,
        "owners": owners,
        "owner_id": _text(proposal.get("owner_id")) or None,
        "proposal_source": _text(proposal.get("proposal_source")) or None,
        "accepted_todo_id": _text(proposal.get("accepted_todo_id")) or None,
        "source_ref_id": _text(proposal.get("source_ref_id")) or None,
    }


def _query_proposals_by_ids(
    proposal_ids: list[str],
    *,
    authorization: str,
) -> dict[str, dict[str, Any]]:
    ordered: list[str] = []
    seen: set[str] = set()
    for raw in proposal_ids:
        proposal_id = _text(raw)
        if proposal_id and proposal_id not in seen:
            seen.add(proposal_id)
            ordered.append(proposal_id)
    found: dict[str, dict[str, Any]] = {}
    page_size = 100
    for start in range(0, len(ordered), page_size):
        chunk = ordered[start : start + page_size]
        data = query_todo_proposals(
            {
                "proposal_ids": chunk,
                "proposal_statuses": list(_QUERY_STATUSES),
                "page": 1,
                "page_size": max(page_size, len(chunk)),
            },
            authorization=authorization,
        )
        items = data.get("items") if isinstance(data, Mapping) else None
        if not isinstance(items, list):
            continue
        for entry in items:
            if not isinstance(entry, Mapping):
                continue
            proposal_id = _text(entry.get("proposal_id"))
            if proposal_id:
                found[proposal_id] = _proposal_summary(entry)
    return found


def promote_adopted_item(
    session: Session,
    scene: str,
    row: Any,
    *,
    authorization: str,
    actor_user_id: str = "",
    owner_oauth_id: str = "",
    overrides: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """按 source_ref_id 找到预建候选，update 后 accept；没有提案则报错，不兜底创建。"""
    unique_id = _text(getattr(row, "unique_id", None))
    if not proposal_eligible(scene, row):
        raise ValueError("这条抽取不能转任务")
    if scene == SCENE_SALES and _v2_source(row) == "todo" and _bound_todo(row):
        raise ValueError("已对上任务的条目不能转任务")
    existing = _text(getattr(row, "adopted_todo_id", None))
    if existing:
        from app.services.leader_intervention_actions import require_active_todo

        try:
            require_active_todo(session, existing)
        except ValueError:
            existing = ""
        else:
            return {
                "unique_id": unique_id,
                "todo_id": existing,
                "proposal_id": None,
                "status": "ADOPTED",
            }

    identity = _PROPOSAL_IDENTITY[scene]
    payload = _payload(row)
    payload_proposal_id = _text(payload.get("proposal_id"))
    try:
        if scene == SCENE_SALES and payload_proposal_id:
            found = _query_proposals_by_ids(
                [payload_proposal_id],
                authorization=authorization,
            )
            proposal = found.get(payload_proposal_id)
            if proposal is not None and owner_oauth_id and not _owner_matches(
                proposal, owner_oauth_id
            ):
                proposal = None
        else:
            proposal = _find_proposal(
                unique_id,
                proposal_source=identity["proposal_source"],
                authorization=authorization,
            )
        if proposal is None:
            raise ProposalMissingError("未找到可转正的候选提案")
        proposal_id = _text(proposal.get("proposal_id"))
        proposal_status = _text(proposal.get("proposal_status")).upper() or _CANDIDATE
        if not proposal_id:
            raise ProposalMissingError("未找到可转正的候选提案")
        if proposal_status == _ACCEPTED and scene == SCENE_SALES and _v2_source(row):
            raise ValueError("提案已转正，不能再次转任务")
        if proposal_status == _ACCEPTED:
            todo_id = _text(proposal.get("accepted_todo_id"))
            if not todo_id:
                raise ValueError("提案已转正但缺少任务编号")
            return _writeback_extract(
                session,
                scene,
                row,
                unique_id=unique_id,
                todo_id=todo_id,
                proposal_id=proposal_id,
                actor_user_id=actor_user_id,
            )

        accept_item: dict[str, Any] = {"proposal_id": proposal_id}
        edited = _accept_overrides(overrides or {})
        if edited:
            if proposal_status == _CANDIDATE:
                update_todo_proposals(
                    [{"proposal_id": proposal_id, **edited}],
                    authorization=authorization,
                )
            accept_item.update(edited)
        accepted = accept_todo_proposals([accept_item], authorization=authorization)
        todo_id = _accepted_todo_id(accepted, proposal_id)
    except ProposalAuthError:
        raise
    except TodoProposalError as exc:
        raise ValueError(str(exc)) from exc
    if not todo_id:
        raise ValueError("转任务没有返回任务编号")
    return _writeback_extract(
        session,
        scene,
        row,
        unique_id=unique_id,
        todo_id=todo_id,
        proposal_id=proposal_id,
        actor_user_id=actor_user_id,
    )


def build_lookup_item(
    session: Session,
    scene: str,
    row: Any,
    *,
    actor_user_id: str = "",
    owner_oauth_id: str = "",
) -> dict[str, Any]:
    """组装兜底 create 载荷。标题与 Aldebaran 预建对齐（纯 claim，不加客户商机前缀）。"""
    payload = _payload(row)
    account_id = _text(getattr(row, "account_id", None) or payload.get("account_id"))
    opportunity_id = _text(getattr(row, "opportunity_id", None) or payload.get("opportunity_id"))
    account_name, opportunity_name = _entity_names(session, account_id, opportunity_id)
    title = _title(scene, payload)
    if not title:
        return {"error": "缺少提案标题"}
    owners = _owners(
        session, scene, row, payload, owner_oauth_id=owner_oauth_id, actor_user_id=actor_user_id
    )
    if not owners:
        return {"error": "缺少负责人"}
    item: dict[str, Any] = {
        "title": title,
        "source_ref_id": _text(getattr(row, "unique_id", None)),
        "owners": owners,
        "raw_payload_json": {
            "scene": scene,
            "extract_item_unique_id": _text(getattr(row, "unique_id", None)),
            "item_type": _text(getattr(row, "item_type", None)),
            "claim": _text(payload.get("claim")),
            "why": _text(payload.get("why")),
        },
    }
    item.update(_PROPOSAL_IDENTITY[scene])
    if account_id:
        item["account_id"] = account_id
    if account_name:
        item["account_name"] = account_name
    if opportunity_id:
        item["opportunity_id"] = opportunity_id
    if opportunity_name:
        item["opportunity_name"] = opportunity_name
    priority = _PRIORITY.get(_text(payload.get("priority")).upper())
    if priority:
        item["priority"] = priority
    due_date = _first_due(payload)
    if due_date:
        item["due_date"] = due_date
    description = _description(payload)
    if description:
        item["description"] = description
    return {"item": item}


# 兼容旧测试名
build_create_item = build_lookup_item


def _find_proposal(
    source_ref_id: str,
    *,
    proposal_source: str,
    authorization: str,
) -> Optional[dict[str, Any]]:
    data = query_todo_proposals(
        {
            "source_ref_ids": [source_ref_id],
            "proposal_source": [proposal_source],
            "proposal_statuses": list(_QUERY_STATUSES),
            "page": 1,
            "page_size": 20,
        },
        authorization=authorization,
    )
    items = data.get("items") if isinstance(data, Mapping) else None
    if not isinstance(items, list) or not items:
        return None
    preferred: Optional[dict[str, Any]] = None
    for entry in items:
        if not isinstance(entry, Mapping):
            continue
        if _text(entry.get("source_ref_id")) != source_ref_id:
            continue
        status = _text(entry.get("proposal_status")).upper()
        row = dict(entry)
        if status == _CANDIDATE:
            return row
        if status == _ACCEPTED and preferred is None:
            preferred = row
    return preferred


def _writeback_extract(
    session: Session,
    scene: str,
    row: Any,
    *,
    unique_id: str,
    todo_id: str,
    proposal_id: Optional[str],
    actor_user_id: str,
) -> dict[str, Any]:
    row.status = "ADOPTED"
    row.adopted_todo_id = todo_id
    row.reject_reason = None
    if hasattr(row, "updated_at"):
        row.updated_at = _now()
    session.add(row)
    try:
        _link_promoted_task(session, scene, row, todo_id, actor_user_id)
    except Exception as exc:
        logger.warning(
            "转任务后挂到条目失败 unique_id=%s todo_id=%s: %s", unique_id, todo_id, exc
        )
    session.commit()
    logger.info(
        "抽取转任务 unique_id=%s proposal_id=%s todo_id=%s",
        unique_id,
        proposal_id,
        todo_id,
    )
    return {
        "unique_id": unique_id,
        "todo_id": todo_id,
        "proposal_id": proposal_id,
        "status": "ADOPTED",
    }


def _title(scene: str, payload: Mapping[str, Any]) -> str:
    """与 Aldebaran bridge 一致：不加客户/商机前缀，便于 dedup。"""
    if scene == SCENE_SALES:
        return _text(payload.get("claim"))
    if scene == SCENE_INTERVENTION:
        return _text(payload.get("leader_action")) or _text(payload.get("claim"))
    if scene == SCENE_MEETING:
        return _text(payload.get("action")) or _text(payload.get("claim"))
    return _text(payload.get("claim")) or _text(payload.get("core_goal"))


def _owners(
    session: Session,
    scene: str,
    row: Any,
    payload: Mapping[str, Any],
    *,
    owner_oauth_id: str,
    actor_user_id: str,
) -> list[dict[str, str]]:
    from app.services.department_today_highlights import leader_oauth_id

    if scene == SCENE_VISIT:
        primary = _text(owner_oauth_id) or leader_oauth_id(session, actor_user_id)
    elif scene == SCENE_INTERVENTION:
        primary = _text(owner_oauth_id) or _text(getattr(row, "subject_id", None))
    else:
        primary = _text(getattr(row, "subject_id", None)) or _text(owner_oauth_id)
    owners: list[dict[str, str]] = []
    if primary:
        owners.append(_owner(primary, _profile_name(session, primary)))
    if scene == SCENE_INTERVENTION:
        extra = _text(payload.get("related_user_id"))
        if extra and extra != primary and not _CJK_RE.search(extra):
            name = payload.get("related_user_name")
            owners.append(
                _owner(extra, name if isinstance(name, str) else _profile_name(session, extra))
            )
    if scene == SCENE_MEETING:
        assignee = _text(payload.get("assignee_user_id") or payload.get("assignee_id"))
        if assignee and assignee != primary:
            owners.insert(
                0,
                _owner(
                    assignee,
                    payload.get("assignee_name")
                    if isinstance(payload.get("assignee_name"), str)
                    else _profile_name(session, assignee),
                ),
            )
    return owners


def _owner(user_id: str, user_name: str) -> dict[str, str]:
    owner = {"user_id": user_id}
    name = _text(user_name) if isinstance(user_name, str) else ""
    if name:
        owner["user_name"] = name
    return owner


def _profile_name(session: Session, oauth_id: str) -> str:
    if not oauth_id:
        return ""
    try:
        from app.repositories.user_profile import user_profile_repo

        profile = user_profile_repo.get_by_oauth_user_id(session, oauth_id)
    except Exception:
        return ""
    name = getattr(profile, "name", None) if profile is not None else None
    return name.strip() if isinstance(name, str) else ""


def _entity_names(session: Session, account_id: str, opportunity_id: str) -> tuple[str, str]:
    account_name = ""
    opportunity_name = ""
    try:
        if account_id:
            from app.models.crm_accounts import CRMAccount

            found = session.exec(select(CRMAccount).where(CRMAccount.unique_id == account_id)).first()
            name = getattr(found, "customer_name", None) if found is not None else None
            if isinstance(name, str):
                account_name = name.strip()
        if opportunity_id:
            from app.models.crm_opportunities import CRMOpportunity

            found = session.exec(
                select(CRMOpportunity).where(CRMOpportunity.unique_id == opportunity_id)
            ).first()
            name = getattr(found, "opportunity_name", None) if found is not None else None
            if isinstance(name, str):
                opportunity_name = name.strip()
    except Exception as exc:
        logger.warning("读取客户或商机名称失败: %s", exc)
    return account_name, opportunity_name


def _description(payload: Mapping[str, Any]) -> Optional[str]:
    lines: list[str] = []
    why = _text(payload.get("why"))
    if why:
        lines.append(why)
    for key in ("due_hint", "due_text", "next_week_when"):
        raw = _text(payload.get(key))
        if raw and _due(raw) is None:
            lines.append(raw)
    text = "\n".join(lines).strip()
    return text or None


def _first_due(payload: Mapping[str, Any]) -> Optional[str]:
    for key in ("due_date", "due_hint", "next_week_when"):
        found = _due(payload.get(key))
        if found:
            return found
    return None


def _due(value: Any) -> Optional[str]:
    text = _text(value)
    if text and _DUE_RE.match(text):
        return text
    return None


def _accept_overrides(overrides: Mapping[str, Any]) -> dict[str, Any]:
    item: dict[str, Any] = {}
    title = _text(overrides.get("title"))
    if title:
        item["title"] = title
    description = overrides.get("description")
    if isinstance(description, str) and description.strip():
        item["description"] = description.strip()
    due_date = _due(overrides.get("due_date"))
    if _text(overrides.get("due_date")) and due_date is None:
        raise ValueError("due_date 需要是 YYYY-MM-DD 或带时间的日期")
    if due_date:
        item["due_date"] = due_date
    priority = _PRIORITY.get(_text(overrides.get("priority")).upper())
    if _text(overrides.get("priority")) and priority is None:
        raise ValueError("priority 需要是 HIGH、MEDIUM 或 LOW")
    if priority:
        item["priority"] = priority
    owners = overrides.get("owners")
    if isinstance(owners, list) and owners:
        cleaned = []
        for owner in owners:
            if not isinstance(owner, Mapping):
                continue
            user_id = _text(owner.get("user_id"))
            if user_id:
                cleaned.append(
                    _owner(
                        user_id,
                        owner.get("user_name") if isinstance(owner.get("user_name"), str) else "",
                    )
                )
        if cleaned:
            item["owners"] = cleaned
    elif isinstance(overrides.get("owner_ids"), list) and overrides.get("owner_ids"):
        owner_ids = []
        for user_id in overrides.get("owner_ids") or []:
            text = _text(user_id)
            if text and text not in owner_ids:
                owner_ids.append(text)
        if owner_ids:
            item["owner_ids"] = owner_ids
    return item


def _accepted_todo_id(data: Mapping[str, Any], proposal_id: str) -> str:
    accepted = data.get("accepted") if isinstance(data, Mapping) else None
    failed = data.get("failed") if isinstance(data, Mapping) else None
    if isinstance(failed, list):
        for entry in failed:
            if not isinstance(entry, Mapping):
                continue
            ref = _text(entry.get("proposal_id"))
            if ref and ref != proposal_id:
                continue
            message = _text(entry.get("reason") or entry.get("message") or entry.get("error"))
            raise ValueError(message or "转任务失败")
    if not isinstance(accepted, list):
        return ""
    for entry in accepted:
        if not isinstance(entry, Mapping):
            continue
        if _text(entry.get("proposal_id")) not in {proposal_id, ""}:
            continue
        todo_id = _text(entry.get("accepted_todo_id") or entry.get("todo_id"))
        if todo_id:
            return todo_id
    return ""


def _link_promoted_task(session: Session, scene: str, row: Any, todo_id: str, actor_user_id: str) -> None:
    if scene not in (SCENE_INTERVENTION, SCENE_MEETING):
        return
    from app.services.subject_interaction import (
        SCENE_DEPARTMENT_TODAY_HIGHLIGHTS,
        SCENE_LEADER_MEETING_REVIEW,
        SUBJECT_DEPARTMENT_INTERVENTION,
        SUBJECT_LEADER_MEETING_REVIEW,
        append_todo_id,
    )

    if scene == SCENE_INTERVENTION:
        subject_type = SUBJECT_DEPARTMENT_INTERVENTION
        scene_name = SCENE_DEPARTMENT_TODAY_HIGHLIGHTS
    else:
        subject_type = SUBJECT_LEADER_MEETING_REVIEW
        scene_name = SCENE_LEADER_MEETING_REVIEW
    append_todo_id(
        session,
        subject_type=subject_type,
        subject_id=_text(getattr(row, "unique_id", None)),
        scene=scene_name,
        actor_user_id=_text(actor_user_id),
        todo_id=todo_id,
    )
