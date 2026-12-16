from typing import Any, Dict, List, Literal, Optional
from datetime import date, datetime
from uuid import UUID
from pydantic import BaseModel, Field



# ----------------- CRM Review Session (branch snapshot edit) -----------------

class ReviewBranchSnapshotUpdateIn(BaseModel):
    """
    按 branch snapshot 行更新：使用 ``unique_id`` 定位行（同 opportunity_id + period 可能多分支时以行为准）。
    """

    unique_id: str = Field(..., description="crm_review_opp_branch_snapshot.unique_id")
    version: int = Field(
        ...,
        ge=0,
        description="Optimistic lock version from query response (crm_review_opp_branch_snapshot.modification_count)",
    )
    forecast_type: Optional[str] = None
    forecast_amount: Optional[float] = None
    opportunity_stage: Optional[str] = None
    expected_closing_date: Optional[str] = None
    reason: Optional[int] = Field(
        default=None,
        description="丢单/取消原因编码（仅透传 CRM 回写）",
    )
    reasonDesc: Optional[str] = Field(
        default=None,
        description="原因描述（仅透传 CRM 回写）",
    )
    lostOrderCompetitors: Optional[str] = Field(
        default=None,
        description="丢单竞争对手 id（company_competitor.id，仅透传 CRM 回写）",
    )


class ReviewSessionSubmitAttendeeOut(BaseModel):
    user_id: str
    crm_user_id: str
    user_name: Optional[str] = None
    department_id: Optional[str] = None
    department_name: Optional[str] = None
    is_leader: bool = False
    has_submitted: bool = False
    submitted_at: Optional[datetime] = None


class ReviewSessionSubmitStatsOut(BaseModel):
    total: int
    submitted: int
    not_submitted: int
    submitted_attendees: List[ReviewSessionSubmitAttendeeOut] = Field(default_factory=list)
    not_submitted_attendees: List[ReviewSessionSubmitAttendeeOut] = Field(default_factory=list)


class ReviewBranchSnapshotSubmitOut(BaseModel):
    updated_count: int
    submit_stats: ReviewSessionSubmitStatsOut


class ReviewBranchSnapshotMergeFromCacheOut(BaseModel):
    """Leader merge: editable + submit-metadata from cache → main (main row must already exist)."""

    session_id: str
    snapshot_period: str
    cache_rows_scanned: int
    main_rows_updated: int
    skipped_cache_rows_no_main: int = Field(
        default=0,
        description="Cache rows skipped because no matching main row (logged at error).",
    )


class ReviewSubmitButtonClickAuditOut(BaseModel):
    session_id: str
    recorded: bool = True


class ReviewOppAuditFieldChangeOut(BaseModel):
    field: str
    old_value: Any = None
    new_value: Any = None


class ReviewOppAuditChangeOut(BaseModel):
    snapshot_unique_id: Optional[str] = Field(
        default=None,
        description="分支快照 unique_id；负责人合并场景可能为空",
    )
    fields: List[ReviewOppAuditFieldChangeOut] = Field(default_factory=list)


class ReviewOppAuditLogItemOut(BaseModel):
    audit_id: UUID
    changed_at: datetime
    updated_by: str
    updated_by_id: str
    change_scope: str
    edit_phase: Optional[str] = None
    changes: List[ReviewOppAuditChangeOut] = Field(default_factory=list)


class ReviewOppAuditLogListOut(BaseModel):
    session_id: str
    opportunity_id: Optional[str] = Field(
        default=None,
        description="按商机查询时返回；``(opportunity_id, snapshot_period)`` 唯一确定一条快照",
    )
    snapshot_period: Optional[str] = Field(
        default=None,
        description="按商机查询时返回，来自 review session.period",
    )
    snapshot_unique_id: Optional[str] = Field(
        default=None,
        description="快照 unique_id；主表与 cache 一致，按商机查询时会解析后返回",
    )
    page: int
    size: int
    total: int
    items: List[ReviewOppAuditLogItemOut] = Field(default_factory=list)


class ReviewBranchSnapshotSubmitIn(BaseModel):
    updates: List[ReviewBranchSnapshotUpdateIn] = Field(default_factory=list)


