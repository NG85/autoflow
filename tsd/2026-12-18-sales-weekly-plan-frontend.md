# 前端页面设计与对接：销售周计划

| 要素 | 内容 |
| --- | --- |
| 日期 | 2026-12-18 |
| 状态 | Design（2026-12-18 评审修订；2026-12-21 补负责人报告成员摘要与成员计划详情入口；2026-12-24 统一周计划入口、明确 Markdown 报告独立展示与下载；2026-12-29 CXO 报告收敛到纯团队粒度、四项回款金额统一按成员 → 部门 → 公司逐级汇总） |
| 关联 FSD | `fsd/2026-12-17-sales-weekly-plan.md`、`fsd/2026-12-29-cxo-weekly-plan-report-no-member-plans.md` |
| 关联 TSD | `tsd/2026-12-17-sales-weekly-plan.md`、`tsd/2026-12-29-cxo-weekly-plan-report-no-member-plans.md` |
| 涉及端 | 销售端（Web + 企微侧栏）、负责人 / CXO 端（Web） |

## 1. 范围

本期前端交付以下页面：

| 页面 | 路由 | 使用者 |
| --- | --- | --- |
| 周计划统一入口 / 我的周计划列表 | `/v2/weekly-plan` | 普通销售；团队负责人、CXO（如本人需填写） |
| 周计划表单 / 详情 | `/v2/weekly-plan/[period_key]` | 销售、负责人（本人计划） |
| 成员计划详情（只读） | `/v2/weekly-plan/[period_key]?owner_id=` | 团队负责人（从负责人报告进入；CXO 报告不下钻到个人） |
| 团队周计划 / 公司周计划报告列表 | `/v2/weekly-plan/reports` | 团队负责人、CXO |
| 报告详情 | `/v2/weekly-plan/reports/[period_key]` | 团队负责人、CXO |

路由前缀与 `/v2/today-highlights`、`/v2/company-highlights` 保持一致；页面属于工作台前端仓库（与 `/v2/today-highlights` 同一仓库），不是本仓 `frontend/`（RAG 控制台）。

**工作台入口（唯一「周计划」）**：
- 工作台导航只新增一个「周计划」入口，统一进入 `/v2/weekly-plan`；不再单独设置「周度报告」导航入口。
- 进入后按当前用户角色展示对应视图：
  - **普通销售**：只展示「我的周计划」，列表只含本人各周期计划，点击进入计划详情；当前周期未锁定（`editable=true`）时即可填写、保存草稿、提交与更新提交，锁定后只读。
  - **团队负责人**：默认展示「团队周计划」，查看本部门周度报告（列表按周期展示，本周已有正式版则展示正式版，否则展示 preview 版，多部门按报告范围分别各一条）；如本人也在应填名单或需要填写本人计划，页头保留「我的周计划」标签用于填写/提交，团队周计划与我的周计划互不替代。
  - **CXO**：默认展示「公司周计划」，查看组织级周度报告；如同时兼任团队负责人或本人需要填写，再展示「团队周计划」/「我的周计划」标签。
  - **管理员（`biz_admin` / `sys_admin`）**：复用报告列表只读查看正式版，不展示本人填写视图。
- 页头使用标签切换三类视图：`我的周计划 / 团队周计划 / 公司周计划`；只渲染当前用户有权限的标签。推送链接可直接打开对应报告详情，并携带周期、报告类型与范围参数。负责人报告展示已提交成员的计划/支持摘要，并可进入该成员计划详情看原文。

不做：卡片本身的渲染（今日重点卡片由后端生成，前端不参与；开窗期间卡片只带填写链接）、管理侧填写情况汇总的独立页面（复用报告页）、运营配置 / 补录页面（模板与节奏先人工后台维护，运营只读查看所有人计划复用现有提交查询接口、按当前用户角色返回，不额外新增接口）。报告入口不在今日重点卡片露出。

## 2. 文件落点

```
<工作台前端仓库>/src/app/(main)/v2/weekly-plan/
├── page.tsx                    # 统一周计划入口：按角色展示「我的周计划 / 团队周计划 / 公司周计划」标签
├── [period_key]/
│   ├── page.tsx                # 本人表单 / 只读详情；带 owner_id 时为成员计划只读详情
│   └── components/
│       ├── PaymentSection.tsx  # 本周回款
│       ├── PlanSection.tsx     # 下周工作计划
│       └── SupportSection.tsx  # 风险与支持需求
└── reports/
    ├── page.tsx                # 团队周计划 / 公司周计划报告列表（由统一入口标签进入）
    └── [period_key]/page.tsx   # 报告详情：结构化区块 + 独立 Markdown 报告
```

请求封装放该仓库 `src/api/weeklyPlan.ts`，类型放同目录 `types.ts`（沿用 `src/api` 约定，不是 `src/services`）。

## 3. 交互总原则

1. **状态驱动**：页面所有可编辑性都由接口返回的 `editable` / `state` 决定，前端不做二次推断。
2. **两种渲染态**：`editable`（当前周期且未锁定）、`readonly`（历史周期或已锁定；锁定后整页只读，没有补充说明入口）。
3. **金额一律按字符串处理**：接口返回字符串，输入框也按字符串收集，避免浮点误差；展示两位小数、千分位。
4. **本期不做提交后 AI 评估**：详情接口 `ai_analysis` 为 `null`，报告接口 `team_ai_analysis` 为 `null`。负责人报告 `member_ai_summaries` 返回已提交成员的计划/支持摘要，标注「AI 生成，仅供参考」；摘要只复述原文，不打分、不校准、不排名。前端展示摘要，并可进入该成员计划详情看原文。CXO 报告该字段为空数组。读报告不重新生成摘要，前端不轮询摘要状态。不轮询个人 AI 状态。填写中的轻量提示全部是**前端规则提示**（计划动作与预期结果过短、节点越界、实体未关联等；金额之间的大小关系不提示），不调模型。报告页 `status = processing` 时轻量轮询，进入 `published / failed` 后停止，仅 `processing` 时保留手动刷新按钮。
5. **失败不打断录入**：草稿保存失败给出轻提示并保留本地内容，不清空表单。
6. **卡片 / 提醒链接入口**：填写链接为 `/v2/weekly-plan/{period_key}`，不带 token。前端先确认登录态，再按当前登录用户拉取本人计划；能看到什么由后端按登录态与数据范围决定。负责人从报告进入成员详情时使用 `/v2/weekly-plan/{period_key}?owner_id={owner_id}`，同样只依赖登录态。
7. **响应格式**：成功统一 `{"code": 0, "message": "ok", "data": ...}`，下文示例只展示 `data`；失败为 HTTP 状态码 + `{"detail": {"code": "...", "message": "...", "fields": {...}}}`。

## 4. 页面一：我的周计划列表

> 销售与团队负责人本人共用本页与表单页，默认只展示 / 编辑当前登录用户本人的计划。负责人从报告进入成员计划详情时，复用同一路由并带 `owner_id`，只读查看该成员原文，不在「我的周计划」列表切换他人。

### 4.1 结构

列表以「数据周 → 计划周」为主线展示周期范围：周期键代表回款数据周，箭头右侧代表下一自然周的计划周；当前周期置顶并高亮。

```
页头：我的周计划            [本周填写] 按钮（当前周期可填时才显示）
筛选：全部 / 待填写 / 未填写 / 草稿 / 已提交（默认全部）

列表（卡片行；当前周期置顶并高亮）
┌─────────────────────────────────────────────────────────────┐
│ 2026-W52 周期                         [当前周期] [待填写]   │
│ 数据周  2026-12-21 ~ 2026-12-27（回款截至周日）             │
│   ↓ 填写下周计划                                            │
│ 计划周  2026-12-28 ~ 2027-01-03（2026-W53）                 │
│ 12-25 00:00 开窗，当前可提前填写与提交      [提前填写]     │
└─────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────┐
│ 2026-W51 周期                                  [已提交]     │
│ 数据周 2026-12-14 ~ 2026-12-20  →  计划周 2026-W52（12-21 ~ 12-27） │
│ 已回款 28.00 万 · 计划 3 条 · 支持 2 条 · 提交于 12-18 10:12 │
└─────────────────────────────────────────────────────────────┘
```

移动端 / 企微内打开时范围改为上下堆叠，不使用横向箭头：

```
2026-W52 周期                       [可提前填写]
回款数据周：2026-12-21 ~ 2026-12-27（截至周日）
下周计划：2026-W53（2026-12-28 ~ 2027-01-03）
12-25 00:00 开窗 · 12-28 00:00 锁定
```

### 4.2 字段与展示

| 列 | 来源 | 说明 |
| --- | --- | --- |
| 周期标识 | `period_key` | 卡片首行显示 `{period_key} 周期`，如 `2026-W52 周期`；对应回款数据周，与详情 URL 保持一致 |
| 数据周 | `week_start` / `week_end` | 固定带「数据周」标签，如 `数据周 2026-12-21 ~ 2026-12-27（回款截至周日）`；不得只展示裸范围或把它当成计划周 |
| 计划周 | `plan_week_key` + `plan_week_start` / `plan_week_end` | 展示在数据周之后，如 `计划周 2026-12-28 ~ 2027-01-03（2026-W53）`；当前周期前置 `↓ 填写下周计划`，历史周期用 `→` 连接 |
| 相对标签 | 当前周期判断 | 当前周期显示「当前周期」标签并置顶高亮；仅当前周期使用「下周计划」文案，历史周期统一使用「计划周」 |
| 状态 | `state` | 个人状态四种：`pending` 待填写 / `missing` 未填写 / `draft` 草稿 / `submitted` 已提交，见 §8 枚举；`state=submitted` 且 `is_late=true` 时追加「迟交」标签 |
| 周期状态 | `period_state` | 周期状态 `scheduled / open / locked`，用于时间提示和按钮文案；与个人 `state` 分开使用，不互相替代 |
| 时间提示 | `open_at` / `data_cutoff_at` / `lock_at` | 按 `period_state` 展示：`scheduled` 显示 `{open_at} 开窗，当前可提前填写与提交`；`open` 显示 `{data_cutoff_at} 前提交，{lock_at} 锁定`；`locked` 显示 `已于 {lock_at} 锁定`；`data_cutoff_at == lock_at`（默认配置）时合并为 `{data_cutoff_at} 截止并锁定`，不重复展示相同时间，两者不同时才分别展示；时间一律从接口格式化，不写死星期或时刻（零点如 `2026-12-21T00:00:00+08:00` 按需展示为前一日 `12-20 23:59` 或 `12-21 00:00`，全站保持一致） |
| 已回款 | `received_amount` | 无提交显示 `—`，`0` 显示 `0.00` |
| 计划条数 | `plan_item_count` | 计划状态为「暂无可承诺」时显示「暂无计划」而非 0 条 |
| 支持条数 | `support_request_count` | 0 显示 `0` |
| 提交时间 | `submit_at` | 未提交显示 `—` |

