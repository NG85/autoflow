# TSD：销售周计划填报与周度经营报告

| 要素 | 内容 |
| --- | --- |
| 日期 | 2026-12-17 |
| 状态 | Design（2026-12-18 评审修订；2026-12-21 对齐成员摘要、无 token 链接、成员计划详情与上线前契约；2026-12-21 范围收敛：去 token / 补充说明 / 支持需求处理与需求链 / 报告最新状态，报告指标瘦身） |
| 关联服务 | `backend`、`frontend` |
| 关联 FSD | `fsd/2026-12-17-sales-weekly-plan.md` |
| 关联前端对接 | `tsd/2026-12-18-sales-weekly-plan-frontend.md` |
| 外部依赖 | 回款全手填无数据源依赖；报告推送依赖现有 notification 场景/投递链路；负责人接收人解析依赖 `user_department_relation.is_leader=true`（部门范围/名称取自 `department_mirror`）；CXO 接收人复用现有 `company_today_highlights.resolve_company_highlight_recipients`；周计划计划项/支持需求的自动抽取任务不在本期范围，后续在 Aldebaran 服务开发；上期评估结果只读，未接入时相关分析维度关闭 |

## 1. 目标与用户可见行为

新增「周计划」能力：销售按周期填写回款、下周计划与支持需求。本期提交后不生成 AI 评估；负责人报告生成成员计划/支持摘要。周五开窗，开窗至锁定期间个人「今日重点」卡片携带表单链接；周六系统自动向未提交销售发送填写提醒；周日下午生成 preview 版负责人报告并单独推送（固定快照，不做实时查询、不提供刷新）；周一 00:00 锁定后生成正式版负责人 / CXO 报告，周一上午单独推送（不随今日重点卡片）；支持需求本期只记录并进入报告清单，受理 / 转任务等处理后续由 Aldebaran 抽取后接入。上周计划的完成状态由系统定时任务评估，不出现在填写页。

可见行为：

- **填写入口与报告推送分离**：填写入口只作为「今日重点」卡片区块，在开窗至锁定期间卡片被推送或用户查看工作台时实时露出（无今日重点时开窗后 24 小时内的推送全员强制推送，之后仅对未提交者强制推送，默认对应周五与周六、周日；锁定后不再露出；当天推送才补建周期与名单，补推历史日期只读已有数据）；**preview / 正式报告单独推送**（周日 preview 仅负责人；周一上午正式版负责人 + CXO），走现有 notification 链路，不放进今日重点卡片；周六系统自动向未提交应填人（含团队负责人本人）发送填写提醒 IM（含填写链接 `/v2/weekly-plan/{period_key}`）。报告也可从工作台统一「周计划」入口的「团队周计划 / 公司周计划」标签进入。
- 表单打开即带出草稿与周期状态；回款四数需本人手填；草稿与提交分开；锁定后整张表单只读（不提供补充说明）。
- 报告分负责人版（填写情况 + 回款 + 支持需求清单 + 成员计划）与 CXO 版（本期简化版：团队填写情况 + 回款 + 跨团队支持需求清单）。
- 报告分 `preview` 与 `formal` 两种形态：`preview` 仅负责人、周日生成（固定快照、不刷新、不做实时查询）并单独推送；`formal` 周一锁定后基于锁定数据生成，负责人版与 CXO 版各自发布；发布后读取只返回发布快照，不实时重算、无「最新状态」与 delta。
- **本期不做 AI 评估**：`SALES_WEEKLY_PLAN_AI_ENABLED` 默认关闭。提交不入队个人 AI，详情 `ai_analysis` 返回 `null`；报告不调用团队 AI，`team_ai_analysis` 为 `null`。
- **负责人报告成员摘要**：`SALES_WEEKLY_PLAN_MEMBER_SUMMARY_ENABLED` 默认开启。preview / 正式报告生成时，按已提交成员的计划与支持需求原文生成摘要，写入 `member_ai_json`；只复述不评估。失败回退规则摘要。CXO 版 `member_ai_summaries` 为空。读报告不重新调模型。
- **本期运营边界**：不提供管理员补录接口与运营配置页面；运营可只读查看所有人填写的计划；模板与节奏配置先人工后台维护，如确需补录使用内部修复脚本（dry-run + 审计日志）。

## 2. 设计决策

| # | Decision |
| --- | --- |
| D1 | **归属**：采集、周期、卡片区块、报告全部落在 autoflow；不新增对 Aldebaran 的强依赖，AI 分析与报告生成复用本仓既有 LLM 调用链（同 `crm_weekly_followup_service` 的用法）。 |
| D2 | **单库无 `tenant_id`**：与 `crm_todo_items` 同策略，租户隔离由部署承载；租户差异只走模板与 `crm_weekly_plan_config`（节奏、报告区块、AI 配置）。 |
| D3 | **调度**：Celery beat 只注册一个 5 分钟 tick（`SALES_WEEKLY_PLAN_TICK_CRON`），由 tick 扫 `crm_weekly_plan_period` 的 `open_at / preview_report_at / preview_push_at / remind_at / lock_at / report_at / report_push_at` 触发动作，并补跑 24h 内失败的 AI 任务；不按租户注册 cron，时间点变更只改 `crm_weekly_plan_config`。默认 `remind_at = 周六 09:00`、`preview_report_at = 周日 14:00`、`preview_push_at = 周日 15:00`、`lock_at = 周一 00:00`、`report_at = 周一 00:30`、`report_push_at = 周一 09:00`；`lock_at` 须早于卡片前置数据生成 / proposal 抽取 / 卡片推送任务中最早者。 |
| D4 | **表单即 schema**：`crm_weekly_plan_template.schema_json` 只描述表单，不承担存储；回款四数落结构化列，扩展字段落 `values_ext_json`。 |
| D5 | **回款全手填**：四个金额由销售填写，系统不预填、不与 CRM / 财务数据交叉，独立存储（不写回 CRM）；不提供 provider 抽象，报告统一标注「销售填报」。 |
| D6 | **汇总按 `agg_tag` 白名单**：`summable / snapshot / subset_of`，汇总函数遇到未知标签直接抛错，防止新字段被静默求和。 |
| D7 | **草稿与提交分离**：`draft` 不算已填；提交乐观锁 `version`；锁定后整张表单只读（含任何说明，本期去掉补充说明）；本期不提供管理员补录产品能力。 |
| D8 | **模板版本随周期冻结**：开窗时写 `period.template_version`，周中改配置只影响下一周期。 |
| D9 | **填写 / 报告链接不带 token**：卡片、提醒、`/admin/weekly-plan/links/issue` 与报告推送链接只带周期或报告范围参数（填写链接 `/v2/weekly-plan/{period_key}`），打开后按登录态与数据范围决定可见内容。token 签发 / 校验、owner token 字段与 `/link/{token}` 已移除。 |
| D10 | **AI 两段时机**：填写中只做前端轻提示，不调模型。本期 `SALES_WEEKLY_PLAN_AI_ENABLED=false`，提交后不生成个人 AI；后续开启后再按 `submission_version` 异步生成。 |
| D11 | **AI 证据强校验**：结论必须带 `evidence[]`，其 `id` 必须在本次事实包白名单内；金额数字不得由模型产生，文本内数字与事实包不一致即丢弃该条。 |
| D12 | **报告快照**：`crm_weekly_plan_report` 按「周期 + 范围 + 类型」各一行（`report_type = preview / formal`），存 `markdown + metric_json`；`formal` 基于锁定数据生成，`published` 后冻结不可改，读取只返回发布快照，不实时重算（无 latest / delta）。`preview` 仅负责人可见，周日生成，固定快照，不提供刷新、不做实时查询，不写正式快照、不触发 CXO。 |
| D13 | **推送边界**：填写入口仍复用「今日重点卡片区块」（卡片服务在组装或页面查看时调用，区块异常返回空列表不阻塞既有卡片）；**报告单独推送**：`preview` 周日推负责人、`formal` 周一推负责人与 CXO，走现有 notification 场景/策略/投递链路，不放进今日重点卡片。卡片不再承载报告入口与负责人未填名单，也不再承担任何推送幂等字段；报告的发送去重与失败重试由 notification 链路负责。 |
| D14 | **支持需求本期只记录**：状态只有 `pending`（`needs_support=true`）与 `not_required`（`needs_support=false`），提交时按 `needs_support` 写入；受理 / 处理 / 解决 / 驳回 / 转任务 / 相似需求接口本期不提供，后续由 Aldebaran 服务抽取与处理后再定义状态机与接口。 |
| D15 | **状态以时间派生**：读写接口先算 `resolve_state(now)`，DB `status` 只作「已锁」兜底，避免 tick 漏跑导致窗口不生效。 |
| D16 | **数据来源单一**：金额只有一个来源——销售手填；未提交则为空（不代填、不推算、不取上期值），报告标「未提交 / 无数据」。 |
| D17 | **字段语义**：核心字段必填 `semantic_role`（平台枚举），AI 与统计只认语义，不认 `key` / `label`；自定义展示字段的 `semantic_role` 可为空，为空时不进 AI 与统计，只原文展示。绑定 `semantic_role` 的核心字段不可删除、不可改类型。 |
| D18 | **正式报告单视图**：只有发布快照，不提供「最新状态」与 delta；锁定后名单冻结，不再接受排除标注。 |
| D19 | **计划受控例外**：`submission.plan_status = planned / no_commitment`；`no_commitment` 必须填原因，报告成员明细展示原因；后续开启 AI 时豁免计划质量判定（`plan_quality` 为空，不判 `fail / warn`）。 |
| D20 | **统计归属与可见范围分离**：`owner` 的 `dept_id` 是统计归属（周期开始冻结），可见范围可多部门（矩阵 / 兼任），两者不做同一列推导。 |
| D21 | **锁定后策略**：承诺字段（金额 / 计划）锁定后不可写，销售任何写入返回结构化错误码 `PERIOD_LOCKED`；补充说明功能本期去掉（无 `submission_note` 表与接口）；本期不提供管理员补录接口，如确需修正使用内部修复脚本（dry-run + 审计日志）。`period.lock_policy` 默认 `closed`，**本期不提供解锁接口与申请/审批流程**，仅保留字段。 |
| D22 | **不做兑现确认**：上周计划完成状态由系统定时任务评估，填写页不回显、不要求确认；不建 `item_review` 表，本期不算兑现率。 |
| D23 | **评估结果只读**：评估结果由独立的表与链路产出（不在本功能范围），本功能不建表、不做评估、不设计该链路；评估结果必须复用计划事项稳定 `item_id` 关联；评估状态枚举由评估链路定义，本功能不假设；不保证在下期 AI 前可用，未接入 / 为空 / 失败时 `prior_plan_eval` 为空、`continuity` 关闭且不影响报告；评估修正不触发历史 AI 重算。 |
| D24 | **前端新建页面**：工作台前端仓库（与 `/v2/today-highlights` 同仓库）新增 `/v2/weekly-plan`（统一周计划入口，按角色展示「我的周计划 / 团队周计划 / 公司周计划」）、`/v2/weekly-plan/[period_key]`（本人表单 / 详情；带 `owner_id` 时为成员计划只读详情）、`/v2/weekly-plan/reports`（由统一入口标签进入的团队 / 公司周计划报告列表）与 `/v2/weekly-plan/reports/[period_key]`（报告详情），不复用既有表单容器；计划列表只查本人，负责人同时通过工作台入口维护本人计划与查看团队报告，并从报告进入成员计划详情。 |
| D25 | **口径固定，不再问财务**：四个数一律销售手填，`未开票` 与 `未回款` 不做包含关系声明、只并列展示，`逾期 ⊂ 未回款`；只做并列展示与同一人的比率，全系统不出现跨字段合计。 |
| D26 | **AI 只做参考**：不设人工复核环节，生成即入报告；AI 段落固定输出「AI 生成，仅供参考」标注，不进考核与排名；失败或证据全被丢弃时该段落写占位，不阻塞发布。 |
| D27 | **preview 快照与周六自动提醒**：周六 09:00 系统自动扫描仍未提交的应填人（`pending / draft`，含团队负责人本人 owner 行）并发送填写提醒 IM（含表单链接，不带 token），每人每周期最多一次；周日 14:00 生成负责人 preview 固定快照、15:00 单独推送负责人（CXO / 销售不推）；preview 不提供刷新、不做实时填写 / 未填名单查询；**负责人侧一期不提供催办功能**，可在查看 preview 后线下自行联系，系统不记录线下动作。 |
| D28 | **正式报告独立推送**：周一 00:00 锁定后生成正式版，周一 09:00 分别向负责人、CXO 发送独立通知（含正式报告链接；本期 CXO 发送简化版正式报告，见 §9.1，完整 CXO 版随 P2），不与今日重点卡片合并；**负责人接收人按部门从 `user_department_relation.is_leader=true` 解析并去重（部门名称 / 层级取 `department_mirror`）；CXO 接收人复用 `company_today_highlights.resolve_company_highlight_recipients`（与 CXO 今日重点同一名单）**；通知失败重试由 notification 链路负责，报告未生成时推送失败并重试，不发送空链接。 |
| D29 | **AI 双轨（本期关闭评估）**：个人 / 团队 AI 实现保留，默认不跑。本期负责人报告仍生成成员计划/支持摘要，只复述原文。开启评估后：个人 AI 在本人详情展示；负责人报告可展示成员摘要与团队 AI；CXO 只看组织 AI。本期详情 `ai_analysis` 与报告 `team_ai_analysis` 为 `null`。 |
| D30 | **本期运营边界**：不提供管理员补录接口与运营配置管理页面；运营 / 管理员角色 `biz_admin`、`sys_admin` 可通过现有 `/submissions` / `/submissions/detail` 只读查看所有人填写的计划（列表与详情），不额外新增管理端接口；模板 v1 与默认节奏由迁移 / 初始化命令写入，后续人工后台维护；如确需补录使用内部修复脚本（支持 dry-run + 审计日志），不开放业务接口、不产生前端入口。 |
| D31 | **前端入口**：工作台统一新增一个「周计划」入口，进入后按角色展示「我的周计划 / 团队周计划 / 公司周计划」标签；当前周期未锁定即可保存草稿、提交或更新提交，锁定后只读；报告 `processing` 状态轻量轮询，终态停止。本期不轮询个人 AI。 |
| D32 | **多部门与报告链接**：报告范围为部门，**一周每个部门一份报告**；同一负责人管理多个部门时按部门分别生成和展示（`scope_type=leader` + 部门 `scope_id`），不自动合并；推送链接与报告列表跳转必须携带 `period_key / report_type / scope_type / scope_id`；报告列表通过 `/reports/mine` 提供当前用户有权限查看的报告，**同一周期同一部门只返回一条：有已发布正式版展示正式版，否则展示 preview 版**（preview/formal 不并列展示）。 |
| D33 | **负责人本人也填报**：团队负责人本人生成 1 条 owner 行（按主部门 / CRM 部门归属，兼管多部门不重复；负责人身份由 `user_department_relation.is_leader=true` 识别），与销售共用表单、详情、提交与周六提醒链路；本人提交计入所属团队填写率与报告；负责人通过工作台「周计划」入口填写本人计划，并在同一入口的「团队周计划」标签查看团队报告。 |
| D34 | **抽取任务后续在 Aldebaran 开发**：对周计划计划项、支持需求等的自动抽取任务尚未设计，不在本功能范围；本期 Autoflow 只负责结构化存储、稳定 `item_id` / 支持需求 id 与只读查询接口；支持需求的受理 / 处理 / 转任务也由 Aldebaran 接入后再提供；后续 Aldebaran 服务开发抽取任务时须读取锁定快照或只读接口，不反向写本功能承诺字段。抽取由 Aldebaran 周一定时任务自行触发（以 `period.status = locked` 为准），完成后不单独推送卡片，结果写 `crm_skill_extract_items` 由个人今日重点覆盖；对接细节见 `backend/docs/weekly-plan-aldebaran-integration.md`。 |
| D35 | **报告并发生成、部门独立**：preview / 正式报告按部门并发 fan-out 生成，每个部门独立任务、独立事务、独立重试、独立发布与推送；单个部门生成失败或超时不影响其他部门报告和通知；团队 AI 也按部门独立生成。 |
| D36 | **负责人报告成员摘要**：`SALES_WEEKLY_PLAN_MEMBER_SUMMARY_ENABLED` 默认开启。preview / 正式报告生成时，按已提交成员的计划与支持需求原文生成摘要，写入 `member_ai_json`；只复述不评估。失败回退规则摘要，不阻塞发布。CXO 版为空。读报告复用冻结摘要，不重新调模型。 |

