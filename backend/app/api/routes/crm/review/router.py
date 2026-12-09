"""CRM 复盘（Review）HTTP 路由；路径均为完整 ``/crm/...`` URL。"""

import json
import logging
from typing import Any, Dict, List, Literal, Optional, Union
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from llama_index.core.base.llms.types import ChatMessage, MessageRole
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, inspect as sa_inspect, text
from sqlalchemy.orm import load_only
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlmodel import Session, select

from app.api.routes.chat import (
    _build_chat_review_detail,
    _resolve_chat_id,
    _wrap_billing_stream,
)
from app.rag.chat.stream_protocol import encode_chat_stream
from app.api.deps import CurrentUserDep, OptionalUserDep, SessionDep
from app.core.config import settings
from app.api.routes.crm.models import (
    MyLatestReviewSessionOut,
    ReviewBranchSnapshotMergeFromCacheOut,
    ReviewBranchSnapshotSubmitIn,
    ReviewCxoReportOut,
    ReviewBranchSnapshotSubmitOut,
    ReviewOppBranchSnapshotsQueryIn,
    ReviewSessionForecastRecalcOut,
    ReviewSessionHistoryItemOut,
    ReviewSessionHistoryListOut,
    ReviewSessionInsightDetailOut,
    ReviewSessionInsightItemBaseOut,
    ReviewSessionInsightItemOut,
    ReviewSessionInsightRiskOpportunityOut,
    ReviewSessionInsightRiskPartOut,
    ReviewSessionInsightsBasicOut,
    ReviewSessionInsightsOut,
    ReviewSessionKpiMetricOut,
    ReviewSessionKpiMetricsOut,
    ReviewSessionPhaseUpdateIn,
    ReviewSessionProgressCategoryGroupBasicOut,
    ReviewSessionProgressCategoryGroupOut,
    ReviewSessionRiskInsightItemBasicOut,
    ReviewSubmitButtonClickAuditOut,
    ReviewOppAuditLogListOut,
    ReviewSnapshotFilterEnumsOut,
    ReviewSnapshotGroupDataQueryIn,
    ReviewSnapshotGroupsOut,
    ReviewSnapshotGroupsQueryIn,
)
from app.models.chat import ChatType
from app.models.crm_review import (
    CRMReviewAttendee,
    CRMReviewOppRiskProgress,
    CRMReviewRiskOpportunityRelation,
    CRMReviewSession,
)
from app.models.company_competitor import CompanyCompetitor
from app.models.crm_forecast_type_mappings import CRMForecastTypeMapping
from app.models.crm_system_configurations import CRMSystemConfiguration
from app.rag.chat.chat_flow import ChatFlow
from app.rag.chat.chat_service import get_final_chat_result
from app.rag.types import CrmDataType
from app.repositories.crm_review_attendee import crm_review_attendee_repo
from app.repositories.crm_review_cxo_report import crm_review_cxo_report_repo
from app.repositories.crm_review_kpi_metrics import crm_review_kpi_metrics_repo
from app.repositories.crm_review_session import crm_review_session_repo
from app.services.crm_review_service import crm_review_service
from app.services.feishu_billing_facade import (
    BillingScenario,
    check_billing_quota,
    is_scenario_enabled,
    raise_feature_not_enabled,
    raise_insufficient_quota,
    report_billing_usage,
)
from app.policies.review_session_access import (
    ReviewSessionViewScope,
    apply_review_session_list_filter,
    count_review_sessions_matching_scope,
    get_cached_review_session_view_scope,
    review_session_list_type_predicate,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["crm", "crm/review"])

_SPECIAL_REASON_TENANT_KEYS = ("up-pharma",)

_REASON_OPTIONS_CONFIG_TYPE_TO_STAGE = {
    "LostOrderReason": "丢单",
    "CancellationReason": "取消",
}


def _rollback_db_session_on_query_error(db_session: Session, exc: Exception, context: str) -> None:
    logger.warning("%s, skip and continue: %s", context, exc)
    try:
        db_session.rollback()
    except Exception:
        logger.exception("Failed to rollback db session after query error: %s", context)


def _db_table_exists(db_session: Session, table_name: str) -> bool:
    try:
        return bool(sa_inspect(db_session.get_bind()).has_table(table_name))
    except Exception as exc:
        logger.warning("Failed to check table existence for %s: %s", table_name, exc)
        return False


def _load_reason_options_by_stage(db_session: Session) -> dict[str, list[dict[str, Any]]]:
    if not _db_table_exists(db_session, CRMSystemConfiguration.__tablename__):
        return {}
    try:
        rows = db_session.exec(
            select(
                CRMSystemConfiguration.config_type,
                CRMSystemConfiguration.config_key,
                CRMSystemConfiguration.config_value,
            )
            .where(
                CRMSystemConfiguration.config_type.in_(
                    list(_REASON_OPTIONS_CONFIG_TYPE_TO_STAGE.keys())
                ),
                CRMSystemConfiguration.is_active.is_(True),
            )
            .order_by(CRMSystemConfiguration.config_type, CRMSystemConfiguration.config_value)
        ).all()
    except (ProgrammingError, OperationalError) as exc:
        _rollback_db_session_on_query_error(
            db_session,
            exc,
            "Failed to load lost/cancellation reason options from crm_system_configurations",
        )
        return {}
    reason_options_by_stage: dict[str, list[dict[str, Any]]] = {}
    for config_type, config_key, config_value in rows:
        stage = _REASON_OPTIONS_CONFIG_TYPE_TO_STAGE.get(str(config_type or "").strip())
        if not stage:
            continue
        label = str(config_key or "").strip()
        if not label:
            continue
        try:
            value = int(str(config_value or "").strip())
        except (TypeError, ValueError):
            continue
        reason_options_by_stage.setdefault(stage, []).append({"value": value, "label": label})
    for stage_options in reason_options_by_stage.values():
        stage_options.sort(key=lambda item: item["value"])
    return reason_options_by_stage


def _load_company_competitors(db_session: Session) -> list[dict[str, Any]]:
    if not _db_table_exists(db_session, CompanyCompetitor.__tablename__):
        return []
    try:
        competitor_rows = db_session.exec(
            select(CompanyCompetitor.id, CompanyCompetitor.name).order_by(CompanyCompetitor.name)
        ).all()
    except (ProgrammingError, OperationalError) as exc:
        _rollback_db_session_on_query_error(
            db_session,
            exc,
            "Failed to load company competitors",
        )
        return []
    return [
        {"id": str(row_id), "name": row_name}
        for row_id, row_name in competitor_rows
        if row_id
    ]


def _build_special_reason_options_by_tenant(db_session: Session) -> dict[str, dict[str, Any]]:
    reason_options_by_stage = _load_reason_options_by_stage(db_session)
    # 无丢单/取消配置即非 up-pharma 环境，无需再查 company_competitor 表
    if not reason_options_by_stage:
        return {}
    company_competitors = _load_company_competitors(db_session)
    return {
        tenant: {
            "reason_options_by_stage": reason_options_by_stage,
            "company_competitors": company_competitors,
        }
        for tenant in _SPECIAL_REASON_TENANT_KEYS
    }


def _check_sia_quota_or_raise() -> None:
    if not is_scenario_enabled(BillingScenario.REVIEW_SIA_CHAT):
        raise_feature_not_enabled(BillingScenario.REVIEW_SIA_CHAT)
    quota_ok, quota_msg, _ = check_billing_quota(BillingScenario.REVIEW_SIA_CHAT)
    if not quota_ok:
        raise_insufficient_quota(quota_msg)


