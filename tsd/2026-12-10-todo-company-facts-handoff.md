# 技术规格说明书：todo 公司级 facts 移交 metrics-export

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-10 |
| 变更窗口 | 2026-12-10 |
| 前置说明书 | `tsd/2026-12-09-crm-todo-items.md` |
| 对应 FSD | `fsd/2026-12-10-todo-company-facts-handoff.md` |
| 关联服务 | backend |
| 关联功能模块 | `crm_todo_metrics_service`、`cron_jobs.rebuild_crm_todo_metrics`、`send_sales_task_summary` |

## 1. 服务参数

`CRMTodoMetricsService` 相关 rebuild / stock 方法增加 `write_company_facts: bool = False`。默认不写 company facts；仍写 weekly 与 assignee facts。

`persist_company_no_due_date_stock_by_source` 改为 **只写 weekly**。`persist_company_no_due_date_stock_by_source_to_facts` 保留紧急补跑。

## 2. 任务

- `rebuild_crm_todo_metrics`：存量周结束后调用 `persist_company_no_due_date_stock_by_source`（weekly by-source）。
- `send_sales_task_summary`：删除附带的 metrics persist。
- `persist_crm_todo_facts_hourly_stock`：文档标明主路径在 metrics-export；`CRM_TODO_FACTS_HOURLY_ENABLED` 默认仍为 `False`。

管理端 `POST /crm/todo-metrics/rebuild`、`POST /crm/todo-facts/hourly-stock/persist` 行为与上一致。

## 3. 这次不改

- 不改 `crm_todo_metrics_facts` / `crm_todos_weekly_metrics` 表结构与 Alembic。
- 不删除 Celery 任务名与路由，避免旧 beat 未知任务。
