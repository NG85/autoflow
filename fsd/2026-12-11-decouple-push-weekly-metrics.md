# 功能规格说明书：todo 统计与销售任务周推送全面收口下线

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-11 |
| 变更窗口 | 2026-12-11 |
| 前置说明书 | `fsd/2026-12-10-todo-rebuild-retire.md` |
| 关联服务 | backend；metrics-export（接管全部 todo 周期/小时指标写入） |
| 关联功能模块 | 销售任务周推送、销售任务周指标、小时存量快照 |

## 1. 哪些结果会变

- 本仓全部三类 todo 统计/周推送定时任务均已下线，不再注册到 Celery Beat，执行时直接返回 `skipped`：
  - `rebuild_crm_todo_metrics`（todo rebuild 族）
  - `persist_crm_todo_facts_hourly_stock`（无截止日期按来源小时快照）
  - `send_sales_task_summary`（销售任务周总结推送及推送族 weekly）
- 公司级 todo facts、小时存量快照与推送族 weekly（`completed` / `overdue` / `next_week` / `cancelled` / `no_due_date`）统一由 `metrics-export` 独立定时与手动接口写入。
- `crm_todos_weekly_metrics`、`crm_todo_metrics_facts` 表结构不变；日报/拜访/今日重点对 `crm_todo_items` 的只读业务查询及 `CRM_SALES_TASK_PAGE_URL` 链接不变。

## 2. 验收

- 即使旧环境配置了 `CRM_SALES_TASK_ENABLED=true`、`CRM_TODO_METRICS_ENABLED=true` 或 `CRM_TODO_FACTS_HOURLY_ENABLED=true`，Celery Beat 均不再注册对应任务。
- 旧 beat 残留消息或管理端触发上述三个任务，均返回 `success=True, skipped=True`，不推卡也不写表。
- `metrics-export` 独立定时与手动接口正常写入公司级 facts、小时存量与推送族周指标。
