import logging
from datetime import datetime, timedelta
from enum import Enum
from sqlmodel import Session, select
import pytz
from typing import Any, Optional

from app.core.config import settings, WritebackMode
from app.core.db import engine
from app.celery import app
from app.models import DataSource, DataSourceType
from app.repositories import knowledge_base_repo
from app.services.aldebaran_service import aldebaran_client
from app.services.crm_statistics_service import crm_statistics_service
from app.services.oauth_service import oauth_client
from app.services.platform_notification_service import platform_notification_service
from app.services.crm_writeback_service import crm_writeback_service
from app.services.crm_sales_task_statistics_service import crm_sales_task_statistics_service
from app.services.crm_weekly_followup_service import crm_weekly_followup_service
from app.services.crm_visit_metrics_service import (
    VisitMetricsContext,
    crm_visit_metrics_service,
    default_rebuild_windows,
)
from app.services.crm_todo_metrics_service import (
    AssigneeMappingCache,
    crm_todo_metrics_service,
    default_todo_metrics_windows,
)
from app.services.writeback_window import (
    calendar_day_window,
    datetime_window,
    parse_datetime_in_writeback_tz,
    resolve_writeback_window,
)
from app.services.feishu_billing_facade import (
    FEATURE_NOT_ENABLED_MESSAGE,
    BillingScenario,
    check_billing_quota,
    check_billing_quota_for_scenarios,
    is_scenario_enabled,
    report_billing_usage,
)
from app.tasks.knowledge_base import import_documents_from_kb_datasource
from app.utils.date_utils import beijing_today_date

logger = logging.getLogger(__name__)


def _check_billing_quota_for_task(
    task_name: str,
    scenario: BillingScenario | None = None,
    *,
    scenarios: list[BillingScenario] | None = None,
) -> tuple[bool, str]:
    if scenarios:
        quota_ok, quota_message, quota_value = check_billing_quota_for_scenarios(
            scenarios
        )
    else:
        quota_ok, quota_message, quota_value = check_billing_quota(scenario)
    if not quota_ok:
        logger.warning(
            "Task blocked by quota check, task=%s quota=%s msg=%s",
            task_name,
            quota_value,
            quota_message,
        )
        return False, quota_message
    return True, "ok"


_DAILY_REPORT_SCENARIOS: dict[str, BillingScenario] = {
    "sales": BillingScenario.CRM_SALES_PERSONAL_DAILY,
    "department": BillingScenario.CRM_SALES_TEAM_DEPARTMENT_DAILY,
    "company": BillingScenario.CRM_SALES_TEAM_COMPANY_DAILY,
}


def _task_skipped_because_disabled(task_name: str, **extra: Any) -> dict[str, Any]:
    logger.warning(
        "Task skipped because billing scenario is disabled, task=%s extra=%s",
        task_name,
        extra,
    )
    return {
        "success": True,
        "message": FEATURE_NOT_ENABLED_MESSAGE,
        "skipped": True,
        "data": {},
        **extra,
    }


def _daily_report_types_to_run(report_type: Optional[str]) -> list[str]:
    if report_type:
        types = [report_type]
    else:
        types = ["sales", "department", "company"]
    return [t for t in types if is_scenario_enabled(_DAILY_REPORT_SCENARIOS[t])]


_HIGHLIGHT_AUDIENCES = ("company", "department", "sales")


def _parse_highlights_report_date(report_date_str: Optional[str]):
    raw = (report_date_str or "").strip()
    if not raw:
        return None
    return datetime.strptime(raw, "%Y-%m-%d").date()


def _highlights_push_summary(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "success": bool(result.get("success")),
        "skipped": bool(result.get("skipped")),
        "skip_reason": result.get("skip_reason"),
        "success_count": int(result.get("success_count") or 0),
    }


def _highlights_push_failed() -> dict[str, Any]:
    return {
        "success": False,
        "skipped": False,
        "skip_reason": "push_failed",
        "success_count": 0,
    }


def _push_one_today_highlights(session, audience: str, report_date) -> dict[str, Any]:
    """调用与 notification/push 相同的处理函数。一边失败不影响另一边。"""
    try:
        if audience == "sales":
            from app.services.sales_today_highlights import handle_sales_today_highlights

            result = handle_sales_today_highlights(session, report_date=report_date)
        elif audience == "company":
            from app.services.company_today_highlights import handle_company_today_highlights

            result = handle_company_today_highlights(session, report_date=report_date)
        else:
            from app.services.department_today_highlights import handle_department_today_highlights

            result = handle_department_today_highlights(session, report_date=report_date)
    except Exception:
        logger.exception("%s today highlights push failed", audience)
        return _highlights_push_failed()
    summary = _highlights_push_summary(result)
    logger.info("%s today highlights push: %s", audience, summary)
    return summary


def _selected_highlight_audiences(audience, audiences) -> Optional[list[str]]:
    """None 表示参数不合法。都不传时三边都推，给手动触发用。"""
    if audience is not None:
        selected = [audience]
    elif audiences:
        selected = [str(item) for item in audiences]
    else:
        selected = list(_HIGHLIGHT_AUDIENCES)
    if not selected or any(item not in _HIGHLIGHT_AUDIENCES for item in selected):
        return None
    return selected


@app.task
def purge_notification_deliveries():
    """删除超过 NOTIFICATION_DELIVERIES_RETENTION_DAYS 的推送发送记录。"""
    from app.services.notification_deliveries import purge_expired_deliveries

    with Session(engine) as session:
        deleted = purge_expired_deliveries(
            session, retention_days=settings.NOTIFICATION_DELIVERIES_RETENTION_DAYS
        )
    logger.info("Purged %s notification deliveries", deleted)
    return {"deleted": deleted}


@app.task
def push_crm_today_highlights(report_date_str=None, audience=None, audiences=None):
    """独立推送今日重点。不跟日报任务，也不看 CRM_DAILY_REPORT_FEISHU_ENABLED。

    report_date_str: YYYY-MM-DD，不传则北京时间当天。
    audience: company / department / sales。audiences 可一次指定多边。都不传则三边都推。
    定时任务里团队卡和一线卡走 CRM_TODAY_HIGHLIGHTS_CRON，公司卡走 CRM_COMPANY_TODAY_HIGHLIGHTS_CRON。
    手动三边都推时先发公司卡，再发团队卡，再发一线卡。
    负责人可同时收到团队卡和一线卡，互不替代。
    一边失败记 push_failed，不重试，避免另一边已经发出的卡片再发一遍。
    """
    selected = _selected_highlight_audiences(audience, audiences)
    if selected is None:
        return {
            "success": False,
            "message": f"invalid audience={audience} audiences={audiences}, valid={list(_HIGHLIGHT_AUDIENCES)}",
            "report_date": None,
            "audience": audience,
            "company_today_highlights": None,
            "sales_today_highlights": None,
            "department_today_highlights": None,
        }
    try:
        report_date = _parse_highlights_report_date(report_date_str)
    except ValueError:
        return {
            "success": False,
            "message": "invalid report_date, expected YYYY-MM-DD",
            "report_date": None,
            "audience": audience,
            "company_today_highlights": None,
            "sales_today_highlights": None,
            "department_today_highlights": None,
        }

    company_result = None
    sales_result = None
    department_result = None
    with Session(engine) as session:
        if "company" in selected:
            company_result = _push_one_today_highlights(session, "company", report_date)
        if "department" in selected:
            department_result = _push_one_today_highlights(session, "department", report_date)
        if "sales" in selected:
            sales_result = _push_one_today_highlights(session, "sales", report_date)
    ran = [item for item in (company_result, department_result, sales_result) if item is not None]
    failed = any(item.get("skip_reason") == "push_failed" for item in ran)
    return {
        "success": not failed,
        "report_date": report_date.isoformat() if report_date else None,
        "audience": audience,
        "company_today_highlights": company_result,
        "sales_today_highlights": sales_result,
        "department_today_highlights": department_result,
    }


