import logging
from typing import Any, Callable, Dict, Literal, Optional

from fastapi import APIRouter, HTTPException, Query

from app.api.deps import CurrentUserDep, SessionDep
from app.api.routes.notification_schemas import (
    NotificationCcRuleCreateRequest,
    NotificationCcRuleUpdateRequest,
    NotificationGroupBindingCreateRequest,
    NotificationGroupBindingUpdateRequest,
    NotificationPreferenceUpdateRequest,
)

logger = logging.getLogger(__name__)
logger = logging.getLogger("app.api.routes.notification")

from app.platforms.notification_types import (
    PERM_NOTIFICATION_POLICY_EDIT as _POLICY_EDIT,
    PERM_NOTIFICATION_SCENES_VIEW as _SCENES_VIEW,
)


from app.api.routes.notification.common import (
    _doc,
    _require_notification_scene_permission,
    _require_policy_edit,
    _require_scenes_view,
)

router = APIRouter()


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

