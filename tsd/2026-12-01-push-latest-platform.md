# 技术规格说明书：一人多平台只发最新绑定的平台

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-01 |
| 变更窗口 | 2026-12-01 |
| 前置说明书 | `tsd/2026-11-09-visit-collaborator-leader.md` |
| 对应 FSD | `fsd/2026-12-01-push-latest-platform.md` |
| 关联服务 | backend；OAuth |
| 关联功能模块 | notification、visit_record、crm/daily_report、crm/weekly_report、crm/today_highlights |

用户可见行为见对应 FSD。没有新表、接口、迁移或任务。`oauth_accounts` 只读。

## 1. 代码落点

| 职责 | 位置 |
| --- | --- |
| 按人合并 | 新增 `backend/app/services/notification_recipient_identity.py` 的 `collapse_to_latest_platform(db_session, recipients, *, is_supported, priority=None)` |
| 解析 user_id | 条目自带 `user_id` / `userId` 时直接用。OAuth 汇报链返回的 leader 只有平台身份，按 `open_id`、`user_id_in_platform`、`union_id` 反查 `oauth_accounts`，且要求 provider 一致、只对应一个 user_id；查不到的条目按 `(platform, open_id)` 去重后原样保留 |
| 选平台 | 取此人全部 `oauth_accounts`，先用 `is_supported`（传 `_validate_platform_support`，企微要求已配置推送地址）过滤，再用 `select_latest_oauth_account` 取最新；改写条目的 `platform` 和 `open_id`（`oauth_push_receive_id`）。没有可推账号时保留原条目 |
| 拜访卡片、商机评估 | `platform_notification_service._collect_visit_record_recipients_and_groups` → `_collapse_visit_recipients`，带身份优先级。记录人条目在 `get_recipients_for_recorder` 里增加 `user_id` |
| 公司日报、周报 | `get_recipients_for_company_daily_report`、`get_recipients_for_company_weekly_report` 返回前调 `_collapse_personal_recipients`。CXO 今日重点、例会 CXO 卡片经 `resolve_company_highlight_recipients` 复用公司日报名单 |
| 部门日报、周报、今日重点 | `resolve_department_report_recipients` 对调用方传入的名单和 OAuth 部门负责人名单都调 `_collapse_personal_recipients`；档案兜底路径本来只取 `profile.oauth_user` |
| 单测与快照 | 快照 `backend/tests/snapshots/notification/` 下 `company__*`、`department_reports__recipients`、`visit_card__multi_platform_leader_and_cc` 更新；新增 `backend/tests/test_notification_snapshot_department_reports.py`。测试替身里 OAuth 汇报链不再带 userId，与真实接口一致 |

## 2. 这次不改

- `get_recipients_for_sales_daily_report`、`get_recipients_for_sales_task`、`recipients_from_user_ids`、`get_recipients_for_department_report_from_profile`：本来经 `profile.oauth_user` 或 `select_latest_oauth_account` 只取一个账号。
- 评论通知按 user_id 取人，不改。
- 群推送、OPS / DEMO 抄送不改。
- `select_latest_oauth_account` 的比较规则（`update_time`、`create_time`、`uid`）不改。
