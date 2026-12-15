# 技术规格说明书：任务读取切换到新任务表

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-09 |
| 变更窗口 | 2026-12-09 |
| 前置说明书 | `tsd/2026-12-04-review-session-rag-cleanup.md` |
| 对应 FSD | `fsd/2026-12-09-crm-todo-items.md` |
| 关联服务 | backend |
| 关联功能模块 | crm/today_highlights、crm/statistics、销售任务卡片、任务周指标 |

用户可见行为见对应 FSD。没有新迁移。任务表由任务服务维护，本仓库只增加只读模型。

## 1. 模型

`app/models/crm_todo_item.py`：

- `CRMTodoItem` 对应 `crm_todo_items`。业务 id 是 `unique_id`。完成、进行中、未开始、取消读 `status`。`owner_status`、`ai_status` 是人和 AI 各自的进度，不代替 `status`。
- `CRMTodoAssignee` 对应负责人和参与人。当前统计仍用任务行上的 `owner_id`、`owner_name`。
- `CRMTodoExternalLink` 对应飞书、钉钉外部任务。当前这些查询不读外部 id。

模型在 `app/models/__init__.py` 注册。

## 2. 查询落点

原先 `FROM crm_todos` 的读取改为 `select(CRMTodoItem...)`：

- `leader_intervention_actions.require_active_todo`：按 `unique_id` 且未删除。
- `subject_interaction.load_task_summaries`：摘要列仍是标题、负责人、截止日期、`status`、`ai_status`。
- `cron_jobs` 销售任务卡片：时间范围和状态过滤打在 `due_date`、`status` 上。卡片结构里的状态字段继续叫 `ai_status`，值来自 `status`。
- `crm_statistics_service` 个人日报和团队日报：完成与未完成按 `status`。
- `crm_todo_metrics_service`：创建时间仍用 `create_time`。完成数和状态分桶用 `status`。周指标与事实表的 upsert 语句保持原样。

`crm_sales_task_statistics_service` 对 `crm_todos_weekly_metrics` 的汇总改为 `CRMTodosWeeklyMetrics` 查询。写入仍走原来的 upsert。

## 3. 这次不改

- 不读历史表 `crm_todos`，也不把旧行并进新统计。
- 不改周指标表名，不改 alembic 历史。
- 不在本仓库写入任务、负责人或外部链接。
- 抽取采纳和转任务的提案流程不变。任务存在性检查改为查新表。

## 4. 测试

`backend/tests/test_crm_todo_item_queries.py` 确认存在性检查和任务卡片 SQL 指向 `crm_todo_items.status`，并扫描 `backend/app` 不再出现历史表名。原有周指标测试仍覆盖分桶和落库。
