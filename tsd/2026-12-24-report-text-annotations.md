# 技术规格说明书：报告正文划词评论与建任务

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-24 |
| 状态 | 第一期后端已实现，前端待接入 |
| 前置说明书 | `tsd/2026-10-27-comment-notify.md`、`tsd/2026-10-30-comment-card.md`、`tsd/2026-11-12-visit-recap-audience.md`、`tsd/2026-11-17-database-dialect.md`、`tsd/2026-11-27-visit-recap-unified.md` |
| 对应 FSD | `fsd/2026-12-24-report-text-annotations.md` |
| 关联服务 | backend、base-api（只调用现有接口）、ask-anything-fe |
| 关联功能模块 | crm/report_annotations、crm/today_highlights、crm/visit_records、notification |

用户可见行为见对应 FSD。本文件的代码落点均为第一期计划，第二期只约定扩展方式。

## 1. 思路

复用 `crm_subject_interactions` 存评论和任务关联，加两个可空 JSON 列：`anchor` 存选中的原文和位置，`mentions` 存评论里 @ 的人。不新建表。位置只写入和原样返回，这次没有代码用它定位。

每类报告实现一个适配器，负责把前端传来的报告 id 换成稳定标识、判断权限、给出默认接收人和链接。

不迁移 `crm_sales_visit_records.comments`、`crm_weekly_followup_entity_summary.comments` 和 Aldebaran 的 `crm_review_opp_comment`。

## 2. 报告标识

洞察重新生成时，Aldebaran 软删旧行并插入带新 `unique_id` 的行，所以评论不能挂在 `unique_id` 上。

| subject_type | 前端传的 ref | subject_id | 期次 |
| --- | --- | --- | --- |
| `entity_insight`，今日重点 | `crm_entity_insight.unique_id` | `entity_type\|entity_id\|insight_type\|period_key` | 一 |
| `entity_insight`，拜访复盘 | `crm_entity_insight.unique_id` | `VISIT\|record_id\|insight_type`，不含 `period_key` | 一 |
| `bi_report` | `report_id` | `report_id` | 二 |
| `review_cxo_report` | 报告 `unique_id` | 报告 `unique_id` | 二 |
| `weekly_plan_report` | 报告行 `id` | 报告行 `id`，预览版与正式版天然分开 | 二 |

- 拜访复盘不能带 `period_key`：销售表现写入时取拜访日期，没有日期时取生成当天。拜访日期可以修改，修改后会重新生成，带上它评论就会挂到另一个标识上而看不到。业务推进的 `period_key` 为 NULL。一次拜访的每种报告只有一份，不带它也不会混。
- `entity_type`、`insight_type` 转大写；`period_key` 为 NULL 时用空串。超过 255 字符取 SHA-256，做法同 `intervention_anchor`。
- 按 ref 查洞察时包含已软删的行，旧页面上的 id 也能换到同一份报告。
- 只接受第一期列出的 `insight_type`，其他洞察返回 404：
  - 团队：`KEY_DEAL_REVIEW`、`LEADER_EFFICIENCY_INSIGHT`、`TEAM_OPERATING_TREND`
  - CXO：`CXO_EFFICIENCY_INSIGHT`、`CXO_KEY_DEAL_REVIEW`
  - 拜访：`POSTVISIT_REVIEW`、`POSTVISIT_REVIEW_SALES_VIEW`、`POSTVISIT_REVIEW_LEAD_VIEW`、`VISIT_SALES_PERFORMANCE_SALES_VIEW`、`VISIT_SALES_PERFORMANCE_LEADER_VIEW`