### 4.3 交互

- **周期范围展示规则**：列表页始终同时展示数据周与计划周，不用单一范围代替；数据周取 `week_start / week_end`，计划周取 `plan_week_start / plan_week_end`，不得用 `week_start / week_end` 充当计划周。同一年内日期可缩写为 `MM-DD ~ MM-DD`，跨年必须展示完整年份，如 `2026-12-28 ~ 2027-01-03`。
- **版式适配**：桌面端使用卡片行，数据周在上、计划周在下并用向下箭头连接，当前周期文案为 `↓ 填写下周计划`；列表需要紧凑展示时可压缩为两行：`{period_key} [状态]` + `数据周 ... → 计划周 ...`。移动端 / 企微固定上下堆叠，不使用横向箭头。
- **排序与高亮**：当前周期置顶并高亮，历史周期按周期倒序排列；当前周期 `period_state=scheduled` 时也展示可填行，未提交按钮文案为「提前填写」、已提交为「查看 / 更新」；`period_state=open` 未提交为「去填写」、已提交为「查看 / 更新」；锁定或历史周期为「查看」。点击整行或操作按钮进入 `/v2/weekly-plan/{period_key}` 详情。
- 工作台导航仅新增一个「周计划」常驻入口，点击进入 `/v2/weekly-plan` 统一入口（不依赖今日重点卡片触达）；页面按角色展示「我的周计划 / 团队周计划 / 公司周计划」标签，普通销售默认进入「我的周计划」，列表展示各周期计划，点击行进入 `/v2/weekly-plan/{period_key}` 计划详情。
- **提前填写与提交**：当前周期且 `editable=true` 时进入详情即可编辑、保存草稿、提交与更新提交，不等待 `open_at`；其中 `period_state=scheduled` 时，顶部信息条与提交区给出非阻塞轻提示（如「当前距本周回款截止尚早，后续回款有变动可在锁定前随时更新提交」），不禁用提交按钮；`editable=false`、非当前 `scheduled` 周期或历史周期只读。
- **不按名单拦截**：任何登录用户在锁定前都能进入本周填写页并填写提交，不再出现「不在应填名单」的提示；`owner.in_roster=false` 表示不在组架应填名单内（前端可提示「你不在本周应填名单内，提交内容会单列为名单外提交」），交互与名单内一致。锁定后未填过的人看到只读空表单。
- 负责人 / CXO 通过统一入口页头的「团队周计划 / 公司周计划」标签进入报告列表与详情，不依赖卡片；不再有独立的「周度报告」工作台导航入口。
- 当前周期未锁定且未填写时，`[本周填写]` 按钮可见（含 `scheduled` 阶段），时间从 `GET /periods/current` 的 `data_cutoff_at` / `lock_at` 读取并格式化（不写死时刻，租户可配）：`{data_cutoff_at} 前提交，{lock_at} 锁定`（当 `data_cutoff_at == lock_at` 时合并为 `{data_cutoff_at} 截止并锁定`，不重复展示）；未开窗时提示 `{open_at} 开窗，当前可提前填写与提交`。
- 分页：默认每页 10，滚到底自动加载或分页器（沿用现有列表页做法）。
- 空态：无任何记录时显示「还没有周计划」+ 本周入口。

## 5. 页面二：周计划表单 / 详情

### 5.1 顶部信息条

显示：数据周 `period_key（week_start ~ week_end）`、计划周 `plan_week_key（plan_week_start ~ plan_week_end）`、状态、截止时间、草稿保存时间。其中「本周回款情况」对应数据周（截至 `report_date` 周日），「下周工作计划」对应下一自然周的计划周；不得把 `week_start / week_end` 当作计划周范围。`period_state=scheduled` 时信息条轻提示「{open_at} 开窗，当前可提前填写与提交（后续回款有变动可在锁定前随时更新提交）」；锁定后信息条展示「已于 {lock_at} 锁定，内容只读」，时间从 `GET /periods/current` 的 `lock_at` 读取并格式化（租户可配，不写死）。

### 5.2 模块 1：本周回款情况

四个金额输入，均为必填、可填 0：

| 字段 | key | 标签 | 说明 |
| --- | --- | --- | --- |
| 未开票金额 | `unbilled_amount` | 未开票金额 | 截至周日已交付未开票 |
| 逾期款金额 | `overdue_amount` | 逾期款金额 | 已过账期未回款，含在未回款内 |
| 未回款金额 | `outstanding_amount` | 未回款金额 | 应回未回，包含逾期款 |
| 已回款金额 | `received_amount` | 已回款金额 | 本周实际到账 |

交互规则：

- 单位「元」，右对齐，失焦格式化两位小数与千分位；输入过程不格式化。
- 四字段初始为空，不预填、不默认为 0。
- 只做数字格式校验：必须是数字、不能为负、最多两位小数（后端同样校验，负数返回 422）。**不做字段间业务校验**：逾期款大于未回款既不拦截也不提示。
- 任一字段为空时提交按钮禁用，并提示「请填写 4 个回款金额」。

### 5.3 模块 2：下周工作计划

可重复事项，至少 1 条，或勾选「本周暂无可承诺计划」。

单条事项字段：

| 字段 | key | 必填 | 控件 |
| --- | --- | --- | --- |
| 客户 | `account_id` / `account_name` | 否 | 客户选择器；只选客户、不选商机也可以 |
| 商机 | `opportunity_id` / `opportunity_name` | 否 | 商机选择器；填写商机时必须同时选择客户，且商机须属于该客户 |
| 计划动作与预期结果 | `action` | 是 | 多行文本，≥10 字，写明要做的具体动作及可验证的结果（默认模板合并为一个字段） |
| 工作优先级 | `priority` | 否 | 高 / 中 / 低，默认中 |
| 关键节点及计划完成时间 | `milestone_date` + `milestone_text` | 否 | 日期 + 短文本 |

交互：

- 「添加计划事项」追加空行，最多 10 条（后端同样校验，超出返回 422）；每条可删除（至少保留 1 条，除非勾选暂无计划）。
- 勾选「本周暂无可承诺计划」时，计划区折叠为一行，必须选原因（无可用商机 / 休假 / 岗位调整 / 其他）；此时提交时 `plan_status = no_commitment`。
- 日期晚于计划周周末（`plan_week_end`，即下一自然周周日）时软提示「节点晚于下周计划周期」，不拦截。
- 轻量提示（仅前端规则，不调模型）：计划动作与预期结果文本 < 10 字、实体未关联、优先级与临期/高金额不匹配（用实体选择器返回的 `amount` / `expected_close_date` 判断，缺失时不提示）；均不阻塞提交。

### 5.4 模块 3：风险、困难与支持需求

可重复事项，必填一项或勾选「本周暂无困难或支持需求」。

| 字段 | key | 必填 |
| --- | --- | --- |
| 客户 | `account_id` / `account_name` | 否 |
| 商机 | `opportunity_id` / `opportunity_name` | 否；填写商机时必须同时选择客户 |
| 业务困难及缺口 | `difficulty_text` | 是（勾选「本周暂无」时豁免） |
| 是否需要外部支持 | `needs_support` | 否，默认 `true`；选「否」时仅记录困难 |
| 是否需要跨团队支持 | `needs_cross_team` | 否，默认 `false`；仅 `needs_support=true` 时可勾选。团队内可消化的需求留给负责人报告，CXO 报告只展示勾选了跨团队支持的诉求 |
| 所需支持类型 | `support_types` | 否（多选；`needs_support=true` 时建议填写） |
| 紧急程度 | `urgency` | 否 |
| 期望解决时间 | `expect_date` | 否 |
| 补充说明 | `extra_note` | 否（条目内字段，锁定前随表单编辑） |

交互：

- 勾选「本周暂无」时整块折叠，`no_support_needed = true`，并清空已填的支持需求条目；两者互斥，若同时提交 `no_support_needed=true` 与非空支持需求，后端返回 422 `VALIDATION_FAILED`。
- 需要记录困难但不需要外部支持时，保持 `no_support_needed=false`，新增条目并将「是否需要外部支持」置为 `needs_support=false`：仅提交困难文本，状态显示「仅记录」，不计入支持类型分布。
- 最多 10 条支持需求，超出后端返回 422 `VALIDATION_FAILED`。
- 保存过的支持需求只展示两种状态：`pending`「已提交」/ `not_required`「仅记录」。本期不提供受理 / 处理 / 转任务（后续由 Aldebaran 抽取后接入），页面不放任何处理按钮。
- **跨周延续本期不做**：不调相似需求接口、不弹延续确认、不传 `continues_request_id`，每条支持需求按当期独立提交。

### 5.5 底部操作区

| 状态 | 按钮 |
| --- | --- |
| `editable` 且未提交（含 `scheduled` 与 `open`） | 主按钮「提交」+ 次按钮「保存草稿」；当 `period_state=scheduled` 时附非阻塞提示「当前距本周回款截止尚早，后续变动可在锁定前更新提交」 |
| `editable` 且已提交（含 `scheduled` 与 `open`） | 仅主按钮「更新提交」（不再提供保存草稿，避免状态回退为草稿） |
| `readonly` | 无编辑按钮，仅「返回列表」 |

