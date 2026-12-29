# 技术规格说明书：周跟进总结接入 Replay 拜访节点

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-29 |
| 变更窗口 | 2026-12-29 |
| 前置说明书 | `tsd/2026-12-15-weekly-followup-claims-integration.md` |
| 对应 FSD | `fsd/2026-12-29-weekly-followup-replay-visit-nodes.md` |
| 关联服务 | backend；租户库 `crm_deal_replay_nodes`（上游写入） |
| 关联功能模块 | `crm/weekly_followup`、`core/config` |

用户可见行为见对应 FSD。无新接口、无前端协议变化、无 Autoflow 自建表或迁移。`crm_deal_replay_nodes` 已存在于部分租户库，本次只读映射。

## 1. 设计决策

| # | Decision |
| --- | --- |
| D1 | **读取方式**：直接只读租户库 `crm_deal_replay_nodes`，对齐 `crm_entity_insight`。当前 Autoflow 没有 Replay 批量查询接口，不新增 Aldebaran 调用。 |
| D2 | **对齐键**：周跟进 `opportunity` → Replay `DEAL`，`account` → `ACCOUNT`，`entity_id` 相等。`partner` / `lead` 不查。 |
| D3 | **周对齐**：只取 `node_type='VISIT'` 且 `timestamp` 落在周跟进 `[week_start 00:00, week_end+1 00:00)` 的节点。不读 `WEEKLY_REVIEW`，不用 `review_payload.week_label`。同一实体本周多条 VISIT 时保留全部诊断（最多 5 条），阶段/健康度/风险取 `timestamp` 最新的一条；`timestamp` 相同则取 `step_no` 更大的一条。禁止用上周节点填补本周空缺。 |
| D4 | **与 claims 叠用**：`CRM_WEEKLY_FOLLOWUP_CLAIMS_ENABLED` 与本次开关独立。claims 全覆盖仍跳过实体 LLM，但要把最新拜访节点诊断和延续风险并入确定性 `progress` / `risks`。其余走 LLM 的实体把拜访节点块注入 prompt。 |
| D5 | **软降级**：开关关闭、表不存在、查询异常、实体无节点，一律当该实体没有 Replay 拜访节点，不阻断 `generate_weekly_followup`。 |
| D6 | **范围**：只 enrich 本周有拜访记录的实体。不把「仅有 Replay 节点、本周无拜访记录」的实体写入 `crm_weekly_followup_entity_summary`。不改明细表结构，不新增列表字段。 |
| D7 | **灰度**：`CRM_WEEKLY_FOLLOWUP_REPLAY_ENABLED=False`。 |

## 2. 配置

`backend/app/core/config.py` 新增：

| 环境变量 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `CRM_WEEKLY_FOLLOWUP_REPLAY_ENABLED` | `bool` | `False` | 周跟进生成是否读取本周窗口内的 Replay `VISIT` 节点 |
| `CRM_WEEKLY_FOLLOWUP_REPLAY_STALL_DAYS` | `int` | `7` | Rollup 将最新拜访节点 `days_since_last_objective >=` 该值视为停滞关注 |

## 3. 数据

只读模型 `CRMDealReplayNode`，表名 `crm_deal_replay_nodes`。查询用到的列：

| 列 | 用途 |
| --- | --- |
| `entity_type` / `entity_id` | 对齐商机/客户 |
| `node_type` | 只取 `VISIT` |
| `timestamp` / `step_no` | 按周跟进周界过滤；同实体先按时间、再按 `step_no` 取最新状态 |
| `node_diagnosis` | 一句话诊断 |
| `inferred_stage` / `health_score` / `risk_level` | 阶段、健康度、风险等级，仅作归纳证据。关注名单对 `risk_level` 做大小写不敏感匹配 `High` / `Critical` |
| `days_since_last_objective` | 距上次有效客情天数，供停滞名单 |
| `carried_risks` | 延续风险，最多取 3 条 |
| `node_detail` | `recommended_actions` 最多取 2 条 |

`backend/app/alembic/external_tables.py` 将 `crm_deal_replay_nodes` 列入 `EXTERNAL_TABLES`。不读 `crm_deal_replay_snapshots`，不读 `WEEKLY_REVIEW`。

查询：按本周拜访收集到的 opportunity_id、account_id 批量 `IN` 查询，主线程完成后再进入 LLM 线程。表不存在时捕获异常并返回空映射。

## 4. 代码落点

