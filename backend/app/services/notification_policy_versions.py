"""场景策略版本与受众版本的写入：保存草稿（返回样本差异）、切换生效版本、复制受众。

保存和生效分两步。写版本带 expected_version（当前最新版本号，没有版本时为 0），不一致返回 409。
受众被用于页面授权的场景引用时，改动受众的生效版本需要 confirm_access_change。
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import replace
from typing import Any, Dict, Iterable, List, Optional, Sequence
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import func
from sqlmodel import Session, select

from app.models.notification_policy import NotificationAudienceVersion, NotificationPolicyVersion
from app.services.notification_policy_store import (
    AUDIENCE_INLINE,
    COMPANY_PIPELINE_SCENES,
    DEPARTMENT_PIPELINE_SCENES,
    LEGACY_AUDIENCE_SCENES,
    PERSONAL_PIPELINE_SCENES,
    PREVIEW_SCENES,
    SOURCE_DRAFT,
    SOURCE_VERSION,
    ActivePolicy,
    PolicyValidationError,
    ResolvedAudience,
    build_policy,
    cutover_payload,
    list_policy_versions,
    load_active_policy,
    resolve_audience,
    validate_policy_body,
)
from app.services.notification_registry import (
    get_registration,
    list_registrations,
    scene_policy_model,
)

logger = logging.getLogger(__name__)

AUDIENCE_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
DEFAULT_SAMPLE_SIZE = 10
MAX_SAMPLE_SIZE = 50

DIFF_LABELS = {
    "legacy_only": "removed",
    "pipeline_only": "added",
    "presentation_mismatch": "presentation_changed",
}


class PolicyWriteError(Exception):
    def __init__(self, status_code: int, detail: Any):
        super().__init__(str(detail))
        self.status_code = status_code
        self.detail = detail


def _uuid(value: Any) -> Optional[UUID]:
    if value is None:
        return None
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (TypeError, ValueError):
        return None


def _invalid(errors: List[Dict[str, Any]], message: str = "invalid policy") -> PolicyWriteError:
    return PolicyWriteError(422, {"message": message, "errors": errors})


def _conflict(reason: str, **extra: Any) -> PolicyWriteError:
    return PolicyWriteError(409, {"reason": reason, **extra})


# ---- 样本差异 ------------------------------------------------------------------


def _sample_record_ids(db_session: Session, size: int) -> List[str]:
    from app.models.crm_sales_visit_records import CRMSalesVisitRecord

    rows = db_session.exec(
        select(CRMSalesVisitRecord.record_id).order_by(CRMSalesVisitRecord.id.desc()).limit(size)
    ).all()
    return [str(r) for r in rows if r]


def sample_diff(
    db_session: Session,
    scene: str,
    before: ActivePolicy,
    after: ActivePolicy,
    *,
    record_ids: Optional[Sequence[str]] = None,
    sample_size: int = DEFAULT_SAMPLE_SIZE,
) -> Dict[str, Any]:
    """按样本上下文（拜访场景是最近 N 条拜访）比较两份策略会发给谁。不发送。"""
    from app.services.notification_pipeline import (
        diff_destinations,
        load_visit_subject,
        resolve_visit_audience,
    )

    if scene not in PREVIEW_SCENES:
        return {"scene": scene, "supported": False, "reason": "scene_not_previewable", "summary": {}, "samples": []}
    if scene in COMPANY_PIPELINE_SCENES:
        return _company_sample_diff(db_session, scene, before, after)
    size = max(1, min(int(sample_size or DEFAULT_SAMPLE_SIZE), MAX_SAMPLE_SIZE))
    if scene in DEPARTMENT_PIPELINE_SCENES:
        return _context_sample_diff(scene, before, after, _department_samples(db_session, scene, size))
    if scene in PERSONAL_PIPELINE_SCENES:
        return _context_sample_diff(scene, before, after, _personal_samples(db_session, scene, size))
    ids = [str(r).strip() for r in record_ids or [] if str(r).strip()] or _sample_record_ids(db_session, size)
    summary: Counter = Counter()
    samples: List[Dict[str, Any]] = []
    for record_id in ids:
        subject = load_visit_subject(db_session, record_id)
        if subject is None:
            samples.append({"record_id": record_id, "error": "not_found", "diff": []})
            continue
        try:
            old = resolve_visit_audience(db_session, before, subject)
            new = resolve_visit_audience(db_session, after, subject)
        except Exception as exc:
            logger.warning("sample diff failed scene=%s record_id=%s: %s", scene, record_id, exc, exc_info=True)
            samples.append({"record_id": record_id, "error": "resolve_failed", "diff": []})
            continue
        diff = [
            {**d, "status": DIFF_LABELS.get(d["status"], d["status"])}
            for d in diff_destinations(old.destinations(), new.destinations())
        ]
        summary.update(d["status"] for d in diff)
        samples.append({"record_id": record_id, "diff": diff})
    return {
        "scene": scene,
        "supported": True,
        "sample_size": len(ids),
        "changed_samples": sum(1 for s in samples if s["diff"]),
        "summary": {label: summary.get(label, 0) for label in DIFF_LABELS.values()},
        "samples": samples,
    }


def _company_sample_diff(
    db_session: Session,
    scene: str,
    before: ActivePolicy,
    after: ActivePolicy,
) -> Dict[str, Any]:
    """公司上下文只有一个主体，按变体各比一次。"""
    from app.services.notification_company import company_result
    from app.services.notification_pipeline import diff_destinations

    reg = get_registration(scene)
    variants = list(reg.variants) if reg and reg.variants else [""]
    summary: Counter = Counter()
    samples: List[Dict[str, Any]] = []
    for variant in variants:
        try:
            old = company_result(db_session, before, variant=variant)
            new = company_result(db_session, after, variant=variant)
        except Exception as exc:
            logger.warning("sample diff failed scene=%s variant=%s: %s", scene, variant, exc, exc_info=True)
            samples.append({"variant": variant or None, "error": "resolve_failed", "diff": []})
            continue
        diff = [
            {**d, "status": DIFF_LABELS.get(d["status"], d["status"])}
            for d in diff_destinations(old.destinations(), new.destinations())
        ]
        summary.update(d["status"] for d in diff)
        samples.append({"variant": variant or None, "diff": diff})
    return {
        "scene": scene,
        "supported": True,
        "sample_size": len(samples),
        "changed_samples": sum(1 for s in samples if s["diff"]),
        "summary": {label: summary.get(label, 0) for label in DIFF_LABELS.values()},
        "samples": samples,
    }


def _department_samples(db_session: Session, scene: str, size: int) -> List[tuple]:
    """部门场景：定时任务会推的部门（按名称排序取前 N 个）。"""
    from app.services.notification_department import DepartmentSubject, department_result
    from app.services.notification_scene_catalog import SCENE_DEPARTMENT_WEEKLY
    from app.services.report_markdown_dispatch import (
        department_ids_for_opt_out,
        department_names_for_report_push,
    )

    names = sorted(department_names_for_report_push(db_session, weekly=scene == SCENE_DEPARTMENT_WEEKLY))[:size]
    samples: List[tuple] = []
    for name in names:
        subject = DepartmentSubject(
            department_name=name,
            opt_out_department_ids=department_ids_for_opt_out(db_session, department_id="", department_name=name),
        )
        samples.append(
            (
                {"department_name": name},
                lambda policy, variant, subject=subject: department_result(
                    db_session, policy, subject, variant=variant
                ),
            )
        )
    return samples


def _personal_samples(db_session: Session, scene: str, size: int) -> List[tuple]:
    """按人生成内容的场景：团队今日重点取各部门负责人，销售取在职且有推送账号的人，各取前 N 个。"""
    from app.repositories.user_profile import user_profile_repo
    from app.services.notification_personal import personal_result
    from app.services.notification_registry import ROLE_DEPARTMENT_LEADER, ROLE_SELF
    from app.services.notification_scene_catalog import SCENE_DEPARTMENT_HIGHLIGHTS
    from app.services.sales_today_highlights import _recipient_from_profile

    leader = scene == SCENE_DEPARTMENT_HIGHLIGHTS
    owners: List[Dict[str, Any]] = []
    if leader:
        from app.services.platform_notification_service import platform_notification_service as service
        from app.services.report_markdown_dispatch import department_names_for_report_push

        seen: set = set()
        for name in sorted(department_names_for_report_push(db_session, weekly=False)):
            for owner in service.resolve_department_report_recipients(db_session, name):
                uid = str(owner.get("user_id") or "")
                if uid and uid not in seen:
                    seen.add(uid)
                    owners.append(owner)
            if len(owners) >= size:
                break
    else:
        for profile in user_profile_repo.get_all_active_profiles(db_session):
            owner = _recipient_from_profile(profile)
            if owner is not None:
                owners.append(owner)
            if len(owners) >= size:
                break
    return [
        (
            {"user_id": owner.get("user_id"), "name": owner.get("name")},
            lambda policy, variant, owner=owner: personal_result(
                db_session,
                policy,
                owner,
                variant=variant,
                role=ROLE_DEPARTMENT_LEADER if leader else ROLE_SELF,
            ),
        )
        for owner in owners[:size]
    ]


def _context_sample_diff(
    scene: str,
    before: ActivePolicy,
    after: ActivePolicy,
    contexts: List[tuple],
) -> Dict[str, Any]:
    """每个样本主体按变体各比一次。contexts 是 (样本标识, resolve(policy, variant))。"""
    from app.services.notification_pipeline import diff_destinations

    reg = get_registration(scene)
    variants = list(reg.variants) if reg and reg.variants else [""]
    summary: Counter = Counter()
    samples: List[Dict[str, Any]] = []
    for label, resolve in contexts:
        for variant in variants:
            sample = {**label, "variant": variant or None}
            try:
                old = resolve(before, variant)
                new = resolve(after, variant)
            except Exception as exc:
                logger.warning("sample diff failed scene=%s sample=%s: %s", scene, sample, exc, exc_info=True)
                samples.append({**sample, "error": "resolve_failed", "diff": []})
                continue
            diff = [
                {**d, "status": DIFF_LABELS.get(d["status"], d["status"])}
                for d in diff_destinations(old.destinations(), new.destinations())
            ]
            summary.update(d["status"] for d in diff)
            samples.append({**sample, "diff": diff})
    return {
        "scene": scene,
        "supported": True,
        "sample_size": len(contexts),
        "changed_samples": sum(1 for s in samples if s["diff"]),
        "summary": {label: summary.get(label, 0) for label in DIFF_LABELS.values()},
        "samples": samples,
    }


# ---- 引用关系与校验 --------------------------------------------------------------


def _active_policy_rows(db_session: Session) -> Dict[str, NotificationPolicyVersion]:
    rows = db_session.exec(
        select(NotificationPolicyVersion).where(NotificationPolicyVersion.is_active == True)  # noqa: E712
    ).all()
    return {r.scene: r for r in rows}


def referencing_scenes(db_session: Session, audience_id: str) -> List[str]:
    """生效策略引用这个受众的场景。没有生效版本的场景按现行配置的缺省受众。"""
    active = _active_policy_rows(db_session)
    found: List[str] = []
    for reg in list_registrations():
        row = active.get(reg.scene)
        ref = (row.body or {}).get("audience_ref") if row is not None else reg.default_audience
        if ref == audience_id:
            found.append(reg.scene)
    return found


def _errors(exc: ValidationError, *, scene: str, strip: str = "") -> List[Dict[str, Any]]:
    out = []
    for err in exc.errors():
        path = ".".join(str(p) for p in err.get("loc") or ())
        if strip and path.startswith(strip):
            path = path[len(strip):]
        out.append({"path": path, "message": err.get("msg"), "type": err.get("type"), "scene": scene})
    return out


def _validate_for_scene(scene: str, body: Dict[str, Any]) -> Dict[str, Any]:
    model = scene_policy_model(scene)
    parsed = model.model_validate({"audience": body})
    dumped = parsed.model_dump(mode="json", exclude_none=True)
    return dumped.get("audience") or {}


def validate_audience_body(context_type: str, body: Any, scenes: Iterable[str]) -> Dict[str, Any]:
    """引用它的每个场景都要能用（上下文一致、目的地类型和身份都在场景允许范围内）。
    还没有场景引用时，同上下文里至少一个场景能用。"""
    if not isinstance(body, dict):
        raise _invalid([{"path": "", "message": "audience body must be an object", "type": "type_error"}])
    scenes = list(scenes)
    normalized: Optional[Dict[str, Any]] = None
    for scene in scenes:
        reg = get_registration(scene)
        if reg.context_type != context_type:
            raise _invalid(
                [{"path": "", "message": f"scene {scene} uses context {reg.context_type}", "type": "context_mismatch",
                  "scene": scene}],
                "audience is referenced by an incompatible scene",
            )
        try:
            result = _validate_for_scene(scene, body)
        except ValidationError as exc:
            raise _invalid(_errors(exc, scene=scene, strip="audience."), "invalid audience") from exc
        normalized = normalized or result
    if normalized is not None:
        return normalized
    candidates = [r.scene for r in list_registrations() if r.context_type == context_type and r.allowed_kinds]
    first_errors: Optional[List[Dict[str, Any]]] = None
    for scene in candidates:
        try:
            return _validate_for_scene(scene, body)
        except ValidationError as exc:
            first_errors = first_errors or _errors(exc, scene=scene, strip="audience.")
    if first_errors is None:
        raise _invalid([{"path": "context_type", "message": f"no scene uses context {context_type}",
                         "type": "value_error"}])
    raise _invalid(first_errors, "invalid audience")


def _same_audience(context_type: str, a: Any, b: Any, scenes: Iterable[str]) -> bool:
    """按校验后的形状比较（补齐缺省值），旧配置编译出的受众和复制出的版本算同一份。"""
    if a == b:
        return True
    if a is None or b is None:
        return False
    scenes = list(scenes)
    try:
        return validate_audience_body(context_type, a, scenes) == validate_audience_body(context_type, b, scenes)
    except PolicyWriteError:
        return False


def _check_ref(db_session: Session, scene: str, body: Dict[str, Any]) -> None:
    ref = body.get("audience_ref")
    if not ref:
        return
    audience = resolve_audience(db_session, ref)
    if audience is None:
        raise _invalid([{"path": "audience_ref", "message": f"unknown audience: {ref}", "type": "value_error"}])
    validate_audience_body(audience.context_type, audience.body, [scene])


def _access_scenes(scenes: Iterable[str]) -> List[str]:
    return [s for s in scenes if get_registration(s).used_for_access]


# ---- 场景策略版本 ----------------------------------------------------------------


def _latest_policy_version(db_session: Session, scene: str) -> int:
    value = db_session.exec(
        select(func.max(NotificationPolicyVersion.version)).where(NotificationPolicyVersion.scene == scene)
    ).one()
    return int(value or 0)


def _require_scene(scene: str) -> str:
    reg = get_registration(scene)
    if reg is None:
        raise PolicyWriteError(404, f"unknown scene: {scene}")
    return reg.scene


def save_policy_version(
    db_session: Session,
    scene: str,
    body: Any,
    *,
    expected_version: int,
    note: Optional[str],
    created_by: Any,
    record_ids: Optional[Sequence[str]] = None,
    sample_size: int = DEFAULT_SAMPLE_SIZE,
) -> Dict[str, Any]:
    scene = _require_scene(scene)
    try:
        normalized = validate_policy_body(scene, body)
        draft = build_policy(scene, normalized, source=SOURCE_DRAFT, version=None, db_session=db_session)
    except PolicyValidationError as exc:
        raise _invalid(exc.errors) from exc
    _check_ref(db_session, scene, normalized)
    latest = _latest_policy_version(db_session, scene)
    if expected_version != latest:
        raise _conflict("version_conflict", latest_version=latest)
    row = NotificationPolicyVersion(
        scene=scene,
        version=latest + 1,
        body=normalized,
        is_active=False,
        created_by=_uuid(created_by),
        note=note,
    )
    db_session.add(row)
    db_session.commit()
    active = load_active_policy(db_session, scene)
    draft = replace(draft, source=SOURCE_VERSION, version=row.version)
    context = get_registration(scene).context_type
    same = _same_audience(context, draft.access_audience(), active.access_audience(), [scene])
    access = [] if same else _access_scenes([scene])
    return {
        "scene": scene,
        "version": row.version,
        "is_active": False,
        "diff": sample_diff(db_session, scene, active, draft, record_ids=record_ids, sample_size=sample_size),
        "access_change": {"required": bool(access), "scenes": access},
    }


def _policy_row(db_session: Session, scene: str, version: int) -> NotificationPolicyVersion:
    row = db_session.exec(
        select(NotificationPolicyVersion).where(
            NotificationPolicyVersion.scene == scene, NotificationPolicyVersion.version == version
        )
    ).first()
    if row is None:
        raise PolicyWriteError(404, f"policy version not found: {scene} v{version}")
    return row


def _set_active_policy(db_session: Session, scene: str, target: NotificationPolicyVersion) -> None:
    for row in db_session.exec(select(NotificationPolicyVersion).where(NotificationPolicyVersion.scene == scene)):
        row.is_active = row.id == target.id
        db_session.add(row)


def activate_policy_version(
    db_session: Session,
    scene: str,
    version: int,
    *,
    expected_active_version: int,
    confirm_access_change: bool = False,
    operator: Any = None,
) -> Dict[str, Any]:
    """切换生效版本，回滚也用它。场景在 legacy 模式下不按版本发送，返回里带切换状态。"""
    scene = _require_scene(scene)
    target = _policy_row(db_session, scene, version)
    active = load_active_policy(db_session, scene)
    if (active.version or 0) != expected_active_version:
        raise _conflict("active_version_conflict", active_version=active.version or 0)
    try:
        candidate = build_policy(scene, dict(target.body or {}), source=SOURCE_VERSION, version=target.version,
                                 db_session=db_session)
    except PolicyValidationError as exc:
        raise _invalid(exc.errors) from exc
    _check_ref(db_session, scene, dict(target.body or {}))
    context = get_registration(scene).context_type
    same = _same_audience(context, candidate.access_audience(), active.access_audience(), [scene])
    access = [] if same else _access_scenes([scene])
    if access and not confirm_access_change:
        raise _conflict("access_change_unconfirmed", scenes=access)
    _set_active_policy(db_session, scene, target)
    db_session.commit()
    logger.info("Notification policy activated scene=%s version=%s by=%s", scene, version, operator)
    return {"versions": list_policy_versions(db_session, scene), "cutover": cutover_payload(db_session, scene)}


# ---- 受众 ----------------------------------------------------------------------


def _audience_rows(db_session: Session, audience_id: str) -> List[NotificationAudienceVersion]:
    return list(
        db_session.exec(
            select(NotificationAudienceVersion)
            .where(NotificationAudienceVersion.audience_id == audience_id)
            .order_by(NotificationAudienceVersion.version.desc())
        ).all()
    )


def _require_audience(db_session: Session, audience_id: str) -> ResolvedAudience:
    audience = resolve_audience(db_session, audience_id)
    if audience is None:
        raise PolicyWriteError(404, f"unknown audience: {audience_id}")
    return audience


def audience_detail(db_session: Session, audience_id: str, *, with_versions: bool = True) -> Dict[str, Any]:
    audience = _require_audience(db_session, audience_id)
    rows = _audience_rows(db_session, audience_id)
    name = next((r.name for r in rows if r.name), None) or audience.name
    data: Dict[str, Any] = {
        "audience_id": audience_id,
        "name": name,
        "context_type": audience.context_type,
        "source": audience.source,
        "active_version": audience.version,
        "latest_version": rows[0].version if rows else 0,
        "body": audience.body,
        "scenes": referencing_scenes(db_session, audience_id),
    }
    if with_versions:
        data["versions"] = [
            {
                "version": r.version,
                "is_active": bool(r.is_active),
                "body": r.body,
                "note": r.note,
                "created_by": str(r.created_by) if r.created_by else None,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
    return data


def list_audiences(db_session: Session) -> List[Dict[str, Any]]:
    ids = list(LEGACY_AUDIENCE_SCENES)
    for value in db_session.exec(select(NotificationAudienceVersion.audience_id).distinct()).all():
        if value not in ids:
            ids.append(value)
    return [audience_detail(db_session, audience_id, with_versions=False) for audience_id in ids]


def create_audience(
    db_session: Session,
    *,
    audience_id: str,
    name: Optional[str],
    context_type: Optional[str],
    body: Optional[Dict[str, Any]],
    copy_from: Optional[str],
    note: Optional[str],
    created_by: Any,
    commit: bool = True,
) -> Dict[str, Any]:
    """新建受众，第 1 版直接生效（还没有场景引用它）。copy_from 复制已有受众的生效版本。"""
    audience_id = (audience_id or "").strip()
    if not AUDIENCE_ID_PATTERN.match(audience_id):
        raise _invalid([{"path": "audience_id", "message": "use lowercase letters, digits and _", "type": "value_error"}])
    if audience_id in LEGACY_AUDIENCE_SCENES or _audience_rows(db_session, audience_id):
        raise _conflict("audience_exists", audience_id=audience_id)
    if copy_from:
        source = resolve_audience(db_session, copy_from)
        if source is None:
            raise PolicyWriteError(404, f"unknown audience: {copy_from}")
        if context_type and context_type != source.context_type:
            raise _invalid([{"path": "context_type", "message": "must match copy_from", "type": "value_error"}])
        context_type, body = source.context_type, dict(source.body)
    if not context_type:
        raise _invalid([{"path": "context_type", "message": "required", "type": "missing"}])
    if body is None:
        raise _invalid([{"path": "body", "message": "body or copy_from is required", "type": "missing"}])
    normalized = validate_audience_body(context_type, body, [])
    db_session.add(
        NotificationAudienceVersion(
            audience_id=audience_id,
            name=name,
            context_type=context_type,
            version=1,
            body=normalized,
            is_active=True,
            created_by=_uuid(created_by),
            note=note or (f"copied from {copy_from}" if copy_from else None),
        )
    )
    if commit:
        db_session.commit()
    else:
        db_session.flush()
    return audience_detail(db_session, audience_id)


def _latest_audience_version(rows: List[NotificationAudienceVersion]) -> int:
    return rows[0].version if rows else 0


def _policies_with_audience(db_session: Session, scenes: Iterable[str], audience_id: str, body: Dict[str, Any],
                            version: Optional[int]) -> List[tuple]:
    pairs = []
    for scene in scenes:
        active = load_active_policy(db_session, scene)
        if active.audience_id != audience_id:
            continue
        pairs.append((scene, active, replace(active, audience=body, audience_version=version)))
    return pairs


def save_audience_version(
    db_session: Session,
    audience_id: str,
    body: Any,
    *,
    expected_version: int,
    note: Optional[str],
    created_by: Any,
    record_ids: Optional[Sequence[str]] = None,
    sample_size: int = DEFAULT_SAMPLE_SIZE,
) -> Dict[str, Any]:
    """保存草稿版本，不生效；返回每个引用场景的样本差异。"""
    current = _require_audience(db_session, audience_id)
    rows = _audience_rows(db_session, audience_id)
    latest = _latest_audience_version(rows)
    if expected_version != latest:
        raise _conflict("version_conflict", latest_version=latest)
    scenes = referencing_scenes(db_session, audience_id)
    normalized = validate_audience_body(current.context_type, body, scenes)
    name = next((r.name for r in rows if r.name), None) or current.name
    row = NotificationAudienceVersion(
        audience_id=audience_id,
        name=name,
        context_type=current.context_type,
        version=latest + 1,
        body=normalized,
        is_active=False,
        created_by=_uuid(created_by),
        note=note,
    )
    db_session.add(row)
    db_session.commit()
    diffs = [
        sample_diff(db_session, scene, before, after, record_ids=record_ids, sample_size=sample_size)
        for scene, before, after in _policies_with_audience(db_session, scenes, audience_id, normalized, row.version)
    ]
    same = _same_audience(current.context_type, normalized, current.body, scenes)
    access = [] if same else _access_scenes(scenes)
    return {
        "audience_id": audience_id,
        "version": row.version,
        "is_active": False,
        "scenes": scenes,
        "diffs": diffs,
        "access_change": {"required": bool(access), "scenes": access},
    }


def activate_audience_version(
    db_session: Session,
    audience_id: str,
    version: int,
    *,
    expected_active_version: int,
    confirm_access_change: bool = False,
    operator: Any = None,
) -> Dict[str, Any]:
    current = _require_audience(db_session, audience_id)
    rows = _audience_rows(db_session, audience_id)
    target = next((r for r in rows if r.version == version), None)
    if target is None:
        raise PolicyWriteError(404, f"audience version not found: {audience_id} v{version}")
    if (current.version or 0) != expected_active_version:
        raise _conflict("active_version_conflict", active_version=current.version or 0)
    scenes = referencing_scenes(db_session, audience_id)
    validate_audience_body(current.context_type, dict(target.body or {}), scenes)
    same = _same_audience(current.context_type, dict(target.body or {}), current.body, scenes)
    access = [] if same else _access_scenes(scenes)
    if access and not confirm_access_change:
        raise _conflict("access_change_unconfirmed", scenes=access)
    for row in rows:
        row.is_active = row.id == target.id
        db_session.add(row)
    db_session.commit()
    logger.info("Notification audience activated id=%s version=%s by=%s", audience_id, version, operator)
    return audience_detail(db_session, audience_id)


def fork_audience(
    db_session: Session,
    scene: str,
    *,
    audience_id: str,
    name: Optional[str],
    expected_version: int,
    note: Optional[str],
    operator: Any,
) -> Dict[str, Any]:
    """把场景当前引用的受众复制成新受众，并新建一个引用新受众的策略版本直接生效。名单不变。"""
    scene = _require_scene(scene)
    active = load_active_policy(db_session, scene)
    if not active.audience_id or active.audience_id == AUDIENCE_INLINE:
        raise _invalid([{"path": "audience_ref", "message": "scene does not reference an audience",
                         "type": "value_error"}])
    latest = _latest_policy_version(db_session, scene)
    if expected_version != latest:
        raise _conflict("version_conflict", latest_version=latest)
    body = {k: v for k, v in active.body.items() if k != "audience"}
    body["audience_ref"] = (audience_id or "").strip()
    try:
        normalized = validate_policy_body(scene, body)
    except PolicyValidationError as exc:
        raise _invalid(exc.errors) from exc
    audience = create_audience(
        db_session,
        audience_id=audience_id,
        name=name,
        context_type=None,
        body=None,
        copy_from=active.audience_id,
        note=note,
        created_by=operator,
        commit=False,
    )
    row = NotificationPolicyVersion(
        scene=scene,
        version=latest + 1,
        body=normalized,
        is_active=False,
        created_by=_uuid(operator),
        note=note or f"fork audience {active.audience_id} -> {audience['audience_id']}",
    )
    db_session.add(row)
    db_session.flush()
    _set_active_policy(db_session, scene, row)
    db_session.commit()
    return {
        "audience": audience,
        "forked_from": active.audience_id,
        "versions": list_policy_versions(db_session, scene),
    }
