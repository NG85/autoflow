# 例会复盘：前端接入

例会复盘要三个链接，页面怎么拆参照拜访复盘（列表、`/v2/behavior/{id}/recap`、`/v2/behavior/{id}/extract`）。单报告页里放两个 tab，默认是经营复盘，再加管理评价。每个 tab 是一份报告，各自有查看抽取的入口。见第 8 节。

| 链接 | 地址 | 对照 |
| --- | --- | --- |
| 列表 | `/v2/business/leader-meeting-review?start_date=&end_date=` | 拜访列表 |
| 单报告 | `/v2/business/leader-meeting-review/{report_id}?date=` | 经营复盘，默认 tab |
| 管理评价 | 同一地址加 `tab=management` | 这份管理评价报告 |
| 经营复盘抽取 | `/v2/business/leader-meeting-review/{report_id}/extract?tab=&date=` | `/v2/behavior/{id}/extract?tab=` |
| 管理评价抽取 | `/v2/business/leader-meeting-review/cxo/{insight_id}/extract?tab=` | 管理方法建议 |

登录态沿用现有 CRM 接口。列表和报告正文向 base-api 要。抽取项向本服务要。不要传别人的用户 id。

登录后打开抽取链接就能看待办候选和经营事项，不按身份收窄。两类都有时，待办候选在前，经营事项在后。卡片正文是会议总结，总结下面是「完整复盘报告」，再下面用按钮打开这两类抽取。列表和报告正文仍向 base-api 要，权限由那边控制。

能改的是业务负责人、报告提交人（`bi_reports.created_by`），以及负责人汇报链上两级内的上级（本部门负责人，以及再上一级）。公司级管理人员和其他人只看。查询结果里的 `can_manage` 为 `false` 时，不要画赞踩、忽略、转任务、评论和回复。这些写入接口对他们返回 404。

赞踩和忽略记在条目上，一份状态，后一次覆盖前一次。评论是线程，每人改自己写的那条。

| 从哪进来 | 打开 |
| --- | --- |
| 负责人今日重点底部「团队例会复盘」 | 列表 |
| 列表里点一条 | 单报告 |
| 例会复盘抽取卡的「查看」或「更多（N）」 | 抽取页，并带上对应 `tab` |
| 单报告上的抽取入口 | 抽取页。没指定 `tab` 时打开第一个 |
| 例会管理评价卡「完整评价报告」 | 单报告页，并选中「管理评价」 |
| 例会管理评价卡「原复盘报告」 | 单报告页，默认「经营复盘」 |
| 例会管理评价卡底部按钮 | 管理评价抽取页，并带上对应 `tab` |

---

## 1. 从卡片进页面

负责人今日重点底部按钮：

```text
/v2/business/leader-meeting-review?start_date=2026-10-12&end_date=2026-10-18
```

| 参数 | 含义 |
| --- | --- |
| `start_date` | 起始日，`YYYY-MM-DD`，含当天。不必是周一 |
| `end_date` | 结束日，`YYYY-MM-DD`，含当天。不必是周日 |

列表按这两个日期筛报告业务日，任意起止都可以，不要求凑成一整周。今日重点按钮在周二到周日出现，填入本周一到本周日。周一不放这个按钮。地址里没有 `owner_id`，也不要自己补。能看到哪些报告，由列表接口按当前登录人决定：本人上传的，以及下属上传的。

抽取卡上的「待办候选」「经营事项」按钮打开抽取页。总结下面的蓝链「完整复盘报告」打开单报告页，不带日期：

```text
/v2/business/leader-meeting-review/<bi_reports.report_id>/extract?tab=employee_todo_candidates&date=2026-10-28
/v2/business/leader-meeting-review/<bi_reports.report_id>
```

| 参数 | 含义 |
| --- | --- |
| 路径里的 `report_id` | `bi_reports.report_id`。抽取查询、报告详情都用它。不是 `execution_id` |
| `date` | 业务日，只用于展示。调抽取接口不传它，查询按路径里的 `report_id` |
| `tab` | `card_links[].key`。待办候选是 `employee_todo_candidates`，经营事项是 `management_events` |

