"""销售周计划表单服务：周期上下文、详情、列表、实体选择器与运营只读查询。"""

from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Any, Optional
from uuid import UUID

from sqlmodel import Session, select

from app.models.crm_accounts import CRMAccount
from app.models.crm_opportunities import CRMOpportunity
from app.models.crm_weekly_plan import (
    OWNER_STATE_DRAFT,
    OWNER_STATE_MISSING,
    OWNER_STATE_PENDING,
    OWNER_STATE_SUBMITTED,
    PERIOD_STATUS_LOCKED,
    PERIOD_STATUS_OPEN,
    PERIOD_STATUS_SCHEDULED,
    SUBMISSION_STATUS_SUBMITTED,
    CRMWeeklyPlanAIAnalysis,
    CRMWeeklyPlanItem,
    CRMWeeklyPlanOwner,
    CRMWeeklyPlanPeriod,
    CRMWeeklyPlanSubmission,
    CRMWeeklySupportRequest,
)
from app.services.crm_weekly_plan_service import (
    ERR_FORBIDDEN,
    ERR_NOT_FOUND,
    UNASSIGNED_DEPT_NAME,
    Viewer,
    WeeklyPlanError,
    as_utc,
    can_view_full_ai,
    can_view_owner,
    counts_as_expected,
    weekly_plan_ai_enabled,
    ensure_owners,
    ensure_periods,
    find_owner,
    fmt_money,
    get_current_period,
    get_period,
    is_period_writable,
    iso,
    period_range_fields,
    resolve_or_join_owner,
    resolve_state,
    template_for_version,
    utcnow,
)

logger = logging.getLogger(__name__)

# 同一进程内对同一周期做短间隔节流，避免每次详情/列表请求都全量扫描组织架构并写名单
_OWNER_SYNC_TTL_SECONDS = 15.0
_owner_sync_marks: dict[str, float] = {}

_PLAN_LABELS = {"high": "高", "medium": "中", "low": "低"}


