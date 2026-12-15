from typing import Generator, Optional
import logging

from pydantic import BaseModel
from sqlmodel import Session

from app.models import Document
from app.rag.datasource.base import BaseDataSource

logger = logging.getLogger(__name__)


class CRMDataSourceConfig(BaseModel):
    """Config kept so existing CRM datasource rows can still be validated."""

    account_filter: Optional[str] = None
    opportunity_filter: Optional[str] = None
    max_count: Optional[int] = None
    batch_size: int = 100
    increment_filter: Optional[str] = None


class CRMDataSource(BaseDataSource):
    def validate_config(self):
        if isinstance(self.config, list):
            self.config_obj = CRMDataSourceConfig.model_validate(self.config[0])
        elif isinstance(self.config, dict):
            self.config_obj = CRMDataSourceConfig.model_validate(self.config)
        else:
            raise ValueError("config must be a list or dict")

    def load_documents(self, db_session: Optional[Session] = None) -> Generator[Document, None, None]:
        """CRM entity documents are no longer loaded into the knowledge base."""
        logger.info(
            "CRM entity document loading is disabled for datasource #%s",
            self.data_source_id,
        )
        yield from ()
