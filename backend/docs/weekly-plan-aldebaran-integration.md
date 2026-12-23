# 销售周计划 × Aldebaran 抽取对接说明

| 项 | 内容 |
| --- | --- |
| 读者 | Aldebaran 后端（周计划计划项 / 支持需求抽取、转任务开发） |
| 数据归属 | Autoflow（采集、周期、名单、报告）；Aldebaran 只读周计划数据，抽取结果写自己的表 |
| 关联文档 | `fsd/2026-12-17-sales-weekly-plan.md`、`tsd/2026-12-17-sales-weekly-plan.md`（D14 / D34 / A44） |
| 现状 | Autoflow 侧数据结构、锁定快照、稳定 id 已就绪；抽取由 Aldebaran 周一定时任务自行触发；抽取完成不单独推送卡片，统一由今日重点覆盖（见 §7、§8） |

## 1. 边界

- 周计划由销售在 Autoflow 填写，每周一 00:00（租户时区）锁定后整表只读。
- Aldebaran 负责：读取**已锁定周期**的计划事项与支持需求 → 抽取 / 归类 / 转任务候选 → 写入自己的抽取结果表。
- Aldebaran **不得**写任何 `crm_weekly_plan_*` / `crm_weekly_support_request` 表（含支持需求 `status`），也不调用会产生副作用的管理操作接口（如 `POST /admin/weekly-plan/periods/ensure`，它会建周期与名单）。
- 支持需求的受理 / 处理 / 转任务状态机本期在 Autoflow 不存在，由 Aldebaran 设计；Autoflow 现有 `status` 只有 `pending`（需要支持）/ `not_required`（仅记录困难）。
- 部署为一库一租户：周计划表与 `crm_skill_extract_items`、`user_profiles` 在同一个租户库（Aldebaran 的 `CRM_DB` 连接）。

## 2. 时间线与读取时机

默认节奏（`crm_weekly_plan_config`，租户时区，可人工改库调整）：

| 时点 | 动作 |
| --- | --- |
| 周五 00:00 `open_at` | 开窗，生成应填名单 |
| 周六 09:00 `remind_at` | 提醒未提交者 |
| 周日 14:00 / 15:00 | 负责人 preview 报告生成 / 推送 |
| **周一 00:00 `lock_at`** | **锁定**：`period.status` 置 `locked`，冻结名单、应填人数与提交 |
| 周一 00:30 `report_at` | 正式报告生成 |
| **周一 Aldebaran 抽取** | Aldebaran 自有定时任务，须在今日重点推送（`CRM_TODAY_HIGHLIGHTS_CRON`，默认每天 08:00）及其前置数据任务之前完成 |
| 周一 08:00 | 个人今日重点卡片推送，读取当天抽取结果 |
| 周一 09:00 `report_push_at` | 正式报告推送 |

锁定由 Autoflow 每 5 分钟一次的 tick 执行，实际落库可能比 `lock_at` 晚几分钟。**判断能否读取请以库里 `crm_weekly_plan_period.status = 'locked'` 为准**，不要只比较时间；未锁定时稍后重试。

触发方式（已定）：Aldebaran 周一定时任务自行扫描 `status = 'locked'` 且尚未抽取的周期，建议排在 `lock_at` 后 ≥ 30 分钟；Autoflow 不投递锁定事件，也不提供触发接口。

周期键含义（以 `2026-W51` 为例）：

| 字段 | 示例 | 含义 |
| --- | --- | --- |
| `period_key` | `2026-W51` | 填写周（ISO 周，周一 12-14 ~ 周日 12-20） |
| `plan_week_key` | `2026-W52` | 计划所针对的下一周（12-21 ~ 12-27） |
| `report_date` | `2026-12-20` | 回款数据截止日（填写周周日），抽取结果的 `report_date` 建议用它 |
| `lock_at` / `data_cutoff_at` | `2026-12-20T16:00:00Z` | 均为 UTC 存储 |

## 3. 数据表与关系

```text
crm_weekly_plan_period (1) ──< crm_weekly_plan_owner      (period_id, owner_id 唯一)
                       (1) ──< crm_weekly_plan_submission (period_id, owner_id 唯一)
crm_weekly_plan_submission (1) ──< crm_weekly_plan_item
                           (1) ──< crm_weekly_support_request
                           (1) ──< crm_weekly_plan_submission_version (每次提交一行快照)
```

### 3.1 `crm_weekly_plan_period`

