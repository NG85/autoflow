"""销售周计划报告服务：填写情况/回款/支持需求汇总、Markdown 渲染、preview/formal 快照生成。"""

from __future__ import annotations

import logging
from datetime import datetime
from decimal import Decimal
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
from app.services.crm_weekly_plan_ai_service import (
    generate_member_summaries,
    generate_team_ai,
)
from app.services.crm_weekly_plan_service import (
    ERR_NOT_FOUND,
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
    member_rows: list[dict[str, Any]] = []
    received_by_owner: list[dict[str, Any]] = []
    balances_by_owner: list[dict[str, Any]] = []
    amount_traces: list[dict[str, Any]] = []
    submitted_owner_rows: list[dict[str, Any]] = []
    extra_submitted_rows: list[dict[str, Any]] = []

    for owner, sub in submitted_owners:
        received_sum += sub.received_amount or Decimal("0")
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
                "dept_name": row["dept_name"] or dept_id,
                "missing_count": 0,
                "missing_without_account": 0,
                "owners": [],
            })
            entry["missing_count"] += 1
            if not row["has_account"]:
                entry["missing_without_account"] += 1
            entry["owners"].append({
                "owner_id": row["owner_id"],
                "owner_name": row["owner_name"],
                "state": row["state"],
                "has_account": row["has_account"],
            })
        missing_owners_payload: Any = list(grouped_missing.values())
    else:
        missing_owners_payload = [
            {"owner_id": r["owner_id"], "owner_name": r["owner_name"], "state": r["state"], "has_account": r["has_account"]}
            for r in missing_owner_rows
        ]

    # 支持需求清单。CXO 只看需跨团队支持的诉求，团队内可消化的留给负责人报告。
    support_rows = _support_rows(scope_data, owner_by_id)
    if scope_type == REPORT_SCOPE_CXO:
        support_rows = [req for req in support_rows if req.get("needs_cross_team")]
        for member in member_rows:
            member["support_requests"] = [
                req for req in (member.get("support_requests") or []) if req.get("needs_cross_team")
            ]
    support_by_type: dict[str, int] = {}
    for req in support_rows:
        if not req.get("needs_support") or req.get("status") == SUPPORT_STATUS_NOT_REQUIRED:
            continue
        for stype in req.get("support_types") or []:
            support_by_type[str(stype)] = support_by_type.get(str(stype), 0) + 1

    team_matrix: dict[str, dict[str, Any]] = {}
    for row in member_rows:
        dept = row["dept_id"] or ""
        entry = team_matrix.setdefault(dept, {
            "dept_id": dept,
            "dept_name": row["dept_name"],
            "submitted": 0,
            "expected": 0,
            "extra_submitted": 0,
            "received_sum": "0.00",
            "balances": [],
        })
        entry["submitted" if row["in_roster"] else "extra_submitted"] += 1
    for owner in expected_owners:
        entry = team_matrix.setdefault(owner.dept_id or "", {
            "dept_id": owner.dept_id or "",
            "dept_name": owner.dept_name,
            "submitted": 0,
            "expected": 0,
            "extra_submitted": 0,
            "received_sum": "0.00",
            "balances": [],
        })
        entry["expected"] += 1
    for dept, entry in team_matrix.items():
        dept_received = Decimal("0")
        for owner, sub in submitted_owners:
            if (owner.dept_id or "") != dept:
                continue
            dept_received += sub.received_amount or Decimal("0")
        entry["received_sum"] = fmt_money(dept_received)
        entry["balances"] = [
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

    metric_json: dict[str, Any] = {
        "expected": expected_count,
        "submitted": submitted_count,
        "missing": missing_count,
        "missing_with_account": missing_with_account,
        "missing_without_account": missing_without_account,
        "submitted_owners": submitted_owner_rows,
        "extra_submitted": len(extra_submitted_rows),
        "extra_submitted_owners": extra_submitted_rows,
        "received_sum": fmt_money(received_sum),
        "received_by_owner": received_by_owner,
        "balances_by_owner": balances_by_owner,
        "balances_by_team": list(team_matrix.values()),
        "amount_traces": amount_traces,
        "support_by_type": support_by_type,
        "support_requests": support_rows,
        "data_origin_note": "回款四项金额均由销售填报（sales_confirmed）；未开票/未回款/逾期按人并列，不做跨人合计",
        "members": member_rows,
        "missing_owners": missing_owners_payload,
        "missing_owner_rows": missing_owner_rows,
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
    """给团队 AI 的精简结构化事实包（不包含个人 AI 全文）。"""
    scope = metric_json.get("scope") or {}
    return {
        "period_key": period_key,
        "scope": {"type": scope.get("scope_type"), "id": scope.get("scope_id"), "name": scope_name},
        "metrics": {
            "expected": metric_json.get("expected"),
            "submitted": metric_json.get("submitted"),
            "missing": metric_json.get("missing"),
            "received_sum": metric_json.get("received_sum"),
            "support_by_type": metric_json.get("support_by_type"),
            "balances_by_owner": metric_json.get("balances_by_owner"),
            "received_by_owner": metric_json.get("received_by_owner"),
            "support_requests": [
                {
                    "id": r.get("id"),
                    "owner_id": r.get("owner_id"),
                    "owner_name": r.get("owner_name"),
                    "status": r.get("status"),
                    "difficulty_text": r.get("difficulty_text"),
                    "support_types": r.get("support_types"),
                    "needs_support": r.get("needs_support"),
                }
                for r in (metric_json.get("support_requests") or [])
            ],
        },
        "owners": [
            {"owner_id": m.get("owner_id"), "owner_name": m.get("owner_name"), "dept_id": m.get("dept_id")}
            for m in (metric_json.get("members") or [])
        ],
        "submission_ids": [m.get("submission_id") for m in (metric_json.get("members") or [])],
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
        extra_names = (
            ", ".join(f"{m.get('owner_name') or m.get('owner_id')}（{m.get('dept_name') or '-'}）" for m in extra_rows)
            if scope_type == REPORT_SCOPE_CXO else _names(extra_rows)
        )
        lines.append(f"- 名单外提交 {len(extra_rows)} 人（不计入应填 / 已填）：{extra_names}")
    missing_owners = metric_json.get("missing_owner_rows") or []
    if missing_owners and scope_type == REPORT_SCOPE_CXO:
        lines.append("- 未填名单（按团队）：")
        for group in metric_json.get("missing_owners") or []:
            owners = group.get("owners") or []
            with_acc = [m for m in owners if m.get("has_account", True)]
            without_acc = [m for m in owners if not m.get("has_account", True)]
            parts = []
            if with_acc:
                parts.append(f"有账号未填 {_names(with_acc)}")
            if without_acc:
                parts.append(f"未开通账号 {_names(without_acc)}")
            lines.append(
                f"  - {group.get('dept_name') or group.get('dept_id') or '-'}（{group.get('missing_count')} 人）：{'；'.join(parts)}"
            )
    elif missing_owners:
        with_acc = [m for m in missing_owners if m.get("has_account", True)]
        without_acc = [m for m in missing_owners if not m.get("has_account", True)]
        if with_acc:
            lines.append(f"- 有账号未填：{_names(with_acc)}")
        if without_acc:
            lines.append(f"- 未开通系统账号（收不到提醒，需先开通）：{_names(without_acc)}")
    lines.append("")

    lines.append("## 回款汇总（销售填报）")
    lines.append(
        f"- 已回款合计：{metric_json.get('received_sum')} 元"
    )
    lines.append("- 未开票 / 未回款 / 逾期按人并列展示，各成员自填，未去重；不做跨字段合计。")
    if scope_type == REPORT_SCOPE_CXO:
        for team in metric_json.get("balances_by_team") or []:
            if not team.get("balances"):
                continue
            lines.append(f"  - {team.get('dept_name') or team.get('dept_id') or '-'}：")
            for bal in team.get("balances") or []:
                lines.append(
                    f"    - {bal.get('owner_name')}：未开票 {bal.get('unbilled_amount')} 元，"
                    f"未回款 {bal.get('outstanding_amount')} 元，逾期 {bal.get('overdue_amount')} 元"
                )
    else:
        for bal in metric_json.get("balances_by_owner") or []:
            lines.append(
                f"  - {bal.get('owner_name')}：未开票 {bal.get('unbilled_amount')} 元，"
                f"未回款 {bal.get('outstanding_amount')} 元，逾期 {bal.get('overdue_amount')} 元"
            )
    if not (metric_json.get("balances_by_owner") or []):
        lines.append("  - 未提交 / 无数据")
    lines.append("")

    lines.append("## 跨团队支持需求" if scope_type == REPORT_SCOPE_CXO else "## 支持需求")
    support_by_type = metric_json.get("support_by_type") or {}
    if support_by_type:
        lines.append("- 类型分布：" + "，".join(f"{k}: {v}" for k, v in support_by_type.items()))
    for req in metric_json.get("support_requests") or []:
        if not req.get("needs_support") or req.get("status") == SUPPORT_STATUS_NOT_REQUIRED:
            continue
        lines.append(
            f"  - {req.get('owner_name')}：{(req.get('difficulty_text') or '')[:80]}"
            f"（类型 {', '.join(req.get('support_types') or []) or '-'}）"
        )
    if metric_json.get("missing_owner_rows") and not (metric_json.get("support_requests") or []):
        lines.append("- 未提交 / 无数据")
    lines.append("")

    if scope_type == REPORT_SCOPE_LEADER:
        lines.append("## 团队成员计划")
        summary_by_owner = {str(s.get("owner_id")): s for s in member_ai_summaries}
        for member in metric_json.get("members") or []:
            lines.append(f"### {member.get('owner_name')}")
            lines.append(
                f"- 回款：已回款 {member.get('received_amount')} 元，未开票 {member.get('unbilled_amount')} 元，"
                f"未回款 {member.get('outstanding_amount')} 元，逾期 {member.get('overdue_amount')} 元（销售填报，版本 v{member.get('version')}，提交 {member.get('submit_at')}）"
            )
            if member.get("plan_status") == PLAN_STATUS_NO_COMMITMENT:
                lines.append(f"- 本周暂无可承诺计划（原因：{member.get('plan_status_reason')}）")
            for p in member.get("plan_items") or []:
                lines.append(
                    f"- 计划：{p.get('entity_name') or '-'}｜{p.get('action') or '-'}｜优先级 {p.get('priority') or '-'}"
                )
            if member.get("no_support_needed"):
                lines.append("- 本周暂无困难或支持需求")
            for r in member.get("support_requests") or []:
                lines.append(f"- 支持需求：{r.get('difficulty_text') or ''}")
            summary_entry = summary_by_owner.get(str(member.get("owner_id")))
            if summary_entry and summary_entry.get("summary"):
                lines.append(f"- 计划摘要（{AI_NOTICE}）：{summary_entry.get('summary')}")
        lines.append("")

    if scope_type == REPORT_SCOPE_CXO:
        lines.append("## 各团队对比")
        for dept in metric_json.get("balances_by_team") or []:
            lines.append(
                f"- {dept.get('dept_name') or dept.get('dept_id')}：提交 {dept.get('submitted')}/{dept.get('expected')}，"
                f"已回款合计 {dept.get('received_sum')} 元"
            )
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
    base = _report_to_dict(row)
    base.pop("member_ai_json", None)
    base.pop("team_ai_json", None)
    base["data_cutoff_at"] = iso(row.data_cutoff_at) or iso(period.data_cutoff_at)
    base.update(period_range_fields(period))
    base.update({
        "is_preview": report_type == REPORT_TYPE_PREVIEW,
        "preview_generated_at": iso(row.generated_at) if report_type == REPORT_TYPE_PREVIEW else None,
        "support_requests": (row.metric_json or {}).get("support_requests") or [],
        "team_ai_analysis": row.team_ai_json,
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
