from typing import List, Optional
from pydantic import BaseModel, Field, model_validator

from app.models.chat import ChatMode  # noqa: F401 — re-export for API callers
from app.models.data_source import DataSourceType


class RequiredConfigStatus(BaseModel):
    default_llm: bool
    default_embedding_model: bool
    default_chat_engine: bool
    knowledge_base: bool


class OptionalConfigStatus(BaseModel):
    langfuse: bool
    default_reranker: bool


class NeedMigrationStatus(BaseModel):
    chat_engines_without_kb_configured: list[int]


class SystemConfigStatusResponse(BaseModel):
    required: RequiredConfigStatus
    optional: OptionalConfigStatus
    need_migration: NeedMigrationStatus


class TosUploadConfig(BaseModel):
    name: str
    size: int
    path: str
    mime_type: str
        

class NotifyTosUploadRequest(BaseModel):
    name: str
    data_source_type: DataSourceType
    config: List[TosUploadConfig]
    meta: dict


class MatchPreviewRequest(BaseModel):
    upload_ids: List[int] = Field(..., min_length=1)
    knowledge_base_id: Optional[int] = None


class MatchCandidateOut(BaseModel):
    document_id: int
    document_name: str
    knowledge_base_id: Optional[int] = None
    match_type: str
    already_linked: bool = False
    linked_upload_id: Optional[int] = None


class UploadMatchPreviewOut(BaseModel):
    upload_id: int
    upload_name: str
    status: str
    candidates: List[MatchCandidateOut] = Field(default_factory=list)
    linked_document_id: Optional[int] = None


class MatchPreviewResponse(BaseModel):
    items: List[UploadMatchPreviewOut]


class MatchConfirmItem(BaseModel):
    upload_id: int
    document_id: int


class MatchConfirmRequest(BaseModel):
    links: List[MatchConfirmItem] = Field(..., min_length=1)


class DocumentSourceLinkOut(BaseModel):
    document_id: int
    document_name: str
    knowledge_base_id: Optional[int] = None
    upload_id: int
    upload_name: str
    upload_path: str
    confirmed_by: str
    confirmed_at: Optional[str] = None


class MatchConfirmResponse(BaseModel):
    links: List[DocumentSourceLinkOut]