- 一条洞察就是一份报告。CXO 一个 tab 里的公司和各部门条目各有自己的 `ref` 和 `subject_id`。
- 第二期的例会管理评价存在 `crm_entity_insight`（`LEADER_MEETING_BEHAVIOR_EVAL`），归 `entity_insight`；`bi_report` 只承载例会复盘。它的 `period_key` 是例会报告 id，缺失时退回每次都变的 `execution_id`，接入时要排除这种行或改用别的标识。
- `review_cxo_report` 用 `unique_id`：Aldebaran 按 `(session_id, report_key)` 更新同一行，重新生成不换 `unique_id`。同一场 session 可有多个 `report_key`，不能只用 session 和部门组合。Autoflow 的 `CRMReviewCxoReport` 缺 `report_key`、`template_id`、`template_key`，唯一约束仍是 `session_id` 单列，第二期接入前要先同步这个读模型，并让读取按 `report_key` 或 `unique_id` 区分多份报告。
- 历史双视角报告后来换成统一报告时，`insight_type` 不同，视为另一份报告，旧评论不带过去。旧页面上的 `ref` 不再是当前视角返回的报告，读写都返回无权。

## 3. 数据

### 3.1 `crm_subject_interactions.anchor`

可空 JSON。现有数据和条目级评论为 NULL。

| 键 | 必填 | 说明 |
| --- | --- | --- |
| `field` | 是 | 选中文字所在字段：今日重点为 `summary` 或 `detail_text`，拜访复盘只有 `detail_text` |
| `quote` | 是 | 选中的原文，1 到 1000 字 |
| `prefix` / `suffix` | 否 | 选区前后各约 32 字，最长 64，缺省空串 |
| `start_offset` / `end_offset` | 否 | `field` 对应区块的 `textContent` 中的 UTF-16 偏移，排除图表。取不到时为 null |
| `source_ref` | 服务端写 | 评论时的报告 id，用于区分是哪一次生成的正文。只存储，接口不返回 |

- 主评论和任务各存自己的完整 `anchor`。回复为 NULL，原文取自根评论，规则见 4.1。
- 新写入的评论和任务 `scene` 固定为 `report_annotation`。评论的 `todo_id` 为 NULL。
- 写入后不修改。
- 两列都用 `JSON(none_as_null=True)`。默认的 `JSON` 会把 `None` 存成 JSON 的 `null`，与存量行的 SQL NULL 不一致。
- 唯一约束 `(subject_type, subject_id, todo_id)` 不变，因此同一任务在同一报告只挂一次。
- 按现有索引 `(subject_type, subject_id, created_at)` 查询，不加索引，不按 JSON 内容查询。

### 3.2 `crm_subject_interactions.mentions`

可空 JSON，只用于评论：`[{"user_id": "…", "name": "…"}]`，没有 @ 人时为 NULL。`user_id` 是本地 user id，`name` 是评论时正文里 `@` 后面的姓名。

正文只有 `@姓名`，没有用户 id。不存名单的话，修改评论时前端还原不出原来 @ 了谁，会当作没 @ 人，把通知错发给默认接收人。拜访和周跟进评论的 JSON 里已有同样用途的 `mentioned_user_ids`。

### 3.3 迁移

| 方言 | 上一个 head | 本次迁移 |
| --- | --- | --- |
| TiDB | `e3bd400ddf95` | `a7c4e2d91b30` |
| PostgreSQL | `b44b271ee5a5` | `5d8e1f3a6c27` |

各加一份迁移，只加这两列；downgrade 删除这两列。

## 4. 接口

前缀 `/api/v1`，都要求登录。响应沿用 `code`、`message`、`data`。

| 接口 | 用途 |
| --- | --- |
| `GET /crm/report-annotations?subject_type=&ref=` | 读取评论和任务。`ref` 可重复，按字符串去重后最多 50 个，超过返回 422。CXO 页按 tab 取，超过 50 个由前端分批 |
| `POST /crm/report-annotations/comments` | 主评论或回复 |
| `PATCH /crm/report-annotations/comments/{id}` | 修改本人评论 |
| `POST /crm/report-annotations/tasks` | 把已建好的任务挂到报告 |

### 4.1 读取