卡片正文是 `bi_reports.report_content` 里的 `summary`，不展开单条抽取。多于一条时按钮写成「待办候选（N）」「经营事项（N）」。钉钉没有这组按钮，抽取入口写成同行蓝链，多条之间用「｜」分隔（两边留空格）。飞书底部仍是独立按钮。抽取页展示这一份报告的待办候选和经营事项。

---

## 2. 列表和单份报告

这两份数据在 base-api，本服务不读 `bi_reports`，也没有列表和正文接口。

不要用 Aldebaran 的 `POST /api/v1/review/list` 和 `POST /api/v1/review/query` 来接列表和单报告。`report_type=leader_meeting_review` 在那套列表里不按上传人收窄，日期筛的是 `created_at`。详情认的是 `execution_id`，和卡片上的 `report_id` 不是同一个字段。

交给 base-api 的条件：

| 场景 | 入参 | 不要传 |
| --- | --- | --- |
| 列表 | URL 的 `start_date`、`end_date`。按报告业务日筛，两端都包含，不必按周对齐 | `owner_id`、别人的用户 id |
| 单份详情 | 列表项或 URL 上的 `report_id` | `execution_id` 代替 `report_id` |

列表项至少要能渲染这些字段，名字以 base-api 实际响应为准：

| 页面要用 | 含义 |
| --- | --- |
| `report_id` | 点进去之后作为单报告路径，也传给抽取接口 |
| 业务日 | 列表上的日期。写到单报告地址时用参数名 `date` |
| 标题 | 没有标题时用业务日 |
| 上传人 | 可空。空着不占一行 |

点一条报告时，打开单报告，不要停在列表上：

```text
/v2/business/leader-meeting-review/<report_id>?date=YYYY-MM-DD
```

单报告只渲染 base-api 详情里的 Markdown，对照拜访复盘的完整报告页。正文为空时提示暂无报告正文。抽取不画在这一页，放一个入口到抽取页。

这段日期里没有报告，就是空状态。加载失败可以重试。

---

## 3. 抽取页

独立页面，对照拜访复盘的 `/extract`。交互对齐团队今日重点里的「今日需介入」（赞踩、忽略、转任务、评论、挂已有任务）。写入地址用下面第 4 到第 7 节，不要调用今日重点的写入接口。评论比今日需介入多一个能力：作者可以改自己的正文。点名和回复的提醒见第 7 节，规则与 `backend/docs/comment-notify-frontend.md` 相同。

```http
GET /api/v1/crm/leader-meeting-reviews/{report_id}/extracts
```

路径里的 `report_id` 传给这个接口。不传 `report_date`，也不传用户 id。登录即可查看该报告的全部抽取。还没有抽取时，HTTP 200，`items` 为 `{}`，`card_links` 为 `[]`，`can_manage` 为 `false`。抽取页显示空状态。报告正文在单报告页，仍走 base-api。

