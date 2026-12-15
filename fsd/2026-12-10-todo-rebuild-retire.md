# 功能规格说明书：todo rebuild 族指标固化退役

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-10 |
| 变更窗口 | 2026-12-10 |
| 前置说明书 | `fsd/2026-12-10-todo-company-facts-handoff.md` |
| 关联服务 | backend；metrics-export（公司级 facts） |
| 关联功能模块 | 销售任务周指标固化、销售任务周推送 |

## 1. 哪些结果会变

- 销售任务 **rebuild 族**定时固化（`rebuild_crm_todo_metrics`）不再写入任何周表或事实表行，触发后直接跳过。
- 公司价值看板依赖的公司级 todo 事实继续由 metrics-export 固化，路径不变。
- 销售任务周推送仍写入周表中的 `completed` / `overdue` / `next_week` / `cancelled` / `no_due_date`（推送族），卡片行为不变。

## 2. 验收

- 管理端或 Celery 触发 rebuild 任务返回 `skipped`，不新增 rebuild 族 weekly / assignee facts。
- 周日销售任务推送仍落推送族周指标。
- 公司价值 todo 周趋势仍可读（依赖 metrics-export）。
