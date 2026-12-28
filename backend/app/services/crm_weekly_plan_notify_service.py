"""销售周计划通知与推送：周六未填提醒、preview 推送、正式报告推送（全部走独立 notification 链路）。"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Mapping, Optional, Sequence
from uuid import UUID

from sqlmodel import Session, select

from app.core.config import settings

from app.models.crm_weekly_plan import (
    PERIOD_STATUS_LOCKED,
    REPORT_SCOPE_CXO,
    REPORT_SCOPE_LEADER,
    REPORT_STATUS_PUBLISHED,
    REPORT_TYPE_FORMAL,
    REPORT_TYPE_PREVIEW,
    SUBMISSION_STATUS_SUBMITTED,
    CRMWeeklyPlanPeriod,
    CRMWeeklyPlanReport,
    CRMWeeklyPlanSubmission,
    CRMWeeklyPlanTaskLog,
)
from app.models.user_department_relation import UserDepartmentRelation
from app.models.user_profile import UserProfile
from app.services.crm_weekly_plan_service import (
    active_account_ids,
    as_utc,
    can_dispatch_task,
    ensure_owners,
    finish_task,
    get_or_create_config,
    plan_week_key_for,
    resolve_state,
    settle_exhausted_running_task,
    task_claim_action,
    tzinfo_for,
    utcnow,
    week_start_from_key,
)
from app.utils.push_page_urls import build_sales_weekly_plan_url, build_weekly_plan_report_url

logger = logging.getLogger(__name__)


def _pns():
    from app.services.platform_notification_service import platform_notification_service

    return platform_notification_service


def resolve_dept_leaders(session: Session, dept_id: str) -> list[dict[str, str]]:
    """按部门解析负责人（user_department_relation.is_leader=true），映射有效系统账号并去重；无账号者跳过。"""
    dept = str(dept_id or "").strip()
    if not dept:
        return []
    relations = session.exec(
        select(UserDepartmentRelation).where(
            UserDepartmentRelation.department_id == dept,
            UserDepartmentRelation.is_leader == True,  # noqa: E712
            UserDepartmentRelation.is_active == True,  # noqa: E712
        )
    ).all()
    if not relations:
        return []
    crm_ids = [str(r.crm_user_id) for r in relations if r.crm_user_id]
    profiles: dict[str, UserProfile] = {}
    if crm_ids:
        for profile in session.exec(
            select(UserProfile).where(
                UserProfile.crm_user_id.in_(crm_ids),
                UserProfile.is_active == True,  # noqa: E712
            )
        ).all():
            if profile.crm_user_id and profile.crm_user_id not in profiles:
                profiles[profile.crm_user_id] = profile
    candidates: dict[int, list[str]] = {}
    for idx, rel in enumerate(relations):
        profile = profiles.get(str(rel.crm_user_id or ""))
        candidates[idx] = [str(x) for x in (rel.user_id, profile.user_id if profile else None) if x]
    active_ids = active_account_ids(session, [x for xs in candidates.values() for x in xs])
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for idx, rel in enumerate(relations):
        uid = ""
        for raw in candidates[idx]:
            try:
                norm = str(UUID(raw))
            except ValueError:
                continue
            if norm in active_ids:
                uid = norm
                break
        if not uid:
            continue
        if uid in seen:
            continue
        seen.add(uid)
        profile = profiles.get(str(rel.crm_user_id or ""))
        out.append({
            "user_id": uid,
            "name": str(getattr(profile, "name", None) or rel.user_name or uid).strip(),
        })
    return out


def _resolve_recipients(session: Session, user_ids: Sequence[str]) -> Optional[list[dict[str, Any]]]:
    clean = []
    seen = set()
    for uid in user_ids:
        uid_s = str(uid or "").strip()
        if not uid_s or uid_s in seen:
            continue
        try:
            UUID(uid_s)
        except ValueError:
            continue
        seen.add(uid_s)
        clean.append(uid_s)
    if not clean:
        return []
    try:
        return list(_pns().recipients_from_user_ids(session, clean, recipient_type="weekly_plan") or [])
    except Exception as exc:
        logger.warning("weekly_plan recipients resolve failed: %s", exc)
        return None


def _max_attempts(setting_name: str, default: int) -> int:
    try:
        return max(1, int(getattr(settings, setting_name, default) or default))
    except (TypeError, ValueError):
        return default


def _push_retry_interval() -> timedelta:
    try:
        minutes = int(getattr(settings, "SALES_WEEKLY_PLAN_PUSH_RETRY_INTERVAL_MINUTES", 30) or 30)
    except (TypeError, ValueError):
        minutes = 30
    return timedelta(minutes=max(1, minutes))


def can_dispatch_push(session: Session, idem_key: str, *, now: Optional[datetime] = None) -> bool:
    """报告推送 tick 预检；未生成报告时尚无任务记录，会保持可派发等待报告。"""
    return can_dispatch_task(
        session,
        idem_key=idem_key,
        max_attempts=_max_attempts("SALES_WEEKLY_PLAN_PUSH_MAX_ATTEMPTS", 3),
        now=now,
        min_retry_interval=_push_retry_interval(),
    )


def _send_scene_message(
    session: Session,
    recipients: Sequence[Mapping[str, Any]],
    *,
    scene: str,
    variant: str,
    title: str,
    markdown: str,
    entity_type: str,
    entity_id: str,
    trigger_key: str,
) -> tuple[bool, str]:
    """按 notification 场景发送 Markdown 链接消息，并登记投递批次与逐人记录。"""
    if not recipients:
        return False, "no recipients"
    try:
        from app.services.notification_delivery_preference import filter_opted_out_recipients

        recipients = filter_opted_out_recipients(
            session, recipients, scene=scene, variant=variant
        )
    except Exception:
        recipients = list(recipients)
    if not recipients:
        return False, "all recipients opted out"
    from app.models.notification_delivery import NotificationDelivery
    from app.services.notification_deliveries import DeliveryBatch, STATUS_FAILED, STATUS_SENT
    from app.utils.im_applink import rewrite_im_content_urls

    # 重试时跳过同一 trigger_key 已成功投递的接收人，避免多人部分失败重试时重复发送
    already_sent_targets: set[str] = set()
    if trigger_key:
        try:
            sent_rows = session.exec(
                select(NotificationDelivery.target_id).where(
                    NotificationDelivery.scene == scene,
                    NotificationDelivery.trigger_key == trigger_key,
                    NotificationDelivery.status == STATUS_SENT,
                )
            ).all()
            already_sent_targets = {str(t) for t in sent_rows if t}
        except Exception:
            already_sent_targets = set()

    pending_recipients = []
    for rec in recipients:
        uid = str(rec.get("user_id") or rec.get("userId") or "")
        oid = str(rec.get("open_id") or rec.get("openId") or "")
        if (uid and uid in already_sent_targets) or (oid and oid in already_sent_targets):
            continue
        pending_recipients.append(rec)
    if not pending_recipients:
        return True, ""

    batch = DeliveryBatch(
        scene=scene,
        variant=variant,
        entity_type=entity_type,
        entity_id=str(entity_id),
        trigger_key=trigger_key,
    )
    failed_count = 0
    errors: list[str] = []
    for rec in pending_recipients:
        uid = str(rec.get("user_id") or rec.get("userId") or "")
        platform = str(rec.get("platform") or "")
        content = rewrite_im_content_urls(markdown, platform) if platform else markdown
        ok = False
        err: Optional[str] = None
        if not uid:
            err = "missing user_id"
        else:
            try:
                result = _pns().send_platform_notification(
                    session,
                    recipient_user_id=uid,
                    content=content,
                    content_type="markdown",
                    title=title,
                    delivery="card",
                )
                ok = bool(result.get("success"))
                if not ok:
                    err = str(result.get("message") or "send failed")
            except Exception as exc:
                err = str(exc)
        if not ok:
            failed_count += 1
            errors.append(f"{rec.get('name') or uid}: {err}")
        batch.add_user(
            dict(rec),
            status=STATUS_SENT if ok else STATUS_FAILED,
            platform=platform,
            error=None if ok else err,
        )
    batch.save(session)
    if failed_count == 0:
        return True, ""
    return False, "; ".join(errors)[:500] or "send failed"

def _fmt_local(dt: Optional[datetime], cfg) -> str:
    if dt is None:
        return ""
    return as_utc(dt).astimezone(tzinfo_for(cfg)).strftime("%Y-%m-%d %H:%M")


def _plan_week_key(period: CRMWeeklyPlanPeriod) -> str:
    return period.plan_week_key or plan_week_key_for(period.period_key)


def _plan_week_range(period: CRMWeeklyPlanPeriod) -> str:
    start = week_start_from_key(_plan_week_key(period))
    end = start + timedelta(days=6)
    return f"{start.isoformat()} 至 {end.isoformat()}"


def remind_dispatch_needed(session: Session, period: CRMWeeklyPlanPeriod, *, now: Optional[datetime] = None) -> bool:
    """至少一名未提交应填人的提醒可运行时，才允许 tick 派发周期级提醒任务。"""
    now = as_utc(now) or utcnow()
    if now < as_utc(period.remind_at) or now >= as_utc(period.lock_at):
        return False
    if resolve_state(period, now) == PERIOD_STATUS_LOCKED:
        return False
    # 保留原 run_remind 每轮同步名单的行为，避免预检跳过导致窗口内新增成员收不到提醒
    period_key = period.period_key
    try:
        owners = ensure_owners(session, period, now=now)
    except Exception as exc:
        # 预检失败不能中断整轮 tick；交给独立提醒 worker 重试，后续报告任务继续派发
        session.rollback()
        logger.warning("weekly_plan remind predispatch ensure owners failed period=%s: %s", period_key, exc)
        return True
    if not owners:
        return False
    subs = {
        str(s.owner_id): s
        for s in session.exec(
            select(CRMWeeklyPlanSubmission).where(CRMWeeklyPlanSubmission.period_id == period.id)
        ).all()
    }
    logs = {
        row.idem_key: row
        for row in session.exec(
            select(CRMWeeklyPlanTaskLog).where(
                CRMWeeklyPlanTaskLog.period_key == period.period_key,
                CRMWeeklyPlanTaskLog.task_type == "remind",
            )
        ).all()
    }
    max_attempts = _max_attempts("SALES_WEEKLY_PLAN_REMIND_MAX_ATTEMPTS", 3)
    retry_interval = _push_retry_interval()
    for owner in owners:
        if not owner.in_roster or owner.excluded or not owner.has_account:
            continue
        sub = subs.get(str(owner.owner_id))
        if sub is not None and sub.status == SUBMISSION_STATUS_SUBMITTED:
            continue
        idem = f"remind:{period.period_key}:owner:{owner.owner_id}"
        log = logs.get(idem)
        settled = settle_exhausted_running_task(session, log, max_attempts=max_attempts, now=now)
        if settled is not None:
            log = settled
        if task_claim_action(
            log,
            max_attempts=max_attempts,
            now=now,
            min_retry_interval=retry_interval,
        ) == "run":
            return True
    return False


def run_remind(session: Session, period: CRMWeeklyPlanPeriod, *, now: Optional[datetime] = None) -> dict[str, Any]:
    """周六 09:00 扫描未提交应填人并发送提醒 IM；重试不越过 lock_at。"""
    now = as_utc(now) or utcnow()
    if now < as_utc(period.remind_at):
        return {"status": "skipped", "reason": "not_due"}
    if now >= as_utc(period.lock_at):
        return {"status": "skipped", "reason": "locked"}
    if resolve_state(period, now) == PERIOD_STATUS_LOCKED:
        return {"status": "skipped", "reason": "locked"}
    owners = ensure_owners(session, period, now=now)
    cfg = get_or_create_config(session)
    subs = {
        str(s.owner_id): s
        for s in session.exec(
            select(CRMWeeklyPlanSubmission).where(CRMWeeklyPlanSubmission.period_id == period.id)
        ).all()
    }
    sent = skipped = failed = 0
    max_attempts = _max_attempts("SALES_WEEKLY_PLAN_REMIND_MAX_ATTEMPTS", 3)
    retry_interval = _push_retry_interval()
    for owner in owners:
        # 未开通系统账号的人收不到 IM，不提醒，只在报告中单列
        if not owner.in_roster or owner.excluded or not owner.has_account:
            continue
        sub = subs.get(str(owner.owner_id))
        if sub is not None and sub.status == SUBMISSION_STATUS_SUBMITTED:
            continue
        idem = f"remind:{period.period_key}:owner:{owner.owner_id}"
        if not can_dispatch_task(
            session, idem_key=idem, max_attempts=max_attempts, now=now,
            min_retry_interval=retry_interval,
        ):
            skipped += 1
            continue
        recipients = _resolve_recipients(session, [owner.owner_id])
        if recipients is None:
            # 接收人依赖异常不是真实发送失败，不 claim、不计 attempt，等待下一轮
            skipped += 1
            continue
        row, action = _claim(
            session, period.period_key, "remind", owner.owner_id, idem,
            max_attempts=max_attempts,
            now=now,
            min_retry_interval=retry_interval,
        )
        if action != "run":
            skipped += 1
            continue
        # 发送前二次检查提交与排除状态，若已提交或已排除则跳过且标记任务完成
        session.refresh(owner)
        fresh_sub = session.exec(
            select(CRMWeeklyPlanSubmission).where(
                CRMWeeklyPlanSubmission.period_id == period.id,
                CRMWeeklyPlanSubmission.owner_id == owner.owner_id,
            )
        ).first()
        if owner.excluded or (fresh_sub is not None and fresh_sub.status == SUBMISSION_STATUS_SUBMITTED):
            finish_task(session, row, status="skipped", error="already submitted or excluded", now=now)
            skipped += 1
            continue
        try:
            url = build_sales_weekly_plan_url(period.period_key)
            deadline = _fmt_local(period.lock_at, cfg)
            text = (
                f"【周计划填写提醒】你还有周期 {period.period_key} 的周计划尚未提交"
                f"（计划周 {_plan_week_key(period)}：{_plan_week_range(period)}），"
                f"请于 {deadline} 前完成填写：[填写周计划]({url})"
            )
            from app.services.notification_scene_catalog import VARIANT_LINK_NOTICE, SCENE_WEEKLY_PLAN_REMIND
            ok, err = _send_scene_message(
                session,
                recipients,
                scene=SCENE_WEEKLY_PLAN_REMIND,
                variant=VARIANT_LINK_NOTICE,
                title="周计划填写提醒",
                markdown=text,
                entity_type="weekly_plan_owner",
                entity_id=f"{period.period_key}:{owner.owner_id}",
                trigger_key=idem,
            )
            finish_task(session, row, status="success" if ok else "failed", error=None if ok else err, now=now)
            if ok:
                sent += 1
            else:
                failed += 1
        except Exception as exc:
            finish_task(session, row, status="failed", error=str(exc), now=now)
            failed += 1
    return {"status": "done", "sent": sent, "skipped": skipped, "failed": failed}


def _claim(
    session: Session,
    period_key: str,
    task_type: str,
    target_id: str,
    idem: str,
    *,
    max_attempts: int,
    now: datetime,
    min_retry_interval: Optional[timedelta] = None,
):
    from app.services.crm_weekly_plan_service import claim_task

    return claim_task(
        session,
        period_key=period_key,
        task_type=task_type,
        target_id=target_id,
        idem_key=idem,
        max_attempts=max_attempts,
        now=now,
        min_retry_interval=min_retry_interval,
    )


def run_preview_report(
    session: Session,
    period: CRMWeeklyPlanPeriod,
    dept_scope: Mapping[str, str],
    *,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """生成单个部门的 preview 快照（独立任务/事务/重试）。"""
    from app.services.crm_weekly_plan_report_service import build_and_store_report

    now = as_utc(now) or utcnow()
    if now < as_utc(period.preview_report_at):
        return {"status": "skipped", "reason": "not_due"}
    dept_id = str(dept_scope.get("scope_id") or "")
    scope_name = str(dept_scope.get("scope_name") or dept_id)
    idem = f"preview_report:{period.period_key}:{REPORT_SCOPE_LEADER}:{dept_id}"
    row, action = _claim(session, period.period_key, "preview_report", dept_id, idem, max_attempts=3, now=now)
    if action != "run":
        return {"status": "skipped", "reason": "already_done_or_exhausted"}
    try:
        ensure_owners(session, period, now=now)
        result = build_and_store_report(
            session, period,
            scope_type=REPORT_SCOPE_LEADER,
            scope_id=dept_id,
            scope_name=scope_name,
            report_type=REPORT_TYPE_PREVIEW,
            now=now,
            allow_processing_rebuild=True,
        )
        ok = result.get("status") in ("published", "skipped")
        finish_task(session, row, status="success" if ok else "failed", error=None if ok else result.get("error"), now=now)
        return result
    except Exception as exc:
        finish_task(session, row, status="failed", error=str(exc), now=now)
        return {"status": "failed", "error": str(exc)}


def run_formal_report(
    session: Session,
    period: CRMWeeklyPlanPeriod,
    scope_type: str,
    scope_id: str,
    scope_name: str,
    *,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """生成正式版报告（单个部门或 CXO 根范围，独立任务/事务/重试）。"""
    from app.services.crm_weekly_plan_report_service import build_and_store_report

    now = as_utc(now) or utcnow()
    if now < as_utc(period.report_at):
        return {"status": "skipped", "reason": "not_due"}
    idem = f"report:{period.period_key}:{scope_type}:{scope_id}"
    row, action = _claim(session, period.period_key, "report", f"{scope_type}:{scope_id}", idem, max_attempts=3, now=now)
    if action != "run":
        return {"status": "skipped", "reason": "already_done_or_exhausted"}
    try:
        result = build_and_store_report(
            session, period,
            scope_type=scope_type,
            scope_id=scope_id,
            scope_name=scope_name,
            report_type=REPORT_TYPE_FORMAL,
            now=now,
            allow_processing_rebuild=True,
        )
        ok = result.get("status") in ("published", "skipped")
        finish_task(session, row, status="success" if ok else "failed", error=None if ok else result.get("error"), now=now)
        return result
    except Exception as exc:
        finish_task(session, row, status="failed", error=str(exc), now=now)
        return {"status": "failed", "error": str(exc)}


def _find_report(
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


def report_ready_for_push(
    session: Session,
    period_key: str,
    scope_type: str,
    scope_id: str,
    report_type: str,
) -> bool:
    """tick 只读检查报告发布状态，未发布时不派发 waiting 空任务。"""
    report = _find_report(session, period_key, scope_type, scope_id, report_type)
    return bool(report is not None and report.status == REPORT_STATUS_PUBLISHED)


def run_preview_push(
    session: Session,
    period: CRMWeeklyPlanPeriod,
    dept_scope: Mapping[str, str],
    *,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """周日 preview 单独推送负责人（同一负责人同部门只收一次）。"""
    now = as_utc(now) or utcnow()
    if now < as_utc(period.preview_push_at):
        return {"status": "skipped", "reason": "not_due"}
    dept_id = str(dept_scope.get("scope_id") or "")
    scope_name = str(dept_scope.get("scope_name") or dept_id)
    idem = f"preview_push:{period.period_key}:{REPORT_SCOPE_LEADER}:{dept_id}"
    report = _find_report(session, period.period_key, REPORT_SCOPE_LEADER, dept_id, REPORT_TYPE_PREVIEW)
    if report is None or report.status != REPORT_STATUS_PUBLISHED:
        # 报告未就绪不是 IM 推送失败：保留首次尝试机会，等待下一轮 tick
        return {"status": "waiting", "reason": "report_not_ready"}
    # 已完成 / 次数耗尽 / 冷却中的任务无需再解析接收人
    if not can_dispatch_push(session, idem, now=now):
        return {"status": "skipped", "reason": "already_done_or_exhausted"}
    try:
        leaders = resolve_dept_leaders(session, dept_id)
        recipients = _resolve_recipients(session, [leader["user_id"] for leader in leaders]) if leaders else []
    except Exception as exc:
        logger.warning("weekly_plan preview recipients resolve failed dept=%s period=%s: %s", dept_id, period.period_key, exc)
        return {"status": "waiting", "reason": "recipient_resolution_failed"}
    if recipients is None:
        return {"status": "waiting", "reason": "recipient_resolution_failed"}
    row, action = _claim(
        session, period.period_key, "preview_push", dept_id, idem,
        max_attempts=_max_attempts("SALES_WEEKLY_PLAN_PUSH_MAX_ATTEMPTS", 3),
        now=now,
        min_retry_interval=_push_retry_interval(),
    )
    if action != "run":
        return {"status": "skipped", "reason": "already_done_or_exhausted"}
    try:
        if not leaders:
            msg = "部门未找到负责人映射，无法推送 preview"
            logger.warning("weekly_plan preview push no leader dept=%s period=%s", dept_id, period.period_key)
            finish_task(session, row, status="failed", error=msg, now=now)
            return {"status": "no_recipients", "error": msg}
        metrics = report.metric_json or {}
        url = build_weekly_plan_report_url(
            period.period_key, report_type=REPORT_TYPE_PREVIEW, scope_type=REPORT_SCOPE_LEADER, scope_id=dept_id
        )
        text = (
            f"【周计划·预览】{scope_name} 下周计划（周期 {period.period_key}，"
            f"计划周 {_plan_week_key(period)}：{_plan_week_range(period)}）："
            f"已填 {metrics.get('submitted', 0)}/{metrics.get('expected', 0)} 人，[查看预览版]({url})"
        )
        from app.services.notification_scene_catalog import VARIANT_LINK_NOTICE, SCENE_WEEKLY_PLAN_REPORT
        ok, err = _send_scene_message(
            session,
            recipients,
            scene=SCENE_WEEKLY_PLAN_REPORT,
            variant=VARIANT_LINK_NOTICE,
            title=f"周计划预览｜{scope_name}",
            markdown=text,
            entity_type="weekly_plan_report",
            entity_id=f"{period.period_key}:preview:{REPORT_SCOPE_LEADER}:{dept_id}",
            trigger_key=idem,
        )
        finish_task(session, row, status="success" if ok else "failed", error=None if ok else err, now=now)
        return {"status": "sent" if ok else "failed", "error": None if ok else err}
    except Exception as exc:
        finish_task(session, row, status="failed", error=str(exc), now=now)
        return {"status": "failed", "error": str(exc)}


def _cxo_recipients(session: Session) -> Optional[list[dict[str, Any]]]:
    try:
        from app.services.company_today_highlights import resolve_company_highlight_recipients

        return list(resolve_company_highlight_recipients(session) or [])
    except Exception as exc:
        logger.warning("weekly_plan cxo recipients resolve failed: %s", exc)
        return None


def run_report_push(
    session: Session,
    period: CRMWeeklyPlanPeriod,
    scope_type: str,
    scope_id: str,
    scope_name: str,
    *,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """周一上午正式报告单独推送：负责人按部门、CXO 复用今日重点接收人。"""
    now = as_utc(now) or utcnow()
    if now < as_utc(period.report_push_at):
        return {"status": "skipped", "reason": "not_due"}
    idem = f"report_push:{period.period_key}:{scope_type}:{scope_id}"
    report = _find_report(session, period.period_key, scope_type, scope_id, REPORT_TYPE_FORMAL)
    if report is None or report.status != REPORT_STATUS_PUBLISHED:
        # 报告未就绪不是 IM 推送失败：保留首次尝试机会，等待下一轮 tick
        return {"status": "waiting", "reason": "report_not_ready"}
    # 已完成 / 次数耗尽 / 冷却中的任务无需再解析接收人
    if not can_dispatch_push(session, idem, now=now):
        return {"status": "skipped", "reason": "already_done_or_exhausted"}
    try:
        if scope_type == REPORT_SCOPE_CXO:
            recipients = _cxo_recipients(session)
        else:
            leaders = resolve_dept_leaders(session, scope_id)
            recipients = _resolve_recipients(session, [leader["user_id"] for leader in leaders]) if leaders else []
    except Exception as exc:
        logger.warning(
            "weekly_plan report recipients resolve failed scope=%s:%s period=%s: %s",
            scope_type, scope_id, period.period_key, exc,
        )
        return {"status": "waiting", "reason": "recipient_resolution_failed"}
    if recipients is None:
        return {"status": "waiting", "reason": "recipient_resolution_failed"}
    row, action = _claim(
        session, period.period_key, "report_push", f"{scope_type}:{scope_id}", idem,
        max_attempts=_max_attempts("SALES_WEEKLY_PLAN_PUSH_MAX_ATTEMPTS", 3),
        now=now,
        min_retry_interval=_push_retry_interval(),
    )
    if action != "run":
        return {"status": "skipped", "reason": "already_done_or_exhausted"}
    try:
        url = build_weekly_plan_report_url(
            period.period_key, report_type=REPORT_TYPE_FORMAL, scope_type=scope_type, scope_id=scope_id
        )
        metrics = report.metric_json or {}
        from app.services.notification_scene_catalog import VARIANT_LINK_NOTICE, SCENE_WEEKLY_PLAN_REPORT
        if scope_type == REPORT_SCOPE_CXO:
            text = (
                f"【周计划报告】组织周报（周期 {period.period_key}，"
                f"计划周 {_plan_week_key(period)}：{_plan_week_range(period)}），"
                f"已填 {metrics.get('submitted', 0)}/{metrics.get('expected', 0)} 人，[查看报告]({url})"
            )
            if not recipients:
                msg = "CXO 接收人名单为空，无法推送组织周报"
                logger.warning("weekly_plan cxo push no recipient period=%s", period.period_key)
                finish_task(session, row, status="failed", error=msg, now=now)
                return {"status": "no_recipients", "error": msg}
        else:
            if not leaders:
                msg = "部门未找到负责人映射，无法推送正式报告"
                logger.warning("weekly_plan report push no leader dept=%s period=%s", scope_id, period.period_key)
                finish_task(session, row, status="failed", error=msg, now=now)
                return {"status": "no_recipients", "error": msg}
            text = (
                f"【周计划报告】{scope_name}（周期 {period.period_key}，"
                f"计划周 {_plan_week_key(period)}：{_plan_week_range(period)}）："
                f"已填 {metrics.get('submitted', 0)}/{metrics.get('expected', 0)} 人，[查看报告]({url})"
            )
        ok, err = _send_scene_message(
            session,
            recipients,
            scene=SCENE_WEEKLY_PLAN_REPORT,
            variant=VARIANT_LINK_NOTICE,
            title=f"周计划报告｜{scope_name}",
            markdown=text,
            entity_type="weekly_plan_report",
            entity_id=f"{period.period_key}:formal:{scope_type}:{scope_id}",
            trigger_key=idem,
        )
        finish_task(session, row, status="success" if ok else "failed", error=None if ok else err, now=now)
        return {"status": "sent" if ok else "failed", "error": None if ok else err}
    except Exception as exc:
        finish_task(session, row, status="failed", error=str(exc), now=now)
        return {"status": "failed", "error": str(exc)}