成功响应：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "report_id": "RPT-1",
    "report_date": "2026-10-28",
    "todo_proposals_status": "ok",
    "items": {
      "employee_todo_candidates": [],
      "management_events": []
    },
    "card_links": [
      { "key": "employee_todo_candidates", "title": "待办候选", "url": "https://.../v2/business/leader-meeting-review/RPT-1/extract?tab=employee_todo_candidates&date=2026-10-28" },
      { "key": "management_events", "title": "经营事项", "url": "https://.../v2/business/leader-meeting-review/RPT-1/extract?tab=management_events&date=2026-10-28" }
    ],
    "can_manage": true,
    "uploader_user_id": "上传人的本地 user id"
  }
}
```

`todo_proposals_status`：`ok` 表示已查过提案，行上 `null` 可走 base-api；`skipped` / `failed` 时不要把 `todo_proposal: null` 当成无提案，可重试拉列表。`can_manage` 为 `false` 时整页只读：抽取照常展示，不要画第 4 到第 7 节的操作。负责人、提交人或汇报链上级打开时为 `true`。其他人，包括公司级管理人员，为 `false`。`uploader_user_id` 是这份报告上传人的本地 user id，评论点名时用来放进接收人名单。对不上或查不到档案时为 `null`。

tab 不写死。按 `card_links` 的顺序渲染，文案用 `title`，条数用 `items[key].length`。没有的类型不出现，不要留空 tab。`tab` 能对上某个 `key` 时打开它；对不上或没传时打开第一个，并把 `tab` 写回地址栏。切换 tab 时只改 `tab`，路径里的 `report_id` 和 `date` 保持不变。

服务端已按 `confidence` 从高到低排好。页面不要再排。

### 待办候选 `employee_todo_candidates`

排在经营事项前面。没有这类时不出现。赞踩、忽略、转任务、评论都要。

先看 `data.todo_proposals_status`。只有 `ok` 时，`todo_proposal: null` 才表示确认无提案。

`todo_proposals_status=ok` 时只根据 `todo_proposal` 与 `adopted_todo_id` 判定（不看 `tasks`）：

1. `todo_proposal` 已转正（`ACCEPTED` + `accepted_todo_id`）→ 只放任务入口。点入口时：若还没有 `adopted_todo_id`，先空 body promote 写回，再进详情；写回失败仍用 `accepted_todo_id` 打开。
2. `todo_proposal` 未转正 → 「忽略｜转任务」。
3. 无提案但有 `adopted_todo_id` → 只放任务入口，直接进详情。
4. 皆无 → 「忽略｜转任务」。

走「忽略｜转任务」时：

```text
王磊
确认预算审批流程
截止 本周五
验证：拿到参与人                                  赞  踩

[ 忽略 ]  [ 转任务 ]
```

| 字段 | 展示 |
| --- | --- |
| `unique_id` | 后续写入用 |
| `assignee_name` | 标题。空则不写姓名 |
| `action` | 标题下面一行。空则用 `claim` |
| `due_text` | `截止 {due_text}`。空则不写。这是原文，例如「本周五」，不要解析成日期 |
| `verification_criteria` | `验证：{verification_criteria}`。空则不写 |
| `claim` | `action` 的兜底 |
| `status` | `PENDING` 待处理，`ADOPTED` 已转任务，`REJECTED` 已忽略 |
| `reject_reason` | 忽略原因。未忽略时 `null` |
| `adopted_todo_id` | 转任务写回的**主任务**编号。没有时 `null`。忽略 / 转任务只认这个 |
| `todo_proposal` | 员工待办有此字段：有预建提案为摘要，没有为 `null`。经营事项**无**此字段。形状见下表 |
| `feedback` | `up`、`down` 或 `null` |
| `feedback_comment` | 赞踩附言。撤销后为 `null` |
| `feedback_at` | 北京时间，无时区。未赞踩时 `null` |
| `tasks` | 「挂已有任务」旁路摘要，可多条；不参与忽略 / 转任务判定。没有时是 `[]` |
| `comments` | 评论线程，没有时是 `[]`。见第 7 节 |
| `confidence` | 不必做成控件 |

`todo_proposal` 摘要：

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

忽略后 `adopted_todo_id` 变为 `null`，`tasks` 不变。主任务入口用 `accepted_todo_id` 或 `adopted_todo_id` 打开现有任务页。

### 经营事项 `management_events`

排在待办候选后面。没有这类时不出现。赞踩和评论都要。不要画忽略、转任务。

```text
甲客户 · 关键人
路径要调整

