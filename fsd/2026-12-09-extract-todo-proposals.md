# 功能规格说明书：抽取转任务与忽略

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-09 |
| 变更窗口 | 2026-12-09 ~ 2026-12-10（含 Aldebaran 放开客户/商机校验） |
| 前置说明书 | `fsd/2026-12-04-visit-url-export.md` |
| 关联服务 | backend、Aldebaran、base-api |
| 关联功能模块 | crm/visit_records、crm/today_highlights、crm/leader_meeting_review |

拜访复盘抽取、销售今日重点、今日需介入、例会员工待办的候选提案，由 Aldebaran 在落抽取时创建（见 Aldebaran `fsd/todo/fsd_todo_proposals_create_api.md`）。本服务列表只展示抽取条目，并在可转任务条目上附带预建提案摘要。主交互按钮文案是「忽略｜转任务」。前端对接见 `backend/docs/workbench-today-highlights-frontend.md`、`backend/docs/leader-meeting-review-frontend.md`、`backend/docs/visit-record-extract-frontend.md`。例会管理方法建议不走这套。历史说明书不改。

## 1. 可转任务类目

与 Aldebaran 预建入池一致：

- 拜访复盘：`SUGGESTED_ACTION`、`NEXT_VISIT_PLAN`、`KEY_GAP`、`BUSINESS_CHANGE`
- 销售今日重点：`KEY_FINDING`、`OPEN_RISK`、`NEXT_WEEK_ACTION_CANDIDATE`
- 今日需介入：`TODAY_INTERVENTION`
- 例会员工待办：`EMPLOYEE_TODO_CANDIDATE`

结论、潜在新商机、立即处理、经营事项、例会管理评价不走这套。潜在新商机仍走创建新商机。立即处理只展示任务入口。

## 2. 列表上怎么画

可转任务条目带 `todo_proposal`（有预建提案为摘要，没有为 `null`）。列表 `data`（拜访在 `extract` 上）另带 `todo_proposals_status`：`ok` / `skipped` / `failed`。只有 **`ok`** 时，`todo_proposal: null` 才表示确认无提案；`skipped` / `failed` 时不要按 null 走 base-api，可重试拉列表，或只按已有 `adopted_todo_id` / 提案摘要展示。

「忽略｜转任务」与任务入口在 `todo_proposals_status=ok` 时根据 **`todo_proposal` 和行上 `adopted_todo_id`** 判断（**先提案，再抽取行主任务编号**）：

1. **有 `todo_proposal`，且已转正**（`ACCEPTED` 且有 `accepted_todo_id`）：只展示任务入口。点入口时：若行上还没有 `adopted_todo_id`，**先空 body promote 写回**，再进详情；已有则直接进详情。写回失败仍用 `accepted_todo_id` 打开。
2. **有 `todo_proposal`，尚未转正**（一般为 `CANDIDATE`）：展示 **忽略｜转任务**。点转任务进入创建页，可改稿后 promote。
3. **没有 `todo_proposal`，但有 `adopted_todo_id`**：只展示任务入口，直接进详情。
4. **没有提案、也没有 `adopted_todo_id`**（且 status 为 `ok`）：展示 **忽略｜转任务**。点转任务走 base-api 创建；介入/例会再建后用挂任务接口回绑主任务编号。

不单独画「采纳」。创建页预填用抽取字段。列表拉取时不写回。

介入/例会上的 `tasks` 是另一套「挂已有任务」能力（可多条），**不参与**上面的判定；界面上与评论一起展示即可。

## 3. 忽略

前端只通过 decision 提交 `action=reject`（可带原因）。只改本地状态为已拒绝，清空本行 `adopted_todo_id`；不创建、不取消候选提案。介入/例会卡片上的 `tasks` 列表不因此删除。

decision 的 `action=adopt` 若被调用，**只改本地 status**，不写 `adopted_todo_id`。最新交互不要用 adopt；页面不要画「采纳」。

## 4. 转任务与写回

按第 2 节分支：

1. **提案未转正**：promote（有改稿先 update 再 accept），成功后写回 `adopted_todo_id`。
2. **提案已转正**：点任务入口时顺带空 body promote 幂等写回，再进详情。
3. **无提案**：有 `adopted_todo_id` 则进详情；否则 base-api 建任务。介入/例会再用挂任务接口并 `adopt: true` 写回主任务编号。拜访/销售以预建提案 + promote 为主。Aldebaran 已放开 `EXTRACT_ADOPT*` 对客户/商机的必填校验，无客户商机也可预建入池；仍要求负责人。

本服务不在无提案时兜底创建提案。promote **409**（无候选提案）时前端改走 base-api；条目不存在或无权限仍是 **404**。**不要**用 decision adopt 回绑任务。

## 5. 验收

- 列表可转任务条目带 `todo_proposal`，并带 `todo_proposals_status`；仅 `ok` 时 null 可走 base-api。
- 判定只认提案与 `adopted_todo_id`（在 status 为 `ok` 时）。
- 已 ACCEPTED 且行上未绑定时，点任务入口会 promote 写回后再进详情。
- 有 CANDIDATE 时经创建页 promote；无提案且无 `adopted_todo_id` 时介入/例会能经挂任务回绑主任务编号。
- 无客户、无商机但有负责人的可转任务抽取，列表也可出现非空 `todo_proposal`。
- 忽略只调 decision reject；decision 不承担转任务写回。

## 变更记录

- 2026-12-10：对齐 Aldebaran 预建 FSD；明确列表 enrich、`todo_proposals_status`、忽略｜转任务、无提案走 base-api。
- 2026-12-09：初稿（抽取转任务接受候选提案）。
