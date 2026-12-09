# 技术规格说明书：推送流水线、影子比对与批次重推

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-02 |
| 变更窗口 | 2026-12-02 |
| 前置说明书 | `tsd/2026-12-02-notification-registry-deliveries.md` |
| 对应 FSD | `fsd/2026-12-02-notification-pipeline-shadow.md` |
| 关联服务 | backend |
| 关联功能模块 | notification、visit_record |

用户可见行为见对应 FSD。新增三张表、八个接口、两个权限码。默认 `legacy`，推送名单不变。

## 1. 代码落点

| 职责 | 位置 |
| --- | --- |
| 表 | 模型 `backend/app/models/notification_policy.py`：`notification_policy_versions`（scene、version、body JSON、is_active、created_by、note、created_at；唯一 `(scene, version)`，索引 `(scene, is_active)`）；`notification_scene_cutovers`（scene 唯一、mode、note、updated_by、updated_at、`shadow_runs`、`shadow_diff_runs`、`last_shadow_at`、`last_diff_at`）；`notification_delivery_payloads`（batch_id 唯一、scene、payload JSON、created_at，索引 created_at）。`notification_deliveries` 加索引 `(mode, scene, created_at)`。迁移：TiDB `b5e8c1d4f7a2`（接 `a3d7e2f9c1b4`），PostgreSQL `f8c2d5a1e9b3`（接 `e6b1c4a8d2f7`） |
| 策略与切换 | `backend/app/services/notification_policy_store.py`：`load_active_policy`（生效版本，否则 `compile_legacy_policy`）、`build_policy`（内联受众或 `audience_ref`；ref 只认现行编译出的受众 id）、`validate_policy_body`（`scene_policy_model` 校验，错误转字段路径）、`list_policy_versions`；`get_cutover_mode`（读不到、非 `PIPELINE_SCENES` 一律 legacy）、`set_cutover_mode`（换 mode 清零计数）、`record_shadow_run`、`cutover_payload`（近 7 天影子差异行数和批次数）。`PIPELINE_SCENES={visit_opportunity_review}`，`PREVIEW_SCENES` 另含 `visit_record` |
| 流水线 | `backend/app/services/notification_pipeline.py`：`build_visit_subject`/`load_visit_subject`（记录人 profile、部门、部门祖先链）；`scope_matches`；`resolve_visit_audience` 复用 `get_recipients_for_recorder`（按 roles 过滤）、`_get_collaborative_participants_recipients`、`resolve_visit_record_cc_recipients`+`_supported_cc_recipients`、`_collapse_visit_recipients`、`_get_group_chats_by_department`（review 群先于 brief 群，按 (platform, chat_id) 去重），再按 `suppress` 规则抑制；`entity_group`、`entity_owner` 本期记为 `kind_not_available`。`legacy_destinations`/`diff_destinations` 比对 (target_type, target_id, platform) 与呈现；`shadow_batch` 生成 `mode=shadow` 的差异行；`preview_payload` |
| 商机评估接入 | `visit_opportunity_review_push.handle_visit_opportunity_review_push`：先读 cutover；`pipeline` 走 `_push_via_pipeline`；否则现行路径，`shadow` 时在保存发送记录后调 `_run_shadow`（现行找不到人时也比对），异常只打日志。现行呈现视为 `markdown`。各路径保存载荷（record_id、content、title、delivery、opportunity_id、report_id）。个人发送异常的记录改为 `retryable=True`；新增 `resend_batch` |
| 批次载荷与查询 | `notification_deliveries.py`：`MODE_SHADOW` 与三种差异状态；`save_batch_payload`（同一 batch 覆盖）、`load_batch_payload`；`query_deliveries`、`batch_rows`、`latest_by_target`（按 (target_type, target_id) 取最后一次）、`batch_detail`；`purge_expired_deliveries` 同时删载荷；`build_models` 写入应用侧 `created_at` |
| 批次重推 | `backend/app/services/notification_retry.py`：`retry_batch` 取 live 行中最后一次为失败、`retryable` 的个人；`rebuild_recipients` 用 `collapse_to_latest_platform` 改投最新账号，没账号的记失败、`retryable=False`。按场景分派：商机评估 `resend_batch`；拜访卡片 `routes.notification.resend_visit_record_card_batch`，以失败快照形状调用 `push_visit_record_message(retry_failed_recipients=…)`，`revision_seq` 取自 trigger_key，总人数取 `card_push_delivery` 已存值；结果 `is_retry` 且批次修订等于记录当前 `revision_count` 时回写 `card_push_status`（修订推送同时写修订表）。不调计费 |
| 拜访卡片载荷 | `routes.notification._handle_visit_record_card_push` 非重推时保存 `visit_tasks`、`is_revised`、`revision_seq`，batch_id 与 `push_visit_record_message` 算法一致 |
| 接口 | `routes/notification.py`：`POST /preview`、`GET /deliveries`、`GET /deliveries/batches/{batch_id}`、`POST /deliveries/batches/{batch_id}/retry`、`GET /scenes/{scene}/versions`、`GET`/`PUT /scenes/{scene}/cutover`、`GET /shadow-diffs`。请求模型 `NotificationPolicyPreviewRequest`、`NotificationCutoverUpdateRequest` 在 `notification_schemas.py` |
| 权限 | `notification_types.py`：`PERM_NOTIFICATION_DELIVERIES_VIEW = "notification:deliveries:view"`、`PERM_NOTIFICATION_POLICY_EDIT = "notification:policy:edit"`，已在 OAuth 登记 |
| 单测 | 新增 `backend/tests/test_notification_pipeline.py`；`notification_snapshot_support.py` 测试库加建三张新表。快照文件不变 |

## 2. 这次不改

- 现行推送路径、名单、卡片内容、计费、旁路不改；拜访卡片只能预览，不能切换（第 3 期）。
- 没有写策略版本、受众版本的接口，没有受众表；`audience_ref` 只认现行编译出的受众（第 4 期）。
- 偏好、计费阶段在拜访上下文里为空操作：商机评估不计费、不接受个人退订。
- 场景列表与详情里的 `active_policy` 仍取现行编译结果，不读版本表。
- 原 `GET /notification/preview`、`POST /visit-records/{record_id}/requeue` 不变。
- 原批次 `target_id` 为 open_id、重推时解析到 user_id 的人，新旧两行不会合并为同一目的地。
