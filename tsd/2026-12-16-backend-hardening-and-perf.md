# 技术规格说明书：后端续聊鉴权、可靠性加固与热点性能优化

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-16 |
| 变更窗口 | 2026-12-16 |
| 前置说明书 | `tsd/2026-12-16-backend-architecture-refactor.md` |
| 对应 FSD | `fsd/2026-12-16-backend-hardening-and-perf.md` |
| 关联服务 | backend、oauth |
| 关联功能模块 | `chat`、`auth`、`permissions`、`policies`、`notification`、`core`、`tasks`、`rag`、`crm/review`、`crm/weekly_followup` |

用户可见行为见对应 FSD。没有新表、新迁移、新权限码、新接口。

## 1. 代码落点

| 职责 | 位置 |
| --- | --- |
| 续聊归属校验 | `app/rag/chat/chat_service.py` 新增 `user_can_append_chat(chat, user, browser_id)`；`app/api/routes/chat.py` 在 `POST /chats` 传入 `chat_id` 时校验归属，越权返回 403、不存在返回 404 |
| OAuth `state` 约定注释与外部超时补齐 | `app/platforms/base/lark_oauth_service.py` 与 `app/platforms/dingtalk/oauth_service.py` 明确注释 `state` 由前端自行拼接（无逻辑变更）；`app/utils/sts.py` 补 `timeout=15`；`app/evaluation/evals.py` 补 `timeout=(10, 120)`；`app/platforms/base/lark_client.py` 与 `app/platforms/dingtalk/client.py` 为文档/转写/表格内容拉取拆出 `DOCUMENT_HTTP_TIMEOUT=30` |
| 用户仓库与配置软链接 | `app/auth/user_repository.py`：`create` 捕获 `IntegrityError` 回滚转 `UserAlreadyExists`，`update` 校验 `other.id != user.id` 且仅邮箱实质变更时重置 `is_verified`；`app/core/config.py`：`_activate_migration_tree` 改为进程临时软链接 + `os.replace` 原子切换，只读文件系统捕获 `OSError` 降级打日志 |
| 推送去重、容错与策略原子提交 | `app/services/platform_notification_service.py`：`sent_recipient_keys.add(dedup_key)` 移至 `_send_message` 成功后；`send_text_notification_to_recipients` 传原异常 `e` 保留响应上下文；`send_platform_notification` 先判空再取 token；`_convert_daily/weekly_report_data_for_feishu` 跳过 `bool` 且改用 `copy.deepcopy`；`app/services/notification_policy_versions.py`：`create_audience` 支持 `commit: bool = True`，`fork_audience` 传 `commit=False` 与策略版本同事务提交 |
| 方言转义与异步任务健壮性 | `app/core/dialect_sql.py`：`json_array_object_id_equals` 对 MySQL `JSON_SEARCH` 转义 `\`、`%`、`_`；`app/celery.py`：设置 `worker_prefetch_multiplier=1`、`broker_transport_options["visibility_timeout"]` 大于最长任务 `time_limit`、`imports` 规范化，注册 `worker_process_init` 释放 `engine`/`engine_transactional` 连接池；`app/core/config.py` 新增 `CELERY_CRON_CONCURRENCY`；`supervisord.conf`：`bash -c "exec celery ..."`、所有 worker/beat/flower 补齐 `stopasgroup=true`/`killasgroup=true`/`stopwaitsecs=120`，`cron_worker` 并发改读 `${CELERY_CRON_CONCURRENCY:-1}`；`app/tasks/build_index.py`：`build_index_for_document` 改用 `UPDATE ... WHERE id = :id AND index_status IN (...)` 原子抢占；`app/tasks/cron_jobs.py`、`knowledge_base.py`、`dingtalk_transcribe.py`、`link_visit_enrichment.py`：重任务统一引用 `settings.CELERY_HEAVY_TASK_*` 超时配置、无结果查询需求的任务设 `ignore_result=True`，`SoftTimeLimitExceeded` 与 `ValueError` 不再被 `except Exception` 兜住触发 `self.retry` |
| 权限、查询与内存优化 | `app/policies/review_session_access.py`：无查看权限时短路返回；`app/permissions/follow_up_context_builder.py`：缓存 `is_manager` 与 `frozenset` 下属集合；`app/permissions/follow_up_permission_service.py`：`build_list_perm_clause` 只查一次 `crm_user_id`；`app/rag/chat/chat_flow.py`：`_generate_answer` 批量查 `Document.source_uri`、外部流式 `requests.post` 改 `with` + `timeout=(10, 300)` + `raise_for_status()`、余弦计算用 `np.divide(..., where=denom != 0)`；`app/rag/indices/knowledge_graph/graph_store/tidb_graph_store.py`：去重复 import、零向量保护、`search_relationships_weight` 统一返回 `list`、`get_entire_knowledge_graph` 延迟加载向量列；`app/api/routes/crm/review/router.py`：去掉 `func.upper(record_type)` 恢复索引命中；`app/api/routes/crm/models.py`：`VisitRecordQueryRequest` 分页加 `ge=1`/`le=500`；`app/api/routes/crm/weekly_followup/router.py`：Excel 导出改 `Workbook(write_only=True)` |
| 单测 | `tests/test_phase2_stability_fixes.py` 新增 `test_user_can_append_chat_enforces_owner_and_anonymous_browser_scope`、`test_celery_worker_tuning_and_cron_no_retry_on_soft_timeout_or_value_error` |

## 2. 这次不改

- 不改动 `oauth_cookies.py` 的 `SameSite=None` 默认值（跨站前端依赖）与 `config.py` 既有 `str` 密钥字段类型（避免破坏现有调用方）。
- 不做巨型上帝文件（`platform_notification_service`、`crm_review_service`、`save_engine`、`crm_statistics_service` 等）的长期拆分。
