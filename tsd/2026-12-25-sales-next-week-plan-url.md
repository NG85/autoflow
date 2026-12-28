# 技术规格说明书：销售周五今日重点下周计划链接

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-25 |
| 前置说明书 | `tsd/2026-12-16-sales-highlights-card-layout.md`、`tsd/2026-12-17-sales-weekly-plan.md` |
| 对应 FSD | `fsd/2026-12-25-sales-next-week-plan-url.md` |
| 关联服务 | backend |
| 关联功能模块 | `crm/today_highlights`、`crm/weekly_plan`、`notification` |

无新表、无数据库迁移、无 HTTP 接口字段变更。

## 1. 代码落点

| 职责 | 位置 |
| --- | --- |
| 下周计划 URL | `backend/app/services/sales_today_highlights.py` 的 `next_week_plan_link` 改为调用 `build_sales_weekly_plan_url(period_key)`，路径 `{host}/v2/weekly-plan/{period_key}`。周期优先取 `weekly_plan_block.period_key`，否则用业务日 ISO 周。飞书、钉钉、企微仍走同一入口 |
| 占位函数 | 删除 `backend/app/utils/push_page_urls.py` 的 `build_sales_next_week_plan_url` |
| 单测 | `backend/tests/test_sales_today_highlights.py`、`backend/tests/test_today_highlights_wecom.py`。业务日 `2026-10-09` 对应 `2026-W41` |

## 2. 不改的路径

- `SALES_HIGHLIGHTS_NEXT_WEEK_PLAN_ENABLED` 默认仍关闭；关闭时三端都不出「下周行动」。
- 周计划填写区块继续用 `build_sales_weekly_plan_url(period_key)`。
- 团队卡、CXO 卡不接入这个入口。
- `/v2/weekly-plan` 仍是工作台周计划列表入口，不再作为周五卡片「下周计划」跳转目标。
