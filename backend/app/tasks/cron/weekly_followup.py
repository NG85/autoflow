import logging
from datetime import datetime
from celery.exceptions import SoftTimeLimitExceeded
from sqlmodel import Session, select

from app.core.config import settings
from app.core.db import engine
from app.celery import app
from app.services.oauth_service import oauth_client
from app.services.platform_notification_service import platform_notification_service
from app.services.crm_weekly_followup_service import crm_weekly_followup_service
from app.services.feishu_billing_facade import (
    BillingScenario,
    is_scenario_enabled,
)
from app.utils.date_utils import beijing_today_date

logger = logging.getLogger("app.tasks.cron_jobs")

from app.tasks.cron.common import (
    _check_billing_quota_for_task,
    _report_task_usage_once,
    _task_skipped_because_disabled,
)


@app.task(name="app.tasks.cron_jobs.generate_crm_weekly_followup_summary", 
    bind=True,
    max_retries=3,
    soft_time_limit=settings.CELERY_HEAVY_TASK_SOFT_TIME_LIMIT,
    time_limit=settings.CELERY_HEAVY_TASK_TIME_LIMIT,
)
def generate_crm_weekly_followup_summary(
    self,
    start_date_str=None,
    end_date_str=None,
    scopes: str = "all",
    week_range_mode: str = "completed",
    department_id: str | None = None,
):
    """
    生成“周跟进总结”（公司/团队整体描述 + 明细列表），用于后台页面展示与人工评论。
    周区间口径：周六到周五。

    Args:
        start_date_str: 开始日期 YYYY-MM-DD，不传则按 week_range_mode 计算
        end_date_str: 结束日期 YYYY-MM-DD，不传则按 week_range_mode 计算
        scopes: all | department | company（默认定时：周六部门、周六公司）
        week_range_mode: completed（上一完整周）| in_progress（当前周，week_end 不超过今天）
        department_id: 可选；指定时仅生成该部门（含子部门负责人跟进）的部门级总结
    """
    from app.services.crm_weekly_followup_service import (
        parse_weekly_followup_scopes,
        resolve_weekly_followup_week_range,
    )

    try:
        if not is_scenario_enabled(BillingScenario.CRM_WEEKLY_FOLLOWUP_SUMMARY):
            return _task_skipped_because_disabled("generate_crm_weekly_followup_summary")
        quota_ok, quota_msg = _check_billing_quota_for_task(
            "generate_crm_weekly_followup_summary",
            BillingScenario.CRM_WEEKLY_FOLLOWUP_SUMMARY,
        )
        if not quota_ok:
            return {"success": False, "message": quota_msg, "data": {}}

        try:
            active_scopes = parse_weekly_followup_scopes(scopes)
        except ValueError as e:
            logger.error(str(e))
            return {"success": False, "message": str(e), "data": {}}

        if week_range_mode not in ("completed", "in_progress"):
            return {
                "success": False,
                "message": f"无效的 week_range_mode: {week_range_mode!r}",
                "data": {},
            }

        target_department_id = (department_id or "").strip() or None
        if target_department_id and "company" in active_scopes and "department" not in active_scopes:
            return {
                "success": False,
                "message": "指定 department_id 时 scopes 不能仅为 company",
                "data": {},
            }

        # 计算日期范围
        if start_date_str and end_date_str:
            try:
                start_date = datetime.strptime(start_date_str, "%Y-%m-%d").date()
                end_date = datetime.strptime(end_date_str, "%Y-%m-%d").date()
                logger.info(
                    "开始执行CRM周跟进总结生成任务，日期范围: %s 到 %s，scopes=%s，department_id=%s",
                    start_date,
                    end_date,
                    sorted(active_scopes),
                    target_department_id or "",
                )
            except ValueError:
                logger.error(f"无效的日期格式: start_date={start_date_str}, end_date={end_date_str}")
                return {"success": False, "message": "无效的日期格式", "data": {}}
        else:
            today = beijing_today_date()
            start_date, end_date = resolve_weekly_followup_week_range(
                today, week_range_mode=week_range_mode  # type: ignore[arg-type]
            )
            logger.info(
                "开始执行CRM周跟进总结生成任务，week_range_mode=%s，日期: %s 到 %s，scopes=%s，department_id=%s",
                week_range_mode,
                start_date,
                end_date,
                sorted(active_scopes),
                target_department_id or "",
            )

        with Session(engine) as session:
            result = crm_weekly_followup_service.generate_weekly_followup(
                session=session,
                week_start=start_date,
                week_end=end_date,
                scopes=active_scopes,
                department_id=target_department_id,
            )
            entity_count = int(result.get("entity_count") or 0) if isinstance(result, dict) else 0
            bill_dept = "department" in active_scopes and entity_count > 0
            bill_company = (
                "company" in active_scopes
                and isinstance(result, dict)
                and bool(result.get("billable_company"))
            )
            if bill_dept or bill_company:
                billing_rows = (
                    result.get("billable_department_billing")
                    if isinstance(result, dict)
                    else None
                )
                if bill_dept and isinstance(billing_rows, list) and billing_rows:
                    for row in billing_rows:
                        if not isinstance(row, dict):
                            continue
                        dept_key = str(row.get("billing_key") or "").strip()
                        if not dept_key:
                            continue
                        # review_detail：与周报卡片 weekly_followup_page 一致，便于对账定位页面产出；幂等见 trace_key
                        ws, we = start_date.isoformat(), end_date.isoformat()
                        dept_nm = str(row.get("department_name") or "").strip()
                        from app.utils.push_page_urls import build_weekly_followup_summary_page_url

                        review_url = build_weekly_followup_summary_page_url(
                            week_start=ws,
                            week_end=we,
                            department_name=dept_nm or None,
                        )
                        _report_task_usage_once(
                            BillingScenario.CRM_WEEKLY_FOLLOWUP_SUMMARY,
                            f"weekly-followup-department:{start_date.isoformat()}:{end_date.isoformat()}:{dept_key}",
                            review_url,
                        )
                elif bill_dept:
                    billable_department_keys = (
                        [str(x) for x in (result.get("billable_department_keys") or [])]
                        if isinstance(result, dict)
                        else []
                    )
                    ws, we = start_date.isoformat(), end_date.isoformat()
                    from app.utils.push_page_urls import build_weekly_followup_summary_page_url

                    for dept_key in billable_department_keys:
                        review_url = build_weekly_followup_summary_page_url(
                            week_start=ws,
                            week_end=we,
                        )
                        _report_task_usage_once(
                            BillingScenario.CRM_WEEKLY_FOLLOWUP_SUMMARY,
                            f"weekly-followup-department:{start_date.isoformat()}:{end_date.isoformat()}:{dept_key}",
                            review_url,
                        )
                if bill_company:
                    from app.utils.push_page_urls import build_weekly_followup_summary_page_url

                    _report_task_usage_once(
                        BillingScenario.CRM_WEEKLY_FOLLOWUP_SUMMARY,
                        f"weekly-followup-company:{start_date.isoformat()}:{end_date.isoformat()}",
                        build_weekly_followup_summary_page_url(
                            week_start=start_date.isoformat(),
                            week_end=end_date.isoformat(),
                        ),
                    )
            else:
                logger.info(
                    "Skip weekly followup billing due to no entity data: week_start=%s week_end=%s",
                    start_date.isoformat(),
                    end_date.isoformat(),
                )
            return {"success": True, "message": "ok", "data": result}

    except (SoftTimeLimitExceeded, ValueError):
        logger.exception("CRM周跟进总结生成任务超时或参数错误，不自动重试")
        raise
    except Exception as e:
        logger.exception(f"CRM周跟进总结生成任务执行失败: {e}")
        raise self.retry(exc=e, countdown=300)


