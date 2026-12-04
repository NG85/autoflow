"""部门群绑定（notification_group_bindings）与客户群、商机群（只读 feishu_customer_group）。

部门群绑定取代 SiteSetting department_group_chats：读出的条目沿用旧配置的字段，原有匹配逻辑不变。
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional, Sequence
from uuid import UUID

from sqlalchemy import func, text
from sqlmodel import Session, select

from app.core.config import settings
from app.core.db import savepoint
from app.models.notification_group_binding import NotificationConfigAuditLog, NotificationGroupBinding
from app.platforms.constants import PLATFORM_DINGTALK, PLATFORM_FEISHU, PLATFORM_LARK, PLATFORM_WECOM

logger = logging.getLogger(__name__)

GROUP_TYPE_BRIEF = "brief"
GROUP_TYPE_REVIEW = "review"
GROUP_TYPE_REVIEW_VISITS = "review_visits"
GROUP_TYPE_REVIEW_REPORTS = "review_reports"
GROUP_TYPE_ALL = "all"
GROUP_TYPES = (GROUP_TYPE_BRIEF, GROUP_TYPE_REVIEW, GROUP_TYPE_REVIEW_VISITS, GROUP_TYPE_REVIEW_REPORTS, GROUP_TYPE_ALL)

# 旧配置 notification_type → group_type
NOTIFICATION_TYPE_TO_GROUP_TYPE = {
    "visit_record": GROUP_TYPE_BRIEF,
    "department_review": GROUP_TYPE_REVIEW,
    "department_review_visits": GROUP_TYPE_REVIEW_VISITS,
    "department_review_reports": GROUP_TYPE_REVIEW_REPORTS,
    "all": GROUP_TYPE_ALL,
}
GROUP_TYPE_TO_NOTIFICATION_TYPE = {v: k for k, v in NOTIFICATION_TYPE_TO_GROUP_TYPE.items()}

SUPPORTED_PLATFORMS = (PLATFORM_FEISHU, PLATFORM_LARK, PLATFORM_DINGTALK, PLATFORM_WECOM)

AUDIT_TARGET_GROUP_BINDING = "group_binding"

# 每种群类型会收到哪些推送：(场景, 目的地)
_VISIT_REVIEW = (("visit_record", "review_group"), ("visit_opportunity_review", "review_group"))
_VISIT_BRIEF = (("visit_record", "brief_group"), ("visit_opportunity_review", "brief_group"))
_REPORTS = (
    ("department_daily", "review_group"),
    ("department_weekly", "review_group"),
    ("department_highlights", "review_group"),
)
GROUP_TYPE_SCENES = {
    GROUP_TYPE_BRIEF: _VISIT_BRIEF,
    GROUP_TYPE_REVIEW: _VISIT_REVIEW + _REPORTS,
    GROUP_TYPE_REVIEW_VISITS: _VISIT_REVIEW,
    GROUP_TYPE_REVIEW_REPORTS: _REPORTS,
    GROUP_TYPE_ALL: _VISIT_REVIEW + _VISIT_BRIEF + _REPORTS,
}

ENTITY_ACCOUNT = "account"
ENTITY_OPPORTUNITY = "opportunity"
_ENTITY_TYPE_ALIASES = {ENTITY_ACCOUNT: ("account", "customer"), ENTITY_OPPORTUNITY: ("opportunity",)}

REASON_PLATFORM_UNRESOLVED = "platform_unresolved"
REASON_NO_ENTITY = "no_entity"


class GroupBindingError(ValueError):
    def __init__(self, message: str, *, status_code: int = 422):
        super().__init__(message)
        self.status_code = status_code


# ---- 转换 ----------------------------------------------------------------------


def _clean(value: Any, limit: int) -> Optional[str]:
    text_value = str(value).strip() if value is not None else ""
    return text_value[:limit] or None


def legacy_entry_to_fields(entry: Any, sort_order: int = 0) -> Optional[Dict[str, Any]]:
    """旧配置的一条 → 绑定表字段。缺 platform 或 chat_id 的条目丢弃（旧逻辑本来也匹配不上）。"""
    if not isinstance(entry, dict):
        return None
    platform = _clean(entry.get("platform"), 32)
    chat_id = _clean(entry.get("chat_id"), 128)
    if not platform or not chat_id:
        return None
    notification_type = (str(entry.get("notification_type") or "all")).strip().lower() or "all"
    return {
        "department_id": _clean(entry.get("department_id"), 128),
        "department_name": _clean(entry.get("department_name"), 255),
        "include_children": entry.get("include_children") is True,
        "group_type": NOTIFICATION_TYPE_TO_GROUP_TYPE.get(notification_type, notification_type[:32]),
        "platform": platform.lower(),
        "client_id": _clean(entry.get("client_id"), 128),
        "chat_id": chat_id,
        "name": _clean(entry.get("name") or entry.get("chat_name"), 255),
        "enabled": True,
        "sort_order": sort_order,
    }


def binding_to_entry(row: NotificationGroupBinding) -> Dict[str, Any]:
    """绑定行 → 旧配置格式的条目，供原有群匹配和发送使用。"""
    entry: Dict[str, Any] = {
        "binding_id": str(row.id),
        "platform": row.platform,
        "client_id": row.client_id or "",
        "chat_id": row.chat_id,
        "department_id": row.department_id or "",
        "department_name": row.department_name or "",
        "include_children": bool(row.include_children),
        "notification_type": GROUP_TYPE_TO_NOTIFICATION_TYPE.get(row.group_type, row.group_type),
    }
    if row.name:
        entry["name"] = row.name
    return entry


def binding_to_dict(row: NotificationGroupBinding) -> Dict[str, Any]:
    return {
        "id": str(row.id),
        "department_id": row.department_id,
        "department_name": row.department_name,
        "include_children": bool(row.include_children),
        "group_type": row.group_type,
        "platform": row.platform,
        "client_id": row.client_id,
        "chat_id": row.chat_id,
        "name": row.name,
        "enabled": bool(row.enabled),
        "sort_order": row.sort_order,
        "created_by": str(row.created_by) if row.created_by else None,
        "updated_by": str(row.updated_by) if row.updated_by else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def import_legacy_entries(db_session: Session, entries: Sequence[Any]) -> int:
    """把旧配置导入绑定表。迁移里有同样的逻辑；这里供测试和运维补导。"""
    count = 0
    for index, entry in enumerate(entries or []):
        fields = legacy_entry_to_fields(entry, sort_order=index)
        if fields is None:
            continue
        db_session.add(NotificationGroupBinding(**fields))
        count += 1
    db_session.commit()
    return count


# ---- 读取 ----------------------------------------------------------------------


@contextmanager
def _open_session() -> Iterator[Session]:
    from app.core.db import engine

    with Session(engine) as session:
        yield session


def _enabled_bindings(session: Session) -> List[NotificationGroupBinding]:
    return list(
        session.exec(
            select(NotificationGroupBinding)
            .where(NotificationGroupBinding.enabled == True)  # noqa: E712
            .order_by(NotificationGroupBinding.sort_order, NotificationGroupBinding.created_at)
        ).all()
    )


def load_group_entries(db_session: Optional[Session] = None) -> List[Dict[str, Any]]:
    """生效中的部门群绑定，按旧配置格式返回。读失败时抛出，由调用方决定回退。"""
    if db_session is not None:
        with savepoint(db_session):
            rows = _enabled_bindings(db_session)
    else:
        with _open_session() as session:
            rows = _enabled_bindings(session)
    return [binding_to_entry(r) for r in rows]


def wecom_push_configured() -> bool:
    return bool((getattr(settings, "WECOM_PUSH_BASE_URL", "") or "").strip())


def current_app_id(platform: Optional[str]) -> Optional[str]:
    p = (platform or "").strip().lower()
    if p == PLATFORM_FEISHU:
        return getattr(settings, "FEISHU_APP_ID", None) or None
    if p == PLATFORM_LARK:
        return getattr(settings, "LARK_APP_ID", None) or None
    if p == PLATFORM_DINGTALK:
        return getattr(settings, "DINGTALK_APP_ID", None) or None
    return None


def entry_usable_by_current_app(entry: Dict[str, Any]) -> bool:
    """飞书、Lark、钉钉要求 client_id 与当前应用一致；企微不校验 client_id，要求已配置推送地址。"""
    platform = (entry.get("platform") or "").strip().lower()
    if platform == PLATFORM_WECOM:
        return wecom_push_configured()
    client_id = (entry.get("client_id") or "").strip()
    app_id = current_app_id(platform)
    return bool(client_id) and app_id is not None and app_id == client_id


def configured_push_platforms() -> list[str]:
    """本租户已配置推送凭证的平台。顺序不代表优先级。"""
    configured = [
        p for p in (PLATFORM_FEISHU, PLATFORM_LARK, PLATFORM_DINGTALK) if current_app_id(p)
    ]
    if wecom_push_configured():
        configured.append(PLATFORM_WECOM)
    return configured


def tenant_push_platform() -> Optional[str]:
    """本租户配置了推送凭证的唯一平台；没有或有多个时返回 None。"""
    configured = configured_push_platforms()
    return configured[0] if len(configured) == 1 else None


# ---- 写入 ----------------------------------------------------------------------


def _validate(fields: Dict[str, Any]) -> None:
    platform = (fields.get("platform") or "").strip().lower()
    if platform not in SUPPORTED_PLATFORMS:
        raise GroupBindingError(f"unsupported platform: {platform}")
    fields["platform"] = platform
    if fields.get("group_type") not in GROUP_TYPES:
        raise GroupBindingError(f"unknown group_type: {fields.get('group_type')}")
    if not (fields.get("chat_id") or "").strip():
        raise GroupBindingError("chat_id is required")
    if not (fields.get("department_id") or "").strip() and not (fields.get("department_name") or "").strip():
        raise GroupBindingError("department_id or department_name is required")
    if not fields.get("enabled", True):
        # 停用的绑定不会发送；导入的旧条目要能先停用再修正
        return
    if platform == PLATFORM_WECOM:
        if not wecom_push_configured():
            raise GroupBindingError("wecom push is not configured (WECOM_PUSH_BASE_URL)")
        return
    app_id = current_app_id(platform)
    client_id = (fields.get("client_id") or "").strip()
    if not client_id:
        fields["client_id"] = client_id = app_id or ""
    if not app_id or client_id != app_id:
        raise GroupBindingError(f"client_id does not match the current {platform} app")


def _scenes(row: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not row or not row.get("enabled"):
        return []
    return [
        {
            "scene": scene,
            "destination": dest,
            "platform": row.get("platform"),
            "chat_id": row.get("chat_id"),
            "department_id": row.get("department_id"),
            "department_name": row.get("department_name"),
            "include_children": bool(row.get("include_children")),
        }
        for scene, dest in GROUP_TYPE_SCENES.get(row.get("group_type") or "", ())
    ]


def impact(before: Optional[Dict[str, Any]], after: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """这次写入让哪些场景的哪个部门开始或不再推这个群。"""

    def key(item: Dict[str, Any]) -> tuple:
        return tuple(item[k] for k in ("scene", "destination", "platform", "chat_id", "department_id",
                                       "department_name", "include_children"))

    old = {key(i): i for i in _scenes(before)}
    new = {key(i): i for i in _scenes(after)}
    return {
        "added": [new[k] for k in sorted(set(new) - set(old), key=str)],
        "removed": [old[k] for k in sorted(set(old) - set(new), key=str)],
    }


def _audit(
    db_session: Session,
    *,
    target_id: str,
    action: str,
    operator: Optional[UUID],
    before: Optional[Dict[str, Any]],
    after: Optional[Dict[str, Any]],
) -> None:
    db_session.add(
        NotificationConfigAuditLog(
            target_type=AUDIT_TARGET_GROUP_BINDING,
            target_id=target_id,
            action=action,
            operator=operator,
            before=before,
            after=after,
        )
    )


def list_bindings(
    db_session: Session,
    *,
    department_id: Optional[str] = None,
    platform: Optional[str] = None,
    group_type: Optional[str] = None,
    enabled: Optional[bool] = None,
) -> List[Dict[str, Any]]:
    stmt = select(NotificationGroupBinding)
    if department_id:
        stmt = stmt.where(NotificationGroupBinding.department_id == department_id)
    if platform:
        stmt = stmt.where(NotificationGroupBinding.platform == platform)
    if group_type:
        stmt = stmt.where(NotificationGroupBinding.group_type == group_type)
    if enabled is not None:
        stmt = stmt.where(NotificationGroupBinding.enabled == enabled)
    rows = db_session.exec(
        stmt.order_by(NotificationGroupBinding.sort_order, NotificationGroupBinding.created_at)
    ).all()
    return [binding_to_dict(r) for r in rows]


def _get(db_session: Session, binding_id: str) -> NotificationGroupBinding:
    try:
        uid = UUID(str(binding_id))
    except (TypeError, ValueError):
        raise GroupBindingError(f"group binding not found: {binding_id}", status_code=404)
    row = db_session.get(NotificationGroupBinding, uid)
    if row is None:
        raise GroupBindingError(f"group binding not found: {binding_id}", status_code=404)
    return row


def create_binding(db_session: Session, fields: Dict[str, Any], *, operator: Optional[UUID]) -> Dict[str, Any]:
    from app.services.notification_deliveries import utc_now

    fields = {k: v for k, v in fields.items() if v is not None}
    fields.setdefault("include_children", False)
    fields.setdefault("enabled", True)
    _validate(fields)
    max_order = db_session.exec(select(func.max(NotificationGroupBinding.sort_order))).one()
    now = utc_now()
    row = NotificationGroupBinding(
        **fields,
        sort_order=int(max_order or 0) + 1,
        created_by=operator,
        updated_by=operator,
        created_at=now,
        updated_at=now,
    )
    db_session.add(row)
    after = binding_to_dict(row)
    _audit(db_session, target_id=str(row.id), action="create", operator=operator, before=None, after=after)
    db_session.commit()
    db_session.refresh(row)
    after = binding_to_dict(row)
    return {"binding": after, "impact": impact(None, after)}


def update_binding(
    db_session: Session, binding_id: str, changes: Dict[str, Any], *, operator: Optional[UUID]
) -> Dict[str, Any]:
    from app.services.notification_deliveries import utc_now

    row = _get(db_session, binding_id)
    before = binding_to_dict(row)
    merged = {
        k: before[k]
        for k in ("department_id", "department_name", "include_children", "group_type", "platform",
                  "client_id", "chat_id", "name", "enabled")
    }
    merged.update({k: v for k, v in changes.items() if k in merged})
    _validate(merged)
    for k, v in merged.items():
        setattr(row, k, v)
    row.updated_by = operator
    row.updated_at = utc_now()
    db_session.add(row)
    after = binding_to_dict(row)
    _audit(db_session, target_id=str(row.id), action="update", operator=operator, before=before, after=after)
    db_session.commit()
    return {"binding": after, "impact": impact(before, after)}


def delete_binding(db_session: Session, binding_id: str, *, operator: Optional[UUID]) -> Dict[str, Any]:
    row = _get(db_session, binding_id)
    before = binding_to_dict(row)
    db_session.delete(row)
    _audit(db_session, target_id=before["id"], action="delete", operator=operator, before=before, after=None)
    db_session.commit()
    return {"binding": before, "impact": impact(before, None)}


# ---- 客户群、商机群（只读 feishu_customer_group）---------------------------------


def query_entity_groups(
    db_session: Session,
    *,
    entity_type: Optional[str] = None,
    entity_ids: Optional[Sequence[str]] = None,
    customer_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """生效中且有 chat_id 的客户群、商机群。表不存在的租户返回空。"""
    conditions = ["status = 'active'", "chat_id IS NOT NULL", "chat_id <> ''"]
    params: Dict[str, Any] = {}
    if entity_type:
        aliases = _ENTITY_TYPE_ALIASES.get(entity_type, (entity_type,))
        names = []
        for i, alias in enumerate(aliases):
            params[f"et{i}"] = alias
            names.append(f":et{i}")
        conditions.append(f"entity_type IN ({', '.join(names)})")
    ids = [str(i) for i in entity_ids or [] if i]
    if entity_ids is not None:
        if not ids:
            return []
        names = []
        for i, value in enumerate(ids):
            params[f"id{i}"] = value
            names.append(f":id{i}")
        conditions.append(f"entity_id IN ({', '.join(names)})")
    if customer_id:
        params["cid"] = customer_id
        conditions.append("customer_id = :cid")
    sql = (
        "SELECT entity_type, entity_id, customer_id, chat_id, chat_name, status "
        f"FROM feishu_customer_group WHERE {' AND '.join(conditions)}"
    )
    try:
        with savepoint(db_session):
            rows = db_session.exec(text(sql).bindparams(**params)).all()
    except Exception as exc:
        logger.info("feishu_customer_group not readable, treat as empty: %s", exc)
        return []
    out = []
    for row in rows:
        raw_type = str(row[0] or "")
        out.append(
            {
                "entity_type": ENTITY_ACCOUNT if raw_type in _ENTITY_TYPE_ALIASES[ENTITY_ACCOUNT] else raw_type,
                "entity_id": str(row[1] or ""),
                "customer_id": str(row[2]) if row[2] is not None else None,
                "chat_id": str(row[3]),
                "name": row[4],
                "status": row[5],
            }
        )
    return out
