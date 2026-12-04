"""拜访记录等事件的抄送规则配置。"""

from typing import Optional, List
from uuid import UUID

from sqlalchemy import BigInteger, Column, ForeignKey, Index, UniqueConstraint
from sqlmodel import Field, Relationship as SQLRelationship, SQLModel

from app.models.base import UpdatableBaseModel


# event_type 取登记册的 scene id。改值迁移与代码不一定同时上线，读取时旧值也认。
EVENT_TYPE_VISIT_RECORD = "visit_record"
EVENT_TYPE_VISIT_RECORD_CARD = "visit_record_card"
LEGACY_EVENT_TYPES = {EVENT_TYPE_VISIT_RECORD: (EVENT_TYPE_VISIT_RECORD_CARD,)}


def event_types_for_scene(scene: str) -> tuple:
    return (scene, *LEGACY_EVENT_TYPES.get(scene, ()))
SCOPE_TYPE_USER = "user"
SCOPE_TYPE_DEPARTMENT = "department"
SCOPE_TYPE_GLOBAL = "global"


class NotificationCcRule(UpdatableBaseModel, SQLModel, table=True):
    __tablename__ = "notification_cc_rules"
    __table_args__ = (
        Index(
            "ix_notification_cc_rules_event_scope_user_enabled",
            "event_type",
            "scope_type",
            "scope_user_id",
            "enabled",
        ),
        Index(
            "ix_notification_cc_rules_event_scope_enabled",
            "event_type",
            "scope_type",
            "enabled",
        ),
        Index(
            "ix_notification_cc_rules_event_scope_dept_enabled",
            "event_type",
            "scope_type",
            "scope_department_id",
            "enabled",
        ),
    )

    id: Optional[int] = Field(
        default=None,
        sa_column=Column(BigInteger, primary_key=True, autoincrement=True),
    )
    event_type: str = Field(max_length=64, index=True, description="场景 id，如 visit_record")
    scope_type: str = Field(
        max_length=32,
        index=True,
        description="匹配维度：user / department / global",
    )
    scope_user_id: Optional[UUID] = Field(
        default=None,
        foreign_key="users.id",
        index=True,
        description="scope_type=user 时：录入人 users.id",
    )
    scope_department_id: Optional[str] = Field(
        default=None,
        max_length=255,
        index=True,
        description="scope_type=department 时：录入人主部门 department_mirror.unique_id",
    )
    include_children: bool = Field(
        default=False,
        description="scope_type=department 时：为 true 则录入人所在部门为配置部门的子部门也命中",
    )
    priority: int = Field(default=0, description="管理端排序与日志，不参与过滤")
    enabled: bool = Field(default=True, index=True)
    description: Optional[str] = Field(default=None, max_length=512)

    recipients: List["NotificationCcRuleRecipient"] = SQLRelationship(
        sa_relationship_kwargs={
            "lazy": "selectin",
            "primaryjoin": "NotificationCcRule.id == foreign(NotificationCcRuleRecipient.rule_id)",
        },
    )


class NotificationCcRuleRecipient(UpdatableBaseModel, SQLModel, table=True):
    __tablename__ = "notification_cc_rule_recipients"
    __table_args__ = (
        UniqueConstraint("rule_id", "user_id", name="uq_notification_cc_rule_recipient"),
    )

    id: Optional[int] = Field(
        default=None,
        sa_column=Column(BigInteger, primary_key=True, autoincrement=True),
    )
    rule_id: int = Field(
        sa_column=Column(
            BigInteger,
            ForeignKey("notification_cc_rules.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    user_id: UUID = Field(foreign_key="users.id", index=True)