def _report_sia_usage(user: Any, review_detail: str) -> None:
    report_billing_usage(
        BillingScenario.REVIEW_SIA_CHAT,
        review_detail=review_detail,
        operator_user_id=getattr(user, "id", None),
    )


def _get_session_attendee_or_403(
    db_session: SessionDep,
    *,
    session_id: str,
    user: CurrentUserDep,
) -> CRMReviewAttendee:
    attendee = crm_review_attendee_repo.get_by_session_and_user_id(
        db_session, session_id=session_id, user_id=str(user.id)
    )
    if not attendee:
        raise HTTPException(status_code=403, detail="user is not attendee of this review session")
    return attendee


def _require_session_leader_or_viewer(
    db_session: SessionDep,
    *,
    session_id: str,
    user: CurrentUserDep,
    detail: str,
    view_scope_cache: Optional[Dict[str, ReviewSessionViewScope]] = None,
) -> Optional[CRMReviewAttendee]:
    session = crm_review_session_repo.get_by_unique_id(db_session, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="review session not found")
    scope = get_cached_review_session_view_scope(db_session, user, view_scope_cache)
    if scope.can_access_session_as_viewer(session.department_id):
        return None
    attendee = _get_session_attendee_or_403(db_session, session_id=session_id, user=user)
    is_leader = bool(getattr(attendee, "is_leader", False))
    if not is_leader:
        raise HTTPException(status_code=403, detail=detail)
    return attendee


def _use_main_baseline_when_opportunity_ids(snapshot_filters: Optional[Dict[str, Any]]) -> bool:
    """Auto switch to main+baseline when request narrows by opportunity_ids."""
    if not isinstance(snapshot_filters, dict):
        return False
    raw_ids = snapshot_filters.get("opportunity_ids")
    if not isinstance(raw_ids, list):
        return False
    return any(str(x or "").strip() for x in raw_ids)


@router.post("/crm/review/sessions/{session_id}/my-opp-branch-snapshots")
def query_my_review_opp_branch_snapshots(
    session_id: str,
    request: ReviewOppBranchSnapshotsQueryIn,
    db_session: SessionDep,
    user: CurrentUserDep,
):
    """
    商机快照分页列表（不分组）。
    - 返回结构与 ``snapshot-group-data`` 一致，只是没有 ``group_by`` / ``group_key``；另含 ``forecast_type_amount_totals``、``forecast_amount_total``、``closed_won_amount``（当前筛选条件下全量金额、已成单金额，以及排除已成单后的按预测类型拆分）。
    - session 访问：须为参会人，或有 ``biz:weekly_decision:view`` 且该 session 落于 data-scope 可见范围（global→全公司；``org_team_sub`` 等团队范围→本部门及下属；``self_owner`` 仅参会）。
    - session 内数据：普通参会成员（非 leader）仅本人；负责人看全部；非参会人以 viewer 身份进入且在可见范围内时看全部参会成员。支持筛选、排序、字段级别；``snapshot_filters`` 支持按客户筛选（``account_ids``/``account_names``，或别名 ``customer_ids``/``customer_names``）；``sorts`` 未传或空时默认：负责人 → 预测类型 → 金额（降序）。
    - 当 ``snapshot_filters.opportunity_ids`` 非空时，自动切到主表 + T2 baseline 口径查询；否则保持原 cache 可编辑口径。
    - 排序：请求体 ``sorts`` 为按优先级排列的多字段排序。
    - 需要 session 信息、提交统计时请先调 ``snapshot-groups``。
    """
    sorts_arg = (
        [(s.field, s.direction) for s in request.sorts] if request.sorts is not None else None
    )
    if _use_main_baseline_when_opportunity_ids(request.snapshot_filters):
        return crm_review_service.query_session_main_baseline_branch_snapshots(
            db_session,
            session_id=session_id,
            user_id=str(user.id),
            page=request.page,
            size=request.size,
            fields_level=request.fields_level,
            sorts=sorts_arg,
            snapshot_filters=request.snapshot_filters,
            snapshot_unique_ids=None,
        )
    return crm_review_service.get_my_edit_page_data(
        db_session,
        session_id=session_id,
        user_id=str(user.id),
        page=request.page,
        size=request.size,
        fields_level=request.fields_level,
        sorts=sorts_arg,
        snapshot_filters=request.snapshot_filters,
    )


@router.post("/crm/review/sessions/{session_id}/baseline-opp-branch-snapshots")
def query_session_main_baseline_opp_branch_snapshots(
    session_id: str,
    request: ReviewOppBranchSnapshotsQueryIn,
    db_session: SessionDep,
    user: CurrentUserDep,
):
    """
    主表 ``crm_review_opp_branch_snapshot`` + T2 baseline 口径的分页列表（只读）。
    - 返回结构与 ``my-opp-branch-snapshots`` 一致（含 ``forecast_type_amount_totals``、``forecast_amount_total``、``closed_won_amount``），业务槽位 ``forecast_type/forecast_amount/opportunity_stage/expected_closing_date`` 映射为 baseline 列。
    - session 访问与 session 内数据规则同 ``my-opp-branch-snapshots``。
    - 前端常用调用链：先调 risk/KPI 等关联接口拿 ``opportunity_id``，再传 ``snapshot_filters.opportunity_ids`` 到本接口取主表 baseline 字段。
    - 示例筛选：``{"snapshot_filters": {"opportunity_ids": ["oppA", "oppB"]}}``。
    """
    sorts_arg = (
        [(s.field, s.direction) for s in request.sorts] if request.sorts is not None else None
    )
    return crm_review_service.query_session_main_baseline_branch_snapshots(
        db_session,
        session_id=session_id,
        user_id=str(user.id),
        page=request.page,
        size=request.size,
        fields_level=request.fields_level,
        sorts=sorts_arg,
        snapshot_filters=request.snapshot_filters,
        snapshot_unique_ids=None,
    )


@router.post("/crm/review/sessions/{session_id}/kpi-metrics/{kpi_metric_unique_id}/opp-branch-snapshots")
def query_kpi_related_review_opp_branch_snapshots(
    session_id: str,
    kpi_metric_unique_id: str,
    request: ReviewOppBranchSnapshotsQueryIn,
    db_session: SessionDep,
    user: CurrentUserDep,
):
    """
    KPI 关联商机快照分页列表（不分组，主表 + baseline）。
    - 返回结构与 ``baseline-opp-branch-snapshots`` 一致；实现上等价于在该接口的查询基础上追加 KPI 关联 ``snapshot_unique_id`` 约束。
    - session 访问与 session 内数据规则同 ``my-opp-branch-snapshots``；数据范围限定为该 KPI 行关联到的快照集合。
    - 前端若已拿到 ``kpi_metric_unique_id``，直接调用本接口；若仅有 ``opportunity_id`` 集合，调用 ``baseline-opp-branch-snapshots`` 更直接。
    """
    sorts_arg = (
        [(s.field, s.direction) for s in request.sorts] if request.sorts is not None else None
    )
    return crm_review_service.get_kpi_related_edit_page_data(
        db_session,
        session_id=session_id,
        kpi_metric_unique_id=kpi_metric_unique_id,
        user_id=str(user.id),
        page=request.page,
        size=request.size,
        fields_level=request.fields_level,
        sorts=sorts_arg,
        snapshot_filters=request.snapshot_filters,
    )


