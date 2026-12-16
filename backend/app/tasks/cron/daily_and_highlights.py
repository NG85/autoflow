import logging
from datetime import datetime, timedelta
from celery.exceptions import SoftTimeLimitExceeded
from sqlmodel import Session
from typing import Any, Optional

from app.core.config import settings
from app.core.db import engine
from app.celery import app
from app.services.crm_statistics_service import crm_statistics_service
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
from app.tasks.cron._compat import cron_jobs_module


_DAILY_REPORT_SCENARIOS: dict[str, BillingScenario] = {
    "sales": BillingScenario.CRM_SALES_PERSONAL_DAILY,
    "department": BillingScenario.CRM_SALES_TEAM_DEPARTMENT_DAILY,
    "company": BillingScenario.CRM_SALES_TEAM_COMPANY_DAILY,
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


@app.task(name="app.tasks.cron_jobs.push_crm_today_highlights")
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
    with cron_jobs_module().Session(engine) as session:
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


@app.task(name="app.tasks.cron_jobs.generate_crm_daily_statistics", 
    bind=True,
    max_retries=3,
    soft_time_limit=settings.CELERY_HEAVY_TASK_SOFT_TIME_LIMIT,
    time_limit=settings.CELERY_HEAVY_TASK_TIME_LIMIT,
)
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

        types_to_run = cron_jobs_module()._daily_report_types_to_run(report_type)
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
                target_date = beijing_today_date() - timedelta(days=1)
                logger.info(f"使用默认日期: {target_date}")
        else:
            target_date = beijing_today_date() - timedelta(days=1)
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
            
    except (SoftTimeLimitExceeded, ValueError):
        logger.exception("CRM日报数据生成任务超时或参数错误，不自动重试")
        raise
    except Exception as e:
        logger.exception(f"CRM日报数据生成任务失败: {e}")
        # 使用Celery的重试机制
        raise self.retry(exc=e, countdown=300)  # 5分钟后重试

