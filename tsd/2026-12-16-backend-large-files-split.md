# 技术规格说明书：后端首批大文件模块化拆分

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-16 |
| 变更窗口 | 2026-12-16 |
| 前置说明书 | `tsd/2026-12-16-backend-hardening-and-perf.md` |
| 对应 FSD | `fsd/2026-12-16-backend-large-files-split.md` |
| 关联服务 | backend |
| 关联功能模块 | `notification`、`crm`、`tasks` |

纯内部代码模块化重构，无新表、新迁移、新权限码、新接口，用户可见行为、API Schema 与 Celery 队列路由完全不变。

## 1. 代码落点

| 拆分对象 | 位置与结构 |
| --- | --- |
| 跨平台推送服务（4,920 → 152 行门面） | `app/services/platform_notification_service.py` 组合 6 个 Mixin 并保留历史符号重导出；子模块位于 `app/services/platform_notification/`：`_compat.py`（`pns_module()` 兼容单测 patch）、`helpers.py`（347 行）、`cc_mixin.py`（459 行）、`transport_mixin.py`（959 行）、`recipients_mixin.py`（820 行）、`visit_record_mixin.py`（1,152 行）、`report_mixin.py`（834 行）、`comment_and_generic_mixin.py`（608 行） |
| 通知与推送管理路由（1,877 → 6 模块子包） | 原 `app/api/routes/notification.py` 拆分为 `app/api/routes/notification/` 包：`__init__.py`（129 行，聚合 `router` 并全量重导出 80 个符号）、`_compat.py`（`notification_routes_module()` 兼容单测 patch）、`common.py`（73 行）、`push_handlers.py`（917 行）、`scenes_and_preview.py`（294 行）、`deliveries.py`（159 行）、`policies_and_audiences.py`（248 行）、`rules_groups_and_preferences.py`（293 行） |
| CRM 路由 Pydantic 模型（1,753 → 4 模块子包） | 原 `app/api/routes/crm/models.py` 拆分为 `app/api/routes/crm/models/` 包：`__init__.py`（223 行，全量重导出 105 个符号）、`visit_record.py`（725 行）、`report_and_document.py`（184 行）、`weekly_followup.py`（278 行）、`review.py`（584 行） |
| CRM 定时任务（1,740 → 60 行门面） | `app/tasks/cron_jobs.py` 重导出 9 个任务、辅助函数与 `Session`/`engine`；子模块位于 `app/tasks/cron/`：`_compat.py`（`cron_jobs_module()` 兼容单测 monkeypatch）、`common.py`（85 行）、`daily_and_highlights.py`（278 行）、`weekly_report.py`（713 行）、`weekly_followup.py`（418 行）、`writeback_and_metrics.py`（326 行）；全部任务显式声明 `name="app.tasks.cron_jobs.<原任务名>"` |
| 单测对齐 | `tests/test_visit_record_card_push_integration.py`：`test_resend_visit_record_card_batch_ignores_legacy_visit_tasks_in_payload` 的 mock 目标对齐 `app.services.visit_record_card_resend` |

## 2. 这次不改

- 不改动任何业务规则、卡片模板、Schema 字段、校验逻辑或 Celery 调度/路由配置。
- 不改动其余大文件（`crm_review_service.py`、`save_engine.py`、`crm_statistics_service.py`、`crm_weekly_followup_service.py` 等），留待后续随业务迭代按需推进。
