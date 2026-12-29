"""销售周计划与周度经营报告核心后端测试（SQLite 内存库）。"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import unquote
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine, select

from app.core.config import settings
from app.models.crm_accounts import CRMAccount
from app.models.crm_opportunities import CRMOpportunity
from app.models.crm_todo_item import CRMTodoItem
from app.models.crm_sales_visit_records import CRMSalesVisitRecord
from app.models.notification_delivery import NotificationDelivery
from app.models.crm_weekly_plan import (
    CRMWeeklyPlanAIAnalysis,
    CRMWeeklyPlanItem,
    CRMWeeklyPlanOwner,
    CRMWeeklyPlanPeriod,
    CRMWeeklyPlanReport,
    CRMWeeklyPlanSubmission,
    CRMWeeklyPlanSubmissionVersion,
    CRMWeeklyPlanTaskLog,
    CRMWeeklyPlanTemplate,
    CRMWeeklySupportRequest,
    CRMWeeklyPlanConfig,
    REPORT_TYPE_FORMAL,
    REPORT_TYPE_PREVIEW,
    SUPPORT_STATUS_PENDING,
)
from app.models import User
from app.models.department_mirror import DepartmentMirror
from app.models.user_department_relation import UserDepartmentRelation
from app.models.user_profile import UserProfile
from app.models.user_oauth_account import UserOAuthAccount
from app.schemas.crm_weekly_plan import (
    PlanItemIn,
    SubmissionWriteIn,
    SupportRequestIn,
)
from app.services import crm_weekly_plan_ai_service as ai_service
from app.services import crm_weekly_plan_card_service as card_service
from app.services import crm_weekly_plan_form_service as form_service
from app.services import crm_weekly_plan_notify_service as notify_service
from app.services import crm_weekly_plan_report_service as report_service
from app.services import crm_weekly_plan_service as core
from app.services.crm_weekly_plan_service import Viewer, WeeklyPlanError

# 2026-W51：周一 2026-12-14
EARLY_NOW = datetime(2026, 12, 17, 2, 0, tzinfo=timezone.utc)     # 周四 10:00 +08，未开窗
OPEN_NOW = datetime(2026, 12, 18, 2, 0, tzinfo=timezone.utc)      # 周五 10:00 +08
SUBMIT_NOW = datetime(2026, 12, 18, 3, 0, tzinfo=timezone.utc)
SAT_NOW = datetime(2026, 12, 19, 2, 0, tzinfo=timezone.utc)       # 周六 10:00 +08
SUN_PREVIEW_NOW = datetime(2026, 12, 20, 7, 0, tzinfo=timezone.utc)  # 周日 15:00 +08
LOCK_NOW = datetime(2026, 12, 20, 17, 0, tzinfo=timezone.utc)     # 周一 01:00 +08
PUSH_NOW = datetime(2026, 12, 21, 2, 0, tzinfo=timezone.utc)      # 周一 10:00 +08


def _uuid() -> str:
    return str(uuid4())


@pytest.fixture
def db(tmp_path, monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    models = [
        User,
        UserOAuthAccount,
        DepartmentMirror,
        UserProfile,
        UserDepartmentRelation,
        CRMAccount,
        CRMOpportunity,
        CRMTodoItem,
        CRMSalesVisitRecord,
        NotificationDelivery,
        CRMWeeklyPlanTemplate,
        CRMWeeklyPlanConfig,
        CRMWeeklyPlanPeriod,
        CRMWeeklyPlanOwner,
        CRMWeeklyPlanSubmission,
        CRMWeeklyPlanSubmissionVersion,
        CRMWeeklyPlanItem,
        CRMWeeklySupportRequest,
        CRMWeeklyPlanAIAnalysis,
        CRMWeeklyPlanReport,
        CRMWeeklyPlanTaskLog,
    ]
    for model in models:
        model.__table__.create(engine, checkfirst=True)

    monkeypatch.setattr(settings, "SALES_WEEKLY_PLAN_ENABLED", True)
    monkeypatch.setattr(settings, "SALES_WEEKLY_PLAN_AI_ENABLED", False)
    monkeypatch.setattr(settings, "SALES_WEEKLY_PLAN_MEMBER_SUMMARY_ENABLED", True)
    monkeypatch.setattr(settings, "SALES_WEEKLY_PLAN_AI_RETRY_WINDOW_HOURS", 24)
    monkeypatch.setattr(settings, "SALES_WEEKLY_PLAN_AI_MAX_RETRIES", 3)

    ids = {
        "sales_a": _uuid(),
        "sales_b": _uuid(),
        "leader_a": _uuid(),
        "leader_b": _uuid(),
        "admin": _uuid(),
        "cxo": _uuid(),
        "leader_a_2": _uuid(),
    }
    with Session(engine) as session:
        for dept_id, name, parent in (
            ("dept-a", "华东团队", None),
            ("dept-a1", "华东一组", "dept-a"),
            ("dept-b", "华南团队", None),
        ):
            session.add(DepartmentMirror(
                unique_id=dept_id, department_name=name, parent_id=parent,
                path=dept_id, is_active=True,
            ))
        profiles = [
            (ids["sales_a"], "crm-a", "销售A", "sales"),
            (ids["sales_b"], "crm-b", "销售B", "sales"),
            (ids["leader_a"], "crm-la", "负责人A", ""),
            (ids["leader_b"], "crm-lb", "负责人B", ""),
            (ids["admin"], "crm-admin", "运营管理员", "sys_admin"),
            (ids["cxo"], "crm-cxo", "CXO", "executive"),
            (ids["leader_a_2"], "crm-la2", "负责人A二", ""),
        ]
        for uid, crm_id, name, role in profiles:
            session.add(User(
                id=UUID(uid), email=f"{crm_id}@example.com", hashed_password="x",
                is_active=True, is_superuser=(role == "sys_admin"),
            ))
            session.add(UserProfile(
                user_id=uid, oauth_user_id=f"oauth-{crm_id}", name=name,
                crm_user_id=crm_id, role=role, is_active=True,
            ))
        relations = [
            # sales_a 主部门 dept-a，另挂 dept-b（兼管/矩阵，不重复生成 owner）
            ("crm-a", ids["sales_a"], "销售A", "dept-a", True, False),
            ("crm-a", ids["sales_a"], "销售A", "dept-b", False, False),
            ("crm-b", ids["sales_b"], "销售B", "dept-b", True, False),
            ("crm-la", ids["leader_a"], "负责人A", "dept-a", True, True),
            ("crm-lb", ids["leader_b"], "负责人B", "dept-b", True, True),
        ]
        for crm_id, uid, name, dept, primary, leader in relations:
            session.add(UserDepartmentRelation(
                crm_user_id=crm_id, user_id=uid, user_name=name,
                department_id=dept, is_primary=primary, is_leader=leader, is_active=True,
            ))
        # 商机与客户
        session.add(CRMAccount(id=1, unique_id="acc-1", customer_name="重点客户甲", owner_id="crm-a", is_deleted=0))
        session.add(CRMOpportunity(
            id=1,
            unique_id="opp-1", opportunity_name="商机甲", owner_id="crm-a",
            account_id="acc-1", account_name="重点客户甲",
            estimated_tcv_amount=Decimal("800000.00"), opportunity_stage="需求确认",
            expected_close_date=date(2026, 12, 15),
        ))
        # 修复 build_viewer / 权限服务可能用到的表数据
        session.commit()
        yield session, ids


def _viewer(ids, key, **kwargs) -> Viewer:
    names = {
        "sales_a": ("销售A", "crm-a", "dept-a"),
        "sales_b": ("销售B", "crm-b", "dept-b"),
        "leader_a": ("负责人A", "crm-la", "dept-a"),
        "leader_b": ("负责人B", "crm-lb", "dept-b"),
        "admin": ("运营管理员", "crm-admin", ""),
        "cxo": ("CXO", "crm-cxo", ""),
    }
    name, crm_id, dept = names[key]
    defaults = dict(
        user_id=ids[key], name=name, crm_user_id=crm_id, leader_dept_ids=[], leader_scope_dept_ids=set(),
        primary_dept_id=dept, primary_dept_name="",
    )
    if key == "leader_a":
        defaults.update(is_leader=True, leader_dept_ids=["dept-a"], leader_scope_dept_ids={"dept-a", "dept-a1"})
    if key == "leader_b":
        defaults.update(is_leader=True, leader_dept_ids=["dept-b"], leader_scope_dept_ids={"dept-b"})
    if key == "admin":
        defaults.update(is_admin=True, is_company_wide=True)
    if key == "cxo":
        defaults.update(is_company_wide=True, is_cxo=True)
    defaults.update(kwargs)
    return Viewer(**defaults)


def _payload(**kwargs) -> SubmissionWriteIn:
    base = dict(
        unbilled_amount=Decimal("200.00"),
        overdue_amount=Decimal("100.00"),
        outstanding_amount=Decimal("500.00"),
        received_amount=Decimal("1000.00"),
        plan_status="planned",
        no_support_needed=True,
        plan_items=[
            PlanItemIn(
                entity_type="opportunity", entity_id="opp-1", entity_name="商机甲",
                account_id="acc-1", account_name="重点客户甲",
                opportunity_id="opp-1", opportunity_name="商机甲",
                action="下周三前与客户确认方案范围并推进报价，拿到客户书面确认",
                priority="high", milestone_date=date(2026, 12, 23), milestone_text="方案确认",
            )
        ],
        support_requests=[],
    )
    base.update(kwargs)
    return SubmissionWriteIn(**base)


def _fake_delay(monkeypatch):
    from app.tasks.cron import weekly_plan

    monkeypatch.setattr(weekly_plan.crm_weekly_plan_ai, "delay", lambda *a, **k: None)


def _seed_open(db, monkeypatch):
    session, ids = db
    _fake_delay(monkeypatch)
    core.ensure_periods(session, OPEN_NOW)
    period = core.get_period(session, "2026-W51")
    core.ensure_owners(session, period, now=OPEN_NOW)
    return period


def _submit_user(session, viewer, monkeypatch, payload=None, now=SUBMIT_NOW):
    draft = core.create_draft(session, viewer, payload or _payload(), now=now)
    return core.submit_submission(session, draft["id"], viewer, payload, now=now)


# ---- 周期、模板与配置 ----------------------------------------------------------

def test_period_times_and_config_validation(db):
    session, _ = db
    cfg = core.get_or_create_config(session)
    week_start = date(2026, 12, 14)
    times = core.compute_period_times(cfg, week_start)
    assert times["open_at"] == datetime(2026, 12, 17, 16, 0, tzinfo=timezone.utc)
    assert times["remind_at"] == datetime(2026, 12, 19, 1, 0, tzinfo=timezone.utc)
    assert times["preview_report_at"] == datetime(2026, 12, 20, 6, 0, tzinfo=timezone.utc)
    assert times["preview_push_at"] == datetime(2026, 12, 20, 7, 0, tzinfo=timezone.utc)
    assert times["lock_at"] == datetime(2026, 12, 20, 16, 0, tzinfo=timezone.utc)
    assert times["report_at"] == datetime(2026, 12, 20, 16, 30, tzinfo=timezone.utc)
    assert times["report_push_at"] == datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc)
    core.validate_config(cfg, week_start)

    bad = core.get_or_create_config(session)
    bad.preview_push_weekday = 4  # 早于 preview_report（周日）
    bad.preview_push_time = "00:00"
    with pytest.raises(WeeklyPlanError) as exc:
        core.validate_config(bad, week_start)
    assert exc.value.code == "VALIDATION_FAILED"

    bad_open = core.CRMWeeklyPlanConfig(open_weekday=6)  # 周日晚于周六提醒
    with pytest.raises(WeeklyPlanError) as exc:
        core.validate_config(bad_open, week_start)
    assert exc.value.code == "VALIDATION_FAILED"


def test_ensure_periods_creates_template_config_and_two_periods(db):
    session, _ = db
    created = core.ensure_periods(session, OPEN_NOW)
    assert [p.period_key for p in created] == ["2026-W51", "2026-W52"]
    tpl = core.get_or_create_template(session)
    assert tpl.version == 1 and tpl.status == "active"
    p51 = core.get_period(session, "2026-W51")
    assert p51.plan_week_key == "2026-W52"
    assert p51.report_date == date(2026, 12, 20)
    assert p51.template_version == 1
    # 幂等
    assert core.ensure_periods(session, OPEN_NOW) == []


# ---- 应填名单、负责人本人与卡片区块 -----------------------------------

def test_owners_include_leaders_and_dedupe(db):
    session, ids = db
    core.ensure_periods(session, OPEN_NOW)
    period = core.get_period(session, "2026-W51")
    owners = core.ensure_owners(session, period, now=OPEN_NOW)
    by_owner = {o.owner_id: o for o in owners}
    # 4 个应填人：sales_a/sales_b/leader_a/leader_b；sales_a 不因第二部门重复
    assert set(by_owner) == {ids["sales_a"], ids["sales_b"], ids["leader_a"], ids["leader_b"]}
    assert by_owner[ids["sales_a"]].dept_id == "dept-a"
    assert by_owner[ids["leader_a"]].is_leader is True
    assert period.expected_count == 4


def test_card_block_states_and_form_url(db):
    session, ids = db
    core.ensure_periods(session, OPEN_NOW)
    period = core.get_period(session, "2026-W51")
    core.ensure_owners(session, period, now=OPEN_NOW)

    block = card_service.build_weekly_plan_card_block(session, user_id=ids["sales_a"], now=OPEN_NOW)
    assert block["status"] == "pending"
    assert block["url"].startswith("http") or "/v2/weekly-plan/2026-W51" in block["url"]
    assert "token=" not in block["url"]
    assert block["prompt"] == "填写下周计划"
    assert block["plan_week_key"] == "2026-W52"
    assert block["week_start"] == "2026-12-14" and block["week_end"] == "2026-12-20"
    assert block["plan_week_start"] == "2026-12-21" and block["plan_week_end"] == "2026-12-27"

    # 周日超 cutoff 未提交（本配置 lock_at == cutoff，直接进入锁定分支）
    locked_period = core.get_period(session, "2026-W51")
    core.lock_period(session, locked_period, now=LOCK_NOW)
    locked_block = card_service.build_weekly_plan_card_block(session, user_id=ids["sales_a"], now=LOCK_NOW)
    assert locked_block is None

    # 关闭开关返回空
    settings.SALES_WEEKLY_PLAN_ENABLED = False
    assert card_service.safe_weekly_plan_card_block(session, user_id=ids["sales_a"], now=OPEN_NOW) is None


# ---- 草稿 / 提交 / 锁定 / 版本 ------------------------------------------

def test_draft_submit_update_version_and_lock_flow(db, monkeypatch):
    session, ids = db
    period = _seed_open(db, monkeypatch)
    viewer = _viewer(ids, "sales_a")

    draft = core.create_draft(session, viewer, _payload(), now=SUBMIT_NOW)
    assert draft["status"] == "draft" and draft["version"] == 1
    # 幂等返回已有草稿
    draft_again = core.create_draft(session, viewer, _payload(received_amount=Decimal("1.00")), now=SUBMIT_NOW)
    assert draft_again["id"] == draft["id"] and draft_again["version"] == 1
    sub = session.get(CRMWeeklyPlanSubmission, __import__("uuid").UUID(draft["id"]))
    assert sub.received_amount == Decimal("1000.00")

    with pytest.raises(WeeklyPlanError) as exc:
        core.update_draft(session, draft["id"], viewer, _payload(version=99), now=SUBMIT_NOW)
    assert exc.value.code == "VERSION_CONFLICT"
    updated = core.update_draft(session, draft["id"], viewer, _payload(version=1, received_amount=Decimal("1234.56")), now=SUBMIT_NOW)
    assert updated["version"] == 2 and updated["status"] == "draft"

    # 提交校验失败（缺金额）
    bad = _payload(unbilled_amount=None)
    with pytest.raises(WeeklyPlanError) as exc:
        core.submit_submission(session, draft["id"], viewer, bad, now=SUBMIT_NOW)
    assert exc.value.code == "VALIDATION_FAILED"

    result = core.submit_submission(session, draft["id"], viewer, _payload(version=2, received_amount=Decimal("1000.00")), now=SUBMIT_NOW)
    assert result["status"] == "submitted" and result["version"] == 3
    first_submit = result["first_submit_at"]

    # 更新提交：first_submit_at 不变、submit_at 更新、新版本快照
    later = SUBMIT_NOW + timedelta(hours=2)
    result2 = core.submit_submission(session, draft["id"], viewer, _payload(version=3, received_amount=Decimal("1500.00")), now=later)
    assert result2["version"] == 4 and result2["first_submit_at"] == first_submit
    assert result2["submit_at"] != first_submit
    versions = core.list_versions(session, draft["id"], viewer)
    assert [v["version"] for v in versions] == [4, 3]
    assert versions[0]["received_amount"] == "1500.00"
    assert versions[1]["received_amount"] == "1000.00"

    # 已提交后 PUT 草稿被拒
    with pytest.raises(WeeklyPlanError) as exc:
        core.update_draft(session, draft["id"], viewer, _payload(version=4), now=later)
    assert exc.value.code == "ALREADY_SUBMITTED"

    # 锁定后全表单只读：不可提交、不可改草稿
    core.lock_period(session, period, now=LOCK_NOW)
    with pytest.raises(WeeklyPlanError) as exc:
        core.submit_submission(session, draft["id"], viewer, _payload(version=4), now=LOCK_NOW)
    assert exc.value.code == "PERIOD_LOCKED"
    with pytest.raises(WeeklyPlanError) as exc:
        core.update_draft(session, draft["id"], viewer, _payload(version=4), now=LOCK_NOW)
    assert exc.value.code in ("PERIOD_LOCKED", "ALREADY_SUBMITTED")


def test_early_draft_and_submit_allowed_for_current_period_before_open(db, monkeypatch):
    session, ids = db
    _fake_delay(monkeypatch)
    core.ensure_periods(session, EARLY_NOW)
    viewer = _viewer(ids, "sales_a")

    # 当前周期 scheduled 预告行：只出现当前周期，不混入下一周期
    mine = form_service.my_submissions(session, viewer, now=EARLY_NOW)
    assert [i["period_key"] for i in mine["items"]] == ["2026-W51"]
    early_item = mine["items"][0]
    assert early_item["state"] == "pending"
    assert early_item["period_state"] == "scheduled"
    assert early_item["editable"] is True
    assert early_item["open_at"] == "2026-12-17T16:00:00+00:00"
    assert early_item["data_cutoff_at"] == "2026-12-20T16:00:00+00:00"
    assert early_item["lock_at"] == "2026-12-20T16:00:00+00:00"
    assert early_item["week_start"] == "2026-12-14"
    assert early_item["week_end"] == "2026-12-20"
    assert early_item["plan_week_start"] == "2026-12-21"
    assert early_item["plan_week_end"] == "2026-12-27"

    ctx = form_service.current_period_context(session, viewer, now=EARLY_NOW)
    assert ctx["state"] == "scheduled" and ctx["period_state"] == "scheduled" and ctx["editable"] is True
    assert ctx["plan_week_key"] == "2026-W52"
    assert ctx["plan_week_start"] == "2026-12-21"
    assert ctx["plan_week_end"] == "2026-12-27"
    assert ctx["is_admin"] is False
    assert ctx["in_roster"] is True

    # 当前 scheduled 周期可进入表单，下一周期仍只读且不提前生成名单
    detail = form_service.submission_detail(session, viewer, period_key="2026-W51", now=EARLY_NOW)
    assert detail["editable"] is True and detail["state"] == "scheduled" and detail["period_state"] == "scheduled"
    assert detail["period"]["period_state"] == "scheduled"
    future_detail = form_service.submission_detail(session, viewer, period_key="2026-W52", now=EARLY_NOW)
    assert future_detail["editable"] is False and future_detail["period_state"] == "scheduled"
    assert future_detail["owner"] is None
    assert session.exec(
        select(CRMWeeklyPlanOwner).where(CRMWeeklyPlanOwner.period_key == "2026-W52")
    ).all() == []

    # 当前 scheduled 可保存/更新草稿，也可直接提交与更新提交；非当前 scheduled 不可写
    draft = core.create_draft(session, viewer, _payload(), now=EARLY_NOW)
    assert draft["status"] == "draft" and draft["version"] == 1
    updated = core.update_draft(
        session, draft["id"], viewer, _payload(version=1, received_amount=Decimal("1200.00")), now=EARLY_NOW
    )
    assert updated["status"] == "draft" and updated["version"] == 2
    draft_item = form_service.my_submissions(session, viewer, now=EARLY_NOW)["items"][0]
    assert draft_item["state"] == "draft" and draft_item["period_state"] == "scheduled"
    assert draft_item["editable"] is True

    submitted_early = core.submit_submission(
        session, draft["id"], viewer, _payload(version=2, received_amount=Decimal("1200.00")), now=EARLY_NOW
    )
    assert submitted_early["status"] == "submitted" and submitted_early["version"] == 3
    submitted_item = form_service.my_submissions(session, viewer, now=EARLY_NOW)["items"][0]
    assert submitted_item["state"] == "submitted" and submitted_item["period_state"] == "scheduled"
    assert submitted_item["editable"] is True

    with pytest.raises(WeeklyPlanError) as exc:
        core.create_draft(session, viewer, _payload(period_key="2026-W52"), now=EARLY_NOW)
    assert exc.value.code == "PERIOD_NOT_OPEN"

    # 开窗后仍可继续更新提交（回款变动后覆盖原版本）
    resubmitted = core.submit_submission(
        session, draft["id"], viewer, _payload(version=3, received_amount=Decimal("1800.00")), now=OPEN_NOW
    )
    assert resubmitted["status"] == "submitted" and resubmitted["version"] == 4


def test_scheduled_window_list_ensures_roster(db, monkeypatch):
    """当前 scheduled 周期已允许填写/提交，管理员列表等读取路径也要能看到应填名单。"""
    session, ids = db
    _fake_delay(monkeypatch)
    core.ensure_periods(session, EARLY_NOW)
    period = core.get_period(session, "2026-W51")
    assert session.exec(
        select(CRMWeeklyPlanOwner).where(CRMWeeklyPlanOwner.period_id == period.id)
    ).all() == []

    res = form_service.list_submissions(session, _viewer(ids, "admin"), now=EARLY_NOW)
    assert res["total"] == 4
    assert period.expected_count == 4


def test_ensure_owners_backfills_empty_roster_when_already_locked(db, monkeypatch):
    """服务错过 open 窗口后首次访问已锁定周期，也要补建已冻结名单而不是返回 0 人。"""
    session, ids = db
    _fake_delay(monkeypatch)
    core.ensure_periods(session, EARLY_NOW)
    period = core.get_period(session, "2026-W51")
    assert session.exec(
        select(CRMWeeklyPlanOwner).where(CRMWeeklyPlanOwner.period_id == period.id)
    ).all() == []

    owners = core.ensure_owners(session, period, now=LOCK_NOW)
    assert len(owners) == 4
    assert all(o.state == "missing" for o in owners)
    assert period.expected_count == 4


def test_ensure_owners_incremental_sync_before_lock_and_frozen_after_lock(db, monkeypatch):
    session, ids = db
    _fake_delay(monkeypatch)
    core.ensure_periods(session, EARLY_NOW)
    period = core.get_period(session, "2026-W51")
    core.ensure_owners(session, period, now=EARLY_NOW)
    assert period.expected_count == 4

    # 1. 锁定前新增成员、调岗/负责人变更、未进名单先填后补齐组架关系
    new_user_id = _uuid()
    session.add(User(id=UUID(new_user_id), email="early-new@example.com", hashed_password="x", is_active=True))
    session.add(UserDepartmentRelation(
        crm_user_id="crm-early-new", user_id=new_user_id, user_name="提前填写后新增",
        department_id="dept-a", is_primary=True, is_leader=False, is_active=True,
    ))
    # sales_a 调到 dept-b 且晋升为负责人
    rel_sales_a = session.exec(
        select(UserDepartmentRelation).where(UserDepartmentRelation.user_id == ids["sales_a"])
    ).first()
    rel_sales_a.department_id = "dept-b"
    rel_sales_a.is_leader = True
    session.add(rel_sales_a)
    # 原名单外新人先存草稿，随后补录组架关系应转正为 in_roster=True
    late_org_id = _uuid()
    session.add(User(id=UUID(late_org_id), email="late-org@example.com", hashed_password="x", is_active=True))
    session.commit()
    late_viewer = Viewer(user_id=late_org_id, name="晚补组架新人", crm_user_id="crm-late-org", primary_dept_id="dept-a")
    core.create_draft(session, late_viewer, _payload(), now=EARLY_NOW)
    assert core.find_owner(session, "2026-W51", late_org_id).in_roster is False
    session.add(UserDepartmentRelation(
        crm_user_id="crm-late-org", user_id=late_org_id, user_name="晚补组架新人",
        department_id="dept-a", is_primary=True, is_leader=False, is_active=True,
    ))
    session.commit()

    owners = core.ensure_owners(session, period, now=OPEN_NOW)
    by_id = {o.owner_id: o for o in owners}
    assert new_user_id in by_id
    assert by_id[ids["sales_a"]].dept_id == "dept-b"
    assert by_id[ids["sales_a"]].dept_name == "华南团队"
    assert by_id[ids["sales_a"]].is_leader is True
    assert by_id[late_org_id].in_roster is True
    assert period.expected_count == 6

    # 2. 锁定前离职（is_active=False）：未提交者移出名单，已提交者降为名单外保留内容
    rel_new = session.exec(
        select(UserDepartmentRelation).where(UserDepartmentRelation.user_id == new_user_id)
    ).first()
    rel_new.is_active = False
    session.add(rel_new)
    rel_late = session.exec(
        select(UserDepartmentRelation).where(UserDepartmentRelation.user_id == late_org_id)
    ).first()
    rel_late.is_active = False
    session.add(rel_late)
    session.commit()

    owners = core.ensure_owners(session, period, now=OPEN_NOW)
    by_id = {o.owner_id: o for o in owners}
    assert new_user_id not in by_id
    assert late_org_id in by_id and by_id[late_org_id].in_roster is False
    assert period.expected_count == 4

    # 3. excluded 成员在 current_period_context 中 in_roster 为 False，且 DB expected_count 同步递减
    core.exclude_owner(session, "2026-W51", ids["sales_b"], "病假", now=OPEN_NOW)
    assert session.get(CRMWeeklyPlanPeriod, period.id).expected_count == 3
    ctx_b = form_service.current_period_context(session, _viewer(ids, "sales_b"), now=OPEN_NOW)
    assert ctx_b["in_roster"] is False
    assert ctx_b["expected_count"] == 3

    # 3b. 草稿保存时 DB owner.state 应使用传入 now 写为 draft（不误用真实时钟写为 missing）
    core.create_draft(session, _viewer(ids, "sales_a"), _payload(), now=EARLY_NOW)
    assert core.find_owner(session, "2026-W51", ids["sales_a"]).state == "draft"

    # 4. 锁定后彻底冻结，不再同步组架变更
    core.lock_period(session, period, now=LOCK_NOW)
    rel_sales_a.department_id = "dept-a"
    session.add(rel_sales_a)
    session.commit()
    core.ensure_owners(session, period, now=LOCK_NOW)
    assert core.find_owner(session, "2026-W51", ids["sales_a"]).dept_id == "dept-b"


def test_lock_period_and_read_path_backfill_empty_locked_roster(db, monkeypatch):
    """停机错过 open 窗口时，直接 lock_period 或读接口访问已锁定周期都要补建名单，不锁成 0 人。"""
    session, ids = db
    _fake_delay(monkeypatch)
    core.ensure_periods(session, EARLY_NOW)
    period = core.get_period(session, "2026-W51")
    assert session.exec(
        select(CRMWeeklyPlanOwner).where(CRMWeeklyPlanOwner.period_id == period.id)
    ).all() == []

    # 读接口访问已锁定空名单周期会触发补建
    listed = form_service.list_submissions(session, _viewer(ids, "admin"), period_key="2026-W51", now=LOCK_NOW)
    assert listed["total"] == 4
    assert all(i["state"] == "missing" for i in listed["items"])

    # 清空后直接调用 lock_period（未先跑 open task）也要补建并冻结非零 expected_count
    for row in session.exec(select(CRMWeeklyPlanOwner).where(CRMWeeklyPlanOwner.period_id == period.id)).all():
        session.delete(row)
    period.expected_count = 0
    session.add(period)
    session.commit()

    core.lock_period(session, period, now=LOCK_NOW)
    assert period.status == "locked"
    assert period.expected_count == 4
    owners = session.exec(select(CRMWeeklyPlanOwner).where(CRMWeeklyPlanOwner.period_id == period.id)).all()
    assert len(owners) == 4 and all(o.state == "missing" for o in owners)


def test_owner_sync_throttle_rebinds_new_account_and_skips_admin_full_scan(db, monkeypatch):
    """15s 节流期内：占位新开通账号在 /periods/current 立即换绑；名单外管理员不再反复全量扫组织架构。"""
    session, ids = db
    _fake_delay(monkeypatch)
    core.ensure_periods(session, OPEN_NOW)

    # 提前放一个未开通账号的占位成员
    session.add(UserDepartmentRelation(
        crm_user_id="crm-later-ttl", user_id=None, user_name="节流内开通",
        department_id="dept-a", is_primary=True, is_leader=False, is_active=True,
    ))
    session.commit()

    # 用户 A 访问触发同步并写入 15s 节流标记
    form_service.current_period_context(session, _viewer(ids, "sales_a"), now=OPEN_NOW)
    assert core.find_owner(session, "2026-W51", "crm-later-ttl") is not None

    # 立刻给占位成员开通账号并在节流窗口内访问 /periods/current，应立即换绑且 in_roster=True
    later_uid = _uuid()
    session.add(User(id=UUID(later_uid), email="later-ttl@example.com", hashed_password="x", is_active=True))
    session.commit()
    later_viewer = Viewer(user_id=later_uid, name="节流内开通", crm_user_id="crm-later-ttl", primary_dept_id="dept-a")
    ctx = form_service.current_period_context(session, later_viewer, now=OPEN_NOW)
    assert ctx["in_roster"] is True
    assert core.find_owner(session, "2026-W51", later_uid) is not None

    # 名单外管理员在节流窗口内反复调 my_submissions / submission_detail 不应触发全量 ensure_owners
    calls = {"n": 0}
    orig_ensure = core.ensure_owners

    def tracked_ensure(*args, **kwargs):
        calls["n"] += 1
        return orig_ensure(*args, **kwargs)

    monkeypatch.setattr(core, "ensure_owners", tracked_ensure)
    monkeypatch.setattr(form_service, "ensure_owners", tracked_ensure)
    admin = _viewer(ids, "admin")
    form_service.my_submissions(session, admin, now=OPEN_NOW)
    form_service.submission_detail(session, admin, period_key="2026-W51", now=OPEN_NOW)
    form_service.current_period_context(session, admin, now=OPEN_NOW)
    assert calls["n"] == 0


def test_ensure_owners_skips_stale_cleanup_when_org_table_empty(db, monkeypatch):
    """上游组织表瞬时全空时，ensure_owners 不得误删整期现有应填名单。"""
    session, ids = db
    _fake_delay(monkeypatch)
    core.ensure_periods(session, OPEN_NOW)
    period = core.get_period(session, "2026-W51")
    core.ensure_owners(session, period, now=OPEN_NOW)
    assert period.expected_count == 4

    for rel in session.exec(select(UserDepartmentRelation)).all():
        rel.is_active = False
        session.add(rel)
    session.commit()

    owners = core.ensure_owners(session, period, now=OPEN_NOW)
    assert len(owners) == 4
    assert period.expected_count == 4


def test_current_period_context_reflects_immediate_sync_inside_throttle(db, monkeypatch):
    """15s 节流窗口内新成员在 resolve_or_join_owner 触发即时同步后，current_period_context 应返回最新 expected_count。"""
    session, ids = db
    _fake_delay(monkeypatch)
    core.ensure_periods(session, OPEN_NOW)

    # 先由已有成员触发同步并写入 15s 节流标记
    ctx_a = form_service.current_period_context(session, _viewer(ids, "sales_a"), now=OPEN_NOW)
    assert ctx_a["expected_count"] == 4

    # 节流期内新增有效组织成员，并立刻调 current_period_context
    new_uid = _uuid()
    session.add(User(id=UUID(new_uid), email="fresh-ttl@example.com", hashed_password="x", is_active=True))
    session.add(UserDepartmentRelation(
        crm_user_id="crm-fresh-ttl", user_id=new_uid, user_name="节流内新人",
        department_id="dept-a", is_primary=True, is_leader=False, is_active=True,
    ))
    session.commit()
    new_viewer = Viewer(user_id=new_uid, name="节流内新人", crm_user_id="crm-fresh-ttl", primary_dept_id="dept-a")
    ctx_new = form_service.current_period_context(session, new_viewer, now=OPEN_NOW)
    assert ctx_new["in_roster"] is True
    assert ctx_new["expected_count"] == 5


def test_already_frozen_empty_historical_period_is_not_mutated_by_reads(db, monkeypatch):
    """已正式落库冻结的历史空周期（status=locked, owners=[]）不得被读接口用当前组织架构回填污染。"""
    session, ids = db
    _fake_delay(monkeypatch)
    core.ensure_periods(session, EARLY_NOW)
    period = core.get_period(session, "2026-W51")
    period.status = "locked"
    period.expected_count = 0
    session.add(period)
    session.commit()

    form_service.my_submissions(session, _viewer(ids, "sales_a"), now=LOCK_NOW)
    listed = form_service.list_submissions(session, _viewer(ids, "admin"), period_key="2026-W51", now=LOCK_NOW)
    assert listed["total"] == 0
    assert core.ensure_owners(session, period, now=LOCK_NOW) == []
    assert session.exec(
        select(CRMWeeklyPlanOwner).where(CRMWeeklyPlanOwner.period_id == period.id)
    ).all() == []
    assert session.get(CRMWeeklyPlanPeriod, period.id).expected_count == 0


def test_ensure_owners_skips_stale_cleanup_on_abnormal_partial_truncation(db, monkeypatch):
    """在名单人数 >= 10 且单次失效占比 >= 50% 时视为上游组织表异常截断，跳过批量删除。"""
    session, ids = db
    _fake_delay(monkeypatch)
    core.ensure_periods(session, OPEN_NOW)
    period = core.get_period(session, "2026-W51")

    extra_rels = []
    for idx in range(6):
        uid = _uuid()
        session.add(User(id=UUID(uid), email=f"bulk-{idx}@example.com", hashed_password="x", is_active=True))
        rel = UserDepartmentRelation(
            crm_user_id=f"crm-bulk-{idx}", user_id=uid, user_name=f"批量成员{idx}",
            department_id="dept-a", is_primary=True, is_leader=False, is_active=True,
        )
        session.add(rel)
        extra_rels.append(rel)
    session.commit()

    owners = core.ensure_owners(session, period, now=OPEN_NOW)
    assert len(owners) == 10 and period.expected_count == 10

    # 模拟上游部分截断：6/10（60%）突然失效，但仍剩 4 条有效关系
    for rel in extra_rels:
        rel.is_active = False
        session.add(rel)
    session.commit()

    owners_after = core.ensure_owners(session, period, now=OPEN_NOW)
    assert len(owners_after) == 10
    assert period.expected_count == 10


def test_form_validation_rules(db, monkeypatch):
    session, ids = db
    _seed_open(db, monkeypatch)
    viewer = _viewer(ids, "sales_a")

    # 11 条计划超限
    items = [
        PlanItemIn(entity_type="account", entity_id="acc-1", entity_name="客户甲",
                   action="动作动作动作动作动作动作动作动作")
        for _ in range(11)
    ]
    with pytest.raises(WeeklyPlanError) as exc:
        core.create_draft(session, viewer, _payload(plan_items=items), now=SUBMIT_NOW)
    assert exc.value.code == "VALIDATION_FAILED"

    # 暂无支持需求与条目互斥（提交时严格校验）
    conflict_payload = _payload(
        no_support_needed=True,
        support_requests=[SupportRequestIn(difficulty_text="缺资源")],
    )
    conflict_draft = core.create_draft(session, viewer, conflict_payload, now=SUBMIT_NOW)
    with pytest.raises(WeeklyPlanError) as exc:
        core.submit_submission(session, conflict_draft["id"], viewer, conflict_payload, now=SUBMIT_NOW)
    assert exc.value.code == "VALIDATION_FAILED"
    assert "no_support_needed" in (exc.value.fields or {})

    # no_commitment 缺原因（用 sales_b，避免与 sales_a 已有草稿冲突）
    viewer_b = _viewer(ids, "sales_b")
    nc_payload = SubmissionWriteIn(
        unbilled_amount=Decimal("0"), overdue_amount=Decimal("0"),
        outstanding_amount=Decimal("0"), received_amount=Decimal("0"),
        plan_status="no_commitment", no_support_needed=True, plan_items=[],
    )
    draft_b = core.create_draft(session, viewer_b, nc_payload, now=SUBMIT_NOW)
    with pytest.raises(WeeklyPlanError) as exc:
        core.submit_submission(session, draft_b["id"], viewer_b, None, now=SUBMIT_NOW)
    assert "plan_status_reason" in (exc.value.fields or {})

    # 金额为负被拦截
    with pytest.raises(WeeklyPlanError) as exc:
        core.submit_submission(
            session, draft_b["id"], viewer_b, _payload(received_amount=Decimal("-1.00")), now=SUBMIT_NOW
        )
    assert "received_amount" in (exc.value.fields or {})

    # 金额间不做业务大小校验：逾期 > 未回款照常提交
    ok_payload = _payload(overdue_amount=Decimal("900.00"), outstanding_amount=Decimal("500.00"))
    res = core.submit_submission(session, draft_b["id"], viewer_b, ok_payload, now=SUBMIT_NOW)
    assert res["status"] == "submitted"
    assert "warnings" not in res

    # planned 无有效计划（再用已有草稿的 sales_a 更新草稿 -> 空计划）
    with pytest.raises(WeeklyPlanError) as exc:
        core.submit_submission(session, conflict_draft["id"], viewer, _payload(plan_items=[]), now=SUBMIT_NOW)
    assert "plan_items" in (exc.value.fields or {})


# ---- 权限与运营只读 -----------------------------------------------------------

def test_permissions_detail_list_and_admin_readonly(db, monkeypatch):
    session, ids = db
    _seed_open(db, monkeypatch)
    _submit_user(session, _viewer(ids, "sales_a"), monkeypatch)
    _submit_user(session, _viewer(ids, "sales_b"), monkeypatch)
    draft_leader = core.create_draft(session, _viewer(ids, "leader_a"), _payload(), now=SUBMIT_NOW)

    # 销售不可用列表
    with pytest.raises(WeeklyPlanError) as exc:
        form_service.list_submissions(session, _viewer(ids, "sales_a"))
    assert exc.value.status_code == 403

    leader_a = _viewer(ids, "leader_a")
    leader_list = form_service.list_submissions(session, leader_a, now=SUBMIT_NOW)
    assert {r["owner_id"] for r in leader_list["items"]} == {ids["sales_a"], ids["leader_a"]}

    admin_list = form_service.list_submissions(session, _viewer(ids, "admin"), now=SUBMIT_NOW)
    assert {r["owner_id"] for r in admin_list["items"]} == {
        ids["sales_a"], ids["sales_b"], ids["leader_a"], ids["leader_b"]
    }
    assert all("ai_analysis" not in row for row in admin_list["items"])

    # 他人详情不返回个人 AI；本人返回
    detail_self = form_service.submission_detail(
        session, _viewer(ids, "sales_a"), period_key="2026-W51", now=SUBMIT_NOW
    )
    detail_leader_view = form_service.submission_detail(
        session, _viewer(ids, "leader_a"), period_key="2026-W51", owner_id=ids["sales_a"], now=SUBMIT_NOW
    )
    assert detail_leader_view["is_self"] is False
    assert detail_leader_view["ai_analysis"] is None
    assert detail_self["is_self"] is True
    admin_detail = form_service.submission_detail(
        session, _viewer(ids, "admin"), period_key="2026-W51", owner_id=ids["sales_a"], now=SUBMIT_NOW
    )
    assert admin_detail["ai_analysis"] is None

    # leader_b 不能看 dept-a 成员
    with pytest.raises(WeeklyPlanError) as exc:
        form_service.submission_detail(
            session, _viewer(ids, "leader_b"), period_key="2026-W51", owner_id=ids["sales_a"], now=SUBMIT_NOW
        )
    assert exc.value.status_code == 403

    # 运营/管理员不可写（草稿更新需本人）
    with pytest.raises(WeeklyPlanError) as exc:
        core.update_draft(session, draft_leader["id"], _viewer(ids, "admin"), _payload(version=1), now=SUBMIT_NOW)
    assert exc.value.status_code == 403

    missing = form_service.missing_owners(session, leader_a, "2026-W51", now=SUBMIT_NOW)
    assert {r["owner_id"] for r in missing["items"]} == {ids["leader_a"]}


def test_submit_skips_ai_when_ai_disabled(db, monkeypatch):
    session, ids = db
    _seed_open(db, monkeypatch)
    _submit_user(session, _viewer(ids, "sales_a"), monkeypatch)
    sub = session.exec(select(CRMWeeklyPlanSubmission).where(
        CRMWeeklyPlanSubmission.owner_id == ids["sales_a"],
        CRMWeeklyPlanSubmission.period_key == "2026-W51",
    )).first()
    rows = list(session.exec(select(CRMWeeklyPlanAIAnalysis).where(
        CRMWeeklyPlanAIAnalysis.submission_id == sub.id
    )).all())
    assert rows == []
    detail = form_service.submission_detail(
        session, _viewer(ids, "sales_a"), period_key="2026-W51", now=SUBMIT_NOW
    )
    assert detail["ai_analysis"] is None
    assert detail["submission"]["status"] == "submitted"


def test_leader_report_member_summary_and_fallback(db, monkeypatch):
    session, ids = db
    period = _seed_open(db, monkeypatch)
    from app.utils import ark_llm

    monkeypatch.setattr(
        ark_llm, "call_ark_llm",
        lambda prompt, **k: json.dumps({"summary": "下周推进方案确认，并请求产品支持。"}, ensure_ascii=False),
    )
    _submit_user(session, _viewer(ids, "sales_a"), monkeypatch, _payload(
        no_support_needed=False,
        support_requests=[SupportRequestIn(
            account_id="acc-1", account_name="重点客户甲",
            opportunity_id="opp-1", opportunity_name="商机甲",
            difficulty_text="需要产品侧支持方案评审", needs_support=True,
            support_types=["product"], urgency="high",
        )],
    ))
    _submit_user(session, _viewer(ids, "leader_a"), monkeypatch)
    preview = report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-a", scope_name="华东团队",
        report_type=REPORT_TYPE_PREVIEW, now=SUN_PREVIEW_NOW,
    )
    summaries = preview["report"]["member_ai_json"]
    assert len(summaries) == 2
    assert all(item["status"] == "success" for item in summaries)
    assert all("方案确认" in item["summary"] or "计划" in item["summary"] for item in summaries)
    assert "校准" not in preview["report"]["markdown"]
    detail = form_service.submission_detail(
        session, _viewer(ids, "sales_a"), period_key="2026-W51", now=SUBMIT_NOW
    )
    assert detail["ai_analysis"] is None

    monkeypatch.setattr(ark_llm, "call_ark_llm", lambda prompt, **k: (_ for _ in ()).throw(RuntimeError("timeout")))
    core.lock_period(session, period, now=LOCK_NOW)
    formal = report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-a", scope_name="华东团队",
        report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
    )
    assert formal["status"] == "published"
    fallback_rows = formal["report"]["member_ai_json"]
    assert all(item["status"] == "fallback" and item["summary"] for item in fallback_rows)
    cxo = report_service.build_and_store_report(
        session, period, scope_type="cxo", scope_id="root", scope_name="组织",
        report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
    )
    assert cxo["report"]["member_ai_json"] == []


# ---- 个人 AI：证据/金额校验、规则维度、no_commitment 豁免与失败降级 ---------------

def test_personal_ai_validation_and_placeholder_and_failure(db, monkeypatch):
    session, ids = db
    _seed_open(db, monkeypatch)
    draft = core.create_draft(session, _viewer(ids, "sales_a"), _payload(), now=SUBMIT_NOW)
    sub = session.get(CRMWeeklyPlanSubmission, __import__("uuid").UUID(draft["id"]))
    item_id = session.exec(select(CRMWeeklyPlanItem).where(CRMWeeklyPlanItem.submission_id == sub.id)).first().id

    from app.utils import ark_llm

    def fake_llm(prompt, **kwargs):
        return json.dumps({
            "sections": {
                "achievements": [
                    {"text": "本周已回款 1000.00 元，计划聚焦商机甲", "type": "fact",
                     "confidence": "data_backed",
                     "evidence": [{"source": "plan_item", "id": f"plan_item:{item_id}", "summary": "计划项"}]},
                    {"text": "编造证据的结论不应保留", "type": "fact", "confidence": "data_backed",
                     "evidence": [{"source": "plan_item", "id": "not-in-whitelist", "summary": "x"}]},
                    {"text": "编造金额 9999.00 元的结论不应保留", "type": "fact", "confidence": "data_backed",
                     "evidence": [{"source": "plan_item", "id": f"plan_item:{item_id}", "summary": "x"}]},
                ],
                "gaps": [],
                "risks": [],
                "calibration": [
                    {"text": "建议补充关键节点时间以增强可验证性", "type": "suggestion", "confidence": "partial",
                     "evidence": [{"source": "plan_item", "id": f"plan_item:{item_id}", "summary": "计划项"}],
                     "dimension": "time_reasonableness", "source": "model"},
                ],
            },
            "plan_quality": [],
            "summary": "本周已回款 1000.00 元，下周计划 1 条。",
        }, ensure_ascii=False)

    monkeypatch.setattr(ark_llm, "call_ark_llm", fake_llm)
    result = ai_service.generate_personal_ai(session, draft["id"], sub.version)
    assert result["status"] == "success"
    sections = result["result"]["sections"]
    assert len(sections["achievements"]) == 1
    assert "1000.00" in sections["achievements"][0]["text"]
    # 空 sections 写占位
    assert sections["gaps"][0]["text"] == ai_service.PLACEHOLDER_TEXT
    assert sections["gaps"][0]["confidence"] == "insufficient"
    dims = [q["dimension"] for q in result["result"]["plan_quality"]]
    assert "goal_clarity" in dims and "continuity" not in dims
    assert result["result"]["disclaimer"] == "AI 生成，仅供参考"

    # 失败降级
    def failing_llm(prompt, **kwargs):
        raise RuntimeError("model timeout")

    monkeypatch.setattr(ark_llm, "call_ark_llm", failing_llm)
    sub.version += 1
    session.add(sub)
    session.commit()
    failed = ai_service.generate_personal_ai(session, draft["id"], sub.version)
    assert failed["status"] == "failed"


def test_personal_ai_no_commitment_exempts_plan_quality(db, monkeypatch):
    session, ids = db
    _seed_open(db, monkeypatch)
    viewer = _viewer(ids, "sales_a")
    payload = SubmissionWriteIn(
        unbilled_amount=Decimal("0"), overdue_amount=Decimal("0"),
        outstanding_amount=Decimal("0"), received_amount=Decimal("0"),
        plan_status="no_commitment", plan_status_reason="leave", no_support_needed=True,
    )
    _submit_user(session, viewer, monkeypatch, payload)
    from app.utils import ark_llm

    monkeypatch.setattr(ark_llm, "call_ark_llm", lambda prompt, **k: json.dumps({
        "sections": {"achievements": [], "gaps": [], "risks": [], "calibration": []},
        "plan_quality": [{"dimension": "goal_clarity", "result": "fail", "text": "不应出现"}],
        "summary": "本周暂无承诺计划（休假）。",
    }, ensure_ascii=False))
    sub = session.exec(select(CRMWeeklyPlanSubmission).where(
        CRMWeeklyPlanSubmission.owner_id == ids["sales_a"],
        CRMWeeklyPlanSubmission.period_key == "2026-W51",
    )).first()
    result = ai_service.generate_personal_ai(session, str(sub.id), sub.version)
    assert result["status"] == "success"
    assert result["result"]["plan_quality"] == []


# ---- 报告：preview/formal、指标口径、并发行、最新状态、delta 与列表 ----------------

def _prepare_reports_data(db, monkeypatch):
    session, ids = db
    period = _seed_open(db, monkeypatch)
    from app.utils import ark_llm

    def fake_llm(prompt, **kwargs):
        # 团队 AI 与个人 AI 共用 mock：返回带白名单 evidence 的通用 JSON
        return json.dumps({
            "sections": {
                "achievements": [{
                    "text": "本周回款推进稳定，计划聚焦重点商机",
                    "type": "inference", "confidence": "partial", "evidence": [],
                }],
                "gaps": [], "risks": [], "calibration": [],
                "team_overview": [], "plan_quality": [], "actions": [],
            },
            "plan_quality": [],
            "summary": "本周已回款 1000.00 元。",
            "confidence": "partial",
        }, ensure_ascii=False)

    monkeypatch.setattr(ark_llm, "call_ark_llm", fake_llm)

    # 团队 AI 证据为空会被丢弃 -> 占位；改用带白名单 evidence 的 mock
    def fake_team_llm(prompt, **kwargs):
        if "销售周计划摘要助手" in prompt:
            return json.dumps({
                "summary": "下周计划聚焦方案确认，并提出产品侧支持需求。",
            }, ensure_ascii=False)
        # 从 prompt 提取 allowed_evidence_ids
        import re
        m = re.search(r"allowed_evidence_ids: (\[.*?\])\n", prompt)
        ids_whitelist = json.loads(m.group(1)) if m else []
        ev_id = ids_whitelist[0] if ids_whitelist else "x"
        return json.dumps({
            "sections": {
                "team_overview": [{"text": "团队整体按计划推进重点商机", "type": "inference", "confidence": "partial",
                                   "evidence": [{"source": "dept", "id": ev_id, "summary": "范围"}]}],
                "plan_quality": [], "risks": [], "actions": [],
                "achievements": [{"text": "本周已回款 1000.00 元，计划清晰", "type": "inference", "confidence": "partial",
                                  "evidence": [{"source": "plan_item", "id": ev_id, "summary": "范围"}]}],
                "gaps": [], "calibration": [],
            },
            "plan_quality": [],
            "summary": "本周已回款 1000.00 元。",
            "confidence": "partial",
        }, ensure_ascii=False)

    monkeypatch.setattr(ark_llm, "call_ark_llm", fake_team_llm)

    sales_a = _viewer(ids, "sales_a")
    leader_a = _viewer(ids, "leader_a")
    payload_a = _payload(
        received_amount=Decimal("1000.00"),
        unbilled_amount=Decimal("200.00"),
        outstanding_amount=Decimal("500.00"),
        overdue_amount=Decimal("100.00"),
        no_support_needed=False,
        support_requests=[
            SupportRequestIn(
                entity_type="opportunity", entity_id="opp-1", entity_name="商机甲",
                account_id="acc-1", account_name="重点客户甲",
                opportunity_id="opp-1", opportunity_name="商机甲",
                difficulty_text="需要产品侧支持方案评审", needs_support=True,
                needs_cross_team=True,
                support_types=["product", "technical"], urgency="high",
                expect_date=date(2026, 12, 24), extra_note="客户下周要评审",
            )
        ],
    )
    _submit_user(session, sales_a, monkeypatch, payload_a)
    # 负责人本人提交
    _submit_user(session, leader_a, monkeypatch, _payload(received_amount=Decimal("300.00")))
    # sales_b 只存草稿
    core.create_draft(session, _viewer(ids, "sales_b"), _payload(received_amount=Decimal("50.00")), now=SUBMIT_NOW)
    return session, ids, period


def test_preview_and_formal_reports_metrics_permissions_and_mine(db, monkeypatch):
    session, ids, period = _prepare_reports_data(db, monkeypatch)

    # preview 仅 leader 可读，且生成后固定不可覆盖
    preview_a = report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-a", scope_name="华东团队",
        report_type=REPORT_TYPE_PREVIEW, now=SUN_PREVIEW_NOW,
    )
    assert preview_a["status"] == "published"
    preview_a2 = report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-a", scope_name="华东团队",
        report_type=REPORT_TYPE_PREVIEW, now=SUN_PREVIEW_NOW,
    )
    assert preview_a2["status"] == "skipped" and preview_a2["reason"] == "already_published"
    rep = preview_a["report"]
    assert rep["is_preview"] is True
    assert rep["title"].startswith("【周计划·预览】华东团队")
    assert rep["metric_json"]["expected"] == 2
    assert rep["metric_json"]["submitted"] == 2
    assert rep["metric_json"]["missing"] == 0
    assert {m["owner_id"] for m in rep["metric_json"]["submitted_owners"]} == {ids["sales_a"], ids["leader_a"]}
    for removed in ("timely_rate", "completeness", "vague_planners", "decision_items", "received_prev_sum"):
        assert removed not in rep["metric_json"]
    assert rep["metric_json"]["received_sum"] == "1300.00"
    assert rep["metric_json"]["unbilled_sum"] == "400.00"
    assert rep["metric_json"]["outstanding_sum"] == "1000.00"
    assert rep["metric_json"]["overdue_sum"] == "200.00"
    # 成员四项金额汇总到部门，且负责人报告仍保留成员明细；Markdown 金额统一用万元展示
    assert len(rep["metric_json"]["balances_by_owner"]) == 2
    assert "已回款合计：0.13 万元" in rep["markdown"]
    assert "未开票合计：0.04 万元" in rep["markdown"]
    assert "未回款合计：0.10 万元" in rep["markdown"]
    assert "逾期款合计：0.02 万元" in rep["markdown"]
    assert "类型分布：产品 1，技术 1" in rep["markdown"]
    assert "销售填报" in rep["markdown"]
    assert rep["metric_json"]["support_by_type"]["product"] == 1
    assert len(rep["metric_json"]["support_requests"]) == 1
    top_support = rep["metric_json"]["support_requests"][0]
    assert top_support["expect_date"] == "2026-12-24"
    assert top_support["extra_note"] == "客户下周要评审"
    assert top_support["values_ext"] == {}
    member_a = next(m for m in rep["metric_json"]["members"] if m["owner_id"] == ids["sales_a"])
    assert member_a["plan_items"][0]["values_ext"] == {}
    member_support = member_a["support_requests"][0]
    assert member_support["expect_date"] == "2026-12-24"
    assert member_support["extra_note"] == "客户下周要评审"
    assert member_support["values_ext"] == {}
    assert "数据周：2026-W51（2026-12-14 至 2026-12-20）" in rep["markdown"]
    assert "计划周：2026-W52（2026-12-21 至 2026-12-27）" in rep["markdown"]
    assert "预览版" in rep["markdown"]
    assert "重点商机与风险" not in rep["markdown"]
    assert "团队 AI 分析" not in rep["markdown"]
    assert "计划摘要" in rep["markdown"]
    assert "AI 生成，仅供参考" in rep["markdown"]
    assert isinstance(rep["member_ai_json"], list) and len(rep["member_ai_json"]) == 2
    assert all(item.get("summary") for item in rep["member_ai_json"])
    assert rep["team_ai_json"] is None
    assert "high_risk_opportunities" not in rep["metric_json"]

    # 预览只有本部门负责人能读；管理员（= 运营）/CXO/销售不可读
    leader_a = _viewer(ids, "leader_a")
    detail = report_service.get_report_detail(
        session, leader_a, period_key="2026-W51", scope_type="leader", scope_id="dept-a",
        report_type=REPORT_TYPE_PREVIEW, now=SUN_PREVIEW_NOW,
    )
    assert detail["is_preview"] is True
    assert detail["plan_week_key"] == "2026-W52"
    assert detail["week_start"] == "2026-12-14" and detail["week_end"] == "2026-12-20"
    assert detail["plan_week_start"] == "2026-12-21" and detail["plan_week_end"] == "2026-12-27"
    assert "latest_markdown" not in detail and "delta" not in detail
    for key in ("admin", "cxo", "sales_a"):
        with pytest.raises(WeeklyPlanError) as exc:
            report_service.get_report_detail(
                session, _viewer(ids, key), period_key="2026-W51", scope_type="leader",
                scope_id="dept-a", report_type="preview", now=SUN_PREVIEW_NOW,
            )
        assert exc.value.status_code == 403

    # 无 preview 时 reports/mine 为空；发布 preview 后展示 preview
    mine_leader = report_service.reports_mine(session, leader_a, now=SUN_PREVIEW_NOW)
    assert len(mine_leader["items"]) == 1
    assert mine_leader["items"][0]["report_type"] == "preview"
    assert mine_leader["items"][0]["scope_id"] == "dept-a"
    assert mine_leader["items"][0]["plan_week_key"] == "2026-W52"
    assert mine_leader["items"][0]["plan_week_start"] == "2026-12-21"
    assert mine_leader["items"][0]["plan_week_end"] == "2026-12-27"

    # 锁定并生成正式报告：leader 每部门各一份 + CXO 一份
    core.lock_period(session, period, now=LOCK_NOW)
    for dept_id, name in (("dept-a", "华东团队"), ("dept-b", "华南团队")):
        res = report_service.build_and_store_report(
            session, period, scope_type="leader", scope_id=dept_id, scope_name=name,
            report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
        )
        assert res["status"] == "published"
    cxo_res = report_service.build_and_store_report(
        session, period, scope_type="cxo", scope_id="root", scope_name="组织",
        report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
    )
    assert cxo_res["status"] == "published"
    cxo = cxo_res["report"]
    # CXO 范围：4 个应填人（含负责人），2 已提交，2 未填；不返回成员个人 AI
    assert cxo["metric_json"]["expected"] == 4
    assert cxo["metric_json"]["submitted"] == 2
    assert cxo["metric_json"]["missing"] == 2
    assert cxo["member_ai_json"] == []
    assert isinstance(cxo["missing_owners"], list)
    grouped = {g["dept_id"]: g for g in cxo["missing_owners"]}
    assert grouped["dept-b"]["missing_count"] == 2  # sales_b + leader_b
    assert grouped.get("dept-a", {"missing_count": 0})["missing_count"] == 0
    assert cxo["scope_type"] == "cxo"

    formal_a = report_service.get_report_detail(
        session, leader_a, period_key="2026-W51", scope_type="leader", scope_id="dept-a",
        report_type="formal", now=LOCK_NOW,
    )
    # leader 版返回成员计划摘要，且无个人 AI 全文
    assert isinstance(formal_a["member_ai_summaries"], list)
    assert len(formal_a["member_ai_summaries"]) == 2
    assert all(item.get("summary") for item in formal_a["member_ai_summaries"])
    assert all(item.get("owner_name") != "销售B" for item in formal_a["member_ai_summaries"])
    assert "个人 AI 分析全文" not in json.dumps(formal_a, ensure_ascii=False)
    assert "delta" not in formal_a and "latest_metric_json" not in formal_a
    assert formal_a["first_published_at"] == formal_a["generated_at"]

    # 报告权限
    with pytest.raises(WeeklyPlanError) as exc:
        report_service.get_report_detail(
            session, _viewer(ids, "leader_b"), period_key="2026-W51", scope_type="leader",
            scope_id="dept-a", report_type="formal", now=LOCK_NOW,
        )
    assert exc.value.status_code == 403
    assert report_service.get_report_detail(
        session, _viewer(ids, "cxo"), period_key="2026-W51", scope_type="cxo",
        scope_id="root", report_type="formal", now=LOCK_NOW,
    )["scope_type"] == "cxo"
    with pytest.raises(WeeklyPlanError):
        report_service.get_report_detail(
            session, leader_a, period_key="2026-W51", scope_type="cxo", scope_id="root",
            report_type="formal", now=LOCK_NOW,
        )

    # 列表：同一周期同一部门只一条，已发布 formal 优先于 preview；CXO 不含 preview；销售空
    mine_leader = report_service.reports_mine(session, leader_a, now=LOCK_NOW)
    assert len(mine_leader["items"]) == 1
    assert mine_leader["items"][0]["report_type"] == "formal"
    mine_cxo = report_service.reports_mine(session, _viewer(ids, "cxo"), now=LOCK_NOW)
    assert len(mine_cxo["items"]) == 1 and mine_cxo["items"][0]["scope_type"] == "cxo"
    assert report_service.reports_mine(session, _viewer(ids, "sales_a"), now=LOCK_NOW)["items"] == []
    cxo_filtered = report_service.reports_mine(session, _viewer(ids, "cxo"), now=LOCK_NOW, scope_type="cxo")
    assert len(cxo_filtered["items"]) == 1 and cxo_filtered["items"][0]["scope_type"] == "cxo"
    leader_filtered = report_service.reports_mine(session, _viewer(ids, "admin"), now=LOCK_NOW, scope_type="leader")
    assert leader_filtered["items"] and all(i["scope_type"] == "leader" for i in leader_filtered["items"])
    admin_cxo = report_service.reports_mine(session, _viewer(ids, "admin"), now=LOCK_NOW, scope_type="cxo")
    assert len(admin_cxo["items"]) == 1 and admin_cxo["items"][0]["scope_type"] == "cxo"
    with pytest.raises(WeeklyPlanError) as exc:
        report_service.reports_mine(session, _viewer(ids, "admin"), now=LOCK_NOW, scope_type="bad")
    assert exc.value.status_code == 422

    # 正式报告 published 后拒绝重建
    again = report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-a", scope_name="华东团队",
        report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
    )
    assert again["status"] == "skipped" and again["reason"] == "already_published"


def test_formal_report_is_frozen_snapshot(db, monkeypatch):
    session, ids, period = _prepare_reports_data(db, monkeypatch)
    core.lock_period(session, period, now=LOCK_NOW)
    report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-a", scope_name="华东团队",
        report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
    )
    leader_a = _viewer(ids, "leader_a")
    snapshot = report_service.get_report_detail(
        session, leader_a, period_key="2026-W51", scope_type="leader", scope_id="dept-a",
        report_type="formal", now=LOCK_NOW,
    )
    assert snapshot["metric_json"]["expected"] == 2
    snap_req = snapshot["support_requests"][0]
    assert snap_req["status"] == SUPPORT_STATUS_PENDING

    # 锁定后名单冻结，不允许再排除；正式报告读取仍是发布时快照
    with pytest.raises(WeeklyPlanError) as exc:
        core.exclude_owner(session, "2026-W51", ids["sales_a"], "离职", now=LOCK_NOW + timedelta(hours=5))
    assert exc.value.status_code == 409 and exc.value.code == "PERIOD_LOCKED"
    fresh_period = session.get(CRMWeeklyPlanPeriod, period.id)
    assert fresh_period.expected_count == 4
    after_exclude = report_service.get_report_detail(
        session, leader_a, period_key="2026-W51", scope_type="leader", scope_id="dept-a",
        report_type="formal", now=LOCK_NOW + timedelta(hours=5),
    )
    assert after_exclude["metric_json"] == snapshot["metric_json"]
    assert after_exclude["markdown"] == snapshot["markdown"]
    assert after_exclude["support_requests"] == snapshot["support_requests"]
    team_rows = after_exclude["metric_json"]["balances_by_team"]
    assert team_rows and all(row["submitted"] <= row["expected"] for row in team_rows)

    # 锁定后表单只读
    sub = session.exec(select(CRMWeeklyPlanSubmission).where(
        CRMWeeklyPlanSubmission.owner_id == ids["leader_a"],
        CRMWeeklyPlanSubmission.period_key == "2026-W51",
    )).first()
    with pytest.raises(WeeklyPlanError) as exc:
        core.submit_submission(session, str(sub.id), leader_a, None, now=LOCK_NOW + timedelta(hours=6))
    assert exc.value.code == "PERIOD_LOCKED"


# ---- 消息推送与周六提醒 --------------------------------------------------------

def test_remind_push_and_formal_push_idempotency_and_retry(db, monkeypatch):
    session, ids, period = _prepare_reports_data(db, monkeypatch)

    sent: list[dict] = []
    fail_next = {"count": 0}

    def fake_recipients(session_, user_ids, recipient_type="weekly_plan"):
        return [{"open_id": f"open-{uid}", "name": uid, "type": recipient_type, "platform": "feishu", "receive_id_type": "open_id", "user_id": uid} for uid in user_ids]

    def fake_send_platform(db_session, *, recipient_user_id, content, content_type="markdown", title=None, delivery="card"):
        if fail_next["count"] > 0:
            fail_next["count"] -= 1
            return {"success": False, "success_count": 0, "message": "temporary"}
        rec = fake_recipients(db_session, [recipient_user_id])[0]
        sent.append({"recipients": [rec], "text": content, "type": title or ""})
        return {"success": True, "success_count": 1}

    import app.services.platform_notification_service as pns_mod
    monkeypatch.setattr(pns_mod.platform_notification_service, "recipients_from_user_ids", fake_recipients)
    monkeypatch.setattr(pns_mod.platform_notification_service, "send_platform_notification", fake_send_platform)

    # 周六提醒：sales_b(pending/draft) 与 leader_b(pending/draft) 收到，sales_a/leader_a 已提交不提醒
    # 先让 sales_b 有草稿
    res = notify_service.run_remind(session, period, now=SAT_NOW)
    assert res["status"] == "done"
    reminded_uids = {m["recipients"][0]["user_id"] for m in sent if "提醒" in m["type"]}
    assert reminded_uids == {ids["sales_b"], ids["leader_b"]}
    remind_msg = [m for m in sent if "提醒" in m["type"]][0]
    assert "计划周 2026-W52：2026-12-21 至 2026-12-27" in unquote(remind_msg["text"])
    deliveries = session.exec(
        select(NotificationDelivery).where(NotificationDelivery.scene == "weekly_plan_remind")
    ).all()
    assert len(deliveries) == 2
    # 每人每周期最多一次
    sent.clear()
    res_again = notify_service.run_remind(session, period, now=SAT_NOW + timedelta(minutes=5))
    assert res_again["sent"] == 0 and res_again["skipped"] >= 2
    assert sent == []

    # 重试不越过 lock_at：失败后 lock_at 之后不再重试
    # 选 dept-b 生成 preview 报告并推送，先让发送失败
    report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-b", scope_name="华南团队",
        report_type=REPORT_TYPE_PREVIEW, now=SUN_PREVIEW_NOW,
    )
    fail_next["count"] = 1
    push_res = notify_service.run_preview_push(
        session, period, {"scope_id": "dept-b", "scope_name": "华南团队"}, now=SUN_PREVIEW_NOW
    )
    assert push_res["status"] == "failed"
    too_soon = notify_service.run_preview_push(
        session, period, {"scope_id": "dept-b", "scope_name": "华南团队"}, now=SUN_PREVIEW_NOW + timedelta(minutes=5)
    )
    assert too_soon["status"] == "skipped"
    retry = notify_service.run_preview_push(
        session, period, {"scope_id": "dept-b", "scope_name": "华南团队"},
        now=SUN_PREVIEW_NOW + timedelta(minutes=settings.SALES_WEEKLY_PLAN_PUSH_RETRY_INTERVAL_MINUTES),
    )
    assert retry["status"] == "sent"
    preview_msg = [m for m in sent if "预览" in m["type"]][-1]
    preview_text = unquote(preview_msg["text"])
    assert "report_type=preview" in preview_text
    assert "scope_type=leader" in preview_text
    assert "scope_id=dept-b" in preview_text
    assert "2026-W51" in preview_text
    assert "计划周 2026-W52：2026-12-21 至 2026-12-27" in preview_text
    assert "applink.feishu.cn" in preview_msg["text"]

    # 报告未生成时不发送空链接（dept-a 无 preview）
    sent.clear()
    missing_push = notify_service.run_preview_push(
        session, period, {"scope_id": "dept-a", "scope_name": "华东团队"}, now=SUN_PREVIEW_NOW
    )
    assert missing_push == {"status": "waiting", "reason": "report_not_ready"}
    assert sent == []
    assert session.exec(
        select(CRMWeeklyPlanTaskLog).where(
            CRMWeeklyPlanTaskLog.idem_key == "preview_push:2026-W51:leader:dept-a"
        )
    ).first() is None

    # 正式报告推送：负责人按部门 + CXO 复用今日重点接收人
    core.lock_period(session, period, now=LOCK_NOW)
    report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-b", scope_name="华南团队",
        report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
    )
    report_service.build_and_store_report(
        session, period, scope_type="cxo", scope_id="root", scope_name="组织",
        report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
    )
    sent.clear()
    lp = notify_service.run_report_push(session, period, "leader", "dept-b", "华南团队", now=PUSH_NOW)
    assert lp["status"] == "sent"
    leader_msg = sent[-1]
    leader_text = unquote(leader_msg["text"])
    assert "report_type=formal" in leader_text and "scope_id=dept-b" in leader_text
    assert "计划周 2026-W52：2026-12-21 至 2026-12-27" in leader_text
    # leader_b 部门只有一个 leader
    assert [r["user_id"] for r in leader_msg["recipients"]] == [ids["leader_b"]]

    cxo_recipients = [{"open_id": "cxo-open", "name": "CXO", "type": "cxo", "platform": "feishu", "receive_id_type": "open_id", "user_id": ids["cxo"]}]
    import app.services.company_today_highlights as cth_mod
    monkeypatch.setattr(cth_mod, "resolve_company_highlight_recipients", lambda s, *a, **k: cxo_recipients)
    cp = notify_service.run_report_push(session, period, "cxo", "root", "组织", now=PUSH_NOW)
    assert cp["status"] == "sent"
    cxo_msg = sent[-1]
    cxo_text = unquote(cxo_msg["text"])
    assert "report_type=formal" in cxo_text and "scope_type=cxo" in cxo_text
    assert "计划周 2026-W52：2026-12-21 至 2026-12-27" in cxo_text
    assert cxo_msg["recipients"][0]["user_id"] == ids["cxo"]

    # 多负责人去重：dept-a 有 leader_a 与 leader_a_2（同一人重复关系也去重）
    session.add(UserDepartmentRelation(
        crm_user_id="crm-la2", user_id=ids["leader_a_2"], user_name="负责人A二",
        department_id="dept-a", is_primary=False, is_leader=True, is_active=True,
    ))
    # 同一负责人重复关系行（历史脏数据）也应去重
    session.add(UserDepartmentRelation(
        crm_user_id="crm-la", user_id=ids["leader_a"], user_name="负责人A",
        department_id="dept-a", is_primary=False, is_leader=True, is_active=True,
    ))
    session.commit()
    report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-a", scope_name="华东团队",
        report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
    )
    sent.clear()
    ap = notify_service.run_report_push(session, period, "leader", "dept-a", "华东团队", now=PUSH_NOW)
    assert ap["status"] == "sent"
    assert {m["recipients"][0]["user_id"] for m in sent} == {ids["leader_a"], ids["leader_a_2"]}


# ---- 内部接口与修复脚本接口约束 ------------------------------------------------

def test_internal_endpoints_admin_auth_and_report_build_rules(db, monkeypatch):
    from app.api.admin_routes import weekly_plan as admin_wp
    from app.schemas.crm_weekly_plan import AdminEnsureIn, AdminLinkIssueIn, AdminReportBuildIn

    session, ids, period = _prepare_reports_data(db, monkeypatch)
    admin_user = session.get(User, UUID(ids["admin"]))
    sales_user = session.get(User, UUID(ids["sales_a"]))

    with pytest.raises(HTTPException) as exc:
        admin_wp.admin_ensure_periods(session, None, AdminEnsureIn())
    assert exc.value.status_code == 403
    # 非超级管理员用户被拒
    with pytest.raises(HTTPException) as exc:
        admin_wp.admin_ensure_periods(session, sales_user, AdminEnsureIn())
    assert exc.value.status_code == 403

    ok = admin_wp.admin_ensure_periods(session, admin_user, AdminEnsureIn(now=OPEN_NOW))
    assert ok["code"] == 0
    assert {p["period_key"] for p in ok["data"]["periods"]} >= {"2026-W51", "2026-W52"}
    assert any(p["owner_count"] == 4 for p in ok["data"]["periods"] if p["period_key"] == "2026-W51")

    issued = admin_wp.admin_issue_link(
        AdminLinkIssueIn(period_key="2026-W51", owner_id=ids["sales_a"]),
        session, admin_user,
    )
    assert "/v2/weekly-plan/2026-W51" in issued["data"]["url"]
    assert "token" not in issued["data"] and "token=" not in issued["data"]["url"]
    with pytest.raises(HTTPException) as exc:
        admin_wp.admin_issue_link(
            AdminLinkIssueIn(period_key="2026-W51", owner_id="not-an-owner"),
            session, admin_user,
        )
    assert exc.value.status_code == 404

    # 构建 formal 报告；已发布后拒绝重建
    built = admin_wp.admin_build_report(
        AdminReportBuildIn(period_key="2026-W51", scope_type="leader", scope_id="dept-a", report_type="formal"),
        session, admin_user,
    )
    assert built["data"]["status"] == "published"
    with pytest.raises(HTTPException) as exc:
        admin_wp.admin_build_report(
            AdminReportBuildIn(period_key="2026-W51", scope_type="leader", scope_id="dept-a", report_type="formal"),
            session, admin_user,
        )
    assert exc.value.status_code == 409

    blocks_submitted = admin_wp.admin_card_blocks(
        session, admin_user, owner_id=ids["sales_a"], date_str="2026-12-18"
    )
    assert blocks_submitted["data"]["blocks"][0]["type"] == "weekly_plan_submitted"
    assert "/v2/weekly-plan/2026-W51" in blocks_submitted["data"]["blocks"][0]["url"]
    blocks_draft = admin_wp.admin_card_blocks(
        session, admin_user, owner_id=ids["sales_b"], date_str="2026-12-18"
    )
    assert blocks_draft["data"]["blocks"][0]["type"] == "weekly_plan_entry"
    assert "token=" not in blocks_draft["data"]["blocks"][0]["url"]
    assert "report" not in json.dumps(blocks_draft, ensure_ascii=False).lower()
    assert "missing" not in json.dumps(blocks_draft, ensure_ascii=False).lower()
    draft_block = blocks_draft["data"]["blocks"][0]
    assert draft_block["deadline_at"] == "2026-12-21T00:00:00+08:00"
    assert draft_block["text"] == "截止 周一 00:00（周日 24:00 前提交计入及时）"
    assert "T16:00:00" not in draft_block["text"]


def test_entity_search_within_viewer_scope(db, monkeypatch):
    session, ids = db
    _seed_open(db, monkeypatch)
    res = form_service.entity_search(session, _viewer(ids, "sales_a"), keyword="商机", entity_type="opportunity")
    assert [i["entity_id"] for i in res["items"]] == ["opp-1"]
    assert res["items"][0]["account_id"] == "acc-1"
    filtered = form_service.entity_search(
        session, _viewer(ids, "sales_a"), keyword="商机", entity_type="opportunity", account_id="acc-1"
    )
    assert [i["entity_id"] for i in filtered["items"]] == ["opp-1"]
    # 其他销售只看自己数据范围
    res_b = form_service.entity_search(session, _viewer(ids, "sales_b"), keyword="商机", entity_type="opportunity")
    assert res_b["items"] == []


def test_build_viewer_roles_and_leader_identity(db, monkeypatch):
    """角色/负责人解析来自 profile.role 与 user_department_relation.is_leader。"""
    import app.services.oauth_service as oauth_mod
    import app.permissions.weekly_followup_permission_service as perm_mod

    monkeypatch.setattr(
        oauth_mod.oauth_client,
        "query_user_roles_and_permissions",
        lambda **kwargs: {},
    )
    monkeypatch.setattr(
        perm_mod.weekly_followup_permission_service,
        "has_global_data_scope",
        lambda *a, **k: False,
    )
    session, ids = db
    from types import SimpleNamespace

    leader_user = SimpleNamespace(id=__import__("uuid").UUID(ids["leader_a"]), name="负责人A", is_superuser=False)
    viewer = core.build_viewer(session, leader_user)
    assert viewer.is_leader is True
    assert "dept-a" in viewer.leader_dept_ids
    assert viewer.leader_scope_dept_ids >= {"dept-a", "dept-a1"}
    assert viewer.primary_dept_id == "dept-a"
    assert viewer.primary_dept_name == "华东团队"

    admin_user = SimpleNamespace(id=__import__("uuid").UUID(ids["admin"]), name="运营管理员", is_superuser=False)
    admin_viewer = core.build_viewer(session, admin_user)
    assert admin_viewer.is_admin is True and admin_viewer.is_company_wide is True

    cxo_user = SimpleNamespace(id=__import__("uuid").UUID(ids["cxo"]), name="CXO", is_superuser=False)
    cxo_viewer = core.build_viewer(session, cxo_user)
    assert cxo_viewer.is_cxo is True and cxo_viewer.is_admin is False


def test_router_fill_day_success_and_error_shape(db, monkeypatch):
    """路由层响应包裹 {code, message, data} 与错误 detail 结构。"""
    from app.api.routes.crm.weekly_plan import router as wp_router

    session, ids = db
    _fake_delay(monkeypatch)
    now = datetime.now(timezone.utc)
    core.ensure_periods(session, now)
    cfg = core.get_or_create_config(session)
    tz = core.tzinfo_for(cfg)
    current_key = core.week_key_for(now.astimezone(tz).date())
    period = core.get_period(session, current_key)
    period.open_at = now - timedelta(hours=2)
    period.lock_at = now + timedelta(days=1)
    period.remind_at = now + timedelta(hours=1)
    period.preview_report_at = now + timedelta(hours=2)
    period.preview_push_at = now + timedelta(hours=3)
    period.report_at = period.lock_at + timedelta(minutes=30)
    period.report_push_at = period.lock_at + timedelta(hours=8)
    period.data_cutoff_at = period.lock_at
    session.add(period)
    session.commit()
    core.ensure_owners(session, period, now=now)

    monkeypatch.setattr(wp_router, "build_viewer", lambda s, u: _viewer(ids, "sales_a"))
    payload = _payload()
    created = wp_router.create_submission_draft(payload, session, None)
    assert created["code"] == 0 and created["message"] == "ok"
    sub_id = created["data"]["id"]
    assert created["data"]["status"] == "draft"

    # 空 body 提交：视为提交已存草稿
    submitted = wp_router.submit_submission_route(sub_id, session, None, payload={})
    assert submitted["data"]["status"] == "submitted"

    # 乐观锁冲突映射 HTTPException + detail.code
    with pytest.raises(HTTPException) as exc:
        wp_router.submit_submission_route(sub_id, session, None, payload=_payload(version=1))
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "VERSION_CONFLICT"

    # 锁定时序兜底：resolve_state 判定已锁定后返回 PERIOD_LOCKED
    fresh_period = session.get(CRMWeeklyPlanPeriod, period.id)
    core.lock_period(session, fresh_period, now=now)
    with pytest.raises(HTTPException) as exc:
        wp_router.submit_submission_route(sub_id, session, None, payload=payload)
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "PERIOD_LOCKED"


# ---- review 修复回归 -----------------------------------------------------------

def test_owner_roster_uses_department_relation(db):
    session, ids = db
    core.ensure_periods(session, OPEN_NOW)
    period = core.get_period(session, "2026-W51")
    uid = _uuid()
    session.add(User(id=UUID(uid), email="crm-ops@example.com", hashed_password="x", is_active=True))
    session.add(UserProfile(
        user_id=uid, oauth_user_id="oauth-ops", name="部门成员",
        crm_user_id="crm-ops", role="ops", is_active=True,
    ))
    session.add(UserDepartmentRelation(
        crm_user_id="crm-ops", user_id=uid, user_name="部门成员",
        department_id="dept-a", is_primary=True, is_leader=False, is_active=True,
    ))
    session.commit()
    owners = core.ensure_owners(session, period, now=OPEN_NOW)
    by_owner = {str(o.owner_id): o for o in owners}
    assert set(by_owner) == {
        ids["sales_a"], ids["sales_b"], ids["leader_a"], ids["leader_b"], str(uid),
    }
    assert by_owner[str(uid)].is_leader is False
    assert by_owner[ids["leader_a"]].is_leader is True


def test_weekly_plan_entry_open_follows_period_window(db):
    from app.services import sales_today_highlights as highlights

    session, _ = db
    core.ensure_periods(session, OPEN_NOW)
    assert highlights._weekly_plan_entry_window(session, date(2026, 12, 17)) == (False, False, None)
    assert highlights._weekly_plan_entry_window(session, date(2026, 12, 18)) == (True, True, "2026-W51")
    assert highlights._weekly_plan_entry_window(session, date(2026, 12, 19)) == (True, False, "2026-W51")
    assert highlights._weekly_plan_entry_window(session, date(2026, 12, 20)) == (True, False, "2026-W51")
    assert highlights._weekly_plan_entry_window(session, date(2026, 12, 21)) == (False, False, None)
    assert highlights._weekly_plan_entry_open(session, date(2026, 12, 18)) is True
    assert highlights._weekly_plan_entry_open(session, date(2026, 12, 21)) is False


def test_weekly_plan_entry_window_uses_configured_open_weekday(db):
    from app.services import sales_today_highlights as highlights
    from app.services.crm_weekly_plan_service import get_or_create_config

    session, _ = db
    cfg = get_or_create_config(session)
    cfg.open_weekday = 2  # 周三开窗，验证首日不依赖固定周五
    session.add(cfg)
    session.commit()
    core.ensure_periods(session, OPEN_NOW)
    assert highlights._weekly_plan_entry_window(session, date(2026, 12, 16)) == (True, True, "2026-W51")
    assert highlights._weekly_plan_entry_window(session, date(2026, 12, 17)) == (True, False, "2026-W51")
    assert highlights._weekly_plan_entry_window(session, date(2026, 12, 18)) == (True, False, "2026-W51")
    assert highlights._weekly_plan_entry_window(session, date(2026, 12, 21)) == (False, False, None)


def test_card_due_today_and_wecom_weekly_entry(db, monkeypatch):
    session, ids = db
    monkeypatch.setattr(settings, "SALES_HIGHLIGHTS_NEXT_WEEK_PLAN_ENABLED", False)
    core.ensure_periods(session, OPEN_NOW)
    period = core.get_period(session, "2026-W51")
    core.ensure_owners(session, period, now=OPEN_NOW)
    block = card_service.build_weekly_plan_card_block(
        session, user_id=ids["sales_a"], now=SUN_PREVIEW_NOW
    )
    assert block is not None
    assert block["status"] == "due_today"
    assert "今日截止" in block["prompt"]

    block2 = card_service.build_weekly_plan_card_block(
        session, user_id=ids["sales_a"], now=SUN_PREVIEW_NOW
    )
    assert block2 and "token=" not in block2["url"]
    assert "/v2/weekly-plan/2026-W51" in block2["url"]

    from app.services.today_highlights_wecom import build_sales_wecom_template_card

    assembled = {
        "report_date": date(2026, 12, 18),
        "has_content": False,
        "sections": [],
        "weekly_plan_entry_open": True,
        "weekly_plan_block": block2,
    }
    card = build_sales_wecom_template_card(assembled, owner_name="销售A")
    card_text = json.dumps(card, ensure_ascii=False)
    assert [j["title"] for j in card.get("jump_list") or []] == ["下周行动"]
    assert card["jump_list"][0]["url"] == block2["url"]
    assert card["card_action"]["url"] == block2["url"]
    assert "填写下周计划" not in card_text


def test_stable_ids_conditional_update_and_task_reclaim(db, monkeypatch):
    from sqlalchemy import update as sa_update

    session, ids = db
    _seed_open(db, monkeypatch)
    viewer = _viewer(ids, "sales_a")
    payload = _payload(
        no_support_needed=False,
        plan_items=[
            PlanItemIn(entity_type="account", entity_id="acc-1", entity_name="客户1", action="动作一"),
            PlanItemIn(entity_type="account", entity_id="acc-2", entity_name="客户2", action="动作二"),
        ],
        support_requests=[
            SupportRequestIn(entity_type="account", entity_id="acc-1", entity_name="客户1", difficulty_text="困难一", support_types=["product"]),
            SupportRequestIn(entity_type="account", entity_id="acc-2", entity_name="客户2", difficulty_text="困难二", support_types=["product"]),
        ],
    )
    draft = core.create_draft(session, viewer, payload, now=SUBMIT_NOW)
    assert draft["version"] == 1

    # 更新草稿必须带 version；版本正确才更新
    with pytest.raises(WeeklyPlanError) as exc:
        core.update_draft(
            session, draft["id"], viewer, payload.model_copy(update={"version": None}), now=SUBMIT_NOW
        )
    assert exc.value.status_code == 422
    upd = core.update_draft(
        session, draft["id"], viewer, payload.model_copy(update={"version": 1}), now=SUBMIT_NOW
    )
    assert upd["version"] == 2
    core.submit_submission(
        session, draft["id"], viewer, payload.model_copy(update={"version": 2}), now=SUBMIT_NOW
    )

    detail = form_service.submission_detail(
        session, viewer, period_key="2026-W51", now=SUBMIT_NOW
    )
    item1_id = detail["plan_items"][0]["id"]
    item2_id = detail["plan_items"][1]["id"]
    support1_id = detail["support_requests"][0]["id"]
    support2_id = detail["support_requests"][1]["id"]

    # 更新提交：删除第一条计划（保留第二条 id 并改内容）；支持需求省略第一条
    updated_payload = _payload(
        version=3,
        no_support_needed=False,
        plan_items=[
            PlanItemIn(id=item2_id, entity_type="account", entity_id="acc-2", entity_name="客户2", action="动作二更新"),
        ],
        support_requests=[
            SupportRequestIn(id=support2_id, entity_type="account", entity_id="acc-2", entity_name="客户2", difficulty_text="困难二更新", support_types=["technical"]),
        ],
    )
    res = core.submit_submission(session, draft["id"], viewer, updated_payload, now=SUBMIT_NOW)
    assert res["version"] == 4

    detail2 = form_service.submission_detail(
        session, viewer, period_key="2026-W51", now=SUBMIT_NOW
    )
    assert [i["id"] for i in detail2["plan_items"]] == [item2_id]
    assert detail2["plan_items"][0]["action"] == "动作二更新"
    support_map = {r["id"]: r for r in detail2["support_requests"]}
    assert support2_id in support_map and support_map[support2_id]["difficulty_text"] == "困难二更新"
    # 未带回的支持需求随更新提交删除
    assert support1_id not in support_map
    assert item1_id not in [i["id"] for i in detail2["plan_items"]]

    # 过期版本提交 → 条件更新冲突
    with pytest.raises(WeeklyPlanError) as exc:
        core.submit_submission(session, draft["id"], viewer, updated_payload, now=SUBMIT_NOW)
    assert exc.value.code == "VERSION_CONFLICT"

    # 功能开关关闭时写接口被拦截
    monkeypatch.setattr(settings, "SALES_WEEKLY_PLAN_ENABLED", False)
    with pytest.raises(WeeklyPlanError) as exc:
        core.create_draft(session, viewer, _payload(), now=SUBMIT_NOW)
    assert exc.value.code == "FEATURE_DISABLED"
    monkeypatch.setattr(settings, "SALES_WEEKLY_PLAN_ENABLED", True)

    # running 超可回收重跑
    row = core.claim_task(
        session, period_key="2026-W51", task_type="t_reclaim", target_id="x",
        idem_key="reclaim:test", max_attempts=3, now=SUBMIT_NOW,
    )[0]
    session.execute(
        sa_update(CRMWeeklyPlanTaskLog)
        .where(CRMWeeklyPlanTaskLog.id == row.id)
        .values(status="running", started_at=SUBMIT_NOW - timedelta(minutes=30))
    )
    session.commit()
    row2, action = core.claim_task(
        session, period_key="2026-W51", task_type="t_reclaim", target_id="x",
        idem_key="reclaim:test", max_attempts=3, now=SUBMIT_NOW,
    )
    assert action == "run" and row2.attempt == 2


def test_formal_report_read_does_not_call_llm_and_admin_can_read_team_report(db, monkeypatch):
    session, ids, period = _prepare_reports_data(db, monkeypatch)
    core.lock_period(session, period, now=LOCK_NOW)
    report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-a", scope_name="华东团队",
        report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
    )
    import app.services.crm_weekly_plan_report_service as rep_mod
    import app.services.crm_weekly_plan_ai_service as ai_mod

    def _boom(*args, **kwargs):
        raise AssertionError("report read must not call LLM")

    monkeypatch.setattr(rep_mod, "generate_team_ai", _boom)
    monkeypatch.setattr(ai_mod, "generate_team_ai", _boom)
    monkeypatch.setattr(rep_mod, "generate_member_summaries", _boom)
    monkeypatch.setattr(ai_mod, "generate_member_summaries", _boom)
    viewer_leader = _viewer(ids, "leader_a")
    detail = report_service.get_report_detail(
        session, viewer_leader, period_key="2026-W51", scope_type="leader",
        scope_id="dept-a", report_type="formal", now=LOCK_NOW,
    )
    assert detail["markdown"]
    assert detail["team_ai_analysis"] is None
    assert "team_ai_json" not in detail and "member_ai_json" not in detail

    # 运营管理员可只读查看部门正式报告且列表中包含团队报告
    admin_detail = report_service.get_report_detail(
        session, _viewer(ids, "admin"), period_key="2026-W51", scope_type="leader",
        scope_id="dept-a", report_type="formal", now=LOCK_NOW,
    )
    assert admin_detail["scope_id"] == "dept-a"
    mine_admin = report_service.reports_mine(session, _viewer(ids, "admin"), now=LOCK_NOW)
    assert any(i["scope_type"] == "leader" and i["scope_id"] == "dept-a" for i in mine_admin["items"])


def test_template_schema_custom_required(db, monkeypatch):
    session, ids = db
    period = _seed_open(db, monkeypatch)
    viewer = _viewer(ids, "sales_a")
    tpl = core.template_for_version(session, period.template_version)
    schema = dict(tpl.template_schema or {})
    schema["modules"] = list(schema.get("modules") or []) + [{
        "key": "extra", "title": "扩展", "repeatable": False,
        "fields": [{
            "key": "extra_key", "label": "扩展字段", "type": "select",
            "required": True, "options": [{"value": "a", "label": "甲"}, {"value": "b", "label": "乙"}],
        }],
    }]
    tpl.template_schema = schema
    session.add(tpl)
    session.commit()
    draft = core.create_draft(session, viewer, _payload(), now=SUBMIT_NOW)
    with pytest.raises(WeeklyPlanError) as exc:
        core.submit_submission(
            session, draft["id"], viewer,
            _payload(version=1, values_ext={}), now=SUBMIT_NOW,
        )
    assert "values_ext.extra_key" in exc.value.fields
    with pytest.raises(WeeklyPlanError) as exc:
        core.submit_submission(
            session, draft["id"], viewer,
            _payload(version=1, values_ext={"extra_key": "c"}), now=SUBMIT_NOW,
        )
    assert "values_ext.extra_key" in exc.value.fields
    done = core.submit_submission(
        session, draft["id"], viewer,
        _payload(version=1, values_ext={"extra_key": "a"}), now=SUBMIT_NOW,
    )
    assert done["status"] == "submitted"


def test_default_template_options_carry_labels(db, monkeypatch):
    session, ids = db
    _seed_open(db, monkeypatch)
    detail = form_service.submission_detail(session, _viewer(ids, "sales_a"), period_key="2026-W51", now=SUBMIT_NOW)
    fields = {
        (m["key"], f["key"]): f for m in detail["schema"]["modules"] for f in m["fields"]
    }
    assert fields[("next_plan", "priority")]["options"][0] == {"value": "high", "label": "高"}
    assert {"value": "management", "label": "管理层介入"} in fields[("support", "support_types")]["options"]
    assert fields[("next_plan", "action")]["label"] == "计划动作与预期结果"
    assert ("next_plan", "expected_result") not in fields


def test_default_template_merges_action_and_expected_result(db, monkeypatch):
    session, ids = db
    _seed_open(db, monkeypatch)
    viewer = _viewer(ids, "sales_a")
    item = PlanItemIn(
        entity_type="opportunity", entity_id="opp-1", entity_name="商机甲",
        account_id="acc-1", account_name="重点客户甲",
        opportunity_id="opp-1", opportunity_name="商机甲",
        action="下周三前与客户确认方案范围并推进报价，拿到客户书面确认",
        priority="high", milestone_date=date(2026, 12, 23), milestone_text="方案确认",
    )
    draft = core.create_draft(session, viewer, _payload(plan_items=[item]), now=SUBMIT_NOW)
    done = core.submit_submission(
        session, draft["id"], viewer,
        _payload(version=1, plan_items=[item]), now=SUBMIT_NOW,
    )
    assert done["status"] == "submitted"


def test_row_custom_fields_and_template_added_options(db, monkeypatch):
    session, ids = db
    period = _seed_open(db, monkeypatch)
    viewer = _viewer(ids, "sales_a")
    tpl = core.template_for_version(session, period.template_version)
    schema = json.loads(json.dumps(tpl.template_schema))
    for module in schema["modules"]:
        if module["key"] == "next_plan":
            for f in module["fields"]:
                if f["key"] == "priority":
                    f["options"].append({"value": "urgent", "label": "紧急"})
            module["fields"].append({
                "key": "channel", "label": "推进渠道", "type": "select", "required": True,
                "options": [{"value": "visit", "label": "拜访"}, {"value": "call", "label": "电话"}],
            })
        if module["key"] == "support":
            module["fields"].append({"key": "budget", "label": "所需预算", "type": "currency", "required": False})
    tpl.template_schema = schema
    session.add(tpl)
    session.commit()

    def plan(**ext):
        return PlanItemIn(
            action="下周三前与客户确认方案范围并推进报价，拿到客户书面确认",
            priority="urgent", values_ext=ext,
        )

    support = SupportRequestIn(difficulty_text="客户要求等保材料", values_ext={"budget": "abc"})
    draft = core.create_draft(session, viewer, _payload(plan_items=[plan()]), now=SUBMIT_NOW)
    with pytest.raises(WeeklyPlanError) as exc:
        core.submit_submission(
            session, draft["id"], viewer,
            _payload(version=1, plan_items=[plan(channel="fax")], no_support_needed=False, support_requests=[support]),
            now=SUBMIT_NOW,
        )
    assert exc.value.fields["plan_items[0].values_ext.channel"] == "选项不在允许范围内"
    assert "support_requests[0].values_ext.budget" in exc.value.fields
    assert "values_ext.channel" not in exc.value.fields

    with pytest.raises(WeeklyPlanError) as exc:
        core.submit_submission(session, draft["id"], viewer, _payload(version=1, plan_items=[plan()]), now=SUBMIT_NOW)
    assert exc.value.fields["plan_items[0].values_ext.channel"] == "必填"

    support.values_ext = {"budget": "5000"}
    core.submit_submission(
        session, draft["id"], viewer,
        _payload(version=1, plan_items=[plan(channel="visit")], no_support_needed=False, support_requests=[support]),
        now=SUBMIT_NOW,
    )
    detail = form_service.submission_detail(session, viewer, period_key="2026-W51", now=SUBMIT_NOW)
    assert detail["plan_items"][0]["priority"] == "urgent"
    assert detail["plan_items"][0]["values_ext"] == {"channel": "visit"}
    assert detail["support_requests"][0]["values_ext"] == {"budget": "5000"}
    snap = session.exec(select(CRMWeeklyPlanSubmissionVersion)).first().snapshot_json
    assert snap["plan_items"][0]["values_ext"] == {"channel": "visit"}
    assert snap["support_requests"][0]["values_ext"] == {"budget": "5000"}


def test_plan_entity_optional_but_opportunity_requires_account(db, monkeypatch):
    session, ids = db
    _seed_open(db, monkeypatch)
    viewer = _viewer(ids, "sales_a")
    draft = core.create_draft(
        session, viewer,
        _payload(plan_items=[PlanItemIn(
            action="下周三前完成内部方案评审并同步结论，确认推进节奏与责任人",
        )]),
        now=SUBMIT_NOW,
    )
    detail = form_service.submission_detail(session, viewer, period_key="2026-W51", now=SUBMIT_NOW)
    assert detail["plan_items"][0]["account_id"] is None
    assert detail["plan_items"][0]["opportunity_id"] is None

    with pytest.raises(WeeklyPlanError) as exc:
        core.update_draft(
            session, draft["id"], viewer,
            _payload(version=draft["version"], plan_items=[PlanItemIn(
                opportunity_id="opp-1", opportunity_name="商机甲",
                action="下周三前与客户确认方案范围并推进报价，拿到客户书面确认",
            )]),
            now=SUBMIT_NOW,
        )
    assert exc.value.status_code == 422
    assert "account_id" in str(exc.value.fields)

    updated = core.update_draft(
        session, draft["id"], viewer,
        _payload(version=draft["version"], plan_items=[PlanItemIn(
            account_id="acc-1", account_name="重点客户甲",
            opportunity_id="opp-1", opportunity_name="商机甲",
            action="下周三前与客户确认方案范围并推进报价，拿到客户书面确认",
        )]),
        now=SUBMIT_NOW,
    )
    assert updated["version"] == 2
    detail2 = form_service.submission_detail(session, viewer, period_key="2026-W51", now=SUBMIT_NOW)
    assert detail2["plan_items"][0]["account_id"] == "acc-1"
    assert detail2["plan_items"][0]["opportunity_id"] == "opp-1"


def test_cxo_report_only_includes_cross_team_support(db, monkeypatch):
    session, ids, period = _prepare_reports_data(db, monkeypatch)
    sales_b = _viewer(ids, "sales_b")
    _submit_user(
        session, sales_b, monkeypatch,
        _payload(
            received_amount=Decimal("80.00"),
            unbilled_amount=Decimal("150.00"),
            outstanding_amount=Decimal("250.00"),
            overdue_amount=Decimal("40.00"),
            no_support_needed=False,
            support_requests=[SupportRequestIn(
                difficulty_text="需要本团队内部协调客户会议",
                needs_support=True, needs_cross_team=False, support_types=["business"],
            )],
        ),
    )
    core.lock_period(session, period, now=LOCK_NOW)
    leader_res = report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-b", scope_name="华南团队",
        report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
    )
    assert any("内部协调" in (r.get("difficulty_text") or "") for r in leader_res["report"]["metric_json"]["support_requests"])
    cxo_res = report_service.build_and_store_report(
        session, period, scope_type="cxo", scope_id="root", scope_name="组织",
        report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
    )
    cxo_metric = cxo_res["report"]["metric_json"]
    cxo_md = cxo_res["report"]["markdown"]
    cxo_supports = cxo_metric["support_requests"]
    assert cxo_supports
    assert all(r.get("needs_cross_team") for r in cxo_supports)
    assert all("内部协调" not in (r.get("difficulty_text") or "") for r in cxo_supports)
    assert all("owner_id" not in r and "owner_name" not in r for r in cxo_supports)
    assert all(r.get("dept_name") for r in cxo_supports)
    assert "跨团队支持需求" in cxo_md
    assert "内部协调" not in cxo_md
    assert "## 公司总览" in cxo_md
    assert "## 各团队对比" in cxo_md
    assert "类型分布：产品 1，技术 1" in cxo_md
    assert "【高】华东团队｜重点客户甲 / 商机甲：需要产品侧支持方案评审（类型：产品、技术；期望：2026-12-24）" in cxo_md

    # 负责人报告照常保留完整成员级明细（名单、个人回款/余额、成员计划、支持需求归属人）及部门四项金额汇总
    leader_metric = leader_res["report"]["metric_json"]
    assert leader_metric["received_sum"] == "80.00"
    assert leader_metric["unbilled_sum"] == "150.00"
    assert leader_metric["outstanding_sum"] == "250.00"
    assert leader_metric["overdue_sum"] == "40.00"
    assert leader_metric["members"] and leader_metric["members"][0]["plan_items"]
    assert leader_metric["submitted_owners"]
    assert leader_metric["balances_by_owner"]
    assert leader_metric["received_by_owner"]
    assert all(r.get("owner_name") for r in leader_metric["support_requests"])
    assert "团队成员计划" in leader_res["report"]["markdown"]
    assert "销售B" in leader_res["report"]["markdown"]

    # CXO 报告全部收敛到团队粒度：四项金额由部门汇总到公司，不含任何个人名单、个人余额、个人计划或个人支持归属
    team_by_id = {t["dept_id"]: t for t in cxo_metric["balances_by_team"]}
    assert (
        team_by_id["dept-a"]["received_sum"],
        team_by_id["dept-a"]["unbilled_sum"],
        team_by_id["dept-a"]["outstanding_sum"],
        team_by_id["dept-a"]["overdue_sum"],
    ) == ("1300.00", "400.00", "1000.00", "200.00")
    assert (
        team_by_id["dept-b"]["received_sum"],
        team_by_id["dept-b"]["unbilled_sum"],
        team_by_id["dept-b"]["outstanding_sum"],
        team_by_id["dept-b"]["overdue_sum"],
    ) == ("80.00", "150.00", "250.00", "40.00")
    assert (
        cxo_metric["received_sum"],
        cxo_metric["unbilled_sum"],
        cxo_metric["outstanding_sum"],
        cxo_metric["overdue_sum"],
    ) == ("1380.00", "550.00", "1250.00", "240.00")
    assert cxo_metric["plan_item_count"] == 3
    assert cxo_metric["high_priority_plan_count"] == 3
    assert cxo_metric["no_commitment_count"] == 0
    assert team_by_id["dept-a"]["plan_item_count"] == 2
    assert team_by_id["dept-a"]["high_priority_plan_count"] == 2
    assert team_by_id["dept-a"]["cross_team_support_count"] == 1
    assert team_by_id["dept-b"]["plan_item_count"] == 1
    assert team_by_id["dept-b"]["cross_team_support_count"] == 0
    for empty_key in (
        "members",
        "submitted_owners",
        "extra_submitted_owners",
        "received_by_owner",
        "balances_by_owner",
        "amount_traces",
        "missing_owner_rows",
    ):
        assert cxo_metric[empty_key] == [], empty_key
    assert all(g.get("owners") == [] for g in cxo_metric["missing_owners"])
    assert all(t.get("balances") == [] for t in cxo_metric["balances_by_team"])
    assert cxo_res["report"]["member_ai_json"] == []
    assert "团队成员计划" not in cxo_md
    assert "推进方案确认与合同签署" not in cxo_md
    for person_name in ("销售A", "销售B", "负责人A", "负责人B"):
        assert person_name not in cxo_md
    assert "已回款合计 0.14 万元" in cxo_md
    assert "未开票合计 0.06 万元" in cxo_md
    assert "未回款合计 0.13 万元" in cxo_md
    assert "逾期款合计 0.02 万元" in cxo_md
    assert (
        "- 公司总计精确值（元）：已回款合计 1,380.00 元｜未开票合计 550.00 元｜"
        "未回款合计 1,250.00 元｜逾期款合计 240.00 元"
    ) in cxo_md
    assert "共提交 3 条计划（高优先级 3 条）" in cxo_md
    assert "| 华东团队 | 2/2/0 | 0 | 0.13 | 0.04 | 0.10 | 0.02 | 1 | 2(2) | 0 |" in cxo_md
    assert "| 华南团队 | 2/1/1 | 0 | 0.01 | 0.02 | 0.03 | 0.00 | 0 | 1(1) | 0 |" in cxo_md

    # build_team_facts 传给团队 AI 时同样保持 CXO 纯团队粒度、leader 含成员事实
    cxo_facts = report_service.build_team_facts(cxo_metric, period_key="2026-W51", scope_name="组织")
    assert cxo_facts["owners"] == [] and cxo_facts["submission_ids"] == []
    assert cxo_facts["teams"] and "balances_by_owner" not in cxo_facts["metrics"]
    assert cxo_facts["metrics"]["unbilled_sum"] == "550.00"
    assert cxo_facts["metrics"]["outstanding_sum"] == "1250.00"
    assert cxo_facts["metrics"]["overdue_sum"] == "240.00"
    assert all("owner_id" not in r and "owner_name" not in r for r in cxo_facts["metrics"]["support_requests"])

    # 历史已落库的 CXO 快照即便曾写入各类个人字段且缺少三项余额合计，读取接口也会兜底补齐汇总并收敛到团队粒度
    cxo_row = session.exec(
        select(CRMWeeklyPlanReport).where(
            CRMWeeklyPlanReport.period_key == period.period_key,
            CRMWeeklyPlanReport.scope_type == "cxo",
            CRMWeeklyPlanReport.scope_id == "root",
            CRMWeeklyPlanReport.report_type == REPORT_TYPE_FORMAL,
        )
    ).one()
    legacy_metric = dict(cxo_row.metric_json or {})
    legacy_metric["unbilled_sum"] = None
    legacy_metric["outstanding_sum"] = ""
    legacy_metric.pop("overdue_sum", None)
    legacy_metric["members"] = [
        {"owner_id": ids["sales_a"], "owner_name": "销售A", "plan_items": [{"action": "旧快照个人计划"}]}
    ]
    legacy_metric["submitted_owners"] = [{"owner_id": ids["sales_a"], "owner_name": "销售A", "dept_id": "dept-a"}]
    legacy_metric["balances_by_owner"] = [{"owner_id": ids["sales_a"], "owner_name": "销售A", "overdue_amount": "10.00"}]
    legacy_metric["missing_owner_rows"] = [{"owner_id": ids["leader_b"], "owner_name": "负责人B", "dept_id": "dept-b"}]
    legacy_metric["missing_owners"] = [{
        "dept_id": "dept-b", "dept_name": "华南团队", "missing_count": 1, "missing_without_account": 0,
        "owners": [{"owner_id": ids["leader_b"], "owner_name": "负责人B", "has_account": True}],
    }]
    legacy_metric["balances_by_team"] = [
        {
            **{k: v for k, v in t.items() if k not in ("overdue_sum",)},
            "unbilled_sum": None,
            "outstanding_sum": "",
            "balances": [{
                "owner_id": ids["sales_a"],
                "owner_name": "销售A",
                "unbilled_amount": "300000.00",
                "outstanding_amount": "600000.00",
                "overdue_amount": "100000.00",
            }],
        }
        for t in legacy_metric["balances_by_team"]
    ]
    legacy_metric["support_requests"] = [
        {**r, "owner_id": ids["sales_a"], "owner_name": "销售A"}
        for r in legacy_metric["support_requests"]
    ]
    cxo_row.metric_json = legacy_metric
    cxo_row.team_ai_json = {
        "sections": {
            "team_overview": [
                {"text": "销售A 本周回款突出，销售B 尚未提交。", "type": "fact", "confidence": "data_backed",
                 "evidence": [{"source": "owner", "id": f"owner:{ids['sales_a']}", "summary": "销售A"}]}
            ],
            "plan_quality": [],
            "risks": [],
            "actions": [],
        },
        "confidence": "partial",
        "evidence": [{"source": "owner", "id": f"owner:{ids['sales_a']}", "summary": "销售A"}],
    }
    cxo_row.markdown = "# 旧快照\n- 已填名单：销售A\n- 负责人B：未填\n"
    session.add(cxo_row)
    session.commit()

    cxo_detail = report_service.get_report_detail(
        session, _viewer(ids, "cxo"), period_key="2026-W51",
        scope_type="cxo", scope_id="root", report_type="formal", now=LOCK_NOW,
    )
    dm = cxo_detail["metric_json"]
    for empty_key in (
        "members",
        "submitted_owners",
        "extra_submitted_owners",
        "received_by_owner",
        "balances_by_owner",
        "amount_traces",
        "missing_owner_rows",
    ):
        assert dm[empty_key] == [], empty_key
    assert dm["unbilled_sum"] == "600000.00"
    assert dm["outstanding_sum"] == "1200000.00"
    assert dm["overdue_sum"] == "200000.00"
    assert all(g.get("owners") == [] for g in dm["missing_owners"])
    assert all(g.get("owners") == [] for g in cxo_detail["missing_owners"])
    assert all(t.get("balances") == [] for t in dm["balances_by_team"])
    assert all("owner_id" not in r and "owner_name" not in r for r in cxo_detail["support_requests"])
    assert cxo_detail["member_ai_summaries"] == []
    # 旧快照中的 team_ai_json 可能含个人姓名，读取与重渲染时均已丢弃
    assert cxo_detail["team_ai_analysis"] is None
    assert "团队 AI 分析" not in cxo_detail["markdown"]
    assert "销售A" not in cxo_detail["markdown"]
    assert "负责人B" not in cxo_detail["markdown"]
    assert "未填情况（按团队）" in cxo_detail["markdown"]
    assert "未开票合计 60.00 万元" in cxo_detail["markdown"]
    assert "未回款合计 120.00 万元" in cxo_detail["markdown"]
    assert "逾期款合计 20.00 万元" in cxo_detail["markdown"]

    # 无个人字段、但缺少新结构字段的旧 CXO 快照同样触发重渲染并清洗旧 AI
    cxo_row.metric_json = {
        "expected": 0, "submitted": 0, "missing": 0,
        "missing_with_account": 0, "missing_without_account": 0,
        "extra_submitted": 0, "received_sum": "0.00",
        "members": [], "submitted_owners": [], "extra_submitted_owners": [],
        "received_by_owner": [], "balances_by_owner": [], "amount_traces": [],
        "missing_owner_rows": [], "missing_owners": [], "balances_by_team": [],
        "support_by_type": {}, "support_requests": [],
        "scope": {"scope_type": "cxo", "scope_id": "root", "scope_name": "组织"},
        "period_key": "2026-W51", "report_type": "formal",
    }
    cxo_row.markdown = "# 旧版空快照\n- 旧格式无公司总览\n"
    cxo_row.team_ai_json = {
        "sections": {"team_overview": [{"text": "旧版含个人线索摘要"}]},
        "evidence": [],
    }
    session.add(cxo_row)
    session.commit()

    legacy_empty_detail = report_service.get_report_detail(
        session, _viewer(ids, "cxo"), period_key="2026-W51",
        scope_type="cxo", scope_id="root", report_type="formal", now=LOCK_NOW,
    )
    assert legacy_empty_detail["team_ai_analysis"] is None
    assert "## 公司总览" in legacy_empty_detail["markdown"]
    assert "本周暂无跨团队支持需求" in legacy_empty_detail["markdown"]
    assert "旧格式无公司总览" not in legacy_empty_detail["markdown"]


def test_cxo_report_empty_cross_team_and_no_commitment_reasons(db, monkeypatch):
    session, ids = db
    period = _seed_open(db, monkeypatch)
    # 全部成员提交、均无跨团队支持需求；其中两人勾选「本周暂无可承诺计划」（不同原因）
    _submit_user(
        session, _viewer(ids, "sales_a"), monkeypatch,
        _payload(
            received_amount=Decimal("200000.00"),
            plan_status="no_commitment",
            plan_status_reason="no_opportunity",
            plan_items=[],
            no_support_needed=True,
            support_requests=[],
        ),
    )
    _submit_user(
        session, _viewer(ids, "leader_a"), monkeypatch,
        _payload(
            received_amount=Decimal("100000.00"),
            plan_status="no_commitment",
            plan_status_reason="leave",
            plan_items=[],
            no_support_needed=False,
            support_requests=[SupportRequestIn(
                difficulty_text="仅团队内协调即可",
                needs_support=True, needs_cross_team=False, support_types=["business"],
            )],
        ),
    )
    _submit_user(session, _viewer(ids, "sales_b"), monkeypatch, _payload(received_amount=Decimal("50000.00")))
    _submit_user(session, _viewer(ids, "leader_b"), monkeypatch, _payload(received_amount=Decimal("50000.00")))
    core.lock_period(session, period, now=LOCK_NOW)

    cxo_res = report_service.build_and_store_report(
        session, period, scope_type="cxo", scope_id="root", scope_name="组织",
        report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
    )["report"]
    cm = cxo_res["metric_json"]
    md = cxo_res["markdown"]
    assert cm["missing"] == 0
    assert cm["support_requests"] == []
    assert cm["no_commitment_count"] == 2
    assert cm["no_commitment_by_reason"] == {"no_opportunity": 1, "leave": 1}
    assert "- 本周暂无跨团队支持需求" in md
    assert "2 人暂无可承诺计划（无可用商机 1，休假 1）" in md
    assert "| 华东团队 | 2/2/0 | 0 | 30.00 |" in md
    assert "| 0 | 0(0) | 2 |" in md

    # 基于新团队级事实生成的新版 team_ai_json（无个人证据）应照常返回
    cxo_row = session.exec(
        select(CRMWeeklyPlanReport).where(
            CRMWeeklyPlanReport.period_key == period.period_key,
            CRMWeeklyPlanReport.scope_type == "cxo",
            CRMWeeklyPlanReport.scope_id == "root",
            CRMWeeklyPlanReport.report_type == REPORT_TYPE_FORMAL,
        )
    ).one()
    clean_team_ai = {
        "sections": {
            "team_overview": [
                {"text": "华东团队本周回款 30.00 万元，2 人暂无可承诺计划。", "type": "fact",
                 "confidence": "data_backed", "evidence": [{"source": "dept", "id": "dept:dept-a", "summary": "华东团队"}]}
            ],
            "plan_quality": [], "risks": [], "actions": [],
        },
        "confidence": "data_backed",
        "evidence": [{"source": "dept", "id": "dept:dept-a", "summary": "华东团队"}],
    }
    cxo_row.team_ai_json = clean_team_ai
    session.add(cxo_row)
    session.commit()

    detail = report_service.get_report_detail(
        session, _viewer(ids, "cxo"), period_key="2026-W51",
        scope_type="cxo", scope_id="root", report_type="formal", now=LOCK_NOW,
    )
    assert detail["team_ai_analysis"] == clean_team_ai


def test_leader_member_summary_only_current_scope_submitted(db, monkeypatch):
    session, ids = db
    period = _seed_open(db, monkeypatch)
    from app.utils import ark_llm

    monkeypatch.setattr(
        ark_llm, "call_ark_llm",
        lambda prompt, **k: json.dumps({"summary": "下周推进方案确认。"}, ensure_ascii=False),
    )
    _submit_user(session, _viewer(ids, "sales_a"), monkeypatch)
    _submit_user(session, _viewer(ids, "leader_a"), monkeypatch)
    _submit_user(session, _viewer(ids, "sales_b"), monkeypatch, _payload(received_amount=Decimal("80.00")))
    preview = report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-a", scope_name="华东团队",
        report_type=REPORT_TYPE_PREVIEW, now=SUN_PREVIEW_NOW,
    )
    summaries = preview["report"]["member_ai_json"]
    owner_ids = {item["owner_id"] for item in summaries}
    assert owner_ids == {ids["sales_a"], ids["leader_a"]}
    assert ids["sales_b"] not in owner_ids
    assert all(item.get("owner_name") != "销售B" for item in summaries)


def test_support_request_stable_id_on_update_and_empty_submit(db, monkeypatch):
    session, ids = db
    _seed_open(db, monkeypatch)
    sales_a = _viewer(ids, "sales_a")
    first_payload = _payload(
        no_support_needed=False,
        support_requests=[SupportRequestIn(
            account_id="acc-1", account_name="重点客户甲",
            difficulty_text="需要产品侧支持方案评审", needs_support=True,
            support_types=["product"], urgency="high",
        )],
    )
    submitted = _submit_user(session, sales_a, monkeypatch, first_payload)
    support = session.exec(select(CRMWeeklySupportRequest).where(
        CRMWeeklySupportRequest.owner_id == ids["sales_a"],
        CRMWeeklySupportRequest.period_key == "2026-W51",
    )).first()
    assert support is not None and support.status == SUPPORT_STATUS_PENDING
    support_id = str(support.id)

    detail = form_service.submission_detail(session, sales_a, period_key="2026-W51", now=SUBMIT_NOW)
    row = detail["support_requests"][0]
    for removed in ("root_request_id", "week_count", "continues_request_id", "assignee_name", "handle_note", "todo_id"):
        assert removed not in row

    update_payload = _payload(
        version=submitted["version"],
        no_support_needed=False,
        support_requests=[SupportRequestIn(
            id=support_id,
            account_id="acc-1", account_name="重点客户甲",
            difficulty_text="需要产品侧支持方案评审，补充材料清单", needs_support=True,
            support_types=["product"], urgency="high",
        )],
    )
    submission_id = str(support.submission_id)
    updated = core.submit_submission(session, submission_id, sales_a, update_payload, now=SUBMIT_NOW + timedelta(hours=1))
    rows = session.exec(select(CRMWeeklySupportRequest).where(
        CRMWeeklySupportRequest.submission_id == support.submission_id
    )).all()
    assert [str(r.id) for r in rows] == [support_id]
    assert rows[0].difficulty_text.endswith("补充材料清单")

    empty = core.submit_submission(session, submission_id, sales_a, None, now=SUBMIT_NOW + timedelta(hours=2))
    assert empty["version"] == updated["version"] + 1
    rows = session.exec(select(CRMWeeklySupportRequest).where(
        CRMWeeklySupportRequest.submission_id == support.submission_id
    )).all()
    assert [str(r.id) for r in rows] == [support_id]


def test_support_processing_routes_removed():
    from app.api.routes.crm.weekly_plan import router as wp_router

    paths = {getattr(r, "path", "") for r in wp_router.router.routes}
    assert any(p.endswith("/support-requests") for p in paths)
    for suffix in ("/accept", "/process", "/resolve", "/dispatch", "/similar", "/notes"):
        assert not any(p.endswith(suffix) for p in paths)
    assert not any("/link/" in p for p in paths)


def test_report_default_scope_permission_order_and_admin_no_member_summaries(db, monkeypatch):
    from app.api.routes.crm.weekly_plan import router as wp_router

    session, ids, period = _prepare_reports_data(db, monkeypatch)
    core.lock_period(session, period, now=LOCK_NOW)
    report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-a", scope_name="华东团队",
        report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
    )
    report_service.build_and_store_report(
        session, period, scope_type="cxo", scope_id="root", scope_name="组织",
        report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
    )

    # scope_id 缺省时负责人默认主部门、CXO 默认 root
    leader_default = report_service.get_report_detail(
        session, _viewer(ids, "leader_a"), period_key="2026-W51",
        scope_type="leader", scope_id="", report_type="formal", now=LOCK_NOW,
    )
    assert leader_default["scope_id"] == "dept-a"
    assert len(leader_default["member_ai_summaries"]) == 2

    cxo_default = report_service.get_report_detail(
        session, _viewer(ids, "cxo"), period_key="2026-W51",
        scope_type="cxo", scope_id="", report_type="formal", now=LOCK_NOW,
    )
    assert cxo_default["scope_id"] == "root"

    # 越权访问尚未生成的部门报告应直接返回 403 NO_PERMISSION 而非 404
    with pytest.raises(WeeklyPlanError) as exc:
        report_service.get_report_detail(
            session, _viewer(ids, "leader_a"), period_key="2026-W51",
            scope_type="leader", scope_id="dept-b", report_type="formal", now=LOCK_NOW,
        )
    assert exc.value.status_code == 403 and exc.value.code == "NO_PERMISSION"

    # 运营管理员只读负责人报告时不返回成员摘要
    admin_detail = report_service.get_report_detail(
        session, _viewer(ids, "admin"), period_key="2026-W51",
        scope_type="leader", scope_id="dept-a", report_type="formal", now=LOCK_NOW,
    )
    assert admin_detail["member_ai_summaries"] == []
    assert "member_ai_json" not in admin_detail

    # 管理员（= 运营）只读正式版，不可读 preview，列表也不含 preview
    report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-b", scope_name="华南团队",
        report_type=REPORT_TYPE_PREVIEW, now=LOCK_NOW,
    )
    with pytest.raises(WeeklyPlanError) as exc:
        report_service.get_report_detail(
            session, _viewer(ids, "admin"), period_key="2026-W51",
            scope_type="leader", scope_id="dept-b", report_type="preview", now=LOCK_NOW,
        )
    assert exc.value.status_code == 403
    admin_mine = report_service.reports_mine(session, _viewer(ids, "admin"), now=LOCK_NOW)
    leader_items = {
        i["scope_id"]: i["report_type"] for i in admin_mine["items"] if i["scope_type"] == "leader"
    }
    assert leader_items == {"dept-a": "formal"}

    # /support-requests 传入不存在的 period_key 应返回 HTTP 404 而非未捕获异常
    class _FakeUser:
        id = ids["leader_a"]
        name = "负责人A"
        is_superuser = False

    with pytest.raises(HTTPException) as http_exc:
        wp_router.list_support_requests(
            db_session=session, user=_FakeUser(), period_key="2099-W01",
            dept_id=None, page=1, page_size=20,
        )
    assert http_exc.value.status_code == 404


def test_internal_feature_flag_and_card_strictly_readonly_and_next_week_not_frozen(db):
    from app.api.admin_routes import weekly_plan as admin_wp
    from app.schemas.crm_weekly_plan import AdminEnsureIn, AdminReportBuildIn

    session, ids = db
    admin_user = session.get(User, UUID(ids["admin"]))

    # 1) 开关关闭时：内部接口不写库、card-blocks 返回空且不建配置行
    settings.SALES_WEEKLY_PLAN_ENABLED = False
    res_blocks = admin_wp.admin_card_blocks(
        session, admin_user, owner_id=ids["sales_a"], date_str="2026-12-18"
    )
    assert res_blocks["data"]["blocks"] == []
    assert session.exec(select(CRMWeeklyPlanConfig)).first() is None
    with pytest.raises(HTTPException) as exc:
        admin_wp.admin_ensure_periods(session, admin_user, AdminEnsureIn(now=OPEN_NOW))
    assert exc.value.status_code == 404
    with pytest.raises(HTTPException) as exc:
        admin_wp.admin_build_report(
            AdminReportBuildIn(period_key="2026-W51", scope_type="leader", scope_id="dept-a", report_type="formal"),
            session, admin_user,
        )
    assert exc.value.status_code == 404
    assert session.exec(select(CRMWeeklyPlanPeriod)).all() == []

    # 2) 开启开关但库里尚未建周期/名单：卡片区块严格只读，不写库也不签发 token
    settings.SALES_WEEKLY_PLAN_ENABLED = True
    assert card_service.build_weekly_plan_card_block(session, user_id=ids["sales_a"], now=OPEN_NOW) is None
    assert session.exec(select(CRMWeeklyPlanConfig)).first() is None
    assert session.exec(select(CRMWeeklyPlanPeriod)).all() == []
    assert session.exec(select(CRMWeeklyPlanOwner)).all() == []

    # 3) ensure_periods 只为已开窗周期建 owner，不提前冻结 scheduled 的下周名单
    ensured = admin_wp.admin_ensure_periods(session, admin_user, AdminEnsureIn(now=OPEN_NOW))
    by_key = {p["period_key"]: p for p in ensured["data"]["periods"]}
    assert by_key["2026-W51"]["owner_count"] == 4
    assert by_key["2026-W52"]["status"] == "scheduled"
    assert by_key["2026-W52"]["owner_count"] == 0


def test_partial_push_retry_skips_succeeded_and_expired_cleanup(db, monkeypatch):
    from app.tasks.cron import weekly_plan as wp_cron

    session, ids, period = _prepare_reports_data(db, monkeypatch)
    # 验证 preview_report 任务已配置 10 分钟超时
    assert wp_cron.crm_weekly_plan_preview_report.soft_time_limit == settings.SALES_WEEKLY_PLAN_REPORT_TIMEOUT_SECONDS

    core.lock_period(session, period, now=LOCK_NOW)
    formal = report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-a", scope_name="华东团队",
        report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
    )
    assert formal["status"] == "published"

    # 多负责人部分发送失败：第一次仅 leader_a 成功、leader_a_2 失败 -> 任务失败；
    # 第二次重试仅补发 leader_a_2，不重复发送给 leader_a -> 任务成功
    session.add(UserDepartmentRelation(
        crm_user_id="crm-la2", user_id=ids["leader_a_2"], user_name="负责人A二",
        department_id="dept-a", is_primary=False, is_leader=True, is_active=True,
    ))
    session.commit()
    sent_ids: list[str] = []
    fail_second = {"flag": True}

    def fake_recipients(session_, user_ids, recipient_type="weekly_plan"):
        return [
            {"open_id": f"open-{uid}", "name": uid, "type": recipient_type, "platform": "feishu", "receive_id_type": "open_id", "user_id": uid}
            for uid in user_ids
        ]

    def fake_send_platform(db_session, *, recipient_user_id, content, content_type="markdown", title=None, delivery="card"):
        if recipient_user_id == ids["leader_a_2"] and fail_second["flag"]:
            fail_second["flag"] = False
            return {"success": False, "success_count": 0, "message": "temporary error"}
        sent_ids.append(recipient_user_id)
        return {"success": True, "success_count": 1}

    import app.services.platform_notification_service as pns_mod
    monkeypatch.setattr(pns_mod.platform_notification_service, "recipients_from_user_ids", fake_recipients)
    monkeypatch.setattr(pns_mod.platform_notification_service, "send_platform_notification", fake_send_platform)

    first = notify_service.run_report_push(session, period, "leader", "dept-a", "华东团队", now=PUSH_NOW)
    assert first["status"] == "failed"
    assert sent_ids == [ids["leader_a"]]

    too_soon = notify_service.run_report_push(
        session, period, "leader", "dept-a", "华东团队", now=PUSH_NOW + timedelta(minutes=5)
    )
    assert too_soon["status"] == "skipped"
    assert sent_ids == [ids["leader_a"]]
    second = notify_service.run_report_push(
        session, period, "leader", "dept-a", "华东团队",
        now=PUSH_NOW + timedelta(minutes=settings.SALES_WEEKLY_PLAN_PUSH_RETRY_INTERVAL_MINUTES),
    )
    assert second["status"] == "sent"
    assert sent_ids == [ids["leader_a"], ids["leader_a_2"]]

    # 过期推送重试清理：超过窗口的 failed 记录被标为 expired 且不再被 claim
    expired_log = CRMWeeklyPlanTaskLog(
        period_key=period.period_key,
        task_type="remind",
        target_id="expired-owner",
        idem_key=f"remind:{period.period_key}:owner:expired-owner",
        status="failed",
        attempt=2,
        started_at=SAT_NOW,
        finished_at=SAT_NOW,
    )
    session.add(expired_log)
    session.commit()
    cleaned = wp_cron._cleanup_expired_push_retries(session, period, LOCK_NOW)
    assert cleaned >= 1
    session.refresh(expired_log)
    assert expired_log.status == "expired"
    _, action = core.claim_task(
        session,
        period_key=period.period_key,
        task_type="remind",
        target_id="expired-owner",
        idem_key=expired_log.idem_key,
        max_attempts=5,
        now=LOCK_NOW,
    )
    assert action == "skipped"


def test_push_and_remind_stop_after_three_attempts(db, monkeypatch):
    session, ids, period = _prepare_reports_data(db, monkeypatch)
    send_calls = {"count": 0}

    def fake_recipients(session_, user_ids, recipient_type="weekly_plan"):
        return [
            {"open_id": f"open-{uid}", "name": uid, "type": recipient_type, "platform": "feishu", "receive_id_type": "open_id", "user_id": uid}
            for uid in user_ids
        ]

    def fake_send_platform(db_session, *, recipient_user_id, content, content_type="markdown", title=None, delivery="card"):
        send_calls["count"] += 1
        return {"success": False, "success_count": 0, "message": "temporary"}

    import app.services.platform_notification_service as pns_mod
    monkeypatch.setattr(pns_mod.platform_notification_service, "recipients_from_user_ids", fake_recipients)
    monkeypatch.setattr(pns_mod.platform_notification_service, "send_platform_notification", fake_send_platform)

    report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-b", scope_name="华南团队",
        report_type=REPORT_TYPE_PREVIEW, now=SUN_PREVIEW_NOW,
    )
    interval = timedelta(minutes=settings.SALES_WEEKLY_PLAN_PUSH_RETRY_INTERVAL_MINUTES)
    for i in range(3):
        result = notify_service.run_preview_push(
            session, period, {"scope_id": "dept-b", "scope_name": "华南团队"},
            now=SUN_PREVIEW_NOW + interval * i,
        )
        assert result["status"] == "failed"
        too_soon = notify_service.run_preview_push(
            session, period, {"scope_id": "dept-b", "scope_name": "华南团队"},
            now=SUN_PREVIEW_NOW + interval * i + timedelta(minutes=5),
        )
        assert too_soon["status"] == "skipped"
    fourth = notify_service.run_preview_push(
        session, period, {"scope_id": "dept-b", "scope_name": "华南团队"},
        now=SUN_PREVIEW_NOW + interval * 3,
    )
    assert fourth["status"] == "skipped"
    preview_log = session.exec(
        select(CRMWeeklyPlanTaskLog).where(
            CRMWeeklyPlanTaskLog.idem_key == "preview_push:2026-W51:leader:dept-b"
        )
    ).one()
    assert preview_log.status == "failed"
    assert preview_log.attempt == 3
    preview_sends = send_calls["count"]
    assert preview_sends == 3

    send_calls["count"] = 0
    for i in range(3):
        remind = notify_service.run_remind(session, period, now=SAT_NOW + interval * i)
        assert remind["failed"] >= 1
        remind_too_soon = notify_service.run_remind(
            session, period, now=SAT_NOW + interval * i + timedelta(minutes=5)
        )
        assert remind_too_soon["sent"] == 0
        assert not notify_service.remind_dispatch_needed(
            session, period, now=SAT_NOW + interval * i + timedelta(minutes=5)
        )
    remind_again = notify_service.run_remind(session, period, now=SAT_NOW + interval * 3)
    assert remind_again["sent"] == 0
    remind_logs = session.exec(
        select(CRMWeeklyPlanTaskLog).where(
            CRMWeeklyPlanTaskLog.period_key == period.period_key,
            CRMWeeklyPlanTaskLog.task_type == "remind",
        )
    ).all()
    assert remind_logs
    assert all(row.attempt == 3 and row.status == "failed" for row in remind_logs)
    assert send_calls["count"] == 3 * len(remind_logs)
    assert not notify_service.remind_dispatch_needed(session, period, now=SAT_NOW + interval * 3)
    assert not notify_service.can_dispatch_push(session, preview_log.idem_key, now=SUN_PREVIEW_NOW + interval * 3)


def test_remind_predispatch_still_syncs_new_roster_members(db, monkeypatch):
    session, ids, period = _prepare_reports_data(db, monkeypatch)

    def fake_recipients(session_, user_ids, recipient_type="weekly_plan"):
        return [
            {"open_id": f"open-{uid}", "name": uid, "type": recipient_type, "platform": "feishu", "receive_id_type": "open_id", "user_id": uid}
            for uid in user_ids
        ]

    import app.services.platform_notification_service as pns_mod
    monkeypatch.setattr(pns_mod.platform_notification_service, "recipients_from_user_ids", fake_recipients)
    monkeypatch.setattr(
        pns_mod.platform_notification_service,
        "send_platform_notification",
        lambda *a, **k: {"success": True, "success_count": 1},
    )
    assert notify_service.run_remind(session, period, now=SAT_NOW)["sent"] == 2
    assert not notify_service.remind_dispatch_needed(session, period, now=SAT_NOW + timedelta(minutes=5))

    new_user_id = _uuid()
    session.add(User(id=UUID(new_user_id), email="remind-new@example.com", hashed_password="x", is_active=True))
    session.add(UserDepartmentRelation(
        crm_user_id="crm-remind-new", user_id=new_user_id, user_name="提醒窗口新增成员",
        department_id="dept-a", is_primary=True, is_leader=False, is_active=True,
    ))
    session.commit()
    assert notify_service.remind_dispatch_needed(session, period, now=SAT_NOW + timedelta(minutes=10))
    new_owner = core.find_owner(session, period.period_key, new_user_id)
    assert new_owner is not None and new_owner.in_roster and new_owner.has_account


def test_claim_task_atomic_retry_and_running_reclaim_interval(db, monkeypatch):
    session, _ids = db
    _seed_open(db, monkeypatch)
    interval = timedelta(minutes=30)
    idem = "report_push:2026-W51:leader:dept-a"
    row, action = core.claim_task(
        session, period_key="2026-W51", task_type="report_push", target_id="leader:dept-a",
        idem_key=idem, max_attempts=3, now=PUSH_NOW, min_retry_interval=interval,
    )
    assert action == "run"
    core.finish_task(session, row, status="failed", error="temporary", now=PUSH_NOW)

    original_action = core.task_claim_action
    injected = {"done": False}

    def competing_claim(existing, **kwargs):
        action = original_action(existing, **kwargs)
        if action == "run" and existing is not None and existing.id == row.id and not injected["done"]:
            injected["done"] = True
            # 在本 worker 的 CAS 更新前，模拟另一个 worker 已抢占同一 attempt
            with Session(session.get_bind()) as other:
                competitor = other.get(CRMWeeklyPlanTaskLog, row.id)
                competitor.status = "running"
                competitor.attempt = 2
                competitor.started_at = PUSH_NOW + interval
                competitor.finished_at = None
                other.add(competitor)
                other.commit()
        return action

    monkeypatch.setattr(core, "task_claim_action", competing_claim)
    current, action = core.claim_task(
        session, period_key="2026-W51", task_type="report_push", target_id="leader:dept-a",
        idem_key=idem, max_attempts=3, now=PUSH_NOW + interval, min_retry_interval=interval,
    )
    assert action == "skipped"
    assert current.status == "running" and current.attempt == 2

    running_idem = "report_push:2026-W51:leader:dept-b"
    running, action = core.claim_task(
        session, period_key="2026-W51", task_type="report_push", target_id="leader:dept-b",
        idem_key=running_idem, max_attempts=3, now=PUSH_NOW, min_retry_interval=interval,
    )
    assert action == "run" and running.attempt == 1
    _, action = core.claim_task(
        session, period_key="2026-W51", task_type="report_push", target_id="leader:dept-b",
        idem_key=running_idem, max_attempts=3, now=PUSH_NOW + timedelta(minutes=16),
        min_retry_interval=interval,
    )
    assert action == "skipped"
    session.refresh(running)
    assert running.attempt == 1 and running.status == "running"
    reclaimed, action = core.claim_task(
        session, period_key="2026-W51", task_type="report_push", target_id="leader:dept-b",
        idem_key=running_idem, max_attempts=3, now=PUSH_NOW + interval,
        min_retry_interval=interval,
    )
    assert action == "run"
    assert reclaimed.attempt == 2 and reclaimed.error == "reclaimed after running timeout"


def test_stale_worker_cannot_finish_reclaimed_attempt(db, monkeypatch):
    session, _ids = db
    _seed_open(db, monkeypatch)
    idem = "report_push:2026-W51:leader:dept-a"
    stale, action = core.claim_task(
        session, period_key="2026-W51", task_type="report_push", target_id="leader:dept-a",
        idem_key=idem, max_attempts=3, now=PUSH_NOW,
    )
    assert action == "run" and stale.attempt == 1
    with Session(session.get_bind()) as other:
        current = other.get(CRMWeeklyPlanTaskLog, stale.id)
        current.attempt = 2
        current.status = "running"
        current.started_at = PUSH_NOW + timedelta(minutes=30)
        current.finished_at = None
        other.add(current)
        other.commit()

    assert core.finish_task(session, stale, status="success", now=PUSH_NOW + timedelta(minutes=31)) is False
    current = session.get(CRMWeeklyPlanTaskLog, stale.id)
    assert current.attempt == 2 and current.status == "running"
    assert core.finish_task(session, current, status="failed", error="new attempt failed") is True
    assert current.attempt == 2 and current.status == "failed" and current.error == "new attempt failed"


def test_last_running_attempt_expires_after_timeout(db, monkeypatch):
    session, _ids = db
    _seed_open(db, monkeypatch)
    idem = "report_push:2026-W51:leader:dept-a"
    row, action = core.claim_task(
        session, period_key="2026-W51", task_type="report_push", target_id="leader:dept-a",
        idem_key=idem, max_attempts=1, now=PUSH_NOW,
    )
    assert action == "run" and row.attempt == 1
    assert not core.can_dispatch_task(
        session, idem_key=idem, max_attempts=1, now=PUSH_NOW + timedelta(minutes=16)
    )
    session.refresh(row)
    assert row.status == "expired"
    assert core.as_utc(row.finished_at) == PUSH_NOW + timedelta(minutes=16)
    assert "attempts exhausted" in row.error
    _, action = core.claim_task(
        session, period_key="2026-W51", task_type="report_push", target_id="leader:dept-a",
        idem_key=idem, max_attempts=3, now=PUSH_NOW + timedelta(minutes=31),
    )
    assert action == "skipped"


def test_report_not_ready_preserves_first_push_attempt(db, monkeypatch):
    session, ids, period = _prepare_reports_data(db, monkeypatch)
    interval = timedelta(minutes=settings.SALES_WEEKLY_PLAN_PUSH_RETRY_INTERVAL_MINUTES)
    preview_idem = "preview_push:2026-W51:leader:dept-a"
    for i in range(4):
        waiting = notify_service.run_preview_push(
            session, period, {"scope_id": "dept-a", "scope_name": "华东团队"},
            now=SUN_PREVIEW_NOW + interval * i,
        )
        assert waiting == {"status": "waiting", "reason": "report_not_ready"}
    assert session.exec(
        select(CRMWeeklyPlanTaskLog).where(CRMWeeklyPlanTaskLog.idem_key == preview_idem)
    ).first() is None

    def fake_recipients(session_, user_ids, recipient_type="weekly_plan"):
        return [
            {"open_id": f"open-{uid}", "name": uid, "type": recipient_type, "platform": "feishu", "receive_id_type": "open_id", "user_id": uid}
            for uid in user_ids
        ]

    import app.services.platform_notification_service as pns_mod
    monkeypatch.setattr(pns_mod.platform_notification_service, "recipients_from_user_ids", fake_recipients)
    monkeypatch.setattr(
        pns_mod.platform_notification_service,
        "send_platform_notification",
        lambda *a, **k: {"success": True, "success_count": 1},
    )
    report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-a", scope_name="华东团队",
        report_type=REPORT_TYPE_PREVIEW, now=SUN_PREVIEW_NOW,
    )
    sent = notify_service.run_preview_push(
        session, period, {"scope_id": "dept-a", "scope_name": "华东团队"},
        now=SUN_PREVIEW_NOW + interval * 4,
    )
    assert sent["status"] == "sent"
    preview_log = session.exec(
        select(CRMWeeklyPlanTaskLog).where(CRMWeeklyPlanTaskLog.idem_key == preview_idem)
    ).one()
    assert preview_log.attempt == 1 and preview_log.status == "success"

    formal_idem = "report_push:2026-W51:leader:dept-a"
    waiting = notify_service.run_report_push(
        session, period, "leader", "dept-a", "华东团队", now=PUSH_NOW
    )
    assert waiting == {"status": "waiting", "reason": "report_not_ready"}
    assert session.exec(
        select(CRMWeeklyPlanTaskLog).where(CRMWeeklyPlanTaskLog.idem_key == formal_idem)
    ).first() is None
    core.lock_period(session, period, now=LOCK_NOW)
    report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-a", scope_name="华东团队",
        report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
    )
    sent = notify_service.run_report_push(
        session, period, "leader", "dept-a", "华东团队", now=PUSH_NOW
    )
    assert sent["status"] == "sent"
    formal_log = session.exec(
        select(CRMWeeklyPlanTaskLog).where(CRMWeeklyPlanTaskLog.idem_key == formal_idem)
    ).one()
    assert formal_log.attempt == 1 and formal_log.status == "success"


def test_recipient_resolution_errors_wait_without_consuming_attempts(db, monkeypatch):
    session, ids, period = _prepare_reports_data(db, monkeypatch)
    report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-a", scope_name="华东团队",
        report_type=REPORT_TYPE_PREVIEW, now=SUN_PREVIEW_NOW,
    )
    import app.services.platform_notification_service as pns_mod
    monkeypatch.setattr(
        pns_mod.platform_notification_service,
        "recipients_from_user_ids",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("recipient dependency unavailable")),
    )
    waiting = notify_service.run_preview_push(
        session, period, {"scope_id": "dept-a", "scope_name": "华东团队"}, now=SUN_PREVIEW_NOW
    )
    assert waiting == {"status": "waiting", "reason": "recipient_resolution_failed"}
    remind = notify_service.run_remind(session, period, now=SAT_NOW)
    assert remind["sent"] == 0 and remind["failed"] == 0
    assert session.exec(
        select(CRMWeeklyPlanTaskLog).where(
            CRMWeeklyPlanTaskLog.task_type.in_(["preview_push", "remind"])
        )
    ).all() == []

    def fake_recipients(session_, user_ids, recipient_type="weekly_plan"):
        return [
            {"open_id": f"open-{uid}", "name": uid, "type": recipient_type, "platform": "feishu", "receive_id_type": "open_id", "user_id": uid}
            for uid in user_ids
        ]

    monkeypatch.setattr(pns_mod.platform_notification_service, "recipients_from_user_ids", fake_recipients)
    monkeypatch.setattr(
        pns_mod.platform_notification_service,
        "send_platform_notification",
        lambda *a, **k: {"success": True, "success_count": 1},
    )
    sent = notify_service.run_preview_push(
        session, period, {"scope_id": "dept-a", "scope_name": "华东团队"},
        now=SUN_PREVIEW_NOW + timedelta(minutes=30),
    )
    assert sent["status"] == "sent"
    remind = notify_service.run_remind(session, period, now=SAT_NOW + timedelta(minutes=30))
    assert remind["sent"] == 2
    logs = list(session.exec(
        select(CRMWeeklyPlanTaskLog).where(
            CRMWeeklyPlanTaskLog.task_type.in_(["preview_push", "remind"])
        )
    ).all())
    assert len(logs) == 3
    assert all(row.attempt == 1 and row.status == "success" for row in logs)


def test_cxo_recipient_resolution_error_waits_without_attempt(db, monkeypatch):
    session, ids, period = _prepare_reports_data(db, monkeypatch)
    core.lock_period(session, period, now=LOCK_NOW)
    report_service.build_and_store_report(
        session, period, scope_type="cxo", scope_id="root", scope_name="组织",
        report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
    )
    import app.services.company_today_highlights as company_mod
    monkeypatch.setattr(
        company_mod,
        "resolve_company_highlight_recipients",
        lambda _session: (_ for _ in ()).throw(RuntimeError("cxo directory unavailable")),
    )
    idem = "report_push:2026-W51:cxo:root"
    waiting = notify_service.run_report_push(
        session, period, "cxo", "root", "组织", now=PUSH_NOW
    )
    assert waiting == {"status": "waiting", "reason": "recipient_resolution_failed"}
    assert session.exec(
        select(CRMWeeklyPlanTaskLog).where(CRMWeeklyPlanTaskLog.idem_key == idem)
    ).first() is None

    monkeypatch.setattr(
        company_mod,
        "resolve_company_highlight_recipients",
        lambda _session: [{"open_id": "open-cxo", "name": "CXO", "type": "weekly_plan", "platform": "feishu", "receive_id_type": "open_id", "user_id": ids["cxo"]}],
    )
    import app.services.platform_notification_service as pns_mod
    monkeypatch.setattr(
        pns_mod.platform_notification_service,
        "send_platform_notification",
        lambda *a, **k: {"success": True, "success_count": 1},
    )
    sent = notify_service.run_report_push(
        session, period, "cxo", "root", "组织", now=PUSH_NOW + timedelta(minutes=30)
    )
    assert sent["status"] == "sent"
    log = session.exec(select(CRMWeeklyPlanTaskLog).where(CRMWeeklyPlanTaskLog.idem_key == idem)).one()
    assert log.attempt == 1 and log.status == "success"


def test_finished_push_skips_before_recipient_resolution(db, monkeypatch):
    session, ids, period = _prepare_reports_data(db, monkeypatch)
    report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-a", scope_name="华东团队",
        report_type=REPORT_TYPE_PREVIEW, now=SUN_PREVIEW_NOW,
    )
    import app.services.platform_notification_service as pns_mod
    recipients_calls = []
    monkeypatch.setattr(
        pns_mod.platform_notification_service,
        "recipients_from_user_ids",
        lambda _session, user_ids, recipient_type="weekly_plan": [
            {"open_id": f"open-{uid}", "name": uid, "type": recipient_type, "platform": "feishu", "receive_id_type": "open_id", "user_id": uid}
            for uid in user_ids
        ],
    )
    monkeypatch.setattr(
        pns_mod.platform_notification_service,
        "send_platform_notification",
        lambda *a, **k: {"success": True, "success_count": 1},
    )
    sent = notify_service.run_preview_push(
        session, period, {"scope_id": "dept-a", "scope_name": "华东团队"}, now=SUN_PREVIEW_NOW
    )
    assert sent["status"] == "sent"

    def exploding_recipients(*_args, **_kwargs):
        recipients_calls.append(1)
        raise RuntimeError("directory flapping after success")

    monkeypatch.setattr(
        pns_mod.platform_notification_service, "recipients_from_user_ids", exploding_recipients
    )
    again = notify_service.run_preview_push(
        session, period, {"scope_id": "dept-a", "scope_name": "华东团队"},
        now=SUN_PREVIEW_NOW + timedelta(minutes=30),
    )
    assert again == {"status": "skipped", "reason": "already_done_or_exhausted"}
    assert recipients_calls == []

    core.lock_period(session, period, now=LOCK_NOW)
    report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-a", scope_name="华东团队",
        report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
    )
    session.add(CRMWeeklyPlanTaskLog(
        period_key=period.period_key, task_type="report_push", target_id="leader:dept-a",
        idem_key="report_push:2026-W51:leader:dept-a",
        status="failed", attempt=3, error="exhausted",
        started_at=PUSH_NOW, finished_at=PUSH_NOW,
    ))
    session.commit()
    exhausted = notify_service.run_report_push(
        session, period, "leader", "dept-a", "华东团队", now=PUSH_NOW + timedelta(minutes=30)
    )
    assert exhausted == {"status": "skipped", "reason": "already_done_or_exhausted"}
    assert recipients_calls == []


def test_tick_skips_push_dispatch_until_retry_due(db, monkeypatch):
    from app.tasks.cron import weekly_plan as wp_cron

    session, ids, period = _prepare_reports_data(db, monkeypatch)
    scopes = [("leader", "dept-a"), ("leader", "dept-b"), ("cxo", "root")]
    core.lock_period(session, period, now=LOCK_NOW)
    for scope_type, scope_id in scopes:
        report_service.build_and_store_report(
            session, period, scope_type=scope_type, scope_id=scope_id,
            scope_name="组织" if scope_type == "cxo" else scope_id,
            report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
        )
    for scope_type, scope_id in scopes:
        idem = f"report_push:{period.period_key}:{scope_type}:{scope_id}"
        row, action = core.claim_task(
            session, period_key=period.period_key, task_type="report_push",
            target_id=f"{scope_type}:{scope_id}", idem_key=idem,
            max_attempts=3, now=PUSH_NOW, min_retry_interval=timedelta(minutes=30),
        )
        assert action == "run"
        core.finish_task(session, row, status="failed", error="temporary", now=PUSH_NOW)

    bind = session.get_bind()
    monkeypatch.setattr(wp_cron, "Session", lambda _engine: Session(bind))
    dispatched = []
    monkeypatch.setattr(
        wp_cron,
        "_dispatch",
        lambda task, *args, **kwargs: dispatched.append(getattr(task, "name", str(task))),
    )
    too_soon = wp_cron.crm_weekly_plan_tick(now_iso=(PUSH_NOW + timedelta(minutes=5)).isoformat())
    assert too_soon["dispatched"]["report_push"] == 0
    assert "app.tasks.cron_jobs.crm_weekly_plan_report_push" not in dispatched

    dispatched.clear()
    due = wp_cron.crm_weekly_plan_tick(now_iso=(PUSH_NOW + timedelta(minutes=30)).isoformat())
    assert due["dispatched"]["report_push"] == 3
    assert dispatched.count("app.tasks.cron_jobs.crm_weekly_plan_report_push") == 3


def test_tick_waits_for_published_report_without_empty_push_tasks(db, monkeypatch):
    from app.tasks.cron import weekly_plan as wp_cron

    session, ids, period = _prepare_reports_data(db, monkeypatch)
    bind = session.get_bind()
    monkeypatch.setattr(wp_cron, "Session", lambda _engine: Session(bind))
    dispatched = []
    monkeypatch.setattr(
        wp_cron,
        "_dispatch",
        lambda task, *args, **kwargs: dispatched.append(getattr(task, "name", str(task))),
    )
    waiting = wp_cron.crm_weekly_plan_tick(
        now_iso=(SUN_PREVIEW_NOW + timedelta(minutes=5)).isoformat()
    )
    assert waiting["dispatched"]["preview_push"] == 0
    assert "app.tasks.cron_jobs.crm_weekly_plan_preview_push" not in dispatched

    for dept_id, name in (("dept-a", "华东团队"), ("dept-b", "华南团队")):
        report_service.build_and_store_report(
            session, period, scope_type="leader", scope_id=dept_id, scope_name=name,
            report_type=REPORT_TYPE_PREVIEW, now=SUN_PREVIEW_NOW,
        )
    dispatched.clear()
    ready = wp_cron.crm_weekly_plan_tick(
        now_iso=(SUN_PREVIEW_NOW + timedelta(minutes=10)).isoformat()
    )
    assert ready["dispatched"]["preview_push"] == 2
    assert dispatched.count("app.tasks.cron_jobs.crm_weekly_plan_preview_push") == 2


def test_remind_predispatch_error_does_not_abort_tick(db, monkeypatch):
    from app.tasks.cron import weekly_plan as wp_cron

    session, ids, period = _prepare_reports_data(db, monkeypatch)
    for dept_id, name in (("dept-a", "华东团队"), ("dept-b", "华南团队")):
        report_service.build_and_store_report(
            session, period, scope_type="leader", scope_id=dept_id, scope_name=name,
            report_type=REPORT_TYPE_PREVIEW, now=SUN_PREVIEW_NOW,
        )
    monkeypatch.setattr(
        notify_service,
        "ensure_owners",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("roster sync unavailable")),
    )
    bind = session.get_bind()
    monkeypatch.setattr(wp_cron, "Session", lambda _engine: Session(bind))
    dispatched = []
    monkeypatch.setattr(
        wp_cron,
        "_dispatch",
        lambda task, *args, **kwargs: dispatched.append(getattr(task, "name", str(task))),
    )
    result = wp_cron.crm_weekly_plan_tick(
        now_iso=(SUN_PREVIEW_NOW + timedelta(minutes=5)).isoformat()
    )
    assert result["dispatched"]["remind"] == 1
    assert result["dispatched"]["preview_report"] >= 1
    assert result["dispatched"]["preview_push"] == 2


def test_task_idem_keys_follow_tsd_format(db, monkeypatch):
    from app.tasks.cron import weekly_plan as wp_cron

    session, _ids = db
    period = _seed_open(db, monkeypatch)
    monkeypatch.setattr(
        report_service,
        "build_and_store_report",
        lambda *a, **k: {"status": "published"},
    )
    result = notify_service.run_formal_report(
        session, period, "leader", "dept-a", "华东团队", now=PUSH_NOW
    )
    assert result["status"] == "published"
    logs = session.exec(
        select(CRMWeeklyPlanTaskLog).where(CRMWeeklyPlanTaskLog.period_key == period.period_key)
    ).all()
    report_log = [r for r in logs if r.task_type == "report"]
    assert [r.idem_key for r in report_log] == ["report:2026-W51:leader:dept-a"]
    assert not [r for r in logs if r.task_type == "formal_report"]

    assert wp_cron._ai_idem_key("2026-W51", "u123", 4) == "ai:2026-W51:owner:u123:v4"


def test_excluded_member_and_draft_support_consistency(db, monkeypatch):
    from app.api.admin_routes import weekly_plan as admin_wp
    from app.schemas.crm_weekly_plan import AdminReportBuildIn
    from app.services import crm_weekly_plan_form_service as form_service

    session, ids, period = _prepare_reports_data(db, monkeypatch)
    cross_req = dict(
        entity_type="account", entity_id="acc-1", entity_name="重点客户甲",
        account_id="acc-1", account_name="重点客户甲", needs_support=True,
        support_types=["product"], urgency="medium",
    )
    # sales_b 草稿里的支持需求不应出现在 /support-requests
    draft_b = session.exec(select(CRMWeeklyPlanSubmission).where(
        CRMWeeklyPlanSubmission.owner_id == ids["sales_b"],
        CRMWeeklyPlanSubmission.period_key == "2026-W51",
    )).first()
    core.update_draft(session, str(draft_b.id), _viewer(ids, "sales_b"), _payload(
        no_support_needed=False,
        support_requests=[SupportRequestIn(difficulty_text="草稿里的需求", needs_cross_team=True, **cross_req)],
        version=draft_b.version,
    ), now=SUBMIT_NOW)
    # leader_b 提交一条团队内需求
    _submit_user(session, _viewer(ids, "leader_b"), monkeypatch, _payload(
        no_support_needed=False,
        support_requests=[SupportRequestIn(difficulty_text="团队内需求", needs_cross_team=False, **cross_req)],
    ))

    def texts(viewer):
        res = form_service.support_requests_query(session, viewer, period_key="2026-W51", now=SAT_NOW)
        return sorted(r["difficulty_text"] for r in res["items"])

    assert texts(_viewer(ids, "admin")) == ["团队内需求", "需要产品侧支持方案评审"]
    assert texts(_viewer(ids, "cxo")) == ["需要产品侧支持方案评审"]
    cxo_leader_b = _viewer(ids, "cxo", is_leader=True, leader_dept_ids=["dept-b"], leader_scope_dept_ids={"dept-b"})
    assert texts(cxo_leader_b) == ["团队内需求", "需要产品侧支持方案评审"]

    # 锁定前排除已提交的 sales_a：报告各区块与支持需求明细统一不含该成员
    core.exclude_owner(session, "2026-W51", ids["sales_a"], "转岗", now=SAT_NOW)
    assert texts(_viewer(ids, "admin")) == ["团队内需求"]
    core.lock_period(session, period, now=LOCK_NOW)
    with pytest.raises(WeeklyPlanError) as exc:
        core.exclude_owner(session, "2026-W51", ids["leader_a"], "离职", now=LOCK_NOW + timedelta(hours=1))
    assert exc.value.code == "PERIOD_LOCKED"

    leader = report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-a", scope_name="华东团队",
        report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
    )["report"]
    m = leader["metric_json"]
    assert (m["expected"], m["submitted"], m["missing"]) == (1, 1, 0)
    assert m["received_sum"] == "300.00"
    for key in ("members", "received_by_owner", "balances_by_owner", "amount_traces", "submitted_owners"):
        assert [r["owner_id"] for r in m[key]] == [ids["leader_a"]], key
    assert m["support_requests"] == []
    assert [s["owner_id"] for s in leader["member_ai_json"]] == [ids["leader_a"]]

    cxo = report_service.build_and_store_report(
        session, period, scope_type="cxo", scope_id="root", scope_name="组织",
        report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
    )["report"]
    cm = cxo["metric_json"]
    assert cm["expected"] == session.get(CRMWeeklyPlanPeriod, period.id).expected_count == 3
    assert cm["missing"] == 1
    assert cm["missing_owner_rows"] == []
    assert cm["balances_by_owner"] == []
    assert len(cm["missing_owners"]) == 1
    assert cm["missing_owners"][0]["dept_id"] == "dept-b"
    assert cm["missing_owners"][0]["missing_count"] == 1
    assert cm["missing_owners"][0]["missing_with_account"] == 1
    assert cm["missing_owners"][0]["owners"] == []
    assert "未填情况（按团队）" in cxo["markdown"]
    assert "华南团队：未填 1 人（有账号未填 1 人，未开通账号 0 人）" in cxo["markdown"]
    assert "销售B" not in cxo["markdown"] and "销售A" not in cxo["markdown"]

    # 超管支持首次手动触发部门 preview 报告（供测试/运维）；已发布后拒绝覆盖重建，且不支持 CXO preview
    admin_user = session.get(User, UUID(ids["admin"]))
    preview_built = admin_wp.admin_build_report(
        AdminReportBuildIn(period_key="2026-W51", scope_type="leader", scope_id="dept-b", report_type="preview"),
        session, admin_user,
    )
    assert preview_built["data"]["status"] == "published"
    with pytest.raises(HTTPException) as http_exc:
        admin_wp.admin_build_report(
            AdminReportBuildIn(period_key="2026-W51", scope_type="leader", scope_id="dept-b", report_type="preview"),
            session, admin_user,
        )
    assert http_exc.value.status_code == 409
    with pytest.raises(HTTPException) as http_exc:
        admin_wp.admin_build_report(
            AdminReportBuildIn(period_key="2026-W51", scope_type="cxo", scope_id="root", report_type="preview"),
            session, admin_user,
        )
    assert http_exc.value.status_code == 422


def test_non_primary_dept_leader_receives_and_reads_reports(db, monkeypatch):
    from types import SimpleNamespace
    from uuid import UUID

    session, ids, period = _prepare_reports_data(db, monkeypatch)
    # leader_a 主部门 dept-a，同时是 dept-b 的负责人（非主部门关系）
    session.add(UserDepartmentRelation(
        crm_user_id="crm-la", user_id=ids["leader_a"], user_name="负责人A",
        department_id="dept-b", is_primary=False, is_leader=True, is_active=True,
    ))
    session.commit()

    sent_ids: list[str] = []

    def fake_recipients(session_, user_ids, recipient_type="weekly_plan"):
        return [{"open_id": f"open-{uid}", "name": uid, "platform": "feishu", "user_id": uid} for uid in user_ids]

    def fake_send_platform(db_session, *, recipient_user_id, **kwargs):
        sent_ids.append(recipient_user_id)
        return {"success": True, "success_count": 1}

    import app.services.platform_notification_service as pns_mod
    monkeypatch.setattr(pns_mod.platform_notification_service, "recipients_from_user_ids", fake_recipients)
    monkeypatch.setattr(pns_mod.platform_notification_service, "send_platform_notification", fake_send_platform)

    scope_b = {"scope_type": "leader", "scope_id": "dept-b", "scope_name": "华南团队"}
    notify_service.run_preview_report(session, period, scope_b, now=SUN_PREVIEW_NOW)
    assert notify_service.run_preview_push(session, period, scope_b, now=SUN_PREVIEW_NOW)["status"] == "sent"
    assert set(sent_ids) == {ids["leader_a"], ids["leader_b"]}

    core.lock_period(session, period, now=LOCK_NOW)
    report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-b", scope_name="华南团队",
        report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
    )
    sent_ids.clear()
    assert notify_service.run_report_push(session, period, "leader", "dept-b", "华南团队", now=PUSH_NOW)["status"] == "sent"
    assert set(sent_ids) == {ids["leader_a"], ids["leader_b"]}

    # 按真实关系解析的 viewer：主部门仍是 dept-a，但可读 dept-b 的 preview 与正式版，列表包含 dept-b
    viewer = core.build_viewer(session, SimpleNamespace(id=UUID(ids["leader_a"]), name="负责人A", is_superuser=False))
    assert viewer.primary_dept_id == "dept-a" and "dept-b" in viewer.leader_dept_ids
    for report_type in ("preview", "formal"):
        detail = report_service.get_report_detail(
            session, viewer, period_key="2026-W51", scope_type="leader", scope_id="dept-b",
            report_type=report_type, now=PUSH_NOW,
        )
        assert detail["scope_id"] == "dept-b"
    mine = report_service.reports_mine(session, viewer, now=PUSH_NOW)
    assert "dept-b" in {i["scope_id"] for i in mine["items"] if i["scope_type"] == "leader"}


def test_roster_counts_members_without_account_and_rebinds_before_lock(db, monkeypatch):
    session, ids = db
    later_account = _uuid()
    inactive = _uuid()
    session.add(User(id=UUID(inactive), email="inactive@example.com", hashed_password="x", is_active=False))
    for crm_id, uid, name, leader, active in (
        ("crm-x", None, "无账号成员", False, True),            # 组架有效成员，但没有系统账号
        ("crm-y", later_account, "后开通成员", False, True),   # 开窗时 users 表还没有该账号
        ("crm-z", inactive, "停用账号成员", False, True),      # 账号已停用
        ("crm-lx", None, "无账号负责人", True, True),
        ("crm-gone", None, "已离职成员", False, False),        # 组架关系无效 = 离职，不进入名单
    ):
        session.add(UserDepartmentRelation(
            crm_user_id=crm_id, user_id=uid, user_name=name,
            department_id="dept-b", is_primary=True, is_leader=leader, is_active=active,
        ))
    session.commit()

    period = _seed_open(db, monkeypatch)
    owners = {o.crm_user_id or o.owner_id: o for o in session.exec(
        select(CRMWeeklyPlanOwner).where(CRMWeeklyPlanOwner.period_id == period.id)
    ).all()}
    assert "crm-gone" not in owners
    no_account = {k for k, o in owners.items() if not o.has_account}
    assert no_account == {"crm-x", "crm-y", "crm-z", "crm-lx"}
    assert owners["crm-x"].owner_id == "crm-x"
    assert period.expected_count == 8
    # 负责人推送只发给有系统账号的负责人
    assert [leader["user_id"] for leader in notify_service.resolve_dept_leaders(session, "dept-b")] == [ids["leader_b"]]

    # 周期中途开通账号：锁定前再次装载名单时自动换绑，可正常填写提交
    session.add(User(id=UUID(later_account), email="later@example.com", hashed_password="x", is_active=True))
    session.commit()
    later_viewer = Viewer(user_id=later_account, name="后开通成员", crm_user_id="crm-y", primary_dept_id="dept-b")
    # 刚开通账号的人直接打开填写页即可看到本人表单（页面装载时换绑）
    from app.services import crm_weekly_plan_form_service as form_service
    detail = form_service.submission_detail(session, later_viewer, period_key="2026-W51", now=SAT_NOW)
    assert detail["owner"]["owner_id"] == later_account and detail["editable"] is True
    rebound = core.find_owner(session, "2026-W51", later_account)
    assert rebound is not None and rebound.has_account and rebound.crm_user_id == "crm-y"
    _submit_user(session, later_viewer, monkeypatch, now=SAT_NOW)

    # 周六提醒只发有账号的未提交者
    reminded: list[str] = []
    monkeypatch.setattr(notify_service, "_resolve_recipients", lambda _s, uids: [{"user_id": u} for u in uids])

    def fake_send(_s, recipients, **kwargs):
        reminded.extend(r["user_id"] for r in recipients)
        return True, ""

    monkeypatch.setattr(notify_service, "_send_scene_message", fake_send)
    notify_service.run_remind(session, period, now=SAT_NOW + timedelta(hours=1))
    assert not {"crm-x", "crm-z", "crm-lx", later_account} & set(reminded)
    assert ids["sales_b"] in reminded

    core.lock_period(session, period, now=LOCK_NOW)
    # 锁定后不再换绑
    session.add(User(id=UUID(_uuid()), email="x2@example.com", hashed_password="x", is_active=True))
    report = report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-b", scope_name="华南团队",
        report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
    )["report"]
    m = report["metric_json"]
    # dept-b：sales_b、leader_b、crm-x、crm-y(已换绑并提交)、crm-z、crm-lx
    assert (m["expected"], m["submitted"], m["missing"]) == (6, 1, 5)
    assert (m["missing_with_account"], m["missing_without_account"]) == (2, 3)
    assert {r["owner_id"] for r in m["missing_owners"] if not r["has_account"]} == {"crm-x", "crm-z", "crm-lx"}
    assert "未开通系统账号 3 人" in report["markdown"]
    assert "未开通系统账号（收不到提醒，需先开通）" in report["markdown"]


def test_any_system_user_can_fill_before_lock_and_is_counted_separately(db, monkeypatch):
    from app.services import crm_weekly_plan_form_service as form_service

    session, ids = db
    period = _seed_open(db, monkeypatch)
    roster_expected = period.expected_count

    # 名单外：管理员（组架里没有部门）与开窗后才入职的新人（组架主部门 dept-b，但不在已生成名单里）
    admin = _viewer(ids, "admin")
    newbie_id = _uuid()
    session.add(User(id=UUID(newbie_id), email="newbie@example.com", hashed_password="x", is_active=True))
    session.commit()
    newbie = Viewer(user_id=newbie_id, name="新人", crm_user_id="crm-new", primary_dept_id="dept-b", primary_dept_name="华南团队")

    detail = form_service.submission_detail(session, admin, period_key="2026-W51", now=SUBMIT_NOW)
    assert detail["editable"] is True and detail["owner"]["in_roster"] is False
    assert detail["owner"]["dept_name"] == "未归属部门"
    assert core.find_owner(session, "2026-W51", ids["admin"]) is None  # 只看不建记录
    mine = form_service.my_submissions(session, newbie, now=SUBMIT_NOW)
    assert [i["period_key"] for i in mine["items"]] == ["2026-W51"] and mine["items"][0]["editable"] is True

    _submit_user(session, admin, monkeypatch)
    _submit_user(session, newbie, monkeypatch, _payload(received_amount=Decimal("88.00")))
    _submit_user(session, _viewer(ids, "sales_b"), monkeypatch)
    extra_admin = core.find_owner(session, "2026-W51", ids["admin"])
    extra_new = core.find_owner(session, "2026-W51", newbie_id)
    assert (extra_admin.in_roster, extra_admin.dept_id) == (False, "")
    assert (extra_new.in_roster, extra_new.dept_id) == (False, "dept-b")
    assert session.get(CRMWeeklyPlanPeriod, period.id).expected_count == roster_expected

    core.lock_period(session, period, now=LOCK_NOW)
    assert session.get(CRMWeeklyPlanPeriod, period.id).expected_count == roster_expected
    # 锁定后名单外且没填过的人只读
    cxo_detail = form_service.submission_detail(session, _viewer(ids, "cxo"), period_key="2026-W51", now=LOCK_NOW)
    assert cxo_detail["editable"] is False and cxo_detail["submission"] is None

    leader_b = report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-b", scope_name="华南团队",
        report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
    )["report"]
    m = leader_b["metric_json"]
    assert (m["expected"], m["submitted"], m["missing"]) == (2, 1, 1)
    assert m["extra_submitted"] == 1 and m["extra_submitted_owners"][0]["owner_id"] == newbie_id
    assert {r["owner_id"]: r["in_roster"] for r in m["members"]}[newbie_id] is False
    assert "名单外提交 1 人（不计入应填 / 已填）：新人" in leader_b["markdown"]

    cxo = report_service.build_and_store_report(
        session, period, scope_type="cxo", scope_id="root", scope_name="组织",
        report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
    )["report"]
    cm = cxo["metric_json"]
    assert cm["expected"] == roster_expected and cm["submitted"] == 1
    assert cm["extra_submitted"] == 2
    assert cm["extra_submitted_owners"] == []
    assert "名单外提交 2 人（不计入应填 / 已填）" in cxo["markdown"]
    assert "未归属部门" in cxo["markdown"]
    assert "运营管理员" not in cxo["markdown"] and "新人" not in cxo["markdown"]
    unassigned = [t for t in cm["balances_by_team"] if t["dept_id"] == ""]
    assert unassigned and unassigned[0]["extra_submitted"] == 1 and unassigned[0]["expected"] == 0


def test_repair_script_resets_only_legacy_report_waiting_tasks(db, monkeypatch, tmp_path, capsys):
    import importlib.util
    import sys
    from pathlib import Path

    session, _ids = db
    _seed_open(db, monkeypatch)
    rows = [
        ("preview_push", "preview_push:2026-W51:leader:dept-a", "failed", 4, "preview 报告尚未生成"),
        ("report_push", "report_push:2026-W51:leader:dept-a", "failed", 3, "正式报告尚未生成"),
        ("report_push", "report_push:2026-W51:cxo:root", "failed", 4, "IM temporary failure"),
        ("preview_push", "preview_push:2026-W51:leader:dept-b", "success", 1, "preview 报告尚未生成"),
    ]
    for task_type, idem, status, attempt, error in rows:
        session.add(CRMWeeklyPlanTaskLog(
            period_key="2026-W51", task_type=task_type, target_id=idem, idem_key=idem,
            status=status, attempt=attempt, error=error,
            started_at=PUSH_NOW, finished_at=PUSH_NOW,
        ))
    session.commit()

    spec = importlib.util.spec_from_file_location(
        "repair_weekly_plan_push_waiting_test", Path("scripts/repair_weekly_plan_data.py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    bind = session.get_bind()
    monkeypatch.setattr(mod, "Session", lambda _engine: Session(bind))
    audit = tmp_path / "repair_push_waiting.jsonl"
    argv = [
        "repair_weekly_plan_data.py", "--action", "reset-report-waiting-pushes",
        "--period-key", "2026-W51", "--reason", "上线前清理历史报告等待记录",
        "--audit-log", str(audit),
    ]
    monkeypatch.setattr(sys, "argv", argv)
    assert mod.main() == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["status"] == "planned" and dry["changes"]["matched_count"] == 2
    assert len(session.exec(select(CRMWeeklyPlanTaskLog)).all()) == 4

    monkeypatch.setattr(sys, "argv", argv + ["--apply"])
    assert mod.main() == 0
    applied = json.loads(capsys.readouterr().out)
    assert applied["status"] == "applied" and applied["changes"]["matched_count"] == 2
    with Session(bind) as check:
        remaining = {row.idem_key: row for row in check.exec(select(CRMWeeklyPlanTaskLog)).all()}
    assert set(remaining) == {
        "report_push:2026-W51:cxo:root",
        "preview_push:2026-W51:leader:dept-b",
    }
    audit_rows = [json.loads(line) for line in audit.read_text().splitlines()]
    assert len(audit_rows) == 2
    assert all(row["action"] == "reset-report-waiting-pushes" for row in audit_rows)


def test_internal_link_rejects_non_expected_and_repair_script_guards(db, monkeypatch, tmp_path):
    import importlib.util
    import sys as _sys
    from pathlib import Path
    from app.api.admin_routes import weekly_plan as admin_wp
    from app.schemas.crm_weekly_plan import AdminLinkIssueIn

    session, ids = db
    period = _seed_open(db, monkeypatch)
    core.exclude_owner(session, "2026-W51", ids["sales_b"], "离职", now=SUBMIT_NOW)
    _submit_user(session, _viewer(ids, "admin"), monkeypatch)  # 名单外自行提交
    admin_user = session.get(User, UUID(ids["admin"]))
    for owner_id in (ids["sales_b"], ids["admin"]):
        with pytest.raises(HTTPException) as exc:
            admin_wp.admin_issue_link(
                AdminLinkIssueIn(period_key="2026-W51", owner_id=owner_id), session, admin_user,
            )
        assert exc.value.status_code == 404

    spec = importlib.util.spec_from_file_location(
        "repair_weekly_plan_data", Path(__file__).resolve().parents[1] / "scripts" / "repair_weekly_plan_data.py",
    )
    repair = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(repair)
    monkeypatch.setattr(repair, "engine", session.get_bind())
    audit = tmp_path / "audit.jsonl"

    def run(*argv):
        monkeypatch.setattr(_sys, "argv", ["repair", "--period-key", "2026-W51", "--audit-log", str(audit), *argv])
        code = repair.main()
        return code, json.loads(audit.read_text().strip().splitlines()[-1])

    core.lock_period(session, period, now=LOCK_NOW)
    code, rec = run("--action", "exclude-owner", "--owner-id", ids["sales_a"], "--reason", "转岗", "--apply")
    assert code == 1 and "locked" in rec["error"]
    session.expire_all()
    assert core.find_owner(session, "2026-W51", ids["sales_a"]).excluded is False

    report_service.build_and_store_report(
        session, period, scope_type="leader", scope_id="dept-a", scope_name="华东团队",
        report_type=REPORT_TYPE_FORMAL, now=LOCK_NOW,
    )
    code, rec = run("--action", "rebuild-report", "--scope-id", "dept-a", "--apply")
    assert code == 1 and "--force-published" in rec["error"] and rec["force_published"] is False
    session.expire_all()
    row = session.exec(select(CRMWeeklyPlanReport).where(CRMWeeklyPlanReport.scope_id == "dept-a")).first()
    assert (row.status, row.version) == ("published", 1)

    code, rec = run("--action", "rebuild-report", "--scope-id", "dept-a", "--force-published", "--apply")
    assert code == 0 and rec["status"] == "applied" and rec["force_published"] is True


def test_weekly_plan_entry_window_live_vs_replay_and_late_open_time(db, monkeypatch):
    from app.services import sales_today_highlights as highlights
    from app.services.crm_weekly_plan_service import get_or_create_config

    session, ids = db
    # 补推历史日期：只读，不补建周期 / 名单
    assert highlights._weekly_plan_entry_window(session, date(2026, 12, 18)) == (False, False, None)
    assert session.exec(select(CRMWeeklyPlanPeriod)).first() is None
    assert highlights._append_weekly_plan_owner_subjects(session, {}, now=OPEN_NOW, live=False) == {}

    # 开窗 10:00 晚于 08:00 推送：周五推送未开窗，周六 08:00 为开窗后首次推送仍算首日
    cfg = get_or_create_config(session)
    cfg.open_time = "10:00"
    session.add(cfg)
    session.commit()
    monkeypatch.setattr(highlights, "_is_live_report_date", lambda d: True)
    tz8 = timezone(timedelta(hours=8))
    for day, expected in (
        (18, (False, False, None)),
        (19, (True, True, "2026-W51")),
        (20, (True, False, "2026-W51")),
    ):
        ref = datetime(2026, 12, day, 8, 0, tzinfo=tz8).astimezone(timezone.utc)
        monkeypatch.setattr(highlights, "_weekly_plan_ref_now", lambda d, ref=ref: ref)
        assert highlights._weekly_plan_entry_window(session, date(2026, 12, day)) == expected

    # 历史补推只读已有名单，不补建
    assert session.exec(select(CRMWeeklyPlanOwner)).first() is None
    highlights._append_weekly_plan_owner_subjects(session, {}, now=ref, live=False)
    assert session.exec(select(CRMWeeklyPlanOwner)).first() is None
    highlights._append_weekly_plan_owner_subjects(session, {}, now=ref, live=True)
    assert session.exec(select(CRMWeeklyPlanOwner)).first() is not None