class ReviewSessionPhaseUpdateIn(BaseModel):
    review_phase: Literal["edit", "closed"] = Field(
        ...,
        description="Review phase transition controlled by UI: edit/closed",
    )


ReviewSnapshotSortField = Literal[
    "forecast_type",
    "ai_commit",
    "opportunity_stage",
    "ai_stage",
    "forecast_amount",
    "expected_closing_date",
    "ai_expected_closing_date",
    "progress_count",
    "risk_count",
    "opp_summary_count",
]


class ReviewSnapshotSortItem(BaseModel):
    field: ReviewSnapshotSortField
    direction: Literal["asc", "desc"] = Field(default="asc", description="该字段排序方向")


class ReviewOppBranchSnapshotsQueryIn(BaseModel):
    page: int = Field(default=1, ge=1)
    size: int = Field(default=20, ge=1, le=100)
    fields_level: Literal["basic", "full"] = Field(
        default="basic",
        description="返回字段级别：basic=核心字段，full=完整字段",
    )
    sorts: Optional[List[ReviewSnapshotSortItem]] = Field(
        default=None,
        max_length=16,
        description="排序字段列表，顺序即优先级；未传或空则使用默认：负责人 → 预测类型 → 金额（降序）",
    )
    snapshot_filters: Optional[Dict[str, Any]] = Field(
        default=None,
        description=(
            "可选筛选器，支持 opportunity_ids/opportunity_names/"
            "account_ids/account_names（别名 customer_ids/customer_names）/"
            "owner_ids/owner_names/"
            "forecast_types/opportunity_stages/opportunity_types: string[]；"
            "expected_closing_date_start/end: YYYY-MM-DD；"
            "forecast_amount_min/max: number；"
            "ai_commits/ai_stages: string[]；"
            "ai_expected_closing_date_start/end: YYYY-MM-DD；"
            "has_risk/has_progress: boolean；"
            "last_visit_date_start/end: YYYY-MM-DD；"
            "last_visit_within_days: number（以 session.period_end 为截止日，向前 N 个自然日，含截止日当天）；"
            "has_recent_visit: boolean（与 last_visit_date_start/end 或 last_visit_within_days 联用，"
            "true=窗口内有拜访默认，false=窗口内无拜访含从未拜访）。"
            "主表 T2 baseline 列表见 ``POST .../baseline-opp-branch-snapshots``，常用 ``opportunity_ids`` 收窄集合。"
        ),
    )


class ReviewSnapshotGroupsQueryIn(BaseModel):
    group_by: Literal["owner", "forecast_type", "opportunity_stage"] = Field(
        default="owner",
        description="分组维度：人员 / 预测类型 / 商机阶段",
    )
    sorts: Optional[List[ReviewSnapshotSortItem]] = Field(
        default=None,
        max_length=16,
        description="分组行排序：仅第一项生效（与原先单字段排序语义一致）；未传或空则按分组键升序",
    )
    snapshot_filters: Optional[Dict[str, Any]] = Field(
        default=None,
        description=(
            "可选筛选器，支持 opportunity_ids/opportunity_names/"
            "account_ids/account_names（别名 customer_ids/customer_names）/"
            "owner_ids/owner_names/"
            "forecast_types/opportunity_stages/opportunity_types: string[]；"
            "expected_closing_date_start/end: YYYY-MM-DD；"
            "forecast_amount_min/max: number；"
            "ai_commits/ai_stages: string[]；"
            "ai_expected_closing_date_start/end: YYYY-MM-DD；"
            "has_risk/has_progress: boolean；"
            "last_visit_date_start/end: YYYY-MM-DD；"
            "last_visit_within_days: number（以 session.period_end 为截止日，向前 N 个自然日，含截止日当天）；"
            "has_recent_visit: boolean（与 last_visit_date_start/end 或 last_visit_within_days 联用，"
            "true=窗口内有拜访默认，false=窗口内无拜访含从未拜访）"
        ),
    )


class ReviewSnapshotGroupItemOut(BaseModel):
    group_key: str
    group_label: str
    count: int


