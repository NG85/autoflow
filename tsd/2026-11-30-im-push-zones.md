# 技术规格说明书：企微卡片分区和钉钉分割线

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-11-30 |
| 变更窗口 | 2026-11-30 |
| 前置说明书 | 排版沿 `tsd/2026-11-25-im-card-layout.md`；企微周报周序沿 `tsd/2026-11-30-wecom-weekly-report-week.md` |
| 对应 FSD | `fsd/2026-11-30-im-push-zones.md` |
| 关联服务 | backend |
| 关联功能模块 | notification、crm/today_highlights、crm/leader_meeting_review、visit_record、crm/daily_report、crm/weekly_report |

用户可见行为见对应 FSD。没有新表、接口、迁移或任务。

## 1. 代码落点

| 职责 | 位置 |
| --- | --- |
| 企微横栏文案 | `backend/app/platforms/wecom/text_notice.py` 的 `_LABEL_KEY_VALUE`、`split_horizontal_label`。带「（N）」的入口灰字用原标签，蓝字用「N条」 |
| 企微今日重点分区 | `backend/app/services/today_highlights_wecom.py`。个人卡把「下周待确认」放进 `jump_links`。团队卡把「团队日报」「团队周报」改成跳转标题「昨日日报」「上周周报」，周一的上周拜访跳转标题是「上周拜访记录」 |
| 企微日周报精简卡 | `backend/app/platforms/wecom/kpi_notice.py` 的 `build_kpi_report_wecom_basic_card`。日期或周期只拼进标题。部门名只放 `desc`。正文留空 |
| 钉钉个人卡分区 | `backend/app/services/sales_today_highlights.py` 的 `render_dingtalk_markdown`。块之间是 `\n\n---\n\n` |
| 钉钉团队卡分区 | `backend/app/services/department_today_highlights.py` 的 `render_dingtalk_markdown`。`visit_watch.label` 为「上周」时，拜访对照正文进最后一块；否则进「今天和本周」 |
| 钉钉 CXO 分区 | `backend/app/services/company_today_highlights.py` 的 `render_dingtalk_markdown`。板块之间和底栏前都用分割线。企微正文走 `render_card_plain_text(..., include_titles=False)` |
| 钉钉例会复盘 | `backend/app/services/leader_meeting_review_card.py` 的 `render_dingtalk_markdown`。标题下和底部链接前各一条分割线 |
| 钉钉拜访复盘 | `backend/app/services/visit_record_recap_card.py` 的 `_dingtalk_text`，以及 `compose_recap_card_summary` 的钉钉分支。两段摘要之间用分割线。飞书分支仍是 `####` |
| 单测 | `backend/tests/test_today_highlights_wecom.py`、`backend/tests/test_wecom_push_client.py`、`backend/tests/test_sales_today_highlights.py`、`backend/tests/test_department_today_highlights.py`、`backend/tests/test_company_today_highlights.py`、`backend/tests/test_leader_insight_reports.py`、`backend/tests/test_leader_visit_watch.py`、`backend/tests/test_leader_meeting_review_card_push.py`、`backend/tests/test_visit_record_recap_card.py` |

企微引用标题截到 20 个字，跳转标题截到 16 个字。横栏灰字截到 8 个字。空的灰色说明不写入 `main_title.desc`。卡片不写 `source`。

钉钉团队卡的「当日」只在有当日报告链接时写出。当日和「团队本周」在同一块，中间不加分割线。空块不占一条分割线。

## 2. 这次不改

- `_report_page_url` 的周报仍取 `end_date`，没有则取 `report_date`。日报仍取 `report_date`。
- `reports.py` 的周报查询、周一今日重点 `_previous_iso_week` 不改。
- 飞书、Lark 的今日重点、例会复盘、拜访复盘组装不改。
- 评论、回复、任务创建的钉钉文本仍是普通首行，不走这些渲染函数。
- 收件人、计费、页面查询和链接筛选条件不改。
