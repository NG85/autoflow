# 技术规格说明书：todo rebuild 族退役

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-10 |
| 变更窗口 | 2026-12-10 |
| 前置说明书 | `tsd/2026-12-10-todo-company-facts-handoff.md` |
| 对应 FSD | `fsd/2026-12-10-todo-rebuild-retire.md` |
| 关联服务 | backend |
| 关联功能模块 | `cron_jobs.rebuild_crm_todo_metrics`、`crm_todo_metrics_service`、admin todo-metrics |

## 1. 任务

`rebuild_crm_todo_metrics` 保留任务名与路由，函数直接返回：

```text
success=True, skipped=True
```

`CRM_TODO_METRICS_ENABLED` 默认 `False`；即使打开，beat 触发也是 no-op。

管理端 `POST /crm/todo-metrics/rebuild` 仍可入队，文档标明已退役并指向 metrics-export `POST /api/todo-metrics/sync`。

## 2. 服务

`CRMTodoMetricsService` rebuild 方法默认：

- `write_weekly=False`
- `write_assignee_facts=False`
- `write_company_facts=False`

全部为假时直接 `{"rows": 0}`，不查库或不写库（早退）。紧急补跑可显式打开开关。

`persist_company_no_due_date_stock_by_source` 不再被定时任务调用；方法保留。

## 3. 这次不改

- `send_sales_task_summary` → `persist_weekly_user_metrics`
- `aggregate_*` 汇总方法
- 表结构 / Alembic；不停 `crm_todos_weekly_metrics`
