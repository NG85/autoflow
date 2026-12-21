# 技术规格说明书：后端代码审查第三阶段架构收敛与去重

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-16 |
| 变更窗口 | 2026-12-16 |
| 前置说明书 | `tsd/2026-12-16-backend-review-fixes.md` |
| 对应 FSD | `fsd/2026-12-16-backend-architecture-refactor.md` |
| 关联服务 | backend |
| 关联功能模块 | `today_highlights`、`notification`、`celery`、`permissions`、`crm_writeback`、`api_server` |

用户可见行为见对应 FSD。没有新表、新迁移、新权限码、新接口。

## 1. 代码落点

| 职责 | 位置 |
| --- | --- |
| 今日重点公共基模块 | 新增 `app/services/today_highlights_base.py`，收口 `_text`、`_row_value`、`_parse_json`、`_payload`、`_card_link_specs`、`_deleted`、`_subject_id`、`_group_by_subject`、`_section_exit_link`、`_aggregate_skip_reason` 与 `load_account_and_opportunity_names`（改为仅查询 `unique_id` 与名称两列）；`department_today_highlights.py`、`sales_today_highlights.py`、`company_today_highlights.py` 复用该模块 |
| 切断通知层反向依赖与常量去重 | 新增 `app/services/visit_record_card_resend.py`，承接 `resend_visit_record_card_batch`、`_load_document_content_for_visit_record_card`、`_revision_from_trigger_key`；`app/services/notification_retry.py` 改为从服务层导入，消除 service → route 反向依赖；`app/api/routes/notification.py` 复导出上述符号并改用 `app.platforms.notification_types` 的 `PERM_NOTIFICATION_*` 常量 |
| Celery crontab 解析收口 | `app/celery.py` 新增 `_build_crontab(cron_expr, default)`，合并 8 处重复的 crontab 字段解析与 `beat_schedule` 注册逻辑 |
| CRM scope 翻译器公共基元 | 新增 `app/permissions/_crm_scope_common.py`，收口 `ScopeSql`、`MIRROR_TABLE`、`DELETE_FLAG_NOT_DELETED`、`mirror_exists`、`allow_all`、`deny`、`get_str`、`source`、`get_bool`、`get_str_list` 与 `append_mirror_filter_clause`；`crm_account_scope_translator.py` 与 `crm_opportunity_scope_translator.py` 复用并保持原导出符号兼容 |
| 外部 CRM 拜访回写策略表与批查 | `app/services/crm_writeback_service.py` 新增 `_preload_crm_user_ids_by_oauth_ids`（多记录走单条 `IN` 批量查询，单记录兼容既有单测 mock）供 CBG 与分贝通复用；新增 `_VISIT_WRITEBACK_SPECS`、`_run_batch_visit_writeback` 与 `_execute_apac_writeback`，收敛 `_execute_visit_writeback` 原 522 行多分支分发 |
| 统一 FastAPI 应用工厂 | `app/api_server.py` 新增 `create_app(*, enable_metrics=True)`：先 `load_dotenv()` 再读配置、`custom_generate_unique_id` 补齐 `route.tags` 判空、`CORSMiddleware` 最后注册确保位于最外层并支持仅配 `BACKEND_CORS_ORIGIN_REGEXP`、`BROWSER_ID` Cookie 补 `httponly`/`secure`/`samesite="lax"`、`/metrics` 设 `include_in_schema=False`；`main.py` 直接复用 `app.api_server.app` |
| 单测适配 | `tests/test_notification_pipeline.py` 的 `_visit_context` 同步 patch `visit_record_card_resend._crm_visit_record_row_to_push_dict` |

## 2. 这次不改

- 不拆分 `platform_notification_service.py`、`crm_review_service.py`、`save_engine.py`、`crm_statistics_service.py` 等巨型模块的内部子流程（后续按独立需求分模块演进）。
- 不改动 `app/core/config.py` 导入期激活 Alembic 迁移目录 symlink 的逻辑及 `app/core/db.py` 三引擎拓扑。
- 不改动 `WeComPushClient` 继承关系与 OAuth 短期缓存策略。
