# 今日重点：前端接入

工作台顶上两块，名字用 **我的** 和 **团队**。同一个人可以两块都有，点哪张卡片就打开对应那一块，不要按 `SALES` / `SALES_MANAGER` 只留一块。某一块没有数据时不展示。高管和公司今日重点接收人另外有一块 **CXO**，规则在文末。

| 工作台 | 谁的内容 | 页面 | 列表接口 | 页面上做什么 |
| --- | --- | --- | --- | --- |
| 我的 | 当前用户自己的抽取 | `/v2/today-highlights` | `GET /api/v1/crm/today-highlights/sales` | 新三枚举立即处理与关键发现：已对上任务的 `todo`、已转正提案只放任务入口；其余「忽略｜转任务」。历史立即处理仍只展示任务入口。 |
| 团队 | 当前用户作为负责人的需介入和报告 | `/v2/department-highlights` | `GET /api/v1/crm/today-highlights/departments` | 只对「今日需介入」做忽略、转任务、评论、挂已有任务、赞踩。重点商机、团队人效、经营趋势只读。 |
| CXO | 高管角色，或公司今日重点的推送接收人 | `/v2/company-highlights` | `GET /api/v1/crm/today-highlights/company` | 公司人效、重点商机盘点只读。不要画忽略、转任务、评论、挂任务、赞踩。 |

登录态沿用现有 CRM 接口。我的、团队、CXO 三个列表都只认当前登录人，请求里不要传别人的用户 id。

销售今日重点用自己的写入接口，不要调负责人的写入接口。赞踩两个区块都可以。新三枚举立即处理与关键发现：已对上任务的 `todo`、已转正提案只放任务入口；其余可忽略｜转任务。历史立即处理仍只展示任务入口。

成功响应一律是：

```json
{ "code": 0, "message": "success", "data": {} }
```

失败是 HTTP 错误，body 为 `{ "detail": "..." }`。下面各写入接口标了状态码。

---

# 一线销售

## 1. 从卡片进页面

飞书卡片链到：

```text
/v2/today-highlights?date=YYYY-MM-DD&tab=immediate_today
/v2/today-highlights?date=YYYY-MM-DD&tab=open_risks
```

「下周待确认」（`next_week_confirm`）已下线，不再作为 tab 或卡片入口返回；周五替代入口见下方「下周行动」开关。

| URL 参数 | 含义 |
| --- | --- |
| `date` | 业务日。调接口时改名为 `report_date`。缺省按北京时间当天。 |
| `tab` | 要打开的 tab，取值是 `card_links[].key`。和拜访复盘抽取页的 `tab` 相同。 |

卡片标题为「我的今日重点｜YYYY-MM-DD 周X」。卡片主区块按优先级三态展示，始终只放 1 条最值得关注的事项：有立即处理时标题写「立即处理」（不跳转），正文展示要做的事以及为什么（飞书和钉钉把为什么写成引用，并与入口链接空开一行），只有 1 条时写「查看详情」，多于 1 条时写「还有 X 条立即处理」（链到 `tab=immediate_today`）；无立即处理但有其他事项（如关键发现）时标题切换为「今日关注」（不带数量），展示最高优先级 1 条摘要与「查看今日其他重点」入口；没有任何事项时为「暂无重点事项」。客户、商机和任务名不写在飞书/钉钉卡片正文里。卡片不再平铺「关键发现」和「下周待确认」蓝链。周计划开启（`SALES_WEEKLY_PLAN_ENABLED=true`）后的开窗至锁定期间（默认周五至周日）自动展示「下周行动」板块（入口「下周计划」，打开 `/v2/weekly-plan/{period_key}`，例如 `/v2/weekly-plan/2026-W52`，优先使用开窗周期 `period_key`；周计划未开启或非开窗日不展示，不要求额外打开 `SALES_HIGHLIGHTS_NEXT_WEEK_PLAN_ENABLED`）。底栏每天（含周一）统一展示「本周执行情况」，包含「任务」「拜访」「例会」三个入口。原「下周待确认」（`next_week_confirm`）已下线，页面查询接口返回「立即处理」与「关键发现」。

卡片底部还有离开本页的入口，页面里不用再做。飞书是灰字标题加小按钮。钉钉在分隔线和底栏标题下面写成同一行蓝链。企微放横向入口。

| 按钮 | 何时出现 | 打开 |
| --- | --- | --- |
| 任务 | 一线卡能解析到本人姓名时；团队卡 / CXO 卡在任务列表 host 可用时 | 一线卡：本人、预计完成日在本周一到本周日、`status__in=IN_PROGRESS` 与 `status__in=PENDING`（含已逾期）。团队卡 / CXO 卡：同样的完成日和状态，**不带** `owner_name`；谁能看见哪些任务由任务页权限决定 |
| 拜访 | 每天（含周一） | 一线卡：本人、拜访日期在本周一到本周日。团队卡：同一日期范围，并带上卡片上的部门名。CXO 卡：同一日期范围，不按部门收窄 |
| 例会 | 每天（含周一） | 例会复盘列表，筛本周一到本周日 |

## 2. 页面长什么样

和拜访复盘抽取页一样，一类一个 tab。tab 不写死，按返回的 `card_links` 顺序渲染：文案用 `title`，旁边带 `count`。`items` 里没有、`card_links` 里也没有的类不出现，不要留空 tab。

当前会返回的类：

1. **立即处理** `immediate_today`
2. **关键发现** `open_risks`。新抽取快照的 card key 是 `key_findings`，服务端并进这个 tab。旧快照标题「商机风险」「建议关注」也留在这一块，展示成「关键发现」。没变化的条目服务端已经去掉。

