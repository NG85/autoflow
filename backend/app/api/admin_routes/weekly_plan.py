"""销售周计划管理操作接口（/api/v1/admin/weekly-plan/*），仅超级管理员可调用。"""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional

from zoneinfo import ZoneInfo

from fastapi import APIRouter, Body, HTTPException, Query
from pydantic import BaseModel
from sqlmodel import select

from app.api.deps import CurrentSuperuserDep, SessionDep
from app.core.config import settings
from app.models.crm_weekly_plan import (
    PERIOD_STATUS_LOCKED,
    PERIOD_STATUS_SCHEDULED,
    REPORT_STATUS_PUBLISHED,
    REPORT_TYPE_PREVIEW,
    CRMWeeklyPlanConfig,
    CRMWeeklyPlanOwner,
    CRMWeeklyPlanReport,
)
from app.schemas.crm_weekly_plan import AdminEnsureIn, AdminLinkIssueIn, AdminReportBuildIn
from app.services import crm_weekly_plan_service as core
from app.services.crm_weekly_plan_ai_service import generate_personal_ai
from app.services.crm_weekly_plan_card_service import build_weekly_plan_card_block
from app.services.crm_weekly_plan_report_service import build_and_store_report
from app.services.crm_weekly_plan_service import (
    WeeklyPlanError,
    ensure_owners,
    ensure_periods,
    get_period,
    iso,
    resolve_state,
    utcnow,
)
from app.utils.push_page_urls import build_sales_weekly_plan_url

logger = logging.getLogger(__name__)

router = APIRouter(tags=["admin/weekly-plan"])


class AdminAIIn(BaseModel):
    submission_version: Optional[int] = None


def _require_superuser(user) -> None:
    if not getattr(user, "is_superuser", False):
        raise _http_error(WeeklyPlanError(403, core.ERR_FORBIDDEN, "仅超级管理员可访问该接口"))


def _require_enabled() -> None:
    if not getattr(settings, "SALES_WEEKLY_PLAN_ENABLED", False):
        raise HTTPException(
            status_code=404,
            detail={"code": core.ERR_FEATURE_DISABLED, "message": "销售周计划功能未开启", "fields": {}},
        )


def _readonly_tz(db_session) -> ZoneInfo:
    cfg = db_session.exec(select(CRMWeeklyPlanConfig)).first()
    if cfg is not None:
        return core.tzinfo_for(cfg)
    return ZoneInfo("Asia/Shanghai")


def _ok(data) -> dict:
    return {"code": 0, "message": "ok", "data": data}


def _http_error(exc: WeeklyPlanError):
    return HTTPException(status_code=exc.status_code, detail=exc.detail())


def _find_report(
    db_session, period_key: str, scope_type: str, scope_id: str, report_type: str
) -> Optional[CRMWeeklyPlanReport]:
    return db_session.exec(
        select(CRMWeeklyPlanReport).where(
            CRMWeeklyPlanReport.period_key == period_key,
            CRMWeeklyPlanReport.scope_type == scope_type,
            CRMWeeklyPlanReport.scope_id == scope_id,
            CRMWeeklyPlanReport.report_type == report_type,
        )
    ).first()


@router.post("/admin/weekly-plan/periods/ensure")
def admin_ensure_periods(
    db_session: SessionDep,
    user: CurrentSuperuserDep,
    payload: AdminEnsureIn = Body(default_factory=AdminEnsureIn),
):
    _require_superuser(user)
    _require_enabled()
    now = core.as_utc(payload.now) or utcnow()
    created = ensure_periods(db_session, now)
    cfg = core.get_or_create_config(db_session)
    tz = core.tzinfo_for(cfg)
    local_today = now.astimezone(tz).date()
    current_monday = core.monday_of(local_today)
    keys = [
        core.week_key_for(current_monday),
        core.week_key_for(current_monday + timedelta(days=7)),
    ]
    periods_out = []
    for key in keys:
        period = core.get_period_by_key(db_session, key)
        if period is None:
            continue
        period_state = resolve_state(period, now)
        owners = list(
            db_session.exec(
                select(CRMWeeklyPlanOwner).where(CRMWeeklyPlanOwner.period_id == period.id)
            ).all()
        )
        # 当前可写周期（含提前提交期）持续同步名单；已过锁定时点但尚未落库锁定的空周期补建；已落库冻结周期与未来周期不动
        if core.is_period_writable(db_session, period, now) or (
            period_state != PERIOD_STATUS_SCHEDULED
            and period.status != PERIOD_STATUS_LOCKED
            and not owners
        ):
            owners = ensure_owners(db_session, period, now=now)
        periods_out.append({
            "period_key": period.period_key,
            "plan_week_key": period.plan_week_key,
            "report_date": period.report_date.isoformat() if period.report_date else None,
            "template_version": period.template_version,
            "status": period_state,
            "expected_count": period.expected_count,
            "owner_count": len(owners),
            "open_at": iso(period.open_at),
            "lock_at": iso(period.lock_at),
            "remind_at": iso(period.remind_at),
            "preview_report_at": iso(period.preview_report_at),
            "preview_push_at": iso(period.preview_push_at),
            "report_at": iso(period.report_at),
            "report_push_at": iso(period.report_push_at),
        })
    return _ok({"created": [p.period_key for p in created], "periods": periods_out})


