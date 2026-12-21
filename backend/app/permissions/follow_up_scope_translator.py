"""将 OAuth data-scope（entity=follow_up）译为跟进列表 SQL WHERE 片段。

真源：aptsell-oauth docs/api-permission-data-scope.md § W4 P1.1、附录 F。
与 POST /permission/check 数据层口径一致；列表勿逐条 check。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.permissions.crm_account_scope_translator import translate_crm_account_scope_to_sql
from app.permissions.crm_opportunity_scope_translator import translate_crm_opportunity_scope_to_sql

_LCRM_ACCOUNT_ALIAS = "__lcrm_acc__"
_LCRM_OPPORTUNITY_ALIAS = "__lcrm_opp__"
_LCRM_ID_COLUMN = "unique_id"
_UNSCOPED_SQL = frozenset({"1=1", "1=0", "(1=1)", "(1=0)"})


@dataclass(frozen=True)
class ScopeSql:
    sql: str
    params: dict[str, Any]


def _source(item: dict[str, Any]) -> str:
    return (item.get("source") or "").strip()


def _get_bool(item: dict[str, Any], *keys: str) -> bool:
    for key in keys:
        value = item.get(key)
        if value is True:
            return True
        if isinstance(value, str) and value.strip().lower() == "true":
            return True
    return False


def _get_str_list(item: dict[str, Any], *keys: str) -> list[str]:
    for key in keys:
        value = item.get(key)
        if isinstance(value, list):
            return [str(v).strip() for v in value if str(v).strip()]
    return []


def _deny() -> ScopeSql:
    return ScopeSql(sql="1=0", params={})


def _allow_all() -> ScopeSql:
    return ScopeSql(sql="1=1", params={})


def _compact_user_id(value: str) -> str:
    """crm_sales_visit_records.recorder_id 存 32 位无连字符 UUID。"""
    return str(value).replace("-", "")


def _recorder_matches_user(column: str, param_key: str) -> str:
    return f"{column} = :{param_key}"


def linked_crm_enabled(filters: list[dict[str, Any]] | None) -> bool:
    """跟进 data-scope 是否开启 LINKED_CRM。缺省或 ``enabled: false`` 为关闭。"""
    if not filters:
        return False
    for item in filters:
        if _source(item) == "linked_crm":
            return _get_bool(item, "enabled")
    return False


def build_follow_up_linked_crm_sql(
    account_data_scope: dict[str, Any],
    opportunity_data_scope: dict[str, Any],
    *,
    main_alias: str,
) -> ScopeSql:
    """客户/商机 data-scope → 拜访列表 LINKED_CRM 分支。

    行级优先级与 ``linked_crm_follow_up_sql`` 相同：有商机只判商机，否则客户，
    否则线索（``followup_object_type=lead``），否则合作伙伴。客户与商机参数前缀分开，
    避免 ``perm_entity_type`` 等占位符互相覆盖。
    """
    account_perm = _prefix_scope_params(
        translate_crm_account_scope_to_sql(
            list(account_data_scope.get("filters") or []),
            str(account_data_scope.get("merge") or "OR"),
            main_alias=_LCRM_ACCOUNT_ALIAS,
            id_column=_LCRM_ID_COLUMN,
        ),
        "lcrm_acc",
    )
    opportunity_perm = _prefix_scope_params(
        translate_crm_opportunity_scope_to_sql(
            list(opportunity_data_scope.get("filters") or []),
            str(opportunity_data_scope.get("merge") or "OR"),
            main_alias=_LCRM_OPPORTUNITY_ALIAS,
            id_column=_LCRM_ID_COLUMN,
        ),
        "lcrm_opp",
    )
    account_sql = _retarget_crm_scope(account_perm.sql, _LCRM_ACCOUNT_ALIAS, main_alias, "account_id")
    lead_sql = _retarget_crm_scope(
        account_perm.sql, _LCRM_ACCOUNT_ALIAS, main_alias, "followup_object_id"
    )
    partner_sql = _retarget_crm_scope(
        account_perm.sql, _LCRM_ACCOUNT_ALIAS, main_alias, "partner_id"
    )
    opportunity_sql = _retarget_crm_scope(
        opportunity_perm.sql, _LCRM_OPPORTUNITY_ALIAS, main_alias, "opportunity_id"
    )
    sql = f"""(
  ({main_alias}.opportunity_id IS NOT NULL AND {main_alias}.opportunity_id <> '' AND ({opportunity_sql}))
  OR (
    ({main_alias}.opportunity_id IS NULL OR {main_alias}.opportunity_id = '')
    AND {main_alias}.account_id IS NOT NULL AND {main_alias}.account_id <> ''
    AND ({account_sql})
  )
  OR (
    ({main_alias}.opportunity_id IS NULL OR {main_alias}.opportunity_id = '')
    AND ({main_alias}.account_id IS NULL OR {main_alias}.account_id = '')
    AND ({main_alias}.partner_id IS NULL OR {main_alias}.partner_id = '')
    AND {main_alias}.followup_object_type = 'lead'
    AND {main_alias}.followup_object_id IS NOT NULL AND {main_alias}.followup_object_id <> ''
    AND ({lead_sql})
  )
  OR (
    ({main_alias}.opportunity_id IS NULL OR {main_alias}.opportunity_id = '')
    AND ({main_alias}.account_id IS NULL OR {main_alias}.account_id = '')
    AND ({main_alias}.followup_object_type IS NULL OR {main_alias}.followup_object_type = '' OR {main_alias}.followup_object_type <> 'lead')
    AND {main_alias}.partner_id IS NOT NULL AND {main_alias}.partner_id <> ''
    AND ({partner_sql})
  )
)"""
    return ScopeSql(sql=sql, params={**account_perm.params, **opportunity_perm.params})


def _prefix_scope_params(perm: ScopeSql, prefix: str) -> ScopeSql:
    """重命名 ``:param``，避免客户范围与商机范围同名参数绑到同一个值。"""
    sql = perm.sql
    params: dict[str, Any] = {}
    for key in sorted(perm.params, key=len, reverse=True):
        renamed = f"{prefix}_{key}"
        sql = sql.replace(f":{key}", f":{renamed}")
        params[renamed] = perm.params[key]
    return ScopeSql(sql=sql, params=params)


def _retarget_crm_scope(sql: str, placeholder_alias: str, main_alias: str, fk_column: str) -> str:
    """把 CRM 列表 SQL 里的占位主键改成拜访记录外键。``1=1`` / ``1=0`` 原样保留。"""
    needle = f"{placeholder_alias}.{_LCRM_ID_COLUMN}"
    if needle not in sql:
        compact = "".join(sql.split())
        if compact in _UNSCOPED_SQL:
            return sql
        raise ValueError(f"CRM scope SQL missing {needle}")
    return sql.replace(needle, f"{main_alias}.{fk_column}")


def linked_crm_follow_up_sql(
    *,
    main_alias: str,
    account_scope_sql: str,
    opportunity_scope_sql: str,
    account_params: dict[str, Any],
    opportunity_params: dict[str, Any],
) -> ScopeSql:
    """LINKED_CRM 开启时：行级商机优先，否则 account_id，否则 followup_object(lead)，否则 partner_id。"""
    opp = opportunity_scope_sql.replace("d.data_id", f"{main_alias}.opportunity_id")
    acc = account_scope_sql.replace("d.data_id", f"{main_alias}.account_id")
    lead = account_scope_sql.replace("d.data_id", f"{main_alias}.followup_object_id")
    partner = account_scope_sql.replace("d.data_id", f"{main_alias}.partner_id")
    sql = f"""(
  ({main_alias}.opportunity_id IS NOT NULL AND {main_alias}.opportunity_id <> '' AND ({opp}))
  OR (
    ({main_alias}.opportunity_id IS NULL OR {main_alias}.opportunity_id = '')
    AND {main_alias}.account_id IS NOT NULL AND {main_alias}.account_id <> ''
    AND ({acc})
  )
  OR (
    ({main_alias}.opportunity_id IS NULL OR {main_alias}.opportunity_id = '')
    AND ({main_alias}.account_id IS NULL OR {main_alias}.account_id = '')
    AND ({main_alias}.partner_id IS NULL OR {main_alias}.partner_id = '')
    AND {main_alias}.followup_object_type = 'lead'
    AND {main_alias}.followup_object_id IS NOT NULL AND {main_alias}.followup_object_id <> ''
    AND ({lead})
  )
  OR (
    ({main_alias}.opportunity_id IS NULL OR {main_alias}.opportunity_id = '')
    AND ({main_alias}.account_id IS NULL OR {main_alias}.account_id = '')
    AND ({main_alias}.followup_object_type IS NULL OR {main_alias}.followup_object_type = '' OR {main_alias}.followup_object_type <> 'lead')
    AND {main_alias}.partner_id IS NOT NULL AND {main_alias}.partner_id <> ''
    AND ({partner})
  )
)"""
    params = {**account_params, **opportunity_params}
    return ScopeSql(sql=sql, params=params)


def translate_follow_up_scope_to_sql(
    filters: list[dict[str, Any]] | None,
    merge: str,
    *,
    main_alias: str = "f",
    user_id: str,
    org_scope_user_ids: list[str] | None = None,
    collab_exists_sql: str | None = None,
    linked_crm_sql: str | None = None,
    linked_crm_params: dict[str, Any] | None = None,
) -> ScopeSql:
    """将 follow_up data-scope filters 译为权限 WHERE 子表达式。"""
    if not filters:
        return _deny()

    for item in filters:
        if _source(item) == "global" and _get_bool(item, "enabled"):
            return _allow_all()

    parts: list[str] = []
    params: dict[str, Any] = {}

    include_linked_crm = False
    for item in filters:
        src = _source(item)
        if src == "self_creator":
            params["perm_user_id"] = _compact_user_id(user_id)
            parts.append(_recorder_matches_user(f"{main_alias}.recorder_id", "perm_user_id"))
        elif src == "org_scope":
            ids = list(org_scope_user_ids or [])
            if not ids and _get_str_list(item, "crmUserIds", "crm_user_ids"):
                continue
            if ids:
                placeholders = ", ".join(f":perm_org_uid_{i}" for i in range(len(ids)))
                parts.append(f"{main_alias}.recorder_id IN ({placeholders})")
                for i, uid in enumerate(ids):
                    params[f"perm_org_uid_{i}"] = _compact_user_id(uid)
        elif src == "collaborator" and collab_exists_sql:
            # 业务侧未提供 collab_exists_sql 时跳过（Autoflow 暂无 follow_up_collab）
            parts.append(f"({collab_exists_sql})")
        elif src == "linked_crm":
            include_linked_crm = _get_bool(item, "enabled")

    if include_linked_crm and linked_crm_sql:
        parts.append(f"({linked_crm_sql})")
        if linked_crm_params:
            params.update(linked_crm_params)

    if not parts:
        return _deny()

    joiner = " AND " if merge.upper() == "AND" else " OR "
    return ScopeSql(sql=f"({joiner.join(parts)})", params=params)
