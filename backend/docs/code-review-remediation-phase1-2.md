# 后端代码审查整改说明（第一、二阶段）

本文档记录 `autoflow/backend` 代码审查后第一阶段（安全与高危 Bug 止血）与第二阶段（稳定性、并发与可靠性加固）的完整改动、行为变化、上线配置要求及回归验证方式。

---

## 1. 上线前必检事项（部署与行为变更）

> 上线前请逐项确认以下 4 点，避免环境配置遗漏或监控误报。

1. **必须配置环境变量 `ARK_API_KEY`**
   - `app/core/config.py` 已移除硬编码的 `ARK_API_KEY`（默认值改为 `""`）。
   - `app/utils/ark_llm.py` 在发起请求前校验非空；若环境未配置 `ARK_API_KEY`，调用 Ark LLM 将直接抛出 `ValueError("ARK_API_KEY 未配置，请在环境变量中设置 ARK_API_KEY")`。
   - 请在所有环境的 `.env` / K8s Secret 中显式配置 `ARK_API_KEY`，并建议轮换此前提交至代码库的旧密钥。

2. **手工触发任务接口迁入管理端并要求超级管理员鉴权**
   - 涉及接口（URL 路径不变）：
     - `POST /api/v1/crm/weekly-followup/trigger`
     - `POST /api/v1/crm/weekly-followup/leader-engagement/trigger`
     - `POST /api/v1/crm/document-qa/trigger`
   - 路由归属已从业务路由迁移至 `app/api/admin_routes/crm_task.py`（OpenAPI tag 变更为 `admin/crm_task`）。
   - 鉴权方式统一为 `CurrentSuperuserDep`：仅超级管理员（含超管 API Key，可通过 `Authorization: Bearer ta-...` 手工 `curl` 触发）可调用，未登录返回 `401`，非超管返回 `403`。
   - 同时从 `app/api/routes/crm/visit_records/router.py` 下线 `POST /api/v1/crm/fenbeitong/checkins` 与 `POST /api/v1/crm/daily_customer_followups/query`。

3. **周跟进评论接口恢复鉴权并支持“被 `@提及` 跨权限回复”**
   - 接口：`POST /api/v1/crm/weekly-followup/entities/{entity_id}/comments`。
   - 满足以下任一条件即放行，否则返回 `403`：
     1. 记录负责人本人（`entity.owner_user_id`）；
     2. 已有评论的参与者（历史 `author_id` 或 `mentioned_user_ids` 命中当前用户）；
     3. 公司管理员（`sales_weekly_followup` global data-scope）；
     4. 团队负责人或具备团队数据范围，且记录归属本团队（含子部门）。
   - **数据兼容说明**：本次起，新发或编辑 `type=comment` 评论时，请求中的 `recipient_user_ids` 会去重持久化至该条评论 JSON 的 `mentioned_user_ids` 字段（编辑时与历史提及合并，不丢失原参与者）。前端反序列化模型 `CRMComment` 不受影响；历史未落库 `mentioned_user_ids` 的旧评论仅原记录权限人 / 负责人 / 历史评论作者可继续回复。

4. **飞书 / 钉钉推送失败率指标可能上升（真实失败不再被静默计为成功）**
   - 修复前，钉钉卡片发送异常、`invalidStaffIdList` 及飞书 HTTP 200 非 0 `code` 均被静默吞掉并计为 `STATUS_SENT` / `success_count += 1`。
   - 修复后，上述失败会正确抛出异常、触发 token 失效自动刷新重试（如适用）、记录至 `failed_recipients` 与失败状态。上线后若观察到失败计数上升，属于先前隐藏的真实投递失败暴露。

---

## 2. 分模块变更清单

### 2.1 权限与安全加固

