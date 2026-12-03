"""推送流水线（公司上下文）：公司日报、公司周报、CXO 今日重点、例会管理评价卡。

阶段与拜访相同：门控 → 变体 → 目标 → 合并 → 收窄 → 偏好 → 计费 → 发送 → 记录。
这里负责受众解析（到偏好为止）和发送记录；发送、计费、旁路仍在各场景的处理函数里，
旁路与计费的口径由场景登记册声明（见 notification_stages）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from sqlmodel import Session

from app.core.db import recover_session, savepoint
from app.services.notification_deliveries import (
    ENTITY_COMPANY,
    STATUS_FAILED,
    STATUS_SENT,
    STATUS_SKIPPED,
    SUPPRESSED_BY_NOT_IN_AUDIENCE,
    SUPPRESSED_BY_OPTED_OUT,
    SUPPRESSED_BY_REVIEW_GROUP,
    DeliveryBatch,
)
from app.services.notification_pipeline import (
    PipelineResult,
    _closed_gates,
    diff_destinations,
    legacy_destinations,
    shadow_batch,
    target_id_of,
)
from app.services.notification_policy_store import (
    CUTOVER_LEGACY,
    CUTOVER_PIPELINE,
    CUTOVER_SHADOW,
    ActivePolicy,
    get_cutover_mode,
    load_active_policy,
    record_shadow_run,
)
from app.services.notification_registry import (
    KIND_NAMED_USERS,
    KIND_OAUTH_PERMISSION,
    PREF_NONE,
    get_registration,
)
from app.services.notification_scene_catalog import VARIANT_SUMMARY_MD, VARIANT_VISIT_REPORT

logger = logging.getLogger(__name__)

UNAVAILABLE_KIND = "kind_not_available"
GROUP_ROLE_REVIEW = "review_group"

# 指定名单里的人在发送记录里的角色，沿用现行路径的 type
_NAMED_TYPE_BY_VARIANT = {
    VARIANT_SUMMARY_MD: "variant_override",
    VARIANT_VISIT_REPORT: "variant_override",
}
_NAMED_TYPE_DEFAULT = "named_recipient"


@dataclass
class CompanyAudience:
    """users 为 None 表示没有候选人（名单为空或收窄后为空）；[] 表示有候选人但都没有可推送账号。"""

    users: Optional[List[Dict[str, Any]]]
    opted_out: List[Dict[str, Any]] = field(default_factory=list)
    unavailable: List[Dict[str, Any]] = field(default_factory=list)


def _wanted_ids(request_user_ids: Optional[Sequence[str]]) -> Optional[set]:
    if request_user_ids is None:
        return None
    return {str(item).strip() for item in request_user_ids if str(item or "").strip()}


def _dedupe(recipients: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    seen: set = set()
    for recipient in recipients:
        key = target_id_of(recipient)
        if key and key in seen:
            continue
        seen.add(key)
        out.append(recipient)
    return out


def preference_filter(
    db_session: Session,
    scene: str,
    variant: str,
    recipients: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """公司级的个人退订：部门维度为空。登记为不扣退订的场景原样返回。"""
    from app.services.notification_delivery_preference import filter_opted_out_recipients

    reg = get_registration(scene)
    if reg is None or reg.preference == PREF_NONE:
        return list(recipients)
    return filter_opted_out_recipients(
        db_session, recipients, scene=scene, variant=variant or None, department_ids=[""]
    )


def resolve_company_audience(
    db_session: Session,
    policy: ActivePolicy,
    *,
    variant: str = "",
    request_user_ids: Optional[Sequence[str]] = None,
    apply_preference: bool = True,
) -> CompanyAudience:
    """按变体的受众（没写就用场景受众）解析接收人。

    oauth_permission：持有权限的人。named_users：名单里的人；名单为空时取 fallback_permission。
    请求名单只能在解析结果里收窄：名单先按请求过滤再查账号，权限持有人按 user_id 过滤。
    """
    from app.services.platform_notification_service import platform_notification_service as service

    audience = policy.audience_for(variant) or {}
    wanted = _wanted_ids(request_user_ids)
    named_type = _NAMED_TYPE_BY_VARIANT.get(variant, _NAMED_TYPE_DEFAULT)
    candidates = 0
    users: List[Dict[str, Any]] = []
    unavailable: List[Dict[str, Any]] = []

    def from_permission(permission: str) -> None:
        nonlocal candidates
        found = service.company_permission_recipients(db_session, permission)
        if wanted is not None:
            found = [r for r in found if target_id_of(r) in wanted]
        candidates += len(found)
        users.extend(found)

    for target in audience.get("targets") or []:
        if not isinstance(target, dict):
            continue
        kind = target.get("kind")
        if kind == KIND_OAUTH_PERMISSION:
            from_permission(str(target.get("permission") or ""))
        elif kind == KIND_NAMED_USERS:
            user_ids = [str(u).strip() for u in target.get("user_ids") or [] if str(u or "").strip()]
            if user_ids:
                if wanted is not None:
                    user_ids = [u for u in user_ids if u in wanted]
                candidates += len(user_ids)
                users.extend(service.recipients_from_user_ids(db_session, user_ids, recipient_type=named_type))
            elif target.get("fallback_permission"):
                from_permission(str(target["fallback_permission"]))
        else:
            unavailable.append({"kind": kind, "reason": UNAVAILABLE_KIND})

    merged = _dedupe(users)
    if not candidates:
        return CompanyAudience(users=None, unavailable=unavailable)
    if not apply_preference:
        return CompanyAudience(users=merged, unavailable=unavailable)
    kept = preference_filter(db_session, policy.scene, variant, merged)
    kept_ids = {target_id_of(r) for r in kept}
    opted_out = [r for r in merged if target_id_of(r) not in kept_ids]
    return CompanyAudience(users=kept, opted_out=opted_out, unavailable=unavailable)


@dataclass
class CompanyRun:
    """一次公司级推送：决定受众来源（现行或流水线），发送后写发送记录，影子模式再比对。"""

    db_session: Session
    scene: str
    variant: str
    trigger_key: str
    entity_type: str = ENTITY_COMPANY
    entity_id: str = ENTITY_COMPANY
    request_user_ids: Optional[Sequence[str]] = None
    mode: str = CUTOVER_LEGACY
    policy: Optional[ActivePolicy] = None
    opted_out: List[Dict[str, Any]] = field(default_factory=list)
    # 有群只发群时被接替的个人，记为 skipped
    replaced: List[Dict[str, Any]] = field(default_factory=list)
    # 不在生效受众里的人（按人生成内容的场景：变体受众没有这个角色、作用域不含、缺接收权限）
    excluded: List[Dict[str, Any]] = field(default_factory=list)
    # 群发送函数逐群回调的结果：(群, 错误)
    group_results: List[tuple] = field(default_factory=list)

    @classmethod
    def start(
        cls,
        db_session: Session,
        scene: str,
        variant: str,
        trigger_key: str,
        **kwargs: Any,
    ) -> "CompanyRun":
        run = cls(db_session=db_session, scene=scene, variant=variant, trigger_key=str(trigger_key or ""), **kwargs)
        run.mode = get_cutover_mode(db_session, scene)
        if run.mode != CUTOVER_LEGACY:
            try:
                run.policy = load_active_policy(db_session, scene)
            except Exception as exc:
                logger.warning("%s load policy failed, fall back to legacy: %s", scene, exc, exc_info=True)
                run.mode = CUTOVER_LEGACY
        return run

    @property
    def uses_pipeline(self) -> bool:
        return self.mode == CUTOVER_PIPELINE and self.policy is not None

    def variant_enabled(self, legacy_enabled: bool) -> bool:
        return self.policy.variant_enabled(self.variant) if self.uses_pipeline else legacy_enabled

    def recipients(self, legacy: Callable[[], Optional[List[Dict[str, Any]]]]) -> Optional[List[Dict[str, Any]]]:
        """偏好之前的接收人。流水线模式按生效策略解析，否则走现行函数。"""
        if not self.uses_pipeline:
            return legacy()
        resolved = resolve_company_audience(
            self.db_session,
            self.policy,
            variant=self.variant,
            request_user_ids=self.request_user_ids,
            apply_preference=False,
        )
        return resolved.users

    def filter_preference(
        self,
        recipients: List[Dict[str, Any]],
        apply: Callable[[List[Dict[str, Any]]], List[Dict[str, Any]]],
    ) -> List[Dict[str, Any]]:
        """apply 是现行路径的退订过滤；被滤掉的人记下来，写成 skipped。"""
        kept = apply(recipients)
        kept_ids = {target_id_of(r) for r in kept}
        self.opted_out.extend(r for r in recipients if target_id_of(r) not in kept_ids)
        return kept

    def on_group(self, group: Dict[str, Any], error: Optional[str]) -> None:
        """给群发送函数的 on_result 回调。"""
        self.group_results.append((group, error))

    def _batch(self) -> DeliveryBatch:
        policy_version = audience_id = audience_version = None
        if self.uses_pipeline:
            policy_version = self.policy.version
            audience_id, audience_version = self.policy.audience_label(self.variant)
        return DeliveryBatch(
            scene=self.scene,
            entity_type=self.entity_type,
            entity_id=self.entity_id,
            trigger_key=self.trigger_key,
            variant=self.variant,
            policy_version=policy_version,
            audience_id=audience_id,
            audience_version=audience_version,
        )

    def finish(
        self,
        attempted: Sequence[Dict[str, Any]],
        failed: Iterable[Dict[str, Any]] = (),
        *,
        billed_user_ids: Iterable[str] = (),
        groups: Sequence[Dict[str, Any]] = (),
    ) -> None:
        """写发送记录：attempted 里不在 failed 中的算发送成功；影子模式再与流水线比对。失败只打日志。

        groups 是交给群发送函数的群；没有回调结果的（如平台不支持、缺模板被跳过）记为失败。
        """
        try:
            batch = self._batch()
            errors = _failed_index(failed)
            billed = {str(u) for u in billed_user_ids if u}
            seen: set = set()
            for recipient in attempted:
                key = target_id_of(recipient)
                if key in seen:
                    continue
                seen.add(key)
                error = _error_for(recipient, errors)
                batch.add_user(
                    recipient,
                    status=STATUS_FAILED if error is not None else STATUS_SENT,
                    error=error or None,
                    retryable=False if error is not None else None,
                    billed=error is None and key in billed,
                )
            reported: set = set()
            for group, error in self.group_results:
                key = (str(group.get("platform") or ""), str(group.get("chat_id") or ""))
                reported.add(key)
                batch.add_group(
                    group,
                    role=str(group.get("role") or GROUP_ROLE_REVIEW),
                    status=STATUS_FAILED if error else STATUS_SENT,
                    error=error,
                )
            for group in groups:
                key = (str(group.get("platform") or ""), str(group.get("chat_id") or ""))
                if key in reported:
                    continue
                reported.add(key)
                batch.add_group(
                    group, role=str(group.get("role") or GROUP_ROLE_REVIEW), status=STATUS_FAILED, error="not sent"
                )
            for recipients, reason in (
                (self.excluded, SUPPRESSED_BY_NOT_IN_AUDIENCE),
                (self.replaced, SUPPRESSED_BY_REVIEW_GROUP),
                (self.opted_out, SUPPRESSED_BY_OPTED_OUT),
            ):
                for recipient in recipients:
                    key = target_id_of(recipient)
                    if key in seen:
                        continue
                    seen.add(key)
                    batch.add_user(recipient, status=STATUS_SKIPPED, suppressed_by=reason)
            batch.save(self.db_session)
            if self.mode == CUTOVER_SHADOW:
                self._shadow(batch)
        except Exception as exc:
            recover_session(self.db_session)
            logger.warning("%s record deliveries failed: %s", self.scene, exc, exc_info=True)

    def _pipeline_result(self) -> PipelineResult:
        """影子比对用：按生效策略（含偏好）解析出的目的地。"""
        resolved = resolve_company_audience(
            self.db_session,
            self.policy,
            variant=self.variant,
            request_user_ids=self.request_user_ids,
        )
        return PipelineResult(scene=self.scene, variant=self.variant, policy=self.policy, users=resolved.users or [])

    def _shadow(self, live: DeliveryBatch) -> None:
        with savepoint(self.db_session):
            result = self._pipeline_result()
            diffs = diff_destinations(legacy_destinations(live.rows, lambda _role: None), result.destinations())
        if diffs:
            shadow = shadow_batch(live, result, diffs)
            shadow.audience_id, shadow.audience_version = self.policy.audience_label(self.variant)
            shadow.save(self.db_session)
        record_shadow_run(self.db_session, self.scene, has_diff=bool(diffs))


def _failed_index(failed: Iterable[Dict[str, Any]]) -> Dict[str, str]:
    index: Dict[str, str] = {}
    for item in failed or []:
        if not isinstance(item, dict):
            continue
        error = str(item.get("error") or item.get("message") or "send failed")
        for key in ("open_id", "recipient_user_id", "user_id", "userId"):
            value = str(item.get(key) or "").strip()
            if value:
                index.setdefault(value, error)
    return index


def _error_for(recipient: Dict[str, Any], errors: Dict[str, str]) -> Optional[str]:
    for key in ("open_id", "user_id", "userId"):
        value = str(recipient.get(key) or "").strip()
        if value and value in errors:
            return errors[value]
    return None


def access_members(db_session: Session, scene: str) -> tuple[List[str], List[Dict[str, Any]]]:
    """页面授权用的接收人集合，按场景的生效受众算，不看切换状态，也不扣退订。

    返回 (名单里的 user_id, 权限持有人)。名单里的人不要求有可推送账号，与现行授权一致。
    """
    from app.services.platform_notification_service import platform_notification_service as service

    policy = load_active_policy(db_session, scene)
    named: List[str] = []
    holders: List[Dict[str, Any]] = []
    for target in (policy.access_audience() or {}).get("targets") or []:
        if not isinstance(target, dict):
            continue
        kind = target.get("kind")
        if kind == KIND_OAUTH_PERMISSION:
            holders.extend(service.company_permission_recipients(db_session, str(target.get("permission") or "")))
        elif kind == KIND_NAMED_USERS:
            user_ids = [str(u).strip() for u in target.get("user_ids") or [] if str(u or "").strip()]
            if user_ids:
                named.extend(u for u in user_ids if u not in named)
            elif target.get("fallback_permission"):
                holders.extend(service.company_permission_recipients(db_session, str(target["fallback_permission"])))
    return named, holders


def company_result(
    db_session: Session,
    policy: ActivePolicy,
    *,
    variant: str = "",
    request_user_ids: Optional[Sequence[str]] = None,
) -> PipelineResult:
    """预览与样本差异用：变体关闭记在门控里，退订的人记在 suppressed。"""
    closed = _closed_gates(policy.scene)
    if variant and not policy.variant_enabled(variant):
        closed.append("variant_disabled")
    resolved = resolve_company_audience(
        db_session, policy, variant=variant, request_user_ids=request_user_ids
    )
    return PipelineResult(
        scene=policy.scene,
        variant=variant,
        policy=policy,
        gate_open=not closed,
        gate_closed_by=closed,
        users=resolved.users or [],
        suppressed=[{**r, "suppressed_by": SUPPRESSED_BY_OPTED_OUT} for r in resolved.opted_out],
        unavailable=resolved.unavailable,
    )


def company_preview_payload(result: PipelineResult) -> Dict[str, Any]:
    from app.services.notification_pipeline import preview_payload

    payload = preview_payload(result)
    payload["audience_id"], payload["audience_version"] = result.policy.audience_label(result.variant)
    return payload
