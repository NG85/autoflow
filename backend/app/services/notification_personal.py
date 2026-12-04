"""推送流水线（按人生成内容的场景）：销售个人日报卡片、销售与团队今日重点。

每份内容只属于一个人（销售本人或部门负责人），接收人只能是这个人。生效策略决定的是
变体开关、这个角色在不在受众里（含作用域与接收权限），流水线不会把内容发给别人。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlmodel import Session

from app.services.notification_company import CompanyRun
from app.services.notification_deliveries import (
    ENTITY_USER,
    SUPPRESSED_BY_NOT_IN_AUDIENCE,
    SUPPRESSED_BY_OPTED_OUT,
)
from app.services.notification_pipeline import PipelineResult, _closed_gates, target_id_of
from app.services.notification_policy_store import ActivePolicy
from app.services.notification_registry import KIND_INSTANCE_ROLE, PREF_NONE, get_registration

logger = logging.getLogger(__name__)

SKIP_NOT_IN_AUDIENCE = "not_in_audience"
SKIP_OPTED_OUT = "opted_out"


def _owner_scope_matches(db_session: Session, scope: Optional[Dict[str, Any]], owner: Dict[str, Any]) -> bool:
    """作用域按内容主人匹配：全部 / 某人 / 某部门（按主人档案里的部门名，可含子部门）。"""
    scope = scope or {}
    level = scope.get("level") or "all"
    if level == "all":
        return True
    if level == "user":
        return str(scope.get("user_id") or "") == target_id_of(owner)
    if level != "department":
        return False
    dept = str(scope.get("department_id") or "")
    name = str(owner.get("department") or "").strip()
    if not dept or not name:
        return False
    from app.repositories.department_mirror import department_mirror_repo

    ids = department_mirror_repo.get_department_ids_by_name(db_session, name) or []
    if dept in ids:
        return True
    if not scope.get("include_children") or not ids:
        return False
    chains = department_mirror_repo.get_ancestor_chains_bulk(db_session, ids)
    return any(dept == aid for chain in chains.values() for (aid, _) in chain)


def admits(
    db_session: Session,
    policy: ActivePolicy,
    variant: str,
    owner: Dict[str, Any],
    role: str,
) -> bool:
    """变体受众（没写就用场景受众）里有没有一条 instance_role 目标收这个主人。"""
    from app.services.platform_notification_service import platform_notification_service as service

    for target in (policy.audience_for(variant) or {}).get("targets") or []:
        if not isinstance(target, dict) or target.get("kind") != KIND_INSTANCE_ROLE:
            continue
        if role not in set(target.get("roles") or []):
            continue
        if not _owner_scope_matches(db_session, target.get("scope"), owner):
            continue
        permission = str(target.get("require_permission") or "")
        if permission and not service._filter_recipients_by_receive_permission(
            db_session, [owner], permission, report_kind=f"{policy.scene} {variant}"
        ):
            continue
        return True
    return False


def preference_filter(
    db_session: Session,
    scene: str,
    variant: str,
    recipients: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """按人生成内容的场景退订只认本人，不分部门。"""
    from app.services.notification_delivery_preference import filter_opted_out_recipients

    reg = get_registration(scene)
    if reg is None or reg.preference == PREF_NONE:
        return list(recipients)
    return filter_opted_out_recipients(db_session, recipients, scene=scene, variant=variant or None)


def personal_result(
    db_session: Session,
    policy: ActivePolicy,
    owner: Optional[Dict[str, Any]],
    *,
    variant: str,
    role: str,
) -> PipelineResult:
    """预览与样本差异用：这个主人会不会收到。"""
    closed = _closed_gates(policy.scene)
    if variant and not policy.variant_enabled(variant):
        closed.append("variant_disabled")
    result = PipelineResult(
        scene=policy.scene, variant=variant, policy=policy, gate_open=not closed, gate_closed_by=closed
    )
    if owner is None:
        return result
    if not admits(db_session, policy, variant, owner, role):
        result.suppressed.append({**owner, "suppressed_by": SUPPRESSED_BY_NOT_IN_AUDIENCE})
        return result
    if preference_filter(db_session, policy.scene, variant, [owner]):
        result.users = [owner]
    else:
        result.suppressed.append({**owner, "suppressed_by": SUPPRESSED_BY_OPTED_OUT})
    return result


@dataclass
class PersonalRun(CompanyRun):
    """一个人一份内容的一次推送。模式与生效策略取自场景级的 run，不逐人再查。"""

    entity_type: str = ENTITY_USER
    role: str = ""
    owner: Optional[Dict[str, Any]] = None

    @classmethod
    def for_owner(cls, scene_run: CompanyRun, owner_id: str, *, role: str) -> "PersonalRun":
        return cls(
            db_session=scene_run.db_session,
            scene=scene_run.scene,
            variant=scene_run.variant,
            trigger_key=scene_run.trigger_key,
            entity_id=str(owner_id or ""),
            mode=scene_run.mode,
            policy=scene_run.policy,
            role=role,
        )

    def resolve(
        self,
        owner: Optional[Dict[str, Any]],
        legacy_admits: Callable[[Dict[str, Any]], bool] = lambda _owner: True,
        legacy_opt_out: Optional[Callable[[List[Dict[str, Any]]], List[Dict[str, Any]]]] = None,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """返回 (要发的人, 跳过原因)。流水线按生效策略判断主人在不在受众里，否则走现行资格。"""
        self.owner = owner
        if owner is None:
            return None, None
        if self.uses_pipeline:
            admitted = admits(self.db_session, self.policy, self.variant, owner, self.role)
        else:
            admitted = legacy_admits(owner)
        if not admitted:
            self.excluded.append(owner)
            return None, SKIP_NOT_IN_AUDIENCE
        apply = legacy_opt_out if legacy_opt_out is not None and not self.uses_pipeline else (
            lambda items: preference_filter(self.db_session, self.scene, self.variant, items)
        )
        kept = self.filter_preference([owner], apply)
        if not kept:
            return None, SKIP_OPTED_OUT
        return kept[0], None

    def _pipeline_result(self) -> PipelineResult:
        return personal_result(
            self.db_session,
            self.policy,
            self.owner,
            variant=self.variant,
            role=self.role,
        )
