# 报告划词评论与建任务：前端接入

用户在报告正文里选中一段原文，可以写评论、回复、改本人评论，也可以建任务挂到这份报告上。接入的报告：

| 报告 | 期次 | 页面 | 可划词的区块 |
| --- | --- | --- | --- |
| 团队今日重点（重点商机、团队人效、经营趋势） | 一 | `/v2/department-highlights` | 每个条目的 `summary` 和 `detail_text` |
| CXO 今日重点（公司人效、重点商机盘点） | 一 | `/v2/company-highlights` | 每个公司或部门条目的 `summary` 和 `detail_text` |
| 拜访复盘（业务推进、销售表现） | 一 | `/v2/behavior/{record_id}/recap` | `detail_text`（iframe 里的正文） |
| 例会复盘 | 二 | `/v2/business/leader-meeting-review/{report_id}` 业务 tab | `report_content` |
| 例会管理评价 | 二 | 同一页面 `?tab=management` | `detail_text` |
| review session 报告 | 二 | `/v2/business/weekly-insight?sessionId=` | `report_content`（html 时按渲染后的文本） |
| 周计划报告 | 二 | `/v2/weekly-plan/reports/{period_key}` | `markdown` 正文；成员摘要、支持需求、AI 分析卡片不接 |

评论和任务以列表展示，每条带选中的原文。位置只记录，不在正文里高亮，也不能从评论跳回原文。

---

## 1. 报告怎么标识

请求都带 `subject_type` 和 `ref`：

| 报告 | `subject_type` | `ref` |
| --- | --- | --- |
| 今日重点、拜访复盘 | `entity_insight` | 今日重点条目的 `unique_id`；拜访复盘 `insight.unique_id` 或 `performance.unique_id` |
| 例会复盘 | `bi_report` | base-api 详情返回的 `report_id` |
| 例会管理评价 | `entity_insight` | base-api 详情返回的 `management_eval.insight_id` |
| review session 报告 | `review_cxo_report` | `GET /crm/review/sessions/{id}/cxo-report` 返回的 `unique_id` |
| 周计划报告 | `weekly_plan_report` | `GET /crm/weekly-plan/reports` 返回的 `id`；预览版和正式版的 `id` 不同，讨论各自独立 |

一条报告就是一份。CXO 一个 tab 里公司和每个部门条目各是一份，各有自己的 `ref`。一次 GET 的多个 `ref` 必须属于同一种 `subject_type`。

洞察重新生成后 `unique_id` 会变，但评论挂在服务端换算的稳定标识上，新旧 `ref` 读到的是同一组讨论。前端不需要处理。

例会复盘正文从 base-api 读，评论接口仍在 Autoflow，可见范围两边一致。

---

## 2. 读取

```http
GET /api/v1/crm/report-annotations?subject_type=entity_insight&ref=xxx&ref=yyy
```

