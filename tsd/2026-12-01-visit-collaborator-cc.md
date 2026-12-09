# 技术规格说明书：协同人同时命中抄送规则时按抄送收卡

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-01 |
| 变更窗口 | 2026-12-01 |
| 前置说明书 | `tsd/2026-11-09-visit-collaborator-leader.md` |
| 对应 FSD | `fsd/2026-12-01-visit-collaborator-cc.md` |
| 关联服务 | backend |
| 关联功能模块 | notification、visit_record |

用户可见行为见对应 FSD。没有新表、接口、迁移或任务。和 `fsd/2026-12-01-push-latest-platform.md` 共用同一个合并步骤，同一次发版。

## 1. 代码落点

| 职责 | 位置 |
| --- | --- |
| 合并收件人 | `backend/app/services/platform_notification_service.py` 的 `_collect_visit_record_recipients_and_groups`。记录人、leader、协同人、抄送先全部收进候选列表，再调 `_collapse_visit_recipients` 按人合并，最后按 `replaces` 接替。原来先合并协同人、抄送按 `open_id` 跳过已存在者的写法删除（`_merge_visit_record_cc_recipients` 改为 `_supported_cc_recipients`） |
| 身份优先级 | 沿用 `_VISIT_RECORD_RECIPIENT_TYPE_PRIORITY`：recorder 0、leader 1、configured_cc 2、collaborative_participant 3。作为 `priority` 传给 `collapse_to_latest_platform` |
| 按人合并 | `backend/app/services/notification_recipient_identity.py` 的 `collapse_to_latest_platform`，见 `tsd/2026-12-01-push-latest-platform.md` |
| 收件人带 user_id | 抄送 `visit_record_cc_resolver._profile_to_recipient`、协同人 `_get_collaborative_participants_recipients` 的条目增加 `user_id` |
| 单测与快照 | `backend/tests/test_notification_snapshot_visit_card.py` 的 `collaborator_also_cc`、`collaborator_also_cc_with_review_group` 两份快照更新；`backend/tests/test_visit_record_cc_collect.py`、`backend/tests/test_visit_record_cc_resolver.py` 保持通过 |
| 文档 | `backend/docs/visit-record-cc-rules.md` 的推送优先级、Step 5、测试要点和决策记录 |

## 2. 这次不改

- 抄送规则匹配、`merge_recipient_scopes` 的 cc_scope 取舍（user > department > global）不改。
- `_kept_despite_review_group`：按人抄送始终保留，其余按 `replaces`，不改。
- `_send_visit_record_to_individual_recipients` 仍按优先级排序、以 `(platform, open_id)` 兜底去重。
- 群匹配、卡片种类选择、计费不改。
