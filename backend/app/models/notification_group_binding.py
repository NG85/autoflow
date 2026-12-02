"""部门群绑定与推送配置操作日志。客户群、商机群不在这里，直接读 feishu_customer_group。"""

from datetime import datetime
from typing import Any, Dict, Optional
from uuid import UUID

from sqlalchemy import JSON, Boolean, Column, DateTime, Index, Integer, String, Text, false, func, true
from sqlmodel import Field

from app.models.base import UUIDBaseModel


class NotificationGroupBinding(UUIDBaseModel, table=True):
    __tablename__ = "notification_group_bindings"
    __table_args__ = (
        Index("ix_notification_group_bindings_department", "department_id"),
        Index("ix_notification_group_bindings_chat", "platform", "chat_id"),
    )

    department_id: Optional[str] = Field(default=None, sa_column=Column(String(128), nullable=True))
    department_name: Optional[str] = Field(default=None, sa_column=Column(String(255), nullable=True))
    include_children: bool = Field(default=False, sa_column=Column(Boolean, nullable=False, server_default=false()))
    # brief / review / review_visits / review_reports / all，对应旧配置的 notification_type
    group_type: str = Field(sa_column=Column(String(32), nullable=False))
    platform: str = Field(sa_column=Column(String(32), nullable=False))
    client_id: Optional[str] = Field(default=None, sa_column=Column(String(128), nullable=True))
    chat_id: str = Field(sa_column=Column(String(128), nullable=False))
    name: Optional[str] = Field(default=None, sa_column=Column(String(255), nullable=True))
    enabled: bool = Field(default=True, sa_column=Column(Boolean, nullable=False, server_default=true()))
    # 匹配顺序；导入时沿用旧配置的列表顺序
    sort_order: int = Field(default=0, sa_column=Column(Integer, nullable=False, server_default="0"))
    created_by: Optional[UUID] = Field(default=None, nullable=True)
    updated_by: Optional[UUID] = Field(default=None, nullable=True)
    created_at: Optional[datetime] = Field(
        default=None,
        sa_column=Column(DateTime, nullable=False, server_default=func.now()),
    )
    updated_at: Optional[datetime] = Field(
        default=None,
        sa_column=Column(DateTime, nullable=False, server_default=func.now()),
    )


class NotificationConfigAuditLog(UUIDBaseModel, table=True):
    """不做版本管理的推送配置（部门群绑定、抄送规则）的写操作日志。"""

    __tablename__ = "notification_config_audit_logs"
    __table_args__ = (
        Index("ix_notification_config_audit_logs_target", "target_type", "target_id"),
        Index("ix_notification_config_audit_logs_created", "created_at"),
    )

    target_type: str = Field(sa_column=Column(String(32), nullable=False))
    target_id: str = Field(sa_column=Column(String(64), nullable=False))
    action: str = Field(sa_column=Column(String(16), nullable=False))
    operator: Optional[UUID] = Field(default=None, nullable=True)
    before: Optional[Dict[str, Any]] = Field(default=None, sa_column=Column(JSON, nullable=True))
    after: Optional[Dict[str, Any]] = Field(default=None, sa_column=Column(JSON, nullable=True))
    note: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    created_at: Optional[datetime] = Field(
        default=None,
        sa_column=Column(DateTime, nullable=False, server_default=func.now()),
    )