def _report_task_usage_once(scenario: BillingScenario, trace_key: str, review_detail: str) -> None:
    report_billing_usage(
        scenario,
        review_detail=review_detail,
        trace_key=trace_key,
        log_context=f"trace_key={trace_key}",
    )


class TodoDataSourceType(str, Enum):
    """TODO数据源类型枚举"""
    MANUAL = "MANUAL"
    AI_EXTRACTION = "AI_EXTRACTION"
    PIPELINE_PLAYBOOK = "PIPELINE_PLAYBOOK"
    
    def display_name(self) -> str:
        """转换为显示名称"""
        display_names = {
            TodoDataSourceType.MANUAL: "自创建",
            TodoDataSourceType.AI_EXTRACTION: "AI抽取",
            TodoDataSourceType.PIPELINE_PLAYBOOK: "销售打法",
        }
        return display_names.get(self, self.value)

@app.task(bind=True, max_retries=3)
def create_crm_daily_datasource(self):
    """
    创建CRM每日数据源并导入文档
    每天在配置的时间执行，默认10:00
    """
    try:
        # 获取昨天的日期
        now = datetime.now()
        yesterday = now - timedelta(days=1)
        yesterday_str = yesterday.strftime('%Y-%m-%d')
        today_str = now.strftime('%Y-%m-%d')
        
        # 构建数据源名称
        execution_time = now.strftime('%Y%m%d%H%M')
        datasource_name = f"CRM_{yesterday_str}_{execution_time}"
        
        # 构建过滤条件，只包含昨天的数据
        increment_filter = f"last_modified_time >= '{yesterday_str}' AND last_modified_time < '{today_str}'"
        # 构建过滤条件，是否忽略account主表
        if settings.CRM_ACCOUNT_PRIMARY_EXCLUDE:
            account_filter = f"unique_id = '1234567890'"
        else:
            account_filter = None
        
        logger.info(f"开始创建CRM数据源，时间范围: {yesterday_str} 00:00:00 到 {today_str} 00:00:00")
        
        with Session(engine) as session:
            # 获取知识库
            kb = knowledge_base_repo.must_get(session, settings.CRM_DAILY_KB_ID)
            
            # 创建数据源
            new_data_source = DataSource(
                name=datasource_name,
                description=f"CRM data from {yesterday_str}, executed at {execution_time}",
                data_source_type=DataSourceType.CRM,
                config=[{
                    "increment_filter": increment_filter,
                    "account_filter": account_filter,
                    "batch_size": 30
                }]
            )
            
            # 添加到知识库
            new_data_source = knowledge_base_repo.add_kb_datasource(session, kb, new_data_source)
            
            logger.info(f"成功创建数据源: {datasource_name}")
            
            # 触发文档导入任务
            import_documents_from_kb_datasource.delay(
                kb_id=settings.CRM_DAILY_KB_ID,
                data_source_id=new_data_source.id
            )
            
            logger.info(f"已触发文档导入任务，数据源ID: {new_data_source.id}")
        
    except Exception as e:
        logger.error(f"创建CRM数据源失败: {str(e)}")
        # 使用Celery的重试机制
        self.retry(exc=e, countdown=60)  # 1分钟后重试


@app.task(bind=True, max_retries=3)
def generate_crm_daily_statistics(self, target_date_str=None, report_type=None):
    """
    生成CRM销售/团队/公司日报完整数据并推送飞书通知
    每天早上8:30执行，处理前一天的销售和团队日报数据
    
    Args:
        target_date_str: 目标日期字符串，格式YYYY-MM-DD，不传则默认为昨天
        report_type: 报告类型，支持 'sales'（销售个人日报） / 'department'（团队日报） / 'company'（公司日报），不传则默认为所有
    
    工作流程：
    1. 按 CRM_DAILY_REPORT_VISIT_DATE_FIELD（跟进日期 / 最后修改时间）查询统计日拜访记录，
       按销售人员分组，统计客户/合作伙伴/线索并生成完整个人日报
       （客户区分首次/多次；合作伙伴与线索只统计总数；有商机与仅跟进对象分开计数）
    2. 基于客户/商机/线索评估信息，补充红黄绿灯统计与评估明细，推送销售个人日报飞书卡片给每个有数据的销售人员。
    3. 从 crm_department_daily_summary 表中读取部门级汇总数据，为所有有负责人的部门生成部门日报
       （有跟进发完整卡片；有记录但全 0 发无跟进短文本；无记录发任务未写入短文本）。
    4. 从 crm_department_daily_summary 表中读取公司级汇总数据，生成公司日报
       （有跟进发完整卡片；有记录但全 0 发无跟进短文本；无记录发任务未写入短文本）
    5. 将部门日报和公司日报通过飞书推送给对应的负责人 / 管理员（卡片或短文本）
    
    """
    try:
        valid_report_types = {"sales", "department", "company"}
        if report_type is not None and report_type not in valid_report_types:
            raise ValueError(f"invalid report_type={report_type}, valid={sorted(valid_report_types)}")

        types_to_run = _daily_report_types_to_run(report_type)
        if not types_to_run:
            return _task_skipped_because_disabled(
                "generate_crm_daily_statistics",
                report_type=report_type,
                triggered_types=[],
            )

        quota_ok, quota_msg = _check_billing_quota_for_task(
            "generate_crm_daily_statistics",
            scenarios=[_DAILY_REPORT_SCENARIOS[t] for t in types_to_run],
        )
        if not quota_ok:
            return {"success": False, "message": quota_msg, "data": {}}

        # 解析目标日期
        if target_date_str:
            try:
                target_date = datetime.strptime(target_date_str, '%Y-%m-%d').date()
                logger.info(f"开始执行CRM日报数据生成任务，目标日期: {target_date}")
            except ValueError:
                logger.error(f"无效的日期格式: {target_date_str}")
                target_date = (datetime.now() - timedelta(days=1)).date()
                logger.info(f"使用默认日期: {target_date}")
        else:
            target_date = (datetime.now() - timedelta(days=1)).date()
            logger.info(f"开始执行CRM日报数据生成任务，默认处理昨天: {target_date}")
        
        with Session(engine) as session:
            triggered_types: list[str] = []
            sales_count = 0

            # 1. 生成并推送销售个人日报（仅在 sales_count > 0 时推送个人卡片）
            if "sales" in types_to_run:
                sales_count = crm_statistics_service.generate_sales_daily_statistics(session, target_date)
                triggered_types.append("sales")
            
            # 2. 生成并推送团队（部门）日报
            # 即使没有团队日报数据，也会为所有有负责人的部门生成日报并推送
            # （有跟进发卡片；有记录但全 0 发无跟进短文本；无记录发任务未写入短文本）
            if "department" in types_to_run:
                crm_statistics_service._generate_and_send_department_daily_reports(session, target_date)
                triggered_types.append("department")
            
            # 3. 生成并推送公司日报
            #    - 基于 crm_department_daily_summary 中的公司级汇总数据
            #    - 有跟进发卡片；有记录但全 0 发无跟进短文本；无记录发任务未写入短文本
            if "company" in types_to_run:
                crm_statistics_service._generate_and_send_company_daily_report(session, target_date)
                triggered_types.append("company")
            
            # 4. 生成简化的返回信息（用于任务状态查询）
            if "sales" in triggered_types and sales_count > 0:
                logger.info(
                    f"CRM日报数据生成完成，report_type={report_type or 'all'}，"
                    f"个人日报处理了 {sales_count} 个销售人员"
                )
                message = f"已生成日报 report_type={report_type or 'all'}；个人日报处理了 {sales_count} 个销售人员"
            else:
                logger.warning(
                    f"{target_date} 日报任务已执行，report_type={report_type or 'all'}；个人日报数据为 0"
                    "（若选择了部门/公司日报，则仍会推送：有跟进发卡片，无跟进或无汇总行发短文本）"
                )
                message = (
                    f"已生成日报 report_type={report_type or 'all'}；个人日报数据为 0"
                    "（若选择了部门/公司日报，则仍会推送：有跟进发卡片，无跟进或无汇总行发短文本）"
                )
            
            # 返回简化的结果（用于任务状态查询 API）
            return {
                "target_date": target_date.isoformat(),
                "sales_count": sales_count,
                "report_type": report_type,
                "triggered_types": triggered_types,
                "message": message
            }
            
    except Exception as e:
        logger.exception(f"CRM日报数据生成任务失败: {e}")
        # 使用Celery的重试机制
        self.retry(exc=e, countdown=300)  # 5分钟后重试


