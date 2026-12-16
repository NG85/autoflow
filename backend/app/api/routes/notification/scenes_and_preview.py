import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Query

from app.api.deps import CurrentUserDep, SessionDep
from app.api.routes.notification_schemas import (
    NotificationPolicyPreviewRequest,
)

logger = logging.getLogger(__name__)
logger = logging.getLogger("app.api.routes.notification")

from app.platforms.notification_types import (
    PERM_NOTIFICATION_SCENES_PREVIEW as _SCENES_PREVIEW,
    PERM_NOTIFICATION_SCENES_VIEW as _SCENES_VIEW,
)


from app.api.routes.notification.common import (
    _doc,
    _require_known_scene,
    _require_notification_scene_permission,
)

router = APIRouter()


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

