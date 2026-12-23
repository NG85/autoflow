from typing import List, Literal, Optional
from datetime import date, datetime
from uuid import UUID
from pydantic import BaseModel, Field, model_validator


from .visit_record import AccountTagOptionOut, CRMComment


# =========================
# CRM Weekly Followup (周跟进总结)
# =========================

WeeklyFollowupScope = Literal["my", "department", "company"]


class _WeeklyFollowupWeekRangeQueryMixin(BaseModel):
    """period 与 start_date/end_date 二选一；period 优先（ISO 年周，周界见 CRM_WEEKLY_FOLLOWUP_WEEK_* 配置）。"""

    period: Optional[str] = Field(
        None,
        description="统计周期，如 2026-W20（ISO 年周；周界由 CRM_WEEKLY_FOLLOWUP_WEEK_PRESET 等配置决定）",
    )
    start_date: Optional[date] = None
    end_date: Optional[date] = None

    @model_validator(mode="after")
    def _resolve_week_range(self):
        from app.utils.crm_weekly_followup_week_boundary import resolve_weekly_followup_week_range_from_period

        period = (self.period or "").strip() or None
        if period:
            week_start, week_end = resolve_weekly_followup_week_range_from_period(period)
            if self.start_date is not None and (
                self.start_date != week_start or self.end_date != week_end
            ):
                raise ValueError("period 与 start_date/end_date 不一致")
            self.start_date = week_start
            self.end_date = week_end
            return self

        if self.start_date is None or self.end_date is None:
            raise ValueError("请提供 period（如 2026-W20）或同时提供 start_date 与 end_date")
        return self


class _WeeklyFollowupOptionalWeekRangeFilterMixin(BaseModel):
    """列表等可选周过滤：period 优先；不传 period 时 start_date/end_date 可单独或组合使用。"""

    period: Optional[str] = Field(
        None,
        description="统计周期，如 2026-W20（ISO 年周；周界由 CRM_WEEKLY_FOLLOWUP_WEEK_PRESET 等配置决定）",
    )
    start_date: Optional[date] = None
    end_date: Optional[date] = None

    @model_validator(mode="after")
    def _resolve_optional_week_range(self):
        from app.utils.crm_weekly_followup_week_boundary import resolve_weekly_followup_week_range_from_period

        period = (self.period or "").strip() or None
        if not period:
            return self

        week_start, week_end = resolve_weekly_followup_week_range_from_period(period)
        if self.start_date is not None and (
            self.start_date != week_start or self.end_date != week_end
        ):
            raise ValueError("period 与 start_date/end_date 不一致")
        self.start_date = week_start
        self.end_date = week_end
        return self


class WeeklyFollowupEntityRowOut(BaseModel):
    id: UUID
    department_name: str
    account_id: Optional[str] = None
    account_name: Optional[str] = None
    opportunity_id: Optional[str] = None
    opportunity_name: Optional[str] = None
    partner_id: Optional[str] = None
    partner_name: Optional[str] = None
    followup_object_name: Optional[str] = Field(
        default=None,
        description="跟进对象名称（优先 followup_object_name；否则客户/伙伴）",
    )
    followup_object_id: Optional[str] = Field(
        default=None,
        description="跟进对象ID（优先 followup_object_id；否则客户/伙伴）",
    )
    followup_object_type: Optional[str] = Field(
        default=None,
        description="跟进对象类型(end_customer/partner/lead)",
    )
    customer_attribute: Optional[str] = Field(
        default=None,
        description="跟进对象类型展示名（来自字段映射；历史 account/partner 或 followup_object_type）",
    )
    tags: List[AccountTagOptionOut] = Field(
        default_factory=list,
        description="对象标签（crm_accounts.extra.tags，按跟进对象 ID 关联）",
    )
    owner_name: Optional[str] = None
    progress: Optional[str] = None
    risks: Optional[str] = None
    forecast_amount: Optional[float] = None
    expected_closing_date: Optional[date] = None

    comments: list[CRMComment] = []


class WeeklyFollowupDetailQueryIn(_WeeklyFollowupWeekRangeQueryMixin):
    """
    单次周总结详情查询：
    - 给定 period（如 2026-W20）或 start_date/end_date + scope（company/department/my）
    - 返回整体 summary（company/department 有）+ scope 下的实体明细列表（可分页）
    - 支持 forecast_amount_min/max、expected_closing_date_start/end 范围筛选（均为闭区间）
    """
    scope: WeeklyFollowupScope = "my"
    department_id: Optional[str] = None
    department_name: Optional[str] = None
    page: int = 1
    size: int = 50
    # 周总结详情页的明细列表需要直接展示评论，因此默认带 comments
    include_comments: bool = True
    # 实体明细列表筛选条件
    filter_department_name: Optional[List[str]] = None  # 部门名称筛选（支持多选）
    filter_owner_name: Optional[List[str]] = None  # 负责人名称筛选（支持多选）
    filter_account_id: Optional[str] = None  # 客户ID筛选（单选）
    filter_account_name: Optional[str] = None  # 客户名称筛选（单选）
    filter_opportunity_id: Optional[str] = None  # 商机ID筛选（单选）
    filter_opportunity_name: Optional[str] = None  # 商机名称筛选（单选）
    filter_customer_attribute: Optional[List[str]] = None  # 跟进对象类型（多选：end_customer/partner/lead，OR）
    filter_tag_ids: Optional[List[str]] = None  # 客户 tag 筛选（多选，OR）
    filter_forecast_amount_min: Optional[float] = None  # 签约金额下限（含）
    filter_forecast_amount_max: Optional[float] = None  # 签约金额上限（含）
    filter_expected_closing_date_start: Optional[date] = None  # 预计成交日期下限（含，YYYY-MM-DD）
    filter_expected_closing_date_end: Optional[date] = None  # 预计成交日期上限（含，YYYY-MM-DD）