class ReviewSessionMetaOut(BaseModel):
    session_id: str
    period: str
    period_start: date
    period_end: date
    stage: str
    report_date: date
    snapshot_date: Optional[date] = Field(
        None,
        description="Branch snapshot_date this session reads (report_date for short sessions)",
    )
    create_time: Optional[str] = None
    review_phase: Optional[str] = None
    session_type: Optional[str] = Field(
        None,
        description="sales_update | lead_analysis | cxo | legacy_long",
    )
    department_id: Optional[str] = Field(
        None,
        description="复盘会话所属部门 ID（crm_review_session.department_id）",
    )
    department_name: Optional[str] = Field(
        None,
        description="复盘会话所属部门名称（crm_review_session.department_name）",
    )


class ReviewSnapshotGroupsOut(BaseModel):
    session_id: str
    session: ReviewSessionMetaOut
    can_review: bool
    is_leader: bool
    editable: bool
    submit_stats: ReviewSessionSubmitStatsOut
    group_by: Literal["owner", "forecast_type", "opportunity_stage"]
    total_groups: int
    groups: List[ReviewSnapshotGroupItemOut]


class ReviewSnapshotGroupDataQueryIn(BaseModel):
    group_by: Literal["owner", "forecast_type", "opportunity_stage"] = Field(
        default="owner",
        description="分组维度：人员 / 预测类型 / 商机阶段",
    )
    group_key: str = Field(..., description="分组值。owner=owner_id；其他为字段原值；空值可传 __EMPTY__")
    page: int = Field(default=1, ge=1)
    size: int = Field(default=20, ge=1, le=100)
    fields_level: Literal["basic", "full"] = Field(
        default="basic",
        description="返回字段级别：basic=核心字段，full=完整字段",
    )
    sorts: Optional[List[ReviewSnapshotSortItem]] = Field(
        default=None,
        max_length=16,
        description="排序字段列表，顺序即优先级；未传或空则使用默认：负责人 → 预测类型 → 金额（降序）",
    )
    snapshot_filters: Optional[Dict[str, Any]] = Field(
        default=None,
        description=(
            "可选筛选器，支持 opportunity_ids/opportunity_names/"
            "account_ids/account_names（别名 customer_ids/customer_names）/"
            "owner_ids/owner_names/"
            "forecast_types/opportunity_stages/opportunity_types: string[]；"
            "expected_closing_date_start/end: YYYY-MM-DD；"
            "forecast_amount_min/max: number；"
            "ai_commits/ai_stages: string[]；"
            "ai_expected_closing_date_start/end: YYYY-MM-DD；"
            "has_risk/has_progress: boolean；"
            "last_visit_date_start/end: YYYY-MM-DD；"
            "last_visit_within_days: number（以 session.period_end 为截止日，向前 N 个自然日，含截止日当天）；"
            "has_recent_visit: boolean（与 last_visit_date_start/end 或 last_visit_within_days 联用，"
            "true=窗口内有拜访默认，false=窗口内无拜访含从未拜访）"
        ),
    )


class ReviewSessionKpiMetricOut(BaseModel):
    unique_id: str
    session_id: str
    scope_type: str
    scope_id: Optional[str] = None
    scope_name: Optional[str] = None
    parent_scope_id: Optional[str] = None
    metric_category: str
    metric_name: str
    metric_value: Optional[float] = None
    metric_value_prev: Optional[float] = None
    metric_delta: Optional[float] = None
    metric_rate: Optional[float] = None
    metric_unit: Optional[str] = None
    metric_content: Optional[str] = None
    metric_content_en: Optional[str] = None
    calc_phase: Optional[str] = None
    period_type: Optional[str] = None
    period: Optional[str] = None
    report_date: Optional[date] = None
    report_year: Optional[int] = None
    report_week_of_year: Optional[int] = None


class ReviewSessionKpiMetricsOut(BaseModel):
    session_id: str
    session_type: Optional[str] = Field(
        None,
        description="sales_update | lead_analysis | cxo | legacy_long",
    )
    total: int
    items: List[ReviewSessionKpiMetricOut]


class ReviewSessionInsightItemBaseOut(BaseModel):
    insight_unique_id: str
    type_code: str
    type_name: str
    record_type: str
    summary: Optional[str] = None
    gap_description: Optional[str] = None
    detail_description: Optional[str] = None


