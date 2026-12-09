"""推送流水线（拜访上下文）：按场景策略解析目标、合并、抑制、定呈现，并与现行路径做影子比对。

阶段：门控 → 变体 → 目标 → 合并 → 抑制 → 偏好 → 计费 → 发送 → 记录。
本模块负责到“偏好”为止的受众解析；发送与记录由场景处理函数完成。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from sqlmodel import Session

from app.core.config import settings
from app.core.db import recover_session, savepoint
from app.services.notification_deliveries import (
    STATUS_FAILED,
    STATUS_LEGACY_ONLY,
    STATUS_PIPELINE_ONLY,
    STATUS_PRESENTATION_MISMATCH,
    STATUS_SENT,
    SUPPRESSED_BY_OPTED_OUT,
    SUPPRESSED_BY_REVIEW_GROUP,
    TARGET_GROUP,
    TARGET_USER,
    DeliveryBatch,
)
from app.services.notification_group_bindings import (
    ENTITY_ACCOUNT,
    ENTITY_OPPORTUNITY,
    REASON_NO_ENTITY,
    REASON_PLATFORM_UNRESOLVED,
    query_entity_groups,
    tenant_push_platform,
)
from app.services.notification_policy_store import ActivePolicy
from app.services.notification_registry import (
    KIND_CC_RULE,
    KIND_DEPARTMENT_GROUP,
    KIND_ENTITY_GROUP,
    KIND_INSTANCE_ROLE,
    SUPPRESS_GROUP_REPLACES_ALL,
    SUPPRESS_GROUP_REPLACES_ROLES,
    get_registration,
)

logger = logging.getLogger(__name__)

GROUP_ROLES = {"review": "review_group", "brief": "brief_group"}
_GROUP_NOTIFICATION_TYPES = {"review": "department_review", "brief": "visit_record"}

UNAVAILABLE_KIND = "kind_not_available"


@dataclass
class VisitSubject:
    record_id: str
    visit_record: Dict[str, Any]
    recorder_name: Optional[str]
    recorder_id: Optional[str]
    recorder_profile: Any
    recorder_user_id: Optional[str]
    department_id: Optional[str]
    department_name: Optional[str]
    department_chain: Tuple[str, ...] = ()
    account_id: Optional[str] = None
    opportunity_id: Optional[str] = None


@dataclass
class PipelineResult:
    scene: str
    variant: str
    policy: ActivePolicy
    gate_open: bool = True
    gate_closed_by: List[str] = field(default_factory=list)
    users: List[Dict[str, Any]] = field(default_factory=list)
    groups: List[Dict[str, Any]] = field(default_factory=list)
    suppressed: List[Dict[str, Any]] = field(default_factory=list)
    unavailable: List[Dict[str, Any]] = field(default_factory=list)
    # 解析到但发不出去的群（如客户群定不了平台），记为 skipped
    skipped_groups: List[Dict[str, Any]] = field(default_factory=list)

    def users_by_platform(self) -> Dict[str, List[Dict[str, Any]]]:
        by_platform: Dict[str, List[Dict[str, Any]]] = {}
        for user in self.users:
            by_platform.setdefault(str(user.get("platform") or ""), []).append(user)
        return by_platform

    def destinations(self) -> Dict[Tuple[str, str, str], Dict[str, Any]]:
        out: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
        for user in self.users:
            out[(TARGET_USER, target_id_of(user), str(user.get("platform") or ""))] = {
                "role": user.get("type"),
                "presentation": user.get("presentation"),
                "name": user.get("name"),
            }
        for group in self.groups:
            out[(TARGET_GROUP, str(group.get("chat_id") or ""), str(group.get("platform") or ""))] = {
                "role": group.get("role"),
                "presentation": group.get("presentation"),
                "name": group.get("name"),
            }
        return out


def target_id_of(recipient: Dict[str, Any]) -> str:
    for key in ("user_id", "userId", "open_id"):
        value = str(recipient.get(key) or "").strip()
        if value:
            return value
    return ""


# ---- 上下文 --------------------------------------------------------------------


def load_visit_subject(db_session: Session, record_id: str) -> Optional[VisitSubject]:
    from sqlmodel import select

    from app.crm.save_engine import _crm_visit_record_row_to_push_dict, fill_sales_visit_record_fields
    from app.models.crm_sales_visit_records import CRMSalesVisitRecord

    row = db_session.exec(
        select(CRMSalesVisitRecord).where(CRMSalesVisitRecord.record_id == record_id)
    ).first()
    if row is None:
        return None
    visit_record = fill_sales_visit_record_fields(_crm_visit_record_row_to_push_dict(row), db_session)
    return build_visit_subject(db_session, record_id, visit_record)


def _clean_id(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    return text or None


def build_visit_subject(
    db_session: Session,
    record_id: str,
    visit_record: Dict[str, Any],
    *,
    opportunity_id: Optional[str] = None,
) -> VisitSubject:
    """opportunity_id 由调用方给出时（如商机评估），优先于拜访记录上的商机。"""
    from app.repositories.department_mirror import department_mirror_repo
    from app.services.platform_notification_service import platform_notification_service

    recorder_id = visit_record.get("recorder_id")
    recorder_name = visit_record.get("recorder")
    profile = platform_notification_service._resolve_recorder_profile(
        db_session, recorder_name=recorder_name, recorder_id=recorder_id
    )
    dept_id = visit_record.get("recorder_department_id")
    chain: Tuple[str, ...] = ()
    if dept_id:
        try:
            chains = department_mirror_repo.get_ancestor_chains_bulk(db_session, [dept_id])
            chain = tuple(str(d) for d, _ in chains.get(str(dept_id).strip(), []))
        except Exception as exc:
            logger.warning("Failed to load department chain dept=%s: %s", dept_id, exc)
    return VisitSubject(
        record_id=record_id,
        visit_record=visit_record,
        recorder_name=recorder_name,
        recorder_id=recorder_id,
        recorder_profile=profile,
        recorder_user_id=str(profile.user_id) if profile is not None and profile.user_id else None,
        department_id=str(dept_id) if dept_id else None,
        department_name=visit_record.get("recorder_department_name"),
        department_chain=chain,
        account_id=_clean_id(visit_record.get("account_id")),
        opportunity_id=_clean_id(opportunity_id) or _clean_id(visit_record.get("opportunity_id")),
    )


def scope_matches(scope: Optional[Dict[str, Any]], subject: VisitSubject) -> bool:
    """目标的作用域按记录人匹配：全部 / 某部门（可含子部门）/ 某人。"""
    scope = scope or {}
    level = scope.get("level") or "all"
    if level == "all":
        return True
    if level == "user":
        return bool(subject.recorder_user_id) and str(scope.get("user_id") or "") == subject.recorder_user_id
    if level == "department":
        dept = str(scope.get("department_id") or "")
        if not dept:
            return False
        if dept == (subject.department_id or ""):
            return True
        return bool(scope.get("include_children")) and dept in subject.department_chain
    return False


# ---- 解析 ----------------------------------------------------------------------


def _closed_gates(scene: str) -> List[str]:
    reg = get_registration(scene)
    closed: List[str] = []
    for gate in reg.gates if reg else ():
        if gate.scheduled_only:
            continue
        if not bool(getattr(settings, gate.env, False)):
            closed.append(gate.env)
    return closed


def _presentation(policy: ActivePolicy, dest: str) -> Optional[str]:
    value = policy.presentation(dest)
    if value:
        return value
    reg = get_registration(policy.scene)
    options = (reg.presentation_options or {}).get(dest) if reg else None
    return options[0] if options else None


def resolve_visit_audience(
    db_session: Session,
    policy: ActivePolicy,
    subject: VisitSubject,
    *,
    variant: str = "",
) -> PipelineResult:
    from app.services.platform_notification_service import platform_notification_service as service
    from app.services.visit_record_cc_resolver import resolve_visit_record_cc_recipients

    closed = _closed_gates(policy.scene)
    result = PipelineResult(
        scene=policy.scene,
        variant=variant,
        policy=policy,
        gate_open=not closed,
        gate_closed_by=closed,
    )
    audience = policy.audience or {}
    targets = [t for t in audience.get("targets") or [] if isinstance(t, dict)]

    roles: set = set()
    want_cc = False
    group_targets: List[Dict[str, Any]] = []
    entity_targets: List[Dict[str, Any]] = []
    for target in targets:
        kind = target.get("kind")
        if not scope_matches(target.get("scope"), subject):
            continue
        if kind == KIND_INSTANCE_ROLE:
            roles.update(str(r) for r in target.get("roles") or [])
        elif kind == KIND_CC_RULE:
            want_cc = True
        elif kind == KIND_DEPARTMENT_GROUP:
            group_targets.append(target)
        elif kind == KIND_ENTITY_GROUP:
            entity_targets.append(target)
        else:
            result.unavailable.append({"kind": kind, "reason": UNAVAILABLE_KIND})

    candidates: List[Dict[str, Any]] = []
    if roles & {"recorder", "leader"}:
        by_platform = service.get_recipients_for_recorder(
            db_session,
            recorder_name=subject.recorder_name,
            recorder_id=subject.recorder_id,
            recorder_profile=subject.recorder_profile,
        )
        candidates.extend(r for r in service._flatten_by_platform(by_platform) if r.get("type") in roles)
    if "collaborative_participant" in roles:
        collaborative = service._get_collaborative_participants_recipients(db_session, subject.visit_record)
        candidates.extend(service._flatten_by_platform(collaborative))
    if want_cc:
        cc = resolve_visit_record_cc_recipients(
            db_session,
            recorder_user_id=subject.recorder_user_id,
            recorder_department_id=subject.department_id,
        )
        candidates.extend(service._supported_cc_recipients(cc))

    merged = [
        r for recipients in service._collapse_visit_recipients(db_session, candidates).values() for r in recipients
    ]

    groups: List[Dict[str, Any]] = []
    seen_groups: set = set()
    found_types: set = set()
    for target in sorted(group_targets, key=lambda t: 0 if t.get("group_type") == "review" else 1):
        group_type = str(target.get("group_type") or "")
        kwargs: Dict[str, Any] = {}
        if group_type == "review":
            kwargs["review_scope"] = target.get("review_scope") or "visit"
        found = service._get_group_chats_by_department(
            department_id=subject.department_id,
            department_name=subject.department_name,
            notification_type=_GROUP_NOTIFICATION_TYPES.get(group_type),
            db_session=db_session,
            **kwargs,
        )
        if found:
            found_types.add(group_type)
        role = GROUP_ROLES.get(group_type, group_type)
        for group in found or []:
            key = (str(group.get("platform") or ""), str(group.get("chat_id") or ""))
            if not key[0] or not key[1] or key in seen_groups:
                continue
            seen_groups.add(key)
            groups.append({**group, "role": role, "presentation": _presentation(policy, role)})

    for target in entity_targets:
        _resolve_entity_group(db_session, policy, subject, target, result, groups, seen_groups)

    users: List[Dict[str, Any]] = []
    rules = [r for r in audience.get("suppress") or [] if isinstance(r, dict)]
    for recipient in merged:
        reason = _suppressed_by(recipient, rules, found_types, has_groups=bool(groups))
        if reason:
            result.suppressed.append({**recipient, "suppressed_by": reason})
            continue
        users.append({**recipient, "presentation": _presentation(policy, str(recipient.get("type") or ""))})

    result.users = users
    result.groups = groups
    return result


def _entity_lookups(subject: VisitSubject, target: Dict[str, Any]) -> List[Tuple[str, str]]:
    entity_type = str(target.get("entity_type") or "")
    lookups: List[Tuple[str, str]] = []
    if entity_type == ENTITY_OPPORTUNITY and subject.opportunity_id:
        lookups.append((ENTITY_OPPORTUNITY, subject.opportunity_id))
    if subject.account_id and (
        entity_type == ENTITY_ACCOUNT or (entity_type == ENTITY_OPPORTUNITY and target.get("fallback_to_account"))
    ):
        lookups.append((ENTITY_ACCOUNT, subject.account_id))
    return lookups


def _resolve_entity_group(
    db_session: Session,
    policy: ActivePolicy,
    subject: VisitSubject,
    target: Dict[str, Any],
    result: PipelineResult,
    groups: List[Dict[str, Any]],
    seen_groups: set,
) -> None:
    """客户群 / 商机群：商机没有群且允许回退时取客户群。群表只有 chat_id，平台取本租户唯一的推送平台。"""
    entity_type = target.get("entity_type")
    found: List[Dict[str, Any]] = []
    for lookup_type, lookup_id in _entity_lookups(subject, target):
        found = query_entity_groups(db_session, entity_type=lookup_type, entity_ids=[lookup_id])
        if found:
            break
    if not found:
        result.unavailable.append({"kind": KIND_ENTITY_GROUP, "entity_type": entity_type, "reason": REASON_NO_ENTITY})
        return
    platform = tenant_push_platform()
    role = KIND_ENTITY_GROUP
    for row in found:
        group = {
            "platform": platform,
            "chat_id": row["chat_id"],
            "name": row.get("name"),
            "entity_type": row.get("entity_type"),
            "entity_id": row.get("entity_id"),
            "role": role,
            "presentation": _presentation(policy, role),
        }
        if platform is None:
            result.skipped_groups.append({**group, "reason": REASON_PLATFORM_UNRESOLVED})
            continue
        key = (platform, str(row["chat_id"]))
        if key in seen_groups:
            continue
        seen_groups.add(key)
        groups.append(group)
    if platform is None:
        result.unavailable.append(
            {"kind": KIND_ENTITY_GROUP, "entity_type": entity_type, "reason": REASON_PLATFORM_UNRESOLVED}
        )


def _suppressed_by(
    recipient: Dict[str, Any],
    rules: Iterable[Dict[str, Any]],
    found_group_types: set,
    *,
    has_groups: bool,
) -> Optional[str]:
    rtype = recipient.get("type")
    for rule in rules:
        if rule.get("rule") == SUPPRESS_GROUP_REPLACES_ALL and has_groups:
            return SUPPRESSED_BY_REVIEW_GROUP
        if rule.get("rule") != SUPPRESS_GROUP_REPLACES_ROLES:
            continue
        if str(rule.get("group_type") or "review") not in found_group_types:
            continue
        if rtype not in set(rule.get("roles") or []):
            continue
        keep = set(rule.get("keep_cc_scopes") or ["user"])
        if rtype == "configured_cc" and recipient.get("cc_scope") in keep:
            continue
        return SUPPRESSED_BY_REVIEW_GROUP
    return None


def add_suppressed(deliveries: DeliveryBatch, result: PipelineResult) -> None:
    for recipient in result.suppressed:
        deliveries.add_user(recipient, status="skipped", suppressed_by=recipient.get("suppressed_by"))
    for group in result.skipped_groups:
        deliveries.add_group(group, role=str(group.get("role")), status="skipped", error=group.get("reason"))


# ---- 比对 ----------------------------------------------------------------------


def legacy_destinations(
    rows: Iterable[Dict[str, Any]],
    presentation_of_role: Any,
) -> Dict[Tuple[str, str, str], Dict[str, Any]]:
    """现行路径实际尝试发送（成功或失败）的目的地。"""
    out: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for row in rows:
        if row.get("status") not in (STATUS_SENT, STATUS_FAILED):
            continue
        key = (str(row.get("target_type")), str(row.get("target_id") or ""), str(row.get("platform") or ""))
        out[key] = {
            "role": row.get("role"),
            "presentation": presentation_of_role(row.get("role")),
            "name": row.get("target_name"),
        }
    return out


def diff_destinations(
    before: Dict[Tuple[str, str, str], Dict[str, Any]],
    after: Dict[Tuple[str, str, str], Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """before 是现行（或当前生效），after 是流水线（或草稿）。"""
    diffs: List[Dict[str, Any]] = []
    for key in sorted(set(before) | set(after)):
        target_type, target_id, platform = key
        b, a = before.get(key), after.get(key)
        base = {"target_type": target_type, "target_id": target_id, "platform": platform or None}
        if b and not a:
            diffs.append({**base, "status": STATUS_LEGACY_ONLY, "name": b.get("name"), "role": b.get("role"),
                          "before": b, "after": None})
        elif a and not b:
            diffs.append({**base, "status": STATUS_PIPELINE_ONLY, "name": a.get("name"), "role": a.get("role"),
                          "before": None, "after": a})
        elif b.get("presentation") != a.get("presentation"):
            diffs.append({**base, "status": STATUS_PRESENTATION_MISMATCH, "name": a.get("name"),
                          "role": a.get("role"), "before": b, "after": a})
    return diffs


def shadow_batch(live: DeliveryBatch, result: PipelineResult, diffs: List[Dict[str, Any]]) -> DeliveryBatch:
    shadow = DeliveryBatch(
        scene=live.scene,
        entity_type=live.entity_type,
        entity_id=live.entity_id,
        trigger_key=live.trigger_key,
        variant=live.variant,
        mode="shadow",
        policy_version=result.policy.version,
        audience_id=result.policy.audience_id,
        audience_version=result.policy.audience_version,
    )
    for diff in diffs:
        before, after = diff.get("before") or {}, diff.get("after") or {}
        shadow.rows.append(
            {
                "target_type": diff["target_type"],
                "target_id": diff["target_id"],
                "target_name": diff.get("name"),
                "platform": diff.get("platform"),
                "role": diff.get("role"),
                "status": diff["status"],
                "error": (
                    f"legacy={before.get('role') or '-'}/{before.get('presentation') or '-'} "
                    f"pipeline={after.get('role') or '-'}/{after.get('presentation') or '-'}"
                ),
                "retryable": None,
                "suppressed_by": None,
                "billed": False,
            }
        )
    return shadow


def run_shadow(
    db_session: Session,
    deliveries: DeliveryBatch,
    visit_record: Dict[str, Any],
    *,
    legacy_presentation: Callable[[Any], Optional[str]],
    opportunity_id: Optional[str] = None,
) -> None:
    """流水线按生效策略再解析一遍，与现行路径实际尝试的目的地比对。只记差异，不发送，失败不影响现行路径。"""
    from app.services.notification_policy_store import load_active_policy, record_shadow_run

    scene = deliveries.scene
    try:
        with savepoint(db_session):
            policy = load_active_policy(db_session, scene)
            subject = build_visit_subject(
                db_session, deliveries.entity_id, visit_record, opportunity_id=opportunity_id
            )
            result = resolve_visit_audience(db_session, policy, subject, variant=deliveries.variant)
            diffs = diff_destinations(
                legacy_destinations(deliveries.rows, legacy_presentation),
                result.destinations(),
            )
        if diffs:
            shadow_batch(deliveries, result, diffs).save(db_session)
        record_shadow_run(db_session, scene, has_diff=bool(diffs))
    except Exception as exc:
        recover_session(db_session)
        logger.warning(
            "%s shadow run failed entity_id=%s: %s", scene, deliveries.entity_id, exc, exc_info=True
        )


def preview_payload(result: PipelineResult) -> Dict[str, Any]:
    def user_view(r: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "user_id": r.get("user_id"),
            "open_id": r.get("open_id"),
            "name": r.get("name"),
            "role": r.get("type"),
            "platform": r.get("platform"),
            "cc_scope": r.get("cc_scope"),
            "presentation": r.get("presentation"),
        }

    return {
        "scene": result.scene,
        "variant": result.variant or None,
        "gate": {"open": result.gate_open, "closed_by": result.gate_closed_by},
        "policy_version": result.policy.version,
        "policy_source": result.policy.source,
        "audience_id": result.policy.audience_id,
        "audience_version": result.policy.audience_version,
        "will_send": [user_view(r) for r in result.users],
        "groups": [
            {
                "chat_id": g.get("chat_id"),
                "name": g.get("name"),
                "platform": g.get("platform"),
                "role": g.get("role"),
                "presentation": g.get("presentation"),
            }
            for g in result.groups
        ],
        "skipped_groups": [
            {
                "chat_id": g.get("chat_id"),
                "name": g.get("name"),
                "role": g.get("role"),
                "entity_type": g.get("entity_type"),
                "entity_id": g.get("entity_id"),
                "reason": g.get("reason"),
            }
            for g in result.skipped_groups
        ],
        "suppressed": [
            {**user_view(r), "reason": r.get("suppressed_by")}
            for r in result.suppressed
            if r.get("suppressed_by") != SUPPRESSED_BY_OPTED_OUT
        ],
        "opted_out": [
            user_view(r) for r in result.suppressed if r.get("suppressed_by") == SUPPRESSED_BY_OPTED_OUT
        ],
        "quota_insufficient": [],
        "unavailable_targets": result.unavailable,
        "warnings": result.policy.warnings,
    }
