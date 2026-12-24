"""销售周计划与周度报告 API（/api/v1/crm/weekly-plan）。"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query

from app.api.deps import CurrentUserDep, SessionDep
from app.core.config import settings
from app.models.crm_weekly_plan import REPORT_TYPE_FORMAL
from app.schemas.crm_weekly_plan import (
    ExcludeOwnerIn,
    SubmissionWriteIn,
)
from app.services import crm_weekly_plan_form_service as form_service
from app.services import crm_weekly_plan_report_service as report_service
from app.services import crm_weekly_plan_service as core
from app.services.crm_weekly_plan_service import (
    WeeklyPlanError,
    build_viewer,
    create_draft,
    exclude_owner,
    update_draft,
    submit_submission,
)

logger = logging.getLogger(__name__)

def _require_enabled() -> None:
    if not getattr(settings, "SALES_WEEKLY_PLAN_ENABLED", False):
        raise HTTPException(
            status_code=404,
            detail={"code": core.ERR_FEATURE_DISABLED, "message": "销售周计划功能未开启", "fields": {}},
        )


router = APIRouter(tags=["crm", "crm/weekly-plan"], dependencies=[Depends(_require_enabled)])


def _ok(data) -> dict:
    return {"code": 0, "message": "ok", "data": data}


def _http_error(exc: WeeklyPlanError):
    from fastapi import HTTPException

    return HTTPException(status_code=exc.status_code, detail=exc.detail())


# ---- 填写端 -------------------------------------------------------------------

@router.get("/crm/weekly-plan/periods/current")
def get_current_period(db_session: SessionDep, user: CurrentUserDep):
    try:
        viewer = build_viewer(db_session, user)
        return _ok(form_service.current_period_context(db_session, viewer))
    except WeeklyPlanError as exc:
        raise _http_error(exc)


@router.get("/crm/weekly-plan/submissions/mine")
def get_my_submissions(
    db_session: SessionDep,
    user: CurrentUserDep,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    try:
        viewer = build_viewer(db_session, user)
        return _ok(form_service.my_submissions(db_session, viewer, page=page, page_size=page_size))
    except WeeklyPlanError as exc:
        raise _http_error(exc)


@router.get("/crm/weekly-plan/submissions/detail")
def get_submission_detail(
    db_session: SessionDep,
    user: CurrentUserDep,
    period_key: Optional[str] = Query(default=None),
    owner_id: Optional[str] = Query(default=None),
):
    try:
        viewer = build_viewer(db_session, user)
        return _ok(
            form_service.submission_detail(
                db_session, viewer, period_key=period_key, owner_id=owner_id
            )
        )
    except WeeklyPlanError as exc:
        raise _http_error(exc)


@router.post("/crm/weekly-plan/submissions")
def create_submission_draft(
    payload: SubmissionWriteIn,
    db_session: SessionDep,
    user: CurrentUserDep,
    period_key: Optional[str] = Query(default=None),
):
    try:
        viewer = build_viewer(db_session, user)
        if isinstance(payload, dict):
            payload = SubmissionWriteIn(**payload)
        if not isinstance(period_key, str):
            period_key = None
        if period_key and not payload.period_key:
            payload = payload.model_copy(update={"period_key": period_key})
        return _ok(create_draft(db_session, viewer, payload))
    except WeeklyPlanError as exc:
        raise _http_error(exc)


@router.put("/crm/weekly-plan/submissions/{submission_id}")
def update_submission_draft(
    submission_id: str,
    payload: SubmissionWriteIn,
    db_session: SessionDep,
    user: CurrentUserDep,
):
    try:
        viewer = build_viewer(db_session, user)
        return _ok(update_draft(db_session, submission_id, viewer, payload))
    except WeeklyPlanError as exc:
        raise _http_error(exc)


def _is_empty_submission_body(payload: Optional[SubmissionWriteIn]) -> bool:
    if payload is None:
        return True
    return (
        payload.version is None
        and payload.unbilled_amount is None
        and payload.overdue_amount is None
        and payload.outstanding_amount is None
        and payload.received_amount is None
        and payload.plan_status is None
        and payload.plan_status_reason is None
        and not payload.no_support_needed
        and not payload.values_ext
        and not payload.plan_items
        and not payload.support_requests
    )


@router.post("/crm/weekly-plan/submissions/{submission_id}/submit")
def submit_submission_route(
    submission_id: str,
    db_session: SessionDep,
    user: CurrentUserDep,
    payload: Optional[SubmissionWriteIn] = Body(default=None),
):
    try:
        viewer = build_viewer(db_session, user)
        if isinstance(payload, dict):
            payload = SubmissionWriteIn(**payload) if payload else None
        if _is_empty_submission_body(payload):
            payload = None
        return _ok(submit_submission(db_session, submission_id, viewer, payload))
    except WeeklyPlanError as exc:
        raise _http_error(exc)


@router.get("/crm/weekly-plan/submissions/{submission_id}/versions")
def get_submission_versions(submission_id: str, db_session: SessionDep, user: CurrentUserDep):
    try:
        viewer = build_viewer(db_session, user)
        return _ok(core.list_versions(db_session, submission_id, viewer))
    except WeeklyPlanError as exc:
        raise _http_error(exc)


@router.get("/crm/weekly-plan/entities/search")
def search_entities(
    db_session: SessionDep,
    user: CurrentUserDep,
    keyword: str = Query(default=""),
    type: str = Query(default="account"),  # noqa: A002
    limit: int = Query(default=20, ge=1, le=50),
    account_id: Optional[str] = Query(default=None),
):
    try:
        viewer = build_viewer(db_session, user)
        return _ok(
            form_service.entity_search(
                db_session, viewer, keyword=keyword, entity_type=type, limit=limit, account_id=account_id
            )
        )
    except WeeklyPlanError as exc:
        raise _http_error(exc)


# ---- 管理端 -------------------------------------------------------------------

@router.get("/crm/weekly-plan/submissions")
def list_submissions(
    db_session: SessionDep,
    user: CurrentUserDep,
    period_key: Optional[str] = Query(default=None),
    dept_id: Optional[str] = Query(default=None),
    state: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    try:
        viewer = build_viewer(db_session, user)
        return _ok(
            form_service.list_submissions(
                db_session,
                viewer,
                period_key=period_key,
                dept_id=dept_id,
                state=state,
                page=page,
                page_size=page_size,
            )
        )
    except WeeklyPlanError as exc:
        raise _http_error(exc)


@router.get("/crm/weekly-plan/reports")
def get_report(
    db_session: SessionDep,
    user: CurrentUserDep,
    period_key: Optional[str] = Query(default=None),
    scope_type: str = Query(default="leader"),
    scope_id: str = Query(default=""),
    report_type: str = Query(default=REPORT_TYPE_FORMAL),
):
    try:
        viewer = build_viewer(db_session, user)
        period = (
            core.get_period(db_session, period_key)
            if period_key
            else core.get_current_period(db_session)
        )
        return _ok(
            report_service.get_report_detail(
                db_session,
                viewer,
                period_key=period.period_key,
                scope_type=scope_type,
                scope_id=scope_id,
                report_type=report_type,
            )
        )
    except WeeklyPlanError as exc:
        raise _http_error(exc)


@router.get("/crm/weekly-plan/reports/mine")
def get_my_reports(
    db_session: SessionDep,
    user: CurrentUserDep,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    scope_type: Optional[str] = Query(default=None),
):
    try:
        viewer = build_viewer(db_session, user)
        return _ok(
            report_service.reports_mine(
                db_session, viewer, page=page, page_size=page_size, scope_type=scope_type
            )
        )
    except WeeklyPlanError as exc:
        raise _http_error(exc)


@router.get("/crm/weekly-plan/support-requests")
def list_support_requests(
    db_session: SessionDep,
    user: CurrentUserDep,
    period_key: Optional[str] = Query(default=None),
    dept_id: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
):
    try:
        viewer = build_viewer(db_session, user)
        return _ok(
            form_service.support_requests_query(
                db_session, viewer, period_key=period_key, dept_id=dept_id, page=page, page_size=page_size
            )
        )
    except WeeklyPlanError as exc:
        raise _http_error(exc)


@router.get("/crm/weekly-plan/periods/{period_key}/missing-owners")
def get_missing_owners(
    period_key: str,
    db_session: SessionDep,
    user: CurrentUserDep,
    dept_id: Optional[str] = Query(default=None),
):
    try:
        viewer = build_viewer(db_session, user)
        return _ok(form_service.missing_owners(db_session, viewer, period_key, dept_id=dept_id))
    except WeeklyPlanError as exc:
        raise _http_error(exc)


@router.post("/crm/weekly-plan/periods/{period_key}/owners/{owner_id}/exclude")
def exclude_owner_route(
    period_key: str,
    owner_id: str,
    payload: ExcludeOwnerIn,
    db_session: SessionDep,
    user: CurrentUserDep,
):
    try:
        viewer = build_viewer(db_session, user)
        if not viewer.is_admin:
            raise WeeklyPlanError(403, core.ERR_FORBIDDEN, "仅运营 / 管理员可标注排除")
        return _ok(exclude_owner(db_session, period_key, owner_id, payload.reason))
    except WeeklyPlanError as exc:
        raise _http_error(exc)