@app.task(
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
                
    except Exception as e:
        logger.exception(f"CRM周报数据生成任务执行失败: {e}")
        # 使用Celery的重试机制
        self.retry(exc=e, countdown=300)  # 5分钟后重试


@app.task(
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

    except Exception as e:
        logger.exception(f"CRM周跟进总结生成任务执行失败: {e}")
        self.retry(exc=e, countdown=300)


@app.task(bind=True, max_retries=3)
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
                    "发送周跟进统计通知失败",
                    f"success_count={result.get('success_count', 0)}, recipients_count={result.get('recipients_count', 0)}, failed_recipients={failed}",
                )

            return {"success": bool(result.get("success")), "message": result.get("message"), "data": result}

    except Exception as e:
        logger.exception(f"周跟进 leader 已阅/评论统计推送失败: {e}")
        self.retry(exc=e, countdown=300)


@app.task(bind=True)
def crm_visit_records_writeback(
    self,
    start_date_str=None,
    end_date_str=None,
    writeback_mode=None,
    start_datetime_str=None,
    end_datetime_str=None,
):
    """
    CRM销售拜访记录数据回写任务。

    调度由 ``CRM_WRITEBACK_CRON`` 决定；未传起止参数时，数据窗口由
    ``CRM_WRITEBACK_FREQUENCY``（weekly / daily / interval）自动计算。

    Args:
        start_date_str: 开始日期 YYYY-MM-DD（与 end_date_str 成对，日历天口径）
        end_date_str: 结束日期 YYYY-MM-DD
        start_datetime_str: 开始时间（与 end_datetime_str 成对；ISO8601 或
            ``YYYY-MM-DD HH:MM:SS``，无时区按 CRM_WRITEBACK_TIMEZONE）
        end_datetime_str: 结束时间
        writeback_mode: 回写模式；不传则使用 ``CRM_WRITEBACK_DEFAULT_MODE``

    手动补数三选一：日历天 / 任意 datetime 窗口 / 都不传则按 FREQUENCY 自动算。
    若 ``CRM_WRITEBACK_DEFAULT_MODE`` 未配置，任务立即成功返回且不查询数据库。
    """
    try:
        if writeback_mode is None:
            dm = settings.CRM_WRITEBACK_DEFAULT_MODE
            writeback_mode = dm.value if dm is not None else None
        if writeback_mode is None:
            logger.info("CRM_WRITEBACK_DEFAULT_MODE 未配置，跳过 CRM 拜访记录回写任务")
            return {
                "success": True,
                "message": "未配置 CRM_WRITEBACK_DEFAULT_MODE，跳过 CRM 拜访记录回写任务",
                "data": {},
            }

        valid_modes = [mode.value for mode in WritebackMode]
        if writeback_mode not in valid_modes:
            logger.error(f"无效的回写模式: {writeback_mode}，支持的模式: {valid_modes}")
            return {
                "success": False,
                "message": f"无效的回写模式: {writeback_mode}，支持的模式: {valid_modes}",
                "data": {},
            }

        has_dates = bool(start_date_str or end_date_str)
        has_datetimes = bool(start_datetime_str or end_datetime_str)
        if has_dates and has_datetimes:
            return {
                "success": False,
                "message": "不能同时指定 start_date/end_date 与 start_datetime/end_datetime",
                "data": {},
            }
        if has_dates and not (start_date_str and end_date_str):
            return {
                "success": False,
                "message": "start_date 与 end_date 须成对出现",
                "data": {},
            }
        if has_datetimes and not (start_datetime_str and end_datetime_str):
            return {
                "success": False,
                "message": "start_datetime 与 end_datetime 须成对出现",
                "data": {},
            }

        writeback_tz = pytz.timezone(settings.CRM_WRITEBACK_TIMEZONE)

        if start_date_str and end_date_str:
            try:
                start_date = datetime.strptime(start_date_str, "%Y-%m-%d").date()
                end_date = datetime.strptime(end_date_str, "%Y-%m-%d").date()
            except ValueError:
                logger.error(
                    f"无效的日期格式: start_date={start_date_str}, end_date={end_date_str}"
                )
                return {
                    "success": False,
                    "message": "无效的日期格式，请使用 YYYY-MM-DD",
                    "data": {},
                }
            if start_date > end_date:
                return {
                    "success": False,
                    "message": "无效日期范围：start_date 必须 <= end_date",
                    "data": {},
                }
            window = calendar_day_window(start_date, end_date, writeback_tz)
            logger.info(
                "开始执行CRM拜访记录回写任务，指定日历天范围: %s 到 %s",
                start_date,
                end_date,
            )
        elif start_datetime_str and end_datetime_str:
            try:
                start_local = parse_datetime_in_writeback_tz(
                    start_datetime_str, writeback_tz
                )
                end_local = parse_datetime_in_writeback_tz(
                    end_datetime_str, writeback_tz
                )
                window = datetime_window(start_local, end_local, writeback_tz)
            except ValueError as e:
                logger.error(
                    "无效的日期时间: start_datetime=%s, end_datetime=%s err=%s",
                    start_datetime_str,
                    end_datetime_str,
                    e,
                )
                return {
                    "success": False,
                    "message": f"无效的日期时间格式或范围: {e}",
                    "data": {},
                }
            logger.info(
                "开始执行CRM拜访记录回写任务，指定时间窗口: %s 到 %s",
                window.start_local.isoformat(),
                window.end_local.isoformat(),
            )
        else:
            try:
                window = resolve_writeback_window(writeback_tz)
            except ValueError as e:
                logger.error("自动计算回写窗口失败: %s", e)
                return {
                    "success": False,
                    "message": str(e),
                    "data": {},
                }
            logger.info(
                "开始执行CRM拜访记录回写任务，frequency=%s mode=%s 窗口: %s ~ %s (时区: %s)",
                window.frequency.value,
                window.mode,
                window.start_local.isoformat(),
                window.end_local.isoformat(),
                settings.CRM_WRITEBACK_TIMEZONE,
            )

        start_datetime = window.start_utc
        end_datetime = window.end_utc
        logger.info("转换为UTC时间范围: %s 到 %s (UTC)", start_datetime, end_datetime)

        with Session(engine) as session:
            result = crm_writeback_service.writeback_visit_records(
                session=session,
                start_datetime=start_datetime,
                end_datetime=end_datetime,
                writeback_mode=writeback_mode,
            )

            range_payload = {
                "window_mode": window.mode,
                "frequency": window.frequency.value,
                "start_local": window.start_local.isoformat(),
                "end_local": window.end_local.isoformat(),
                "start_datetime_utc": start_datetime.isoformat(),
                "end_datetime_utc": end_datetime.isoformat(),
            }
            if window.mode == "calendar":
                range_payload["start_date"] = window.start_local.date().isoformat()
                range_payload["end_date"] = window.end_local.date().isoformat()

            if result["success"]:
                logger.info(f"CRM拜访记录回写任务执行成功: {result['message']}")
                return_data = {
                    "success": True,
                    "processed_count": result.get("processed_count", 0),
                    "writeback_mode": writeback_mode,
                    "message": result["message"],
                    "writeback_count": result.get("writeback_count", 0),
                    "success_count": result.get("success_count", 0),
                    "failed_count": result.get("failed_count", 0),
                    **range_payload,
                }
                return return_data

            logger.error(f"CRM拜访记录回写任务执行失败: {result['message']}")
            return {
                "success": False,
                "message": result["message"],
                **range_payload,
            }

    except Exception as e:
        logger.exception(f"CRM拜访记录回写任务执行失败: {e}")
        return {
            "success": False,
            "message": f"任务执行失败: {str(e)}",
            "data": {},
        }


@app.task(bind=True, max_retries=3)
def rebuild_crm_visit_metrics(
    self,
    entry_week_start_str: str | None = None,
    entry_week_end_str: str | None = None,
    followup_start_str: str | None = None,
    followup_end_str: str | None = None,
):
    """
    CRM 拜访指标固化任务（写入指标事实表，供下游服务直查 TiDB）。

    默认口径：
    - entry-week：按北京时间 last_modified_time 归周（周日~周六），默认重算“当前周 + 上一周”
    - followup：按 visit_communication_date（date），默认重算“最近 N 天”（N=settings.CRM_VISIT_METRICS_FOLLOWUP_DAYS，默认 7）

    手工触发时可传入：
    - entry_week_start_str / entry_week_end_str：YYYY-MM-DD（任意一天），内部会归一到周日~周六并按周步进
    - followup_start_str / followup_end_str：YYYY-MM-DD
    """
    try:
        logger.info("开始执行 CRM 拜访指标固化任务")

        windows = default_rebuild_windows()

        # 1) 解析 entry-week 范围
        if entry_week_start_str and entry_week_end_str:
            start_d = datetime.strptime(entry_week_start_str, "%Y-%m-%d").date()
            end_d = datetime.strptime(entry_week_end_str, "%Y-%m-%d").date()
            # 归一到周日
            days_since_sunday = (start_d.weekday() + 1) % 7
            start_week_sun = start_d - timedelta(days=days_since_sunday)
            days_since_sunday_end = (end_d.weekday() + 1) % 7
            end_week_sun = end_d - timedelta(days=days_since_sunday_end)
            entry_week_starts = []
            cur = start_week_sun
            while cur <= end_week_sun:
                entry_week_starts.append(cur)
                cur = cur + timedelta(days=7)
        else:
            entry_week_starts = windows.entry_week_starts

        # 2) 解析 followup 范围
        if (followup_start_str is None) != (followup_end_str is None):
            raise ValueError("followup_start_str/followup_end_str 需要同时传或同时不传")
        if followup_start_str and followup_end_str:
            followup_start = datetime.strptime(followup_start_str, "%Y-%m-%d").date()
            followup_end = datetime.strptime(followup_end_str, "%Y-%m-%d").date()
        else:
            followup_start = windows.followup_start
            followup_end = windows.followup_end

        results: dict[str, object] = {
            "entry_weeks": [],
            "followup": {},
        }

        with Session(engine) as session:
            metrics_context = VisitMetricsContext()

            # entry-week：逐周重算
            for ws in entry_week_starts:
                we = ws + timedelta(days=6)
                r = crm_visit_metrics_service.rebuild_entry_week(
                    session,
                    week_start=ws,
                    week_end=we,
                    metrics_context=metrics_context,
                )
                results["entry_weeks"].append({"week_start": ws.isoformat(), "week_end": we.isoformat(), **r})

            # followup：按日期范围重算
            followup_written = crm_visit_metrics_service.rebuild_followup_daily_department_metrics(
                session,
                start_date=followup_start,
                end_date=followup_end,
            )
            results["followup"] = {
                "start_date": followup_start.isoformat(),
                "end_date": followup_end.isoformat(),
                "rows": int(followup_written),
            }

            try:
                session.commit()
            except Exception:
                # TiDB serverless engine 可能 autocommit；commit 失败不一定意味着写入失败
                session.rollback()

        return {"success": True, "message": "ok", "data": results}
    except Exception as e:
        logger.exception(f"CRM 拜访指标固化任务失败: {e}")
        self.retry(exc=e, countdown=300)


@app.task(bind=True, max_retries=3)
def rebuild_crm_todo_metrics(
    self,
    week_start_str: str | None = None,
    week_end_str: str | None = None,
):
    """
    CRM 销售任务指标固化任务（写入 crm_todos_weekly_metrics，供下游直查）。

    指标：
    - created（按任务创建时间落周，data_source=MANUAL）
    - no_due_date_stock（due_date 为空的任务存量快照）
    - status_*（任务状态存量快照）

    默认：
    - 重算“当前周 + 上一周”（周日~周六，北京时间口径）
    - 存量类指标只写入“当前周”key（每次覆盖）
    """
    try:
        logger.info("开始执行 CRM 销售任务指标固化任务")

        windows = default_todo_metrics_windows()

        if (week_start_str is None) != (week_end_str is None):
            raise ValueError("week_start_str/week_end_str 需要同时传或同时不传")

        if week_start_str and week_end_str:
            start_d = datetime.strptime(week_start_str, "%Y-%m-%d").date()
            end_d = datetime.strptime(week_end_str, "%Y-%m-%d").date()
            # 归一到周日
            days_since_sunday = (start_d.weekday() + 1) % 7
            start_week_sun = start_d - timedelta(days=days_since_sunday)
            days_since_sunday_end = (end_d.weekday() + 1) % 7
            end_week_sun = end_d - timedelta(days=days_since_sunday_end)
            week_starts = []
            cur = start_week_sun
            while cur <= end_week_sun:
                week_starts.append(cur)
                cur = cur + timedelta(days=7)
        else:
            week_starts = windows.week_starts

        results: dict[str, object] = {"weeks": []}

        with Session(engine) as session:
            mapping_cache = AssigneeMappingCache()

            # 逐周：created（manual）
            for ws in week_starts:
                we = ws + timedelta(days=6)
                r = crm_todo_metrics_service.rebuild_weekly_manual_created(
                    session, week_start=ws, week_end=we, mapping_cache=mapping_cache
                )
                completed_r = crm_todo_metrics_service.rebuild_weekly_completed_by_due_date(
                    session, week_start=ws, week_end=we, mapping_cache=mapping_cache
                )
                due_week_status_r = crm_todo_metrics_service.rebuild_weekly_due_week_status_distribution(
                    session, week_start=ws, week_end=we, mapping_cache=mapping_cache
                )
                results["weeks"].append(
                    {
                        "week_start": ws.isoformat(),
                        "week_end": we.isoformat(),
                        "created": r,
                        "completed": completed_r,
                        "due_week_status": due_week_status_r,
                    }
                )

            # 存量类：只写当前周
            today = beijing_today_date()
            this_ws = today - timedelta(days=(today.weekday() + 1) % 7)
            this_we = this_ws + timedelta(days=6)
            stock_r = crm_todo_metrics_service.rebuild_stock_metrics_for_week(
                session, week_start=this_ws, week_end=this_we, mapping_cache=mapping_cache
            )
            results["stock_week"] = {"week_start": this_ws.isoformat(), "week_end": this_we.isoformat(), **stock_r}

            try:
                session.commit()
            except Exception:
                session.rollback()

        return {"success": True, "message": "ok", "data": results}
    except Exception as e:
        logger.exception(f"CRM 销售任务指标固化任务失败: {e}")
        self.retry(exc=e, countdown=300)


@app.task(bind=True, max_retries=3)
def persist_crm_todo_facts_hourly_stock(self):
    """
    CRM 销售任务指标 facts（hour 粒度快照）。

    当前实现：公司级 due_date IS NULL 存量（按 data_source 三条线），写入 crm_todo_metrics_facts：
    - anchor=stock
    - grain=hour
    - period_start/period_end=北京时间当天
    - hour_of_day=北京时间小时（0..23）

    说明：
    - 该任务默认关闭（通过 CRM_TODO_FACTS_HOURLY_ENABLED 控制）
    - 为未来从“周趋势”升级到“当前周/当天小时级”看板预留
    """
    try:
        from zoneinfo import ZoneInfo

        bj_now = datetime.now(ZoneInfo("Asia/Shanghai"))
        d = bj_now.date()
        hour = int(bj_now.hour)

        with Session(engine) as session:
            r = crm_todo_metrics_service.persist_company_no_due_date_stock_by_source_to_facts(
                session=session,
                grain="hour",
                period_start=d,
                period_end=d,
                hour_of_day=hour,
            )
            try:
                session.commit()
            except Exception:
                session.rollback()

        return {"success": True, "message": "ok", "data": {"date": d.isoformat(), "hour": hour, **r}}
    except Exception as e:
        logger.exception(f"CRM 销售任务 facts hourly 快照失败: {e}")
        self.retry(exc=e, countdown=300)


@app.task(
    bind=True,
    soft_time_limit=settings.CELERY_HEAVY_TASK_SOFT_TIME_LIMIT,
    time_limit=settings.CELERY_HEAVY_TASK_TIME_LIMIT,
)
def send_sales_task_summary(self, start_date_str=None, end_date_str=None):
    """
    销售任务总结推送任务
    从crm_todos表获取数据，按负责人推送销售任务卡片（飞书/钉钉）。
    
    Args:
        start_date_str: 开始日期字符串，格式YYYY-MM-DD，不传则默认为上周日
        end_date_str: 结束日期字符串，格式YYYY-MM-DD，不传则默认为本周六
    """
    try:
        logger.info("开始执行销售任务总结任务（数据源：crm_todos）")

        # 计算上周的日期范围
        if start_date_str and end_date_str:
            try:
                start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
                end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
                logger.info(f"开始执行销售任务总结任务，日期范围: {start_date} 到 {end_date}")
            except ValueError:
                logger.error(f"无效的日期格式: start_date={start_date_str}, end_date={end_date_str}")
                return {
                    "success": False,
                    "message": "无效的日期格式",
                    "data": {}
                }
        else:
            # 默认处理上周日到本周六的数据
            today = beijing_today_date()
            # 计算上周日（今天往前推7天，然后找到最近的周日）
            days_since_sunday = (today.weekday() + 1) % 7  # 0=周一，1=周二，...，6=周日
            last_sunday = today - timedelta(days=days_since_sunday + 7)
            this_saturday = last_sunday + timedelta(days=6)
            
            start_date = last_sunday
            end_date = this_saturday
            logger.info(f"开始执行销售任务总结任务，默认处理上周日到本周六: {start_date} 到 {end_date}")
        
        with Session(engine) as session:            
            # 读取crm_todos中需要推送的任务（按时间范围过滤，只查询due_date不为空的记录）
            # 本周已完成的任务(任务状态为COMPLETED)
            this_week_sales_tasks = _get_sales_tasks_from_crm_todos(session, start_date, end_date, status_list=["COMPLETED"])
            
            # 本周已取消的任务(任务状态为CANCELLED)
            cancelled_by_assignee_count = _count_cancelled_tasks(session, start_date, end_date)
            total_cancelled_count = sum(cancelled_by_assignee_count.values())
            
            # 下周待完成(任务状态为PENDING或IN_PROGRESS)
            next_week_start_date = start_date + timedelta(days=7)
            next_week_end_date = end_date + timedelta(days=7)
            next_week_sales_tasks = _get_sales_tasks_from_crm_todos(session, next_week_start_date, next_week_end_date, status_list=["PENDING", "IN_PROGRESS"])
            
            # 截止到本周的所有未完成任务(任务状态为OVERDUE)
            overdue_tasks = _get_sales_tasks_from_crm_todos(session, range_start=None, range_end=end_date, status_list=["PENDING", "IN_PROGRESS"])
            
            # 单独统计due_date为空的记录数量（与时间范围无关，只需要数量）
            no_due_date_count = _count_no_due_date_tasks(session)
            total_no_due_date = sum(no_due_date_count.values())
            
            logger.info(f"crm_todos 读取到本周已完成 {len(this_week_sales_tasks)} 条，下周待完成 {len(next_week_sales_tasks)} 条，截止到本周的全部逾期任务 {len(overdue_tasks)} 条，本周已取消 {total_cancelled_count} 条(涉及 {len(cancelled_by_assignee_count)} 个负责人)，due_date为空 {total_no_due_date} 条（涉及 {len(no_due_date_count)} 个负责人）")

            # 公司级：due_date IS NULL 存量快照（按任务类型三条线），每周统计任务跑一次即可
            try:
                r = crm_todo_metrics_service.persist_company_no_due_date_stock_by_source(
                    session=session,
                    week_start=start_date,
                    week_end=end_date,
                )
                logger.info(f"已写入公司级 due_date 空存量快照（按 data_source） {r.get('rows', 0)} 行")
            except Exception as e:
                logger.exception(f"写入公司级 due_date 空存量快照失败（不影响推送主流程）: {e}")
            
            # 按负责人统计任务（本周和下周的任务都有due_date，due_date为空的单独统计）
            analyze_results = _analyze_crm_todos(
                this_week_sales_tasks,
                next_week_sales_tasks,
                overdue_tasks,
                start_date,
                end_date,
                next_week_start_date,
                next_week_end_date,
                no_due_date_count,
                cancelled_by_assignee_count,
            )
            # 即使没有任何任务数据，也要推送“0任务”卡片（但只推送给统计周期内有 todo 的负责人）
            if not analyze_results:
                logger.info("crm_todos 本周无任务数据，构造 0 指标卡片用于推送")
                # 兜底来源：本周已取消 + due_date 为空（这两类在无 due_date 任务时可能导致 analyze_results 为空）
                assignee_keys = set(cancelled_by_assignee_count.keys()) | set(no_due_date_count.keys())
                if not assignee_keys:
                    logger.info("统计周期内没有任何 todo 负责人（含取消/无截止日期），无需推送 0 指标卡片")
                else:
                    from app.utils.push_page_urls import build_task_list_page_url

                    start_date_str2 = start_date.isoformat()
                    end_date_str2 = end_date.isoformat()
                    next_week_start_date_str2 = next_week_start_date.isoformat()
                    next_week_end_date_str2 = next_week_end_date.isoformat()

                    analyze_results = []
                    for assignee_key in assignee_keys:
                        cancelled_cnt = int(cancelled_by_assignee_count.get(assignee_key, 0))
                        no_due_cnt = int(no_due_date_count.get(assignee_key, 0))

                        # assignee_key 可能是人名，也可能是 owner_id；两者都传入，push 侧会按 id 优先、name 兜底匹配
                        assignee_name = assignee_key
                        assignee_id = assignee_key

                        statistics_item = {
                            "total_completed": "0",
                            "total_new_created": "0",
                            "total_due_tasks": "0",
                            "total_cancelled": str(cancelled_cnt),
                            "due_src1": "0",
                            "due_src2": "0",
                            "due_src3": "0",
                            "next_src1": "0",
                            "next_src2": "0",
                            "next_src3": "0",
                            "completed_src1": "0",
                            "completed_src2": "0",
                            "completed_src3": "0",
                            "others": str(no_due_cnt),
                            "cancelled_query_url": build_task_list_page_url(
                                owner_name=assignee_name,
                                due_date__gte=start_date_str2,
                                due_date__lte=end_date_str2,
                                status__in=["CANCELLED"],
                            ),
                        }

                        analyze_results.append(
                            {
                                "start_date": start_date_str2,
                                "end_date": end_date_str2,
                                "assignee_name": assignee_name,
                                "assignee_id": assignee_id,
                                "statistics": [statistics_item],
                                "due_task_list": [],
                                "next_week_task_list": [],
                                "completed_by_source": {},
                                "overdue_by_source": {},
                                "next_week_by_source": {},
                                "cancelled_count": cancelled_cnt,
                                "no_due_date_count": no_due_cnt,
                                "due_task_query_url": build_task_list_page_url(
                                    owner_name=assignee_name,
                                    due_date__lte=end_date_str2,
                                    is_overdue=True,
                                ),
                                "next_week_query_url": build_task_list_page_url(
                                    owner_name=assignee_name,
                                    due_date__gte=next_week_start_date_str2,
                                    due_date__lte=next_week_end_date_str2,
                                    status__in=["IN_PROGRESS", "PENDING"],
                                ),
                            }
                        )
            logger.info(f"分析结果: {len(analyze_results)} 个负责人的任务统计")

            # 将个人周统计落库，供后续“按部门/公司汇总”接口查询
            # 注意：若目标表尚未建好，不应影响原有推送主流程
            try:
                persisted_rows = crm_sales_task_statistics_service.persist_weekly_user_metrics(
                    session=session,
                    analyze_results=analyze_results,
                    week_start=start_date,
                    week_end=end_date,
                )
                logger.info(f"已写入销售任务周指标 {persisted_rows} 行（用于部门/公司汇总）")
            except Exception as e:
                logger.exception(f"写入销售任务周指标失败（不影响推送主流程）: {e}")
            success_count = 0
            failed_count = 0
            skipped_no_recipients_count = 0
            failed_tasks = []

            for task_data in analyze_results:
                try:
                    result = platform_notification_service.send_sales_task_notification(
                        db_session=session,
                        task_data=task_data
                    )
                    if result.get("success"):
                        success_count += 1
                        logger.info(
                            f"成功推送销售任务给 {task_data.get('assignee_name')}，"
                            f"推送成功 {result['success_count']}/{result['recipients_count']} 次"
                        )
                    else:
                        msg = str(result.get("message", "未知错误"))
                        # 运维告警规则会排除 "No recipients found for"（属于可预期的无收件人场景，避免误报）
                        if "No recipients found for" in msg:
                            skipped_no_recipients_count += 1
                        else:
                            failed_count += 1
                            failed_tasks.append({
                                "assignee_name": task_data.get("assignee_name"),
                                "error": msg
                            })
                except Exception as e:
                    failed_count += 1
                    failed_tasks.append({
                        "assignee_name": task_data.get("assignee_name"),
                        "error": str(e)
                    })
                    logger.exception(
                        f"任务总结推送出错: assignee={task_data.get('assignee_name')}, err={e}"
                    )

            summary_msg = (
                f"销售任务总结任务完成: 总数 {len(analyze_results)}，成功 {success_count}，失败 {failed_count}"
            )
            if skipped_no_recipients_count > 0:
                summary_msg += f"，无收件人跳过 {skipped_no_recipients_count}"
            if failed_count > 0:
                logger.warning(summary_msg)
            else:
                logger.info(summary_msg)

            return {
                "success": True,
                "message": f"销售任务总结完成: 成功 {success_count} 个，失败 {failed_count} 个",
                "processed_count": len(analyze_results),
                "success_count": success_count,
                "failed_count": failed_count,
                "failed_tasks": failed_tasks,
                "analysis_results": analyze_results
            }
    except Exception as e:
        logger.exception(f"销售任务总结任务执行失败: {e}")
        self.retry(exc=e, countdown=300)


def _get_sales_tasks_from_crm_todos(
    session: Session,
    range_start: datetime | None = None,
    range_end: datetime | None = None,
    status_list: list[str] = [],
) -> list[dict]:
    """
    从crm_todos表读取符合指定时间范围的销售任务，返回统一的task_data结构。

    查询条件：
    - 负责人存在（owner_name 或 owner_id）
    - 未删除（is_deleted = 0）
    - due_date 在指定的时间范围内（range_start 到 range_end）
    
    参数:
        session: 数据库会话
        range_start: 时间范围起始时间（包含）
        range_end: 时间范围结束时间（包含）
        status_list: 任务状态列表
    返回:
        符合时间范围的销售任务列表
    """
    from sqlalchemy import text

    # 构建时间范围查询条件
    sql_params = {}
    time_conditions = []
    
    if range_start is not None:
        time_conditions.append("due_date >= :range_start")
        sql_params["range_start"] = range_start
    
    if range_end is not None:
        time_conditions.append("due_date <= :range_end")
        sql_params["range_end"] = range_end
    
    if time_conditions:
        time_condition = " AND ".join(time_conditions)
        # 如果有时间条件，添加 AND 前缀
        time_condition_clause = f"AND {time_condition}"
    else:
        # 如果起止时间都为None，则不添加时间条件（查询所有记录）
        time_condition_clause = ""
    
    # 构建状态列表查询条件
    if status_list and len(status_list) > 0:
        # 为每个状态创建占位符
        status_placeholders = ", ".join([f":status_{i}" for i in range(len(status_list))])
        status_condition = f"AND ai_status IN ({status_placeholders})"
        # 添加状态参数
        for i, status in enumerate(status_list):
            sql_params[f"status_{i}"] = status
    else:
        status_condition = ""
    
    sql = text(
        f"""
        SELECT
            title,
            due_date,
            ai_status,
            owner_id,
            owner_name,
            opportunity_id,
            opportunity_name,
            account_id,
            account_name,
            data_source
        FROM crm_todos
        WHERE (owner_name IS NOT NULL OR owner_id IS NOT NULL)
            AND data_source IS NOT NULL
            AND due_date IS NOT NULL
            AND is_deleted = 0
            {time_condition_clause}
            {status_condition}
        ORDER BY due_date ASC
        """
    )
    rows = session.exec(sql, params=sql_params).fetchall()
 
    tasks: list[dict] = []
    for r in rows:
        # 将Row映射为dict（sqlmodel返回Row）
        row = dict(r._mapping) if hasattr(r, "_mapping") else dict(r)
        tasks.append({
            "assignee_name": row.get("owner_name"),
            "assignee_id": row.get("owner_id"),
            "task_name": row.get("title"),
            "due_date": row.get("due_date").isoformat(),
            "ai_status": row.get("ai_status"),
            "account_id": row.get("account_id"),
            "account_name": row.get("account_name"),
            "opportunity_id": row.get("opportunity_id"),
            "opportunity_name": row.get("opportunity_name"),
            "data_source": row.get("data_source"),
        })

    return tasks


def _get_assignee_key_and_name_from_data(owner_name: str | None, owner_id: str | None) -> tuple[str | None, str | None]:
    """
    获取负责人标识和名称（公共方法，处理JSON格式的assignee_name）
    
    owner_name: 负责人名称
    owner_id: 负责人ID
    
    返回:
        (assignee_key, assignee_name)
        - assignee_key: 用于分组的标识
        - assignee_name: 解析后的显示名称（如果是JSON则提取实际人名）
    """
        
    # assignee_name 解析JSON格式（用于显示）
    assignee_name = owner_name
    if assignee_name:
        try:
            import json
            parsed = json.loads(assignee_name)
            if isinstance(parsed, list) and parsed and isinstance(parsed[0], str):
                assignee_name = parsed[0]
            elif isinstance(parsed, dict):
                v = parsed.get("name")
                if isinstance(v, str) and v.strip():
                    assignee_name = v
            elif isinstance(parsed, str) and parsed.strip():
                assignee_name = parsed
        except Exception:
            # 非 JSON 字符串，保持原值
            pass
    
    assignee_key = assignee_name or owner_name or owner_id
    return assignee_key, assignee_name


def _count_cancelled_tasks(session: Session, start_date: datetime, end_date: datetime) -> dict[str, int]:
    """
    统计crm_todos表中已取消的销售任务数量，按负责人分组。
    
    查询条件：
    - 负责人存在（owner_name 或 owner_id）
    - 未删除（is_deleted = 0）
    - ai_status为CANCELLED
    - due_date在指定的时间范围内（start_date 到 end_date）
    返回:
        按负责人分组的已取消任务数量字典，key为负责人标识（与_analyze_crm_todos中的处理逻辑一致）
    """
    from sqlalchemy import text
    
    # 在数据库侧按 owner 分组计数，避免拉取全量行到 Python
    sql = text(
        """
        SELECT
            owner_name,
            owner_id,
            COUNT(*) AS cnt
        FROM crm_todos
        WHERE (owner_name IS NOT NULL OR owner_id IS NOT NULL)
            AND data_source IS NOT NULL
            AND is_deleted = 0
            AND ai_status = 'CANCELLED'
            AND due_date >= :start_date
            AND due_date <= :end_date
        GROUP BY owner_name, owner_id
        """
    )
    rows = session.exec(sql, params={"start_date": start_date, "end_date": end_date}).fetchall()

    # 使用公共方法处理assignee_key（仅遍历去重后的 owner 组合，远小于原始行数）
    cancelled_count = {}
    for r in rows:
        assignee_key, _ = _get_assignee_key_and_name_from_data(r.owner_name, r.owner_id)
        if assignee_key:
            cancelled_count[assignee_key] = cancelled_count.get(assignee_key, 0) + r.cnt

    return cancelled_count


def _count_no_due_date_tasks(session: Session) -> dict[str, int]:
    """
    统计crm_todos表中due_date为空的销售任务数量，按负责人分组。
    
    查询条件：
    - 负责人存在（owner_name 或 owner_id）
    - 未删除（is_deleted = 0）
    - due_date IS NULL
    - ai_status为PENDING或IN_PROGRESS
    
    返回:
        按负责人分组的due_date为空的任务数量字典，key为负责人标识（与_analyze_crm_todos中的处理逻辑一致）
    """
    from sqlalchemy import text
    
    # 在数据库侧按 owner 分组计数，避免拉取全量行到 Python
    sql = text(
        """
        SELECT
            owner_name,
            owner_id,
            COUNT(*) AS cnt
        FROM crm_todos
        WHERE (owner_name IS NOT NULL OR owner_id IS NOT NULL)
            AND data_source IS NOT NULL
            AND is_deleted = 0
            AND ai_status IN ('PENDING', 'IN_PROGRESS')
            AND due_date IS NULL
        GROUP BY owner_name, owner_id
        """
    )
    rows = session.exec(sql).fetchall()

    # 使用公共方法处理assignee_key（仅遍历去重后的 owner 组合，远小于原始行数）
    no_due_date_count = {}
    for r in rows:
        assignee_key, _ = _get_assignee_key_and_name_from_data(r.owner_name, r.owner_id)
        if assignee_key:
            no_due_date_count[assignee_key] = no_due_date_count.get(assignee_key, 0) + r.cnt

    return no_due_date_count


def _analyze_crm_todos(
    this_week_sales_tasks: list[dict],
    next_week_sales_tasks: list[dict],
    overdue_tasks: list[dict],
    start_date: datetime,
    end_date: datetime,
    next_week_start_date: datetime,
    next_week_end_date: datetime,
    no_due_date_count: dict[str, int] | None = None,
    total_cancelled_count: dict[str, int] | None = None
) -> list[dict]:
    """
    对本周和下周的销售任务进行状态数量统计，按负责人（assignee）分组。
    
    统计内容：
    1) 已完成数量（按 data_source 分组统计）- 来自本周已完成任务
    2) 已逾期数量（按 data_source 分组统计）- 截止到本周的全部逾期任务
    3) 下周待完成数量（按 data_source 分组统计）- 来自下周未完成任务
    4) 已取消数量 - 来自本周已取消任务
    5) due_date为空数量 - 来自全部due_date为空的任务

    参数:
        this_week_sales_tasks: 本周已完成的任务列表（已按时间范围筛选）
        next_week_sales_tasks: 下周待完成任务列表（已按时间范围筛选）
        overdue_tasks: 截止到本周的全部逾期任务列表（已按时间范围筛选）
        start_date: 开始日期
        end_date: 结束日期
        next_week_start_date: 下周开始日期
        next_week_end_date: 下周结束日期
        no_due_date_count: due_date为空的任务数量
        total_cancelled_count: 本周已取消的任务数量
    返回:
        按负责人分组的统计结果列表，每个元素包含：
        - start_date, end_date, assignee_name
        - statistics: 统计信息数组（包含各种计数）
        - due_task_list: 本周未完成任务明细
        - next_week_task_list: 下周未完成任务明细

    注：
    - "完成" 判定：本周内ai_status为COMPLETED的任务
    - "逾期/未完成" 判定：截止到本周ai_status为PENDING或IN_PROGRESS的任务
    - "取消" 判定：本周内ai_status为CANCELLED的任务
    - "下周待完成" 判定：下周ai_status为PENDING或IN_PROGRESS的任务
    """
    from datetime import datetime
    from app.utils.push_page_urls import build_task_list_page_url
    
    # 按负责人分组
    by_assignee: dict[str, dict] = {}
    
    def get_data_source_display_name(data_source: str | None) -> str:
        """获取数据源的显示名称"""
        if not data_source:
            return "Unknown"
        try:
            # 尝试将字符串转换为枚举
            source_type = TodoDataSourceType(data_source)
            return source_type.display_name()
        except (ValueError, TypeError):
            # 如果不是有效的枚举值，返回原值
            return data_source
        
    def _build_task_detail(task: dict, due_date: str | None) -> dict:
        """构建任务详情"""
        return {
            "data_source": get_data_source_display_name(task.get("data_source")),
            "account_name": task.get("account_name"),
            "opportunity_name": task.get("opportunity_name"),
            "title": task.get("task_name"),
            "due_date": due_date,
        }

    # 处理本周任务：统计已完成和已取消
    for task in this_week_sales_tasks:
        assignee_key, assignee_name = _get_assignee_key_and_name_from_data(task.get("assignee_name"), task.get("assignee_id"))
        if assignee_key not in by_assignee:
            by_assignee[assignee_key] = {
                "assignee_name": assignee_name,
                "assignee_id": task.get("assignee_id"),
                "completed": [],
                "completed_by_source": {},
                "overdue": [],
                "overdue_by_source": {},
                "cancelled": [],
                "cancelled_by_source": {},
                "next_week": [],
                "next_week_by_source": {},
            }

        assignee_data = by_assignee[assignee_key]
        
        # 解析 due_date
        due_date = task.get("due_date")
        
        # 判断任务状态（处理 ai_status 可能为 None 的情况）
        status = (task.get("ai_status") or "Unknown").upper()
        is_completed = status == "COMPLETED"
        is_cancelled = status == "CANCELLED"
        
        # 构建任务详情
        task_detail = _build_task_detail(task, due_date)
        data_source = task.get("data_source") or "Unknown"
        
        # 分类统计本周任务（列表已按时间筛选，只需按状态统计）
        if is_completed:
            # 已完成任务
            assignee_data["completed"].append(task_detail)
            assignee_data["completed_by_source"][data_source] = assignee_data["completed_by_source"].get(data_source, 0) + 1
        elif not is_cancelled:
            # 未完成且未取消的任务 = 逾期任务（因为列表已按时间筛选）
            # 注意：这里处理的任务已经过滤掉了due_date为空的记录
            assignee_data["overdue"].append(task_detail)
            assignee_data["overdue_by_source"][data_source] = assignee_data["overdue_by_source"].get(data_source, 0) + 1
    
    
    # 处理截止到本周的全部逾期任务
    for task in overdue_tasks:
        assignee_key, assignee_name = _get_assignee_key_and_name_from_data(task.get("assignee_name"), task.get("assignee_id"))
        if assignee_key not in by_assignee:
            by_assignee[assignee_key] = {
                "assignee_name": assignee_name,
                "assignee_id": task.get("assignee_id"),
                "completed": [],
                "completed_by_source": {},
                "overdue": [],
                "overdue_by_source": {},
                "cancelled": [],
                "cancelled_by_source": {},
                "next_week": [],
                "next_week_by_source": {},
            }

        assignee_data = by_assignee[assignee_key]
        
        # 解析 due_date
        due_date = task.get("due_date")
                
        # 构建任务详情
        task_detail = _build_task_detail(task, due_date)
        data_source = task.get("data_source") or "Unknown"
        
        # 未完成且未取消的任务 = 逾期任务（因为列表已按时间筛选）
        # 注意：这里处理的任务已经过滤掉了due_date为空的记录
        assignee_data["overdue"].append(task_detail)
        assignee_data["overdue_by_source"][data_source] = assignee_data["overdue_by_source"].get(data_source, 0) + 1
    
    # 处理下周任务：统计下周待完成
    for task in next_week_sales_tasks:
        assignee_key, assignee_name = _get_assignee_key_and_name_from_data(task.get("assignee_name"), task.get("assignee_id"))
        assignee_id = task.get("assignee_id")
        
        if not assignee_key:
            continue  # 跳过没有负责人的任务
        
        if assignee_key not in by_assignee:
            by_assignee[assignee_key] = {
                "assignee_name": assignee_name,
                "assignee_id": assignee_id,
                "completed": [],
                "completed_by_source": {},
                "overdue": [],
                "overdue_by_source": {},
                "cancelled": [],
                "cancelled_by_source": {},
                "next_week": [],
                "next_week_by_source": {},
            }

        assignee_data = by_assignee[assignee_key]
        
        # 解析 due_date
        due_date = task.get("due_date")
        
        # 判断任务状态（处理 ai_status 可能为 None 的情况）
        status = (task.get("ai_status") or "Unknown").upper()
        is_completed = status == "COMPLETED"
        is_cancelled = status == "CANCELLED"
        
        # 构建任务详情
        task_detail = _build_task_detail(task, due_date)
        data_source = task.get("data_source") or "Unknown"
        
        # 统计下周待完成任务（未完成且未取消的任务）
        if not is_completed and not is_cancelled:
            assignee_data["next_week"].append(task_detail)
            assignee_data["next_week_by_source"][data_source] = assignee_data["next_week_by_source"].get(data_source, 0) + 1

    # 整理结果，按负责人分组，按照指定格式输出
    result_list = []
    
    # 格式化日期
    start_date_str = start_date.date().isoformat() if isinstance(start_date, datetime) else str(start_date)
    end_date_str = end_date.date().isoformat() if isinstance(end_date, datetime) else str(end_date)
    next_week_start_date_str = next_week_start_date.date().isoformat() if isinstance(next_week_start_date, datetime) else str(next_week_start_date)
    next_week_end_date_str = next_week_end_date.date().isoformat() if isinstance(next_week_end_date, datetime) else str(next_week_end_date)
    
    for assignee_key, assignee_data in by_assignee.items():
        completed_count = len(assignee_data["completed"])
        overdue_count = len(assignee_data["overdue"])
        next_week_count = len(assignee_data["next_week"])
        
        # 构建统计信息，按照示例格式
        # data_source 映射：src1, src2, src3 或其他
        completed_by_source = assignee_data["completed_by_source"]
        overdue_by_source = assignee_data["overdue_by_source"]
        next_week_by_source = assignee_data["next_week_by_source"]
        
        # 统计 others：due_date 没有值的记录数量（从传入的统计中获取）
        overdue_others = no_due_date_count.get(assignee_key, 0) if no_due_date_count else 0
        
        # 统计本周已取消的任务数量（从传入的统计中获取）
        cancelled_count = total_cancelled_count.get(assignee_key, 0) if total_cancelled_count else 0
        
        statistics_item = {
            "total_completed": str(completed_count),  # 本周已完成
            "total_new_created": str(next_week_count),  # 下周待完成
            "total_due_tasks": str(overdue_count),  # 本周未完成
            "total_cancelled": str(cancelled_count),  # 本周已取消
            "due_src1": str(overdue_by_source.get(TodoDataSourceType.PIPELINE_PLAYBOOK.value, 0)),
            "due_src2": str(overdue_by_source.get(TodoDataSourceType.AI_EXTRACTION.value, 0)),
            "due_src3": str(overdue_by_source.get(TodoDataSourceType.MANUAL.value, 0)),
            "next_src1": str(next_week_by_source.get(TodoDataSourceType.PIPELINE_PLAYBOOK.value, 0)),
            "next_src2": str(next_week_by_source.get(TodoDataSourceType.AI_EXTRACTION.value, 0)),
            "next_src3": str(next_week_by_source.get(TodoDataSourceType.MANUAL.value, 0)),
            "completed_src1": str(completed_by_source.get(TodoDataSourceType.PIPELINE_PLAYBOOK.value, 0)),
            "completed_src2": str(completed_by_source.get(TodoDataSourceType.AI_EXTRACTION.value, 0)),
            "completed_src3": str(completed_by_source.get(TodoDataSourceType.MANUAL.value, 0)),
            "others": str(overdue_others),
            "cancelled_query_url": build_task_list_page_url(
                owner_name=assignee_data["assignee_name"],
                due_date__gte=start_date_str,
                due_date__lte=end_date_str,
                status__in=["CANCELLED"],
            )
        }
        
        # 格式化任务明细的日期
        def format_task_date(task):
            """格式化任务日期为 YYYY-MM-DD"""
            due_date_str = task.get("due_date")
            if due_date_str:
                try:
                    if isinstance(due_date_str, str):
                        # 如果是 ISO 格式，提取日期部分
                        if "T" in due_date_str:
                            return due_date_str.split("T")[0]
                        return due_date_str[:10] if len(due_date_str) >= 10 else due_date_str
                except:
                    pass
            return None

        def build_unique_account_task_list(tasks):
            """
            从任务列表中构建仅包含唯一客户名称的任务明细列表。
            目前只输出 account_name，如后续需要可在此处补充其他字段。
            """
            result = []
            seen_accounts = set()
            for task in sorted(tasks, key=lambda x: x.get("due_date") or ""):
                account_name = task.get("account_name")
                # 仅保留有客户名称且未出现过的记录
                if not account_name or account_name in seen_accounts:
                    continue
                seen_accounts.add(account_name)
                task_item = {
                    # "data_source": get_data_source_display_name(task.get("data_source")),
                    "account_name": account_name,
                    # "opportunity_name": task.get("opportunity_name"),
                    # "due_date": format_task_date(task),
                    # "title": task.get("title")
                }
                result.append(task_item)
            return result
        
        # 构建任务明细（仅客户名称，且去重）
        due_task_list = build_unique_account_task_list(assignee_data["overdue"])
        next_week_task_list = build_unique_account_task_list(assignee_data["next_week"])
        
        # 构建单个负责人的结果
        result_item = {
            "start_date": start_date_str,
            "end_date": end_date_str,
            "assignee_name": assignee_data["assignee_name"],
            "assignee_id": assignee_data.get("assignee_id"),
            "statistics": [statistics_item],
            "due_task_list": due_task_list,
            "next_week_task_list": next_week_task_list,
            # 为后续“团队/公司汇总报表”提供更通用的按类型拆分口径（原始 data_source -> count）
            # 注意：现有推送模板不依赖这些字段，新增字段对旧逻辑无破坏。
            "completed_by_source": completed_by_source,
            "overdue_by_source": overdue_by_source,
            "next_week_by_source": next_week_by_source,
            "cancelled_count": cancelled_count,
            "no_due_date_count": overdue_others,
            "due_task_query_url": build_task_list_page_url(
                owner_name=assignee_data["assignee_name"],
                due_date__lte=end_date_str,
                is_overdue=True,
            ),
            "next_week_query_url": build_task_list_page_url(
                owner_name=assignee_data["assignee_name"],
                due_date__gte=next_week_start_date_str,
                due_date__lte=next_week_end_date_str,
                status__in=["IN_PROGRESS", "PENDING"],
            ),
        }
        
        result_list.append(result_item)
    
    return result_list
