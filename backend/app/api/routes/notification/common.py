import logging
from typing import Any, Callable, Dict, Optional
from uuid import UUID

from fastapi import HTTPException

from app.api.deps import CurrentUserDep

logger = logging.getLogger(__name__)
logger = logging.getLogger("app.api.routes.notification")



from app.api.routes.notification._compat import notification_routes_module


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


def _user_has_function_permission(user_id: UUID, permission: str) -> bool:
    from app.services.oauth_service import oauth_client

    result = oauth_client.check_function_permission(
        user_id=user_id,
        permission=permission,
    )
    return bool(result.get("function_allowed") or result.get("allowed"))


def _require_notification_scene_permission(user: CurrentUserDep, permission: str, detail: str) -> None:
    if not notification_routes_module()._user_has_function_permission(user.id, permission):
        raise HTTPException(status_code=403, detail=detail)


def _require_known_scene(scene: str) -> None:
    from app.services.notification_registry import get_registration

    if get_registration(scene) is None:
        raise HTTPException(status_code=404, detail=f"unknown scene: {scene}")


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