由区域负责人协助引荐                          赞  踩
```

| 字段 | 展示 |
| --- | --- |
| `unique_id` | 后续写入用。重新进页要再拉一次，不要缓存 |
| `business_object` | 标题前半。空则不写 |
| `management_issue` | 标题后半，中间用 ` · `。两个都空时退回 `claim` |
| `change_summary` | 标题下面一行。空则用 `claim` |
| `leader_management` | 再空一行。空则不写 |
| `claim` | 上面两处的兜底，不要单独再画一行 |
| `confidence` | 只参与服务端排序，不必做成控件 |
| `status` | 行上的状态。这类不提供忽略或转任务，不要画成「待处理 / 已忽略」 |
| `feedback` | `up`、`down` 或 `null` |
| `feedback_comment` | 赞踩附言。撤销后为 `null` |
| `feedback_at` | 北京时间，无时区。未赞踩时 `null` |
| `comments` | 评论线程，没有时是 `[]`。见第 7 节 |

---

## 4. 赞 / 踩

经营事项和员工待办都走这个地址。不要调今日重点的赞踩接口。

```http
POST /api/v1/crm/leader-meeting-reviews/items/{unique_id}/feedback
```

| 操作 | body |
| --- | --- |
| 赞 | `{ "feedback": "up", "feedback_comment": null }` |
| 踩，可附言 | `{ "feedback": "down", "feedback_comment": "依据不足" }` |
| 撤销 | `{ "feedback": null }` |

`feedback_comment` 最长 500。只有 `up` 或 `down` 时才保存附言。撤销会把附言和时间一并清空。再点一次当前已亮的图标就是撤销。点另一个图标就是切换。赞踩不改 `status`。

成功的 `data` 含 `unique_id`、`feedback`、`feedback_comment`、`feedback_at`。写回这一条即可。

| HTTP | 何时 |
| --- | --- |
| 404 | 条目不存在、已作废，或当前登录人不是负责人、提交人，也不是负责人汇报链上的上级。`detail` 为「例会复盘条目不存在或无权限」 |
| 422 | `feedback` 不是 `up`、`down` 或空 |

## 5. 忽略 / 无提案回绑

只接受员工待办（及管理行为建议）的 `unique_id`。经营事项放进来时，这一条 `ok` 为 false，其它条照常写入。`action=reject` 用于忽略；无预建提案走 base-api 创建任务后，可提交 `action=adopt` + `adopted_todo_id` 回绑任务 ID。

```http
POST /api/v1/crm/leader-meeting-reviews/items/decisions
```

```json
{
  "items": [
    {
      "unique_id": "列表里的 unique_id",
      "action": "reject",
      "adopted_todo_id": null,
      "reject_reason": null
    }
  ]
}
```

| 字段 | 约束 |
| --- | --- |
| `items` | 1 到 100 条。同一次请求里 `unique_id` 不能重复 |
| `action` | `reject` 表示忽略；无预建提案走 base-api 创建任务后可传 `adopt` + `adopted_todo_id` 回绑 |
| `adopted_todo_id` | 忽略时清空；`adopt` 时传入非空值会写回，不传则保留原值 |
| `reject_reason` | 忽略时可写原因，最长 1000，可空 |

页面上一次只提交当前一条。忽略只改本地状态，不创建或取消候选提案。经营事项仍然不能忽略成转任务路径。

成功时看每条自己的 `ok`。`ok: true` 的 `data.results` 里带 `status`、`reject_reason`、`adopted_todo_id` 和赞踩字段。把返回写回对应卡片。`ok: false` 表示无权限、已作废或不是员工待办。

点「忽略」先收原因（可空），再提交 `action=reject`。

## 6. 转任务

经营事项和管理评价会 404。按顺序：

1. **提案已转正**：点任务入口时，若还没有 `adopted_todo_id`，先空 body promote 写回，再进详情。
2. **提案未转正**：进创建页，用本条 `action` / `claim`、`assignee_*`、`due_text` 等预填，改稿后提交

```http
POST /api/v1/crm/leader-meeting-reviews/items/{unique_id}/promote
```

服务端 update+accept。成功的 `data` 含 `todo_id`、`proposal_id`、`status`；`todo_id` 写入 `adopted_todo_id`。

3. **无提案但有 `adopted_todo_id`**：进详情。
4. **皆无**（且 `todo_proposals_status=ok`）：base-api 建任务后，可调 `POST .../items/decisions`（`action=adopt` + `adopted_todo_id`）回绑，或调下面挂任务接口（`adopt: true`）回绑并同步挂入卡片 `tasks`。`skipped` / `failed` 时不要走这一步。

promote HTTP：无提案为 **409**（`detail`「未找到可转正的候选提案」）时才 fallback base-api；**404** 表示条目不存在或无权限、经营事项/管理评价，**不要**建任务。未登录返回 **401**。已有未删除的 `adopted_todo_id` 时 promote 返回原来的编号。不要用 `tasks` 是否为空来决定画不画「忽略｜转任务」。拜访复盘见 `backend/docs/visit-record-extract-frontend.md`。

### 挂已有任务（旁路）

把别处已经建好的任务挂到这条员工待办上（写入 `tasks`，可多条）。不替代上面的转任务判定。经营事项调用会 404。

```http
POST /api/v1/crm/leader-meeting-reviews/items/{unique_id}/tasks
```

```json
{ "todo_id": "刚创建的任务 unique_id", "adopt": false }
```

`adopt` 默认 `false`。传 `true` 时：任务挂上，并且 `status` 变成 `ADOPTED`，`adopted_todo_id` 写成这条任务（无提案路径可用它回绑主任务编号）。创建失败就不要调用这个接口。

成功的 `data` 含 `unique_id`、`todo_id`、`adopted`、`status`。返回里没有任务标题。写回成功后重新拉一次抽取，用新的 `tasks` 渲染。同一条任务重复写回不会多出一行。

| HTTP | 何时 |
| --- | --- |
| 404 | 不是负责人、提交人或汇报链上级的员工待办。经营事项也是 404 |
| 422 | `todo_id` 为空、任务不存在或已删除。此时采纳状态不会变 |

## 7. 评论

经营事项和员工待办都走这个地址。不要调今日需介入的评论接口。

能改这条抽取的人（负责人、提交人，或负责人汇报链上两级内的上级）都可以写新评论、回复任意一条已有评论。`author_id` 等于当前登录用户时才显示「修改」。不能改别人的正文，也不能删除。点名把 `@姓名` 写进 `content`，接收人放进 `recipient_user_ids`。名单不落库，刷新后只看正文里的 `@姓名`。

保存成功后发评论提醒。推送失败不影响评论已经保存。自己给自己不推。卡片文案见 `backend/docs/comment-notify-frontend.md` 第 5.1 节。每位收件人都带抽取页链接，打开对应 tab。登录后就能看到抽取；不能改的人页面只读。回复先引用被回复的原文，新写的话在引用下面。修改后再推一次，标题带「编辑过」。

| 操作 | `recipient_user_ids` | 谁收到 |
| --- | --- | --- |
| 顶层，不点名 | 不传或 `[]` | 上传人。上传人自己写的不推 |
| 顶层，点名了 | 传 | 只发给名单里的人。要同时通知上传人，把 `uploader_user_id` 放进去 |
| 回复 | 传 | 被回复评论的 `author_id`，再加上点名人。不放原作者，原作者收不到 |
| 修改自己的正文 | 与上面相同 | 再推一次，标题带「编辑过」 |

```http
POST /api/v1/crm/leader-meeting-reviews/items/{unique_id}/comments
```

回复并点名一个人：

```json
{
  "comments": [
    {
      "content": "@王磊 周五前给结论",
      "reply_to_id": "被回复评论的 id"
    }
  ],
  "recipient_user_ids": ["被回复评论的 author_id", "王磊的本地 user id"]
}
```

修改自己的正文不改回复关系：

```json
{
  "comments": [
    { "id": "自己那条评论的 id", "content": "改后的正文" }
  ]
}
```

| 字段 | 约束 |
| --- | --- |
| `comments` | 1 到 20 条。页面一次发一条 |
| `content` | 不能为空白，最长 2000。点了名就把 `@姓名` 写在正文里 |
| `reply_to_id` | 回复时填写，必须是本条已有评论的 `id`，包括回复的回复。新评论和修改都不填 |
| `id` | 只在修改时填写。不存在，或不是当前用户写的，整次请求失败，本次都不会写入 |
| `author_id` | 可不传。传了必须是当前登录用户的本地 user id |
| `recipient_user_ids` | 本地 user id。按上面的表组装。不传或空列表走默认接收人 |

查询和写入返回的每条评论：

```json
{
  "id": "评论 id",
  "reply_to_id": null,
  "author_id": "本地 user id",
  "author": "甲",
  "content": "先确认范围",
  "created_at": "2026-10-30T10:00:00"
}
```

| 字段 | 展示 |
| --- | --- |
| `id` | 回复和修改时回传。修改按钮只在它的 `author_id` 是当前用户时出现 |
| `reply_to_id` | 空是顶层。非空指向同一条抽取里另一条评论的 `id`。接口不组树，页面自己组 |
| `author_id` | 本地 user id。用来判断能不能修改，不要展示 |
| `author` | 展示名 |
| `content` | 正文 |
| `created_at` | 北京时间，无时区。按这个升序 |

成功的 `data` 含 `unique_id` 和保存后的整段 `comments`。用它替换这一条上的 `comments`，不要只把本次提交的那几条接在后面。

| HTTP | 何时 |
| --- | --- |
| 400 | 正文为空、`author_id` 不是当前用户、`reply_to_id` 对不上，或在改别人的评论。`detail` 为具体原因 |
| 404 | 条目不存在、已作废，或当前登录人不是负责人、提交人，也不是负责人汇报链上的上级。`detail` 为「例会复盘条目不存在或无权限」 |

---

## 8. 例会管理评价

这是发给 CXO 的另一张卡，标题「例会管理评价｜负责人｜日期」。查到原例会负责人时，正文第一行是「负责人：姓名」。列表不新增一种行。一场会仍是一行，点进去还是现在的报告页。页内两个 tab：

| tab | 默认 | 这一页放什么 | 查看抽取 |
| --- | --- | --- | --- |
| 经营复盘 | 是 | 现有复盘报告 | 原来的抽取页 |
| 管理评价 | 否 | 这份管理评价报告 | 管理评价抽取页 |

没有管理评价时不画第二个 tab。经营复盘和管理评价的正文都向 base-api 要，不向本服务要。有了这场例会复盘报告，才有对这个例会负责人的管理评价报告。管理评价不按日期筛，用这场会的 `report_id` 到 `crm_entity_insight` 里取：

| 条件 | 值 |
| --- | --- |
| `period_key` | 这场会的 `bi_reports.report_id`。这是报告 id，不是日期 |
| `entity_type` | `USER` |
| `entity_id` | 原例会负责人的 oauth id |
| `insight_type` | `LEADER_MEETING_BEHAVIOR_EVAL` |
| `is_deleted` | `0` |
| `expires_at` | 为空，或晚于当前 UTC |

多于一条时按 `generated_at`、`id` 取最新一条。没有这样的行就不画「管理评价」。正文用 `detail_text`。响应里带这条洞察的 `unique_id`，前端拿它打开管理评价抽取。本服务只提供管理评价抽取查询。

`insight_id` 是 `crm_entity_insight.unique_id`，不是 `bi_reports.report_id`。不要用复盘的 `report_id` 调管理评价抽取，也不要把「管理方法建议」并进待办候选、经营事项。管理方法建议**不走**预建提案 / promote / 「忽略｜转任务」主路径（不入提案池，本列表也不挂 `todo_proposal`）。可画赞踩、评论；忽略若需要可调 decision `reject`。不要画转任务，也不要调 promote 或按无提案走 base-api。写入地址仍用第 4、5、7 节（赞踩、忽略、评论），`unique_id` 用管理评价抽取里的那条；挂任务旁路（第 6 节）仅在产品明确要求时再用。只有会收到 CXO 今日重点的人能打开。被评价的人自己也是 CXO 时，可以打开对自己的评价。不是 CXO 时接口是 404。`can_manage` 为 `false` 时不要画操作。

卡片正文是摘要。有原文、并且带了原复盘报告 id 时，摘要下面放「完整评价报告」，打开同一报告页并选中「管理评价」。再加「原复盘报告」，打开同一页的「经营复盘」。两条链之间用「｜」分隔（两边留空格）。底部按钮是「管理方法建议」，多于一条写成「管理方法建议（N）」。钉钉没有按钮，抽取入口写成同一行蓝链。企微与飞书同一套文案：有全文时主跳转是「完整评价报告」，并另有「原复盘报告」，横栏是「管理方法建议」；没有全文时主跳转改为「管理方法建议」。总评、关键数据、已解决、未解决留在管理评价全文里，不出现在抽取页。

```text
/v2/business/leader-meeting-review/<report_id>?date=
/v2/business/leader-meeting-review/<report_id>?tab=management
/v2/business/leader-meeting-review/<report_id>/extract?tab=&date=
/v2/business/leader-meeting-review/cxo/<insight_id>/extract?tab=leader_behavior_coaching
```

| 参数 | 含义 |
| --- | --- |
| `tab` | 报告页上不传或不是 `management` 时打开「经营复盘」。`management` 打开「管理评价」。抽取页上的 `tab` 仍是抽取分类 |
| `report_id` | 这场会的复盘报告。两个 tab 用同一个值。管理评价跟着它查，地址上不带 `date` |
| 抽取路径里的 `insight_id` | 管理评价的 `unique_id`。只用于管理评价抽取 |
| `tab` | 抽取页里的一类。管理方法建议是 `leader_behavior_coaching` |

| 从哪进来 | 打开 |
| --- | --- |
| 列表里点一条 | 报告页，「经营复盘」 |
| 「经营复盘」上的查看抽取 | 原来的抽取页 |
| 「管理评价」上的查看抽取 | 管理评价抽取页，路径参数用 base-api 返回的 `insight_id` |
| 例会管理评价卡「完整评价报告」 | 报告页，「管理评价」 |
| 例会管理评价卡「原复盘报告」 | 报告页，「经营复盘」 |
| 例会管理评价卡底部按钮 | 管理评价抽取页，并带上对应 `tab` |

管理评价抽取向本服务要。不传用户 id，也不传日期。这个接口不返回管理评价全文：

```http
GET /api/v1/crm/leader-meeting-reviews/cxo/{insight_id}/extracts
```

还没有抽取时，HTTP 200，`items` 为 `{}`，`card_links` 为 `[]`，`can_manage` 为 `false`。抽取页显示空状态。不是 CXO 今日重点的接收人时，HTTP 404，`detail` 为「管理评价抽取不存在或无权限」。不要展示条目。被评价的人若在这份接收人里，按 CXO 打开。

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "insight_id": "insight-1",
    "report_date": "2026-11-23",
    "items": {
      "leader_behavior_coaching": [
        {
          "unique_id": "item-1",
          "claim": "下一场先确认沟通人。",
          "why": "管理方法建议写了这个做法",
          "confidence": 0.84,
          "status": "PENDING",
          "reject_reason": null,
          "adopted_todo_id": null,
          "feedback": null,
          "feedback_comment": null,
          "tasks": [],
          "comments": []
        }
      ]
    },
    "card_links": [
      {
        "key": "leader_behavior_coaching",
        "title": "管理方法建议",
        "url": "https://.../v2/business/leader-meeting-review/cxo/insight-1/extract?tab=leader_behavior_coaching"
      }
    ],
    "can_manage": true,
    "uploader_user_id": null
  }
}
```