- `ref` 可重复，按字符串去重后 1 到 50 个，超过返回 **422**。CXO 页按 tab 取，超过 50 份时分批。
- 进入页面、切换 tab 或日期、提交成功后各拉一次，不轮询。

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "reports": [
      {
        "ref": "请求里的 id",
        "default_recipients": [{"user_id": "…", "name": "张三"}],
        "task_context": {"account_id": "…", "account_name": "…", "opportunity_id": "…", "opportunity_name": "…"},
        "comments": [
          {
            "id": "…",
            "reply_to_id": null,
            "root_comment_id": "…",
            "author_id": "…",
            "author": "李四",
            "content": "@张三 先确认预算",
            "created_at": "2026-12-24T10:00:00",
            "mentions": [{"user_id": "…", "name": "张三"}],
            "anchor": {"field": "detail_text", "quote": "…", "prefix": "…", "suffix": "…", "start_offset": 120, "end_offset": 146}
          }
        ],
        "tasks": [
          {
            "unique_id": "…",
            "title": "…",
            "owner_id": "…",
            "owner_name": "…",
            "due_date": "2026-12-31",
            "status": "PENDING",
            "ai_status": "NOT_EVALUATED",
            "is_deleted": false,
            "created_at": "…",
            "anchor": {"field": "detail_text", "quote": "…", "prefix": "", "suffix": "", "start_offset": null, "end_offset": null}
          }
        ]
      }
    ]
  }
}
```

**没有出现在 `reports` 里的 `ref`**：报告不存在、当前用户看不到，或拜访记录修改后新报告还没生成。这份报告不显示划词操作，侧栏显示「暂时无法加载讨论」，不要显示成「没有评论」。

**同一份报告传了新旧两个 `ref`** 时只返回一条，以先传的为准。

**503**：查库失败。显示「暂时无法加载讨论」并允许重试，不要当成没有评论。

### 2.1 侧栏怎么排

- `comments` 和 `tasks` 各自按时间升序。侧栏把主评论（`reply_to_id` 为空）和任务合并按 `created_at` 排序。
- 回复按 `root_comment_id` 归到主评论下，回复的回复也归在同一条主评论下。回复的 `anchor` 为 `null`，原文显示主评论的。
- `root_comment_id` 指向的评论不在列表里时（父评论丢失），把这条当作没有原文的主评论显示。
- 每条主评论和任务上方显示 `anchor.quote`，按纯文本渲染。原文是评论当时的内容，可能与当前正文不同。
- 任务 `is_deleted` 为 `true` 时显示原文和「任务已删除」，其他字段为 `null`。

### 2.2 「不会发送通知」的提示

满足下列条件时，评论框显示「未 @ 任何人，不会发送通知」：

- 主评论：没 @ 人（只 @ 了自己也算），且 `default_recipients` 为空。
- 回复：没 @ 人（只 @ 了自己也算），且被回复评论的 `author_id` 是自己或为空。

@ 了人时另显示「被 @ 的人会在通知里看到选中的原文」。只提醒，不拦截。

---

## 3. 划词与 `anchor`

| 键 | 必填 | 说明 |
| --- | --- | --- |
| `field` | 是 | 今日重点 `summary` 或 `detail_text`；拜访复盘、例会管理评价只能 `detail_text`；例会复盘、review session 报告只能 `report_content`；周计划报告只能 `markdown`。不匹配时 422 |
| `quote` | 是 | 选中的原文，去掉首尾空白后 1 到 1000 字 |
| `prefix` / `suffix` | 否 | 选区前后各约 32 字，最长 64 |
| `start_offset` / `end_offset` | 否 | 区块 `textContent` 里的 UTF-16 偏移，排除图表。要么都传非负整数且 `start < end`，要么都不传 |

- 选区跨区块、跨条目，或超过 1000 字时不显示操作条。标题、部门名和图表里的文字不能选。
- 取不到位置时只传 `quote` 也能提交。
- 拜访复盘的正文在 iframe 里，选区从 iframe 的 `contentWindow` 读取。iframe 已带 `allow-same-origin`，不用改 sandbox。

---

## 4. 写评论

```http
POST /api/v1/crm/report-annotations/comments
```

```json
{
  "id": "前端生成的 UUID",
  "subject_type": "entity_insight",
  "ref": "…",
  "anchor": {"field": "detail_text", "quote": "…", "prefix": "…", "suffix": "…", "start_offset": 120, "end_offset": 146},
  "reply_to_id": null,
  "content": "@张三 先确认预算",
  "mentions": [{"user_id": "…", "name": "张三"}]
}
```

| 字段 | 约束 |
| --- | --- |
| `id` | 必须是 UUID。**同一次提交重试沿用原来的 id**，用户改了内容再提交时换新 id |
| `anchor` | 主评论必填；回复不能带 |
| `reply_to_id` | 回复时填被回复评论的 `id`，可以是一条回复 |
| `content` | 去掉首尾空白后 1 到 2000 字，超长 **422**，不截断 |
| `mentions` | 正文里仍保留的 @，每条 `{user_id, name}`。`user_id` 是本地 `users.id`，`name` 最长 64 字。按 `user_id` 去重后最多 50 人 |

- 作者由服务端取当前登录用户，不要传。
- `mentions` 用 `mentionedIdsInContent` 过滤出正文里仍有 `@姓名` 的人，再带上姓名组装。**不要用 `buildCommentRecipientIds`**：它只有 id、会带上被回复人，现有拜访页面还会让它加上记录人。被回复人由服务端加，前端不用放进 `mentions`。
- 成功返回评论对象，字段同 2 节 `comments` 的一项。

**重复提交**：`id` 已存在且作者、报告、回复对象、内容、`mentions` 里的人、`anchor` 都相同时，返回原评论，不再发通知。有任何不同返回 **409**：刷新列表并保留用户的输入。

---

## 5. 改评论

```http
PATCH /api/v1/crm/report-annotations/comments/{id}
```

```json
{
  "subject_type": "entity_insight",
  "ref": "…",
  "content": "…",
  "mentions": [{"user_id": "…", "name": "张三"}]
}
```

- 必须传 `ref`。
- 打开编辑时，用返回的 `mentions` 初始化已选的人；提交时传修改后的**完整名单**，服务端整体覆盖。不传名单会被当作把 @ 全部去掉。
- 原文不变。`content` 和 `mentions` 的校验同第 4 节。
- 内容和名单里的人都没变时直接返回，不再通知。
- 返回修改后的评论对象。

---

## 6. 建任务

1. 在报告页内打开 `BatchAddTaskModal`（走 `POST /api/v1/todo/create`），不要用任务列表的 `AddTask`，它不返回任务编号。
   - `quote` 先把换行合并成空格，再传 `initialMarkdown`，避免一段原文被「每行一条」拆成多条任务。
   - 拜访复盘把 `task_context` 传给 `initialAccount`、`initialOpportunity`。其他报告 `task_context` 为 `null`。
   - 不预填标题。
2. 在 `onCreated(todoIds)` 里逐条挂接：

```http
POST /api/v1/crm/report-annotations/tasks
```

```json
{
  "subject_type": "entity_insight",
  "ref": "…",
  "todo_id": "任务 unique_id",
  "anchor": {"field": "detail_text", "quote": "…"}
}
```

- 只能挂自己创建或自己负责的任务，否则 **403**。
- 任务不存在或已删除返回 **422**。
- 同一任务在同一份报告只挂一次。重复挂返回 200 和第一次的记录，`anchor` 不变。
- 成功返回任务项，字段同 2 节 `tasks` 的一项。

**挂接失败**：不要在 `onCreated` 里抛错，让弹窗正常关闭。报告页保留失败的 `todo_id`，提示并提供重试，只重试挂接这一步。待重试的编号只在页面内存里，刷新或离开后不再补挂，任务仍在任务列表里。

弹窗在部分任务创建失败时目前不调用 `onCreated`，需要改成也回传已成功的编号，现有调用方行为不变。

---

## 7. 通知与 `comment` 参数

保存成功后服务端发通知，失败不影响评论已保存。发给谁：

1. 回复：被回复的人，加上 @ 的人。
2. 主评论 @ 了人：只发给被 @ 的人。
3. 主评论没 @ 人：发给 `default_recipients`。有默认接收人的报告：拜访复盘的业务推进和销售那份销售表现（记录人）、例会复盘（负责人，没有时为提交人）、review session 部门报告（该场负责人）、周计划部门报告（部门负责人）。其他报告为空数组，前端照第 2.2 节提示。

收件人能看这份报告时，通知带「查看报告」按钮，链接是现有页面 URL 加 `comment={评论 id}`：

| 报告 | 链接 |
| --- | --- |
| 团队今日重点 | `/v2/department-highlights?date=&tab=&comment=` |
| CXO 今日重点 | `/v2/company-highlights?date=&tab=&comment=` |
| 拜访复盘 | `/v2/behavior/{record_id}/recap?tab=business\|performance&comment=` |
| 例会复盘 | `/v2/business/leader-meeting-review/{report_id}?date=&comment=` |
| 例会管理评价 | `/v2/business/leader-meeting-review/{report_id}?tab=management&comment=` |
| review session 报告 | `/v2/business/weekly-insight?sessionId=&agent=insight&comment=` |
| 周计划报告 | `/v2/weekly-plan/reports/{period_key}?report_type=&scope_type=&scope_id=&comment=` |

页面读到 `comment` 时打开侧栏并滚动到这条评论。CXO 页在当前 tab 各份报告的结果里找它属于哪一份。找不到时只打开报告，不报错。**页面切换 tab、日期、版本或 agent 时会保留其他参数，要同时去掉 `comment`**，否则会反复定位。

---

## 8. 错误码

| HTTP | 情况 |
| --- | --- |
| 403 | 改他人的评论；挂不是自己创建或负责的任务 |
| 404 | 报告或评论不存在，或无权看这份报告 |
| 409 | 评论 id 已存在，但内容、`mentions` 里的人、回复对象或 `anchor` 不同 |
| 422 | 字段不合法或超长；`ref` 或 `mentions` 超过 50 个；主评论缺 `anchor`；回复带 `anchor`；`reply_to_id` 不是这份报告里的评论；任务不存在或已删除 |
| 503 | 查库失败 |

---

## 9. 对接检查

- 没有返回的 `ref` 显示「暂时无法加载讨论」，不是「没有评论」。
- 评论 `id` 由前端生成；重试沿用，改了内容换新的。
- `mentions` 只放正文里仍有 `@姓名` 的人，带姓名，不放被回复人。
- 改评论时传完整 `mentions`。
- 挂接失败不抛错，报告页内提供重试。
- 切换 tab 或日期时去掉 URL 里的 `comment`。
