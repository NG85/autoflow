"""推送发送记录：一次推送一个批次，每个目的地一行。写入失败只打日志，不影响推送结果。"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import delete, func
from sqlmodel import Session, select

from app.core.db import recover_session, savepoint
from app.models.notification_delivery import NotificationDelivery
from app.models.notification_policy import NotificationDeliveryPayload

logger = logging.getLogger(__name__)

STATUS_SENT = "sent"
STATUS_FAILED = "failed"
STATUS_SKIPPED = "skipped"

TARGET_USER = "user"
TARGET_GROUP = "group"

MODE_LIVE = "live"
MODE_SHADOW = "shadow"

# 影子比对差异行的 status
STATUS_LEGACY_ONLY = "legacy_only"
STATUS_PIPELINE_ONLY = "pipeline_only"
STATUS_PRESENTATION_MISMATCH = "presentation_mismatch"
SHADOW_DIFF_STATUSES = (STATUS_LEGACY_ONLY, STATUS_PIPELINE_ONLY, STATUS_PRESENTATION_MISMATCH)

SUPPRESSED_BY_REVIEW_GROUP = "review_group"
SUPPRESSED_BY_DUPLICATE = "duplicate"
SUPPRESSED_BY_OPTED_OUT = "opted_out"
SUPPRESSED_BY_NOT_IN_AUDIENCE = "not_in_audience"

ENTITY_VISIT = "visit"
ENTITY_COMPANY = "company"
ENTITY_DEPARTMENT = "department"
ENTITY_USER = "user"
ENTITY_LEADER_MEETING_INSIGHT = "leader_meeting_insight"

DEFAULT_RETENTION_DAYS = 180

_ERROR_MAX_LEN = 2000


def utc_now() -> datetime:
    """不带时区的 UTC 时间，与表里的 DateTime 列一致。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def compute_batch_id(
    scene: str,
    variant: str,
    entity_type: str,
    entity_id: str,
    trigger_key: str,
) -> str:
    raw = "|".join((scene, variant or "", entity_type or "", entity_id or "", trigger_key or ""))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def visit_trigger_key(revision_seq: Optional[int]) -> str:
    return f"rev:{int(revision_seq or 0)}"


def _recipient_target_id(recipient: Dict[str, Any]) -> str:
    for key in ("user_id", "userId", "open_id"):
        value = str(recipient.get(key) or "").strip()
        if value:
            return value
    return ""


@dataclass
class DeliveryBatch:
    scene: str
    entity_type: str
    entity_id: str
    trigger_key: str
    variant: str = ""
    mode: str = MODE_LIVE
    policy_version: Optional[int] = None
    audience_id: Optional[str] = None
    audience_version: Optional[int] = None
    rows: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def batch_id(self) -> str:
        return compute_batch_id(
            self.scene, self.variant, self.entity_type, self.entity_id, self.trigger_key
        )

    def add_user(
        self,
        recipient: Dict[str, Any],
        *,
        status: str,
        platform: Optional[str] = None,
        error: Any = None,
        retryable: Optional[bool] = None,
        suppressed_by: Optional[str] = None,
        billed: bool = False,
    ) -> None:
        self.rows.append(
            {
                "target_type": TARGET_USER,
                "target_id": _recipient_target_id(recipient),
                "target_name": recipient.get("name"),
                "platform": platform or recipient.get("platform"),
                "role": recipient.get("type"),
                "status": status,
                "error": _error_text(error),
                "retryable": retryable,
                "suppressed_by": suppressed_by,
                "billed": billed,
            }
        )

    def add_group(
        self,
        group: Dict[str, Any],
        *,
        role: str,
        status: str,
        error: Any = None,
    ) -> None:
        self.rows.append(
            {
                "target_type": TARGET_GROUP,
                "target_id": str(group.get("chat_id") or ""),
                "target_name": group.get("name"),
                "platform": group.get("platform"),
                "role": role,
                "status": status,
                "error": _error_text(error),
                "retryable": None,
                "suppressed_by": None,
                "billed": False,
            }
        )

    def group_reporter(self, role: str) -> Callable[[Dict[str, Any], Optional[str]], None]:
        """给群发送函数的逐群回调：error 为空表示发送成功。"""

        def report(group: Dict[str, Any], error: Optional[str]) -> None:
            self.add_group(
                group,
                role=role,
                status=STATUS_FAILED if error else STATUS_SENT,
                error=error,
            )

        return report

    def build_models(self) -> List[NotificationDelivery]:
        batch_id = self.batch_id
        created_at = utc_now()
        return [
            NotificationDelivery(
                batch_id=batch_id,
                created_at=created_at,
                scene=self.scene,
                variant=self.variant or "",
                entity_type=self.entity_type or "",
                entity_id=self.entity_id or "",
                trigger_key=self.trigger_key or "",
                mode=self.mode,
                policy_version=self.policy_version,
                audience_id=self.audience_id,
                audience_version=self.audience_version,
                **row,
            )
            for row in self.rows
            if row.get("target_id")
        ]

    def save(self, db_session: Optional[Session]) -> int:
        """写入本批次。用保存点隔离，失败时只回滚这些行。"""
        if db_session is None or not self.rows:
            return 0
        try:
            models = self.build_models()
            if not models:
                return 0
            with savepoint(db_session):
                db_session.add_all(models)
            db_session.commit()
        except Exception as exc:
            recover_session(db_session)
            logger.warning(
                "Failed to record notification deliveries scene=%s batch=%s: %s",
                self.scene,
                self.batch_id,
                exc,
            )
            return 0
        return len(models)


