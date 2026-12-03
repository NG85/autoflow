# 技术规格说明书：推送流水线上线前修复

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-03 |
| 变更窗口 | 2026-12-03 |
| 前置说明书 | `tsd/2026-12-02-notification-admin-api-freeze.md` |
| 对应 FSD | `fsd/2026-12-03-notification-review-fixes.md` |
| 关联服务 | backend |
| 关联功能模块 | notification |

用户可见行为见对应 FSD。没有新表、新迁移、新权限码、新接口。

## 1. 代码落点

| 职责 | 位置 |
| --- | --- |
| 保存点 | `core/db.py` 新增 `savepoint(session)`：连接是驱动 autocommit（`engine`，Celery、定时任务、`Scoped_Session` 用）时直接执行，不开 SAVEPOINT；事务连接（`engine_transactional`）用 `begin_nested()`。`driver_autocommit` 兼容 pymysql 的 `get_autocommit()` 和 psycopg 的 `autocommit`。`recover_session` 在会话失效时回滚，回滚失败只记日志 |
| 改用保存点 | `notification_deliveries.py` 的 `DeliveryBatch.save`、`save_batch_payload`；`notification_policy_store.py` 的 `_read_safely`、`get_cutover_mode`、`record_shadow_run`；`notification_group_bindings.py` 的 `load_group_entries`、`query_entity_groups`。写入失败的 `except` 里调用 `recover_session` |
| 影子隔离 | `notification_pipeline.run_shadow` 与 `notification_company.CompanyRun._shadow` 把策略读取、解析、比对放进 `savepoint`，出错调用 `recover_session` |
| 流水线回退 | `platform_notification_service`：`_resolve_visit_record_via_pipeline_or_none` 在保存点里解析，出错清空本批发送记录、复位版本标签并返回 None，调用方改走旧收集。`visit_opportunity_review_push._resolve_or_none` 同理，`_push_via_pipeline` 改为接收已解析的 `policy`、`result` |
| 补发按策略 | 补发时 `cutover` 固定为旧路径收集；切换模式为流水线时，`_visit_record_pipeline_push_policy` 从生效策略的 `presentation` 取接收人开关，取不到时用旧配置 |
| 分批清理 | `purge_expired_deliveries(..., batch_size=5000)`，`_purge_in_batches` 按 id 取一批、删除、提交，直到没有过期行 |
| 文档 | `backend/docs/daily-weekly-report-oauth-scope.md` 补 `notification:deliveries:retry` |
| 单测 | `tests/test_db_savepoint.py`：`begin_nested` 被禁用时切换、群绑定、发送记录、载荷、影子计数照常工作；写入失败后会话仍可用。`test_notification_pipeline.py`：流水线补发按生效策略；拜访卡片和商机评估解析出错回退旧路径。`test_notification_deliveries.py`：分批清理 |

另在本地 PostgreSQL 16 与 TiDB v7.5.1 容器上，用两种引擎分别验证切换读取、群绑定、发送记录、载荷、影子计数，以及 PostgreSQL 事务连接上影子出错后同一事务仍可提交。

## 2. 这次不改

- 不改 `engine` 的 autocommit 设置，也不改两个引擎的分工。
- 已发现但未处理：拜访卡片影子在状态写入之前同步执行；发送记录辅助函数会提交调用方事务；影子计数并发更新可能丢失；补发没有并发保护。
- 旧模式的推送逻辑、计费和快照不变。