@router.post("/crm/review/sessions/{session_id}/kpi-metrics/{kpi_metric_unique_id}/snapshot-groups")
def query_kpi_related_review_snapshot_groups(
    session_id: str,
    kpi_metric_unique_id: str,
    request: ReviewSnapshotGroupsQueryIn,
    db_session: SessionDep,
    user: CurrentUserDep,
) -> ReviewSnapshotGroupsOut:
    """
    KPI 关联商机分组汇总（不含分组明细行，主表 + baseline）。
    - 返回结构与 ``snapshot-groups`` 一致；数据范围限定为该 KPI 在关联表中的快照集合。
    - 与 ``baseline-opp-branch-snapshots`` 同源，差异仅在于自动附加 KPI 关联快照约束。
    """
    sorts_arg = (
        [(s.field, s.direction) for s in request.sorts] if request.sorts is not None else None
    )
    data = crm_review_service.list_kpi_related_snapshot_groups(
        db_session,
        session_id=session_id,
        kpi_metric_unique_id=kpi_metric_unique_id,
        user_id=str(user.id),
        group_by=request.group_by,
        sorts=sorts_arg,
        snapshot_filters=request.snapshot_filters,
    )
    return ReviewSnapshotGroupsOut.model_validate(data)


@router.post("/crm/review/sessions/{session_id}/kpi-metrics/{kpi_metric_unique_id}/snapshot-group-data")
def query_kpi_related_review_snapshot_group_data(
    session_id: str,
    kpi_metric_unique_id: str,
    request: ReviewSnapshotGroupDataQueryIn,
    db_session: SessionDep,
    user: CurrentUserDep,
):
    """
    KPI 关联商机某一分组下的快照分页列表（主表 + baseline）。
    - 返回结构与 ``snapshot-group-data`` 一致；数据范围限定为该 KPI 在关联表中的快照集合。
    - 与 ``baseline-opp-branch-snapshots`` 同源（主表 + baseline），可直接复用同一套筛选/排序参数。
    """
    sorts_arg = (
        [(s.field, s.direction) for s in request.sorts] if request.sorts is not None else None
    )
    return crm_review_service.query_kpi_related_snapshot_group_data(
        db_session,
        session_id=session_id,
        kpi_metric_unique_id=kpi_metric_unique_id,
        user_id=str(user.id),
        group_by=request.group_by,
        group_key=request.group_key,
        page=request.page,
        size=request.size,
        fields_level=request.fields_level,
        sorts=sorts_arg,
        snapshot_filters=request.snapshot_filters,
    )


@router.post("/crm/review/sessions/{session_id}/snapshot-groups")
def query_review_snapshot_groups(
    session_id: str,
    request: ReviewSnapshotGroupsQueryIn,
    db_session: SessionDep,
    user: CurrentUserDep,
) -> ReviewSnapshotGroupsOut:
    """
    分组汇总：各分组的 key、名称、数量，以及本次 review 的信息、提交统计、是否可编辑等（不含明细行）。
    - session 访问：须为参会人，或有 ``biz:weekly_decision:view`` 且该 session 落于可见部门范围（规则同 ``/crm/review/my/latest-session``）。
    - session 内数据：普通参会成员（含非 leader）仅本人；负责人看全部；非参会人以 viewer 身份进入且在可见范围内时看全部参会成员。
    - ``group_by``：owner / forecast_type / opportunity_stage。
    - 可先筛选再分组；``sorts`` 仅第一项用于分组行顺序，未传或空则按分组键升序。
    """
    sorts_arg = (
        [(s.field, s.direction) for s in request.sorts] if request.sorts is not None else None
    )
    data = crm_review_service.list_snapshot_groups(
        db_session,
        session_id=session_id,
        user_id=str(user.id),
        group_by=request.group_by,
        sorts=sorts_arg,
        snapshot_filters=request.snapshot_filters,
    )
    return ReviewSnapshotGroupsOut.model_validate(data)


@router.post("/crm/review/sessions/{session_id}/snapshot-group-data")
def query_review_snapshot_group_data(
    session_id: str,
    request: ReviewSnapshotGroupDataQueryIn,
    db_session: SessionDep,
    user: CurrentUserDep,
):
    """
    某一分组下的商机快照分页列表。session 访问与 session 内数据规则同 ``snapshot-groups``。
    - ``group_key``：按负责人传 owner_id；按预测/阶段传字段值，空值用 ``__EMPTY__``。
    - 含 ``forecast_type_amount_totals``、``forecast_amount_total``、``closed_won_amount``：在当前 ``group_by``/``group_key`` 及 ``snapshot_filters`` 下，该分组内全量金额、已成单金额，以及排除已成单后的按预测类型拆分（非当前页）。
    - 当 ``snapshot_filters.opportunity_ids`` 非空时，自动切到主表 + T2 baseline 口径查询；否则保持原 cache 可编辑口径。
    - 支持筛选、排序、字段级别；``sorts`` 未传或空时默认：负责人 → 预测类型 → 金额（降序）。
    """
    sorts_arg = (
        [(s.field, s.direction) for s in request.sorts] if request.sorts is not None else None
    )
    if _use_main_baseline_when_opportunity_ids(request.snapshot_filters):
        return crm_review_service.query_session_main_baseline_snapshot_group_data(
            db_session,
            session_id=session_id,
            user_id=str(user.id),
            group_by=request.group_by,
            group_key=request.group_key,
            page=request.page,
            size=request.size,
            fields_level=request.fields_level,
            sorts=sorts_arg,
            snapshot_filters=request.snapshot_filters,
            snapshot_unique_ids=None,
        )
    return crm_review_service.query_snapshot_group_data(
        db_session,
        session_id=session_id,
        user_id=str(user.id),
        group_by=request.group_by,
        group_key=request.group_key,
        page=request.page,
        size=request.size,
        fields_level=request.fields_level,
        sorts=sorts_arg,
        snapshot_filters=request.snapshot_filters,
    )


@router.get("/crm/review/sessions/{session_id}/opportunities/{opportunity_id}/risk-progress")
def query_review_opportunity_risk_progress_details(
    session_id: str,
    opportunity_id: str,
    db_session: SessionDep,
    user: CurrentUserDep,
):
    """
    单个商机详情：风险/进展/机会摘要/机会诉求洞察明细（条数 + 列表）+ snapshot 基础信息。
    record_type 包含：RISK、PROGRESS、OPP_SUMMARY、OPP_REQS_INSIGHT。
    仅当该商机在本次 review 对你可见时返回，否则 404。
    """
    return crm_review_service.get_opportunity_risk_progress_details(
        db_session,
        session_id=session_id,
        user_id=str(user.id),
        opportunity_id=opportunity_id,
    )


@router.get(
    "/crm/review/sessions/{session_id}/opportunities/{opportunity_id}/audit-logs",
    response_model=ReviewOppAuditLogListOut,
)
def query_review_opportunity_audit_logs(
    session_id: str,
    opportunity_id: str,
    db_session: SessionDep,
    user: CurrentUserDep,
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=100),
):
    """
    查询指定商机在本次 review 中的变更审计记录。

    通过 ``session_id`` 得到 ``snapshot_period``，再按 ``(opportunity_id, snapshot_period)``
    唯一索引定位快照行，解析出 ``snapshot_unique_id`` 后匹配 audit。
    """
    data = crm_review_service.get_opportunity_audit_logs(
        db_session,
        session_id=session_id,
        user_id=str(user.id),
        opportunity_id=opportunity_id,
        page=page,
        size=size,
    )
    return ReviewOppAuditLogListOut.model_validate(data)


