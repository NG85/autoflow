import logging
from sqlmodel import Session
from typing import Any

from app.core.config import settings
from app.core.db import engine
from app.celery import app
from app.services.feishu_billing_facade import (
    FEATURE_NOT_ENABLED_MESSAGE,
    BillingScenario,
    check_billing_quota,
    check_billing_quota_for_scenarios,
    report_billing_usage,
)

logger = logging.getLogger("app.tasks.cron_jobs")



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


def _report_task_usage_once(scenario: BillingScenario, trace_key: str, review_detail: str) -> None:
    report_billing_usage(
        scenario,
        review_detail=review_detail,
        trace_key=trace_key,
        log_context=f"trace_key={trace_key}",
    )


@app.task(name="app.tasks.cron_jobs.purge_notification_deliveries", ignore_result=True)
def purge_notification_deliveries():
    """删除超过 NOTIFICATION_DELIVERIES_RETENTION_DAYS 的推送发送记录。"""
    from app.services.notification_deliveries import purge_expired_deliveries

    with Session(engine) as session:
        deleted = purge_expired_deliveries(
            session, retention_days=settings.NOTIFICATION_DELIVERIES_RETENTION_DAYS
        )
    logger.info("Purged %s notification deliveries", deleted)
    return {"deleted": deleted}


@app.task(name="app.tasks.cron_jobs.create_crm_daily_datasource", bind=True, max_retries=3, ignore_result=True)
def create_crm_daily_datasource(self):
    """CRM 实体每日入库已停用。保留任务名，避免旧的 beat 消息打到 worker 后报未知任务。"""
    logger.info("CRM entity datasource sync is disabled; skip create_crm_daily_datasource")
    return {"skipped": True, "reason": "crm_entity_index_disabled"}