「下周待确认」已下线，不再返回，也不会出现在 `card_links` 里。

一次请求带回全部 `items`。页面只展示当前 tab 对应的 `items[key]`。`tab` 能对上某个 `card_links.key` 时打开那个 tab；对不上或没传时打开第一个 tab。切换 tab 时把 `tab` 写回地址栏，日期保持不变。

关键发现：先看列表 `data.todo_proposals_status`。只有 `ok` 时，`todo_proposal: null` 才表示确认无提案；`skipped` / `failed` 时不要按 null 走 base-api，可重试拉列表，或只按已有 `adopted_todo_id` / 提案摘要展示。

`todo_proposals_status=ok` 时按下面顺序判断（先提案，再抽取行任务编号）：

1. `todo_proposal` 已转正（`ACCEPTED` 且有 `accepted_todo_id`）→ 只放任务入口，直接用 `accepted_todo_id` 打开任务详情；不调用 `promote`（已转正提案/suggestion 拒绝 promote）。
2. `todo_proposal` 未转正 → 「忽略｜转任务」。
3. 无提案但有 `adopted_todo_id` → 只放任务入口，直接进详情。
4. 皆无 → 「忽略｜转任务」。

不要再画单独的「采纳」。需忽略或转任务的立即处理返回真实 `PENDING / ADOPTED / REJECTED`；已对上任务的 `todo`、已转正提案/suggestion、历史立即处理对外 `status` 为 `null`，只放任务入口。赞踩与忽略/转任务互不影响。销售页没有评论。

关键发现走「忽略｜转任务」时：

```text
窗口要关了
甲客户 · 乙商机

为什么：……
依据                                              赞  踩

[ 忽略 ]  [ 转任务 ]
```

已有可展示任务时只放任务入口。只看任务的立即处理不写状态。来源用下面的中文，放在主张下面；有 `source_label` 时优先用它：

```text
收口两条逾期待办
拜访约定
甲客户
今天不定就延期

为什么：……
依据                                              赞  踩

[ 查看任务 ]
```

`source` 空着就不显示。有值时用这些文案，不要把英文枚举直接露出来：

| `source` | 页面文案 |
| --- | --- |
| `customer_commitment` | 客户承诺 |
| `sales_commitment` | 自己承诺 |
| `leader_requirement` | 领导要求 |
| `risk_confirmed_action` | 风险已确认要做 |
| `visit_confirmed_action` | 拜访约定 |
| `crm_next_step` | 系统里的下一步 |
| `todo` | 待办 |
| `proposal` | 提案 |
| `suggestion` | 建议 |

查看任务用前端现有的任务页，不要另做地址。已对上任务的 `todo` 的 `related_todos` 可以有一条以上，打开详情 `/v2/task/{unique_id}`。`unique_id` 就是这条待办的 `crm_todo_items.unique_id`，和任务列表点进详情用的是同一个路径。未对上任务的 `todo` 的 `related_todos` 为空。

立即处理多写「为什么是今天」「做完的标准」「拖下去的影响」。`done_when` 为空时不展示。关键发现在 `risk_change` 为 `resolved` 时，主张前加「已闭环」，并排在该区块最后，其余按置信度从高到低。

需忽略或转任务的立即处理、关键发现：点「忽略」调 decision 的 `action=reject`（原因可空）。点「转任务」：有未转正提案则进创建页改稿后 promote；无提案则 base-api 建任务，创建成功后 `action=adopt` + `adopted_todo_id` 回绑。已对上任务的 `todo`、已转正提案/suggestion、历史立即处理不提交忽略或转任务。已忽略的条目可以再转任务。赞和踩再点一次当前图标就是撤销，点另一个就是切换。可以给踩写一句附言，最多 500 字。

整页 `items` 为空就是空状态。

## 3. 拉列表

```http
GET /api/v1/crm/today-highlights/sales?report_date=2026-10-13
```

`report_date` 可不传。没有 `department_id`。当前用户没有 oauth 身份，或当天没有条目时，HTTP 200，`items` 为 `{}`。

```json
{
  "report_date": "2026-10-13",
  "subject_id": "oauth-user-id",
  "todo_proposals_status": "ok",
  "items": {
    "immediate_today": []
  },
  "card_links": [
    {
      "key": "immediate_today",
      "title": "立即处理",
      "count": 1,
      "url": "https://.../v2/today-highlights?date=2026-10-13&tab=immediate_today",
      "item_types": ["IMMEDIATE_ACTION"]
    }
  ]
}
```

区块标题用 `card_links[].title`，没有再退回 `key`。`subject_id` 是当前用户的 oauth id，不要展示。缺席的区块不会出现在 `items` 里。

| 字段 | 用在哪 |
| --- | --- |
| `todo_proposals_status` | `ok`：已查过提案，行上 `null` 可走 base-api。`skipped`：未带登录态。`failed`：提案服务失败。后两种不要把 `todo_proposal: null` 当成无提案。 |

条目字段：

| 字段 | 用在哪 |
| --- | --- |
| `unique_id` | 后续写入都用它。重新进页要再拉列表。不要拿去调负责人接口。 |
| `item_type` | `IMMEDIATE_ACTION`、`KEY_FINDING`。旧的关键发现仍可能是 `OPEN_RISK`。`KEY_FINDING` 与 `OPEN_RISK` 都在 `open_risks`；抽取快照 key `key_findings` 也并进这一块。 |
| `claim` | 主文案。 |
| `why` | 原因，可折叠。 |
| `confidence` | 数字或空。服务端已排好序。 |
| `evidence` | 依据，数组。没有时是 `[]`。 |
| `account_id` / `account_name` | 客户。名字查不到时为 `null`。 |
| `opportunity_id` / `opportunity_name` | 商机。同上。 |
| `why_today` | 立即处理：为什么是今天。 |
| `delay_impact` | 立即处理：拖下去的影响。 |
| `done_when` | 立即处理：做完的标准。 |
| `source` | 来源。空着不展示。新枚举：`todo` 待办、`proposal` 提案、`suggestion` 建议。历史六枚举仍按旧中文映射。有 `source_label` 时优先展示。 |
| `source_label` | 来源中文名，可空。 |
| `risk_status` | 风险状态，小写，可空。 |
| `risk_change` | 风险变化，小写。`resolved` 表示已闭环。 |

