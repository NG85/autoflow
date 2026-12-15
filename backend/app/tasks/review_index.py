"""Review session vector and knowledge-graph indexing is disabled."""

from typing import List, Optional

from celery.utils.log import get_task_logger

from app.celery import app as celery_app

logger = get_task_logger(__name__)


@celery_app.task(bind=True)
def index_review_session_data(
    self,
    session_id: str,
    kb_id: int = None,
    review_data_types: Optional[List[str]] = None,
):
    logger.info(
        "Review session indexing is disabled; skip session=%s kb=%s types=%s",
        session_id,
        kb_id,
        review_data_types,
    )
    return {
        "skipped": True,
        "reason": "review_session_index_disabled",
        "session_id": session_id,
    }
