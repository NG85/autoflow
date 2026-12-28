"""CRM 定时任务统一入口（兼容门面，按业务域拆分为 app.tasks.cron.*）。"""

from sqlmodel import Session
from app.core.db import engine

from app.tasks.cron.common import (
    _check_billing_quota_for_task,
    _task_skipped_because_disabled,
    _report_task_usage_once,
    purge_notification_deliveries,
    create_crm_daily_datasource,
)
from app.tasks.cron.daily_and_highlights import (
    _DAILY_REPORT_SCENARIOS,
    _daily_report_types_to_run,
    _HIGHLIGHT_AUDIENCES,
    _parse_highlights_report_date,
    _highlights_push_summary,
    _highlights_push_failed,
    _push_one_today_highlights,
    _selected_highlight_audiences,
    push_crm_today_highlights,
    generate_crm_daily_statistics,
)
from app.tasks.cron.weekly_report import (
    generate_crm_weekly_report,
)
from app.tasks.cron.weekly_followup import (
    generate_crm_weekly_followup_summary,
    send_crm_weekly_followup_leader_engagement_report,
)
from app.tasks.cron.writeback_and_metrics import (
    crm_visit_records_writeback,
    rebuild_crm_visit_metrics,
)
from app.tasks.cron.weekly_plan import (
    crm_weekly_plan_tick,
    crm_weekly_plan_open,
    crm_weekly_plan_remind,
    crm_weekly_plan_lock,
    crm_weekly_plan_preview_report,
    crm_weekly_plan_report,
    crm_weekly_plan_preview_push,
    crm_weekly_plan_report_push,
    crm_weekly_plan_ai,
)

__all__ = [
    "Session",
    "engine",
    "_check_billing_quota_for_task",
    "_DAILY_REPORT_SCENARIOS",
    "_task_skipped_because_disabled",
    "_daily_report_types_to_run",
    "_HIGHLIGHT_AUDIENCES",
    "_parse_highlights_report_date",
    "_highlights_push_summary",
    "_highlights_push_failed",
    "_push_one_today_highlights",
    "_selected_highlight_audiences",
    "purge_notification_deliveries",
    "push_crm_today_highlights",
    "_report_task_usage_once",
    "create_crm_daily_datasource",
    "generate_crm_daily_statistics",
    "generate_crm_weekly_report",
    "generate_crm_weekly_followup_summary",
    "send_crm_weekly_followup_leader_engagement_report",
    "crm_visit_records_writeback",
    "rebuild_crm_visit_metrics",
    "crm_weekly_plan_tick",
    "crm_weekly_plan_open",
    "crm_weekly_plan_remind",
    "crm_weekly_plan_lock",
    "crm_weekly_plan_preview_report",
    "crm_weekly_plan_report",
    "crm_weekly_plan_preview_push",
    "crm_weekly_plan_report_push",
    "crm_weekly_plan_ai",
]