两个区块都带下面这些字段。

| 字段 | 含义 |
| --- | --- |
| `status` | `PENDING` 待处理，`ADOPTED` 已转任务，`REJECTED` 已忽略。已对上任务的 `todo`、已转正提案/suggestion、历史立即处理对外为 `null`。是否已完成、已取消，前端用任务编号自己查任务，不要用这个字段。 |
| `reject_reason` | 忽略原因。未忽略时 `null`。 |
| `adopted_todo_id` | 这一行写下的**主任务**编号。没有或已忽略时为 `null`。已对上任务时等于 `related_todos` 的第一条。 |
| `todo_proposal` | 可转任务条目有此字段：有预建或已有提案为摘要对象，没有为 `null`。只看任务的行可以没有。形状见下表。 |
| `related_todos` | 已对上或已回绑的任务 `[{ unique_id, title }]`，允许一条以上。未对上任务时为 `[]`。打开 `/v2/task/{unique_id}`。历史立即处理仍须有绑定任务才出现在列表里。 |
| `feedback` | `up`、`down` 或 `null`。 |
| `feedback_comment` | 赞踩附言。撤销后为 `null`。 |
| `feedback_at` | 北京时间，无时区。未赞踩时 `null`。 |

`todo_proposal` 摘要（可转任务类目）：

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

同一条抽取当天被重新抽取后，列表仍只有一条，就是最新那一行自己。采纳、拒绝和赞踩留在写出它们的那一行上，不会接到新正文上。最新一行如果还是待判断，页面上就是待判断，没有上一行的赞踩。只看任务的立即处理读出的 `status` 仍是 `null`。写入用这次返回的 `unique_id`。

## 4. 忽略 / 转任务

**忽略 / 无提案回绑**：

```http
POST /api/v1/crm/today-highlights/sales/items/decisions
```

请求体和成功时的 `results` 与负责人页的 decision 接口相同。差别只有：

- 只能写当前用户自己的、需要忽略或转任务的立即处理与关键发现。已对上任务的 `todo`、已转正提案/suggestion、历史立即处理、下周待确认（已下线）、别人的条目、负责人的需介入，在 `results` 里 `ok` 为 false。
- 提交 `action=reject` 表示忽略（清空 `adopted_todo_id`，不创建或取消候选提案）；无预建提案走 base-api 创建任务后，提交 `action=adopt` + `adopted_todo_id` 回绑任务 ID（未传 `adopted_todo_id` 时保留原值）。有预建提案时仍走下方 `promote`。

**转任务**（先看 `todo_proposals_status`，再看 `todo_proposal`，再看 `adopted_todo_id`）：

仅 `todo_proposals_status=ok` 时，把 `todo_proposal: null` 当成确认无提案。`skipped` / `failed` 时不要走第 4 步 base-api。

1. **提案已转正**（`ACCEPTED` + `accepted_todo_id`）：只放任务入口，直接用 `accepted_todo_id` 打开任务详情；不调用 `promote`。
2. **提案未转正**：进创建页，用抽取字段预填，改稿后提交

```http
POST /api/v1/crm/today-highlights/sales/items/{unique_id}/promote
```

请求体可带 `title`、`description`、`due_date`、`priority`、`owners`。服务端 update 再 accept，`todo_id` 写入 `adopted_todo_id`。

3. **无提案，但有 `adopted_todo_id`**：打开该任务详情。
4. **无提案且无 `adopted_todo_id`**（且 status 为 `ok`）：调 **base-api** 创建任务，创建成功后调 `POST /api/v1/crm/today-highlights/sales/items/decisions` 提交 `action=adopt` + `adopted_todo_id` 回绑任务 ID。

promote HTTP：

| HTTP | 何时 | 前端怎么做 |
| --- | --- | --- |
| 401 | 未登录 / 提案服务鉴权失败 | 重新登录 |
| 409 | `detail` 为「未找到可转正的候选提案」 | 改走 base-api（且列表 `todo_proposals_status` 曾为 `ok`） |
| 404 | 条目不存在或无权限 | **不要**当无提案去建任务 |
| 422 | due/priority 等非法 | 提示改稿 |

未登录 promote 返回 **401**。销售今日重点没有单独的任务列表。拜访复盘抽取见 `backend/docs/visit-record-extract-frontend.md`。

已转正提案/suggestion 的 promote 返回 **422**，`detail` 为「提案已转正，不能再次转任务」。前端不要靠这次失败再 fallback 打开任务，点入口时直接打开 `accepted_todo_id`。

### 销售页前端待改

销售页 `/v2/today-highlights` 仍按拜访复盘的「已转正先空 body promote 写回」处理。新三枚举销售行不要再走这条路径，按下面改：