@router.get(
    "/crm/review/sessions/{session_id}/branch-snapshots/{snapshot_unique_id}/audit-logs",
    response_model=ReviewOppAuditLogListOut,
)
def query_review_snapshot_audit_logs(
    session_id: str,
    snapshot_unique_id: str,
    db_session: SessionDep,
    user: CurrentUserDep,
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=100),
):
    """
    查询指定分支快照（``snapshot_unique_id``）在本次 review 中的变更审计记录。

    audit 表以 ``snapshot_unique_id`` 为粒度记录变更（``attempted_updates`` /
    ``changed_snapshot_unique_ids`` / merge ``ops`` 中的 ``main_unique_id``、``cache_unique_id``，与主表一致）。
    每条记录包含：变更时间、操作人、变更类型，以及字段级修改前后值。
    仅当该快照行在本次 review 对你可见时返回，否则 404。
    """
    data = crm_review_service.get_snapshot_audit_logs(
        db_session,
        session_id=session_id,
        user_id=str(user.id),
        snapshot_unique_id=snapshot_unique_id,
        page=page,
        size=size,
    )
    return ReviewOppAuditLogListOut.model_validate(data)


@router.get("/crm/opportunities/{opportunity_id}/detail")
def query_review_opportunity_detail(
    opportunity_id: str,
    db_session: SessionDep,
    user: CurrentUserDep,
    session_id: Optional[str] = Query(default=None, description="可选：指定 review session_id"),
):
    """
    查询指定商机详情（风险/进展/机会摘要/机会诉求洞察 + snapshot 基础信息）。
    - 传 ``session_id``：按指定 review session 查询，并校验当前用户对该 session 的可见范围。
    - 不传 ``session_id``：在可见 review session 范围内，从 ``crm_review_opp_risk_progress`` 取该商机最新一条
      （RISK / PROGRESS / OPP_SUMMARY / OPP_REQS_INSIGHT），用其 ``session_id`` 与
      ``snapshot_period`` 作为上下文。匹配到后返回该商机在该周期下的完整风险/进展详情，
      **不再按普通参会人「只看自己快照」裁剪**。
      若尚无上述风险/进展类记录，则回退为仅读商机主表并返回空明细（``snapshot_period`` 可能为空）；
      ``forecast_amount`` 取 ``crm_system_configurations`` 中 ``CalculationFieldMapping.acv_field``
      映射的商机字段（默认 ``estimated_tcv``）。
    - ``snapshot_basic`` 含 ``opportunity_id``、``account_id``（客户）等字段。
    """
    return crm_review_service.get_opportunity_risk_progress_details_by_latest_session(
        db_session,
        opportunity_id=opportunity_id,
        session_id=session_id,
        user_id=str(user.id),
    )


@router.get("/crm/review/my/latest-session")
def query_my_latest_review_session(
    db_session: SessionDep,
    user: CurrentUserDep,
) -> MyLatestReviewSessionOut:
    """
    当前用户参与的、汇报日最新的一场 review 的 session id；没有则为 null。
    返回 ``lead_analysis`` / ``legacy_long`` 全部，以及 ``sales_update`` 且 stage 不等于 completed 的记录；
    可见范围为 global 时只返回 ``lead_analysis``，以及 ``cxo`` 且 ``department_id`` 为 ``__COMPANY__`` 的记录。
    可见范围由 ``biz_weekly_decision`` data-scope 决定：global 看全公司；``org_team_sub`` 等团队范围看本部门及下属；``self_owner`` 仅本人参会。
    """
    scope_cache: Dict[str, ReviewSessionViewScope] = {}
    scope = get_cached_review_session_view_scope(db_session, user, scope_cache)
    stmt = apply_review_session_list_filter(
        select(CRMReviewSession),
        scope,
        str(user.id),
    ).where(review_session_list_type_predicate(scope))
    row = db_session.exec(
        stmt.order_by(CRMReviewSession.report_date.desc(), CRMReviewSession.create_time.desc()).limit(1)
    ).first()
    if not row:
        return MyLatestReviewSessionOut(review_session_id=None, session_type=None)
    return MyLatestReviewSessionOut(
        review_session_id=str(row.unique_id),
        session_type=row.session_type,
    )


@router.get("/crm/review/my/sessions/history")
def query_my_review_session_history(
    db_session: SessionDep,
    user: CurrentUserDep,
    page: int = 1,
    size: int = 20,
) -> ReviewSessionHistoryListOut:
    """
    当前用户参与过的 review 列表（分页），从新到旧。``size`` 最大 200。
    返回 ``lead_analysis`` / ``legacy_long`` 全部，以及 ``sales_update`` 且 stage 不等于 completed 的记录；
    可见范围为 global 时只返回 ``lead_analysis``，以及 ``cxo`` 且 ``department_id`` 为 ``__COMPANY__`` 的记录。
    可见范围由 ``biz_weekly_decision`` data-scope 决定：global 看全公司；``org_team_sub`` 等团队范围看本部门及下属；``self_owner`` 仅本人参会。
    """
    page = max(int(page or 1), 1)
    size = max(min(int(size or 20), 200), 1)
    offset = (page - 1) * size
    scope_cache: Dict[str, ReviewSessionViewScope] = {}
    scope = get_cached_review_session_view_scope(db_session, user, scope_cache)

    base_stmt = apply_review_session_list_filter(
        select(CRMReviewSession),
        scope,
        str(user.id),
    ).where(review_session_list_type_predicate(scope))
    total = count_review_sessions_matching_scope(
        db_session,
        scope,
        str(user.id),
        extra_where=review_session_list_type_predicate(scope),
    )
    rows = db_session.exec(
        base_stmt.order_by(
            CRMReviewSession.report_date.desc(),
            CRMReviewSession.create_time.desc(),
        )
        .offset(offset)
        .limit(size)
    ).all()

    items: List[ReviewSessionHistoryItemOut] = [
        ReviewSessionHistoryItemOut(
            session_id=str(r.unique_id),
            session_name=r.session_name,
            department_name=r.department_name,
            period=str(r.period),
            period_start=r.period_start,
            period_end=r.period_end,
            stage=str(r.stage),
            review_phase=r.review_phase,
            report_date=r.report_date,
            create_time=r.create_time.strftime("%Y-%m-%d %H:%M:%S") if r.create_time else None,
            session_type=r.session_type,
        )
        for r in rows
    ]
    return ReviewSessionHistoryListOut(total=total, page=page, size=size, items=items)


