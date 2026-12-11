# 功能规格说明书：todo 公司级事实改由 metrics-export 固化

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-10 |
| 变更窗口 | 2026-12-10 |
| 前置说明书 | `fsd/2026-12-09-crm-todo-items.md` |
| 关联服务 | backend；下游 metrics-export 公司价值看板 |
| 关联功能模块 | 销售任务周指标固化、销售任务周推送 |

## 1. 哪些结果会变

- 本服务定时/管理端补跑的销售任务指标固化，**默认不再写入** `crm_todo_metrics_facts` 的公司级行（`subject_type=company`）。公司级事实由 metrics-export 定时写入；公司价值看板读路径不变。
- 仍写入：`crm_todos_weekly_metrics`（含公司行）、assignee 级 facts。
- 销售任务周推送 **不再附带** 写无截止日期按来源的存量指标；该 weekly 写入改到指标固化任务里一并完成。推送卡片内容与接收人不变。

## 2. 验收

- 开启 `CRM_TODO_METRICS_ENABLED` 时，周表与 assignee facts 仍可更新；公司级 facts 不因本任务而变（除非显式传 `write_company_facts`）。
- 周日销售任务推送成功与否不依赖指标写入。
- 小时存量主路径在 metrics-export；本仓开关默认仍关闭，管理端补跑仅作紧急手段。
