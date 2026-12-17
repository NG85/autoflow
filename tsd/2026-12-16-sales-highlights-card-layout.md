# 技术规格说明书：销售个人今日重点卡片改版

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-16 |
| 前置说明书 | `tsd/2026-11-25-im-card-layout.md`、`tsd/2026-11-30-im-push-zones.md` |
| 对应 FSD | `fsd/2026-12-16-sales-highlights-card-layout.md` |
| 关联服务 | backend |
| 关联功能模块 | `crm/today_highlights`、`notification` |

无新表、无数据库迁移、无 HTTP 接口字段变更。

## 1. 代码落点

| 职责 | 位置 |
| --- | --- |
| 下周计划待开发页 URL | `backend/app/utils/push_page_urls.py` 新增 `build_sales_next_week_plan_url(report_date)`，当前占位路径 `/v2/today-highlights/next-week-plan?date={day}`，前端定稿后仅更新此处 |
| 销售卡片标题与常量 | `backend/app/services/sales_today_highlights.py`：新增 `sales_card_title` 输出 `我的今日重点｜YYYY-MM-DD 周X`（三端与演示旁路共用）；常量更新为 `WEEK_TASK_LINK_LABEL="任务"`、`WEEK_FOLLOWUP_LINK_LABEL="拜访"`、`WEEK_MEETING_LINK_LABEL="例会"`、`WEEK_SECTION_TITLE="本周执行情况"`、`NEXT_WEEK_PLAN_TITLE="下周行动"`、`NEXT_WEEK_PLAN_LINK_LABEL="下周计划"`、`TODAY_FOCUS_TITLE="今日关注"`、`TODAY_FOCUS_LINK_LABEL="查看今日其他重点"`、`NO_HIGHLIGHTS_TITLE="暂无重点事项"`；`_immediate_heading` 输出 `立即处理`（不带总数） |
| 销售出口链接 | 同文件新增 `_sales_section_exit_link`，1 条输出 `[查看详情](url)`，多于 1 条输出 `[还有 X 条立即处理](url)`；不改动 `today_highlights_base._section_exit_link`，避免影响团队卡 |
| 主卡三态路由 | 同文件新增 `_primary_card_section` 与 `_focus_item_head_and_why` / `_focus_item_lines`：按 `immediate`（立即处理）→ `focus`（今日关注）→ `empty`（暂无重点事项）决定三端主卡标题、单条摘要与出口链接 |
| 移除蓝链 | 同文件 `card_blue_links` 返回 `[]`（保留函数签名兼容既有调用方与测试） |
| 销售写接口白名单 | `backend/app/services/sales_immediate_actions.py` 新增 `ACTIONABLE_ITEM_TYPES`（`KEY_FINDING` / `OPEN_RISK`）与 `_is_actionable`；`load_own_highlight_item`、`save_sales_highlight_decisions` 统一拦截，feedback / promote / decisions 不再接受 `NEXT_WEEK_ACTION_CANDIDATE` |
| 周五下周行动板块开关 | `backend/app/core/config.py` 与 `.env.example` 新增 `SALES_HIGHLIGHTS_NEXT_WEEK_PLAN_ENABLED: bool = False`；`sales_today_highlights.next_week_plan_link` 开关关闭时直接返回 `None`，三端自动隐藏；开启且 `is_friday(report_day)` 时返回 `(NEXT_WEEK_PLAN_LINK_LABEL, url)` |
| 底栏本周执行三块 | 同文件 `shows_week_visits` 恒返回 `True`；`week_followup_link` 移除周一过滤；新增 `week_meeting_link` 复用 `build_leader_meeting_review_list_url`；`card_action_buttons` 每天按「任务、拜访、例会」顺序返回三项 |
| 飞书 / Lark 卡片组装 | 同文件抽取 `_build_sales_feishu_card` 与 `_feishu_button_row`，`_demo_cc_sales_highlight` 与 `deliver_highlight_card` 共用：分割线上方承载主区与周五加粗「下周行动」+「下周计划」小按钮；分割线下方仅放灰字「本周执行情况」与三枚常驻小按钮 |
| 企微 `text_notice` | `backend/app/platforms/wecom/text_notice.py` 的 `_LABEL_KEY_VALUE` 新增 `任务` / `拜访` / `例会` → `("本周执行", ...)`；`backend/app/services/today_highlights_wecom.py` 更新 `build_sales_wecom_template_card`：主标题复用 `sales_card_title`，`desc` 按三态输出 `立即处理` / `今日关注` / `暂无重点事项`，`jump_list` 放出口及（开关开启时的）周五「下周行动」，`horizontal_links` 仅放本周执行三项 |
| 单测 | `backend/tests/test_sales_today_highlights.py`、`backend/tests/test_today_highlights_wecom.py`、`backend/tests/test_wecom_push_client.py` |

## 2. 退场与不改的路径

- `sales_today_highlights.py` 的 `SECTION_ORDER` 与 `_CARD_KEY_SECTION` 移除 `next_week_confirm`（`NEXT_WEEK_ACTION_CANDIDATE`），无论是否周五均不再纳入组装与页面返回，由周五「下周计划」替代。
- `highlights_payload`、`highlights_for_viewer` 响应结构不变，页面 API `GET /crm/today-highlights/sales` 继续返回 `immediate_today` 与 `open_risks`。
- `extract_todo_proposals._SALES_ELIGIBLE` 移除 `NEXT_WEEK_ACTION_CANDIDATE`；`platforms/wecom/text_notice.py` 的「下周待确认」标签与 `backend/docs` 两处「下周待确认」说明同步清理。
- `department_today_highlights.py`、`company_today_highlights.py` 与 `today_highlights_base.py` 不受影响。
- 推送开关、受众过滤、计费上报与演示旁路触发条件不变。
