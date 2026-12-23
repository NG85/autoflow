"""销售周计划 API 请求/响应模型与表单默认 schema。"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator


# ---- 默认表单模板 v1（与 TSD §4 一致） ----------------------------------------

# select / multiselect 选项统一为 {value, label}：value 入库，label 供前端展示
LEVEL_OPTIONS: list[dict[str, str]] = [
    {"value": "high", "label": "高"},
    {"value": "medium", "label": "中"},
    {"value": "low", "label": "低"},
]
SUPPORT_TYPE_OPTIONS: list[dict[str, str]] = [
    {"value": "product", "label": "产品"},
    {"value": "technical", "label": "技术"},
    {"value": "business", "label": "商务"},
    {"value": "management", "label": "管理层介入"},
    {"value": "resource", "label": "资源协调"},
    {"value": "other", "label": "其他"},
]

DEFAULT_TEMPLATE_SCHEMA: dict[str, Any] = {
    "version": 1,
    "modules": [
        {
            "key": "payment",
            "title": "本周回款情况",
            "repeatable": False,
            "fields": [
                {
                    "key": "received_amount", "label": "已回款金额", "type": "currency", "required": True,
                    "semantic_role": "payment_received", "agg_tag": "summable",
                },
                {
                    "key": "outstanding_amount", "label": "未回款金额", "type": "currency", "required": True,
                    "semantic_role": "payment_outstanding", "agg_tag": "snapshot",
                },
                {
                    "key": "overdue_amount", "label": "逾期款金额", "type": "currency", "required": True,
                    "semantic_role": "payment_overdue", "agg_tag": "subset_of:payment_outstanding",
                },
                {
                    "key": "unbilled_amount", "label": "未开票金额", "type": "currency", "required": True,
                    "semantic_role": "payment_unbilled", "agg_tag": "snapshot",
                },
            ],
        },
        {
            "key": "next_plan",
            "title": "下周工作计划",
            "repeatable": True,
            "fields": [
                {
                    "key": "account", "label": "客户", "type": "crm_reference", "required": False,
                    "semantic_role": "plan_account", "ref": ["account"],
                },
                {
                    "key": "opportunity", "label": "商机", "type": "crm_reference", "required": False,
                    "semantic_role": "plan_opportunity", "ref": ["opportunity"],
                },
                {
                    "key": "action", "label": "计划动作", "type": "textarea", "required": True,
                    "semantic_role": "plan_action", "rule": "min_len:10", "rule_level": "warn",
                },
                {
                    "key": "expected_result", "label": "预期结果", "type": "textarea", "required": True,
                    "semantic_role": "plan_expected_result", "rule": "min_len:10", "rule_level": "warn",
                },
                {
                    "key": "priority", "label": "工作优先级", "type": "select", "required": False,
                    "semantic_role": "plan_priority", "options": LEVEL_OPTIONS, "default": "medium",
                },
                {
                    "key": "milestone_date", "label": "关键节点日期", "type": "date", "required": False,
                    "semantic_role": "plan_milestone",
                },
                {
                    "key": "milestone_text", "label": "关键节点说明", "type": "text", "required": False,
                    "semantic_role": "plan_milestone_note",
                },
            ],
        },
        {
            "key": "support",
            "title": "风险、困难与支持需求",
            "repeatable": True,
            "fields": [
                {
                    "key": "account", "label": "客户", "type": "crm_reference", "required": False,
                    "semantic_role": "support_account", "ref": ["account"],
                },
                {
                    "key": "opportunity", "label": "商机", "type": "crm_reference", "required": False,
                    "semantic_role": "support_opportunity", "ref": ["opportunity"],
                },
                {
                    "key": "difficulty_text", "label": "业务困难及缺口", "type": "textarea", "required": True,
                    "semantic_role": "difficulty",
                },
                {
                    "key": "needs_support", "label": "是否需要外部支持", "type": "boolean", "required": False,
                    "semantic_role": "needs_support", "default": True,
                },
                {
                    "key": "needs_cross_team", "label": "是否需要跨团队支持", "type": "boolean", "required": False,
                    "semantic_role": "needs_cross_team", "default": False,
                },
                {
                    "key": "support_types", "label": "所需支持类型", "type": "multiselect", "required": False,
                    "semantic_role": "support_type",
                    "options": SUPPORT_TYPE_OPTIONS,
                },
                {
                    "key": "urgency", "label": "紧急程度", "type": "select", "required": False,
                    "semantic_role": "urgency", "options": LEVEL_OPTIONS, "default": "medium",
                },
                {
                    "key": "expect_date", "label": "期望解决时间", "type": "date", "required": False,
                    "semantic_role": "expect_date",
                },
                {
                    "key": "extra_note", "label": "补充说明", "type": "textarea", "required": False,
                    "semantic_role": "note",
                },
            ],
        },
    ],
}

# 平台语义枚举与聚合白名单
SEMANTIC_ROLES = frozenset({
    "payment_received", "payment_outstanding", "payment_overdue", "payment_unbilled",
    "plan_entity", "plan_account", "plan_opportunity",
    "plan_action", "plan_expected_result", "plan_priority",
    "plan_milestone", "plan_milestone_note",
    "support_entity", "support_account", "support_opportunity",
    "difficulty", "needs_support", "needs_cross_team", "support_type", "urgency", "expect_date", "note",
})
AGG_TAGS = frozenset({"summable", "snapshot", "subset_of:payment_outstanding"})
FIELD_TYPES = frozenset({"currency", "text", "textarea", "select", "multiselect", "date", "crm_reference", "boolean"})

PLAN_STATUS_REASONS = frozenset({"no_opportunity", "leave", "role_change", "other"})
DEFAULT_SUPPORT_TYPES = tuple(opt["value"] for opt in SUPPORT_TYPE_OPTIONS)


class PlanItemIn(BaseModel):
    id: Optional[str] = None
    entity_type: Literal["account", "opportunity", "none"] = "none"
    entity_id: Optional[str] = None
    entity_name: Optional[str] = None
    account_id: Optional[str] = None
    account_name: Optional[str] = None
    opportunity_id: Optional[str] = None
    opportunity_name: Optional[str] = None
    action: Optional[str] = None
    expected_result: Optional[str] = None
    priority: Optional[str] = "medium"
    milestone_date: Optional[date] = None
    milestone_text: Optional[str] = None
    values_ext: dict[str, Any] = Field(default_factory=dict, description="本行模板自定义字段，按字段 key 存值")


class SupportRequestIn(BaseModel):
    id: Optional[str] = None
    entity_type: Literal["account", "opportunity", "none"] = "none"
    entity_id: Optional[str] = None
    entity_name: Optional[str] = None
    account_id: Optional[str] = None
    account_name: Optional[str] = None
    opportunity_id: Optional[str] = None
    opportunity_name: Optional[str] = None
    difficulty_text: Optional[str] = None
    needs_support: bool = True
    needs_cross_team: bool = False
    support_types: List[str] = Field(default_factory=list)
    urgency: Optional[str] = "medium"
    expect_date: Optional[date] = None
    extra_note: Optional[str] = None
    values_ext: dict[str, Any] = Field(default_factory=dict, description="本行模板自定义字段，按字段 key 存值")


class SubmissionWriteIn(BaseModel):
    """保存草稿 / 提交 / 更新提交共用的表单体。"""

    period_key: Optional[str] = Field(default=None, description="草稿所属周期，缺省取当前可编辑周期")
    version: Optional[int] = Field(default=None, description="更新草稿时的乐观锁版本")
    unbilled_amount: Optional[Decimal] = None
    overdue_amount: Optional[Decimal] = None
    outstanding_amount: Optional[Decimal] = None
    received_amount: Optional[Decimal] = None
    plan_status: Optional[Literal["planned", "no_commitment"]] = None
    plan_status_reason: Optional[str] = None
    no_support_needed: bool = False
    values_ext: dict[str, Any] = Field(default_factory=dict)
    plan_items: List[PlanItemIn] = Field(default_factory=list)
    support_requests: List[SupportRequestIn] = Field(default_factory=list)

    @field_validator("unbilled_amount", "overdue_amount", "outstanding_amount", "received_amount")
    @classmethod
    def _quantize_amount(cls, value: Optional[Decimal]) -> Optional[Decimal]:
        if value is None:
            return None
        return value.quantize(Decimal("0.01"))


class ExcludeOwnerIn(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


class AdminEnsureIn(BaseModel):
    now: Optional[datetime] = None


class AdminLinkIssueIn(BaseModel):
    period_key: str
    owner_id: str


class AdminReportBuildIn(BaseModel):
    period_key: str
    scope_type: Literal["leader", "cxo"]
    scope_id: str
    report_type: Literal["preview", "formal"] = "formal"
