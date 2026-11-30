# 技术规格说明书：企微周报查看报告按结束日周序

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-11-30 |
| 变更窗口 | 2026-11-30 |
| 前置说明书 | `tsd/2026-11-11-wecom-bot-push.md` |
| 对应 FSD | `fsd/2026-11-30-wecom-weekly-report-week.md` |
| 关联服务 | backend |
| 关联功能模块 | notification、crm/weekly_report |

用户可见行为见对应 FSD。没有新表，没有迁移，没有新接口，没有新任务。

## 1. 代码落点

| 职责 | 位置 |
| --- | --- |
| 周报页 year/week | `backend/app/platforms/wecom/kpi_notice.py` 的 `_report_page_url` |
| ISO 周 | 同文件的 `_iso_year_week` |
| URL | `build_team_weekly_report_url`、`build_company_weekly_report_url` |
| 单测 | `backend/tests/test_wecom_push_client.py` |

周报 scope 取模板变量 `end_date`，没有则取 `report_date`，再 `isocalendar()`。不再用 `start_date`。日期无法解析时年和周为 0，URL 为空，精简卡不发出。日报 scope 仍用 `report_date`。

## 2. 这次不改

- `generate_crm_weekly_report` 拉数仍用统计周 `end_date` 的 ISO 周。
- `reports.py` 的团队周报、公司周报查询：未传报告日时用上一完整周结束日；调用方传入报告日时仍用该日的 ISO 周。
- 周一今日重点 `_previous_iso_week` 仍是业务日减 7 天。
- 周跟进 `period` 仍由结束日格式化。
- 收件人、计费、飞书模板卡不变。