```json
{
  "reports": [
    {
      "ref": "请求里的 id",
      "default_recipients": [{"user_id": "…", "name": "…"}],
      "task_context": {"account_id": "…", "account_name": "…", "opportunity_id": "…", "opportunity_name": "…"},
      "comments": [
        {"id": "…", "reply_to_id": null, "root_comment_id": "…", "author_id": "…", "author": "…", "content": "…", "created_at": "…",
         "mentions": [{"user_id": "…", "name": "…"}],
         "anchor": {"field": "detail_text", "quote": "…", "prefix": "…", "suffix": "…", "start_offset": 120, "end_offset": 146}}
      ],
      "tasks": [
        {"unique_id": "…", "title": "…", "owner_name": "…", "due_date": "…", "status": "…", "is_deleted": false, "created_at": "…",
         "anchor": {"field": "detail_text", "quote": "…", "prefix": "…", "suffix": "…", "start_offset": 120, "end_offset": 146}}
      ]
    }
  ]
}
```

- 不存在或无权的 `ref` 不出现在结果里，不区分原因。前端对没有返回的 `ref` 不显示划词操作，侧栏显示「暂时无法加载讨论」，不能显示成没有评论。
- 多个 `ref` 换算到同一个 `subject_id` 时（如新旧 `unique_id` 同时传入）只返回一条，以先传的 `ref` 为准。
- `default_recipients` 按当前用户计算并去掉自己，只用于主评论。前端显示「不会发送通知」的条件：
  - 主评论：没 @ 人（只 @ 自己也算），且 `default_recipients` 为空。
  - 回复：没 @ 人（只 @ 自己也算），且被回复的评论作者是自己或为空。
- `comments`、`tasks` 各按 `created_at`、`id` 升序，两者合并排序由前端做。TiDB 的 `created_at` 只到秒，同一秒内的先后不保证。
- `root_comment_id`：后端沿 `reply_to_id` 上溯到没有父评论的那条，主评论为自己的 id。父评论不存在或成环时，以能找到的最上层为根，按无原文展示，不报错。侧栏分组和原文都用根评论。
- 评论为扁平列表，字段在 `_comment_dict` 基础上加 `root_comment_id`、`mentions` 和 `anchor`，没有 @ 人时 `mentions` 为空数组，回复的 `anchor` 为 null。任务字段同 `load_task_summaries`，加 `created_at`（挂接时间）、`anchor` 和 `is_deleted`。不调用 `load_task_summaries`：它过滤掉已删除的任务，查库失败时也只返回空标题占位，分不出删除和故障。这里一次查出含已删除行的任务，行不存在按已删除返回；查询失败返回 503，不当作已删除。
- `task_context` 供建任务预填。拜访复盘从拜访记录取客户和商机，其他报告为 null。
- 查库失败返回 503，不像 `load_threads` 那样当作没有评论。

### 4.2 写评论

```json
{
  "id": "前端生成的评论 UUID",
  "subject_type": "entity_insight",
  "ref": "…",
  "anchor": {"field": "detail_text", "quote": "…", "prefix": "…", "suffix": "…", "start_offset": 120, "end_offset": 146},
  "reply_to_id": null,
  "content": "…",
  "mentions": [{"user_id": "…", "name": "…"}]
}
```

- `id` 必须是 UUID，否则 422。作者取当前登录用户，姓名取用户档案，不接受客户端传入。
- `mentions` 是正文里仍保留的 @，每条为 `{user_id, name}`，按 `user_id` 去重，最多 50 人，超过返回 422；`name` 最长 64 字，格式不符返回 422。`user_id` 找不到账号不报错，只是发不出去。
- 主评论必须带 `anchor`；回复带 `reply_to_id`，不能带 `anchor`。
- `reply_to_id` 必须是这份报告里 `kind='comment'` 的行，指向任务行或其他报告时返回 422。可以回复一条回复。
- `content` 1 到 2000 字，超长返回 422，不沿用 `save_subject_comments` 的静默截断。
- `anchor` 校验（建任务挂接同样适用），不符合返回 422：
  - `field`：今日重点为 `summary` 或 `detail_text`，拜访复盘只能是 `detail_text`。
  - `quote`：去掉首尾空白后 1 到 1000 字。`prefix`、`suffix` 最长 64。
  - `start_offset`、`end_offset`：同时为 null，或同为非负整数且 `start_offset < end_offset`。
  - 未知键忽略，不保存；客户端传的 `source_ref` 也忽略。
