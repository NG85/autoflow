"""销售周计划报告服务：填写情况/回款/支持需求汇总、Markdown 渲染、preview/formal 快照生成。"""

from __future__ import annotations

import logging
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Mapping, Optional, Sequence
from uuid import UUID

from sqlmodel import Session, select

from app.models.crm_weekly_plan import (
    OWNER_STATE_MISSING,
    OWNER_STATE_PENDING,
    OWNER_STATE_DRAFT,
    PERIOD_STATUS_LOCKED,
    PLAN_STATUS_NO_COMMITMENT,
    REPORT_SCOPE_CXO,
    REPORT_SCOPE_LEADER,
    REPORT_STATUS_FAILED,
    REPORT_STATUS_PROCESSING,
    REPORT_STATUS_PUBLISHED,
    REPORT_TYPE_FORMAL,
    REPORT_TYPE_PREVIEW,
    SUBMISSION_STATUS_SUBMITTED,
    SUPPORT_STATUS_NOT_REQUIRED,
    CRMWeeklyPlanItem,
    CRMWeeklyPlanOwner,
    CRMWeeklyPlanPeriod,
    CRMWeeklyPlanReport,
    CRMWeeklyPlanSubmission,
    CRMWeeklySupportRequest,
)
from app.schemas.crm_weekly_plan import LEVEL_OPTIONS, SUPPORT_TYPE_OPTIONS
from app.services.crm_weekly_plan_ai_service import (
    generate_member_summaries,
    generate_team_ai,
)
from app.services.crm_weekly_plan_service import (
    ERR_NOT_FOUND,
    UNASSIGNED_DEPT_NAME,
    Viewer,
    WeeklyPlanError,
    as_utc,
    counts_as_expected,
    fmt_money,
    get_period,
    iso,
    period_range_fields,
    resolve_state,
    utcnow,
    weekly_plan_ai_enabled,
    weekly_plan_member_summary_enabled,
)

logger = logging.getLogger(__name__)

REPORT_KEY_PREVIEW = "weekly_plan_leader_preview"
REPORT_KEY_LEADER = "weekly_plan_leader"
REPORT_KEY_CXO = "weekly_plan_cxo"
AI_NOTICE = "AI 生成，仅供参考"

_LEVEL_LABELS: dict[str, str] = {opt["value"]: opt["label"] for opt in LEVEL_OPTIONS}
_SUPPORT_TYPE_LABELS: dict[str, str] = {opt["value"]: opt["label"] for opt in SUPPORT_TYPE_OPTIONS}
_URGENCY_RANK: dict[str, int] = {"high": 0, "medium": 1, "low": 2}
_NO_COMMITMENT_REASON_LABELS: dict[str, str] = {
    "no_opportunity": "无可用商机",
    "leave": "休假",
    "role_change": "岗位调整",
    "other": "其他",
}


