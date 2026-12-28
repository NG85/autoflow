# 功能规格说明书：销售周五今日重点下周计划链接

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-25 |
| 变更窗口 | 2026-12-25 |
| 前置说明书 | `fsd/2026-12-16-sales-highlights-card-layout.md`、`fsd/2026-12-17-sales-weekly-plan.md` |
| 关联服务 | backend；飞书 / Lark / 钉钉 / 企微 |
| 关联功能模块 | `crm/today_highlights`、`crm/weekly_plan`、`notification` |
| 前端接入 | `backend/docs/workbench-today-highlights-frontend.md` |

本文件只改销售个人今日重点周五「下周计划」入口打开的页面。开关、展示条件和卡片其它区块不改。历史说明书不改。

## 1. 这次做什么

`SALES_HIGHLIGHTS_NEXT_WEEK_PLAN_ENABLED` 打开后，周五个人卡「下周行动」里的「下周计划」打开该周期的周计划页 `/v2/weekly-plan/{period_key}`。例如 2026-12-25 所在周打开 `/v2/weekly-plan/2026-W52`。不再打开原来的占位页，也不停在周计划列表 `/v2/weekly-plan`。

周期优先用卡片上已算出的周计划填写区块周期；没有该区块时，用业务日所在 ISO 周。开窗期间周计划填写区块打开同一周期页。

## 2. 验收

- 开关打开且业务日是周五时，「下周计划」链接路径是 `/v2/weekly-plan/{period_key}`。
- 业务日 2026-12-25 时，该链接是 `/v2/weekly-plan/2026-W52`。
- 开关关闭时，卡片仍不出现「下周行动」。
- 周计划填写区块的链接仍带同一周期。