class ReviewSessionRiskInsightItemBasicOut(ReviewSessionInsightItemBaseOut):
    judgment_rule: Optional[str] = None
    category: Optional[str] = None


class ReviewSessionInsightItemOut(ReviewSessionRiskInsightItemBasicOut):
    severity: Optional[str] = None
    source: Optional[str] = None
    metric_name: Optional[str] = None
    solution: Optional[str] = None
    status: Optional[str] = None
    detected_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class ReviewSessionProgressCategoryGroupBasicOut(BaseModel):
    category: str = ""
    items: List[ReviewSessionInsightItemBaseOut] = Field(default_factory=list)


class ReviewSessionProgressCategoryGroupOut(ReviewSessionProgressCategoryGroupBasicOut):
    items: List[ReviewSessionInsightItemOut] = Field(default_factory=list)


class ReviewSessionInsightsBasicOut(BaseModel):
    session_id: str
    session_type: Optional[str] = Field(
        None,
        description="sales_update | lead_analysis | cxo | legacy_long",
    )
    scope_type: Literal["department"] = "department"
    risk_total: int = 0
    progress_total: int = 0
    risk_items: List[ReviewSessionRiskInsightItemBasicOut] = Field(default_factory=list)
    progress_items: List[ReviewSessionProgressCategoryGroupBasicOut] = Field(default_factory=list)


class ReviewSessionInsightsOut(ReviewSessionInsightsBasicOut):
    risk_items: List[ReviewSessionInsightItemOut] = Field(default_factory=list)
    progress_items: List[ReviewSessionProgressCategoryGroupOut] = Field(default_factory=list)


class ReviewSessionInsightRiskOpportunityOut(BaseModel):
    relation_unique_id: str
    risk_unique_id: str
    opportunity_id: str
    owner_id: Optional[str] = None
    department_id: Optional[str] = None
    snapshot_period: str
    calc_phase: str
    relation_reason: Optional[str] = None
    relation_rank: Optional[int] = None
    relation_weight: Optional[float] = None


class ReviewSessionInsightDetailBasicOut(BaseModel):
    insight_unique_id: str
    session_id: str
    session_type: Optional[str] = Field(
        None,
        description="sales_update | lead_analysis | cxo | legacy_long",
    )
    scope_type: Literal["department"] = "department"
    record_type: Literal[
        "RISK", "RISK_PART", "PROGRESS", "OPP_SUMMARY", "OPP_REQS_INSIGHT"
    ]
    type_code: str
    type_name: str
    category: Optional[str] = None
    judgment_rule: Optional[str] = None
    summary: Optional[str] = None
    gap_description: Optional[str] = None
    detail_description: Optional[str] = None
    opportunities: List[ReviewSessionInsightRiskOpportunityOut] = Field(default_factory=list)


class ReviewSessionInsightRiskPartOut(BaseModel):
    insight_unique_id: str
    parent_id: str
    display_order: Optional[int] = None
    record_type: Literal["RISK_PART"] = "RISK_PART"
    type_code: str
    type_name: str
    category: Optional[str] = None
    judgment_rule: Optional[str] = None
    summary: Optional[str] = None
    gap_description: Optional[str] = None
    detail_description: Optional[str] = None
    opportunities: List[ReviewSessionInsightRiskOpportunityOut] = Field(default_factory=list)
    severity: Optional[str] = None
    source: Optional[str] = None
    metric_name: Optional[str] = None
    solution: Optional[str] = None
    status: Optional[str] = None
    detected_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class ReviewSessionInsightDetailOut(ReviewSessionInsightDetailBasicOut):
    risk_parts: List[ReviewSessionInsightRiskPartOut] = Field(default_factory=list)
    severity: Optional[str] = None
    source: Optional[str] = None
    metric_name: Optional[str] = None
    solution: Optional[str] = None
    status: Optional[str] = None
    detected_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class ReviewPerformanceMetricsOut(BaseModel):
    target: str = "0"
    closed_amount: str = "0"
    commit_amount: str = "0"
    upside_amount: str = "0"
    gap: str = "0"
    achievement_rate: float = 0.0
    opportunity_count: int = 0


