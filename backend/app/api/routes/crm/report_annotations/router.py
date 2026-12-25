"""报告正文划词评论与建任务。

subject_type：entity_insight（团队/CXO 今日重点、拜访复盘、例会管理评价）、bi_report（例会复盘）、
review_cxo_report（review session 报告）、weekly_plan_report（周计划报告）。

能看这份报告正文的人才能读写。看不到或不存在都返回 404，不区分原因。
查库失败返回 503，不当作没有评论。
"""

import logging
from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.exc import SQLAlchemyError

from app.api.deps import CurrentUserDep, SessionDep
from app.exceptions import InternalServerError
from app.services.report_annotations.adapters import SUBJECT_TYPES, ReportAnnotationUnavailable
from app.services.report_annotations.notify import notify_comment
from app.services.report_annotations.service import (
    ReportAnnotationConflict,
    ReportAnnotationForbidden,
    ReportAnnotationInvalid,
    ReportAnnotationNotFound,
    attach_task,
    create_comment,
    load_annotations,
    update_comment,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["crm", "crm/report-annotations"])

_REF_MAX = 50
_MENTION_MAX = 50
_CONTENT_MAX = 2000
_QUOTE_MAX = 1000


class AnnotationAnchor(BaseModel):
    """选中的原文和位置。未知键忽略，客户端传的 source_ref 也忽略。"""

    model_config = ConfigDict(extra="ignore")

    field: str = Field(
        min_length=1,
        max_length=32,
        description="summary、detail_text、report_content 或 markdown，按报告类型限定",
    )
    quote: str = Field(description="选中的原文，去掉首尾空白后 1 到 1000 字")
    prefix: str = Field(default="", max_length=64)
    suffix: str = Field(default="", max_length=64)
    start_offset: Optional[int] = Field(default=None, ge=0)
    end_offset: Optional[int] = Field(default=None, ge=0)

    @field_validator("prefix", "suffix", mode="before")
    @classmethod
    def blank_if_none(cls, value):
        return "" if value is None else value

    @field_validator("quote")
    @classmethod
    def quote_length(cls, value: str) -> str:
        if not 1 <= len(value.strip()) <= _QUOTE_MAX:
            raise ValueError("quote 须为 1 到 1000 字")
        return value

    @model_validator(mode="after")
    def offsets(self) -> "AnnotationAnchor":
        start, end = self.start_offset, self.end_offset
        if (start is None) != (end is None):
            raise ValueError("start_offset 和 end_offset 须同时为空或同时有值")
        if start is not None and end is not None and start >= end:
            raise ValueError("start_offset 须小于 end_offset")
        return self


class AnnotationMention(BaseModel):
    user_id: str = Field(min_length=1, max_length=255, description="本地 user id")
    name: str = Field(min_length=1, max_length=64, description="正文里 @ 后面的姓名")

    @field_validator("user_id", "name")
    @classmethod
    def non_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("user_id 和 name 不能为空白")
        return value


def _check_content(value: str) -> str:
    if not 1 <= len(value.strip()) <= _CONTENT_MAX:
        raise ValueError("content 须为 1 到 2000 字")
    return value


def _check_mentions(value: List[AnnotationMention]) -> List[AnnotationMention]:
    keys = {item.user_id.strip().lower().replace("-", "") for item in value}
    if len(keys) > _MENTION_MAX:
        raise ValueError("mentions 最多 50 人")
    return value


class AnnotationCommentCreate(BaseModel):
    id: str = Field(description="前端生成的评论 UUID。同一次提交重试沿用")
    subject_type: str = Field(min_length=1, max_length=64)
    ref: str = Field(min_length=1, max_length=255)
    anchor: Optional[AnnotationAnchor] = None
    reply_to_id: Optional[str] = Field(default=None, max_length=36)
    content: str
    mentions: List[AnnotationMention] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def uuid_id(cls, value: str) -> str:
        try:
            return str(UUID(value.strip()))
        except (ValueError, AttributeError) as exc:
            raise ValueError("id 须为 UUID") from exc

    @field_validator("content")
    @classmethod
    def content_length(cls, value: str) -> str:
        return _check_content(value)

    @field_validator("mentions")
    @classmethod
    def mention_count(cls, value: List[AnnotationMention]) -> List[AnnotationMention]:
        return _check_mentions(value)


class AnnotationCommentUpdate(BaseModel):
    subject_type: str = Field(min_length=1, max_length=64)
    ref: str = Field(min_length=1, max_length=255)
    content: str
    mentions: List[AnnotationMention] = Field(default_factory=list)

    @field_validator("content")
    @classmethod
    def content_length(cls, value: str) -> str:
        return _check_content(value)

    @field_validator("mentions")
    @classmethod
    def mention_count(cls, value: List[AnnotationMention]) -> List[AnnotationMention]:
        return _check_mentions(value)


