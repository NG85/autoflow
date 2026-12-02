"""推送发送记录：每个目的地一行，包括被抑制、已关掉的目的地。"""

from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, Column, DateTime, Index, Integer, String, Text, false, func
from sqlmodel import Field

from app.models.base import UUIDBaseModel


class NotificationDelivery(UUIDBaseModel, table=True):
    __tablename__ = "notification_deliveries"
    __table_args__ = (
        Index("ix_notification_deliveries_batch", "batch_id"),
        Index("ix_notification_deliveries_entity", "scene", "entity_type", "entity_id"),
        Index("ix_notification_deliveries_target", "target_id", "created_at"),
        Index("ix_notification_deliveries_created", "created_at"),
        Index("ix_notification_deliveries_mode", "mode", "scene", "created_at"),
    )

    batch_id: str = Field(sa_column=Column(String(64), nullable=False))
    scene: str = Field(sa_column=Column(String(64), nullable=False))
    variant: str = Field(default="", sa_column=Column(String(64), nullable=False, server_default=""))
    entity_type: str = Field(default="", sa_column=Column(String(32), nullable=False, server_default=""))
    entity_id: str = Field(default="", sa_column=Column(String(128), nullable=False, server_default=""))
    trigger_key: str = Field(default="", sa_column=Column(String(128), nullable=False, server_default=""))
    # user / group
    target_type: str = Field(sa_column=Column(String(16), nullable=False))
    # 个人优先 user_id，取不到时为 open_id；群为 chat_id
    target_id: str = Field(sa_column=Column(String(128), nullable=False))
    target_name: Optional[str] = Field(default=None, sa_column=Column(String(255), nullable=True))
    platform: Optional[str] = Field(default=None, sa_column=Column(String(32), nullable=True))
    role: Optional[str] = Field(default=None, sa_column=Column(String(64), nullable=True))
    suppressed_by: Optional[str] = Field(default=None, sa_column=Column(String(64), nullable=True))
    # sent / failed / skipped；影子模式另有 legacy_only / pipeline_only / presentation_mismatch
    status: str = Field(sa_column=Column(String(32), nullable=False))
    error: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    retryable: Optional[bool] = Field(default=None, sa_column=Column(Boolean, nullable=True))
    billed: bool = Field(default=False, sa_column=Column(Boolean, nullable=False, server_default=false()))
    policy_version: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    audience_id: Optional[str] = Field(default=None, sa_column=Column(String(64), nullable=True))
    audience_version: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    # live / shadow
    mode: str = Field(default="live", sa_column=Column(String(16), nullable=False, server_default="live"))
    created_at: Optional[datetime] = Field(
        default=None,
        sa_column=Column(DateTime, nullable=False, server_default=func.now()),
    )