## 3. 数据模型

`backend/app/models/crm_weekly_plan.py`，迁移同时落在 `backend/app/alembic/versions/tidb/` 与 `backend/app/alembic/versions/postgresql/`（双份）。金额统一 `Numeric(18, 2)`，不用浮点。共 11 张表。

### 3.1 `crm_weekly_plan_template`

| 列 | 说明 |
| --- | --- |
| id / version | 主键 / 递增版本（唯一） |
| name / status | 名称 / `draft / active / retired` |
| schema_json | 字段 schema（§4） |
| effective_from | 生效周期起始 |
| created_by / created_at | 审计 |

约束：同一时刻只有一个 `active`。绑定 `semantic_role` 的核心字段不可删除、不可改类型、不可改语义；新增自定义字段可无 `semantic_role`（仅展示）。本期不提供模板管理接口：模板 v1 由 `ensure_periods` 种子写入，后续由人工后台改库维护（新增版本行并切换 `active`），周期开窗时冻结版本。

### 3.2 `crm_weekly_plan_period`

| 列 | 说明 |
| --- | --- |
| id / period_key | 主键 / 回款数据所在自然周的 ISO 周键（唯一），如 `2026-W51`（该周周一至周日；默认周五开窗填写下一自然周计划） |
| plan_week_key | 计划周键（下一自然周，`period_key + 1 周`） |
| template_version | 开窗时冻结 |
| open_at / lock_at / report_at | UTC 存储，由 `crm_weekly_plan_config` 的节奏配置换算写入；`report_at` 为正式报告生成时间 |
| preview_report_at / preview_push_at / remind_at / report_push_at | preview 生成 / preview 推送 / 周六未填自动提醒 / 正式报告推送时间（UTC，由配置换算） |
| status | `scheduled / open / locked` |
| lock_policy | `closed / late_allowed / admin_only`，默认 `closed`；字段预留，本期只实现 `closed`，不提供解锁接口 |
| expected_count | 应填人数（首次访问当前周期 / 首次保存草稿或开窗时生成 owner 表，取 `in_roster=true` 且未 `excluded` 的行；锁定前持续增量同步组织架构有效变更：新增成员、部门 / 负责人 / 姓名更新、名单外成员补齐关系后转正、离职失效成员无提交则移出、已提交则降为名单外保留内容，以及新开通账号换绑；锁定事务内冻结） |

时间口径：`period_key` 所在自然周（周一至周日）为回款数据周，`plan_week_key` 为下一自然周的计划周；`report_date` = 回款周周日，数据截止时点为周日 24:00（租户时区）；`open_at` 默认周五 00:00；`remind_at` 默认周六 09:00；`preview_report_at` 默认周日 14:00；`preview_push_at` 默认周日 15:00；`lock_at` 默认周一 00:00（与数据截止同刻）；`report_at` 默认周一 00:30；`report_push_at` 默认周一 09:00。**时序校验**：`open_at < remind_at < preview_report_at < preview_push_at < lock_at < report_at < report_push_at`；`lock_at` 必须早于「卡片前置数据生成任务、proposal 抽取任务、卡片推送任务」三者中最早的时间；配置保存不满足则拒绝。周六上午自动提醒未提交销售，preview 在周日下午生成并推送，正式版在锁定后生成、周一上午单独推送。

### 3.3 `crm_weekly_plan_owner`（周期 × 销售）

| 列 | 说明 |
| --- | --- |
| id | 主键 |
| period_id / period_key / owner_id | 唯一键 `(period_id, owner_id)`；有系统账号时 `owner_id = users.id`，未开通账号时以 `crm_user_id` 占位 |
| owner_name / dept_id | 快照，防改名 / 转岗后无法归属 |
| in_roster | 是否在组架应填名单内。名单外的有效系统用户当前周期未锁定时也可填写、保存草稿或直接提交，首次保存时补建 `in_roster=false` 的行（部门取其组架主部门，没有则 `dept_id=''`、`dept_name=未归属部门`）；锁定前若补齐有效组架关系自动转为 `in_roster=true`；否则不计入应填 / 已填、不收周六提醒，提交内容照常进入报告并单列「名单外提交」 |
| crm_user_id / has_account | 组架关系中的 CRM 用户 ID；是否已开通有效系统账号。锁定前在定时 tick 每轮、以及填写页 / 列表页装载时（仅当名单里存在 `has_account=false` 的行）重新映射账号，开通后把 `owner_id` 换绑为 `users.id`、`has_account=true`，之后可正常填写；锁定后不再换绑 |
| state | `pending / draft / submitted / missing`；窗口内迟交（仅当 `lock_at` 晚于 00:00 时，`[00:00, lock_at)` 首次提交）不单独落 state，由 `submission.first_submit_at` 与数据截止时点派生；默认 `lock_at=00:00` 无窗口内迟交 |
| excluded / excluded_reason / excluded_at | 离职/转岗等不计入应填的标注（管理员维护，仅锁定前可标注）；被排除成员整体不进入报告与支持需求明细（含其已提交内容），提交记录本身保留 |
| submission_id | 提交后回填 |

名单来源：开窗时按 `user_department_relation` 的**有效关系**（`is_active=true`；无效即已离职，不进入名单）生成 owner 行。该表是组织架构全员，有效成员不一定开通了系统账号：映射账号时先取关系行 `user_id`，再取同一 `crm_user_id` 的有效 `user_profiles.user_id`，要求在 `users` 表存在且 `is_active=true`；映射到账号的 `has_account=true`，映射不到的以 `crm_user_id` 作为 `owner_id` 占位、`has_account=false`，**同样计入应填**。未开通账号的人收不到推送与周六提醒、也无法填写，报告中单列为「未开通系统账号」；`is_leader=true` 为部门负责人，否则为普通销售。**团队负责人本人也生成一条 owner 行**（归属其主部门，兼管多个部门仍只生成一条，不重复计入），与销售共用表单、提交与提醒链路；锁定后冻结名单与 state，期间离职/转岗只通过 `excluded` 标注处理。这张表同时充当「填写率分母」的落点，取代独立的名单快照 JSON。

### 3.4 `crm_weekly_plan_submission`

| 列 | 说明 |
| --- | --- |
| id / period_id / period_key / owner_id | `(period_id, owner_id)` 唯一 |
| status | `draft / submitted`；首次提交前仅 `draft`，首次提交后为 `submitted`（更新提交保持 `submitted`，不再允许保存草稿） |
| version | 单调递增的提交版本号，同时作为乐观锁：**每次写操作（保存草稿 / 提交 / 更新提交）+1**；仅提交与更新提交追加一条 `crm_weekly_plan_submission_version` 快照（草稿不追加快照） |
| amend_reason / amended_by | 预留字段，本期不写入（不提供管理员补录） |
| template_version | 实际校验版本 |
| unbilled_amount / overdue_amount / outstanding_amount / received_amount | 四个回款字段 |
| values_ext_json | 租户扩展字段（仅映射 `semantic_role` 的进入 AI 与统计，其余仅原文展示）；API 字段名为 `values_ext` |
| no_support_needed | 是否显式确认「本周暂无困难或支持需求」 |
| first_submit_at / submit_at / locked_at / updated_at | 首次提交时间（用于迟交标签，更新提交不变）/ 最近一次提交时间 / 锁定时间 / 最近写入时间（草稿保存时间展示） |
| data_origin | 固定 `sales_confirmed`；保留列以便未来接入外源 |
| plan_status / plan_status_reason | `planned / no_commitment` + 原因分类（`no_opportunity / leave / role_change / other`） |

### 3.5 `crm_weekly_plan_submission_version`（提交版本快照）