def _error_text(error: Any) -> Optional[str]:
    if error is None or error == "":
        return None
    text = str(error)
    return text[:_ERROR_MAX_LEN]


def purge_expired_deliveries(
    db_session: Session,
    *,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    now: Optional[datetime] = None,
    batch_size: int = 5000,
) -> int:
    if retention_days <= 0:
        return 0
    cutoff = (now or utc_now()) - timedelta(days=retention_days)
    deleted = _purge_in_batches(db_session, NotificationDelivery, cutoff, batch_size)
    _purge_in_batches(db_session, NotificationDeliveryPayload, cutoff, batch_size)
    return deleted


def _purge_in_batches(db_session: Session, model, cutoff: datetime, batch_size: int) -> int:
    """分批删，避免一次删太多撞上 TiDB 单事务大小限制或长时间锁表。"""
    total = 0
    while True:
        ids = db_session.exec(
            select(model.id).where(model.created_at < cutoff).limit(batch_size)
        ).all()
        if not ids:
            return total
        db_session.exec(delete(model).where(model.id.in_(ids)))
        db_session.commit()
        total += len(ids)
        if len(ids) < batch_size:
            return total


def save_batch_payload(
    db_session: Optional[Session],
    *,
    batch_id: str,
    scene: str,
    payload: Dict[str, Any],
) -> bool:
    """保存批次重推所需的请求内容。同一批次再次触发时覆盖为最新内容。"""
    if db_session is None or not batch_id:
        return False
    try:
        with savepoint(db_session):
            row = db_session.exec(
                select(NotificationDeliveryPayload).where(
                    NotificationDeliveryPayload.batch_id == batch_id
                )
            ).first()
            if row is None:
                db_session.add(
                    NotificationDeliveryPayload(batch_id=batch_id, scene=scene, payload=payload)
                )
            else:
                row.payload = payload
                db_session.add(row)
        db_session.commit()
    except Exception as exc:
        recover_session(db_session)
        logger.warning("Failed to save notification payload batch=%s: %s", batch_id, exc)
        return False
    return True


def load_batch_payload(db_session: Session, batch_id: str) -> Optional[Dict[str, Any]]:
    row = db_session.exec(
        select(NotificationDeliveryPayload).where(NotificationDeliveryPayload.batch_id == batch_id)
    ).first()
    return dict(row.payload or {}) if row is not None else None