| 职责 | 位置 |
| --- | --- |
| 开关与停滞天数 | `backend/app/core/config.py` |
| 只读模型 | `backend/app/models/crm_deal_replay_node.py` |
| 外部表登记 | `backend/app/alembic/external_tables.py` |
| 批量读取与字段裁剪 | `backend/app/services/crm_weekly_followup_replay.py`：`load_replay_visit_nodes`、`format_replay_visits_for_prompt`、`merge_replay_visit_into_summary`、`build_rollup_replay_watchlist` |
| 生成主路径 | `backend/app/services/crm_weekly_followup_service.py`：在 claims 批量查询之后加载本周 VISIT 节点；实体 prompt / claims 确定性组装 / rollup prompt 接入 |
| 单测 | `backend/tests/test_crm_weekly_followup_replay.py` |

### 4.1 实体 Layer 1

对 `grouped` 中每个实体：

1. 商机继续按现逻辑取 `claims_by_opp_id`。
2. 用 `(entity_type, entity_id)` 取本周 VISIT 聚合结果。
3. 若 `opp_claims` 存在且本周拜访全部被 claims 覆盖：调用现有 `_compose_entity_summary_from_claims`，再 `merge_replay_visit_into_summary`。合并规则：
   - 写入前去掉 `node_diagnosis` / `carried_risks` 中的 `[依据: ...]` 和 `[RISK-xx]` 前缀。
   - `progress`：原 claims 进展后追加最新 `node_diagnosis`（诊断已包含在进展中则不重复）。总长仍按 120 字；两侧都超长时对半分配预算，较短一侧完整保留，不整段丢掉 claims。
   - `risks`：原 claims 风险后追加最新节点 `carried_risks` 去重条目；无风险且节点也无延续风险时保持空串。总长仍按 120 字；预算分配与进展相同。
   - 跳过实体 LLM 的条件不变。
4. 否则构建实体 prompt：在现有 claims 块和拜访摘要之外增加「本周 Replay 拜访节点」块，内容包括本周各次拜访诊断、最新阶段/健康度/风险等级、距上次有效客情天数、最多 3 条延续风险、最多 2 条建议动作。客户实体无 claims 时同样注入该块。
5. `evidence_record_ids`、评论 upsert、负责人、预测字段保持原逻辑。

### 4.2 Rollup Layer 2

`_build_rollup_prompt` 在现有 claim 集群后追加 Replay 关注名单：本 scope 内最新拜访节点 `risk_level` 大小写不敏感地为 `High` 或 `Critical`，或 `days_since_last_objective >= CRM_WEEKLY_FOLLOWUP_REPLAY_STALL_DAYS` 的实体。商机名单写成 `客户 / 商机`，客户写客户名；列出风险等级、停滞天数，最多 6 条，按停滞天数降序、再按名称。无命中则不追加。

实体行：若已有 Layer 1 `entity_summary`，claims 全覆盖分支和「有拜访节点」分支都复用该汇总；拜访诊断尚未出现在进展或风险中时，再追加 `[拜访诊断]`。开关关闭或该实体无拜访节点时，claims 全覆盖仍只复用汇总，与改前一致。四段 150 字约束和对外阶段分类文案不改。

仅 `company` scope、不生成部门明细时，仍加载本周 VISIT 节点供公司 rollup 使用。

### 4.3 进行中周

`week_range_mode=in_progress` 时，只取已经落在当前周界内的 VISIT 节点。没有节点则走 claims / 拜访原文。不回看上周节点，也不改用 `WEEKLY_REVIEW`。

## 5. 这次不改

- 周跟进查询、筛选、导出、评论、已阅、负责人参与度统计。
- 拜访质量评估、拜访复盘、日报红黄绿灯、Review `ai_stage` / `ai_commit`。
- claims 接口、claims 开关默认值、claims Top-N。
- 周跟进明细表结构、计费口径、空周「本周没有跟进记录」。
- 不把 Replay 的 `S1`/`S3` 阶段名写进对外汇总的阶段分类。
- 不读取、不引用 `WEEKLY_REVIEW` 节点及其 `review_payload`。

## 6. 验收对应的验证

`cd backend && TIDB_DATABASE=test_db ./.venv/bin/pytest -v tests/test_crm_weekly_followup_replay.py tests/test_crm_weekly_followup_claims.py`

单测覆盖：开关关闭不读表；表缺失或查询失败返回空；按周跟进周界命中本周 VISIT、丢弃上周节点和 `WEEKLY_REVIEW`；同 timestamp 时按 `step_no` 取最新；claims 全覆盖时合并诊断与延续风险，且 claims 已占满 120 字时诊断和延续风险仍保留；诊断超过 120 字时 claims 进展仍保留；延续风险去掉内部依据号后 claims 风险仍保留；小写 `high` 进入关注名单；商机名单使用 `客户 / 商机`；claims 汇总未含诊断时 rollup 补 `[拜访诊断]`；实体 prompt 含拜访节点块；客户实体可注入；partner 不查；无节点时 prompt 与 claims 现状一致。
