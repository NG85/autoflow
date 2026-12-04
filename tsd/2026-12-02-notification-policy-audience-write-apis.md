# 技术规格说明书：推送策略与受众的编辑、抄送规则管理

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-02 |
| 变更窗口 | 2026-12-02 |
| 前置说明书 | `tsd/2026-12-02-notification-group-bindings-visit-cutover.md` |
| 对应 FSD | `fsd/2026-12-02-notification-policy-audience-write-apis.md` |
| 关联服务 | backend |
| 关联功能模块 | notification、visit_record、site_settings |

用户可见行为见对应 FSD。新增一张表、14 个接口；抄送规则 `event_type` 数据迁移；`visit_record_push_policy` 写入拦截。没有新权限码（读用 `notification:scenes:view`，写用 `notification:policy:edit`）。

## 1. 代码落点

| 职责 | 位置 |
| --- | --- |
| 表与迁移 | 模型 `NotificationAudienceVersion`（`backend/app/models/notification_policy.py`）：`notification_audience_versions`（audience_id、name、context_type、version、body JSON、is_active、created_by、note、created_at；唯一 `(audience_id, version)`，索引 `(audience_id, is_active)`）。迁移：TiDB `d2b8f4c6a1e3`（接 `c7f3a9e2d4b6`），PostgreSQL `b9e5a2d7c3f1`（接 `a8d4e1f6c2b9`）。同一迁移 `UPDATE notification_cc_rules SET event_type='visit_record' WHERE event_type='visit_record_card'`，downgrade 反向 |
| 受众解析 | `notification_policy_store.py`：`ResolvedAudience`、`active_audience_row`、`legacy_audience`（`visit_card` 由拜访场景编译，`cxo` 由 `company_highlights` 编译）、`resolve_audience`。`build_policy(..., db_session=)` 对 `audience_ref` 先读表里的生效版本，再用现行配置编译的受众；`load_active_policy` 传入会话。表读取用 `_read_safely`（真实 `Session` 时 `begin_nested`，失败返回空，表没建时回退现行配置） |
| 版本写入 | 新增 `backend/app/services/notification_policy_versions.py`：`save_policy_version` / `activate_policy_version`、`create_audience` / `save_audience_version` / `activate_audience_version`、`fork_audience`、`audience_detail` / `list_audiences`、`referencing_scenes`（有生效版本看 `audience_ref`，没有看 `reg.default_audience`）。`validate_audience_body` 用每个引用场景的 `scene_policy_model` 校验，没有引用时同上下文至少一个场景能通过。`sample_diff` 对 `PREVIEW_SCENES` 取 `CRMSalesVisitRecord.id` 倒序的样本跑 `resolve_visit_audience` 并 `diff_destinations`。`_same_audience` 先校验补齐缺省值再比较，决定是否需要 `confirm_access_change`。错误统一 `PolicyWriteError(status_code, detail)`：422 `{message, errors[path,message,type,scene]}`，409 `{reason, ...}`（`version_conflict` / `active_version_conflict` / `access_change_unconfirmed` / `audience_exists`） |
| 抄送规则 | `notification_cc_rule.py` 加 `EVENT_TYPE_VISIT_RECORD`、`LEGACY_EVENT_TYPES`、`event_types_for_scene`；仓库 `list_enabled_rules_for_recorder(scene=…)` 用 `event_type IN (...)`；`resolve_visit_record_cc_recipients(scene=…)`。新增 `backend/app/services/notification_cc_rules.py`：`list_rules`、`create_rule` / `update_rule` / `delete_rule`（`_validate` 按范围清理无关字段、校验用户存在；`impact` 用生效策略里有 `cc_rule` 目标的同上下文场景；`_audit` 写 `notification_config_audit_logs`，`target_type=cc_rule`）、`match_rules`（复用 `_resolve_recorder_department_id`、`merge_recipient_scopes`、`_profile_to_recipient`）。错误 `CcRuleError(status_code)` |
| 场景读接口 | `scenes_payload(db_session)`、`scene_detail_payload(scene, db_session)` 用 `load_active_policy` 展示实际生效的策略和受众版本，加 `legacy_warnings`；不传会话时与之前一样按现行配置 |
| 接口 | `routes/notification.py`：场景版本保存 / 生效、`fork-audience`，受众列表 / 详情 / 新建 / 版本保存 / 生效，抄送规则列表 / 新建 / 修改 / 删除 / 命中预览。`_policy_write_call`、`_cc_rule_call` 把服务错误转成 `HTTPException`。`POST /preview` 的草稿也传会话解析 `audience_ref`；差异标签统一用 `DIFF_LABELS`。请求模型在 `notification_schemas.py`（`NotificationPolicyVersionCreateRequest`、`NotificationVersionActivateRequest`、`NotificationAudienceCreateRequest`、`NotificationAudienceVersionCreateRequest`、`NotificationForkAudienceRequest`、`NotificationCcRuleCreateRequest`、`NotificationCcRuleUpdateRequest`） |
| 写入拦截 | `admin_routes/site_setting.py` 的 `RETIRED_SETTINGS` 加 `visit_record_push_policy`，`PUT` 返回 400 |
| 单测 | 新增 `backend/tests/test_notification_policy_versions.py`。`notification_snapshot_support.py` 建 `notification_audience_versions`，SQLite 下 `BigInteger` 编译为 `INTEGER`（让抄送规则等 BigInteger 主键能自增），世界里抄送规则默认 `event_type=visit_record`。`test_notification_registry.py` 场景读接口传会话；`test_notification_group_bindings.py` 的写入拦截用例改用 `report_push_policy` 作为仍可写的配置。快照无变化 |

## 2. 这次不改

- 日报、周报、今日亮点、CXO 卡不接流水线、影子、计费、旁路（4b）；`report_push_policy` 仍可在站点配置里写。这些场景的策略版本可以保存，但不影响发送，样本差异返回 `supported=false`。
- `used_for_access` 只做确认门槛；页面授权仍按现有逻辑，4b 接入 CXO 名单后才读受众版本。
- 那 10 家 `replaces` 写错位置的租户不做数据修正，`legacy_warnings` 提示。
- 抄送规则不做版本，不改收集算法和优先级。
- 前端页面不在本期。
