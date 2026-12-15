# 技术规格说明书：拜访复盘抽取回绑商机与无提案任务

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-14 |
| 前置说明书 | `tsd/2026-12-09-extract-todo-proposals.md` |
| 对应 FSD | `fsd/2026-12-14-visit-extract-decision-bind.md` |
| 关联服务 | backend、base-api |
| 关联功能模块 | crm/visit_records、crm/today_highlights、crm/leader_meeting_review |

用户可见行为见对应 FSD。无新表、无 DDL 迁移、无新权限；复用外部表 `crm_postvisit_extract_items.adopted_todo_id` 列存储 `POTENTIAL_OPP` 采纳后新建的商机 `unique_id`。

## 1. 代码落点

### 1.1 写入端：`POST /api/v1/crm/visit_records/{record_id}/recap/decisions`

- 路由入参 `VisitRecordExtractDecisionItem`（`backend/app/api/routes/crm/visit_records/router.py`）新增可选字段 `adopted_opportunity_id: Optional[str]`（最大 255 字符），保留 `adopted_todo_id: Optional[str]`。
- 服务层 `save_visit_record_extract_decisions`（`backend/app/services/visit_record_extract_reader.py`）在 `action == "adopt"` 时按 `current.item_type` 分开取值：
  - `POTENTIAL_OPP`：仅读取 `adopted_opportunity_id`，忽略 `adopted_todo_id`；非空时写入 `current.adopted_todo_id`，空值时保留原值。返回 `results` 条目同步附带 `adopted_opportunity_id`。
  - 其他类目：仅读取 `adopted_todo_id`，忽略 `adopted_opportunity_id`；非空时写入 `current.adopted_todo_id`，空值时保留原值。
- `action == "reject"` 行为不变：清空 `current.adopted_todo_id`，写 `reject_reason`，`POTENTIAL_OPP` 返回项中 `adopted_opportunity_id` 为 `null`。

### 1.2 读取端：`GET /api/v1/crm/visit_records/{record_id}/recap`

- `load_visit_record_extract_response`（`backend/app/services/visit_record_extract_reader.py`）在 `build_extract_response` 之后调用 `_resolve_potential_opp_targets(session, response["items"])`：
  - 仅在 `items["POTENTIAL_OPP"]` 存在时执行；无非空 `adopted_todo_id` 时不发额外查询，直接补 `adopted_opportunity_id: None`、`adopted_target_type: None`。
  - 有候选 ID 时，单次批量查询 `crm_opportunities.unique_id IN (...)`（不做 `crm_todo_items` 兜底）。
  - 命中则写入 `adopted_opportunity_id = raw_id`、`adopted_target_type = "opportunity"`；未命中或查询异常均置为 `None`，不抬 500。

### 1.3 其余三个场景写入端（销售今日重点 / 今日需介入 / 例会复盘）

- `POST /api/v1/crm/today-highlights/sales/items/decisions`（`save_sales_highlight_decisions`，`backend/app/services/sales_immediate_actions.py`）
- `POST /api/v1/crm/today-highlights/departments/items/decisions`（`save_decisions`，`backend/app/services/leader_intervention_actions.py`）
- `POST /api/v1/crm/leader-meeting-reviews/items/decisions`（`save_meeting_review_decisions`，`backend/app/services/leader_meeting_review_actions.py`）

三者统一：在 `action == "adopt"` 时，若入参提供非空 `adopted_todo_id`，写入 `current.adopted_todo_id`；未提供时保留原值。`IMMEDIATE_ACTION`、`MANAGEMENT_EVENT` 等不可写条目过滤规则不变。

## 2. 这次不改

- `crm_postvisit_extract_items` / `crm_skill_extract_items` 表结构（由 Aldebaran 维护，Autoflow 不建表不迁移）。
- 今日需介入、例会复盘的 `POST .../tasks` 与全场景 `POST .../promote` 接口行为不变。
- `POTENTIAL_OPP` 仍不进入 `extract_todo_proposals._POSTVISIT_ELIGIBLE`，不挂 `todo_proposal`、不走 `/promote`。

## 3. 测试

- `backend/tests/test_visit_record_extract_reader.py`：
  - `test_adopt_writes_adopted_todo_id_for_non_potential_opp_and_ignores_opp_id`：覆盖可转任务类目回绑 `adopted_todo_id`、忽略 `adopted_opportunity_id`、空 adopt 保留原值。
  - `test_potential_opp_adopt_writes_opportunity_id_to_adopted_todo_id`：覆盖 `POTENTIAL_OPP` 只认 `adopted_opportunity_id`、忽略 `adopted_todo_id`、空 adopt 保留原值。
  - `test_load_extract_resolves_potential_opp_as_opportunity_only`：覆盖仅查 `crm_opportunities`（不查 `crm_todo_items`），命中返回商机 ID 与 `"opportunity"`，未命中返回 `None`。
  - `test_load_extract_skips_target_lookup_when_potential_opp_has_no_adopted_id`：无绑定 ID 时不触发额外查询。

- `backend/tests/test_sales_immediate_actions.py`：
  - `test_adopt_writes_adopted_todo_id_when_provided`：覆盖销售今日重点 `action=adopt` 传 `adopted_todo_id` 写入成功，不传时由 `test_adopt_without_todo_keeps_the_existing_link` 锁住保留原值。
- `backend/tests/test_leader_intervention_actions.py`：
  - `test_adopt_writes_adopted_todo_id_when_provided`：覆盖今日需介入 `action=adopt` 传 `adopted_todo_id` 写入成功。
- `backend/tests/test_leader_meeting_review_actions.py`：
  - `test_employee_todo_adopt_writes_adopted_todo_id`、`test_behavior_coaching_reuses_todo_actions`：覆盖例会复盘 `action=adopt` 传 `adopted_todo_id` 写入成功。

## 变更记录

- 2026-12-14：初稿。
