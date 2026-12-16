"""CRM 客户/商机 data-scope 翻译器共享基元（mirror EXISTS、filter 解析、ScopeSql）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

MIRROR_TABLE = "crm_data_authority"
DELETE_FLAG_NOT_DELETED = "FALSE"


@dataclass(frozen=True)
class ScopeSql:
    sql: str
    params: dict[str, Any]


def mirror_exists(main_alias: str, id_column: str, grant_match: str) -> str:
    return f"""EXISTS (
  SELECT 1 FROM {MIRROR_TABLE} d
  WHERE d.data_id = {main_alias}.{id_column}
    AND d.type = :perm_entity_type
    AND d.delete_flag = {DELETE_FLAG_NOT_DELETED}
    AND {grant_match}
)"""


def allow_all() -> ScopeSql:
    return ScopeSql(sql="1=1", params={})


def deny() -> ScopeSql:
    return ScopeSql(sql="1=0", params={})


def get_str(item: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = item.get(key)
        if value is not None:
            return str(value)
    return None


def source(item: dict[str, Any]) -> str:
    return get_str(item, "source") or ""


def get_bool(item: dict[str, Any], *keys: str) -> bool:
    for key in keys:
        value = item.get(key)
        if value is True:
            return True
        if isinstance(value, str) and value.strip().lower() == "true":
            return True
    return False


def get_str_list(item: dict[str, Any], *keys: str) -> list[str]:
    for key in keys:
        value = item.get(key)
        if isinstance(value, list):
            return [str(v).strip() for v in value if str(v).strip()]
    return []


def append_mirror_filter_clause(
    item: dict[str, Any],
    *,
    main_alias: str,
    id_column: str,
    parts: list[str],
    params: dict[str, Any],
    idx: int,
) -> int:
    """处理 crm_data_authority 与 org_scope(mirror_match) 两类通用镜像过滤。返回更新后的 idx。"""
    src = source(item)
    if src == "crm_data_authority":
        crm_id = get_str(item, "crmId", "crm_id")
        user_id = get_str(item, "userId", "user_id")
        if crm_id is not None:
            key = f"perm_crm_id_{idx}"
            parts.append(mirror_exists(main_alias, id_column, f"d.crm_id = :{key}"))
            params[key] = crm_id
            return idx + 1
        if user_id is not None:
            key = f"perm_user_id_{idx}"
            parts.append(mirror_exists(main_alias, id_column, f"d.user_id = :{key}"))
            params[key] = user_id
            return idx + 1
    elif src == "org_scope" and get_bool(item, "mirrorMatch", "mirror_match"):
        org_ids = get_str_list(item, "crmUserIds", "crm_user_ids")
        if org_ids:
            placeholders = ", ".join(f":perm_org_id_{idx}_{i}" for i in range(len(org_ids)))
            parts.append(mirror_exists(main_alias, id_column, f"d.crm_id IN ({placeholders})"))
            for i, org_id in enumerate(org_ids):
                params[f"perm_org_id_{idx}_{i}"] = org_id
            return idx + 1
    return idx
