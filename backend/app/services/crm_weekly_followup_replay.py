"""周跟进只读 Replay 拜访节点：按周跟进周界取 VISIT，不用 WEEKLY_REVIEW。"""

from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, time, timedelta
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from sqlalchemy.orm import load_only
from sqlmodel import Session, col, select

from app.core.config import settings
from app.models.crm_deal_replay_node import CRMDealReplayNode

logger = logging.getLogger(__name__)

ReplayEntityKey = Tuple[str, str]  # weekly-followup entity_type, entity_id
VISIT_NODE_TYPE = "VISIT"
_FOLLOWUP_TO_REPLAY_ENTITY = {
    "opportunity": "DEAL",
    "account": "ACCOUNT",
}
_REPLAY_TO_FOLLOWUP_ENTITY = {v: k for k, v in _FOLLOWUP_TO_REPLAY_ENTITY.items()}
_HIGH_RISK_LEVELS = frozenset({"HIGH", "CRITICAL"})
_EVIDENCE_MARK_RE = re.compile(r"\s*\[依据[:：][^\]]*\]")
_RISK_CODE_PREFIX_RE = re.compile(r"^\[RISK-[^\]]+\]\s*")

_LOAD_COLS = (
    CRMDealReplayNode.id,
    CRMDealReplayNode.entity_type,
    CRMDealReplayNode.entity_id,
    CRMDealReplayNode.step_no,
    CRMDealReplayNode.timestamp,
    CRMDealReplayNode.node_type,
    CRMDealReplayNode.inferred_stage,
    CRMDealReplayNode.health_score,
    CRMDealReplayNode.risk_level,
    CRMDealReplayNode.days_since_last_objective,
    CRMDealReplayNode.node_diagnosis,
    CRMDealReplayNode.node_detail,
    CRMDealReplayNode.carried_risks,
)


def replay_enabled() -> bool:
    return bool(getattr(settings, "CRM_WEEKLY_FOLLOWUP_REPLAY_ENABLED", False))


def stall_days_threshold() -> int:
    raw = getattr(settings, "CRM_WEEKLY_FOLLOWUP_REPLAY_STALL_DAYS", 7)
    try:
        return max(1, int(raw or 7))
    except (TypeError, ValueError):
        return 7


def _as_mapping(value: Any) -> Dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return dict(parsed) if isinstance(parsed, Mapping) else {}
    return {}