| 字段 | 说明 |
| --- | --- |
| `id` | 周期 id |
| `period_key` / `plan_week_key` / `report_date` | 见 §2 |
| `status` | `scheduled` / `open` / `locked` |
| `template_version` | 本周期冻结的表单模板版本（`crm_weekly_plan_template.version`） |
| `expected_count` | 锁定时冻结的应填人数 |

### 3.2 `crm_weekly_plan_owner`（周期 × 人）

| 字段 | 说明 |
| --- | --- |
| `owner_id` | 有系统账号时为 `users.id`（**带连字符的 UUID 字符串**）；没开通账号的占位行为 `crm_user_id`（这类人不可能有提交） |
| `crm_user_id` | 组架里的 CRM 用户 id |
| `has_account` | 是否有有效系统账号 |
| `in_roster` | 是否在组架应填名单内；名单外自行填写的人为 `false`（照常有提交，应纳入抽取） |
| `excluded` / `excluded_reason` | 锁定前被人工排除（如离职），**抽取应跳过** |
| `dept_id` / `dept_name` | 统计归属部门快照；没有部门的为空 id + `未归属部门` |
| `is_leader` | 是否团队负责人本人 |
| `state` | 锁定后：`submitted` / `missing` |

### 3.3 `crm_weekly_plan_submission`（一人一周一行）

| 字段 | 说明 |
| --- | --- |
| `id` | 提交 id |
| `owner_id` / `owner_name` / `dept_id` | 同 owner |
| `status` | `draft` / `submitted`；**只抽 `submitted`**，锁定时仍为草稿的视为未提交 |
| `version` | 乐观锁版本，每次写 +1（草稿保存也会 +1） |
| `plan_status` | `planned` / `no_commitment`（本周无可承诺计划，此时无计划事项） |
| `plan_status_reason` | `no_commitment` 的原因：`no_opportunity` / `leave` / `role_change` / `other` |
| `no_support_needed` | 勾选「暂无困难或支持需求」，此时无支持需求行 |
| `received_amount` / `outstanding_amount` / `overdue_amount` / `unbilled_amount` | 回款四项，Numeric(18,2)，手填 |
| `values_ext_json` | 提交级模板自定义字段（非 repeatable 模块中的自定义字段，按字段 `key` 存值；默认模板为空） |
| `first_submit_at` / `submit_at` / `locked_at` | UTC |
| `amended_by` / `amend_reason` | 仅修复脚本改过时有值（见 §6） |

### 3.4 `crm_weekly_plan_item`（下周计划事项，每份最多 10 条）

| 字段 | 说明 |
| --- | --- |
| `id` | **稳定计划事项 id**，抽取与后续完成度评估都按它关联 |
| `submission_id` / `seq` | 所属提交与顺序（0 起） |
| `entity_type` / `entity_id` / `entity_name` | 归一后的关联对象：`opportunity` / `account` / `none` |
| `account_id` / `account_name` | 关联客户（可空） |
| `opportunity_id` / `opportunity_name` | 关联商机（可空；有商机必有客户，且商机属于该客户） |
| `action` | 计划动作（必填文本） |
| `expected_result` | 预期结果（必填文本） |
| `priority` | `high` / `medium` / `low` |
| `milestone_date` / `milestone_text` | 关键节点日期与说明（可空） |
| `values_ext_json` | 本行模板自定义字段（`next_plan` 模块中的自定义字段；可空） |

### 3.5 `crm_weekly_support_request`（困难与支持需求，每份最多 10 条）

| 字段 | 说明 |
| --- | --- |
| `id` | **稳定支持需求 id** |
| `submission_id` / `period_key` / `owner_id` / `seq` | 归属 |
| `entity_*` / `account_*` / `opportunity_*` | 同计划事项 |
| `difficulty_text` | 业务困难及缺口（必填文本） |
| `needs_support` | 是否需要管理者支持；`false` 表示只记录困难 |
| `needs_cross_team` | 是否需要跨团队支持（仅 `needs_support=true` 时可能为真） |
| `support_types` | JSON 数组，取值 `product` / `technical` / `business` / `management` / `resource` / `other` |
| `urgency` | `high` / `medium` / `low` |
| `expect_date` | 期望解决日期（可空） |
| `extra_note` | 补充说明（可空） |
| `status` | `pending`（`needs_support=true`）/ `not_required`；Autoflow 不会再改它 |
| `values_ext_json` | 本行模板自定义字段（`support` 模块中的自定义字段；可空） |

