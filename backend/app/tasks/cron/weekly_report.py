import logging
from datetime import datetime
from celery.exceptions import SoftTimeLimitExceeded
from sqlmodel import Session, select
from typing import Any, Optional

from app.core.config import settings
from app.core.db import engine
from app.celery import app
from app.services.aldebaran_service import aldebaran_client
from app.services.crm_statistics_service import crm_statistics_service
from app.services.oauth_service import oauth_client
from app.services.platform_notification_service import platform_notification_service
from app.services.feishu_billing_facade import (
    BillingScenario,
    is_scenario_enabled,
)
from app.utils.date_utils import beijing_today_date

logger = logging.getLogger("app.tasks.cron_jobs")

from app.tasks.cron.common import (
    _check_billing_quota_for_task,
    _task_skipped_because_disabled,
)


@app.task(name="app.tasks.cron_jobs.generate_crm_weekly_report", 
    bind=True,
    max_retries=3,
    soft_time_limit=settings.CELERY_HEAVY_TASK_SOFT_TIME_LIMIT,
    time_limit=settings.CELERY_HEAVY_TASK_TIME_LIMIT,
)
def generate_crm_weekly_report(self, start_date_str=None, end_date_str=None, report_type=None):
    """
    生成CRM周报数据并推送给团队leader
    每周日上午11点执行，处理上一完整周六~周五的销售周报数据
    
    Args:
        start_date_str: 开始日期字符串，格式YYYY-MM-DD，不传则默认为上周六
        end_date_str: 结束日期字符串，格式YYYY-MM-DD，不传则默认为本周五
    
    工作流程：
    1. 计算上一完整周六~周五的日期范围
    2. 调用 Aldebaran 周报接口获取周报内容（公司周报：department=null；部门周报：department=部门名）
    3. 推送部门周报飞书卡片给各部门负责人
    4. 推送公司周报给管理团队
    """
    try:
        if not is_scenario_enabled(BillingScenario.CRM_TEAM_WEEKLY_REPORT):
            return _task_skipped_because_disabled("generate_crm_weekly_report")
        quota_ok, quota_msg = _check_billing_quota_for_task(
            "generate_crm_weekly_report",
            BillingScenario.CRM_TEAM_WEEKLY_REPORT,
        )
        if not quota_ok:
            return {"success": False, "message": quota_msg, "data": {}}
        
        # 计算上周的日期范围
        if start_date_str and end_date_str:
            try:
                start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
                end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
                logger.info(f"开始执行CRM周报数据生成任务，日期范围: {start_date} 到 {end_date}")
            except ValueError:
                logger.error(f"无效的日期格式: start_date={start_date_str}, end_date={end_date_str}")
                return {
                    "success": False,
                    "message": "无效的日期格式",
                    "data": {}
                }
        else:
            from app.services.crm_weekly_followup_service import resolve_weekly_followup_week_range

            today = beijing_today_date()
            start_date, end_date = resolve_weekly_followup_week_range(today, week_range_mode="completed")
            logger.info(f"开始执行CRM周报数据生成任务，默认处理上周六到本周五: {start_date} 到 {end_date}")

        # 周报接口的 year/week：按周六~周五口径，使用周五所在 ISO 周
        iso_year, iso_week, _ = end_date.isocalendar()
        report_year = int(iso_year)
        report_week_of_year = int(iso_week)
        
        with Session(engine) as session:
            # 从接口获取周报数据（公司 + 各部门），不再自行查询数据库做汇总统计
            department_reports: list[dict[str, Any]] = []
            company_weekly_report: Optional[dict[str, Any]] = None
            dept_report_fetch_failures: list[dict[str, str]] = []
            dept_weekly_report_send_failures: list[dict[str, str]] = []
            company_weekly_report_send_failure: Optional[str] = None
            from app.models.crm_weekly_followup_summary import (
                CRMWeeklyFollowupSummary,
                REPORT_KIND_FOLLOWUP,
            )

            def _join_names(val: Any) -> str:
                if val is None:
                    return ""
                if isinstance(val, list):
                    return "|".join([str(x) for x in val if x is not None and str(x) != ""])
                return str(val)

            def _to_float(v: Any, default: float = 0.0) -> float:
                try:
                    if v is None:
                        return float(default)
                    return float(v)
                except Exception:
                    return float(default)

            def _fmt_rate(v: Any) -> str:
                """rate 字段拼接 %（接口返回已是百分数，如 72.8）。"""
                x = _to_float(v, 0.0)
                s = f"{x:.2f}".rstrip("0").rstrip(".")
                return f"{s}%"

            def _fmt_amount_yuan_to_wanyuan(v: Any) -> str:
                """amount 字段：元 -> 万元，并拼接 '万元' 后缀。"""
                x = _to_float(v, 0.0) / 10000.0
                s = f"{x:.2f}".rstrip("0").rstrip(".")
                return f"{s}万元"

            def _fmt_change(v: Any, direction: Any) -> str:
                """change 字段：根据 direction=increase/decrease 拼接 +/- 前缀。"""
                x = abs(_to_float(v, 0.0))
                s = f"{x:.2f}".rstrip("0").rstrip(".")
                if direction == "increase" or direction == "no_change":
                    return f"+{s}"
                if direction == "decrease":
                    return f"-{s}"
                return s

            def _fmt_rate_change(v: Any, direction: Any) -> str:
                """rate_change 字段：在变化值后拼接 '%'。"""
                return f"{_fmt_change(v, direction)}%"

            def _fmt_amount_change_yuan_to_wanyuan(v: Any, direction: Any) -> str:
                """金额变化字段：元 -> 万元（固定两位小数），并拼接 +/- 前缀 + '万元' 后缀。"""
                x = abs(_to_float(v, 0.0)) / 10000.0
                s = f"{x:.2f}"  # 固定保留两位小数
                if direction == "increase" or direction == "no_change":
                    return f"+{s}万元"
                if direction == "decrease":
                    return f"-{s}万元"
                return f"{s}万元"

            def _rebuild_weekly_report_for_template(raw: Any, department: Optional[str]) -> dict[str, Any]:
                """
                将周报接口返回结构重组为模板变量结构
                """
                if not isinstance(raw, dict):
                    # 极端兜底：返回空结构
                    return _build_empty_department_weekly_report(department or "")

                # performance_overview
                perf_overview = raw.get("performance_overview") if isinstance(raw.get("performance_overview"), dict) else {}
                quarterly = perf_overview.get("quarterly_achievement") if isinstance(perf_overview.get("quarterly_achievement"), dict) else {}
                weekly_deals = perf_overview.get("weekly_closed_deals") if isinstance(perf_overview.get("weekly_closed_deals"), dict) else {}
                weekly_summary = weekly_deals.get("summary") if isinstance(weekly_deals.get("summary"), dict) else {}
                deals_formatted_raw = weekly_deals.get("deals_formatted")
                # deals_formatted: 接口返回 list[str]；模板侧需要文本（按行展示）
                if isinstance(deals_formatted_raw, list):
                    deals_formatted = "\n".join([str(x) for x in deals_formatted_raw if x is not None and str(x).strip()])
                else:
                    deals_formatted = str(deals_formatted_raw or "").strip()

                # performance_forecast
                perf_forecast = raw.get("performance_forecast") if isinstance(raw.get("performance_forecast"), dict) else {}
                forecast_metrics = perf_forecast.get("forecast_metrics") if isinstance(perf_forecast.get("forecast_metrics"), dict) else {}
                closed = forecast_metrics.get("closed") if isinstance(forecast_metrics.get("closed"), dict) else {}
                commit = forecast_metrics.get("commit") if isinstance(forecast_metrics.get("commit"), dict) else {}
                upside = forecast_metrics.get("upside") if isinstance(forecast_metrics.get("upside"), dict) else {}

                # opportunity_progress
                opp = raw.get("opportunity_progress") if isinstance(raw.get("opportunity_progress"), dict) else {}
                stage_changes = opp.get("stage_changes") if isinstance(opp.get("stage_changes"), dict) else {}
                stage_progress_details_raw = stage_changes.get("stage_progress_details")

                stage_progress_details: list[dict[str, Any]] = []
                if isinstance(stage_progress_details_raw, list) and stage_progress_details_raw:
                    for item in stage_progress_details_raw:
                        if not isinstance(item, dict):
                            continue
                        if item.get("stage_name"):
                            stage_progress_details.append(
                                {
                                    "stage_name": str(item.get("stage_name", "") or ""),
                                    "companies_count": str(item.get("companies_count", 0) or 0),
                                    "opportunities_count": str(item.get("opportunities_count", 0) or 0),
                                }
                            )
                # 只保留有效的阶段推进记录；若无有效记录，则保持空数组

                # sales_process_evaluation
                spe = raw.get("sales_process_evaluation") if isinstance(raw.get("sales_process_evaluation"), dict) else {}
                task_stats = spe.get("task_statistics") if isinstance(spe.get("task_statistics"), dict) else {}
                task_summary = task_stats.get("summary") if isinstance(task_stats.get("summary"), dict) else {}
                overdue = task_stats.get("overdue_tasks") if isinstance(task_stats.get("overdue_tasks"), dict) else {}
                process_eval = spe.get("process_evaluation") if isinstance(spe.get("process_evaluation"), dict) else {}
                sales_quadrants = process_eval.get("sales_quadrants") if isinstance(process_eval.get("sales_quadrants"), dict) else {}
                distribution_insight_raw = process_eval.get("distribution_insight")
                distribution_insight = str(distribution_insight_raw or "").strip()

                resolved_department = department or ""

                return {
                    "performance_overview": [
                        {
                            "achievement_amount": _fmt_amount_yuan_to_wanyuan(quarterly.get("achievement_amount", 0.0)),
                            "completion_rate": _fmt_rate(quarterly.get("completion_rate", 0.0)),
                            "new_closed_amount": _fmt_amount_yuan_to_wanyuan(weekly_summary.get("new_closed_amount", 0.0)),
                            "customers_count": str(weekly_summary.get("customers_count", 0) or 0),
                            "opportunities_count": str(weekly_summary.get("opportunities_count", 0) or 0),
                            # deals_formatted 是已经处理好的字符串，可以直接使用
                            "deals_formatted": deals_formatted,
                        }
                    ],
                    "performance_forecast": [
                        {
                            "forecast_insight": str(perf_forecast.get("forecast_insight", "") or ""),
                            "closed_amount": _fmt_amount_yuan_to_wanyuan(closed.get("amount", 0.0)),
                            "closed_weekly_change": _fmt_amount_change_yuan_to_wanyuan(closed.get("weekly_change", 0.0), closed.get("weekly_change_direction")),
                            "commit_amount": _fmt_amount_yuan_to_wanyuan(commit.get("amount", 0.0)),
                            "commit_weekly_change": _fmt_amount_change_yuan_to_wanyuan(commit.get("weekly_change", 0.0), commit.get("weekly_change_direction")),
                            "upside_amount": _fmt_amount_yuan_to_wanyuan(upside.get("amount", 0.0)),
                            "upside_weekly_change": _fmt_amount_change_yuan_to_wanyuan(upside.get("weekly_change", 0.0), upside.get("weekly_change_direction")),
                        }
                    ],
                    "opportunity_progress": [
                        {
                            "weekly_new_opportunities_count": str(stage_changes.get("weekly_new_opportunities_count", 0) or 0),
                            "total_opportunities_in_progress": str(stage_changes.get("total_opportunities_in_progress", 0) or 0),
                        }
                    ],
                    "stage_progress_details": stage_progress_details,
                    "sales_process_evaluation": [
                        {
                            "total_tasks": str(task_summary.get("total_tasks", 0) or 0),
                            "completed_tasks": str(task_summary.get("completed_tasks", 0) or 0),
                            "uncompleted_tasks": str(task_summary.get("uncompleted_tasks", 0) or 0),
                            "cancelled_tasks": str(task_summary.get("cancelled_tasks", 0) or 0),
                            "completion_rate": _fmt_rate(task_summary.get("completion_rate", 0.0)),
                            "completion_rate_change": _fmt_rate_change(
                                task_summary.get("completion_rate_change", 0.0),
                                task_summary.get("completion_rate_change_direction"),
                            ),
                            "overdue_tasks_count": str(overdue.get("count", 0) or 0),
                            "overdue_tasks_affected_customers_count": str(overdue.get("affected_customers_count", 0) or 0),
                            "overdue_tasks_overview": str(overdue.get("overview", "") or ""),
                        }
                    ],
                    "sales_quadrants": [
                        {
                            "behavior_hh": _join_names(sales_quadrants.get("behavior_hh")),
                            "behavior_hl": _join_names(sales_quadrants.get("behavior_hl")),
                            "behavior_lh": _join_names(sales_quadrants.get("behavior_lh")),
                            "behavior_ll": _join_names(sales_quadrants.get("behavior_ll")),
                        }
                    ],
                    "distribution_insight": distribution_insight,
                    "department_name": resolved_department,
                    "start_date": start_date,
                    "end_date": end_date,
                    "has_data": crm_statistics_service.weekly_report_has_data(raw),
                }

            def _build_empty_department_weekly_report(department: str) -> dict[str, Any]:
                """构造空周报（接口无数据/失败时兜底），用于仍然推送给部门负责人。"""
                return {
                    # 下面字段保持与模板变量结构一致，便于模板渲染
                    "performance_overview": [
                        {
                            "achievement_amount": _fmt_amount_yuan_to_wanyuan(0.0),
                            "completion_rate": _fmt_rate(0.0),
                            "new_closed_amount": _fmt_amount_yuan_to_wanyuan(0.0),
                            "customers_count": "0",
                            "opportunities_count": "0",
                            "deals_formatted": ""
                        }
                    ],
                    "performance_forecast": [
                        {
                            "forecast_insight": "",
                            "closed_amount": _fmt_amount_yuan_to_wanyuan(0.0),
                            "closed_weekly_change": _fmt_amount_change_yuan_to_wanyuan(0.0, "increase"),
                            "commit_amount": _fmt_amount_yuan_to_wanyuan(0.0),
                            "commit_weekly_change": _fmt_amount_change_yuan_to_wanyuan(0.0, "increase"),
                            "upside_amount": _fmt_amount_yuan_to_wanyuan(0.0),
                            "upside_weekly_change": _fmt_amount_change_yuan_to_wanyuan(0.0, "increase")
                        }
                    ],
                    "opportunity_progress": [
                        {
                            "weekly_new_opportunities_count": "0",
                            "total_opportunities_in_progress": "0"
                        }
                    ],
                    "stage_progress_details": [],
                    "sales_process_evaluation": [
                        {
                            "total_tasks": "0",
                            "completed_tasks": "0",
                            "uncompleted_tasks": "0",
                            "cancelled_tasks": "0",
                            "completion_rate": _fmt_rate(0.0),
                            "completion_rate_change": _fmt_rate_change(0.0, "increase"),
                            "overdue_tasks_count": "0",
                            "overdue_tasks_affected_customers_count": "0",
                            "overdue_tasks_overview": ""
                        }
                    ],
                    "sales_quadrants": [
                        {
                            "behavior_hh": "",
                            "behavior_hl": "",
                            "behavior_lh": "",
                            "behavior_ll": ""
                        }
                    ],
                    "distribution_insight": "",
                    # 推送/模板常用的顶层兜底字段
                    "department_name": department,
                    "start_date": start_date,
                    "end_date": end_date,
                    "has_data": False,
                }

            # 1) 部门 & 负责人：参照日报逻辑，优先从 OAuth 服务获取（可覆盖“无数据部门也推送”）
            departments_with_managers = oauth_client.get_departments_with_leaders()

            # OAuth 异常兜底：回退到本地 profile 的部门负责人集合（至少不影响线上推送）
            if not departments_with_managers:
                from app.repositories.user_profile import user_profile_repo
                dept_managers = user_profile_repo.get_all_departments_with_managers(session)
                departments_with_managers = {}
                for dept_name, manager in dept_managers.items():
                    if dept_name and manager is not None:
                        open_id = getattr(manager.oauth_user, "open_id", None)
                        platform = getattr(manager.oauth_user, "provider", None)
                        if open_id and platform:
                            departments_with_managers[dept_name] = [{
                                "open_id": open_id,
                                "name": manager.name or manager.direct_manager_name or "",
                                "type": "department_manager",
                                "department": dept_name,
                                "receive_id_type": "open_id",
                                "platform": platform,
                            }]

            # 配置了 department_review 群的部门（无论有没有负责人都要推送到群）
            department_names_with_review_group = platform_notification_service.get_department_names_with_review_group(
                db_session=session
            )
            dept_names = sorted(
                set(departments_with_managers.keys()) | set(department_names_with_review_group)
            )

            # 预取周跟进总结的 summary_content（避免每个部门单独查库）
            dept_weekly_followup_summary_by_dept: dict[str, str] = {}
            if dept_names:
                dept_summaries = session.exec(
                    select(CRMWeeklyFollowupSummary).where(
                        CRMWeeklyFollowupSummary.week_start == start_date,
                        CRMWeeklyFollowupSummary.week_end == end_date,
                        CRMWeeklyFollowupSummary.summary_type == "department",
                        CRMWeeklyFollowupSummary.department_name.in_(dept_names),
                        CRMWeeklyFollowupSummary.report_kind == REPORT_KIND_FOLLOWUP,
                    )
                ).all()
                dept_weekly_followup_summary_by_dept = {
                    (s.department_name or ""): (s.summary_content or "") for s in dept_summaries
                }

            company_weekly_followup_summary: str = ""
            company_summary = session.exec(
                select(CRMWeeklyFollowupSummary).where(
                    CRMWeeklyFollowupSummary.week_start == start_date,
                    CRMWeeklyFollowupSummary.week_end == end_date,
                    CRMWeeklyFollowupSummary.summary_type == "company",
                    CRMWeeklyFollowupSummary.department_name == "",
                    CRMWeeklyFollowupSummary.report_kind == REPORT_KIND_FOLLOWUP,
                )
            ).first()
            if company_summary:
                company_weekly_followup_summary = company_summary.summary_content or ""

            # 2) 逐部门获取周报：即使接口失败/无数据，也要推送空周报（有负责人或配置了 review 群的部门均处理）
            from app.utils.push_page_urls import (
                build_task_list_page_url,
                build_weekly_followup_summary_page_url,
            )

            if not report_type or report_type == "department":
                for department_name in dept_names:
                    try:
                        dept_report = aldebaran_client.fetch_weekly_report(
                            report_year=report_year,
                            report_week_of_year=report_week_of_year,
                            department_name=department_name,
                        )
                    except Exception as e:
                        dept_report_fetch_failures.append({
                            "department_name": str(department_name),
                            "error": str(e),
                        })
                        dept_report = _build_empty_department_weekly_report(department_name)
                    else:
                        # 接口返回后重组结构以适配模板；计费看 metadata.has_data
                        dept_report = _rebuild_weekly_report_for_template(dept_report, department_name)

                    # 补齐卡片模板用的超链接变量（URL）
                    report_info_1 = crm_statistics_service._get_weekly_report_info(session, "review1s", end_date, department_name)
                    report_info_5 = crm_statistics_service._get_weekly_report_info(session, "review5", end_date, department_name)
                    dept_report["weekly_review_1_page"] = (
                        crm_statistics_service._get_weekly_report_url(report_info_1["execution_id"], "review1s")
                        if report_info_1 and report_info_1.get("execution_id")
                        else f"{settings.REVIEW_REPORT_HOST}"
                    )
                    dept_report["weekly_review_5_page"] = (
                        crm_statistics_service._get_weekly_report_url(report_info_5["execution_id"], "review5")
                        if report_info_5 and report_info_5.get("execution_id")
                        else f"{settings.REVIEW_REPORT_HOST}"
                    )
                    dept_report["weekly_tasks_page"] = build_task_list_page_url(
                        department_name=department_name,
                        due_date__gte=start_date.isoformat(),
                        due_date__lte=end_date.isoformat(),
                    )
                    dept_report["weekly_followup_page"] = build_weekly_followup_summary_page_url(
                        week_start=start_date.isoformat(),
                        week_end=end_date.isoformat(),
                        department_name=department_name,
                    )
                    dept_report["weekly_followup_summary"] = dept_weekly_followup_summary_by_dept.get(department_name, "")

                    department_reports.append(dept_report)

            # 3) 公司周报：仍按接口获取（若失败则跳过公司推送）
            if not report_type or report_type == "company":
                try:
                    company_weekly_report = aldebaran_client.fetch_weekly_report(
                        report_year=report_year,
                        report_week_of_year=report_week_of_year,
                        department_name=None,
                    )
                    company_weekly_report = _rebuild_weekly_report_for_template(company_weekly_report, None)

                    report_info_1 = crm_statistics_service._get_weekly_report_info(session, "review1", end_date, None)
                    report_info_5 = crm_statistics_service._get_weekly_report_info(session, "review5", end_date, None)
                    company_weekly_report["weekly_review_1_page"] = (
                        crm_statistics_service._get_weekly_report_url(report_info_1["execution_id"], "review1")
                        if report_info_1 and report_info_1.get("execution_id")
                        else f"{settings.REVIEW_REPORT_HOST}"
                    )
                    company_weekly_report["weekly_review_5_page"] = (
                        crm_statistics_service._get_weekly_report_url(report_info_5["execution_id"], "review5")
                        if report_info_5 and report_info_5.get("execution_id")
                        else f"{settings.REVIEW_REPORT_HOST}"
                    )
                    company_weekly_report["weekly_tasks_page"] = build_task_list_page_url(
                        due_date__gte=start_date.isoformat(),
                        due_date__lte=end_date.isoformat(),
                    )
                    company_weekly_report["weekly_followup_page"] = build_weekly_followup_summary_page_url(
                        week_start=start_date.isoformat(),
                        week_end=end_date.isoformat(),
                    )
                    company_weekly_report["weekly_followup_summary"] = company_weekly_followup_summary
                except Exception as e:
                    logger.error(f"获取公司周报失败: err={e}")

            if not department_reports and not company_weekly_report:
                logger.warning(
                    "未获取到任何周报数据（也没有可推送部门负责人）: %s 到 %s (report_year=%s, report_week=%s)",
                    start_date,
                    end_date,
                    report_year,
                    report_week_of_year,
                )
                return {"success": False, "message": "未获取到任何部门负责人或周报数据", "data": {}}

            logger.info(
                "周报接口数据获取完成: 部门周报=%s 个，公司周报=%s",
                len(department_reports),
                bool(company_weekly_report),
            )
            if dept_report_fetch_failures:
                # 避免按部门刷屏：仅汇总一次（展示前若干个部门名）
                failed_depts = [x.get("department_name", "") for x in dept_report_fetch_failures if x.get("department_name")]
                logger.warning(
                    "获取部门周报失败，已改为推送空周报: 失败=%s 个，department=%s",
                    len(dept_report_fetch_failures),
                    "|".join(failed_depts[:10]),
                )
            company_report_generated = bool(company_weekly_report)
            
            # 如果启用了飞书推送，发送周报通知
            if settings.CRM_WEEKLY_REPORT_FEISHU_ENABLED:
                department_success_count = 0
                department_failed_count = 0
                department_skipped_no_recipients_count = 0
                company_success = False
                company_attempted = False
                company_skipped_no_recipients = False
                
                if not report_type or report_type == 'department':
                    # 发送部门周报通知
                    for department_report in department_reports:
                        # 先取出部门名，确保异常分支也能记录定位信息
                        dept_name = department_report.get("department_name")
                        try:
                            # recipients：优先使用 OAuth 返回的负责人列表（无数据部门也能推送）
                            recipients = departments_with_managers.get(dept_name) if dept_name else None
                            # 发送部门周报通知给部门负责人
                            result = platform_notification_service.send_weekly_report_notification(
                                db_session=session,
                                department_report_data=department_report,
                                recipients=recipients,
                            )
                            
                            if result["success"]:
                                department_success_count += 1
                                logger.info(
                                    f"成功发送 {department_report.get('department_name', '未知部门')} 周报通知，"
                                    f"推送成功 {result['success_count']}/{result['recipients_count']} 次"
                                )
                                if crm_statistics_service.weekly_report_should_bill(
                                    result, department_report
                                ):
                                    from app.services.notification_scene_catalog import (
                                        SCENE_DEPARTMENT_WEEKLY,
                                        VARIANT_KPI_CARD,
                                    )
                                    from app.services.notification_stages import bill_context

                                    dept_trace = f"weekly-department:{end_date.isoformat()}:{dept_name}"
                                    bill_context(
                                        SCENE_DEPARTMENT_WEEKLY,
                                        VARIANT_KPI_CARD,
                                        review_detail=department_report.get("weekly_review_1_page")
                                        or settings.REVIEW_REPORT_HOST,
                                        log_context=f"trace_key={dept_trace}",
                                        end_date=end_date.isoformat(),
                                        department=dept_name,
                                    )
                                elif not crm_statistics_service.weekly_report_has_data(
                                    department_report
                                ):
                                    logger.info(
                                        "Skip weekly department billing because has_data is false: department=%s end_date=%s",
                                        dept_name,
                                        end_date.isoformat(),
                                    )
                                else:
                                    logger.info(
                                        "Skip weekly department billing because card was not delivered: "
                                        "department=%s end_date=%s reason=%s",
                                        dept_name,
                                        end_date.isoformat(),
                                        result.get("skip_reason"),
                                    )
                            else:
                                msg = str(result.get("message", ""))
                                # 运维告警规则会排除 "No recipients found for"（属于可预期的无收件人场景，避免误报）
                                if "No recipients found for" in msg:
                                    department_skipped_no_recipients_count += 1
                                else:
                                    department_failed_count += 1
                                    dept_weekly_report_send_failures.append({
                                        "department_name": str(dept_name or "未知部门"),
                                        "error": msg,
                                    })
                                
                        except Exception as e:
                            department_failed_count += 1
                            dept_weekly_report_send_failures.append({
                                "department_name": str(dept_name or "未知部门"),
                                "error": str(e),
                            })
                            logger.exception(f"发送部门周报通知时出错: department={dept_name}, err={e}")
                
                if not report_type or report_type == 'company':
                    # 发送公司周报通知
                    if company_weekly_report:
                        try:
                            company_attempted = True
                            company_result = platform_notification_service.send_company_weekly_report_notification(
                                db_session=session,
                                company_weekly_report_data=company_weekly_report
                            )
                            
                            if company_result["success"]:
                                company_success = True
                                logger.info(
                                    f"成功发送公司周报通知，"
                                    f"推送成功 {company_result['success_count']}/{company_result['recipients_count']} 次"
                                )
                                if crm_statistics_service.weekly_report_should_bill(
                                    company_result, company_weekly_report
                                ):
                                    from app.services.notification_scene_catalog import (
                                        SCENE_COMPANY_WEEKLY,
                                        VARIANT_KPI_CARD,
                                    )
                                    from app.services.notification_stages import (
                                        bill_context,
                                        billing_trace_key,
                                    )

                                    week_trace = billing_trace_key(
                                        SCENE_COMPANY_WEEKLY,
                                        VARIANT_KPI_CARD,
                                        end_date=end_date.isoformat(),
                                    )
                                    bill_context(
                                        SCENE_COMPANY_WEEKLY,
                                        VARIANT_KPI_CARD,
                                        review_detail=company_weekly_report.get("weekly_review_1_page")
                                        or settings.REVIEW_REPORT_HOST,
                                        log_context=f"trace_key={week_trace}",
                                        end_date=end_date.isoformat(),
                                    )
                                elif not crm_statistics_service.weekly_report_has_data(
                                    company_weekly_report
                                ):
                                    logger.info(
                                        "Skip weekly company billing because has_data is false: end_date=%s",
                                        end_date.isoformat(),
                                    )
                                else:
                                    logger.info(
                                        "Skip weekly company billing because card was not delivered: "
                                        "end_date=%s reason=%s",
                                        end_date.isoformat(),
                                        company_result.get("skip_reason"),
                                    )
                            else:
                                msg = str(company_result.get("message", ""))
                                if "No recipients found for" in msg:
                                    company_skipped_no_recipients = True
                                else:
                                    company_weekly_report_send_failure = msg
                                
                        except Exception as e:
                            company_attempted = True
                            company_weekly_report_send_failure = str(e)
                            logger.exception(f"发送公司周报通知时出错: {str(e)}")
                    else:
                        logger.warning(f"{start_date} 到 {end_date} 没有找到任何公司周报数据，跳过公司周报推送")
                
                if dept_weekly_report_send_failures:
                    failed_depts = [x.get("department_name", "") for x in dept_weekly_report_send_failures if x.get("department_name")]
                    logger.warning(
                        "部门周报通知发送失败汇总: 失败=%s 个，department=%s",
                        len(dept_weekly_report_send_failures),
                        "|".join(failed_depts[:10]),
                    )
                if company_weekly_report_send_failure:
                    logger.warning("公司周报通知发送失败: %s", company_weekly_report_send_failure)

                if company_skipped_no_recipients:
                    company_status = "跳过(无收件人)"
                elif company_attempted:
                    company_status = "成功" if company_success else "失败"
                else:
                    company_status = "未推送"
                summary_msg = (
                    f"CRM周报飞书通知发送完成: 部门周报成功 {department_success_count} 个，失败 {department_failed_count} 个，"
                    f"公司周报推送{company_status}"
                )
                if department_skipped_no_recipients_count > 0:
                    summary_msg += f"，无收件人跳过 {department_skipped_no_recipients_count} 个部门"
                if department_failed_count > 0 or (company_attempted and not company_success and not company_skipped_no_recipients):
                    logger.warning(summary_msg)
                else:
                    logger.info(summary_msg)

                return {
                    "success": True,
                    "start_date": start_date.isoformat(),
                    "end_date": end_date.isoformat(),
                    "department_count": len(department_reports),
                    "company_report_generated": company_report_generated,
                    "report_year": report_year,
                    "report_week_of_year": report_week_of_year,
                    "feishu_enabled": True,
                    "department_success_count": department_success_count,
                    "department_failed_count": department_failed_count,
                    "company_notification_success": company_success,
                    "message": f"成功处理了 {len(department_reports)} 个部门的周报数据，{'生成并推送' if company_success else '生成'}公司周报，飞书推送: 部门周报成功 {department_success_count} 个，失败 {department_failed_count} 个"
                }
            else:
                logger.info("飞书推送已禁用，仅生成周报数据")
                return {
                    "success": True,
                    "start_date": start_date.isoformat(),
                    "end_date": end_date.isoformat(),
                    "department_count": len(department_reports),
                    "company_report_generated": company_report_generated,
                    "report_year": report_year,
                    "report_week_of_year": report_week_of_year,
                    "feishu_enabled": False,
                    "message": f"成功处理了 {len(department_reports)} 个部门的周报数据，{'生成' if company_report_generated else '未生成'}公司周报数据，飞书推送已禁用"
                }
                
    except (SoftTimeLimitExceeded, ValueError):
        logger.exception("CRM周报数据生成任务超时或参数错误，不自动重试")
        raise
    except Exception as e:
        logger.exception(f"CRM周报数据生成任务执行失败: {e}")
        # 使用Celery的重试机制
        raise self.retry(exc=e, countdown=300)  # 5分钟后重试

