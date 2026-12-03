"""场景生效策略、策略版本、场景切换状态（legacy / shadow / pipeline）。"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import func
from sqlmodel import Session, select

from app.core.db import recover_session, savepoint
from app.models.notification_delivery import NotificationDelivery
from app.models.notification_policy import (
    NotificationAudienceVersion,
    NotificationPolicyVersion,
    NotificationSceneCutover,
)
from app.services.notification_deliveries import MODE_SHADOW, utc_now
from app.services.notification_registry import (
    AUDIENCE_CXO,
    AUDIENCE_VISIT_CARD,
    SCENE_COMPANY_DAILY,
    SCENE_COMPANY_HIGHLIGHTS,
    SCENE_COMPANY_WEEKLY,
    SCENE_DEPARTMENT_DAILY,
    SCENE_DEPARTMENT_HIGHLIGHTS,
    SCENE_DEPARTMENT_WEEKLY,
    SCENE_LEADER_MEETING_REVIEW_CXO_CARD,
    SCENE_SALES_DAILY,
    SCENE_VISIT_OPPORTUNITY_REVIEW,
    SCENE_VISIT_RECORD,
    compile_legacy_policy,
    get_registration,
    scene_policy_model,
)

logger = logging.getLogger(__name__)

CUTOVER_LEGACY = "legacy"
CUTOVER_SHADOW = "shadow"
CUTOVER_PIPELINE = "pipeline"
CUTOVER_MODES = (CUTOVER_LEGACY, CUTOVER_SHADOW, CUTOVER_PIPELINE)

VISIT_PIPELINE_SCENES = frozenset({SCENE_VISIT_RECORD, SCENE_VISIT_OPPORTUNITY_REVIEW})
COMPANY_PIPELINE_SCENES = frozenset(
    {
        SCENE_COMPANY_DAILY,
        SCENE_COMPANY_WEEKLY,
        SCENE_COMPANY_HIGHLIGHTS,
        SCENE_LEADER_MEETING_REVIEW_CXO_CARD,
    }
)
DEPARTMENT_PIPELINE_SCENES = frozenset({SCENE_DEPARTMENT_DAILY, SCENE_DEPARTMENT_WEEKLY})
# 按人生成内容的场景：接收人只能是内容的主人
PERSONAL_PIPELINE_SCENES = frozenset({SCENE_SALES_DAILY, SCENE_DEPARTMENT_HIGHLIGHTS})
# 已接入流水线、可以切换的场景
PIPELINE_SCENES = (
    VISIT_PIPELINE_SCENES | COMPANY_PIPELINE_SCENES | DEPARTMENT_PIPELINE_SCENES | PERSONAL_PIPELINE_SCENES
)
# 流水线能解析受众、可以预览的场景
PREVIEW_SCENES = PIPELINE_SCENES

AUDIENCE_INLINE = "inline"
SOURCE_LEGACY = "legacy"
SOURCE_VERSION = "version"
SOURCE_DRAFT = "draft"

SHADOW_STATS_DAYS = 7


class PolicyValidationError(ValueError):
    def __init__(self, errors: List[Dict[str, Any]]):
        super().__init__("invalid policy body")
        self.errors = errors


@dataclass
class ActivePolicy:
    scene: str
    source: str
    version: Optional[int]
    body: Dict[str, Any]
    audience_id: Optional[str]
    audience_version: Optional[int]
    audience: Optional[Dict[str, Any]]
    warnings: List[str] = field(default_factory=list)
    # 现行配置的变体开关，策略版本没写某个变体时沿用
    legacy_variants: Dict[str, Any] = field(default_factory=dict)

    def presentation(self, dest: str) -> Optional[str]:
        value = (self.body.get("presentation") or {}).get(dest)
        return str(value) if value else None

    def variant_setting(self, variant: str) -> Dict[str, Any]:
        value = (self.body.get("variants") or {}).get(variant)
        return dict(value) if isinstance(value, dict) else {}

    def variant_enabled(self, variant: str) -> bool:
        """策略里没写这个变体时沿用现行配置的开关。"""
        own = self.variant_setting(variant)
        if "enabled" in own:
            return bool(own["enabled"])
        legacy = self.legacy_variants.get(variant)
        return bool(legacy.get("enabled", True)) if isinstance(legacy, dict) else True

    def audience_for(self, variant: str = "") -> Optional[Dict[str, Any]]:
        """变体写了自己的受众就用它，否则用场景受众。"""
        own = self.variant_setting(variant).get("audience") if variant else None
        return own if isinstance(own, dict) else self.audience

    def access_audience(self) -> Optional[Dict[str, Any]]:
        """页面授权读的受众：场景只有一个变体时按该变体（它可能有自己的受众），否则用场景受众。"""
        reg = get_registration(self.scene)
        variant = reg.variants[0] if reg is not None and len(reg.variants) == 1 else ""
        return self.audience_for(variant)

    def audience_label(self, variant: str = "") -> tuple:
        """发送记录里的 (audience_id, audience_version)。变体自己的受众记为 inline。"""
        if variant and isinstance(self.variant_setting(variant).get("audience"), dict):
            return AUDIENCE_INLINE, None
        return self.audience_id, self.audience_version


def validate_policy_body(scene: str, body: Any) -> Dict[str, Any]:
    """按场景收窄后的模型校验策略体，返回去掉空字段的规范形状。"""
    model = scene_policy_model(scene)
    if model is None:
        raise KeyError(scene)
    try:
        parsed = model.model_validate(body if body is not None else {})
    except ValidationError as exc:
        raise PolicyValidationError(
            [
                {
                    "path": ".".join(str(p) for p in err.get("loc") or ()),
                    "message": err.get("msg"),
                    "type": err.get("type"),
                }
                for err in exc.errors()
            ]
        ) from exc
    return parsed.model_dump(mode="json", exclude_none=True)


def _active_version_row(db_session: Session, scene: str) -> Optional[NotificationPolicyVersion]:
    return db_session.exec(
        select(NotificationPolicyVersion)
        .where(NotificationPolicyVersion.scene == scene, NotificationPolicyVersion.is_active == True)  # noqa: E712
        .order_by(NotificationPolicyVersion.version.desc())
    ).first()


@dataclass
class ResolvedAudience:
    audience_id: str
    source: str
    version: Optional[int]
    context_type: str
    name: Optional[str]
    body: Dict[str, Any]


# 现行配置编译出的受众：受众表里还没有版本时，按引用它的场景编译
LEGACY_AUDIENCE_SCENES = {
    AUDIENCE_VISIT_CARD: SCENE_VISIT_RECORD,
    AUDIENCE_CXO: SCENE_COMPANY_HIGHLIGHTS,
}


def active_audience_row(db_session: Session, audience_id: str) -> Optional[NotificationAudienceVersion]:
    return db_session.exec(
        select(NotificationAudienceVersion)
        .where(
            NotificationAudienceVersion.audience_id == audience_id,
            NotificationAudienceVersion.is_active == True,  # noqa: E712
        )
        .order_by(NotificationAudienceVersion.version.desc())
    ).first()


def _audience_from_row(row: NotificationAudienceVersion) -> ResolvedAudience:
    return ResolvedAudience(
        row.audience_id, SOURCE_VERSION, row.version, row.context_type, row.name, dict(row.body or {})
    )


def legacy_audience(audience_id: str) -> Optional[ResolvedAudience]:
    scene = LEGACY_AUDIENCE_SCENES.get(audience_id)
    reg = get_registration(scene) if scene else None
    if reg is None:
        return None
    compiled = (compile_legacy_policy(scene).get("audience") or {}).get("body")
    if compiled is None:
        return None
    return ResolvedAudience(audience_id, SOURCE_LEGACY, None, reg.context_type, None, compiled)


def resolve_audience(db_session: Optional[Session], audience_id: str) -> Optional[ResolvedAudience]:
    """受众表里的生效版本；没有就用现行配置编译的受众（只有 visit_card、cxo）。"""
    if db_session is not None:
        row = _read_safely(db_session, lambda: active_audience_row(db_session, audience_id))
        if row is not None:
            return _audience_from_row(row)
    return legacy_audience(audience_id)


def _read_safely(db_session: Session, read):
    """受众表还没建时读失败不能带坏调用方的事务。"""
    if not isinstance(db_session, Session):
        return read()
    try:
        with savepoint(db_session):
            return read()
    except Exception as exc:
        logger.warning("notification audience table not readable: %s", exc)
        return None


def build_policy(
    scene: str,
    body: Dict[str, Any],
    *,
    source: str,
    version: Optional[int],
    legacy: Optional[Dict[str, Any]] = None,
    db_session: Optional[Session] = None,
) -> ActivePolicy:
    """把策略体里的受众解析出来：内联受众直接用；audience_ref 先找受众表的生效版本，再找现行配置编译的受众。"""
    legacy = legacy if legacy is not None else compile_legacy_policy(scene)
    warnings: List[str] = list(legacy.get("warnings") or []) if source == SOURCE_LEGACY else []
    legacy_variants = dict((legacy.get("body") or {}).get("variants") or {})

    def make(audience_id: Optional[str], audience_version: Optional[int], audience: Any) -> ActivePolicy:
        return ActivePolicy(
            scene, source, version, body, audience_id, audience_version, audience, warnings,
            legacy_variants=legacy_variants,
        )

    inline = body.get("audience")
    ref = body.get("audience_ref")
    legacy_compiled = legacy.get("audience") or {}
    if inline is not None:
        return make(AUDIENCE_INLINE, None, inline)
    if ref:
        if db_session is not None:
            row = _read_safely(db_session, lambda: active_audience_row(db_session, ref))
            if row is not None:
                return make(ref, row.version, dict(row.body or {}))
        if ref == legacy_compiled.get("audience_id"):
            return make(ref, legacy_compiled.get("version"), legacy_compiled.get("body"))
        audience = legacy_audience(ref)
        if audience is None:
            raise PolicyValidationError(
                [{"path": "audience_ref", "message": f"unknown audience: {ref}", "type": "value_error"}]
            )
        return make(ref, None, audience.body)
    return make(None, None, None)


def load_active_policy(db_session: Session, scene: str) -> ActivePolicy:
    """有生效版本用生效版本，否则用现行配置编译出的策略（version 为空）。"""
    if get_registration(scene) is None:
        raise KeyError(scene)
    legacy = compile_legacy_policy(scene)
    row = _read_safely(db_session, lambda: _active_version_row(db_session, scene))
    if row is None:
        return build_policy(
            scene, dict(legacy.get("body") or {}), source=SOURCE_LEGACY, version=None, legacy=legacy,
            db_session=db_session,
        )
    return build_policy(
        scene, dict(row.body or {}), source=SOURCE_VERSION, version=row.version, legacy=legacy,
        db_session=db_session,
    )


def policy_payload(policy: ActivePolicy) -> Dict[str, Any]:
    return {
        "source": policy.source,
        "version": policy.version,
        "body": policy.body,
        "audience": {
            "audience_id": policy.audience_id,
            "version": policy.audience_version,
            "body": policy.audience,
        },
        "warnings": policy.warnings,
    }


def list_policy_versions(db_session: Session, scene: str) -> Dict[str, Any]:
    if get_registration(scene) is None:
        raise KeyError(scene)
    rows = db_session.exec(
        select(NotificationPolicyVersion)
        .where(NotificationPolicyVersion.scene == scene)
        .order_by(NotificationPolicyVersion.version.desc())
    ).all()
    active = next((r.version for r in rows if r.is_active), None)
    return {
        "scene": scene,
        "active_version": active,
        "active_source": SOURCE_VERSION if active is not None else SOURCE_LEGACY,
        "items": [
            {
                "version": r.version,
                "is_active": bool(r.is_active),
                "body": r.body,
                "note": r.note,
                "created_by": str(r.created_by) if r.created_by else None,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ],
    }


# ---- 切换状态 ------------------------------------------------------------------


def _cutover_row(db_session: Session, scene: str) -> Optional[NotificationSceneCutover]:
    return db_session.exec(
        select(NotificationSceneCutover).where(NotificationSceneCutover.scene == scene)
    ).first()


def get_cutover_mode(db_session: Session, scene: str) -> str:
    """读不到或未接入流水线的场景一律按 legacy。"""
    if scene not in PIPELINE_SCENES:
        return CUTOVER_LEGACY
    try:
        if isinstance(db_session, Session):
            # 表还没建时查询失败不能把调用方的事务带坏
            with savepoint(db_session):
                row = _cutover_row(db_session, scene)
        else:
            row = _cutover_row(db_session, scene)
    except Exception as exc:
        logger.warning("Failed to read notification cutover scene=%s: %s", scene, exc)
        return CUTOVER_LEGACY
    mode = getattr(row, "mode", None)
    return mode if mode in CUTOVER_MODES else CUTOVER_LEGACY


def set_cutover_mode(
    db_session: Session,
    scene: str,
    mode: str,
    *,
    updated_by: Optional[UUID] = None,
    note: Optional[str] = None,
) -> NotificationSceneCutover:
    if mode not in CUTOVER_MODES:
        raise ValueError(f"unknown mode: {mode}")
    if scene not in PIPELINE_SCENES:
        raise ValueError(f"scene not supported by pipeline: {scene}")
    row = _cutover_row(db_session, scene)
    now = utc_now()
    if row is None:
        row = NotificationSceneCutover(scene=scene, mode=mode)
    elif row.mode != mode:
        row.shadow_runs = 0
        row.shadow_diff_runs = 0
        row.last_shadow_at = None
        row.last_diff_at = None
    row.mode = mode
    row.note = note
    row.updated_by = updated_by
    row.updated_at = now
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return row


def record_shadow_run(db_session: Session, scene: str, *, has_diff: bool) -> None:
    try:
        with savepoint(db_session):
            row = _cutover_row(db_session, scene)
            if row is None:
                return
            now = utc_now()
            row.shadow_runs = int(row.shadow_runs or 0) + 1
            row.last_shadow_at = now
            if has_diff:
                row.shadow_diff_runs = int(row.shadow_diff_runs or 0) + 1
                row.last_diff_at = now
            db_session.add(row)
        db_session.commit()
    except Exception as exc:
        recover_session(db_session)
        logger.warning("Failed to record shadow run scene=%s: %s", scene, exc)


def cutover_payload(db_session: Session, scene: str, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    row = _cutover_row(db_session, scene)
    since = (now or utc_now()) - timedelta(days=SHADOW_STATS_DAYS)
    conditions = (
        NotificationDelivery.mode == MODE_SHADOW,
        NotificationDelivery.scene == scene,
        NotificationDelivery.created_at >= since,
    )
    diff_rows = db_session.exec(
        select(func.count()).select_from(NotificationDelivery).where(*conditions)
    ).one()
    diff_batches = db_session.exec(
        select(func.count(func.distinct(NotificationDelivery.batch_id))).where(*conditions)
    ).one()
    mode = row.mode if row is not None and row.mode in CUTOVER_MODES else CUTOVER_LEGACY
    return {
        "scene": scene,
        "mode": mode if scene in PIPELINE_SCENES else CUTOVER_LEGACY,
        "supported": scene in PIPELINE_SCENES,
        "modes": list(CUTOVER_MODES),
        "note": row.note if row else None,
        "updated_by": str(row.updated_by) if row and row.updated_by else None,
        "updated_at": row.updated_at.isoformat() if row and row.updated_at else None,
        "shadow": {
            "runs": int(row.shadow_runs or 0) if row else 0,
            "diff_runs": int(row.shadow_diff_runs or 0) if row else 0,
            "last_shadow_at": row.last_shadow_at.isoformat() if row and row.last_shadow_at else None,
            "last_diff_at": row.last_diff_at.isoformat() if row and row.last_diff_at else None,
            "recent_days": SHADOW_STATS_DAYS,
            "recent_diff_rows": int(diff_rows or 0),
            "recent_diff_batches": int(diff_batches or 0),
        },
    }