class AnnotationTaskLink(BaseModel):
    subject_type: str = Field(min_length=1, max_length=64)
    ref: str = Field(min_length=1, max_length=255)
    todo_id: str = Field(min_length=1, max_length=255)
    anchor: AnnotationAnchor


def _require_subject_type(subject_type: str) -> None:
    if subject_type not in SUBJECT_TYPES:
        raise HTTPException(status_code=422, detail=f"subject_type 不支持：{subject_type}")


def _ok(data):
    return {"code": 0, "message": "success", "data": data}


def _raise_for(db_session: SessionDep, exc: Exception):
    if isinstance(exc, HTTPException):
        raise exc
    if isinstance(exc, ReportAnnotationNotFound):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, ReportAnnotationForbidden):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(exc, ReportAnnotationConflict):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, ReportAnnotationInvalid):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if isinstance(exc, (ReportAnnotationUnavailable, SQLAlchemyError)):
        logger.warning("报告评论查库失败: %s", type(exc).__name__)
        try:
            db_session.rollback()
        except Exception:
            pass
        raise HTTPException(status_code=503, detail="暂时无法加载讨论，请稍后重试") from exc
    logger.exception(exc)
    raise InternalServerError()


@router.get("/crm/report-annotations")
def get_report_annotations(
    db_session: SessionDep,
    user: CurrentUserDep,
    subject_type: str = Query(description="entity_insight / bi_report / review_cxo_report / weekly_plan_report"),
    ref: List[str] = Query(description="报告 id，可重复。按字符串去重后最多 50 个"),
):
    """读取多份报告的评论和任务。不存在或无权看的 ref 不出现在结果里。"""
    _require_subject_type(subject_type)
    refs = list(dict.fromkeys(item.strip() for item in ref if item and item.strip()))
    if not refs or len(refs) > _REF_MAX:
        raise HTTPException(status_code=422, detail="ref 须为 1 到 50 个")
    try:
        return _ok(load_annotations(db_session, subject_type=subject_type, refs=refs, user_id=str(user.id)))
    except Exception as exc:
        _raise_for(db_session, exc)


@router.post("/crm/report-annotations/comments")
def create_report_annotation_comment(
    db_session: SessionDep,
    user: CurrentUserDep,
    payload: AnnotationCommentCreate,
):
    """写主评论或回复。主评论必须带 anchor，回复不能带。重复 id 且内容相同时返回原评论，不再通知。"""
    _require_subject_type(payload.subject_type)
    try:
        saved = create_comment(
            db_session,
            user_id=str(user.id),
            comment_id=payload.id,
            subject_type=payload.subject_type,
            ref=payload.ref,
            content=payload.content,
            reply_to_id=payload.reply_to_id,
            anchor=payload.anchor.model_dump() if payload.anchor else None,
            mentions=[item.model_dump() for item in payload.mentions],
        )
    except Exception as exc:
        _raise_for(db_session, exc)
    notify_comment(db_session, saved, author_name=saved.item.get("author") or "")
    return _ok(saved.item)


@router.patch("/crm/report-annotations/comments/{comment_id}")
def update_report_annotation_comment(
    db_session: SessionDep,
    user: CurrentUserDep,
    comment_id: str,
    payload: AnnotationCommentUpdate,
):
    """修改本人评论的正文和 @ 名单，原文不变。正文和 @ 的人都没变时不再通知。"""
    _require_subject_type(payload.subject_type)
    try:
        saved = update_comment(
            db_session,
            user_id=str(user.id),
            comment_id=comment_id,
            subject_type=payload.subject_type,
            ref=payload.ref,
            content=payload.content,
            mentions=[item.model_dump() for item in payload.mentions],
        )
    except Exception as exc:
        _raise_for(db_session, exc)
    notify_comment(db_session, saved, author_name=saved.item.get("author") or "")
    return _ok(saved.item)


@router.post("/crm/report-annotations/tasks")
def link_report_annotation_task(
    db_session: SessionDep,
    user: CurrentUserDep,
    payload: AnnotationTaskLink,
):
    """把 base-api 已建好的任务挂到报告。只能挂自己创建或负责的任务，同一任务在同一报告只挂一次。"""
    _require_subject_type(payload.subject_type)
    try:
        data = attach_task(
            db_session,
            user_id=str(user.id),
            subject_type=payload.subject_type,
            ref=payload.ref,
            todo_id=payload.todo_id,
            anchor=payload.anchor.model_dump(),
        )
    except Exception as exc:
        _raise_for(db_session, exc)
    return _ok(data)