`can_manage` 在能打开时为 `true`。管理方法建议画赞踩、评论；忽略用 decision `reject`（第 5 节）。**不要**画「忽略｜转任务」里的转任务，也**不要**调第 6 节 promote。响应里没有 `todo_proposals_status` / `todo_proposal`。`uploader_user_id` 固定 `null`。不要把被评价负责人放进评论接收人。

tab 按 `card_links` 的顺序渲染，文案用 `title`，条数用 `items[key].length`。没有的类不留空 tab。`tab` 能对上某个 `key` 时打开它；对不上或没传时打开第一个，并把 `tab` 写回地址栏。服务端已按 `confidence` 从高到低排好。

一条建议：

```text
下一场先确认沟通人。
管理方法建议写了这个做法
```

| 字段 | 展示 |
| --- | --- |
| `claim` | 这一条的正文 |
| `why` | `claim` 下面一行。空则不写 |
| `unique_id` | 不展示。`can_manage` 为 `true` 时拿去调赞踩 / 忽略 / 评论 |
| `status` | `PENDING` 待处理，`REJECTED` 已忽略（本类不走转任务主路径，不要画成「已转任务」入口） |
| `feedback` / `feedback_comment` | 与待办候选相同 |
| `comments` | 与待办候选相同 |
| `tasks` | 旁路挂载摘要；本类默认不要画转任务 / promote |
| `adopted_todo_id` / `reject_reason` | 可有；忽略会清 `adopted_todo_id` |
| `todo_proposal` | **无此字段** |
| `confidence` | 不必做成控件 |

抽取页只有一个 tab：

| `key` | 标题 |
| --- | --- |
| `leader_behavior_coaching` | 管理方法建议 |
