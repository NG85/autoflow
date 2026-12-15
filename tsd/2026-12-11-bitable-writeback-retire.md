# 技术规格说明书：多维表格拜访回写下线与退役 todo 任务清理

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-11 |
| 变更窗口 | 2026-12-11 |
| 前置说明书 | `tsd/2026-10-10-autoflow-baseline.md`、`tsd/2026-12-11-decouple-push-weekly-metrics.md` |
| 对应 FSD | `fsd/2026-12-11-bitable-writeback-retire.md` |
| 关联服务 | backend；下游 metrics-export |
| 关联功能模块 | `celery.py`、`tasks/cron_jobs.py`、`tasks/bitable_import.py`、`admin_routes/crm_task.py`、`admin_routes/crm_todo_metrics.py`、`core/config.py`、`crm/save_engine.py` |

## 1. 多维表格回写移除

- 删除 `backend/app/tasks/bitable_import.py`（任务 `sync_bitable_visit_records` 及其查询、字段映射、upsert 实现）。
- `backend/app/tasks/__init__.py` 去掉 `sync_bitable_visit_records` 的导入和导出。
- `backend/app/celery.py`：
  - 去掉 `ENABLE_FEISHU_BTABLE_SYNC` 分支下的 Beat 注册 `sync_bitable_visit_records`，留一行下线注释。
  - 去掉 `app.tasks.bitable_import.*` 的 `cron` 队列路由。
- `backend/app/api/admin_routes/crm_task.py` 删除：
  - `POST /crm/bitable-writeback/trigger-task`
  - `POST /crm/bitable-writeback/by-record-ids`
- `backend/app/core/config.py` 删除：
  - 枚举 `BitableSyncFrequency`
  - 配置 `ENABLE_FEISHU_BTABLE_SYNC`、`FEISHU_BTABLE_SYNC_CRON`、`FEISHU_BTABLE_SYNC_FREQUENCY`、`FEISHU_BTABLE_SYNC_WINDOW_BUFFER_MINUTES`、`FEISHU_BTABLE_URL`
  - 同时清理 `WritebackFrequency` 说明和 `CRM_VISIT_RECORD_REVISE_DAILY_CUTOFF_TIME` 注释里对多维表格的引用。
- `backend/app/crm/save_engine.py`：此前从 `bitable_import` 导入表名常量 `CRM_TABLE`，改为函数内本地常量 `'crm_sales_visit_records'`，保存逻辑不变。
- 删除测试 `backend/tests/test_bitable_import_window.py`、`backend/tests/test_bitable_upsert.py`。

## 2. 退役 todo 任务清理

承接 `tsd/2026-12-11-decouple-push-weekly-metrics.md`（当时保留了任务名、路由和配置作为兜底），本次全部移除：

- `backend/app/celery.py`：
  - 删除 `rebuild_crm_todo_metrics`、`persist_crm_todo_facts_hourly_stock`、`send_sales_task_summary` 三条 `task_routes`。
  - 删除三段“开关已设置但任务已退役”的日志分支。
- `backend/app/tasks/cron_jobs.py`：删除上述三个任务函数。
- 管理端：
  - 删除整个 `admin_routes/crm_todo_metrics.py`，并在 `api/main.py` 取消 `admin_crm_todo_metrics` 的导入和路由注册。
  - 删除 `admin_routes/crm_task.py` 中的 `POST /crm/sales-task/trigger-task`。
- `backend/app/core/config.py` 删除 7 项配置：`CRM_SALES_TASK_ENABLED`、`CRM_SALES_TASK_CRON`、`CRM_SALES_TASK_FEISHU_ENABLED`、`CRM_TODO_METRICS_ENABLED`、`CRM_TODO_METRICS_CRON`、`CRM_TODO_FACTS_HOURLY_ENABLED`、`CRM_TODO_FACTS_HOURLY_CRON`。保留 `CRM_SALES_TASK_PAGE_URL`。
- 删除 `backend/tests/test_crm_todo_metrics_service.py` 中三个“任务已退役并 skipped”的测试。
- `crm_sales_task_statistics_service.py` 仅更新一处引用旧任务名的注释。

## 3. 兼容与风险

- `Settings` 配置了 `extra="ignore"`，线上 ConfigMap 里残留的上述环境变量不会导致启动报错，可后续清理。
- 取消“保留任务名”后，队列里若还有这三个任务的旧消息，worker 会报未注册任务。这些任务早已不在 Beat 注册，一般不会有残留，部署后看日志确认。
- 外部脚本若调用了已移除的 5 个管理端接口，会得到 404，部署前确认没有调用方。

## 4. 这次不改

- `CRMTodoMetricsService`、`CRMSalesTaskStatisticsService` 及其写方法，`crm_todos_weekly_metrics`、`crm_todo_metrics_facts` 表结构与 Alembic 迁移。
- `platforms` 层（`lark_client`、钉钉 client、`url_parser`）里通用的多维表格读写方法和 `backend/scripts/` 下的飞书读取脚本。
- `crm_visit_records_writeback`（回写到外部 CRM）、`rebuild_crm_visit_metrics` 及其他 Beat 任务。
- 已提交的 `2026-10-10-autoflow-baseline.md` 和 `2026-12-11-decouple-push-weekly-metrics.md`；其中涉及多维表格同步和三个退役任务的描述以本文为准。
