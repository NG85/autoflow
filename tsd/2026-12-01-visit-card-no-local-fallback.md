# 技术规格说明书：拜访卡片去掉本地兜底推送，失败后手动重新入队

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-01 |
| 变更窗口 | 2026-12-01 |
| 前置说明书 | `tsd/2026-10-10-autoflow-baseline.md` |
| 对应 FSD | `fsd/2026-12-01-visit-card-no-local-fallback.md` |
| 关联服务 | backend；Aldebaran；OAuth |
| 关联功能模块 | notification、visit_record |

用户可见行为见对应 FSD。没有新表或迁移。新增一个接口和一个 OAuth 权限码。

## 1. 代码落点

| 职责 | 位置 |
| --- | --- |
| 删除兜底 | `backend/app/crm/save_engine.py` 删除 `fallback_push_visit_record_card`、`_load_visit_record_push_snapshot`；`backend/app/core/config.py` 删除 `ALDEBARAN_VISIT_RECORD_POST_PROCESS_ENABLED` |
| 入队失败 | `_notify_aldebaran_visit_record_post_process_impl`：先置 `pending`；`trigger_visit_record_post_process` 抛错时以 `VISIT_CARD_ENQUEUE_FAILED` 记日志（record_id、revision_seq、message_type、dedupe_key、error），经 `_set_visit_card_push_status` 把记录和修订的状态置为 `failed`，返回 False；成功置 `awaiting_callback` |
| 通知函数签名 | `notify_aldebaran_visit_record_saved(record_id, *, db_session, saved_time, dedupe_key)`、`notify_aldebaran_visit_record_revised(..., saved_time, dedupe_key)`。去掉只给兜底用的 `visit_snapshot`、`operator_user_id`、`visit_type`、`meeting_notes`、`risk_info`；`run_link_visit_enrichment_and_notify` 去掉 `record_snapshot`。调用方：`api/routes/crm/visit_records/router.py` 三处、`tasks/link_visit_enrichment.py`、`tasks/dingtalk_transcribe.py`。Celery 任务自身的参数不变 |
| 重新入队 | `save_engine.requeue_visit_record_card(record_id, *, db_session)`。读 `crm_sales_visit_records.card_push_status`，只处理 `failed`；最新修订的 `card_push_status` 也是 `failed` 时发 `crm.visit_record.revised`（payload 用该修订的 `revision_seq`、`revised_by_id`、`changes`），否则发 `crm.visit_record.saved`。dedupe_key 追加 `requeue:{uuid4}`，避免 Aldebaran 按原 key 去重 |
| 接口 | `backend/app/api/routes/notification.py` 的 `POST /notification/visit-records/{record_id}/requeue`。404 不存在，409 状态不是 failed，502 再次入队失败，成功返回 `{"code": 0, "data": {requeued, message_type, revision_seq, card_push_status}}` |
| 权限码 | `backend/app/platforms/notification_types.py` 的 `PERM_NOTIFICATION_DELIVERIES_RETRY = "notification:deliveries:retry"`，OAuth 侧已登记，分配给系统管理员角色；文档 `backend/docs/daily-weekly-report-oauth-scope.md` |
| 单测 | 新增 `backend/tests/test_visit_record_card_requeue.py`；`backend/tests/test_visit_record_link_routing.py` 去掉 `record_snapshot` 入参 |

## 2. 这次不改

- link 拜访的防重复通知：状态为 `pending`、`awaiting_callback`、`pushed`、`partial_pushed` 时跳过，`failed` 时再次通知，不改。
- Aldebaran 回调 `POST /notification/push`（`visit_record_card`）的推卡、计费和 `partial_pushed` 重推不改。
- `push_visit_record_message`、`report_visit_record_billing` 保留，回调路径仍在用。
- 不加定时扫描卡住的记录。