def delivery_to_dict(row: NotificationDelivery) -> Dict[str, Any]:
    return {
        "id": str(row.id),
        "batch_id": row.batch_id,
        "scene": row.scene,
        "variant": row.variant,
        "entity_type": row.entity_type,
        "entity_id": row.entity_id,
        "trigger_key": row.trigger_key,
        "target_type": row.target_type,
        "target_id": row.target_id,
        "target_name": row.target_name,
        "platform": row.platform,
        "role": row.role,
        "suppressed_by": row.suppressed_by,
        "status": row.status,
        "error": row.error,
        "retryable": row.retryable,
        "billed": bool(row.billed),
        "policy_version": row.policy_version,
        "audience_id": row.audience_id,
        "audience_version": row.audience_version,
        "mode": row.mode,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def query_deliveries(
    db_session: Session,
    *,
    mode: str = MODE_LIVE,
    scene: Optional[str] = None,
    entity_type: Optional[str] = None,
    entity_id: Optional[str] = None,
    target_id: Optional[str] = None,
    batch_id: Optional[str] = None,
    status: Optional[str] = None,
    start: Optional[datetime] = None,
    end: Optional[datetime] = None,
    page: int = 1,
    page_size: int = 20,
) -> Dict[str, Any]:
    conditions = [NotificationDelivery.mode == mode]
    if scene:
        conditions.append(NotificationDelivery.scene == scene)
    if entity_type:
        conditions.append(NotificationDelivery.entity_type == entity_type)
    if entity_id:
        conditions.append(NotificationDelivery.entity_id == entity_id)
    if target_id:
        conditions.append(NotificationDelivery.target_id == target_id)
    if batch_id:
        conditions.append(NotificationDelivery.batch_id == batch_id)
    if status:
        conditions.append(NotificationDelivery.status == status)
    if start:
        conditions.append(NotificationDelivery.created_at >= start)
    if end:
        conditions.append(NotificationDelivery.created_at < end)
    page = max(1, int(page))
    page_size = max(1, min(int(page_size), 200))
    total = db_session.exec(
        select(func.count()).select_from(NotificationDelivery).where(*conditions)
    ).one()
    rows = db_session.exec(
        select(NotificationDelivery)
        .where(*conditions)
        .order_by(NotificationDelivery.created_at.desc(), NotificationDelivery.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return {
        "items": [delivery_to_dict(r) for r in rows],
        "total": int(total or 0),
        "page": page,
        "page_size": page_size,
    }


def batch_rows(db_session: Session, batch_id: str) -> List[NotificationDelivery]:
    return list(
        db_session.exec(
            select(NotificationDelivery)
            .where(NotificationDelivery.batch_id == batch_id)
            .order_by(NotificationDelivery.created_at, NotificationDelivery.id)
        ).all()
    )


def latest_by_target(rows: List[NotificationDelivery]) -> List[NotificationDelivery]:
    """同一目的地多次尝试只取最后一次，用于判断当前状态。重推改投到别的平台也算同一目的地。"""
    latest: Dict[tuple, NotificationDelivery] = {}
    for row in rows:
        latest[(row.target_type, row.target_id)] = row
    return list(latest.values())


def batch_detail(db_session: Session, batch_id: str) -> Optional[Dict[str, Any]]:
    rows = batch_rows(db_session, batch_id)
    if not rows:
        return None
    live = [r for r in rows if r.mode == MODE_LIVE]
    shadow = [r for r in rows if r.mode == MODE_SHADOW]
    head = (live or shadow)[0]
    current = latest_by_target(live)
    counts: Dict[str, int] = {}
    for row in current:
        counts[row.status] = counts.get(row.status, 0) + 1
    retryable = [
        r for r in current
        if r.target_type == TARGET_USER and r.status == STATUS_FAILED and r.retryable
    ]
    return {
        "batch_id": batch_id,
        "scene": head.scene,
        "variant": head.variant,
        "entity_type": head.entity_type,
        "entity_id": head.entity_id,
        "trigger_key": head.trigger_key,
        "policy_version": head.policy_version,
        "audience_id": head.audience_id,
        "audience_version": head.audience_version,
        "status_counts": counts,
        "retryable_count": len(retryable),
        "has_payload": load_batch_payload(db_session, batch_id) is not None,
        "deliveries": [delivery_to_dict(r) for r in live],
        "shadow_diffs": [delivery_to_dict(r) for r in shadow],
    }
