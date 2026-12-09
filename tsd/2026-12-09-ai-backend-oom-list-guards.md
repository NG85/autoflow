# 技术规格说明书：ai-backend 列表读路径降内存

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-09 |
| 变更窗口 | 2026-12-09 |
| 前置说明书 | `tsd/2026-12-09-visit-list-linked-crm.md` |
| 对应 FSD | `fsd/2026-12-09-ai-backend-oom-list-guards.md` |
| 关联服务 | backend（ai-backend） |
| 关联功能模块 | crm/weekly_followup、crm/review、crm_account、dialect_sql |

用户可见行为见对应 FSD。无新表、迁移或权限。根因是单进程 uvicorn 在 ~670Mi 稳态下，并发打开复盘页与周跟进筛选项时把大字段/大 ID 列表物化进内存，撞上 1Gi limit。

## 1. 周跟进：标签留在 SQL

`crm_account_repo.select_account_ids_by_tag_ids` 返回可嵌入的 `SELECT unique_id`，可选 `account_id_select` 子查询收窄范围。`account_ids` 仅在非空列表时追加 `IN`；`None` 或 `[]` 不加过滤，与旧 `if account_ids:` 一致。无可用 tag id 时返回 `None`。

`list_distinct_tags_for_account_id_select` 只 `SELECT` `extra.tags`（`json_object_field`），用 `account_tags_from_json_value` 解析 MySQL `json_extract` 文本 / 列表 / bytes，再 `merge_distinct_account_tags`。不读整行 `CRMAccount`，不加 `is_deleted`（与旧 filter-options 路径一致）。

周跟进：

- `_followup_account_id_select(conds)` 替代原先物化 ID 列表的 `_list_followup_account_ids_for_entity_conds`。
- filter-options 与明细标签筛选都走上述子查询；匹配为空时条件为 `false()`。

方言：`dialect_sql.json_object_field`；`json_object_field_is_array` 复用它。

## 2. 复盘快照：列表 COUNT，详情仍全量

`fold_risk_progress_counts` 折叠 `(opportunity_id, record_type, count)`。

`_attach_risk_progress_to_items`（快照列表 enrich）改调 `_count_risk_progress_by_opportunity_ids`：`GROUP BY opportunity_id, UPPER(record_type)`，只计 `RISK` / `PROGRESS` / `OPP_SUMMARY` / `OPP_REQS_INSIGHT`，不加载 Text/JSON。

`_query_risk_progress_by_opportunity_ids` 仍供单商机详情使用；过滤与排序子查询中的 `record_type` 同样用 `UPPER(...)`，避免列表计数与详情条数因大小写不一致。

## 3. 洞察与 KPI：`load_only`，无条数上限

洞察 `POST .../insights`：

- `fields_level=basic|full` 对应 `_INSIGHT_BASIC_LOAD_COLUMNS` / `_INSIGHT_FULL_LOAD_COLUMNS`。
- 不加载 `evidence`、`metadata_`、`resolution_note`。
- `WHERE scope_type=department AND UPPER(record_type) IN ('RISK','PROGRESS')`。
- 不加 `LIMIT`；`total` 仍为本次返回条数。

KPI `GET .../kpi-metrics`：

- `list_by_session` 用 `_KPI_LIST_LOAD_COLUMNS`（含 `metric_content` / `metric_content_en`，不含 `create_time` / `update_time`）。
- 不加 `LIMIT`。

## 4. 代码落点

| 文件 | 作用 |
| --- | --- |
| `backend/app/core/dialect_sql.py` | `json_object_field` |
| `backend/app/utils/crm_account_tags.py` | `account_tags_from_json_value` |
| `backend/app/repositories/crm_account.py` | 标签子查询 / 只读 tags |
| `backend/app/api/routes/crm/weekly_followup/router.py` | filter-options 与标签筛选 |
| `backend/app/services/crm_review_service.py` | COUNT 路径与 `record_type` 统一 |
| `backend/app/api/routes/crm/review/router.py` | 洞察 `load_only` |
| `backend/app/repositories/crm_review_kpi_metrics.py` | KPI `load_only` |
| `backend/tests/test_review_list_memory_guards.py` | 解析、折叠、列排除 |

## 5. 这次不改

- 明细分页上限、1Gi limit、副本数、Aldebaran 重算接口。
- `list_all_distinct_tags` 等其它仍读 `extra` 整列的路径（周跟进 filter-options 已不再走它）。
- 洞察/KPI 不加硬截断；若单 session 文本体积极大，需另做分页或字段裁剪产品决策。

## 6. 测试

`backend/tests/test_review_list_memory_guards.py`：标签 JSON 解析、计数折叠、洞察/KPI 列不含重字段。
