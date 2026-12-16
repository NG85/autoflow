"""将 OAuth data-scope（entity=crm_opportunity）译为商机列表 SQL WHERE。

商机**不继承**客户权限；无 high_seas / customer_attribute_unrestricted。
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

CRM_ENTITY_OPPORTUNITY = "crm_opportunity"
CRM_OPPORTUNITIES_TABLE = "crm_opportunities"
CRM_OPPORTUNITIES_ID_COLUMN = "unique_id"


def translate_crm_opportunity_scope_to_sql(
    filters: list[dict[str, Any]] | None,
    merge: str,
    *,
    main_alias: str = CRM_OPPORTUNITIES_TABLE,
    id_column: str = CRM_OPPORTUNITIES_ID_COLUMN,
) -> ScopeSql:
    """将 ``entity=crm_opportunity`` 的 data-scope filters 译为商机列表权限 WHERE。"""
    if not filters:
        return _deny()

    for item in filters:
        if _source(item) == "global" and _get_bool(item, "enabled"):
            return _allow_all()

    parts: list[str] = []
    params: dict[str, Any] = {"perm_entity_type": CRM_ENTITY_OPPORTUNITY}
    idx = 0

    for item in filters:
        # high_seas / customer_attribute_unrestricted：仅 crm_account，商机忽略
        idx = append_mirror_filter_clause(
            item,
            main_alias=main_alias,
            id_column=id_column,
            parts=parts,
            params=params,
            idx=idx,
        )

    if not parts:
        return _deny()

    joiner = " AND " if str(merge or "OR").upper() == "AND" else " OR "
    return ScopeSql(sql=f"({joiner.join(parts)})", params=params)
