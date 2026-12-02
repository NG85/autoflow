# 技术规格说明书：日报周报推送配置停写

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-02 |
| 变更窗口 | 2026-12-02 |
| 前置说明书 | `tsd/2026-12-02-notification-department-personal-pipeline.md` |
| 对应 FSD | `fsd/2026-12-02-notification-report-push-policy-retire.md` |
| 关联服务 | backend |
| 关联功能模块 | notification、site_settings |

用户可见行为见对应 FSD。没有新表、新迁移、新权限码、新接口。

## 1. 代码落点

| 职责 | 位置 |
| --- | --- |
| 写入拦截 | `admin_routes/site_setting.py` 的 `RETIRED_SETTINGS` 加 `report_push_policy`，`PUT` 返回 400 |
| 停写前提 | `report_push_policy` 的 7 个槽位（`POLICY_SLOTS`）都在 `PIPELINE_SCENES` 里。流水线方式下变体开关经 `CompanyRun.variant_enabled` 读生效策略；直接读 `override_user_ids` 的三处（`report_markdown_dispatch.resolve_markdown_targets`、`get_recipients_for_company_highlights`、`company_today_highlights._policy_recipient_ids`）只作现行一侧的受众或旧预览 |
| 文档 | `backend/docs/notification-scenes.md` 的拜访策略、部门与个人场景、日/周报变体三处改为已停写 |
| 单测 | `test_notification_policy_versions.test_site_settings_rejects_push_policy_writes` 覆盖两项旧配置被拒、普通配置可写；`test_notification_group_bindings` 的可写对照改用 `title`；`test_notification_department_personal_pipeline.test_highlights_switch_follows_policy_version_once_site_setting_is_frozen` 覆盖站点配置关闭时现行不发、发布策略切流水线后发送 |

## 2. 这次不改

- `report_push_policy` 的读取方（现行发送、`compile_legacy_policy`、旧预览 `GET /notification/preview`、"我的通知"列表、策略版本未写 `enabled` 时的回退）不动。
- 不删除站点配置项与默认值；现行路径在全部场景切到流水线并稳定后再删。