class WeeklyFollowupFilterOptionsQueryIn(_WeeklyFollowupWeekRangeQueryMixin):
    """
    周总结详情筛选选项查询：
    - 给定 period 或 start_date/end_date + scope（company/department/my）
    - 返回该查询条件下可用的部门名称列表和负责人名称列表
    """
    scope: WeeklyFollowupScope = "my"
    department_id: Optional[str] = None
    department_name: Optional[str] = None


class WeeklyFollowupFilterOptionsOut(BaseModel):
    """
    周总结详情筛选选项输出
    """
    department_names: List[str]  # 可用的部门名称列表（去重、排序）
    owner_names: List[str]  # 可用的负责人名称列表（去重、排序）
    tags: List[AccountTagOptionOut] = []  # 可用的客户 tag 列表（去重、按 name 排序）


class WeeklyFollowupEntityPageOut(BaseModel):
    total: int
    page: int
    size: int
    items: List[WeeklyFollowupEntityRowOut]


class WeeklyFollowupDetailOut(BaseModel):
    scope: WeeklyFollowupScope
    period: str = Field(description="统计周期，如 2026-W20")
    week_start: date
    week_end: date
    summary: Optional["WeeklyFollowupSummaryItemOut"] = None
    entities: "WeeklyFollowupEntityPageOut"


class WeeklyFollowupWeeklyListQueryIn(_WeeklyFollowupOptionalWeekRangeFilterMixin):
    """
    每周跟进总结列表（每周一行）：
    - scope="department": 团队周总结（按 CRMWeeklyFollowupSummary.department）
    - scope="company": 公司周总结
    - 可选 period（如 2026-W20）或 start_date/end_date 过滤周区间（period 优先）
    """
    scope: WeeklyFollowupScope = "department"
    # department scope 下：公司管理员可指定；非公司管理员忽略该字段，固定为本人团队
    department_id: Optional[str] = None
    department_name: Optional[str] = None
    page: int = 1
    page_size: int = 20


class WeeklyFollowupWeeklyListItemOut(BaseModel):
    # company/department：为 summary 表主键；my：无实体表主键，因此为空
    summary_id: Optional[UUID] = None
    scope: WeeklyFollowupScope
    week_start: date
    week_end: date
    department_id: str = ""
    department_name: str = ""
    title: str = ""


class WeeklyFollowupWeeklyListOut(BaseModel):
    total: int
    page: int
    size: int
    items: List[WeeklyFollowupWeeklyListItemOut]

class WeeklyFollowupTriggerTaskIn(BaseModel):
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    department_id: Optional[str] = None
    scopes: Optional[str] = None  # all | department | company；指定 department_id 时默认 department


class WeeklyFollowupTriggerTaskOut(BaseModel):
    task_id: str
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    department_id: Optional[str] = None
    scopes: Optional[str] = None
    status: str = "PENDING"


class WeeklyFollowupSummaryItemOut(BaseModel):
    id: UUID
    week_start: date
    week_end: date
    summary_type: str
    report_kind: str = Field(
        default="followup",
        description="followup=周跟进总结，visit_report=周拜访报告",
    )
    department_id: str = ""
    department_name: str = ""
    title: str = ""
    summary_content: str = ""
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class WeeklyFollowupLeaderEngagementOut(BaseModel):
    summary_id: UUID
    leader_user_id: str
    week_start: date
    week_end: date
    department_id: str = ""
    department_name: str = ""
    reviewed_at: Optional[datetime] = None
    commented_at: Optional[datetime] = None


class WeeklyFollowupReviewStatusOut(BaseModel):
    summary_id: UUID
    leader_user_id: str
    can_review: bool = False
    reviewed: bool = False
    reviewed_at: Optional[datetime] = None


class WeeklyFollowupDepartmentOption(BaseModel):
    department_id: Optional[str] = None
    department_name: str


class SaveWeeklyFollowupCommentsIn(BaseModel):
    """追加或编辑周跟进实体评论。无 id 时追加；id 命中已有条目时编辑本人评论。"""

    comments: List[CRMComment] = Field(
        default_factory=list,
        description="本次新增或编辑的评论/任务条目。编辑时传入已有 id，且该条须为当前登录用户所发，只更新 content；无 id 时在既有 comments 后追加。author_id 可不传，传了必须是当前登录用户",
    )
    recipient_user_ids: Optional[List[str]] = Field(
        default=None,
        description="可选。非空时评论提醒发给这些人（本地 user id）；不传或空列表仍按负责人 / 被回复作者",
    )