@router.get("/crm/review/snapshot-filter-enums")
def query_review_snapshot_filter_enums(
    db_session: SessionDep,
    user: CurrentUserDep,
) -> ReviewSnapshotFilterEnumsOut:
    """
    筛选页用的枚举（分组维度、预测类型、商机阶段等）。登录即可调用。
    返回里的分组选项含人员/预测/阶段。
    """
    # 需要登录态；不额外限制角色（仅提供筛选枚举）
    _ = user

    forecast_rows = db_session.exec(
        select(CRMForecastTypeMapping)
        .where(CRMForecastTypeMapping.is_active.is_(True))
        .order_by(CRMForecastTypeMapping.display_order)
    ).all()
    forecast_types: list[str] = []
    for row in forecast_rows:
        first = ""
        raw = str(row.customer_values or "").strip()
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list) and parsed:
                    first = str(parsed[0] or "").strip()
                else:
                    first = raw
            except Exception:
                first = raw
        if first:
            forecast_types.append(first)
    # 去重并保持顺序
    forecast_types = list(dict.fromkeys(forecast_types))

    stage_rows = db_session.exec(
        text(
            "select handbook_id, sales_stage "
            "from crm_playbook_stages "
            "where status = 'active' and sales_stage is not null and sales_stage <> ''"
        )
    ).all()
    opp_type_rows = db_session.exec(
        text(
            "select handbook_id, field_value "
            "from crm_playbook_mapping "
            "where is_active = 1 and field_value <> '' "
            "and field_name = 'opportunity_type'"
        )
    ).all()
    stage_by_handbook: dict[str, list[str]] = {}
    for r in stage_rows:
        hb = str(getattr(r, "handbook_id", "") or "").strip()
        stage = str(getattr(r, "sales_stage", "") or "").strip()
        if not hb or not stage:
            continue
        stage_by_handbook.setdefault(hb, [])
        if stage not in stage_by_handbook[hb]:
            stage_by_handbook[hb].append(stage)
    opp_types_by_handbook: dict[str, list[str]] = {}
    for r in opp_type_rows:
        hb = str(getattr(r, "handbook_id", "") or "").strip()
        opp_type = str(getattr(r, "field_value", "") or "").strip()
        if not hb or not opp_type:
            continue
        opp_types_by_handbook.setdefault(hb, [])
        if opp_type not in opp_types_by_handbook[hb]:
            opp_types_by_handbook[hb].append(opp_type)
    # 老环境可能没有 mapping 配置：按“只有一套 handbook”处理，避免前端误判为多套
    if not opp_types_by_handbook:
        merged_sales_stages: list[str] = []
        for hb in sorted(stage_by_handbook.keys()):
            for stage in stage_by_handbook.get(hb, []):
                if stage not in merged_sales_stages:
                    merged_sales_stages.append(stage)
        default_handbook_id = sorted(stage_by_handbook.keys())[0] if stage_by_handbook else ""
        opportunity_stages = [
            {
                "handbook_id": default_handbook_id,
                "sales_stages": merged_sales_stages,
                "opp_types": [],
            }
        ]
    else:
        all_handbook_ids = sorted(set(stage_by_handbook.keys()) | set(opp_types_by_handbook.keys()))
        opportunity_stages = [
            {
                "handbook_id": hb,
                "sales_stages": stage_by_handbook.get(hb, []),
                "opp_types": opp_types_by_handbook.get(hb, []),
            }
            for hb in all_handbook_ids
        ]

    return ReviewSnapshotFilterEnumsOut.model_validate(
        {
            "group_by_options": [
                {"key": "owner", "label": "人员"},
                {"key": "forecast_type", "label": "预测类型"},
                {"key": "opportunity_stage", "label": "商机阶段"},
            ],
            "forecast_types": forecast_types,
            "opportunity_stages": opportunity_stages,
            "ai_forecast_types": ["NonCommit", "Commit"],
            "special_reason_options_by_tenant": _build_special_reason_options_by_tenant(db_session),
        }
    )


@router.post(
    "/crm/review/sessions/{session_id}/submit",
    response_model=ReviewBranchSnapshotSubmitOut,
)
def submit_my_review_branch_snapshot_changes(
    session_id: str,
    payload: ReviewBranchSnapshotSubmitIn,
    db_session: SessionDep,
    user: CurrentUserDep,
):
    """
    保存本次 review 的商机快照修改（可一次保存多条）。仅在可编辑阶段成功；空数组会记录一次保存审计（不更新参会人提交状态）。
    请求体字段以 ``ReviewBranchSnapshotUpdateIn`` 为准。
    若 ``CRM_WRITEBACK_REVIEW_ENABLED`` 为 True 且有字段变更：先 ``flush``（事务连接，未提交）再调 CRM review 回写，失败则 ``rollback`` 并 502；否则 ``commit``。API 会话使用 ``engine_transactional``，与任务侧 ``autocommit`` 引擎分离。
    """
    return crm_review_service.submit_my_snapshot_changes(
        db_session,
        session_id=session_id,
        user_id=str(user.id),
        updates=[u.model_dump(exclude_unset=True) for u in (payload.updates or [])],
    )


@router.post(
    "/crm/review/sessions/{session_id}/submit-click-audit",
    response_model=ReviewSubmitButtonClickAuditOut,
)
def audit_review_submit_button_click(
    session_id: str,
    db_session: SessionDep,
    user: CurrentUserDep,
):
    """
    记录“提交”按钮点击审计。每次调用都会新增一条审计日志，用于追踪是谁触发了提交动作。
    """
    data = crm_review_service.audit_submit_button_click(
        db_session,
        session_id=session_id,
        user_id=str(user.id),
    )
    return ReviewSubmitButtonClickAuditOut.model_validate(data)


@router.post(
    "/crm/review/sessions/{session_id}/branch-snapshots/merge-from-cache",
    response_model=ReviewBranchSnapshotMergeFromCacheOut,
)
def merge_branch_snapshots_from_cache_to_main(
    session_id: str,
    db_session: SessionDep,
    user: CurrentUserDep,
):
    """
    **合并草稿快照到正式数据**（仅本次 review 的负责人可调用）。

    成员在编辑阶段通过「提交」保存的商机预测、金额、阶段、预计成交日等，以及对应的修改记录
    （最后修改人、修改时间、版本计数等），由本接口写入**正式快照**，便于后续同步到 CRM 等系统。

    - **权限**：非负责人返回 403。
    - **返回**：见响应体——已扫描草稿行数、实际合并行数、因缺少正式快照行而跳过的行数等。
    - **异常数据**：某条草稿在正式数据中无对应行时，该条会被跳过，服务端会记错误日志；不影响其余行。
    - **审计**：每次调用会记录一条操作审计，便于排查与对账。
    """
    data = crm_review_service.merge_branch_snapshots_from_cache_to_main(
        db_session,
        session_id=session_id,
        user_id=str(user.id),
    )
    return ReviewBranchSnapshotMergeFromCacheOut.model_validate(data)


@router.post("/crm/review/sessions/{session_id}/review-phase")
def update_review_session_phase(
    session_id: str,
    payload: ReviewSessionPhaseUpdateIn,
    db_session: SessionDep,
    user: CurrentUserDep,
):
    """
    负责人在「负责人评审」阶段切换本次 review 是编辑中还是已关闭（edit / closed），可反复改。
    仅负责人可调；且仅当会话处于负责人评审阶段时允许，否则报错。
    """
    session = crm_review_session_repo.get_by_unique_id(db_session, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="review session not found")

    attendee = _get_session_attendee_or_403(
        db_session,
        session_id=session_id,
        user=user,
    )
    if not bool(getattr(attendee, "is_leader", False)):
        raise HTTPException(status_code=403, detail="only session leader can update review_phase")

    if str(session.stage) != "lead_review":
        raise HTTPException(
            status_code=409,
            detail="review_phase can only be updated when session.stage is lead_review",
        )

    session.review_phase = payload.review_phase
    db_session.add(session)
    db_session.commit()
    db_session.refresh(session)
    return {
        "session_id": str(session.unique_id),
        "session_type": session.session_type,
        "stage": str(session.stage),
        "review_phase": str(session.review_phase or ""),
    }