class ReviewPerformanceAttendeeOut(ReviewPerformanceMetricsOut):
    owner_id: str = ""
    owner_name: str = ""
    department_id: Optional[str] = None
    department_name: Optional[str] = None
    opportunities: Optional[Any] = None


class ReviewSessionPerformancePaginationOut(BaseModel):
    page: int = 1
    page_size: int = 50
    total_pages: int = 1
    total_items: int = 0


class ReviewSessionForecastRecalcOut(BaseModel):
    """
    固定返回结构：全量/单人统一为 ``total + attendees + pagination``。
    单人场景会将 Aldebaran 单人响应归一化为 ``attendees`` 仅 1 条。
    """

    session_id: str
    session_type: Optional[str] = Field(
        None,
        description="sales_update | lead_analysis | cxo | legacy_long",
    )
    fy_quarter: Optional[str] = None
    recalc_scope: Literal["full_session", "self_only"]
    total: ReviewPerformanceMetricsOut = Field(default_factory=ReviewPerformanceMetricsOut)
    attendees: List[ReviewPerformanceAttendeeOut] = Field(default_factory=list)
    pagination: ReviewSessionPerformancePaginationOut = Field(default_factory=ReviewSessionPerformancePaginationOut)


class ReviewOpportunityStageGroupOut(BaseModel):
    handbook_id: str
    sales_stages: List[str] = Field(default_factory=list)
    opp_types: List[str] = Field(default_factory=list)


class ReviewSnapshotGroupByOptionOut(BaseModel):
    key: Literal["owner", "forecast_type", "opportunity_stage"]
    label: str


AiForecastTypeFilter = Literal["NonCommit", "Commit"]


class ReviewSnapshotReasonOptionOut(BaseModel):
    value: int
    label: str


class ReviewSnapshotCompanyCompetitorOut(BaseModel):
    id: str
    name: Optional[str] = None


class ReviewSnapshotReasonOptionsOut(BaseModel):
    reason_options_by_stage: dict[str, List[ReviewSnapshotReasonOptionOut]] = Field(
        default_factory=dict,
        description="按商机阶段名称分组的原因选项（例如：丢单/取消）",
    )
    company_competitors: List[ReviewSnapshotCompanyCompetitorOut] = Field(
        default_factory=list,
        description="竞争对手列表（id + name）",
    )


class ReviewSnapshotFilterEnumsOut(BaseModel):
    group_by_options: List[ReviewSnapshotGroupByOptionOut] = Field(default_factory=list)
    forecast_types: List[str] = Field(default_factory=list)
    opportunity_stages: List[ReviewOpportunityStageGroupOut] = Field(default_factory=list)
    ai_forecast_types: List[AiForecastTypeFilter] = Field(
        default_factory=lambda: ["NonCommit", "Commit"],
        description="AI 预测类型筛选项：NonCommit / Commit",
    )
    special_reason_options_by_tenant: dict[str, ReviewSnapshotReasonOptionsOut] = Field(
        default_factory=dict,
        description="按 tenant 分组的原因枚举，前端按环境 key 选择对应列表",
    )


class MyLatestReviewSessionOut(BaseModel):
    review_session_id: Optional[str] = None
    session_type: Optional[str] = None


class ReviewCxoReportOut(BaseModel):
    unique_id: str
    session_id: str
    report_name: Optional[str] = None
    report_level: str
    department_id: str
    department_name: Optional[str] = None
    period: str
    snapshot_date: date
    report_date: date
    report_status: str
    report_format: str = Field(description="报告格式，如 html / markdown")
    report_content: Optional[str] = Field(default=None, description="报告正文")
    summary: Optional[str] = None
    version: int = 1


class ReviewSessionHistoryItemOut(BaseModel):
    session_id: str
    session_name: Optional[str] = None
    department_name: Optional[str] = None
    period: str
    period_start: date
    period_end: date
    stage: str
    review_phase: Optional[str] = None
    report_date: date
    create_time: Optional[str] = None
    session_type: Optional[str] = None


class ReviewSessionHistoryListOut(BaseModel):
    total: int
    page: int
    size: int
    items: List[ReviewSessionHistoryItemOut] = Field(default_factory=list)