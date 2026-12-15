"""CRM 跟进记录与日客户跟进 HTTP 路由。"""

import io
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from typing import List, Literal, Optional
from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import BaseModel, Field, model_validator
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from sqlmodel import select

from app.api.deps import CurrentUserDep, SessionDep
from app.api.routes.crm.models import (
    DailyCustomerFollowupQueryRequest,
    VisitRecordCommentsUpdate,
    VisitRecordCreate,
    VisitRecordQueryRequest,
    VisitRecordRevisionResponse,
    VisitRecordSupervisedUpdate,
    VisitRecordSupervisedUpdateResponse,
)
from app.core.config import settings
from app.models.crm_opportunities import CRMOpportunity
from app.crm.save_engine import (
    notify_aldebaran_visit_record_revised,
    notify_aldebaran_visit_record_saved,
    save_visit_record_to_crm_table,
    save_visit_record_with_raw_content,
)
from app.exceptions import InternalServerError
from app.permissions.follow_up_permission_service import follow_up_permission_service
from app.services.extract_todo_proposals import (
    SCENE_VISIT,
    ProposalMissingError,
    ProposalPromoteRequest,
    enrich_grouped_items_with_todo_proposals,
)
from app.services.todo_proposal_client import (
    ProposalAuthError,
    authorization_from_request,
    optional_authorization_from_request,
)
from app.repositories.crm_account import crm_account_repo
from app.repositories.crm_account_opportunity_assessment import crm_account_opportunity_assessment_repo
from app.repositories.document_content import DocumentContentRepo
from app.repositories.user_profile import UserProfileRepo
from app.repositories.visit_record import (
    VisitRecordCommentError,
    VisitRecordRevisionError,
    visit_record_repo,
)
from app.services.crm_config_service import build_customer_attribute_options, get_resolved_field_mapping
from app.services.notification_group_bindings import configured_push_platforms
from app.utils.crm_comments import (
    comment_message_tail,
    comment_notify_lines,
    comment_subject_label,
    incoming_author_matches_current_user,
    resolve_comment_notify_recipients,
)
from app.utils.crm_followup_object import FOLLOWUP_OBJECT_TYPES, resolve_followup_object_from_record
from app.utils.excel_sanitize import sanitize_excel_row
from app.utils.visit_record_export import (
    UnknownVisitRecordExportColumn,
    build_export_row,
    get_export_headers,
    pick_export_row_values,
    pick_preferred_push_platform,
    resolve_export_columns,
)
from app.platforms.utils.url_parser import parse_dingtalk_transcribe_url
from app.services.document_processing_service import document_processing_service
from app.services.visit_record_card_push_status import (
    VisitRecordCardPushStatus,
    link_content_status_from_card_push,
    update_visit_record_card_push_status,
)
from app.tasks.dingtalk_transcribe import process_dingtalk_transcribe_visit_record
from app.tasks.link_visit_enrichment import process_link_visit_enrichment
from app.services.feishu_billing_facade import (
    BillingScenario,
    check_billing_quota,
    is_scenario_enabled,
    raise_feature_not_enabled,
    raise_insufficient_quota,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["crm", "crm/visit-records"])


def _require_follow_up_view_gate(db_session: SessionDep, user: CurrentUserDep) -> None:
    """W4 功能门控：无 sales:follow_up:view 时拒绝进入跟进列表/导出。"""
    if not follow_up_permission_service.gate_view(db_session, user.id):
        raise HTTPException(status_code=403, detail="无跟进记录查看权限")


def _require_follow_up_export_permission(db_session: SessionDep, user: CurrentUserDep) -> None:
    """W4 导出功能鉴权：sales:follow_up:export。"""
    if not follow_up_permission_service.check_export(db_session, user.id):
        raise HTTPException(status_code=403, detail="无跟进记录导出权限")


def _is_non_empty(value: Optional[str]) -> bool:
    return bool(str(value or "").strip())


def _commit_async_link_visit(
    db_session: SessionDep,
    record_id: str,
    enqueue_task,
    **task_kwargs,
) -> dict:
    """落库后入队 Celery；入队成功再 commit，避免 content_processing 卡住无 worker。"""
    update_visit_record_card_push_status(
        db_session,
        record_id,
        VisitRecordCardPushStatus.CONTENT_PROCESSING,
        commit=False,
    )
    enqueue_task(record_id=record_id, **task_kwargs)
    db_session.commit()
    return {
        "code": 0,
        "message": "跟进记录已保存，稍后将推送卡片通知",
        "data": {
            "record_id": record_id,
            "link_content_status": "processing",
            "card_push_status": VisitRecordCardPushStatus.CONTENT_PROCESSING,
        },
    }


def _validate_visit_record_first_stage(record: VisitRecordCreate) -> Optional[str]:
    """
    第一阶段校验策略：
    1) 跟进对象（客户/合作伙伴/线索等）必须且只能填写一侧
    2) 外部协同名称/ID 需成对填写
    """
    has_account = _is_non_empty(record.account_name) or _is_non_empty(record.account_id)
    has_partner = _is_non_empty(record.partner_name) or _is_non_empty(record.partner_id)
    has_followup_object = _is_non_empty(record.followup_object_type) and (
        _is_non_empty(record.followup_object_id) or _is_non_empty(record.followup_object_name)
    )
    if has_followup_object and (record.followup_object_type or "").strip() not in FOLLOWUP_OBJECT_TYPES:
        return "无效的跟进对象类型"
    filled = sum([has_account, has_partner, has_followup_object])
    if filled == 0:
        return "请填写跟进对象"
    if filled > 1:
        return "跟进对象只能填写一个"

    has_external_name = _is_non_empty(record.external_collaboration_partner_name)
    has_external_id = _is_non_empty(record.external_collaboration_partner_id)
    if has_external_name != has_external_id:
        return "外部协同合作伙伴名称与ID需同时填写"

    return None


def _revision_to_response(revision) -> VisitRecordRevisionResponse:
    return VisitRecordRevisionResponse(
        id=str(revision.id),
        record_id=revision.record_id,
        revision_seq=revision.revision_seq,
        revised_by_id=revision.revised_by_id,
        revised_by_name=revision.revised_by_name,
        changes=revision.changes or [],
        aldebaran_message_type=revision.aldebaran_message_type,
        card_push_status=revision.card_push_status,
        created_at=revision.created_at,
    )


