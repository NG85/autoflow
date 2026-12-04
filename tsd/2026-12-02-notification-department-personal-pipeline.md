# 技术规格说明书：部门与个人推送接入流水线

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-02 |
| 变更窗口 | 2026-12-02 |
| 前置说明书 | `tsd/2026-12-02-notification-company-scenes-pipeline.md` |
| 对应 FSD | `fsd/2026-12-02-notification-department-personal-pipeline.md` |
| 关联服务 | backend |
| 关联功能模块 | notification、crm_statistics、department_today_highlights、sales_today_highlights |

用户可见行为见对应 FSD。没有新表、新迁移、新权限码、新接口；`POST /notification/preview` 的请求体加两个可选字段；`GET /notification/preferences` 团队今日重点每人一项。

## 1. 代码落点

| 职责 | 位置 |
| --- | --- |
| 策略模型 | `notification_registry.InstanceRoleTarget` 加可选 `require_permission`。新常量 `DEPARTMENT_INSTANCE_ROLES = ("department_leader",)`、`ROLE_DEPARTMENT_LEADER`、`ROLE_SELF`。部门日报 / 周报 `allowed_kinds` 加 `instance_role`，团队今日重点改为只允许 `instance_role`，两者 `instance_roles=department_leader`。`compile_legacy_policy`：`_department_report_body`（负责人 + 团队权限、review 报告群、`group_replaces_all`；Markdown 变体有名单时写 `named_users`）、`_personal_body`（团队今日重点 `department_leader`；销售 `self`，`kpi_card` 变体加个人日报权限） |
| 切换范围 | `notification_policy_store`：`DEPARTMENT_PIPELINE_SCENES`、`PERSONAL_PIPELINE_SCENES` 并入 `PIPELINE_SCENES`（`PREVIEW_SCENES` 同） |
| 登记册声明 | 部门日报 / 周报的 Markdown 变体声明 `BypassSpec`（`PATH_MARKDOWN`：`ops_cc=True`、`department daily report` / `department weekly report`；`PATH_PLACEHOLDER`：不抄送）；`daily_summary_push`、`report_ready_push` 部门分支改用 `bypass_params` |
| 公共 run | `notification_company.CompanyRun` 加 `replaced`（被群接替）、`excluded`（不在受众里）、`group_results` 与 `on_group(group, error)` 回调；`finish(..., groups=)` 写群行（没有回调的群记 `failed`、`error=not sent`）和三类跳过；`_shadow` 改调可覆盖的 `_pipeline_result()`。`notification_deliveries` 新增 `ENTITY_DEPARTMENT`、`ENTITY_USER`、`SUPPRESSED_BY_NOT_IN_AUDIENCE` |
| 部门解析器 | 新增 `backend/app/services/notification_department.py`：`DepartmentSubject`（部门名、查群用部门 id、退订部门 id、调用方给的负责人）、`resolve_department_audience`（`department_leader` → `resolve_department_report_recipients` + `_filter_recipients_by_receive_permission`；`named_users` / `oauth_permission` 同公司；`department_group` → `_get_group_chats_by_department`；部门级作用域按本部门及祖先链、人员级作用域按人筛；先偏好后 `group_replaces_all`，与现行顺序一致）、`department_result`、`DepartmentRun.for_department` / `resolve(legacy_users, legacy_groups, legacy_opt_out)` |
| 按人解析器 | 新增 `backend/app/services/notification_personal.py`：`admits`（变体受众里有收这个角色的 `instance_role`，作用域按主人档案部门匹配，`require_permission` 走 `_filter_recipients_by_receive_permission`）、`personal_result`、`PersonalRun.for_owner(scene_run, ...)`（模式与策略取自场景级 run）/ `resolve(owner, legacy_admits, legacy_opt_out)` 返回 `(recipient, skip_reason)` |
| 发送接入 | `platform_notification_service`：部门 kpi 走 `_start_department_kpi_run`、`_department_kpi_audience`；`_send_report_to_department_review_groups_or_recipients` 与文本版加 `groups`、`on_group`（传了 `groups` 表示受众已解析，群和个人都发；不传沿用"有群只发群"），拆出 `_department_report_destinations`、`_department_review_report_groups`、`_no_department_report_recipients`、`_department_group_result`、`_merge_department_results`。`get_recipients_for_sales_daily_report` 加 `required_permission`（默认个人日报权限）；`send_sales_daily_report_notification` 取未筛的本人，经 `PersonalRun` 按现行权限或生效受众判断。`report_markdown_dispatch`：`resolve_markdown_targets` 部门分支走 `run.resolve`，`_needs_department`、`department_run`；`send_markdown_messages` 加 `on_group`，群和个人都给时都发。`daily_summary_push`、`report_ready_push` 变体开关读场景级 `CompanyRun`，部门每行建 `DepartmentRun`。`sales_today_highlights`、`department_today_highlights` 每个主人建 `PersonalRun`，拜访对照路径 `_visit_only_leader_buckets(scene_run=)`；需介入路径被跳过又没被拜访对照补回的负责人最后记一次跳过 |
| 退订粒度 | `SceneSpec` 加 `preference_by_department`（部门日报 / 周报为真）。`is_opted_out` 对不按部门的场景忽略行上的部门，任一条匹配变体的 `receive=false` 即退订。`upsert_preference` 对这类场景把部门置空，只写一条本人设置。订阅 / 退订未在线上开启，无存量数据，不迁移。`notification_preview.list_eligible_preference_targets` 按 `_scene_receive` 给团队今日重点出一项（`department_id=""`）。`department_today_highlights._leader_opt_out` 两条路径共用，`PersonalRun` / `personal_result` / `preference_filter` 去掉 `opt_out_department_ids` |
| 预览与样本差异 | `NotificationPreviewContext` 加 `department_name`、`user_id`。`routes/notification.py`：`_department_preview_resolver`、`_personal_preview_resolver`、`_context_preview_data`。`notification_policy_versions.sample_diff`：`_department_samples`、`_personal_samples`、`_context_sample_diff` |
| 单测 | 新增 `backend/tests/test_notification_department_personal_pipeline.py`（部门 kpi 三种模式一致且影子零差异、有群 / 无群 / 退订记录、影子差异、去掉接替规则、变体开关、部门 Markdown 三种模式一致含指定名单、部门旁路声明、销售 kpi 三种模式一致与按策略权限发送、按人准入的角色 / 作用域 / 权限、退订记录、预览、样本差异、上下文缺失 422、部门发送记录实体；销售今日重点与团队今日重点在真实会话上三种模式一致且影子零差异、计费标记、本人退订两条路径都挡且只记一条、流水线按策略作用域记 `not_in_audience`，只替换抽取表读取、发卡与计费上报；团队今日重点保存设置不带部门、"我的通知"只出一项）。`test_notification_delivery_preference.py` 加部门场景不认别的部门行、团队今日重点退订不分部门。`test_notification_pipeline.py` 不支持切换 / 预览的例子改用 `weekly_followup_comment`。快照无变化 |

## 2. 这次不改

- `report_push_policy` 仍可写，停写单独做。
- 部门 kpi_card、销售个人日报卡片、两类今日重点的计费与抄送路径不动（只是部门 Markdown 旁路改由登记册声明）。
- 部门和按人场景不做批次重推；按上下文计费的发送记录不标 `billed`。
- 已知差异保持（见对应 FSD）。