提交成功后：Toast「已提交」→ 停留在详情页，按 `editable` 与状态渲染（锁定前显示已提交与「更新提交」，锁定后只读）；返回列表时列表需刷新。已提交 / 已锁定详情页提供「历史版本」入口，只读展示版本列表（`GET /submissions/{id}/versions`）。

### 5.6 个人 AI 分析展示（本期关闭）

- 本期不对下周计划做 AI 评估。详情页不渲染 AI 分析区，不轮询 `ai_analysis`。
- 接口仍返回 `ai_analysis` 字段，本期固定为 `null`。前端按空值隐藏该区块即可。
- 成员计划/支持摘要只出现在负责人报告，不出现在本人或他人计划详情。

### 5.7 负责人查看成员计划详情

- 入口：负责人报告成员行的「查看计划详情」，打开 `/v2/weekly-plan/{period_key}?owner_id={owner_id}`。
- 请求：`GET /submissions/detail?period_key=&owner_id=`。返回结构与本人详情相同，另有 `is_self=false`、`editable=false`、`owner`。
- 页面按只读详情渲染：回款、计划事项、支持需求原文；不展示编辑按钮，不展示 AI 评估。
- 无权限返回 403 `NO_PERMISSION`，成员不在名单返回 404。返回按钮回到来源报告页，保留原 `report_type / scope_type / scope_id`。
- 「我的周计划」列表不增加他人切换；未带 `owner_id` 时仍只打开本人计划。

## 6. 报告视图：团队周计划 / 公司周计划

### 6.1 报告列表

- 路由 `/v2/weekly-plan/reports`，从统一入口 `/v2/weekly-plan` 页头的「团队周计划 / 公司周计划」标签进入；负责人（团队周计划）、CXO（公司周计划）/ 管理员（`biz_admin` / `sys_admin`，仅只读正式版）可见，普通销售不展示团队/公司周计划标签。
- 「团队周计划」标签筛选当前用户有权限的 `scope_type=leader` 报告；「公司周计划」标签筛选 `scope_type=cxo` 报告；同时兼任负责人与 CXO 时分别按标签展示，不混合。
- 调用 `GET /reports/mine?page=&page_size=`，按周期倒序展示当前用户有权限查看的报告：周期、报告类型（预览版 / 正式版）、范围（团队 / 组织）、状态、生成时间、发布时间。
- **一周每个部门一份报告（按周期 + 报告范围）**：同一周期同一部门只展示一条；本周已有 `published` 正式版时展示正式版，否则展示 preview 版；无 preview 时（如 CXO 尚未生成正式版）展示正式版的 `processing / failed` 状态。`preview` 只出现在负责人列表并标记「预览版」；管理员列表只含正式版；CXO 列表不包含 preview（CXO 同时是某部门负责人时，该部门条目按负责人规则展示，可能是 preview）。
- 点击行进入 `/v2/weekly-plan/reports/{period_key}?report_type=&scope_type=&scope_id=`；负责人多部门时每个部门范围各一条，不自动合并；点击后详情页按 URL 中的 `scope_type / scope_id / report_type` 打开，并在顶部保留范围选择器。
- 列表空态「暂无周计划报告」；failed 报告展示状态并允许进入查看错误空态。

### 6.2 结构

报告详情定位为负责人快速扫读并下钻，同时保留可下载的报告原文；**结构化区块与 Markdown 报告分开渲染，互不混排**：

- **结构化区块**：使用接口返回的结构化字段渲染，承载填写缺口、回款、支持需求、成员计划等可下钻内容，适合快速扫读。
- **Markdown 报告**：直接渲染接口返回的 `markdown` 作为报告格式，在独立区域或独立标签「报告原文（Markdown）」中展示；该区域不插入结构化组件，也不把 markdown 拆散拼进结构化区块。
- 报告头提供「下载报告」按钮，下载当前快照的 Markdown 文件。

```
顶栏（sticky）：
  [返回列表] 2026-W51 团队周报 / 组织周报 [预览版/正式版] [部门范围选择器]
  正式版：数据截止 12-20 23:59 · 发布 12-21 00:35
  预览版：2026-W51 团队周报（预览版）· 预览生成 12-20 14:00 · 数据截至生成时刻

报告视图切换 / 操作：
  [报告概览（结构化）] [报告格式（Markdown）]        [下载报告]

报告概览（结构化区块，默认展示）：
  预览提示条（仅 preview）：
    「预览版基于生成时快照，不实时更新；周一 00:00 锁定后生成正式版。」

  指标卡（可点击锚点定位）：
    负责人版：填写进度（已填/应填/未填） | 四项回款金额部门合计 | 支持需求数（跨团队 X） | 下周计划条数（高优 Y）
    CXO 版：  填写进度（已填/应填/未填） | 四项回款金额公司合计 | 下周计划概览（总条数 / 高优 / 暂无承诺人数） | 跨团队支持需求数

  锚点导航（桌面端）：
    负责人版：填写情况 / 回款汇总 / 支持需求 / 团队成员计划 / AI 分析（本期不展示）
    CXO 版：  公司总览 / 跨团队支持需求 / 各团队对比 / AI 分析（本期不展示）

  1. 填写情况
     - 负责人版：
       · 已填名单：成员标签，点击定位到对应成员计划
       · 未填名单：分「有账号未填」「未开通账号」两组展示成员名单
       · 名单外提交：单列名单并默认折叠，不计入应填 / 已填人数
     - CXO 版（纯团队粒度，不展示任何个人姓名）：
       · 组织总人数：应填 / 已填 / 未填（有账号未填 / 未开通账号）及名单外提交总人数
       · 未填情况（按团队）：每行展示「部门名：未填 X 人（有账号未填 A 人，未开通账号 B 人）」

  2. 回款汇总（销售填报）
     - 顶部展示四项金额合计（直接读取后端返回值，不跨字段相加）：
       已回款合计（received_sum）｜未开票合计（unbilled_sum）｜未回款合计（outstanding_sum）｜逾期款合计（overdue_sum）
     - 负责人版（部门合计由团队成员加和得出）：
       · 下方按已提交成员一行：成员、已回款、未开票、未回款、逾期金额、来源版本
       · 未提交成员不显示 0，展示「—」或不进入回款明细
     - CXO 版（公司合计由各部门汇总得出，不展开个人）：
       · 下方按已提交团队一行（balances_by_team）：部门、已回款合计、未开票合计、未回款合计、逾期款合计

  3. 支持需求 / 跨团队支持需求（只读）
     - 负责人版：展示本团队全部支持需求；字段含提出人（owner_name）、客户/商机、困难及缺口、支持类型、是否跨团队、紧急程度、期望解决时间、补充说明
     - CXO 版：仅展示跨团队支持需求（needs_cross_team=true）；归属列改为「所属部门（dept_name）」，不展示提出人姓名或 ID
     - 按紧急程度排序；无需求时展示「本周暂无支持需求 / 本周暂无跨团队支持需求」

  4. 团队成员计划（仅负责人版） / 各团队对比（仅 CXO 版）
     - 负责人版（团队成员计划）：
       · 每位已提交成员一张可折叠卡片：姓名、填报版本、提交时间、AI 摘要（如有）、「查看计划详情」
       · 展开内容：回款四项金额、计划事项（客户/商机、计划动作与预期结果、优先级、节点日期）、支持需求
       · AI 摘要旁固定展示 disclaimer「AI 生成，仅供参考」；fallback 不单独提示失败
       · 「查看计划详情」跳转 /v2/weekly-plan/{period_key}?owner_id={owner_id}
     - CXO 版（各团队对比，不渲染团队成员计划，不下钻到个人）：
       · 按部门展示表格（balances_by_team，按已回款降序，未归属部门置底）：部门名称、应填/已填/未填人数、名单外提交人数、已回款合计、未开票合计、未回款合计、逾期款合计、跨团队需求数、下周计划数（高优）、暂无承诺人数
       · 若存在未填团队，表格下方附按团队拆分的未填人数（有账号未填 / 未开通账号）

  5. 团队 AI 分析（本期不展示）
     - 接口返回 team_ai_analysis=null 时不渲染该区块
     - 如后续开启，作为独立卡片放在页面最后，并固定标注「AI 生成，仅供参考」

  页脚：
    口径提示：回款四项金额均由销售填报，按成员 → 部门 → 公司直接加和汇总（未按客户去重）；AI 内容仅供参考

报告格式（Markdown，独立区域 / 标签页）：
  - 渲染接口返回的 markdown 原文，按 Markdown 标题、列表、表格等格式展示
  - 与上方结构化区块分开，不重复嵌入结构化组件
  - 顶栏「下载报告」下载当前快照的 .md 文件
```

### 6.3 规则

