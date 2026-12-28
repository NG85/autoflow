# 技术规格说明书：报告正文划词评论与建任务（第二期）

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-24 |
| 状态 | 后端已实现，前端待接入 |
| 前置说明书 | `tsd/2026-12-24-report-text-annotations.md`、`tsd/2026-10-29-leader-meeting-review-card.md`、`tsd/2026-11-24-leader-meeting-cxo-card.md`、`tsd/2026-12-09-cxo-report-department-access.md`、`tsd/2026-12-17-sales-weekly-plan.md` |
| 对应 FSD | `fsd/2026-12-24-report-text-annotations-phase2.md` |
| 关联服务 | backend、base-api（只对照其可见规则，不调用）、ask-anything-fe |
| 关联功能模块 | crm/report_annotations、crm/leader_meeting_review、crm/review、crm/weekly_plan、notification |

用户可见行为见对应 FSD。存储、接口、校验、幂等和通知逻辑沿用第一期，本期只新增报告适配。

## 1. 改动范围

- 不加表、不加列、不加迁移。不新增接口，`/crm/report-annotations` 的四个接口多接受三种 `subject_type`。
- `app/services/report_annotations/adapters.py`：
  - `Report` 的字段改为有默认值，并加 `attrs` 存各类报告判断时要用的值。
  - 按 `subject_type` 分派加载函数：`_LOADERS`。
  - `ReportAccess` 的各方法按 `kind` 分支。
- `app/utils/push_page_urls.py`：新增 `build_review_session_report_url(session_id)`。
- `app/api/routes/crm/report_annotations/router.py`：只改说明文字。`SUBJECT_TYPES` 由适配器导出，校验逻辑不变。
- `service.py`、`notify.py` 不改。

## 2. 报告标识与可划词字段

| subject_type | kind | ref | subject_id | field |
| --- | --- | --- | --- | --- |
| `bi_report` | `meeting` | `bi_reports.report_id` | `report_id` | `report_content` |
| `entity_insight`，`LEADER_MEETING_BEHAVIOR_EVAL`、`entity_type=USER` | `meeting_eval` | `crm_entity_insight.unique_id` | `USER\|entity_id\|LEADER_MEETING_BEHAVIOR_EVAL\|period_key` | `detail_text` |
| `review_cxo_report` | `review` | `crm_review_cxo_report.unique_id` | `unique_id` | `report_content` |
| `weekly_plan_report` | `weekly_plan` | `crm_weekly_plan_report.id` | `id` | `markdown` |

超过 255 字符时同第一期取 SHA-256。`field` 不属于这类报告时返回 422。

- `bi_report`：同一 `report_id` 可能有多行，只取 `report_type='leader_meeting_review'` 的行。已发布的行优先，其次按 `updated_at DESC, id DESC` 取最新。`report_metadata` 解析失败时按空对象处理，与 base-api 一致。
- `meeting_eval`：
  - 管理评价 `period_key` 正常是例会 `report_id`，缺失时退回 `execution_id`。
  - base-api 只按 `period_key = report_id` 把管理评价挂到报告页。
  - 因此本期要求 `period_key` 对应一份已发布的例会复盘，否则按无权处理。退回 `execution_id` 的行因此被排除。
- `review_cxo_report`：Aldebaran `save_placeholder` 按 `(session_id, report_key)` 原地更新，`unique_id` 不变。
- `weekly_plan_report`：`ref` 不是 UUID 时视为查不到。报告在 `(period_key, scope_type, scope_id, report_type)` 上唯一，刷新时原地更新。

## 3. 可见判定

| kind | 判定 | 对照 |
| --- | --- | --- |
| `meeting` | 状态为 `published`，再按下文 | base-api `get_leader_meeting_report` 与 `resolve_visible_owner_ids` |
| `meeting_eval` | 全局角色，且 `period_key` 对应已发布的例会复盘 | base-api 只给 `user_has_global_report_access` 挂管理评价 |
| `review` | `resolve_review_session_view_scope(...).can_access_cxo_report(session.department_id)` | `GET /crm/review/sessions/{id}/cxo-report` |
| `weekly_plan` | 状态不是 `failed`，且 `_can_view_scope(build_viewer(...), ...)` | `GET /crm/weekly-plan/reports` |

例会复盘：

- 全局角色：`oauth_client` 返回的角色码（小写）含 `biz_admin`、`executive`、`sys_admin`，或 legacy 的 `company_admin`、`company_executive`、`company_sub_admin`。角色查询失败按非全局处理。
- 非全局：
  - 取当前用户的 oauth id。`created_by` 与之相同时可见。
  - 否则取当前用户在 `user_department_relation` 中作为负责人的部门，用 `department_mirror_repo.get_subtree_department_ids` 展开下级部门。
  - 再取这些部门里 `user_profiles.is_active` 的成员 oauth id，加上自己。
  - `report_metadata.owner_id` 在其中时可见。
  - id 比较时同时比较带短横线和不带短横线的写法。
- 与 base-api 的差异：
  - 部门树用 Autoflow 的 `department_mirror`，base-api 读 `crm_department`。
  - 全局角色来自 OAuth 接口，base-api 读 `auth_user_roles`。
  - 两边数据同步时结果一致。