- 不校验原文和位置是否与当前正文一致。原文是用户提交的内容，与评论正文同等对待，展示时按纯文本处理。
- 评论 `id` 已存在，且作者、报告、`reply_to_id`、`content`、`mentions` 的 `user_id` 集合和 `anchor` 都相同，返回原评论，不再通知；否则 409。只有 `mentions` 里的人不同时（如同名的人互换，正文不变）也返回 409，不能返回原评论。内容不同时更不能返回原评论，否则用户改过的文字会丢而页面显示成功。前端遇到 409 时刷新列表并保留输入。并发撞主键时回滚后按同样规则重读。
- `PATCH` 接收 `subject_type`、`ref`、`content` 和 `mentions`。先按 `ref` 判断当前用户能看这份报告，再确认评论属于这份报告，任一不满足返回 404；不是本人的评论返回 403。必须传 `ref`：评论行里的 `subject_id` 可能是哈希，回复也没有 `source_ref`，只凭评论 id 找不回报告。
- `PATCH` 传修改后的完整 `mentions`，覆盖原值。`content` 和 `mentions` 里的人都没变时直接返回，不再通知，重试因此不会重复打扰。任一有变化就保存并按新名单通知。同名的人互换时正文不变，也能通知到新的人。
- `PATCH` 的 `content`、`mentions` 校验同 `POST`（1 到 2000 字、每条 `{user_id, name}`、按 `user_id` 去重后最多 50 人），不符合返回 422。
- `POST` 和 `PATCH` 成功时返回评论对象，字段同 4.1 `comments` 的一项（含 `root_comment_id`、`mentions`、`anchor`）；`POST` 命中幂等时返回原对象。

### 4.3 建任务

1. 前端调用 base-api 现有的 `POST /api/v1/todo/create`。
2. 前端 `POST .../tasks`，传 `subject_type`、`ref`、`todo_id`、`anchor`。

第 2 步校验：

- 确认任务存在且未删除，否则 422。不直接用 `require_active_todo`：它把查库失败也当成任务不存在，这里查库失败要返回 503，让前端可以重试。
- 当前用户是任务的 `creator_id` 或 `owner_id`，否则 403。用本地 user id 和 oauth id 比较，忽略连字符。没有这项校验，能看报告的人可以挂任意任务，把标题和负责人暴露给其他读者。
- 按 `(报告, todo_id)` 幂等：已挂过返回 200 和第一次的记录，不改 `anchor`。并发撞唯一约束时回滚后重读。
- 成功返回挂接后的任务项，字段同 4.1 `tasks` 的一项；命中幂等时返回第一次的记录。

弹窗一次建了多条任务时逐条挂接，每条都存同一段原文。失败只重试这一步。不走 Aldebaran 提案的 `promote`，base-api 不改。

### 4.4 错误

| 状态码 | 情况 |
| --- | --- |
| 403 | 修改他人的评论；挂不是自己创建或负责的任务 |
| 404 | 报告或评论不存在，或无权看报告 |
| 409 | 评论 id 已存在，但作者、报告、回复对象、内容、`mentions` 里的人或 `anchor` 不同 |
| 422 | 字段不合法或超长、`ref` 或 `mentions` 超过 50 个、主评论缺 `anchor`、`reply_to_id` 不是这份报告里的评论、任务不存在或已删除 |
| 503 | 查库失败，包括查报告、评论、任务，以及拜访复盘解析视角时的洞察查询 |

## 5. 权限与默认接收人

适配器接口：`resolve(ref)`、`can_view(user_id)`、`default_recipients(actor)`、`task_context()`、`display_name()`、`build_url(comment_id)`。

| 报告 | `can_view` | `default_recipients` |
| --- | --- | --- |
| 团队今日重点 | `entity_type=USER`、`insight_type` 在团队三个槽位内，且 `entity_id` 等于用户的 oauth id | 空 |
| CXO 今日重点 | `company_highlight_viewer_can_read` | 空 |
| 拜访复盘 | 复用 recap 路由的进入条件和 `resolve_viewer_recap`；这份报告须是该用户当前视角返回的 `insight` 或 `performance` | 按 `insight_type`：`POSTVISIT_REVIEW`、`POSTVISIT_REVIEW_SALES_VIEW`、`VISIT_SALES_PERFORMANCE_SALES_VIEW` 为 `recorder_id`；`POSTVISIT_REVIEW_LEAD_VIEW`、`VISIT_SALES_PERFORMANCE_LEADER_VIEW` 为空 |

