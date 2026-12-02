# 技术规格说明书：部门群绑定、客户群与拜访卡片切换

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-02 |
| 变更窗口 | 2026-12-02 |
| 前置说明书 | `tsd/2026-12-02-notification-pipeline-shadow.md` |
| 对应 FSD | `fsd/2026-12-02-notification-group-bindings-visit-cutover.md` |
| 关联服务 | backend |
| 关联功能模块 | notification、visit_record、site_settings |

用户可见行为见对应 FSD。新增两张表、五个接口，拜访卡片接入切换。没有新权限码。

## 1. 代码落点

| 职责 | 位置 |
| --- | --- |
| 表 | 模型 `backend/app/models/notification_group_binding.py`：`notification_group_bindings`（department_id、department_name、include_children、group_type、platform、client_id、chat_id、name、enabled、sort_order、created_by、updated_by、created_at、updated_at；索引 department_id、`(platform, chat_id)`）；`notification_config_audit_logs`（target_type、target_id、action、operator、before JSON、after JSON、note、created_at）。迁移：TiDB `c7f3a9e2d4b6`（接 `b5e8c1d4f7a2`），PostgreSQL `a8d4e1f6c2b9`（接 `f8c2d5a1e9b3`）。迁移里读 `site_settings.department_group_chats`，`_binding_rows` 按顺序导入，缺 platform 或 chat_id 的丢弃（旧逻辑也匹配不上） |
| 绑定读写 | `backend/app/services/notification_group_bindings.py`：`load_group_entries`（启用的绑定转回旧配置格式，带 `binding_id`；有会话时在 `begin_nested` 里读，失败抛出）；`entry_usable_by_current_app`（飞书 / Lark / 钉钉要求 client_id 等于应用 id；企微要求 `WECOM_PUSH_BASE_URL`）；`tenant_push_platform`；`create_binding` / `update_binding` / `delete_binding`（`_validate`、`impact`、`_audit`，`GroupBindingError` 带状态码）；`import_legacy_entries` 与迁移同一套映射；`query_entity_groups` 原生 SQL 读 `feishu_customer_group`，`begin_nested` 内执行，异常返回空 |
| 群匹配 | `PlatformNotificationService._get_department_group_chats_config(db_session)`：真实 `Session` 或无会话时读绑定表（无会话用 `_open_session`），读失败回退 `_get_legacy_department_group_chats`；单测替身会话直接读旧配置。`_get_group_chats_by_department`、`get_department_names_with_review_group` 改用 `entry_usable_by_current_app`，其余匹配逻辑不动 |
| 写入拦截 | `app/api/admin_routes/site_setting.py`：`RETIRED_SETTINGS` 里的配置 `PUT` 返回 400 |
| entity_group | `notification_pipeline.py`：`VisitSubject` 加 `account_id`、`opportunity_id`（`build_visit_subject(opportunity_id=…)` 优先于记录上的值）；`_resolve_entity_group` 先商机后客户（`fallback_to_account`），角色 `entity_group`、呈现取策略，平台定不了进 `PipelineResult.skipped_groups` 并记 `platform_unresolved`，没群记 `no_entity`；`add_suppressed` 同时写跳过的群；`preview_payload` 加 `skipped_groups`。商机评估把请求的 `opportunity_id` 传入 subject |
| 影子公共函数 | `notification_pipeline.run_shadow(db_session, deliveries, visit_record, legacy_presentation=…, opportunity_id=…)`；商机评估 `_run_shadow` 改为调用它 |
| 拜访卡片切换 | `PIPELINE_SCENES` 加 `visit_record`；`get_cutover_mode` 对真实会话用 `begin_nested`。`send_visit_record_notification` 非重推时读 cutover：`pipeline` 走 `_resolve_visit_record_via_pipeline`（流水线解析、按 role 分 review / brief 群、`add_suppressed`、批次带策略版本），卡片配置由 `_push_policy_from_presentation` 从策略呈现换算（brief 群 `text` 对应 legacy）；`shadow` 在保存发送记录后（含找不到人的分支）调 `_run_visit_record_shadow`，用发送前深拷贝的记录（模板变量准备会原地改写协同人），现行呈现由 `_legacy_visit_presentation` 给出，与 `compile_legacy_policy` 一致 |
| 接口 | `routes/notification.py`：`GET`/`POST /group-bindings`、`PATCH`/`DELETE /group-bindings/{binding_id}`、`GET /entity-groups`。请求模型 `NotificationGroupBindingCreateRequest`、`NotificationGroupBindingUpdateRequest` 在 `notification_schemas.py` |
| 单测 | 新增 `backend/tests/test_notification_group_bindings.py`；`notification_snapshot_support.py` 建两张新表，世界里的群配置经迁移脚本的 `_binding_rows` 导入，`department_group_chats` 站点配置读取返回空（确保读的是绑定表），`_open_session` 指向测试会话。快照只有企微群三处变化（`department_groups__matching_matrix`、`visit_card__wecom_legacy`、`visit_card__wecom_recap_lite`） |

## 2. 这次不改

- `visit_record_push_policy` 站点配置仍可写；没有策略版本、受众版本的写接口（第 4 期）。
- 那 10 家把 `replaces` 写在 `groups` 下的租户保持现在实际生效的缺省接替，影子按此比对；修正意图放到第 4 期。
- `entity_owner` 仍记为 `kind_not_available`；`entity_group` 只开放给商机评估，拜访卡片的可用目标不变。
- `feishu_customer_group` 只读，不复制到绑定表；群已解散或机器人被移出时按发送失败记录。
- 拜访卡片重推、批次重推、计费、旁路不改。