| 列 | 说明 |
| --- | --- |
| id / submission_id / period_id / period_key / owner_id | 归属 |
| version | 提交版本号，唯一键 `(submission_id, version)` |
| status / data_origin | 提交时状态（`submitted`）与数据来源 |
| snapshot_json | 提交时完整快照：四项金额、`plan_status`、`no_support_needed`、计划事项、支持需求 L1 内容、提交级与每行 `values_ext`、提交人、`first_submit_at`、本次提交时间 |
| amend_reason / amended_by / created_at | 预留字段（本期不写入）/ 版本生成时间 |

每次销售提交或更新提交都追加一行，旧版本不可修改、不可删除；个人 AI 分析按 `submission_version` 绑定快照，报告与验收可追溯到具体提交版本。

### 3.6 `crm_weekly_plan_item`

| 列 | 说明 |
| --- | --- |
| id / submission_id / seq | 主键 / 归属 / 顺序 |
| entity_type / entity_id / entity_name | `account / opportunity / none` + 快照名 |
| account_id / account_name / opportunity_id / opportunity_name | 客户与商机分列，均可空；填写商机时必须同时选择客户，且商机属于该客户 |
| action | 计划动作与预期结果（对应 schema `action`，`semantic_role=plan_action`） |
| priority / milestone_date / milestone_text | 优先级（存选项 `value`，取值以冻结模板 `plan_priority` 字段的 options 为准）/ 节点日期（`plan_milestone`）/ 节点说明（`plan_milestone_note`） |
| values_ext_json | 本行模板自定义字段（`next_plan` 模块中非核心字段），按字段 `key` 存值；API 字段名为 `values_ext` |

索引：`(submission_id, seq)`、`(entity_type, entity_id)`。

### 3.7 `crm_weekly_support_request`

| 列 | 说明 |
| --- | --- |
| id / submission_id / period_key / owner_id | 归属 |
| entity_type / entity_id / entity_name | `account / opportunity / none` + 快照名（可空） |
| account_id / account_name / opportunity_id / opportunity_name | 客户与商机分列，均可空；填写商机时必须同时选择客户 |
| difficulty_text | 条件必填：存在条目时必填；勾选 `no_support_needed=true` 时无条目 |
| needs_support | 是否需要外部支持，默认 true；false 时仅记录困难，状态置 `not_required`，不计入支持类型分布 |
| needs_cross_team | 是否需要跨团队支持，默认 false；仅 `needs_support=true` 时可勾选。CXO 报告只纳入 `needs_cross_team=true` 的诉求 |
| support_types / urgency / expect_date / extra_note | 多选 / 紧急度 / 期望解决日 / 补充（`support_types`、`urgency` 存选项 `value`，取值以冻结模板为准） |
| values_ext_json | 本行模板自定义字段（`support` 模块中非核心字段），按字段 `key` 存值；API 字段名为 `values_ext` |
| status | `pending`（`needs_support=true`）/ `not_required`（`needs_support=false`），每次保存按 `needs_support` 重写；本期无处理流转 |

更新时按稳定 id 处理：带 `id` 原地更新，不带 `id` 新增，未带回的行删除。跨周需求链（`root_request_id / week_count`、`continues_request_id`）与处理字段（受理人、处理意见、`todo_id`）本期不建列，后续由 Aldebaran 接入时再设计。

索引：`(period_key, status)`、`(owner_id)`、`(entity_type, entity_id)`。

### 3.8 `crm_weekly_plan_ai_analysis`

| 列 | 说明 |
| --- | --- |
| id / submission_id / submission_version | `(submission_id, submission_version)` 唯一 |
| period_key / owner_id / status | 冗余 + `pending / success / failed` |
| model / prompt_version | 可复现 |
| fact_snapshot_hash / fact_snapshot_json / result_json | 事实包哈希（与 `submission_version` 组成缓存键）/ 入模事实包（可截断）/ 四维结果 + 计划质量维度结果 |
| error_message / created_at / finished_at | 失败原因 / 创建时间 / 完成时间 |

### 3.9 `crm_weekly_plan_report`

| 列 | 说明 |
| --- | --- |
| id / period_key | 归属 |
| scope_type / scope_id | `leader / cxo` + 部门 id 或根；`preview` 仅允许 `scope_type=leader` |
| report_type | `preview / formal`；`preview` 为负责人周日预览版，`formal` 为锁定后正式版 |
| report_key | 如 `weekly_plan_leader_preview` / `weekly_plan_leader` / `weekly_plan_cxo` |
| markdown / metric_json | 发布快照正文与表内数字；`formal` 的 `published` 后冻结不可改；`preview` 为固定快照，不提供刷新，仅由定时任务生成，生成失败可由 tick 重试 |
| team_ai_json | 报告级团队 / 组织整体 AI 分析结果（结构同个人 AI 契约：`sections` + `confidence` + `evidence`；按报告范围聚合结构化事实独立生成，不复述个人 AI 段落）；`preview` / `formal` 各自生成并随快照冻结 |
| member_ai_json | 仅负责人版使用：已提交成员计划/支持摘要列表 `[{"owner_id","owner_name","summary","status","disclaimer"}]`；在报告生成时按填报原文生成，`status` 为 `success` 或 `fallback`；草稿不生成；随报告快照冻结；CXO 版为空 |
| status / version / generated_at | `processing / published / failed`；唯一键 `(period_key, scope_type, scope_id, report_type)`；`formal` 的 `version` 仅在 `failed` 状态下管理员手动重建时递增，`published` 后不可重建、不改写快照；`preview` 生成失败重试时递增预览 version，成功后不再覆盖 |
| data_cutoff_at / first_published_at | 数据截止 / 首次发布，分开存、分开展示 |

正式报告发布后读取只返回发布快照，不实时重算、不提供「最新状态」与 delta；成员摘要与团队 AI 随快照冻结，读接口不重新调模型。

### 3.10 `crm_weekly_plan_task_log`

| 列 | 说明 |
| --- | --- |
| id / period_key / task_type | `open / preview_report / preview_push / remind / lock / ai / report / report_push` |
| target_id | owner / dept / report |
| idem_key | 唯一键 |
| status / attempt / error / started_at / finished_at | 执行结果 |

幂等键格式：`{task_type}:{period_key}:{target_scope}`，例 `open:2026-W51:period`、`preview_report:2026-W51:leader:312`、`preview_push:2026-W51:leader:312`、`remind:2026-W51:owner:u123`、`lock:2026-W51:period`、`ai:2026-W51:owner:u123:v4`、`report:2026-W51:leader:312`、`report_push:2026-W51:cxo:root`。单人 AI 失败重试复用同一键，尝试次数记在该行 `attempt`（不另建 `:rN` 键），最多 3 次。卡片区块实时计算，不写 task_log。

### 3.11 `crm_weekly_plan_config`（单行租户节奏与口径配置）

| 列 | 说明 |
| --- | --- |
| id | 主键（单行） |
| timezone | 租户时区，默认 `Asia/Shanghai` |
| open_weekday / open_time | 开窗星期与时间，默认周五 00:00 |
| lock_weekday / lock_time | 锁定星期与时间，默认周一 00:00（须早于卡片前置数据生成 / proposal 抽取 / 卡片推送任务） |
| preview_report_weekday / preview_report_time | preview 报告生成时间，默认周日 14:00 |
| preview_push_weekday / preview_push_time | preview 报告推送负责人时间，默认周日 15:00 |
| remind_weekday / remind_time | 周六未填自动提醒时间，默认周六 09:00 |
| report_weekday / report_time | 正式报告生成时间，默认周一 00:30 |
| report_push_weekday / report_push_time | 正式报告推送负责人与 CXO 时间，默认周一 09:00 |
| report_blocks_json | 报告展示区块、顺序与 TopN 配置（默认全展示；为空用默认值） |
| ai_config_json | AI 四维开关、篇幅上限、证据校验强度配置（为空用默认值） |
| updated_by / updated_at | 审计 |

由 `admin/weekly-plan/periods/ensure` 在生成下一周期时按本表换算 `open_at / preview_report_at / preview_push_at / remind_at / lock_at / report_at / report_push_at`；运营改节奏按人工维护本表处理，不按租户注册 cron。配置校验：`remind_time < preview_report_time < preview_push_time < lock_time < report_time < report_push_time`；`lock_time` 早于卡片前置数据生成 / proposal 抽取 / 卡片推送任务中最早者（卡片推送时间取 `CRM_TODAY_HIGHLIGHTS_CRON` / `CRM_COMPANY_TODAY_HIGHLIGHTS_CRON` 的周一触发时间；前置数据任务与 proposal 抽取任务若独立调度，取其更早者）。**本期运营配置（模板、节奏、报告区块等）先人工维护，不提供 `/templates`、`/config` 管理页面与对外管理 API；服务只读本表与模板表生效。**

## 4. 字段 schema

```json
{
  "version": 1,
  "modules": [
    {
      "key": "payment",
      "title": "本周回款情况",
      "repeatable": false,
      "fields": [
        {"key": "received_amount", "label": "已回款金额", "type": "currency", "required": true,
         "semantic_role": "payment_received", "agg_tag": "summable"},
        {"key": "outstanding_amount", "label": "未回款金额", "type": "currency", "required": true,
         "semantic_role": "payment_outstanding", "agg_tag": "snapshot"},
        {"key": "overdue_amount", "label": "逾期款金额", "type": "currency", "required": true,
         "semantic_role": "payment_overdue", "agg_tag": "subset_of:payment_outstanding"},
        {"key": "unbilled_amount", "label": "未开票金额", "type": "currency", "required": true,
         "semantic_role": "payment_unbilled", "agg_tag": "snapshot"}
      ]
    },
    {
      "key": "next_plan",
      "title": "下周工作计划",
      "repeatable": true,
      "fields": [
        {"key": "account", "label": "客户", "type": "crm_reference", "required": false,
         "semantic_role": "plan_account", "ref": ["account"]},
        {"key": "opportunity", "label": "商机", "type": "crm_reference", "required": false,
         "semantic_role": "plan_opportunity", "ref": ["opportunity"]},
        {"key": "action", "label": "计划动作与预期结果", "type": "textarea", "required": true,
         "semantic_role": "plan_action", "rule": "min_len:10", "rule_level": "warn"},
        {"key": "priority", "label": "工作优先级", "type": "select", "required": false,
         "semantic_role": "plan_priority", "default": "medium",
         "options": [{"value": "high", "label": "高"}, {"value": "medium", "label": "中"}, {"value": "low", "label": "低"}]},
        {"key": "milestone_date", "label": "关键节点日期", "type": "date", "required": false,
         "semantic_role": "plan_milestone"},
        {"key": "milestone_text", "label": "关键节点说明", "type": "text", "required": false,
         "semantic_role": "plan_milestone_note"}
      ]
    },
    {
      "key": "support",
      "title": "风险、困难与支持需求",
      "repeatable": true,
      "fields": [
        {"key": "account", "label": "客户", "type": "crm_reference", "required": false,
         "semantic_role": "support_account", "ref": ["account"]},
        {"key": "opportunity", "label": "商机", "type": "crm_reference", "required": false,
         "semantic_role": "support_opportunity", "ref": ["opportunity"]},
        {"key": "difficulty_text", "label": "业务困难及缺口", "type": "textarea", "required": true,
         "semantic_role": "difficulty"},
        {"key": "needs_support", "label": "是否需要外部支持", "type": "boolean", "required": false,
         "semantic_role": "needs_support", "default": true},
        {"key": "needs_cross_team", "label": "是否需要跨团队支持", "type": "boolean", "required": false,
         "semantic_role": "needs_cross_team", "default": false},
        {"key": "support_types", "label": "所需支持类型", "type": "multiselect", "required": false,
         "semantic_role": "support_type",
         "options": [{"value": "product", "label": "产品"}, {"value": "technical", "label": "技术"},
                     {"value": "business", "label": "商务"}, {"value": "management", "label": "管理层介入"},
                     {"value": "resource", "label": "资源协调"}, {"value": "other", "label": "其他"}]},
        {"key": "urgency", "label": "紧急程度", "type": "select", "required": false,
         "semantic_role": "urgency", "default": "medium",
         "options": [{"value": "high", "label": "高"}, {"value": "medium", "label": "中"}, {"value": "low", "label": "低"}]},
        {"key": "expect_date", "label": "期望解决时间", "type": "date", "required": false,
         "semantic_role": "expect_date"},
        {"key": "extra_note", "label": "补充说明", "type": "textarea", "required": false,
         "semantic_role": "note"}
      ]
    }
  ]
}
```

