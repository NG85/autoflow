"""销售周计划与周度报告相关模型（11 张 CRM 归属表）。

金额统一 Numeric(18,2)；时间统一存 UTC。
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Optional
from uuid import UUID

from sqlalchemy import JSON, Column, DateTime, Index, Numeric, Text, UniqueConstraint
from sqlmodel import Field, SQLModel

from app.models.base import UUIDBaseModel, UpdatableBaseModel

# 模板状态
TEMPLATE_STATUS_DRAFT = "draft"
TEMPLATE_STATUS_ACTIVE = "active"
TEMPLATE_STATUS_RETIRED = "retired"

# 周期状态
PERIOD_STATUS_SCHEDULED = "scheduled"
PERIOD_STATUS_OPEN = "open"
PERIOD_STATUS_LOCKED = "locked"

# 应填人状态
OWNER_STATE_PENDING = "pending"
OWNER_STATE_DRAFT = "draft"
OWNER_STATE_SUBMITTED = "submitted"
OWNER_STATE_MISSING = "missing"

# 提交状态
SUBMISSION_STATUS_DRAFT = "draft"
SUBMISSION_STATUS_SUBMITTED = "submitted"

# 计划受控例外
PLAN_STATUS_PLANNED = "planned"
PLAN_STATUS_NO_COMMITMENT = "no_commitment"

# 支持需求状态
SUPPORT_STATUS_PENDING = "pending"
SUPPORT_STATUS_NOT_REQUIRED = "not_required"

# 报告
REPORT_TYPE_PREVIEW = "preview"
REPORT_TYPE_FORMAL = "formal"
REPORT_SCOPE_LEADER = "leader"
REPORT_SCOPE_CXO = "cxo"
REPORT_STATUS_PROCESSING = "processing"
REPORT_STATUS_PUBLISHED = "published"
REPORT_STATUS_FAILED = "failed"

# AI 状态
AI_STATUS_PENDING = "pending"
AI_STATUS_SUCCESS = "success"
AI_STATUS_FAILED = "failed"

# task log
TASK_STATUS_RUNNING = "running"
TASK_STATUS_SUCCESS = "success"
TASK_STATUS_FAILED = "failed"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class CRMWeeklyPlanTemplate(UUIDBaseModel, UpdatableBaseModel, table=True):
    """周计划表单模板（版本冻结）。"""

    model_config = {"from_attributes": True}
    __tablename__ = "crm_weekly_plan_template"

    version: int = Field(index=True, nullable=False, description="递增版本")
    name: str = Field(max_length=255, nullable=False, description="模板名称")
    status: str = Field(default=TEMPLATE_STATUS_DRAFT, max_length=32, nullable=False, description="draft/active/retired")
    schema_json: dict[str, Any] = Field(sa_column=Column(JSON, nullable=False), description="表单 schema")
    effective_from: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True), description="生效周期起始"
    )
    created_by: Optional[str] = Field(default=None, max_length=255, nullable=True)

    __table_args__ = (
        UniqueConstraint("version", name="ux_crm_weekly_plan_template_version"),
    )


class CRMWeeklyPlanPeriod(UUIDBaseModel, UpdatableBaseModel, table=True):
    """周计划周期。"""

    model_config = {"from_attributes": True}
    __tablename__ = "crm_weekly_plan_period"

    period_key: str = Field(max_length=16, index=True, nullable=False, description="ISO 周期键，如 2026-W51")
    plan_week_key: str = Field(max_length=16, nullable=False, description="计划周键（+1 周）")
    report_date: Optional[date] = Field(default=None, nullable=True, description="数据截止日（回款周周日）")
    template_version: int = Field(nullable=False, description="开窗时冻结的模板版本")
    open_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    lock_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    report_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    preview_report_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    preview_push_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    remind_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    report_push_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    data_cutoff_at: Optional[datetime] = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True), description="数据截止时点（周日 24:00）"
    )
    status: str = Field(default=PERIOD_STATUS_SCHEDULED, max_length=32, nullable=False, description="scheduled/open/locked")
    lock_policy: str = Field(default="closed", max_length=32, nullable=False)
    expected_count: int = Field(default=0, nullable=False, description="应填人数")

    __table_args__ = (
        UniqueConstraint("period_key", name="ux_crm_weekly_plan_period_key"),
        Index("idx_weekly_plan_period_status", "status"),
    )


class CRMWeeklyPlanOwner(UUIDBaseModel, UpdatableBaseModel, table=True):
    """周期 × 应填人（销售 + 团队负责人本人）。"""

    model_config = {"from_attributes": True}
    __tablename__ = "crm_weekly_plan_owner"

    period_id: UUID = Field(foreign_key="crm_weekly_plan_period.id", index=True, nullable=False)
    period_key: str = Field(max_length=16, index=True, nullable=False)
    owner_id: str = Field(
        max_length=255, index=True, nullable=False,
        description="有系统账号为 users.id；未开通账号时为 crm_user_id，锁定前开通后自动换绑",
    )
    owner_name: str = Field(default="", max_length=255, nullable=False)
    crm_user_id: str = Field(default="", max_length=100, nullable=False, description="组架关系中的 CRM 用户 ID")
    has_account: bool = Field(default=True, nullable=False, description="是否已开通有效系统账号")
    in_roster: bool = Field(default=True, nullable=False, description="是否在组架应填名单内；名单外自行填写的为 false，不计入应填 / 已填")
    dept_id: str = Field(default="", max_length=100, index=True, nullable=False, description="统计归属部门快照")
    dept_name: str = Field(default="", max_length=255, nullable=False)
    is_leader: bool = Field(default=False, nullable=False)
    state: str = Field(default=OWNER_STATE_PENDING, max_length=32, nullable=False)
    excluded: bool = Field(default=False, nullable=False)
    excluded_reason: Optional[str] = Field(default=None, max_length=500, nullable=True)
    excluded_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    submission_id: Optional[UUID] = Field(default=None, nullable=True)

    __table_args__ = (
        UniqueConstraint("period_id", "owner_id", name="ux_crm_weekly_plan_owner"),
        Index("idx_weekly_plan_owner_period_dept", "period_key", "dept_id"),
    )


class CRMWeeklyPlanSubmission(UUIDBaseModel, UpdatableBaseModel, table=True):
    """周期提交（草稿 / 已提交共用一行）。"""

    model_config = {"from_attributes": True}
    __tablename__ = "crm_weekly_plan_submission"

    period_id: UUID = Field(foreign_key="crm_weekly_plan_period.id", index=True, nullable=False)
    period_key: str = Field(max_length=16, index=True, nullable=False)
    owner_id: str = Field(max_length=255, index=True, nullable=False)
    owner_name: str = Field(default="", max_length=255, nullable=False)
    dept_id: str = Field(default="", max_length=100, nullable=False)
    status: str = Field(default=SUBMISSION_STATUS_DRAFT, max_length=32, nullable=False)
    version: int = Field(default=1, nullable=False, description="乐观锁版本，每次写操作 +1")
    amend_reason: Optional[str] = Field(default=None, max_length=500, nullable=True)
    amended_by: Optional[str] = Field(default=None, max_length=255, nullable=True)
    template_version: int = Field(nullable=False)
    unbilled_amount: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(18, 2), nullable=True))
    overdue_amount: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(18, 2), nullable=True))
    outstanding_amount: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(18, 2), nullable=True))
    received_amount: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(18, 2), nullable=True))
    values_ext_json: Optional[dict[str, Any]] = Field(default=None, sa_column=Column(JSON, nullable=True))
    no_support_needed: bool = Field(default=False, nullable=False)
    first_submit_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    submit_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    locked_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    data_origin: str = Field(default="sales_confirmed", max_length=32, nullable=False)
    plan_status: Optional[str] = Field(default=None, max_length=32, nullable=True)
    plan_status_reason: Optional[str] = Field(default=None, max_length=32, nullable=True)

    __table_args__ = (
        UniqueConstraint("period_id", "owner_id", name="ux_crm_weekly_plan_submission"),
        Index("idx_weekly_plan_submission_period_status", "period_key", "status"),
    )


class CRMWeeklyPlanSubmissionVersion(UUIDBaseModel, table=True):
    """提交版本快照（只增不改）。"""

    model_config = {"from_attributes": True}
    __tablename__ = "crm_weekly_plan_submission_version"

    submission_id: UUID = Field(foreign_key="crm_weekly_plan_submission.id", index=True, nullable=False)
    period_id: UUID = Field(foreign_key="crm_weekly_plan_period.id", index=True, nullable=False)
    period_key: str = Field(max_length=16, index=True, nullable=False)
    owner_id: str = Field(max_length=255, index=True, nullable=False)
    version: int = Field(nullable=False)
    status: str = Field(default=SUBMISSION_STATUS_SUBMITTED, max_length=32, nullable=False)
    data_origin: str = Field(default="sales_confirmed", max_length=32, nullable=False)
    snapshot_json: dict[str, Any] = Field(sa_column=Column(JSON, nullable=False))
    amend_reason: Optional[str] = Field(default=None, max_length=500, nullable=True)
    amended_by: Optional[str] = Field(default=None, max_length=255, nullable=True)
    created_at: datetime = Field(default_factory=_utcnow, sa_type=DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("submission_id", "version", name="ux_crm_weekly_plan_submission_version"),
    )


class CRMWeeklyPlanItem(UUIDBaseModel, UpdatableBaseModel, table=True):
    """下周工作计划事项（稳定 item_id）。"""

    model_config = {"from_attributes": True}
    __tablename__ = "crm_weekly_plan_item"

    submission_id: UUID = Field(foreign_key="crm_weekly_plan_submission.id", index=True, nullable=False)
    seq: int = Field(default=0, nullable=False)
    entity_type: str = Field(default="none", max_length=32, nullable=False)
    entity_id: Optional[str] = Field(default=None, max_length=255, nullable=True)
    entity_name: Optional[str] = Field(default=None, max_length=255, nullable=True)
    account_id: Optional[str] = Field(default=None, max_length=255, nullable=True)
    account_name: Optional[str] = Field(default=None, max_length=255, nullable=True)
    opportunity_id: Optional[str] = Field(default=None, max_length=255, nullable=True)
    opportunity_name: Optional[str] = Field(default=None, max_length=255, nullable=True)
    action: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    expected_result: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    priority: Optional[str] = Field(default=None, max_length=16, nullable=True)
    milestone_date: Optional[date] = Field(default=None, nullable=True)
    milestone_text: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    values_ext_json: Optional[dict[str, Any]] = Field(
        default=None, sa_column=Column(JSON, nullable=True), description="本行模板自定义字段"
    )

    __table_args__ = (
        Index("idx_weekly_plan_item_submission_seq", "submission_id", "seq"),
        Index("idx_weekly_plan_item_entity", "entity_type", "entity_id"),
    )


class CRMWeeklySupportRequest(UUIDBaseModel, UpdatableBaseModel, table=True):
    """困难与支持需求（本期只记录；处理流转后续由 Aldebaran 接入）。"""

    model_config = {"from_attributes": True}
    __tablename__ = "crm_weekly_support_request"

    submission_id: UUID = Field(foreign_key="crm_weekly_plan_submission.id", index=True, nullable=False)
    period_key: str = Field(max_length=16, index=True, nullable=False)
    owner_id: str = Field(max_length=255, index=True, nullable=False)
    seq: int = Field(default=0, nullable=False)
    entity_type: str = Field(default="none", max_length=32, nullable=False)
    entity_id: Optional[str] = Field(default=None, max_length=255, nullable=True)
    entity_name: Optional[str] = Field(default=None, max_length=255, nullable=True)
    account_id: Optional[str] = Field(default=None, max_length=255, nullable=True)
    account_name: Optional[str] = Field(default=None, max_length=255, nullable=True)
    opportunity_id: Optional[str] = Field(default=None, max_length=255, nullable=True)
    opportunity_name: Optional[str] = Field(default=None, max_length=255, nullable=True)
    difficulty_text: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    needs_support: bool = Field(default=True, nullable=False)
    needs_cross_team: bool = Field(default=False, nullable=False)
    support_types: Optional[list[str]] = Field(default=None, sa_column=Column(JSON, nullable=True))
    urgency: Optional[str] = Field(default=None, max_length=16, nullable=True)
    expect_date: Optional[date] = Field(default=None, nullable=True)
    extra_note: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    values_ext_json: Optional[dict[str, Any]] = Field(
        default=None, sa_column=Column(JSON, nullable=True), description="本行模板自定义字段"
    )
    status: str = Field(default=SUPPORT_STATUS_PENDING, max_length=32, nullable=False)

    __table_args__ = (
        Index("idx_weekly_support_period_status", "period_key", "status"),
        Index("idx_weekly_support_owner", "owner_id"),
        Index("idx_weekly_support_entity", "entity_type", "entity_id"),
    )


class CRMWeeklyPlanAIAnalysis(UUIDBaseModel, table=True):
    """个人 AI 分析（绑定 submission_version）。"""

    model_config = {"from_attributes": True}
    __tablename__ = "crm_weekly_plan_ai_analysis"

    submission_id: UUID = Field(foreign_key="crm_weekly_plan_submission.id", index=True, nullable=False)
    submission_version: int = Field(nullable=False)
    period_key: str = Field(max_length=16, index=True, nullable=False)
    owner_id: str = Field(max_length=255, index=True, nullable=False)
    status: str = Field(default=AI_STATUS_PENDING, max_length=16, nullable=False)
    model: Optional[str] = Field(default=None, max_length=128, nullable=True)
    prompt_version: Optional[str] = Field(default=None, max_length=32, nullable=True)
    fact_snapshot_hash: Optional[str] = Field(default=None, max_length=64, nullable=True)
    fact_snapshot_json: Optional[dict[str, Any]] = Field(default=None, sa_column=Column(JSON, nullable=True))
    result_json: Optional[dict[str, Any]] = Field(default=None, sa_column=Column(JSON, nullable=True))
    error_message: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    created_at: datetime = Field(default_factory=_utcnow, sa_type=DateTime(timezone=True))
    finished_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))

    __table_args__ = (
        UniqueConstraint("submission_id", "submission_version", name="ux_weekly_plan_ai_version"),
    )


class CRMWeeklyPlanReport(UUIDBaseModel, UpdatableBaseModel, table=True):
    """周度报告快照（preview / formal）。"""

    model_config = {"from_attributes": True}
    __tablename__ = "crm_weekly_plan_report"

    period_key: str = Field(max_length=16, index=True, nullable=False)
    scope_type: str = Field(max_length=16, nullable=False, description="leader / cxo")
    scope_id: str = Field(max_length=100, nullable=False, description="部门 id 或 root")
    scope_name: str = Field(default="", max_length=255, nullable=False)
    report_type: str = Field(max_length=16, nullable=False, description="preview / formal")
    report_key: str = Field(max_length=64, nullable=False)
    title: str = Field(default="", max_length=255, nullable=False)
    markdown: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    metric_json: Optional[dict[str, Any]] = Field(default=None, sa_column=Column(JSON, nullable=True))
    team_ai_json: Optional[dict[str, Any]] = Field(default=None, sa_column=Column(JSON, nullable=True))
    member_ai_json: Optional[list[Any]] = Field(default=None, sa_column=Column(JSON, nullable=True))
    missing_owners_json: Optional[Any] = Field(default=None, sa_column=Column(JSON, nullable=True))
    status: str = Field(default=REPORT_STATUS_PROCESSING, max_length=16, nullable=False)
    version: int = Field(default=1, nullable=False)
    generated_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    data_cutoff_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    first_published_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    error_message: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))

    __table_args__ = (
        UniqueConstraint(
            "period_key", "scope_type", "scope_id", "report_type", name="ux_crm_weekly_plan_report"
        ),
        Index("idx_weekly_plan_report_period_type", "period_key", "report_type"),
    )


class CRMWeeklyPlanTaskLog(UUIDBaseModel, table=True):
    """动作幂等日志。"""

    model_config = {"from_attributes": True}
    __tablename__ = "crm_weekly_plan_task_log"

    period_key: str = Field(max_length=16, index=True, nullable=False)
    task_type: str = Field(max_length=32, nullable=False)
    target_id: str = Field(default="", max_length=255, nullable=False)
    idem_key: str = Field(max_length=255, nullable=False)
    status: str = Field(default=TASK_STATUS_RUNNING, max_length=16, nullable=False)
    attempt: int = Field(default=1, nullable=False)
    error: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    started_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    finished_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    created_at: datetime = Field(default_factory=_utcnow, sa_type=DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("idem_key", name="ux_crm_weekly_plan_task_log_idem"),
        Index("idx_weekly_plan_task_log_period_type", "period_key", "task_type"),
    )


class CRMWeeklyPlanConfig(SQLModel, table=True):
    """单行租户节奏与口径配置。"""

    model_config = {"from_attributes": True}
    __tablename__ = "crm_weekly_plan_config"

    id: Optional[int] = Field(default=1, primary_key=True)
    timezone: str = Field(default="Asia/Shanghai", max_length=64, nullable=False)
    open_weekday: int = Field(default=4, nullable=False, description="Python weekday：周一=0")
    open_time: str = Field(default="00:00", max_length=8, nullable=False)
    lock_weekday: int = Field(default=0, nullable=False)
    lock_time: str = Field(default="00:00", max_length=8, nullable=False)
    preview_report_weekday: int = Field(default=6, nullable=False)
    preview_report_time: str = Field(default="14:00", max_length=8, nullable=False)
    preview_push_weekday: int = Field(default=6, nullable=False)
    preview_push_time: str = Field(default="15:00", max_length=8, nullable=False)
    remind_weekday: int = Field(default=5, nullable=False)
    remind_time: str = Field(default="09:00", max_length=8, nullable=False)
    report_weekday: int = Field(default=0, nullable=False)
    report_time: str = Field(default="00:30", max_length=8, nullable=False)
    report_push_weekday: int = Field(default=0, nullable=False)
    report_push_time: str = Field(default="09:00", max_length=8, nullable=False)
    report_blocks_json: Optional[dict[str, Any]] = Field(default=None, sa_column=Column(JSON, nullable=True))
    ai_config_json: Optional[dict[str, Any]] = Field(default=None, sa_column=Column(JSON, nullable=True))
    updated_by: Optional[str] = Field(default=None, max_length=255, nullable=True)
    updated_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
