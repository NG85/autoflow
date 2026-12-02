# 技术规格说明书：公司级推送接入流水线

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-02 |
| 变更窗口 | 2026-12-02 |
| 前置说明书 | `tsd/2026-12-02-notification-policy-audience-write-apis.md` |
| 对应 FSD | `fsd/2026-12-02-notification-company-scenes-pipeline.md` |
| 关联服务 | backend |
| 关联功能模块 | notification、crm_statistics、company_today_highlights、leader_meeting_review |

用户可见行为见对应 FSD。没有新表、新迁移、新权限码、新接口；`POST /notification/preview` 的请求体加一个可选字段。

## 1. 代码落点

| 职责 | 位置 |
| --- | --- |
| 策略模型 | `notification_registry.scene_policy_model`：有目标类型的场景，`variants.<v>` 用 `VariantSetting` 子类，多一个可选内联 `audience`。`compile_legacy_policy` 给公司日报、周报编译场景受众（`oauth_permission`）和 Markdown 变体受众（`named_users` + `fallback_permission`），受众 id 为 `inline` |
| 生效策略 | `notification_policy_store.ActivePolicy` 加 `legacy_variants`（现行配置的变体开关）、`variant_setting`、`variant_enabled`（版本没写时沿用现行）、`audience_for(variant)`、`access_audience()`（只有一个变体时按该变体）、`audience_label(variant)`。`build_policy` 统一填 `legacy_variants`。`PIPELINE_SCENES` = `VISIT_PIPELINE_SCENES` ∪ `COMPANY_PIPELINE_SCENES`，`PREVIEW_SCENES` 同 |
| 登记册声明 | `BillingSpec`（variant、unit、scenario、trace_key 模板、condition、quota_check）、`BypassSpec`（variant、path、ops_cc、demo_source），`PATH_CARD` / `PATH_EMPTY_TEXT` / `PATH_MARKDOWN` / `PATH_PLACEHOLDER`；`SceneRegistration.billing` / `bypass`；`billing_spec`、`bypass_spec`；场景详情输出 `billing`、`bypass`。`BILLING_PER_RUN` 改为 `BILLING_PER_CONTEXT = "per_context"`。`_report_billing` 给公司 / 部门日报、周报的 `kpi_card` 和 `summary_md` / `visit_report` 声明同一个 scenario 和 trace_key |
| 计费段 / 旁路段 | 新增 `backend/app/services/notification_stages.py`：`bypass_params`、`billing_trace_key`、`bill_context`（调 `feishu_billing_facade.report_billing_usage`，`log_context` 默认等于 trace）、`per_recipient_billing`（返回 `today_highlights_billing` 的 audience 和是否预查额度）。卡片计费：`crm_statistics_service` 的公司日报、部门日报和 `cron_jobs` 周报任务的公司周报、部门周报改调 `bill_context`，条件判断仍在原处。Markdown 计费：`daily_summary_push.handle_daily_summary`、`report_ready_push.handle_report_ready` 每个主体在有正文且 `success_count > 0` 后调 `bill_context`（`review_detail=REVIEW_REPORT_HOST`，操作人为空）。同一主体同一期只计一次靠 `deterministic_trace_id(module_key, trace_key)`。发送前检查：`billing_gate(scene, variant)`（声明了 `quota_check` 才检查；`is_scenario_enabled` 为假返回 `billing_scenario_disabled`、`success=true`，`check_billing_quota` 不通过返回 `insufficient_quota`、`success=false`），两个 Markdown 处理函数在变体开关之后调用 |
| 公司解析器 | 新增 `backend/app/services/notification_company.py`：`resolve_company_audience`（`oauth_permission` → `company_permission_recipients`；`named_users` → `recipients_from_user_ids`，空名单走 `fallback_permission`；请求名单收窄；`preference_filter` 按登记册偏好、部门为空；返回 `CompanyAudience(users=None/[]/list, opted_out, unavailable)`）。`CompanyRun`：`start`（读切换模式和生效策略，读失败回退 legacy）、`variant_enabled`、`recipients(legacy)`（pipeline 用解析器，否则调现行函数）、`filter_preference`（记下被滤掉的人）、`finish`（写 `DeliveryBatch`，shadow 时 `_shadow` 用 `diff_destinations` 比对并 `record_shadow_run`）。`access_members`（授权用：名单 user_id + 权限持有人）。`company_result` / `company_preview_payload` 给预览和样本差异 |
| 发送接入 | `platform_notification_service`：新增 `company_permission_recipients`（公司日报 / 周报两个取人函数改为调它，`type`、`department` 按 `_COMPANY_PERMISSION_RECIPIENT`），`_start_company_kpi_run`、`_company_kpi_recipients`、`_card_bypass_kwargs`、`_text_bypass_kwargs`、`_iso_text`；`_send_notifications_by_platform` 与 `send_text_notification_to_recipients` 加 `demo_cc_source`、`mirror_demo`（默认行为不变）。`report_markdown_dispatch.resolve_markdown_targets(run=)`；`daily_summary_push`、`report_ready_push` 公司分支建 `CompanyRun` 并用 `bypass_params`；`company_today_highlights.handle_company_today_highlights` 用 `CompanyRun`、`per_recipient_billing`、`bypass_params`；`leader_meeting_review_cxo_card.handle_leader_meeting_review_cxo_card` 用 `CompanyRun`（`entity_type=leader_meeting_insight`）。`report_push_policy.kpi_card_disabled_result` |
| 授权 | `company_today_highlights._viewer_is_recipient`、`viewer_is_company_highlight_recipient(..., scene=)` 改读 `access_members`；`leader_meeting_review_actions.viewer_can_read_cxo_extracts` 传 `SCENE_LEADER_MEETING_REVIEW_CXO_CARD` |
| 预览与样本差异 | `routes/notification.py` 的 `POST /preview` 对公司场景走 `_company_preview_data`（`record_id` 非必填；只有 `narrow_only` 场景用 `context.recipient_user_ids`）。`notification_policy_versions.sample_diff` 对公司场景走 `_company_sample_diff`（按变体）。版本保存 / 生效的授权变化判断改比 `access_audience()`。`notification_pipeline.preview_payload` 把 `suppressed_by=opted_out` 的人放进 `opted_out` |
| 发送记录常量 | `notification_deliveries`：`SUPPRESSED_BY_OPTED_OUT`、`ENTITY_COMPANY`、`ENTITY_LEADER_MEETING_INSIGHT` |
| 单测 | 新增 `backend/tests/test_notification_company_pipeline.py`（解析与现行一致、三种模式发送一致且影子零差异、影子差异、流水线按版本发送、变体开关、变体受众、预览、授权、计费与旁路声明，含各变体 trace_key 相同）。`test_daily_summary_push.py`、`test_report_ready_push.py` 截获计费：公司 / 部门 Markdown 发出正文计一次，占位不计；计费场景未开通、额度不足时不发送。调整：`test_daily_report_billing_on_delivery.py` 同时截获 facade 的计费；`test_company_today_highlights.py` 授权用例补 `report_push_policy.load_report_push_policy` 和 `_read_safely` 的替身，取人替身改为 `company_permission_recipients`；`test_demo_cc.py`、`test_leader_meeting_review_*.py` 的替身接受新关键字；`test_notification_pipeline.py` 不支持预览的例子改用 `sales_daily`；`test_notification_policy_versions.py` CXO 名单的样本差异现在 `supported=true`。快照无变化 |

## 2. 这次不改

- 部门日报 / 周报 / 今日重点、销售个人日报 / 今日重点不接流水线；部门日报 / 周报的计费已走登记册，旁路仍写死在原处；部门今日重点和销售个人的计费不动。- `report_push_policy` 仍可写；`report_push_policy` 停写放到部门和个人场景有策略版本之后。
- 变体受众只支持内联，不支持变体级 `audience_ref`。
- 公司场景不做批次重推。按上下文计费的发送记录不标 `billed`（计费在统计任务里、发送之后）。
- 已知差异保持（见对应 FSD）。
