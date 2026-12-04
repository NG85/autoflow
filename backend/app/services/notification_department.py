"""推送流水线（部门上下文）：部门日报、部门周报（kpi_card 与 Markdown 两个变体）。

受众解析到偏好为止：部门负责人（可带接收权限）、指定名单、权限持有人、部门群，
再按作用域筛、去重、“有群只发群”、个人退订（按本部门）。发送与计费仍在各场景的处理函数里。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from sqlmodel import Session

from app.services.notification_company import (
    UNAVAILABLE_KIND,
    CompanyRun,
    _dedupe,
)
from app.services.notification_deliveries import (
    ENTITY_DEPARTMENT,
    SUPPRESSED_BY_OPTED_OUT,
    SUPPRESSED_BY_REVIEW_GROUP,
)
from app.services.notification_pipeline import (
    GROUP_ROLES,
    _GROUP_NOTIFICATION_TYPES,
    PipelineResult,
    _closed_gates,
    target_id_of,
)
from app.services.notification_policy_store import ActivePolicy
from app.services.notification_registry import (
    KIND_DEPARTMENT_GROUP,
    KIND_INSTANCE_ROLE,
    KIND_NAMED_USERS,
    KIND_OAUTH_PERMISSION,
    PREF_NONE,
    ROLE_DEPARTMENT_LEADER,
    SUPPRESS_GROUP_REPLACES_ALL,
    get_registration,
)

logger = logging.getLogger(__name__)

# 指定名单里的人在发送记录里的角色，沿用现行 Markdown 路径的 type
_NAMED_TYPE = "variant_override"


@dataclass
class DepartmentSubject:
    """一次部门推送的上下文。

    group_department_id：查部门群时用的部门 id；kpi 路径按名称查（None），Markdown 路径按请求里的部门 id。
    leaders：调用方给的负责人（定时任务传 OAuth 负责人），为空时按名称查。
    """

    department_name: str
    group_department_id: Optional[str] = None
    opt_out_department_ids: List[str] = field(default_factory=lambda: [""])
    leaders: Optional[List[Dict[str, Any]]] = None
    _department_ids: Optional[List[str]] = None
    _chain_ids: Optional[set] = None

    def department_ids(self, db_session: Session) -> Tuple[List[str], set]:
        """本部门 id（按名称）与祖先链 id，作用域匹配用，按需查一次。"""
        if self._department_ids is None:
            from app.repositories.department_mirror import department_mirror_repo

            ids = [self.group_department_id] if self.group_department_id else []
            ids += [
                i for i in department_mirror_repo.get_department_ids_by_name(db_session, self.department_name) or []
                if i not in ids
            ]
            chains = department_mirror_repo.get_ancestor_chains_bulk(db_session, ids) if ids else {}
            self._department_ids = ids
            self._chain_ids = {aid for chain in chains.values() for (aid, _) in chain}
        return self._department_ids, self._chain_ids or set()


def _scope_matches(db_session: Session, scope: Optional[Dict[str, Any]], subject: DepartmentSubject) -> bool:
    """部门级作用域按本部门匹配；人员级作用域在解析后按人筛。"""
    scope = scope or {}
    level = scope.get("level") or "all"
    if level != "department":
        return True
    dept = str(scope.get("department_id") or "")
    if not dept:
        return False
    ids, chain = subject.department_ids(db_session)
    if dept in ids:
        return True
    return bool(scope.get("include_children")) and dept in chain


def _scope_user(scope: Optional[Dict[str, Any]]) -> Optional[str]:
    scope = scope or {}
    if (scope.get("level") or "all") != "user":
        return None
    return str(scope.get("user_id") or "")


def preference_filter(
    db_session: Session,
    scene: str,
    variant: str,
    recipients: List[Dict[str, Any]],
    department_ids: Sequence[str],
) -> List[Dict[str, Any]]:
    from app.services.notification_delivery_preference import filter_opted_out_recipients

    reg = get_registration(scene)
    if reg is None or reg.preference == PREF_NONE:
        return list(recipients)
    return filter_opted_out_recipients(
        db_session, recipients, scene=scene, variant=variant or None, department_ids=list(department_ids)
    )


def resolve_department_audience(
    db_session: Session,
    policy: ActivePolicy,
    subject: DepartmentSubject,
    *,
    variant: str = "",
    apply_preference: bool = True,
    preference: Optional[Callable[[List[Dict[str, Any]]], List[Dict[str, Any]]]] = None,
) -> PipelineResult:
    """按变体的受众（没写就用场景受众）解析。被“有群只发群”接替、被退订滤掉的人记在 suppressed。

    preference 给了就用它扣退订（发送路径借它记下被滤掉的人），否则按 apply_preference。
    """
    from app.services.platform_notification_service import platform_notification_service as service

    closed = _closed_gates(policy.scene)
    result = PipelineResult(
        scene=policy.scene, variant=variant, policy=policy, gate_open=not closed, gate_closed_by=closed
    )
    audience = policy.audience_for(variant) or {}
    candidates: List[Dict[str, Any]] = []
    groups: List[Dict[str, Any]] = []
    seen_groups: set = set()

    for target in audience.get("targets") or []:
        if not isinstance(target, dict) or not _scope_matches(db_session, target.get("scope"), subject):
            continue
        kind = target.get("kind")
        found: List[Dict[str, Any]] = []
        if kind == KIND_INSTANCE_ROLE:
            if ROLE_DEPARTMENT_LEADER not in set(target.get("roles") or []):
                continue
            found = service.resolve_department_report_recipients(db_session, subject.department_name, subject.leaders)
            permission = str(target.get("require_permission") or "")
            if permission:
                found = service._filter_recipients_by_receive_permission(
                    db_session, found, permission, report_kind=f"{policy.scene} {variant}"
                )
        elif kind == KIND_NAMED_USERS:
            user_ids = [str(u).strip() for u in target.get("user_ids") or [] if str(u or "").strip()]
            if user_ids:
                found = service.recipients_from_user_ids(db_session, user_ids, recipient_type=_NAMED_TYPE)
            elif target.get("fallback_permission"):
                found = service.company_permission_recipients(db_session, str(target["fallback_permission"]))
        elif kind == KIND_OAUTH_PERMISSION:
            found = service.company_permission_recipients(db_session, str(target.get("permission") or ""))
        elif kind == KIND_DEPARTMENT_GROUP:
            group_type = str(target.get("group_type") or "")
            kwargs: Dict[str, Any] = {}
            if group_type == "review":
                kwargs["review_scope"] = target.get("review_scope") or "report"
            role = GROUP_ROLES.get(group_type, group_type)
            for group in service._get_group_chats_by_department(
                department_id=subject.group_department_id,
                department_name=subject.department_name,
                notification_type=_GROUP_NOTIFICATION_TYPES.get(group_type),
                db_session=db_session,
                **kwargs,
            ) or []:
                key = (str(group.get("platform") or ""), str(group.get("chat_id") or ""))
                if not key[0] or not key[1] or key in seen_groups:
                    continue
                seen_groups.add(key)
                groups.append({**group, "role": role})
            continue
        else:
            result.unavailable.append({"kind": kind, "reason": UNAVAILABLE_KIND})
            continue
        only_user = _scope_user(target.get("scope"))
        if only_user is not None:
            found = [r for r in found if target_id_of(r) == only_user]
        candidates.extend(found)

    users = _dedupe(candidates)
    # 与现行顺序一致：先扣退订，再看“有群只发群”
    if preference is None and apply_preference:
        preference = lambda items: preference_filter(  # noqa: E731
            db_session, policy.scene, variant, items, subject.opt_out_department_ids
        )
    if preference is not None and users:
        kept = preference(users)
        kept_ids = {target_id_of(r) for r in kept}
        result.suppressed.extend(
            {**r, "suppressed_by": SUPPRESSED_BY_OPTED_OUT} for r in users if target_id_of(r) not in kept_ids
        )
        users = kept
    rules = [r for r in audience.get("suppress") or [] if isinstance(r, dict)]
    if groups and any(r.get("rule") == SUPPRESS_GROUP_REPLACES_ALL for r in rules):
        result.suppressed.extend({**r, "suppressed_by": SUPPRESSED_BY_REVIEW_GROUP} for r in users)
        users = []
    result.users = users
    result.groups = groups
    return result


def department_result(
    db_session: Session,
    policy: ActivePolicy,
    subject: DepartmentSubject,
    *,
    variant: str = "",
) -> PipelineResult:
    """预览与样本差异用：变体关闭记在门控里。"""
    result = resolve_department_audience(db_session, policy, subject, variant=variant)
    if variant and not policy.variant_enabled(variant):
        result.gate_closed_by.append("variant_disabled")
        result.gate_open = False
    return result


@dataclass
class DepartmentRun(CompanyRun):
    """一次部门推送（某部门、某天或某周）：受众来源（现行或流水线）、发送记录、影子比对。"""

    entity_type: str = ENTITY_DEPARTMENT
    subject: Optional[DepartmentSubject] = None

    @classmethod
    def for_department(
        cls,
        db_session: Session,
        scene: str,
        variant: str,
        trigger_key: str,
        subject: DepartmentSubject,
    ) -> "DepartmentRun":
        return cls.start(
            db_session, scene, variant, trigger_key, entity_id=subject.department_name, subject=subject
        )

    def resolve(
        self,
        legacy_users: Callable[[], List[Dict[str, Any]]],
        legacy_groups: Callable[[], List[Dict[str, Any]]],
        legacy_opt_out: Callable[[List[Dict[str, Any]]], List[Dict[str, Any]]],
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """返回 (个人, 群)。现行：有群只发群；流水线：按生效策略的抑制规则。"""
        if self.uses_pipeline:
            resolved = resolve_department_audience(
                self.db_session,
                self.policy,
                self.subject,
                variant=self.variant,
                preference=lambda items: self.filter_preference(
                    items,
                    lambda kept: preference_filter(
                        self.db_session, self.scene, self.variant, kept, self.subject.opt_out_department_ids
                    ),
                ),
            )
            self.replaced.extend(
                r for r in resolved.suppressed if r.get("suppressed_by") == SUPPRESSED_BY_REVIEW_GROUP
            )
            return resolved.users, resolved.groups
        users = self.filter_preference(legacy_users() or [], legacy_opt_out)
        groups = legacy_groups() or []
        if groups:
            self.replaced.extend(users)
            users = []
        return users, groups

    def _pipeline_result(self) -> PipelineResult:
        return resolve_department_audience(self.db_session, self.policy, self.subject, variant=self.variant)
