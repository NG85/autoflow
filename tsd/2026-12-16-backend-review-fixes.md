# 技术规格说明书：后端代码审查一二阶段安全与稳定性修复

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-16 |
| 变更窗口 | 2026-12-16 |
| 前置说明书 | `tsd/2026-12-15-visit-verify-timeout-and-ark-thinking.md`、`tsd/2026-12-03-notification-review-fixes.md` |
| 对应 FSD | `fsd/2026-12-16-backend-review-fixes.md` |
| 关联服务 | backend、oauth |
| 关联功能模块 | `auth`、`permissions`、`platforms`、`notification`、`crm/weekly_followup`、`crm/visit_records`、`crm/review`、`tasks`、`rag` |

用户可见行为见对应 FSD。没有新表、新迁移、新权限码、新接口 URL；周跟进评论 JSON 对象新增可选键 `mentioned_user_ids`（向后兼容）。

## 1. 代码落点

| 职责 | 位置 |
| --- | --- |
| 管理端 trigger 迁移与接口下线 | `app/api/admin_routes/crm_task.py` 新增 `POST /crm/weekly-followup/trigger`、`POST /crm/weekly-followup/leader-engagement/trigger` 与 `POST /crm/document-qa/trigger`（均依赖 `CurrentSuperuserDep`，由 `app/api/main.py` 挂载到 `tags=["admin/crm_task"]`）；从 `app/api/routes/crm/weekly_followup/router.py` 与 `app/api/routes/crm/documents/router.py` 移除原无鉴权路由与冗余 import；从 `app/api/routes/crm/visit_records/router.py` 下线 `POST /crm/fenbeitong/checkins` 与 `POST /crm/daily_customer_followups/query` 及未使用 import |
| 评论参与者模型与行锁 | `app/utils/crm_comments.py` 新增 `_normalize_user_ids`、`is_crm_comment_participant`，`append_or_edit_crm_comments` 新增可选参数 `mentioned_user_ids`（`type=comment` 追加落库、编辑合并保留原提及人）；`app/api/routes/crm/weekly_followup/router.py` 新增 `_can_comment_on_weekly_followup_entity`（owner / 参与者快路径 → 公司管理员 → 本团队及子团队），`save_weekly_followup_comments` 查询加 `.with_for_update()` 并传入 `mentioned_user_ids=payload.recipient_user_ids` |
| 数据范围布尔与方言修复 | `app/permissions/chat_scope_translator.py` 与 `app/permissions/follow_up_scope_translator.py` 的 `_get_bool` 改为严格匹配 `True` / `"true"`，`chat_scope_translator` 新增 `_is_enabled` 校验 `self` 来源；`app/permissions/crm_account_scope_translator.py` 与 `app/permissions/crm_opportunity_scope_translator.py` 将 `DELETE_FLAG_NOT_DELETED` 改为 `"FALSE"` |
| Ark 密钥配置化 | `app/core/config.py` 将 `ARK_API_KEY` 默认值清空为 `""`；`app/utils/ark_llm.py` 调用前校验非空并抛 `ValueError` |
| 认证非阻塞、幂等与空保护 | `app/auth/resolve.py` 的 `resolve_oauth_bearer_user` 用 `asyncio.to_thread` 包装同步 `oauth_session_client.resolve_user_id_from_bearer`；`app/auth/oauth_shadow.py` 的 `clear_oauth_cookie_on_legacy_logout` 用 `request.state._oauth_legacy_logout_done` 保证单请求幂等；`app/auth/api_keys.py` 的 `get_active_user_by_raw_api_key` 补齐 `if not user` 判空 |
| OAuth 缓存线程安全与错误校验 | `app/services/oauth_service.py` 为 `_roles_permissions_cache`、`_data_scope_cache`、`_subordinate_chain_cache` 增加 `threading.Lock` 与 `copy.deepcopy`；`get_data_scope` 缓存键改为 `{user_id}:{target_entity}:{crm_user_id}`；`query_user_roles_and_permissions` 校验 `code not in (None, 0)` 与 `isinstance(raw, dict)`，错误响应不入缓存 |
| 平台超时与发送状态校验 | `app/platforms/base/lark_client.py`、`app/platforms/dingtalk/client.py` 统一增加 `DEFAULT_HTTP_TIMEOUT = 15`，与 `lark_oauth_service.py`、`dingtalk/oauth_service.py`、`url_parser.py` 全部 `requests` 调用补齐 `timeout=15`；`BaseLarkClient.send_message` 与 `get_tenant_access_token` 校验非 0 `code` 抛带 `response` 的 `requests.HTTPError`；`DingTalkClient._send_text_message` 将非空 `invalidStaffIdList` 判错并透传 `RequestException`，`_send_interactive_card` 透传 `RequestException`；`PlatformNotificationService._send_message` 通过 `_raise_for_platform_send_error` 统一拦截非 0 `errcode`/`code`；`app/api/routes/notification.py` 将 `push_notification_api` 改为同步 `def` |
| 事务顺序、行锁与写库一致性 | `app/api/routes/crm/visit_records/router.py` 的 `_commit_async_link_visit` 改为先 `commit()` 再 `enqueue_task`，异常时补偿写 `VisitRecordCardPushStatus.FAILED`；`app/repositories/crm_review_branch_snapshot.py` 支持 `for_update=True`，`app/services/crm_review_service.py` 的 `submit_my_snapshot_changes` 开启行锁；`app/repositories/visit_record.py` 的 `revise_visit_record` 与 `update_visit_record_comments` 加 `.with_for_update()`；`app/services/crm_weekly_followup_service.py` 的 `_upsert_summary` 在 `IntegrityError` 分支更新 `summary_content`/`title` 并提交；`app/crm/save_engine.py` 去掉 `Table(..., autoload_with=bind)` 反射，复用 `CRMSalesVisitRecord.__table__`；删除已退役且全仓 0 引用的 `app/services/crm_todo_metrics_service.py` 与 `tests/test_crm_todo_metrics_service.py`（保留表模型与迁移） |
| 回写、任务与 RAG Bug 修复 | `app/services/crm_writeback_service.py` 的 CBG / OLM / CHAITIN 分支改为校验内部列表非空；`app/tasks/cron_jobs.py` 修复 `logger.error` 占位符、统一 `beijing_today_date() - timedelta(days=1)`、`rebuild_crm_visit_metrics` 提交失败记录日志回滚并重抛；`app/tasks/knowledge_base.py` 补 `.delay(...)` 并将 `delete_orphaned_entities` 移至循环后；`app/rag/indices/knowledge_graph/graph_store/tidb_graph_store.py` 的 `fetch_similar_entities_by_post_filter` 补 `.join(subquery, self._entity_model.id == subquery.c.id)`；`app/rag/chat/chat_flow.py` 修复 `e.message`、`chat_history=list`、`self.user.id` 空指针与 `{json.dumps(data)}` 集合字面量 |
| 单测与整改清单文档 | 新增 `tests/test_weekly_followup_comments_permission.py`、`tests/test_phase2_stability_fixes.py`；补充 `tests/test_crm_comments_merge.py`、`tests/test_chat_scope_translator.py`、`tests/test_dingtalk_text_message.py`、`tests/test_platform_notification_token_retry.py`；同步记录上线核对文档 `backend/docs/code-review-remediation-phase1-2.md` |

## 2. 这次不改

- 不做数据库表结构迁移，不改动既有 API URL 路径与正常响应外壳。
- 暂不改动以下需单独确认业务口径的权限点：`app/rag/chat/chat_flow.py` 的 `chat_id` 归属校验。
- 暂不执行第三阶段架构重构（`crm_writeback_service` 厂商适配器拆分、三套 `today_highlights` 公共基类抽取、`platform_notification_service` 拆分、`main.py` / `api_server.py` 双入口合并及 `Settings` 导入期 symlink 副作用移除）。
