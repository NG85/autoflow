# TSD：周跟进总结接入 `crm_deal_claim_ledger`（经 Aldebaran 批量接口）

| 要素 | 内容 |
|------|------|
| 日期 | 2026-12-15 |
| 状态 | Implemented（默认 Feature Flag 关闭，待按租户灰度） |
| 上游接口 | `Aldebaran` `POST /api/v1/opportunity/query/claims`（复用 `skill_deal_claims_service`） |

## 1. 业务目标与用户可见行为

`generate_crm_weekly_followup_summary` 在生成「周跟进总结」（实体明细 + 部门/公司级 4 段汇总）时，对关联了商机的跟进记录接入 `crm_deal_claim_ledger` 结构化声明，提升进展/风险识别精度与共性卡点归纳准确度，同时大幅缩减 LLM 调用次数与输入 token；在未启用开关或无 claim 数据租户保持零影响。

- **商机实体明细（`CRMWeeklyFollowupEntitySummary`）**：
  - 本周拜访已全部被 `crm_deal_claim_ledger` 覆盖的商机，直接基于结构化声明按 `claim_type` 去重组装 `progress` 与 `risks`，跳过单商机 LLM 调用；
  - 尚未进入日批 claim 表的当天新增拜访（如 `in_progress` 模式）自动走混合模式，以 claims 为底稿并保留未覆盖拜访原文补充，不再重读已被 `source_record_id` 覆盖的同源长文；
  - 纯客户（`account`）、合作伙伴（`partner`）、线索（`lead`）及无 claim 商机保持原路径；
  - `evidence_record_ids`、人工评论 `comments`、`is_first_visit` 与计费口径全部不变。
- **部门 / 公司级周汇总（`CRMWeeklyFollowupSummary`）**：
  - 代码层按 `claim_type` + `polarity` 确定性预聚合本周高频进展/卡点分布（按涉及客户数降序并附客户名），直接辅助管理层 4 段总结的第 2、3 段；
  - 有 claims 的商机复用实体明细 `progress / risks`（仅跑 `company` scope 无明细时用压缩声明），不再重塞全量原始拜访正文。

## 2. 设计决策

| # | Decision |
|---|----------|
| D1 | **数据来源（方案 1）**：通过现有 `aldebaran_client` 调用 Aldebaran 内部服务接口 `POST /api/v1/opportunity/query/claims`（与 `POST /api/v1/opportunity/query/amount` 同构，无需伪造 `oauth_user_id`），复用 Aldebaran 统一的过滤、排序、防穿越逻辑。 |
| D2 | **分批与软降级**：`AldebaranClient.query_opportunity_claims` 按 `batch_size=100` 分批请求并合并；任一批异常记录 warning 并软降级，绝不阻断 `generate_crm_weekly_followup_summary`。 |
| D3 | **Layer 1（商机实体明细，档位 B）**：对 `entity_type == "opportunity"` 且本周拜访**全部**已被 claims 覆盖的实体，直接通过 `_compose_entity_summary_from_claims` 按 `claim_type` 去重确定性组装 `progress` / `risks`（各 Top-3、≤120 字），**跳过 Layer 1 LLM 调用**；若仍有未覆盖的新拜访（如 `in_progress` 当天记录），则走混合 prompt（claims + 未覆盖拜访）；无 claims 商机与 `account / partner / lead` 实体保持原逻辑。 |
| D4 | **Layer 2（部门 / 公司 Rollup）**：新增 `_build_rollup_claim_clusters` 按 `claim_type` + `polarity` 确定性统计本周进展/卡点 Top-4 集群（按涉及客户数降序 + 客户名）注入 prompt；有 claims 的商机优先复用 Layer 1 精炼的 `[进展]/[风险]`（仅跑 `company` scope 无明细时用压缩 claims），不再重塞全量原始拜访正文。 |
| D5 | **灰度开关与兼容性**：`CRM_WEEKLY_FOLLOWUP_CLAIMS_ENABLED=False`、`CRM_WEEKLY_FOLLOWUP_CLAIMS_TOP_N_PER_OPP=8`、`ALDEBARAN_OPPORTUNITY_QUERY_CLAIMS_PATH="/api/v1/opportunity/query/claims"`；`evidence_record_ids`、`is_first_visit`、人工评论 `comments` 保留与计费逻辑不变。 |

## 3. 代码变更路径

- `backend/app/core/config.py`（开关、Top-N、接口路径）
- `backend/app/services/aldebaran_service.py`（`AldebaranClient.query_opportunity_claims`）
- `backend/app/services/crm_weekly_followup_service.py`（Layer 1 档位 B 确定性直出 + 未覆盖混合回落、Layer 2 预聚合集群 + 摘要复用）
- `backend/tests/test_crm_weekly_followup_claims.py`（4 组单测）

## 4. 验收与验证

| # | 验收项 |
|---|--------|
| A1 | `CRM_WEEKLY_FOLLOWUP_CLAIMS_ENABLED=False` 时行为与现网 100% 一致 |
| A2 | 开关开启 + 无数据/Aldebaran 接口异常时软降级回退原始拜访摘要，不阻断定时任务 |
| A3 | 商机实体全覆盖时直接由 claims 组装 `progress/risks` 跳过 LLM；存在未覆盖拜访时按 `record_id == source_record_id` 剔除同源拜访走混合 prompt；`evidence_record_ids` 仍含全部拜访 ID |
| A4 | Rollup prompt 包含按涉及客户数降序的结构化进展/卡点分布，且已覆盖商机不再重复塞原始拜访正文 |

- 验证命令：`cd backend && TIDB_DATABASE=test_db ./.venv/bin/pytest -v tests/test_crm_weekly_followup_claims.py tests/test_aldebaran_opportunity_forecast_batch.py tests/test_crm_weekly_followup_forecast_fields.py`（与 `test_visit_record_verify_optimization.py` 合计 **30 passed**）

## 变更记录

- 2026-12-15 feat(weekly-followup): 周跟进总结经 `aldebaran_client` 接入 `crm_deal_claim_ledger`（档位 B）