`semantic_role` 平台枚举（首版）：`payment_received`（已回款发生额）、`payment_outstanding`（未回款余额）、`payment_overdue`（逾期款，`subset_of` 未回款）、`payment_unbilled`（未开票余额）、`plan_account`、`plan_opportunity`、`plan_action`、`plan_priority`、`plan_milestone`、`plan_milestone_note`、`support_account`、`support_opportunity`、`difficulty`、`needs_support`、`needs_cross_team`、`support_type`、`urgency`、`expect_date`、`note`。客户与商机均可空；填写商机时必须同时选择客户。未在此列表中的语义不得声明。`plan_status`、`plan_status_reason`、`no_support_needed` 是提交级结构化状态，不是 schema 字段，也不开放租户改名。

字段元数据：`key`（不可复用）、`semantic_role`（稳定业务语义，AI 与统计唯一依据；核心字段必填，自定义展示字段可为空）、`type`（`currency / text / textarea / select / multiselect / date / crm_reference`）、`required`、`options`（仅 `select / multiselect`，统一为 `{value, label}` 对象数组：`value` 入库与校验，`label` 仅展示；不再支持纯字符串写法）、`default`、`ref`（`crm_reference` 的实体类型）、`agg_tag`、`rule` + `rule_level`（`warn` 仅提示不拦截，默认 `warn`；`block` 才拦截）、`visible_in`、`deprecated`。`semantic_role` 是平台枚举而非租户自定义，且与 `agg_tag` 绑定：租户只能给字段挑选已有语义，不能自定义语义；同一语义在不同租户必须保持同一统计口径，改口径等同于改语义，需新版本模板。回款四数的 `agg_tag` 与包含关系固定，不开放租户声明。前后端校验共用同一份 schema，后端为准。

自定义字段落库位置按所在模块决定：非 repeatable 模块（如 `payment` 或租户新增的单值模块）的字段存提交级 `values_ext`；`next_plan` 模块的非核心字段存每条计划的 `values_ext`；`support` 模块的非核心字段存每条支持需求的 `values_ext`。repeatable 模块按是否含计划 / 支持类 `semantic_role` 归属，**不支持租户新增其他 repeatable 模块**（服务端不校验、不存储其字段）。后端校验自定义字段的必填、类型与选项范围，错误键分别为 `values_ext.{key}`、`plan_items[i].values_ext.{key}`、`support_requests[i].values_ext.{key}`；`rule` 当前仅由前端提示，后端不拦截。核心字段 `priority`、`urgency`、`support_types` 的合法取值同样读冻结模板的 options，租户在模板中新增选项无需改代码。

## 5. API

前缀 `/api/v1/crm/weekly-plan`，沿用本仓 CRM 响应约定：成功统一 `{"code": 0, "message": "ok", "data": ...}`；失败为 HTTP 状态码 + `{"detail": {"code": "...", "message": "...", "fields": {...}}}`（`fields` 仅 422 校验失败时出现）。不使用 Aldebaran 的 `BaseResponse`。

### 5.1 填写端

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/periods/current` | 当前周期状态（`state` / `period_state` / `status`）、时间字段（`open_at / data_cutoff_at / lock_at`）、数据周与计划周范围（`week_start / week_end / plan_week_start / plan_week_end`）、是否可编辑、当前用户角色与名单信号（`is_leader / is_cxo / is_admin / in_roster`）；当前周期未锁定即 `editable=true`（`scheduled` 时也允许提前填写草稿与提交）；`in_roster=false` 表示不在本周应填名单内或已被排除（不拦截填写，提交单列名单外） |
| GET | `/submissions/detail?period_key=&owner_id=` | 表单 / 只读详情：周期状态（含 `period_state`）、提交（含 `first_submit_at / submit_at / updated_at`）、计划事项、支持需求、个人 AI 分析、schema、`is_self`、`owner`。开放中或当前周期未锁定时本人 `editable=true`（含当前周期 `scheduled`），非当前周期 `scheduled` 仍只读。不传 `owner_id` 默认本人；传 `owner_id` 时按当前用户角色与数据范围校验：销售仅本人、负责人本子树、CXO 公司范围、运营 / 管理员全员只读；非本人只读场景 `editable=false`，不返回个人 AI 分析。前端成员详情路由为 `/v2/weekly-plan/{period_key}?owner_id=` |
| POST | `/submissions` | 新建草稿（首次保存）；开放中或当前周期未锁定即允许任何有效系统用户调用（含当前周期 `scheduled`），非当前 `scheduled` 周期返回 `PERIOD_NOT_OPEN`：先匹配名单（含按 `crm_user_id` 换绑未开通账号的占位行），匹配不到则补建名单外 owner 行（`in_roster=false`）；同一 `(period, owner)` 已有草稿时幂等返回已有草稿，不覆盖；返回 `{id, version, status}` |
| PUT | `/submissions/{id}` | 更新草稿（仅 `draft` 状态，带 `version` 乐观锁）；开放中或当前周期未锁定可更新（非当前 `scheduled` 返回 `PERIOD_NOT_OPEN`），已提交后返回 `ALREADY_SUBMITTED`，只能走更新提交 |
| POST | `/submissions/{id}/submit` | 首次提交或更新提交（`draft` 或 `submitted` 均可）；开放中或当前周期未锁定即可提交（含当前周期 `scheduled`，`open_at` 仅控制卡片入口曝光与提醒节奏）；非当前 `scheduled` 周期返回 `PERIOD_NOT_OPEN`；锁定时返回 `PERIOD_LOCKED`（锁定后整表只读）；成功后追加提交版本快照、更新 `submit_at`（首次提交写 `first_submit_at`）。本期 `SALES_WEEKLY_PLAN_AI_ENABLED=false`，不入队个人 AI；后续开启后再按 `submission_version` 异步生成。返回 `{status, version, first_submit_at, submit_at}`；金额只做数字格式与非负校验，不做字段间大小校验、不返回 `warnings` |
| GET | `/submissions/mine?page=&page_size=` | 我的周计划列表：周期、个人状态 `state`、周期状态 `period_state`、`open_at / data_cutoff_at / lock_at`、`is_late`、`editable`、已回款、计划条数、支持需求条数、提交时间；当前周期为 `scheduled` 时也返回可填行（`editable=true`，可提前保存草稿与提交），不返回下一周期的 `scheduled` 条目 |
| GET | `/submissions/{id}/versions` | 提交版本历史（只读，按 version 倒序，返回每版金额、计划状态、提交时间与快照摘要），供详情页「历史版本」入口与验收追溯 |
| GET | `/entities/search?keyword=&type=account\|opportunity` | 计划 / 支持需求实体选择器：仅返回当前用户数据范围内的客户/商机；返回 `entity_id / entity_name / entity_type / amount / expected_close_date / stage`，供前端做「优先级与临期/金额不匹配」等轻提示 |

填写链接为 `/v2/weekly-plan/{period_key}`，不带 token。前端先确认登录态，再按当前用户调 `/submissions/detail?period_key=`。服务端不签发、不校验 token。

### 5.2 管理端

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/reports?period_key=&scope_type=&scope_id=&report_type=formal\|preview` | 报告发布快照：`markdown` + `metric_json` + 数据截止 / 首次发布时间 + 周期范围（`plan_week_key / week_start / week_end / plan_week_start / plan_week_end`）+ 报告级 `team_ai_analysis`（本期为 `null`）+ 负责人版成员摘要 `member_ai_summaries`（只含当前报告范围内已提交成员；CXO 版为空数组）+ 结构化 `support_requests` / `missing_owners` / `metric_json.members`（不解析 markdown）。`metric_json.members[]` 的 `plan_items[]` 含 `values_ext`，`support_requests[]` 含 `expect_date / extra_note / values_ext`；顶层 `support_requests[]` 同样含 `expect_date / extra_note / values_ext`。Markdown 首部输出数据周与计划周范围。**正式版读取只返回发布快照，不实时重算，无 `latest_*` 与 `delta` 字段**。`report_type` 默认 `formal`；`preview` 仅 `scope_type=leader` 且仅本部门负责人可读（管理员只读正式版，不可读 preview），返回 `is_preview=true`、`preview_generated_at`。`missing_owners`：leader 返回 `[{owner_id, owner_name, state}]`；cxo 返回 `[{dept_id, dept_name, missing_count, owners:[...]}]`。CXO 的 `support_requests` 只含 `needs_cross_team=true`。 |
| GET | `/reports/mine?page=&page_size=&scope_type=` | 周度报告列表：当前登录用户有权限查看的报告（负责人范围为授权部门、CXO 为公司级），按周期倒序；可选 `scope_type=leader\|cxo` 在分页前过滤（非法值 422 `VALIDATION_FAILED`），供统一入口「团队周计划 / 公司周计划」标签分别请求；**同一周期同一报告范围只返回一条：`formal.status=published` 优先，否则返回参考 `preview`，无 preview 时返回正式版（`processing / failed`）**；同一负责人多部门时按 `scope_id` 每部门各一条；返回 `period_key / plan_week_key / week_start / week_end / plan_week_start / plan_week_end / report_type / scope_type / scope_id / scope_name / title / status / is_preview / generated_at / first_published_at / data_cutoff_at`；CXO 列表不含 `preview`（CXO 兼任部门负责人时，该部门条目按负责人规则返回）；销售返回空列表或 403。 |
| GET | `/submissions?period_key=&dept_id=&state=&page=&page_size=` | 提交列表：按当前用户角色与数据范围过滤，不单独新增管理端接口——负责人仅本子树、CXO 公司范围、运营 / 管理员全员只读（可查看所有人填写的计划，可按状态筛选，返回金额、计划条数、支持需求条数、提交时间；不返回个人 AI 分析）；销售不可用 |
| GET | `/support-requests?period_key=&dept_id=` | 支持需求只读明细（含 `id`、提出人、客户、困难描述、类型、紧急度、期望时间、`status`），只含已提交且未被排除成员的需求（草稿不出现，与报告口径一致），按当前用户可见范围过滤，供翻页；报告首屏用 `/reports` 内嵌数据 |
| GET | `/periods/{period_key}/missing-owners?dept_id=` | 未填名单（含 `owner_id`、`owner_name`、`state`、`has_account`，排除 `excluded`；另返回 `without_account_count`），供正式报告页展示与工作台查看；preview 不使用该实时接口 |
| GET / POST / PUT | `/templates`、`/templates/{id}` | 本期不开放管理 API：模板先人工后台维护（种子 / 数据库），周期开窗读取当前 active 版本 |
| GET / PUT | `/config` | 本期不开放管理 API：租户时区、节奏、报告区块与 AI 配置人工后台维护 |
| POST | `/periods/{period_key}/owners/{owner_id}/exclude` | 标注离职/转岗不计入（带原因，本期后台人工维护）；仅锁定前可标注并重算 `period.expected_count`，锁定后返回 409 `PERIOD_LOCKED`；已提交成员被排除后不计入应填，且报告各区块（成员明细、回款、余额、来源、支持需求、成员摘要）统一不含该成员，提交记录本身保留 |

**不提供解锁接口与管理员补录接口**（TSD D21 / D30 / FSD PD8）：锁定后整表只读；本期如需补录，使用内部修复脚本（dry-run + 审计日志），不开放接口写入。

**本期已移除的接口**（FSD PD19）：`GET /link/{token}`、`POST /submissions/{id}/notes`、`GET /support-requests/similar`、`POST /support-requests/{id}/accept|process|resolve|dispatch`；`PUT /submissions/{id}` 不再接受 `token` 参数；提交 / 草稿请求体的支持需求不再接受 `continues_request_id`。

### 5.3 管理操作（仅超级管理员）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/admin/weekly-plan/periods/ensure` | 按配置表补齐下一周期与 owner 行（运维 / 管理员手动触发；tick 每轮直接调用 service 同步补齐，确保首次部署也有周期） |
| POST | `/admin/weekly-plan/links/issue` | 返回指定应填人的填写链接 `{period_key, owner_id, url}`，`url` 为 `/v2/weekly-plan/{period_key}`，不带 token；非应填人返回 404（含被排除成员与名单外自行填写的 `in_roster=false` 行，即 `counts_as_expected` 为假） |
| POST | `/admin/weekly-plan/ai/{submission_id}` | 生成 / 重跑单人分析（绑定 `submission_version`） |
| POST | `/admin/weekly-plan/reports/build` | 生成指定 scope / `report_type` 报告（`preview` 或 `formal`，供测试 / 运维超管调用）；`preview` 仅支持 `scope_type=leader`；任一类型 `published` 后均返回 409 拒绝覆盖重建（仅首次生成或 `failed` 可重建） |
| GET | `/admin/weekly-plan/card-blocks?owner_id=&date=` | 今日重点卡片区块，仅返回销售填写入口（按角色返回可空列表）；只读，不返回报告入口或未填名单 |