@router.get("/crm/review/sessions/{session_id}/cxo-report")
def query_review_session_cxo_report(
    session_id: str,
    db_session: SessionDep,
    user: CurrentUserDep,
) -> ReviewCxoReportOut:
    """
    查询一场 review 的 CXO 报告。``report_format`` 为格式（如 html / markdown），``report_content`` 为正文。
    仅 ``biz_weekly_decision`` data-scope 为 global 的用户可调用。
    一场 session 至多一条报告；没有则 404。
    """
    scope = get_cached_review_session_view_scope(db_session, user)
    if scope.list_filter_mode != "company":
        raise HTTPException(status_code=403, detail="only global review scope can view cxo report")

    session = crm_review_session_repo.get_by_unique_id(db_session, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="review session not found")

    report = crm_review_cxo_report_repo.get_by_session_id(db_session, session_id)
    if not report:
        raise HTTPException(status_code=404, detail="cxo report not found")

    return ReviewCxoReportOut(
        unique_id=str(report.unique_id),
        session_id=str(report.session_id),
        report_name=report.report_name,
        report_level=str(report.report_level),
        department_id=str(report.department_id),
        department_name=report.department_name,
        period=str(report.period),
        snapshot_date=report.snapshot_date,
        report_date=report.report_date,
        report_status=str(report.report_status),
        report_format=str(report.report_format or ""),
        report_content=report.report_content,
        summary=report.summary,
        version=int(report.version or 1),
    )


_INSIGHT_BASIC_LOAD_COLUMNS = (
    CRMReviewOppRiskProgress.unique_id,
    CRMReviewOppRiskProgress.type_code,
    CRMReviewOppRiskProgress.type_name,
    CRMReviewOppRiskProgress.record_type,
    CRMReviewOppRiskProgress.category,
    CRMReviewOppRiskProgress.judgment_rule,
    CRMReviewOppRiskProgress.summary,
    CRMReviewOppRiskProgress.gap_description,
    CRMReviewOppRiskProgress.detail_description,
)

_INSIGHT_FULL_LOAD_COLUMNS = _INSIGHT_BASIC_LOAD_COLUMNS + (
    CRMReviewOppRiskProgress.severity,
    CRMReviewOppRiskProgress.source,
    CRMReviewOppRiskProgress.metric_name,
    CRMReviewOppRiskProgress.solution,
    CRMReviewOppRiskProgress.status,
    CRMReviewOppRiskProgress.detected_at,
    CRMReviewOppRiskProgress.updated_at,
)


@router.get("/crm/review/sessions/{session_id}/kpi-metrics")
def query_review_session_kpi_metrics(
    session_id: str,
    db_session: SessionDep,
    user: CurrentUserDep,
    scope_type: Optional[str] = None,
    calc_phase: Optional[str] = None,
) -> ReviewSessionKpiMetricsOut:
    """
    本次 review 的 KPI 指标列表。仅负责人，或有 ``biz:weekly_decision:view`` 且该 session 落于可见部门范围的用户可调用（规则同 ``/crm/review/my/latest-session``）。可用 ``scope_type``、``calc_phase`` 筛选。
    只读取响应字段。
    """
    session = crm_review_session_repo.get_by_unique_id(db_session, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="review session not found")

    role_cache: Dict[str, ReviewSessionViewScope] = {}
    _require_session_leader_or_viewer(
        db_session,
        session_id=session_id,
        user=user,
        detail="only session leader or biz:weekly_decision:view permission can view kpi metrics",
        view_scope_cache=role_cache,
    )

    rows = crm_review_kpi_metrics_repo.list_by_session(
        db_session,
        session_id=session_id,
        scope_type=(scope_type or "").strip() or None,
        calc_phase=(calc_phase or "").strip() or None,
    )

    items: List[ReviewSessionKpiMetricOut] = []
    for r in rows:
        items.append(
            ReviewSessionKpiMetricOut(
                unique_id=str(r.unique_id),
                session_id=str(r.session_id),
                scope_type=str(r.scope_type),
                scope_id=r.scope_id,
                scope_name=r.scope_name,
                parent_scope_id=r.parent_scope_id,
                metric_category=str(r.metric_category),
                metric_name=str(r.metric_name),
                metric_value=float(r.metric_value) if r.metric_value is not None else None,
                metric_value_prev=float(r.metric_value_prev) if r.metric_value_prev is not None else None,
                metric_delta=float(r.metric_delta) if r.metric_delta is not None else None,
                metric_rate=float(r.metric_rate) if r.metric_rate is not None else None,
                metric_unit=r.metric_unit,
                metric_content=r.metric_content,
                metric_content_en=r.metric_content_en,
                calc_phase=r.calc_phase,
                period_type=r.period_type,
                period=r.period,
                report_date=r.report_date,
                report_year=r.report_year,
                report_week_of_year=r.report_week_of_year,
            )
        )

    return ReviewSessionKpiMetricsOut(
        session_id=session_id,
        session_type=session.session_type,
        total=len(items),
        items=items,
    )


@router.post("/crm/review/sessions/{session_id}/insights")
def query_review_session_insights(
    session_id: str,
    db_session: SessionDep,
    user: CurrentUserDep,
    fields_level: Literal["basic", "full"] = "basic",
) -> Union[ReviewSessionInsightsBasicOut, ReviewSessionInsightsOut]:
    """
    部门视角的风险与进展洞察。仅负责人，或有 ``biz:weekly_decision:view`` 且该 session 落于可见部门范围的用户可调用（规则同 ``/crm/review/my/latest-session``）。风险为列表，进展按类别分组。
    查询参数 ``fields_level``：basic（默认）或 full，字段多少不同。
    只读取该级别响应要用的列（不含 ``evidence`` / ``metadata``），按更新时间倒序。
    """
    session = crm_review_session_repo.get_by_unique_id(db_session, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="review session not found")

    scope_cache: Dict[str, ReviewSessionViewScope] = {}
    _require_session_leader_or_viewer(
        db_session,
        session_id=session_id,
        user=user,
        detail="only session leader or biz:weekly_decision:view permission can view insights",
        view_scope_cache=scope_cache,
    )

    is_full = str(fields_level or "basic").strip().lower() == "full"
    load_columns = _INSIGHT_FULL_LOAD_COLUMNS if is_full else _INSIGHT_BASIC_LOAD_COLUMNS
    rows = db_session.exec(
        select(CRMReviewOppRiskProgress)
        .options(load_only(*load_columns))
        .where(
            CRMReviewOppRiskProgress.session_id == session_id,
            CRMReviewOppRiskProgress.scope_type == "department",
            func.upper(CRMReviewOppRiskProgress.record_type).in_(("RISK", "PROGRESS")),
        )
        .order_by(
            CRMReviewOppRiskProgress.updated_at.desc(),
            CRMReviewOppRiskProgress.detected_at.desc(),
            CRMReviewOppRiskProgress.id.desc(),
        )
    ).all()

    if is_full:
        risk_items: List[ReviewSessionInsightItemOut] = []
        progress_by_category: dict[str, list[ReviewSessionInsightItemOut]] = {}
    else:
        risk_items: List[ReviewSessionRiskInsightItemBasicOut] = []
        progress_by_category: dict[str, list[ReviewSessionInsightItemBaseOut]] = {}
    progress_total = 0

    for row in rows:
        record_type = str(getattr(row, "record_type", "") or "").upper()
        if is_full:
            item = ReviewSessionInsightItemOut(
                insight_unique_id=str(row.unique_id),
                type_code=str(row.type_code),
                type_name=str(row.type_name),
                record_type=str(row.record_type),
                judgment_rule=row.judgment_rule,
                summary=row.summary,
                severity=row.severity,
                source=row.source,
                metric_name=row.metric_name,
                category=row.category,
                gap_description=row.gap_description,
                detail_description=row.detail_description,
                solution=row.solution,
                status=row.status,
                detected_at=row.detected_at,
                updated_at=row.updated_at,
            )
        else:
            if record_type == "RISK":
                item = ReviewSessionRiskInsightItemBasicOut(
                    insight_unique_id=str(row.unique_id),
                    type_code=str(row.type_code),
                    type_name=str(row.type_name),
                    record_type=str(row.record_type),
                    judgment_rule=row.judgment_rule,
                    summary=row.summary,
                    category=row.category,
                    gap_description=row.gap_description,
                    detail_description=row.detail_description,
                )
            else:
                item = ReviewSessionInsightItemBaseOut(
                    insight_unique_id=str(row.unique_id),
                    type_code=str(row.type_code),
                    type_name=str(row.type_name),
                    record_type=str(row.record_type),
                    summary=row.summary,
                    gap_description=row.gap_description,
                    detail_description=row.detail_description,
                )
        if record_type == "RISK":
            risk_items.append(item)
        elif record_type == "PROGRESS":
            category = str(getattr(row, "category", "") or "").strip()
            progress_by_category.setdefault(category, []).append(item)
            progress_total += 1

    if is_full:
        progress_items: List[ReviewSessionProgressCategoryGroupOut] = [
            ReviewSessionProgressCategoryGroupOut(
                category=category,
                items=items,
            )
            for category, items in progress_by_category.items()
        ]
        return ReviewSessionInsightsOut(
            session_id=session_id,
            session_type=session.session_type,
            scope_type="department",
            risk_total=len(risk_items),
            progress_total=progress_total,
            risk_items=risk_items,
            progress_items=progress_items,
        )
    progress_items_basic: List[ReviewSessionProgressCategoryGroupBasicOut] = [
        ReviewSessionProgressCategoryGroupBasicOut(
            category=category,
            items=items,
        )
        for category, items in progress_by_category.items()
    ]
    return ReviewSessionInsightsBasicOut(
        session_id=session_id,
        session_type=session.session_type,
        scope_type="department",
        risk_total=len(risk_items),
        progress_total=progress_total,
        risk_items=risk_items,
        progress_items=progress_items_basic,
    )