1. **已转正只打开任务，不调用 promote。** `source` 为 `proposal` / `suggestion`，且 `todo_proposal.proposal_status=ACCEPTED`、有 `accepted_todo_id` 时：展示任务入口，点击直接打开 `/v2/task/{accepted_todo_id}`。不要调用 `POST .../sales/items/{unique_id}/promote`，也不要再 `decisions` adopt 回绑。行上没有 `adopted_todo_id` 时同样直接打开。
2. **`status` 为 `null` 时仍要画出任务入口。** 已转正行对外 `status` 为 `null`。立即处理此时不可忽略/转任务，但仍要把 `todo_proposal.accepted_todo_id`、`adopted_todo_id`、`related_todos` 收进任务入口。不要因为 `status` 为空、或 `related_todos` 为空，就把已转正行画成没有任何入口。
3. **不要复用共享判定里的空 body promote。** `resolveTodoProposalAction` 在已转正且没有 `adopted_todo_id` 时会给出 `needsEmptyPromote=true`。销售页对新三枚举行必须忽略这个标记。历史关键发现仍可按既有空 body promote 写回。
4. **新立即处理可以忽略｜转任务。** `source` 为 `todo` / `proposal` / `suggestion` 的立即处理，在需要转任务时展示「忽略｜转任务」，不要再把全部 `IMMEDIATE_ACTION` 当成只看任务。
5. **来源文案。** 优先展示 `source_label`；否则把 `todo` / `proposal` / `suggestion` 映射成「待办 / 提案 / 建议」。

团队页「今日需介入」不在本次范围内，仍按该页既有空 body promote 写回。

## 5. 赞 / 踩

```http
POST /api/v1/crm/today-highlights/sales/items/{unique_id}/feedback
```

请求体和成功响应与负责人页的赞踩相同。撤销传 `{ "feedback": null }`。找不到或不是自己的抽取时 **404**，`detail` 为「今日重点条目不存在或无权限」。赞踩不改 `status`。

---

# 部门负责人

登录态沿用现有 CRM 接口。列表按当前登录人一份返回，不要传别人的用户 id，也不要按部门分段。

## 6. 从卡片进页面

飞书卡片链到：

```text
/v2/department-highlights?date=YYYY-MM-DD&tab=leader_intervene
/v2/department-highlights?date=YYYY-MM-DD&tab=key_deal_review
/v2/department-highlights?date=YYYY-MM-DD&tab=leader_efficiency_insight
/v2/department-highlights?date=YYYY-MM-DD&tab=team_operating_trend
```

| URL 参数 | 含义 |
| --- | --- |
| `date` | 业务日。调接口时改名为 `report_date`。缺省按北京时间当天。 |
| `tab` | 要打开的 tab，取值是这次列表里的 `card_links[].key`。不要写死四个 tab。和拜访复盘、销售今日重点的 `tab` 相同。 |

标题始终是小节名，不跳转。卡片上需介入标题写「团队今日需介入」。需介入正文下面固定一个入口：只有这一条时写「查看」，还有别的时写「更多（N）」，N 是卡片上没展开的条数。飞书和钉钉上，报告入口是一行蓝链，文案是「团队重点商机」「团队人效」「团队经营趋势」，没有的不出现；多条之间用「｜」分隔。

页面 tab 只来自 `card_links`，按返回顺序排，文案用 `card_links[].title`。当天没有的报告不要占空 tab。`tab` 对不上或没传时打开第一个。切换 tab 时把 `tab` 写回地址栏。

销售个人与团队各自推卡。负责人可同时收到「我的今日重点」和「团队今日重点」；团队卡不再折进个人立即处理。一线卡小节标题仍写「立即处理」。周一、周五的团队推送正文在需介入后面还会多一段拜访对照，页面列表里没有这段。有需介入又有拜访对照时，两段分开：飞书分块，钉钉和扁平正文中间加分隔线。周一对照上一周，周五对照本周。需介入只展开一条：先写「销售：姓名」，有客户或商机时接在后面并用「·」隔开，然后是建议动作，情况说明用引用放在后面。企微把情况说明写成「原因：」。其余人不再写成「还有姓名」，只通过「更多（N）」进入页面。小节标题是「团队上周拜访」或「团队本周拜访」。周一、周五这段先写「{部门名}总拜访 N 条」，口径和一线「本周已拜访」相同：按录入人、拜访沟通日，同一拜访只计最新一条销售视角复盘。卡片上不写具体日期。负责人本人计入总数，不参与点名。然后再点名两类成员：拜访偏少（团队有人录入时，这一周 0 条的人；全员都是 0 不点名），以及需关注偏多（severity=HIGH 至少 2 条，且不少于人均的两倍）。没有要点名的人时，总数仍然保留。**周一**这段末尾再跟蓝链「团队上周拜访」，打开同一周的拜访列表并带上卡片上的部门名。企微正文不留这条蓝链，改放到跳转「上周拜访记录」。**周五**这段只写统计和点名，正文不再跟「团队本周拜访」蓝链，改由底栏「拜访」打开同一周的拜访列表（同样带部门名）。没有在职成员时不加拜访对照段。底栏每天（含周一）写「团队本周执行」，入口是「任务」「拜访」「例会」。周一、周五没有需介入、但有这段拜访对照时，仍然发卡片。只有报告入口时也发，正文先写「今天没有需介入事项，可以先看这些报告。」再跟蓝链。有需介入或拜访对照时不写这句。

拜访对照后面再跟三个报告入口，有匹配到的洞察才出现，没有的不占位。都打开今日重点页对应 tab，不跳到周报旧地址。团队人效、经营趋势只在周一、周五展示，也是当天任务写出、当天用进卡片。卡片文案不带上周/本周。顺序固定：

| 入口 | `tab` | 打开 |
| --- | --- | --- |
| 重点商机 | `key_deal_review` | `/v2/department-highlights?date=YYYY-MM-DD&tab=key_deal_review` |
| 团队人效 | `leader_efficiency_insight` | `/v2/department-highlights?date=YYYY-MM-DD&tab=leader_efficiency_insight` |
| 经营趋势 | `team_operating_trend` | `/v2/department-highlights?date=YYYY-MM-DD&tab=team_operating_trend` |

