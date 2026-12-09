# 技术规格说明书：拜访列表按关联客户和商机可见

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-09 |
| 变更窗口 | 2026-12-09 |
| 前置说明书 | `tsd/2026-11-12-visit-recap-audience.md` |
| 关联服务 | backend；OAuth（`POST /permission/data-scope`） |
| 关联功能模块 | crm/visit_records、permissions |

用户可见行为见 `fsd/2026-12-09-visit-list-linked-crm.md`。Autoflow 不新增表，也不做迁移。详情 `check` 的 context 不改。

## 1. 代码落点

| 职责 | 位置 |
| --- | --- |
| 列表发现 `linked_crm.enabled` 后拉取客户、商机 data-scope | `backend/app/permissions/follow_up_permission_service.py` 的 `build_list_perm_clause`、`_build_linked_crm_sql` |
| 译成拜访行上的 OR 分支 | `backend/app/permissions/follow_up_scope_translator.py` 的 `build_follow_up_linked_crm_sql`、`translate_follow_up_scope_to_sql` |
| 客户、商机范围 SQL | 既有 `crm_account_scope_translator.py`、`crm_opportunity_scope_translator.py` |
| 列表、条数、导出注入 | `backend/app/repositories/visit_record.py` 的 `_apply_visit_record_list_permission`，仍只调用 `list_perm_where` |
| 单测 | `backend/tests/test_follow_up_scope_translator.py`、`backend/tests/test_follow_up_permission_service.py` |

`enabled` 不是 true 时不请求 `crm_account` 与 `crm_opportunity`，`linked_crm_sql` 保持空，翻译器不拼该分支。调用方传入 `linked_crm_sql` 时沿用传入值，不再请求。

## 2. 权限 SQL

先取 `entity=follow_up`。其中 `linked_crm.enabled` 为 true 时，再用同一 `user_id`、`crm_user_id` 各取一次 `crm_account` 和 `crm_opportunity`。三次 data-scope 都走 OAuth 客户端现有缓存，键是 `user_id:entity`，60 秒。

客户、商机 filters 先按各自列表翻译成 `crm_data_authority` 的 `EXISTS`（含客户公海、不限制的客户属性）。占位表名 `__lcrm_acc__.unique_id`、`__lcrm_opp__.unique_id` 再改成拜访主表外键。主表引用名是 `crm_sales_visit_records`。参数前缀分别是 `lcrm_acc_`、`lcrm_opp_`，避免两边的 `:perm_entity_type` 绑成同一个值。客户或商机范围是 `1=1` 或 `1=0` 时原样放进对应分支。

四段按这个顺序 OR，写进跟进记录原有的本人录入、`org_scope` 条件里：

| 顺序 | 行条件 | 外键 | CRM 范围 |
| --- | --- | --- | --- |
| 1 | `opportunity_id` 非空 | `opportunity_id` | `crm_opportunity` |
| 2 | 无商机且 `account_id` 非空 | `account_id` | `crm_account` |
| 3 | 无商机、无客户、无 `partner_id`，且 `followup_object_type='lead'` | `followup_object_id` | `crm_account` |
| 4 | 其余且 `partner_id` 非空 | `partner_id` | `crm_account` |

`list_perm_where` 只绑定 SQL 里出现的参数。协作者分支仍不传 `collab_exists_sql`。

## 3. 打开策略

OAuth 表 `auth_data_scope_policies`。种子里跟进记录的 `LINKED_CRM` 行是 `enabled: false`。要让列表变宽，把这些行改成 `{"linked_crm": {"enabled": true}}`：

```sql
UPDATE auth_data_scope_policies
SET config_json = CAST('{"linked_crm": {"enabled": true}}' AS JSON),
    update_time = CURRENT_TIMESTAMP
WHERE entity_type = 'follow_up'
  AND scope_type = 'LINKED_CRM'
  AND is_active = 1;
```

现有行的角色是 `SALES`、`SALES_MANAGER`、`VIRTUAL_TEAM_LEAD`、`PROJECT_MEMBER`、`PRE_SALES`、`CS_DELIVERY`。`BIZ_ASSISTANT` 没有 `LINKED_CRM` 行。`BIZ_ADMIN`、`EXECUTIVE`、`SYS_ADMIN` 的跟进范围是 `GLOBAL`，列表翻译为 `1=1`，不会再走关联分支。多角色用户的 `enabled` 以后写的策略为准，打开时这六行要一起改。
