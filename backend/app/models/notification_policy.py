"""推送场景策略版本、场景切换状态、批次载荷。"""

from datetime import datetime
from typing import Any, Dict, Optional
from uuid import UUID

from sqlalchemy import JSON, Boolean, Column, DateTime, Index, Integer, String, Text, UniqueConstraint, false, func
from sqlmodel import Field

from app.models.base import UUIDBaseModel


class NotificationPolicyVersion(UUIDBaseModel, table=True):
    """每个场景只有一个生效版本。保存即新增版本，回滚是把旧版本设为生效。"""

    __tablename__ = "notification_policy_versions"
    __table_args__ = (
        UniqueConstraint("scene", "version", name="ux_notification_policy_version"),
        Index("ix_notification_policy_versions_active", "scene", "is_active"),
    )

    scene: str = Field(sa_column=Column(String(64), nullable=False))
    version: int = Field(sa_column=Column(Integer, nullable=False))
    body: Dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    is_active: bool = Field(default=False, sa_column=Column(Boolean, nullable=False, server_default=false()))
    created_by: Optional[UUID] = Field(default=None, nullable=True)
    note: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    created_at: Optional[datetime] = Field(
        default=None,
        sa_column=Column(DateTime, nullable=False, server_default=func.now()),
    )


class NotificationAudienceVersion(UUIDBaseModel, table=True):
    """受众版本。场景按 audience_id 引用，始终跟随它的生效版本。"""

    __tablename__ = "notification_audience_versions"
    __table_args__ = (
        UniqueConstraint("audience_id", "version", name="ux_notification_audience_version"),
        Index("ix_notification_audience_versions_active", "audience_id", "is_active"),
    )

    audience_id: str = Field(sa_column=Column(String(64), nullable=False))
    name: Optional[str] = Field(default=None, sa_column=Column(String(255), nullable=True))
    context_type: str = Field(sa_column=Column(String(32), nullable=False))
    version: int = Field(sa_column=Column(Integer, nullable=False))
    body: Dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    is_active: bool = Field(default=False, sa_column=Column(Boolean, nullable=False, server_default=false()))
    created_by: Optional[UUID] = Field(default=None, nullable=True)
    note: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    created_at: Optional[datetime] = Field(
        default=None,
        sa_column=Column(DateTime, nullable=False, server_default=func.now()),
    )


class NotificationSceneCutover(UUIDBaseModel, table=True):
    """场景走哪条路径：legacy / shadow / pipeline。没有行就是 legacy。"""

    __tablename__ = "notification_scene_cutovers"
    __table_args__ = (UniqueConstraint("scene", name="ux_notification_scene_cutover"),)

    scene: str = Field(sa_column=Column(String(64), nullable=False))
    mode: str = Field(sa_column=Column(String(16), nullable=False))
    note: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    updated_by: Optional[UUID] = Field(default=None, nullable=True)
    updated_at: Optional[datetime] = Field(
        default=None,
        sa_column=Column(DateTime, nullable=False, server_default=func.now()),
    )
    # 进入当前 mode 以来的影子比对次数与有差异的次数
    shadow_runs: int = Field(default=0, sa_column=Column(Integer, nullable=False, server_default="0"))
    shadow_diff_runs: int = Field(default=0, sa_column=Column(Integer, nullable=False, server_default="0"))
    last_shadow_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime, nullable=True))
    last_diff_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime, nullable=True))


class NotificationDeliveryPayload(UUIDBaseModel, table=True):
    """批次重推时重建消息所需的请求内容。与发送记录同期清理。"""

    __tablename__ = "notification_delivery_payloads"
    __table_args__ = (
        UniqueConstraint("batch_id", name="ux_notification_delivery_payload_batch"),
        Index("ix_notification_delivery_payloads_created", "created_at"),
    )

    batch_id: str = Field(sa_column=Column(String(64), nullable=False))
    scene: str = Field(sa_column=Column(String(64), nullable=False))
    payload: Dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    created_at: Optional[datetime] = Field(
        default=None,
        sa_column=Column(DateTime, nullable=False, server_default=func.now()),
    )