- 报告详情由两部分分开渲染：**结构化区块**（`metric_json` / `support_requests` / `missing_owners` / `member_ai_summaries` 等）与 **Markdown 报告**（直接渲染接口 `markdown` 作为报告格式）。两部分互不混排，不用 markdown 解析结果拼装结构化区块，也不把结构化组件插入 Markdown 正文。**正式版基于锁定数据生成，读取不实时重算**，没有「最新状态」视图与更新记录（delta），前端不做视图切换。
- Markdown 报告区使用现有 Markdown 渲染能力展示快照原文，支持「下载报告」下载 `.md` 文件（文件内容与当前快照 `markdown` 一致，不重新请求生成）；下载文件名建议 `{scope_name 或 组织}-{period_key}-{预览版|正式版}.md`。
- 数据截止时间与发布时间分开显示；预览版展示预览生成时间，不展示正式版发布时间。接口返回的 `data_cutoff_at` 为整点零点（如 `2026-12-21T00:00:00+08:00`）时，前端可展示为前一日 `12-20 23:59`（或与产品统一展示为 `12-21 00:00`），以接口时间为准不写死。
- 金额展示遵循 §9：四项金额的部门合计与公司合计由后端逐级汇总直接返回（`received_sum / unbilled_sum / outstanding_sum / overdue_sum` 及 `balances_by_team[]`），前端直接格式化展示接口返回值，不在前端二次求和，也不做跨字段相加（如不得将未开票、未回款、逾期相加得到「总缺口」）。
- 支持需求与未填情况使用报告接口返回的结构化 `support_requests` / `missing_owners`（不解析 markdown），只读展示；本期没有受理 / 转任务等操作。CXO 报告页直接渲染报告接口内嵌字段，不额外调用个人名单接口。
- **填写情况口径**：负责人报告展示应填 / 已填 / 未填人数及成员名单（`submitted_owners` / `missing_owners`）；CXO 报告仅展示组织总人数与按团队分组的未填人数（`missing_owners[].owners` 为 `[]`），不展示个人姓名；两者均不展示及时率、完整度、提交时间分布等规则判定，也不展示经营指标与「需要高层决策」区。
- 报告页由推送链接（周日 preview / 周一正式版）或统一入口「周计划」中的「团队周计划 / 公司周计划」标签进入，不在今日重点卡片露出；负责人报告中的成员金额展示来源与提交版本号（来自 `amount_traces`）。
- **推送链接参数**：周日 preview 与周一正式版推送链接必须包含 `period_key`、`report_type`、`scope_type`、`scope_id`；点击后按链接中的 scope 打开对应报告，不默认跳到主部门；从报告列表进入时同样传这三项参数。
- 同一负责人管理多个部门时，报告按部门分别生成与展示，不自动合并；列表与推送链接中的 `scope_id` 区分不同部门报告。
- `status = processing` 时展示骨架屏与「报告生成中」，按固定短间隔轻量轮询，进入 `published / failed` 停止；仅在该状态保留手动刷新按钮，生成完成后不再提供刷新。
- **本期报告不展示团队 AI 评估**：`team_ai_analysis` 为 `null`。负责人版按 `metric_json.members` 渲染已提交成员，并用 `owner_id` 关联 `member_ai_summaries` 展示计划/支持摘要；摘要旁标注 `disclaimer`（「AI 生成，仅供参考」），并提供「查看计划详情」。**CXO 版 `metric_json.members` 与 `member_ai_summaries` 均为空数组 `[]`，不渲染「团队成员计划」与成员摘要，也不提供跳转成员计划详情的入口**。草稿与未提交成员不出现在摘要列表。
- 摘要只复述该成员填报原文，前端按普通文本展示，不渲染评分、校准建议或风险等级。`status=success` 与 `status=fallback` 都展示 `summary`；`fallback` 不单独提示失败。摘要缺失时该成员仍展示计划原文入口。
- 成员摘要随快照冻结，读报告不重新生成。
- 成员详情页走 `GET /submissions/detail?period_key=&owner_id=`，前端路由为 `/v2/weekly-plan/{period_key}?owner_id={owner_id}`。
- 预览版（`report_type=preview`，仅负责人）：顶部固定展示「预览版，周一 00:00 锁定后出正式版」与预览生成时间；展示快照内的填写情况（已填 / 应填 / 未填名单），**不做实时查询、不提供刷新与催办按钮**；负责人可查看快照后线下自行联系，系统不记录线下动作。
- 周六未填自动提醒由系统在周六 09:00 发给未提交应填人（含团队负责人本人），前端不提供触发入口；收到提醒后打开链接进入表单。
- 正式版推送到达时间以服务端推送为准，页面不显示紧急倒计时；报告未生成时返回 404，展示空态。

### 6.4 页面布局与展示规范

**信息优先级与版式**

- 信息优先级：`填写缺口 > 回款 > 支持需求 > 成员计划 > AI 分析`。负责人打开页面应先看到谁没填、回款情况、需要什么支持，再看成员计划。
- 桌面端：顶部 sticky 页头（约 56–64px），正文单栏居中，最大宽度约 1080–1120px；页头下方放预览提示条与 4 个指标卡，正文顶部或左侧提供锚点导航并高亮当前区块。
- 移动端 / 企微内打开：单列卡片；指标卡 2×2；锚点导航改为横向滚动标签；回款表可横向滚动，成员计划使用折叠卡片。
- 各区块之间用卡片或分隔线区分；成员较多时成员卡片默认折叠或只展开第一名。

**结构化字段与渲染来源**

| 区块 | 使用字段 |
| --- | --- |
| 填写情况 | `metric_json.expected / submitted / missing / missing_with_account / missing_without_account`、`extra_submitted`；负责人版另用 `submitted_owners`、`missing_owners` / `missing_owner_rows`、`extra_submitted_owners`；CXO 版仅用按团队分组的 `missing_owners`（人数统计，`owners=[]`） |
| 回款汇总 | `metric_json.received_sum / unbilled_sum / outstanding_sum / overdue_sum`；负责人版另用 `received_by_owner`、`balances_by_owner`、`amount_traces`；CXO 版另用 `balances_by_team`（各部门四项合计，`balances=[]`） |
| 支持需求 | `support_requests`、`metric_json.support_by_type`（负责人版按 `owner_name` 归属；CXO 版仅含跨团队诉求，无 `owner_id / owner_name`，按 `dept_name` 归属） |
| 团队成员计划（仅负责人版） | `metric_json.members`（含 `plan_items` / `support_requests`）、`member_ai_summaries`（按 `owner_id` 关联） |
| 各团队对比（仅 CXO 版） | `metric_json.balances_by_team`（`dept_id / dept_name / expected / submitted / missing / extra_submitted / received_sum / unbilled_sum / outstanding_sum / overdue_sum / plan_item_count / high_priority_plan_count / no_commitment_count / cross_team_support_count`） |
| 下周计划概览（顶层汇总） | `metric_json.plan_item_count / high_priority_plan_count / no_commitment_count / no_commitment_by_reason` |
| 团队 AI 分析 | `team_ai_analysis`（本期为 `null`，不渲染） |

- 结构化区块与 Markdown 报告分开渲染：结构化区块默认展示；`markdown` 在「报告格式（Markdown）」独立区域或标签中按报告原文渲染，不拆散嵌入结构化区块。
- 顶栏固定提供「下载报告」按钮，下载当前快照的 `markdown` 为 `.md` 文件，不重新生成报告。
- 负责人报告成员计划中的「查看计划详情」保留 URL 中的 `period_key / owner_id`，返回时保留来源报告的 `report_type / scope_type / scope_id`。

**视觉规范**

- 报告类型徽标：预览版用橙色 / 黄色，正式版用蓝色 / 绿色；未填用低调警示色，不渲染大面积红色。
- 优先级标签：`high` 高优先级、`medium` 中优先级、`low` 低优先级；未填及缺失数据展示「—」，不要用 `0` 代替。
- 金额统一千分位、两位小数、右对齐并使用等宽数字；四项金额合计直接展示接口返回的 `received_sum / unbilled_sum / outstanding_sum / overdue_sum`（及 `balances_by_team[]` 中各团队合计），不做跨字段求和。
- AI 摘要和团队 AI 分析使用中性或浅紫独立卡片，固定带 `AI 生成，仅供参考`；摘要按普通文本展示，不渲染评分、风险等级或校准建议。
- 不展示趋势图、排名、及时率、完整度、逾期率、环比等额外派生指标，不添加受理 / 处理 / 转任务 / 催办等操作按钮。

**状态与空态**

- 加载中：页头与各区块使用骨架屏，避免整页白屏。
- `processing`：展示「报告生成中」骨架并按短间隔轮询；`published` / `preview` 为固定快照，不自动刷新、不提供刷新按钮。
- `failed`：展示「报告生成失败，稍后重试」空态；不展示旧快照。
- 404 `REPORT_NOT_READY`：展示「报告尚未生成」空态；403 展示无权限空态。
- 某区块无数据时使用区块级空态：如「本周暂无支持需求」「暂无成员计划」「暂无未填成员」，不要渲染空表格。

## 7. API 对接

统一前缀 `/api/v1/crm/weekly-plan`。成功统一外层 `{"code": 0, "message": "ok", "data": ...}`（下文示例只展示 `data`）；失败返回 HTTP 状态码 + `{"detail": {"code": "...", "message": "...", "fields": {...}}}`。金额字段全部为字符串，保留两位小数。

入口约定：

| 入口 | 前端路由 | 说明 |
| --- | --- | --- |
| 开窗期间今日重点卡片 / 周六未填提醒 | `/v2/weekly-plan/{period_key}` | 无 token；登录后打开本人该周期计划 |
| 工作台「周计划」 | `/v2/weekly-plan` | 统一入口：按角色展示「我的周计划 / 团队周计划 / 公司周计划」 |
| 周日 preview / 周一正式报告推送 | `/v2/weekly-plan/reports/{period_key}?report_type=&scope_type=&scope_id=` | 按链接中的类型与范围打开对应报告 |
| 统一入口「团队周计划 / 公司周计划」标签 | `/v2/weekly-plan/reports` | 负责人 `scope_type=leader` / CXO `scope_type=cxo` 报告列表 |
| 负责人报告成员详情 | `/v2/weekly-plan/{period_key}?owner_id={owner_id}` | 只读查看该成员计划原文；无 token |

前端按上述路由自行实现页面。打开后一律走登录态，不再校验 token。

### 7.1 我的周计划列表

`GET /submissions/mine?page=1&page_size=10`

```json
{
  "total": 12,
  "items": [
    {
      "period_key": "2026-W51",
      "plan_week_key": "2026-W52",
      "week_start": "2026-12-14",
      "week_end": "2026-12-20",
      "plan_week_start": "2026-12-21",
      "plan_week_end": "2026-12-27",
      "state": "submitted",
      "period_state": "locked",
      "open_at": "2026-12-18T00:00:00+08:00",
      "data_cutoff_at": "2026-12-21T00:00:00+08:00",
      "lock_at": "2026-12-21T00:00:00+08:00",
      "editable": false,
      "received_amount": "280000.00",
      "plan_item_count": 3,
      "plan_status": "planned",
      "support_request_count": 2,
      "submit_at": "2026-12-18T10:12:00+08:00",
      "is_late": false
    }
  ]
}
```

### 7.2 当前周期

`GET /periods/current`

