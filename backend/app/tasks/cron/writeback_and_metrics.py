import logging
from datetime import datetime, timedelta
from celery.exceptions import SoftTimeLimitExceeded
from sqlmodel import Session
import pytz

from app.core.config import settings, WritebackMode
from app.core.db import engine
from app.celery import app
from app.services.crm_writeback_service import crm_writeback_service
from app.services.crm_visit_metrics_service import (
    VisitMetricsContext,
    crm_visit_metrics_service,
    default_rebuild_windows,
)
from app.services.writeback_window import (
    calendar_day_window,
    datetime_window,
    parse_datetime_in_writeback_tz,
    resolve_writeback_window,
)

logger = logging.getLogger("app.tasks.cron_jobs")



@app.task(name="app.tasks.cron_jobs.crm_visit_records_writeback", 
    bind=True,
    soft_time_limit=settings.CELERY_HEAVY_TASK_SOFT_TIME_LIMIT,
    time_limit=settings.CELERY_HEAVY_TASK_TIME_LIMIT,
)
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


@app.task(name="app.tasks.cron_jobs.rebuild_crm_visit_metrics", 
    bind=True,
    max_retries=3,
    soft_time_limit=settings.CELERY_HEAVY_TASK_SOFT_TIME_LIMIT,
    time_limit=settings.CELERY_HEAVY_TASK_TIME_LIMIT,
)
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
                logger.exception("rebuild_crm_visit_metrics commit 失败")
                session.rollback()
                raise

        return {"success": True, "message": "ok", "data": results}
    except (SoftTimeLimitExceeded, ValueError):
        logger.exception("CRM 拜访指标固化任务超时或参数错误，不自动重试")
        raise
    except Exception as e:
        logger.exception(f"CRM 拜访指标固化任务失败: {e}")
        raise self.retry(exc=e, countdown=300)

