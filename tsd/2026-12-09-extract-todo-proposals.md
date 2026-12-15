# 技术规格说明书：抽取转任务与忽略

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-09 |
| 变更窗口 | 2026-12-09 ~ 2026-12-10（含 Aldebaran 放开客户/商机校验） |
| 前置说明书 | `tsd/2026-12-04-visit-url-export.md` |
| 对应 FSD | `fsd/2026-12-09-extract-todo-proposals.md` |
| 关联服务 | backend、Aldebaran、base-api |
| 关联功能模块 | crm/visit_records、crm/today_highlights、crm/leader_meeting_review |

用户可见行为见对应 FSD。没有新表、迁移或权限。候选提案由 Aldebaran 在抽取时写入（见 Aldebaran `tsd/todo/tsd_todo_proposals_create_api.md` P10）。本服务不 create 兜底；列表通过 Aldebaran `query` enrich，不单独对前端暴露提案查询接口。

## 1. 代码落点

列表接口在返回前调用 `enrich_grouped_items_with_todo_proposals`：对可转任务条目批量 `query` Aldebaran，写入 `todo_proposal`（摘要或 `null`），并返回 `todo_proposals_status` 写到响应上。摘要含 `proposal_id`、`proposal_status`、`accepted_todo_id`、`title` 等。不可转任务类目不写 `todo_proposal`。

`todo_proposals_status`：

- `ok`：查询成功；`todo_proposal: null` = 确认无提案
- `skipped`：请求未带用户鉴权，未查询
- `failed`：Aldebaran query 失败；行上 null **不能**当无提案

挂载点：

- 拜访复盘 `GET .../recap` → `extract.items`，status 在 `extract.todo_proposals_status`
- 销售今日重点 `GET .../today-highlights/sales` → `items`，status 在 `data.todo_proposals_status`
- 今日需介入 `GET .../today-highlights/departments` → 同上
- 例会抽取 `GET .../leader-meeting-reviews/{id}/extracts` → 同上

前端「忽略｜转任务」仅在 `todo_proposals_status=ok` 时按 `todo_proposal` 与行上 `adopted_todo_id` 判定（先提案后主任务编号）：

1. `ACCEPTED` + `accepted_todo_id` → 任务入口；点入口时若尚无 `adopted_todo_id`，先空 body promote 写回再进详情
2. 未转正提案 → 创建页改稿后 promote
3. 无提案但有 `adopted_todo_id` → 直接进详情
4. 皆无（且 status 为 `ok`）→ base-api 创建；介入/例会再 `POST .../tasks` 且 `adopt: true` 回绑

`POST .../promote`：已 `ACCEPTED` 时写回 `adopted_todo_id`；`CANDIDATE` 时有改稿先 update 再 accept；未命中候选提案 → **409**（`ProposalMissingError`）；条目不存在或无权限 → **404**。实现上 promote 成功仍可能顺带 `append_todo_id`（介入/例会旧挂载），前端判定不必读 `tasks`。

decision：前端只提交 `reject`。`adopt` 仅改本地 `status`，**不**写 `adopted_todo_id`（拜访/销售/介入/例会一致）。无提案主任务写回只走介入/例会挂任务接口。`tasks` 列表本身属于「挂已有任务」旁路。

忽略：decision `action=reject`，清 `adopted_todo_id`。

拜访 `proposal_source=EXTRACT_ADOPT_POSTVISIT`；其余 `EXTRACT_ADOPT`。Aldebaran 已放开这两类对 `account_id` / `opportunity_id` 的必填校验，缺客户/商机仍可入池；仍要求 `owner_id`。本仓列表 enrich / promote 不按客户商机过滤。

## 2. 这次不改

- 赞踩、评论、介入/例会「挂已有任务」的 `tasks` 接口。
- 潜在新商机仍走创建新商机。
- 列表 enrich **不**写回 `adopted_todo_id`；已 ACCEPTED 的写回时机是前端点任务入口。

## 3. 测试

`test_extract_todo_proposals.py` 覆盖列表挂载 `todo_proposal`、query 空为 null 且 status=`ok`、无鉴权 `skipped`、query 失败 `failed`、promote update+accept、已 ACCEPTED 写回、无提案报错。decision adopt 不写回 `adopted_todo_id` 由销售/拜访/例会相关单测锁住。

## 变更记录

- 2026-12-10：对齐 Aldebaran 预建 TSD；明确 enrich / promote 无提案 **409**→base-api、decision 不再回绑任务。
- 2026-12-09：初稿。
