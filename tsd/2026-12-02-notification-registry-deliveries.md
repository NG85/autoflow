# 技术规格说明书：推送场景登记册与发送记录

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-02 |
| 变更窗口 | 2026-12-02 |
| 前置说明书 | `tsd/2026-12-01-visit-card-no-local-fallback.md` |
| 对应 FSD | `fsd/2026-12-02-notification-registry-deliveries.md` |
| 关联服务 | backend |
| 关联功能模块 | notification、visit_record |

用户可见行为见对应 FSD。新增一张表、两个只读接口、一个定时任务和两个配置项。推送名单不变。

## 1. 代码落点

| 职责 | 位置 |
| --- | --- |
| 登记册 | `backend/app/services/notification_registry.py`：`SCENE_REGISTRY`（17 个 `SceneRegistration`）、`TARGET_KINDS`、各目的地的 pydantic 模型（`extra="forbid"`）、抑制规则模型。`scene_policy_model(scene)` 用 `create_model` 按场景收窄目标类型、`instance_role.roles`、可接替身份、变体和呈现选项，`audience_ref` 与内联 `audience` 互斥；`scene_policy_schema` 输出 JSON Schema。`notification_scene_catalog` 不改，目录内场景的变体从它读取 |
| 现行配置编译 | `compile_legacy_policy(scene)`：拜访上下文读 SiteSetting `visit_record_push_policy`，编译受众 `visit_card`（开启的身份、cc_rule、开启的群、`review_replaces()`）和呈现；`groups.replaces` 存在、brief 群不是文本时给 `warnings`。CXO 受众读 `report_push_policy` 的 `company_highlights.today_highlights.recipient_user_ids`，回退 `notification:daily_report_company:receive`。只读，不落库 |
| 接口 | `backend/app/api/routes/notification.py`：`GET /scenes` 改用 `scenes_payload()`（合并 `catalog_payload()` 的原有字段）；新增 `GET /scenes/{scene}`（`scene_detail_payload`，接受日报槽位别名，未知 404）、`GET /target-kinds`（`target_kinds_payload`）。权限都是 `notification:scenes:view` |
| 表 | `notification_deliveries`，模型 `backend/app/models/notification_delivery.py`。UUID 主键；列见 `backend/docs/notification-scenes.md`，另加 `target_name`。索引 `batch_id`；`(scene, entity_type, entity_id)`；`(target_id, created_at)`；`created_at`。迁移：TiDB `a3d7e2f9c1b4`（接 `c8e1a4f7b203`），PostgreSQL `e6b1c4a8d2f7`（接 `d9f2b5c8e314`） |
| 记录器 | `backend/app/services/notification_deliveries.py`：`DeliveryBatch` 收集行，`batch_id = sha256(scene|variant|entity_type|entity_id|trigger_key)[:32]`。`save()` 在 `begin_nested()` 里写入后 `commit()`，任何异常只打日志。`target_id` 个人取 `user_id`，没有时取 `open_id`；群取 `chat_id` |
| 拜访卡片接入 | `platform_notification_service.send_visit_record_notification` 新增 `trigger_key`；`_collect_visit_record_recipients_and_groups` 新增可选 `suppressed` 输出被接替的个人；个人发送函数和 review、brief 群发送函数新增可选 `deliveries`。`_send_card_to_group_chats`、`_send_text_to_group_chats`、`_send_content_to_group_chats` 新增可选逐群回调 `on_result`，不传时行为不变。`save_engine.push_visit_record_message` 新增 `revision_seq`，算 `trigger_key=rev:{n}`：回调带修订时用修订序号，否则用记录的 `revision_count`（首次为 0，partial_pushed 重推落回原批次） |
| 商机评估接入 | `visit_opportunity_review_push`：同样收集 `suppressed`；个人逐个记录；`report_markdown_dispatch._send_markdown_to_groups` 新增可选 `on_result`，按 chat_id 区分 review 群和 brief 群。`trigger_key=report:{report_id}`，没有时 `req:{uuid4}` |
| 清理 | `backend/app/tasks/cron_jobs.py` 的 `purge_notification_deliveries`；`backend/app/celery.py` 在 `NOTIFICATION_DELIVERIES_RETENTION_DAYS > 0` 时按 `NOTIFICATION_DELIVERIES_PURGE_CRON`（默认 `30 3 * * *`）注册，走 cron 队列 |
| 单测 | 新增 `backend/tests/test_notification_registry.py`、`backend/tests/test_notification_deliveries.py`；`backend/tests/notification_snapshot_support.py` 的测试库加建 `notification_deliveries`。快照文件不变 |

## 2. 这次不改

- 推送名单、卡片内容、开关、计费、旁路都不改；`card_push_status`、`recipients_count` 仍只算个人。
- 发送记录查询接口、`notification:deliveries:view` 权限在第 2 期做；本期 `billed` 恒为 false，`policy_version`、`audience_id`、`audience_version` 为空。
- 不新增策略版本表、受众版本表；场景详情里的生效策略是现行配置编译结果，`version` 为空。
- 其他场景（日周报、今日重点、例会、评论族等）还不写发送记录。