def _map_risk_opportunity_relations(
    rel_rows: List[CRMReviewRiskOpportunityRelation],
) -> List[ReviewSessionInsightRiskOpportunityOut]:
    return [
        ReviewSessionInsightRiskOpportunityOut(
            relation_unique_id=str(rel.unique_id),
            risk_unique_id=str(rel.risk_unique_id),
            opportunity_id=str(rel.opportunity_id),
            owner_id=rel.owner_id,
            department_id=rel.department_id,
            snapshot_period=str(rel.snapshot_period),
            calc_phase=str(rel.calc_phase),
            relation_reason=rel.relation_reason,
            relation_rank=rel.relation_rank,
            relation_weight=float(rel.relation_weight)
            if rel.relation_weight is not None
            else None,
        )
        for rel in rel_rows
    ]


def _group_risk_opportunity_relations_by_risk_id(
    rel_rows: List[CRMReviewRiskOpportunityRelation],
) -> Dict[str, List[CRMReviewRiskOpportunityRelation]]:
    grouped: Dict[str, List[CRMReviewRiskOpportunityRelation]] = {}
    for rel in rel_rows:
        grouped.setdefault(str(rel.risk_unique_id), []).append(rel)
    return grouped


def _build_review_session_insight_risk_part_out(
    part: CRMReviewOppRiskProgress,
    opportunities: List[ReviewSessionInsightRiskOpportunityOut],
) -> ReviewSessionInsightRiskPartOut:
    return ReviewSessionInsightRiskPartOut(
        insight_unique_id=str(part.unique_id),
        parent_id=str(part.parent_id or ""),
        display_order=part.display_order,
        type_code=str(part.type_code),
        type_name=str(part.type_name),
        category=part.category,
        judgment_rule=part.judgment_rule,
        summary=part.summary,
        gap_description=part.gap_description,
        detail_description=part.detail_description,
        opportunities=opportunities,
        severity=part.severity,
        source=part.source,
        metric_name=part.metric_name,
        solution=part.solution,
        status=part.status,
        detected_at=part.detected_at,
        updated_at=part.updated_at,
    )


@router.post(
    "/crm/review/sessions/{session_id}/insights/risk/{risk_id}/opportunities",
    response_model_exclude_none=True,
)
def query_review_session_insight_risk_opportunities(
    session_id: str,
    risk_id: str,
    db_session: SessionDep,
    user: CurrentUserDep,
) -> ReviewSessionInsightDetailOut:
    """
    某条洞察（按 ``unique_id`` 定位，不限 ``record_type``）及其关联商机列表（返回关系信息，不直接展开主表 baseline 字段）。
    - 仅负责人，或有 ``biz:weekly_decision:view`` 且该 session 落于可见部门范围的用户可调用（规则同 ``/crm/review/my/latest-session``）。
    - ``risk_id`` 与 insights 列表项的 ``insight_unique_id`` 一致（RISK / PROGRESS / OPP_SUMMARY / OPP_REQS_INSIGHT 等）。
    - 若主记录为 ``record_type=RISK``，同时返回 ``RISK_PART`` 子记录（``parent_id`` 指向该风险）及其商机。
    - 前端二段式调用：先从本接口拿 ``opportunity_id``，再调用 ``POST .../baseline-opp-branch-snapshots``，并传
      ``{"snapshot_filters": {"opportunity_ids": [...]}}`` 获取主表 T2 baseline 字段。
    """
    session = crm_review_session_repo.get_by_unique_id(db_session, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="review session not found")

    scope_cache: Dict[str, ReviewSessionViewScope] = {}
    _require_session_leader_or_viewer(
        db_session,
        session_id=session_id,
        user=user,
        detail="only session leader or biz:weekly_decision:view permission can view insights",
        view_scope_cache=scope_cache,
    )
    risk_id = str(risk_id or "").strip()
    if not risk_id:
        raise HTTPException(status_code=422, detail="risk_id is required")

    insight = db_session.exec(
        select(CRMReviewOppRiskProgress).where(
            CRMReviewOppRiskProgress.session_id == session_id,
            CRMReviewOppRiskProgress.scope_type == "department",
            CRMReviewOppRiskProgress.unique_id == risk_id,
        )
    ).first()
    if not insight:
        raise HTTPException(status_code=404, detail="insight not found")
    insight_unique_id = str(insight.unique_id)
    insight_record_type = str(insight.record_type or "").strip().upper()
    detail_description = insight.detail_description

    risk_part_rows: List[CRMReviewOppRiskProgress] = []
    if insight_record_type == "RISK":
        risk_part_rows = list(
            db_session.exec(
                select(CRMReviewOppRiskProgress)
                .where(
                    CRMReviewOppRiskProgress.session_id == session_id,
                    CRMReviewOppRiskProgress.scope_type == "department",
                    CRMReviewOppRiskProgress.record_type == "RISK_PART",
                    CRMReviewOppRiskProgress.parent_id == insight_unique_id,
                )
                .order_by(
                    CRMReviewOppRiskProgress.display_order.asc(),
                    CRMReviewOppRiskProgress.id.asc(),
                )
            ).all()
        )

    risk_unique_ids = [risk_id] + [str(part.unique_id) for part in risk_part_rows]
    rel_rows = db_session.exec(
        select(CRMReviewRiskOpportunityRelation)
        .where(
            CRMReviewRiskOpportunityRelation.session_id == session_id,
            CRMReviewRiskOpportunityRelation.risk_unique_id.in_(risk_unique_ids),
        )
        .order_by(
            CRMReviewRiskOpportunityRelation.updated_at.desc(),
        )
    ).all()
    rels_by_risk_id = _group_risk_opportunity_relations_by_risk_id(rel_rows)

    opportunities = _map_risk_opportunity_relations(
        rels_by_risk_id.get(risk_id, [])
    )
    risk_parts = [
        _build_review_session_insight_risk_part_out(
            part,
            _map_risk_opportunity_relations(
                rels_by_risk_id.get(str(part.unique_id), [])
            ),
        )
        for part in risk_part_rows
    ]

    return ReviewSessionInsightDetailOut(
        insight_unique_id=insight_unique_id,
        session_id=session_id,
        session_type=session.session_type,
        scope_type="department",
        record_type=insight_record_type,
        type_code=str(insight.type_code),
        type_name=str(insight.type_name),
        category=insight.category,
        judgment_rule=insight.judgment_rule,
        summary=insight.summary,
        gap_description=insight.gap_description,
        detail_description=detail_description,
        opportunities=opportunities,
        risk_parts=risk_parts,
        severity=insight.severity,
        source=insight.source,
        metric_name=insight.metric_name,
        solution=insight.solution,
        status=insight.status,
        detected_at=insight.detected_at,
        updated_at=insight.updated_at,
    )