@router.post("/crm/visit_record")
def create_visit_record(
    db_session: SessionDep,
    user: CurrentUserDep,
    record: VisitRecordCreate,
    force: bool = Body(False, example=False),
    feishu_auth_code: Optional[str] = Body(None, description="飞书授权码，用于换取访问令牌")
):
    """
    创建跟进记录
    支持简易版和完整版表单
    """
    try:
        if not is_scenario_enabled(BillingScenario.VISIT_RECORD):
            raise_feature_not_enabled(BillingScenario.VISIT_RECORD)
        quota_ok, quota_message, quota_value = check_billing_quota(
            BillingScenario.VISIT_RECORD
        )
        if not quota_ok:
            logger.warning("Visit record blocked by quota check: quota=%s msg=%s", quota_value, quota_message)
            raise_insufficient_quota(quota_message)

        if not record.visit_type:
            record.visit_type = "form"
        
        # 确保记录人ID与当前用户ID一致
        if record.recorder_id:
            try:
                recorder_id = UUID(record.recorder_id)
                if recorder_id != user.id:
                    return {"code": 400, "message": "记录人ID必须与当前用户ID一致", "data": {}}
                # 验证通过后，确保recorder_id为标准格式的UUID字符串
                record.recorder_id = str(recorder_id)
            except ValueError:
                return {"code": 400, "message": "记录人ID格式无效，应为有效的UUID", "data": {}}
        else:
            logger.info(f"Fill in recorder id with current user id: {user.id}")
            record.recorder_id = str(user.id)

        # if not record.recorder or record.recorder == '未知用户':
        logger.info(f"Fill in recorder name with recorder id: {record.recorder_id}")
        user_profile = UserProfileRepo().get_by_recorder_id(db_session, record.recorder_id)
        logger.info(f"User profile: {user_profile}")
        if user_profile:
            record.recorder = user_profile.name
            logger.info(f"Filled in recorder name: {user_profile.name}")
        else:
            logger.warning(f"Could not find user profile for recorder_id: {record.recorder_id}, use payload recorder name: {record.recorder}")
            record.recorder = record.recorder or '未知用户'

        validation_error = _validate_visit_record_first_stage(record)
        if validation_error:
            return {"code": 400, "message": validation_error, "data": {}}

        # 根据拜访类型处理
        if record.visit_type == "link":
            if not record.visit_url:
                return {"code": 400, "message": "visit_url is required", "data": {}}

            # 钉钉听记：同步写 AI 表格（失败可立即重试），轮询与 enrichment 下沉 Celery
            if parse_dingtalk_transcribe_url(record.visit_url):
                write_result = document_processing_service.start_dingtalk_transcribe(
                    record.visit_url
                )
                if not write_result.get("success"):
                    return {
                        "code": 400,
                        "message": write_result.get("message", "写入听记链接失败"),
                        "data": {},
                    }
                try:
                    record_id, _saved_time = save_visit_record_to_crm_table(record, db_session)
                    return _commit_async_link_visit(
                        db_session,
                        record_id,
                        process_dingtalk_transcribe_visit_record.delay,
                        notable_record_id=write_result["notable_record_id"],
                        transcribe_id=write_result["transcribe_id"],
                        user_id=str(user.id),
                        record_snapshot=record.model_dump(),
                    )
                except Exception as e:
                    db_session.rollback()
                    logger.error("Failed to enqueue dingtalk transcribe visit record: %s", e)
                    return {"code": 400, "message": "保存跟进记录失败，请重试", "data": {}}
            
            # 使用通用文档处理服务
            result = document_processing_service.process_document_url(
                document_url=record.visit_url,
                user_id=str(user.id),
                auth_code=feishu_auth_code
            )
            
            # 如果处理失败，直接返回结果
            if not result.get("success"):
                # 转换响应格式以匹配跟进记录的API格式
                if result.get("data", {}).get("auth_required"):
                    data = result["data"]
                    return {
                        "code": 401,
                        "message": result["message"],
                        "data": data
                    }
                else:
                    return {
                        "code": 400,
                        "message": result["message"],
                        "data": result.get("data", {})
                    }
            
            # 处理成功：落库 + raw content，LLM enrichment 与推卡下沉 Celery
            try:
                record_id, document_content_id = save_visit_record_with_raw_content(
                    record=record,
                    content=result["content"],
                    document_type=result["document_type"],
                    user=user,
                    db_session=db_session,
                    title=result.get("title"),
                )
                return _commit_async_link_visit(
                    db_session,
                    record_id,
                    process_link_visit_enrichment.delay,
                    document_content_id=document_content_id,
                    user_id=str(user.id),
                    record_snapshot=record.model_dump(),
                )
            except Exception as e:
                db_session.rollback()
                logger.error("Failed to enqueue link visit enrichment: %s", e)
                return {"code": 400, "message": "保存跟进记录失败，请重试", "data": {}}
        
        # 处理 form 类型的跟进记录（包括 force 和普通保存）
        if force:
            # 直接保存，不做AI判断
            try:
                record_id, saved_time = save_visit_record_to_crm_table(record, db_session)
                db_session.commit()
                notify_aldebaran_visit_record_saved(
                    record_id=record_id,
                    db_session=db_session,
                    saved_time=saved_time,
                )
                return {"code": 0, "message": "success", "data": {}}
            except Exception as e:
                db_session.rollback()
                logger.error(f"Failed to save visit record with force: {e}")
                return {"code": 400, "message": "保存跟进记录失败，请重试", "data": {}}
        
        # 根据表单类型处理数据
        form_type = record.form_type or settings.CRM_VISIT_RECORD_FORM_TYPE.value

        # 使用可靠的处理函数，分组处理任务
        from app.crm.save_engine import process_visit_record_content_reliable
        
        # 根据表单类型调用可靠函数
        if form_type == "simple":
            # 简易版表单：传入followup_content
            result = process_visit_record_content_reliable(followup_content=record.followup_content)
        else:
            # 完整版表单：传入followup_record和next_steps
            result = process_visit_record_content_reliable(
                followup_record=record.followup_record,
                next_steps=record.next_steps
            )
        
        # 将处理结果赋值给record
        record.followup_record = result["followup_record"]
        record.followup_record_zh = result["followup_record_zh"]
        record.followup_record_en = result["followup_record_en"]
        record.followup_quality_level_zh = result["followup_quality_level_zh"]
        record.followup_quality_level_en = result["followup_quality_level_en"]
        record.followup_quality_reason_zh = result["followup_quality_reason_zh"]
        record.followup_quality_reason_en = result["followup_quality_reason_en"]
        record.next_steps = result["next_steps"]
        record.next_steps_zh = result["next_steps_zh"]
        record.next_steps_en = result["next_steps_en"]
        record.next_steps_quality_level_zh = result["next_steps_quality_level_zh"]
        record.next_steps_quality_level_en = result["next_steps_quality_level_en"]
        record.next_steps_quality_reason_zh = result["next_steps_quality_reason_zh"]
        record.next_steps_quality_reason_en = result["next_steps_quality_reason_en"]
        
        # 构建返回数据
        data = {
            "followup": {
                "level_zh": result["followup_quality_level_zh"], 
                "reason_zh": result["followup_quality_reason_zh"], 
                "content": result["followup_record"],
                "content_zh": result["followup_record_zh"],
                "content_en": result["followup_record_en"],
                "level_en": result["followup_quality_level_en"],
                "reason_en": result["followup_quality_reason_en"]
            },
            "next_steps": {
                "level_zh": result["next_steps_quality_level_zh"], 
                "reason_zh": result["next_steps_quality_reason_zh"], 
                "content": result["next_steps"],
                "content_zh": result["next_steps_zh"],
                "content_en": result["next_steps_en"],
                "level_en": result["next_steps_quality_level_en"],
                "reason_en": result["next_steps_quality_reason_en"]
            }
        }
        
        # 质量检查：只要有一项不合格就阻止保存
        if (result["followup_quality_level_zh"] == "不合格" or result["next_steps_quality_level_zh"] == "不合格" or 
            result["followup_quality_level_en"] == "unqualified" or result["next_steps_quality_level_en"] == "unqualified"):
            return {"code": 400, "message": "failed", "data": data}

        try:
            record_id, saved_time = save_visit_record_to_crm_table(record, db_session)
            db_session.commit()
            notify_aldebaran_visit_record_saved(
                record_id=record_id,
                db_session=db_session,
                saved_time=saved_time,
            )
            return {"code": 0, "message": "success", "data": data}
        except Exception as e:
            db_session.rollback()
            logger.error(f"Failed to save visit record after quality check: {e}")
            return {"code": 400, "message": "保存跟进记录失败，请重试", "data": {}}
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(e)
        raise InternalServerError()
    


