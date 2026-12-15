# 技术规格说明书：todo 统计与销售任务周推送全面收口下线

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-11 |
| 变更窗口 | 2026-12-11 |
| 前置说明书 | `tsd/2026-12-10-todo-rebuild-retire.md` |
| 对应 FSD | `fsd/2026-12-11-decouple-push-weekly-metrics.md` |
| 关联服务 | backend；下游 metrics-export |
| 关联功能模块 | `celery.py`、`cron_jobs`、`admin_routes.crm_task`、`admin_routes.crm_todo_metrics` |

## 1. 调度与任务

- `backend/app/celery.py`：
  - `send_sales_task_summary`、`rebuild_crm_todo_metrics`、`persist_crm_todo_facts_hourly_stock` 均不再注册到 `app.conf.beat_schedule`；若旧环境仍设对应 `*_ENABLED=true`，仅打 info 日志说明已下线。
  - 保留三者在 `task_routes` 中的路由映射，避免旧 beat / 队列残留消息报未知任务。
- `backend/app/tasks/cron_jobs.py`：
  - 三个任务均保留任务名与入参签名，统一改为 no-op stub，返回 `{"success": True, "skipped": True, ...}`。
  - 清理原仅由 `send_sales_task_summary` 使用的私有辅助函数（`_get_sales_tasks_from_crm_todo_items`、`_get_assignee_key_and_name_from_data`、`_count_cancelled_tasks`、`_count_no_due_date_tasks`、`_analyze_crm_todo_items`）及 `TodoDataSourceType` 与对应无效 import。
- 管理端路由：
  - `POST /crm/sales-task/trigger-task`（`admin_routes/crm_task.py`）标明下线并指引 `metrics-export` `POST /api/todo-metrics/sales-weekly-sync`。
  - `POST /crm/todo-metrics/rebuild` 与 `POST /crm/todo-facts/hourly-stock/persist`（`admin_routes/crm_todo_metrics.py`）均标明退役，入队后将 `skipped`，分别指引 `metrics-export` `POST /api/todo-metrics/sync` 与 `POST /api/todo-metrics/hourly-stock`。

## 2. 服务与配置

- `backend/app/core/config.py`：保留历史开关与 cron 字段避免旧环境变量校验报错，均标注已下线；`CRM_SALES_TASK_PAGE_URL` 继续供任务跳转链接使用。
- `CRMSalesTaskStatisticsService.persist_weekly_user_metrics` 与 `CRMTodoMetricsService` 写方法保留供极端情况手工补跑，本仓无任何定时或接口写路径。
- `aggregate_department_weekly_summary`、`aggregate_company_weekly_summary` 以及 `CRMStatisticsService._query_crm_todo_items_due_on_date`（日报只读）保持不变。

## 3. 这次不改

- 不改 `crm_todos_weekly_metrics` / `crm_todo_metrics_facts` 表结构与 Alembic 迁移。
- 不删除三个 Celery 任务名与队列路由，避免旧 beat / 队列残留报未知任务。
- 不影响 `sales_task_created` 即时通知与 `CRM_SALES_TASK_PAGE_URL` 链接拼装。