def _fmt_wan_num(value: Any) -> str:
    """将元转为万元数值字符串（带千分位、保留两位小数），如 2580000.00 -> 258.00。"""
    amount = _parse_money(value)
    wan = (amount / Decimal("10000")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{wan:,.2f}"


def _fmt_wan(value: Any) -> str:
    return f"{_fmt_wan_num(value)} 万元"


def _fmt_yuan_exact(value: Any) -> str:
    """结构化金额原值（元）带千分位展示，用于公司总计精确值。"""
    return f"{_parse_money(value):,.2f} 元"


def _support_type_label(code: Any) -> str:
    key = str(code or "").strip()
    return _SUPPORT_TYPE_LABELS.get(key, key or "-")


def _level_label(code: Any) -> str:
    key = str(code or "").strip().lower()
    return _LEVEL_LABELS.get(key, key or "-")


def _reason_label(code: Any) -> str:
    key = str(code or "").strip()
    return _NO_COMMITMENT_REASON_LABELS.get(key, key or "其他")


def _sort_support_requests(rows: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return sorted(
        rows,
        key=lambda r: (
            _URGENCY_RANK.get(str(r.get("urgency") or "").lower(), 3),
            str(r.get("expect_date") or "9999-99-99"),
            str(r.get("dept_name") or r.get("dept_id") or ""),
        ),
    )


def _format_support_entity(req: Mapping[str, Any]) -> str:
    acc = str(req.get("account_name") or "").strip()
    opp = str(req.get("opportunity_name") or "").strip()
    if acc and opp:
        return f"{acc} / {opp}"
    if acc or opp:
        return acc or opp
    return str(req.get("entity_name") or "").strip()


def report_key_for(scope_type: str, report_type: str) -> str:
    if report_type == REPORT_TYPE_PREVIEW:
        return REPORT_KEY_PREVIEW
    return REPORT_KEY_CXO if scope_type == REPORT_SCOPE_CXO else REPORT_KEY_LEADER


def title_for(period_key: str, scope_type: str, scope_name: str, report_type: str) -> str:
    if report_type == REPORT_TYPE_PREVIEW:
        return f"【周计划·预览】{scope_name or '团队'} 下周计划"
    if scope_type == REPORT_SCOPE_CXO:
        return f"【周计划报告】组织周报 {period_key}"
    return f"【周计划报告】{scope_name or '团队'} {period_key}"


def list_report_scopes(session: Session, period: CRMWeeklyPlanPeriod) -> list[dict[str, str]]:
    """报告范围：一周每个部门一份 leader 报告 + 一个 cxo 根范围。"""
    owners = session.exec(
        select(CRMWeeklyPlanOwner).where(CRMWeeklyPlanOwner.period_id == period.id)
    ).all()
    dept_names: dict[str, str] = {}
    for owner in owners:
        if owner.dept_id and owner.dept_id not in dept_names:
            dept_names[owner.dept_id] = owner.dept_name or owner.dept_id
    scopes: list[dict[str, str]] = []
    for dept_id in sorted(dept_names):
        scopes.append({
            "scope_type": REPORT_SCOPE_LEADER,
            "scope_id": dept_id,
            "scope_name": dept_names[dept_id],
        })
    scopes.append({
        "scope_type": REPORT_SCOPE_CXO,
        "scope_id": "root",
        "scope_name": "组织",
    })
    return scopes


def leader_dept_scopes(session: Session, period: CRMWeeklyPlanPeriod) -> list[dict[str, str]]:
    return [s for s in list_report_scopes(session, period) if s["scope_type"] == REPORT_SCOPE_LEADER]


# ---- 数据装载 -----------------------------------------------------------------

def _load_scope_data(
    session: Session,
    period: CRMWeeklyPlanPeriod,
    scope_type: str,
    scope_id: str,
    *,
    now: datetime,
) -> dict[str, Any]:
    owners = list(
        session.exec(
            select(CRMWeeklyPlanOwner)
            .where(CRMWeeklyPlanOwner.period_id == period.id)
            .order_by(CRMWeeklyPlanOwner.dept_id, CRMWeeklyPlanOwner.owner_name)
        ).all()
    )
    if scope_type == REPORT_SCOPE_LEADER:
        owners = [o for o in owners if str(o.dept_id) == str(scope_id)]
    owner_id_set = {str(o.owner_id) for o in owners}
    submissions = list(
        session.exec(
            select(CRMWeeklyPlanSubmission).where(CRMWeeklyPlanSubmission.period_id == period.id)
        ).all()
    )
    submissions = [s for s in submissions if str(s.owner_id) in owner_id_set]
    sub_by_owner = {str(s.owner_id): s for s in submissions}
    owner_ids = [o.owner_id for o in owners]
    sub_ids = [str(sub_by_owner[oid].id) for oid in owner_ids if oid in sub_by_owner and sub_by_owner[oid]]

    items_by_sub: dict[str, list[CRMWeeklyPlanItem]] = {}
    supports_by_sub: dict[str, list[CRMWeeklySupportRequest]] = {}
    if sub_ids:
        sid_uuids = [UUID(sid) for sid in sub_ids]
        for item in session.exec(
            select(CRMWeeklyPlanItem)
            .where(CRMWeeklyPlanItem.submission_id.in_(sid_uuids))
            .order_by(CRMWeeklyPlanItem.submission_id, CRMWeeklyPlanItem.seq)
        ).all():
            items_by_sub.setdefault(str(item.submission_id), []).append(item)
        for req in session.exec(
            select(CRMWeeklySupportRequest)
            .where(CRMWeeklySupportRequest.submission_id.in_(sid_uuids))
            .order_by(CRMWeeklySupportRequest.submission_id, CRMWeeklySupportRequest.seq)
        ).all():
            supports_by_sub.setdefault(str(req.submission_id), []).append(req)

    return {
        "owners": owners,
        "submissions": submissions,
        "sub_by_owner": sub_by_owner,
        "items_by_sub": items_by_sub,
        "supports_by_sub": supports_by_sub,
    }


def _is_late(submission: CRMWeeklyPlanSubmission, period: CRMWeeklyPlanPeriod) -> bool:
    if submission.first_submit_at is None:
        return False
    first = as_utc(submission.first_submit_at)
    cutoff = as_utc(period.data_cutoff_at)
    lock = as_utc(period.lock_at)
    if cutoff is None:
        return False
    return bool(cutoff < first <= (lock or first))


def _support_rows(
    scope_data: Mapping[str, Any],
    owner_by_id: Mapping[str, CRMWeeklyPlanOwner],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for oid, sub in scope_data["sub_by_owner"].items():
        if sub is None or sub.status != SUBMISSION_STATUS_SUBMITTED:
            continue
        owner = owner_by_id.get(oid)
        if owner is not None and owner.excluded:
            continue
        for req in scope_data["supports_by_sub"].get(str(sub.id), []):
            out.append({
                "id": str(req.id),
                "owner_id": oid,
                "owner_name": owner.owner_name if owner else sub.owner_name,
                "dept_id": owner.dept_id if owner else sub.dept_id,
                "dept_name": owner.dept_name if owner else "",
                "entity_type": req.entity_type,
                "entity_id": req.entity_id,
                "entity_name": req.entity_name,
                "account_id": req.account_id,
                "account_name": req.account_name,
                "opportunity_id": req.opportunity_id,
                "opportunity_name": req.opportunity_name,
                "difficulty_text": req.difficulty_text,
                "needs_support": req.needs_support,
                "needs_cross_team": req.needs_cross_team,
                "support_types": list(req.support_types or []),
                "urgency": req.urgency,
                "expect_date": req.expect_date.isoformat() if req.expect_date else None,
                "status": req.status,
                "extra_note": req.extra_note,
                "values_ext": dict(req.values_ext_json or {}),
            })
    return out


# ---- 指标与事实 ---------------------------------------------------------------


def build_report_data(
    session: Session,
    period: CRMWeeklyPlanPeriod,
    scope_type: str,
    scope_id: str,
    scope_name: str,
    *,
    report_type: str,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    now = as_utc(now) or utcnow()
    scope_data = _load_scope_data(session, period, scope_type, scope_id, now=now)
    owners: list[CRMWeeklyPlanOwner] = scope_data["owners"]
    owner_by_id = {str(o.owner_id): o for o in owners}
    # 被排除成员整体不进入报告（含已提交内容）；锁定后不可再排除，名单与锁定时一致。
    # 名单外自行提交的人不计入应填 / 已填，单列「名单外提交」，内容（回款、计划、支持需求）照常展示。
    expected_owners = [o for o in owners if counts_as_expected(o)]
    expected_count = len(expected_owners)
    submitted_owners: list[tuple[CRMWeeklyPlanOwner, CRMWeeklyPlanSubmission]] = []
    for owner in owners:
        if owner.excluded:
            continue
        sub = scope_data["sub_by_owner"].get(str(owner.owner_id))
        if sub is not None and sub.status == SUBMISSION_STATUS_SUBMITTED:
            submitted_owners.append((owner, sub))
    submitted_count = sum(1 for o, _ in submitted_owners if o.in_roster)
    missing_count = max(0, expected_count - submitted_count)

    received_sum = Decimal("0")
    unbilled_sum = Decimal("0")
    outstanding_sum = Decimal("0")
    overdue_sum = Decimal("0")
    member_rows: list[dict[str, Any]] = []
    received_by_owner: list[dict[str, Any]] = []
    balances_by_owner: list[dict[str, Any]] = []
    amount_traces: list[dict[str, Any]] = []
    submitted_owner_rows: list[dict[str, Any]] = []
    extra_submitted_rows: list[dict[str, Any]] = []

    for owner, sub in submitted_owners:
        (submitted_owner_rows if owner.in_roster else extra_submitted_rows).append({
            "owner_id": owner.owner_id,
            "owner_name": owner.owner_name,
            "dept_id": owner.dept_id,
            "dept_name": owner.dept_name,
            "submit_at": iso(sub.submit_at),
        })
        items = scope_data["items_by_sub"].get(str(sub.id), [])
        supports = scope_data["supports_by_sub"].get(str(sub.id), [])
        member_rows.append({
            "owner_id": owner.owner_id,
            "owner_name": owner.owner_name,
            "dept_id": owner.dept_id,
            "dept_name": owner.dept_name,
            "in_roster": owner.in_roster,
            "received_amount": fmt_money(sub.received_amount),
            "unbilled_amount": fmt_money(sub.unbilled_amount),
            "outstanding_amount": fmt_money(sub.outstanding_amount),
            "overdue_amount": fmt_money(sub.overdue_amount),
            "plan_status": sub.plan_status,
            "plan_status_reason": sub.plan_status_reason,
            "no_support_needed": sub.no_support_needed,
            "submission_id": str(sub.id),
            "version": sub.version,
            "first_submit_at": iso(sub.first_submit_at),
            "submit_at": iso(sub.submit_at),
            "is_late": _is_late(sub, period),
            "plan_items": [
                {
                    "id": str(i.id),
                    "entity_type": i.entity_type,
                    "entity_id": i.entity_id,
                    "entity_name": i.entity_name,
                    "account_id": i.account_id,
                    "account_name": i.account_name,
                    "opportunity_id": i.opportunity_id,
                    "opportunity_name": i.opportunity_name,
                    "action": i.action,
                    "priority": i.priority,
                    "milestone_date": i.milestone_date.isoformat() if i.milestone_date else None,
                    "milestone_text": i.milestone_text,
                    "values_ext": dict(i.values_ext_json or {}),
                }
                for i in items
            ],
            "support_requests": [
                {
                    "id": str(r.id),
                    "entity_type": r.entity_type,
                    "entity_name": r.entity_name,
                    "account_id": r.account_id,
                    "account_name": r.account_name,
                    "opportunity_id": r.opportunity_id,
                    "opportunity_name": r.opportunity_name,
                    "difficulty_text": r.difficulty_text,
                    "needs_support": r.needs_support,
                    "needs_cross_team": r.needs_cross_team,
                    "support_types": list(r.support_types or []),
                    "status": r.status,
                    "urgency": r.urgency,
                    "expect_date": r.expect_date.isoformat() if r.expect_date else None,
                    "extra_note": r.extra_note,
                    "values_ext": dict(r.values_ext_json or {}),
                }
                for r in supports
            ],
        })
        received_by_owner.append({
            "owner_id": owner.owner_id,
            "owner_name": owner.owner_name,
            "received_amount": fmt_money(sub.received_amount),
        })
        balances_by_owner.append({
            "owner_id": owner.owner_id,
            "owner_name": owner.owner_name,
            "dept_id": owner.dept_id,
            "dept_name": owner.dept_name,
            "unbilled_amount": fmt_money(sub.unbilled_amount),
            "outstanding_amount": fmt_money(sub.outstanding_amount),
            "overdue_amount": fmt_money(sub.overdue_amount),
            "note": "各成员自填，未去重",
        })
        amount_traces.append({
            "owner_id": owner.owner_id,
            "owner_name": owner.owner_name,
            "submission_id": str(sub.id),
            "submission_version": sub.version,
            "first_submit_at": iso(sub.first_submit_at),
            "submit_at": iso(sub.submit_at),
            "data_origin": "sales_confirmed",
        })

    # 未填名单
    missing_owner_rows: list[dict[str, Any]] = []
    for owner in expected_owners:
        sub = scope_data["sub_by_owner"].get(str(owner.owner_id))
        if sub is not None and sub.status == SUBMISSION_STATUS_SUBMITTED:
            continue
        state = resolve_state(period, now)
        owner_state = owner.state
        if owner_state != OWNER_STATE_MISSING:
            if state == PERIOD_STATUS_LOCKED:
                owner_state = OWNER_STATE_MISSING
            elif sub is not None:
                owner_state = OWNER_STATE_DRAFT
            else:
                owner_state = OWNER_STATE_PENDING
        missing_owner_rows.append({
            "owner_id": owner.owner_id,
            "owner_name": owner.owner_name,
            "dept_id": owner.dept_id,
            "dept_name": owner.dept_name,
            "state": owner_state,
            "has_account": owner.has_account,
        })
    missing_without_account = sum(1 for r in missing_owner_rows if not r["has_account"])
    missing_with_account = len(missing_owner_rows) - missing_without_account
    if scope_type == REPORT_SCOPE_CXO:
        grouped_missing: dict[str, dict[str, Any]] = {}
        for row in missing_owner_rows:
            dept_id = row["dept_id"] or ""
            entry = grouped_missing.setdefault(dept_id, {
                "dept_id": dept_id,
                "dept_name": row["dept_name"] or dept_id or UNASSIGNED_DEPT_NAME,
                "missing_count": 0,
                "missing_with_account": 0,
                "missing_without_account": 0,
                "owners": [],
            })
            entry["missing_count"] += 1
            if row["has_account"]:
                entry["missing_with_account"] += 1
            else:
                entry["missing_without_account"] += 1
        missing_owners_payload: Any = list(grouped_missing.values())
    else:
        missing_owners_payload = [
            {"owner_id": r["owner_id"], "owner_name": r["owner_name"], "state": r["state"], "has_account": r["has_account"]}
            for r in missing_owner_rows
        ]

    # 支持需求清单。CXO 只看需跨团队支持的诉求且只聚合到部门维度，不暴露个人姓名/ID；团队内可消化的留给负责人报告。
    support_rows = _support_rows(scope_data, owner_by_id)
    if scope_type == REPORT_SCOPE_CXO:
        support_rows = [
            {k: v for k, v in req.items() if k not in ("owner_id", "owner_name")}
            for req in support_rows
            if req.get("needs_cross_team")
        ]
    support_by_type: dict[str, int] = {}
    for req in support_rows:
        if not req.get("needs_support") or req.get("status") == SUPPORT_STATUS_NOT_REQUIRED:
            continue
        for stype in req.get("support_types") or []:
            support_by_type[str(stype)] = support_by_type.get(str(stype), 0) + 1

    def _new_team_entry(dept_id: str, dept_name: str) -> dict[str, Any]:
        return {
            "dept_id": dept_id,
            "dept_name": dept_name or dept_id or UNASSIGNED_DEPT_NAME,
            "submitted": 0,
            "expected": 0,
            "missing": 0,
            "missing_with_account": 0,
            "missing_without_account": 0,
            "extra_submitted": 0,
            "received_sum": "0.00",
            "unbilled_sum": "0.00",
            "outstanding_sum": "0.00",
            "overdue_sum": "0.00",
            "plan_item_count": 0,
            "high_priority_plan_count": 0,
            "no_commitment_count": 0,
            "cross_team_support_count": 0,
            "balances": [],
        }

    team_matrix: dict[str, dict[str, Any]] = {}
    for row in member_rows:
        dept = row["dept_id"] or ""
        entry = team_matrix.setdefault(dept, _new_team_entry(dept, row["dept_name"]))
        entry["submitted" if row["in_roster"] else "extra_submitted"] += 1
        plan_items = row.get("plan_items") or []
        entry["plan_item_count"] += len(plan_items)
        entry["high_priority_plan_count"] += sum(
            1 for p in plan_items if str(p.get("priority") or "").lower() == "high"
        )
        if row.get("plan_status") == PLAN_STATUS_NO_COMMITMENT:
            entry["no_commitment_count"] += 1
        entry["cross_team_support_count"] += sum(
            1
            for r in (row.get("support_requests") or [])
            if r.get("needs_support")
            and r.get("status") != SUPPORT_STATUS_NOT_REQUIRED
            and r.get("needs_cross_team")
        )
    for owner in expected_owners:
        dept = owner.dept_id or ""
        entry = team_matrix.setdefault(dept, _new_team_entry(dept, owner.dept_name))
        entry["expected"] += 1
    for row in missing_owner_rows:
        dept = row["dept_id"] or ""
        entry = team_matrix.setdefault(dept, _new_team_entry(dept, row["dept_name"]))
        entry["missing"] += 1
        if row["has_account"]:
            entry["missing_with_account"] += 1
        else:
            entry["missing_without_account"] += 1
    no_commitment_by_reason: dict[str, int] = {}
    for row in member_rows:
        if row.get("plan_status") == PLAN_STATUS_NO_COMMITMENT:
            reason = str(row.get("plan_status_reason") or "other")
            no_commitment_by_reason[reason] = no_commitment_by_reason.get(reason, 0) + 1

    # 团队成员四项金额与计划统计汇总到部门，各部门再汇总到组织（leader 报告仅含单部门）
    plan_item_total = 0
    high_priority_plan_total = 0
    no_commitment_total = 0
    for dept, entry in team_matrix.items():
        dept_received = Decimal("0")
        dept_unbilled = Decimal("0")
        dept_outstanding = Decimal("0")
        dept_overdue = Decimal("0")
        for owner, sub in submitted_owners:
            if (owner.dept_id or "") != dept:
                continue
            dept_received += sub.received_amount or Decimal("0")
            dept_unbilled += sub.unbilled_amount or Decimal("0")
            dept_outstanding += sub.outstanding_amount or Decimal("0")
            dept_overdue += sub.overdue_amount or Decimal("0")
        entry["received_sum"] = fmt_money(dept_received)
        entry["unbilled_sum"] = fmt_money(dept_unbilled)
        entry["outstanding_sum"] = fmt_money(dept_outstanding)
        entry["overdue_sum"] = fmt_money(dept_overdue)
        received_sum += dept_received
        unbilled_sum += dept_unbilled
        outstanding_sum += dept_outstanding
        overdue_sum += dept_overdue
        plan_item_total += entry["plan_item_count"]
        high_priority_plan_total += entry["high_priority_plan_count"]
        no_commitment_total += entry["no_commitment_count"]
        entry["balances"] = (
            []
            if scope_type == REPORT_SCOPE_CXO
            else [
                {
                    "owner_id": b["owner_id"],
                    "owner_name": b["owner_name"],
                    "unbilled_amount": b["unbilled_amount"],
                    "outstanding_amount": b["outstanding_amount"],
                    "overdue_amount": b["overdue_amount"],
                    "note": "各成员自填，未去重",
                }
                for b in balances_by_owner
                if (b.get("dept_id") or "") == dept
            ]
        )

    sorted_teams = sorted(
        team_matrix.values(),
        key=lambda t: (
            1 if (t.get("dept_id") or "") == "" else 0,
            -_parse_money(t.get("received_sum")),
            str(t.get("dept_name") or ""),
        ),
    )

    is_cxo = scope_type == REPORT_SCOPE_CXO
    metric_json: dict[str, Any] = {
        "expected": expected_count,
        "submitted": submitted_count,
        "missing": missing_count,
        "missing_with_account": missing_with_account,
        "missing_without_account": missing_without_account,
        # CXO 组织报告统一停留在团队粒度，不暴露个人名单、个人回款余额、个人计划明细
        "submitted_owners": [] if is_cxo else submitted_owner_rows,
        "extra_submitted": len(extra_submitted_rows),
        "extra_submitted_owners": [] if is_cxo else extra_submitted_rows,
        "received_sum": fmt_money(received_sum),
        "unbilled_sum": fmt_money(unbilled_sum),
        "outstanding_sum": fmt_money(outstanding_sum),
        "overdue_sum": fmt_money(overdue_sum),
        "plan_item_count": plan_item_total,
        "high_priority_plan_count": high_priority_plan_total,
        "no_commitment_count": no_commitment_total,
        "no_commitment_by_reason": no_commitment_by_reason,
        "received_by_owner": [] if is_cxo else received_by_owner,
        "balances_by_owner": [] if is_cxo else balances_by_owner,
        "balances_by_team": sorted_teams,
        "amount_traces": [] if is_cxo else amount_traces,
        "support_by_type": support_by_type,
        "support_requests": support_rows,
        "data_origin_note": (
            "回款四项金额均由销售填报（sales_confirmed）；部门合计由团队成员加和汇总，组织合计由各部门汇总（未按客户去重），组织报告不展开个人明细"
            if is_cxo
            else "回款四项金额均由销售填报（sales_confirmed）；部门合计由团队成员直接加和汇总（未按客户去重）"
        ),
        "members": [] if is_cxo else member_rows,
        "missing_owners": missing_owners_payload,
        "missing_owner_rows": [] if is_cxo else missing_owner_rows,
        "scope": {
            "scope_type": scope_type,
            "scope_id": scope_id,
            "scope_name": scope_name,
        },
        "period_key": period.period_key,
        "report_type": report_type,
    }
    return {
        "metric_json": metric_json,
        "scope_data": scope_data,
        "missing_owners_payload": missing_owners_payload,
        "member_rows": member_rows,
    }


def build_team_facts(
    metric_json: Mapping[str, Any],
    *,
    period_key: str,
    scope_name: str,
) -> dict[str, Any]:
    """给团队 AI 的精简结构化事实包（不包含个人 AI 全文；CXO 范围仅包含团队级事实，不暴露个人字段）。"""
    scope = metric_json.get("scope") or {}
    is_cxo = scope.get("scope_type") == REPORT_SCOPE_CXO
    members_for_facts = [] if is_cxo else list(metric_json.get("members") or [])
    owners_for_facts = (
        []
        if is_cxo
        else (
            [
                {"owner_id": m.get("owner_id"), "owner_name": m.get("owner_name"), "dept_id": m.get("dept_id")}
                for m in members_for_facts
            ]
            if members_for_facts
            else [
                {"owner_id": m.get("owner_id"), "owner_name": m.get("owner_name"), "dept_id": m.get("dept_id")}
                for m in (
                    list(metric_json.get("submitted_owners") or [])
                    + list(metric_json.get("extra_submitted_owners") or [])
                )
            ]
        )
    )
    submission_ids = (
        []
        if is_cxo
        else (
            [m.get("submission_id") for m in members_for_facts]
            if members_for_facts
            else [t.get("submission_id") for t in (metric_json.get("amount_traces") or []) if t.get("submission_id")]
        )
    )
    teams_for_facts = [
        {
            "dept_id": t.get("dept_id"),
            "dept_name": t.get("dept_name"),
            "expected": t.get("expected"),
            "submitted": t.get("submitted"),
            "missing": t.get("missing"),
            "extra_submitted": t.get("extra_submitted"),
            "received_sum": t.get("received_sum"),
            "unbilled_sum": t.get("unbilled_sum"),
            "outstanding_sum": t.get("outstanding_sum"),
            "overdue_sum": t.get("overdue_sum"),
            "plan_item_count": t.get("plan_item_count"),
            "high_priority_plan_count": t.get("high_priority_plan_count"),
            "no_commitment_count": t.get("no_commitment_count"),
            "cross_team_support_count": t.get("cross_team_support_count"),
        }
        for t in (metric_json.get("balances_by_team") or [])
    ]
    support_fact_rows = [
        (
            {
                "id": r.get("id"),
                "dept_id": r.get("dept_id"),
                "dept_name": r.get("dept_name"),
                "status": r.get("status"),
                "difficulty_text": r.get("difficulty_text"),
                "support_types": r.get("support_types"),
                "needs_support": r.get("needs_support"),
            }
            if is_cxo
            else {
                "id": r.get("id"),
                "owner_id": r.get("owner_id"),
                "owner_name": r.get("owner_name"),
                "status": r.get("status"),
                "difficulty_text": r.get("difficulty_text"),
                "support_types": r.get("support_types"),
                "needs_support": r.get("needs_support"),
            }
        )
        for r in (metric_json.get("support_requests") or [])
    ]
    metrics_payload: dict[str, Any] = {
        "expected": metric_json.get("expected"),
        "submitted": metric_json.get("submitted"),
        "missing": metric_json.get("missing"),
        "received_sum": metric_json.get("received_sum"),
        "unbilled_sum": metric_json.get("unbilled_sum"),
        "outstanding_sum": metric_json.get("outstanding_sum"),
        "overdue_sum": metric_json.get("overdue_sum"),
        "plan_item_count": metric_json.get("plan_item_count"),
        "high_priority_plan_count": metric_json.get("high_priority_plan_count"),
        "no_commitment_count": metric_json.get("no_commitment_count"),
        "no_commitment_by_reason": metric_json.get("no_commitment_by_reason"),
        "support_by_type": metric_json.get("support_by_type"),
        "balances_by_team": teams_for_facts,
        "support_requests": support_fact_rows,
    }
    if not is_cxo:
        metrics_payload["balances_by_owner"] = metric_json.get("balances_by_owner")
        metrics_payload["received_by_owner"] = metric_json.get("received_by_owner")
    return {
        "period_key": period_key,
        "scope": {"type": scope.get("scope_type"), "id": scope.get("scope_id"), "name": scope_name},
        "metrics": metrics_payload,
        "teams": teams_for_facts,
        "owners": owners_for_facts,
        "submission_ids": submission_ids,
        "support_ids": [r.get("id") for r in (metric_json.get("support_requests") or [])],
    }


# ---- Markdown 渲染 ------------------------------------------------------------

def _render_team_ai_markdown(team_ai: Mapping[str, Any]) -> list[str]:
    lines = [f"## 团队 AI 分析（{AI_NOTICE}）"]
    sections = team_ai.get("sections") or {}
    labels = {
        "team_overview": "团队整体概况",
        "plan_quality": "计划质量共性问题",
        "risks": "风险信号与支持需求",
        "actions": "管理建议",
    }
    for key in ("team_overview", "plan_quality", "risks", "actions"):
        lines.append(f"### {labels[key]}")
        for item in sections.get(key) or []:
            text = str(item.get("text") or "").strip()
            if text:
                lines.append(f"- {text}")
    return lines


def _render_support_markdown(metric_json: Mapping[str, Any], *, scope_type: str) -> list[str]:
    is_cxo = scope_type == REPORT_SCOPE_CXO
    lines = ["## 跨团队支持需求" if is_cxo else "## 支持需求"]
    support_by_type = metric_json.get("support_by_type") or {}
    if support_by_type:
        dist = "，".join(f"{_support_type_label(k)} {v}" for k, v in support_by_type.items())
        lines.append(f"- 类型分布：{dist}")
    active_supports = [
        req for req in (metric_json.get("support_requests") or [])
        if req.get("needs_support") and req.get("status") != SUPPORT_STATUS_NOT_REQUIRED
    ]
    for req in _sort_support_requests(active_supports):
        prefix = (
            req.get("dept_name") or req.get("dept_id") or UNASSIGNED_DEPT_NAME
            if is_cxo
            else (req.get("owner_name") or "-")
        )
        urg = str(req.get("urgency") or "").strip().lower()
        urg_tag = f"【{_level_label(urg)}】" if urg else ""
        entity = _format_support_entity(req)
        entity_part = f"｜{entity}" if entity else ""
        types = [_support_type_label(t) for t in (req.get("support_types") or []) if t]
        type_str = "、".join(types) if types else "-"
        expect_date = str(req.get("expect_date") or "").strip()
        expect_part = f"；期望：{expect_date}" if expect_date else ""
        diff_text = str(req.get("difficulty_text") or "").strip()[:120]
        lines.append(f"- {urg_tag}{prefix}{entity_part}：{diff_text}（类型：{type_str}{expect_part}）")
    if not active_supports:
        lines.append("- 本周暂无跨团队支持需求" if is_cxo else "- 本周暂无支持需求")
    lines.append("")
    return lines


_NO_COMMITMENT_REASON_ORDER: dict[str, int] = {
    "no_opportunity": 0,
    "leave": 1,
    "role_change": 2,
    "other": 3,
}


def _format_plan_overview_line(metric_json: Mapping[str, Any]) -> str:
    plan_cnt = int(metric_json.get("plan_item_count") or 0)
    high_cnt = int(metric_json.get("high_priority_plan_count") or 0)
    no_commit = int(metric_json.get("no_commitment_count") or 0)
    base = f"共提交 {plan_cnt} 条计划（高优先级 {high_cnt} 条）"
    if no_commit > 0:
        reason_map = metric_json.get("no_commitment_by_reason") or {}
        if reason_map:
            ordered = sorted(
                reason_map.items(),
                key=lambda kv: (-int(kv[1] or 0), _NO_COMMITMENT_REASON_ORDER.get(str(kv[0]), 99), str(kv[0])),
            )
            reason_desc = "，".join(f"{_reason_label(k)} {v}" for k, v in ordered)
            base += f"，{no_commit} 人暂无可承诺计划（{reason_desc}）"
        else:
            base += f"，{no_commit} 人暂无可承诺计划"
    return base


def render_markdown(
    *,
    title: str,
    period_key: str,
    period: CRMWeeklyPlanPeriod,
    metric_json: Mapping[str, Any],
    team_ai: Optional[Mapping[str, Any]],
    member_ai_summaries: Sequence[Mapping[str, Any]],
    scope_type: str,
    report_type: str,
    scope_name: str,
) -> str:
    lines: list[str] = [f"# {title}", ""]
    if report_type == REPORT_TYPE_PREVIEW:
        lines.append("> 预览版，周一 00:00 锁定后出正式版；本快照为周日生成，不提供刷新。")
        lines.append("")
    range_fields = period_range_fields(period)
    lines.append(
        f"- 数据周：{period_key}（{range_fields['week_start']} 至 {range_fields['week_end']}）"
        f" | 计划周：{range_fields['plan_week_key']}（{range_fields['plan_week_start']} 至 {range_fields['plan_week_end']}）"
        f" | 数据截止：{period.report_date.isoformat() if period.report_date else ''}"
    )
    lines.append("")

    if scope_type == REPORT_SCOPE_CXO:
        active_supports = [
            req for req in (metric_json.get("support_requests") or [])
            if req.get("needs_support") and req.get("status") != SUPPORT_STATUS_NOT_REQUIRED
        ]
        high_supports = sum(1 for r in active_supports if str(r.get("urgency") or "").lower() == "high")

        lines.append("## 公司总览")
        lines.append(
            f"- 填写进度：应填 {metric_json.get('expected', 0)} 人，已提交 {metric_json.get('submitted', 0)} 人，"
            f"未填 {metric_json.get('missing', 0)} 人"
            f"（有账号未填 {metric_json.get('missing_with_account', 0)} 人，"
            f"未开通系统账号 {metric_json.get('missing_without_account', 0)} 人）"
        )
        extra_count = int(metric_json.get("extra_submitted") or 0)
        if extra_count > 0:
            lines.append(f"- 名单外提交 {extra_count} 人（不计入应填 / 已填）")
        lines.append(
            "- 回款汇总（销售填报，单位：万元）："
            f"已回款合计 {_fmt_wan(metric_json.get('received_sum'))}｜"
            f"未开票合计 {_fmt_wan(metric_json.get('unbilled_sum'))}｜"
            f"未回款合计 {_fmt_wan(metric_json.get('outstanding_sum'))}｜"
            f"逾期款合计 {_fmt_wan(metric_json.get('overdue_sum'))}"
        )
        lines.append(
            "- 公司总计精确值（元）："
            f"已回款合计 {_fmt_yuan_exact(metric_json.get('received_sum'))}｜"
            f"未开票合计 {_fmt_yuan_exact(metric_json.get('unbilled_sum'))}｜"
            f"未回款合计 {_fmt_yuan_exact(metric_json.get('outstanding_sum'))}｜"
            f"逾期款合计 {_fmt_yuan_exact(metric_json.get('overdue_sum'))}"
        )
        lines.append(f"- 下周计划概览：{_format_plan_overview_line(metric_json)}")
        support_summary = f"{len(active_supports)} 条"
        if high_supports > 0:
            support_summary += f"（高紧急 {high_supports} 条）"
        lines.append(f"- 跨团队支持需求：{support_summary}")
        lines.append(
            "- 口径说明：四项回款金额由销售填报，按团队成员汇总到部门、各部门汇总到公司（未按客户去重）；"
            "正文金额按万元四舍五入保留两位小数，各部门展示值之和与公司总计可能存在 0.01 万元尾差（精确值以结构化数据为准）；"
            "组织报告仅展示团队级汇总，不展开个人明细。"
        )
        lines.append("")

        lines.extend(_render_support_markdown(metric_json, scope_type=scope_type))

        lines.append("## 各团队对比")
        teams = metric_json.get("balances_by_team") or []
        if teams:
            lines.append("| 团队 | 应填/已填/未填 | 名单外 | 已回款(万元) | 未开票(万元) | 未回款(万元) | 逾期(万元) | 跨团队需求 | 下周计划(高优) | 暂无承诺 |")
            lines.append("| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
            for dept in teams:
                dept_label = str(dept.get("dept_name") or dept.get("dept_id") or UNASSIGNED_DEPT_NAME).replace("|", "/")
                exp = int(dept.get("expected") or 0)
                sub = int(dept.get("submitted") or 0)
                miss = int(dept.get("missing") if dept.get("missing") is not None else max(0, exp - sub))
                extra = int(dept.get("extra_submitted") or 0)
                cross_cnt = int(dept.get("cross_team_support_count") or 0)
                plan_cnt = int(dept.get("plan_item_count") or 0)
                high_plan_cnt = int(dept.get("high_priority_plan_count") or 0)
                no_commit_cnt = int(dept.get("no_commitment_count") or 0)
                lines.append(
                    f"| {dept_label} | {exp}/{sub}/{miss} | {extra} | "
                    f"{_fmt_wan_num(dept.get('received_sum'))} | "
                    f"{_fmt_wan_num(dept.get('unbilled_sum'))} | "
                    f"{_fmt_wan_num(dept.get('outstanding_sum'))} | "
                    f"{_fmt_wan_num(dept.get('overdue_sum'))} | "
                    f"{cross_cnt} | {plan_cnt}({high_plan_cnt}) | {no_commit_cnt} |"
                )
        else:
            lines.append("- 暂无团队数据")
        missing_groups = metric_json.get("missing_owners") or []
        if missing_groups:
            lines.append("")
            lines.append("- 未填情况（按团队）：")
            for group in missing_groups:
                miss_cnt = int(group.get("missing_count") or 0)
                without_acc_cnt = int(group.get("missing_without_account") or 0)
                with_acc_cnt = int(
                    group.get("missing_with_account")
                    if group.get("missing_with_account") is not None
                    else max(0, miss_cnt - without_acc_cnt)
                )
                lines.append(
                    f"  - {group.get('dept_name') or group.get('dept_id') or UNASSIGNED_DEPT_NAME}"
                    f"：未填 {miss_cnt} 人（有账号未填 {with_acc_cnt} 人，未开通账号 {without_acc_cnt} 人）"
                )
        lines.append("")

        if team_ai:
            lines.extend(_render_team_ai_markdown(team_ai))
        lines.append("")
        return "\n".join(lines)

    # ---- 负责人部门报告（保留完整成员级明细，金额以万元展示） --------------------
    lines.append("## 填写情况")
    lines.append(
        f"- 应填 {metric_json.get('expected', 0)} 人，已提交 {metric_json.get('submitted', 0)} 人，"
        f"未填 {metric_json.get('missing', 0)} 人"
        f"（有账号未填 {metric_json.get('missing_with_account', 0)} 人，"
        f"未开通系统账号 {metric_json.get('missing_without_account', 0)} 人）"
    )

    def _names(rows: Sequence[Mapping[str, Any]]) -> str:
        return ", ".join(str(m.get("owner_name") or m.get("owner_id")) for m in rows)

    submitted_names = metric_json.get("submitted_owners") or []
    if submitted_names:
        lines.append(f"- 已填名单：{_names(submitted_names)}")
    extra_rows = metric_json.get("extra_submitted_owners") or []
    if extra_rows:
        lines.append(f"- 名单外提交 {len(extra_rows)} 人（不计入应填 / 已填）：{_names(extra_rows)}")
    missing_owners = metric_json.get("missing_owner_rows") or []
    if missing_owners:
        with_acc = [m for m in missing_owners if m.get("has_account", True)]
        without_acc = [m for m in missing_owners if not m.get("has_account", True)]
        if with_acc:
            lines.append(f"- 有账号未填：{_names(with_acc)}")
        if without_acc:
            lines.append(f"- 未开通系统账号（收不到提醒，需先开通）：{_names(without_acc)}")
    lines.append("")

    lines.append("## 回款汇总（销售填报，单位：万元）")
    lines.append(f"- 已回款合计：{_fmt_wan(metric_json.get('received_sum'))}")
    lines.append(f"- 未开票合计：{_fmt_wan(metric_json.get('unbilled_sum'))}")
    lines.append(f"- 未回款合计：{_fmt_wan(metric_json.get('outstanding_sum'))}")
    lines.append(f"- 逾期款合计：{_fmt_wan(metric_json.get('overdue_sum'))}")
    lines.append("- 部门合计由团队成员销售填报直接加和汇总（未按客户去重）；各成员明细如下：")
    received_map = {
        str(r.get("owner_id")): r.get("received_amount") or "0.00"
        for r in (metric_json.get("received_by_owner") or [])
    }
    for bal in metric_json.get("balances_by_owner") or []:
        owner_received = received_map.get(str(bal.get("owner_id")), "0.00")
        lines.append(
            f"  - {bal.get('owner_name')}：已回款 {_fmt_wan(owner_received)}，"
            f"未开票 {_fmt_wan(bal.get('unbilled_amount'))}，"
            f"未回款 {_fmt_wan(bal.get('outstanding_amount'))}，逾期 {_fmt_wan(bal.get('overdue_amount'))}"
        )
    if not (metric_json.get("balances_by_owner") or []):
        lines.append("  - 未提交 / 无数据")
    lines.append("")

    lines.extend(_render_support_markdown(metric_json, scope_type=scope_type))

    lines.append("## 团队成员计划")
    lines.append(f"- 计划概览：{_format_plan_overview_line(metric_json)}")
    summary_by_owner = {str(s.get("owner_id")): s for s in member_ai_summaries}
    for member in metric_json.get("members") or []:
        lines.append(f"### {member.get('owner_name')}")
        lines.append(
            f"- 回款：已回款 {_fmt_wan(member.get('received_amount'))}，未开票 {_fmt_wan(member.get('unbilled_amount'))}，"
            f"未回款 {_fmt_wan(member.get('outstanding_amount'))}，逾期 {_fmt_wan(member.get('overdue_amount'))}"
            f"（销售填报，版本 v{member.get('version')}，提交 {member.get('submit_at')}）"
        )
        if member.get("plan_status") == PLAN_STATUS_NO_COMMITMENT:
            lines.append(f"- 本周暂无可承诺计划（原因：{_reason_label(member.get('plan_status_reason'))}）")
        for p in member.get("plan_items") or []:
            lines.append(
                f"- 计划：{p.get('entity_name') or '-'}｜{p.get('action') or '-'}｜优先级 {_level_label(p.get('priority'))}"
            )
        if member.get("no_support_needed"):
            lines.append("- 本周暂无困难或支持需求")
        for r in member.get("support_requests") or []:
            lines.append(f"- 支持需求：{r.get('difficulty_text') or ''}")
        summary_entry = summary_by_owner.get(str(member.get("owner_id")))
        if summary_entry and summary_entry.get("summary"):
            lines.append(f"- 计划摘要（{AI_NOTICE}）：{summary_entry.get('summary')}")
    lines.append("")

    if team_ai:
        lines.extend(_render_team_ai_markdown(team_ai))
    lines.append("")
    return "\n".join(lines)


# ---- 报告生成与持久化 ---------------------------------------------------------

def _report_to_dict(row: CRMWeeklyPlanReport) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "period_key": row.period_key,
        "scope_type": row.scope_type,
        "scope_id": row.scope_id,
        "scope_name": row.scope_name,
        "report_type": row.report_type,
        "report_key": row.report_key,
        "title": row.title,
        "status": row.status,
        "version": row.version,
        "markdown": row.markdown,
        "metric_json": row.metric_json,
        "team_ai_json": row.team_ai_json,
        "member_ai_json": row.member_ai_json,
        "missing_owners": row.missing_owners_json,
        "generated_at": iso(row.generated_at),
        "data_cutoff_at": iso(row.data_cutoff_at),
        "first_published_at": iso(row.first_published_at),
        "error_message": row.error_message,
        "is_preview": row.report_type == REPORT_TYPE_PREVIEW,
    }


def _get_report_row(
    session: Session, period_key: str, scope_type: str, scope_id: str, report_type: str
) -> Optional[CRMWeeklyPlanReport]:
    return session.exec(
        select(CRMWeeklyPlanReport).where(
            CRMWeeklyPlanReport.period_key == period_key,
            CRMWeeklyPlanReport.scope_type == scope_type,
            CRMWeeklyPlanReport.scope_id == scope_id,
            CRMWeeklyPlanReport.report_type == report_type,
        )
    ).first()


def build_and_store_report(
    session: Session,
    period: CRMWeeklyPlanPeriod,
    *,
    scope_type: str,
    scope_id: str,
    scope_name: str,
    report_type: str,
    now: Optional[datetime] = None,
    allow_processing_rebuild: bool = False,
) -> dict[str, Any]:
    now = as_utc(now) or utcnow()
    if scope_type == REPORT_SCOPE_LEADER:
        dept_owners = session.exec(
            select(CRMWeeklyPlanOwner).where(
                CRMWeeklyPlanOwner.period_id == period.id,
                CRMWeeklyPlanOwner.dept_id == scope_id,
            )
        ).all()
        if not dept_owners:
            raise WeeklyPlanError(404, ERR_NOT_FOUND, "该部门本周期无应填人，不生成空报告")
    existing = _get_report_row(session, period.period_key, scope_type, scope_id, report_type)
    if existing is not None and existing.status == REPORT_STATUS_PUBLISHED:
        # preview 成功固定快照不再覆盖；formal published 冻结不可重建
        return {"status": "skipped", "reason": "already_published", "report": _report_to_dict(existing)}
    if existing is not None and existing.status == REPORT_STATUS_PROCESSING and not allow_processing_rebuild:
        return {"status": "skipped", "reason": "processing", "report": _report_to_dict(existing)}

    version = 1
    if existing is not None:
        version = existing.version + 1
        row = existing
    else:
        row = CRMWeeklyPlanReport(
            period_key=period.period_key,
            scope_type=scope_type,
            scope_id=scope_id,
            scope_name=scope_name,
            report_type=report_type,
            report_key=report_key_for(scope_type, report_type),
        )
    row.status = REPORT_STATUS_PROCESSING
    row.version = version
    row.error_message = None
    row.title = title_for(period.period_key, scope_type, scope_name, report_type)
    session.add(row)
    session.commit()
    session.refresh(row)

    try:
        data = build_report_data(
            session, period, scope_type, scope_id, scope_name,
            report_type=report_type, now=now,
        )
        metric_json = data["metric_json"]
        include_member_summary = weekly_plan_member_summary_enabled() and scope_type == REPORT_SCOPE_LEADER
        scope_owner_ids = {str(o.owner_id) for o in data["scope_data"]["owners"] if not o.excluded}
        submissions = [
            sub for sub in data["scope_data"]["sub_by_owner"].values()
            if sub is not None
            and sub.status == SUBMISSION_STATUS_SUBMITTED
            and str(sub.owner_id) in scope_owner_ids
        ]
        member_ai = generate_member_summaries(session, submissions) if include_member_summary else []
        if weekly_plan_ai_enabled():
            team_facts = build_team_facts(metric_json, period_key=period.period_key, scope_name=scope_name)
            team_ai = generate_team_ai(team_facts, scope_name)
        else:
            team_ai = None
        markdown = render_markdown(
            title=row.title,
            period_key=period.period_key,
            period=period,
            metric_json=metric_json,
            team_ai=team_ai,
            member_ai_summaries=member_ai,
            scope_type=scope_type,
            report_type=report_type,
            scope_name=scope_name,
        )
        row.markdown = markdown
        row.metric_json = metric_json
        row.team_ai_json = team_ai
        row.member_ai_json = member_ai
        row.missing_owners_json = data["missing_owners_payload"]
        row.status = REPORT_STATUS_PUBLISHED
        row.generated_at = now
        row.data_cutoff_at = as_utc(period.data_cutoff_at) or as_utc(period.lock_at)
        if row.first_published_at is None:
            row.first_published_at = now
        session.add(row)
        session.commit()
        session.refresh(row)
        return {"status": "published", "report": _report_to_dict(row)}
    except Exception as exc:
        session.rollback()
        row = session.get(CRMWeeklyPlanReport, row.id)
        if row is not None:
            row.status = REPORT_STATUS_FAILED
            row.error_message = str(exc)[:2000]
            row.version = version
            session.add(row)
            session.commit()
        logger.warning(
            "weekly_plan report build failed period=%s scope=%s/%s type=%s: %s",
            period.period_key, scope_type, scope_id, report_type, exc,
        )
        return {"status": "failed", "error": str(exc)}


def _resolve_default_scope_id(viewer: Viewer, scope_type: str, scope_id: str) -> str:
    cleaned = str(scope_id or "").strip()
    if cleaned:
        return cleaned
    if scope_type == REPORT_SCOPE_CXO:
        return "root"
    if scope_type == REPORT_SCOPE_LEADER:
        if viewer.primary_dept_id and viewer.primary_dept_id in viewer.leader_scope_dept_ids:
            return viewer.primary_dept_id
        if viewer.leader_dept_ids:
            return str(viewer.leader_dept_ids[0])
        if viewer.leader_scope_dept_ids:
            return sorted(viewer.leader_scope_dept_ids)[0]
    return ""


def _can_view_scope(
    viewer: Viewer,
    *,
    scope_type: str,
    scope_id: str,
    report_type: str,
) -> bool:
    if report_type == REPORT_TYPE_PREVIEW:
        return bool(
            viewer.is_leader
            and scope_type == REPORT_SCOPE_LEADER
            and str(scope_id) in viewer.leader_scope_dept_ids
        )
    if scope_type == REPORT_SCOPE_CXO:
        return bool(viewer.is_cxo or viewer.is_admin or viewer.is_company_wide)
    if scope_type == REPORT_SCOPE_LEADER:
        if viewer.is_admin:
            return True
        return bool(viewer.is_leader and str(scope_id) in viewer.leader_scope_dept_ids)
    return False


def _can_view_report(viewer: Viewer, row: CRMWeeklyPlanReport) -> bool:
    return _can_view_scope(
        viewer,
        scope_type=row.scope_type,
        scope_id=row.scope_id,
        report_type=row.report_type,
    )


def _can_view_member_summaries(viewer: Viewer, row: CRMWeeklyPlanReport) -> bool:
    """成员摘要仅负责人本部门报告可见；CXO 与运营管理员不返回成员摘要。"""
    if row.scope_type != REPORT_SCOPE_LEADER:
        return False
    return bool(viewer.is_leader and str(row.scope_id) in viewer.leader_scope_dept_ids)


def _parse_money(value: Any) -> Decimal:
    if value is None or value == "":
        return Decimal("0")
    try:
        return Decimal(str(value))
    except Exception:
        return Decimal("0")


def _has_money_value(mapping: Mapping[str, Any], key: str) -> bool:
    val = mapping.get(key)
    return val is not None and val != ""


def _team_ai_has_personal_evidence(team_ai: Any) -> bool:
    if not isinstance(team_ai, Mapping):
        return False

    def _ev_is_personal(ev: Any) -> bool:
        if not isinstance(ev, Mapping):
            return False
        eid = str(ev.get("id") or "").strip().lower()
        src = str(ev.get("source") or "").strip().lower()
        return eid.startswith(("owner:", "submission:")) or src in ("owner", "submission")

    for ev in team_ai.get("evidence") or []:
        if _ev_is_personal(ev):
            return True
    sections = team_ai.get("sections")
    if isinstance(sections, Mapping):
        for items in sections.values():
            for item in items or []:
                if not isinstance(item, Mapping):
                    continue
                for ev in item.get("evidence") or []:
                    if _ev_is_personal(ev):
                        return True
    return False


def _sanitize_cxo_metric_json(metric_json: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    """将 CXO 报告的 metric_json 统一收敛到团队粒度；返回 (收敛后 dict, 是否需要重渲染并清洗旧 AI)。"""
    had_personal = any(
        bool(metric_json.get(k))
        for k in (
            "members",
            "submitted_owners",
            "extra_submitted_owners",
            "received_by_owner",
            "balances_by_owner",
            "amount_traces",
            "missing_owner_rows",
        )
    )
    is_legacy_schema = any(
        not _has_money_value(metric_json, k)
        for k in ("unbilled_sum", "outstanding_sum", "overdue_sum")
    ) or any(
        metric_json.get(k) is None
        for k in ("plan_item_count", "high_priority_plan_count", "no_commitment_count", "no_commitment_by_reason")
    )
    sanitized = dict(metric_json)
    for k in (
        "members",
        "submitted_owners",
        "extra_submitted_owners",
        "received_by_owner",
        "balances_by_owner",
        "amount_traces",
        "missing_owner_rows",
    ):
        sanitized[k] = []

    raw_missing = metric_json.get("missing_owners") or []
    clean_missing: list[dict[str, Any]] = []
    for group in raw_missing:
        if not isinstance(group, Mapping):
            continue
        if group.get("owners"):
            had_personal = True
        miss_cnt = int(group.get("missing_count") or 0)
        without_acc = int(group.get("missing_without_account") or 0)
        with_acc = int(
            group.get("missing_with_account")
            if group.get("missing_with_account") is not None
            else max(0, miss_cnt - without_acc)
        )
        dept_id = str(group.get("dept_id") or "")
        clean_missing.append({
            "dept_id": dept_id,
            "dept_name": group.get("dept_name") or dept_id or UNASSIGNED_DEPT_NAME,
            "missing_count": miss_cnt,
            "missing_with_account": with_acc,
            "missing_without_account": without_acc,
            "owners": [],
        })
    sanitized["missing_owners"] = clean_missing

    raw_teams = metric_json.get("balances_by_team") or []
    clean_teams: list[dict[str, Any]] = []
    total_unbilled = Decimal("0")
    total_outstanding = Decimal("0")
    total_overdue = Decimal("0")
    for team in raw_teams:
        if not isinstance(team, Mapping):
            continue
        raw_balances = team.get("balances") or []
        if raw_balances:
            had_personal = True
        t_copy = dict(team)
        dept_id = str(t_copy.get("dept_id") or "")
        t_copy["dept_name"] = t_copy.get("dept_name") or dept_id or UNASSIGNED_DEPT_NAME
        if not _has_money_value(t_copy, "unbilled_sum"):
            is_legacy_schema = True
            t_unbilled = sum(
                (_parse_money(b.get("unbilled_amount")) for b in raw_balances if isinstance(b, Mapping)),
                Decimal("0"),
            )
        else:
            t_unbilled = _parse_money(t_copy.get("unbilled_sum"))
        if not _has_money_value(t_copy, "outstanding_sum"):
            is_legacy_schema = True
            t_outstanding = sum(
                (_parse_money(b.get("outstanding_amount")) for b in raw_balances if isinstance(b, Mapping)),
                Decimal("0"),
            )
        else:
            t_outstanding = _parse_money(t_copy.get("outstanding_sum"))
        if not _has_money_value(t_copy, "overdue_sum"):
            is_legacy_schema = True
            t_overdue = sum(
                (_parse_money(b.get("overdue_amount")) for b in raw_balances if isinstance(b, Mapping)),
                Decimal("0"),
            )
        else:
            t_overdue = _parse_money(t_copy.get("overdue_sum"))
        t_copy["unbilled_sum"] = fmt_money(t_unbilled)
        t_copy["outstanding_sum"] = fmt_money(t_outstanding)
        t_copy["overdue_sum"] = fmt_money(t_overdue)
        total_unbilled += t_unbilled
        total_outstanding += t_outstanding
        total_overdue += t_overdue
        t_copy["balances"] = []
        if t_copy.get("missing") is None:
            is_legacy_schema = True
            t_copy["missing"] = max(0, int(t_copy.get("expected") or 0) - int(t_copy.get("submitted") or 0))
        clean_teams.append(t_copy)
    sanitized["balances_by_team"] = clean_teams
    if not _has_money_value(sanitized, "unbilled_sum"):
        sanitized["unbilled_sum"] = fmt_money(total_unbilled)
    if not _has_money_value(sanitized, "outstanding_sum"):
        sanitized["outstanding_sum"] = fmt_money(total_outstanding)
    if not _has_money_value(sanitized, "overdue_sum"):
        sanitized["overdue_sum"] = fmt_money(total_overdue)

    raw_supports = metric_json.get("support_requests") or []
    clean_supports: list[dict[str, Any]] = []
    cross_support_by_dept: dict[str, int] = {}
    for req in raw_supports:
        if not isinstance(req, Mapping):
            continue
        if "owner_id" in req or "owner_name" in req:
            had_personal = True
        clean_req = {k: v for k, v in req.items() if k not in ("owner_id", "owner_name")}
        clean_supports.append(clean_req)
        if clean_req.get("needs_support") and clean_req.get("status") != SUPPORT_STATUS_NOT_REQUIRED:
            d_key = str(clean_req.get("dept_id") or "")
            cross_support_by_dept[d_key] = cross_support_by_dept.get(d_key, 0) + 1
    sanitized["support_requests"] = clean_supports

    raw_members = metric_json.get("members") or []
    plan_by_dept: dict[str, int] = {}
    high_plan_by_dept: dict[str, int] = {}
    no_commit_by_dept: dict[str, int] = {}
    no_commit_reasons: dict[str, int] = {}
    for m in raw_members:
        if not isinstance(m, Mapping):
            continue
        d_key = str(m.get("dept_id") or "")
        p_items = m.get("plan_items") or []
        plan_by_dept[d_key] = plan_by_dept.get(d_key, 0) + len(p_items)
        high_plan_by_dept[d_key] = high_plan_by_dept.get(d_key, 0) + sum(
            1 for p in p_items if isinstance(p, Mapping) and str(p.get("priority") or "").lower() == "high"
        )
        if m.get("plan_status") == PLAN_STATUS_NO_COMMITMENT:
            no_commit_by_dept[d_key] = no_commit_by_dept.get(d_key, 0) + 1
            reason = str(m.get("plan_status_reason") or "other")
            no_commit_reasons[reason] = no_commit_reasons.get(reason, 0) + 1

    for t_copy in clean_teams:
        d_key = str(t_copy.get("dept_id") or "")
        if t_copy.get("plan_item_count") is None:
            is_legacy_schema = True
            t_copy["plan_item_count"] = plan_by_dept.get(d_key, 0)
        if t_copy.get("high_priority_plan_count") is None:
            is_legacy_schema = True
            t_copy["high_priority_plan_count"] = high_plan_by_dept.get(d_key, 0)
        if t_copy.get("no_commitment_count") is None:
            is_legacy_schema = True
            t_copy["no_commitment_count"] = no_commit_by_dept.get(d_key, 0)
        if t_copy.get("cross_team_support_count") is None:
            is_legacy_schema = True
            t_copy["cross_team_support_count"] = cross_support_by_dept.get(d_key, 0)

    if sanitized.get("plan_item_count") is None:
        sanitized["plan_item_count"] = sum(int(t.get("plan_item_count") or 0) for t in clean_teams)
    if sanitized.get("high_priority_plan_count") is None:
        sanitized["high_priority_plan_count"] = sum(int(t.get("high_priority_plan_count") or 0) for t in clean_teams)
    if sanitized.get("no_commitment_count") is None:
        sanitized["no_commitment_count"] = sum(int(t.get("no_commitment_count") or 0) for t in clean_teams)
    if sanitized.get("no_commitment_by_reason") is None:
        sanitized["no_commitment_by_reason"] = no_commit_reasons

    sanitized["data_origin_note"] = (
        "回款四项金额均由销售填报（sales_confirmed）；部门合计由团队成员加和汇总，组织合计由各部门汇总（未按客户去重），组织报告不展开个人明细"
    )
    return sanitized, (had_personal or is_legacy_schema)


def get_report_detail(
    session: Session,
    viewer: Viewer,
    *,
    period_key: str,
    scope_type: str,
    scope_id: str,
    report_type: str = REPORT_TYPE_FORMAL,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    now = as_utc(now) or utcnow()
    period = get_period(session, period_key)
    if report_type not in (REPORT_TYPE_FORMAL, REPORT_TYPE_PREVIEW):
        raise WeeklyPlanError(422, "VALIDATION_FAILED", "report_type 应为 formal / preview")
    if scope_type not in (REPORT_SCOPE_LEADER, REPORT_SCOPE_CXO):
        raise WeeklyPlanError(422, "VALIDATION_FAILED", "scope_type 应为 leader / cxo")
    if report_type == REPORT_TYPE_PREVIEW and scope_type != REPORT_SCOPE_LEADER:
        raise WeeklyPlanError(422, "VALIDATION_FAILED", "preview 仅支持 scope_type=leader")
    resolved_scope_id = _resolve_default_scope_id(viewer, scope_type, scope_id)
    if not _can_view_scope(
        viewer, scope_type=scope_type, scope_id=resolved_scope_id, report_type=report_type
    ):
        raise WeeklyPlanError(403, "NO_PERMISSION", "无权查看该报告")
    row = _get_report_row(session, period_key, scope_type, resolved_scope_id, report_type)
    if row is None:
        raise WeeklyPlanError(404, "REPORT_NOT_READY", "报告尚未生成")
    if row.status == REPORT_STATUS_FAILED:
        raise WeeklyPlanError(502, "REPORT_FAILED", "报告生成失败，稍后重试")
    can_see_summaries = _can_view_member_summaries(viewer, row)
    member_summaries = list(row.member_ai_json or []) if can_see_summaries else []
    team_ai_for_response = row.team_ai_json
    base = _report_to_dict(row)
    base.pop("member_ai_json", None)
    base.pop("team_ai_json", None)
    if row.scope_type == REPORT_SCOPE_CXO and isinstance(base.get("metric_json"), Mapping):
        # CXO 组织报告统一收敛为团队粒度，兼容历史已发布快照（含清洗旧团队 AI 文本）
        sanitized_metric, needs_rerender = _sanitize_cxo_metric_json(base["metric_json"])
        drop_team_ai = needs_rerender or _team_ai_has_personal_evidence(row.team_ai_json)
        if drop_team_ai:
            team_ai_for_response = None
            needs_rerender = True
        base["metric_json"] = sanitized_metric
        base["missing_owners"] = sanitized_metric["missing_owners"]
        if needs_rerender:
            base["markdown"] = render_markdown(
                title=row.title,
                period_key=row.period_key,
                period=period,
                metric_json=sanitized_metric,
                team_ai=team_ai_for_response,
                member_ai_summaries=[],
                scope_type=row.scope_type,
                report_type=row.report_type,
                scope_name=row.scope_name,
            )
    base["data_cutoff_at"] = iso(row.data_cutoff_at) or iso(period.data_cutoff_at)
    base.update(period_range_fields(period))
    base.update({
        "is_preview": report_type == REPORT_TYPE_PREVIEW,
        "preview_generated_at": iso(row.generated_at) if report_type == REPORT_TYPE_PREVIEW else None,
        "support_requests": (base.get("metric_json") or {}).get("support_requests") or [],
        "team_ai_analysis": team_ai_for_response,
        "member_ai_summaries": member_summaries,
    })
    return base


def reports_mine(
    session: Session,
    viewer: Viewer,
    *,
    page: int = 1,
    page_size: int = 20,
    scope_type: Optional[str] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """当前用户有权限查看的报告列表：同一周期同一范围只返回一条。"""
    now = as_utc(now) or utcnow()
    if scope_type is not None and scope_type not in (REPORT_SCOPE_LEADER, REPORT_SCOPE_CXO):
        raise WeeklyPlanError(422, "VALIDATION_FAILED", "scope_type 应为 leader / cxo")
    if not viewer.is_leader and not viewer.is_company_wide:
        return {"items": [], "total": 0, "page": max(1, int(page or 1)), "page_size": max(1, min(100, int(page_size or 20)))}
    page = max(1, int(page or 1))
    page_size = max(1, min(100, int(page_size or 20)))
    periods = list(
        session.exec(
            select(CRMWeeklyPlanPeriod).order_by(CRMWeeklyPlanPeriod.period_key.desc())
        ).all()
    )
    items: list[dict[str, Any]] = []
    for period in periods:
        handled_leader_depts: set[str] = set()
        if viewer.is_admin:
            # 运营管理员：可只读查看 CXO 正式报告与全部部门正式报告
            cxo_formal = _get_report_row(session, period.period_key, REPORT_SCOPE_CXO, "root", REPORT_TYPE_FORMAL)
            if cxo_formal is not None:
                items.append(_mine_item(period, cxo_formal, scope_name=cxo_formal.scope_name or "组织"))
            leader_rows = session.exec(
                select(CRMWeeklyPlanReport)
                .where(
                    CRMWeeklyPlanReport.period_key == period.period_key,
                    CRMWeeklyPlanReport.scope_type == REPORT_SCOPE_LEADER,
                    CRMWeeklyPlanReport.report_type == REPORT_TYPE_FORMAL,
                )
                .order_by(CRMWeeklyPlanReport.scope_id)
            ).all()
            for row in leader_rows:
                handled_leader_depts.add(str(row.scope_id))
                items.append(_mine_item(period, row, scope_name=row.scope_name))
        elif viewer.is_cxo or viewer.is_company_wide:
            formal = _get_report_row(session, period.period_key, REPORT_SCOPE_CXO, "root", REPORT_TYPE_FORMAL)
            if formal is not None:
                items.append(_mine_item(period, formal, scope_name=formal.scope_name or "组织"))
        if viewer.is_leader:
            mine_dept_ids = sorted(set(viewer.leader_scope_dept_ids) or set(viewer.leader_dept_ids))
            for dept_id in mine_dept_ids:
                if str(dept_id) in handled_leader_depts:
                    continue
                formal = _get_report_row(session, period.period_key, REPORT_SCOPE_LEADER, dept_id, REPORT_TYPE_FORMAL)
                preview = _get_report_row(session, period.period_key, REPORT_SCOPE_LEADER, dept_id, REPORT_TYPE_PREVIEW)
                chosen = _pick_leader_row(formal, preview)
                if chosen is not None:
                    items.append(_mine_item(period, chosen, scope_name=chosen.scope_name))
    if scope_type is not None:
        items = [i for i in items if i["scope_type"] == scope_type]
    total = len(items)
    start = (page - 1) * page_size
    return {"items": items[start:start + page_size], "total": total, "page": page, "page_size": page_size}


def _pick_leader_row(
    formal: Optional[CRMWeeklyPlanReport], preview: Optional[CRMWeeklyPlanReport]
) -> Optional[CRMWeeklyPlanReport]:
    """同一周期同一部门只取一条：已发布正式版优先，否则 preview，最后才是未发布的正式版。"""
    if formal is not None and formal.status == REPORT_STATUS_PUBLISHED:
        return formal
    if preview is not None:
        return preview
    return formal


def _mine_item(period: CRMWeeklyPlanPeriod, row: CRMWeeklyPlanReport, *, scope_name: str) -> dict[str, Any]:
    return {
        "period_key": row.period_key,
        **period_range_fields(period),
        "report_type": row.report_type,
        "scope_type": row.scope_type,
        "scope_id": row.scope_id,
        "scope_name": scope_name or row.scope_name,
        "title": row.title,
        "status": row.status,
        "is_preview": row.report_type == REPORT_TYPE_PREVIEW,
        "generated_at": iso(row.generated_at),
        "first_published_at": iso(row.first_published_at),
        "data_cutoff_at": iso(row.data_cutoff_at) or iso(period.data_cutoff_at),
    }