| 模块 / 文件 | 问题 | 修复内容 |
| --- | --- | --- |
| `app/api/admin_routes/crm_task.py`<br>`app/api/routes/crm/weekly_followup/router.py` | 周跟进两个手工 trigger 接口无认证鉴权 | 迁移至 `admin_routes/crm_task.py`，接入 `CurrentSuperuserDep` 校验并记录触发者日志 |
| `app/api/routes/crm/weekly_followup/router.py`<br>`app/utils/crm_comments.py` | 周跟进评论接口完全放开鉴权；缺少被提及人持久化导致无法支持跨权限回复 | 新增 `mentioned_user_ids` 持久化与 `is_crm_comment_participant` 判定；恢复 `_can_comment_on_weekly_followup_entity` 鉴权 |
| `app/permissions/chat_scope_translator.py`<br>`app/permissions/follow_up_scope_translator.py` | `_get_bool` 使用 `bool(val)`，字符串 `"false"` 被判为 `True` 导致 `allow_all` 提权；`chat_scope` 中 `has_self` 忽略 `enabled: false` | `_get_bool` 改为严格匹配 `True` / `"true"`；`has_self` 同步校验 `enabled` |
| `app/core/config.py`<br>`app/utils/ark_llm.py` | 源码硬编码 `ARK_API_KEY` | 默认值改为 `""`，由环境变量注入；调用前校验非空并给出明确报错 |
| `app/auth/api_keys.py` | 孤儿 API Key 对应用户不存在时访问 `user.is_active` 抛 `AttributeError` | 补齐 `if not user` 判空并返回 `None` |
| `app/auth/oauth_shadow.py` | `POST /auth/logout` 路由与全局中间件重复执行登出（双次 OAuth HTTP 请求 + 3 份重复 `Set-Cookie`） | 通过 `request.state._oauth_legacy_logout_done` 保证单请求幂等 |

### 2.2 平台集成与通知可靠性

| 模块 / 文件 | 问题 | 修复内容 |
| --- | --- | --- |
| `app/platforms/base/lark_client.py`<br>`app/platforms/base/lark_oauth_service.py`<br>`app/platforms/dingtalk/client.py`<br>`app/platforms/dingtalk/oauth_service.py`<br>`app/platforms/utils/url_parser.py` | 20+ 处 `requests.get/post` 缺失 `timeout`，对端无响应时永久阻塞线程/Worker | 统一补齐 `timeout=15`（`DEFAULT_HTTP_TIMEOUT = 15`） |
| `app/platforms/base/lark_client.py` | `send_message` 与 `get_tenant_access_token` 未校验 HTTP 200 响应体中的非 0 `code` | 校验 `code not in (None, 0)` 并抛出携带 `response` 的 `requests.HTTPError`，确保 token 刷新重试与错误分类生效 |
| `app/platforms/dingtalk/client.py` | `_send_text_message` 将 `invalidStaffIdList` 当作 `errcode=0` 成功；`_send_interactive_card` 吞掉 `HTTPError` 等请求异常 | `invalidStaffIdList` 非空时判为失败（`errcode=-1`）；透传 `requests.RequestException` |
| `app/services/platform_notification_service.py` | `_send_message` 未检查平台返回字典的 `errcode`/`code`，业务失败被调用方静默记为成功 | 新增 `_raise_for_platform_send_error`，对非 0 `errcode`/`code` 统一抛出 `RuntimeError` |
| `app/api/routes/notification.py` | `push_notification_api` 声明为 `async def` 却同步执行 15 个阻塞 DB/HTTP 推送处理器 | 改为同步 `def`，交由 FastAPI 线程池执行，避免阻塞事件循环 |

### 2.3 并发锁、事务顺序与数据一致性

