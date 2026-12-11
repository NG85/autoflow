# 技术规格说明书：部门级 CXO 报告可按部门查看权限读取

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-09 |
| 变更窗口 | 2026-12-09 |
| 前置说明书 | `tsd/2026-12-09-ai-backend-oom-list-guards.md` |
| 对应 FSD | `fsd/2026-12-09-cxo-report-department-access.md` |
| 关联服务 | backend |
| 关联功能模块 | crm/review、review_session_access |

用户可见行为见对应 FSD。无新表、迁移或新接口路径。

## 1. 权限判定

`ReviewSessionViewScope.can_access_cxo_report(session_department_id)`：

- `session_department_id == __COMPANY__`：`list_filter_mode == "company"`（功能门控 + data-scope `global`）
- 其它部门：复用 `can_access_session_as_viewer(session_department_id)`
- 空部门：拒绝

`GET .../cxo-report`：先加载 session → 按 session `department_id` 鉴权 → 再查 `crm_review_cxo_report`；鉴权失败 403，无报告 404。响应仍来自报告行。

## 2. 代码落点

| 文件 | 作用 |
| --- | --- |
| `backend/app/policies/review_session_access.py` | `can_access_cxo_report(session_department_id)` |
| `backend/app/api/routes/crm/review/router.py` | 报告查询改走 session 鉴权 |
| `backend/tests/test_review_session_access.py` | 公司 / 部门 / 空部门用例 |

## 3. 这次不改

- `crm_review_cxo_report` 表结构与写入链路
- 响应模型 `ReviewCxoReportOut`（仍返回报告自身的 `report_level`）
- 列表接口对 CXO session 的可见范围规则