@app.task(name="app.tasks.cron_jobs.send_crm_weekly_followup_leader_engagement_report", bind=True, max_retries=3)
def send_crm_weekly_followup_leader_engagement_report(self, week_start_str: str | None = None, week_end_str: str | None = None):
    """
    周一早上 9 点统计上一周部门周跟进总结的 leader 行为：
    - 已阅
    - 已阅 + 评论
    - 未阅

    说明：
    - leader 基准名单来自 OAuth departments/leaders
    - 收件人复用公司周报收件人（permission=notification:weekly_report_company:receive）
    """
    try:
        from zoneinfo import ZoneInfo
        from app.models.crm_weekly_followup_summary import (
            CRMWeeklyFollowupSummary,
            REPORT_KIND_FOLLOWUP,
        )
        from app.models.crm_weekly_followup_leader_engagement import CRMWeeklyFollowupLeaderEngagement

        # 计算日期范围：默认上一周（周六~周五）
        if week_start_str and week_end_str:
            week_start = datetime.strptime(week_start_str, "%Y-%m-%d").date()
            week_end = datetime.strptime(week_end_str, "%Y-%m-%d").date()
        else:
            from app.services.crm_weekly_followup_service import resolve_weekly_followup_week_range

            today = beijing_today_date()
            week_start, week_end = resolve_weekly_followup_week_range(today, week_range_mode="completed")

        bj_now = datetime.now(ZoneInfo("Asia/Shanghai"))
        logger.info(
            "开始统计周跟进 leader 已阅/评论覆盖情况: week_start=%s, week_end=%s, now=%s",
            week_start,
            week_end,
            bj_now.isoformat(),
        )

        with Session(engine) as session:
            leaders_by_dept = oauth_client.get_departments_with_leaders()
            if not leaders_by_dept:
                logger.warning("OAuth departments/leaders 返回为空，跳过统计")
                return {"success": False, "message": "no leaders from oauth", "data": {}}

            leaders_grouped_by_first_level = oauth_client.get_departments_with_leaders(
                group_by_first_level_department=True
            )
            dept_to_first_level: dict[str, str] = {}
            for first_level_name, managers in (leaders_grouped_by_first_level or {}).items():
                if not managers or not isinstance(managers, list):
                    continue
                for m in managers:
                    if not isinstance(m, dict):
                        continue
                    dept_name = str(m.get("department") or "").strip()
                    if not dept_name:
                        continue
                    dept_to_first_level[dept_name] = str(first_level_name).strip() or dept_name

            dept_names = [str(k).strip() for k in leaders_by_dept.keys() if k and str(k).strip()]
            summaries = []
            if dept_names:
                summaries = session.exec(
                    select(CRMWeeklyFollowupSummary).where(
                        CRMWeeklyFollowupSummary.week_start == week_start,
                        CRMWeeklyFollowupSummary.week_end == week_end,
                        CRMWeeklyFollowupSummary.summary_type == "department",
                        CRMWeeklyFollowupSummary.department_name.in_(dept_names),
                        CRMWeeklyFollowupSummary.report_kind == REPORT_KIND_FOLLOWUP,
                    )
                ).all()
            # 若当周没有生成任何“部门周跟进总结”，则不推送
            if not summaries:
                logger.info(
                    "本周未生成任何部门周跟进总结，跳过 leader 已阅/评论统计推送: week_start=%s, week_end=%s",
                    week_start,
                    week_end,
                )
                return {"success": True, "message": "no weekly followup summaries, skipped", "data": {}}
            summary_by_dept = {(s.department_name or "").strip(): s for s in summaries if (s.department_name or "").strip()}
            summary_ids = [s.id for s in summaries if s and getattr(s, "id", None)]

            engagements = []
            if summary_ids:
                engagements = session.exec(
                    select(CRMWeeklyFollowupLeaderEngagement).where(
                        CRMWeeklyFollowupLeaderEngagement.summary_id.in_(summary_ids)
                    )
                ).all()
            engagement_by_key = {(e.summary_id, (e.leader_user_id or "").strip()): e for e in engagements}

            STATUS_NONE = 0
            STATUS_REVIEWED_ONLY = 1
            STATUS_REVIEWED_AND_COMMENTED = 2

            def _fmt_names(names: list[str]) -> str:
                xs = [x.strip() for x in names if x and x.strip()]
                if not xs:
                    return "无"
                return "、".join(xs)

            def _status_from_engagement(e: CRMWeeklyFollowupLeaderEngagement | None) -> int:
                if not e:
                    return STATUS_NONE
                reviewed_at = getattr(e, "reviewed_at", None)
                if reviewed_at is None:
                    return STATUS_NONE
                commented_at = getattr(e, "commented_at", None)
                if commented_at is not None:
                    return STATUS_REVIEWED_AND_COMMENTED
                return STATUS_REVIEWED_ONLY

            leader_name_by_id: dict[str, str] = {}
            leader_status_by_id: dict[str, int] = {}
            leader_status_by_first_level: dict[str, dict[str, int]] = {}

            for dept_name, summary in summary_by_dept.items():
                leaders = leaders_by_dept.get(dept_name) or []
                if not isinstance(leaders, list) or not leaders:
                    continue

                first_level_name = dept_to_first_level.get(dept_name) or dept_name
                group_map = leader_status_by_first_level.setdefault(first_level_name, {})

                for leader in leaders:
                    if not isinstance(leader, dict):
                        continue
                    leader_user_id = str(leader.get("userId") or "").strip()
                    if not leader_user_id:
                        continue
                    leader_name = str(leader.get("name") or "").strip() or leader_user_id

                    # keep a stable "best" display name
                    if leader_user_id not in leader_name_by_id or (
                        leader_name and leader_name != leader_user_id and len(leader_name) > len(leader_name_by_id[leader_user_id])
                    ):
                        leader_name_by_id[leader_user_id] = leader_name

                    st = _status_from_engagement(engagement_by_key.get((summary.id, leader_user_id)))
                    prev = leader_status_by_id.get(leader_user_id, STATUS_NONE)
                    if leader_user_id not in leader_status_by_id or st > prev:
                        leader_status_by_id[leader_user_id] = st

                    prev_g = group_map.get(leader_user_id, STATUS_NONE)
                    if leader_user_id not in group_map or st > prev_g:
                        group_map[leader_user_id] = st

            def _names_by_status(status_map: dict[str, int], target_status: int) -> list[str]:
                names = [
                    leader_name_by_id.get(uid, uid)
                    for uid, st in status_map.items()
                    if st == target_status
                ]
                return sorted(set(names))

            groups_with_leaders = {k: v for k, v in leader_status_by_first_level.items() if v}
            if len(groups_with_leaders) <= 1:
                reviewed_and_commented = _names_by_status(leader_status_by_id, STATUS_REVIEWED_AND_COMMENTED)
                reviewed_only = _names_by_status(leader_status_by_id, STATUS_REVIEWED_ONLY)
                not_reviewed = _names_by_status(leader_status_by_id, STATUS_NONE)

                message_text = (
                    "本周各销售团队主管对“商机跟进总结”的内容确认及管理动作情况统计如下：\n"
                    f"  - 点击确认周报且添加评论/任务：{_fmt_names(reviewed_and_commented)}\n"
                    f"  - 仅点击确认周报内容：{_fmt_names(reviewed_only)}\n"
                    f"  - 未点击确认周报内容：{_fmt_names(not_reviewed)}"
                )
            else:
                lines: list[str] = ["本周各销售团队主管对“商机跟进总结”的内容确认及管理动作情况统计如下："]
                for first_level_name in sorted(groups_with_leaders.keys()):
                    status_map = groups_with_leaders[first_level_name]
                    reviewed_and_commented = _names_by_status(status_map, STATUS_REVIEWED_AND_COMMENTED)
                    reviewed_only = _names_by_status(status_map, STATUS_REVIEWED_ONLY)
                    not_reviewed = _names_by_status(status_map, STATUS_NONE)
                    lines.extend(
                        [
                            f"  {first_level_name}",
                            f"    - 点击确认周报且添加评论/任务：{_fmt_names(reviewed_and_commented)}",
                            f"    - 仅点击确认周报内容：{_fmt_names(reviewed_only)}",
                            f"    - 未点击确认周报内容：{_fmt_names(not_reviewed)}",
                        ]
                    )
                message_text = "\n".join(lines)

            recipients = platform_notification_service.get_recipients_for_company_weekly_report(session)
            if not recipients:
                logger.warning("公司周跟进 leader 统计：未找到公司负责人收件人（复用公司周报收件人）")
                return {"success": False, "message": "no recipients", "data": {}}

            result = platform_notification_service.send_text_notification_to_recipients(
                recipients=recipients,
                message_text=message_text,
                notification_type="weekly followup leader engagement",
            )

            failed = result.get("failed_recipients") or []
            if failed:
                logger.error(
                    "发送周跟进统计通知失败: success_count=%s, recipients_count=%s, failed_recipients=%s",
                    result.get("success_count", 0),
                    result.get("recipients_count", 0),
                    failed,
                )

            return {"success": bool(result.get("success")), "message": result.get("message"), "data": result}

    except (SoftTimeLimitExceeded, ValueError):
        logger.exception("周跟进 leader 已阅/评论统计推送超时或参数错误，不自动重试")
        raise
    except Exception as e:
        logger.exception(f"周跟进 leader 已阅/评论统计推送失败: {e}")
        raise self.retry(exc=e, countdown=300)

