"""抄送规则读写（notification_cc_rules）。event_type 存场景 id，接收人随规则一起提交。

不做版本：写操作返回影响（哪些场景在用这组规则、接收人增减、作用范围变化），并写操作日志。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Sequence
from uuid import UUID

from sqlmodel import Session, select

from app.models.notification_cc_rule import (
    SCOPE_TYPE_DEPARTMENT,
    SCOPE_TYPE_GLOBAL,
    SCOPE_TYPE_USER,
    NotificationCcRule,
    NotificationCcRuleRecipient,
    event_types_for_scene,
)
from app.models.notification_group_binding import NotificationConfigAuditLog
from app.services.notification_registry import (
    KIND_CC_RULE,
    get_registration,
    list_registrations,
)

logger = logging.getLogger(__name__)

AUDIT_TARGET_CC_RULE = "cc_rule"
SCOPE_TYPES = (SCOPE_TYPE_USER, SCOPE_TYPE_DEPARTMENT, SCOPE_TYPE_GLOBAL)
_RULE_FIELDS = ("scene", "scope_type", "scope_user_id", "scope_department_id", "include_children", "priority",
                "enabled", "description")


class CcRuleError(ValueError):
    def __init__(self, message: str, *, status_code: int = 422):
        super().__init__(message)
        self.status_code = status_code


def _uuid(value: Any, field: str) -> Optional[UUID]:
    if value in (None, ""):
        return None
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (TypeError, ValueError):
        raise CcRuleError(f"{field} is not a valid user id")


def _rule_scene(rule: NotificationCcRule) -> str:
    for reg in list_registrations():
        if rule.event_type in event_types_for_scene(reg.scene):
            return reg.scene
    return rule.event_type


def rule_to_dict(rule: NotificationCcRule) -> Dict[str, Any]:
    return {
        "id": rule.id,
        "scene": _rule_scene(rule),
        "scope_type": rule.scope_type,
        "scope_user_id": str(rule.scope_user_id) if rule.scope_user_id else None,
        "scope_department_id": rule.scope_department_id,
        "include_children": bool(rule.include_children),
        "priority": rule.priority,
        "enabled": bool(rule.enabled),
        "description": rule.description,
        "recipient_user_ids": sorted(str(r.user_id) for r in rule.recipients or []),
        "created_at": rule.created_at.isoformat() if rule.created_at else None,
        "updated_at": rule.updated_at.isoformat() if rule.updated_at else None,
    }


def _scenes_using(db_session: Session, scene: str) -> List[str]:
    """生效策略里有抄送目标、用这个场景规则的场景。拜访上下文都用拜访卡片的规则。"""
    from app.services.notification_policy_store import load_active_policy

    reg = get_registration(scene)
    if reg is None:
        return []
    found = []
    for other in list_registrations():
        if other.context_type != reg.context_type or KIND_CC_RULE not in other.allowed_kinds:
            continue
        try:
            policy = load_active_policy(db_session, other.scene)
        except Exception as exc:
            logger.warning("Failed to load policy for cc impact scene=%s: %s", other.scene, exc)
            continue
        targets = (policy.audience or {}).get("targets") or []
        if any(isinstance(t, dict) and t.get("kind") == KIND_CC_RULE for t in targets):
            found.append(other.scene)
    return found


def impact(before: Optional[Dict[str, Any]], after: Optional[Dict[str, Any]],
           scenes: List[str]) -> Dict[str, Any]:
    def active_recipients(rule: Optional[Dict[str, Any]]) -> set:
        return set(rule["recipient_user_ids"]) if rule and rule.get("enabled") else set()

    def scope(rule: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not rule:
            return None
        return {k: rule.get(k) for k in ("scope_type", "scope_user_id", "scope_department_id",
                                          "include_children", "enabled")}

    old, new = active_recipients(before), active_recipients(after)
    return {
        "scenes": scenes,
        "recipients_added": sorted(new - old),
        "recipients_removed": sorted(old - new),
        "scope_before": scope(before),
        "scope_after": scope(after),
        "scope_changed": scope(before) != scope(after),
    }


def _audit(db_session: Session, *, target_id: str, action: str, operator: Any,
           before: Optional[Dict[str, Any]], after: Optional[Dict[str, Any]]) -> None:
    db_session.add(
        NotificationConfigAuditLog(
            target_type=AUDIT_TARGET_CC_RULE,
            target_id=target_id,
            action=action,
            operator=_uuid(operator, "operator") if operator else None,
            before=before,
            after=after,
        )
    )


def _validate(db_session: Session, fields: Dict[str, Any], recipient_ids: List[UUID]) -> None:
    from app.models.auth import User

    reg = get_registration(fields.get("scene"))
    if reg is None or KIND_CC_RULE not in reg.allowed_kinds:
        raise CcRuleError(f"scene does not support cc rules: {fields.get('scene')}")
    fields["scene"] = reg.scene
    scope_type = fields.get("scope_type")
    if scope_type not in SCOPE_TYPES:
        raise CcRuleError(f"unknown scope_type: {scope_type}")
    if scope_type == SCOPE_TYPE_USER:
        if not fields.get("scope_user_id"):
            raise CcRuleError("scope_type=user requires scope_user_id")
        fields["scope_department_id"] = None
        fields["include_children"] = False
    elif scope_type == SCOPE_TYPE_DEPARTMENT:
        if not (fields.get("scope_department_id") or "").strip():
            raise CcRuleError("scope_type=department requires scope_department_id")
        fields["scope_user_id"] = None
    else:
        fields["scope_user_id"] = None
        fields["scope_department_id"] = None
        fields["include_children"] = False
    if not recipient_ids:
        raise CcRuleError("recipient_user_ids must not be empty")
    wanted = set(recipient_ids)
    if fields.get("scope_user_id"):
        wanted.add(fields["scope_user_id"])
    found = set(db_session.exec(select(User.id).where(User.id.in_(list(wanted)))).all())
    missing = sorted(str(u) for u in wanted - found)
    if missing:
        raise CcRuleError(f"unknown users: {', '.join(missing)}")


def _recipient_ids(values: Optional[Sequence[Any]]) -> List[UUID]:
    out: List[UUID] = []
    for value in values or []:
        uid = _uuid(value, "recipient_user_ids")
        if uid and uid not in out:
            out.append(uid)
    return out


def _apply(rule: NotificationCcRule, fields: Dict[str, Any]) -> None:
    rule.event_type = fields["scene"]
    for key in ("scope_type", "scope_user_id", "scope_department_id", "include_children", "priority",
                "enabled", "description"):
        setattr(rule, key, fields.get(key))


def _replace_recipients(db_session: Session, rule: NotificationCcRule, recipient_ids: List[UUID]) -> None:
    existing = {r.user_id: r for r in rule.recipients or []}
    for uid, row in existing.items():
        if uid not in recipient_ids:
            db_session.delete(row)
    for uid in recipient_ids:
        if uid not in existing:
            db_session.add(NotificationCcRuleRecipient(rule_id=rule.id, user_id=uid))


def list_rules(
    db_session: Session,
    *,
    scene: Optional[str] = None,
    scope_type: Optional[str] = None,
    enabled: Optional[bool] = None,
) -> List[Dict[str, Any]]:
    stmt = select(NotificationCcRule)
    if scene:
        stmt = stmt.where(NotificationCcRule.event_type.in_(event_types_for_scene(scene)))
    if scope_type:
        stmt = stmt.where(NotificationCcRule.scope_type == scope_type)
    if enabled is not None:
        stmt = stmt.where(NotificationCcRule.enabled == enabled)
    rows = db_session.exec(stmt.order_by(NotificationCcRule.priority.desc(), NotificationCcRule.id.asc())).all()
    return [rule_to_dict(r) for r in rows]


def _get(db_session: Session, rule_id: int) -> NotificationCcRule:
    rule = db_session.get(NotificationCcRule, rule_id)
    if rule is None:
        raise CcRuleError(f"cc rule not found: {rule_id}", status_code=404)
    return rule


def _normalize(fields: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(fields)
    out["scope_user_id"] = _uuid(out.get("scope_user_id"), "scope_user_id")
    out["scope_department_id"] = (out.get("scope_department_id") or "").strip() or None
    out["include_children"] = bool(out.get("include_children"))
    out["priority"] = int(out.get("priority") or 0)
    out["enabled"] = True if out.get("enabled") is None else bool(out["enabled"])
    return out


def create_rule(db_session: Session, fields: Dict[str, Any], recipient_user_ids: Sequence[Any], *,
                operator: Any) -> Dict[str, Any]:
    fields = _normalize(fields)
    recipients = _recipient_ids(recipient_user_ids)
    _validate(db_session, fields, recipients)
    rule = NotificationCcRule(event_type=fields["scene"], scope_type=fields["scope_type"])
    _apply(rule, fields)
    db_session.add(rule)
    db_session.flush()
    _replace_recipients(db_session, rule, recipients)
    db_session.flush()
    db_session.refresh(rule)
    after = rule_to_dict(rule)
    _audit(db_session, target_id=str(rule.id), action="create", operator=operator, before=None, after=after)
    db_session.commit()
    return {"rule": after, "impact": impact(None, after, _scenes_using(db_session, fields["scene"]))}


def update_rule(db_session: Session, rule_id: int, changes: Dict[str, Any],
                recipient_user_ids: Optional[Sequence[Any]], *, operator: Any) -> Dict[str, Any]:
    rule = _get(db_session, rule_id)
    before = rule_to_dict(rule)
    merged = {k: before[k] for k in _RULE_FIELDS}
    merged.update({k: v for k, v in changes.items() if k in _RULE_FIELDS})
    merged = _normalize(merged)
    recipients = (
        _recipient_ids(recipient_user_ids)
        if recipient_user_ids is not None
        else [UUID(u) for u in before["recipient_user_ids"]]
    )
    _validate(db_session, merged, recipients)
    _apply(rule, merged)
    db_session.add(rule)
    _replace_recipients(db_session, rule, recipients)
    db_session.flush()
    db_session.refresh(rule)
    after = rule_to_dict(rule)
    _audit(db_session, target_id=str(rule.id), action="update", operator=operator, before=before, after=after)
    db_session.commit()
    scenes = sorted(set(_scenes_using(db_session, before["scene"])) | set(_scenes_using(db_session, merged["scene"])))
    return {"rule": after, "impact": impact(before, after, scenes)}


def delete_rule(db_session: Session, rule_id: int, *, operator: Any) -> Dict[str, Any]:
    rule = _get(db_session, rule_id)
    before = rule_to_dict(rule)
    for row in list(rule.recipients or []):
        db_session.delete(row)
    db_session.delete(rule)
    _audit(db_session, target_id=str(rule_id), action="delete", operator=operator, before=before, after=None)
    db_session.commit()
    return {"rule": before, "impact": impact(before, None, _scenes_using(db_session, before["scene"]))}


def match_rules(
    db_session: Session,
    *,
    scene: str,
    recorder_user_id: str,
    recorder_department_id: Optional[str] = None,
) -> Dict[str, Any]:
    """这个录入人会命中哪些规则，合并后的抄送名单（同一人取最具体的范围）。"""
    from app.repositories.notification_cc_rule import notification_cc_rule_repo
    from app.repositories.user_profile import user_profile_repo
    from app.services.visit_record_cc_resolver import (
        _profile_to_recipient,
        _resolve_recorder_department_id,
    )

    reg = get_registration(scene)
    if reg is None or KIND_CC_RULE not in reg.allowed_kinds:
        raise CcRuleError(f"scene does not support cc rules: {scene}")
    recorder = _uuid(recorder_user_id, "recorder_user_id")
    if recorder is None:
        raise CcRuleError("recorder_user_id is required")
    dept_id = _resolve_recorder_department_id(
        db_session, recorder_user_id=recorder, recorder_department_id=recorder_department_id
    )
    rules = notification_cc_rule_repo.list_enabled_rules_for_recorder(
        db_session, scene=reg.scene, recorder_user_id=recorder, recorder_department_id=dept_id
    )
    scopes = notification_cc_rule_repo.merge_recipient_scopes(rules)
    profiles = {p.user_id: p for p in user_profile_repo.get_by_user_ids(db_session, [u for u, _ in scopes])}
    recipients = []
    for uid, cc_scope in scopes:
        profile = profiles.get(uid)
        pushable = _profile_to_recipient(profile, recipient_type="configured_cc", cc_scope=cc_scope)
        recipients.append(
            {
                "user_id": str(uid),
                "name": getattr(profile, "name", None),
                "cc_scope": cc_scope,
                "platform": pushable.get("platform") if pushable else None,
                "deliverable": pushable is not None,
            }
        )
    return {
        "scene": reg.scene,
        "recorder_user_id": str(recorder),
        "recorder_department_id": dept_id,
        "rules": [rule_to_dict(r) for r in rules],
        "recipients": recipients,
    }