- recap 路由里「能否打开」和身份判断目前写在路由函数内，抽成服务函数供两处共用，路由返回不变。
- 拜访复盘的默认接收人只看是哪一份报告，与评论人的视角无关：记录人能看到的那几份通知记录人，仅上级可见的两份不通知。
- 比较「是不是同一份报告」用第 2 节的 `subject_id`，不用 `unique_id`，重新生成后旧页面仍可读写。
- 角色、汇报链等权限查询异常时按无权处理。查报告本身失败返回 503；`resolve_viewer_recap` 会把读洞察失败当成没有报告，所以 `resolve(ref)` 先自己查一次报告行，失败在这一步报出。视角解析还会再查一次该拜访的全部洞察（`load_visit_record_insights_by_view`），这次查询失败也要返回 503：新接口用不吞错的读取方式（严格模式或捕获后重抛），不能当成没有报告而静默漏掉 `ref`。
- 拜访记录修改后，旧报告先软删，新报告稍后才写入。这段时间拜访复盘没有正文，按无权处理，新报告写入后评论恢复显示。
- 同一请求内缓存判定：CXO 每个用户只查一次；拜访复盘按 `(record_id, user_id)` 只解析一次视角，`can_view` 和默认接收人共用，业务推进和销售表现不重复查汇报链。
- 第二期负责人的取法：例会复盘用 `bi_reports.report_metadata.owner_id`，缺失时用 `created_by`，都没有则不通知，与 Aldebaran `load_leader_meeting_review_source` 的顺序一致（其中工作流启动参数里的 `owner_id` 没有落库，Autoflow 取不到）；review session 用 `crm_review_attendee` 中该场 `is_leader` 的 `user_id`；周计划部门报告用 `resolve_dept_leaders`。

## 6. 通知

- 收件人：先从 `mentions` 去掉评论人自己，再分两种：回复把父评论作者并入名单后一起作为收件人（去重、去自己）；主评论名单非空时只用名单，为空时取 `default_recipients`。父评论作者由后端加入，前端不用放进 `mentions`。`resolve_comment_notify_recipients` 增加可选参数 `default_user_ids`，支持多位默认接收人；现有 `default_user_id` 调用不变。注意该函数在指定名单非空时只用名单、不会叠加默认，回复要先把父评论作者并入指定名单再去重，不能作为默认传入，否则回复同时 @ 别人时会丢掉父评论作者。先去掉自己是因为该函数遇到只含自己的名单会返回空，不会走默认，与 4.1 的提示条件对不上。
- 首句由 `comment_notify_lines` 生成，`addressed_user_id` 传法：回复传父评论作者；主评论在收件人属于 `default_recipients` 时传收件人自己，否则传空。对应「回复了你的评论」「给你留了评论」「提到了你」。
- `scene` 和 `entity_name`：团队为「团队今日重点」和「报告标题 日期」；CXO 为「CXO今日重点」和「报告标题 公司或部门名 日期」；拜访复盘为「拜访复盘」和「客户名 商机名」，都没有时只写「拜访复盘」。`entity_name` 沿用现有的 40 字截断。按钮文案固定「查看报告」。
- 对每位收件人调用 `can_view`。能看才写链接行，异常时不写。被 @ 的人不因无权而跳过。企微卡片必须有跳转，没有链接时现有组装会补一个「打开」，指向企微首页，不指向报告，这次不改。
- 文案复用 `comment_notify_lines`、`comment_message_tail`，在评论前加一行 `原文：{quote}`，合并空白后截到 80 字。回复取根评论的原文，根评论没有 `anchor` 时不写这一行。
- 修改评论后重发时，`comment_notify_lines` 传 `suffix="（编辑过）"`。飞书 / Lark 卡片标题含「编辑过」时现有逻辑会用橙色头，不另处理。
- 发送新增 `send_report_annotation_comment_notification`，与现有评论通知走同一底层方法。与今日需介入、例会评论一样，不在 `notification_registry` 登记场景，不计费。已登记的拜访和周跟进评论场景对应外部推送接口，站内评论直接发送，不经过登记册，登记也不会产生发送记录。
- 评论提交后在同一请求内逐个发送，与现有评论一致。单个收件人失败不影响其他人。发送异常只记日志，日志不写原文和评论内容。
- 链接在现有 URL 上追加 `comment={comment_id}`：

