"""周计划填写入口卡片区块（只读、只承载销售填写入口，不承载报告/未填名单）。

区块在卡片组装/页面查看时实时计算；异常由调用方吞掉并返回空，不阻塞既有卡片。
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Optional
from zoneinfo import ZoneInfo

from sqlmodel import Session, select

from app.core.config import settings
from app.models.crm_weekly_plan import (
    PERIOD_STATUS_LOCKED,
    PERIOD_STATUS_SCHEDULED,
    SUBMISSION_STATUS_SUBMITTED,
    CRMWeeklyPlanConfig,
    CRMWeeklyPlanPeriod,
    CRMWeeklyPlanOwner,
    CRMWeeklyPlanSubmission,
)
from app.services.crm_weekly_plan_service import (
    as_utc,
    fmt_money,
    resolve_state,
    tzinfo_for,
    utcnow,
    week_key_for,
)
from app.utils.push_page_urls import build_sales_weekly_plan_url

logger = logging.getLogger(__name__)


def _readonly_tz(session: Session) -> ZoneInfo:
    cfg = session.exec(select(CRMWeeklyPlanConfig)).first()
    if cfg is not None:
        return tzinfo_for(cfg)
    return ZoneInfo("Asia/Shanghai")


def _find_card_period(session: Session, now: datetime, tz: ZoneInfo) -> Optional[CRMWeeklyPlanPeriod]:
    """只读查找当前卡片应展示的周期（不建表、不补周期、不写库）。"""
    local_today = now.astimezone(tz).date()
    current_key = week_key_for(local_today)
    period = session.exec(
        select(CRMWeeklyPlanPeriod).where(CRMWeeklyPlanPeriod.period_key == current_key)
    ).first()
    if period is not None:
        state = resolve_state(period, now)
        if state != PERIOD_STATUS_SCHEDULED:
            return period
    # 若当前周尚未开窗（或尚未创建），先看是否有仍在开窗的上周（lock_at 晚于周一 00:00）
    open_candidate = session.exec(
        select(CRMWeeklyPlanPeriod)
        .where(
            CRMWeeklyPlanPeriod.open_at <= now,
            CRMWeeklyPlanPeriod.lock_at > now,
            CRMWeeklyPlanPeriod.status != PERIOD_STATUS_LOCKED,
        )
        .order_by(CRMWeeklyPlanPeriod.period_key.desc())
    ).first()
    if open_candidate is not None:
        return open_candidate
    # 否则展示最近一个已锁定周期的只读查看入口
    return session.exec(
        select(CRMWeeklyPlanPeriod)
        .where(
            CRMWeeklyPlanPeriod.period_key < current_key,
            CRMWeeklyPlanPeriod.lock_at <= now,
        )
        .order_by(CRMWeeklyPlanPeriod.period_key.desc())
    ).first()


def build_weekly_plan_card_block(
    session: Session,
    *,
    user_id: str,
    now: Optional[datetime] = None,
) -> Optional[dict[str, Any]]:
    """返回当前用户的周计划填写入口区块；严格只读，未启用/未开窗/无名单返回 None。"""
    if not settings.SALES_WEEKLY_PLAN_ENABLED:
        return None
    now = as_utc(now) or utcnow()
    tz = _readonly_tz(session)
    period = _find_card_period(session, now, tz)
    if period is None:
        return None
    state = resolve_state(period, now)
    if state == PERIOD_STATUS_SCHEDULED:
        return None
    owner = session.exec(
        select(CRMWeeklyPlanOwner).where(
            CRMWeeklyPlanOwner.period_id == period.id,
            CRMWeeklyPlanOwner.owner_id == str(user_id),
        )
    ).first()
    if owner is None or owner.excluded:
        return None
    submission = session.exec(
        select(CRMWeeklyPlanSubmission).where(
            CRMWeeklyPlanSubmission.period_id == period.id,
            CRMWeeklyPlanSubmission.owner_id == owner.owner_id,
        )
    ).first()
    url = build_sales_weekly_plan_url(period.period_key)
    if not url:
        return None

    submitted = submission is not None and submission.status == SUBMISSION_STATUS_SUBMITTED
    cutoff = as_utc(period.data_cutoff_at) or as_utc(period.lock_at)
    lock_at = as_utc(period.lock_at)
    local_today = now.astimezone(tz).date()

    if state == PERIOD_STATUS_LOCKED:
        status = "locked"
        prompt = "已锁定"
        cta = "查看"
        editable = False
    elif submitted:
        status = "submitted"
        prompt = "已提交"
        cta = "查看 / 更新提交"
        editable = True
    elif cutoff and now >= cutoff and lock_at and now < lock_at:
        status = "late_window"
        prompt = "仍可提交，但将标记为迟交"
        cta = "填写下周计划"
        editable = True
    elif period.report_date and local_today >= period.report_date and (not cutoff or now < cutoff):
        status = "due_today"
        prompt = "今日截止，及时提交"
        cta = "填写下周计划"
        editable = True
    else:
        status = "pending"
        prompt = "填写下周计划"
        cta = "填写下周计划"
        editable = True

    return {
        "period_key": period.period_key,
        "plan_week_key": period.plan_week_key,
        "status": status,
        "prompt": prompt,
        "cta_label": cta,
        "url": url,
        "editable": editable,
        "data_cutoff_at": period.data_cutoff_at.isoformat() if period.data_cutoff_at else None,
        "lock_at": period.lock_at.isoformat() if period.lock_at else None,
        "submission_status": submission.status if submission else None,
        "received_amount": fmt_money(submission.received_amount) if submission and submitted else None,
    }


def safe_weekly_plan_card_block(
    session: Session, *, user_id: str, now: Optional[datetime] = None
) -> Optional[dict[str, Any]]:
    """卡片接入安全包装：任何异常返回空，不阻塞既有卡片。"""
    try:
        return build_weekly_plan_card_block(session, user_id=user_id, now=now)
    except Exception as exc:
        logger.warning("weekly_plan card block failed: %s", exc)
        return None
