"""推送发送记录：一次推送一个批次，每个目的地一行。写入失败只打日志，不影响推送结果。"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import delete
from sqlmodel import Session

from app.models.notification_delivery import NotificationDelivery

logger = logging.getLogger(__name__)

STATUS_SENT = "sent"
STATUS_FAILED = "failed"
STATUS_SKIPPED = "skipped"

TARGET_USER = "user"
TARGET_GROUP = "group"

MODE_LIVE = "live"

SUPPRESSED_BY_REVIEW_GROUP = "review_group"
SUPPRESSED_BY_DUPLICATE = "duplicate"

ENTITY_VISIT = "visit"

DEFAULT_RETENTION_DAYS = 180

_ERROR_MAX_LEN = 2000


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
        return [
            NotificationDelivery(
                batch_id=batch_id,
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
            with db_session.begin_nested():
                db_session.add_all(models)
            db_session.commit()
        except Exception as exc:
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
) -> int:
    if retention_days <= 0:
        return 0
    cutoff = (now or datetime.utcnow()) - timedelta(days=retention_days)
    result = db_session.exec(
        delete(NotificationDelivery).where(NotificationDelivery.created_at < cutoff)
    )
    db_session.commit()
    return int(result.rowcount or 0)
