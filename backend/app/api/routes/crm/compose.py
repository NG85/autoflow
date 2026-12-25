"""
CRM 路由聚合：唯一挂载顺序定义处。

``app.api.routes.crm.routes`` 与 ``build_crm_router()`` 使用同一顺序，避免漂移。

各子 ``router`` 装饰器须为完整 ``/crm/...`` 路径，勿对子 ``APIRouter`` 使用会改变 URL 的 ``prefix``。
"""

from fastapi import APIRouter


def build_crm_router() -> APIRouter:
    from app.api.routes.crm.config.router import router as config_router
    from app.api.routes.crm.documents.router import router as documents_router
    from app.api.routes.crm.leader_meeting_review.router import router as leader_meeting_review_router
    from app.api.routes.crm.report_annotations.router import router as report_annotations_router
    from app.api.routes.crm.review.router import router as review_router
    from app.api.routes.crm.today_highlights.router import router as today_highlights_router
    from app.api.routes.crm.visit_records.router import router as visit_records_router
    from app.api.routes.crm.weekly_followup.router import router as weekly_followup_router
    from app.api.routes.crm.weekly_plan.router import router as weekly_plan_router

    root = APIRouter()
    root.include_router(review_router)
    root.include_router(weekly_followup_router)
    root.include_router(weekly_plan_router)
    root.include_router(visit_records_router)
    root.include_router(today_highlights_router)
    root.include_router(leader_meeting_review_router)
    root.include_router(report_annotations_router)
    root.include_router(config_router)
    root.include_router(documents_router)
    return root