飞书和钉钉上，报告入口和「团队日报」或「团队周报」是同一行蓝链，条目之间用「｜」分隔。周二到周日在报告入口后面加「团队日报」，打开 `/v2/business/reports?tab=daily-team&date=YYYY-MM-DD`，日期是卡片业务日的前一天。周一不放「团队日报」，改为「团队周报」，打开 `/v2/business/reports?tab=weekly-team&year=YYYY&week=W`，年和周是业务日往前 7 天的 ISO 周年、周序。不放进「团队本周执行」按钮，页面里不用再做这两条。底栏文案是「任务」「拜访」「例会」。钉钉上这些底部入口写成同一行蓝链，用「｜」分隔，前面是「团队本周执行」。企微把「团队日报」或「团队周报」放进跳转，文案是「昨日日报」或「上周周报」；横栏先是三份报告，再是团队本周执行的任务、拜访、例会。周一跳转里还有「上周拜访记录」。

报告按负责人本人取，和需介入抽取同一套人：`crm_entity_insight.entity_type=USER`，`entity_id` 是 oauth id。链接不带 `department_id`。`period_key` 等于当天 `report_date`（写入方当天执行，存的是执行日）。需介入对应 `DAILY_LEADER_INTERVENE`；重点商机是 `KEY_DEAL_REVIEW`；团队人效是 `LEADER_EFFICIENCY_INSIGHT`；经营趋势是 `TEAM_OPERATING_TREND`。这三项有匹配时就会发卡片，不必再等需介入或拜访对照。需介入、拜访对照、报告都没有才跳过。

---

## 7. 页面上三块操作（仅今日需介入）

这三块只出现在 `leader_intervene`。重点商机、团队人效、经营趋势不要画这些按钮，也不要调这四个地址。销售今日重点同样不要调用。

一张卡上三块互不影响，写的也是不同接口。

| 区块 | 用户在做什么 | 接口 |
| --- | --- | --- |
| 忽略 / 转任务 | 先看 `todo_proposals_status`；仅 `ok` 时 null 可走 base-api；忽略用 decision reject；未转正 promote；无提案 base-api 建任务后可用 decision adopt 或 `POST .../tasks`（`adopt: true`）回绑 | `POST .../items/decisions`，`POST .../items/{unique_id}/promote` |
| 评论、挂已有任务 | 旁路：讨论与把别处已有任务挂到卡片（`tasks`，可多条） | `POST .../items/{unique_id}/comments`、`POST .../items/{unique_id}/tasks` |
| 赞 / 踩 | 这条系统判断准不准 | `POST .../items/{unique_id}/feedback` |

忽略 / 转任务不读 `tasks`。忽略会清掉本行 `adopted_todo_id`，已经挂在卡片上的 `tasks` 还在。

---

## 8. 拉列表

```http
GET /api/v1/crm/today-highlights/departments?report_date=2026-10-13
```

`report_date` 可不传。没有 oauth 身份，或当天没有需介入也没有报告时，HTTP 200，`items` 为 `{}`，`card_links` 为 `[]`。

只返回当天有内容的区块。不要假定一定有 `key_deal_review` / `leader_efficiency_insight` / `team_operating_trend`。没有的 key 不会出现在 `items` 和 `card_links` 里，不要补空数组、不要画空 tab。

```json
{
  "report_date": "2026-10-13",
  "subject_id": "oauth-leader",
  "todo_proposals_status": "ok",
  "items": {
    "leader_intervene": [
      {
        "unique_id": "item-1",
        "claim": "特价必须今天拍板",
        "leader_action": "今天确认",
        "related_user_name": "张三",
        "status": "PENDING"
      }
    ],
    "key_deal_review": [
      {
        "unique_id": "insight-1",
        "summary": "一条摘要",
        "detail_text": "完整正文"
      }
    ]
  },
  "card_links": [
    {
      "key": "leader_intervene",
      "title": "今日需介入",
      "count": 1,
      "url": "https://.../v2/department-highlights?date=2026-10-13&tab=leader_intervene",
      "item_types": ["TODAY_INTERVENTION"]
    },
    {
      "key": "key_deal_review",
      "title": "重点商机",
      "count": 1,
      "url": "https://.../v2/department-highlights?date=2026-10-13&tab=key_deal_review",
      "item_types": ["KEY_DEAL_REVIEW"]
    }
  ]
}
```

这个例子里没有团队人效、经营趋势，页面就只画两个 tab。形态和销售今日重点列表相同。不要按部门分段，也不要读 `department_id` / `department_name`。`subject_id` 是 oauth id，不要展示。整页 `items` 为空就是空状态。`todo_proposals_status` 含义与销售列表相同：仅 `ok` 时把行上 `todo_proposal: null` 当成确认无提案。

### 条目字段

报告区块各至多一条，字段和拜访复盘完整报告一样，只给页面正文，**只读**。不要把需介入的采纳、拒绝、评论、挂任务、赞踩画到这些 tab 上，也不要用报告的 `unique_id` 调下面的写入接口（会 404）。没有摘要也没有全文时，这个区块不会出现。

`items.key_deal_review` / `leader_efficiency_insight` / `team_operating_trend`：

| 字段 | 展示 |
| --- | --- |
| `unique_id` | 列表用，只读，不要拿去写入。 |
| `summary` | 摘要，优先展示。空则为 `null`。 |
| `detail_text` | 完整正文，可折叠。空则为 `null`。 |

