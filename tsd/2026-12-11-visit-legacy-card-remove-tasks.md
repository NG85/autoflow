# 技术规格说明书：拜访推送 legacy 卡片移除任务进展

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-11 |
| 变更窗口 | 2026-12-11 |
| 前置说明书 | `tsd/2026-12-01-visit-card-no-local-fallback.md` |
| 对应 FSD | `fsd/2026-12-11-visit-legacy-card-remove-tasks.md` |
| 关联服务 | backend；Aldebaran；飞书 / Lark / 钉钉卡片模板 |
| 关联功能模块 | `api.routes.notification`、`crm.save_engine`、`services.platform_notification_service`、`site_settings` |

用户可见行为见对应 FSD。无数据库表结构变更或 Alembic 迁移。

## 1. 模板 ID 更新

`backend/app/site_settings/default_settings.yml`（`notification.visit_record_templates`）与 `backend/app/services/platform_notification_service.py`（`_DEFAULT_VISIT_RECORD_TEMPLATES`）同步更新为已移除任务进展区块的新模板 ID：

| 平台 | 变体 | 新模板 ID |
| --- | --- | --- |
| `dingtalk` | `form_recorder` | `2d99d72b-b851-45a8-a018-1d5e263fc71d.schema` |
| `dingtalk` | `form_leader` | `9b90a9d3-5cfe-42e4-ad57-05d73a9c9a0b.schema` |
| `dingtalk` | `link` | `13cff095-f623-4c91-963b-65da703adaa9.schema` |
| `feishu` / `lark` | `form_complete_recorder` | `AAqp5E4ketCfS` |
| `feishu` / `lark` | `form_complete_leader` | `AAqp5Ej54nXHy` |
| `feishu` / `lark` | `link` | `AAqp5EHXFduey` |

`feishu` / `lark` 的 `form_simple_recorder`（`AAqzQK6iUiK2k`）与 `form_simple_leader`（`AAqzQKvKzOW1z`）原本无任务进展区块，保持不变。

## 2. 代码落点

| 职责 | 位置 |
| --- | --- |
| 请求模型 | `backend/app/api/routes/notification_schemas.py`：`VisitRecordCardPushRequest` 移除 `visit_tasks` 字段（Pydantic 默认 `extra="ignore"`，兼容过渡期上游传参） |
| 推送入口与批次重推 | `backend/app/api/routes/notification.py`：移除 `tasks_to_card_payload` 导入与 `_resolve_visit_record_card_tasks`；`_handle_visit_record_card_push` 不再解析或保存 `visit_tasks`、不再透传 `tasks`/`task_count`、返回体移除 `task_count`；`resend_visit_record_card_batch` 不再读取 `payload.get("visit_tasks")` |
| 拜访推卡透传 | `backend/app/crm/save_engine.py`：`push_visit_record_message` 移除 `tasks`、`task_count` 参数及透传 |
| 模板变量组装 | `backend/app/services/platform_notification_service.py`：`send_visit_record_notification` 与 `_prepare_visit_record_template_vars` 移除 `tasks`、`task_count` 参数，返回字典不再包含 `tasks` 与 `task_count` |
| 删除无用模块 | 删除 `backend/app/services/visit_task_eval.py`（原仅由 `_resolve_visit_record_card_tasks` 使用） |
| 单测 | `backend/tests/test_visit_record_leader_templates.py` 更新并补齐 `form_complete_recorder`、`form_recorder`、Lark `link` 与 YAML/代码默认值一致性断言；`backend/tests/test_visit_url_md.py` 断言模板变量不含 `tasks`/`task_count`；`backend/tests/test_visit_record_card_push_integration.py` 断言 `VisitRecordCardPushRequest` 不含 `visit_tasks`；`backend/tests/test_notification_pipeline.py` 清理重推载荷中的 `visit_tasks` |

## 3. 这次不改

- 不改 `recap_lite` 轻量复盘卡、企微 legacy 精简卡与简报群纯文本格式。
- 不改日报 / 周报的任务统计与 `sales_task_created` 任务创建通知。
- 不改 `SiteSetting.get_setting("visit_record_templates")` 的数据库优先覆盖机制；已配置数据库覆盖项的环境需随上线同步更新。