周计划：

- `build_viewer` 需要用户对象。按 id 读 `User`，读不到时用只带 `id` 的对象，角色仍由 OAuth 接口解析。
- 结果按用户缓存在一次请求内。

可见判定异常的处理：

- 读报告、session、部门成员、负责人失败时抛 `ReportAnnotationUnavailable`，接口返回 503。
- 角色、review 范围、周计划 viewer 的解析失败时按不可见处理，与第一期团队、CXO 的处理一致。

## 4. 默认接收人

| kind | 取法 |
| --- | --- |
| `meeting` | `report_metadata.owner_id`，没有时用 `created_by`。两者都是 oauth id，用 `local_user_id_for_oauth` 换成本地 user id，换不到不通知 |
| `meeting_eval` | 无 |
| `review` | 报告 `report_level` 不是 `company`，且 session `department_id` 不是 `__COMPANY__` 时，取 `crm_review_attendee` 中该场 `is_leader=true` 的 `user_id` |
| `weekly_plan` | `scope_type=leader` 时用 `resolve_dept_leaders(scope_id)`，预览版和正式版相同；`cxo` 无 |

结果去掉评论人自己并去重。多位默认接收人走第一期的 `resolve_comment_notify_recipients(default_user_ids=...)`。

## 5. 通知

| kind | `scene` | 报告名 | 链接 |
| --- | --- | --- | --- |
| `meeting` | 例会复盘 | `report_name`，后接 `report_metadata.report_date`（标题里已含日期时不重复） | `build_leader_meeting_review_report_url(report_id, report_date)` |
| `meeting_eval` | 例会管理评价 | `period_key` 对应例会复盘的报告名，读不到时为空、通知里只写 `scene` | `build_leader_meeting_cxo_report_url(period_key)` |
| `review` | Review 报告 | `report_name`，没有时 `department_name period` | `build_review_session_report_url(session_id)`：`{REVIEW_SESSION_PAGE_URL}?sessionId=…&agent=insight` |
| `weekly_plan` | 周计划报告 | `title`，没有时 `scope_name period_key` | `build_weekly_plan_report_url(period_key, report_type, scope_type, scope_id)` |

链接都经 `with_comment_param` 加 `comment=`。经营洞察页的 CXO 场次不看 `agent`，整页展示报告；部门场次在 `agent=insight` 下拉取同一份报告。

`task_context` 四类都返回 null。

## 6. 这次不改

- Autoflow 的 `CRMReviewCxoReport` 读模型：
  - 仍缺 `report_key`、`template_id`、`template_key`，唯一约束仍是 `session_id` 单列。
  - `GET /cxo-report` 仍只返回一份。
  - 第一期 TSD 曾写「第二期接入前要先同步」。复核后不需要：评论按报告 `unique_id` 读，权限只看 session 的部门，与 `report_key` 无关。
  - 页面展示多份报告时再同步，另写说明书。
- base-api 的例会复盘接口不改，前端照旧从 base-api 读正文；评论接口在 Autoflow。
- 第一期三类报告的标识、权限和通知不变。

## 7. 前端

- 例会复盘页：
  - 业务 tab 传 `subject_type=bi_report`、`ref=report_id`、`field=report_content`。
  - 管理评价 tab 传 `subject_type=entity_insight`、`ref=management_eval.insight_id`、`field=detail_text`。
- 经营洞察页传 `subject_type=review_cxo_report`、`ref=` `/cxo-report` 返回的 `unique_id`、`field=report_content`。`report_format=html` 时按渲染后的文本取选区。
- 周度报告页传 `subject_type=weekly_plan_report`、`ref=` 报告详情返回的 `id`、`field=markdown`。成员摘要、支持需求列表、AI 分析卡片不接划词。
- 页面链接里有 `comment=` 时打开侧栏并定位到这条评论，同第一期。

详见 `backend/docs/report-annotations-frontend.md`。

## 8. 测试

`backend/tests/test_report_annotations_phase2.py`（SQLite 内存库）：

- 例会复盘：
  - 提交人、负责人、上级部门负责人、全局角色可见，其他人 404。
  - 草稿 404。
  - `field=detail_text` 返回 422。
  - 默认接收人为负责人，没有负责人时为提交人，负责人自评不通知。
  - 链接带日期和 `comment`。
- 例会管理评价：
  - 只有全局角色可见。
  - 软删旧行与新行 `subject_id` 相同，讨论共用。
  - 没 @ 不通知。
  - `period_key` 没有对应已发布例会时 404。
  - 链接带 `tab=management`。
- review：
  - 部门报告通知多位负责人，评论人自己除外。
  - 无权的负责人收到通知但没有按钮。
  - 公司报告不通知。
  - 两份报告讨论不混。
- 周计划：
  - 预览版与正式版讨论分开，管理员看不到预览版。
  - 字段错误返回 422。
  - 部门报告通知部门负责人，组织报告不通知。
  - 失败报告和非 UUID 的 `ref` 返回 404。
- 不支持的 `subject_type` 返回 422。

第一期 `test_report_annotations.py` 里原本用 `bi_report` 验证「不支持」，改为用 `persona_capability`。

## 变更记录

- 2026-12-24：初稿。第二期后端实现，前端待接入。