@router.post("/crm/review/sessions/{session_id}/recalculate-forecast-aggregates")
def recalculate_review_session_forecast_aggregates(
    session_id: str,
    db_session: SessionDep,
    user: CurrentUserDep,
) -> ReviewSessionForecastRecalcOut:
    """
    触发本次 review 的预测/业绩聚合重算（结果来自外部服务）。session 访问须为参会人，或在 ``biz:weekly_decision:view`` 可见部门范围内。
    session 内重算范围：负责人或非参会人 viewer（在可见部门范围内）拉全场；普通参会成员（非 leader）仅本人。具体字段见响应模型。
    """
    data = crm_review_service.recalculate_forecast_aggregates(
        db_session,
        session_id=session_id,
        user_id=str(user.id),
    )
    return ReviewSessionForecastRecalcOut.model_validate(data)


class ReviewSessionChatRequest(BaseModel):
    messages: List[ChatMessage] = Field(..., min_length=1)
    chat_engine: str = "default"
    chat_id: Optional[UUID] = None
    stream: bool = True
    preset_template: Optional[str] = None
    template_params: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("messages")
    @classmethod
    def check_messages(cls, messages: List[ChatMessage]) -> List[ChatMessage]:
        if not messages:
            raise ValueError("messages cannot be empty")
        for m in messages:
            if m.role not in [MessageRole.USER, MessageRole.ASSISTANT]:
                raise ValueError("role must be either 'user' or 'assistant'")
            if not m.content:
                raise ValueError("message content cannot be empty")
        if messages[-1].role != MessageRole.USER:
            raise ValueError("last message must be from user")
        return messages


@router.post("/crm/review/sessions/{session_id}/chat")
def review_session_chat(
    request: Request,
    session_id: str,
    db_session: SessionDep,
    user: CurrentUserDep,
    chat_request: ReviewSessionChatRequest,
):
    """
    Review session Q&A endpoint. Supports three types of questions:
    - data_query: factual lookups (what)
    - root_cause: why a metric changed (why)
    - strategy: actionable recommendations (how)

    Session access: attendees, or users with ``biz:weekly_decision:view`` when the session falls
    within their visible department scope (company-wide for admins or users without a department;
    own department subtree otherwise — same rules as ``/crm/review/my/latest-session``).
    Within-session data: non-leader attendees are limited to their own ``crm_user_id``;
    leaders and non-attendee viewers in scope query the full session.
    """
    session = crm_review_session_repo.get_by_unique_id(db_session, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Review session not found")

    attendee = crm_review_attendee_repo.get_by_session_and_user_id(
        db_session, session_id=session_id, user_id=str(user.id)
    )
    scope = get_cached_review_session_view_scope(db_session, user)
    if not attendee and not scope.can_access_session_as_viewer(session.department_id):
        raise HTTPException(
            status_code=403,
            detail="User is not an attendee of this review session",
        )

    is_attendee_leader = bool(getattr(attendee, "is_leader", False)) if attendee else False
    origin = request.headers.get("Origin") or request.headers.get("Referer")
    browser_id = getattr(request.state, "browser_id", "")

    context: Dict[str, Any] = {"review_session_id": session_id}
    if attendee and not is_attendee_leader:
        owner_id = str(getattr(attendee, "crm_user_id", "") or "").strip()
        if not owner_id:
            raise HTTPException(status_code=422, detail="attendee has no crm_user_id")
        context["enforced_owner_id"] = owner_id
    if chat_request.preset_template is not None:
        context["preset_template"] = chat_request.preset_template
    if isinstance(chat_request.template_params, dict) and chat_request.template_params:
        context["template_params"] = chat_request.template_params

    chat_flow = ChatFlow(
        db_session=db_session,
        user=user,
        browser_id=browser_id,
        origin=origin,
        chat_id=chat_request.chat_id,
        chat_messages=chat_request.messages,
        engine_name=chat_request.chat_engine,
        chat_type=ChatType.REVIEW_SESSION,
        context=context,
    )

    _check_sia_quota_or_raise()
    if chat_request.stream:
        wrapped_stream = _wrap_billing_stream(
            chat_flow.chat(),
            chat_request.chat_id,
            lambda chat_id: _report_sia_usage(user, _build_chat_review_detail(chat_id)),
        )
        return StreamingResponse(
            encode_chat_stream(wrapped_stream),
            media_type="text/event-stream",
        )
    result = get_final_chat_result(chat_flow.chat())
    chat_id = _resolve_chat_id(
        chat_request.chat_id,
        str(result.chat_id) if result.chat_id else None,
    )
    _report_sia_usage(user, _build_chat_review_detail(chat_id))
    return result


@router.post("/crm/review/sessions/{session_id}/build-index")
def build_review_session_index(
    session_id: str,
    db_session: SessionDep,
    user: OptionalUserDep,
    kb_id: Optional[int] = None,
    review_data_types: Optional[List[CrmDataType]] = Query(
        default=None,
        description=(
            "可选：仅构建指定 review 数据类型（默认构建全部三种）。"
            "可多选：crm_review_session, crm_review_snapshot, crm_review_risk_progress"
        ),
    ),
):
    """手动触发某个 review session 的向量 + 知识图谱索引构建。

    默认会构建该 session 下三种 review 数据：
    ``crm_review_session``、``crm_review_snapshot``、``crm_review_risk_progress``，
    生成 Document 并异步执行向量 embedding 和 CRM 知识图谱构建。

    支持部分构建：通过 ``review_data_types`` 仅构建指定类型，
    例如只构建 ``crm_review_risk_progress``。

    Parameters
    ----------
    kb_id : int | None
        目标知识库 ID。不传则使用 review 专用知识库 (CRM_REVIEW_KB_ID)。
    """
    session_obj = crm_review_session_repo.get_by_unique_id(db_session, session_id)
    if not session_obj:
        raise HTTPException(status_code=404, detail="Review session not found")

    from app.rag.chat.review.indexing_policy import (
        normalize_review_data_types,
        validate_review_index_scope_by_stage,
    )
    from app.tasks.review_index import index_review_session_data

    selected_types = normalize_review_data_types(
        [t.value for t in (review_data_types or [])] or None
    )
    try:
        validate_review_index_scope_by_stage(session_obj.stage, selected_types)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    index_review_session_data.delay(
        session_id,
        kb_id=kb_id,
        review_data_types=selected_types,
    )
    logger.info(
        "User %s triggered review index build for session %s, kb_id=%s, types=%s",
        user.id if user else "system",
        session_id,
        kb_id,
        selected_types,
    )

    return {
        "detail": f"Review session index build triggered for session {session_id}",
        "session_id": session_id,
        "kb_id": kb_id,
        "review_data_types": selected_types,
    }