以上管理操作接口需超级管理员登录态（`CurrentSuperuserDep`，`user.is_superuser=true`），非超级管理员返回 403；不使用 `X-Service-Token`。卡片区块响应结构：

```json
{
  "blocks": [
    {
      "type": "weekly_plan_entry",
      "period_key": "2026-W51",
      "plan_week_key": "2026-W52",
      "week_start": "2026-12-14",
      "week_end": "2026-12-20",
      "plan_week_start": "2026-12-21",
      "plan_week_end": "2026-12-27",
      "status": "pending",
      "prompt": "填写下周计划",
      "cta_label": "填写下周计划",
      "url": "/v2/weekly-plan/2026-W51",
      "editable": true,
      "data_cutoff_at": "2026-12-21T00:00:00+08:00",
      "lock_at": "2026-12-21T00:00:00+08:00",
      "submission_status": null,
      "received_amount": null
    }
  ]
}
```

`type` 取值：`weekly_plan_entry`（销售填写入口，开窗首日至锁定前；未提交展示填写 CTA，已提交展示已提交状态与查看 / 更新入口；默认周五开窗、周一 00:00 锁定）、`weekly_plan_late_window`（仅当 `lock_at` 晚于 00:00 时，`[00:00, lock_at)` 仍未提交，文案「仍可提交，但将标记为迟交」）、`weekly_plan_submitted`（已提交查看入口）。**卡片不返回报告入口与负责人未填名单**，锁定后不再返回区块，报告通过 notification 单独推送；无内容时返回 `{"blocks": []}`。

## 6. 周期与状态机

```python
def week_key(dt: datetime, tz: str) -> str:
    local = dt.astimezone(ZoneInfo(tz))
    y, w, _ = local.isocalendar()
    return f"{y}-W{w:02d}"


def resolve_state(period, now) -> str:
    if period.status == "locked" or now >= period.lock_at:
        return "locked"
    if now >= period.open_at:
        return "open"
    return "scheduled"
```

写接口统一先校验 `is_period_writable`（不信任前端传入的可编辑标记）：周期为 `open`，或属于当前周期（`get_current_period`）且未锁定时，均允许保存草稿、提交与更新提交；非当前 `scheduled` 周期不允许任何写入，返回 `PERIOD_NOT_OPEN`；锁定周期返回 `PERIOD_LOCKED`。`open_at` 负责控制个人今日重点卡片入口露出与提醒节奏。锁定前每次访问当前周期或开放周期，`ensure_owners` 均会持续增量同步有效组织架构关系（新增成员、部门/负责人/姓名更新、名单外成员转正、离职失效成员无提交则移出、已提交则降为名单外保留内容、新开通账号换绑），避免名单被提前冻结。锁定动作在一个事务内完成：`period.status = locked` → 冻结 `owner.state`（未提交者置 `missing`）→ 冻结 `expected_count` 与当期提交版本；锁定不触发 AI 与报告。锁定后销售提交返回 `PERIOD_LOCKED`；本期不提供管理员补录接口，如需修正使用内部修复脚本（dry-run + 审计日志）。

迟交标签由 `first_submit_at` 派生，不额外落状态：首次提交在 `report_date` 结束（周日 24:00，租户时区）前为按时；若 `lock_at` 晚于 00:00，`[00:00, lock_at)` 内首次提交记为窗口内迟交（算已填，`is_late=true` 标签），默认 `lock_at=00:00` 时无此窗口；锁定前更新提交只更新 `submit_at` 与版本，不改变 `first_submit_at`。

## 7. 调度与任务

`backend/app/tasks/cron/weekly_plan.py`，beat 在 `backend/app/celery.py` 注册一个 tick：

| 任务 | 频率 | 行为 |
| --- | --- | --- |
| `crm_weekly_plan_tick` | `SALES_WEEKLY_PLAN_TICK_CRON`（默认 5 分钟） | 先调用 `ensure_periods` 补齐配置/模板/周期；再扫到期 `period`：锁定前若名单里有未开通账号的人，每轮尝试换绑新开通的系统账号；按时间点派发 open / preview_report / preview_push / remind / lock / ai / report / report_push 子任务；并扫描 24h 内 `pending / failed` 的单人 AI 任务补跑（含入队丢失）；同时清理过期未发推送重试 |
| `crm_weekly_plan_open` | 事件（周五 00:00） | 按 `user_department_relation` 建 owner 行 |
| `crm_weekly_plan_preview_report` | 事件（周日 14:00） | **按部门并发 fan-out**，以当前已提交数据为每个部门独立生成 preview 固定快照报告，并为已提交成员生成计划/支持摘要（每个部门独立任务 / 事务 / 重试，单部门失败不影响其他部门）；不锁定、不触发 CXO；生成失败由 tick 重试，最多 3 次 |
| `crm_weekly_plan_preview_push` | 事件（周日 15:00） | 调用 notification 向各部门负责人推送该部门 preview 报告链接（正文带周期 `period_key`、计划周 `plan_week_key` 及计划周日期范围 `{计划周开始} 至 {计划周结束}`、快照内已填/应填人数）；**负责人接收人按部门从 `user_department_relation.is_leader=true` 解析并去重（部门名称 / 层级取 `department_mirror`）**；仅负责人；各部门独立推送、失败进入 notification 重试 |
| `crm_weekly_plan_remind` | 事件（周六 09:00） | 调用 notification 向仍未提交的应填人（`pending / draft`，排除已提交与 `excluded`；含团队负责人本人的 owner 行）发送填写提醒 IM（正文带周期 `period_key`、计划周 `plan_week_key` 及计划周范围、截止时间、填写链接 `/v2/weekly-plan/{period_key}`）；每人每周期最多一次；发送前二次检查提交状态，若已提交跳过；失败重试，重试窗口不超过 `lock_at` |
| `crm_weekly_plan_lock` | 事件（周一 00:00） | 锁周期、冻结名单与提交 |
| `crm_weekly_plan_ai` | 事件 | 本期关闭。后续开启 `SALES_WEEKLY_PLAN_AI_ENABLED` 后，提交 / 更新提交再按 `submission_version` 生成个人 AI 分析，失败由 tick 在 24h 内重试，最多 3 次 |
| `crm_weekly_plan_report` | 事件（周一 00:30） | **按部门并发 fan-out**，每个部门独立任务 / 事务 / 重试：组装部门事实（填写名单、回款原始数、支持需求清单）→ 负责人版为已提交成员生成计划/支持摘要 → 生成独立的部门正式报告（`formal`）；本期不生成团队 AI；摘要失败回退规则摘要，不阻塞报告；单部门失败不影响其他部门；不推送，通知由 `report_push` 负责 |
| `crm_weekly_plan_report_push` | 事件（周一 09:00） | 调用 notification 分别向负责人、CXO 推送正式报告链接（正文带周期 `period_key`、计划周 `plan_week_key` 及计划周范围、已填/应填人数，独立消息，不随今日重点卡片）；**负责人接收人按部门从 `user_department_relation.is_leader=true` 解析并去重；CXO 接收人复用 `company_today_highlights.resolve_company_highlight_recipients`（与 CXO 今日重点同一名单）**；按部门独立推送，报告未生成则失败重试，不发送空链接 |

可靠性要求：

1. 每个动作先写 `crm_weekly_plan_task_log`，`idem_key` 唯一；命中即返回 `skipped`。
2. 单人级失败（AI）软失败：记录后继续，tick 在 24 小时内重试，最多 3 次（不设 09:30 独立时点）。卡片区块在卡片组装 / 页面查看时实时计算，无异步任务、无重试。preview / formal 推送由独立 push 任务负责，失败重试由 notification 链路承载。
3. tick 自身无状态，可多副本运行，靠唯一键防重复。
4. 报告生成前校验事实包完整性（回款、提交、支持需求三块），缺块显示「未提交 / 无数据」，不推算也不填 0。
5. 单部门报告生成限时 10 分钟，超时标记该部门失败；成员摘要失败回退规则摘要，不单独导致整份报告失败。其他部门报告继续独立生成。
6. 正式报告状态 `failed` 时接口返回 HTTP 502 + `detail.code = REPORT_FAILED`，前端展示「报告生成失败，稍后重试」；报告尚未生成返回 404 `REPORT_NOT_READY`。运营可通过内部接口手动重建，**仅 `failed` 可重建，`published` 后不可重建**；正式推送时报告未生成则失败重试，不发送空链接。
7. 本期读报告不重新生成成员摘要或团队 AI，直接返回冻结的 `member_ai_json` / `team_ai_json`。

## 8. AI 分析

本期 `SALES_WEEKLY_PLAN_AI_ENABLED=false`，§8.1–§8.4 的个人 / 团队评估不跑。当前生效的是 §8.5 成员摘要。

### 8.1 事实包（确定性查询）

| 块 | 来源 | 用途 |
| --- | --- | --- |
| `submission` | 本期提交、四项金额、计划状态、`no_support_needed`、`values_ext` 中已映射 `semantic_role` 的字段 | 自述 |
| `prior_plan_eval`（预留） | 独立评估结果表，只读 | 上期计划完成情况；未接入时该块为空，「连续性」维度关闭 |
| `plan_items` | 本期计划事项（实体、动作与预期结果、优先级、节点） | 计划质量、遗漏 |
| `opportunities` | 关联商机金额、阶段、预计成交日、阶段停留天数 | 风险信号（跨人的商机集中度不进单人事实包，本期也不定义该指标，见 §9.1） |
| `visits_14d` | 近 14 天拜访摘要 | 交叉验证 |
| `open_todos` | 未关闭任务（含逾期） | 遗漏跟进 |
| `support_requests` | 本期支持需求（含关联客户/商机） | 校准建议 |

事实包只包含有 `semantic_role` 的字段；无 `semantic_role` 的自定义字段不进事实包、不进 AI 输入。

各块时间窗口（确定性查询条件）：

| 块 | 范围 / 窗口 |
| --- | --- |
| `submission` | 本期提交（当前 `submission_version`） |
| `prior_plan_eval` | 上一期（`period_key` − 1 周）的评估结果；未接入为空 |
| `plan_items` | 本期全部计划事项 |
| `opportunities` | 计划 / 支持需求关联且**当前未关闭**的商机；阶段停留天数截至查询时刻 |
| `visits_14d` | 近 14 天（按租户时区）与该销售相关的拜访记录 |
| `open_todos` | 该销售**当前未关闭**的任务，含已逾期 |
| `support_requests` | 本期提交的困难与支持需求（含 `needs_support` 标记） |

证据权限：生成时证据 id 只能来自本次事实包白名单；查看时按查看者数据范围过滤，若证据记录已删除或查看者无权访问，保留结论与摘要文本、隐藏跳转链接并标注「依据不可访问」，不重新生成也不删除该条结论。

金额、计数、阶段、日期全部由 SQL 计算后写入事实包，**模型不参与任何数值计算**。`fact_snapshot_hash + submission_version` 作为缓存键，避免重复调用。

### 8.2 输出契约

```json
{
  "sections": {
    "achievements": [{"text": "...", "type": "fact", "confidence": "data_backed",
      "evidence": [{"source": "opportunity", "id": "006...", "summary": "阶段 X→Y"}]}],
    "gaps": [{"text": "...", "type": "inference", "confidence": "partial",
      "evidence": [{"source": "visit", "id": "V123", "summary": "提及需报价，计划未覆盖"}]}],
    "risks": [{"text": "...", "type": "inference", "confidence": "insufficient",
      "evidence": []}],
    "calibration": [{"text": "...", "type": "suggestion", "dimension": "priority_reasonableness",
      "source": "rule", "confidence": "data_backed",
      "evidence": [{"source": "plan_item", "id": "P1", "summary": "优先级 low"}]}]
  },
  "plan_quality": [
    {"dimension": "goal_clarity", "result": "warn", "source": "rule",
     "text": "...", "confidence": "data_backed",
     "evidence": [{"source": "plan_item", "id": "P1", "summary": "未关联客户/商机"}]}
  ]
}
```

