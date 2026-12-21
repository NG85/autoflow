"""按批次重推：只重推可重试的失败个人，群不重推。

名单取自原批次的发送记录，不按当前策略重新解析；每人改投到最新绑定的可推送账号。
消息内容用批次保存的载荷重建。重推不计费，结果记入原批次。
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Tuple
from uuid import UUID

from sqlmodel import Session

from app.models.notification_delivery import NotificationDelivery
from app.services.notification_deliveries import (
    MODE_LIVE,
    STATUS_FAILED,
    TARGET_USER,
    DeliveryBatch,
    batch_rows,
    latest_by_target,
    load_batch_payload,
)
from app.services.notification_recipient_identity import collapse_to_latest_platform
from app.services.notification_registry import SCENE_VISIT_OPPORTUNITY_REVIEW, SCENE_VISIT_RECORD

logger = logging.getLogger(__name__)

NO_ACCOUNT_ERROR = "no deliverable account"


class BatchNotFound(LookupError):
    pass


class RetryUnavailable(ValueError):
    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


Resender = Callable[..., Dict[str, Any]]


def _resend_opportunity_review(db_session: Session, **kwargs: Any) -> Dict[str, Any]:
    from app.services.visit_opportunity_review_push import resend_batch

    return resend_batch(db_session, **kwargs)


def _resend_visit_card(db_session: Session, **kwargs: Any) -> Dict[str, Any]:
    from app.services.visit_record_card_resend import resend_visit_record_card_batch

    return resend_visit_record_card_batch(db_session, **kwargs)


_RESENDERS: Dict[str, Resender] = {
    SCENE_VISIT_OPPORTUNITY_REVIEW: _resend_opportunity_review,
    SCENE_VISIT_RECORD: _resend_visit_card,
}


def retryable_targets(rows: List[NotificationDelivery]) -> List[NotificationDelivery]:
    return [
        r for r in latest_by_target([r for r in rows if r.mode == MODE_LIVE])
        if r.target_type == TARGET_USER and r.status == STATUS_FAILED and r.retryable
    ]


def _is_uuid(value: str) -> bool:
    try:
        UUID(value)
    except (TypeError, ValueError):
        return False
    return True


def rebuild_recipients(
    db_session: Session, targets: List[NotificationDelivery]
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """按原批次名单重建接收人，改投到最新账号。返回 (可发送, 找不到账号)。"""
    from app.services.platform_notification_service import platform_notification_service

    items: List[Dict[str, Any]] = []
    for row in targets:
        recipient: Dict[str, Any] = {
            "name": row.target_name,
            "type": row.role,
            "platform": row.platform,
            "receive_id_type": "open_id",
        }
        if _is_uuid(row.target_id):
            recipient["user_id"] = row.target_id
        else:
            recipient["open_id"] = row.target_id
        items.append(recipient)
    collapsed = collapse_to_latest_platform(
        db_session,
        items,
        is_supported=platform_notification_service._validate_platform_support,
    )
    ready = [r for r in collapsed if r.get("open_id") and r.get("platform")]
    missing = [r for r in collapsed if not (r.get("open_id") and r.get("platform"))]
    return ready, missing


def _batch_info(head: NotificationDelivery) -> Dict[str, Any]:
    return {
        "batch_id": head.batch_id,
        "scene": head.scene,
        "variant": head.variant,
        "entity_type": head.entity_type,
        "entity_id": head.entity_id,
        "trigger_key": head.trigger_key,
        "policy_version": head.policy_version,
        "audience_id": head.audience_id,
        "audience_version": head.audience_version,
    }


def retry_batch(db_session: Session, batch_id: str) -> Dict[str, Any]:
    rows = [r for r in batch_rows(db_session, batch_id) if r.mode == MODE_LIVE]
    if not rows:
        raise BatchNotFound(batch_id)
    batch = _batch_info(rows[0])
    targets = retryable_targets(rows)
    if not targets:
        return {**batch, "retried": 0, "success_count": 0, "failed_recipients": [], "unresolved": []}
    resender = _RESENDERS.get(batch["scene"])
    if resender is None:
        raise RetryUnavailable("scene_not_supported", f"scene does not support batch retry: {batch['scene']}")
    payload = load_batch_payload(db_session, batch_id)
    if payload is None:
        raise RetryUnavailable("payload_missing", "batch has no saved payload, cannot rebuild message")

    ready, missing = rebuild_recipients(db_session, targets)
    result: Dict[str, Any] = {"success_count": 0, "failed_recipients": []}
    if ready:
        result = resender(db_session, batch=batch, payload=payload, recipients=ready)
    if missing:
        unresolved = DeliveryBatch(
            scene=batch["scene"],
            entity_type=batch["entity_type"],
            entity_id=batch["entity_id"],
            trigger_key=batch["trigger_key"],
            variant=batch["variant"] or "",
            policy_version=batch["policy_version"],
            audience_id=batch["audience_id"],
            audience_version=batch["audience_version"],
        )
        for recipient in missing:
            unresolved.add_user(recipient, status=STATUS_FAILED, error=NO_ACCOUNT_ERROR, retryable=False)
        unresolved.save(db_session)
    return {
        **batch,
        **{k: v for k, v in result.items() if k not in batch},
        "retried": len(ready),
        "unresolved": [{"name": r.get("name"), "user_id": r.get("user_id"), "role": r.get("type")} for r in missing],
    }