tab 名用 `card_links[].title`（重点商机 / 团队人效 / 经营趋势）。不要展示写入方带姓名、日期的包装标题。没有 `title`、`item_type`、`evidence`、`severity`、`category`、操作状态、评论、任务。

`items.leader_intervene` 已按 `confidence` 从高到低排好。

| 字段 | 展示 |
| --- | --- |
| `unique_id` | 后续所有写入都用它。不要自己拼，不要改用 `extract_key`。 |
| `extract_key` | 仅后端归并用，页面不用。 |
| `claim` | 卡片主文案。 |
| `leader_action` | 「建议你做」的那一句。 |
| `why` | 原因，可折叠。 |
| `evidence` | 依据，数组。没有时是 `[]`。 |
| `confidence` | 数字或空。只参与排序，不必做成控件。 |
| `related_user_id` / `related_user_name` | 相关销售。有 oauth id 时用档案姓名。报告只有姓名时，`related_user_id` 里就是这个姓名，接口同时把它填进 `related_user_name`。两边都空才不显示人。 |
| `account_id` / `account_name` | 客户。名字查不到时为 `null`。 |
| `opportunity_id` / `opportunity_name` | 商机。同上。 |
| `management_issue` | 管理问题，可空。 |
| `today_window` | 今天要处理的窗口，可空。 |
| `verify_after` | 做完后怎么核对，可空。 |
| `intervention_type` | 小标签，可空，已是小写字符串。 |
| `status` | `PENDING` 待处理，`ADOPTED` 已转任务，`REJECTED` 已忽略。 |
| `reject_reason` | 忽略原因。未忽略时 `null`。 |
| `adopted_todo_id` | 本条转任务写回的**主任务**编号。没有时 `null`。忽略 / 转任务只认这个，不认下面的 `tasks`。 |
| `todo_proposal` | 今日需介入有此字段：有预建提案为摘要，没有为 `null`。形状与销售页 `todo_proposal` 表相同。报告区块**无**此字段。 |
| `feedback` | `up`、`down` 或 `null`。 |
| `feedback_comment` | 赞踩附言。撤销后为 `null`。 |
| `feedback_at` | 北京时间，无时区，如 `2026-10-13T09:00:00`。未赞踩时 `null`。 |
| `comments` | 评论平铺列表，按时间升序。 |
| `tasks` | 「挂已有任务」旁路挂上来的任务摘要，可多条；不参与忽略 / 转任务判定。 |

同一条建议当天如果被重新抽取，列表仍只有一条，就是最新那次抽取。`unique_id`、采纳、拒绝、赞踩、评论和已挂任务都属于这一行，不会从上一行带过来。写入必须用这次返回的 `unique_id`。用户改完后再进来，先重新拉列表，不要沿用进页时缓存的 id。

### 评论

```json
{
  "id": "uuid",
  "reply_to_id": null,
  "author_id": "当前用户 id",
  "author": "张三",
  "content": "先问客户",
  "created_at": "2026-10-13T09:30:00"
}
```

`reply_to_id` 为空是顶层。非空时指向同一条里另一条评论的 `id`，包括回复的回复。接口不组树，页面自己组。已有评论不能改、不能删，这套接口没有对应写操作。

### 任务摘要

```json
{
  "unique_id": "todo-9",
  "title": "确认折扣",
  "owner_id": "oauth-zhang",
  "owner_name": "张三",
  "due_date": "2026-10-13",
  "status": "PENDING",
  "ai_status": "PENDING"
}
```

`status` 优先用任务状态，没有时用 `ai_status`。标题查不到时 `title` 为 `null`，仍展示这条编号。点进任务详情走现有任务页，用 `unique_id`。

`adopted_todo_id` 是转任务写回的主任务。`tasks` 是「挂已有任务」旁路，可多条。忽略后 `adopted_todo_id` 变为 `null`，`tasks` 不变。

---

## 9. 忽略 / 转任务

只接受 `items.leader_intervene` 里的 `unique_id`。报告条目不要提交。

**忽略 / 无提案回绑**：