| 模块 / 文件 | 问题 | 修复内容 |
| --- | --- | --- |
| `app/api/routes/crm/visit_records/router.py` | `_commit_async_link_visit` 先入队 Celery 再 `commit()`，Worker 可能读不到未提交数据 | 改为先 `db_session.commit()` 再入队；入队失败时补偿更新状态为 `VisitRecordCardPushStatus.FAILED` 后重抛 |
| `app/repositories/crm_review_branch_snapshot.py`<br>`app/services/crm_review_service.py` | `submit_my_snapshot_changes` 乐观锁仅内存比对版本，无行锁保护，并发提交静默覆盖 | 仓库查询新增 `for_update: bool = False`，提交时以 `for_update=True` 加 `FOR UPDATE` 行锁 |
| `app/repositories/visit_record.py`<br>`app/api/routes/crm/weekly_followup/router.py` | 拜访修订、拜访评论与周跟进评论均先普通 `SELECT` 再覆盖写回，并发下产生重复 `revision_seq` 或 Lost Update | 写路径查询统一加 `.with_for_update()`（只读的 `list_visit_record_revisions` 保持无锁） |
| `app/services/crm_weekly_followup_service.py` | `_upsert_summary` 触发 `IntegrityError` 并发兜底时直接返回旧记录，静默丢弃新生成的 `title`/`summary_content` | 兜底分支回滚后重查并更新 `title`/`summary_content` 再提交 |
| `app/services/crm_todo_metrics_service.py`<br>`tests/test_crm_todo_metrics_service.py` | todo 统计已全面迁至 `metrics-export`，全仓 0 在线引用 | 直接删除遗留服务与对应单测（表模型与 Alembic 迁移保持不动） |
| `app/permissions/crm_account_scope_translator.py`<br>`app/permissions/crm_opportunity_scope_translator.py` | 生成 `d.delete_flag = 0`，在 PostgreSQL `BOOLEAN` 列下报 `operator does not exist: boolean = integer` | `DELETE_FLAG_NOT_DELETED` 改为 `"FALSE"`，同时兼容 PostgreSQL 与 TiDB/MySQL |

### 2.4 性能、事件循环与运行时 Bug 修复

| 模块 / 文件 | 问题 | 修复内容 |
| --- | --- | --- |
| `app/auth/resolve.py` | `async def resolve_oauth_bearer_user` 在每请求鉴权中直接调用同步 HTTP `oauth_session_client.resolve_user_id_from_bearer` | 改为 `await asyncio.to_thread(...)`，解除对 asyncio 事件循环的阻塞 |
| `app/services/oauth_service.py` | 单例上的 3 个 `TTLCache` 并发读写无锁且直接返回可变对象；`get_data_scope` 缓存键缺失 `crm_user_id`；`query_user_roles_and_permissions` 未校验 `code != 0` 且 `result: null` 崩溃 | 增加 `threading.Lock` 与 `copy.deepcopy`；缓存键补齐 `crm_user_id`；校验非 0 `code` 与 `result` 字典类型且不缓存失败 |
| `app/crm/save_engine.py` | 每次保存拜访记录都执行 `Table(..., autoload_with=db_session.bind)` 实时表结构反射 | 直接复用 ORM 表定义 `CRMSalesVisitRecord.__table__` |
| `app/services/crm_writeback_service.py` | CBG / OLM / CHAITIN 分支对 Pydantic `BaseModel` 执行 `if not visit_requests:` 恒为 `False`，空批次仍发出 HTTP POST | 改为判断内部记录列表（`.records` / `.visit_records` / `.followup_records`） |
| `app/tasks/cron_jobs.py` | ① `send_crm_weekly_followup_leader_engagement_report` 中 `logger.error` 缺 `%s` 引发 `TypeError` 导致周报通知反复重发 4 次；② `generate_crm_daily_statistics` 使用本地 `datetime.now()`；③ `rebuild_crm_visit_metrics` 吞掉 `commit()` 异常并返回 `success=True` | ① 修复日志占位符；② 统一改为 `beijing_today_date() - timedelta(days=1)`；③ `commit()` 异常记录日志、回滚并重抛 |
| `app/tasks/knowledge_base.py` | `import_documents_for_knowledge_base` 漏写 `.delay()` 同步阻塞调用子任务；`delete_orphaned_entities` 放在逐文档循环内反复全图谱扫描 | 补齐 `.delay(...)`；将 `delete_orphaned_entities` 移至循环结束后统一执行一次 |
| `app/rag/indices/knowledge_graph/graph_store/tidb_graph_store.py` | `fetch_similar_entities_by_post_filter` 缺失与 `subquery` 的 `JOIN` 条件，生成全表笛卡尔积 | 补齐 `.join(subquery, self._entity_model.id == subquery.c.id)` |
| `app/rag/chat/chat_flow.py` | 访问 Python 3 不存在的 `e.message` 中断消息落库；默认参数误写 `= list`；匿名用户访问 `self.user.id` 崩溃；`span.end(output={json.dumps(data)})` 构造 `set` | 分别修正为 `e`、`None`、`str(self.user.id) if self.user else ""`、`output=data` |