| 报告 | URL | `tab` 取值 |
| --- | --- | --- |
| 团队今日重点 | `/v2/department-highlights?date=&tab=&comment=` | `KEY_DEAL_REVIEW` → `key_deal_review`，`LEADER_EFFICIENCY_INSIGHT` → `leader_efficiency_insight`，`TEAM_OPERATING_TREND` → `team_operating_trend` |
| CXO 今日重点 | `/v2/company-highlights?date=&tab=&comment=` | `CXO_EFFICIENCY_INSIGHT` → `cxo_efficiency_insight`，`CXO_KEY_DEAL_REVIEW` → `cxo_key_deal_review` |
| 拜访复盘 | `/v2/behavior/{record_id}/recap?tab=business\|performance&comment=` | 业务推进 `POSTVISIT_REVIEW`、`POSTVISIT_REVIEW_SALES_VIEW`、`POSTVISIT_REVIEW_LEAD_VIEW` → `business`；销售表现 `VISIT_SALES_PERFORMANCE_SALES_VIEW`、`VISIT_SALES_PERFORMANCE_LEADER_VIEW` → `performance` |

## 7. 后端代码落点

| 职责 | 位置（均在 `backend/app`） |
| --- | --- |
| 模型 | `models/crm_subject_interaction.py` 加 `anchor`、`mentions` |
| 适配器 | 新增 `services/report_annotations/adapters.py` |
| 读写与通知 | 新增 `services/report_annotations/service.py`、`notify.py` |
| 接口 | 新增 `api/routes/crm/report_annotations/router.py`，在 `api/routes/crm/compose.py` 注册 |
| recap 入口判定 | `get_visit_record_recap` 里判断能否打开页面，以及是否记录人、协同人、抄送、直接上级的那段，抽到 `services/visit_record_recap.py`。`resolve_viewer_recap` 已在该文件，不动 |
| 收件人解析 | `utils/crm_comments.py` |
| 发送与链接 | `services/platform_notification/comment_and_generic_mixin.py`、`utils/push_page_urls.py` |
| 迁移 | `alembic/versions/tidb`、`alembic/versions/postgresql` 各一份 |

实现时同步新增前端对接文档 `backend/docs/report-annotations-frontend.md`。

## 8. 前端落点（ask-anything-fe）

