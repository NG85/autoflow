# 技术规格说明书：销售今日重点周计划入口去重与开窗自动展示

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-28 |
| 变更窗口 | 2026-12-28 |
| 前置说明书 | `tsd/2026-12-25-sales-next-week-plan-url.md`、`tsd/2026-12-17-sales-weekly-plan.md`、`tsd/2026-12-16-sales-highlights-card-layout.md` |
| 对应 FSD | `fsd/2026-12-28-sales-highlights-weekly-plan-entry.md` |
| 关联服务 | backend |
| 关联功能模块 | `crm/today_highlights`、`crm/weekly_plan`、`notification` |

用户可见行为见对应 FSD。无新表、无数据库迁移、无 HTTP 接口字段变更。

## 1. 代码落点

| 职责 | 位置 |
| --- | --- |
| 开窗周期透传 | `backend/app/services/sales_today_highlights.py`：`_weekly_plan_entry_window` 返回值扩展为 `(entry_open, is_first_day, period_key)`；`handle_sales_today_highlights` 将 `weekly_plan_entry_open` 与 `weekly_plan_period_key` 写入 `assembled` |
| 周期优先级 | 同文件 `_next_week_plan_period_key` 按 `assembled["weekly_plan_period_key"]` → `assembled["weekly_plan_block"]["period_key"]` → `report_day` ISO 周顺序解析，统一经 `build_sales_weekly_plan_url(period_key)` 生成 `/v2/weekly-plan/{period_key}` |
| 单开关门控 | 同文件 `next_week_plan_link`：`weekly_plan_entry_open is True` 时只要 `SALES_WEEKLY_PLAN_ENABLED` 或 `SALES_HIGHLIGHTS_NEXT_WEEK_PLAN_ENABLED` 为真即返回入口；`weekly_plan_entry_open is False` 时恒返回 `None`（周计划关闭或非开窗日不推入口，防 404）；仅在未传入 `weekly_plan_entry_open` 的直接渲染场景兼容按 `SALES_HIGHLIGHTS_NEXT_WEEK_PLAN_ENABLED` + 周五判断 |
| 移除重复区块 | `sales_today_highlights.py` 的 `_build_sales_feishu_card`、`render_dingtalk_markdown` 与 `backend/app/services/today_highlights_wecom.py` 的 `build_sales_wecom_template_card` 均删除 `weekly_plan_block` 渲染分支，三端统一只渲染 `next_week_plan_link` |
| 空日强推保护 | `handle_sales_today_highlights` 无重点事项时，须同时满足 `next_week_plan_link(assembled)` 非空与 `_weekly_plan_forces_card(...)` 为真才推送 |
| 配置与文档 | `backend/app/core/config.py` 更新 `SALES_HIGHLIGHTS_NEXT_WEEK_PLAN_ENABLED` 注释；同步 `backend/docs/notification-scenes.md`、`backend/docs/workbench-today-highlights-frontend.md` |
| 单测 | `backend/tests/test_sales_today_highlights.py`、`backend/tests/test_crm_weekly_plan.py`：覆盖单开关开窗期三端唯一入口、跨周延后锁定周期指向、非开窗日隐藏及关闭周计划时即使旧开关打开也不出入口 |

## 2. 这次不改

- `crm_weekly_plan_card_service.safe_weekly_plan_card_block` 与 `highlights_for_viewer` 返回的 `weekly_plan_block`、`GET /admin/weekly-plan/card-blocks` 保持不变。
- `department_today_highlights.py`、`company_today_highlights.py` 不接入周计划填写入口。
- 周计划表单、周六提醒、preview/正式报告独立推送链路不变。
