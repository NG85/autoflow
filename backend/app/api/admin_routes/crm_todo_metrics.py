import logging
from typing import Optional

from fastapi import APIRouter, Body

from app.api.deps import CurrentSuperuserDep

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/crm/todo-metrics/rebuild")
def trigger_rebuild_crm_todo_metrics(
    user: CurrentSuperuserDep,
    week_start: Optional[str] = Body(None, description="已忽略（任务已退役）"),
    week_end: Optional[str] = Body(None, description="已忽略（任务已退役）"),
):
    """
    销售任务 rebuild 族指标固化 —— 已退役。

    阶段 B：公司级 facts 由 metrics-export 写入；本接口入队后任务直接 skipped。
    请改用 metrics-export：POST /api/todo-metrics/sync
    """
    if not user.is_superuser:
        return {"code": 403, "message": "权限不足，只有超级管理员可以触发此任务", "data": {}}

    try:
        from app.tasks.cron_jobs import rebuild_crm_todo_metrics

        logger.info(
            "用户 %s 触发已退役的销售任务指标补跑（将 skipped）week=%s~%s",
            getattr(user, "id", ""),
            week_start,
            week_end,
        )

        task = rebuild_crm_todo_metrics.delay(
            week_start_str=week_start,
            week_end_str=week_end,
        )

        return {
            "code": 0,
            "message": "任务已退役：入队后将 skipped；公司级 facts 请走 metrics-export",
            "data": {
                "task_id": task.id,
                "status": "PENDING",
                "skipped_expected": True,
                "week_start": week_start,
                "week_end": week_end,
            },
        }
    except Exception as e:
        logger.exception(f"触发销售任务指标补跑任务失败: {e}")
        return {"code": 500, "message": "触发任务失败", "data": {}}


@router.post("/crm/todo-facts/hourly-stock/persist")
def trigger_persist_crm_todo_facts_hourly_stock(
    user: CurrentSuperuserDep,
):
    """
    销售任务 facts 小时级存量快照 —— 已退役。

    本接口入队后任务直接 skipped；请改用 metrics-export：
    POST /api/todo-metrics/hourly-stock
    """
    if not user.is_superuser:
        return {"code": 403, "message": "权限不足，只有超级管理员可以触发此任务", "data": {}}

    try:
        from app.tasks.cron_jobs import persist_crm_todo_facts_hourly_stock

        logger.info(
            "用户 %s 触发已退役的销售任务 facts hourly 存量快照任务（将 skipped）",
            getattr(user, "id", ""),
        )

        task = persist_crm_todo_facts_hourly_stock.delay()

        return {
            "code": 0,
            "message": "任务已退役：入队后将 skipped；小时级存量快照请走 metrics-export",
            "data": {
                "task_id": task.id,
                "status": "PENDING",
                "skipped_expected": True,
            },
        }
    except Exception as e:
        logger.exception(f"触发销售任务 facts hourly 存量快照任务失败: {e}")
        return {"code": 500, "message": "触发任务失败", "data": {}}