def period_context(
    session: Session,
    period: CRMWeeklyPlanPeriod,
    viewer: Viewer,
    *,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    now = as_utc(now) or utcnow()
    state = resolve_state(period, now)
    ranges = period_range_fields(period)
    expected = period.expected_count
    if state != PERIOD_STATUS_LOCKED:
        owners = session.exec(
            select(CRMWeeklyPlanOwner).where(CRMWeeklyPlanOwner.period_id == period.id)
        ).all()
        expected = sum(1 for o in owners if counts_as_expected(o)) if owners else 0
    return {
        "period_key": period.period_key,
        **ranges,
        "report_date": period.report_date.isoformat() if period.report_date else ranges["week_end"],
        "state": state,
        "period_state": state,
        "status": state,
        "template_version": period.template_version,
        "expected_count": expected,
        "open_at": iso(period.open_at),
        "remind_at": iso(period.remind_at),
        "preview_report_at": iso(period.preview_report_at),
        "preview_push_at": iso(period.preview_push_at),
        "lock_at": iso(period.lock_at),
        "data_cutoff_at": iso(period.data_cutoff_at),
        "report_at": iso(period.report_at),
        "report_push_at": iso(period.report_push_at),
        "lock_policy": period.lock_policy,
    }


def _ensure_ready(
    session: Session,
    period: CRMWeeklyPlanPeriod,
    now: datetime,
) -> list[CRMWeeklyPlanOwner]:
    owners = list(
        session.exec(
            select(CRMWeeklyPlanOwner).where(CRMWeeklyPlanOwner.period_id == period.id)
        ).all()
    )
    state = resolve_state(period, now)
    if state == PERIOD_STATUS_LOCKED:
        if owners or period.status == PERIOD_STATUS_LOCKED:
            return owners
        # 仅对“已过 lock_at 但尚未正式落库锁定”的空名单周期补建；已落库冻结的历史周期只读不动
        return ensure_owners(session, period, now=now)
    if not is_period_writable(session, period, now):
        return owners
    # 未锁定且可写周期持续同步名单（补入新增成员、换绑新账号）；名单非空时做同进程短间隔节流
    key = str(period.id)
    now_ts = time.monotonic()
    if owners and _owner_sync_marks.get(key, 0.0) + _OWNER_SYNC_TTL_SECONDS > now_ts:
        return owners
    owners = ensure_owners(session, period, now=now)
    if owners:
        if len(_owner_sync_marks) > 128:
            cutoff = now_ts - _OWNER_SYNC_TTL_SECONDS
            for k in [k for k, v in _owner_sync_marks.items() if v < cutoff]:
                _owner_sync_marks.pop(k, None)
        _owner_sync_marks[key] = now_ts
    return owners


def current_period_context(
    session: Session, viewer: Viewer, *, now: Optional[datetime] = None
) -> dict[str, Any]:
    now = as_utc(now) or utcnow()
    period = get_current_period(session, now)
    _ensure_ready(session, period, now)
    writable = is_period_writable(session, period, now)
    owner = find_owner(session, period.period_key, viewer.user_id)
    if owner is None and writable:
        owner = resolve_or_join_owner(session, period, viewer, create=False, now=now)
    data = period_context(session, period, viewer, now=now)
    data["editable"] = writable
    data["is_leader"] = viewer.is_leader
    data["is_cxo"] = viewer.is_cxo
    data["is_admin"] = viewer.is_admin
    data["in_roster"] = bool(owner is not None and counts_as_expected(owner))
    return data


def _is_late(submission: CRMWeeklyPlanSubmission, period: CRMWeeklyPlanPeriod) -> bool:
    if submission.first_submit_at is None:
        return False
    first = as_utc(submission.first_submit_at)
    cutoff = as_utc(period.data_cutoff_at)
    lock = as_utc(period.lock_at)
    if cutoff is None:
        return False
    return bool(cutoff < first <= (lock or first))


def submission_to_dict(
    submission: CRMWeeklyPlanSubmission,
    period: CRMWeeklyPlanPeriod,
    *,
    include_fields: bool = True,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": str(submission.id),
        "period_key": submission.period_key,
        "owner_id": submission.owner_id,
        "owner_name": submission.owner_name,
        "dept_id": submission.dept_id,
        "status": submission.status,
        "version": submission.version,
        "template_version": submission.template_version,
        "is_late": _is_late(submission, period),
        "first_submit_at": iso(submission.first_submit_at),
        "submit_at": iso(submission.submit_at),
        "locked_at": iso(submission.locked_at),
        "updated_at": iso(submission.updated_at) or iso(submission.created_at),
        "data_origin": submission.data_origin,
        "plan_status": submission.plan_status,
        "plan_status_reason": submission.plan_status_reason,
        "no_support_needed": submission.no_support_needed,
    }
    if include_fields:
        data.update({
            "unbilled_amount": fmt_money(submission.unbilled_amount),
            "overdue_amount": fmt_money(submission.overdue_amount),
            "outstanding_amount": fmt_money(submission.outstanding_amount),
            "received_amount": fmt_money(submission.received_amount),
            "values_ext": submission.values_ext_json or {},
        })
    return data


def _item_dict(item: CRMWeeklyPlanItem) -> dict[str, Any]:
    return {
        "id": str(item.id),
        "seq": item.seq,
        "entity_type": item.entity_type,
        "entity_id": item.entity_id,
        "entity_name": item.entity_name,
        "account_id": item.account_id,
        "account_name": item.account_name,
        "opportunity_id": item.opportunity_id,
        "opportunity_name": item.opportunity_name,
        "action": item.action,
        "priority": item.priority,
        "milestone_date": item.milestone_date.isoformat() if item.milestone_date else None,
        "milestone_text": item.milestone_text,
        "values_ext": item.values_ext_json or {},
    }


def _support_dict(session: Session, req: CRMWeeklySupportRequest) -> dict[str, Any]:
    return {
        "id": str(req.id),
        "seq": req.seq,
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
        "extra_note": req.extra_note,
        "values_ext": req.values_ext_json or {},
        "status": req.status,
    }


def _ai_dict(session: Session, submission: Optional[CRMWeeklyPlanSubmission]) -> Optional[dict[str, Any]]:
    if submission is None:
        return None
    row = session.exec(
        select(CRMWeeklyPlanAIAnalysis)
        .where(
            CRMWeeklyPlanAIAnalysis.submission_id == submission.id,
            CRMWeeklyPlanAIAnalysis.submission_version == submission.version,
        )
        .order_by(CRMWeeklyPlanAIAnalysis.created_at.desc())
    ).first()
    if row is None:
        return None
    return {
        "status": row.status,
        "submission_version": row.submission_version,
        "result": row.result_json,
        "sections": (row.result_json or {}).get("sections") if row.result_json else None,
        "plan_quality": (row.result_json or {}).get("plan_quality") if row.result_json else None,
        "summary": (row.result_json or {}).get("summary") if row.result_json else None,
        "error_message": row.error_message,
        "created_at": iso(row.created_at),
        "finished_at": iso(row.finished_at),
    }


def submission_detail(
    session: Session,
    viewer: Viewer,
    *,
    period_key: Optional[str] = None,
    owner_id: Optional[str] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    now = as_utc(now) or utcnow()
    if period_key:
        period = get_period(session, period_key)
    else:
        period = get_current_period(session, now)
    fillable = is_period_writable(session, period, now)
    _ensure_ready(session, period, now)
    target_owner_id = str(owner_id or viewer.user_id)
    owner = find_owner(session, period.period_key, target_owner_id)
    is_self = target_owner_id == str(viewer.user_id)
    if owner is None and is_self and fillable:
        owner = resolve_or_join_owner(session, period, viewer, create=False, now=now)

    if owner is None:
        if is_self:
            # 当前周期未锁定即可填写；非当前 scheduled 周期只读
            state_now = resolve_state(period, now)
            if state_now != PERIOD_STATUS_SCHEDULED or fillable:
                schema = template_for_version(session, period.template_version)
                editable = bool(fillable and state_now != PERIOD_STATUS_LOCKED)
                ctx = {**period_context(session, period, viewer, now=now), "editable": editable}
                dept_id = str(viewer.primary_dept_id or "")
                return {
                    **ctx,
                    "state": state_now,
                    "period_key": period.period_key,
                    "template_version": period.template_version,
                    "period": ctx,
                    "owner": {
                        "owner_id": str(viewer.user_id),
                        "owner_name": viewer.name,
                        "dept_id": dept_id,
                        "dept_name": (viewer.primary_dept_name or dept_id) if dept_id else UNASSIGNED_DEPT_NAME,
                        "is_leader": viewer.is_leader,
                        "state": OWNER_STATE_PENDING if editable else OWNER_STATE_MISSING,
                        "excluded": False,
                        "has_account": True,
                        "in_roster": False,
                    },
                    "submission": None,
                    "plan_items": [],
                    "support_requests": [],
                    "ai_analysis": None,
                    "schema": schema.template_schema if schema else None,
                    "is_self": True,
                    "editable": editable,
                }
            if resolve_state(period, now) == PERIOD_STATUS_SCHEDULED:
                schema = template_for_version(session, period.template_version)
                ctx = {**period_context(session, period, viewer, now=now), "editable": False}
                return {
                    **ctx,
                    "state": ctx.get("state") or ctx.get("status"),
                    "period_key": period.period_key,
                    "period": ctx,
                    "owner": None,
                    "submission": None,
                    "plan_items": [],
                    "support_requests": [],
                    "ai_analysis": None,
                    "schema": schema.template_schema if schema else None,
                    "is_self": True,
                    "editable": False,
                }
            raise WeeklyPlanError(404, ERR_NOT_FOUND, "当前用户不在本周期应填名单中")
        raise WeeklyPlanError(404, ERR_NOT_FOUND, "成员不存在")

    if not can_view_owner(viewer, owner):
        raise WeeklyPlanError(403, ERR_FORBIDDEN, "无权查看该成员计划")

    submission = session.exec(
        select(CRMWeeklyPlanSubmission).where(
            CRMWeeklyPlanSubmission.period_id == period.id,
            CRMWeeklyPlanSubmission.owner_id == owner.owner_id,
        )
    ).first()
    items: list[CRMWeeklyPlanItem] = []
    supports: list[CRMWeeklySupportRequest] = []
    if submission is not None:
        items = list(
            session.exec(
                select(CRMWeeklyPlanItem)
                .where(CRMWeeklyPlanItem.submission_id == submission.id)
                .order_by(CRMWeeklyPlanItem.seq)
            ).all()
        )
        supports = list(
            session.exec(
                select(CRMWeeklySupportRequest)
                .where(CRMWeeklySupportRequest.submission_id == submission.id)
                .order_by(CRMWeeklySupportRequest.seq)
            ).all()
        )
    schema = template_for_version(session, submission.template_version if submission else period.template_version)
    state = resolve_state(period, now)
    editable = bool(is_self and fillable and state != PERIOD_STATUS_LOCKED)
    ai = (
        _ai_dict(session, submission)
        if weekly_plan_ai_enabled() and can_view_full_ai(viewer, owner)
        else None
    )
    owner_state = owner.state
    if submission is None and state == PERIOD_STATUS_LOCKED:
        owner_state = OWNER_STATE_MISSING

    ctx = {**period_context(session, period, viewer, now=now), "editable": editable}
    return {
        **ctx,
        "state": state,
        "period_key": period.period_key,
        "template_version": submission.template_version if submission else period.template_version,
        "period": ctx,
        "owner": {
            "owner_id": owner.owner_id,
            "owner_name": owner.owner_name,
            "dept_id": owner.dept_id,
            "dept_name": owner.dept_name,
            "is_leader": owner.is_leader,
            "state": owner_state,
            "excluded": owner.excluded,
            "has_account": owner.has_account,
            "in_roster": owner.in_roster,
        },
        "submission": submission_to_dict(submission, period) if submission else None,
        "plan_items": [_item_dict(i) for i in items],
        "support_requests": [_support_dict(session, s) for s in supports],
        "ai_analysis": ai,
        "schema": schema.template_schema if schema else None,
        "is_self": is_self,
        "editable": editable,
    }


def my_submissions(
    session: Session,
    viewer: Viewer,
    *,
    page: int = 1,
    page_size: int = 20,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    now = as_utc(now) or utcnow()
    ensure_periods(session, now)
    page = max(1, int(page or 1))
    page_size = max(1, min(100, int(page_size or 20)))
    current_period_key = get_current_period(session, now).period_key
    periods = list(
        session.exec(
            select(CRMWeeklyPlanPeriod).order_by(CRMWeeklyPlanPeriod.period_key.desc())
        ).all()
    )
    items: list[dict[str, Any]] = []
    for period in periods:
        state = resolve_state(period, now)
        is_current = period.period_key == current_period_key
        if state == PERIOD_STATUS_SCHEDULED and not is_current:
            continue
        if state != PERIOD_STATUS_LOCKED:
            _ensure_ready(session, period, now)
        owner = find_owner(session, period.period_key, viewer.user_id)
        if owner is None and is_period_writable(session, period, now):
            owner = resolve_or_join_owner(session, period, viewer, create=False, now=now)
        # 名单外用户在开放周期也能看到本周条目；当前 scheduled 周期提供提前填写预告行
        if owner is None and not (state == PERIOD_STATUS_OPEN or (state == PERIOD_STATUS_SCHEDULED and is_current)):
            continue
        submission = session.exec(
            select(CRMWeeklyPlanSubmission).where(
                CRMWeeklyPlanSubmission.period_id == period.id,
                CRMWeeklyPlanSubmission.owner_id == viewer.user_id,
            )
        ).first()
        owner_state = owner.state if owner is not None else OWNER_STATE_PENDING
        if submission is None:
            owner_state = OWNER_STATE_MISSING if state == PERIOD_STATUS_LOCKED else OWNER_STATE_PENDING
        elif submission.status == SUBMISSION_STATUS_SUBMITTED:
            owner_state = OWNER_STATE_SUBMITTED
        else:
            owner_state = OWNER_STATE_MISSING if state == PERIOD_STATUS_LOCKED else OWNER_STATE_DRAFT
        item_count = 0
        support_count = 0
        if submission is not None:
            item_count = len(
                session.exec(
                    select(CRMWeeklyPlanItem.id).where(CRMWeeklyPlanItem.submission_id == submission.id)
                ).all()
            )
            support_count = len(
                session.exec(
                    select(CRMWeeklySupportRequest.id).where(
                        CRMWeeklySupportRequest.submission_id == submission.id
                    )
                ).all()
            )
        ranges = period_range_fields(period)
        items.append({
            "period_key": period.period_key,
            **ranges,
            "report_date": period.report_date.isoformat() if period.report_date else ranges["week_end"],
            "state": owner_state,
            "period_state": state,
            "open_at": iso(period.open_at),
            "data_cutoff_at": iso(period.data_cutoff_at),
            "lock_at": iso(period.lock_at),
            "is_late": bool(submission and _is_late(submission, period)),
            "editable": bool(state == PERIOD_STATUS_OPEN or (state == PERIOD_STATUS_SCHEDULED and is_current)),
            "received_amount": fmt_money(submission.received_amount) if submission else None,
            "plan_item_count": item_count,
            "plan_status": submission.plan_status if submission else None,
            "plan_status_reason": submission.plan_status_reason if submission else None,
            "support_request_count": support_count,
            "submit_at": iso(submission.submit_at) if submission else None,
            "updated_at": (iso(submission.updated_at) or iso(submission.created_at)) if submission else None,
            "submission_id": str(submission.id) if submission else None,
            "submission_status": submission.status if submission else None,
        })
    total = len(items)
    start = (page - 1) * page_size
    return {"items": items[start:start + page_size], "total": total, "page": page, "page_size": page_size}


def _count_by_submission(session: Session, submission_ids: list[UUID]) -> tuple[dict[str, int], dict[str, int]]:
    if not submission_ids:
        return {}, {}
    items = session.exec(
        select(CRMWeeklyPlanItem.submission_id).where(CRMWeeklyPlanItem.submission_id.in_(submission_ids))
    ).all()
    supports = session.exec(
        select(CRMWeeklySupportRequest.submission_id).where(
            CRMWeeklySupportRequest.submission_id.in_(submission_ids)
        )
    ).all()
    ic: dict[str, int] = {}
    sc: dict[str, int] = {}
    for sid in items:
        ic[str(sid)] = ic.get(str(sid), 0) + 1
    for sid in supports:
        sc[str(sid)] = sc.get(str(sid), 0) + 1
    return ic, sc


def list_submissions(
    session: Session,
    viewer: Viewer,
    *,
    period_key: Optional[str] = None,
    dept_id: Optional[str] = None,
    state: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """提交列表：负责人本子树、CXO 全公司、运营/管理员全员只读；销售不可用。"""
    now = as_utc(now) or utcnow()
    allowed_all = viewer.is_admin or viewer.is_company_wide
    if not allowed_all and not viewer.is_leader:
        raise WeeklyPlanError(403, ERR_FORBIDDEN, "销售不可查看提交列表")
    page = max(1, int(page or 1))
    page_size = max(1, min(100, int(page_size or 20)))
    if period_key:
        periods = [get_period(session, period_key)]
    else:
        period = get_current_period(session, now)
        periods = [period]
    period = periods[0]
    _ensure_ready(session, period, now)
    stmt = select(CRMWeeklyPlanOwner).where(CRMWeeklyPlanOwner.period_id == period.id)
    if dept_id:
        stmt = stmt.where(CRMWeeklyPlanOwner.dept_id == dept_id)
    owners = list(session.exec(stmt.order_by(CRMWeeklyPlanOwner.dept_id, CRMWeeklyPlanOwner.owner_name)).all())
    if not allowed_all:
        owners = [o for o in owners if str(o.dept_id) in viewer.leader_scope_dept_ids]
    submissions = list(
        session.exec(
            select(CRMWeeklyPlanSubmission).where(CRMWeeklyPlanSubmission.period_id == period.id)
        ).all()
    )
    sub_by_owner = {str(s.owner_id): s for s in submissions}
    sub_ids = [s.id for s in submissions]
    ic, sc = _count_by_submission(session, sub_ids)
    period_state = resolve_state(period, now)
    rows: list[dict[str, Any]] = []
    for owner in owners:
        sub = sub_by_owner.get(str(owner.owner_id))
        owner_state = owner.state
        if sub is None:
            owner_state = OWNER_STATE_MISSING if period_state == PERIOD_STATUS_LOCKED else OWNER_STATE_PENDING
        elif sub.status == SUBMISSION_STATUS_SUBMITTED:
            owner_state = OWNER_STATE_SUBMITTED
        else:
            owner_state = OWNER_STATE_MISSING if period_state == PERIOD_STATUS_LOCKED else OWNER_STATE_DRAFT
        if state and owner_state != state:
            continue
        sid = str(sub.id) if sub else ""
        rows.append({
            "period_key": period.period_key,
            "owner_id": owner.owner_id,
            "owner_name": owner.owner_name,
            "dept_id": owner.dept_id,
            "dept_name": owner.dept_name,
            "state": owner_state,
            "excluded": owner.excluded,
            "has_account": owner.has_account,
            "in_roster": owner.in_roster,
            "submission_id": sid or None,
            "submission_status": sub.status if sub else None,
            "version": sub.version if sub else None,
            "is_late": bool(sub and _is_late(sub, period)),
            "received_amount": fmt_money(sub.received_amount) if sub else None,
            "unbilled_amount": fmt_money(sub.unbilled_amount) if sub else None,
            "outstanding_amount": fmt_money(sub.outstanding_amount) if sub else None,
            "overdue_amount": fmt_money(sub.overdue_amount) if sub else None,
            "plan_item_count": ic.get(sid, 0),
            "plan_status": sub.plan_status if sub else None,
            "plan_status_reason": sub.plan_status_reason if sub else None,
            "support_request_count": sc.get(sid, 0),
            "first_submit_at": iso(sub.first_submit_at) if sub else None,
            "submit_at": iso(sub.submit_at) if sub else None,
        })
    total = len(rows)
    start = (page - 1) * page_size
    return {"items": rows[start:start + page_size], "total": total, "page": page, "page_size": page_size}


def missing_owners(
    session: Session,
    viewer: Viewer,
    period_key: str,
    *,
    dept_id: Optional[str] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    now = as_utc(now) or utcnow()
    period = get_period(session, period_key)
    _ensure_ready(session, period, now)
    allowed_all = viewer.is_admin or viewer.is_company_wide
    if not allowed_all and not viewer.is_leader:
        raise WeeklyPlanError(403, ERR_FORBIDDEN, "无权查看未填名单")
    stmt = select(CRMWeeklyPlanOwner).where(
        CRMWeeklyPlanOwner.period_id == period.id,
        CRMWeeklyPlanOwner.excluded == False,  # noqa: E712
        CRMWeeklyPlanOwner.in_roster == True,  # noqa: E712
    )
    if dept_id:
        stmt = stmt.where(CRMWeeklyPlanOwner.dept_id == dept_id)
    owners = list(session.exec(stmt.order_by(CRMWeeklyPlanOwner.dept_id, CRMWeeklyPlanOwner.owner_name)).all())
    if not allowed_all:
        owners = [o for o in owners if str(o.dept_id) in viewer.leader_scope_dept_ids]
    submissions = list(
        session.exec(
            select(CRMWeeklyPlanSubmission).where(CRMWeeklyPlanSubmission.period_id == period.id)
        ).all()
    )
    sub_by_owner = {str(s.owner_id): s for s in submissions}
    state = resolve_state(period, now)
    items = []
    for owner in owners:
        sub = sub_by_owner.get(str(owner.owner_id))
        if sub and sub.status == SUBMISSION_STATUS_SUBMITTED:
            continue
        owner_state = OWNER_STATE_MISSING if state == PERIOD_STATUS_LOCKED else (
            OWNER_STATE_DRAFT if sub else OWNER_STATE_PENDING
        )
        items.append({
            "owner_id": owner.owner_id,
            "owner_name": owner.owner_name,
            "dept_id": owner.dept_id,
            "dept_name": owner.dept_name,
            "state": owner_state,
            "has_account": owner.has_account,
        })
    return {
        "period_key": period.period_key,
        "items": items,
        "total": len(items),
        "without_account_count": sum(1 for i in items if not i["has_account"]),
    }


def _entity_search_allowed_crm_ids(session: Session, viewer: Viewer) -> Optional[set[str]]:
    """返回 null 表示不限范围；空集合表示无权查看任何实体。"""
    if viewer.is_admin or viewer.is_cxo:
        return None
    if viewer.is_leader:
        from app.models.user_department_relation import UserDepartmentRelation

        dept_ids = set(viewer.leader_scope_dept_ids or set()) or set(viewer.leader_dept_ids or [])
        if not dept_ids:
            dept_ids = set(viewer.leader_dept_ids or [])
        crm_ids: set[str] = set()
        if viewer.crm_user_id:
            crm_ids.add(viewer.crm_user_id)
        if dept_ids:
            rows = session.exec(
                select(UserDepartmentRelation.crm_user_id).where(
                    UserDepartmentRelation.department_id.in_(list(dept_ids)),
                    UserDepartmentRelation.is_active == True,  # noqa: E712
                )
            ).all()
            for item in rows:
                val = str(item or "").strip()
                if val:
                    crm_ids.add(val)
        return crm_ids
    return {viewer.crm_user_id} if viewer.crm_user_id else set()


def entity_search(
    session: Session,
    viewer: Viewer,
    *,
    keyword: str = "",
    entity_type: str = "account",
    limit: int = 20,
    account_id: Optional[str] = None,
) -> dict[str, Any]:
    kw = str(keyword or "").strip()
    limit = max(1, min(50, int(limit or 20)))
    allowed_crm_ids = _entity_search_allowed_crm_ids(session, viewer)
    if allowed_crm_ids is not None and not allowed_crm_ids:
        return {"items": [], "total": 0}
    results: list[dict[str, Any]] = []
    if entity_type in ("account", "all"):
        stmt = select(CRMAccount).where(CRMAccount.is_deleted == 0)
        if kw:
            stmt = stmt.where(CRMAccount.customer_name.ilike(f"%{kw}%"))
        if allowed_crm_ids is not None:
            stmt = stmt.where(CRMAccount.owner_id.in_(list(allowed_crm_ids)))
        rows = session.exec(stmt.limit(limit)).all()
        for row in rows:
            results.append({
                "entity_id": row.unique_id,
                "entity_name": row.customer_name or row.customer_abbreviation,
                "entity_type": "account",
                "amount": None,
                "expected_close_date": None,
                "stage": None,
            })
    if entity_type in ("opportunity", "all") and len(results) < limit:
        stmt = select(CRMOpportunity)
        if kw:
            stmt = stmt.where(CRMOpportunity.opportunity_name.ilike(f"%{kw}%"))
        if allowed_crm_ids is not None:
            stmt = stmt.where(CRMOpportunity.owner_id.in_(list(allowed_crm_ids)))
        account_filter = str(account_id or "").strip()
        if account_filter:
            stmt = stmt.where(CRMOpportunity.account_id == account_filter)
        rows = session.exec(stmt.limit(limit - len(results))).all()
        for row in rows:
            results.append({
                "entity_id": row.unique_id,
                "entity_name": row.opportunity_name,
                "entity_type": "opportunity",
                "account_id": row.account_id,
                "account_name": row.account_name,
                "amount": fmt_money(row.estimated_tcv_amount) if row.estimated_tcv_amount is not None else None,
                "expected_close_date": row.expected_close_date.isoformat() if row.expected_close_date else None,
                "stage": row.opportunity_stage,
            })
    return {"items": results, "total": len(results)}


def support_requests_query(
    session: Session,
    viewer: Viewer,
    *,
    period_key: Optional[str] = None,
    dept_id: Optional[str] = None,
    page: int = 1,
    page_size: int = 50,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """支持需求明细：只含已提交且未被排除成员的需求，按当前用户可见范围过滤。"""
    now = as_utc(now) or utcnow()
    page = max(1, int(page or 1))
    page_size = max(1, min(200, int(page_size or 50)))
    period = get_period(session, period_key) if period_key else get_current_period(session, now)
    _ensure_ready(session, period, now)
    stmt = (
        select(CRMWeeklySupportRequest)
        .join(CRMWeeklyPlanSubmission, CRMWeeklyPlanSubmission.id == CRMWeeklySupportRequest.submission_id)
        .where(
            CRMWeeklySupportRequest.period_key == period.period_key,
            CRMWeeklyPlanSubmission.status == SUBMISSION_STATUS_SUBMITTED,
        )
    )
    rows = list(session.exec(stmt.order_by(CRMWeeklySupportRequest.created_at)).all())
    owners = {
        o.owner_id: o
        for o in session.exec(select(CRMWeeklyPlanOwner).where(CRMWeeklyPlanOwner.period_id == period.id)).all()
    }
    allowed_all = viewer.is_admin or viewer.is_company_wide
    out = []
    for req in rows:
        owner = owners.get(str(req.owner_id))
        if owner is not None and owner.excluded:
            continue
        if dept_id and (not owner or owner.dept_id != dept_id):
            continue
        is_self = str(req.owner_id) == str(viewer.user_id)
        in_leader_scope = bool(
            viewer.is_leader and owner and str(owner.dept_id) in viewer.leader_scope_dept_ids
        )
        if not allowed_all and not (is_self or in_leader_scope):
            continue
        # CXO 身份只看跨团队需求；兼任负责人时本部门与本人需求按负责人身份全量可见
        if viewer.is_cxo and not viewer.is_admin and not req.needs_cross_team and not (is_self or in_leader_scope):
            continue
        data = _support_dict(session, req)
        data["owner_name"] = owner.owner_name if owner else ""
        data["dept_id"] = owner.dept_id if owner else ""
        data["dept_name"] = owner.dept_name if owner else ""
        out.append(data)
    total = len(out)
    start = (page - 1) * page_size
    return {"items": out[start:start + page_size], "total": total, "page": page, "page_size": page_size}