- `sections` 固定四个键（`achievements / gaps / risks / calibration`），`plan_quality` 与 `sections` 平级置于 `result_json` 顶层（与前端 `ai_analysis.plan_quality` 一致）；`result_json` 顶层另含 `summary`（后续开启个人 AI 评估后的个人分析摘要；本期负责人报告成员摘要不取该字段，按 §8.5 从填报原文生成。`plan_status=no_commitment` 时 `plan_quality` 为空数组且不输出计划项负面判定，`summary` 仅概括回款与支持需求等非计划项内容）。
- `calibration` 与 `plan_quality` 的 `dimension` 取 7 个维度：`goal_clarity / action_specificity / result_verifiability / time_reasonableness / opportunity_match / continuity / priority_reasonableness`；`source` 为 `rule`（规则判定，服务端确定性计算）或 `model`（模型判断）；`continuity` 在 `prior_plan_eval` 未接入时关闭，不输出。
- 规则维度由服务端在调模型前确定性计算并写入 `result_json`，模型只补充需要理解的部分。`result` 的 `pass / warn / fail` 仅作报告标注与内部判断，不换算分数、不做排名；前端展示为提示标签。
- 每条结论（含 `plan_quality` 条目）另带 `confidence`：`data_backed`（有依据）/ `partial`（数据不完整，需标注缺什么）/ `insufficient`（无数据，不得输出为「无风险」）。

后校验，不合规即丢弃该条：

1. `evidence[].id` 必须出现在本次事实包白名单；
2. `type=fact` 的结论必须能对上 CRM 记录，否则降级 `inference`；
3. 文本中出现的金额需先归一化（去除千分位、单位换算为元）再与事实包数值比对，不一致即丢弃；模型不得生成事实包之外的金额；
4. 单条 5～120 字。

### 8.3 降级

| 情况 | 处理 |
| --- | --- |
| 模型超时 / 报错 | `status=failed`，报告用规则模板占位，24h 内最多重试 3 次 |
| 证据全部被丢弃 | 该 AI 段落写「AI 生成，仅供参考：暂无足够信息」占位（按段落占位，其余段落照常保留），不阻塞报告发布（与 D26 / FSD PD5 一致） |
| 无商机无拜访 | 只出「自述复述 + 数据不足」提示，全部标 `inference` |
| `prior_plan_eval` 为空 / 评估失败 | `continuity` 维度不输出，其他维度与报告照常 |
| 查看时证据记录已删除或无权访问 | 保留结论与摘要文本，隐藏跳转链接并标注「依据不可访问」，不重新生成、不删除结论 |
| `sections` 全部为空 | 该 AI 段落统一输出「AI 生成，仅供参考：暂无足够信息」占位，不阻塞报告 |
| 重新提交 | 新 `submission_version` 重新生成，旧版本按提交版本快照保留 |

填写过程中的轻量提示不调用模型：由前端按 schema 规则做即时校验（计划动作与预期结果过短、节点越界、实体未关联等；金额间大小关系不提示），不阻塞提交。

### 8.4 团队 AI 分析（报告级）

- 以下口径仅在后续开启 `SALES_WEEKLY_PLAN_AI_ENABLED` 后生效。本期成员摘要按 §8.5 从填报原文生成，不从个人 AI 结果提取。
- **个人 AI 全文只在本人（销售 / 负责人本人）计划详情展示**：`crm_weekly_plan_ai_analysis` 与 `/submissions/detail` 返回的 `ai_analysis` 是个人分析，绑定 `submission_version`，四维 + 计划质量；负责人不展开完整个人 AI 段落；CXO / 运营不展示成员个人 AI。
- **团队 AI 在报告生成时按部门范围独立生成**：输入为该部门范围的提交情况、四项金额汇总口径、计划质量规则结果统计、支持需求聚合与汇总指标；各部门并发独立生成、互不耦合；不直接拼接或复述个人 AI 文本。
- **与个人 AI 不耦合**：报告生成不等待、不触发、不补跑个人 AI；团队 AI 只依赖结构化事实与服务端规则统计。
- **输出契约**：存入 `crm_weekly_plan_report.team_ai_json`，固定 `sections`：
  - `team_overview`（团队整体表现与填写概况）
  - `plan_quality`（团队计划质量共性问题）
  - `risks`（团队风险信号与支持需求共性）
  - `actions`（管理建议）
  每条带 `type`（`fact / inference / suggestion`）、`confidence`（`data_backed / partial / insufficient`）与 `evidence[]`；证据 `id` 必须在本次团队事实包白名单内；固定标注「AI 生成，仅供参考」；失败或证据全丢时该段落写占位，不阻塞报告发布。
- `preview` 与 `formal` 各自生成并随快照冻结；本期不生成团队 AI。销售端不可见团队 AI。

### 8.5 负责人报告成员摘要（本期生效）

- 开关：`SALES_WEEKLY_PLAN_MEMBER_SUMMARY_ENABLED`，默认开启；同时要求 `SALES_WEEKLY_PLAN_ENABLED=true`。
- 时机：负责人 preview / 正式报告生成时，只对**当前报告范围内** `submitted` 提交逐人生成；其他部门成员与草稿、未提交不生成。
- 输入：该成员回款金额、计划事项、支持需求原文。
- 输出：`{"owner_id","owner_name","summary","status","disclaimer"}`。`summary` 不超过 200 字，只复述计划与支持需求，可顺带回款数字；不打分、不校准、不排名、不评级。
- 校验：摘要中的金额必须来自事实包；不合规则回退规则摘要。
- 失败：模型超时、报错或校验失败时 `status=fallback`，写入规则摘要，不抛错、不阻塞报告发布。
- 存储：写入 `member_ai_json`，报告详情接口只以 `member_ai_summaries` 返回（不再返回 `member_ai_json / team_ai_json` 原始键，团队 AI 用 `team_ai_analysis`）。CXO 报告写空数组。
- 读取：报告详情复用冻结摘要，不重新调模型。销售本人详情不返回该摘要。

## 9. 报告生成

1. 事实：周期应填名单（正式版按锁定冻结的名单与 `expected_count`）、提交、四项金额、计划、支持需求；不做规则判定；**不依赖个人 AI 结果，不等待、不补跑个人 AI**。
2. 表格区由代码渲染（数字取自 `metric_json`）。本期不生成团队 AI，`team_ai_json` 为 `null`。负责人版按已提交成员原文生成计划/支持摘要写入 `member_ai_json`（CXO 版为空），Markdown 成员行追加「计划摘要（AI 生成，仅供参考）」；复用现有周报的 markdown 分段渲染（`report_markdown_dispatch`），**不调用 `report_ready_push` 等推送链路**。
3. 范围：负责人版 = 数据范围内子树；CXO 版 = 根。**报告范围以部门为单位，一周每个部门一份报告**；`scope_id` 必须落在当前用户可管范围；同一负责人管理多个部门时按部门分别生成 `scope_type=leader / scope_id=部门 id` 的报告，不自动合并；**各部门报告并发 fan-out、独立任务 / 事务 / 重试 / 发布，单部门失败或超时不阻塞其他部门**；负责人列表按部门展示各自报告。
4. 落 `crm_weekly_plan_report`（每个周期 + 范围 + 类型一行）：`formal` 的 `published` 后 `markdown / metric_json / team_ai_json / member_ai_json` 冻结，读取不重算；`failed` 可由管理员手动重建（`version` 递增），`published` 后不可重建。`preview` 使用同一服务生成，范围仅 `scope_type=leader`（每部门一份），为固定快照，生成失败重试时递增 version，成功后不再覆盖；不触发 CXO；各部门独立重试与发布。
5. **只读快照**：preview 与正式报告读取都只返回快照本身（含快照内的填写情况、`missing_owners`、`support_requests` 与 `member_ai_summaries`），不做实时重算、不查实时接口。
6. **报告推送**：`preview` 由 `crm_weekly_plan_preview_push` 在周日 15:00 通过 notification 按部门单独推送该部门 preview 给负责人（仅负责人）；`formal` 由 `crm_weekly_plan_report_push` 在周一 09:00 按部门分别向负责人、CXO 单独推送（不随今日重点卡片）；**负责人接收人按部门从 `user_department_relation.is_leader=true` 解析并去重（部门名称 / 层级取 `department_mirror`），不按 `is_primary` 过滤，非主部门的负责人同样接收并可查看该部门报告**，同一负责人同一报告范围只发一次；**CXO 接收人复用 `company_today_highlights.resolve_company_highlight_recipients`（与 CXO 今日重点同一名单）**；推送正文含报告标题、周期与计划周口径（`周期 {period_key}，计划周 {plan_week_key}：{YYYY-MM-DD} 至 {YYYY-MM-DD}`，计划周取 `period.plan_week_key` 对应自然周周一至周日）、链接与必要的摘要（如快照内已填/应填人数），**推送链接必须携带 `period_key / report_type / scope_type / scope_id`**，点击后按链接 scope 打开对应报告；各部门推送互不阻塞；不包含未生成报告的空链接；失败重试由 notification 链路负责。
7. **周六未填自动提醒**：`crm_weekly_plan_remind` 在周六 09:00 扫描未提交应填人（含团队负责人本人的 owner 行），调用 notification 发送填写提醒 IM（正文带周期 `period_key`、计划周 `plan_week_key` 及范围、截止时间与填写链接 `/v2/weekly-plan/{period_key}`）；发送前二次检查状态，已提交跳过；每人每周期最多一次；重试截止 `lock_at`；不提供负责人侧催办接口。

### 9.1 报告区块与指标口径

本期只做最基础的事实汇总，不做规则判定与经营指标：

| 区块 | 负责人版 | CXO 版（本期简化版） | `metric_json` 字段 |
| --- | --- | --- | --- |
| 填写情况 | 应填 / 已填 / 未填人数 + 已填 / 未填名单 | 同左，未填名单按团队分组；`balances_by_team` 给出各团队已填 / 应填 | `expected / submitted / missing / missing_with_account / missing_without_account / extra_submitted / extra_submitted_owners / submitted_owners / missing_owner_rows / missing_owners`（未填拆为「有账号未填」与「未开通系统账号」两组，名单行带 `has_account`，Markdown 分两行列出；已填 ≤ 有账号人数；`missing_owners` 同时另存 `missing_owners_json`；CXO 版按团队分组，Markdown 同样按团队列出）；另含 `scope / period_key / report_type` 元信息 |
| 回款汇总 | 已回款合计；余额按人并列原始值 | 已回款合计；余额按团队、按人并列原始值 | `received_sum / received_by_owner / balances_by_owner / balances_by_team / amount_traces / data_origin_note`（不输出任何余额合计与比率） |
| 支持需求 | 清单 + 按类型计数 | 只含 `needs_cross_team=true` 的清单 + 按类型计数 | `support_requests / support_by_type` |
| 团队 / 组织 AI 分析 | 本期不生成 | 本期不生成 | `team_ai_json` 为 `null` |
| 团队成员计划 | 每人回款、计划、支持需求原文、计划/支持摘要（摘要仅负责人版） | 否（`members` 仍随快照存储，支持需求已过滤为跨团队） | `members`；成员摘要另存 `member_ai_json` |

**本期不做（已从 `metric_json` 移除）**：`late_window / timely_rate / submit_rate / submit_time_distribution / completeness / plan_coverage_known / plan_specificity / no_commitment_members / vague_planners / received_prev_sum / overdue_rate / support_team_matrix / support_aging / support_chain_open / support_open_chains / support_resolution_rate_cohort / decision_items`。及时率、完整度、覆盖率、具体度、逾期率、需求解决率、周环比、商机集中度、「需要高层决策」等经营指标后续分期再定义口径。

- **金额可追溯**：`amount_traces` 对每位提交人给出 `owner_id / owner_name / submission_version / first_submit_at / submit_at`，与 `balances_by_owner`、`received_by_owner` 对应，报告前端可据此展示「销售填报」来源与版本。
- 区块数字由服务端确定性计算；AI 只写叙述段落，不生成任何金额。

