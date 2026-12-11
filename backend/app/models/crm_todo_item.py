"""当前任务表。表由任务服务维护，Autoflow 只读，不建表、不迁移。

业务任务 id 是 unique_id。状态以物化后的 status 为准：
PENDING、IN_PROGRESS、COMPLETED、CANCELLED。
人的进度在 owner_status，AI 进度在 ai_status，两者都非空。
"""

from datetime import date, datetime
from typing import Optional

from sqlalchemy import Column, Text
from sqlmodel import Field, SQLModel


class CRMTodoItem(SQLModel, table=True):
    __tablename__ = "crm_todo_items"

    id: Optional[int] = Field(default=None, primary_key=True, description="物理主键")
    unique_id: str = Field(max_length=255, unique=True, description="业务任务 id")
    title: str = Field(max_length=255, description="标题")
    description: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    owner_status: str = Field(default="UNSET", max_length=50, description="人的进度")
    owner_completed_at: Optional[datetime] = Field(default=None)
    ai_status: str = Field(default="NOT_EVALUATED", max_length=50, description="AI 进度")
    ai_verified_at: Optional[datetime] = Field(default=None)
    ai_note: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    eval_time: Optional[datetime] = Field(default=None)
    status: str = Field(default="PENDING", max_length=50, description="物化状态")
    completion_date: Optional[datetime] = Field(default=None)
    completion_note: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    cancelled_at: Optional[datetime] = Field(default=None)
    cancel_reason: Optional[str] = Field(default=None, max_length=500)
    priority: Optional[str] = Field(default=None, max_length=50)
    start_date: Optional[date] = Field(default=None)
    due_date: Optional[date] = Field(default=None)
    due_time: Optional[datetime] = Field(default=None)
    reminder_date: Optional[date] = Field(default=None)
    owner_id: Optional[str] = Field(default=None, max_length=255)
    owner_name: Optional[str] = Field(default=None, max_length=255)
    opportunity_id: Optional[str] = Field(default=None, max_length=255)
    opportunity_name: Optional[str] = Field(default=None, max_length=255)
    opportunity_stage: Optional[str] = Field(default=None, max_length=255)
    account_id: Optional[str] = Field(default=None, max_length=255)
    account_name: Optional[str] = Field(default=None, max_length=255)
    department: Optional[str] = Field(default=None, max_length=255)
    department_id: Optional[str] = Field(default=None, max_length=255)
    todo_type: Optional[str] = Field(default=None, max_length=50)
    category: Optional[str] = Field(default=None, max_length=50)
    tags: Optional[str] = Field(default=None, max_length=255)
    todo_suggestion: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    suggested_material: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    data_source: Optional[str] = Field(default=None, max_length=50)
    creator: Optional[str] = Field(default=None, max_length=255)
    creator_id: Optional[str] = Field(default=None, max_length=255)
    last_modifier: Optional[str] = Field(default=None, max_length=255)
    user_update_time: Optional[datetime] = Field(default=None)
    create_time: Optional[datetime] = Field(default=None)
    update_time: Optional[datetime] = Field(default=None)
    is_deleted: bool = Field(default=False, description="软删标记")
    delete_time: Optional[datetime] = Field(default=None)
    correlation_id: Optional[str] = Field(default=None, max_length=255)
    source_entity_type: Optional[str] = Field(default=None, max_length=50)
    source_entity_id: Optional[str] = Field(default=None, max_length=255)
    idempotency_key: Optional[str] = Field(default=None, max_length=128)
    version: int = Field(default=1, description="乐观锁版本")


class CRMTodoAssignee(SQLModel, table=True):
    """负责人和参与人。角色 OWNER 或 PARTICIPANT。"""

    __tablename__ = "crm_todo_assignees"

    id: Optional[int] = Field(default=None, primary_key=True)
    unique_id: str = Field(max_length=64)
    todo_unique_id: str = Field(max_length=255, description="crm_todo_items.unique_id")
    user_id: str = Field(max_length=255)
    user_name: Optional[str] = Field(default=None, max_length=255)
    role: str = Field(default="OWNER", max_length=32)
    assignee_status: Optional[str] = Field(default=None, max_length=50)
    created_at: datetime = Field()
    updated_at: datetime = Field()


class CRMTodoExternalLink(SQLModel, table=True):
    """飞书或钉钉外部任务。同步成功的外部 id 取 sync_status=SYNCED 的 external_id。"""

    __tablename__ = "crm_todo_external_links"

    id: Optional[int] = Field(default=None, primary_key=True)
    unique_id: str = Field(max_length=64)
    todo_unique_id: str = Field(max_length=255, description="crm_todo_items.unique_id")
    provider: str = Field(max_length=32, description="feishu 或 dingtalk")
    external_id: str = Field(max_length=255)
    external_task_id: Optional[str] = Field(default=None, max_length=255)
    sync_status: str = Field(default="PENDING", max_length=32)
    sync_error: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    last_synced_at: Optional[datetime] = Field(default=None)
    created_at: datetime = Field()
    updated_at: datetime = Field()