```json
{
  "period_key": "2026-W51",
  "plan_week_key": "2026-W52",
  "week_start": "2026-12-14",
  "week_end": "2026-12-20",
  "plan_week_start": "2026-12-21",
  "plan_week_end": "2026-12-27",
  "report_date": "2026-12-20",
  "state": "open",
  "period_state": "open",
  "editable": true,
  "open_at": "2026-12-18T00:00:00+08:00",
  "data_cutoff_at": "2026-12-21T00:00:00+08:00",
  "lock_at": "2026-12-21T00:00:00+08:00",
  "is_leader": false,
  "is_cxo": false,
  "is_admin": false,
  "in_roster": true
}
```

`state` / `period_state`：`scheduled / open / locked`（语义相同，`period_state` 与 `/submissions/mine` 保持同名便于统一消费）。当前周期未锁定即 `editable=true`（含 `scheduled` 阶段），同时允许保存草稿与提交；`period_state=scheduled` 时仅用于展示提前填写轻提示，不禁用提交按钮。`is_leader / is_cxo / is_admin` 为当前登录用户角色信号，统一入口据此渲染「我的周计划 / 团队周计划 / 公司周计划」标签及只读视图；`in_roster=false` 表示当前用户不在本周应填名单内或已被排除（可提示「你不在本周应填名单内，提交内容会单列为名单外提交」，不拦截）。

### 7.3 表单详情

`GET /submissions/detail?period_key=2026-W51`

不传 `owner_id` 时返回当前登录用户本人计划。负责人从报告查看成员原文时传 `owner_id`：`GET /submissions/detail?period_key=2026-W51&owner_id=u123`。销售只能看本人；负责人可看本子树；CXO / 运营按数据范围只读。非本人场景 `is_self=false`、`editable=false`，`ai_analysis` 仍为 `null`。本人开放中或当前周期未锁定时 `editable=true`（含当前周期 `scheduled`，允许保存草稿与提交）；非当前 `scheduled` 周期返回 `editable=false` 且 `owner` 可为空。

```json
{
  "period_key": "2026-W51",
  "plan_week_key": "2026-W52",
  "week_start": "2026-12-14",
  "week_end": "2026-12-20",
  "plan_week_start": "2026-12-21",
  "plan_week_end": "2026-12-27",
  "report_date": "2026-12-20",
  "state": "open",
  "period_state": "open",
  "editable": true,
  "template_version": 1,
  "submission": {
    "id": "1f0c...",
    "status": "submitted",
    "version": 4,
    "first_submit_at": "2026-12-18T10:12:00+08:00",
    "submit_at": "2026-12-18T10:12:00+08:00",
    "updated_at": "2026-12-18T10:12:00+08:00",
    "unbilled_amount": "120000.00",
    "overdue_amount": "50000.00",
    "outstanding_amount": "300000.00",
    "received_amount": "280000.00",
    "plan_status": "planned",
    "plan_status_reason": null,
    "no_support_needed": false,
    "values_ext": {}
  },
  "plan_items": [
    {
      "id": "p1",
      "account_id": "acc_001",
      "account_name": "XX 客户",
      "opportunity_id": "006abc",
      "opportunity_name": "XX 项目",
      "entity_type": "opportunity",
      "entity_id": "006abc",
      "entity_name": "XX 项目",
      "action": "与客户采购负责人确认预算与采购周期，敲定下一轮商务谈判时间；预期确认采购预算与决策流程，并约定下一轮商务谈判时间",
      "priority": "high",
      "milestone_date": "2026-12-25",
      "milestone_text": "完成方案确认",
      "values_ext": {}
    }
  ],
  "support_requests": [
    {
      "id": "s1",
      "account_id": "acc_001",
      "account_name": "XX 客户",
      "entity_type": "account",
      "entity_id": "acc_001",
      "entity_name": "XX 客户",
      "difficulty_text": "客户要求提供等保三级材料，内部暂无现成文档",
      "needs_support": true,
      "needs_cross_team": true,
      "support_types": ["technical"],
      "urgency": "high",
      "expect_date": "2026-12-24",
      "extra_note": null,
      "status": "pending",
      "values_ext": {}
    }
  ],
  "ai_analysis": null,
  "is_self": true,
  "owner": {
    "owner_id": "u123",
    "owner_name": "王五",
    "dept_id": "312",
    "dept_name": "华东一组",
    "is_leader": false,
    "state": "submitted",
    "excluded": false
  },
  "schema": {
    "version": 1,
    "modules": [
      {"key": "payment", "title": "本周回款情况", "repeatable": false, "fields": [
        {"key": "received_amount", "label": "已回款金额", "type": "currency", "required": true,
         "semantic_role": "payment_received"}
      ]},
      {"key": "next_plan", "title": "下周工作计划", "repeatable": true, "fields": [
        {"key": "action", "label": "计划动作与预期结果", "type": "textarea", "required": true,
         "semantic_role": "plan_action", "rule": "min_len:10", "rule_level": "warn"},
        {"key": "priority", "label": "工作优先级", "type": "select", "required": false,
         "semantic_role": "plan_priority", "default": "medium",
         "options": [{"value": "high", "label": "高"}, {"value": "medium", "label": "中"}, {"value": "low", "label": "低"}]}
      ]}
    ]
  }
}
```

上例 `schema` 有删节，完整默认模板见 TSD §4。

#### 7.3.1 按 schema 渲染表单

`schema` 是本周期冻结的模板版本（已提交的按提交时的 `template_version`），表单的模块顺序、标题、字段顺序、标签、必填、选项与默认值都以它为准，前端不写死。

- **模块**：按 `modules` 顺序渲染，标题用 `title`。`repeatable=false` 渲染为单组字段；`repeatable=true` 渲染为可增删的行列表，每个模块最多 10 行（`plan_items`、`support_requests` 各自上限 10，超出后端返回 422 `VALIDATION_FAILED`，`fields.plan_items` / `fields.support_requests` 给出提示）。
- **核心字段与自定义字段**：带 `semantic_role` 的是核心字段，值写在提交 / 行的同名结构化属性上（如 `received_amount`、`plan_items[i].action`、`support_requests[i].urgency`），前端可对核心字段做专门交互（如客户 / 商机联动选择）。`key` 不对应结构化属性、且无 `semantic_role` 的是自定义字段，值写入 `values_ext[key]`：非 repeatable 模块写提交级 `values_ext`，`next_plan` 模块写 `plan_items[i].values_ext`，`support` 模块写 `support_requests[i].values_ext`。
- **不在 schema 中的固定字段**：`plan_status`（`planned / no_plan`）、`plan_status_reason`、`no_support_needed` 是提交级状态，前端固定渲染，不受模板控制。
- **不支持的模块**：除 `next_plan`、`support` 外的其他 `repeatable=true` 模块本期后端不存储，前端遇到时跳过不渲染。

| `type` | 组件 | 值格式 |
| --- | --- | --- |
| `currency` | 金额输入（两位小数） | 字符串数字，如 `"120000.00"` |
| `text` / `textarea` | 单行 / 多行文本 | 字符串 |
| `boolean` | 开关 / 勾选 | `true / false` |
| `select` | 单选下拉 | 选项的 `value` 字符串 |
| `multiselect` | 多选 | `value` 字符串数组 |
| `date` | 日期选择 | `YYYY-MM-DD` |
| `crm_reference` | CRM 实体选择（实体类型见 `ref`） | 核心字段写 `account_id/account_name`、`opportunity_id/opportunity_name`；自定义字段写实体 id 字符串或 `{id, name}` 对象 |

- **选项**：`options` 统一为 `[{"value": "...", "label": "..."}]`，下拉展示 `label`，提交与回显用 `value`；只读详情里用当前 `schema` 把 `value` 映射回 `label` 展示，映射不到时原样展示 `value`。核心字段 `priority`、`urgency`、`support_types` 也按 schema 的 options 渲染，不在前端写死枚举。
- **默认值**：新建行时按字段 `default` 预填（如 `priority`、`urgency` 默认 `medium`，`needs_support` 默认 `true`）；回显已有数据时不覆盖。
- **必填**：`required=true` 时在提交前提示；草稿不校验必填。后端提交校验同样按 schema 执行，422 `detail.fields` 的键：核心字段用结构化路径（如 `plan_items[0].action`），自定义字段为 `values_ext.{key}`、`plan_items[i].values_ext.{key}`、`support_requests[i].values_ext.{key}`，前端按键定位到对应行与字段。
- **规则**：`rule` 目前只有 `min_len:N`；`rule_level=warn`（默认）只做输入提示、不阻止提交。后端当前不校验 `rule`。

`ai_analysis` 说明：本期固定为 `null`，前端不展示 AI 区块、不轮询。后续开启 AI 评估后，`status` 取 `pending / success / failed`。

查看他人计划时额外约定：`is_self=false`，`editable=false`；页面只读展示原文。无权查看返回 403 `NO_PERMISSION`。

### 7.4 保存草稿

`POST /submissions`（新建）或 `PUT /submissions/{id}`（更新）

```json
{
  "period_key": "2026-W51",
  "version": 3,
  "unbilled_amount": "120000.00",
  "overdue_amount": "50000.00",
  "outstanding_amount": "300000.00",
  "received_amount": "280000.00",
  "plan_status": "planned",
  "plan_status_reason": null,
  "plan_items": [
    {"id": "p1", "account_id": "acc_001", "account_name": "XX 客户",
     "opportunity_id": "006abc", "opportunity_name": "XX 项目",
     "action": "...（计划动作与预期结果合并填写）...", "priority": "high", "milestone_date": "2026-12-25", "milestone_text": "完成方案确认",
     "values_ext": {}}
  ],
  "no_support_needed": false,
  "support_requests": [
    {"id": "s1", "account_id": "acc_001", "account_name": "XX 客户",
     "opportunity_id": null, "opportunity_name": null,
     "difficulty_text": "...", "needs_support": true, "needs_cross_team": true,
     "support_types": ["technical"], "urgency": "high",
     "expect_date": "2026-12-24", "extra_note": null, "values_ext": {}}
  ],
  "values_ext": {}
}
```