## 10. 回款填写与汇总口径

### 10.1 手填与校验

四个金额全部由销售填写：不预填、不读 CRM / 财务数据、不写回 CRM。**填报假设**：销售按截至周日（`report_date` 结束）的实际金额口径填报，而不是按提交时刻填写；系统不按提交时间折算、不校验提交时刻与周日口径的差异，锁定前允许通过「更新提交」修正。校验规则：四个字段必填且接受 0；**只做数字格式校验**（数字、非负、`Numeric(18,2)` 两位小数），不做字段间业务大小校验（`overdue_amount > outstanding_amount` 既不拦截也不提示）；提交时写 `data_origin=sales_confirmed`。计划事项最多 10 条、支持需求最多 10 条，超出返回 422 `VALIDATION_FAILED`；计划 `action` 必填且非空（合并填写计划动作与预期结果），空白计划不计有效；计划至少 1 条有效或 `plan_status=no_commitment`。计划 `entity` 允许只填 `entity_name` 并置 `entity_type=none`、`entity_id=null`（视为已填，不触发必填失败）；已关联时 `entity_type` 必须为 `account / opportunity` 且 `entity_id` 存在。`no_support_needed=true` 时 `support_requests` 必须为空，两者同时出现返回 422 `VALIDATION_FAILED`；`needs_support=false` 的困难记录可填 `difficulty_text` 且 `support_types` 可为空，状态为 `not_required`。字段包含关系固定（逾期 ⊂ 未回款、未开票与未回款不做包含关系声明），不开放租户声明。

未提交成员不产生金额行——不代填、不推算、不取上期值，报告显示「未提交 / 无数据」，不显示 0。

### 10.2 汇总

| `agg_tag` | 算法 |
| --- | --- |
| `summable` | `SUM(value)`，跨人可加（已回款） |
| `snapshot` | 只按人并列展示，团队 / 组织不求和；界面标注「各成员自填，未去重」 |
| `subset_of:x` | 不参与合计，只按人并列展示（本期不算逾期率等比率） |

汇总函数只接受白名单标签，未知标签抛错。口径固定为「未开票与未回款不做包含关系声明、只并列展示，逾期属于未回款，只有已回款可加」，不依赖财务确认，任何页面都不出现跨字段合计。

### 10.3 归属

一律按提交人归属，谁填算谁。没有客户维度明细，因此余额类字段不去重、不合计；未来若接入外源明细再重新设计归属与去重规则。

## 11. 权限

- **填写入口不按名单拦截**：任何有效系统用户在当前周期未锁定时都能打开本周填写页、保存草稿、提交与更新提交（只看不建记录，首次保存才建 owner 行）；锁定后只读，未填过的人看到空表单。非当前 `scheduled` 周期只读，避免提前填写下下周计划。应填 / 未填统计仍只按组架名单（`counts_as_expected = in_roster and not excluded`）。
- 角色映射复用现有 CRM 权限：销售 = 当前登录用户本人；负责人 = 本人填报身份 + 团队数据范围（`crm_data_authority` / `user_department_relation.is_leader=true`），负责人本人也生成 1 条 owner 行、可填写 / 提交本人周计划并计入所属团队统计，兼管多部门不重复计入；CXO = 具备公司级数据范围，CXO 通知名单复用 `company_today_highlights.resolve_company_highlight_recipients`；运营 / 管理员角色 `biz_admin`、`sys_admin` 可只读查看全员计划。具体判定沿用 `report_scope_service` / `crm_account_scope_translator` 现有逻辑，不新建角色表。
- 数据范围复用既有权限与 `crm_data_authority` 机制：请求进入后解析可见 `owner_id` 集合，SQL 层加 `owner_id IN (...)`，不查出再过滤。
- **统计归属与可见范围分两套字段**：统计口径用周期冻结的 `owner.dept_id`（不实时读人员当前部门），可见性用授权范围内的部门集合；矩阵或兼任 Leader 能看到人，但不会把这些人的数量与回款重复计入自己团队。
- **管理授权独立于组织树**：授权关系沿用现有 `crm_data_authority` 等表存储，支持变更、撤销与审计；周期中途转岗或组织调整时，统计归属仍按周期快照，可见权限是否立即变更按授权配置执行，并记录变更人。
- 报告接口校验 `scope_id` 在当前用户可管范围内，否则拒绝。
- **个人 AI 与成员摘要权限**：本期 `/submissions/detail` 的 `ai_analysis` 为 `null`。负责人版报告接口返回 `member_ai_summaries`（已提交成员计划/支持摘要；负责人本人提交也作为成员之一出现）；CXO 与运营不返回成员摘要。负责人 / CXO / 运营可按数据范围只读查看成员计划详情原文。
- **运营只读查看全员计划**：复用现有 `/submissions` 与 `/submissions/detail`，由当前用户角色与数据范围决定返回范围：运营 / 管理员全员只读，返回所有人填写的计划与金额、支持需求；非本人只读不返回个人 AI；不新增管理端接口，不提供任何写入 / 补录接口。
- preview：仅本部门负责人可读（只读快照），管理员（`biz_admin` / `sys_admin`，即运营）、CXO 与销售不可读，子树外负责人不可读；管理员只读查看全部部门正式版与 CXO 正式版（不返回成员摘要），`/reports/mine` 只返回正式版；不提供刷新、不提供实时填写查询、不提供负责人催办接口。CXO 若同时是某部门负责人（`user_department_relation.is_leader=true`），按负责人身份可读、可收该部门 preview，并在 `/reports/mine` 中看到该部门条目；CXO 根范围（`scope_type=cxo`）始终无 preview。
- 周六未填提醒由系统定时任务发送，仅发送给未提交的应填人本人（含团队负责人本人 owner 行）；负责人不会因团队成员未提交收到提醒，接口层不提供催办能力。
- 支持需求本期只读：`/support-requests` 按可见范围返回清单（负责人本子树、CXO 公司范围只看跨团队、运营 / 管理员全员、销售仅本人；CXO 兼任负责人时本部门与本人需求按负责人身份全量可见；只含已提交且未被排除成员的需求）；无任何处理接口。
- 填写与报告入口只依赖登录态，服务端不签发、不校验 token。
- 管理操作接口（`/api/v1/admin/weekly-plan/*`）走超级管理员登录态（`CurrentSuperuserDep`，`user.is_superuser=true`），非超级管理员返回 403；不使用服务令牌 / `X-Service-Token`。本期不提供解锁接口、管理员补录接口与运营配置管理接口/页面；模板与节奏配置人工后台维护。

## 12. 非功能

| 项 | 方案 |
| --- | --- |
| 并发提交 | `submission.version` 乐观锁，冲突返回 `VERSION_CONFLICT` 提示刷新，不静默覆盖；成功提交追加版本快照 |
| 幂等 | `task_log.idem_key`；卡片区块按请求实时计算，天然可重入，不依赖推送标记 |
| 时区 | 存 UTC，展示与周键按租户时区；周键用 ISO 周 |
| 金额 | `Numeric(18,2)`，JSON 输出字符串，避免精度丢失 |
| 性能 | 百人级周期：一次批量查询 + 内存聚合；列表接口分页 |
| 可观测 | 关键日志带 request / task 标识；指标：提交率、AI 失败率、报告耗时、周六未填提醒发送/失败数、报告推送失败数、卡片区块渲染失败数 |
| 安全 | 填写与报告入口按登录态与数据范围鉴权；填写接口默认只返回 / 写入本人数据；查看他人计划与管理只读接口按角色与数据范围返回 |
| 开关 | `SALES_WEEKLY_PLAN_ENABLED`，按部署灰度；`SALES_WEEKLY_PLAN_AI_ENABLED` 默认关闭，本期不做提交后评估；`SALES_WEEKLY_PLAN_MEMBER_SUMMARY_ENABLED` 默认开启，负责人报告生成成员摘要；现有 `SALES_HIGHLIGHTS_NEXT_WEEK_PLAN_ENABLED` 保留，待新页面上线后切换入口 URL 并下线占位页 |

## 13. 代码变更路径

- `backend/app/models/crm_weekly_plan.py`（11 张表 ORM，含提交版本快照表、租户配置表）
- `backend/app/alembic/versions/tidb/<rev>_crm_weekly_plan.py` 与 `backend/app/alembic/versions/postgresql/<rev>_crm_weekly_plan.py`（双份迁移；revision id 用工具生成，遵循仓库现有命名与规范）
- `backend/app/schemas/crm_weekly_plan.py`（提交、报告、支持需求、模板、配置）
- `backend/app/api/routes/crm/weekly_plan/router.py`（填写端与管理端路由）与 `backend/app/api/admin_routes/weekly_plan.py`（超级管理员管理操作接口）
- `backend/app/services/crm_weekly_plan_service.py`（周期、提交、版本快照、锁定、状态派生）
- `backend/app/services/crm_weekly_plan_form_service.py`（表单上下文：草稿、可填状态、实体选择器；回款不预填）
- `backend/app/services/crm_weekly_plan_ai_service.py`（个人 AI 与团队 AI 实现保留、本期默认关闭；负责人报告成员摘要：事实包、复述校验、失败回退）
- `backend/app/services/crm_weekly_plan_report_service.py`（填写情况 / 回款 / 支持需求汇总、成员摘要写入、报告拼装与发布快照）
- `backend/app/services/crm_weekly_plan_card_service.py`（今日重点卡片区块：仅销售填写入口；不返回报告入口 / 未填名单）
- `backend/app/services/crm_weekly_plan_notify_service.py`（preview / 正式报告单独推送、周六未填自动提醒 IM；负责人接收人按部门从 `user_department_relation.is_leader=true` 解析并去重；CXO 接收人复用 `company_today_highlights.resolve_company_highlight_recipients`（与 CXO 今日重点同一名单）；复用现有 notification 场景/策略/投递链路与 `utils/im_applink.py` 链接）
- `backend/app/services/notification_registry.py`：登记 `weekly_plan_remind`（未提交的应填人本人）与 `weekly_plan_report`（部门负责人；正式版另含 CXO）两个场景，入口为 `crm_weekly_plan_tick` 派发的 Celery 任务，不开放 `/notification/push` 类型；总开关 `SALES_WEEKLY_PLAN_ENABLED`，无偏好、不计费；`GET /notification/scenes` 可见，`docs/notification-admin-api/examples.json` 同步
- `backend/app/tasks/cron/weekly_plan.py`（tick + open / preview_report / preview_push / remind / lock / report / report_push 子任务与 AI 补跑）
- `backend/app/celery.py`（注册 tick）
- `backend/app/core/config.py`（开关、cron、TTL 配置）
- 今日重点卡片接入：仅 `backend/app/services/sales_today_highlights.py`（及 `today_highlights_wecom.py` 渲染）在销售个人卡片组装时调用卡片区块服务，返回填写入口；`department_today_highlights.py` / `company_today_highlights.py` 不接入周计划区块（报告改由独立推送）。现有 `SALES_HIGHLIGHTS_NEXT_WEEK_PLAN_ENABLED` 与 `build_sales_next_week_plan_url` 保留，新页面上线后改为新链接 `build_sales_weekly_plan_url(period_key)` 并下线占位页
- `backend/app/utils/push_page_urls.py`（填写链接 `/v2/weekly-plan/{period_key}`，以及报告推送链接 `/v2/weekly-plan/reports/{period_key}?report_type=&scope_type=&scope_id=` 构造）
- `backend/scripts/repair_weekly_plan_data.py`（内部人工修复脚本：默认 dry-run，实际写入需显式参数并记录审计日志；不开放 API / 前端入口；`exclude-owner` 仅限锁定前，锁定后拒绝以免名单与分母漂移；`rebuild-report` 默认只重建 `failed`，覆盖已发布报告必须显式 `--force-published`，审计日志标注 `force_published=true`）
- 模板 v1 与默认节奏通过迁移 / 初始化命令写入 `crm_weekly_plan_template` 与 `crm_weekly_plan_config`，后续由人工后台维护
- `backend/app/utils/im_applink.py`（复用，新增表单链接构造）
- 前端工作台仓库（与 `/v2/today-highlights` 同一仓库）：`src/app/(main)/v2/weekly-plan/`（列表页 + `[period_key]` 表单 / 详情页，带 `owner_id` 时为成员计划只读详情 + `reports` 报告列表页 + `reports/[period_key]` 报告详情页），并在工作台导航新增统一「周计划」入口（按角色展示我的 / 团队 / 公司视图，不单独设置「周度报告」入口）；请求封装放该仓库 `src/api/weeklyPlan.ts`（沿用 `src/api` 约定，不是 `src/services`）；本仓 `frontend/` 为 RAG 控制台，不含 CRM 页面。页面契约见 `tsd/2026-12-18-sales-weekly-plan-frontend.md`
- 运营只读查看全员计划：本期前端不做运营配置 / 补录页面；运营复用现有 `/submissions` 与 `/submissions/detail`，按当前用户角色返回全员只读计划，不新增管理端接口