- 新增一个划词组件，输入是正文区块、`field`、`subject_type`、`ref`，负责取选区、计算 `anchor` 和显示操作条。今日重点每个条目分别传摘要和 `RemarkContent` 两个区块，选区跨区块或跨条目时不显示操作条。
- 拜访复盘传 iframe 里的正文节点，选区从 iframe 的 `contentWindow` 读取。iframe 已带 `allow-same-origin`，不改 sandbox。
- 位置取不到时仍可提交，只要有 `quote`。
- 侧栏把主评论和任务按时间排列，回复按 `root_comment_id` 归到主评论下。不使用位置信息，不改正文 DOM。
- 评论输入复用 `CommentMentionField`；@ 了人时显示 FSD 5.3 的提示。`mentions` 用 `mentionedIdsInContent` 过滤出正文里仍保留的人。不用 `buildCommentRecipientIds`：它只返回用户 id，没有姓名，还会带上被回复人；现有拜访页面的主评论 @ 了人时还让它加上记录人，与 FSD 5.1 不同。被回复人由后端加，前端不用传。
- 修改评论时用返回的 `mentions` 初始化已选的人，提交时传完整名单。
- 提交失败时保留输入。同一次提交重试沿用原来的评论 `id`，用户改了内容再提交时换新 `id`。
- 任务创建复用走 `POST /api/v1/todo/create` 的表单 `BatchAddTaskModal`，它已支持预填：`quote` 传 `initialMarkdown`，`task_context` 传 `initialAccount` 和 `initialOpportunity`。任务列表的 `AddTask` 走 Markdown 保存，不返回任务编号，不能用。
- 弹窗按「每行一条」拆任务，预填时先把 `quote` 的换行合并成空格，避免一段原文变成多条任务。
- 在报告页内打开弹窗，`subject_type`、`ref`、`anchor` 留在页面状态里。在 `onCreated(todoIds)` 里逐条挂接。挂接失败时不抛错，让弹窗正常关闭，由报告页保留 `todo_id` 并提供重试；抛错会留下一个已清空的弹窗。待重试的 `todo_id` 只在页面内存里，刷新后不补挂。
- 弹窗在部分任务创建失败时不调用 `onCreated`，已建好的那几条不会挂接。需让它在这种情况下也回传已成功的任务编号，现有调用方行为不变。
- 进入页面、切换 tab 和提交后重新拉取，不轮询。
- 页面读取 `comment`，打开侧栏并滚动到该评论。CXO 页在当前 tab 各份报告的结果里找到它所属的那份。三个页面切换 tab 或日期时会保留其他参数，要同时去掉 `comment`，否则会反复定位。找不到时只打开报告，不报错。

## 9. 这次不改

- 现有条目级评论、任务、采纳和 `promote` 接口，以及 `load_threads`、`save_subject_comments` 的行为和返回字段。
- 三个报告页面的查看权限和读取接口的返回。
- Aldebaran 的洞察写入和 base-api 的建任务接口。
- Aldebaran 的实体记忆回填会扫描这张表里全部 `kind='comment'` 的行，但只保留 `todo_id` 能对应到客户或商机的。报告评论的 `todo_id` 为 NULL，会被跳过，不会进入记忆。以后若放开这个条件，要先考虑报告权限。

以后做高亮时，用 `anchor` 的位置、前后文和原文在正文里查找，不需要改表和接口。位置和原文都由客户端提交且未经校验，偏移只能当提示：偏移处文字与 `quote` 不一致时，改用前后文和原文查找。找不到或无法确定是哪一处的，仍只在列表展示。

## 10. 测试

