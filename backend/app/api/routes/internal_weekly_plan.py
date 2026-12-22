"""销售周计划内部接口（/api/v1/internal/*），仅服务令牌可调用。"""

from __future__ import annotations

import hmac
import logging
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional

from zoneinfo import ZoneInfo

from fastapi import APIRouter, Body, Header, HTTPException, Query, Request
from pydantic import BaseModel
from sqlmodel import select

from app.api.deps import SessionDep
from app.core.config import settings
from app.models.crm_weekly_plan import (
    PERIOD_STATUS_SCHEDULED,
    REPORT_STATUS_PUBLISHED,
    REPORT_TYPE_PREVIEW,
    CRMWeeklyPlanConfig,
    CRMWeeklyPlanOwner,
    CRMWeeklyPlanReport,
)
from app.schemas.crm_weekly_plan import InternalEnsureIn, InternalLinkIssueIn, InternalReportBuildIn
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

router = APIRouter(tags=["internal", "weekly-plan"])


class InternalAIIn(BaseModel):
    submission_version: Optional[int] = None


def _require_service_token(x_service_token: Optional[str]) -> None:
    configured = (settings.SALES_WEEKLY_PLAN_SERVICE_TOKEN or "").strip()
    provided = (x_service_token or "").strip()
    if not configured or not provided or not hmac.compare_digest(configured, provided):
        raise HTTPException(
            status_code=403,
            detail={"code": "FORBIDDEN", "message": "内部接口需要有效服务令牌"},
        )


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


@router.post("/internal/periods/ensure")
def internal_ensure_periods(
    request: Request,
    db_session: SessionDep,
    payload: InternalEnsureIn = Body(default_factory=InternalEnsureIn),
    x_service_token: Optional[str] = Header(default=None, alias="X-Service-Token"),
):
    _require_service_token(x_service_token)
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
        # 仅在周期已开窗时补齐 owner 名单，避免提前把尚未开窗的下一周期名单过早冻结
        if not owners and period_state != PERIOD_STATUS_SCHEDULED:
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


@router.post("/internal/links/issue")
def internal_issue_link(
    payload: InternalLinkIssueIn,
    db_session: SessionDep,
    x_service_token: Optional[str] = Header(default=None, alias="X-Service-Token"),
):
    _require_service_token(x_service_token)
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


@router.post("/internal/ai/{submission_id}")
def internal_generate_ai(
    submission_id: str,
    db_session: SessionDep,
    payload: InternalAIIn = Body(default_factory=InternalAIIn),
    x_service_token: Optional[str] = Header(default=None, alias="X-Service-Token"),
):
    _require_service_token(x_service_token)
    _require_enabled()
    if not core.weekly_plan_ai_enabled():
        return _ok({"status": "skipped", "reason": "SALES_WEEKLY_PLAN_AI_ENABLED is false"})
    try:
        result = generate_personal_ai(db_session, submission_id, payload.submission_version)
        return _ok(result)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail={"code": "NOT_FOUND", "message": str(exc)})


@router.post("/internal/reports/build")
def internal_build_report(
    payload: InternalReportBuildIn,
    db_session: SessionDep,
    x_service_token: Optional[str] = Header(default=None, alias="X-Service-Token"),
):
    _require_service_token(x_service_token)
    _require_enabled()
    try:
        period = get_period(db_session, payload.period_key)
        existing = _find_report(
            db_session, period.period_key, payload.scope_type, payload.scope_id, payload.report_type
        )
        if existing is not None and existing.status == REPORT_STATUS_PUBLISHED:
            raise HTTPException(
                status_code=409,
                detail={"code": "REPORT_PUBLISHED", "message": "报告已发布冻结，不可重建"},
            )
        if payload.report_type == REPORT_TYPE_PREVIEW:
            raise HTTPException(
                status_code=409,
                detail={"code": "PREVIEW_EXISTS", "message": "preview 仅由定时任务生成，不提供手动刷新"},
            )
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


@router.get("/internal/card-blocks")
def internal_card_blocks(
    db_session: SessionDep,
    owner_id: str = Query(...),
    date_str: Optional[str] = Query(default=None, alias="date"),
    x_service_token: Optional[str] = Header(default=None, alias="X-Service-Token"),
):
    _require_service_token(x_service_token)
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
        logger.warning("weekly_plan internal card block failed: %s", exc)
        block = None
    if not block:
        return _ok({"blocks": []})
    type_map = {
        "pending": "weekly_plan_entry",
        "due_today": "weekly_plan_entry",
        "late_window": "weekly_plan_late_window",
        "submitted": "weekly_plan_submitted",
        "locked": "weekly_plan_locked",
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