- 开放中或当前周期未锁定即可保存 / 更新草稿（含当前周期 `period_state=scheduled`）；非当前 `scheduled` 周期写入返回 409 `PERIOD_NOT_OPEN`。
- 草稿允许不完整（金额可为空、计划可为空列表）；金额填了就必须是非负数字。
- 支持需求带 `id` 原地更新，不带 `id` 新增，未带回的条目会被删除。
- `PUT /submissions/{id}` 必须回传最近一次读到的 `version` 用于乐观锁；`POST /submissions` 新建草稿时可不带 `version`。
- `POST /submissions` 同一周期已有草稿时幂等返回已有草稿，不覆盖；`PUT /submissions/{id}` 仅 `draft` 状态可用，已提交后返回 `ALREADY_SUBMITTED`（前端只展示「更新提交」）。

### 7.5 提交

`POST /submissions/{id}/submit`，请求体同草稿 + `version`；`draft` 状态为首次提交，`submitted` 状态为更新提交（保持已提交，`first_submit_at` 不变、`submit_at` 更新）。开放中或当前周期未锁定均可直接提交与更新提交（含当前周期 `scheduled` 阶段）；非当前 `scheduled` 周期返回 `PERIOD_NOT_OPEN`。

```json
{"status": "submitted", "version": 4, "first_submit_at": "2026-12-18T10:12:00+08:00", "submit_at": "2026-12-18T10:12:00+08:00"}
```

错误：

| HTTP | code | 前端处理 |
| --- | --- | --- |
| 409 | `PERIOD_NOT_OPEN` | 对非当前周期的未来 `scheduled` 周期写入时返回：提示「该周期尚未开放」并切为只读 |
| 409 | `PERIOD_LOCKED` | 切换只读态，提示「本期已锁定，内容只读」 |
| 409 | `VERSION_CONFLICT` | 提示「内容已在其他窗口更新」，提供「重新加载」 |
| 409 | `ALREADY_SUBMITTED` | `PUT /submissions/{id}` 在已提交后返回；提示改用「更新提交」并刷新详情 |
| 422 | `VALIDATION_FAILED` | `detail.fields` 定位到具体字段并高亮（如金额为负：`金额不能为负`） |

提交成功响应不含 `warnings`。填写与报告入口只依赖登录态，不返回 `TOKEN_*`。

### 7.6 报告

`GET /reports?period_key=2026-W51&scope_type=leader&scope_id=312&report_type=formal`（`preview` 时传 `report_type=preview`，仅负责人）

```json
{
  "period_key": "2026-W51",
  "scope_type": "leader",
  "scope_id": "312",
  "report_type": "formal",
  "report_key": "weekly_plan_leader",
  "markdown": "## 填写情况\n...",
  "metric_json": {
    "expected": 15,
    "submitted": 12,
    "missing": 3,
    "missing_with_account": 2,
    "missing_without_account": 1,
    "extra_submitted": 0,
    "extra_submitted_owners": [],
    "submitted_owners": [{"owner_id": "u123", "owner_name": "王五", "dept_id": "312", "dept_name": "华东一组", "submit_at": "2026-12-18T10:12:00+08:00"}],
    "missing_owner_rows": [{"owner_id": "u456", "owner_name": "赵六", "dept_id": "312", "dept_name": "华东一组", "state": "missing", "has_account": true}],
    "received_sum": "1280000.00",
    "unbilled_sum": "360000.00",
    "outstanding_sum": "900000.00",
    "overdue_sum": "150000.00",
    "received_by_owner": [{"owner_id": "u123", "owner_name": "王五", "received_amount": "280000.00"}],
    "balances_by_owner": [{"owner_id": "u123", "owner_name": "王五", "unbilled_amount": "120000.00", "outstanding_amount": "300000.00", "overdue_amount": "50000.00", "note": "各成员自填，未去重"}],
    "balances_by_team": [{"dept_id": "312", "dept_name": "华东一组", "submitted": 12, "expected": 15, "missing": 3, "received_sum": "1280000.00", "unbilled_sum": "360000.00", "outstanding_sum": "900000.00", "overdue_sum": "150000.00", "balances": []}],
    "amount_traces": [],
    "support_by_type": {"technical": 1},
    "support_requests": [],
    "members": [
      {
        "owner_id": "u123",
        "owner_name": "王五",
        "dept_id": "312",
        "dept_name": "华东一组",
        "received_amount": "280000.00",
        "unbilled_amount": "120000.00",
        "outstanding_amount": "300000.00",
        "overdue_amount": "50000.00",
        "plan_status": "planned",
        "plan_status_reason": null,
        "no_support_needed": false,
        "submission_id": "1f0c...",
        "version": 4,
        "submit_at": "2026-12-18T10:12:00+08:00",
        "plan_items": [],
        "support_requests": []
      }
    ]
  },
  "team_ai_analysis": null,
  "member_ai_summaries": [
    {"owner_id": "u123", "owner_name": "王五", "summary": "下周推进方案确认，并请求产品支持。", "status": "success", "disclaimer": "AI 生成，仅供参考"}
  ],
  "data_cutoff_at": "2026-12-21T00:00:00+08:00",
  "plan_week_key": "2026-W52",
  "week_start": "2026-12-14",
  "week_end": "2026-12-20",
  "plan_week_start": "2026-12-21",
  "plan_week_end": "2026-12-27",
  "first_published_at": "2026-12-21T00:35:00+08:00",
  "support_requests": [
    {"id": "s1", "owner_name": "王五", "entity_name": "XX 客户", "difficulty_text": "...",
     "needs_support": true, "support_types": ["technical"], "urgency": "high", "expect_date": "2026-12-24",
     "needs_cross_team": true, "status": "pending", "extra_note": null, "values_ext": {}}
  ],
  "missing_owners": [
    {"owner_id": "u456", "owner_name": "赵六", "state": "missing", "has_account": true},
    {"owner_id": "FS0789", "owner_name": "孙七", "state": "missing", "has_account": false}
  ],
  "status": "published"
}
```

CXO 组织报告示例：`GET /reports?period_key=2026-W51&scope_type=cxo&scope_id=root&report_type=formal`（纯团队粒度，所有个人明细字段均为空数组 `[]`）：

```json
{
  "period_key": "2026-W51",
  "scope_type": "cxo",
  "scope_id": "root",
  "report_type": "formal",
  "report_key": "weekly_plan_cxo",
  "markdown": "## 填写情况\n...",
  "metric_json": {
    "expected": 30,
    "submitted": 25,
    "missing": 5,
    "missing_with_account": 4,
    "missing_without_account": 1,
    "extra_submitted": 1,
    "extra_submitted_owners": [],
    "submitted_owners": [],
    "missing_owner_rows": [],
    "received_sum": "2580000.00",
    "unbilled_sum": "720000.00",
    "outstanding_sum": "1850000.00",
    "overdue_sum": "290000.00",
    "plan_item_count": 68,
    "high_priority_plan_count": 21,
    "no_commitment_count": 2,
    "no_commitment_by_reason": {"no_opportunity": 1, "leave": 1},
    "received_by_owner": [],
    "balances_by_owner": [],
    "balances_by_team": [
      {
        "dept_id": "312",
        "dept_name": "华东一组",
        "expected": 15,
        "submitted": 12,
        "missing": 3,
        "missing_with_account": 2,
        "missing_without_account": 1,
        "extra_submitted": 0,
        "received_sum": "1280000.00",
        "unbilled_sum": "360000.00",
        "outstanding_sum": "900000.00",
        "overdue_sum": "150000.00",
        "plan_item_count": 32,
        "high_priority_plan_count": 10,
        "no_commitment_count": 1,
        "cross_team_support_count": 2,
        "balances": []
      }
    ],
    "amount_traces": [],
    "support_by_type": {"technical": 1},
    "support_requests": [
      {
        "id": "s1",
        "dept_id": "312",
        "dept_name": "华东一组",
        "entity_name": "XX 客户",
        "difficulty_text": "...",
        "needs_support": true,
        "needs_cross_team": true,
        "support_types": ["technical"],
        "urgency": "high",
        "expect_date": "2026-12-24",
        "status": "pending",
        "extra_note": null,
        "values_ext": {}
      }
    ],
    "members": [],
    "missing_owners": [
      {
        "dept_id": "312",
        "dept_name": "华东一组",
        "missing_count": 3,
        "missing_with_account": 2,
        "missing_without_account": 1,
        "owners": []
      }
    ]
  },
  "team_ai_analysis": null,
  "member_ai_summaries": [],
  "support_requests": [
    {"id": "s1", "dept_id": "312", "dept_name": "华东一组", "entity_name": "XX 客户", "difficulty_text": "...",
     "needs_support": true, "needs_cross_team": true, "support_types": ["technical"], "urgency": "high",
     "expect_date": "2026-12-24", "status": "pending", "extra_note": null, "values_ext": {}}
  ],
  "missing_owners": [
    {"dept_id": "312", "dept_name": "华东一组", "missing_count": 3, "missing_with_account": 2, "missing_without_account": 1, "owners": []}
  ],
  "status": "published"
}
```

