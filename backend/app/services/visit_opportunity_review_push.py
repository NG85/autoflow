"""拜访关联商机的评估 Markdown：接收人与拜访卡片同一套解析。"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple
from uuid import uuid4

from fastapi import HTTPException
from sqlmodel import Session, select

from app.core.config import settings
from app.core.db import savepoint
from app.crm.save_engine import (
    _crm_visit_record_row_to_push_dict,
    fill_sales_visit_record_fields,
)
from app.models.crm_sales_visit_records import CRMSalesVisitRecord
from app.platforms.constants import PLATFORM_DINGTALK, PLATFORM_FEISHU, PLATFORM_LARK, PLATFORM_WECOM
from app.services.notification_deliveries import (
    ENTITY_VISIT,
    STATUS_FAILED,
    STATUS_SENT,
    STATUS_SKIPPED,
    SUPPRESSED_BY_REVIEW_GROUP,
    DeliveryBatch,
    save_batch_payload,
)
from app.services.notification_pipeline import (
    add_suppressed,
    build_visit_subject,
    resolve_visit_audience,
    run_shadow,
)
from app.services.notification_policy_store import (
    CUTOVER_LEGACY,
    CUTOVER_PIPELINE,
    CUTOVER_SHADOW,
    get_cutover_mode,
    load_active_policy,
)
from app.services.platform_notification_service import platform_notification_service
from app.services.report_markdown_dispatch import _send_markdown_to_groups
from app.services.visit_record_push_policy import (
    filter_recipients_by_policy,
    load_visit_record_push_policy,
)

logger = logging.getLogger(__name__)

PUSH_TYPE = "visit_opportunity_review"


def handle_visit_opportunity_review_push(
    db_session: Session,
    *,
    record_id: str,
    content: str,
    title: Optional[str] = None,
    opportunity_id: Optional[str] = None,
    report_id: Optional[str] = None,
    delivery: str = "card",
) -> Dict[str, Any]:
    """按拜访卡片的个人与部门群名单，推送商机评估 Markdown。"""
    normalized_record_id = (record_id or "").strip()
    if not normalized_record_id:
        raise HTTPException(status_code=422, detail="visit_opportunity_review requires record_id")
    message_text = (content or "").strip()
    if not message_text:
        raise HTTPException(status_code=422, detail="visit_opportunity_review requires content")
    if not settings.VISIT_OPPORTUNITY_REVIEW_PUSH_ENABLED:
        logger.info(
            "visit opportunity review push disabled record_id=%s",
            normalized_record_id,
        )
        return {
            "success": True,
            "skipped": True,
            "reason": "feature_disabled",
            "type": PUSH_TYPE,
            "record_id": normalized_record_id,
            "opportunity_id": (opportunity_id or "").strip() or None,
            "report_id": (report_id or "").strip() or None,
            "message": "visit opportunity review push is disabled",
            "recipients_count": 0,
            "groups_count": 0,
            "success_count": 0,
            "failed_recipients": [],
        }

    row = db_session.exec(
        select(CRMSalesVisitRecord).where(CRMSalesVisitRecord.record_id == normalized_record_id)
    ).first()
    if not row:
        raise HTTPException(
            status_code=404,
            detail=f"visit record not found: {normalized_record_id}",
        )

    visit_record = _crm_visit_record_row_to_push_dict(row)
    visit_record = fill_sales_visit_record_fields(visit_record, db_session)
    recorder_id = visit_record.get("recorder_id")
    recorder_name = visit_record.get("recorder")
    if not recorder_id and not recorder_name:
        return _empty_result(
            record_id=normalized_record_id,
            message="No recorder found",
            opportunity_id=opportunity_id,
            report_id=report_id,
        )

    label = (title or "").strip() or None
    delivery_mode = (delivery or "card").strip().lower()
    if delivery_mode not in {"card", "post"}:
        delivery_mode = "card"
    trigger_key = _trigger_key(report_id)
    payload = {
        "record_id": normalized_record_id,
        "content": message_text,
        "title": label,
        "delivery": delivery_mode,
        "opportunity_id": (opportunity_id or "").strip() or None,
        "report_id": (report_id or "").strip() or None,
    }
    cutover = get_cutover_mode(db_session, PUSH_TYPE)
    if cutover == CUTOVER_PIPELINE:
        resolved = _resolve_or_none(db_session, visit_record, payload)
        if resolved is not None:
            policy, result = resolved
            return _push_via_pipeline(
                db_session,
                policy=policy,
                result=result,
                trigger_key=trigger_key,
                payload=payload,
            )
        cutover = CUTOVER_LEGACY

    policy = load_visit_record_push_policy()
    suppressed: List[Dict[str, Any]] = []
    recipients_by_platform, review_groups, brief_groups = (
        platform_notification_service._collect_visit_record_recipients_and_groups(
            db_session,
            recorder_name,
            recorder_id,
            visit_record,
            policy=policy,
            suppressed=suppressed,
        )
    )
    recipients_by_platform = filter_recipients_by_policy(recipients_by_platform, policy)
    review_groups = review_groups if policy.group_enabled("review") else []
    groups = _merge_groups(
        review_groups,
        brief_groups if policy.group_enabled("brief") else [],
    )
    deliveries = DeliveryBatch(
        scene=PUSH_TYPE,
        entity_type=ENTITY_VISIT,
        entity_id=normalized_record_id,
        trigger_key=trigger_key,
    )
    if not recipients_by_platform and not groups:
        if cutover == CUTOVER_SHADOW:
            _run_shadow(db_session, deliveries, visit_record, payload.get("opportunity_id"))
        return _empty_result(
            record_id=normalized_record_id,
            message="No recipients found",
            opportunity_id=opportunity_id,
            report_id=report_id,
        )

    save_batch_payload(db_session, batch_id=deliveries.batch_id, scene=PUSH_TYPE, payload=payload)
    for recipient in suppressed:
        if policy.recipient_enabled(recipient.get("type")):
            deliveries.add_user(
                recipient,
                status=STATUS_SKIPPED,
                suppressed_by=SUPPRESSED_BY_REVIEW_GROUP,
            )
    success_count, failed = _send_to_individuals(
        recipients_by_platform,
        content=message_text,
        title=label,
        delivery=delivery_mode,
        deliveries=deliveries,
    )
    group_success = 0
    if groups:
        review_chat_ids = {str(g.get("chat_id") or "") for g in review_groups}

        def report_group(group: Dict[str, Any], error: Optional[str]) -> None:
            role = "review_group" if str(group.get("chat_id") or "") in review_chat_ids else "brief_group"
            deliveries.add_group(
                group,
                role=role,
                status=STATUS_FAILED if error else STATUS_SENT,
                error=error,
            )

        group_success = _send_markdown_to_groups(
            platform_notification_service,
            groups,
            message_text,
            title=label,
            delivery=delivery_mode,
            on_result=report_group,
        )
    success_count += group_success
    deliveries.save(db_session)
    if cutover == CUTOVER_SHADOW:
        _run_shadow(db_session, deliveries, visit_record, payload.get("opportunity_id"))

    individual_count = sum(len(items) for items in recipients_by_platform.values())
    return {
        "success": success_count > 0,
        "type": PUSH_TYPE,
        "record_id": normalized_record_id,
        "opportunity_id": (opportunity_id or "").strip() or None,
        "report_id": (report_id or "").strip() or None,
        "recipients_count": individual_count,
        "groups_count": len(groups),
        "success_count": success_count,
        "failed_recipients": failed,
    }


def _legacy_presentation(_role: Any) -> str:
    return "markdown"


def _run_shadow(
    db_session: Session,
    deliveries: DeliveryBatch,
    visit_record: Dict[str, Any],
    opportunity_id: Optional[str] = None,
) -> None:
    run_shadow(
        db_session,
        deliveries,
        visit_record,
        legacy_presentation=_legacy_presentation,
        opportunity_id=opportunity_id,
    )


def _resolve_or_none(db_session: Session, visit_record: Dict[str, Any], payload: Dict[str, Any]):
    """流水线解析失败时退回现行路径，与公司类场景一致；不因策略问题整次推送失败。"""
    try:
        with savepoint(db_session):
            policy = load_active_policy(db_session, PUSH_TYPE)
            subject = build_visit_subject(
                db_session, payload["record_id"], visit_record, opportunity_id=payload.get("opportunity_id")
            )
            return policy, resolve_visit_audience(db_session, policy, subject)
    except Exception as exc:
        logger.error(
            "%s pipeline resolve failed, fall back to legacy record_id=%s: %s",
            PUSH_TYPE,
            payload.get("record_id"),
            exc,
            exc_info=True,
        )
        return None


def _push_via_pipeline(
    db_session: Session,
    *,
    policy,
    result,
    trigger_key: str,
    payload: Dict[str, Any],
) -> Dict[str, Any]:
    record_id = payload["record_id"]
    deliveries = DeliveryBatch(
        scene=PUSH_TYPE,
        entity_type=ENTITY_VISIT,
        entity_id=record_id,
        trigger_key=trigger_key,
        policy_version=policy.version,
        audience_id=policy.audience_id,
        audience_version=policy.audience_version,
    )
    add_suppressed(deliveries, result)
    if not result.users and not result.groups:
        deliveries.save(db_session)
        return _empty_result(
            record_id=record_id,
            message="No recipients found",
            opportunity_id=payload.get("opportunity_id"),
            report_id=payload.get("report_id"),
        )

    save_batch_payload(db_session, batch_id=deliveries.batch_id, scene=PUSH_TYPE, payload=payload)
    recipients_by_platform = result.users_by_platform()
    success_count, failed = _send_to_individuals(
        recipients_by_platform,
        content=payload["content"],
        title=payload.get("title"),
        delivery=payload.get("delivery") or "card",
        deliveries=deliveries,
    )
    if result.groups:

        def report_group(group: Dict[str, Any], error: Optional[str]) -> None:
            deliveries.add_group(
                group,
                role=str(group.get("role") or "brief_group"),
                status=STATUS_FAILED if error else STATUS_SENT,
                error=error,
            )

        success_count += _send_markdown_to_groups(
            platform_notification_service,
            result.groups,
            payload["content"],
            title=payload.get("title"),
            delivery=payload.get("delivery") or "card",
            on_result=report_group,
        )
    deliveries.save(db_session)
    return {
        "success": success_count > 0,
        "type": PUSH_TYPE,
        "record_id": record_id,
        "opportunity_id": payload.get("opportunity_id"),
        "report_id": payload.get("report_id"),
        "recipients_count": len(result.users),
        "groups_count": len(result.groups),
        "success_count": success_count,
        "failed_recipients": failed,
        "policy_version": policy.version,
    }


def resend_batch(
    db_session: Session,
    *,
    batch: Dict[str, Any],
    payload: Dict[str, Any],
    recipients: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """批次重推：用原批次保存的内容重发给给定的个人，记入同一批次。"""
    content = str(payload.get("content") or "").strip()
    if not content:
        raise ValueError("payload has no content")
    deliveries = DeliveryBatch(
        scene=PUSH_TYPE,
        entity_type=batch["entity_type"],
        entity_id=batch["entity_id"],
        trigger_key=batch["trigger_key"],
        variant=batch.get("variant") or "",
        policy_version=batch.get("policy_version"),
        audience_id=batch.get("audience_id"),
        audience_version=batch.get("audience_version"),
    )
    by_platform: Dict[str, List[Dict[str, Any]]] = {}
    for recipient in recipients:
        by_platform.setdefault(str(recipient.get("platform") or ""), []).append(recipient)
    success_count, failed = _send_to_individuals(
        by_platform,
        content=content,
        title=payload.get("title"),
        delivery=payload.get("delivery") or "card",
        deliveries=deliveries,
    )
    deliveries.save(db_session)
    return {"success_count": success_count, "failed_recipients": failed}


def _merge_groups(*group_lists: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    merged: List[Dict[str, Any]] = []
    seen = set()
    for groups in group_lists:
        for group in groups or []:
            key = (str(group.get("platform") or ""), str(group.get("chat_id") or ""))
            if not key[0] or not key[1] or key in seen:
                continue
            seen.add(key)
            merged.append(group)
    return merged


def _trigger_key(report_id: Optional[str]) -> str:
    rid = (report_id or "").strip()
    return f"report:{rid}" if rid else f"req:{uuid4().hex}"


def _send_to_individuals(
    recipients_by_platform: Dict[str, List[Dict[str, Any]]],
    *,
    content: str,
    title: Optional[str],
    delivery: str,
    deliveries: Optional[DeliveryBatch] = None,
) -> Tuple[int, List[Dict[str, Any]]]:
    success_count = 0
    failed: List[Dict[str, Any]] = []
    tokens: Dict[str, str] = {}
    for platform, recipients in recipients_by_platform.items():
        for recipient in recipients:
            open_id = str(recipient.get("open_id") or "").strip()
            if not open_id:
                failed.append(
                    {
                        "name": recipient.get("name"),
                        "type": recipient.get("type"),
                        "platform": platform,
                        "message": "missing open_id",
                    }
                )
                if deliveries is not None:
                    deliveries.add_user(
                        recipient,
                        status=STATUS_FAILED,
                        platform=platform,
                        error="missing open_id",
                        retryable=False,
                    )
                continue
            try:
                _deliver_markdown(
                    platform=str(platform),
                    open_id=open_id,
                    content=content,
                    title=title,
                    delivery=delivery,
                    receive_id_type=str(recipient.get("receive_id_type") or "open_id"),
                    tokens=tokens,
                )
            except Exception as exc:
                logger.warning(
                    "visit opportunity review push failed platform=%s open_id=%s: %s",
                    platform,
                    open_id,
                    exc,
                    exc_info=True,
                )
                failed.append(
                    {
                        "open_id": open_id,
                        "name": recipient.get("name"),
                        "type": recipient.get("type"),
                        "platform": platform,
                        "message": str(exc),
                    }
                )
                if deliveries is not None:
                    deliveries.add_user(
                        recipient,
                        status=STATUS_FAILED,
                        platform=platform,
                        error=exc,
                        retryable=True,
                    )
                continue
            success_count += 1
            if deliveries is not None:
                deliveries.add_user(recipient, status=STATUS_SENT, platform=platform)
    return success_count, failed


def _deliver_markdown(
    *,
    platform: str,
    open_id: str,
    content: str,
    title: Optional[str],
    delivery: str,
    receive_id_type: str,
    tokens: Dict[str, str],
) -> None:
    service = platform_notification_service
    if platform == PLATFORM_WECOM and not _wecom_configured():
        raise RuntimeError("wecom push is not configured")
    if platform not in tokens:
        tokens[platform] = service._get_tenant_access_token(platform)
    token = tokens[platform]
    if platform in (PLATFORM_FEISHU, PLATFORM_LARK) and delivery == "post":
        payload = service.build_feishu_post_markdown(content, title=title)
        msg_type = "post"
    elif platform in (PLATFORM_FEISHU, PLATFORM_LARK):
        payload = service.build_feishu_markdown_card(content, title=title)
        msg_type = "interactive"
    elif platform == PLATFORM_WECOM:
        from app.platforms.wecom.text_notice import build_link_notice_from_markdown

        payload = build_link_notice_from_markdown(
            content,
            title=title or "",
            desc=(title or "商机评估")[:16],
            task_prefix="vor",
        )
        msg_type = "template_card"
    elif platform == PLATFORM_DINGTALK:
        payload = content
        msg_type = "text"
    else:
        raise RuntimeError(f"unsupported platform: {platform}")
    service._send_message(
        open_id,
        token,
        payload,
        platform,
        receive_id_type=receive_id_type,
        msg_type=msg_type,
        platform_tokens=tokens,
    )


def _wecom_configured() -> bool:
    from app.platforms.wecom.push_client import wecom_push_client

    return wecom_push_client.is_configured()


def _empty_result(
    *,
    record_id: str,
    message: str,
    opportunity_id: Optional[str],
    report_id: Optional[str],
) -> Dict[str, Any]:
    return {
        "success": False,
        "type": PUSH_TYPE,
        "record_id": record_id,
        "opportunity_id": (opportunity_id or "").strip() or None,
        "report_id": (report_id or "").strip() or None,
        "message": message,
        "recipients_count": 0,
        "groups_count": 0,
        "success_count": 0,
        "failed_recipients": [],
    }
