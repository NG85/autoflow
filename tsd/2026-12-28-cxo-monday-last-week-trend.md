# 技术规格说明书：CXO 周一今日重点增加上周经营趋势

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-28 |
| 前置说明书 | `tsd/2026-12-23-leader-cxo-week-execution-footer.md`、`tsd/2026-11-18-cxo-highlights-card-summary.md` |
| 对应 FSD | `fsd/2026-12-28-cxo-monday-last-week-trend.md` |
| 关联服务 | backend |
| 关联功能模块 | `crm/today_highlights`、`crm/review`、`notification` |

用户可见行为见对应 FSD。无新表、无数据库迁移、无 HTTP 接口字段变更。

## 1. 数据

读已有表 `crm_review_cxo_report`，不改表结构。

| 条件 | 取值 |
| --- | --- |
| `report_level` | `company` |
| `period` | 推送日的上个周日所在 ISO 周，格式 `YYYY-Www` |
| 多行 | 按 `report_date`、`updated_at`、`id` 倒序取一条 |
| 摘要 | `summary` |
| 跳转 | `session_id` |

部门级 `report_level=department` 不读。不按 `report_status` 过滤。

上个周日：推送日之前最近的一个周日。周一取昨天。

## 2. 代码落点

| 职责 | 位置 |
| --- | --- |
| 上个周日与周期 | `backend/app/services/company_today_highlights.py` 的 `last_sunday`、`previous_iso_week_period` |
| 读报告 | 同文件 `load_last_week_company_cxo_report`。仅周一查询。无行、无 `session_id` 或拼不出链接时返回空。查库失败记日志并返回空，不阻断原卡片 |
| 发卡 | `handle_company_today_highlights` 仅在业务日是周一时读取。结果放进 `assembled.last_week_trend`，入口插到 `report_entries` 第一项。两槽都空但有上周经营趋势时仍发卡 |
| 飞书 / Lark / 钉钉 | `_section_bodies` 每块写标题、摘要和 `[查看详情](url)`。周一先写上周经营趋势。`render_card_link_line` 返回空，飞书不再把报告入口放到底栏 footer |
| 企微 | `build_cxo_wecom_template_card` 仍用 `report_entries` 做跳转，文案仍是模块名。上周经营趋势在第一项，整卡打开它。正文先放这块摘要 |
| 链接 | 上周经营趋势用 `build_review_session_report_url`，路径 `/v2/business/weekly-insight?sessionId=&agent=insight`。`build_review_session_page_url` 仍只拼 `sessionId`，供报告链接再追加 `agent=insight` |
| 单测 | `backend/tests/test_company_today_highlights.py` |

## 3. 接口与页面

`GET /crm/today-highlights/company` 不增加字段，仍只返回公司人效和重点商机盘点。经营洞察页沿用现有 `/v2/business/weekly-insight?sessionId=&agent=insight`。

## 4. 不改的路径

- 周三、周五不查上周经营趋势。
- 底栏「公司本周执行」仍是任务、拜访、例会。
- 周计划正式报告仍是独立推送，不进今日重点卡。
- 收件人、调度、计费、运维抄送和演示旁路不变。旁路卡片与主卡同一份组装结果。