```http
POST /api/v1/crm/today-highlights/departments/items/decisions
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
| `items` | 1 到 100 条。同一次请求里 `unique_id` 不能重复。 |
| `action` | `reject` 表示忽略；无预建提案走 base-api 创建任务后可传 `adopt` + `adopted_todo_id` 回绑。 |
| `adopted_todo_id` | 忽略时清空；`adopt` 时传入非空值会写回，不传则保留原值。 |
| `reject_reason` | 忽略时可写原因，最长 1000，可空。 |

页面上一次只提交当前这一条。忽略只改本地状态，不创建或取消候选提案。有预建提案时仍走下方 `promote`。

**转任务**（先看 `todo_proposals_status`，再看 `todo_proposal` 与 `adopted_todo_id`）：

仅 `todo_proposals_status=ok` 时，把 `todo_proposal: null` 当成确认无提案。`skipped` / `failed` 时不要走第 4 步 base-api。

1. **提案已转正**：点任务入口时，若还没有 `adopted_todo_id`，先空 body `POST .../departments/items/{unique_id}/promote` 写回，再进详情。
2. **提案未转正**：创建页改稿后 promote。成功后写入 `adopted_todo_id`。
3. **无提案但有 `adopted_todo_id`**：直接进详情。
4. **皆无**（且 status 为 `ok`）：base-api 建任务后，可调 `POST .../departments/items/decisions`（`action=adopt` + `adopted_todo_id`）回绑，或调第 11 节 `POST .../tasks`（`adopt: true`）回绑并同步挂入卡片 `tasks`。

promote HTTP 与销售页相同：无提案为 **409**（`detail`「未找到可转正的候选提案」）时才 fallback base-api；**404** 表示条目不存在或无权限，不要建任务。

未登录 promote 返回 **401**。已有未删除的 `adopted_todo_id` 时 promote 直接返回原编号。不要用 `tasks` 是否为空来决定画不画「忽略｜转任务」。

decision 成功时看每条自己的 `ok`：

```json
{
  "results": [
    {
      "unique_id": "item-1",
      "ok": true,
      "status": "REJECTED",
      "reject_reason": null,
      "adopted_todo_id": null,
      "feedback": "up",
      "feedback_comment": "判断准确",
      "feedback_at": "2026-10-13T09:00:00"
    },
    { "unique_id": "item-2", "ok": false }
  ]
}
```

`ok: false` 表示这条不存在、已作废，或当前用户不能处理它。把返回的状态写回对应卡片，赞踩字段保持返回值。

| HTTP | 何时 |
| --- | --- |
| 422 | `action` 非法、`unique_id` 空或重复、条数不在 1..100。 |
| 500 | 其它失败。 |

交互：

- 点「忽略」先收原因（可空），再提交 `action=reject`。
- 点「转任务」按上面 1～4 分支：未转正提案走 promote，无提案走 base-api 再 `tasks` + `adopt: true`。
- 不要再画「采纳」按钮，也不要用 decision adopt。

---

## 10. 评论

路径里的 `unique_id` 必须是今日需介入的。报告条目调这个接口会 404。

```http
POST /api/v1/crm/today-highlights/departments/items/{unique_id}/comments
```

```json
{
  "comments": [
    { "content": "先问客户周五前能不能定", "reply_to_id": null }
  ],
  "recipient_user_ids": ["本地 user id"]
}
```

| 字段 | 约束 |
| --- | --- |
| `comments` | 1 到 20 条。页面一次发一条即可。 |
| `content` | 1 到 2000 字。点名要写进正文，例如 `@张三 先问客户周五前能不能定`。名单不落库。 |
| `reply_to_id` | 不回复则省略或 `null`。回复时必须是这条介入里已经返回的评论 `id`。 |
| `author_id` | 不要传。传了就必须等于当前用户，否则 **400**。作者名由服务端从用户档案取。 |
| `recipient_user_ids` | 按 `backend/docs/comment-notify-frontend.md` 组装。本地 user id，不是条目上的 `related_user_id`。回复时把被回复评论的 `author_id` 放进名单，点名人一并放进去。顶层不点名则不传（不推）；点名销售则只放销售。提醒没有跳转，标题是「负责人留言」，文案见该文档第 5.2 节。回复先引用被回复的原文。 |

成功的 `data.comments` 是追加之后的整段线程，直接替换这张卡上的评论列表。

| HTTP | `detail` 含义 |
| --- | --- |
| 404 | 条目不存在或当前用户不能处理。 |
| 400 | `reply_to_id` 对不上、内容为空、`author_id` 不是当前用户。 |

---

## 11. 挂已有任务

从抽取上新建 / 转正任务走第 9 节。这一节是旁路：把**别处已经建好**的任务挂到今日需介入卡片上（写入 `tasks`，可多条）。不要用本节结果替代第 9 节对 `todo_proposal` / `adopted_todo_id` 的判定。

任务已经有编号时调用：

```http
POST /api/v1/crm/today-highlights/departments/items/{unique_id}/tasks
```

```json
{ "todo_id": "刚创建的任务 unique_id", "adopt": false }
```

`adopt` 默认按 `false`。勾选「同时采纳这条建议」时传 `true`：任务挂上，并且 `status` 变成 `ADOPTED`，`adopted_todo_id` 写成这条任务。创建失败就不要调用这个接口。

成功：

```json
{
  "unique_id": "item-1",
  "todo_id": "todo-9",
  "adopted": true,
  "status": "ADOPTED"
}
```

返回里没有任务标题。写回成功后重新拉一次列表，用新的 `tasks` 渲染。同一条任务重复写回不会多出一行；`adopt: true` 仍会把采纳状态更新过去。

| HTTP | 何时 |
| --- | --- |
| 404 | 介入条目不存在或不能处理。 |
| 422 | `todo_id` 为空、任务不存在或已删除。此时采纳状态不会变。 |

---

## 12. 赞 / 踩

只给今日需介入。报告条目调这个接口会 404。

```http
POST /api/v1/crm/today-highlights/departments/items/{unique_id}/feedback
```

| 操作 | body |
| --- | --- |
| 赞 | `{ "feedback": "up", "feedback_comment": null }` |
| 踩，可附言 | `{ "feedback": "down", "feedback_comment": "依据不足" }` |
| 撤销 | `{ "feedback": null }` |

`feedback_comment` 最长 500。只有 `up` 或 `down` 时才保存附言。撤销时服务端会把附言和时间一并清空，不用另传。再点一次当前已亮的图标就是撤销。点另一个图标就是切换，附言按这次提交的内容覆盖。

成功的 `data` 与列表上的赞踩字段一致，外加 `unique_id`。写回这张卡即可，不必整页刷新。不要改 `status`。

| HTTP | 何时 |
| --- | --- |
| 404 | 条目不存在或不能处理。 |
| 422 | `feedback` 不是 `up`、`down` 或空。 |

---

## 13. 建议的请求顺序

1. 用 URL 的 `date` 作为 `report_date` 拉列表，不要传 `department_id`。
2. 只按这次返回的 `card_links` 渲染 tab，当前 tab 用 `items[key]`。缺席的 key 不要补空 tab。
3. `leader_intervene` 可以采纳、评论、挂任务、赞踩。报告 tab 名用 `card_links[].title`，正文只渲染 `summary` 和 `detail_text`。
4. 采纳、拒绝、赞踩：用响应里的字段更新这一条。报告不要走这些接口。
5. 评论：用响应里的整段 `comments` 替换。
6. 任务：先走任务服务创建，再写回；写回成功后重新拉列表。
7. 用户重新进入页面，或从后台回到前台时，再拉一次列表，丢掉本地改过的 `unique_id`。

---

# CXO

推送接收人会收到「CXO今日重点｜日期」，哪天发由公司卡自己的调度决定。卡片上有两枚报告入口，有数据才出现：公司人效、重点商机盘点。周一若找到上个周日所在 ISO 周、`report_level=company` 的 CXO 周报，卡片第一块是「上周经营趋势」：展示该报告 `summary`，链接打开 `/v2/business/weekly-insight?sessionId=&agent=insight`。其后仍是公司人效、重点商机盘点。没有这份报告就不展示这块。底栏每天（含周一）写「公司本周执行」，入口是「任务」「拜访」「例会」。不要画需介入、拜访对照、日报按钮。CXO 今日重点页仍只展示公司人效和重点商机盘点。

页面和推送不是同一批人。`biz_admin`、`sys_admin`、`executive` 能看。推送接收人从卡片链接进来也能看。工作台要不要露出 CXO 这一块，看这次列表有没有 `card_links`：没有就不要画入口。

## 1. 从卡片进页面

飞书、Lark、钉钉每块摘要后有一行「查看详情」。周一先是上周经营趋势，再是公司人效、重点商机盘点。企微跳转列表仍用模块名，顺序相同，整卡打开第一份。链到：

```text
/v2/business/weekly-insight?sessionId=&agent=insight
/v2/company-highlights?date=YYYY-MM-DD&tab=cxo_efficiency_insight
/v2/company-highlights?date=YYYY-MM-DD&tab=cxo_key_deal_review
```

| URL 参数 | 含义 |
| --- | --- |
| `date` | 业务日，也是推送日。调接口时改名为 `report_date`。缺省按北京时间当天。 |
| `tab` | 要打开的 tab，取值是这次列表里的 `card_links[].key`。不要写死两个 tab。 |

卡片标题是「CXO今日重点｜日期」，不跳转。页面标题用同一句。卡片底栏的「任务」「拜访」「例会」离开本页，页面里不要补这些按钮。

## 2. 页面长什么样

和销售、团队今日重点一样，一类一个 tab。tab 不写死，按返回的 `card_links` 顺序渲染：文案用 `title`，旁边带 `count`。`items` 里没有、`card_links` 里也没有的类不出现，不要留空 tab。

当前会返回的类，顺序固定：

1. **公司人效** `cxo_efficiency_insight`
2. **重点商机盘点** `cxo_key_deal_review`。当天没有这份洞察时不出现，周三经常只有公司人效。

一次请求带回全部 `items`。页面只展示当前 tab 对应的 `items[key]`。`tab` 能对上某个 `card_links.key` 时打开那个 tab；对不上或没传时打开第一个 tab。切换 tab 时把 `tab` 写回地址栏，日期保持不变。

一个 tab 里可以有多条，每条是一个范围。公司级排在最前，标题写「公司」。其余按部门名排。每条只读：

```text
公司
摘要（有才写）

