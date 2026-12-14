# 功能规格说明书：拜访复盘抽取回绑商机与无提案任务

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-14 |
| 前置说明书 | `fsd/2026-12-09-extract-todo-proposals.md` |
| 关联服务 | backend、base-api |
| 关联功能模块 | crm/visit_records、crm/today_highlights、crm/leader_meeting_review |

全量四个抽取场景（拜访复盘、销售今日重点、今日需介入、例会复盘）均按 1 对 1 关联原则放开 `decisions` 接口的 `action=adopt` 回绑能力：潜在新商机（`POTENTIAL_OPP`）回绑商机 ID，可转任务类目在无预建提案走 `base-api` 创建任务后回绑 `adopted_todo_id`。历史说明书不改；前端对接见 `backend/docs/visit-record-extract-frontend.md`、`backend/docs/workbench-today-highlights-frontend.md`、`backend/docs/leader-meeting-review-frontend.md`。

## 1. 潜在新商机（`POTENTIAL_OPP`）：忽略｜创建商机

- **创建商机后回绑**：前端经创建商机流程拿到新商机 `unique_id` 后，调用拜访复盘决定接口提交 `action=adopt` 并传 `adopted_opportunity_id`。只认 `adopted_opportunity_id`，忽略入参里的 `adopted_todo_id`。
- **列表展示关联商机**：读取拜访复盘抽取时，对 `POTENTIAL_OPP` 直接按已绑定的商机 ID 关联商机表（不做 todo 兜底）。命中有效商机时返回 `adopted_opportunity_id` 与 `adopted_target_type="opportunity"`，前端展示商机跳转入口；未命中（未绑定或商机不存在）时两者均为 `null`，不展示跳转入口。
- **忽略**：提交 `action=reject`（原因可空），状态置为 `REJECTED` 并清空已绑定 ID。

## 2. 可转任务类目：无预建提案走 base-api 回绑

覆盖全部四个抽取场景的可转任务类目：
- 拜访复盘：`SUGGESTED_ACTION`、`NEXT_VISIT_PLAN`、`KEY_GAP`、`BUSINESS_CHANGE`
- 销售今日重点：`KEY_FINDING`、`OPEN_RISK`、`NEXT_WEEK_ACTION_CANDIDATE`
- 今日需介入：`TODAY_INTERVENTION`
- 例会复盘：`EMPLOYEE_TODO_CANDIDATE`（及 `LEADER_BEHAVIOR_COACHING`）

统一规则：

- 有预建提案时仍走 `POST .../promote` 转正并由后端写回 `adopted_todo_id`。
- 确认无预建提案（`todo_proposals_status=ok` 且 `todo_proposal: null`，或 `promote` 返回 409）且行上尚无 `adopted_todo_id` 时，前端走 `base-api` 创建任务，创建成功后可调用对应场景的 `decisions` 接口提交 `action=adopt` 并传 `adopted_todo_id` 回绑任务 ID（今日需介入与例会复盘仍保留 `POST .../tasks` + `adopt: true` 兼容）。
- 拜访复盘可转任务类目只认 `adopted_todo_id`，忽略入参里的 `adopted_opportunity_id`。
- 忽略仍提交 `action=reject`，清空 `adopted_todo_id`。

## 3. 验收

- `POTENTIAL_OPP` 采纳传 `adopted_opportunity_id` 后，刷新复盘页能拿到 `adopted_opportunity_id` 与 `adopted_target_type="opportunity"`；仅传 `adopted_todo_id` 不会写入。
- `POTENTIAL_OPP` 绑定的 ID 在商机表不存在时，列表不回退查 todo，`adopted_opportunity_id` 与 `adopted_target_type` 均为 `null`。
- 四个场景的可转任务类目采纳传 `adopted_todo_id` 均可成功回绑；拜访复盘传 `adopted_opportunity_id` 被忽略。
- `action=adopt` 未传 ID 时，保留行上原有的已绑定 ID；`action=reject` 清空已绑定 ID。

## 变更记录

- 2026-12-14：初稿。
