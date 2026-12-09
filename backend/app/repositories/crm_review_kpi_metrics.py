from __future__ import annotations

from typing import List, Optional

from sqlalchemy.orm import load_only
from sqlmodel import Session, select

from app.models.crm_review import CRMReviewKpiMetrics
from app.repositories.base_repo import BaseRepo

# Response fields of ReviewSessionKpiMetricOut. create_time / update_time are not returned.
_KPI_LIST_LOAD_COLUMNS = (
    CRMReviewKpiMetrics.unique_id,
    CRMReviewKpiMetrics.session_id,
    CRMReviewKpiMetrics.scope_type,
    CRMReviewKpiMetrics.scope_id,
    CRMReviewKpiMetrics.scope_name,
    CRMReviewKpiMetrics.parent_scope_id,
    CRMReviewKpiMetrics.metric_category,
    CRMReviewKpiMetrics.metric_name,
    CRMReviewKpiMetrics.metric_value,
    CRMReviewKpiMetrics.metric_value_prev,
    CRMReviewKpiMetrics.metric_delta,
    CRMReviewKpiMetrics.metric_rate,
    CRMReviewKpiMetrics.metric_unit,
    CRMReviewKpiMetrics.metric_content,
    CRMReviewKpiMetrics.metric_content_en,
    CRMReviewKpiMetrics.calc_phase,
    CRMReviewKpiMetrics.period_type,
    CRMReviewKpiMetrics.period,
    CRMReviewKpiMetrics.report_date,
    CRMReviewKpiMetrics.report_year,
    CRMReviewKpiMetrics.report_week_of_year,
)


class CRMReviewKpiMetricsRepo(BaseRepo):
    model_cls = CRMReviewKpiMetrics

    def list_by_session(
        self,
        db_session: Session,
        *,
        session_id: str,
        scope_type: Optional[str] = None,
        calc_phase: Optional[str] = None,
    ) -> List[CRMReviewKpiMetrics]:
        if not session_id:
            return []
        stmt = (
            select(CRMReviewKpiMetrics)
            .options(load_only(*_KPI_LIST_LOAD_COLUMNS))
            .where(CRMReviewKpiMetrics.session_id == session_id)
        )
        if scope_type:
            stmt = stmt.where(CRMReviewKpiMetrics.scope_type == scope_type)
        if calc_phase:
            stmt = stmt.where(CRMReviewKpiMetrics.calc_phase == calc_phase)
        stmt = stmt.order_by(
            CRMReviewKpiMetrics.scope_type,
            CRMReviewKpiMetrics.metric_category,
            CRMReviewKpiMetrics.metric_name,
        )
        return db_session.exec(stmt).all()


crm_review_kpi_metrics_repo = CRMReviewKpiMetricsRepo()

