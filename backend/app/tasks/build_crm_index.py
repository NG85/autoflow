from celery.utils.log import get_task_logger
from sqlmodel import Session

from app.celery import app as celery_app
from app.core.config import settings
from app.core.db import engine
from app.models import (
    Document as DBDocument,
    CrmKgIndexStatus,
)
from app.models.chunk import get_kb_chunk_model
from app.models.document import DocumentCategory
from app.rag.crm_entity_index import CRM_ENTITY_INDEX_SKIP_RESULT
from app.repositories import knowledge_base_repo
from app.repositories.chunk import ChunkRepo

logger = get_task_logger(__name__)


@celery_app.task(
    bind=True,
    soft_time_limit=settings.CELERY_KG_INDEX_TASK_SOFT_TIME_LIMIT,
    time_limit=settings.CELERY_KG_INDEX_TASK_TIME_LIMIT,
)
def build_crm_graph_index_for_document(
    self,
    knowledge_base_id: int,
    document_id: int,
):
    """CRM entity and review-session graph indexing are disabled."""
    logger.info("Skip CRM graph index for document #%s", document_id)

    with Session(engine, expire_on_commit=False) as session:
        kb = knowledge_base_repo.must_get(session, knowledge_base_id)
        db_document = session.get(DBDocument, document_id)
        if db_document is None:
            logger.error("CRM document #%s is not found", document_id)
            return
        if db_document.get_metadata().category != DocumentCategory.CRM:
            logger.error("Document #%s is not crm category", document_id)
            return

        chunk_repo = ChunkRepo(get_kb_chunk_model(kb))
        chunks = chunk_repo.get_document_chunks(session, document_id) or []
        for chunk in chunks:
            if chunk.crm_index_status != CrmKgIndexStatus.COMPLETED:
                chunk.crm_index_status = CrmKgIndexStatus.COMPLETED
                chunk.crm_index_result = CRM_ENTITY_INDEX_SKIP_RESULT
                session.add(chunk)
        session.commit()