@router.post("/crm/visit_record/verify")
def verify_visit_record(
    db_session: SessionDep,
    user: CurrentUserDep,
    followup_content: Optional[str] = Body(None, example=""),
    followup_record: Optional[str] = Body(None, example=""),
    next_steps: Optional[str] = Body(None, example=""),
    remarks: Optional[str] = Body(None, example=""),
    visit_communication_method: Optional[str] = Body(None, example=""),
):
    try:
        from concurrent.futures import TimeoutError as FuturesTimeoutError
        from app.crm.save_engine import (
            process_visit_record_content_reliable,
            extract_risk_info_from_content,
            extract_visit_method_from_content,
            extract_risk_and_visit_method_from_content,
            get_visit_method_candidates,
        )

        input_remarks = (remarks or "").strip()
        input_visit_method = (visit_communication_method or "").strip()
        stripped_content = (followup_content or "").strip()
        stripped_record = (followup_record or "").strip()
        stripped_next_steps = (next_steps or "").strip()

        # 空内容提前短路：不启线程池、不查库、不调 LLM
        if not stripped_content and not stripped_record:
            result = process_visit_record_content_reliable(
                followup_content=stripped_content,
                followup_record=stripped_record,
                next_steps=stripped_next_steps,
            )
            extracted_risk_info = ""
            extracted_visit_method = ""
        else:
            # 构造风险/沟通方式抽取正文
            if stripped_content:
                risk_content = stripped_content
            else:
                complete_parts = [f"跟进记录：\n{stripped_record}"]
                if stripped_next_steps:
                    complete_parts.append(f"下一步计划：\n{stripped_next_steps}")
                risk_content = "\n\n".join(complete_parts)

            need_risk = not input_remarks
            need_method = not input_visit_method
            # 主线程预取沟通方式枚举（带 TTL 缓存），禁止将 SQLAlchemy db_session 传入子线程
            method_candidates = (
                get_visit_method_candidates(db_session) if need_method else []
            )
            need_method = need_method and bool(method_candidates)

            extracted_risk_info = ""
            extracted_visit_method = ""

            # 质量评估始终执行；风险与拜访方式同时需要时合并为 1 次 LLM 调用，最多 2 线程并行
            # 使用非阻塞 shutdown(wait=False)，避免任一任务超时后仍被 with 退出阻塞
            quality_timeout_seconds = max(
                1.0, float(settings.CRM_VISIT_RECORD_VERIFY_QUALITY_TIMEOUT_SECONDS)
            )
            aux_timeout_seconds = max(
                1.0, float(settings.CRM_VISIT_RECORD_VERIFY_AUX_TIMEOUT_SECONDS)
            )
            started_at = time.monotonic()
            executor = ThreadPoolExecutor(max_workers=2)
            try:
                quality_future = executor.submit(
                    process_visit_record_content_reliable,
                    followup_content=followup_content,
                    followup_record=followup_record,
                    next_steps=next_steps,
                )
                aux_mode = ""
                aux_future = None
                if need_risk and need_method:
                    aux_mode = "combined"
                    aux_future = executor.submit(
                        extract_risk_and_visit_method_from_content,
                        content=risk_content,
                        method_candidates=method_candidates,
                        title="销售跟进记录",
                    )
                elif need_risk:
                    aux_mode = "risk"
                    aux_future = executor.submit(
                        extract_risk_info_from_content,
                        content=risk_content,
                        title="销售跟进记录",
                        remarks=None,
                    )
                elif need_method:
                    aux_mode = "method"
                    aux_future = executor.submit(
                        extract_visit_method_from_content,
                        risk_content,
                        method_candidates=method_candidates,
                    )

                try:
                    result = quality_future.result(timeout=quality_timeout_seconds)
                except FuturesTimeoutError:
                    logger.warning(
                        "verify_visit_record quality task timed out after %.1fs; soft-degraded",
                        quality_timeout_seconds,
                    )
                    fallback_followup = stripped_record or stripped_content
                    result = {
                        "followup_record": fallback_followup,
                        "followup_record_zh": fallback_followup,
                        "followup_record_en": fallback_followup,
                        "next_steps": stripped_next_steps,
                        "next_steps_zh": stripped_next_steps,
                        "next_steps_en": stripped_next_steps,
                        "followup_quality_level_zh": "",
                        "followup_quality_reason_zh": "AI评估超时，请重试",
                        "followup_quality_level_en": "",
                        "followup_quality_reason_en": "AI assessment timed out. Please retry.",
                        "next_steps_quality_level_zh": "",
                        "next_steps_quality_reason_zh": "AI评估超时，请重试",
                        "next_steps_quality_level_en": "",
                        "next_steps_quality_reason_en": "AI assessment timed out. Please retry.",
                    }
                except Exception as quality_err:
                    logger.warning(
                        "verify_visit_record quality task failed; soft-degraded: %s",
                        quality_err,
                    )
                    fallback_followup = stripped_record or stripped_content
                    result = {
                        "followup_record": fallback_followup,
                        "followup_record_zh": fallback_followup,
                        "followup_record_en": fallback_followup,
                        "next_steps": stripped_next_steps,
                        "next_steps_zh": stripped_next_steps,
                        "next_steps_en": stripped_next_steps,
                        "followup_quality_level_zh": "",
                        "followup_quality_reason_zh": "AI评估失败，请重试",
                        "followup_quality_level_en": "",
                        "followup_quality_reason_en": "AI assessment failed. Please retry.",
                        "next_steps_quality_level_zh": "",
                        "next_steps_quality_reason_zh": "AI评估失败，请重试",
                        "next_steps_quality_level_en": "",
                        "next_steps_quality_reason_en": "AI assessment failed. Please retry.",
                    }

                if aux_future is not None:
                    aux_remaining = max(
                        0.0, aux_timeout_seconds - (time.monotonic() - started_at)
                    )
                    try:
                        aux_res = aux_future.result(timeout=aux_remaining)
                        if aux_mode == "combined":
                            extracted_risk_info = (aux_res[0] or "").strip()
                            extracted_visit_method = (aux_res[1] or "").strip()
                        elif aux_mode == "risk":
                            extracted_risk_info = (aux_res or "").strip()
                        elif aux_mode == "method":
                            extracted_visit_method = (aux_res or "").strip()
                    except FuturesTimeoutError:
                        logger.warning(
                            "verify_visit_record auxiliary task (%s) timed out after %.1fs; soft-degraded",
                            aux_mode,
                            aux_timeout_seconds,
                        )
                    except Exception as aux_err:
                        logger.warning(
                            "verify_visit_record auxiliary task (%s) failed; soft-degraded: %s",
                            aux_mode,
                            aux_err,
                        )
            finally:
                executor.shutdown(wait=False, cancel_futures=True)

        if input_remarks:
            ai_remarks = input_remarks
        elif extracted_risk_info:
            ai_remarks = (
                extracted_risk_info
                if extracted_risk_info.startswith("[SIA提取]")
                else f"[SIA提取] {extracted_risk_info}"
            )
        else:
            ai_remarks = ""
        final_visit_method = input_visit_method or extracted_visit_method

        data = {
            "followup": {
                "level_zh": result["followup_quality_level_zh"],
                "reason_zh": result["followup_quality_reason_zh"],
                "content": result["followup_record"],
                "content_zh": result["followup_record_zh"],
                "content_en": result["followup_record_en"],
                "level_en": result["followup_quality_level_en"],
                "reason_en": result["followup_quality_reason_en"]
            },
            "next_steps": {
                "level_zh": result["next_steps_quality_level_zh"],
                "reason_zh": result["next_steps_quality_reason_zh"],
                "content": result["next_steps"],
                "content_zh": result["next_steps_zh"],
                "content_en": result["next_steps_en"],
                "level_en": result["next_steps_quality_level_en"],
                "reason_en": result["next_steps_quality_reason_en"]
            },
            "remarks": ai_remarks,
            "visit_communication_method": final_visit_method
        }
        
        return {"code": 0, "message": "success", "data": data}
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(e)
        raise InternalServerError()