- `status = processing`：展示骨架屏与「报告生成中」，按固定短间隔轮询直到 `published / failed`，仅此时保留手动刷新按钮；`published` 后页面只读快照，不刷新、不重算。
- 报告页分开渲染结构化区块与 Markdown 报告：结构化区块使用 `metric_json`、`support_requests`、`missing_owners`、`member_ai_summaries` 等字段；Markdown 报告直接渲染接口 `markdown` 作为报告格式，并提供下载当前快照 `.md` 文件的能力。
- `status = failed`：展示「报告生成失败，稍后重试」空态；接口返回 502 + `detail.code = REPORT_FAILED`，不展示旧快照。
- 报告只有发布快照：不返回 `latest_markdown / latest_metric_json / latest_team_ai_analysis / latest_member_ai_summaries / latest_at / delta`。本期 `team_ai_analysis` 为 `null`。
- `metric_json` 只含：`expected / submitted / missing / missing_with_account / missing_without_account / extra_submitted / extra_submitted_owners / submitted_owners / missing_owner_rows / missing_owners`、`received_sum / unbilled_sum / outstanding_sum / overdue_sum / received_by_owner / balances_by_owner / balances_by_team / amount_traces / data_origin_note`、`plan_item_count / high_priority_plan_count / no_commitment_count / no_commitment_by_reason`、`support_by_type / support_requests`、`members`、`scope / period_key / report_type`。四项回款金额统一按「成员 → 部门 → 公司」直接加和汇总（未按客户去重）；接口金额字段仍以「元」字符串返回，Markdown 报告正文中统一以**万元**（千分位、两位小数）展示，CXO 公司总览另附「公司总计精确值（元）」行保留原始精确值。及时率、完整度、覆盖率、逾期率、环比、需求链、高层决策等字段已移除，前端不要依赖。
- `support_requests` / `missing_owners` 为结构化明细，供报告页渲染只读列表与未填情况，不依赖解析 markdown；`scope_type=cxo` 时 `missing_owners` 仅返回团队级人数统计 `[{dept_id, dept_name, missing_count, missing_with_account, missing_without_account, owners: []}]`（不展开个人名单）。
- **名单外提交单列**：`extra_submitted` 为不在应填名单内但自行提交的人数，不计入应填 / 已填；负责人报告在 `extra_submitted_owners` 返回人员名单并在 `members[].in_roster=false` 加「名单外」标识；CXO 报告仅展示人数（`extra_submitted_owners=[]`）与 `balances_by_team[].extra_submitted`，`dept_id=''` 的团队为「未归属部门」（仅 CXO 版出现）。
- **未填分两组展示**：`has_account=true` 为「有账号未填」（已收到提醒，负责人可跟进）；`has_account=false` 为「未开通系统账号」（收不到推送与提醒，需先开通账号，此时 `owner_id` 为 CRM 用户 ID，不可点进计划详情）。人数取 `missing_with_account / missing_without_account`（CXO 报告仅按团队展示人数，不列个人）。
- **CXO 报告全程收敛到团队粒度**：`scope_type=cxo` 时，只展示组织与各团队汇总，不下钻到销售个人：
  - `submitted_owners / extra_submitted_owners / missing_owner_rows / received_by_owner / balances_by_owner / amount_traces / members` 均返回空数组 `[]`；
  - `missing_owners[].owners` 与 `balances_by_team[].balances` 均返回空数组 `[]`，`balances_by_team[]` 含 `expected / submitted / missing / missing_with_account / missing_without_account / extra_submitted / received_sum / unbilled_sum / outstanding_sum / overdue_sum / plan_item_count / high_priority_plan_count / no_commitment_count / cross_team_support_count`（按已回款降序，未归属部门置底），顶层四项金额与计划统计均由各团队汇总得出；
  - `support_requests` 仅包含 `needs_cross_team=true` 的跨团队诉求，且移除 `owner_id / owner_name`，仅按 `dept_id / dept_name` 归属到部门；
  - 负责人报告（`scope_type=leader`）照常返回全部成员级明细及部门四项金额合计。
- `metric_json.members` 为已提交成员明细（回款、计划事项、支持需求、版本与提交时间），**仅负责人报告返回**，用于渲染成员行；摘要用 `member_ai_summaries[].owner_id` 关联。成员 `support_requests[]` 返回 `expect_date / extra_note / values_ext`，`plan_items[]` 返回 `values_ext`，与表单详情口径一致；顶层 `support_requests[]` 同样返回 `expect_date / extra_note / values_ext`。负责人报告的 `metric_json` 还含 `amount_traces`（每人 `owner_id / owner_name / submission_version / first_submit_at / submit_at`）与 `balances_by_owner` / `received_by_owner` 对应，用于展示「销售填报」来源与版本；不含补录字段。
- 报告详情顶层返回周期范围 `plan_week_key / week_start / week_end / plan_week_start / plan_week_end`，与 `period_key / data_cutoff_at` 一起用于报告页头部展示数据周与计划周；Markdown 首部同步输出「数据周：{period_key}（{week_start} 至 {week_end}） | 计划周：{plan_week_key}（{plan_week_start} 至 {plan_week_end}） | 数据截止：{report_date}」。
- 本期 `team_ai_analysis` 为 `null`。负责人版 `member_ai_summaries` 为已提交成员摘要列表（`owner_id / owner_name / summary / status / disclaimer`）；`status` 为 `success` 或 `fallback`，两者都展示 `summary`。CXO 版为空数组。草稿不生成摘要。读接口不重新调模型。
- 报告不存在（未生成）返回 404 `REPORT_NOT_READY`，页面显示空态而不是报错。
- 报告页调用时优先使用 URL 中的 `report_type / scope_type / scope_id`（推送链接与报告列表均会传入）；缺失时负责人默认主部门、CXO 为 root；若用户有多个授权范围，页面顶部提供范围选择器后重新请求。
- `report_type=preview` 时返回 `is_preview: true`、`preview_generated_at`、快照内 `expected / submitted / missing` 与 `missing_owners`（不查询实时状态）、快照内 `team_ai_analysis` 与 `member_ai_summaries`。`report_key` 为 `weekly_plan_leader_preview`。`preview` 仅本部门负责人可读，管理员与 CXO 请求返回 403（CXO 兼任该部门负责人时按负责人身份可读）。

### 7.7 实体选择器

`GET /entities/search?keyword=XX&type=opportunity&account_id=acc_001`

```json
{
  "items": [
    {"entity_type": "opportunity", "entity_id": "006abc", "entity_name": "XX 项目",
     "account_id": "acc_001", "account_name": "XX 客户",
     "amount": "1200000.00", "expected_close_date": "2026-12-30", "stage": "需求确认"}
  ]
}
```

`type` 取 `account / opportunity`。选商机前应先选客户，并用 `account_id` 过滤该客户下的商机。商机结果带回 `account_id` / `account_name`，前端可回填客户。`amount` / `expected_close_date` / `stage` 用于前端「优先级与临期 / 高金额不匹配」等轻提示，缺失时该提示不显示。

### 7.8 支持需求与未填名单（只读）

| 方法 | 路径 | 请求 |
| --- | --- | --- |
| GET | `/support-requests?period_key=&dept_id=` | 支持需求只读明细（含 `id`、提出人、客户、困难描述、类型、紧急度、期望时间、`status`）；只含已提交且未被排除成员的需求，草稿中的需求不出现；CXO 兼任负责人时本部门需求全量可见 |
| GET | `/periods/{period_key}/missing-owners?dept_id=` | 未填名单（`owner_id / owner_name / state / has_account`，另返回 `without_account_count`） |

说明：报告页首屏直接使用 `/reports` 内嵌的 `support_requests` / `missing_owners`；其中 **CXO 报告页仅使用 `/reports` 返回的团队级 `missing_owners` 和部门级 `support_requests`，不要调用本节个人明细接口**。本期已移除 `/support-requests/{id}/accept|process|resolve|dispatch`、`/support-requests/similar`、`/submissions/{id}/notes`、`/link/{token}`，前端不要调用。

### 7.9 团队周计划 / 公司周计划报告列表

`GET /reports/mine?page=1&page_size=10&scope_type=leader`（`scope_type` 可选，取 `leader / cxo`；「团队周计划」标签传 `leader`，「公司周计划」标签传 `cxo`，不传则返回当前用户全部有权限报告；非法值返回 422 `VALIDATION_FAILED`）

返回当前登录用户有权限查看的报告（负责人范围为其授权部门，CXO 为公司级），按周期倒序：

```json
{
  "total": 3,
  "items": [
    {
      "period_key": "2026-W51",
      "plan_week_key": "2026-W52",
      "week_start": "2026-12-14",
      "week_end": "2026-12-20",
      "plan_week_start": "2026-12-21",
      "plan_week_end": "2026-12-27",
      "report_type": "formal",
      "scope_type": "leader",
      "scope_id": "312",
      "scope_name": "华东一组",
      "title": "2026-W51 团队周报",
      "status": "published",
      "is_preview": false,
      "generated_at": "2026-12-21T00:35:00+08:00",
      "first_published_at": "2026-12-21T00:35:00+08:00",
      "data_cutoff_at": "2026-12-21T00:00:00+08:00"
    }
  ]
}
```

- 只返回当前用户有权限的报告；销售调用返回空列表或 403；CXO 列表不包含 `preview`，CXO 兼任部门负责人时，其负责部门的条目按负责人规则返回。
- `scope_type` 在分页前过滤，`total` 为过滤后的总数；统一入口「团队周计划 / 公司周计划」标签分别传 `scope_type=leader` / `scope_type=cxo`，避免混合展示。
- 列表项返回 `plan_week_key / week_start / week_end / plan_week_start / plan_week_end`，用于按「数据周 → 计划周」展示周期范围（与 §4 列表一致）。
- **一周每个部门一份报告**：同一 `(period_key, scope_type, scope_id)` 只返回一条——`formal.status=published` 时返回正式版，否则存在 `preview` 时返回 preview；无 preview 时返回正式版（`processing / failed`）。列表项里的 `report_type` 即当前应展示版本。
- 点击项跳转 `/v2/weekly-plan/reports/{period_key}?report_type={report_type}&scope_type={scope_type}&scope_id={scope_id}`，详情接口按 §7.6 请求。
- 同一负责人管理多个部门时，列表按各部门范围（`scope_id`）各返回一条周报告，不自动合并。

## 8. 枚举与字典

| 枚举 | 取值 | 文案 |
| --- | --- | --- |
| 周期状态 `state` | `scheduled / open / locked` | 未开始 / 填写中 / 已锁定 |
| 个人状态 | `pending / draft / submitted / missing` | 待填写 / 草稿 / 已提交 / 未填写 |
| 计划状态 `plan_status` | `planned / no_commitment` | 已填写计划 / 本周暂无可承诺计划 |
| 计划状态原因 | `no_opportunity / leave / role_change / other` | 无可用商机 / 休假 / 岗位调整 / 其他 |
| 支持需求状态 | `pending / not_required` | 已提交 / 仅记录（本期无处理流转） |
| 优先级 / 紧急度 | `high / medium / low` | 高 / 中 / 低 |
| 支持类型 | `product / technical / business / management / resource / other` | 产品 / 技术 / 商务 / 管理层介入 / 资源协调 / 其他 |
| 计划质量维度 | `goal_clarity / action_specificity / result_verifiability / time_reasonableness / opportunity_match / continuity / priority_reasonableness` | 目标明确性 / 动作具体性 / 结果可验证性 / 时间合理性 / 商机匹配性 / 连续性 / 优先级合理性 |
| AI 结论类型 / 充分度 | `fact / inference / suggestion`；`data_backed / partial / insufficient` | 确定事实 / AI 推断 / 建议；有依据 / 待核实 / 暂无足够信息 |