@router.post("/admin/weekly-plan/links/issue")
def admin_issue_link(
    payload: AdminLinkIssueIn,
    db_session: SessionDep,
    user: CurrentSuperuserDep,
):
    _require_superuser(user)
    _require_enabled()
    try:
        period = get_period(db_session, payload.period_key)
        owner = core.find_owner(db_session, payload.period_key, payload.owner_id)
        if owner is None or not core.counts_as_expected(owner):
            raise WeeklyPlanError(404, core.ERR_NOT_FOUND, "该成员不在本周期应填名单中")
        return _ok({
            "period_key": period.period_key,
            "owner_id": payload.owner_id,
            "url": build_sales_weekly_plan_url(period.period_key),
        })
    except WeeklyPlanError as exc:
        raise _http_error(exc)


@router.post("/admin/weekly-plan/ai/{submission_id}")
def admin_generate_ai(
    submission_id: str,
    db_session: SessionDep,
    user: CurrentSuperuserDep,
    payload: AdminAIIn = Body(default_factory=AdminAIIn),
):
    _require_superuser(user)
    _require_enabled()
    if not core.weekly_plan_ai_enabled():
        return _ok({"status": "skipped", "reason": "SALES_WEEKLY_PLAN_AI_ENABLED is false"})
    try:
        result = generate_personal_ai(db_session, submission_id, payload.submission_version)
        return _ok(result)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail={"code": "NOT_FOUND", "message": str(exc)})


@router.post("/admin/weekly-plan/reports/build")
def admin_build_report(
    payload: AdminReportBuildIn,
    db_session: SessionDep,
    user: CurrentSuperuserDep,
):
    _require_superuser(user)
    _require_enabled()
    try:
        if payload.report_type == REPORT_TYPE_PREVIEW and payload.scope_type != "leader":
            raise HTTPException(
                status_code=422,
                detail={"code": "VALIDATION_FAILED", "message": "preview 仅支持部门（scope_type=leader）报告"},
            )
        period = get_period(db_session, payload.period_key)
        existing = _find_report(
            db_session, period.period_key, payload.scope_type, payload.scope_id, payload.report_type
        )
        if existing is not None and existing.status == REPORT_STATUS_PUBLISHED:
            raise HTTPException(
                status_code=409,
                detail={"code": "REPORT_PUBLISHED", "message": "报告已发布冻结，不可重建"},
            )
        if core.is_period_writable(db_session, period):
            ensure_owners(db_session, period)
        scope_name = "组织" if payload.scope_type == "cxo" else payload.scope_id
        if payload.scope_type != "cxo":
            owner = db_session.exec(
                select(CRMWeeklyPlanOwner).where(
                    CRMWeeklyPlanOwner.period_id == period.id,
                    CRMWeeklyPlanOwner.dept_id == payload.scope_id,
                )
            ).first()
            if owner is not None:
                scope_name = owner.dept_name or payload.scope_id
        result = build_and_store_report(
            db_session,
            period,
            scope_type=payload.scope_type,
            scope_id=payload.scope_id,
            scope_name=scope_name,
            report_type=payload.report_type,
        )
        return _ok(result)
    except WeeklyPlanError as exc:
        raise _http_error(exc)


@router.get("/admin/weekly-plan/card-blocks")
def admin_card_blocks(
    db_session: SessionDep,
    user: CurrentSuperuserDep,
    owner_id: str = Query(...),
    date_str: Optional[str] = Query(default=None, alias="date"),
):
    _require_superuser(user)
    if not getattr(settings, "SALES_WEEKLY_PLAN_ENABLED", False):
        return _ok({"blocks": []})
    tz = _readonly_tz(db_session)
    try:
        now = None
        if date_str:
            day = date.fromisoformat(date_str)
            now = datetime.combine(day, time(12, 0), tzinfo=tz).astimezone(timezone.utc)
        block = build_weekly_plan_card_block(db_session, user_id=owner_id, now=now or utcnow())
    except Exception as exc:
        logger.warning("weekly_plan admin card block failed: %s", exc)
        block = None
    if not block:
        return _ok({"blocks": []})
    type_map = {
        "pending": "weekly_plan_entry",
        "due_today": "weekly_plan_entry",
        "late_window": "weekly_plan_late_window",
        "submitted": "weekly_plan_submitted",
    }
    deadline_at = None
    local_lock = None
    raw_deadline = block.get("lock_at")
    if raw_deadline:
        try:
            parsed = datetime.fromisoformat(str(raw_deadline).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            local_lock = parsed.astimezone(tz)
            deadline_at = local_lock.isoformat()
        except ValueError:
            deadline_at = str(raw_deadline)
    status = block.get("status")
    if status == "late_window":
        text = "仍可提交，但将标记为迟交"
    elif status in ("pending", "due_today") and local_lock is not None:
        weekday = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")[local_lock.weekday()]
        text = f"截止 {weekday} {local_lock.strftime('%H:%M')}（周日 24:00 前提交计入及时）"
    else:
        text = block.get("prompt")
    return _ok({
        "blocks": [{
            "type": type_map.get(status, "weekly_plan_entry"),
            "title": block.get("prompt"),
            "text": text,
            "url": block.get("url"),
            "deadline_at": deadline_at,
            "state": status,
        }]
    })