## 14. 迁移与灰度

1. 模型与 Alembic 迁移同批提交：tidb 与 postgresql 两个 `versions/` 目录各一份迁移，revision id 用 `alembic revision` 或 `secrets.token_hex(6)` 生成，`down_revision` 指向各自当前 head；建表顺序按 §3。
2. 默认模板 v1、配置表默认行与下一个周期行由 `admin/weekly-plan/periods/ensure` 补齐，避免空窗。
3. 迁移 `weekly_plan_row_ext_and_option_labels`（tidb `e3bd400ddf95` / postgresql `b44b271ee5a5`）：`crm_weekly_plan_item`、`crm_weekly_support_request` 增加可空列 `values_ext_json`；并把库内已有模板 `schema_json` 的字符串 options 改写为 `{value, label}`（downgrade 反向还原）。
4. 灰度：`SALES_WEEKLY_PLAN_ENABLED=False` 默认关闭；单租户（单部署）先开，观察一周填写率与 AI 失败率。
5. 回滚：关闭开关 + 停 beat 任务，表保留不删。

## 15. 验收与验证

| # | 验收项 |
| --- | --- |
| A1 | 开关关闭时无任何新表读写、无卡片区块输出 |
| A2 | tick 重跑同一时间点不重复生成报告（`task_log` 幂等命中 `skipped`） |
| A3 | 草稿不增加填写率；提交后 owner.state 与统计一致；重提产生新版本 |
| A4 | 锁定后销售提交返回 `PERIOD_LOCKED` 且无写入；本期不提供管理员补录接口，报告正文不会被接口改写 |
| A5 | 汇总：仅已回款跨人求和；未回款 / 逾期 / 未开票按人并列、不合计，界面标注「各成员自填，未去重」 |
| A6 | AI 输出中伪造 evidence id 与不一致金额被丢弃，报告仍可生成 |
| A7 | 越权访问子树外成员返回无权限；填写与报告链接不带 token，未登录先走登录态 |
| A8 | 周中改模板配置，当期校验仍用冻结版本，下一周期生效 |
| A9 | 本期无支持需求处理接口（受理 / 处理 / 解决 / 转任务 / 相似需求）；支持需求以 `pending / not_required` 只读清单进入报告 |
| A10 | 本期提交不生成个人 AI。成员摘要失败时回退规则摘要，负责人报告仍发布 |
| A11 | 未提交成员不产生金额行，报告显示「未提交 / 无数据」，不显示 0 或上期值 |
| A12 | 正式报告发布后再读取返回的 `markdown / metric_json / support_requests` 与发布时一致，不实时重算；锁定后排除成员返回 409 `PERIOD_LOCKED`；锁定前被排除的已提交成员不出现在报告任何区块与 `/support-requests` |
| A13 | 自定义字段未映射 `semantic_role` 时被排除在事实包与 AI 输入之外 |
| A14 | 金额汇总只依据 `semantic_role` + `agg_tag`，改字段名或调整字段顺序不影响汇总结果 |
| A15 | 未提交成员的 `plan_status` 为空，不被计为 `no_commitment`，只出现在未填名单 |
| A16 | 报告页两个时间（数据截止 / 首次发布）独立可读 |
| A17 | 回款四个数字只来自 `crm_weekly_plan_submission`，系统未对任何 CRM / 财务表发起写操作 |
| A18 | 接口层与 service 层唯一写入口均拦住销售在锁定后的金额/计划写入；DB 侧无销售直写通道 |
| A19 | 锁定后无任何写入通道（无补充说明接口）；本期无管理员补录接口与前端入口，运营可只读查看所有人填写的计划且无写入接口 |
| A20 | 列表页接口按 `owner_id = 当前用户` 过滤，分页与倒序正确，历史周期进入只读态 |
| A21 | 全站检索无跨字段合计（未开票 / 未回款 / 逾期任何组合求和均不存在） |
| A22 | 每次提交 / 更新提交追加一条 `submission_version` 快照，旧版本可查且不可改 |
| A23 | 支持需求按稳定 id 更新：带 `id` 原地更新、未带回的删除、空 body 重新提交保持原行；不做跨周需求链；关联客户/商机可空 |
| A24 | 卡片区块只返回销售填写入口，不返回报告入口或未填名单；卡片区块异常时返回空列表，不阻塞既有卡片；preview / formal 报告由独立推送任务发送 |
| A25 | 并发提交返回 `VERSION_CONFLICT` 且不覆盖已保存版本；金额为负返回 422；`overdue_amount > outstanding_amount` 不拦截、不提示 |
| A26 | 报告读取不修改 `crm_weekly_plan_report`，不返回 `latest_*` / `delta`；成员摘要复用冻结快照 |
| A27 | 模板核心字段删除/改类型被拒绝；自定义无 `semantic_role` 字段只原文展示、不进事实包 |
| A28 | 已提交后 `PUT /submissions/{id}` 返回 `ALREADY_SUBMITTED`；更新提交保持 `submitted` 状态、`first_submit_at` 不变、`submit_at` 更新，产生新版本；本期不重跑个人 AI |
| A29 | `GET /submissions/{id}/versions` 返回全部提交 / 更新版本，旧版本不可改；报告 `amount_traces` 可追溯到提交人与版本 |
| A30 | tick 每轮先 ensure；首次部署无 period 时自动补周期与默认模板/配置；`published` 报告重建被拒绝 |
| A31 | 周日 14:00 按部门并发生成 preview 固定快照、15:00 仅推送该部门负责人；preview 无刷新接口、不返回实时填写状态；周一 09:00 正式报告按部门独立推送负责人，并向 CXO 推送简化版正式报告（CXO 接收人复用 `resolve_company_highlight_recipients` 与 CXO 今日重点同一名单），不随今日重点卡片；负责人接收人按部门从 `user_department_relation.is_leader=true` 解析并去重 |
| A32 | 周六 09:00 自动提醒：仅未提交应填人（`pending / draft`，排除已提交与 `excluded`；含团队负责人本人 owner 行）收到含填写链接 `/v2/weekly-plan/{period_key}` 的 IM；已提交者不提醒；每人每周期最多一次；重试不越过 `lock_at`；负责人不因团队成员未提交收到提醒；无负责人催办接口 |
| A33 | 本期本人计划详情 `ai_analysis` 为 `null`；负责人版报告返回 `member_ai_summaries` 成员计划/支持摘要，并可按 `owner_id` 查看成员计划详情；CXO 报告 `member_ai_summaries` 为空；报告 `team_ai_analysis` 为 `null` |
| A34 | 不新增管理端接口：`biz_admin`、`sys_admin` 角色通过现有 `/submissions` 与 `/submissions/detail` 按角色只读查看所有人填写的计划列表与详情（金额、计划、支持需求），非本人只读不返回个人 AI；无任何补录写入接口 |
| A35 | 工作台统一「周计划」入口可进入列表与详情；当前周期未锁定即可保存草稿、提交与更新提交，锁定后整页只读；当前周期 `scheduled` 时列表有可填行且不混入下一周期；模板与节奏配置人工维护（无运营配置页面） |
| A36 | `plan_status=no_commitment` 的提交：报告成员明细展示原因分类；后续开启 AI 时 `plan_quality` 为空、不判 `fail / warn` |
| A37 | `metric_json` 只含应填 / 已填 / 未填与名单、回款原始数、支持需求清单与类型计数；不含 §9.1 列出的已移除指标 |
| A38 | 正式报告生成不依赖个人 AI。负责人版为已提交成员生成摘要；摘要失败回退规则摘要，报告仍发布。CXO 版不写成员摘要 |
| A39 | preview / 正式报告推送的负责人接收人按部门从 `user_department_relation.is_leader=true` 解析并去重，只保留有有效系统账号的负责人，不要求该部门为负责人主部门（主部门在 A、同时负责 B 的负责人收 A、B 两份报告并均可查看），同一负责人同一报告范围不重复发送；CXO 正式报告接收人复用 `company_today_highlights.resolve_company_highlight_recipients`（与 CXO 今日重点同一名单） |
| A40 | 同一负责人管理多个部门时按部门分别生成报告、不自动合并；推送链接与报告列表跳转携带 `period_key / report_type / scope_type / scope_id`；`/reports/mine` 只返回当前用户有权限的报告，同一周期同一范围只返回一条（正式版已发布优先，否则 preview），多部门按 scope 各一条 |
| A41 | 模板 v1 与默认节奏由迁移 / 初始化命令写入；人工修复脚本默认 dry-run 并记录审计日志，不开放业务 API / 前端入口；脚本锁定后拒绝 `exclude-owner`；重建已发布正式报告需 `--force-published` 并在审计日志标注 |
| A42 | 团队负责人本人生成 1 条 owner 行（按主部门归属，兼管多部门不重复；负责人身份由 `user_department_relation.is_leader=true` 识别）；负责人可从工作台「周计划」入口填写 / 提交本人计划，本人提交计入所属团队填写率与报告；未提交时同样进入周六未填提醒范围；本人详情本期不展示个人 AI |
| A43 | preview / 正式报告按部门并发 fan-out 生成：每个部门独立任务 / 事务 / 重试 / 发布 / 推送，单部门失败或超时不阻塞其他部门；团队 AI 按部门独立生成 |
| A44 | 周计划计划项 / 支持需求自动抽取任务本期不实现、不设计，后续由 Aldebaran 服务开发；Autoflow 仅提供结构化数据、稳定 `item_id` / 支持需求 id 与只读查询 |
| A45 | 卡片、周六提醒与 `/admin/weekly-plan/links/issue` 返回的填写链接均为 `/v2/weekly-plan/{period_key}`，不带 token；`/link/{token}` 等已移除接口不再注册 |
| A46 | 应填名单 = 组架有效关系的全部成员（无效关系=离职不纳入）；未开通系统账号者以 `crm_user_id` 占位计入应填、`has_account=false`，不收推送与周六提醒；锁定前开通账号后自动换绑可填写，锁定后不再换绑；报告 `missing_with_account / missing_without_account` 分别给出两组人数，名单行带 `has_account`，Markdown 分开列出 |
| A47 | 名单外的有效系统用户当前周期未锁定时可打开填写页保存草稿或直接提交，首次保存补建 `in_roster=false` 的 owner 行（部门取组架主部门，否则「未归属部门」）；应填、已填、未填与 `period.expected_count` 不受影响；报告 `extra_submitted / extra_submitted_owners` 单列名单外提交，成员明细带 `in_roster`，内容照常展示；未归属部门只出现在 CXO 报告与运营视图；名单外的人不收周六提醒 |

## 16. 风险

| 风险 | 缓解 |
| --- | --- |
| 回款数据全靠手填导致报告可信度依赖销售 | D1/D5 已定独立手填；报告逐项标注「销售填报」并带提交人、提交时间与版本；金额只做格式与非负校验 |
| 填写率低 | 卡片区块入口 + 最少 1 条计划或显式无承诺 + 负责人可见未填名单 |
| AI 幻觉伤信任 | 证据白名单 + 数字不入模 + 类型标注 + 证据全丢写占位 |
| 累计金额被误加 | `agg_tag` 白名单 + 汇总函数抛错 |
| 周一集中跑批打满模型配额 | 单人分析分散到提交后，tick 只补 24h 内失败（最多 3 次） |
| 模板周中变更导致同期数据分裂 | 周期冻结模板版本 |
| 既有卡片链路改动影响线上触达 | 卡片区块为可选渲染，无内容或服务异常时返回空列表，不阻塞既有卡片发送 |
