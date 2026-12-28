"""销售周计划定时任务：5 分钟 tick + 报告/推送/AI 子任务。"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlmodel import Session, select

from app.celery import app
from app.core.config import settings
from app.core.db import engine
from app.models.crm_weekly_plan import (
    AI_STATUS_SUCCESS,
    PERIOD_STATUS_LOCKED,
    REPORT_SCOPE_CXO,
    REPORT_SCOPE_LEADER,
    REPORT_TYPE_FORMAL,
    REPORT_TYPE_PREVIEW,
    CRMWeeklyPlanAIAnalysis,
    CRMWeeklyPlanOwner,
    CRMWeeklyPlanPeriod,
)
from app.services import crm_weekly_plan_service as core
from app.services.crm_weekly_plan_notify_service import (
    can_dispatch_push,
    remind_dispatch_needed,
    report_ready_for_push,
    run_formal_report,
    run_preview_push,
    run_preview_report,
    run_remind,
    run_report_push,
)
from app.services.crm_weekly_plan_report_service import leader_dept_scopes
from app.services.crm_weekly_plan_service import (
    as_utc,
    claim_task,
    ensure_owners,
    ensure_periods,
    finish_task,
    lock_period,
    resolve_state,
    utcnow,
)

logger = logging.getLogger("app.tasks.cron_jobs")


def _dispatch(task, *args, **kwargs) -> None:
    try:
        task.apply_async(args=list(args), kwargs=kwargs or {})
    except Exception as exc:
        logger.warning("weekly_plan dispatch %s failed: %s", getattr(task, "name", task), exc)


def _ai_idem_key(period_key: str, owner_id: str, version: int) -> str:
    return f"ai:{period_key}:owner:{owner_id}:v{int(version or 0)}"


def _cleanup_expired_push_retries(
    session: Session,
    period: CRMWeeklyPlanPeriod,
    now: datetime,
) -> int:
    """清理超过重试窗口的未成功提醒 / 推送任务，标记为 expired 避免残留重试状态。"""
    from app.models.crm_weekly_plan import CRMWeeklyPlanTaskLog, TASK_STATUS_FAILED, TASK_STATUS_RUNNING

    timeout_min = int(getattr(settings, "SALES_WEEKLY_PLAN_TASK_RUNNING_TIMEOUT_MINUTES", 15) or 15)
    windows: list[tuple[str, Optional[datetime], str]] = [
        ("remind", as_utc(period.lock_at), "expired: past lock_at"),
        (
            "preview_push",
            as_utc(period.preview_push_at) + timedelta(hours=24) if period.preview_push_at else None,
            "expired: past preview push window",
        ),
        (
            "report_push",
            as_utc(period.report_push_at) + timedelta(hours=24) if period.report_push_at else None,
            "expired: past formal push window",
        ),
    ]
    cleaned = 0
    for task_type, cutoff, reason in windows:
        if cutoff is None or now < cutoff:
            continue
        rows = session.exec(
            select(CRMWeeklyPlanTaskLog).where(
                CRMWeeklyPlanTaskLog.period_key == period.period_key,
                CRMWeeklyPlanTaskLog.task_type == task_type,
                CRMWeeklyPlanTaskLog.status.in_([TASK_STATUS_FAILED, TASK_STATUS_RUNNING]),
            )
        ).all()
        for log_row in rows:
            if log_row.status == TASK_STATUS_RUNNING:
                started = as_utc(log_row.started_at)
                if started is not None and (now - started) < timedelta(minutes=timeout_min):
                    continue
            log_row.status = "expired"
            log_row.error = reason
            log_row.finished_at = now
            session.add(log_row)
            cleaned += 1
    if cleaned:
        session.commit()
    return cleaned


@app.task(name="app.tasks.cron_jobs.crm_weekly_plan_tick")
def crm_weekly_plan_tick(now_iso: Optional[str] = None):
    """5 分钟 tick：扫周期时间点并派发子任务（含 24h 内失败任务补跑与过期推送清理）。"""
    if not settings.SALES_WEEKLY_PLAN_ENABLED:
        return {"skipped": True, "reason": "SALES_WEEKLY_PLAN_ENABLED is false"}
    now = core.as_utc(datetime.fromisoformat(now_iso)) if now_iso else utcnow()
    summary: dict[str, Any] = {
        "periods": [],
        "dispatched": {"preview_report": 0, "report": 0, "preview_push": 0, "report_push": 0, "remind": 0, "ai": 0},
        "expired_cleaned": 0,
    }
    with Session(engine) as session:
        ensure_periods(session, now)
        periods = list(
            session.exec(
                select(CRMWeeklyPlanPeriod)
                .where(CRMWeeklyPlanPeriod.report_push_at >= now - timedelta(days=7))
                .order_by(CRMWeeklyPlanPeriod.period_key.desc())
            ).all()
        )
        for period in periods:
            state = resolve_state(period, now)
            if state == "scheduled":
                continue
            entry: dict[str, Any] = {"period_key": period.period_key, "state": state}
            # 0) 锁定前每轮给未开通账号的应填人换绑新开通的系统账号（名单已生成时才做）
            if state != PERIOD_STATUS_LOCKED and now < as_utc(period.lock_at):
                try:
                    if session.exec(
                        select(CRMWeeklyPlanOwner.id).where(
                            CRMWeeklyPlanOwner.period_id == period.id,
                            CRMWeeklyPlanOwner.has_account == False,  # noqa: E712
                        )
                    ).first() is not None:
                        ensure_owners(session, period, now=now)
                except Exception as exc:
                    session.rollback()
                    logger.warning("weekly_plan rebind accounts failed period=%s: %s", period.period_key, exc)
            # 1) 开窗：生成应填人名单（幂等）
            if now >= as_utc(period.open_at):
                row, action = claim_task(
                    session,
                    period_key=period.period_key,
                    task_type="open",
                    target_id=period.period_key,
                    idem_key=f"open:{period.period_key}:period",
                    max_attempts=3,
                    now=now,
                )
                if action == "run":
                    try:
                        ensure_owners(session, period, now=now)
                        finish_task(session, row, status="success", now=now)
                    except Exception as exc:
                        finish_task(session, row, status="failed", error=str(exc), now=now)
                        logger.warning("weekly_plan open failed period=%s: %s", period.period_key, exc)
            # 2) 周六提醒（异步派发；全员等待中/已耗尽/已提交时不产生空任务）
            if remind_dispatch_needed(session, period, now=now):
                _dispatch(crm_weekly_plan_remind, period.period_key)
                summary["dispatched"]["remind"] += 1
            # 3) preview 报告 fan-out（每部门独立任务）
            if as_utc(period.preview_report_at) <= now < as_utc(period.preview_report_at) + timedelta(hours=24):
                for scope in leader_dept_scopes(session, period):
                    _dispatch(
                        crm_weekly_plan_preview_report,
                        period.period_key,
                        scope["scope_id"],
                        scope["scope_name"],
                    )
                    summary["dispatched"]["preview_report"] += 1
            # 4) preview 推送
            if as_utc(period.preview_push_at) <= now < as_utc(period.preview_push_at) + timedelta(hours=24):
                for scope in leader_dept_scopes(session, period):
                    idem = f"preview_push:{period.period_key}:{REPORT_SCOPE_LEADER}:{scope['scope_id']}"
                    if not can_dispatch_push(session, idem, now=now):
                        continue
                    if not report_ready_for_push(
                        session, period.period_key, REPORT_SCOPE_LEADER, scope["scope_id"], REPORT_TYPE_PREVIEW
                    ):
                        continue
                    _dispatch(
                        crm_weekly_plan_preview_push,
                        period.period_key,
                        scope["scope_id"],
                        scope["scope_name"],
                    )
                    summary["dispatched"]["preview_push"] += 1
            # 5) 锁定（状态派生兜底 + 落库冻结）
            if now >= as_utc(period.lock_at) and period.status != PERIOD_STATUS_LOCKED:
                row, action = claim_task(
                    session,
                    period_key=period.period_key,
                    task_type="lock",
                    target_id=period.period_key,
                    idem_key=f"lock:{period.period_key}:period",
                    max_attempts=3,
                    now=now,
                )
                if action == "run":
                    try:
                        lock_period(session, period, now=now)
                        finish_task(session, row, status="success", now=now)
                    except Exception as exc:
                        finish_task(session, row, status="failed", error=str(exc), now=now)
                        logger.warning("weekly_plan lock failed period=%s: %s", period.period_key, exc)
            # 6) 正式报告 fan-out（每部门 + CXO 根范围，独立任务）
            if as_utc(period.report_at) <= now < as_utc(period.report_at) + timedelta(hours=24):
                for scope in leader_dept_scopes(session, period):
                    _dispatch(
                        crm_weekly_plan_report,
                        period.period_key,
                        REPORT_SCOPE_LEADER,
                        scope["scope_id"],
                        scope["scope_name"],
                    )
                    summary["dispatched"]["report"] += 1
                _dispatch(
                    crm_weekly_plan_report,
                    period.period_key,
                    REPORT_SCOPE_CXO,
                    "root",
                    "组织",
                )
                summary["dispatched"]["report"] += 1
            # 7) 正式报告推送
            if as_utc(period.report_push_at) <= now < as_utc(period.report_push_at) + timedelta(hours=24):
                for scope in leader_dept_scopes(session, period):
                    idem = f"report_push:{period.period_key}:{REPORT_SCOPE_LEADER}:{scope['scope_id']}"
                    if not can_dispatch_push(session, idem, now=now):
                        continue
                    if not report_ready_for_push(
                        session, period.period_key, REPORT_SCOPE_LEADER, scope["scope_id"], REPORT_TYPE_FORMAL
                    ):
                        continue
                    _dispatch(
                        crm_weekly_plan_report_push,
                        period.period_key,
                        REPORT_SCOPE_LEADER,
                        scope["scope_id"],
                        scope["scope_name"],
                    )
                    summary["dispatched"]["report_push"] += 1
                cxo_idem = f"report_push:{period.period_key}:{REPORT_SCOPE_CXO}:root"
                if can_dispatch_push(session, cxo_idem, now=now) and report_ready_for_push(
                    session, period.period_key, REPORT_SCOPE_CXO, "root", REPORT_TYPE_FORMAL
                ):
                    _dispatch(
                        crm_weekly_plan_report_push,
                        period.period_key,
                        REPORT_SCOPE_CXO,
                        "root",
                        "组织",
                    )
                    summary["dispatched"]["report_push"] += 1
            summary["expired_cleaned"] += _cleanup_expired_push_retries(session, period, now)
            summary["periods"].append(entry)

        # 8) 个人 AI 失败/待处理补跑（24h 内）；AI 评估关闭时跳过
        if core.weekly_plan_ai_enabled():
            window_hours = int(getattr(settings, "SALES_WEEKLY_PLAN_AI_RETRY_WINDOW_HOURS", 24) or 24)
            since = now - timedelta(hours=window_hours)
            pending_ai = list(
                session.exec(
                    select(CRMWeeklyPlanAIAnalysis).where(
                        CRMWeeklyPlanAIAnalysis.status != AI_STATUS_SUCCESS,
                        CRMWeeklyPlanAIAnalysis.created_at >= since,
                    )
                ).all()
            )
        else:
            pending_ai = []
        for row in pending_ai:
            max_attempts = int(getattr(settings, "SALES_WEEKLY_PLAN_AI_MAX_RETRIES", 3) or 3)
            idem = _ai_idem_key(row.period_key, row.owner_id, row.submission_version)
            existing_log = core.CRMWeeklyPlanTaskLog
            log_row = session.exec(
                select(existing_log).where(existing_log.idem_key == idem)
            ).first()
            if log_row is not None and (
                log_row.status == "success"
                or (log_row.status == "failed" and int(log_row.attempt) >= max_attempts)
            ):
                continue
            if log_row is not None and log_row.status == "running":
                timeout_min = int(getattr(settings, "SALES_WEEKLY_PLAN_TASK_RUNNING_TIMEOUT_MINUTES", 15) or 15)
                started = as_utc(log_row.started_at)
                if started is not None and (now - started) < timedelta(minutes=timeout_min):
                    continue
            _dispatch(crm_weekly_plan_ai, str(row.submission_id), row.submission_version)
            summary["dispatched"]["ai"] += 1
    return summary


@app.task(name="app.tasks.cron_jobs.crm_weekly_plan_open")
def crm_weekly_plan_open(period_key: str):
    """开窗：生成应填人名单（幂等）。"""
    if not settings.SALES_WEEKLY_PLAN_ENABLED:
        return {"skipped": True}
    with Session(engine) as session:
        period = core.get_period(session, period_key)
        owners = ensure_owners(session, period)
        return {"period_key": period_key, "owner_count": len(owners), "expected_count": period.expected_count}


@app.task(name="app.tasks.cron_jobs.crm_weekly_plan_remind")
def crm_weekly_plan_remind(period_key: str, now_iso: Optional[str] = None):
    if not settings.SALES_WEEKLY_PLAN_ENABLED:
        return {"skipped": True}
    now = core.as_utc(datetime.fromisoformat(now_iso)) if now_iso else utcnow()
    with Session(engine) as session:
        period = core.get_period(session, period_key)
        return run_remind(session, period, now=now)


@app.task(name="app.tasks.cron_jobs.crm_weekly_plan_lock")
def crm_weekly_plan_lock(period_key: str, now_iso: Optional[str] = None):
    if not settings.SALES_WEEKLY_PLAN_ENABLED:
        return {"skipped": True}
    now = core.as_utc(datetime.fromisoformat(now_iso)) if now_iso else utcnow()
    with Session(engine) as session:
        period = core.get_period(session, period_key)
        lock_period(session, period, now=now)
        return {"period_key": period_key, "status": period.status, "expected_count": period.expected_count}


@app.task(
    name="app.tasks.cron_jobs.crm_weekly_plan_preview_report",
    soft_time_limit=settings.SALES_WEEKLY_PLAN_REPORT_TIMEOUT_SECONDS,
    time_limit=settings.SALES_WEEKLY_PLAN_REPORT_TIMEOUT_SECONDS + 60,
)
def crm_weekly_plan_preview_report(period_key: str, dept_id: str, scope_name: str = ""):
    if not settings.SALES_WEEKLY_PLAN_ENABLED:
        return {"skipped": True}
    with Session(engine) as session:
        period = core.get_period(session, period_key)
        return run_preview_report(
            session, period, {"scope_id": dept_id, "scope_name": scope_name or dept_id}
        )


@app.task(
    name="app.tasks.cron_jobs.crm_weekly_plan_report",
    soft_time_limit=settings.SALES_WEEKLY_PLAN_REPORT_TIMEOUT_SECONDS,
    time_limit=settings.SALES_WEEKLY_PLAN_REPORT_TIMEOUT_SECONDS + 60,
)
def crm_weekly_plan_report(period_key: str, scope_type: str, scope_id: str, scope_name: str = ""):
    if not settings.SALES_WEEKLY_PLAN_ENABLED:
        return {"skipped": True}
    with Session(engine) as session:
        period = core.get_period(session, period_key)
        return run_formal_report(session, period, scope_type, scope_id, scope_name or scope_id)


@app.task(name="app.tasks.cron_jobs.crm_weekly_plan_preview_push")
def crm_weekly_plan_preview_push(period_key: str, dept_id: str, scope_name: str = ""):
    if not settings.SALES_WEEKLY_PLAN_ENABLED:
        return {"skipped": True}
    with Session(engine) as session:
        period = core.get_period(session, period_key)
        return run_preview_push(
            session, period, {"scope_id": dept_id, "scope_name": scope_name or dept_id}
        )


@app.task(name="app.tasks.cron_jobs.crm_weekly_plan_report_push")
def crm_weekly_plan_report_push(period_key: str, scope_type: str, scope_id: str, scope_name: str = ""):
    if not settings.SALES_WEEKLY_PLAN_ENABLED:
        return {"skipped": True}
    with Session(engine) as session:
        period = core.get_period(session, period_key)
        return run_report_push(session, period, scope_type, scope_id, scope_name or scope_id)


@app.task(name="app.tasks.cron_jobs.crm_weekly_plan_ai")
def crm_weekly_plan_ai(submission_id: str, submission_version: Optional[int] = None):
    if not settings.SALES_WEEKLY_PLAN_ENABLED or not core.weekly_plan_ai_enabled():
        return {"skipped": True, "reason": "SALES_WEEKLY_PLAN_AI_ENABLED is false"}
    from app.services.crm_weekly_plan_ai_service import generate_personal_ai
    from uuid import UUID

    with Session(engine) as session:
        sub = session.get(core.CRMWeeklyPlanSubmission, UUID(str(submission_id))) if submission_id else None
        version = int(submission_version or (sub.version if sub else 0))
        idem = _ai_idem_key(
            sub.period_key if sub else "",
            sub.owner_id if sub else str(submission_id),
            version,
        )
        max_attempts = int(getattr(settings, "SALES_WEEKLY_PLAN_AI_MAX_RETRIES", 3) or 3)
        row, action = claim_task(
            session,
            period_key=sub.period_key if sub else "",
            task_type="ai",
            target_id=str(submission_id),
            idem_key=idem,
            max_attempts=max_attempts,
        )
        if action != "run":
            return {"skipped": True}
        try:
            result = generate_personal_ai(session, submission_id, version)
            ok = result.get("status") == "success"
            finish_task(session, row, status="success" if ok else "failed", error=None if ok else result.get("error_message"))
            return result
        except Exception as exc:
            finish_task(session, row, status="failed", error=str(exc))
            return {"status": "failed", "error": str(exc)}
