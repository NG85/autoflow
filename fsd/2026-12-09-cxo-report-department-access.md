# 功能规格说明书：部门级 CXO 报告可按部门查看权限读取

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-09 |
| 变更窗口 | 2026-12-09 |
| 前置说明书 | `fsd/2026-12-09-ai-backend-oom-list-guards.md` |
| 关联服务 | backend |
| 关联功能模块 | crm/review |

`GET /crm/review/sessions/{session_id}/cxo-report` 原先只允许公司级（global）周经营决策查看权限读取。部门 session 挂载的报告也需要按该 session 所属部门放开。

## 1. 谁能读

鉴权看 session 归属，不看报告上的 `report_level`：

- 公司级 session（`department_id` 为 `__COMPANY__`）：仅公司级 review 查看权限可读。
- 部门级 session：对该 session `department_id` 有 review 查看权限的人可读。公司级权限可读全部；部门及下属范围权限可读本范围内部门。
- 仅参会、没有对应部门 viewer 权限的人不能读。

路径、响应字段（仍含报告的 `report_level` 等）、一场 session 至多一条报告、无报告 404 不变。

## 2. 验收

- 公司级权限可查公司 session 与任意部门 session 的报告。
- 部门 viewer 可查本部门及下属部门 session 的报告；不可查公司 session，也不可查范围外部门 session。
- 无 viewer 权限的用户查任一报告返回 403。