枚举值以周期冻结的模板 `crm_weekly_plan_template.schema_json` 为准（按 `semantic_role` 找字段的 `options`）；上表为默认模板 v1。`options` 为 `[{"value", "label"}]`，库里存的是 `value`，给模型或报告展示时用 `label` 翻译（如 `management` → 「管理层介入」）。自定义字段的含义同样查模板：按 `values_ext_json` 的 key 在对应模块里找字段的 `label` / `type`；无 `semantic_role` 的自定义字段只作原文参考。

### 3.6 `crm_weekly_plan_submission_version`（提交快照）

每次「提交 / 更新提交」写一行，`snapshot_json` 含当时完整的回款、`plan_items`、`support_requests`（字段同上表，自定义字段键名为 `values_ext`；id 为带连字符字符串）。锁定后最后一行就是最终提交内容。需要追溯销售改过什么时可用，日常抽取读 §3.4 / §3.5 实表即可。

## 4. 取数口径

一个周期需要抽取的范围：

1. 周期 `status = 'locked'`；
2. 提交 `status = 'submitted'`；
3. 对应 owner `excluded = false`；
4. **不按 `in_roster` 过滤**：名单外自行填写的人同样是真实计划，照常抽取（报告里也会展示）；如需区分，带上 `in_roster` 标记。

示例 SQL（TiDB）：

```sql
-- 1) 已锁定周期
SELECT id, period_key, plan_week_key, report_date, template_version
FROM crm_weekly_plan_period
WHERE period_key = '2026-W51' AND status = 'locked';

-- 2) 有效提交 + 人员归属 + oauth_user_id
SELECT s.id AS submission_id, s.owner_id, s.owner_name, s.version, s.submit_at,
       s.plan_status, s.plan_status_reason, s.no_support_needed,
       o.dept_id, o.dept_name, o.is_leader, o.in_roster,
       up.oauth_user_id, up.crm_user_id
FROM crm_weekly_plan_submission s
JOIN crm_weekly_plan_owner o
  ON o.period_id = s.period_id AND o.owner_id = s.owner_id
LEFT JOIN user_profiles up
  ON up.user_id = REPLACE(s.owner_id, '-', '') AND up.is_active = 1
WHERE s.period_id = :period_id
  AND s.status = 'submitted'
  AND o.excluded = 0;

-- 3) 计划事项 / 支持需求
SELECT * FROM crm_weekly_plan_item
WHERE submission_id IN (:submission_ids) ORDER BY submission_id, seq;

SELECT * FROM crm_weekly_support_request
WHERE submission_id IN (:submission_ids) ORDER BY submission_id, seq;
```

## 5. id 与身份映射（易踩坑）

- **UUID 存储格式不统一**：`id` / `period_id` / `submission_id` 等 GUID 列在 TiDB 中是 `CHAR(32)` 无连字符十六进制；`owner_id` 是字符串列，存的是**带连字符**的 UUID；`snapshot_json` 与 Autoflow API 输出也是带连字符。跨表比较请统一归一（SQL 用 `REPLACE(x, '-', '')`，Python 用 `str(UUID(x))` 或 `.hex`）。PostgreSQL 部署为原生 `uuid` 类型。
- **人员 id**：周计划用系统账号 `users.id`；Aldebaran 抽取表的 `subject_id` / `recipient_user_id` 用 `oauth_user_id`，经 `user_profiles(user_id → oauth_user_id)` 转换（见 §4 SQL）。查不到 `oauth_user_id` 的人请记录告警并跳过推送类动作，不要回落成 `owner_id`。
- **CRM 对象**：`account_id` / `opportunity_id` 为 CRM `unique_id`，与 `crm_opportunity.unique_id` 等一致，可直接关联。
- **部门负责人**：如需把支持需求派给负责人，口径与 Autoflow 报告一致：`user_department_relation.is_leader = true` 且有有效系统账号；**非主部门的负责人同样算该部门负责人**；部门范围 / 名称取 `department_mirror`。

## 6. 稳定性与幂等

- **周期内 id 稳定**：锁定前销售修改时，前端回传原 `id` 原地更新；删除的条目会物理删除；新增条目生成新 id。锁定后计划事项与支持需求**不再变化**。
- **跨周无关联**：每周的计划事项 / 支持需求都是新行，本期没有「上周延续」链路字段；跨周归并如有需要由 Aldebaran 自行判断（如按 `opportunity_id` + 文本相似度）。
- **锁定后唯一的改动来源**：内部修复脚本 `patch-submission`，只改回款四项与 `plan_status` / `plan_status_reason`，`version + 1`，`amended_by = 'repair_script'`，**不改计划事项 / 支持需求行，也不新增版本快照行**。抽取只依赖事项行时可忽略；若用到回款金额，以 `submission.version` 判断是否需要重算。
- **建议幂等键**：抽取结果按 `(period_key, item_id)` / `(period_key, support_request_id)` 去重，重复运行同一周期结果不变。