def _as_list(value: Any) -> List[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return []
        return parsed if isinstance(parsed, list) else []
    return []


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _public_replay_text(value: Any) -> str:
    text = _EVIDENCE_MARK_RE.sub("", _text(value))
    text = _RISK_CODE_PREFIX_RE.sub("", text)
    return re.sub(r"\s{2,}", " ", text).strip(" ；;，,")


def _truncate(text: str, limit: int) -> str:
    s = (text or "").strip()
    if limit <= 0 or len(s) <= limit:
        return s
    if limit <= 3:
        return s[:limit]
    return s[: max(0, limit - 3)] + "..."


def _is_high_risk(level: Any) -> bool:
    return _text(level).upper() in _HIGH_RISK_LEVELS


def _merge_both_visible(base: str, suffix: str, max_chars: int) -> str:
    """Keep claims text and replay text both visible inside max_chars."""
    head = (base or "").strip()
    tail = (suffix or "").strip()
    if not tail:
        return _truncate(head, max_chars)
    if tail in head:
        return _truncate(head, max_chars)
    if not head:
        return _truncate(tail, max_chars)
    joined = f"{head}；{tail}"
    if len(joined) <= max_chars:
        return joined
    available = max_chars - len("；")
    if available <= 1:
        return _truncate(head, max_chars)
    head_budget = available // 2
    tail_budget = available - head_budget
    if len(head) < head_budget:
        tail_budget += head_budget - len(head)
        head_budget = len(head)
    elif len(tail) < tail_budget:
        head_budget += tail_budget - len(tail)
        tail_budget = len(tail)
    prefix = head if len(head) <= head_budget else _truncate(head, head_budget)
    extra = tail if len(tail) <= tail_budget else _truncate(tail, tail_budget)
    merged = f"{prefix}；{extra}"
    return merged if len(merged) <= max_chars else _truncate(merged, max_chars)


def _watchlist_label(entity_type: str, last_record: Any, entity_id: str) -> str:
    if last_record is None:
        return entity_id
    customer = (
        _text(getattr(last_record, "account_name", None))
        or _text(getattr(last_record, "partner_name", None))
        or _text(getattr(last_record, "external_collaboration_partner_name", None))
    )
    opportunity = _text(getattr(last_record, "opportunity_name", None))
    if entity_type == "opportunity":
        if customer and opportunity:
            return f"{customer} / {opportunity}"
        return opportunity or customer or entity_id
    return customer or opportunity or entity_id


def _visit_node_to_dict(node: CRMDealReplayNode) -> Dict[str, Any]:
    detail = _as_mapping(node.node_detail)
    carried = [_public_replay_text(item) for item in _as_list(node.carried_risks) if _public_replay_text(item)]
    actions = [
        _public_replay_text(item)
        for item in _as_list(detail.get("recommended_actions"))
        if _public_replay_text(item)
    ]
    days_raw = getattr(node, "days_since_last_objective", None)
    try:
        days_since_last_objective = (
            int(days_raw) if days_raw is not None and str(days_raw) != "" else None
        )
    except (TypeError, ValueError):
        days_since_last_objective = None
    followup_type = _REPLAY_TO_FOLLOWUP_ENTITY.get(_text(node.entity_type).upper())
    ts = node.timestamp
    try:
        step_no = int(getattr(node, "step_no", 0) or 0)
    except (TypeError, ValueError):
        step_no = 0
    return {
        "entity_type": followup_type or "",
        "entity_id": _text(node.entity_id),
        "step_no": step_no,
        "timestamp": ts,
        "visit_date": ts.date().isoformat() if isinstance(ts, datetime) else "",
        "node_diagnosis": _public_replay_text(node.node_diagnosis),
        "inferred_stage": _text(node.inferred_stage),
        "health_score": node.health_score,
        "risk_level": _text(node.risk_level),
        "days_since_last_objective": days_since_last_objective,
        "carried_risks": carried[:3],
        "recommended_actions": actions[:2],
    }


def load_replay_visit_nodes(
    session: Session,
    *,
    week_start: date,
    week_end: date,
    opportunity_ids: Iterable[str],
    account_ids: Iterable[str],
) -> Dict[ReplayEntityKey, Dict[str, Any]]:
    """读取周跟进周界内的 VISIT 节点。不读 WEEKLY_REVIEW。失败或无表时返回空映射。"""
    if not replay_enabled():
        return {}

    opp_ids = [str(v).strip() for v in opportunity_ids if str(v).strip()]
    acc_ids = [str(v).strip() for v in account_ids if str(v).strip()]
    if not opp_ids and not acc_ids:
        return {}

    start_dt = datetime.combine(week_start, time.min)
    end_dt = datetime.combine(week_end + timedelta(days=1), time.min)
    stmt = (
        select(CRMDealReplayNode)
        .options(load_only(*_LOAD_COLS))
        .where(
            CRMDealReplayNode.node_type == VISIT_NODE_TYPE,
            CRMDealReplayNode.timestamp >= start_dt,
            CRMDealReplayNode.timestamp < end_dt,
        )
    )
    entity_filters = []
    if opp_ids:
        entity_filters.append(
            (CRMDealReplayNode.entity_type == "DEAL")
            & (col(CRMDealReplayNode.entity_id).in_(opp_ids))
        )
    if acc_ids:
        entity_filters.append(
            (CRMDealReplayNode.entity_type == "ACCOUNT")
            & (col(CRMDealReplayNode.entity_id).in_(acc_ids))
        )
    if len(entity_filters) == 1:
        stmt = stmt.where(entity_filters[0])
    else:
        stmt = stmt.where(entity_filters[0] | entity_filters[1])

    try:
        rows = session.exec(stmt).all()
    except Exception as e:
        logger.warning("读取 crm_deal_replay_nodes 失败，周跟进将回退原路径: %s", e, exc_info=True)
        return {}

    grouped: Dict[ReplayEntityKey, List[Dict[str, Any]]] = {}
    for node in rows:
        if _text(getattr(node, "node_type", "")) != VISIT_NODE_TYPE:
            continue
        ts = getattr(node, "timestamp", None)
        if not isinstance(ts, datetime) or ts < start_dt or ts >= end_dt:
            continue
        item = _visit_node_to_dict(node)
        followup_type = item.get("entity_type") or ""
        entity_id = item.get("entity_id") or ""
        if followup_type not in {"opportunity", "account"} or not entity_id:
            continue
        grouped.setdefault((followup_type, entity_id), []).append(item)

    aggregated: Dict[ReplayEntityKey, Dict[str, Any]] = {}
    for key, items in grouped.items():
        items_sorted = sorted(
            items,
            key=lambda x: (
                x.get("timestamp") or datetime.min,
                int(x.get("step_no") or 0),
            ),
        )
        latest = items_sorted[-1]
        diagnoses = []
        for item in items_sorted:
            diagnosis = _public_replay_text(item.get("node_diagnosis"))
            if not diagnosis:
                continue
            diagnoses.append(
                {
                    "visit_date": item.get("visit_date") or "",
                    "node_diagnosis": diagnosis,
                }
            )
        aggregated[key] = {
            **latest,
            "visit_count": len(items_sorted),
            "visit_diagnoses": diagnoses[-5:],
        }
    return aggregated


def replay_for_entity(
    replay_visits: Optional[Mapping[ReplayEntityKey, Dict[str, Any]]],
    entity_type: str,
    entity_id: str,
) -> Optional[Dict[str, Any]]:
    if not replay_visits:
        return None
    if entity_type not in {"opportunity", "account"}:
        return None
    return replay_visits.get((entity_type, str(entity_id).strip()))


def format_replay_visits_for_prompt(replay_visit: Optional[Mapping[str, Any]]) -> str:
    if not replay_visit:
        return ""
    lines = ["【本周 Replay 拜访节点（按周跟进周界截取，仅作归纳证据，阶段代号不要直接写成对外阶段名）】"]
    diagnoses = replay_visit.get("visit_diagnoses") or []
    if diagnoses:
        lines.append("- 本周拜访诊断：")
        for item in diagnoses:
            if not isinstance(item, Mapping):
                continue
            diagnosis = _text(item.get("node_diagnosis"))
            if not diagnosis:
                continue
            day = _text(item.get("visit_date")) or "--"
            lines.append(f"  - [{day}] {diagnosis}")
    else:
        diagnosis = _text(replay_visit.get("node_diagnosis"))
        if diagnosis:
            lines.append(f"- 诊断：{diagnosis}")
    stage = _text(replay_visit.get("inferred_stage"))
    health = replay_visit.get("health_score")
    risk_level = _text(replay_visit.get("risk_level"))
    meta_parts = []
    if stage:
        meta_parts.append(f"推断阶段 {stage}")
    if health is not None and str(health) != "":
        meta_parts.append(f"健康度 {health}")
    if risk_level:
        meta_parts.append(f"风险等级 {risk_level}")
    if meta_parts:
        lines.append("- 截至本周最后一次拜访节点：" + "，".join(meta_parts))
    days = replay_visit.get("days_since_last_objective")
    if days is not None:
        lines.append(f"- 距上次有效客情 {days} 天")
    risks = [_text(x) for x in (replay_visit.get("carried_risks") or []) if _text(x)]
    if risks:
        lines.append("- 延续风险：")
        for item in risks[:3]:
            lines.append(f"  - {_truncate(item, 80)}")
    actions = [_text(x) for x in (replay_visit.get("recommended_actions") or []) if _text(x)]
    if actions:
        lines.append("- 建议动作：")
        for item in actions[:2]:
            lines.append(f"  - {_truncate(item, 80)}")
    return "\n".join(lines) if len(lines) > 1 else ""


def merge_replay_visit_into_summary(
    progress: str,
    risks: str,
    replay_visit: Optional[Mapping[str, Any]],
    *,
    max_chars: int = 120,
) -> Tuple[str, str]:
    if not replay_visit:
        return (progress or "").strip(), (risks or "").strip()

    merged_progress = _merge_both_visible(
        progress,
        _public_replay_text(replay_visit.get("node_diagnosis")),
        max_chars,
    )

    merged_risks = (risks or "").strip()
    extras: List[str] = []
    for item in replay_visit.get("carried_risks") or []:
        text = _truncate(_public_replay_text(item), 80)
        if text and text not in merged_risks and text not in extras:
            extras.append(text)
    merged_risks = _merge_both_visible(
        merged_risks,
        "；".join(extras),
        max_chars,
    )
    return merged_progress, merged_risks


def build_rollup_replay_watchlist(
    record_groups: Sequence[Tuple[Any, Sequence[Any]]],
    replay_visits: Optional[Mapping[ReplayEntityKey, Dict[str, Any]]],
    *,
    stall_days: Optional[int] = None,
    limit: int = 6,
) -> str:
    if not replay_visits:
        return ""
    threshold = stall_days if stall_days is not None else stall_days_threshold()
    hits: List[Tuple[int, str, str]] = []
    seen: set[ReplayEntityKey] = set()
    for key, records in record_groups:
        entity_type = getattr(key, "entity_type", "") or ""
        entity_id = getattr(key, "entity_id", "") or ""
        replay_visit = replay_for_entity(replay_visits, entity_type, entity_id)
        if not replay_visit:
            continue
        map_key = (entity_type, entity_id)
        if map_key in seen:
            continue
        seen.add(map_key)
        risk_level = _text(replay_visit.get("risk_level"))
        days = replay_visit.get("days_since_last_objective")
        stalled = isinstance(days, int) and days >= threshold
        if not _is_high_risk(risk_level) and not stalled:
            continue
        last_record = records[-1] if records else None
        label = _watchlist_label(entity_type, last_record, entity_id)
        day_text = f"，距上次有效客情 {days} 天" if isinstance(days, int) else ""
        risk_text = f"风险{risk_level}" if risk_level else "风险未知"
        hits.append((days if isinstance(days, int) else -1, label, f"{label}（{risk_text}{day_text}）"))
    if not hits:
        return ""
    hits.sort(key=lambda x: (-x[0], x[1]))
    names = [item[2] for item in hits[: max(1, limit)]]
    return "本周 Replay 高风险或停滞实体：" + "；".join(names)
