"""将 OAuth data-scope（entity=crm_account）译为本地联系人列表 SQL WHERE。

本地联系人可见性继承所属客户：``local_contacts.customer_id`` ↔ ``crm_data_authority.data_id``。
真源：aptsell-oauth docs/examples/crm_translate_scope_to_sql.py、api-permission-data-scope.md。
"""

from __future__ import annotations

from typing import Any

from app.permissions._crm_scope_common import (
    DELETE_FLAG_NOT_DELETED,
    MIRROR_TABLE,
    ScopeSql,
    allow_all as _allow_all,
    append_mirror_filter_clause,
    deny as _deny,
    get_bool as _get_bool,
    get_str as _get_str,
    get_str_list as _get_str_list,
    mirror_exists as _mirror_exists,
    source as _source,
)

CRM_ENTITY_ACCOUNT = "crm_account"
LOCAL_CONTACTS_TABLE = "local_contacts"
LOCAL_CONTACTS_ACCOUNT_COLUMN = "customer_id"


def translate_crm_account_scope_to_sql(
    filters: list[dict[str, Any]] | None,
    merge: str,
    *,
    main_alias: str = LOCAL_CONTACTS_TABLE,
    id_column: str = LOCAL_CONTACTS_ACCOUNT_COLUMN,
) -> ScopeSql:
    """将 ``entity=crm_account`` 的 data-scope filters 译为联系人列表权限 WHERE。"""
    if not filters:
        return _deny()

    for item in filters:
        if _source(item) == "global" and _get_bool(item, "enabled"):
            return _allow_all()

    parts: list[str] = []
    params: dict[str, Any] = {"perm_entity_type": CRM_ENTITY_ACCOUNT}
    idx = 0

    for item in filters:
        src = _source(item)
        if src in ("crm_data_authority", "org_scope"):
            idx = append_mirror_filter_clause(
                item,
                main_alias=main_alias,
                id_column=id_column,
                parts=parts,
                params=params,
                idx=idx,
            )
        elif src == "high_seas" and _get_bool(item, "enabled"):
            # local_contacts 无负责人字段，经 crm_accounts 判断公海
            parts.append(
                f"""EXISTS (
  SELECT 1 FROM crm_accounts a
  WHERE a.unique_id = {main_alias}.{id_column}
    AND a.owner_id IS NULL
)"""
            )
        elif src == "customer_attribute_unrestricted":
            attributes = _get_str_list(item, "values")
            if attributes:
                placeholders = ", ".join(
                    f":perm_customer_attribute_{idx}_{i}"
                    for i in range(len(attributes))
                )
                parts.append(
                    f"""EXISTS (
  SELECT 1 FROM crm_accounts a
  WHERE a.unique_id = {main_alias}.{id_column}
    AND a.customer_attribute IN ({placeholders})
)"""
                )
                for i, attribute in enumerate(attributes):
                    params[f"perm_customer_attribute_{idx}_{i}"] = attribute
                idx += 1

    if not parts:
        return _deny()

    joiner = " AND " if str(merge or "OR").upper() == "AND" else " OR "
    return ScopeSql(sql=f"({joiner.join(parts)})", params=params)
