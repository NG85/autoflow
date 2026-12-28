"""销售周计划核心服务：周期、应填名单、提交/版本/锁定、权限与状态派生。"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import or_, update as sa_update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.core.config import settings
from app.models.auth import User
from app.models.crm_weekly_plan import (
    AI_STATUS_PENDING,
    OWNER_STATE_DRAFT,
    OWNER_STATE_MISSING,
    OWNER_STATE_PENDING,
    OWNER_STATE_SUBMITTED,
    PERIOD_STATUS_LOCKED,
    PERIOD_STATUS_OPEN,
    PERIOD_STATUS_SCHEDULED,
    PLAN_STATUS_NO_COMMITMENT,
    PLAN_STATUS_PLANNED,
    SUBMISSION_STATUS_DRAFT,
    SUBMISSION_STATUS_SUBMITTED,
    SUPPORT_STATUS_NOT_REQUIRED,
    SUPPORT_STATUS_PENDING,
    TASK_STATUS_FAILED,
    TASK_STATUS_RUNNING,
    TASK_STATUS_SUCCESS,
    TEMPLATE_STATUS_ACTIVE,
    CRMWeeklyPlanAIAnalysis,
    CRMWeeklyPlanConfig,
    CRMWeeklyPlanItem,
    CRMWeeklyPlanOwner,
    CRMWeeklyPlanPeriod,
    CRMWeeklyPlanSubmission,
    CRMWeeklyPlanSubmissionVersion,
    CRMWeeklyPlanTaskLog,
    CRMWeeklyPlanTemplate,
    CRMWeeklySupportRequest,
)
from app.models.crm_opportunities import CRMOpportunity
from app.models.department_mirror import DepartmentMirror
from app.models.user_department_relation import UserDepartmentRelation
from app.models.user_profile import UserProfile
from app.schemas.crm_weekly_plan import (
    DEFAULT_TEMPLATE_SCHEMA,
    PLAN_STATUS_REASONS,
    SubmissionWriteIn,
)

logger = logging.getLogger(__name__)

# 角色
ROLE_BIZ_ADMIN = "biz_admin"
ROLE_SYS_ADMIN = "sys_admin"
ROLE_EXECUTIVE = "executive"
PLAN_ROLES_COMPANY = frozenset({ROLE_BIZ_ADMIN, ROLE_SYS_ADMIN, ROLE_EXECUTIVE})
PLAN_ROLES_ADMIN = frozenset({ROLE_BIZ_ADMIN, ROLE_SYS_ADMIN})
PLAN_ROLES_CXO = frozenset({ROLE_EXECUTIVE, "cxo", "ceo"})

# 错误码
ERR_VALIDATION = "VALIDATION_FAILED"
ERR_PERIOD_LOCKED = "PERIOD_LOCKED"
ERR_PERIOD_NOT_OPEN = "PERIOD_NOT_OPEN"
ERR_ALREADY_SUBMITTED = "ALREADY_SUBMITTED"
ERR_VERSION_CONFLICT = "VERSION_CONFLICT"
ERR_FORBIDDEN = "NO_PERMISSION"
ERR_NOT_FOUND = "NOT_FOUND"
ERR_FEATURE_DISABLED = "FEATURE_DISABLED"


def ensure_feature_enabled() -> None:
    """功能开关关闭时拦截所有周计划写接口（读接口由路由层统一拦截）。"""
    if not getattr(settings, "SALES_WEEKLY_PLAN_ENABLED", False):
        raise WeeklyPlanError(404, ERR_FEATURE_DISABLED, "销售周计划功能未开启")


def weekly_plan_ai_enabled() -> bool:
    """本期默认关闭 AI 评估；仅当周计划与 AI 开关同时开启时才生成分析。"""
    return bool(
        getattr(settings, "SALES_WEEKLY_PLAN_ENABLED", False)
        and getattr(settings, "SALES_WEEKLY_PLAN_AI_ENABLED", False)
    )


def weekly_plan_member_summary_enabled() -> bool:
    """负责人报告成员摘要：默认开启，与个人 / 团队 AI 评估开关独立。"""
    return bool(
        getattr(settings, "SALES_WEEKLY_PLAN_ENABLED", False)
        and getattr(settings, "SALES_WEEKLY_PLAN_MEMBER_SUMMARY_ENABLED", True)
    )


class WeeklyPlanError(Exception):
    """业务错误：路由层转 HTTPException(status_code, detail={code,message,fields})。"""

    def __init__(self, status_code: int, code: str, message: str, fields: Optional[dict] = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.fields = fields

    def detail(self) -> dict:
        data: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.fields:
            data["fields"] = self.fields
        return data


def _validation_error(fields: dict) -> WeeklyPlanError:
    return WeeklyPlanError(422, ERR_VALIDATION, "表单校验失败", fields=fields)


# ---- 时间/金额工具 -------------------------------------------------------------

def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def fmt_money(value: Optional[Decimal]) -> Optional[str]:
    if value is None:
        return None
    return f"{Decimal(value).quantize(Decimal('0.01'))}"


def to_decimal(value: Any) -> Optional[Decimal]:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        raise _validation_error({"amount": "金额格式不正确"})


def iso(value: Optional[datetime]) -> Optional[str]:
    aware = as_utc(value)
    return aware.isoformat() if aware else None


def parse_hhmm(raw: str) -> time:
    parts = str(raw or "00:00").strip().split(":")
    hour = int(parts[0]) if parts and parts[0] else 0
    minute = int(parts[1]) if len(parts) > 1 and parts[1] else 0
    return time(hour=hour, minute=minute)


def tzinfo_for(cfg: CRMWeeklyPlanConfig) -> ZoneInfo:
    try:
        return ZoneInfo(cfg.timezone or "Asia/Shanghai")
    except Exception:
        return ZoneInfo("Asia/Shanghai")


def monday_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def week_key_for(day: date) -> str:
    iso_cal = day.isocalendar()
    return f"{iso_cal.year}-W{iso_cal.week:02d}"


def week_start_from_key(period_key: str) -> date:
    """period_key=YYYY-Www → 该 ISO 周的周一。"""
    raw = str(period_key or "").strip()
    try:
        year_s, week_s = raw.split("-W", 1)
        return date.fromisocalendar(int(year_s), int(week_s), 1)
    except Exception:
        raise _validation_error({"period_key": "周期格式应为 YYYY-Www"})


def plan_week_key_for(period_key: str) -> str:
    monday = week_start_from_key(period_key)
    return week_key_for(monday + timedelta(days=7))


def period_range_fields(period: CRMWeeklyPlanPeriod) -> dict[str, str]:
    """统一返回数据周 / 计划周的 key 与日期范围。"""
    week_start = week_start_from_key(period.period_key)
    week_end = week_start + timedelta(days=6)
    plan_key = period.plan_week_key or plan_week_key_for(period.period_key)
    plan_start = week_start_from_key(plan_key)
    plan_end = plan_start + timedelta(days=6)
    return {
        "plan_week_key": plan_key,
        "week_start": week_start.isoformat(),
        "week_end": week_end.isoformat(),
        "plan_week_start": plan_start.isoformat(),
        "plan_week_end": plan_end.isoformat(),
    }


# ---- 配置 / 模板 ---------------------------------------------------------------

def get_or_create_config(session: Session) -> CRMWeeklyPlanConfig:
    cfg = session.get(CRMWeeklyPlanConfig, 1)
    if cfg is not None:
        return cfg
    cfg = CRMWeeklyPlanConfig(id=1)
    session.add(cfg)
    session.commit()
    session.refresh(cfg)
    return cfg


def get_or_create_template(session: Session) -> CRMWeeklyPlanTemplate:
    tpl = session.exec(
        select(CRMWeeklyPlanTemplate)
        .where(CRMWeeklyPlanTemplate.status == TEMPLATE_STATUS_ACTIVE)
        .order_by(CRMWeeklyPlanTemplate.version.desc())
    ).first()
    if tpl is not None:
        return tpl
    latest = session.exec(
        select(CRMWeeklyPlanTemplate).order_by(CRMWeeklyPlanTemplate.version.desc())
    ).first()
    version = (latest.version + 1) if latest else 1
    tpl = CRMWeeklyPlanTemplate(
        version=version,
        name=f"销售周计划 v{version}",
        status=TEMPLATE_STATUS_ACTIVE,
        template_schema=DEFAULT_TEMPLATE_SCHEMA,
        created_by="system",
    )
    session.add(tpl)
    session.commit()
    session.refresh(tpl)
    return tpl


def template_for_version(session: Session, version: int) -> Optional[CRMWeeklyPlanTemplate]:
    return session.exec(
        select(CRMWeeklyPlanTemplate).where(CRMWeeklyPlanTemplate.version == version)
    ).first()


# ---- 周期时间计算 --------------------------------------------------------------

def compute_period_times(cfg: CRMWeeklyPlanConfig, week_start: date) -> dict[str, datetime]:
    """按配置与 ISO 周（周一）计算该周期全部业务时点（UTC）。

    - open / remind / preview_report / preview_push 落在该周内对应星期；
    - lock 为开窗之后的第一个 lock_weekday（默认下周一 00:00）；
    - report / report_push 相对 lock 所在周计算。
    """
    tz = tzinfo_for(cfg)

    def at(day_offset: int, weekday: int, hhmm: str) -> datetime:
        day = week_start + timedelta(days=day_offset + weekday)
        local = datetime.combine(day, parse_hhmm(hhmm), tzinfo=tz)
        return local.astimezone(timezone.utc)

    open_at = at(0, cfg.open_weekday, cfg.open_time)
    remind_at = at(0, cfg.remind_weekday, cfg.remind_time)
    preview_report_at = at(0, cfg.preview_report_weekday, cfg.preview_report_time)
    preview_push_at = at(0, cfg.preview_push_weekday, cfg.preview_push_time)

    lock_week_offset = 0
    if cfg.lock_weekday <= cfg.open_weekday:
        lock_week_offset = 7
    if cfg.lock_weekday < cfg.remind_weekday and cfg.remind_weekday > cfg.open_weekday:
        # lock 必须在提醒之后；跨到下周
        lock_week_offset = max(lock_week_offset, 7)
    lock_at = at(lock_week_offset, cfg.lock_weekday, cfg.lock_time)

    lock_local_day = lock_at.astimezone(tz).date()
    report_day = lock_local_day + timedelta(days=(cfg.report_weekday - lock_local_day.weekday()) % 7)
    report_at = datetime.combine(report_day, parse_hhmm(cfg.report_time), tzinfo=tz).astimezone(timezone.utc)
    push_day = report_day + timedelta(days=(cfg.report_push_weekday - report_day.weekday()) % 7)
    report_push_at = datetime.combine(push_day, parse_hhmm(cfg.report_push_time), tzinfo=tz).astimezone(timezone.utc)

    # 数据截止：报告周周日 24:00（下周一 00:00 租户本地时间）
    data_cutoff_at = datetime.combine(week_start + timedelta(days=7), time(0, 0), tzinfo=tz).astimezone(timezone.utc)

    return {
        "open_at": open_at,
        "remind_at": remind_at,
        "preview_report_at": preview_report_at,
        "preview_push_at": preview_push_at,
        "lock_at": lock_at,
        "report_at": report_at,
        "report_push_at": report_push_at,
        "data_cutoff_at": data_cutoff_at,
    }


def validate_config(cfg: CRMWeeklyPlanConfig, week_start: date) -> None:
    """时序约束：open < remind < preview_report < preview_push < lock < report < report_push。"""
    t = compute_period_times(cfg, week_start)
    ordered = [
        ("open_at", t["open_at"]),
        ("remind_at", t["remind_at"]),
        ("preview_report_at", t["preview_report_at"]),
        ("preview_push_at", t["preview_push_at"]),
        ("lock_at", t["lock_at"]),
        ("report_at", t["report_at"]),
        ("report_push_at", t["report_push_at"]),
    ]
    for (name_a, a), (name_b, b) in zip(ordered, ordered[1:]):
        if not (a < b):
            raise _validation_error(
                {"config": f"时间节奏必须满足 {name_a} < {name_b}"}
            )
    if cfg.open_weekday < 0 or cfg.open_weekday > 6:
        raise _validation_error({"config": "open_weekday 必须在 0..6"})

    # 锁定必须早于周一卡片推送/前置数据生成任务（沿用今日重点 cron，默认周一 08:00）
    cron_raw = str(getattr(settings, "CRM_TODAY_HIGHLIGHTS_CRON", "") or "0 8 * * *").strip()
    card_hour, card_minute = 8, 0
    parts = cron_raw.split()
    if len(parts) >= 2:
        try:
            card_minute = int(parts[0])
            card_hour = int(parts[1])
        except ValueError:
            card_hour, card_minute = 8, 0
    tz = tzinfo_for(cfg)
    lock_local = t["lock_at"].astimezone(tz)
    lock_monday = lock_local.date() - timedelta(days=lock_local.weekday())
    card_task_at = datetime.combine(
        lock_monday, time(card_hour, card_minute), tzinfo=tz
    ).astimezone(timezone.utc)
    if not (t["lock_at"] < card_task_at):
        raise _validation_error(
            {"config": f"lock_at 必须早于周一卡片任务时间 {card_hour:02d}:{card_minute:02d}"}
        )


def get_period_by_key(session: Session, period_key: str) -> Optional[CRMWeeklyPlanPeriod]:
    return session.exec(
        select(CRMWeeklyPlanPeriod).where(CRMWeeklyPlanPeriod.period_key == period_key)
    ).first()


def get_period(session: Session, period_key: str) -> CRMWeeklyPlanPeriod:
    period = get_period_by_key(session, period_key)
    if period is None:
        raise WeeklyPlanError(404, ERR_NOT_FOUND, "周期不存在")
    return period


def resolve_state(period: CRMWeeklyPlanPeriod, now: Optional[datetime] = None) -> str:
    now = as_utc(now) or utcnow()
    if period.status == PERIOD_STATUS_LOCKED or now >= as_utc(period.lock_at):
        return PERIOD_STATUS_LOCKED
    if now >= as_utc(period.open_at):
        return PERIOD_STATUS_OPEN
    return PERIOD_STATUS_SCHEDULED


def ensure_periods(session: Session, now: Optional[datetime] = None) -> List[CRMWeeklyPlanPeriod]:
    """补齐配置/模板与当前周期、下一周期（幂等）。"""
    now = as_utc(now) or utcnow()
    cfg = get_or_create_config(session)
    template = get_or_create_template(session)
    tz = tzinfo_for(cfg)
    local_today = now.astimezone(tz).date()
    current_monday = monday_of(local_today)
    validate_config(cfg, current_monday)

    created: List[CRMWeeklyPlanPeriod] = []
    for offset in (0, 7):
        monday = current_monday + timedelta(days=offset)
        pkey = week_key_for(monday)
        existing = get_period_by_key(session, pkey)
        if existing is not None:
            continue
        times = compute_period_times(cfg, monday)
        period = CRMWeeklyPlanPeriod(
            period_key=pkey,
            plan_week_key=plan_week_key_for(pkey),
            report_date=monday + timedelta(days=6),
            template_version=template.version,
            open_at=times["open_at"],
            lock_at=times["lock_at"],
            report_at=times["report_at"],
            preview_report_at=times["preview_report_at"],
            preview_push_at=times["preview_push_at"],
            remind_at=times["remind_at"],
            report_push_at=times["report_push_at"],
            data_cutoff_at=times["data_cutoff_at"],
            status=PERIOD_STATUS_SCHEDULED,
            lock_policy="closed",
            expected_count=0,
        )
        session.add(period)
        try:
            session.commit()
            created.append(period)
        except IntegrityError:
            session.rollback()
    return created


def get_open_period(session: Session, now: Optional[datetime] = None) -> Optional[CRMWeeklyPlanPeriod]:
    """返回当前处于开窗中（open_at <= now < lock_at）的周期，优先最晚锁定者。"""
    now = as_utc(now) or utcnow()
    periods = session.exec(
        select(CRMWeeklyPlanPeriod).order_by(CRMWeeklyPlanPeriod.lock_at.desc())
    ).all()
    for period in periods:
        if period.status == PERIOD_STATUS_LOCKED:
            continue
        if resolve_state(period, now) == PERIOD_STATUS_OPEN:
            return period
    return None


def get_current_period(session: Session, now: Optional[datetime] = None) -> CRMWeeklyPlanPeriod:
    now = as_utc(now) or utcnow()
    ensure_periods(session, now)
    cfg = get_or_create_config(session)
    tz = tzinfo_for(cfg)
    local_today = now.astimezone(tz).date()
    pkey = week_key_for(local_today)
    current = get_period(session, pkey)
    # 周一进入新周期时，若上周仍处于开窗（lock_at 晚于周一 00:00），当前周期应仍为上周
    if resolve_state(current, now) == PERIOD_STATUS_SCHEDULED:
        open_period = get_open_period(session, now)
        if open_period is not None and open_period.period_key != current.period_key:
            return open_period
    return current


# ---- 归属解析 / 权限 -----------------------------------------------------------

def _profile_for_crm_user(session: Session, crm_user_ids: Sequence[str]) -> Dict[str, UserProfile]:
    ids = [x for x in crm_user_ids if x]
    if not ids:
        return {}
    rows = session.exec(
        select(UserProfile).where(UserProfile.crm_user_id.in_(ids), UserProfile.is_active == True)  # noqa: E712
    ).all()
    out: Dict[str, UserProfile] = {}
    for row in rows:
        if row.crm_user_id and row.crm_user_id not in out:
            out[row.crm_user_id] = row
    return out


def _profile_user_ids_by_crm(session: Session, crm_user_ids: Sequence[str]) -> Dict[str, List[str]]:
    ids = [x for x in crm_user_ids if x]
    if not ids:
        return {}
    out: Dict[str, List[str]] = {}
    for crm_id, uid in session.exec(
        select(UserProfile.crm_user_id, UserProfile.user_id).where(
            UserProfile.crm_user_id.in_(ids),
            UserProfile.is_active == True,  # noqa: E712
            UserProfile.user_id.is_not(None),
        )
    ).all():
        out.setdefault(str(crm_id), []).append(str(uid))
    return out


def active_account_ids(session: Session, raw_ids: Sequence[Any]) -> set[str]:
    """返回其中在 users 表存在且有效的系统账号 id（统一为带连字符的 UUID 字符串）。"""
    uuids: set[UUID] = set()
    for raw in raw_ids:
        try:
            uuids.add(UUID(str(raw)))
        except (TypeError, ValueError):
            continue
    if not uuids:
        return set()
    rows = session.exec(
        select(User.id).where(User.id.in_(list(uuids)), User.is_active == True)  # noqa: E712
    ).all()
    return {str(row) for row in rows}


def _relation_user_id(
    rel: UserDepartmentRelation,
    profile_uids_by_crm: Mapping[str, Sequence[str]],
    active_ids: set[str],
) -> str:
    """组织架构关系行映射到有效系统账号；没有系统账号返回空串。"""
    candidates = [rel.user_id, *profile_uids_by_crm.get(str(rel.crm_user_id or ""), [])]
    for raw in candidates:
        try:
            uid = str(UUID(str(raw)))
        except (TypeError, ValueError):
            continue
        if uid in active_ids:
            return uid
    return ""


@dataclass
class Viewer:
    user_id: str
    name: str = ""
    crm_user_id: str = ""
    roles: set[str] = field(default_factory=set)
    is_admin: bool = False
    is_company_wide: bool = False
    is_cxo: bool = False
    is_leader: bool = False
    leader_dept_ids: List[str] = field(default_factory=list)
    leader_scope_dept_ids: set[str] = field(default_factory=set)
    primary_dept_id: str = ""
    primary_dept_name: str = ""


def _resolve_roles(session: Session, user: Any, profile: Optional[UserProfile]) -> set[str]:
    roles: set[str] = set()
    uid = getattr(user, "id", None)
    try:
        from app.services.oauth_service import oauth_client

        found = oauth_client.query_user_roles_and_permissions(user_id=uid) if uid else {}
        raw_roles = found.get("roles") if isinstance(found, Mapping) else None
        for item in raw_roles or []:
            if isinstance(item, Mapping):
                code = str(item.get("code") or "").strip().lower()
                if code:
                    roles.add(code)
    except Exception:
        pass
    if profile and getattr(profile, "role", None):
        roles.add(str(profile.role).strip().lower())
    if getattr(user, "is_superuser", False):
        roles.add(ROLE_SYS_ADMIN)
    return roles


def build_viewer(session: Session, user: Any) -> Viewer:
    """解析当前登录用户角色、负责人身份与可见部门范围。"""
    user_id = str(getattr(user, "id", "") or "")
    profile = None
    crm_user_id = ""
    try:
        from app.repositories.user_profile import user_profile_repo
        from uuid import UUID as _UUID

        profile = user_profile_repo.get_by_user_id(session, _UUID(user_id))
        crm_user_id = str(getattr(profile, "crm_user_id", None) or "").strip() if profile else ""
        name = str(getattr(profile, "name", None) or getattr(user, "name", None) or "").strip()
    except Exception:
        name = str(getattr(user, "name", "") or "")

    roles = _resolve_roles(session, user, profile)
    is_admin = bool(roles & PLAN_ROLES_ADMIN)
    has_global_scope = bool(roles & PLAN_ROLES_COMPANY)
    if not has_global_scope:
        try:
            from app.permissions.weekly_followup_permission_service import weekly_followup_permission_service
            from uuid import UUID as _UUID

            has_global_scope = weekly_followup_permission_service.has_global_data_scope(
                session, _UUID(user_id), crm_user_id=crm_user_id or None
            )
        except Exception:
            has_global_scope = False
    # CXO = 公司级数据范围，但运营/系统管理员不等同 CXO
    is_cxo = bool(roles & PLAN_ROLES_CXO) or (has_global_scope and not is_admin)
    is_company_wide = bool(is_admin or is_cxo)

    relations = session.exec(
        select(UserDepartmentRelation).where(
            UserDepartmentRelation.is_active == True  # noqa: E712
        )
    ).all()
    my_relations = []
    for rel in relations:
        if rel.user_id and str(rel.user_id) == user_id:
            my_relations.append(rel)
        elif crm_user_id and rel.crm_user_id and str(rel.crm_user_id) == crm_user_id:
            my_relations.append(rel)

    leader_depts: List[str] = []
    primary_dept = ""
    primary_dept_name = ""
    my_rels_sorted = sorted(my_relations, key=lambda r: (not bool(r.is_primary), r.id or 0))
    for rel in my_rels_sorted:
        dept = str(rel.department_id or "").strip()
        if not dept:
            continue
        if not primary_dept:
            primary_dept = dept
        if rel.is_leader and dept not in leader_depts:
            leader_depts.append(dept)
    leader_scope: set[str] = set()
    if leader_depts:
        try:
            from app.repositories.department_mirror import department_mirror_repo

            for dept in leader_depts:
                leader_scope.update(department_mirror_repo.get_subtree_department_ids(session, dept))
        except Exception:
            leader_scope = set(leader_depts)
    if primary_dept:
        try:
            from app.repositories.department_mirror import department_mirror_repo

            primary_dept_name = department_mirror_repo.get_department_name_by_id(session, primary_dept) or ""
        except Exception:
            primary_dept_name = ""

    return Viewer(
        user_id=user_id,
        name=name,
        crm_user_id=crm_user_id,
        roles=roles,
        is_admin=is_admin,
        is_company_wide=is_company_wide,
        is_cxo=is_cxo,
        is_leader=bool(leader_depts),
        leader_dept_ids=leader_depts,
        leader_scope_dept_ids=leader_scope or set(leader_depts),
        primary_dept_id=primary_dept,
        primary_dept_name=primary_dept_name,
    )


# ---- 应填名单 -----------------------------------------------------------

def ensure_owners(
    session: Session,
    period: CRMWeeklyPlanPeriod,
    *,
    now: Optional[datetime] = None,
    force_sync: bool = False,
) -> List[CRMWeeklyPlanOwner]:
    """为周期生成并持续同步应填人名单（含团队负责人本人），锁定后冻结。"""
    existing = list(
        session.exec(
            select(CRMWeeklyPlanOwner).where(CRMWeeklyPlanOwner.period_id == period.id)
        ).all()
    )
    is_locked = resolve_state(period, now) == PERIOD_STATUS_LOCKED
    if period.status == PERIOD_STATUS_LOCKED and not force_sync:
        return existing
    if is_locked and existing and not force_sync:
        return existing
    if existing:
        # 提前填写/开窗后可能已有部分名单；每次未锁定访问都持续换绑并补入新增成员
        _rebind_owner_accounts(session, existing)

    relations = session.exec(
        select(UserDepartmentRelation)
        .where(UserDepartmentRelation.is_active == True)  # noqa: E712
        .order_by(UserDepartmentRelation.is_primary.desc(), UserDepartmentRelation.id)
    ).all()
    crm_ids = [str(r.crm_user_id or "").strip() for r in relations if r.crm_user_id]
    profiles_by_crm = _profile_for_crm_user(session, crm_ids)
    profile_uids_by_crm = _profile_user_ids_by_crm(session, crm_ids)
    active_ids = active_account_ids(
        session,
        [r.user_id for r in relations if r.user_id]
        + [uid for uids in profile_uids_by_crm.values() for uid in uids],
    )
    dept_ids = {str(r.department_id or "").strip() for r in relations if r.department_id}
    dept_names: Dict[str, str] = {}
    if dept_ids:
        rows = session.exec(
            select(DepartmentMirror.unique_id, DepartmentMirror.department_name).where(
                DepartmentMirror.unique_id.in_(list(dept_ids))
            )
        ).all()
        dept_names = {str(uid): str(name or "") for uid, name in rows if uid}

    # 名单口径：user_department_relation 有效关系（无效即离职）的全部成员；组架全员不一定开通了系统账号，
    # 未开通账号的人以 crm_user_id 占位并标记 has_account=false，计入应填，锁定前开通后自动换绑。
    # is_leader=true 为部门负责人，否则为普通销售。按用户归并：优先主部门，兼管多部门不重复生成
    grouped: Dict[str, dict[str, Any]] = {}
    for rel in relations:
        crm_id = str(rel.crm_user_id or "").strip()
        account_id = _relation_user_id(rel, profile_uids_by_crm, active_ids)
        owner_id = account_id or crm_id
        if not owner_id:
            continue
        entry = grouped.get(owner_id)
        if entry is None:
            profile = profiles_by_crm.get(crm_id)
            entry = {
                "owner_id": owner_id,
                "crm_user_id": crm_id,
                "has_account": bool(account_id),
                "owner_name": str(getattr(profile, "name", None) or rel.user_name or "").strip(),
                "dept_id": str(rel.department_id or "").strip(),
                "dept_name": dept_names.get(str(rel.department_id or "").strip(), ""),
                "is_leader": bool(rel.is_leader),
                "is_primary": bool(rel.is_primary),
            }
            grouped[owner_id] = entry
        else:
            if rel.is_leader:
                entry["is_leader"] = True
            if rel.is_primary and not entry.get("is_primary"):
                entry["is_primary"] = True
                entry["dept_id"] = str(rel.department_id or "").strip()
                entry["dept_name"] = dept_names.get(str(rel.department_id or "").strip(), "")
            if not entry.get("owner_name"):
                profile = profiles_by_crm.get(str(rel.crm_user_id or ""))
                entry["owner_name"] = str(getattr(profile, "name", None) or rel.user_name or "").strip()

    owners: List[CRMWeeklyPlanOwner] = list(existing)
    by_owner_id: Dict[str, CRMWeeklyPlanOwner] = {str(o.owner_id): o for o in owners}
    by_crm_id: Dict[str, CRMWeeklyPlanOwner] = {
        str(o.crm_user_id): o for o in owners if o.crm_user_id
    }
    added: List[CRMWeeklyPlanOwner] = []
    matched_ids: set[UUID] = set()
    dirty = False

    for entry in grouped.values():
        owner_id = str(entry["owner_id"])
        crm_id = str(entry["crm_user_id"] or "")
        owner = by_owner_id.get(owner_id) or (by_crm_id.get(crm_id) if crm_id else None)
        if owner is not None:
            matched_ids.add(owner.id)
            new_name = entry["owner_name"] or owner.owner_name or owner_id
            new_dept_id = entry["dept_id"]
            new_dept_name = entry["dept_name"] or (dept_names.get(new_dept_id) or "")
            new_is_leader = bool(entry["is_leader"])
            new_crm_id = crm_id or owner.crm_user_id
            new_has_account = bool(entry["has_account"]) or bool(owner.has_account)
            changed = False
            if owner.owner_name != new_name:
                owner.owner_name = new_name
                changed = True
            if owner.dept_id != new_dept_id:
                owner.dept_id = new_dept_id
                changed = True
            if owner.dept_name != new_dept_name:
                owner.dept_name = new_dept_name
                changed = True
            if bool(owner.is_leader) != new_is_leader:
                owner.is_leader = new_is_leader
                changed = True
            if new_crm_id and owner.crm_user_id != new_crm_id:
                owner.crm_user_id = new_crm_id
                changed = True
            if bool(owner.has_account) != new_has_account:
                owner.has_account = new_has_account
                changed = True
            if not owner.excluded and not owner.in_roster:
                owner.in_roster = True
                changed = True
            if changed:
                session.add(owner)
                dirty = True
            continue
        owner = CRMWeeklyPlanOwner(
            period_id=period.id,
            period_key=period.period_key,
            owner_id=owner_id,
            owner_name=entry["owner_name"] or owner_id,
            crm_user_id=crm_id,
            has_account=entry["has_account"],
            dept_id=entry["dept_id"],
            dept_name=entry["dept_name"] or (dept_names.get(entry["dept_id"]) or ""),
            is_leader=entry["is_leader"],
            state=OWNER_STATE_MISSING if is_locked else OWNER_STATE_PENDING,
        )
        session.add(owner)
        owners.append(owner)
        added.append(owner)
        matched_ids.add(owner.id)
        by_owner_id[owner_id] = owner
        if crm_id:
            by_crm_id[crm_id] = owner
        dirty = True

    # 锁定前如原在名单成员的组架关系失效（如离职），无填写记录则移出名单，已有草稿/提交则降为名单外保留内容
    # 防御上游组织表瞬时为空或部分截断导致整期误删：
    # 1) grouped 全空时跳过；2) 在名单人数 >= 10 且单次待清理占比 >= 50% 时视为异常截断跳过
    stale_candidates = [
        o for o in list(owners)
        if o.id not in matched_ids and o.in_roster and not o.excluded
    ]
    active_roster_count = sum(1 for o in owners if o.in_roster and not o.excluded)
    if stale_candidates and not grouped:
        logger.warning(
            "weekly_plan ensure_owners: active user_department_relation is empty, skip stale cleanup period=%s",
            period.period_key,
        )
    elif (
        stale_candidates
        and active_roster_count >= 10
        and len(stale_candidates) * 2 >= active_roster_count
    ):
        logger.warning(
            "weekly_plan ensure_owners: abnormal roster drop (%d/%d), skip stale cleanup period=%s",
            len(stale_candidates),
            active_roster_count,
            period.period_key,
        )
    elif stale_candidates:
        submitted_owner_ids = {
            str(uid)
            for uid in session.exec(
                select(CRMWeeklyPlanSubmission.owner_id).where(
                    CRMWeeklyPlanSubmission.period_id == period.id,
                    CRMWeeklyPlanSubmission.owner_id.in_([o.owner_id for o in stale_candidates]),
                )
            ).all()
        }
        for stale in stale_candidates:
            if stale.submission_id is not None or str(stale.owner_id) in submitted_owner_ids:
                stale.in_roster = False
                session.add(stale)
                dirty = True
            else:
                session.delete(stale)
                owners.remove(stale)
                dirty = True

    expected = sum(1 for o in owners if counts_as_expected(o))
    if dirty or period.expected_count != expected:
        period.expected_count = expected
        session.add(period)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            return list(
                session.exec(select(CRMWeeklyPlanOwner).where(CRMWeeklyPlanOwner.period_id == period.id)).all()
            )
        for owner in added:
            session.refresh(owner)
        session.refresh(period)
    return owners


UNASSIGNED_DEPT_NAME = "未归属部门"


def counts_as_expected(owner: CRMWeeklyPlanOwner) -> bool:
    """是否计入应填：在组架名单内且未被排除。"""
    return bool(owner.in_roster and not owner.excluded)


def _viewer_in_active_org(session: Session, viewer: "Viewer") -> bool:
    conds = []
    if viewer.user_id:
        conds.append(UserDepartmentRelation.user_id == str(viewer.user_id))
    if viewer.crm_user_id:
        conds.append(UserDepartmentRelation.crm_user_id == str(viewer.crm_user_id))
    if not conds:
        return False
    return (
        session.exec(
            select(UserDepartmentRelation.id)
            .where(UserDepartmentRelation.is_active == True, or_(*conds))  # noqa: E712
            .limit(1)
        ).first()
        is not None
    )


def resolve_or_join_owner(
    session: Session,
    period: CRMWeeklyPlanPeriod,
    viewer: "Viewer",
    *,
    create: bool,
    now: Optional[datetime] = None,
) -> Optional[CRMWeeklyPlanOwner]:
    """按当前用户找本周期应填人行：名单内直接返回；未开通账号的占位行按 crm_user_id 换绑；
    仍找不到且 create=True 时，补一条名单外记录（不计入应填 / 已填，内容照常进入报告）。"""
    owner = find_owner(session, period.period_key, viewer.user_id)
    if owner is not None:
        return owner
    if viewer.crm_user_id and resolve_state(period, now) != PERIOD_STATUS_LOCKED:
        placeholder = session.exec(
            select(CRMWeeklyPlanOwner).where(
                CRMWeeklyPlanOwner.period_id == period.id,
                CRMWeeklyPlanOwner.crm_user_id == viewer.crm_user_id,
                CRMWeeklyPlanOwner.has_account == False,  # noqa: E712
            )
        ).first()
        if placeholder is not None:
            placeholder.owner_id = str(viewer.user_id)
            placeholder.has_account = True
            session.add(placeholder)
            session.commit()
            session.refresh(placeholder)
            return placeholder
    has_any_owner = (
        session.exec(
            select(CRMWeeklyPlanOwner.id).where(CRMWeeklyPlanOwner.period_id == period.id).limit(1)
        ).first()
        is not None
    )
    if not has_any_owner or _viewer_in_active_org(session, viewer):
        ensure_owners(session, period, now=now)
        owner = find_owner(session, period.period_key, viewer.user_id)
        if owner is not None:
            return owner
    if not create:
        return None
    dept_id = str(viewer.primary_dept_id or "").strip()
    owner = CRMWeeklyPlanOwner(
        period_id=period.id,
        period_key=period.period_key,
        owner_id=str(viewer.user_id),
        owner_name=viewer.name or str(viewer.user_id),
        crm_user_id=str(viewer.crm_user_id or ""),
        has_account=True,
        in_roster=False,
        dept_id=dept_id,
        dept_name=(viewer.primary_dept_name or dept_id) if dept_id else UNASSIGNED_DEPT_NAME,
        is_leader=bool(dept_id and dept_id in (viewer.leader_dept_ids or [])),
        state=OWNER_STATE_PENDING,
    )
    session.add(owner)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        return find_owner(session, period.period_key, viewer.user_id)
    session.refresh(owner)
    return owner


def _rebind_owner_accounts(session: Session, owners: Sequence[CRMWeeklyPlanOwner]) -> None:
    """锁定前把尚未开通账号的应填人换绑到新开通的有效系统账号。"""
    pending = [o for o in owners if not o.has_account and o.crm_user_id]
    if not pending:
        return
    crm_ids = sorted({o.crm_user_id for o in pending})
    relations = session.exec(
        select(UserDepartmentRelation).where(
            UserDepartmentRelation.crm_user_id.in_(crm_ids),
            UserDepartmentRelation.is_active == True,  # noqa: E712
        )
    ).all()
    profile_uids_by_crm = _profile_user_ids_by_crm(session, crm_ids)
    active_ids = active_account_ids(
        session,
        [r.user_id for r in relations if r.user_id]
        + [uid for uids in profile_uids_by_crm.values() for uid in uids],
    )
    if not active_ids:
        return
    rels_by_crm: Dict[str, List[UserDepartmentRelation]] = {}
    for rel in relations:
        rels_by_crm.setdefault(str(rel.crm_user_id), []).append(rel)
    taken = {str(o.owner_id) for o in owners}
    changed = False
    for owner in pending:
        account_id = ""
        for rel in rels_by_crm.get(owner.crm_user_id, []):
            account_id = _relation_user_id(rel, profile_uids_by_crm, active_ids)
            if account_id:
                break
        if not account_id or account_id in taken:
            continue
        taken.discard(owner.owner_id)
        taken.add(account_id)
        owner.owner_id = account_id
        owner.has_account = True
        session.add(owner)
        changed = True
    if changed:
        session.commit()


def find_owner(session: Session, period_key: str, owner_id: str) -> Optional[CRMWeeklyPlanOwner]:
    return session.exec(
        select(CRMWeeklyPlanOwner).where(
            CRMWeeklyPlanOwner.period_key == period_key,
            CRMWeeklyPlanOwner.owner_id == owner_id,
        )
    ).first()


def find_owner_by_id(session: Session, owner_row_id: UUID) -> Optional[CRMWeeklyPlanOwner]:
    return session.get(CRMWeeklyPlanOwner, owner_row_id)


# ---- 应填人状态 ---------------------------------------------------------------

def sync_owner_state(
    session: Session,
    owner: CRMWeeklyPlanOwner,
    submission: Optional[CRMWeeklyPlanSubmission],
    *,
    period: Optional[CRMWeeklyPlanPeriod] = None,
    now: Optional[datetime] = None,
) -> None:
    period = period or session.get(CRMWeeklyPlanPeriod, owner.period_id)
    if submission is not None:
        owner.submission_id = submission.id
    if resolve_state(period, now) == PERIOD_STATUS_LOCKED:
        owner.state = OWNER_STATE_SUBMITTED if (submission and submission.status == SUBMISSION_STATUS_SUBMITTED) else OWNER_STATE_MISSING
    elif submission is None:
        owner.state = OWNER_STATE_PENDING
    elif submission.status == SUBMISSION_STATUS_SUBMITTED:
        owner.state = OWNER_STATE_SUBMITTED
    else:
        owner.state = OWNER_STATE_DRAFT
    session.add(owner)


def recompute_expected_count(
    session: Session, period: CRMWeeklyPlanPeriod, *, now: Optional[datetime] = None
) -> None:
    if resolve_state(period, now) == PERIOD_STATUS_LOCKED:
        return
    owners = session.exec(
        select(CRMWeeklyPlanOwner).where(CRMWeeklyPlanOwner.period_id == period.id)
    ).all()
    period.expected_count = sum(1 for o in owners if counts_as_expected(o))
    session.add(period)


def lock_period(session: Session, period: CRMWeeklyPlanPeriod, *, now: Optional[datetime] = None) -> None:
    """锁定周期：冻结前补齐并同步最终名单，再冻结 expected_count 与未提交状态。"""
    now = as_utc(now) or utcnow()
    if period.status == PERIOD_STATUS_LOCKED:
        return
    # 锁定事务前做最后一次名单同步（含停机错过 open 窗口时的空名单补建），随后即冻结
    ensure_owners(session, period, now=now, force_sync=True)
    owners = session.exec(
        select(CRMWeeklyPlanOwner).where(CRMWeeklyPlanOwner.period_id == period.id)
    ).all()
    expected = sum(1 for o in owners if counts_as_expected(o))
    for owner in owners:
        submission = None
        if owner.submission_id:
            submission = session.get(CRMWeeklyPlanSubmission, owner.submission_id)
        if submission is None:
            submission = session.exec(
                select(CRMWeeklyPlanSubmission).where(
                    CRMWeeklyPlanSubmission.period_id == period.id,
                    CRMWeeklyPlanSubmission.owner_id == owner.owner_id,
                )
            ).first()
        if submission and submission.status == SUBMISSION_STATUS_SUBMITTED:
            owner.state = OWNER_STATE_SUBMITTED
            submission.locked_at = submission.locked_at or now
            session.add(submission)
        else:
            owner.state = OWNER_STATE_MISSING
        session.add(owner)
    period.status = PERIOD_STATUS_LOCKED
    period.expected_count = expected
    session.add(period)
    session.commit()


# ---- 提交校验 / 保存 -----------------------------------------------------------

def _clean_text(value: Any) -> str:
    return str(value or "").strip()


_CORE_SEMANTIC_ROLES = frozenset({
    "payment_received", "payment_outstanding", "payment_overdue", "payment_unbilled",
    "plan_entity", "plan_account", "plan_opportunity",
    "plan_action", "plan_priority",
    "plan_milestone", "plan_milestone_note",
    "support_entity", "support_account", "support_opportunity",
    "difficulty", "needs_support", "needs_cross_team", "support_type", "urgency",
    "expect_date", "note",
})


def _normalize_crm_refs(
    session: Optional[Session],
    *,
    entity_type: Optional[str],
    entity_id: Optional[str],
    entity_name: Optional[str],
    account_id: Optional[str],
    account_name: Optional[str],
    opportunity_id: Optional[str],
    opportunity_name: Optional[str],
    field_prefix: str,
    fields: dict[str, str],
) -> dict[str, Optional[str]]:
    """客户 / 商机均可空；填写商机时必须同时选择客户，且商机须属于该客户。"""
    account_id = _clean_text(account_id) or None
    account_name = _clean_text(account_name) or None
    opportunity_id = _clean_text(opportunity_id) or None
    opportunity_name = _clean_text(opportunity_name) or None
    entity_type = entity_type or "none"
    entity_id = _clean_text(entity_id) or None
    entity_name = _clean_text(entity_name) or None
    if not account_id and entity_type == "account" and entity_id:
        account_id = entity_id
        account_name = account_name or entity_name
    if not opportunity_id and entity_type == "opportunity" and entity_id:
        opportunity_id = entity_id
        opportunity_name = opportunity_name or entity_name
    if opportunity_id and not account_id:
        fields[f"{field_prefix}.account_id"] = "填写商机时必须选择客户"
    if opportunity_id and account_id and session is not None:
        opp = session.exec(
            select(CRMOpportunity).where(CRMOpportunity.unique_id == opportunity_id)
        ).first()
        if opp is not None and opp.account_id and str(opp.account_id) != str(account_id):
            fields[f"{field_prefix}.opportunity_id"] = "所选商机不属于该客户"
        if opp is not None and not opportunity_name:
            opportunity_name = _clean_text(opp.opportunity_name) or None
        if opp is not None and not account_name:
            account_name = _clean_text(opp.account_name) or account_name
    if opportunity_id:
        resolved_type, resolved_id, resolved_name = "opportunity", opportunity_id, opportunity_name or entity_name
    elif account_id:
        resolved_type, resolved_id, resolved_name = "account", account_id, account_name or entity_name
    else:
        resolved_type, resolved_id, resolved_name = "none", None, entity_name
    return {
        "entity_type": resolved_type,
        "entity_id": resolved_id,
        "entity_name": resolved_name,
        "account_id": account_id,
        "account_name": account_name,
        "opportunity_id": opportunity_id,
        "opportunity_name": opportunity_name,
    }


def _role_field_map(schema: Any) -> Dict[str, dict]:
    out: Dict[str, dict] = {}
    if not isinstance(schema, Mapping):
        return out
    for module in schema.get("modules") or []:
        if not isinstance(module, Mapping):
            continue
        for spec in module.get("fields") or []:
            if not isinstance(spec, Mapping):
                continue
            role = str(spec.get("semantic_role") or "").strip()
            if role and role not in out:
                out[role] = dict(spec)
    return out


def option_values(field: Optional[Mapping[str, Any]]) -> Optional[list[str]]:
    """模板 select / multiselect 的可选值（options 为 [{value, label}]）；未配置返回 None。"""
    raw = field.get("options") if field else None
    if not isinstance(raw, list):
        return None
    return [str(opt["value"]) for opt in raw if isinstance(opt, Mapping) and opt.get("value") is not None]


def _validate_ext_value(field: Mapping[str, Any], value: Any) -> Optional[str]:
    """自定义字段类型 / 选项校验，返回错误信息或 None。"""
    ftype = str(field.get("type") or "").strip()
    options = option_values(field)
    if value is None or value == "":
        return None
    if ftype == "currency":
        try:
            Decimal(str(value))
        except (InvalidOperation, ValueError):
            return "金额格式不正确"
    elif ftype in ("text", "textarea"):
        if not isinstance(value, str):
            return "应为文本"
    elif ftype == "boolean":
        if not isinstance(value, bool):
            return "应为布尔值"
    elif ftype == "select":
        if options is not None and value not in options:
            return "选项不在允许范围内"
    elif ftype == "multiselect":
        if not isinstance(value, list):
            return "应为多选列表"
        if options is not None and any(item not in options for item in value):
            return "选项不在允许范围内"
    elif ftype == "date":
        try:
            date.fromisoformat(str(value))
        except ValueError:
            return "日期格式应为 YYYY-MM-DD"
    elif ftype == "crm_reference":
        if not isinstance(value, (str, dict)):
            return "实体引用格式不正确"
    return None


_PLAN_ROW_ROLES = frozenset({
    "plan_entity", "plan_account", "plan_opportunity", "plan_action",
    "plan_priority", "plan_milestone", "plan_milestone_note",
})
_SUPPORT_ROW_ROLES = frozenset({
    "support_entity", "support_account", "support_opportunity", "difficulty", "needs_support",
    "needs_cross_team", "support_type", "urgency", "expect_date", "note",
})
MODULE_SCOPE_SUBMISSION = "submission"
MODULE_SCOPE_PLAN = "plan"
MODULE_SCOPE_SUPPORT = "support"


def module_scope(module: Mapping[str, Any]) -> Optional[str]:
    """模块自定义字段的存放位置：非多行模块存提交级，计划 / 支持需求模块存到每一行；其他多行模块不支持。"""
    if not module.get("repeatable"):
        return MODULE_SCOPE_SUBMISSION
    roles = {
        str(spec.get("semantic_role") or "").strip()
        for spec in module.get("fields") or []
        if isinstance(spec, Mapping)
    }
    if roles & _PLAN_ROW_ROLES:
        return MODULE_SCOPE_PLAN
    if roles & _SUPPORT_ROW_ROLES:
        return MODULE_SCOPE_SUPPORT
    return None


def _validate_custom_fields(
    schema: Any,
    values_ext: Mapping[str, Any],
    *,
    strict: bool,
    scope: str = MODULE_SCOPE_SUBMISSION,
    prefix: str = "values_ext",
) -> Dict[str, str]:
    """按周期冻结的模板 schema 校验某一存放位置的自定义字段必填与类型（核心字段仍走结构化校验）。"""
    fields: Dict[str, str] = {}
    if not isinstance(schema, Mapping):
        return fields
    for module in schema.get("modules") or []:
        if not isinstance(module, Mapping) or module_scope(module) != scope:
            continue
        for spec in module.get("fields") or []:
            if not isinstance(spec, Mapping):
                continue
            role = str(spec.get("semantic_role") or "").strip()
            if role in _CORE_SEMANTIC_ROLES:
                continue
            key = str(spec.get("key") or "").strip()
            if not key:
                continue
            value = values_ext.get(key)
            missing = value is None or (isinstance(value, str) and not value.strip()) or value == []
            if missing:
                if strict and bool(spec.get("required")):
                    fields[f"{prefix}.{key}"] = "必填"
                continue
            err = _validate_ext_value(spec, value)
            if err:
                fields[f"{prefix}.{key}"] = err
    return fields


def _validate_payload(
    payload: SubmissionWriteIn,
    *,
    strict: bool,
    schema: Optional[Mapping[str, Any]] = None,
    session: Optional[Session] = None,
) -> Tuple[list[dict], list[dict]]:
    """校验表单；返回 (plan_items, support_requests) 清洗后的列表。

    必填 / 选项 / 自定义字段由周期冻结的模板 schema 驱动，核心字段与 schema 保持一致。
    """
    schema_doc = schema if isinstance(schema, Mapping) else DEFAULT_TEMPLATE_SCHEMA
    role_fields = _role_field_map(schema_doc)

    def _required(role: str, default: bool = True) -> bool:
        field = role_fields.get(role)
        if field is None:
            return default
        return bool(field.get("required", default))

    def _options(role: str) -> Optional[list]:
        return option_values(role_fields.get(role))

    fields: dict[str, str] = {}
    fields.update(_validate_custom_fields(schema_doc, payload.values_ext or {}, strict=strict))
    amounts = {
        "payment_unbilled": ("unbilled_amount", payload.unbilled_amount),
        "payment_overdue": ("overdue_amount", payload.overdue_amount),
        "payment_outstanding": ("outstanding_amount", payload.outstanding_amount),
        "payment_received": ("received_amount", payload.received_amount),
    }
    for role, (key, value) in amounts.items():
        if value is None:
            if strict and _required(role, True):
                fields[key] = "必填"
            continue
        if value < 0:
            fields[key] = "金额不能为负"

    plan_status = payload.plan_status or (PLAN_STATUS_PLANNED if strict else None)
    if strict:
        if plan_status not in (PLAN_STATUS_PLANNED, PLAN_STATUS_NO_COMMITMENT):
            fields["plan_status"] = "计划状态不正确"
        if plan_status == PLAN_STATUS_NO_COMMITMENT:
            if payload.plan_status_reason not in PLAN_STATUS_REASONS:
                fields["plan_status_reason"] = "选择无可承诺计划时必须选择原因分类"
            if any(_clean_text(i.action) for i in payload.plan_items):
                fields["plan_items"] = "无可承诺计划时不应填写计划事项"

    def _label(role: str, default: str) -> str:
        field = role_fields.get(role)
        if field is None:
            return default
        return str(field.get("label") or default)

    priority_options = _options("plan_priority") or ["high", "medium", "low"]
    action_required = _required("plan_action", True)
    action_label = _label("plan_action", "计划动作")

    plan_items: list[dict] = []
    if len(payload.plan_items) > 10:
        fields["plan_items"] = "最多 10 条计划事项"
    for idx, item in enumerate(payload.plan_items[:10]):
        refs = _normalize_crm_refs(
            session,
            entity_type=item.entity_type,
            entity_id=item.entity_id,
            entity_name=item.entity_name,
            account_id=item.account_id,
            account_name=item.account_name,
            opportunity_id=item.opportunity_id,
            opportunity_name=item.opportunity_name,
            field_prefix=f"plan_items[{idx}]",
            fields=fields,
        )
        action = _clean_text(item.action)
        if item.id and not _clean_text(item.id):
            fields[f"plan_items[{idx}].id"] = "id 格式不正确"
        if not action and not refs["account_id"] and not refs["opportunity_id"] and not refs["entity_name"]:
            continue  # 空白计划忽略
        if strict and action_required and not action:
            fields[f"plan_items[{idx}].action"] = f"{action_label}必填"
        if strict and plan_status == PLAN_STATUS_NO_COMMITMENT:
            continue
        priority = item.priority or "medium"
        if priority not in priority_options:
            fields[f"plan_items[{idx}].priority"] = "优先级不在允许范围内"
            priority = "medium"
        row_ext = dict(item.values_ext or {})
        fields.update(_validate_custom_fields(
            schema_doc, row_ext, strict=strict, scope=MODULE_SCOPE_PLAN,
            prefix=f"plan_items[{idx}].values_ext",
        ))
        plan_items.append({
            "id": _clean_text(item.id) or None,
            "seq": len(plan_items),
            **refs,
            "action": action or None,
            "priority": priority,
            "milestone_date": item.milestone_date,
            "milestone_text": _clean_text(item.milestone_text) or None,
            "values_ext": row_ext,
        })

    if strict:
        if plan_status == PLAN_STATUS_PLANNED and not plan_items:
            fields["plan_items"] = "至少填写 1 条有效计划，或选择本周暂无可承诺计划"

    support_type_options = _options("support_type")
    urgency_options = _options("urgency") or ["high", "medium", "low"]
    difficulty_required = _required("difficulty", True)
    support_requests: list[dict] = []
    if len(payload.support_requests) > 10:
        fields["support_requests"] = "最多 10 条支持需求"
    if strict and payload.no_support_needed and payload.support_requests:
        fields["no_support_needed"] = "勾选暂无困难/支持需求时不能提交支持需求条目"
    if strict and not payload.no_support_needed and not payload.support_requests:
        fields["support_requests"] = "请填写困难与支持需求，或勾选本周暂无困难或支持需求"
    for idx, req in enumerate(payload.support_requests[:10]):
        difficulty = _clean_text(req.difficulty_text)
        if strict and difficulty_required and not difficulty:
            fields[f"support_requests[{idx}].difficulty_text"] = "业务困难及缺口必填"
        refs = _normalize_crm_refs(
            session,
            entity_type=req.entity_type,
            entity_id=req.entity_id,
            entity_name=req.entity_name,
            account_id=req.account_id,
            account_name=req.account_name,
            opportunity_id=req.opportunity_id,
            opportunity_name=req.opportunity_name,
            field_prefix=f"support_requests[{idx}]",
            fields=fields,
        )
        types = list(req.support_types or [])
        if support_type_options is not None and any(t not in support_type_options for t in types):
            fields[f"support_requests[{idx}].support_types"] = "支持类型不在允许范围内"
        urgency = req.urgency or "medium"
        if urgency not in urgency_options:
            fields[f"support_requests[{idx}].urgency"] = "紧急程度不在允许范围内"
            urgency = "medium"
        needs_support = bool(req.needs_support)
        needs_cross_team = bool(req.needs_cross_team) if needs_support else False
        row_ext = dict(req.values_ext or {})
        fields.update(_validate_custom_fields(
            schema_doc, row_ext, strict=strict, scope=MODULE_SCOPE_SUPPORT,
            prefix=f"support_requests[{idx}].values_ext",
        ))
        support_requests.append({
            "id": _clean_text(req.id) or None,
            "seq": len(support_requests),
            **refs,
            "difficulty_text": difficulty or None,
            "needs_support": needs_support,
            "needs_cross_team": needs_cross_team,
            "support_types": types,
            "urgency": urgency,
            "expect_date": req.expect_date,
            "extra_note": _clean_text(req.extra_note) or None,
            "values_ext": row_ext,
        })

    if fields:
        raise _validation_error(fields)
    return plan_items, support_requests

def _apply_payload_to_submission(
    submission: CRMWeeklyPlanSubmission,
    payload: SubmissionWriteIn,
    plan_items: list[dict],
    support_requests: list[dict],
) -> None:
    submission.unbilled_amount = payload.unbilled_amount
    submission.overdue_amount = payload.overdue_amount
    submission.outstanding_amount = payload.outstanding_amount
    submission.received_amount = payload.received_amount
    submission.plan_status = payload.plan_status or (
        submission.plan_status or PLAN_STATUS_PLANNED
    )
    submission.plan_status_reason = payload.plan_status_reason
    submission.no_support_needed = bool(payload.no_support_needed)
    submission.values_ext_json = dict(payload.values_ext or {})


def _replace_plan_items(
    session: Session,
    submission: CRMWeeklyPlanSubmission,
    plan_items: list[dict],
) -> None:
    """按稳定 id 更新计划事项：有 id 原地更新，无 id 新增，缺席删除。"""
    existing = list(
        session.exec(
            select(CRMWeeklyPlanItem)
            .where(CRMWeeklyPlanItem.submission_id == submission.id)
            .order_by(CRMWeeklyPlanItem.seq)
        ).all()
    )
    by_id = {str(row.id): row for row in existing}
    touched: set[str] = set()
    for data in plan_items:
        raw_id = data.get("id")
        row: Optional[CRMWeeklyPlanItem] = None
        if raw_id:
            row = by_id.get(str(raw_id))
            if row is None:
                raise _validation_error({"plan_items": "计划事项 id 不存在或不属于当前提交"})
            touched.add(str(row.id))
        if row is None:
            row = CRMWeeklyPlanItem(submission_id=submission.id, seq=data["seq"])
        row.seq = data["seq"]
        row.entity_type = data["entity_type"]
        row.entity_id = data["entity_id"]
        row.entity_name = data["entity_name"]
        row.account_id = data.get("account_id")
        row.account_name = data.get("account_name")
        row.opportunity_id = data.get("opportunity_id")
        row.opportunity_name = data.get("opportunity_name")
        row.action = data["action"]
        row.priority = data["priority"]
        row.milestone_date = data["milestone_date"]
        row.milestone_text = data["milestone_text"]
        row.values_ext_json = data.get("values_ext") or None
        session.add(row)
    for row in existing:
        if str(row.id) not in touched:
            session.delete(row)


def _replace_support_requests(
    session: Session,
    submission: CRMWeeklyPlanSubmission,
    requests: list[dict],
) -> None:
    """按稳定 id 更新支持需求：有 id 原地更新，无 id 新增，缺席删除。"""
    existing = list(
        session.exec(
            select(CRMWeeklySupportRequest)
            .where(CRMWeeklySupportRequest.submission_id == submission.id)
            .order_by(CRMWeeklySupportRequest.seq)
        ).all()
    )
    by_id = {str(row.id): row for row in existing}
    touched: set[str] = set()
    for data in requests:
        raw_id = data.get("id")
        row: Optional[CRMWeeklySupportRequest] = None
        if raw_id:
            row = by_id.get(str(raw_id))
            if row is None:
                raise _validation_error({"support_requests": "支持需求 id 不存在或不属于当前提交"})
            touched.add(str(row.id))
        if row is None:
            row = CRMWeeklySupportRequest(
                submission_id=submission.id,
                period_key=submission.period_key,
                owner_id=submission.owner_id,
                seq=data["seq"],
            )
            session.add(row)
            session.flush()
            touched.add(str(row.id))
        row.seq = data["seq"]
        row.entity_type = data["entity_type"]
        row.entity_id = data["entity_id"]
        row.entity_name = data["entity_name"]
        row.account_id = data.get("account_id")
        row.account_name = data.get("account_name")
        row.opportunity_id = data.get("opportunity_id")
        row.opportunity_name = data.get("opportunity_name")
        row.difficulty_text = data["difficulty_text"]
        row.needs_support = data["needs_support"]
        row.needs_cross_team = bool(data.get("needs_cross_team"))
        row.support_types = data["support_types"]
        row.urgency = data["urgency"]
        row.expect_date = data["expect_date"]
        row.extra_note = data["extra_note"]
        row.values_ext_json = data.get("values_ext") or None
        row.status = SUPPORT_STATUS_PENDING if row.needs_support else SUPPORT_STATUS_NOT_REQUIRED
        session.add(row)
    for row in existing:
        if str(row.id) not in touched:
            session.delete(row)


def _snapshot_submission(
    session: Session,
    submission: CRMWeeklyPlanSubmission,
    now: datetime,
) -> dict:
    items = session.exec(
        select(CRMWeeklyPlanItem)
        .where(CRMWeeklyPlanItem.submission_id == submission.id)
        .order_by(CRMWeeklyPlanItem.seq)
    ).all()
    supports = session.exec(
        select(CRMWeeklySupportRequest)
        .where(CRMWeeklySupportRequest.submission_id == submission.id)
        .order_by(CRMWeeklySupportRequest.seq)
    ).all()
    return {
        "submission_id": str(submission.id),
        "owner_id": submission.owner_id,
        "owner_name": submission.owner_name,
        "period_key": submission.period_key,
        "version": submission.version,
        "unbilled_amount": fmt_money(submission.unbilled_amount),
        "overdue_amount": fmt_money(submission.overdue_amount),
        "outstanding_amount": fmt_money(submission.outstanding_amount),
        "received_amount": fmt_money(submission.received_amount),
        "plan_status": submission.plan_status,
        "plan_status_reason": submission.plan_status_reason,
        "no_support_needed": submission.no_support_needed,
        "values_ext": submission.values_ext_json or {},
        "plan_items": [
            {
                "id": str(i.id),
                "seq": i.seq,
                "entity_type": i.entity_type,
                "entity_id": i.entity_id,
                "entity_name": i.entity_name,
                "account_id": i.account_id,
                "account_name": i.account_name,
                "opportunity_id": i.opportunity_id,
                "opportunity_name": i.opportunity_name,
                "action": i.action,
                "priority": i.priority,
                "milestone_date": i.milestone_date.isoformat() if i.milestone_date else None,
                "milestone_text": i.milestone_text,
                "values_ext": i.values_ext_json or {},
            }
            for i in items
        ],
        "support_requests": [
            {
                "id": str(s.id),
                "seq": s.seq,
                "entity_type": s.entity_type,
                "entity_id": s.entity_id,
                "entity_name": s.entity_name,
                "account_id": s.account_id,
                "account_name": s.account_name,
                "opportunity_id": s.opportunity_id,
                "opportunity_name": s.opportunity_name,
                "difficulty_text": s.difficulty_text,
                "needs_support": s.needs_support,
                "needs_cross_team": s.needs_cross_team,
                "support_types": list(s.support_types or []),
                "urgency": s.urgency,
                "expect_date": s.expect_date.isoformat() if s.expect_date else None,
                "extra_note": s.extra_note,
                "values_ext": s.values_ext_json or {},
            }
            for s in supports
        ],
        "data_origin": submission.data_origin,
        "first_submit_at": iso(submission.first_submit_at),
        "submit_at": iso(now),
    }


def get_submission_for_owner(session: Session, period: CRMWeeklyPlanPeriod, owner_id: str) -> Optional[CRMWeeklyPlanSubmission]:
    return session.exec(
        select(CRMWeeklyPlanSubmission).where(
            CRMWeeklyPlanSubmission.period_id == period.id,
            CRMWeeklyPlanSubmission.owner_id == owner_id,
        )
    ).first()


def _schema_for_period(session: Session, period: CRMWeeklyPlanPeriod) -> Optional[Mapping[str, Any]]:
    tpl = template_for_version(session, period.template_version)
    if tpl is not None and isinstance(tpl.template_schema, Mapping):
        return tpl.template_schema
    return DEFAULT_TEMPLATE_SCHEMA


def _validate_child_ids(
    session: Session,
    submission: CRMWeeklyPlanSubmission,
    plan_items: list[dict],
    support_requests: list[dict],
) -> None:
    item_ids = {str(x["id"]) for x in plan_items if x.get("id")}
    if item_ids:
        existing_ids = {
            str(x)
            for x in session.exec(
                select(CRMWeeklyPlanItem.id).where(
                    CRMWeeklyPlanItem.submission_id == submission.id,
                    CRMWeeklyPlanItem.id.in_(list(item_ids)),
                )
            ).all()
        }
        if item_ids - existing_ids:
            raise _validation_error({"plan_items": "计划事项 id 不存在或不属于当前提交"})
    support_ids = {str(x["id"]) for x in support_requests if x.get("id")}
    if support_ids:
        existing_ids = {
            str(x)
            for x in session.exec(
                select(CRMWeeklySupportRequest.id).where(
                    CRMWeeklySupportRequest.submission_id == submission.id,
                    CRMWeeklySupportRequest.id.in_(list(support_ids)),
                )
            ).all()
        }
        if support_ids - existing_ids:
            raise _validation_error({"support_requests": "支持需求 id 不存在或不属于当前提交"})


def _atomic_update_submission(
    session: Session,
    submission: CRMWeeklyPlanSubmission,
    expected_version: int,
    values: Mapping[str, Any],
) -> CRMWeeklyPlanSubmission:
    """带 version 条件的原子更新，防止并发提交后写覆盖先写。"""
    stmt = (
        sa_update(CRMWeeklyPlanSubmission)
        .where(
            CRMWeeklyPlanSubmission.id == submission.id,
            CRMWeeklyPlanSubmission.version == expected_version,
        )
        .values(**dict(values), version=expected_version + 1)
    )
    result = session.execute(stmt)
    if int(getattr(result, "rowcount", 0) or 0) != 1:
        session.rollback()
        raise WeeklyPlanError(409, ERR_VERSION_CONFLICT, "内容已被更新，请刷新后重试")
    session.expire(submission)
    session.refresh(submission)
    return submission


def _payload_scalar_values(payload: SubmissionWriteIn, current: CRMWeeklyPlanSubmission) -> dict[str, Any]:
    return {
        "unbilled_amount": payload.unbilled_amount,
        "overdue_amount": payload.overdue_amount,
        "outstanding_amount": payload.outstanding_amount,
        "received_amount": payload.received_amount,
        "plan_status": payload.plan_status or current.plan_status or PLAN_STATUS_PLANNED,
        "plan_status_reason": payload.plan_status_reason,
        "no_support_needed": bool(payload.no_support_needed),
        "values_ext_json": dict(payload.values_ext or {}),
    }


def is_period_writable(
    session: Session, period: CRMWeeklyPlanPeriod, now: Optional[datetime] = None
) -> bool:
    """周期是否允许填写与提交：开放中，或为当前周期且尚未锁定。"""
    now = as_utc(now) or utcnow()
    state = resolve_state(period, now)
    if state == PERIOD_STATUS_LOCKED:
        return False
    if state == PERIOD_STATUS_OPEN:
        return True
    current_period = get_current_period(session, now)
    return period.period_key == current_period.period_key


def _ensure_period_writable(
    session: Session, period: CRMWeeklyPlanPeriod, now: datetime
) -> None:
    if resolve_state(period, now) == PERIOD_STATUS_LOCKED:
        raise WeeklyPlanError(409, ERR_PERIOD_LOCKED, "该周期已锁定")
    if not is_period_writable(session, period, now):
        raise WeeklyPlanError(409, ERR_PERIOD_NOT_OPEN, "该周期当前不可填写，仅当前周期可填写")


def create_draft(
    session: Session,
    viewer: Viewer,
    payload: SubmissionWriteIn,
    *,
    now: Optional[datetime] = None,
) -> TradeResult:
    ensure_feature_enabled()
    now = as_utc(now) or utcnow()
    period = get_period(session, payload.period_key) if payload.period_key else get_current_period(session, now)
    _ensure_period_writable(session, period, now)
    owner = resolve_or_join_owner(session, period, viewer, create=True, now=now)
    if owner is None:
        raise WeeklyPlanError(404, ERR_NOT_FOUND, "无法为当前用户建立本周期填写记录")
    existing = get_submission_for_owner(session, period, viewer.user_id)
    if existing is not None:
        return {"id": str(existing.id), "version": existing.version, "status": existing.status}
    plan_items, support_requests = _validate_payload(
        payload, strict=False, schema=_schema_for_period(session, period), session=session
    )
    template_version = period.template_version
    submission = CRMWeeklyPlanSubmission(
        period_id=period.id,
        period_key=period.period_key,
        owner_id=owner.owner_id,
        owner_name=owner.owner_name,
        dept_id=owner.dept_id,
        status=SUBMISSION_STATUS_DRAFT,
        version=1,
        template_version=template_version,
        plan_status=payload.plan_status or PLAN_STATUS_PLANNED,
    )
    _apply_payload_to_submission(submission, payload, plan_items, support_requests)
    session.add(submission)
    try:
        session.flush()
        _replace_plan_items(session, submission, plan_items)
        _replace_support_requests(session, submission, support_requests)
        sync_owner_state(session, owner, submission, period=period, now=now)
        submission.first_submit_at = None
        session.add(submission)
        session.commit()
    except IntegrityError:
        session.rollback()
        existing = get_submission_for_owner(session, period, viewer.user_id)
        if existing is not None:
            return {"id": str(existing.id), "version": existing.version, "status": existing.status}
        raise
    except WeeklyPlanError:
        session.rollback()
        raise
    return {"id": str(submission.id), "version": submission.version, "status": submission.status}


def _get_submission_for_write(
    session: Session, submission_id: str, viewer: Viewer
) -> tuple[CRMWeeklyPlanSubmission, CRMWeeklyPlanPeriod, CRMWeeklyPlanOwner]:
    try:
        sid = UUID(str(submission_id))
    except (ValueError, TypeError):
        raise WeeklyPlanError(404, ERR_NOT_FOUND, "提交不存在")
    submission = session.get(CRMWeeklyPlanSubmission, sid)
    if submission is None:
        raise WeeklyPlanError(404, ERR_NOT_FOUND, "提交不存在")
    if str(submission.owner_id) != str(viewer.user_id):
        raise WeeklyPlanError(403, ERR_FORBIDDEN, "只能修改自己的周计划")
    period = session.get(CRMWeeklyPlanPeriod, submission.period_id)
    owner = find_owner(session, period.period_key, submission.owner_id)
    if owner is None:
        raise WeeklyPlanError(404, ERR_NOT_FOUND, "应填人不存在")
    return submission, period, owner


def update_draft(
    session: Session,
    submission_id: str,
    viewer: Viewer,
    payload: SubmissionWriteIn,
    *,
    now: Optional[datetime] = None,
) -> TradeResult:
    ensure_feature_enabled()
    now = as_utc(now) or utcnow()
    submission, period, owner = _get_submission_for_write(session, submission_id, viewer)
    _ensure_period_writable(session, period, now)
    if submission.status != SUBMISSION_STATUS_DRAFT:
        raise WeeklyPlanError(409, ERR_ALREADY_SUBMITTED, "已提交后只能走更新提交")
    if payload.version is None:
        raise _validation_error({"version": "更新草稿必须提供 version"})
    if int(payload.version) != int(submission.version):
        raise WeeklyPlanError(409, ERR_VERSION_CONFLICT, "内容已被更新，请刷新后重试")
    plan_items, support_requests = _validate_payload(
        payload, strict=False, schema=_schema_for_period(session, period), session=session
    )
    _validate_child_ids(session, submission, plan_items, support_requests)
    expected_version = int(submission.version)
    try:
        _atomic_update_submission(
            session, submission, expected_version, _payload_scalar_values(payload, submission)
        )
        _replace_plan_items(session, submission, plan_items)
        _replace_support_requests(session, submission, support_requests)
        sync_owner_state(session, owner, submission, period=period, now=now)
        session.commit()
    except WeeklyPlanError:
        session.rollback()
        raise
    return {"id": str(submission.id), "version": submission.version, "status": submission.status}


TradeResult = dict[str, Any]


def submit_submission(
    session: Session,
    submission_id: str,
    viewer: Viewer,
    payload: Optional[SubmissionWriteIn] = None,
    *,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    ensure_feature_enabled()
    now = as_utc(now) or utcnow()
    submission, period, owner = _get_submission_for_write(session, submission_id, viewer)
    _ensure_period_writable(session, period, now)
    expected_version = int(submission.version)
    schema = _schema_for_period(session, period)
    plan_items: Optional[list[dict]] = None
    support_requests: Optional[list[dict]] = None
    scalar_values: dict[str, Any] = {}
    if payload is not None:
        if payload.version is not None and int(payload.version) != expected_version:
            raise WeeklyPlanError(409, ERR_VERSION_CONFLICT, "内容已被更新，请刷新后重试")
        plan_items, support_requests = _validate_payload(payload, strict=True, schema=schema, session=session)
        _validate_child_ids(session, submission, plan_items, support_requests)
        scalar_values = _payload_scalar_values(payload, submission)
    else:
        existing_items = session.exec(
            select(CRMWeeklyPlanItem)
            .where(CRMWeeklyPlanItem.submission_id == submission.id)
            .order_by(CRMWeeklyPlanItem.seq)
        ).all()
        existing_supports = session.exec(
            select(CRMWeeklySupportRequest)
            .where(CRMWeeklySupportRequest.submission_id == submission.id)
            .order_by(CRMWeeklySupportRequest.seq)
        ).all()
        from app.schemas.crm_weekly_plan import PlanItemIn, SupportRequestIn

        built = SubmissionWriteIn(
            version=submission.version,
            unbilled_amount=submission.unbilled_amount,
            overdue_amount=submission.overdue_amount,
            outstanding_amount=submission.outstanding_amount,
            received_amount=submission.received_amount,
            plan_status=submission.plan_status or PLAN_STATUS_PLANNED,
            plan_status_reason=submission.plan_status_reason,
            no_support_needed=submission.no_support_needed,
            values_ext=submission.values_ext_json or {},
            plan_items=[
                PlanItemIn(
                    id=str(i.id),
                    entity_type=i.entity_type or "none",
                    entity_id=i.entity_id,
                    entity_name=i.entity_name,
                    account_id=i.account_id,
                    account_name=i.account_name,
                    opportunity_id=i.opportunity_id,
                    opportunity_name=i.opportunity_name,
                    action=i.action,
                    priority=i.priority or "medium",
                    milestone_date=i.milestone_date,
                    milestone_text=i.milestone_text,
                    values_ext=i.values_ext_json or {},
                )
                for i in existing_items
            ],
            support_requests=[
                SupportRequestIn(
                    id=str(s.id),
                    entity_type=s.entity_type or "none",
                    entity_id=s.entity_id,
                    entity_name=s.entity_name,
                    account_id=s.account_id,
                    account_name=s.account_name,
                    opportunity_id=s.opportunity_id,
                    opportunity_name=s.opportunity_name,
                    difficulty_text=s.difficulty_text,
                    needs_support=s.needs_support,
                    needs_cross_team=bool(s.needs_cross_team),
                    support_types=list(s.support_types or []),
                    urgency=s.urgency or "medium",
                    expect_date=s.expect_date,
                    extra_note=s.extra_note,
                    values_ext=s.values_ext_json or {},
                )
                for s in existing_supports
            ],
        )
        _validated_items, support_requests = _validate_payload(built, strict=True, schema=schema, session=session)
        _validate_child_ids(session, submission, [], support_requests)

    update_values: dict[str, Any] = {
        **scalar_values,
        "status": SUBMISSION_STATUS_SUBMITTED,
        "data_origin": "sales_confirmed",
        "template_version": submission.template_version or period.template_version,
        "first_submit_at": submission.first_submit_at or now,
        "submit_at": now,
    }
    try:
        _atomic_update_submission(session, submission, expected_version, update_values)
        if payload is not None:
            assert plan_items is not None and support_requests is not None
            _replace_plan_items(session, submission, plan_items)
            _replace_support_requests(session, submission, support_requests)
        else:
            assert support_requests is not None
            _replace_support_requests(session, submission, support_requests)
        sync_owner_state(session, owner, submission, period=period, now=now)
        session.flush()

        snapshot = _snapshot_submission(session, submission, now)
        version_row = CRMWeeklyPlanSubmissionVersion(
            submission_id=submission.id,
            period_id=period.id,
            period_key=period.period_key,
            owner_id=submission.owner_id,
            version=submission.version,
            status=SUBMISSION_STATUS_SUBMITTED,
            data_origin=submission.data_origin,
            snapshot_json=snapshot,
        )
        session.add(version_row)
        session.commit()
    except WeeklyPlanError:
        session.rollback()
        raise

    if weekly_plan_ai_enabled():
        _enqueue_personal_ai(session, submission, period)
    return {
        "status": submission.status,
        "version": submission.version,
        "first_submit_at": iso(submission.first_submit_at),
        "submit_at": iso(submission.submit_at),
    }

def _enqueue_personal_ai(session: Session, submission: CRMWeeklyPlanSubmission, period: CRMWeeklyPlanPeriod) -> None:
    existing = session.exec(
        select(CRMWeeklyPlanAIAnalysis).where(
            CRMWeeklyPlanAIAnalysis.submission_id == submission.id,
            CRMWeeklyPlanAIAnalysis.submission_version == submission.version,
        )
    ).first()
    if existing is None:
        session.add(
            CRMWeeklyPlanAIAnalysis(
                submission_id=submission.id,
                submission_version=submission.version,
                period_key=submission.period_key,
                owner_id=submission.owner_id,
                status=AI_STATUS_PENDING,
            )
        )
        session.commit()
    try:
        from app.tasks.cron.weekly_plan import crm_weekly_plan_ai

        crm_weekly_plan_ai.delay(str(submission.id), submission.version)
    except Exception as exc:  # broker/import 失败由 tick 24h 内补跑
        logger.warning("weekly_plan ai enqueue failed submission=%s err=%s", submission.id, exc)


# ---- 版本 ---------------------------------------------------------------

def list_versions(
    session: Session,
    submission_id: str,
    viewer: Viewer,
) -> list[dict[str, Any]]:
    submission, period, owner = _get_submission_for_view(session, submission_id, viewer)
    rows = session.exec(
        select(CRMWeeklyPlanSubmissionVersion)
        .where(CRMWeeklyPlanSubmissionVersion.submission_id == submission.id)
        .order_by(CRMWeeklyPlanSubmissionVersion.version.desc())
    ).all()
    out = []
    for row in rows:
        snap = row.snapshot_json or {}
        out.append({
            "version": row.version,
            "status": row.status,
            "created_at": iso(row.created_at),
            "received_amount": snap.get("received_amount"),
            "unbilled_amount": snap.get("unbilled_amount"),
            "overdue_amount": snap.get("overdue_amount"),
            "outstanding_amount": snap.get("outstanding_amount"),
            "plan_status": snap.get("plan_status"),
            "plan_item_count": len(snap.get("plan_items") or []),
            "support_request_count": len(snap.get("support_requests") or []),
            "first_submit_at": snap.get("first_submit_at"),
            "submit_at": snap.get("submit_at"),
        })
    return out


# ---- 读取视图权限 -------------------------------------------------------------

def _get_submission_for_view(
    session: Session, submission_id: str, viewer: Viewer
) -> tuple[CRMWeeklyPlanSubmission, CRMWeeklyPlanPeriod, CRMWeeklyPlanOwner]:
    try:
        sid = UUID(str(submission_id))
    except (ValueError, TypeError):
        raise WeeklyPlanError(404, ERR_NOT_FOUND, "提交不存在")
    submission = session.get(CRMWeeklyPlanSubmission, sid)
    if submission is None:
        raise WeeklyPlanError(404, ERR_NOT_FOUND, "提交不存在")
    period = session.get(CRMWeeklyPlanPeriod, submission.period_id)
    owner = find_owner(session, period.period_key, submission.owner_id)
    if owner is None:
        raise WeeklyPlanError(404, ERR_NOT_FOUND, "应填人不存在")
    if not can_view_owner(viewer, owner):
        raise WeeklyPlanError(403, ERR_FORBIDDEN, "无权查看该成员计划")
    return submission, period, owner


def can_view_owner(viewer: Viewer, owner: CRMWeeklyPlanOwner) -> bool:
    if str(owner.owner_id) == str(viewer.user_id):
        return True
    if viewer.is_admin or viewer.is_company_wide:
        return True
    if viewer.is_leader and str(owner.dept_id) in viewer.leader_scope_dept_ids:
        return True
    return False


def can_view_full_ai(viewer: Viewer, owner: CRMWeeklyPlanOwner) -> bool:
    return str(owner.owner_id) == str(viewer.user_id)


def exclude_owner(
    session: Session,
    period_key: str,
    owner_id: str,
    reason: str,
    *,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    ensure_feature_enabled()
    period = get_period(session, period_key)
    owner = find_owner(session, period_key, owner_id)
    if owner is None:
        raise WeeklyPlanError(404, ERR_NOT_FOUND, "应填人不存在")
    if not _clean_text(reason):
        raise _validation_error({"reason": "排除原因必填"})
    now = as_utc(now) or utcnow()
    if resolve_state(period, now) == PERIOD_STATUS_LOCKED:
        raise WeeklyPlanError(409, ERR_PERIOD_LOCKED, "周期已锁定，应填名单已冻结")
    owner.excluded = True
    owner.excluded_reason = _clean_text(reason)
    owner.excluded_at = now
    session.add(owner)
    recompute_expected_count(session, period, now=now)
    session.commit()
    return {
        "owner_id": owner.owner_id,
        "excluded": True,
        "excluded_reason": owner.excluded_reason,
        "expected_count": period.expected_count,
    }


# ---- task log ----------------------------------------------------------------

def settle_exhausted_running_task(
    session: Session,
    existing: Optional[CRMWeeklyPlanTaskLog],
    *,
    max_attempts: int,
    now: Optional[datetime] = None,
) -> Optional[CRMWeeklyPlanTaskLog]:
    """最后一次尝试超时后及时落 expired；若已被其他 worker 接管则不覆盖。"""
    if existing is None or existing.status != TASK_STATUS_RUNNING:
        return None
    if int(existing.attempt) < int(max_attempts):
        return None
    now = as_utc(now) or utcnow()
    started = as_utc(existing.started_at)
    timeout_min = int(getattr(settings, "SALES_WEEKLY_PLAN_TASK_RUNNING_TIMEOUT_MINUTES", 15) or 15)
    if started is not None and (now - started) < timedelta(minutes=timeout_min):
        return None
    result = session.execute(
        sa_update(CRMWeeklyPlanTaskLog)
        .where(
            CRMWeeklyPlanTaskLog.id == existing.id,
            CRMWeeklyPlanTaskLog.status == TASK_STATUS_RUNNING,
            CRMWeeklyPlanTaskLog.attempt == existing.attempt,
        )
        .values(
            status="expired",
            error="expired: running timeout with attempts exhausted",
            finished_at=now,
        )
    )
    if int(getattr(result, "rowcount", 0) or 0) == 1:
        session.commit()
        session.refresh(existing)
        return existing
    session.rollback()
    return session.get(CRMWeeklyPlanTaskLog, existing.id)


def task_claim_action(
    existing: Optional[CRMWeeklyPlanTaskLog],
    *,
    max_attempts: int,
    now: Optional[datetime] = None,
    min_retry_interval: Optional[timedelta] = None,
) -> str:
    """按任务当前状态判断是否可运行；tick 预检与 worker 原子抢占共用此规则。"""
    now = as_utc(now) or utcnow()
    if existing is None:
        return "run"
    if existing.status == TASK_STATUS_SUCCESS:
        return "skipped"
    if existing.status == TASK_STATUS_RUNNING:
        timeout_min = int(getattr(settings, "SALES_WEEKLY_PLAN_TASK_RUNNING_TIMEOUT_MINUTES", 15) or 15)
        started = as_utc(existing.started_at)
        if started is not None and (now - started) < timedelta(minutes=timeout_min):
            return "skipped"
        if int(existing.attempt) >= int(max_attempts):
            return "skipped"
        # running 超时回收同样遵守最小重试间隔，取超时与重试间隔的较长者
        if min_retry_interval is not None and started is not None and (now - started) < min_retry_interval:
            return "skipped"
        return "run"
    if existing.status == TASK_STATUS_FAILED:
        if int(existing.attempt) >= int(max_attempts):
            return "skipped"
        if min_retry_interval is not None:
            finished = as_utc(existing.finished_at) or as_utc(existing.started_at)
            if finished is not None and (now - finished) < min_retry_interval:
                return "skipped"
        return "run"
    # 其他终态（如 expired / skipped）不再重跑
    return "skipped"


def can_dispatch_task(
    session: Session,
    *,
    idem_key: str,
    max_attempts: int = 1,
    now: Optional[datetime] = None,
    min_retry_interval: Optional[timedelta] = None,
) -> bool:
    """tick 派发前只读预检，避免等待中或已耗尽的任务持续进入队列。"""
    existing = session.exec(
        select(CRMWeeklyPlanTaskLog).where(CRMWeeklyPlanTaskLog.idem_key == idem_key)
    ).first()
    settled = settle_exhausted_running_task(
        session, existing, max_attempts=max_attempts, now=now,
    )
    if settled is not None:
        existing = settled
    return task_claim_action(
        existing,
        max_attempts=max_attempts,
        now=now,
        min_retry_interval=min_retry_interval,
    ) == "run"


def claim_task(
    session: Session,
    *,
    period_key: str,
    task_type: str,
    target_id: str,
    idem_key: str,
    max_attempts: int = 1,
    now: Optional[datetime] = None,
    min_retry_interval: Optional[timedelta] = None,
) -> tuple[Optional[CRMWeeklyPlanTaskLog], str]:
    """原子抢占任务；并发下只有一个 worker 能把同一 attempt 改为 running。"""
    now = as_utc(now) or utcnow()
    existing = session.exec(
        select(CRMWeeklyPlanTaskLog).where(CRMWeeklyPlanTaskLog.idem_key == idem_key)
    ).first()
    settled = settle_exhausted_running_task(
        session, existing, max_attempts=max_attempts, now=now,
    )
    if settled is not None:
        existing = settled
    if existing is not None:
        action = task_claim_action(
            existing,
            max_attempts=max_attempts,
            now=now,
            min_retry_interval=min_retry_interval,
        )
        if action != "run":
            return existing, "skipped"
        previous_status = existing.status
        result = session.execute(
            sa_update(CRMWeeklyPlanTaskLog)
            .where(
                CRMWeeklyPlanTaskLog.id == existing.id,
                CRMWeeklyPlanTaskLog.status == previous_status,
                CRMWeeklyPlanTaskLog.attempt == existing.attempt,
            )
            .values(
                attempt=int(existing.attempt) + 1,
                status=TASK_STATUS_RUNNING,
                started_at=now,
                error="reclaimed after running timeout" if previous_status == TASK_STATUS_RUNNING else None,
                finished_at=None,
            )
        )
        if int(getattr(result, "rowcount", 0) or 0) != 1:
            session.rollback()
            current = session.exec(
                select(CRMWeeklyPlanTaskLog).where(CRMWeeklyPlanTaskLog.idem_key == idem_key)
            ).first()
            return current, "skipped"
        session.commit()
        session.refresh(existing)
        return existing, "run"
    row = CRMWeeklyPlanTaskLog(
        period_key=period_key,
        task_type=task_type,
        target_id=str(target_id),
        idem_key=idem_key,
        status=TASK_STATUS_RUNNING,
        attempt=1,
        started_at=now,
    )
    session.add(row)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        existing = session.exec(
            select(CRMWeeklyPlanTaskLog).where(CRMWeeklyPlanTaskLog.idem_key == idem_key)
        ).first()
        return existing, "skipped"
    session.refresh(row)
    return row, "run"


def finish_task(
    session: Session,
    row: CRMWeeklyPlanTaskLog,
    *,
    status: str,
    error: Optional[str] = None,
    now: Optional[datetime] = None,
) -> bool:
    """仅当前 running attempt 可以完成任务，超时旧 worker 不得覆盖新尝试。"""
    expected_attempt = int(row.attempt)
    result = session.execute(
        sa_update(CRMWeeklyPlanTaskLog)
        .where(
            CRMWeeklyPlanTaskLog.id == row.id,
            CRMWeeklyPlanTaskLog.status == TASK_STATUS_RUNNING,
            CRMWeeklyPlanTaskLog.attempt == expected_attempt,
        )
        .values(
            status=status,
            error=(error or "")[:2000] or None,
            finished_at=as_utc(now) or utcnow(),
        )
    )
    if int(getattr(result, "rowcount", 0) or 0) != 1:
        session.rollback()
        logger.warning(
            "weekly_plan finish_task stale worker ignored task=%s attempt=%s status=%s",
            row.idem_key, expected_attempt, status,
        )
        return False
    session.commit()
    session.refresh(row)
    return True
