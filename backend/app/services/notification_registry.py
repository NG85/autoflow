"""推送场景登记册：每种推送的上下文、开关、目的地类型、合并与抑制规则、偏好、计费、旁路和授权用途。

代码常量，不进数据库。管理接口据此展示场景、校验策略并输出 JSON Schema。
notification_scene_catalog 只覆盖有变体和偏好的 9 个场景，这里额外登记 /notification/push 的其余 8 种类型。
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Literal, Mapping, Optional, Tuple, Type, Union

from pydantic import BaseModel, ConfigDict, Field, create_model, model_validator
from typing_extensions import Annotated

from app.platforms.notification_types import (
    PERM_DAILY_REPORT_COMPANY_RECEIVE,
    PERM_DAILY_REPORT_PERSONAL_RECEIVE,
    PERM_DAILY_REPORT_TEAM_RECEIVE,
    PERM_WEEKLY_REPORT_COMPANY_RECEIVE,
    PERM_WEEKLY_REPORT_TEAM_RECEIVE,
)
from app.services.notification_scene_catalog import (
    PREF_ELIGIBLE_OPT_OUT,
    POLICY_SLOTS,
    PREF_NONE,
    SCENE_COMPANY_DAILY,
    SCENE_COMPANY_HIGHLIGHTS,
    SCENE_COMPANY_WEEKLY,
    SCENE_DEPARTMENT_DAILY,
    SCENE_DEPARTMENT_HIGHLIGHTS,
    SCENE_DEPARTMENT_WEEKLY,
    SCENE_REVIEW_SESSION,
    SCENE_SALES_DAILY,
    SCENE_VISIT_RECORD,
    SCENE_WEEKLY_PLAN_REMIND,
    SCENE_WEEKLY_PLAN_REPORT,
    VARIANT_KPI_CARD,
    VARIANT_SUMMARY_MD,
    VARIANT_TODAY_HIGHLIGHTS,
    VARIANT_VISIT_REPORT,
    get_scene,
    normalize_scene,
)

logger = logging.getLogger(__name__)

SCENE_VISIT_OPPORTUNITY_REVIEW = "visit_opportunity_review"
SCENE_LEADER_MEETING_REVIEW_CARD = "leader_meeting_review_card"
SCENE_LEADER_MEETING_REVIEW_CXO_CARD = "leader_meeting_review_cxo_card"
SCENE_WEEKLY_FOLLOWUP_COMMENT = "weekly_followup_comment"
SCENE_VISIT_RECORD_COMMENT = "visit_record_comment"
SCENE_SALES_TASK_CREATED = "sales_task_created"
SCENE_DAILY_NO_FOLLOWUP_REMINDER = "daily_no_followup_reminder"
SCENE_PLATFORM_NOTIFICATION = "platform_notification"

CONTEXT_VISIT = "visit"
CONTEXT_USER = "user"
CONTEXT_DEPARTMENT = "department"
CONTEXT_COMPANY = "company"
CONTEXT_REVIEW_SESSION = "review_session"
CONTEXT_MEETING_REPORT = "meeting_report"
CONTEXT_REQUEST = "request"

KIND_INSTANCE_ROLE = "instance_role"
KIND_OAUTH_PERMISSION = "oauth_permission"
KIND_NAMED_USERS = "named_users"
KIND_CC_RULE = "cc_rule"
KIND_DEPARTMENT_GROUP = "department_group"
KIND_ENTITY_GROUP = "entity_group"
KIND_ENTITY_OWNER = "entity_owner"
KIND_CALLER_LIST = "caller_list"

PRESENTATION_PER_VARIANT = "per_variant"
PRESENTATION_PER_DESTINATION = "per_destination"

SUPPRESS_GROUP_REPLACES_ROLES = "group_replaces_roles"
SUPPRESS_GROUP_REPLACES_ALL = "group_replaces_all"

NAMED_UNSUPPORTED = "unsupported"
NAMED_REPLACES_ELIGIBLE = "replaces_eligible"

# 请求里的接收人名单：不接受 / 只能从解析结果里收窄 / 名单由调用方给出
REQUEST_LIST_NOT_ACCEPTED = "not_accepted"
REQUEST_LIST_NARROW_ONLY = "narrow_only"
REQUEST_LIST_CALLER_DEFINED = "caller_defined"

BILLING_NONE = "none"
BILLING_PER_EVENT = "per_event"
BILLING_PER_RECIPIENT = "per_recipient"
# 每个上下文（公司或某个部门）每期报一次
BILLING_PER_CONTEXT = "per_context"

# 同一变体按内容走不同发送路径，旁路按路径声明
PATH_CARD = "card"
PATH_EMPTY_TEXT = "empty_text"
PATH_MARKDOWN = "markdown"
PATH_PLACEHOLDER = "placeholder"

AUDIENCE_VISIT_CARD = "visit_card"
AUDIENCE_CXO = "cxo"

VISIT_ROLE_PRIORITY = ("recorder", "leader", "configured_cc", "collaborative_participant")
VISIT_INSTANCE_ROLES = ("recorder", "leader", "collaborative_participant")
# 部门上下文：本部门负责人（OAuth 部门负责人，取不到时用档案里的负责人）
DEPARTMENT_INSTANCE_ROLES = ("department_leader",)
ROLE_DEPARTMENT_LEADER = "department_leader"
ROLE_SELF = "self"

PUSH_ENDPOINT = "POST /notification/push"


# ---- 目的地 ----------------------------------------------------------------


class TargetScope(BaseModel):
    """目标在哪些推送里生效，按触发主体匹配（拜访是录入人，部门报告是部门）。"""

    model_config = ConfigDict(extra="forbid")

    level: Literal["all", "department", "user"] = "all"
    department_id: Optional[str] = None
    include_children: bool = False
    user_id: Optional[str] = None

    @model_validator(mode="after")
    def _check_level(self) -> "TargetScope":
        if self.level == "department" and not (self.department_id or "").strip():
            raise ValueError("scope.level=department requires department_id")
        if self.level == "user" and not (self.user_id or "").strip():
            raise ValueError("scope.level=user requires user_id")
        return self


class _TargetBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: TargetScope = Field(default_factory=TargetScope)


class InstanceRoleTarget(_TargetBase):
    kind: Literal["instance_role"] = KIND_INSTANCE_ROLE
    roles: List[str] = Field(..., min_length=1)
    require_permission: Optional[str] = Field(
        default=None,
        description="只保留持有这个 OAuth receive 权限的人（如部门负责人要有团队日报接收权限）",
    )


class OAuthPermissionTarget(_TargetBase):
    kind: Literal["oauth_permission"] = KIND_OAUTH_PERMISSION
    permission: str = Field(..., min_length=1)


class NamedUsersTarget(_TargetBase):
    kind: Literal["named_users"] = KIND_NAMED_USERS
    user_ids: List[str] = Field(default_factory=list)
    fallback_permission: Optional[str] = Field(
        default=None,
        description="名单为空时改用这个 OAuth 权限的持有人",
    )


class CcRuleTarget(_TargetBase):
    kind: Literal["cc_rule"] = KIND_CC_RULE


class DepartmentGroupTarget(_TargetBase):
    kind: Literal["department_group"] = KIND_DEPARTMENT_GROUP
    group_type: Literal["review", "brief"]
    review_scope: Optional[Literal["visit", "report"]] = None


class EntityGroupTarget(_TargetBase):
    kind: Literal["entity_group"] = KIND_ENTITY_GROUP
    entity_type: Literal["account", "opportunity"]
    fallback_to_account: bool = False


class EntityOwnerTarget(_TargetBase):
    kind: Literal["entity_owner"] = KIND_ENTITY_OWNER
    entity_type: Literal["account", "opportunity"]
    field: str = Field(..., min_length=1)


class CallerListTarget(_TargetBase):
    kind: Literal["caller_list"] = KIND_CALLER_LIST


TARGET_MODELS: Dict[str, Type[_TargetBase]] = {
    KIND_INSTANCE_ROLE: InstanceRoleTarget,
    KIND_OAUTH_PERMISSION: OAuthPermissionTarget,
    KIND_NAMED_USERS: NamedUsersTarget,
    KIND_CC_RULE: CcRuleTarget,
    KIND_DEPARTMENT_GROUP: DepartmentGroupTarget,
    KIND_ENTITY_GROUP: EntityGroupTarget,
    KIND_ENTITY_OWNER: EntityOwnerTarget,
    KIND_CALLER_LIST: CallerListTarget,
}


@dataclass(frozen=True)
class TargetKindSpec:
    kind: str
    title: str
    resolves: str
    editable: bool = True


TARGET_KINDS: Dict[str, TargetKindSpec] = {
    spec.kind: spec
    for spec in (
        TargetKindSpec(
            KIND_INSTANCE_ROLE,
            "业务实例身份",
            "从业务实例取人：记录人、汇报上级、协同人、例会 owner/creator、review 出席人",
        ),
        TargetKindSpec(KIND_OAUTH_PERMISSION, "OAuth 权限", "OAuth receive 权限的持有人"),
        TargetKindSpec(KIND_NAMED_USERS, "指定名单", "固定的 user_id 名单"),
        TargetKindSpec(KIND_CC_RULE, "抄送规则", "notification_cc_rules，按触发主体命中"),
        TargetKindSpec(KIND_DEPARTMENT_GROUP, "部门群", "群绑定，按部门和祖先链匹配"),
        TargetKindSpec(
            KIND_ENTITY_GROUP,
            "客户群 / 商机群",
            "只读 feishu_customer_group，按客户或商机取生效中的群",
        ),
        TargetKindSpec(KIND_ENTITY_OWNER, "实体负责人", "商机或客户上的负责人字段"),
        TargetKindSpec(KIND_CALLER_LIST, "调用方名单", "请求给的名单，策略不可编辑", editable=False),
    )
}


# ---- 受众与策略 --------------------------------------------------------------


class GroupReplacesRolesRule(BaseModel):
    """命中这类群时，从个人里去掉被接替的身份。"""

    model_config = ConfigDict(extra="forbid")

    rule: Literal["group_replaces_roles"] = SUPPRESS_GROUP_REPLACES_ROLES
    group_type: Literal["review"] = "review"
    roles: List[str] = Field(default_factory=list)
    keep_cc_scopes: List[Literal["user", "department", "global"]] = Field(
        default_factory=lambda: ["user"],
        description="这些 cc_scope 的抄送人不被接替",
    )


class GroupReplacesAllRule(BaseModel):
    """有群只发群。"""

    model_config = ConfigDict(extra="forbid")

    rule: Literal["group_replaces_all"] = SUPPRESS_GROUP_REPLACES_ALL


SuppressRule = Annotated[
    Union[GroupReplacesRolesRule, GroupReplacesAllRule],
    Field(discriminator="rule"),
]


class VariantSetting(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True


@dataclass(frozen=True)
class GateSpec:
    env: str
    variants: Tuple[str, ...] = ()
    scheduled_only: bool = False
    note: str = ""


@dataclass(frozen=True)
class BillingSpec:
    """计费段：scenario 是 BillingScenario 的值；trace_key 用 str.format 填上下文。"""

    variant: str
    unit: str
    scenario: str
    trace_key: str
    condition: str
    quota_check: bool = False


@dataclass(frozen=True)
class BypassSpec:
    """旁路段：运维抄送按 (场景, 变体) 过 OPS_CC_SCENES；演示抄送用 demo_source 作来源。"""

    variant: str
    path: str
    ops_cc: bool = False
    demo_source: Optional[str] = None


@dataclass(frozen=True)
class SceneRegistration:
    scene: str
    title: str
    context_type: str
    push_types: Tuple[str, ...]
    entry_points: Tuple[str, ...]
    allowed_kinds: Tuple[str, ...]
    presentation_scope: str
    preference: str
    billing_unit: str
    default_audience: Optional[str] = None
    gates: Tuple[GateSpec, ...] = ()
    variants: Tuple[str, ...] = ()
    # per_destination：目的地（身份或群类型）→ 可选的呈现
    presentation_options: Mapping[str, Tuple[str, ...]] = field(default_factory=dict)
    instance_roles: Tuple[str, ...] = ()
    role_priority: Tuple[str, ...] = ()
    suppress: Tuple[str, ...] = ()
    named_source: str = NAMED_UNSUPPORTED
    named_keeps_groups: Optional[bool] = None
    request_list: str = REQUEST_LIST_NOT_ACCEPTED
    billing_note: str = ""
    ops_cc_scene: bool = False
    billing: Tuple[BillingSpec, ...] = ()
    bypass: Tuple[BypassSpec, ...] = ()
    used_for_access: Tuple[str, ...] = ()
    description: str = ""

    @property
    def in_catalog(self) -> bool:
        return get_scene(self.scene) is not None


_VISIT_CARDS = ("legacy", "recap_lite")

_VISIT_PRESENTATION = {
    "recorder": _VISIT_CARDS,
    "leader": _VISIT_CARDS,
    "configured_cc": _VISIT_CARDS,
    "collaborative_participant": _VISIT_CARDS,
    "review_group": _VISIT_CARDS,
    "brief_group": ("text",),
}

_MARKDOWN_PRESENTATION = {
    "recorder": ("markdown",),
    "leader": ("markdown",),
    "configured_cc": ("markdown",),
    "collaborative_participant": ("markdown",),
    "review_group": ("markdown",),
    "brief_group": ("markdown",),
    "entity_group": ("markdown",),
    "entity_owner": ("markdown",),
}


def _catalog_variants(scene: str) -> Tuple[str, ...]:
    spec = get_scene(scene)
    return tuple(spec.variants) if spec else ()


def _report_billing(
    *variants: Tuple[str, str], scenario: str, trace_key: str
) -> Tuple[BillingSpec, ...]:
    """日报 / 周报：各变体都计报告费，共用同一 trace_key，同一主体每期最多计一次。

    发送前都要过计费检查：卡片由定时任务开头检查，Markdown 在推送接口里检查。
    """
    return tuple(
        BillingSpec(
            variant=variant,
            unit=BILLING_PER_CONTEXT,
            scenario=scenario,
            trace_key=trace_key,
            condition=condition,
            quota_check=True,
        )
        for variant, condition in variants
    )


SCENE_REGISTRY: Dict[str, SceneRegistration] = {
    reg.scene: reg
    for reg in (
        SceneRegistration(
            scene=SCENE_VISIT_RECORD,
            title="拜访卡片",
            context_type=CONTEXT_VISIT,
            push_types=("visit_record_card",),
            entry_points=(f"{PUSH_ENDPOINT} type=visit_record_card",),
            allowed_kinds=(KIND_INSTANCE_ROLE, KIND_CC_RULE, KIND_DEPARTMENT_GROUP),
            presentation_scope=PRESENTATION_PER_DESTINATION,
            presentation_options=_VISIT_PRESENTATION,
            preference=PREF_NONE,
            billing_unit=BILLING_PER_EVENT,
            billing_note="trace_key=visit-record:{record_id}；个人推送结果为 pushed 或 partial_pushed 时上报；重推不报；群的结果不参与",
            default_audience=AUDIENCE_VISIT_CARD,
            variants=_catalog_variants(SCENE_VISIT_RECORD),
            instance_roles=VISIT_INSTANCE_ROLES,
            role_priority=VISIT_ROLE_PRIORITY,
            suppress=(SUPPRESS_GROUP_REPLACES_ROLES,),
            description="录入人、汇报上级、协同人、抄送和部门群",
        ),
        SceneRegistration(
            scene=SCENE_VISIT_OPPORTUNITY_REVIEW,
            title="本次拜访商机评估",
            context_type=CONTEXT_VISIT,
            push_types=("visit_opportunity_review",),
            entry_points=(f"{PUSH_ENDPOINT} type=visit_opportunity_review",),
            allowed_kinds=(
                KIND_INSTANCE_ROLE,
                KIND_CC_RULE,
                KIND_DEPARTMENT_GROUP,
                KIND_ENTITY_GROUP,
                KIND_ENTITY_OWNER,
            ),
            presentation_scope=PRESENTATION_PER_DESTINATION,
            presentation_options=_MARKDOWN_PRESENTATION,
            preference=PREF_NONE,
            billing_unit=BILLING_NONE,
            default_audience=AUDIENCE_VISIT_CARD,
            gates=(GateSpec("VISIT_OPPORTUNITY_REVIEW_PUSH_ENABLED"),),
            instance_roles=VISIT_INSTANCE_ROLES,
            role_priority=VISIT_ROLE_PRIORITY,
            suppress=(SUPPRESS_GROUP_REPLACES_ROLES,),
            description="调用方给的 Markdown，发给拜访卡片的同一批人和群；不改拜访推送状态，不走旁路",
        ),
        SceneRegistration(
            scene=SCENE_SALES_DAILY,
            title="销售个人日报",
            context_type=CONTEXT_USER,
            push_types=("sales_today_highlights",),
            entry_points=(
                "celery generate_crm_daily_statistics",
                "celery push_crm_today_highlights audiences=sales",
                f"{PUSH_ENDPOINT} type=sales_today_highlights",
            ),
            allowed_kinds=(KIND_INSTANCE_ROLE,),
            presentation_scope=PRESENTATION_PER_VARIANT,
            preference=PREF_ELIGIBLE_OPT_OUT,
            billing_unit=BILLING_PER_RECIPIENT,
            billing_note="kpi_card 随统计任务按人上报；today_highlights 发送前查个人日报 SKU 额度，按人成功上报",
            gates=(
                GateSpec("CRM_DAILY_REPORT_ENABLED", variants=("kpi_card",), scheduled_only=True),
                GateSpec("CRM_TODAY_HIGHLIGHTS_ENABLED", variants=("today_highlights",), scheduled_only=True),
            ),
            variants=_catalog_variants(SCENE_SALES_DAILY),
            instance_roles=("self",),
            request_list=REQUEST_LIST_NARROW_ONLY,
            description="只发本人",
        ),
        SceneRegistration(
            scene=SCENE_DEPARTMENT_DAILY,
            title="部门日报",
            context_type=CONTEXT_DEPARTMENT,
            push_types=("daily_visit_report",),
            entry_points=(
                "celery generate_crm_daily_statistics",
                f"{PUSH_ENDPOINT} type=daily_visit_report scene=department_daily",
            ),
            allowed_kinds=(KIND_INSTANCE_ROLE, KIND_OAUTH_PERMISSION, KIND_NAMED_USERS, KIND_DEPARTMENT_GROUP),
            instance_roles=DEPARTMENT_INSTANCE_ROLES,
            presentation_scope=PRESENTATION_PER_VARIANT,
            preference=PREF_ELIGIBLE_OPT_OUT,
            billing_unit=BILLING_PER_CONTEXT,
            billing_note="每个部门每天一次，kpi_card 与 summary_md 共用 trace_key=department-daily:{date}:{department}",
            gates=(GateSpec("CRM_DAILY_REPORT_ENABLED", variants=("kpi_card",), scheduled_only=True),),
            variants=_catalog_variants(SCENE_DEPARTMENT_DAILY),
            billing=_report_billing(
                (VARIANT_KPI_CARD, "有人收到且当天有跟进；无跟进、未写入短文本不计费"),
                (VARIANT_SUMMARY_MD, "有人收到且有正文；无记录占位不计费"),
                scenario="crm_sales_team_department_daily",
                trace_key="department-daily:{date}:{department}",
            ),
            bypass=(
                BypassSpec(VARIANT_SUMMARY_MD, PATH_MARKDOWN, ops_cc=True, demo_source="department daily report"),
                BypassSpec(VARIANT_SUMMARY_MD, PATH_PLACEHOLDER),
            ),
            suppress=(SUPPRESS_GROUP_REPLACES_ALL,),
            named_source=NAMED_REPLACES_ELIGIBLE,
            named_keeps_groups=False,
            description="部门负责人和 department_review 群；有群只发群",
        ),
        SceneRegistration(
            scene=SCENE_DEPARTMENT_HIGHLIGHTS,
            title="部门今日重点",
            context_type=CONTEXT_DEPARTMENT,
            push_types=("department_today_highlights",),
            entry_points=(
                "celery push_crm_today_highlights audiences=department",
                f"{PUSH_ENDPOINT} type=department_today_highlights",
            ),
            allowed_kinds=(KIND_INSTANCE_ROLE,),
            instance_roles=DEPARTMENT_INSTANCE_ROLES,
            presentation_scope=PRESENTATION_PER_VARIANT,
            preference=PREF_ELIGIBLE_OPT_OUT,
            billing_unit=BILLING_PER_RECIPIENT,
            billing_note="发送前查团队日报 SKU 额度，按人成功上报",
            gates=(GateSpec("CRM_TODAY_HIGHLIGHTS_ENABLED", scheduled_only=True),),
            variants=_catalog_variants(SCENE_DEPARTMENT_HIGHLIGHTS),
            request_list=REQUEST_LIST_NARROW_ONLY,
            description="只发部门负责人，不进群",
        ),
        SceneRegistration(
            scene=SCENE_DEPARTMENT_WEEKLY,
            title="部门周报",
            context_type=CONTEXT_DEPARTMENT,
            push_types=("weekly_visit_report",),
            entry_points=(
                "celery generate_crm_weekly_report",
                f"{PUSH_ENDPOINT} type=weekly_visit_report scene=department_weekly",
            ),
            allowed_kinds=(KIND_INSTANCE_ROLE, KIND_OAUTH_PERMISSION, KIND_NAMED_USERS, KIND_DEPARTMENT_GROUP),
            instance_roles=DEPARTMENT_INSTANCE_ROLES,
            presentation_scope=PRESENTATION_PER_VARIANT,
            preference=PREF_ELIGIBLE_OPT_OUT,
            billing_unit=BILLING_PER_CONTEXT,
            billing_note="每个部门每周一次，kpi_card 与 visit_report 共用 trace_key=weekly-department:{end_date}:{department}",
            gates=(GateSpec("CRM_WEEKLY_REPORT_ENABLED", variants=("kpi_card",), scheduled_only=True),),
            variants=_catalog_variants(SCENE_DEPARTMENT_WEEKLY),
            billing=_report_billing(
                (VARIANT_KPI_CARD, "有人收到且周报有数据"),
                (VARIANT_VISIT_REPORT, "有人收到且有正文；无记录占位不计费"),
                scenario="crm_team_weekly_report",
                trace_key="weekly-department:{end_date}:{department}",
            ),
            bypass=(
                BypassSpec(VARIANT_VISIT_REPORT, PATH_MARKDOWN, ops_cc=True, demo_source="department weekly report"),
                BypassSpec(VARIANT_VISIT_REPORT, PATH_PLACEHOLDER),
            ),
            suppress=(SUPPRESS_GROUP_REPLACES_ALL,),
            named_source=NAMED_REPLACES_ELIGIBLE,
            named_keeps_groups=False,
            description="部门负责人和 department_review 群；有群只发群",
        ),
        SceneRegistration(
            scene=SCENE_COMPANY_DAILY,
            title="公司日报",
            context_type=CONTEXT_COMPANY,
            push_types=("daily_visit_report",),
            entry_points=(
                "celery generate_crm_daily_statistics",
                f"{PUSH_ENDPOINT} type=daily_visit_report scene=company_daily",
            ),
            allowed_kinds=(KIND_OAUTH_PERMISSION, KIND_NAMED_USERS),
            presentation_scope=PRESENTATION_PER_VARIANT,
            preference=PREF_ELIGIBLE_OPT_OUT,
            billing_unit=BILLING_PER_CONTEXT,
            billing_note="每天一次，kpi_card 与 summary_md 共用 trace_key=company-daily:{date}",
            gates=(GateSpec("CRM_DAILY_REPORT_ENABLED", variants=("kpi_card",), scheduled_only=True),),
            variants=_catalog_variants(SCENE_COMPANY_DAILY),
            named_source=NAMED_REPLACES_ELIGIBLE,
            ops_cc_scene=True,
            billing=_report_billing(
                (VARIANT_KPI_CARD, "有人收到且当天有跟进；无跟进短文本不计费"),
                (VARIANT_SUMMARY_MD, "有人收到且有正文；无记录占位不计费"),
                scenario="crm_sales_team_company_daily",
                trace_key="company-daily:{date}",
            ),
            bypass=(
                BypassSpec(VARIANT_KPI_CARD, PATH_CARD, ops_cc=True, demo_source="company daily report"),
                BypassSpec(VARIANT_KPI_CARD, PATH_EMPTY_TEXT, demo_source="company daily report empty text"),
                BypassSpec(VARIANT_SUMMARY_MD, PATH_MARKDOWN, ops_cc=True, demo_source="company daily report"),
                BypassSpec(VARIANT_SUMMARY_MD, PATH_PLACEHOLDER),
            ),
            description="OAuth daily_report_company:receive；summary_md 写了名单时只发名单",
        ),
        SceneRegistration(
            scene=SCENE_COMPANY_HIGHLIGHTS,
            title="CXO 今日重点",
            context_type=CONTEXT_COMPANY,
            push_types=("company_today_highlights",),
            entry_points=(
                "celery push_crm_today_highlights audience=company",
                f"{PUSH_ENDPOINT} type=company_today_highlights",
            ),
            allowed_kinds=(KIND_NAMED_USERS, KIND_OAUTH_PERMISSION),
            presentation_scope=PRESENTATION_PER_VARIANT,
            preference=PREF_ELIGIBLE_OPT_OUT,
            billing_unit=BILLING_PER_RECIPIENT,
            billing_note="发送前查团队日报 SKU 额度，按人成功上报",
            default_audience=AUDIENCE_CXO,
            gates=(GateSpec("CRM_COMPANY_TODAY_HIGHLIGHTS_ENABLED", scheduled_only=True),),
            variants=_catalog_variants(SCENE_COMPANY_HIGHLIGHTS),
            named_source=NAMED_REPLACES_ELIGIBLE,
            request_list=REQUEST_LIST_NARROW_ONLY,
            ops_cc_scene=True,
            billing=(
                BillingSpec(
                    variant=VARIANT_TODAY_HIGHLIGHTS,
                    unit=BILLING_PER_RECIPIENT,
                    scenario="crm_company_today_highlights",
                    trace_key="cxo-today:{date}:{user_id}",
                    condition="发送前查额度，额度不足整次跳过；每人发送成功报一次",
                    quota_check=True,
                ),
            ),
            bypass=(
                BypassSpec(
                    VARIANT_TODAY_HIGHLIGHTS, PATH_CARD, ops_cc=True, demo_source="company today highlights"
                ),
            ),
            used_for_access=("company_today_highlights_page",),
            description="策略名单优先；没配时等于公司日报资格集",
        ),
        SceneRegistration(
            scene=SCENE_COMPANY_WEEKLY,
            title="公司周报",
            context_type=CONTEXT_COMPANY,
            push_types=("weekly_visit_report",),
            entry_points=(
                "celery generate_crm_weekly_report",
                f"{PUSH_ENDPOINT} type=weekly_visit_report scene=company_weekly",
            ),
            allowed_kinds=(KIND_OAUTH_PERMISSION, KIND_NAMED_USERS),
            presentation_scope=PRESENTATION_PER_VARIANT,
            preference=PREF_ELIGIBLE_OPT_OUT,
            billing_unit=BILLING_PER_CONTEXT,
            billing_note="每周一次，kpi_card 与 visit_report 共用 trace_key=weekly-company:{end_date}",
            gates=(GateSpec("CRM_WEEKLY_REPORT_ENABLED", variants=("kpi_card",), scheduled_only=True),),
            variants=_catalog_variants(SCENE_COMPANY_WEEKLY),
            named_source=NAMED_REPLACES_ELIGIBLE,
            ops_cc_scene=True,
            billing=_report_billing(
                (VARIANT_KPI_CARD, "有人收到且周报已生成；未生成短文本不计费"),
                (VARIANT_VISIT_REPORT, "有人收到且有正文；无记录占位不计费"),
                scenario="crm_team_weekly_report",
                trace_key="weekly-company:{end_date}",
            ),
            bypass=(
                BypassSpec(VARIANT_KPI_CARD, PATH_CARD, ops_cc=True, demo_source="company weekly report"),
                BypassSpec(VARIANT_KPI_CARD, PATH_EMPTY_TEXT, demo_source="company weekly report empty text"),
                BypassSpec(VARIANT_VISIT_REPORT, PATH_MARKDOWN, ops_cc=True, demo_source="company weekly report"),
                BypassSpec(VARIANT_VISIT_REPORT, PATH_PLACEHOLDER),
            ),
            description="OAuth weekly_report_company:receive；visit_report 可指定名单",
        ),
        SceneRegistration(
            scene=SCENE_REVIEW_SESSION,
            title="Review 阶段通知",
            context_type=CONTEXT_REVIEW_SESSION,
            push_types=("review_session",),
            entry_points=(f"{PUSH_ENDPOINT} type=review_session",),
            allowed_kinds=(KIND_INSTANCE_ROLE,),
            presentation_scope=PRESENTATION_PER_VARIANT,
            preference=PREF_NONE,
            billing_unit=BILLING_NONE,
            gates=(
                GateSpec(
                    "CRM_REVIEW_SESSION_NOTIFICATION_ENABLED",
                    note="关闭时只记日志，不发送",
                ),
            ),
            variants=_catalog_variants(SCENE_REVIEW_SESSION),
            instance_roles=("attendee",),
            description="CRMReviewAttendee 出席人",
        ),
        SceneRegistration(
            scene=SCENE_WEEKLY_PLAN_REMIND,
            title="销售周计划填写提醒",
            context_type=CONTEXT_USER,
            push_types=(),
            entry_points=("celery crm_weekly_plan_tick → crm_weekly_plan_remind",),
            allowed_kinds=(KIND_INSTANCE_ROLE,),
            presentation_scope=PRESENTATION_PER_VARIANT,
            preference=PREF_NONE,
            billing_unit=BILLING_NONE,
            gates=(GateSpec("SALES_WEEKLY_PLAN_ENABLED", scheduled_only=True),),
            variants=_catalog_variants(SCENE_WEEKLY_PLAN_REMIND),
            instance_roles=("unsubmitted_owner",),
            description="周期应填名单中到提醒时间仍未提交的销售本人",
        ),
        SceneRegistration(
            scene=SCENE_WEEKLY_PLAN_REPORT,
            title="销售周计划报告推送",
            context_type=CONTEXT_DEPARTMENT,
            push_types=(),
            entry_points=(
                "celery crm_weekly_plan_tick → crm_weekly_plan_preview_push",
                "celery crm_weekly_plan_tick → crm_weekly_plan_report_push",
            ),
            allowed_kinds=(KIND_INSTANCE_ROLE,),
            presentation_scope=PRESENTATION_PER_VARIANT,
            preference=PREF_NONE,
            billing_unit=BILLING_NONE,
            gates=(GateSpec("SALES_WEEKLY_PLAN_ENABLED", scheduled_only=True),),
            variants=_catalog_variants(SCENE_WEEKLY_PLAN_REPORT),
            instance_roles=("dept_leader", "cxo"),
            description="周日 preview 仅部门负责人；周一正式版部门负责人 + CXO",
        ),
        SceneRegistration(
            scene=SCENE_LEADER_MEETING_REVIEW_CARD,
            title="例会复盘卡",
            context_type=CONTEXT_MEETING_REPORT,
            push_types=("leader_meeting_review_card",),
            entry_points=(f"{PUSH_ENDPOINT} type=leader_meeting_review_card",),
            allowed_kinds=(KIND_INSTANCE_ROLE,),
            presentation_scope=PRESENTATION_PER_VARIANT,
            preference=PREF_NONE,
            billing_unit=BILLING_NONE,
            instance_roles=("owner", "creator"),
            role_priority=("owner", "creator"),
            description="业务负责人；提交人与负责人不同时再发一张",
        ),
        SceneRegistration(
            scene=SCENE_LEADER_MEETING_REVIEW_CXO_CARD,
            title="例会管理评价卡",
            context_type=CONTEXT_COMPANY,
            push_types=("leader_meeting_review_cxo_card",),
            entry_points=(f"{PUSH_ENDPOINT} type=leader_meeting_review_cxo_card",),
            allowed_kinds=(KIND_NAMED_USERS, KIND_OAUTH_PERMISSION),
            presentation_scope=PRESENTATION_PER_VARIANT,
            preference=PREF_NONE,
            billing_unit=BILLING_NONE,
            default_audience=AUDIENCE_CXO,
            gates=(GateSpec("LEADER_MEETING_CXO_CARD_PUSH_ENABLED"),),
            named_source=NAMED_REPLACES_ELIGIBLE,
            request_list=REQUEST_LIST_NARROW_ONLY,
            used_for_access=("leader_meeting_extract_query",),
            description="等于 CXO 今日重点的资格集，不扣个人退订",
        ),
        SceneRegistration(
            scene=SCENE_WEEKLY_FOLLOWUP_COMMENT,
            title="周跟进总结评论提醒",
            context_type=CONTEXT_REQUEST,
            push_types=("weekly_followup_comment",),
            entry_points=(f"{PUSH_ENDPOINT} type=weekly_followup_comment",),
            allowed_kinds=(KIND_CALLER_LIST,),
            presentation_scope=PRESENTATION_PER_VARIANT,
            preference=PREF_NONE,
            billing_unit=BILLING_NONE,
            request_list=REQUEST_LIST_CALLER_DEFINED,
        ),
        SceneRegistration(
            scene=SCENE_VISIT_RECORD_COMMENT,
            title="拜访记录评论提醒",
            context_type=CONTEXT_REQUEST,
            push_types=("visit_record_comment",),
            entry_points=(f"{PUSH_ENDPOINT} type=visit_record_comment",),
            allowed_kinds=(KIND_CALLER_LIST,),
            presentation_scope=PRESENTATION_PER_VARIANT,
            preference=PREF_NONE,
            billing_unit=BILLING_NONE,
            request_list=REQUEST_LIST_CALLER_DEFINED,
        ),
        SceneRegistration(
            scene=SCENE_SALES_TASK_CREATED,
            title="销售任务创建提醒",
            context_type=CONTEXT_REQUEST,
            push_types=("sales_task_created",),
            entry_points=(f"{PUSH_ENDPOINT} type=sales_task_created",),
            allowed_kinds=(KIND_CALLER_LIST,),
            presentation_scope=PRESENTATION_PER_VARIANT,
            preference=PREF_NONE,
            billing_unit=BILLING_NONE,
            request_list=REQUEST_LIST_CALLER_DEFINED,
        ),
        SceneRegistration(
            scene=SCENE_DAILY_NO_FOLLOWUP_REMINDER,
            title="当日无跟进提醒",
            context_type=CONTEXT_REQUEST,
            push_types=("daily_no_followup_reminder",),
            entry_points=(f"{PUSH_ENDPOINT} type=daily_no_followup_reminder",),
            allowed_kinds=(KIND_CALLER_LIST, KIND_INSTANCE_ROLE),
            presentation_scope=PRESENTATION_PER_VARIANT,
            preference=PREF_NONE,
            billing_unit=BILLING_NONE,
            instance_roles=("sales_without_visit",),
            request_list=REQUEST_LIST_NARROW_ONLY,
            description="当天没有拜访的活跃销售；请求名单也只保留 sales 角色",
        ),
        SceneRegistration(
            scene=SCENE_PLATFORM_NOTIFICATION,
            title="平台通知",
            context_type=CONTEXT_REQUEST,
            push_types=("platform_notification",),
            entry_points=(f"{PUSH_ENDPOINT} type=platform_notification",),
            allowed_kinds=(KIND_CALLER_LIST,),
            presentation_scope=PRESENTATION_PER_VARIANT,
            preference=PREF_NONE,
            billing_unit=BILLING_NONE,
            request_list=REQUEST_LIST_CALLER_DEFINED,
        ),
    )
}


def get_registration(scene: Optional[str]) -> Optional[SceneRegistration]:
    return SCENE_REGISTRY.get(normalize_scene(scene))


def list_registrations() -> List[SceneRegistration]:
    return list(SCENE_REGISTRY.values())


def billing_spec(scene: str, variant: str) -> Optional[BillingSpec]:
    reg = get_registration(scene)
    return next((s for s in reg.billing if s.variant == variant), None) if reg else None


def bypass_spec(scene: str, variant: str, path: str) -> Optional[BypassSpec]:
    reg = get_registration(scene)
    if reg is None:
        return None
    return next((s for s in reg.bypass if s.variant == variant and s.path == path), None)


def kind_contexts(kind: str) -> List[str]:
    """能用这种目的地的上下文，按登记顺序去重。"""
    found: List[str] = []
    for reg in SCENE_REGISTRY.values():
        if kind in reg.allowed_kinds and reg.context_type not in found:
            found.append(reg.context_type)
    return found


def kind_scenes(kind: str) -> List[str]:
    return [reg.scene for reg in SCENE_REGISTRY.values() if kind in reg.allowed_kinds]


# ---- 按场景收窄的策略模型 ------------------------------------------------------


def _literal(values: Tuple[str, ...]) -> Any:
    return Literal[values] if values else str


def _scene_target_models(reg: SceneRegistration) -> List[Type[BaseModel]]:
    models: List[Type[BaseModel]] = []
    for kind in reg.allowed_kinds:
        base = TARGET_MODELS[kind]
        if kind == KIND_INSTANCE_ROLE and reg.instance_roles:
            models.append(
                create_model(
                    f"{_camel(reg.scene)}InstanceRoleTarget",
                    __base__=base,
                    roles=(List[_literal(reg.instance_roles)], Field(..., min_length=1)),
                )
            )
        elif kind == KIND_CALLER_LIST:
            continue
        else:
            models.append(base)
    return models


def _camel(scene: str) -> str:
    return "".join(part.capitalize() for part in scene.split("_"))


def _union(models: List[Type[BaseModel]], discriminator: str) -> Any:
    if len(models) == 1:
        return models[0]
    return Annotated[Union[tuple(models)], Field(discriminator=discriminator)]


_POLICY_MODEL_CACHE: Dict[str, Type[BaseModel]] = {}


def scene_policy_model(scene: str) -> Optional[Type[BaseModel]]:
    """这个场景的策略体模型：目标类型、身份、变体和呈现都按登记册收窄。"""
    reg = get_registration(scene)
    if reg is None:
        return None
    cached = _POLICY_MODEL_CACHE.get(reg.scene)
    if cached is not None:
        return cached

    prefix = _camel(reg.scene)
    target_models = _scene_target_models(reg)
    audience_fields: Dict[str, Any] = {}
    if target_models:
        audience_fields["targets"] = (
            List[_union(target_models, "kind")],
            Field(default_factory=list),
        )
    suppress_models: List[Type[BaseModel]] = []
    if SUPPRESS_GROUP_REPLACES_ROLES in reg.suppress:
        replaceable = tuple(r for r in reg.role_priority if r != "recorder")
        suppress_models.append(
            create_model(
                f"{prefix}GroupReplacesRolesRule",
                __base__=GroupReplacesRolesRule,
                roles=(List[_literal(replaceable)], Field(default_factory=list)),
            )
        )
    if SUPPRESS_GROUP_REPLACES_ALL in reg.suppress:
        suppress_models.append(GroupReplacesAllRule)
    if suppress_models:
        audience_fields["suppress"] = (
            List[_union(suppress_models, "rule")],
            Field(default_factory=list),
        )
    audience_model = create_model(
        f"{prefix}Audience",
        __config__=ConfigDict(extra="forbid"),
        **audience_fields,
    )

    has_audience = bool(target_models or suppress_models)
    policy_fields: Dict[str, Any] = {}
    if reg.variants and reg.presentation_scope == PRESENTATION_PER_VARIANT:
        setting_model: Type[BaseModel] = VariantSetting
        if has_audience:
            # 变体可以带自己的受众（如 summary_md 写了名单只发名单），不写就用场景受众
            setting_model = create_model(
                f"{prefix}VariantSetting",
                __base__=VariantSetting,
                audience=(Optional[audience_model], None),
            )
        variant_model = create_model(
            f"{prefix}Variants",
            __config__=ConfigDict(extra="forbid"),
            **{v: (Optional[setting_model], None) for v in reg.variants},
        )
        policy_fields["variants"] = (variant_model, Field(default_factory=variant_model))
    if reg.presentation_options:
        presentation_model = create_model(
            f"{prefix}Presentation",
            __config__=ConfigDict(extra="forbid"),
            **{
                dest: (Optional[_literal(options)], None)
                for dest, options in reg.presentation_options.items()
            },
        )
        policy_fields["presentation"] = (
            presentation_model,
            Field(default_factory=presentation_model),
        )
    if has_audience:
        policy_fields["audience_ref"] = (Optional[str], None)
        policy_fields["audience"] = (Optional[audience_model], None)

    model = create_model(
        f"{prefix}Policy",
        __config__=ConfigDict(extra="forbid"),
        __validators__={"_one_audience": model_validator(mode="after")(_check_one_audience)},
        **policy_fields,
    )
    _POLICY_MODEL_CACHE[reg.scene] = model
    return model


def _check_one_audience(self: BaseModel) -> BaseModel:
    ref = getattr(self, "audience_ref", None)
    inline = getattr(self, "audience", None)
    if ref and inline is not None:
        raise ValueError("audience_ref and audience are mutually exclusive")
    return self


def scene_policy_schema(scene: str) -> Optional[Dict[str, Any]]:
    model = scene_policy_model(scene)
    return model.model_json_schema() if model is not None else None


def target_kind_params_schema(kind: str) -> Dict[str, Any]:
    schema = TARGET_MODELS[kind].model_json_schema()
    props = dict(schema.get("properties") or {})
    props.pop("kind", None)
    schema["properties"] = props
    schema["required"] = [name for name in schema.get("required") or [] if name != "kind"]
    return schema


# ---- 接口输出 ------------------------------------------------------------------


def _gate_payload(gate: GateSpec) -> Dict[str, Any]:
    from app.core.config import settings

    return {
        "env": gate.env,
        "enabled": bool(getattr(settings, gate.env, False)),
        "variants": list(gate.variants),
        "scheduled_only": gate.scheduled_only,
        "note": gate.note or None,
    }


def _gate_status(gates: List[Dict[str, Any]]) -> str:
    if not gates:
        return "always_on"
    flags = {g["enabled"] for g in gates}
    if flags == {True}:
        return "on"
    if flags == {False}:
        return "off"
    return "partial"


def registration_payload(reg: SceneRegistration) -> Dict[str, Any]:
    gates = [_gate_payload(g) for g in reg.gates]
    return {
        "scene": reg.scene,
        "title": reg.title,
        "in_catalog": reg.in_catalog,
        "context_type": reg.context_type,
        "push_types": list(reg.push_types),
        "entry_points": list(reg.entry_points),
        "gates": gates,
        "gate_status": _gate_status(gates),
        "presentation_scope": reg.presentation_scope,
        "presentation_options": {k: list(v) for k, v in reg.presentation_options.items()},
        "allowed_kinds": list(reg.allowed_kinds),
        "instance_roles": list(reg.instance_roles),
        "role_priority": list(reg.role_priority),
        "suppress": list(reg.suppress),
        "named_source": reg.named_source,
        "named_keeps_groups": reg.named_keeps_groups,
        "request_list": reg.request_list,
        "preference": reg.preference,
        "billing_unit": reg.billing_unit,
        "billing_note": reg.billing_note or None,
        "ops_cc_scene": reg.ops_cc_scene,
        "billing": [asdict(spec) for spec in reg.billing],
        "bypass": [asdict(spec) for spec in reg.bypass],
        "used_for_access": list(reg.used_for_access),
        "default_audience": reg.default_audience,
        "description": reg.description,
    }


def _load_active(db_session: Any, scene: str):
    from app.services.notification_policy_store import load_active_policy

    try:
        return load_active_policy(db_session, scene)
    except Exception as exc:
        logger.warning("Failed to load active policy for scene=%s: %s", scene, exc)
        return None


def _audience_source(policy) -> str:
    if policy.audience_id == "inline":
        return "inline"
    return "version" if policy.audience_version is not None else "legacy"


def scenes_payload(db_session: Any = None) -> List[Dict[str, Any]]:
    """全部登记场景。目录内场景保留 catalog_payload 原有字段（routing、variants 等）。

    传 db_session 时展示实际生效的策略版本和受众版本，否则按现行配置。
    """
    from app.services.notification_preview import catalog_payload

    catalog = {item["scene"]: item for item in catalog_payload()}
    items: List[Dict[str, Any]] = []
    for reg in list_registrations():
        item: Dict[str, Any] = {
            "routing": None,
            "requires_department": False,
            "requires_record_id": False,
            "includes_groups": False,
            "variants": [],
        }
        item.update(catalog.get(reg.scene) or {})
        item.update(registration_payload(reg))
        item["active_policy"] = {"source": "legacy", "version": None}
        item["audience"] = (
            {"audience_id": reg.default_audience, "version": None}
            if reg.default_audience
            else None
        )
        policy = _load_active(db_session, reg.scene) if db_session is not None else None
        if policy is not None:
            item["active_policy"] = {"source": policy.source, "version": policy.version}
            item["audience"] = (
                {"audience_id": policy.audience_id, "version": policy.audience_version}
                if policy.audience_id
                else None
            )
        items.append(item)
    return items


def scene_detail_payload(scene: str, db_session: Any = None) -> Optional[Dict[str, Any]]:
    reg = get_registration(scene)
    if reg is None:
        return None
    detail = next(item for item in scenes_payload() if item["scene"] == reg.scene)
    compiled = compile_legacy_policy(reg.scene)
    detail["active_policy"] = {
        "source": compiled["source"],
        "version": compiled["version"],
        "body": compiled["body"],
        "warnings": compiled["warnings"],
    }
    detail["audience"] = compiled["audience"]
    policy = _load_active(db_session, reg.scene) if db_session is not None else None
    if policy is not None:
        detail["active_policy"] = {
            "source": policy.source,
            "version": policy.version,
            "body": policy.body,
            "warnings": policy.warnings,
        }
        detail["audience"] = (
            {
                "audience_id": policy.audience_id,
                "version": policy.audience_version,
                "source": _audience_source(policy),
                "body": policy.audience,
            }
            if policy.audience is not None
            else None
        )
    # 现行配置在 legacy 切换模式下仍决定实际发送，告警始终带上
    detail["legacy_warnings"] = compiled["warnings"]
    detail["policy_schema"] = scene_policy_schema(reg.scene)
    detail["target_kinds"] = [
        target_kind_payload(kind) for kind in reg.allowed_kinds
    ]
    return detail


def target_kind_payload(kind: str) -> Dict[str, Any]:
    spec = TARGET_KINDS[kind]
    return {
        "kind": spec.kind,
        "title": spec.title,
        "resolves": spec.resolves,
        "editable": spec.editable,
        "params_schema": target_kind_params_schema(kind),
        "contexts": kind_contexts(kind),
        "scenes": kind_scenes(kind),
    }


def target_kinds_payload() -> List[Dict[str, Any]]:
    return [target_kind_payload(kind) for kind in TARGET_KINDS]


# ---- 现行配置编译 --------------------------------------------------------------


def _visit_card_audience(visit_policy) -> Dict[str, Any]:
    roles = [r for r in VISIT_INSTANCE_ROLES if visit_policy.recipient_enabled(r)]
    targets: List[Dict[str, Any]] = []
    if roles:
        targets.append({"kind": KIND_INSTANCE_ROLE, "roles": roles})
    if visit_policy.recipient_enabled("configured_cc"):
        targets.append({"kind": KIND_CC_RULE})
    if visit_policy.group_enabled("review"):
        targets.append({"kind": KIND_DEPARTMENT_GROUP, "group_type": "review", "review_scope": "visit"})
    if visit_policy.group_enabled("brief"):
        targets.append({"kind": KIND_DEPARTMENT_GROUP, "group_type": "brief"})
    suppress: List[Dict[str, Any]] = []
    replaces = [r for r in VISIT_ROLE_PRIORITY if r in visit_policy.review_replaces()]
    if replaces:
        suppress.append(
            {
                "rule": SUPPRESS_GROUP_REPLACES_ROLES,
                "group_type": "review",
                "roles": replaces,
                "keep_cc_scopes": ["user"],
            }
        )
    return {"targets": targets, "suppress": suppress}


def _visit_presentation(visit_policy, *, markdown: bool) -> Dict[str, str]:
    if markdown:
        return {dest: "markdown" for dest in (*VISIT_ROLE_PRIORITY, "review_group", "brief_group")}
    presentation: Dict[str, str] = {}
    for role in VISIT_ROLE_PRIORITY:
        if visit_policy.recipient_enabled(role):
            presentation[role] = visit_policy.recipient_card(role)
    if visit_policy.group_enabled("review"):
        presentation["review_group"] = visit_policy.group_card("review")
    if visit_policy.group_enabled("brief"):
        card = visit_policy.group_card("brief")
        presentation["brief_group"] = "text" if card == "legacy" else card
    return presentation


def _visit_warnings(raw: Any, visit_policy) -> List[str]:
    warnings: List[str] = []
    groups = raw.get("groups") if isinstance(raw, Mapping) else None
    if isinstance(groups, Mapping) and "replaces" in groups:
        warnings.append(
            "replaces 写在 groups 下而不是 groups.review 下，解析器不读，实际使用缺省接替"
        )
    if visit_policy.group_enabled("brief") and visit_policy.group_card("brief") != "legacy":
        warnings.append("brief 群当前发复盘卡；目标设计固定为文本简报")
    return warnings


def _cxo_audience(report_policy) -> Dict[str, Any]:
    named = report_policy.override_user_ids(SCENE_COMPANY_HIGHLIGHTS, "today_highlights")
    return {
        "targets": [
            {
                "kind": KIND_NAMED_USERS,
                "user_ids": named,
                "fallback_permission": PERM_DAILY_REPORT_COMPANY_RECEIVE,
            }
        ]
    }


# 公司日报、周报：kpi_card 发给权限持有人（不看指定名单）；Markdown 变体写了名单只发名单
_COMPANY_REPORT_AUDIENCE = {
    SCENE_COMPANY_DAILY: (PERM_DAILY_REPORT_COMPANY_RECEIVE, VARIANT_SUMMARY_MD),
    SCENE_COMPANY_WEEKLY: (PERM_WEEKLY_REPORT_COMPANY_RECEIVE, VARIANT_VISIT_REPORT),
}


def _company_report_body(scene: str, report_policy, body: Dict[str, Any]) -> Dict[str, Any]:
    permission, markdown_variant = _COMPANY_REPORT_AUDIENCE[scene]
    audience = {"targets": [{"kind": KIND_OAUTH_PERMISSION, "permission": permission}]}
    body["audience"] = audience
    body["variants"][markdown_variant]["audience"] = {
        "targets": [
            {
                "kind": KIND_NAMED_USERS,
                "user_ids": report_policy.override_user_ids(scene, markdown_variant),
                "fallback_permission": permission,
            }
        ]
    }
    return audience


# 部门日报、周报：负责人要有团队接收权限，报告用的 review 群；有群只发群。Markdown 变体写了名单只发名单、不发群
_DEPARTMENT_REPORT_AUDIENCE = {
    SCENE_DEPARTMENT_DAILY: (PERM_DAILY_REPORT_TEAM_RECEIVE, VARIANT_SUMMARY_MD),
    SCENE_DEPARTMENT_WEEKLY: (PERM_WEEKLY_REPORT_TEAM_RECEIVE, VARIANT_VISIT_REPORT),
}


def _department_report_body(scene: str, report_policy, body: Dict[str, Any]) -> Dict[str, Any]:
    permission, markdown_variant = _DEPARTMENT_REPORT_AUDIENCE[scene]
    audience = {
        "targets": [
            {"kind": KIND_INSTANCE_ROLE, "roles": [ROLE_DEPARTMENT_LEADER], "require_permission": permission},
            {"kind": KIND_DEPARTMENT_GROUP, "group_type": "review", "review_scope": "report"},
        ],
        "suppress": [{"rule": SUPPRESS_GROUP_REPLACES_ALL}],
    }
    body["audience"] = audience
    named = report_policy.override_user_ids(scene, markdown_variant)
    if named:
        body["variants"][markdown_variant]["audience"] = {
            "targets": [{"kind": KIND_NAMED_USERS, "user_ids": named}]
        }
    return audience


def _personal_body(scene: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """按人生成内容的场景：只能发给内容的主人。销售个人日报卡片还要本人有个人日报接收权限。"""
    if scene == SCENE_DEPARTMENT_HIGHLIGHTS:
        audience = {"targets": [{"kind": KIND_INSTANCE_ROLE, "roles": [ROLE_DEPARTMENT_LEADER]}]}
    else:
        audience = {"targets": [{"kind": KIND_INSTANCE_ROLE, "roles": [ROLE_SELF]}]}
        body["variants"][VARIANT_KPI_CARD]["audience"] = {
            "targets": [
                {
                    "kind": KIND_INSTANCE_ROLE,
                    "roles": [ROLE_SELF],
                    "require_permission": PERM_DAILY_REPORT_PERSONAL_RECEIVE,
                }
            ]
        }
    body["audience"] = audience
    return audience


def compile_legacy_policy(scene: str) -> Dict[str, Any]:
    """把现行配置编译成登记册的策略形状，供场景详情展示。第 1 期只读，不写入。"""
    from app.services.report_push_policy import load_report_push_policy
    from app.services.visit_record_push_policy import parse_visit_record_push_policy
    from app.site_settings import SiteSetting

    reg = get_registration(scene)
    if reg is None:
        raise KeyError(scene)
    body: Dict[str, Any] = {}
    audience: Optional[Dict[str, Any]] = None
    warnings: List[str] = []

    if reg.context_type == CONTEXT_VISIT:
        try:
            raw = SiteSetting.get_setting("visit_record_push_policy")
        except Exception:
            raw = None
        visit_policy = parse_visit_record_push_policy(raw)
        audience = _visit_card_audience(visit_policy)
        body["presentation"] = _visit_presentation(
            visit_policy, markdown=reg.scene == SCENE_VISIT_OPPORTUNITY_REVIEW
        )
        body["audience_ref"] = AUDIENCE_VISIT_CARD
        warnings.extend(_visit_warnings(raw, visit_policy))
    else:
        report_policy = None
        if reg.scene in POLICY_SLOTS:
            report_policy = load_report_push_policy()
            body["variants"] = {
                v: {"enabled": report_policy.variant_enabled(reg.scene, v)} for v in reg.variants
            }
        if reg.default_audience == AUDIENCE_CXO:
            audience = _cxo_audience(report_policy or load_report_push_policy())
            body["audience_ref"] = AUDIENCE_CXO
        elif reg.scene in _COMPANY_REPORT_AUDIENCE:
            audience = _company_report_body(reg.scene, report_policy, body)
        elif reg.scene in _DEPARTMENT_REPORT_AUDIENCE:
            audience = _department_report_body(reg.scene, report_policy, body)
        elif reg.scene in (SCENE_SALES_DAILY, SCENE_DEPARTMENT_HIGHLIGHTS):
            audience = _personal_body(reg.scene, body)

    return {
        "source": "legacy",
        "version": None,
        "body": body,
        "audience": (
            {
                "audience_id": reg.default_audience or "inline",
                "version": None,
                "source": "legacy",
                "body": audience,
            }
            if audience is not None
            else None
        ),
        "warnings": warnings,
    }
