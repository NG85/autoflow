import logging
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, HTTPException, Query

from app.api.deps import CurrentUserDep, SessionDep

logger = logging.getLogger(__name__)
logger = logging.getLogger("app.api.routes.notification")

from app.platforms.notification_types import (
    PERM_NOTIFICATION_DELIVERIES_RETRY as _DELIVERIES_RETRY,
    PERM_NOTIFICATION_DELIVERIES_VIEW as _DELIVERIES_VIEW,
)


from app.api.routes.notification.common import (
    _doc,
    _require_notification_scene_permission,
)

router = APIRouter()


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

