import logging
from datetime import date, datetime
from typing import Any, Callable, Dict, List, Literal, Optional, Set
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from sqlmodel import select

from app.api.deps import CurrentUserDep, SessionDep
from app.api.routes.notification_schemas import (
    CompanyTodayHighlightsPushRequest,
    DailyNoFollowupReminderPushRequest,
    DailyVisitReportPushRequest,
    DepartmentTodayHighlightsPushRequest,
    NotificationAudienceCreateRequest,
    NotificationAudienceVersionCreateRequest,
    NotificationCcRuleCreateRequest,
    NotificationCcRuleUpdateRequest,
    NotificationCutoverUpdateRequest,
    NotificationForkAudienceRequest,
    NotificationGroupBindingCreateRequest,
    NotificationGroupBindingUpdateRequest,
    NotificationPolicyPreviewRequest,
    NotificationPolicyVersionCreateRequest,
    NotificationPreferenceUpdateRequest,
    NotificationVersionActivateRequest,
    PlatformNotificationPushRequest,
    PushNotificationRequest,
    ReviewSessionPushRequest,
    LeaderMeetingReviewCardPushRequest,
    LeaderMeetingReviewCxoCardPushRequest,
    SalesTaskCreatedPushRequest,
    VisitOpportunityReviewPushRequest,
    SalesTodayHighlightsPushRequest,
    VisitRecordCardPushRequest,
    VisitRecordCommentPushRequest,
    WeeklyFollowupCommentPushRequest,
    WeeklyVisitReportPushRequest,
)
from app.core.config import settings
from app.repositories.user_profile import user_profile_repo
from app.utils.date_utils import beijing_today_date
from app.crm.save_engine import (
    _crm_visit_record_row_to_push_dict,
    push_visit_record_message,
    report_visit_record_billing,
)
from app.models.crm_review import CRMReviewAttendee
from app.models.crm_sales_visit_records import CRMSalesVisitRecord
from app.repositories.document_content import DocumentContentRepo
from app.services.visit_record_card_push_status import (
    VisitRecordCardPushStatus,
    get_visit_record_card_push_delivery,
    get_visit_record_card_push_status,
    should_skip_duplicate_card_push_callback,
    update_visit_record_card_push_delivery,
)
from app.services.visit_task_eval import tasks_to_card_payload

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/notification"
)

_SCENES_VIEW = "notification:scenes:view"
_SCENES_PREVIEW = "notification:scenes:preview"
_DELIVERIES_VIEW = "notification:deliveries:view"
_DELIVERIES_RETRY = "notification:deliveries:retry"
_POLICY_EDIT = "notification:policy:edit"


def _doc(summary: str, permission: Optional[str], errors: Optional[Dict[int, str]] = None, **extra: Any) -> Dict[str, Any]:
    """管理接口的 OpenAPI 摘要、所需功能权限（x-permission）和错误码；改动要同步 docs/notification-admin-api。"""
    codes = dict(errors or {})
    if permission:
        codes.setdefault(403, f"缺少功能权限 {permission}")
    doc: Dict[str, Any] = {
        "summary": summary,
        "responses": {code: {"description": text} for code, text in sorted(codes.items())},
        **extra,
    }
    if permission:
        doc["openapi_extra"] = {"x-permission": permission}
    return doc

# ---------- 团队 review 流程事件类型（与 CRMReviewSession.stage 一致）----------
# stage 与 CRMReviewSession.stage 一致。接收人由 CRMReviewAttendee 框定。
# initial_edit → 该 session 全员推送（开启第一轮数据修改窗口期）；lead_review → 该 session 中 is_leader=True 推送（查看报告，开启第二轮数据修改窗口期：review_phase=edit）
EVENT_REVIEW_INITIAL_EDIT = "initial_edit"    # 全员
EVENT_REVIEW_LEAD_REVIEW = "lead_review"      # 团队 leader

REVIEW_STAGE_CONFIG: Dict[str, Dict[str, str]] = {
    EVENT_REVIEW_INITIAL_EDIT: {
        "recipient_scope": "all",
    },
    EVENT_REVIEW_LEAD_REVIEW: {
        "recipient_scope": "leader_only",
    },
}


def _normalize_recipient_user_ids(user_ids: Optional[List[str]]) -> List[str]:
    """去空、去重并保持原顺序。"""
    raw_ids: List[str] = []
    if user_ids:
        raw_ids.extend([str(x) for x in user_ids if x is not None])

    result: List[str] = []
    seen: set[str] = set()
    for rid in raw_ids:
        rid = str(rid or "").strip()
        if not rid or rid in seen:
            continue
        seen.add(rid)
        result.append(rid)
    return result


def _resolve_review_recipients_by_stage(
    db_session: SessionDep,
    session_id: str,
    stage: str,
) -> List[str]:
    """
    根据 stage、session_id 确定接收人。
    接收人来自 CRMReviewAttendee：initial_edit 全员；lead_review 仅 is_leader=True。
    """
    cfg = REVIEW_STAGE_CONFIG.get(stage)
    if not cfg:
        raise HTTPException(status_code=422, detail=f"unsupported review stage: {stage}")

    # 接收人由 CRMReviewAttendee 框定：按 stage 取全员或仅 leader
    is_leader_only = cfg.get("recipient_scope") == "leader_only"
    stmt = select(CRMReviewAttendee.user_id).where(CRMReviewAttendee.session_id == session_id)
    if is_leader_only:
        stmt = stmt.where(CRMReviewAttendee.is_leader == True)  # noqa: E712
    rows = db_session.exec(stmt).all()
    recipient_ids = list({str(uid) for uid in rows if uid})

    if not recipient_ids:
        raise HTTPException(
            status_code=422,
            detail=(
                f"No recipients in CRMReviewAttendee for session_id={session_id}"
                + (" (is_leader=True)" if is_leader_only else " (全员)")
            ),
        )
    return recipient_ids


def _build_review_session_jump_url(session_id: str) -> str:
    base_url = (getattr(settings, "REVIEW_REPORT_HOST", None) or "").strip().rstrip("/")
    if not base_url:
        raise HTTPException(
            status_code=500,
            detail="REVIEW_REPORT_HOST not configured; cannot resolve review page URL",
        )
    return f"{base_url}{getattr(settings, 'REVIEW_SESSION_PAGE_URL', '')}?sessionId={session_id}"


def _append_query_params(url: str, **params: str) -> str:
    """Append/override query params in URL."""
    if not url:
        return ""
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query.update({k: v for k, v in params.items() if v is not None})
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def _build_comment_notification_message(
    *,
    author_name: Optional[str],
    title: str,
    label: str,
    link_text: Optional[str],
    jump_url: Optional[str],
    content: Optional[str],
) -> str:
    """评论类文本消息：{author}{title}\\n[{link_text}]({jump_url})\\n{label}：{content}"""
    author = (author_name or "").strip() or "有人"
    link_display = (link_text or "").strip() or "查看详情"
    url = (jump_url or "").strip()
    link_line = f"[{link_display}]({url})" if url else ((link_text or "").strip() or "")
    content_preview = (content or "").strip()
    if len(content_preview) > 200:
        content_preview = content_preview[:197] + "..."
    content_preview = content_preview or "--"

    message_text = f"{author}{title}\n"
    if link_line:
        message_text += f"{link_line}\n"
    message_text += f"{label}：{content_preview}\n"
    return message_text


def _build_sales_task_created_message(payload: SalesTaskCreatedPushRequest) -> str:
    """
    销售任务创建推送文案：
    {创建人}在 {创建时间} 帮你创建了{N}个任务：
    【{客户/商机}】   （link_text，可选）
    [{任务详情}]({jump_url})
    """
    creator = (payload.author_name or "").strip() or "有人"
    created_at = (payload.created_at or "").strip() or "--"
    task_count = payload.task_count

    link_text = (payload.link_text or "").strip()
    content = (payload.content or "").strip() or "--"

    jump_url = (payload.jump_url or "").strip()
    if not jump_url:
        from app.utils.push_page_urls import build_task_detail_page_url

        jump_url = build_task_detail_page_url(payload.task_id.strip())

    lines: List[str] = [f"{creator}在{created_at}帮你创建了{task_count}个任务："]
    if link_text:
        lines.append(f"【{link_text}】")
    content_line = f"[{content}]({jump_url})" if jump_url else content
    lines.append(content_line)

    return "\n".join(lines) + "\n"


def _resolve_visit_record_card_tasks(
    visit_tasks: Optional[List[Dict[str, Any]]],
) -> tuple[List[Dict[str, Any]], int]:
    """由 Aldebaran 传入的 visit_tasks 归一化任务列表，task_count 为列表长度。"""
    eval_result = tasks_to_card_payload(visit_tasks or [])
    return eval_result.tasks, eval_result.task_count