## 7. 抽取结果落库与展示（今日重点覆盖）

抽取完成**不单独推送卡片**，不调用 `POST /api/v1/notification/push`；结果写入 `crm_skill_extract_items`，由 Autoflow 现有个人今日重点卡片（「我的今日重点」）读取展示。卡片按以下条件取行，抽取结果必须满足才能出现：

| 条件 | 说明 |
| --- | --- |
| `report_date` | **= 卡片推送当天**（北京时间日期，如周一 `2026-12-21`），不是周计划的 `period.report_date`（周日）。希望在其他日子出现（如按 `milestone_date` 提前提醒）需按那天的日期另写行 |
| `subject_type` / `audience` | `USER` / `sales` |
| `subject_id` | 填写人 `oauth_user_id`（见 §5） |
| `item_type` | 只能用今日重点已支持的类型：`IMMEDIATE_ACTION`（「立即处理」）、`KEY_FINDING`（「关键发现」）；新类型不会被展示 |
| `status` / `is_deleted` | 非 `SUPERSEDED`、`is_deleted = 0` |

与现有日 skill 相同的展示过滤：

- `IMMEDIATE_ACTION` 须已绑定任务才展示：`payload.todo_id`、`payload.todo_ids` 或 `adopted_todo_id` 任一有值；
- `KEY_FINDING` 的 `payload` 中 `gap_only = true`、`not_formal_risk = true` 或 `risk_change = "unchanged"` 时不展示。

赞踩、采纳 / 转任务沿用今日重点现有链路，Autoflow 不为周计划另开接口。

其他字段建议：

| 字段 | 建议取值 |
| --- | --- |
| `source_kind` | `weekly_plan`（仅用于溯源，今日重点不按它过滤） |
| `source_report_unique_id` | `submission_id`（带连字符字符串） |
| `department_id` | `owner.dept_id` |
| `account_id` / `opportunity_id` | 取自计划事项 / 支持需求行 |
| `extract_key` | 计划事项 / 支持需求 id（32 位十六进制，长度 ≤ 64） |
| `unique_id` | 确定性键，如 `weekly_plan:{period_key}:{extract_key}:{report_date}` |
| `payload` / `card_links` | 与同 `item_type` 的现有日 skill 保持同一 schema；`payload` 另附 `period_key`、`plan_week_key`、`submission_version` 便于追溯 |

支持需求若要派给负责人，负责人侧今日重点（团队卡）同样只认现有类型与 `audience`，按团队卡已有口径写行。

## 8. Autoflow 配合事项

| 事项 | 结论 |
| --- | --- |
| 抽取触发 | Aldebaran 周一定时任务自行处理，Autoflow 无改动 |
| 卡片推送 | 不单独推送，由今日重点覆盖，Autoflow 无改动 |
| 采纳 / 转任务 / 赞踩 | 走今日重点现有链路，前提是使用已支持的 `item_type` |
| 报告展示处理状态 | 本期不做，报告仍只展示 `pending / not_required` 清单 |

如后续需要今日重点新增周计划专属区块或新 `item_type`，再在 Autoflow 另开 FSD / TSD。

## 9. 自测清单

1. 未锁定周期不抽取；锁定后重复运行结果不变（幂等）。
2. `excluded = true` 的人、`status = 'draft'` 的提交不进入抽取。
3. 名单外自行填写（`in_roster = false`）、`未归属部门` 的提交正常抽取。
4. `plan_status = 'no_commitment'` 的提交没有计划事项，不报错。
5. `no_support_needed = true` 的提交没有支持需求；`needs_support = false` 的困难不生成支持任务（或按 Aldebaran 设计只做记录）。
6. 关联商机的事项能带出客户与商机 id；`entity_type = 'none'` 的事项正常处理。
7. `owner_id`（带连字符）与 `user_profiles.user_id`（32 位十六进制）能正确关联到 `oauth_user_id`；查不到时有告警。
8. 抽取过程不写任何周期计划表。
9. 周一抽取在 08:00 今日重点推送前完成，`report_date` 为当天，结果出现在「我的今日重点」对应区块。
