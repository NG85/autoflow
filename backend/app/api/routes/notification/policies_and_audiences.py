import logging

from fastapi import APIRouter, HTTPException

from app.api.deps import CurrentUserDep, SessionDep
from app.api.routes.notification_schemas import (
    NotificationAudienceCreateRequest,
    NotificationAudienceVersionCreateRequest,
    NotificationCutoverUpdateRequest,
    NotificationForkAudienceRequest,
    NotificationPolicyVersionCreateRequest,
    NotificationVersionActivateRequest,
)

logger = logging.getLogger(__name__)
logger = logging.getLogger("app.api.routes.notification")

from app.platforms.notification_types import (
    PERM_NOTIFICATION_POLICY_EDIT as _POLICY_EDIT,
    PERM_NOTIFICATION_SCENES_VIEW as _SCENES_VIEW,
)


from app.api.routes.notification.common import (
    _doc,
    _policy_write_call,
    _require_known_scene,
    _require_notification_scene_permission,
    _require_policy_edit,
    _require_scenes_view,
)

router = APIRouter()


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

