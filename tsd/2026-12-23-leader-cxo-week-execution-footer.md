# 技术规格说明书：负责人和 CXO 今日重点底栏本周执行

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-23 |
| 前置说明书 | `tsd/2026-12-16-sales-highlights-card-layout.md`、`tsd/2026-11-30-im-push-zones.md` |
| 对应 FSD | `fsd/2026-12-23-leader-cxo-week-execution-footer.md` |
| 关联服务 | backend |
| 关联功能模块 | `crm/today_highlights`、`notification` |

无新表、无数据库迁移、无 HTTP 接口字段变更。

## 1. 代码落点

| 职责 | 位置 |
| --- | --- |
| 飞书底栏共用组装 | `backend/app/services/today_highlights_format.py` 新增 `feishu_week_button_row`、`append_week_execution_footer`：分割线、灰字标题、小按钮 |
| 团队底栏口径与文案 | `backend/app/services/department_today_highlights.py`：`WEEK_SECTION_TITLE="团队本周执行"`，按钮文案改为「任务」「拜访」「例会」；`_week_visit_button`、`_meeting_review_button` 去掉周一过滤；`card_footer_buttons` 每天返回三项 |
| 团队飞书 / 钉钉 | 同文件 `render_card_sections` 不再把底栏标题放进正文块；`deliver_department_highlight_card` 与演示抄送在飞书卡末尾调用 `append_week_execution_footer`；钉钉仍用 `**团队本周执行**` 加一行蓝链 |
| CXO 底栏 | `backend/app/services/company_today_highlights.py` 新增 `card_footer_buttons`：任务不带 `owner_name`，拜访不带部门名，例会复用本周例会列表；`render_dingtalk_markdown` 在报告入口后追加「公司本周执行」；`_feishu_highlight_card` 追加灰字底栏 |
| 企微横栏 | `backend/app/services/today_highlights_wecom.py`：团队卡把底栏三项写成 `("团队本周执行", 文案, url)`；CXO 卡 `horizontal_links` 放 `("公司本周执行", 文案, url)` |
| 单测 | `backend/tests/test_department_today_highlights.py`、`test_company_today_highlights.py`、`test_today_highlights_wecom.py`、`test_leader_visit_watch.py` |

## 2. 不改的路径

- 销售个人卡仍走 `sales_today_highlights.card_action_buttons`，标题仍是「本周执行情况」。
- 团队拜访对照、日报 / 周报、需介入出口、CXO 报告槽位与空卡跳过条件不变。
- 页面查询 `GET /crm/today-highlights/departments`、`GET /crm/today-highlights/company` 不返回底栏按钮。
- 推送开关、受众、计费、运维 / 演示抄送触发条件不变。