---

## 3. 测试与回归验证

### 新增 / 更新的测试文件
- `tests/test_weekly_followup_comments_permission.py`（新增）：周跟进评论参与者鉴权、行锁校验、管理端 trigger 路由归属与非超管 403 拦截。
- `tests/test_phase2_stability_fixes.py`（新增）：`push_notification_api` 同步性、`OAuthClient` 错误不缓存/深拷贝/`crm_user_id` 缓存键、`_commit_async_link_visit` 先提交后入队与失败补偿、`delete_flag = FALSE`、登出单请求幂等、孤儿 API Key 判空、快照 `FOR UPDATE`。
- `tests/test_crm_comments_merge.py`：补充 `mentioned_user_ids` 持久化、编辑合并与 UUID 归一化参与者判定测试。
- `tests/test_chat_scope_translator.py`：补充 `"enabled": "false"` 与 `self_only` 显式禁用测试。
- `tests/test_dingtalk_text_message.py`：补充 `invalidStaffIdList` 判错、卡片异常透传与 `timeout=15` 断言。
- `tests/test_platform_notification_token_retry.py`：补充 `_send_message` 对钉钉非 0 `errcode` / 飞书非 0 `code` 抛异常断言。

### 运行命令
```bash
cd /Users/gaona/Git/fork/autoflow/backend

# 1. 静态检查（语法与未定义名称）
.venv/bin/ruff check --select F,E9 $(git diff --name-only --relative) \
  tests/test_phase2_stability_fixes.py tests/test_weekly_followup_comments_permission.py

# 2. 核心回归测试（离线可执行；如在受限目录运行可指定 DSPY_CACHEDIR）
DSPY_CACHEDIR=/tmp/dspy_cache .venv/bin/pytest \
  tests/test_phase2_stability_fixes.py \
  tests/test_weekly_followup_comments_permission.py \
  tests/test_crm_comments_merge.py \
  tests/test_chat_scope_translator.py \
  tests/test_follow_up_scope_translator.py \
  tests/test_dingtalk_text_message.py \
  tests/test_platform_notification_token_retry.py \
  tests/test_auth_resolve.py \
  tests/test_crm_opportunity_permission_service.py \
  tests/test_document_processing_service.py \
  tests/test_crm_comments_export.py \
  tests/test_comment_notification_applink.py \
  tests/test_weekly_followup_permission_service.py -q
```

验证结果：上述 13 个测试套件共 **123 passed, 0 failed**（另运行 follow-up / writeback 相关测试 **59 passed, 0 failed**）。

---

## 4. 后续建议（第三阶段与待确认项）

以下事项未纳入本批变更，建议结合业务节奏单独排期：
1. **待确认业务口径的鉴权项**：
   - `app/rag/chat/chat_flow.py:145`：传入 `chat_id` 时校验 `db_chat_obj.user_id == self.user.id`。
2. **架构演进与大文件拆分**：
   - 将 `crm_writeback_service.py`（2,587 行）中 9 家外部 CRM 厂商逻辑拆分为策略适配器注册表，消除循环内 N+1 查询。
   - 抽取 `today_highlights_base.py`，收敛 `department_today_highlights.py` / `sales_today_highlights.py` / `company_today_highlights.py` 间 22 个重复函数。
   - 拆分 `platform_notification_service.py`（4,898 行）并切断 `notification_retry.py` 对 `api/routes/notification.py` 的反向依赖；统一 `WeComPushClient` 继承 `BaseClient`。
   - 合并 `main.py` 与 `app/api_server.py` 双入口，移除 `Settings` 导入期修改 Alembic symlink 的副作用。