- 标识：重新生成前后同一 `subject_id`；修改拜访日期并重新生成后，业务推进和销售表现的 `subject_id` 都不变；软删 id 可换算；NULL `period_key`；超长取哈希；范围外的 `insight_type` 返回 404。
- 锚点：写入后返回完整对象（服务端补全缺省的 `prefix`/`suffix` 为空串、偏移为 null，写入不返回的 `source_ref`，未知键不返回）；只有 `quote` 也能保存；偏移只传一个、为负或 `start_offset >= end_offset` 返回 422；主评论缺 `anchor`、回复带 `anchor`、原文超长均返回 422；修改评论不改 `anchor`；回复的 `anchor`、没 @ 人的 `mentions` 在库里是 SQL NULL。
- 修改评论：不传 `ref` 返回 422，`ref` 不是评论所属的报告、失去报告权限返回 404，他人评论返回 403；修改回复同样可用；返回的 `mentions` 能还原名单，只改错字时仍通知原来 @ 的人，不通知记录人。
- 回复：回复的回复返回同一个 `root_comment_id`，通知带根评论原文；父评论缺失或成环不报错；`reply_to_id` 指向任务行、其他报告的评论返回 422。
- 读取：新旧 `unique_id` 同时传入只返回一条；`comments`、`tasks` 升序。
- 边界：`quote` 1000/1001、`prefix` 64/65、`content` 2000/2001、`ref` 50/51、`mentions` 50/51；`mentions` 缺 `user_id` 或 `name` 超长返回 422；PATCH 同样校验 `content` 和 `mentions`；`field=summary` 可保存，拜访复盘传 `summary` 返回 422。
- 任务：创建人和负责人可挂，其他人 403；oauth id 与本地 id、有无连字符都能匹配；删除后返回 `is_deleted=true`；`task_context` 取自拜访记录。
- 权限：三类报告各测能看与不能看；上级视角的销售表现对记录人返回 404；批量读取不泄露无权的 `ref`。
- 通知：FSD 5.1 第一期各行；主评论 @ 覆盖默认；回复且 @ 他人时，被回复人和被 @ 的人各收到一次，两者是同一人时只发一次；跳过自己；只 @ 自己时按没 @ 处理；无权收件人没有链接；修改后标题带「（编辑过）」；内容不变但名单变了时通知新名单；三种首句；三类报告名；企微无权收件人的卡片不含报告地址；一人发送失败不影响其他人和保存。
- 拜访复盘默认接收人：五个 `insight_type` 逐一覆盖。`POSTVISIT_REVIEW` 上由上级、抄送、协同人评论都通知记录人，记录人自己评论不通知。
- 幂等：重复评论 id 且内容、`mentions` 的人、`anchor` 都相同返回原评论；内容或 `mentions` 的人或 `anchor` 不同返回 409；重复挂任务返回第一次的 `anchor`；内容和名单都没变的修改不通知。
- 失败：查报告、评论、任务，以及拜访复盘解析视角时的洞察查询失败都返回 503，不返回空列表或 422。
- 性能：一次取多个 CXO `ref` 只查一次受众；同一拜访的两份报告只解析一次视角。
- 回归：现有评论、recap 路由、今日需介入和例会测试全部通过。
- 两种方言的迁移 upgrade 和 downgrade。

第二期接入时另加：`review_cxo_report` 重新生成后 `unique_id` 不变、同一场多个 `report_key` 的评论不混；周计划报告原地更新后评论仍在，预览版与正式版互不可见；例会管理评价重新生成后 `subject_id` 不变；例会复盘缺 `owner_id` 时回退到 `created_by`。

## 11. 上线顺序

迁移，后端，前端。前端上线前没有入口调用新接口。回滚时先回退前端，再回退后端；新增两列可空，可以保留。

## 变更记录

- 2026-12-24：初稿，待评审。
- 2026-12-24：评审调整。锚点改存 `crm_subject_interactions.anchor`，不建锚点表；去掉锚点接口、原文校验和前端定位。
- 2026-12-24：评审调整。拜访复盘默认接收人改按 `insight_type` 判断，统一业务推进报告通知记录人。
- 2026-12-24：评审调整。`field` 支持摘要；挂任务校验归属并返回删除状态；增加 `task_context`、长度与数量上限、判定缓存；补充第二期标识和负责人取法。
- 2026-12-24：评审调整。增加 `root_comment_id`、提示条件、`anchor` 校验口径、`subject_id` 去重、`scene`、编辑通知和 `reply_to_id` 限定；补充第二期读模型差异与验收占位。
- 2026-12-24：对照代码自查。拜访复盘标识去掉 `period_key`；增加 `mentions` 列并替代 `recipient_user_ids`；`PATCH` 要求 `ref`；重复 id 内容不同返回 409；区分无权与查库失败；写明首句、报告名和企微无链接时的表现；补充前端 @ 名单与 `comment` 参数处理、实体记忆回填的影响。
- 2026-12-24：评审调整。回复时 @ 了别人，被回复人仍收到通知，由后端加入收件人。
- 2026-12-24：评审调整。幂等比较补 `mentions` 和 `anchor`；拜访复盘视角解析的第二次查询失败也返回 503；写明回复合并父评论作者的收件人实现口径；补 PATCH 校验、各写接口响应结构、`mentions` 形状、链接 `tab` 映射和测试。
- 2026-12-24：对照代码更正。任务列表不调用 `load_task_summaries`，自行查询以区分删除和查库失败；更正现有拜访页加记录人的场景。
- 2026-12-24：第一期后端实现。写明迁移版本号；前端对接文档为 `backend/docs/report-annotations-frontend.md`。