个人状态说明：本期不提供管理员补录，无 `supplemented` 状态；窗口内迟交仅在 `lock_at` 晚于 00:00 时存在（首次提交在 `[00:00, lock_at)`），仍为 `submitted`，由 `first_submit_at` 与数据截止时点派生，列表可加「迟交」小标签；默认 `lock_at=00:00` 无窗口内迟交；更新提交只更新 `submit_at`，不改变 `first_submit_at` 与迟交判定。

## 9. 金额与数字展示规范

1. 接口传字符串，前端不转 float 计算，只做格式化展示。
2. 列表与详情：千分位 + 两位小数；超过 1 亿用「亿」，报表页沿用现有报告数字格式。
3. 四项金额的部门 / 公司合计由后端按「成员 → 部门 → 公司」逐级加和返回（`received_sum / unbilled_sum / outstanding_sum / overdue_sum` 及 `balances_by_team[]`），前端直接展示接口返回值，不在前端重复求和；**禁止跨字段相加**（不得将未开票、未回款、逾期相加得到「总缺口」）。
4. 未提交的成员在负责人报告中显示「—」或「未提交」，不显示 0。

## 10. 权限与错误

- 工作台导航只有一个「周计划」入口，进入后按角色展示「我的周计划 / 团队周计划 / 公司周计划」三类视图：普通销售仅见「我的周计划」；团队负责人可见「我的周计划」与「团队周计划」；CXO 可见「公司周计划」（兼任负责人或需本人填写时再显示对应标签）。
- 「我的周计划」列表与默认详情只返回本人数据，前端不做用户切换；从报告带 `owner_id` 进入成员计划详情时，按数据范围只读查看他人原文。本期计划详情不展示 AI 评估；负责人报告展示成员计划/支持摘要，CXO 报告不展示成员摘要。
- 团队周计划 / 公司周计划报告列表仅负责人 / CXO / 管理员（仅只读正式版）可访问，只展示当前用户授权范围内的报告；普通销售无团队/公司报告标签；同一负责人多部门时列表展示各部门独立报告。
- 运营 / 管理员只读查看所有人填写的计划复用现有提交列表 / 详情接口，由当前用户角色与数据范围决定返回范围，不新增管理端接口；不在本期销售端页面内；不提供补录与运营配置前端。
- 报告页按 `scope_id` 请求；无权限返回 403 `NO_PERMISSION`，展示「无权查看该范围」。
- 卡片与提醒链接不带 token。未登录先走现有登录；登录后按当前用户打开本人计划或有权限的报告。越权范围返回 403 `NO_PERMISSION`。

## 11. 自测清单

1. 无提交时进入列表看到空态与本周入口；有历史后按周期倒序、当前周期置顶。
2. 表单初始四个金额为空，全填 0 可提交。
3. 逾期款大于未回款不提示、不拦截，正常提交；金额填负数提交返回 422 并定位到该字段。
4. 计划为 0 条且未勾「暂无可承诺」时提交被拦截。
5. 勾「暂无困难」后模块折叠，报告中显示「已确认无需求」。
6. 锁定后进入详情整页只读，没有任何编辑或补充说明入口。
7. 列表与详情不出现锁定后补充说明（notes / `note_count`）相关字段与入口；支持需求条目内的「补充说明」(`extra_note`) 字段仍在锁定前随表单编辑。
8. 报告页显示数据截止与发布两个时间；没有「最新状态」切换，锁定后再打开内容不变。
9. 报告页四项回款金额均展示后端逐级汇总数：负责人报告展示部门四项合计（`received_sum / unbilled_sum / outstanding_sum / overdue_sum`）及成员明细；CXO 报告展示公司四项合计及各部门四项合计（`balances_by_team`），且无跨字段相加的总缺口。
10. 并发提交时提示版本冲突并可重新加载。
11. 填写计划动作与预期结果过短、节点越界、实体未关联时出现前端轻量提示且不拦截提交。
12. 支持需求不出现跨周延续确认，请求体不带 `continues_request_id`。
13. 报告页支持需求只读展示，没有受理 / 处理 / 转任务按钮。
14. 从卡片进入 `/v2/weekly-plan/{period_key}`：未登录先登录，登录后打开本人该周期计划；链接不带 token。
15. 本人计划详情页不展示 AI 评估；提交后 `ai_analysis` 为 `null`。
16. 列表对窗口内迟交显示「迟交」标签；本期无「补录」状态与筛选。
17. 已提交后只显示「更新提交」；更新提交后仍为已提交、`first_submit_at` 不变，列表「迟交」标签不因更新提交而改变。
18. 详情页可查看提交版本历史（金额、状态、提交时间与快照摘要），旧版本只读。
19. 报告 `failed` 状态展示「报告生成失败」空态；`published` 后不提供重建入口；CXO 报告的 `missing_owners` 按团队分组只展示未填人数（不含个人姓名）。
20. 收到周日 preview 推送进入报告页：顶部显示预览版标识与生成时间、快照内填写人数与未填名单；页面无刷新 / 催办按钮，不发起实时填写查询；不出现正式发布/快照切换；不展示团队 AI 评估。负责人 preview 展示已提交成员的计划/支持摘要，并可进入成员计划详情。
21. 周日 preview 推送时销售与 CXO 收不到；CXO 打开 preview 链接返回无权限。
22. 收到周一正式版推送进入报告页：展示正式版报告头与数据截止 / 发布时间；今日重点卡片中不出现报告入口；不展示团队 AI 评估。负责人正式版展示成员摘要；CXO 正式版不展示成员摘要。
23. 工作台导航只有一个「周计划」入口；普通销售进入仅显示「我的周计划」，点击行进入计划详情；当前周期未锁定即可提前进入表单保存草稿、提交与更新提交（`scheduled` 阶段提交时给非阻塞轻提示，不禁用按钮），锁定后只读；当前周期 `scheduled` 时列表包含可填行，不出现下一周期预告。
24. 销售个人详情不展示 AI 评估；负责人报告成员明细展示计划/支持摘要（含「AI 生成，仅供参考」），点击进入 `/v2/weekly-plan/{period_key}?owner_id=` 只读查看该成员计划原文；草稿成员无摘要；CXO 版不展示成员摘要。摘要失败时仍展示回退摘要，报告可打开。
25. 团队负责人从统一入口「周计划」的「团队周计划」标签进入报告列表，CXO 从「公司周计划」标签进入组织报告列表：一周每个部门一份报告，同一周期同一部门只展示一条——有已发布正式版展示正式版，否则展示 preview 版；多部门负责人按部门各一条且不合并；点击进入详情后按 URL 的 `report_type / scope_type / scope_id` 打开对应报告；推送链接同样携带这三个参数。
25.1 报告详情中结构化区块与 Markdown 报告分开渲染：默认展示结构化区块，「报告格式（Markdown）」独立区域/标签渲染接口 `markdown` 原文；点击「下载报告」下载当前快照 `.md` 文件，内容与接口 `markdown` 一致。
26. 报告 `processing` 状态按短间隔轮询并在进入 `published / failed` 后停止；仅 `processing` 时保留手动刷新按钮，终态（`published / failed`）移除刷新按钮；`failed` 展示失败空态且不阻塞其他内容。详情页不轮询 AI。
27. 团队负责人登录后只看到工作台一个「周计划」入口，进入后默认显示「团队周计划」，可切换到「我的周计划」填写 / 提交本人计划；CXO 登录后默认显示「公司周计划」；工作台不再单独出现「周度报告」入口。
28. 计划事项可不选客户和商机；只填商机不选客户时提交被拦截；先选客户再选该客户下商机可通过。
29. 支持需求勾选「需要跨团队支持」后出现在 CXO 报告；未勾选的团队内支持只出现在负责人报告。
30. 报告推送链接打开 `/v2/weekly-plan/reports/{period_key}?report_type=&scope_type=&scope_id=`，按参数展示对应报告。
31. 负责人从报告打开成员计划详情：页面只读，返回后回到原报告范围；销售打开他人 `owner_id` 返回无权限。
32. 报告填写情况只展示应填 / 已填 / 未填人数（负责人版附个人名单，CXO 版仅展示按团队分组的人数、不列个人姓名），不出现及时率、完整度、经营指标或「需要高层决策」区。
33. 负责人报告与未填名单中，未填分「有账号未填」「未开通系统账号」两组展示人数与名单，未开通账号的人不可点进计划详情；CXO 报告仅按团队展示有账号未填 / 未开通账号人数，不展示个人名单。
34. 不在应填名单内的登录用户锁定前进入填写页可正常填写提交，页面提示其不在名单内；负责人报告在「名单外提交」展示名单，CXO 报告仅展示名单外提交人数与各团队 `extra_submitted`，均不改变应填 / 已填人数。
35. 周计划列表当前周期置顶并高亮：卡片同时展示数据周（`week_start ~ week_end`）与计划周（`plan_week_start ~ plan_week_end`），当前周期显示「↓ 填写下周计划」，历史周期用 `→` 连接；跨年范围显示完整年份；前端不把 `week_start / week_end` 当作计划周，也不写死开窗 / 截止 / 锁定时间。
36. CXO 报告全程保持团队粒度：结构化区块与 Markdown 均不出现任何销售个人姓名、个人计划明细、个人回款明细或「查看计划详情」下钻链接；跨团队支持需求只展示所属部门（`dept_name`），「各团队对比」展示各部门填写人数与四项金额合计。
