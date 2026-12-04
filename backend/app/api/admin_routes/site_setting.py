from typing import Dict
from pydantic import BaseModel
from http import HTTPStatus
from fastapi import APIRouter, HTTPException

from app.api.deps import CurrentSuperuserDep, SessionDep
from app.site_settings import SiteSetting, SettingValue, SettingType

router = APIRouter()

# 已迁到专用接口的配置：旧值保留可读，写入要走新接口，否则改了也不生效
RETIRED_SETTINGS = {
    "department_group_chats": (
        "department_group_chats 已迁到部门群绑定，请使用 /notification/group-bindings 维护"
    ),
    "visit_record_push_policy": (
        "visit_record_push_policy 已迁到推送场景策略版本，请使用 /notification/scenes/{scene}/versions "
        "和 /notification/audiences 维护"
    ),
    "report_push_policy": (
        "report_push_policy 已迁到推送场景策略版本，请使用 /notification/scenes/{scene}/versions 维护"
    ),
}


@router.get("/admin/site-settings", response_model=Dict[str, SettingValue])
def site_settings(user: CurrentSuperuserDep):
    return SiteSetting.get_all_settings(force_check_db_cache=True)


class SettingUpdate(BaseModel):
    value: SettingType


@router.put(
    "/admin/site-settings/{setting_name}",
    status_code=HTTPStatus.NO_CONTENT,
    responses={
        HTTPStatus.BAD_REQUEST: {
            "content": {
                "application/json": {
                    "examples": {
                        "invalid_data_type": {
                            "summary": "Invalid data type",
                            "value": {"detail": "title must be of type `str`"},
                        },
                    }
                }
            },
        },
        HTTPStatus.NOT_FOUND: {
            "content": {
                "application/json": {
                    "examples": {
                        "setting_not_found": {
                            "summary": "Setting not found",
                            "value": {"detail": "Setting not found"},
                        },
                    }
                }
            },
        },
    },
)
def update_site_setting(
    session: SessionDep,
    user: CurrentSuperuserDep,
    setting_name: str,
    request: SettingUpdate,
):
    if not SiteSetting.setting_exists(setting_name):
        raise HTTPException(
            status_code=HTTPStatus.NOT_FOUND, detail="Setting not found"
        )
    if setting_name in RETIRED_SETTINGS:
        raise HTTPException(
            status_code=HTTPStatus.BAD_REQUEST, detail=RETIRED_SETTINGS[setting_name]
        )

    try:
        SiteSetting.update_setting(session, setting_name, request.value)
    except ValueError as e:
        raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=str(e))
