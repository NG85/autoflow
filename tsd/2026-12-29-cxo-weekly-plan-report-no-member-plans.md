# 技术规格说明书：CXO 周计划报告收敛到团队粒度与四项金额逐级汇总

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-29 |
| 变更窗口 | 2026-12-29 |
| 前置说明书 | `tsd/2026-12-17-sales-weekly-plan.md` |
| 对应 FSD | `fsd/2026-12-29-cxo-weekly-plan-report-no-member-plans.md` |
| 关联服务 | backend |
| 关联功能模块 | `crm/weekly_plan` |

用户可见行为见对应 FSD。无新表、无数据库迁移、无新增接口。

## 1. 代码落点

| 职责 | 位置 |
| --- | --- |
| 四项金额与计划统计逐级汇总 | `backend/app/services/crm_weekly_plan_report_service.py`：`build_report_data` 在 `team_matrix` 中对每个部门汇总已提交成员的四项金额（`received_sum / unbilled_sum / outstanding_sum / overdue_sum`）及计划/跨团队支持统计（`plan_item_count / high_priority_plan_count / no_commitment_count / cross_team_support_count`），按已回款降序排序（未归属部门置底），再汇总各部门得到顶层 `metric_json` 对应字段及 `no_commitment_by_reason` |
| 生成时收敛 CXO 结构化指标 | 同文件 `build_report_data`：`scope_type == REPORT_SCOPE_CXO` 时将 `members`、`submitted_owners`、`extra_submitted_owners`、`received_by_owner`、`balances_by_owner`、`amount_traces`、`missing_owner_rows` 统一置为 `[]`；`missing_owners` 仅保留各团队人数统计（`owners: []`，补充 `missing_with_account`）；`balances_by_team` 含人数、四项金额与计划统计且 `balances: []`；`support_requests` 仅保留跨团队需求并移除 `owner_id / owner_name` |
| Markdown 渲染（万元 + 高管版式） | 同文件 `render_markdown`（配合 `_fmt_wan` / `_fmt_wan_num` / `_fmt_yuan_exact`、`_render_support_markdown`）：所有 Markdown 金额统一以**万元**（千分位、两位小数）展示，CXO 公司总览附加「公司总计精确值（元）」行避免万元舍入尾差；支持类型与优先级/紧急度映射为中文并按紧急度与期望时间排序，补齐空态文案；CXO 报告去重重构为「公司总览 → 跨团队支持需求（含客户/商机/紧急度/期望时间） → 各团队对比（Markdown 表格 + 按团队未填人数）」，全程不输出个人姓名 |
| 团队 AI 事实包收敛 | 同文件 `build_team_facts` 与 `backend/app/services/crm_weekly_plan_ai_service.py`（`team_ai_whitelist`）：透传四项金额合计（组织与团队级）；CXO 范围只传入 `teams / balances_by_team` 与去个人化的 `support_requests`，`owners / submission_ids` 为空，白名单支持 `dept:<dept_id>` |
| 读取时兼容历史 CXO 快照 | `backend/app/services/crm_weekly_plan_report_service.py`：`_sanitize_cxo_metric_json` + `_team_ai_has_personal_evidence` + `get_report_detail` 对 `scope_type == REPORT_SCOPE_CXO` 统一清洗 `metric_json`、顶层 `missing_owners` / `support_requests`；金额与计划统计字段采用值有效性判定（兼容 `None`/空字符串脏值）回推补齐；当原快照含个人字段、缺少新结构字段或 `team_ai_json` 含 `owner:` / `submission:` 证据时，丢弃旧 `team_ai_json`（`team_ai_analysis=None`）并重新调用 `render_markdown` 输出新版团队级 Markdown |
| 前端对接文档 | `tsd/2026-12-18-sales-weekly-plan-frontend.md` 同步补充 `unbilled_sum / outstanding_sum / overdue_sum`（顶层及 `balances_by_team[]`）与 CXO 纯团队粒度字段约定 |
| 单测 | `backend/tests/test_crm_weekly_plan.py`：覆盖 `test_preview_and_formal_reports_metrics_permissions_and_mine`、`test_cxo_report_only_includes_cross_team_support`、`test_cxo_report_empty_cross_team_and_no_commitment_reasons`、`test_excluded_member_and_draft_support_consistency`、`test_any_system_user_can_fill_before_lock_and_is_counted_separately`，验证成员→部门→公司四项金额汇总、CXO 纯团队粒度、历史 `team_ai_json` 与无个人字段旧快照重渲染、空值回推、无跨团队需求空态与 `no_commitment` 原因分布、以及负责人报告成员明细完整保留 |

## 2. 这次不改

- 负责人部门报告（`scope_type=leader`，含 preview / formal）的成员名单、成员回款明细、成员计划、成员摘要、支持需求归属人与 Markdown `## 团队成员计划` 全部保持不变。
- `GET /crm/weekly-plan/submissions/detail?period_key=&owner_id=` 的角色只读权限（`can_view_owner`）暂按原口径保留。
- 模板字段 schema 校验白名单 `AGG_TAGS` 保持向后兼容，不改既有库内模板数据。