def _load_document_content_for_visit_record_card(
    db_session: SessionDep,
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


def _handle_visit_record_card_push(
    db_session: SessionDep,
    payload: VisitRecordCardPushRequest,
) -> Dict[str, Any]:
    record_id = payload.record_id.strip()
    if not record_id:
        raise HTTPException(status_code=422, detail="visit_record_card requires record_id")

    row = db_session.exec(
        select(CRMSalesVisitRecord).where(CRMSalesVisitRecord.record_id == record_id)
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail=f"visit record not found: {record_id}")

    current_status = get_visit_record_card_push_status(db_session, record_id)
    is_revised = bool(getattr(payload, "is_revised", False))
    revision_seq = getattr(payload, "revision_seq", None)
    if should_skip_duplicate_card_push_callback(current_status) and not is_revised:
        logger.info(
            "Visit record card already fully delivered, skip duplicate callback, record_id=%s status=%s",
            record_id,
            current_status,
        )
        return {
            "success": True,
            "record_id": record_id,
            "skipped": True,
            "task_count": 0,
            "recipients_count": 0,
            "success_count": 0,
            "failed_recipients": [],
        }

    retry_failed_recipients = None
    card_push_total_recipients = None
    if (
        not is_revised
        and current_status == VisitRecordCardPushStatus.PARTIAL_PUSHED
    ):
        _, stored_failed, stored_total = get_visit_record_card_push_delivery(
            db_session, record_id
        )
        if stored_failed:
            retry_failed_recipients = stored_failed
            card_push_total_recipients = stored_total
            logger.info(
                "Retry visit record card push for failed recipients only, record_id=%s count=%s",
                record_id,
                len(stored_failed),
            )

    if is_revised and revision_seq is None:
        revision_seq = int(getattr(row, "revision_count", 0) or 0) or None

    visit_type = (row.visit_type or "form").strip() or "form"
    meeting_notes: Optional[str] = None
    risk_info: Optional[str] = None
    if visit_type == "link":
        meeting_notes, risk_info = _load_document_content_for_visit_record_card(
            db_session, record_id
        )

    tasks, task_count = _resolve_visit_record_card_tasks(payload.visit_tasks)
    sales_visit_record = _crm_visit_record_row_to_push_dict(row)
    if not retry_failed_recipients:
        _save_visit_record_card_payload(
            db_session,
            record_id=record_id,
            revision_seq=revision_seq if is_revised else getattr(row, "revision_count", None),
            payload={
                "visit_tasks": payload.visit_tasks or [],
                "is_revised": is_revised,
                "revision_seq": revision_seq if is_revised else None,
            },
        )

    push_result = push_visit_record_message(
        record_id=record_id,
        sales_visit_record=sales_visit_record,
        visit_type=visit_type,
        db_session=db_session,
        meeting_notes=meeting_notes,
        risk_info=risk_info,
        saved_time=row.last_modified_time,
        tasks=tasks,
        task_count=task_count,
        is_revised=is_revised,
        retry_failed_recipients=retry_failed_recipients,
        card_push_total_recipients=card_push_total_recipients,
        revision_seq=revision_seq if is_revised else None,
    )

    push_status = push_result["card_push_status"]
    push_ok = push_status != VisitRecordCardPushStatus.FAILED
    update_visit_record_card_push_delivery(
        db_session,
        record_id,
        push_status,
        failed_recipients=push_result.get("failed_recipients"),
        total_recipients=push_result.get("recipients_count"),
        commit=True,
    )
    if is_revised and revision_seq is not None:
        from app.repositories.visit_record_revisions import visit_record_revisions_repo

        visit_record_revisions_repo.update_card_push_status(
            db_session,
            record_id=record_id,
            revision_seq=int(revision_seq),
            card_push_status=push_status,
            commit=True,
        )

    operator_user_id = str(row.recorder_id) if row.recorder_id else None
    if (
        push_status in {
            VisitRecordCardPushStatus.PUSHED,
            VisitRecordCardPushStatus.PARTIAL_PUSHED,
        }
        and operator_user_id
        and not retry_failed_recipients
    ):
        try:
            report_visit_record_billing(UUID(str(operator_user_id)), record_id)
        except Exception as exc:
            logger.error(
                "Visit record billing after card push failed, record_id=%s: %s",
                record_id,
                exc,
                exc_info=True,
            )

    return {
        "success": push_ok,
        "record_id": record_id,
        "card_push_status": push_status,
        "task_count": task_count,
        "recipients_count": push_result.get("recipients_count", 0),
        "success_count": push_result.get("success_count", 0),
        "failed_recipients": push_result.get("failed_recipients", []),
        "is_retry": bool(retry_failed_recipients),
    }


def _visit_card_batch_id(record_id: str, revision_seq: Optional[int]) -> str:
    from app.services.notification_deliveries import ENTITY_VISIT, compute_batch_id, visit_trigger_key
    from app.services.notification_scene_catalog import SCENE_VISIT_RECORD, VARIANT_VISIT_CARD

    return compute_batch_id(
        SCENE_VISIT_RECORD, VARIANT_VISIT_CARD, ENTITY_VISIT, record_id, visit_trigger_key(revision_seq)
    )


def _save_visit_record_card_payload(
    db_session: SessionDep,
    *,
    record_id: str,
    revision_seq: Optional[int],
    payload: Dict[str, Any],
) -> None:
    from app.services.notification_deliveries import save_batch_payload
    from app.services.notification_scene_catalog import SCENE_VISIT_RECORD

    save_batch_payload(
        db_session,
        batch_id=_visit_card_batch_id(record_id, revision_seq),
        scene=SCENE_VISIT_RECORD,
        payload=payload,
    )


def _revision_from_trigger_key(trigger_key: str) -> Optional[int]:
    prefix, _, value = (trigger_key or "").partition(":")
    if prefix != "rev":
        return None
    try:
        return int(value)
    except ValueError:
        return None


def resend_visit_record_card_batch(
    db_session: SessionDep,
    *,
    batch: Dict[str, Any],
    payload: Dict[str, Any],
    recipients: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """批次重推拜访卡片：任务与修订信息取自批次载荷，只发给给定的个人，不计费。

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
    tasks, task_count = _resolve_visit_record_card_tasks(payload.get("visit_tasks"))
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
        tasks=tasks,
        task_count=task_count,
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


def _resolve_daily_no_followup_check_date(check_date: Optional[str]) -> date:
    """解析检查日期，默认北京时间当天。"""
    raw = (check_date or "").strip()
    if not raw:
        return beijing_today_date()
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail="daily_no_followup_reminder check_date must be YYYY-MM-DD",
        ) from exc


def _build_daily_no_followup_reminder_jump_url() -> str:
    host = (settings.REVIEW_REPORT_HOST or "").strip().rstrip("/")
    path = (settings.CRM_VISIT_FOLLOWUP_ENTRY_PAGE_URL or "").strip()
    if not host or not path:
        return ""
    if not path.startswith("/"):
        path = f"/{path}"
    return f"{host}{path}"


def _build_daily_no_followup_reminder_message(jump_url: str) -> str:
    link_line = f"[立即录入跟进]({jump_url})" if jump_url else "立即录入跟进"
    return (
        "今天还没有客户跟进或任务进展\n"
        "如果今日已完成客户沟通，建议及时补充跟进记录，系统会自动识别任务进展并更新状态\n"
        f"{link_line}\n"
    )


def _resolve_daily_no_followup_reminder_recipients(
    db_session: SessionDep,
    recipient_user_ids: Optional[List[str]],
) -> List[str]:
    sales_profiles = user_profile_repo.get_active_sales_users_with_oauth(db_session)
    sales_user_ids = {str(p.user_id) for p in sales_profiles if p.user_id}

    explicit = _normalize_recipient_user_ids(recipient_user_ids)
    if explicit:
        return [uid for uid in explicit if uid in sales_user_ids]
    return sorted(sales_user_ids)


def _recorder_ids_with_visit_on_date(
    db_session: SessionDep,
    check_date: date,
    candidate_user_ids: List[str],
) -> Set[str]:
    """返回在 check_date 当天已有拜访记录（visit_communication_date）的销售 user_id 集合。"""
    if not candidate_user_ids:
        return set()

    recorder_uuids: List[UUID] = []
    for uid in candidate_user_ids:
        try:
            recorder_uuids.append(UUID(str(uid)))
        except Exception:
            continue
    if not recorder_uuids:
        return set()

    rows = db_session.exec(
        select(CRMSalesVisitRecord.recorder_id).where(
            CRMSalesVisitRecord.visit_communication_date == check_date,
            CRMSalesVisitRecord.recorder_id.in_(recorder_uuids),
        )
    ).all()
    return {str(rid) for rid in rows if rid}


def _handle_daily_no_followup_reminder_push(
    db_session: SessionDep,
    payload: DailyNoFollowupReminderPushRequest,
) -> Dict[str, Any]:
    from app.services.platform_notification_service import platform_notification_service

    check_date = _resolve_daily_no_followup_check_date(payload.check_date)
    candidate_ids = _resolve_daily_no_followup_reminder_recipients(
        db_session, payload.recipient_user_ids
    )
    if not candidate_ids:
        raise HTTPException(
            status_code=422,
            detail="daily_no_followup_reminder requires recipient_user_ids or active sales users (role=sales)",
        )

    with_records = _recorder_ids_with_visit_on_date(db_session, check_date, candidate_ids)
    recipient_ids = [uid for uid in candidate_ids if uid not in with_records]
    skipped_with_records = [uid for uid in candidate_ids if uid in with_records]

    if not recipient_ids:
        return {
            "success": True,
            "check_date": check_date.isoformat(),
            "recipients_count": 0,
            "success_count": 0,
            "skipped_with_records_count": len(skipped_with_records),
            "failed_recipients": [],
        }

    message_text = _build_daily_no_followup_reminder_message(
        _build_daily_no_followup_reminder_jump_url()
    )
    send_fn = platform_notification_service.send_daily_no_followup_reminder_notification

    batch_result = _dispatch_text_notification_batch(
        db_session,
        recipient_ids=recipient_ids,
        message_text=message_text,
        send_fn=send_fn,
    )

    return {
        "success": batch_result["success"],
        "check_date": check_date.isoformat(),
        "recipients_count": batch_result["recipients_count"],
        "success_count": batch_result["success_count"],
        "skipped_with_records_count": len(skipped_with_records),
        "failed_recipients": batch_result["failed_recipients"],
    }


def _build_review_session_message(stage: str, session_id: str) -> str:
    """按 stage 生成 review_session 消息模板。"""
    jump_url = _build_review_session_jump_url(session_id)
    jump_url_initial = _append_query_params(jump_url, agent="evaluate")
    jump_url_lead = _append_query_params(jump_url, agent="insight")
    link_initial = f"[点击查看并更新]({jump_url_initial})" if jump_url_initial else "点击查看并更新"
    link_lead = f"[点击查看完整报告]({jump_url_lead})" if jump_url_lead else "点击查看完整报告"

    if stage == EVENT_REVIEW_INITIAL_EDIT:
        return (
            "<b>本周个人经营决策分析报告已更新</b>\n"
            "你的本周业务进展与商机分析已经生成，请尽快完成以下更新：\n"
            "- 核对并更新当前商机阶段\n"
            "- 补充或修正预计签约时间\n"
            "- 完善下一步推进计划\n"
            f"{link_initial}\n"
            "本次更新将直接影响本周团队经营决策分析的预测结果与讨论内容，请优先完成。"
        )

    return (
        "<b>本周团队经营决策分析已准备完成</b>\n"
        "请提前查看，为会议做好决策准备：\n"
        f"{link_lead}\n"
        "建议在会议前完成浏览和信息补充，便于现场快速决策与推进。"
    )


def _dispatch_text_notification_batch(
    db_session: SessionDep,
    *,
    recipient_ids: List[str],
    message_text: str,
    send_fn: Callable[..., Dict[str, Any]],
) -> Dict[str, Any]:
    success_count = 0
    failed: List[dict] = []
    for rid in recipient_ids:
        try:
            r = send_fn(db_session, recipient_user_id=rid, message_text=message_text)
        except Exception as exc:
            logger.warning(
                "Text notification failed for recipient=%s: %s",
                rid,
                exc,
                exc_info=True,
            )
            failed.append({"recipient_user_id": rid, "message": str(exc)})
            continue
        if r.get("success"):
            success_count += 1
        else:
            failed.append({"recipient_user_id": rid, "message": r.get("message")})
    return {
        "success": success_count > 0,
        "recipients_count": len(recipient_ids),
        "success_count": success_count,
        "failed_recipients": failed,
    }


def _handle_review_session_push(
    db_session: SessionDep,
    payload: ReviewSessionPushRequest,
) -> Dict[str, Any]:
    from app.services.platform_notification_service import platform_notification_service

    stage = payload.context.stage.strip()
    session_id = payload.context.session_id.strip()
    if not stage:
        raise HTTPException(status_code=422, detail="review_session requires context.stage")
    if not session_id:
        raise HTTPException(status_code=422, detail="review_session requires context.session_id")

    if stage not in REVIEW_STAGE_CONFIG:
        logger.info("Review job: stage=%s does not trigger notification", stage)
        return {
            "success": False,
            "recipients_count": 0,
            "success_count": 0,
            "failed_recipients": [],
        }

    recipient_ids = _normalize_recipient_user_ids(
        _resolve_review_recipients_by_stage(db_session, session_id, stage)
    )
    if not recipient_ids:
        raise HTTPException(status_code=422, detail="no review session recipients resolved")

    message_text = _build_review_session_message(stage, session_id)
    if not settings.CRM_REVIEW_SESSION_NOTIFICATION_ENABLED:
        logger.info(
            "Review notification recorded only: stage=%s session_id=%s recipients=%s message=%s",
            stage,
            session_id,
            recipient_ids,
            message_text,
        )
        return {
            "success": True,
            "recorded_only": True,
            "recipients_count": len(recipient_ids),
            "success_count": 0,
            "failed_recipients": [],
        }

    return _dispatch_text_notification_batch(
        db_session,
        recipient_ids=recipient_ids,
        message_text=message_text,
        send_fn=platform_notification_service.send_review_session_notification,
    )


def _handle_weekly_followup_comment_push(
    db_session: SessionDep,
    payload: WeeklyFollowupCommentPushRequest,
) -> Dict[str, Any]:
    from app.services.platform_notification_service import platform_notification_service

    recipient_ids = _normalize_recipient_user_ids(payload.recipient_user_ids)
    if not recipient_ids:
        raise HTTPException(status_code=422, detail="recipient_user_ids is required")
    message_text = _build_comment_notification_message(
        author_name=payload.author_name,
        title="评论了你的周跟进总结",
        label="评论",
        link_text=payload.link_text,
        jump_url=payload.jump_url,
        content=payload.content,
    )
    return _dispatch_text_notification_batch(
        db_session,
        recipient_ids=recipient_ids,
        message_text=message_text,
        send_fn=platform_notification_service.send_weekly_followup_comment_notification,
    )


def _handle_visit_record_comment_push(
    db_session: SessionDep,
    payload: VisitRecordCommentPushRequest,
) -> Dict[str, Any]:
    from app.services.platform_notification_service import platform_notification_service

    recipient_ids = _normalize_recipient_user_ids(payload.recipient_user_ids)
    if not recipient_ids:
        raise HTTPException(status_code=422, detail="recipient_user_ids is required")
    message_text = _build_comment_notification_message(
        author_name=payload.author_name,
        title="评论了你的拜访记录",
        label="评论",
        link_text=payload.link_text,
        jump_url=payload.jump_url,
        content=payload.content,
    )
    return _dispatch_text_notification_batch(
        db_session,
        recipient_ids=recipient_ids,
        message_text=message_text,
        send_fn=platform_notification_service.send_visit_record_comment_notification,
    )


def _handle_sales_task_created_push(
    db_session: SessionDep,
    payload: SalesTaskCreatedPushRequest,
) -> Dict[str, Any]:
    from app.services.platform_notification_service import platform_notification_service

    recipient_ids = _normalize_recipient_user_ids(payload.recipient_user_ids)
    if not recipient_ids:
        raise HTTPException(status_code=422, detail="recipient_user_ids is required")
    return _dispatch_text_notification_batch(
        db_session,
        recipient_ids=recipient_ids,
        message_text=_build_sales_task_created_message(payload),
        send_fn=platform_notification_service.send_sales_task_created_notification,
    )


def _handle_platform_notification_push(
    db_session: SessionDep,
    payload: PlatformNotificationPushRequest,
) -> Dict[str, Any]:
    from app.services.platform_notification_service import platform_notification_service

    recipient_ids = _normalize_recipient_user_ids(payload.recipient_user_ids)
    if not recipient_ids:
        raise HTTPException(status_code=422, detail="recipient_user_ids is required")

    content = (payload.content or "").strip()
    if not content:
        raise HTTPException(status_code=422, detail="content is required")

    content_type = payload.content_type
    title = (payload.title or "").strip() or None
    delivery = payload.delivery

    success_count = 0
    failed: List[dict] = []
    for rid in recipient_ids:
        try:
            r = platform_notification_service.send_platform_notification(
                db_session,
                recipient_user_id=rid,
                content=content,
                content_type=content_type,
                title=title,
                delivery=delivery,
            )
        except Exception as exc:
            logger.warning(
                "Platform notification failed for recipient=%s: %s",
                rid,
                exc,
                exc_info=True,
            )
            failed.append({"recipient_user_id": rid, "message": str(exc)})
            continue
        if r.get("success"):
            success_count += 1
        else:
            failed.append({"recipient_user_id": rid, "message": r.get("message")})

    return {
        "success": success_count > 0,
        "content_type": content_type,
        "delivery": delivery,
        "recipients_count": len(recipient_ids),
        "success_count": success_count,
        "failed_recipients": failed,
    }


def _handle_company_today_highlights_push(
    db_session: SessionDep,
    payload: CompanyTodayHighlightsPushRequest,
) -> Dict[str, Any]:
    from app.services.company_today_highlights import handle_company_today_highlights

    try:
        return handle_company_today_highlights(
            db_session,
            report_date=payload.report_date,
            recipient_user_ids=payload.recipient_user_ids,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _handle_department_today_highlights_push(
    db_session: SessionDep,
    payload: DepartmentTodayHighlightsPushRequest,
) -> Dict[str, Any]:
    from app.services.department_today_highlights import handle_department_today_highlights

    try:
        return handle_department_today_highlights(
            db_session,
            report_date=payload.report_date,
            recipient_user_ids=payload.recipient_user_ids,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _handle_sales_today_highlights_push(
    db_session: SessionDep,
    payload: SalesTodayHighlightsPushRequest,
) -> Dict[str, Any]:
    from app.services.sales_today_highlights import handle_sales_today_highlights

    try:
        return handle_sales_today_highlights(
            db_session,
            report_date=payload.report_date,
            recipient_user_ids=payload.recipient_user_ids,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _handle_weekly_visit_report_push(
    db_session: SessionDep,
    payload: WeeklyVisitReportPushRequest,
) -> Dict[str, Any]:
    from app.services.report_ready_push import handle_report_ready

    try:
        return handle_report_ready(
            db_session,
            scene=payload.scene,
            variant=payload.variant,
            week_start=payload.week_start,
            week_end=payload.week_end,
            title=payload.title,
            department_id=payload.department_id,
            department_name=payload.department_name,
            delivery=payload.delivery,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _handle_daily_visit_report_push(
    db_session: SessionDep,
    payload: DailyVisitReportPushRequest,
) -> Dict[str, Any]:
    from app.services.daily_summary_push import handle_daily_summary

    try:
        return handle_daily_summary(
            db_session,
            scene=payload.scene,
            variant=payload.variant,
            report_date=payload.report_date,
            title=payload.title,
            department_id=payload.department_id,
            department_name=payload.department_name,
            delivery=payload.delivery,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _user_has_function_permission(user_id: UUID, permission: str) -> bool:
    from app.services.oauth_service import oauth_client

    result = oauth_client.check_function_permission(
        user_id=user_id,
        permission=permission,
    )
    return bool(result.get("function_allowed") or result.get("allowed"))


def _require_notification_scene_permission(user: CurrentUserDep, permission: str, detail: str) -> None:
    if not _user_has_function_permission(user.id, permission):
        raise HTTPException(status_code=403, detail=detail)


@router.get("/scenes", **_doc("推送场景列表", _SCENES_VIEW))
def list_notification_scenes(user: CurrentUserDep, db_session: SessionDep):
    from app.platforms.notification_types import PERM_NOTIFICATION_SCENES_VIEW
    from app.services.notification_registry import scenes_payload

    _require_notification_scene_permission(
        user, PERM_NOTIFICATION_SCENES_VIEW, "无推送场景查看权限"
    )
    return {"code": 0, "message": "ok", "data": scenes_payload(db_session)}


@router.get("/scenes/{scene}", **_doc("推送场景详情", _SCENES_VIEW, {404: "未知场景", 500: "场景读取失败"}))
def get_notification_scene(scene: str, user: CurrentUserDep, db_session: SessionDep):
    from app.platforms.notification_types import PERM_NOTIFICATION_SCENES_VIEW
    from app.services.notification_registry import scene_detail_payload

    _require_notification_scene_permission(
        user, PERM_NOTIFICATION_SCENES_VIEW, "无推送场景查看权限"
    )
    try:
        data = scene_detail_payload(scene, db_session)
    except Exception as exc:
        logger.exception("Failed to load notification scene %s", scene)
        raise HTTPException(status_code=500, detail="推送场景读取失败") from exc
    if data is None:
        raise HTTPException(status_code=404, detail=f"unknown scene: {scene}")
    return {"code": 0, "message": "ok", "data": data}


@router.get("/target-kinds", **_doc("受众目标类型目录", _SCENES_VIEW))
def list_notification_target_kinds(user: CurrentUserDep):
    from app.platforms.notification_types import PERM_NOTIFICATION_SCENES_VIEW
    from app.services.notification_registry import target_kinds_payload

    _require_notification_scene_permission(
        user, PERM_NOTIFICATION_SCENES_VIEW, "无推送场景查看权限"
    )
    return {"code": 0, "message": "ok", "data": target_kinds_payload()}


@router.get("/preview", **_doc("旧版接收人预览（已废弃，改用 POST /preview）", _SCENES_PREVIEW, {500: "预览失败"}, deprecated=True))
def preview_notification_recipients(
    user: CurrentUserDep,
    db_session: SessionDep,
    scene: str = Query(..., description="visit_record / company_weekly / department_daily 等"),
    variant: str = Query(
        default="",
        description="kpi_card / visit_card / recap_lite / visit_report / today_highlights / summary_md；空则取该 scene 的默认变体",
    ),
    department_id: Optional[str] = Query(default=None),
    department_name: Optional[str] = Query(default=None),
    record_id: Optional[str] = Query(default=None),
):
    from app.platforms.notification_types import PERM_NOTIFICATION_SCENES_PREVIEW
    from app.services.notification_preview import preview_notification

    _require_notification_scene_permission(
        user, PERM_NOTIFICATION_SCENES_PREVIEW, "无推送场景预览权限"
    )
    try:
        data = preview_notification(
            db_session,
            scene=scene,
            variant=variant,
            department_id=department_id,
            department_name=department_name,
            record_id=record_id,
        )
    except Exception as exc:
        logger.exception("Failed to preview notification recipients")
        raise HTTPException(status_code=500, detail="Failed to preview notification") from exc
    return {"code": 0, "message": "ok", "data": data}


def _require_known_scene(scene: str) -> None:
    from app.services.notification_registry import get_registration

    if get_registration(scene) is None:
        raise HTTPException(status_code=404, detail=f"unknown scene: {scene}")


@router.post("/preview", **_doc("按生效策略或草稿预览接收人", _SCENES_PREVIEW, {404: "未知场景、拜访记录或用户不存在", 422: "场景不支持预览、缺少上下文字段，或草稿校验失败（detail = {message, errors}）", 500: "预览失败"}))
def preview_notification_policy(
    payload: NotificationPolicyPreviewRequest,
    user: CurrentUserDep,
    db_session: SessionDep,
):
    """按生效策略（或草稿）解析受众，不发送。带草稿时附上与生效版本的差异。"""
    from app.platforms.notification_types import PERM_NOTIFICATION_SCENES_PREVIEW
    from app.services.notification_pipeline import (
        diff_destinations,
        load_visit_subject,
        preview_payload,
        resolve_visit_audience,
    )
    from app.services.notification_policy_store import (
        COMPANY_PIPELINE_SCENES,
        DEPARTMENT_PIPELINE_SCENES,
        PERSONAL_PIPELINE_SCENES,
        PREVIEW_SCENES,
        SOURCE_DRAFT,
        PolicyValidationError,
        build_policy,
        load_active_policy,
        validate_policy_body,
    )
    from app.services.notification_policy_versions import DIFF_LABELS

    _require_notification_scene_permission(
        user, PERM_NOTIFICATION_SCENES_PREVIEW, "无推送场景预览权限"
    )
    scene = payload.scene.strip()
    _require_known_scene(scene)
    if scene not in PREVIEW_SCENES:
        raise HTTPException(status_code=422, detail=f"scene not supported by pipeline preview yet: {scene}")
    company = scene in COMPANY_PIPELINE_SCENES
    record_id = (payload.context.record_id or "").strip()
    resolve_context = None
    if scene in DEPARTMENT_PIPELINE_SCENES:
        resolve_context = _department_preview_resolver(db_session, payload)
    elif scene in PERSONAL_PIPELINE_SCENES:
        resolve_context = _personal_preview_resolver(db_session, scene, payload)
    elif not company and not record_id:
        raise HTTPException(status_code=422, detail="context.record_id is required for this scene")

    draft_policy = None
    if payload.draft is not None:
        try:
            body = validate_policy_body(scene, payload.draft)
            draft_policy = build_policy(scene, body, source=SOURCE_DRAFT, version=None, db_session=db_session)
        except PolicyValidationError as exc:
            raise HTTPException(
                status_code=422,
                detail={"message": "invalid draft policy", "errors": exc.errors},
            ) from exc

    if company:
        return {
            "code": 0,
            "message": "ok",
            "data": _company_preview_data(db_session, scene, payload, draft_policy),
        }
    if resolve_context is not None:
        return {
            "code": 0,
            "message": "ok",
            "data": _context_preview_data(db_session, scene, draft_policy, resolve_context),
        }

    subject = load_visit_subject(db_session, record_id)
    if subject is None:
        raise HTTPException(status_code=404, detail=f"visit record not found: {record_id}")
    try:
        active = resolve_visit_audience(
            db_session, load_active_policy(db_session, scene), subject, variant=payload.variant
        )
        data = preview_payload(active)
        if draft_policy is not None:
            drafted = resolve_visit_audience(db_session, draft_policy, subject, variant=payload.variant)
            diff = diff_destinations(active.destinations(), drafted.destinations())
            data = {
                **preview_payload(drafted),
                "active": data,
                "diff": [{**d, "status": DIFF_LABELS.get(d["status"], d["status"])} for d in diff],
            }
    except Exception as exc:
        logger.exception("Failed to preview notification policy scene=%s record_id=%s", scene, record_id)
        raise HTTPException(status_code=500, detail="Failed to preview notification") from exc
    return {"code": 0, "message": "ok", "data": data}


def _company_preview_data(db_session, scene: str, payload, draft_policy) -> Dict[str, Any]:
    from app.services.notification_company import company_preview_payload, company_result
    from app.services.notification_pipeline import diff_destinations
    from app.services.notification_policy_store import load_active_policy
    from app.services.notification_policy_versions import DIFF_LABELS
    from app.services.notification_registry import REQUEST_LIST_NARROW_ONLY, get_registration

    reg = get_registration(scene)
    wanted = payload.context.recipient_user_ids if reg.request_list == REQUEST_LIST_NARROW_ONLY else None
    try:
        active = company_result(
            db_session, load_active_policy(db_session, scene), variant=payload.variant, request_user_ids=wanted
        )
        data = company_preview_payload(active)
        if draft_policy is not None:
            drafted = company_result(db_session, draft_policy, variant=payload.variant, request_user_ids=wanted)
            diff = diff_destinations(active.destinations(), drafted.destinations())
            data = {
                **company_preview_payload(drafted),
                "active": data,
                "diff": [{**d, "status": DIFF_LABELS.get(d["status"], d["status"])} for d in diff],
            }
    except Exception as exc:
        logger.exception("Failed to preview notification policy scene=%s", scene)
        raise HTTPException(status_code=500, detail="Failed to preview notification") from exc
    return data


def _department_preview_resolver(db_session, payload):
    """部门场景：按 context 里的部门（名称或 id）解析。查群与退订口径同 Markdown 路径。"""
    from app.services.notification_department import DepartmentSubject, department_result
    from app.services.report_markdown_dispatch import department_ids_for_opt_out, resolve_department

    dept_id, dept_name = resolve_department(
        db_session,
        department_id=(payload.context.department_id or "").strip() or None,
        department_name=(payload.context.department_name or "").strip() or None,
    )
    if not dept_name:
        raise HTTPException(status_code=422, detail="context.department_name or department_id is required")
    subject = DepartmentSubject(
        department_name=dept_name,
        group_department_id=dept_id or None,
        opt_out_department_ids=department_ids_for_opt_out(
            db_session, department_id=dept_id, department_name=dept_name
        ),
    )
    return lambda policy: department_result(db_session, policy, subject, variant=payload.variant)


def _personal_preview_resolver(db_session, scene: str, payload):
    """按人生成内容的场景：context.user_id 是内容主人，看他会不会收到。"""
    from uuid import UUID

    from app.repositories.user_profile import user_profile_repo
    from app.services.notification_personal import personal_result
    from app.services.notification_registry import ROLE_DEPARTMENT_LEADER, ROLE_SELF
    from app.services.notification_scene_catalog import SCENE_DEPARTMENT_HIGHLIGHTS
    from app.services.sales_today_highlights import _recipient_from_profile

    user_id = (payload.context.user_id or "").strip()
    if not user_id:
        raise HTTPException(status_code=422, detail="context.user_id is required for this scene")
    try:
        profile = user_profile_repo.get_by_user_id(db_session, UUID(user_id))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="context.user_id must be a UUID") from exc
    if profile is None:
        raise HTTPException(status_code=404, detail=f"user not found: {user_id}")
    owner = _recipient_from_profile(profile)
    leader = scene == SCENE_DEPARTMENT_HIGHLIGHTS
    return lambda policy: personal_result(
        db_session,
        policy,
        owner,
        variant=payload.variant,
        role=ROLE_DEPARTMENT_LEADER if leader else ROLE_SELF,
    )


def _context_preview_data(db_session, scene: str, draft_policy, resolve) -> Dict[str, Any]:
    from app.services.notification_company import company_preview_payload
    from app.services.notification_pipeline import diff_destinations
    from app.services.notification_policy_store import load_active_policy
    from app.services.notification_policy_versions import DIFF_LABELS

    try:
        active = resolve(load_active_policy(db_session, scene))
        data = company_preview_payload(active)
        if draft_policy is not None:
            drafted = resolve(draft_policy)
            diff = diff_destinations(active.destinations(), drafted.destinations())
            data = {
                **company_preview_payload(drafted),
                "active": data,
                "diff": [{**d, "status": DIFF_LABELS.get(d["status"], d["status"])} for d in diff],
            }
    except Exception as exc:
        logger.exception("Failed to preview notification policy scene=%s", scene)
        raise HTTPException(status_code=500, detail="Failed to preview notification") from exc
    return data


@router.get("/deliveries", **_doc("发送记录查询", _DELIVERIES_VIEW))
def list_notification_deliveries(
    user: CurrentUserDep,
    db_session: SessionDep,
    scene: Optional[str] = Query(default=None),
    entity_type: Optional[str] = Query(default=None),
    entity_id: Optional[str] = Query(default=None),
    user_id: Optional[str] = Query(default=None, description="个人目的地的 user_id（无 user_id 的为 open_id）"),
    batch_id: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None, description="sent / failed / skipped"),
    start: Optional[datetime] = Query(default=None, description="created_at 下限（含），UTC"),
    end: Optional[datetime] = Query(default=None, description="created_at 上限（不含），UTC"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
):
    from app.platforms.notification_types import PERM_NOTIFICATION_DELIVERIES_VIEW
    from app.services.notification_deliveries import query_deliveries

    _require_notification_scene_permission(
        user, PERM_NOTIFICATION_DELIVERIES_VIEW, "无推送发送记录查看权限"
    )
    data = query_deliveries(
        db_session,
        scene=scene,
        entity_type=entity_type,
        entity_id=entity_id,
        target_id=user_id,
        batch_id=batch_id,
        status=status,
        start=start,
        end=end,
        page=page,
        page_size=page_size,
    )
    return {"code": 0, "message": "ok", "data": data}


@router.get("/deliveries/batches/{batch_id}", **_doc("发送批次详情", _DELIVERIES_VIEW, {404: "批次不存在"}))
def get_notification_delivery_batch(batch_id: str, user: CurrentUserDep, db_session: SessionDep):
    from app.platforms.notification_types import PERM_NOTIFICATION_DELIVERIES_VIEW
    from app.services.notification_deliveries import batch_detail

    _require_notification_scene_permission(
        user, PERM_NOTIFICATION_DELIVERIES_VIEW, "无推送发送记录查看权限"
    )
    data = batch_detail(db_session, batch_id)
    if data is None:
        raise HTTPException(status_code=404, detail=f"batch not found: {batch_id}")
    return {"code": 0, "message": "ok", "data": data}


@router.post("/deliveries/batches/{batch_id}/retry", **_doc("重推批次中失败的个人", _DELIVERIES_RETRY, {404: "批次不存在", 409: "不能重推：detail = {reason: scene_not_supported | payload_missing, message}"}))
def retry_notification_delivery_batch(batch_id: str, user: CurrentUserDep, db_session: SessionDep):
    """只重推本批次可重试的失败个人，群不重推；不重新解析策略，不计费。"""
    from app.platforms.notification_types import PERM_NOTIFICATION_DELIVERIES_RETRY
    from app.services.notification_retry import BatchNotFound, RetryUnavailable, retry_batch

    _require_notification_scene_permission(
        user, PERM_NOTIFICATION_DELIVERIES_RETRY, "无推送补发权限"
    )
    try:
        data = retry_batch(db_session, batch_id)
    except BatchNotFound as exc:
        raise HTTPException(status_code=404, detail=f"batch not found: {batch_id}") from exc
    except RetryUnavailable as exc:
        raise HTTPException(status_code=409, detail={"reason": exc.reason, "message": str(exc)}) from exc
    logger.info(
        "Notification batch retry by user_id=%s batch_id=%s retried=%s",
        user.id,
        batch_id,
        data.get("retried"),
    )
    return {"code": 0, "message": "ok", "data": data}


@router.get("/scenes/{scene}/versions", **_doc("场景策略版本列表", _SCENES_VIEW, {404: "未知场景"}))
def list_notification_scene_versions(scene: str, user: CurrentUserDep, db_session: SessionDep):
    from app.platforms.notification_types import PERM_NOTIFICATION_SCENES_VIEW
    from app.services.notification_policy_store import list_policy_versions

    _require_notification_scene_permission(
        user, PERM_NOTIFICATION_SCENES_VIEW, "无推送场景查看权限"
    )
    _require_known_scene(scene)
    return {"code": 0, "message": "ok", "data": list_policy_versions(db_session, scene)}


@router.get("/scenes/{scene}/cutover", **_doc("场景切换模式", _SCENES_VIEW, {404: "未知场景"}))
def get_notification_scene_cutover(scene: str, user: CurrentUserDep, db_session: SessionDep):
    from app.platforms.notification_types import PERM_NOTIFICATION_SCENES_VIEW
    from app.services.notification_policy_store import cutover_payload

    _require_notification_scene_permission(
        user, PERM_NOTIFICATION_SCENES_VIEW, "无推送场景查看权限"
    )
    _require_known_scene(scene)
    return {"code": 0, "message": "ok", "data": cutover_payload(db_session, scene)}


@router.put("/scenes/{scene}/cutover", **_doc("设置场景切换模式（legacy / shadow / pipeline）", _POLICY_EDIT, {404: "未知场景", 422: "场景尚未接入流水线，或 mode 取值非法"}))
def update_notification_scene_cutover(
    scene: str,
    payload: NotificationCutoverUpdateRequest,
    user: CurrentUserDep,
    db_session: SessionDep,
):
    from app.platforms.notification_types import PERM_NOTIFICATION_POLICY_EDIT
    from app.services.notification_policy_store import PIPELINE_SCENES, cutover_payload, set_cutover_mode

    _require_notification_scene_permission(
        user, PERM_NOTIFICATION_POLICY_EDIT, "无推送策略编辑权限"
    )
    _require_known_scene(scene)
    if scene not in PIPELINE_SCENES:
        raise HTTPException(status_code=422, detail=f"scene not supported by pipeline yet: {scene}")
    set_cutover_mode(db_session, scene, payload.mode, updated_by=user.id, note=payload.note)
    logger.info("Notification cutover scene=%s mode=%s by user_id=%s", scene, payload.mode, user.id)
    return {"code": 0, "message": "ok", "data": cutover_payload(db_session, scene)}


def _policy_write_call(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    from app.services.notification_policy_versions import PolicyWriteError

    try:
        return fn(*args, **kwargs)
    except PolicyWriteError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


def _require_policy_edit(user: CurrentUserDep) -> None:
    from app.platforms.notification_types import PERM_NOTIFICATION_POLICY_EDIT

    _require_notification_scene_permission(user, PERM_NOTIFICATION_POLICY_EDIT, "无推送策略编辑权限")


def _require_scenes_view(user: CurrentUserDep) -> None:
    from app.platforms.notification_types import PERM_NOTIFICATION_SCENES_VIEW

    _require_notification_scene_permission(user, PERM_NOTIFICATION_SCENES_VIEW, "无推送场景查看权限")


@router.post("/scenes/{scene}/versions", **_doc("保存场景策略草稿版本", _POLICY_EDIT, {404: "未知场景", 409: "并发冲突：detail.reason 为 version_conflict（带 latest_version）", 422: "策略或受众校验失败：detail = {message, errors[{path, message, type}]}；或请求体校验失败"}))
def create_notification_scene_version(
    scene: str,
    payload: NotificationPolicyVersionCreateRequest,
    user: CurrentUserDep,
    db_session: SessionDep,
):
    """保存草稿版本，不生效；返回样本差异。expected_version 与最新版本不一致返回 409。"""
    from app.services.notification_policy_versions import save_policy_version

    _require_policy_edit(user)
    data = _policy_write_call(
        save_policy_version,
        db_session,
        scene,
        payload.body,
        expected_version=payload.expected_version,
        note=payload.note,
        created_by=user.id,
        record_ids=payload.sample_record_ids,
        sample_size=payload.sample_size,
    )
    logger.info("Notification policy version saved scene=%s version=%s by user_id=%s", scene, data["version"], user.id)
    return {"code": 0, "message": "ok", "data": data}


@router.post("/scenes/{scene}/versions/{version}/activate", **_doc("生效或回滚场景策略版本", _POLICY_EDIT, {404: "未知场景或版本不存在", 409: "detail.reason 为 active_version_conflict（带 active_version）或 access_change_unconfirmed（带 scenes，需带 confirm_access_change=true 重提）", 422: "版本内容已不合法"}))
def activate_notification_scene_version(
    scene: str,
    version: int,
    payload: NotificationVersionActivateRequest,
    user: CurrentUserDep,
    db_session: SessionDep,
):
    """切换生效版本（回滚也用它）。影响授权用途时要 confirm_access_change=true。"""
    from app.services.notification_policy_versions import activate_policy_version

    _require_policy_edit(user)
    data = _policy_write_call(
        activate_policy_version,
        db_session,
        scene,
        version,
        expected_active_version=payload.expected_active_version,
        confirm_access_change=payload.confirm_access_change,
        operator=user.id,
    )
    logger.info("Notification policy version activated scene=%s version=%s by user_id=%s", scene, version, user.id)
    return {"code": 0, "message": "ok", "data": data}


@router.post("/scenes/{scene}/fork-audience", **_doc("把场景的受众复制成新受众并生效", _POLICY_EDIT, {404: "未知场景", 409: "detail.reason 为 version_conflict 或 audience_exists", 422: "场景没有引用受众，或新受众 id 不合法"}))
def fork_notification_scene_audience(
    scene: str,
    payload: NotificationForkAudienceRequest,
    user: CurrentUserDep,
    db_session: SessionDep,
):
    """把场景引用的受众复制成新受众，并生效一个引用新受众的策略版本；名单不变。"""
    from app.services.notification_policy_versions import fork_audience

    _require_policy_edit(user)
    data = _policy_write_call(
        fork_audience,
        db_session,
        scene,
        audience_id=payload.audience_id,
        name=payload.name,
        expected_version=payload.expected_version,
        note=payload.note,
        operator=user.id,
    )
    logger.info("Notification audience forked scene=%s audience=%s by user_id=%s", scene, payload.audience_id, user.id)
    return {"code": 0, "message": "ok", "data": data}


@router.get("/audiences", **_doc("受众列表", _SCENES_VIEW))
def list_notification_audiences(user: CurrentUserDep, db_session: SessionDep):
    from app.services.notification_policy_versions import list_audiences

    _require_scenes_view(user)
    return {"code": 0, "message": "ok", "data": _policy_write_call(list_audiences, db_session)}


@router.get("/audiences/{audience_id}", **_doc("受众详情（版本历史与引用场景）", _SCENES_VIEW, {404: "未知受众"}))
def get_notification_audience(audience_id: str, user: CurrentUserDep, db_session: SessionDep):
    """生效版本、版本历史和引用它的场景。"""
    from app.services.notification_policy_versions import audience_detail

    _require_scenes_view(user)
    return {"code": 0, "message": "ok", "data": _policy_write_call(audience_detail, db_session, audience_id)}


@router.post("/audiences", **_doc("新建受众", _POLICY_EDIT, {404: "copy_from 指向的受众不存在", 409: "detail.reason 为 audience_exists", 422: "策略或受众校验失败：detail = {message, errors[{path, message, type}]}；或请求体校验失败"}))
def create_notification_audience(
    payload: NotificationAudienceCreateRequest,
    user: CurrentUserDep,
    db_session: SessionDep,
):
    from app.services.notification_policy_versions import create_audience

    _require_policy_edit(user)
    data = _policy_write_call(
        create_audience,
        db_session,
        audience_id=payload.audience_id,
        name=payload.name,
        context_type=payload.context_type,
        body=payload.body,
        copy_from=payload.copy_from,
        note=payload.note,
        created_by=user.id,
    )
    logger.info("Notification audience created id=%s by user_id=%s", payload.audience_id, user.id)
    return {"code": 0, "message": "ok", "data": data}


@router.post("/audiences/{audience_id}/versions", **_doc("保存受众草稿版本", _POLICY_EDIT, {404: "未知受众", 409: "并发冲突：detail.reason 为 version_conflict（带 latest_version）", 422: "策略或受众校验失败：detail = {message, errors[{path, message, type}]}；或请求体校验失败"}))
def create_notification_audience_version(
    audience_id: str,
    payload: NotificationAudienceVersionCreateRequest,
    user: CurrentUserDep,
    db_session: SessionDep,
):
    """保存草稿版本，不生效；返回每个引用场景的样本差异。"""
    from app.services.notification_policy_versions import save_audience_version

    _require_policy_edit(user)
    data = _policy_write_call(
        save_audience_version,
        db_session,
        audience_id,
        payload.body,
        expected_version=payload.expected_version,
        note=payload.note,
        created_by=user.id,
        record_ids=payload.sample_record_ids,
        sample_size=payload.sample_size,
    )
    logger.info(
        "Notification audience version saved id=%s version=%s by user_id=%s", audience_id, data["version"], user.id
    )
    return {"code": 0, "message": "ok", "data": data}


@router.post("/audiences/{audience_id}/versions/{version}/activate", **_doc("生效或回滚受众版本", _POLICY_EDIT, {404: "未知受众或版本不存在", 409: "detail.reason 为 active_version_conflict（带 active_version）或 access_change_unconfirmed（带 scenes，需带 confirm_access_change=true 重提）"}))
def activate_notification_audience_version(
    audience_id: str,
    version: int,
    payload: NotificationVersionActivateRequest,
    user: CurrentUserDep,
    db_session: SessionDep,
):
    from app.services.notification_policy_versions import activate_audience_version

    _require_policy_edit(user)
    data = _policy_write_call(
        activate_audience_version,
        db_session,
        audience_id,
        version,
        expected_active_version=payload.expected_active_version,
        confirm_access_change=payload.confirm_access_change,
        operator=user.id,
    )
    logger.info("Notification audience activated id=%s version=%s by user_id=%s", audience_id, version, user.id)
    return {"code": 0, "message": "ok", "data": data}


def _cc_rule_call(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    from app.services.notification_cc_rules import CcRuleError

    try:
        return fn(*args, **kwargs)
    except CcRuleError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.get("/cc-rules", **_doc("抄送规则列表", _SCENES_VIEW))
def list_notification_cc_rules(
    user: CurrentUserDep,
    db_session: SessionDep,
    scene: Optional[str] = Query(default=None),
    scope_type: Optional[str] = Query(default=None),
    enabled: Optional[bool] = Query(default=None),
):
    from app.services.notification_cc_rules import list_rules

    _require_scenes_view(user)
    data = list_rules(db_session, scene=scene, scope_type=scope_type, enabled=enabled)
    return {"code": 0, "message": "ok", "data": data}


@router.get("/cc-rules/match", **_doc("查录入人命中的抄送规则", _SCENES_VIEW, {422: "场景不支持抄送规则，或 recorder_user_id 不合法"}))
def match_notification_cc_rules(
    user: CurrentUserDep,
    db_session: SessionDep,
    recorder_user_id: str = Query(...),
    scene: str = Query(default="visit_record"),
    recorder_department_id: Optional[str] = Query(default=None),
):
    """这个录入人会命中哪些规则，以及合并后的抄送名单。"""
    from app.services.notification_cc_rules import match_rules

    _require_scenes_view(user)
    data = _cc_rule_call(
        match_rules,
        db_session,
        scene=scene,
        recorder_user_id=recorder_user_id,
        recorder_department_id=recorder_department_id,
    )
    return {"code": 0, "message": "ok", "data": data}


@router.post("/cc-rules", **_doc("新建抄送规则", _POLICY_EDIT, {422: "字段不合法：detail 为说明文字"}))
def create_notification_cc_rule(
    payload: NotificationCcRuleCreateRequest,
    user: CurrentUserDep,
    db_session: SessionDep,
):
    """返回新规则和影响（引用场景、接收人增减），并记操作日志。"""
    from app.services.notification_cc_rules import create_rule

    _require_policy_edit(user)
    fields = payload.model_dump(exclude={"recipient_user_ids"})
    data = _cc_rule_call(create_rule, db_session, fields, payload.recipient_user_ids, operator=user.id)
    logger.info("Notification cc rule created id=%s by user_id=%s", data["rule"]["id"], user.id)
    return {"code": 0, "message": "ok", "data": data}


@router.patch("/cc-rules/{rule_id}", **_doc("修改抄送规则", _POLICY_EDIT, {404: "规则不存在", 422: "字段不合法：detail 为说明文字"}))
def update_notification_cc_rule(
    rule_id: int,
    payload: NotificationCcRuleUpdateRequest,
    user: CurrentUserDep,
    db_session: SessionDep,
):
    from app.services.notification_cc_rules import update_rule

    _require_policy_edit(user)
    changes = payload.model_dump(exclude_unset=True, exclude={"recipient_user_ids"})
    data = _cc_rule_call(
        update_rule, db_session, rule_id, changes, payload.recipient_user_ids, operator=user.id
    )
    logger.info("Notification cc rule updated id=%s fields=%s by user_id=%s", rule_id, sorted(changes), user.id)
    return {"code": 0, "message": "ok", "data": data}


@router.delete("/cc-rules/{rule_id}", **_doc("删除抄送规则", _POLICY_EDIT, {404: "规则不存在"}))
def delete_notification_cc_rule(rule_id: int, user: CurrentUserDep, db_session: SessionDep):
    from app.services.notification_cc_rules import delete_rule

    _require_policy_edit(user)
    data = _cc_rule_call(delete_rule, db_session, rule_id, operator=user.id)
    logger.info("Notification cc rule deleted id=%s by user_id=%s", rule_id, user.id)
    return {"code": 0, "message": "ok", "data": data}


@router.get("/shadow-diffs", **_doc("影子模式差异记录", _DELIVERIES_VIEW))
def list_notification_shadow_diffs(
    user: CurrentUserDep,
    db_session: SessionDep,
    scene: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None, description="legacy_only / pipeline_only / presentation_mismatch"),
    start: Optional[datetime] = Query(default=None),
    end: Optional[datetime] = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
):
    from app.platforms.notification_types import PERM_NOTIFICATION_DELIVERIES_VIEW
    from app.services.notification_deliveries import MODE_SHADOW, query_deliveries

    _require_notification_scene_permission(
        user, PERM_NOTIFICATION_DELIVERIES_VIEW, "无推送发送记录查看权限"
    )
    data = query_deliveries(
        db_session,
        mode=MODE_SHADOW,
        scene=scene,
        status=status,
        start=start,
        end=end,
        page=page,
        page_size=page_size,
    )
    return {"code": 0, "message": "ok", "data": data}


def _group_binding_call(fn: Callable[..., Dict[str, Any]], *args: Any, **kwargs: Any) -> Dict[str, Any]:
    from app.services.notification_group_bindings import GroupBindingError

    try:
        return fn(*args, **kwargs)
    except GroupBindingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))


@router.get("/group-bindings", **_doc("部门群绑定列表", _SCENES_VIEW))
def list_notification_group_bindings(
    user: CurrentUserDep,
    db_session: SessionDep,
    department_id: Optional[str] = Query(default=None),
    platform: Optional[str] = Query(default=None),
    group_type: Optional[str] = Query(default=None),
    enabled: Optional[bool] = Query(default=None),
):
    from app.platforms.notification_types import PERM_NOTIFICATION_SCENES_VIEW
    from app.services.notification_group_bindings import list_bindings

    _require_notification_scene_permission(
        user, PERM_NOTIFICATION_SCENES_VIEW, "无推送场景查看权限"
    )
    data = list_bindings(
        db_session, department_id=department_id, platform=platform, group_type=group_type, enabled=enabled
    )
    return {"code": 0, "message": "ok", "data": data}


@router.post("/group-bindings", **_doc("新建部门群绑定", _POLICY_EDIT, {422: "字段不合法：detail 为说明文字"}))
def create_notification_group_binding(
    payload: NotificationGroupBindingCreateRequest,
    user: CurrentUserDep,
    db_session: SessionDep,
):
    """返回新绑定和受影响的场景（impact.added / impact.removed），并记操作日志。"""
    from app.platforms.notification_types import PERM_NOTIFICATION_POLICY_EDIT
    from app.services.notification_group_bindings import create_binding

    _require_notification_scene_permission(
        user, PERM_NOTIFICATION_POLICY_EDIT, "无推送策略编辑权限"
    )
    data = _group_binding_call(create_binding, db_session, payload.model_dump(), operator=user.id)
    logger.info("Group binding created id=%s by user_id=%s", data["binding"]["id"], user.id)
    return {"code": 0, "message": "ok", "data": data}


@router.patch("/group-bindings/{binding_id}", **_doc("修改部门群绑定", _POLICY_EDIT, {404: "绑定不存在", 422: "字段不合法：detail 为说明文字"}))
def update_notification_group_binding(
    binding_id: str,
    payload: NotificationGroupBindingUpdateRequest,
    user: CurrentUserDep,
    db_session: SessionDep,
):
    from app.platforms.notification_types import PERM_NOTIFICATION_POLICY_EDIT
    from app.services.notification_group_bindings import update_binding

    _require_notification_scene_permission(
        user, PERM_NOTIFICATION_POLICY_EDIT, "无推送策略编辑权限"
    )
    changes = payload.model_dump(exclude_unset=True)
    data = _group_binding_call(update_binding, db_session, binding_id, changes, operator=user.id)
    logger.info("Group binding updated id=%s fields=%s by user_id=%s", binding_id, sorted(changes), user.id)
    return {"code": 0, "message": "ok", "data": data}


@router.delete("/group-bindings/{binding_id}", **_doc("删除部门群绑定", _POLICY_EDIT, {404: "绑定不存在"}))
def delete_notification_group_binding(binding_id: str, user: CurrentUserDep, db_session: SessionDep):
    from app.platforms.notification_types import PERM_NOTIFICATION_POLICY_EDIT
    from app.services.notification_group_bindings import delete_binding

    _require_notification_scene_permission(
        user, PERM_NOTIFICATION_POLICY_EDIT, "无推送策略编辑权限"
    )
    data = _group_binding_call(delete_binding, db_session, binding_id, operator=user.id)
    logger.info("Group binding deleted id=%s by user_id=%s", binding_id, user.id)
    return {"code": 0, "message": "ok", "data": data}


@router.get("/entity-groups", **_doc("客户群、商机群查询（只读）", _SCENES_VIEW))
def list_notification_entity_groups(
    user: CurrentUserDep,
    db_session: SessionDep,
    entity_type: Optional[Literal["account", "opportunity"]] = Query(default=None),
    entity_id: Optional[str] = Query(default=None),
    customer_id: Optional[str] = Query(default=None),
):
    """只读 feishu_customer_group 里生效中的客户群、商机群。"""
    from app.platforms.notification_types import PERM_NOTIFICATION_SCENES_VIEW
    from app.services.notification_group_bindings import query_entity_groups

    _require_notification_scene_permission(
        user, PERM_NOTIFICATION_SCENES_VIEW, "无推送场景查看权限"
    )
    data = query_entity_groups(
        db_session,
        entity_type=entity_type,
        entity_ids=[entity_id] if entity_id else None,
        customer_id=customer_id,
    )
    return {"code": 0, "message": "ok", "data": data}


@router.post("/visit-records/{record_id}/requeue", **_doc("拜访卡片失败后重新入队", _DELIVERIES_RETRY, {404: "拜访记录不存在", 409: "卡片状态不是 failed", 502: "通知 Aldebaran 失败"}))
def requeue_visit_record_card_api(
    record_id: str,
    user: CurrentUserDep,
    db_session: SessionDep,
):
    """卡片状态为 failed 的拜访记录重新通知 Aldebaran，由回调重新推卡。可能再计费一次。"""
    from app.crm.save_engine import requeue_visit_record_card
    from app.platforms.notification_types import PERM_NOTIFICATION_DELIVERIES_RETRY

    _require_notification_scene_permission(
        user, PERM_NOTIFICATION_DELIVERIES_RETRY, "无推送补发权限"
    )
    result = requeue_visit_record_card(record_id, db_session=db_session)
    logger.info(
        "Visit card requeue by user_id=%s record_id=%s result=%s", user.id, record_id, result
    )
    reason = result.get("reason")
    if reason == "not_found":
        raise HTTPException(status_code=404, detail="拜访记录不存在")
    if reason == "not_failed":
        raise HTTPException(
            status_code=409,
            detail=f"只有卡片状态为 failed 的记录可以重新入队，当前为 {result.get('card_push_status')}",
        )
    if reason == "enqueue_failed":
        raise HTTPException(status_code=502, detail="通知 Aldebaran 失败，卡片状态仍为 failed")
    return {"code": 0, "message": "ok", "data": result}


@router.get("/preferences", **_doc("我的推送订阅列表", None))
def list_my_notification_preferences(
    user: CurrentUserDep,
    db_session: SessionDep,
):
    from app.services.notification_preview import list_eligible_preference_targets

    items = list_eligible_preference_targets(db_session, user.id)
    return {"code": 0, "message": "ok", "data": items}


@router.put("/preferences", **_doc("修改我的推送订阅", None, {403: "场景不允许退订，或当前用户不在该场景的可收范围"}))
def update_my_notification_preference(
    payload: NotificationPreferenceUpdateRequest,
    user: CurrentUserDep,
    db_session: SessionDep,
):
    from app.repositories.department_mirror import department_mirror_repo
    from app.services.notification_delivery_preference import upsert_preference
    from app.services.notification_preview import user_is_eligible
    from app.services.notification_scene_catalog import get_scene, normalize_scene

    scene = normalize_scene(payload.scene)
    spec = get_scene(scene)
    if not spec or spec.preference != "eligible_opt_out":
        raise HTTPException(status_code=403, detail="this scene does not allow preference toggle")

    department_id = str(payload.department_id or "").strip()
    department_name = None
    if spec.requires_department and not department_id:
        # 允许空 department_id：关掉该 scene 下自己负责的全部部门
        department_name = None
    elif department_id:
        department_name = department_mirror_repo.get_department_name_by_id(
            db_session, department_id
        )

    if not user_is_eligible(
        db_session,
        user_id=str(user.id),
        scene=scene,
        variant=payload.variant or "",
        department_id=department_id or None,
        department_name=department_name,
    ):
        raise HTTPException(status_code=403, detail="not eligible for this notification")

    row = upsert_preference(
        db_session,
        user_id=user.id,
        scene=scene,
        receive=bool(payload.receive),
        variant=payload.variant or "",
        department_id=department_id,
    )
    return {
        "code": 0,
        "message": "ok",
        "data": {
            "scene": row.scene,
            "variant": row.variant,
            "department_id": row.department_id,
            "receive": row.receive,
        },
    }


def _handle_visit_opportunity_review_push(
    db_session: SessionDep,
    payload: VisitOpportunityReviewPushRequest,
) -> Dict[str, Any]:
    """商机评估 Markdown。接收人与 visit_record_card 相同，由拜访记录解析。"""
    from app.services.visit_opportunity_review_push import (
        handle_visit_opportunity_review_push,
    )

    return handle_visit_opportunity_review_push(
        db_session,
        record_id=payload.record_id,
        content=payload.content,
        title=payload.title,
        opportunity_id=payload.opportunity_id,
        report_id=payload.report_id,
        delivery=payload.delivery,
    )


def _handle_leader_meeting_review_cxo_card_push(
    db_session: SessionDep,
    payload: LeaderMeetingReviewCxoCardPushRequest,
) -> Dict[str, Any]:
    """按洞察摘要和 CXO 抽取给名单里的人发例会管理评价卡片。"""
    from app.services.leader_meeting_review_cxo_card import (
        handle_leader_meeting_review_cxo_card,
    )

    return handle_leader_meeting_review_cxo_card(
        db_session,
        insight_ids=payload.insight_ids,
        recipient_user_ids=payload.recipient_user_ids,
        report_date=payload.report_date,
        source_report_id=payload.source_report_id,
    )


def _handle_leader_meeting_review_card_push(
    db_session: SessionDep,
    payload: LeaderMeetingReviewCardPushRequest,
) -> Dict[str, Any]:
    """按抽取项给业务负责人和提交人发例会复盘卡片。"""
    from app.services.leader_meeting_review_card import handle_leader_meeting_review_card

    return handle_leader_meeting_review_card(
        db_session,
        report_id=payload.report_id,
        owner_id=payload.owner_id,
        creator_id=payload.creator_id,
        report_date=payload.report_date,
    )


@router.post("/push")
async def push_notification_api(
    payload: PushNotificationRequest,
    db_session: SessionDep,
):
    """
    统一消息推送入口（请求体按 type 判别，字段见 notification_schemas）：
    weekly_followup_comment / visit_record_comment / sales_task_created /
    review_session / visit_record_card / visit_opportunity_review /
    leader_meeting_review_card / leader_meeting_review_cxo_card /
    daily_no_followup_reminder / platform_notification /
    weekly_visit_report / daily_visit_report /
    sales_today_highlights / department_today_highlights / company_today_highlights
    """
    try:
        if isinstance(payload, LeaderMeetingReviewCxoCardPushRequest):
            result = _handle_leader_meeting_review_cxo_card_push(db_session, payload)
        elif isinstance(payload, LeaderMeetingReviewCardPushRequest):
            result = _handle_leader_meeting_review_card_push(db_session, payload)
        elif isinstance(payload, VisitOpportunityReviewPushRequest):
            result = _handle_visit_opportunity_review_push(db_session, payload)
        elif isinstance(payload, VisitRecordCardPushRequest):
            result = _handle_visit_record_card_push(db_session, payload)
        elif isinstance(payload, DailyNoFollowupReminderPushRequest):
            result = _handle_daily_no_followup_reminder_push(db_session, payload)
        elif isinstance(payload, ReviewSessionPushRequest):
            result = _handle_review_session_push(db_session, payload)
        elif isinstance(payload, WeeklyFollowupCommentPushRequest):
            result = _handle_weekly_followup_comment_push(db_session, payload)
        elif isinstance(payload, VisitRecordCommentPushRequest):
            result = _handle_visit_record_comment_push(db_session, payload)
        elif isinstance(payload, SalesTaskCreatedPushRequest):
            result = _handle_sales_task_created_push(db_session, payload)
        elif isinstance(payload, PlatformNotificationPushRequest):
            result = _handle_platform_notification_push(db_session, payload)
        elif isinstance(payload, WeeklyVisitReportPushRequest):
            result = _handle_weekly_visit_report_push(db_session, payload)
        elif isinstance(payload, DailyVisitReportPushRequest):
            result = _handle_daily_visit_report_push(db_session, payload)
        elif isinstance(payload, SalesTodayHighlightsPushRequest):
            result = _handle_sales_today_highlights_push(db_session, payload)
        elif isinstance(payload, DepartmentTodayHighlightsPushRequest):
            result = _handle_department_today_highlights_push(db_session, payload)
        elif isinstance(payload, CompanyTodayHighlightsPushRequest):
            result = _handle_company_today_highlights_push(db_session, payload)
        else:
            raise HTTPException(status_code=422, detail="unsupported notification type")

        return {"code": 200, "message": "ok", "result": result}

    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Failed to push notification: {e}")
        raise HTTPException(status_code=500, detail="Failed to push notification")