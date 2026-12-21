"""拜访记录卡片批次重推服务（从 API 路由层抽离，消除 service -> route 反向依赖）。"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from sqlmodel import Session, select

from app.crm.save_engine import _crm_visit_record_row_to_push_dict, push_visit_record_message
from app.models.crm_sales_visit_records import CRMSalesVisitRecord
from app.repositories.document_content import DocumentContentRepo
from app.services.visit_record_card_push_status import (
    get_visit_record_card_push_delivery,
    update_visit_record_card_push_delivery,
)

logger = logging.getLogger(__name__)


def _load_document_content_for_visit_record_card(
    db_session: Session,
    record_id: str,
) -> tuple[Optional[str], Optional[str]]:
    """从 document_contents 读取会议纪要总结与风险信息（link 类型拜访）。"""
    try:
        repo = DocumentContentRepo()
        doc = repo.get_by_visit_record_id(db_session, record_id)
        if not doc:
            return None, None
        meeting_notes = (doc.meeting_summary or "").strip() or None
        risk_info = (doc.risk_info or "").strip() or None
        return meeting_notes, risk_info
    except Exception as exc:
        logger.warning(
            "Failed to load document_content for visit record card, record_id=%s: %s",
            record_id,
            exc,
        )
    return None, None


def _revision_from_trigger_key(trigger_key: str) -> Optional[int]:
    prefix, _, value = (trigger_key or "").partition(":")
    if prefix != "rev":
        return None
    try:
        return int(value)
    except ValueError:
        return None


def resend_visit_record_card_batch(
    db_session: Session,
    *,
    batch: Dict[str, Any],
    payload: Dict[str, Any],
    recipients: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """批次重推拜访卡片：修订信息取自批次载荷，只发给给定的个人，不计费。

    批次就是这条拜访当前一版时，按定向重推的规则回写推送状态。
    """
    record_id = batch["entity_id"]
    row = db_session.exec(
        select(CRMSalesVisitRecord).where(CRMSalesVisitRecord.record_id == record_id)
    ).first()
    if not row:
        raise ValueError(f"visit record not found: {record_id}")
    revision_seq = _revision_from_trigger_key(batch.get("trigger_key") or "")
    is_revised = bool(payload.get("is_revised"))
    visit_type = (row.visit_type or "form").strip() or "form"
    meeting_notes: Optional[str] = None
    risk_info: Optional[str] = None
    if visit_type == "link":
        meeting_notes, risk_info = _load_document_content_for_visit_record_card(db_session, record_id)
    _, _, stored_total = get_visit_record_card_push_delivery(db_session, record_id)
    retry_snapshot = [
        {
            "platform": r.get("platform"),
            "open_id": r.get("open_id"),
            "name": r.get("name"),
            "type": r.get("type"),
            "receive_id_type": r.get("receive_id_type") or "open_id",
            "retryable": True,
        }
        for r in recipients
    ]
    push_result = push_visit_record_message(
        record_id=record_id,
        sales_visit_record=_crm_visit_record_row_to_push_dict(row),
        visit_type=visit_type,
        db_session=db_session,
        meeting_notes=meeting_notes,
        risk_info=risk_info,
        saved_time=row.last_modified_time,
        is_revised=is_revised,
        retry_failed_recipients=retry_snapshot,
        card_push_total_recipients=stored_total,
        revision_seq=revision_seq,
    )
    push_status = push_result.get("card_push_status")
    current_revision = int(getattr(row, "revision_count", 0) or 0)
    # 没走到定向发送（异常、找不到记录人）时不覆盖原状态
    if push_status and push_result.get("is_retry") and revision_seq == current_revision:
        update_visit_record_card_push_delivery(
            db_session,
            record_id,
            push_status,
            failed_recipients=push_result.get("failed_recipients"),
            total_recipients=push_result.get("recipients_count"),
            commit=True,
        )
        if is_revised and revision_seq:
            from app.repositories.visit_record_revisions import visit_record_revisions_repo

            visit_record_revisions_repo.update_card_push_status(
                db_session,
                record_id=record_id,
                revision_seq=revision_seq,
                card_push_status=push_status,
                commit=True,
            )
    return {
        "card_push_status": push_status,
        "success_count": push_result.get("success_count", 0),
        "failed_recipients": push_result.get("failed_recipients", []),
    }
