# 拜访复盘抽取：忽略｜转任务（前端）

可转任务类目走 Aldebaran 预建提案 + 本服务 promote。交互文案是「忽略｜转任务」，不要再画「采纳」。判定与销售今日重点、例会员工待办同一套：先看 `todo_proposals_status`，再看 `todo_proposal`，再看行上 `adopted_todo_id`。

谁能写：仅**记录人**。其他人可看复盘时，不要画忽略 / 转任务写入；写入接口会对非记录人失败。

## 1. 可转任务类目

| `item_type` | 走忽略｜转任务 |
| --- | --- |
| `SUGGESTED_ACTION` | 是 |
| `NEXT_VISIT_PLAN` | 是 |
| `KEY_GAP` | 是 |
| `BUSINESS_CHANGE` | 是 |
| `CONCLUSION` | 否 |
| `POTENTIAL_OPP` | 否（仍走创建新商机） |

## 2. 列表

抽取挂在复盘响应里：

```http
GET /api/v1/crm/visit_records/{record_id}/recap
```

看 `data.extract`：

| 字段 | 含义 |
| --- | --- |
| `extract.items` | 按 `item_type`（或 card 归并后的 key）分组的条目 |
| `extract.todo_proposals_status` | `ok` / `skipped` / `failed`。仅 `ok` 时，行上 `todo_proposal: null` 表示确认无提案 |
| `extract.card_links` | 入口；有则按它画 tab |

可转任务条目带 `todo_proposal`（摘要或 `null`）。不可转类目**没有**该字段。

`todo_proposal` 摘要形状：

| 字段 | 含义 |
| --- | --- |
| `proposal_id` | 提案编号 |
| `proposal_status` | 如 `CANDIDATE`、`ACCEPTED` |
| `title` / `description` | 创建页预填 |
| `due_date` | 可空 |
| `priority` | `HIGH` / `MEDIUM` / `LOW`，可空 |
| `owners` | `[{ user_id, user_name? }]`，可空数组 |
| `accepted_todo_id` | 已转正时的任务编号，否则 `null` |
| `source_ref_id` | 一般等于本条 `unique_id` |

行上还有 `adopted_todo_id`（主任务编号）、`status`（`PENDING` / `ADOPTED` / `REJECTED`）、`reject_reason`。展示文案用「待处理 / 已转任务 / 已忽略」。

## 3. 怎么画按钮

先看 `extract.todo_proposals_status`。`skipped` / `failed` 时不要按 `todo_proposal: null` 走 base-api，可重试拉 recap，或只按已有 `adopted_todo_id` / 提案摘要展示。

`todo_proposals_status=ok` 时（不看其它旁路字段）：

1. `todo_proposal` 已转正（`ACCEPTED` 且有 `accepted_todo_id`）→ 只放任务入口。点入口时：若还没有 `adopted_todo_id`，先空 body promote 写回，再进详情；写回失败仍用 `accepted_todo_id` 打开。
2. `todo_proposal` 未转正 → 「忽略｜转任务」。点转任务进创建页，用抽取字段 + 提案摘要预填，改稿后 promote。
3. 无提案但有 `adopted_todo_id` → 只放任务入口，直接进详情。
4. 皆无 → 「忽略｜转任务」。点转任务走 base-api 建任务。拜访**没有**挂任务回绑接口；decision 也不写 `adopted_todo_id`。主路径依赖预建提案 + promote。无提案且 status 为 `ok` 时 base-api 建完刷新后，行上可能仍无任务入口，直到有提案可 promote 或产品另补回绑。

## 4. 忽略

```http
POST /api/v1/crm/visit_records/{record_id}/recap/decisions
```

前端只提交 `action=reject`（原因可空）。只改本地状态，清空本行 `adopted_todo_id`；不创建、不取消候选提案。`action=adopt` 若调用也只改 status，不要用它回绑。

页面上一次只提交当前一条。非记录人、无拜访权限时按接口错误处理。

## 5. 转任务（promote）

```http
POST /api/v1/crm/visit_records/{record_id}/recap/items/{unique_id}/promote
```

请求体可带 `title`、`description`、`due_date`、`priority`、`owners` / `owner_ids`；空 body `{}` 合法。成功 `data` 含 `todo_id`、`proposal_id`、`status`；`todo_id` 写入行上 `adopted_todo_id`。

| HTTP | 何时 | 前端怎么做 |
| --- | --- | --- |
| 401 | 未登录 / 提案服务鉴权失败 | 重新登录 |
| 409 | `detail` 为「未找到可转正的候选提案」 | 改走 base-api（且 `extract.todo_proposals_status` 曾为 `ok`） |
| 404 | 「抽取条目不存在」「跟进记录不存在或无权限访问」等 | **不要**当无提案去建任务 |
| 422 | due/priority 等非法 | 提示改稿 |

未登录 promote 返回 **401**。已有未删除的 `adopted_todo_id` 时 promote 直接返回原编号。