完整正文，可折叠
```

`department_name` 做这一条的标题。`summary` 为空就不写摘要，直接放 `detail_text`。不要展示 `department_id`，也不要展示写入方带范围和日期的包装标题。

整页没有采纳、拒绝、评论、建任务、赞踩。不要调负责人和销售今日重点的写入接口。`items` 为空就是空状态。

## 3. 拉列表

```http
GET /api/v1/crm/today-highlights/company?report_date=2026-11-09
```

当前用户不是 `biz_admin`、`sys_admin`、`executive`，也不是这次的推送接收人时，HTTP 200，`items` 为 `{}`，`card_links` 为 `[]`。不要为此画入口。推送接收人会从卡片链接进来，他们能看。

服务端用 `report_date` 对 `period_key`，和团队今日重点一样。响应里没有单独的 `period_key`。

```json
{
  "report_date": "2026-11-09",
  "items": {
    "cxo_efficiency_insight": [
      {
        "unique_id": "insight-company",
        "summary": null,
        "detail_text": "公司人效正文",
        "department_id": "__COMPANY__",
        "department_name": "公司"
      },
      {
        "unique_id": "insight-east",
        "summary": null,
        "detail_text": "华东人效正文",
        "department_id": "dept-east",
        "department_name": "华东"
      }
    ]
  },
  "card_links": [
    {
      "key": "cxo_efficiency_insight",
      "title": "公司人效",
      "count": 2,
      "url": "https://.../v2/company-highlights?date=2026-11-09&tab=cxo_efficiency_insight",
      "item_types": ["CXO_EFFICIENCY_INSIGHT"]
    }
  ]
}
```

同一个 tab 可以有多条。公司级排在最前，名称是「公司」。其余按部门名排。周三常常只有公司人效，重点商机盘点不占空 tab。

| 字段 | 展示 |
| --- | --- |
| `department_name` | 这一条的范围。公司级显示「公司」。 |
| `department_id` | 不要展示。公司级是 `__COMPANY__`。 |
| `unique_id` | 列表用，只读。不要拿去调负责人或销售的写入接口。 |
| `summary` | 摘要。空则为 `null`，接着展示全文。 |
| `detail_text` | 完整正文，可折叠。 |

tab 名用 `card_links[].title`（公司人效 / 重点商机盘点）。不要展示写入方带范围和日期的包装标题。没有采纳、拒绝、评论、任务、赞踩。