@router.post("/crm/visit_records/query")
def query_visit_records(
    db_session: SessionDep,
    user: CurrentUserDep,
    request: VisitRecordQueryRequest,
):
    """
    查询CRM跟进记录
    支持条件查询和分页（含 tag_ids：按跟进对象关联客户的 extra.tags 筛选，多选 OR）
    根据当前用户的汇报关系限制数据访问权限
    默认按跟进日期、创建时间（录入时间）降序；可通过 sorts 指定多字段排序
    """
    try:
        _require_follow_up_view_gate(db_session, user)

        result = visit_record_repo.query_visit_records(
            session=db_session,
            request=request,
            current_user_id=user.id,
            include_row_permissions=False,
        )
        
        return {
            "code": 0,
            "message": "success",
            "data": {
                "items": [item.model_dump() for item in result.items],
                "total": result.total,
                "page": result.page,
                "page_size": result.size,
                "pages": result.pages
            }
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(e)
        raise InternalServerError()


@router.post("/crm/daily_customer_followups/query")
def query_daily_customer_followups(
    db_session: SessionDep,
    user: CurrentUserDep,
    request: DailyCustomerFollowupQueryRequest,
):
    """
    查询每日客户跟进（红黄绿灯评估明细）
    基于 crm_account_opportunity_assessment，按条件筛选并分页返回。
    """
    try:
        _ = user
        response = crm_account_opportunity_assessment_repo.query_daily_customer_followups(
            session=db_session,
            request=request,
        )
        return {
            "code": 0,
            "message": "success",
            "data": response.model_dump(),
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(e)
        raise InternalServerError()


@router.post("/crm/visit_records/export")
def export_visit_records_to_xlsx(
    db_session: SessionDep,
    user: CurrentUserDep,
    request: VisitRecordQueryRequest,
):
    """
    导出CRM跟进记录到 XLSX 文件
    支持条件查询和分页
    根据当前用户的汇报关系限制数据访问权限
    支持中英文版本导出
    可通过 export_columns 指定导出列，不传或空则导出全部列
    """
    try:
        _require_follow_up_view_gate(db_session, user)
        _require_follow_up_export_permission(db_session, user)

        try:
            export_column_keys = resolve_export_columns(request.export_columns)
        except UnknownVisitRecordExportColumn as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

        # 创建 XLSX 内容
        wb = Workbook()
        ws = wb.active
        ws.title = "visit_records"
        
        # 根据语言参数确定表头和数据内容
        language = request.language or "zh"  # 默认为中文
        ws.append(
            get_export_headers(
                export_column_keys,
                language,
                platform=pick_preferred_push_platform(configured_push_platforms()),
            )
        )
        
        # 使用分页查询循环获取所有数据
        # 限制最大导出10000条记录
        # 如果用户指定了page_size且大于0，则使用用户指定的值（但不超过10000）
        # 否则默认导出最多10000条
        if request.page_size and request.page_size > 0:
            max_export_count = min(request.page_size, 10000)
        else:
            max_export_count = 10000
        page_size = 100  # 每次查询100条（fastapi_pagination的限制）
        current_page = 1
        total_exported = 0
        total_pages = 0
        
        # 循环分页查询并写入数据
        while total_exported < max_export_count:
            # 查询当前页
            export_request = request.model_copy()
            export_request.page = current_page
            export_request.page_size = page_size
            
            result = visit_record_repo.query_visit_records(
                session=db_session,
                request=export_request,
                current_user_id=user.id,
                include_has_recap=False,
            )
            
            # 第一次查询时，获取总数和总页数
            if current_page == 1:
                # 计算需要查询的总页数（不超过最大导出数量）
                total_pages = min((max_export_count + page_size - 1) // page_size, result.pages)
            
            # 如果没有数据，退出循环
            if not result.items:
                break

            # 批量查询商机编号（crm_opportunities.filing_opportunity_number）
            opportunity_ids = list({
                item.opportunity_id
                for item in result.items
                if item.opportunity_id
            })
            filing_number_map: dict[str, str] = {}
            if opportunity_ids:
                opp_rows = db_session.exec(
                    select(
                        CRMOpportunity.unique_id,
                        CRMOpportunity.filing_opportunity_number,
                    ).where(CRMOpportunity.unique_id.in_(opportunity_ids))
                ).all()
                filing_number_map = {
                    unique_id: (filing_number or "")
                    for unique_id, filing_number in opp_rows
                    if unique_id
                }
            
            # 写入当前页的数据
            for item in result.items:
                if total_exported >= max_export_count:
                    break
                filing_number = (
                    filing_number_map.get(item.opportunity_id, "")
                    if item.opportunity_id
                    else ""
                )
                ws.append(
                    sanitize_excel_row(
                        pick_export_row_values(
                            build_export_row(item, filing_number, language),
                            export_column_keys,
                        )
                    )
                )
                total_exported += 1
            
            # 如果当前页数据不足一页，说明已经是最后一页
            if len(result.items) < page_size:
                break
            
            # 如果已经达到需要查询的总页数，退出循环
            if current_page >= total_pages:
                break
            
            current_page += 1
        
        # 准备文件下载
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        
        # 生成文件名（包含语言标识）
        current_time = datetime.now().strftime("%Y%m%d_%H%M%S")
        language_suffix = "_en" if language == "en" else "_zh"
        filename = f"visit_records_export{language_suffix}_{current_time}.xlsx"
        
        # 创建响应
        def iter_xlsx():
            yield output.getvalue()
        
        return StreamingResponse(
            iter_xlsx(),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": f"attachment; filename={filename}",
                "Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            }
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(e)
        raise InternalServerError()


@router.get("/crm/visit_records/filter-options")
def get_visit_record_filter_options(
    db_session: SessionDep,
    user: CurrentUserDep,
    form_type: Optional[Literal["simple", "complete"]] = None,
):
    """
    获取跟进记录查询的过滤选项
    用于前端下拉选择框等
    根据表单类型配置返回相应的字段
    """
    try:
        if not form_type:
            from app.core.config import settings
            form_type = settings.CRM_VISIT_RECORD_FORM_TYPE.value

        visit_record_options = visit_record_repo.get_visit_record_filter_option_values(
            db_session,
            form_type,
        )

        customer_levels = crm_account_repo.get_distinct_customer_levels(db_session)
        field_mapping = get_resolved_field_mapping(
            db_session, report_type="跟进记录过滤选项"
        )
        customer_attributes = build_customer_attribute_options(field_mapping)
        tag_options = crm_account_repo.list_all_distinct_tags(db_session)
        result_data = {
            **visit_record_options,
            "customer_levels": customer_levels,
            "customer_attributes": customer_attributes,
            # 与 customer_attributes 同源（字段映射），不扫拜访表实际数据
            "followup_object_types": list(customer_attributes.keys()),
            "tags": [{"id": tag.id, "name": tag.name} for tag in tag_options],
        }

        return {
            "code": 0,
            "message": "success",
            "data": result_data
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(e)
        raise InternalServerError()


@router.get("/crm/visit_records/{record_id}")
def get_visit_record_by_id(
    db_session: SessionDep,
    user: CurrentUserDep,
    record_id: str,
):
    """
    根据ID获取单个跟进记录详情。
    按当前用户的 OAuth follow_up 权限限制访问。不返回复盘洞察；
    复盘用 GET /crm/visit_records/{record_id}/recap。
    """
    try:
        record = visit_record_repo.get_visit_record_by_id(
            session=db_session,
            record_id=record_id,
            current_user_id=user.id
        )
        
        if not record:
            raise HTTPException(status_code=404, detail="跟进记录不存在或无权限访问")
        
        # 基础数据
        data = record.model_dump()

        if getattr(record, "visit_type", None) == "link":
            data["link_content_status"] = link_content_status_from_card_push(
                getattr(record, "card_push_status", None)
            )

        # 如果是 link 类型的跟进记录，尝试返回从文档中抽取的问答对和风险信息
        try:
            if getattr(record, "visit_type", None) == "link":
                document_content_repo = DocumentContentRepo()
                # visit_record_id 在 DocumentContent 中对应的是 CRM 表里的 record_id 字段
                visit_record_id = getattr(record, "record_id", None)
                if visit_record_id:
                    document_content = document_content_repo.get_by_visit_record_id(
                        session=db_session,
                        visit_record_id=visit_record_id,
                    )
                    if document_content:
                        data["document_qa_pairs"] = document_content.qa_pairs or []
                        data["document_qa_extract_status"] = document_content.qa_extract_status or ""
                        data["document_risk_info"] = document_content.risk_info or ""
                        data["document_risk_extract_status"] = document_content.risk_extract_status or ""
                        data["document_meeting_summary"] = document_content.meeting_summary or ""
                        data["document_summary_status"] = document_content.summary_status or ""
        except Exception as e:
            # 文档信息加载失败不影响主流程，只记录日志
            logger.warning(f"加载文档信息（问答对和风险信息）失败: record_id={record_id}, error={e}")

        return {
            "code": 0,
            "message": "success",
            "data": data,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(e)
        raise InternalServerError()


@router.get("/crm/visit_records/{record_id}/recap")
def get_visit_record_recap(
    request: Request,
    db_session: SessionDep,
    user: CurrentUserDep,
    record_id: str,
):
    """当前用户视角的拜访复盘和销售表现。

    能看这条拜访的人可以打开。这条拜访的个人收件人也可以打开，即使看不到拜访详情。
    个人收件人是记录人、直接汇报上级、抄送和协同人。部门群没有个人名单，群里点开仍要能看这条拜访。
    能看页面的人不因此收到卡片。复盘和表现评价都没有时不查汇报链、不读抽取表。
    记录人和协同人返回销售视角。抄送和其他能看这条拜访的人返回上级视角的业务推进。
    上级视角的人员表现评价只给直接汇报上级和公司级管理人员（biz_admin、sys_admin、executive）。
    只有这份评价、没有业务推进时，其他人得到空页面。
    data.tabs 只有 key 和标题。insight 是业务推进报告，performance 是人员表现评价报告。缺的报告为 null。
    结构化抽取仅记录人本人可见。抽取上的赞或踩只返回当前用户自己的。
    洞察或抽取读取失败时对应字段为空，仍返回 200。
    """
    from sqlmodel import select

    from app.models.crm_sales_visit_records import CRMSalesVisitRecord
    from app.services.visit_record_recap import RecapViewContext, load_visit_record_recap_response

    try:
        record = db_session.exec(
            select(CRMSalesVisitRecord).where(CRMSalesVisitRecord.record_id == record_id)
        ).first()
        if not record:
            raise HTTPException(status_code=404, detail="跟进记录不存在或无权限访问")
        can_see_visit = visit_record_repo._can_view_visit_record(
            session=db_session,
            current_user_id=user.id,
            record=record,
        )
        context = RecapViewContext(db_session, user.id)
        recorder_id = getattr(record, "recorder_id", None)
        is_recorder = context.is_recorder(recorder_id)
        is_collaborator = (not is_recorder) and context.is_collaborative_participant(
            getattr(record, "collaborative_participants", None)
        )
        is_cc = (not is_recorder) and (is_collaborator or not can_see_visit) and context.is_configured_cc(
            recorder_id,
            getattr(record, "recorder_department_id", None),
        )
        if not (can_see_visit or is_recorder or is_collaborator or is_cc):
            if not context.is_reporting_leader(recorder_id):
                raise HTTPException(status_code=404, detail="跟进记录不存在或无权限访问")

        data = load_visit_record_recap_response(
            db_session,
            visit_record_id=getattr(record, "record_id", None) or record_id,
            recorder_id=recorder_id,
            viewer_user_id=user.id,
            is_collaborative_participant=is_collaborator,
            is_configured_cc=is_cc,
            can_see_visit=can_see_visit,
        )
        extract = data.get("extract") if isinstance(data, dict) else None
        if isinstance(extract, dict):
            extract["todo_proposals_status"] = enrich_grouped_items_with_todo_proposals(
                extract.get("items") or {},
                scene=SCENE_VISIT,
                authorization=optional_authorization_from_request(request),
            )
        return {
            "code": 0,
            "message": "success",
            "data": data,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(e)
        raise InternalServerError()


class VisitRecordExtractFeedbackUpdate(BaseModel):
    """一条抽取的点赞点踩。feedback 为 null 时撤销。"""

    unique_id: str = Field(min_length=1, max_length=255)
    feedback: Optional[Literal["up", "down"]] = Field(
        description="up 点赞，down 点踩，null 撤销",
    )
    feedback_comment: Optional[str] = Field(default=None, max_length=500)


def _require_recorder_for_extract(record, user_id) -> None:
    from app.services.visit_record_recap import viewer_can_see_extract

    if not viewer_can_see_extract(user_id, getattr(record, "recorder_id", None)):
        raise HTTPException(status_code=403, detail="仅记录人可操作抽取内容")


@router.post("/crm/visit_records/{record_id}/recap/feedback")
def save_visit_record_extract_item_feedback(
    db_session: SessionDep,
    user: CurrentUserDep,
    record_id: str,
    payload: VisitRecordExtractFeedbackUpdate,
):
    """写入一条结构化抽取的点赞点踩。

    须能访问该拜访，且仅为记录人本人。只更新未删除、未作废的销售视角条目。
    字段名与查询返回一致。找不到条目时 data.ok 为 false。
    """
    from app.services.visit_record_extract_reader import save_visit_record_extract_feedback

    try:
        record = visit_record_repo.get_visit_record_by_id(
            session=db_session,
            record_id=record_id,
            current_user_id=user.id,
        )
        if not record:
            raise HTTPException(status_code=404, detail="跟进记录不存在或无权限访问")
        _require_recorder_for_extract(record, user.id)

        data = save_visit_record_extract_feedback(
            db_session,
            visit_id=getattr(record, "record_id", None) or record_id,
            unique_id=payload.unique_id,
            feedback=payload.feedback,
            feedback_comment=payload.feedback_comment,
            user_id=str(user.id),
        )
        if data is None:
            data = {"unique_id": payload.unique_id.strip(), "ok": False}
        else:
            data = {**data, "ok": True}
        return {
            "code": 0,
            "message": "success",
            "data": data,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(e)
        raise InternalServerError()


class VisitRecordExtractDecisionItem(BaseModel):
    """一条抽取的采纳或拒绝。采纳按类型分开回绑任务 ID 或商机 ID，拒绝可带原因。"""

    unique_id: str = Field(min_length=1, max_length=255)
    action: Literal["adopt", "reject"]
    adopted_todo_id: Optional[str] = Field(
        default=None,
        max_length=255,
        description="可转任务类目采纳时关联的任务 unique_id（如无预建提案走 base-api 创建后回绑）；潜在新商机或拒绝时忽略",
    )
    adopted_opportunity_id: Optional[str] = Field(
        default=None,
        max_length=255,
        description="潜在新商机采纳时关联的商机 unique_id（落库复用 adopted_todo_id 列）；其他类目或拒绝时忽略",
    )
    reject_reason: Optional[str] = Field(
        default=None,
        max_length=1000,
        description="拒绝原因；采纳时忽略",
    )


class VisitRecordExtractDecisionsUpdate(BaseModel):
    """批量采纳或拒绝。同一请求里 unique_id 不能重复。"""

    items: List[VisitRecordExtractDecisionItem] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def unique_items(self) -> "VisitRecordExtractDecisionsUpdate":
        ids = [item.unique_id.strip() for item in self.items]
        if len(ids) != len(set(ids)):
            raise ValueError("unique_id 不能重复")
        return self


@router.post("/crm/visit_records/{record_id}/recap/decisions")
def save_visit_record_extract_item_decisions(
    db_session: SessionDep,
    user: CurrentUserDep,
    record_id: str,
    payload: VisitRecordExtractDecisionsUpdate,
):
    """批量采纳或拒绝结构化抽取。

    须能访问该拜访，且仅为记录人本人。
    与赞踩分开：赞踩只改 feedback，这里只改 status / adopted_todo_id / reject_reason。
    行上保留最新决定，变更前后写入应用日志。找不到的条目在 results 里 ok 为 false。
    """
    from app.services.visit_record_extract_reader import save_visit_record_extract_decisions

    try:
        record = visit_record_repo.get_visit_record_by_id(
            session=db_session,
            record_id=record_id,
            current_user_id=user.id,
        )
        if not record:
            raise HTTPException(status_code=404, detail="跟进记录不存在或无权限访问")
        _require_recorder_for_extract(record, user.id)

        data = save_visit_record_extract_decisions(
            db_session,
            visit_id=getattr(record, "record_id", None) or record_id,
            user_id=str(user.id),
            items=[item.model_dump() for item in payload.items],
        )
        if data is None:
            raise HTTPException(status_code=404, detail="跟进记录不存在或无权限访问")
        return {
            "code": 0,
            "message": "success",
            "data": data,
        }
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as e:
        logger.exception(e)
        raise InternalServerError()


@router.post("/crm/visit_records/{record_id}/recap/items/{unique_id}/promote")
def promote_visit_record_extract_item(
    request: Request,
    db_session: SessionDep,
    user: CurrentUserDep,
    record_id: str,
    unique_id: str,
    payload: ProposalPromoteRequest = Body(default_factory=ProposalPromoteRequest),
):
    """把预建提案更新并接受为正式待办，写回任务编号。无提案时 409。"""
    from app.services.extract_todo_proposals import promote_adopted_item
    from app.services.visit_record_extract_reader import load_active_extract_item

    try:
        record = visit_record_repo.get_visit_record_by_id(
            session=db_session,
            record_id=record_id,
            current_user_id=user.id,
        )
        if not record:
            raise HTTPException(status_code=404, detail="跟进记录不存在或无权限访问")
        _require_recorder_for_extract(record, user.id)
        row = load_active_extract_item(
            db_session,
            getattr(record, "record_id", None) or record_id,
            unique_id,
        )
        if row is None:
            raise HTTPException(status_code=404, detail="抽取条目不存在")
        data = promote_adopted_item(
            db_session,
            SCENE_VISIT,
            row,
            authorization=authorization_from_request(request),
            actor_user_id=str(user.id),
            overrides=payload.model_dump(),
        )
        return {"code": 0, "message": "success", "data": data}
    except HTTPException:
        raise
    except ProposalAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except ProposalMissingError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception(exc)
        raise InternalServerError()


@router.patch("/crm/visit_records/{record_id}")
def supervised_revise_visit_record(
    db_session: SessionDep,
    user: CurrentUserDep,
    record_id: str,
    payload: VisitRecordSupervisedUpdate,
):
    """
    修改拜访记录（OAuth ``POST /permission/check`` → ``sales:follow_up:edit``；
    且在可查看范围内；可改跟进日期、跟进方式、跟进记录、下一步计划；
    录入自然日窗口见 CRM_VISIT_RECORD_REVISE_ENTRY_WINDOW_DAYS（默认仅当日录入），
    每日截止时间见 CRM_VISIT_RECORD_REVISE_DAILY_CUTOFF_TIME（默认无限制））。
    修改后触发 Aldebaran ``crm.visit_record.revised``，由回调重推卡片。
    """
    try:
        reviser_profile = UserProfileRepo().get_by_user_id(db_session, user.id)
        reviser_name = reviser_profile.name if reviser_profile else None

        try:
            record, revision = visit_record_repo.supervised_revise_visit_record(
                db_session,
                record_id=record_id,
                current_user_id=user.id,
                revised_by_name=reviser_name,
                visit_communication_date=payload.visit_communication_date,
                visit_communication_method=payload.visit_communication_method,
                followup_record=payload.followup_record,
                next_steps=payload.next_steps,
            )
        except VisitRecordRevisionError as exc:
            if exc.code == "not_found":
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            if exc.code == "forbidden":
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        aldebaran_triggered = notify_aldebaran_visit_record_revised(
            record_id=record_id,
            revision_seq=revision.revision_seq,
            revised_by_user_id=user.id,
            changes=revision.changes or [],
            db_session=db_session,
        )

        return {
            "code": 0,
            "message": "success",
            "data": VisitRecordSupervisedUpdateResponse(
                record=record,
                revision=_revision_to_response(revision),
                aldebaran_triggered=aldebaran_triggered,
            ).model_dump(),
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(e)
        raise InternalServerError()


@router.get("/crm/visit_records/{record_id}/revisions")
def list_visit_record_revisions(
    db_session: SessionDep,
    user: CurrentUserDep,
    record_id: str,
):
    """查询指定拜访记录的修订历史。"""
    try:
        revisions = visit_record_repo.list_visit_record_revisions(
            db_session,
            record_id=record_id,
            current_user_id=user.id,
        )
        if revisions is None:
            raise HTTPException(status_code=404, detail="跟进记录不存在或无权限访问")
        return {
            "code": 0,
            "message": "success",
            "data": {
                "items": [_revision_to_response(item).model_dump() for item in revisions],
            },
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(e)
        raise InternalServerError()


@router.post("/crm/visit_records/{record_id}/comments")
def update_visit_record_comments(
    db_session: SessionDep,
    user: CurrentUserDep,
    record_id: str,
    payload: VisitRecordCommentsUpdate,
):
    """
    追加或编辑指定跟进记录的评论（comments，JSON数组）。
    - 无 id，或 id 未命中已有条目：追加。type=comment 时 id 由服务端生成；type=task 时 id 可选由前端传入，未传则保持为空
    - 传入已有 id：编辑该条，只更新 content（不改作者、回复关系、类型、创建时间）；只能编辑本人评论，否则返回 400
    - author_id 可不传。传了必须是当前登录用户，否则返回 400。落库 author_id 为当前登录用户
    - 复用跟进记录的权限控制逻辑：无权限/不存在返回 404
    - 支持 reply_to_id 回复已有评论；无效 reply_to_id 返回 400
    - 保存成功后：type=comment 推送提醒，编辑在首行末尾追加「（MM-DD HH:mm 编辑过）」。未指定 recipient_user_ids 时，顶层评论向记录人推送，回复向被回复评论作者推送；指定了非空名单则只发给这些人。type=task 不推送
    """
    try:
        current_user_id_str = str(user.id)
        for c in payload.comments or []:
            if not incoming_author_matches_current_user(c.author_id, current_user_id_str):
                raise HTTPException(
                    status_code=400,
                    detail="存在 author_id 与当前登录用户不一致的评论，禁止代他人提交；请仅附加以本人身份发表的评论。",
                )
        logger.info(
            "update_visit_record_comments start: record_id=%s, user_id=%s, payload_comments_count=%s",
            record_id,
            str(getattr(user, "id", "") or ""),
            len(payload.comments or []),
        )
        try:
            result = visit_record_repo.update_visit_record_comments(
                session=db_session,
                record_id=record_id,
                comments=[c.model_dump() for c in (payload.comments or [])],
                current_user_id=user.id,
            )
        except VisitRecordCommentError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

        if result is None:
            raise HTTPException(status_code=404, detail="跟进记录不存在或无权限访问")
        updated_record, appended_comments, edited_comments = result

        # 保存评论成功后推送提醒（不影响主流程，失败仅记录日志）
        try:
            from app.services.platform_notification_service import platform_notification_service

            record = updated_record
            current_user_id = str(getattr(user, "id", "") or "")
            recorder_user_id = str(getattr(record, "recorder_id", "") or "")
            saved_comments = getattr(record, "comments", None) or []
            comment_by_id: dict[str, dict] = {}
            for raw in saved_comments:
                if not isinstance(raw, dict):
                    continue
                cid = str(raw.get("id") or "").strip()
                if cid:
                    comment_by_id[cid] = raw

            logger.info(
                "update_visit_record_comments saved: record_id=%s, current_user_id=%s, recorder_user_id=%s, saved_comments_count=%s",
                record_id,
                current_user_id,
                recorder_user_id,
                len(saved_comments),
            )

            from app.utils.push_page_urls import build_visit_record_page_url

            jump_url = build_visit_record_page_url(record_id)
            followup_obj = resolve_followup_object_from_record(record)
            title = (
                (followup_obj.object_name if followup_obj else None)
                or getattr(record, "account_name", None)
                or getattr(record, "partner_name", None)
                or ""
            )
            opp = (getattr(record, "opportunity_name", None) or "") or ""
            link_text = comment_subject_label(title, opp) or "跟进记录"

            def _notify_comment(item: dict, *, edited: bool) -> None:
                item_type = str(item.get("type") or "comment").strip().lower()
                if item_type != "comment":
                    return

                comment_preview = str(item.get("content") or "").strip()
                if len(comment_preview) > 200:
                    comment_preview = comment_preview[:197] + "..."

                author_name = str(item.get("author") or "").strip()
                author_name = author_name or str(getattr(user, "name", "") or "").strip()
                author_name = author_name or "有人"
                edited_suffix = ""
                if edited:
                    raw_updated_at = str(item.get("updated_at") or "").strip()
                    try:
                        edited_label = datetime.fromisoformat(raw_updated_at).strftime("%m-%d %H:%M")
                    except Exception:
                        edited_label = raw_updated_at
                    edited_suffix = f"（{edited_label} 编辑过）" if edited_label else "（编辑过）"

                reply_to_id = str(item.get("reply_to_id") or "").strip()
                parent_content = ""
                if reply_to_id:
                    parent = comment_by_id.get(reply_to_id)
                    default_recipient = str((parent or {}).get("author_id") or "").strip()
                    parent_content = str((parent or {}).get("content") or "")
                    notify_kind = "reply_edit" if edited else "reply"
                    body_label = "回复"
                else:
                    default_recipient = recorder_user_id
                    notify_kind = "comment_edit" if edited else "comment"
                    body_label = "评论"
                tail = comment_message_tail(
                    content=comment_preview,
                    parent_content=parent_content,
                    include_parent=bool(reply_to_id),
                    label=body_label,
                )

                recipients = resolve_comment_notify_recipients(
                    specified=payload.recipient_user_ids,
                    default_user_id=default_recipient,
                    current_user_id=current_user_id,
                )
                if not recipients:
                    logger.info(
                        "visit_record_comment notify skipped: record_id=%s, reply_to_id=%s, reason=%s",
                        record_id,
                        reply_to_id or None,
                        "invalid_recipient_or_self_notification",
                    )
                    return
                for recipient_user_id in recipients:
                    header, sentence = comment_notify_lines(
                        author_name=author_name,
                        scene="跟进记录",
                        entity_name=link_text,
                        recipient_user_id=recipient_user_id,
                        addressed_user_id=default_recipient,
                        is_reply=bool(reply_to_id),
                        suffix=edited_suffix,
                    )
                    text = "\n".join([header, sentence, f"[{link_text}]({jump_url})", *tail]) + "\n"
                    platform_notification_service.send_visit_record_comment_notification(
                        db_session,
                        recipient_user_id=recipient_user_id,
                        message_text=text,
                    )
                    logger.info(
                        "visit_record_comment notify sent: record_id=%s, kind=%s, recipient_user_id=%s, author_name=%s",
                        record_id,
                        notify_kind,
                        recipient_user_id,
                        author_name,
                    )

            for item in appended_comments:
                _notify_comment(item, edited=False)
            for item in edited_comments:
                _notify_comment(item, edited=True)
        except Exception as e:
            logger.warning(f"发送跟进记录评论提醒失败（不影响保存评论）：{e}")

        return {"code": 0, "message": "success", "data": {"comments": updated_record.comments or []}}
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(e)
        raise InternalServerError()


@router.post("/crm/fenbeitong/checkins")
def list_fenbeitong_checkins(
    db_session: SessionDep,
    user: CurrentUserDep,
    crmid: Optional[str] = Body(
        None,
        description="纷享销客用户 ID（FSUID）；不传则用当前用户的 crm_user_id",
    ),
    limit: int = Body(10, ge=1, le=50, description="返回条数，默认 10"),
):
    """查询分贝通最近外勤打卡，供填写拜访记录时选择关联打卡。"""
    from app.repositories.user_profile import user_profile_repo
    from app.services.crm_writeback_service import crm_writeback_service

    try:
        resolved_crmid = (crmid or "").strip() or None
        if not resolved_crmid:
            resolved_crmid = user_profile_repo.get_crm_user_id_by_user_id(
                db_session, user.id
            )
        if not resolved_crmid:
            raise HTTPException(
                status_code=400,
                detail="未找到 CRM 用户 ID，请先绑定 crm_user_id 或显式传入 crmid",
            )

        result = crm_writeback_service.client.fetch_fenbeitong_checkins(
            crmid=resolved_crmid, limit=limit
        )
        if not result.get("success"):
            raise HTTPException(
                status_code=502,
                detail=result.get("message") or "查询分贝通外勤打卡失败",
            )
        return {"code": 0, "message": "success", "data": result.get("data") or {}}
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(e)
        raise InternalServerError()


