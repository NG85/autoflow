"""第二期报告划词评论：例会复盘、例会管理评价、review session 报告、周计划报告（SQLite 内存库）。"""

from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine

from app.api.routes.crm.report_annotations import router as routes
from app.core.config import settings
from app.models.crm_entity_insight import CRMEntityInsight
from app.models.crm_review import CRMReviewAttendee, CRMReviewCxoReport, CRMReviewSession
from app.models.crm_subject_interaction import CRMSubjectInteraction
from app.models.crm_todo_item import CRMTodoItem
from app.models.crm_weekly_plan import CRMWeeklyPlanReport
from app.models.user_department_relation import UserDepartmentRelation
from app.models.user_profile import UserProfile
from app.services.report_annotations.adapters import report_from_insight

LEADER = UUID("11111111-1111-1111-1111-111111111111")
OWNER = UUID("22222222-2222-2222-2222-222222222222")
ADMIN = UUID("33333333-3333-3333-3333-333333333333")
OTHER = UUID("44444444-4444-4444-4444-444444444444")
SUBMITTER = UUID("55555555-5555-5555-5555-555555555555")
NAMES = {LEADER: "负责人", OWNER: "例会负责人", ADMIN: "管理员", OTHER: "路人", SUBMITTER: "提交人"}
OAUTH = {uid: f"oauth-{str(uid)[:4]}" for uid in NAMES}
LOCAL = {oauth: uid for uid, oauth in OAUTH.items()}


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    for model in (
        CRMEntityInsight,
        CRMSubjectInteraction,
        CRMTodoItem,
        CRMReviewSession,
        CRMReviewAttendee,
        CRMReviewCxoReport,
        CRMWeeklyPlanReport,
        UserDepartmentRelation,
        UserProfile,
    ):
        model.__table__.create(engine, checkfirst=True)
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE bi_reports (id INTEGER PRIMARY KEY, report_id TEXT, report_type TEXT, "
                "report_status TEXT, report_name TEXT, report_metadata TEXT, created_by TEXT, updated_at TEXT)"
            )
        )
    monkeypatch.setattr(settings, "REVIEW_REPORT_HOST", "https://sia.example.com")

    from app.repositories.department_mirror import department_mirror_repo
    from app.repositories.user_profile import user_profile_repo
    from app.services.oauth_service import oauth_client

    def profile(_session, user_id):
        uid = UUID(str(user_id))
        return SimpleNamespace(name=NAMES[uid], oauth_user_id=OAUTH[uid]) if uid in NAMES else None

    def profile_by_oauth(_session, oauth_id):
        uid = LOCAL.get(oauth_id)
        return SimpleNamespace(user_id=uid, name=NAMES[uid]) if uid else None

    def names(_session, ids):
        found = {}
        for raw in ids:
            uid = UUID(str(raw))
            if uid in NAMES:
                found[str(uid)] = NAMES[uid]
                found[uid.hex] = NAMES[uid]
        return found

    def roles(*, user_id):
        return {"roles": [{"code": "COMPANY_ADMIN"}]} if UUID(str(user_id)) == ADMIN else {"roles": []}

    monkeypatch.setattr(user_profile_repo, "get_by_user_id", profile)
    monkeypatch.setattr(user_profile_repo, "get_by_oauth_user_id", profile_by_oauth)
    monkeypatch.setattr(user_profile_repo, "get_names_by_user_ids", names)
    monkeypatch.setattr(oauth_client, "query_user_roles_and_permissions", roles)
    monkeypatch.setattr(
        "app.services.department_today_highlights.leader_oauth_id",
        lambda _session, user_id: OAUTH.get(UUID(str(user_id)), ""),
    )
    monkeypatch.setattr(
        department_mirror_repo,
        "get_subtree_department_ids",
        lambda _session, dept: {"dept-a": ["dept-a", "dept-a1"]}.get(dept, [dept]),
    )
    with Session(engine) as session:
        yield session


@pytest.fixture
def sent(monkeypatch):
    from app.services.platform_notification_service import platform_notification_service

    messages: list[tuple[str, str]] = []

    def fake(_session, *, recipient_user_id, message_text):
        messages.append((recipient_user_id, message_text))
        return {"success": True}

    monkeypatch.setattr(platform_notification_service, "send_report_annotation_comment_notification", fake)
    return messages


def _user(uid):
    return SimpleNamespace(id=uid)


def _anchor(field):
    return {"field": field, "quote": "本周重点推进甲客户"}


def _comment(db, user, subject_type, ref, *, field, reply_to_id=None, mentions=()):
    payload = routes.AnnotationCommentCreate(
        id=str(uuid4()),
        subject_type=subject_type,
        ref=ref,
        anchor=None if reply_to_id else _anchor(field),
        reply_to_id=reply_to_id,
        content="请跟进",
        mentions=[{"user_id": str(uid), "name": NAMES[uid]} for uid in mentions],
    )
    return routes.create_report_annotation_comment(db, _user(user), payload)["data"]


def _get(db, user, subject_type, *refs):
    return routes.get_report_annotations(db, _user(user), subject_type=subject_type, ref=list(refs))["data"]


def _status(call) -> int:
    with pytest.raises(HTTPException) as caught:
        call()
    return caught.value.status_code


def _link(message: str) -> str:
    last = message.splitlines()[-1]
    return last if last.startswith("[查看报告]") else ""


# ---- 例会复盘 ----


def _bi_report(db, report_id="rpt-1", *, status="published", owner=OWNER, created_by=SUBMITTER, row_id=None):
    metadata = '{"report_date": "2026-12-20"' + (f', "owner_id": "{OAUTH[owner]}"' if owner else "") + "}"
    db.execute(
        text(
            "INSERT INTO bi_reports (id, report_id, report_type, report_status, report_name, report_metadata, "
            "created_by, updated_at) VALUES (:id, :rid, 'leader_meeting_review', :status, '周例会', :meta, :by, :at)"
        ),
        {
            "id": row_id,
            "rid": report_id,
            "status": status,
            "meta": metadata,
            "by": OAUTH[created_by] if created_by else None,
            "at": "2026-12-20 10:00:00",
        },
    )
    db.commit()


def _relation(db, user, dept, *, leader=False):
    # user_department_relation.user_id 存本地 users.id，不是 oauth id。
    db.add(UserDepartmentRelation(user_id=str(user), crm_user_id=f"crm-{user}", department_id=dept, is_leader=leader))
    db.add(UserProfile(user_id=user, oauth_user_id=OAUTH[user], is_active=True))
    db.commit()


def test_meeting_report_visibility_follows_base_api(db, sent):
    _bi_report(db)
    _relation(db, LEADER, "dept-a", leader=True)
    _relation(db, OWNER, "dept-a1")

    for viewer in (SUBMITTER, OWNER, LEADER, ADMIN):
        assert _get(db, viewer, "bi_report", "rpt-1")["reports"][0]["ref"] == "rpt-1"
    assert _get(db, OTHER, "bi_report", "rpt-1")["reports"] == []
    assert _status(lambda: _comment(db, OTHER, "bi_report", "rpt-1", field="report_content")) == 404
    # 部门负责人（非全局、非提交人）可写，且原文位置落库。
    written = _comment(db, LEADER, "bi_report", "rpt-1", field="report_content")
    assert written["anchor"] == {
        "field": "report_content",
        "quote": "本周重点推进甲客户",
        "prefix": "",
        "suffix": "",
        "start_offset": None,
        "end_offset": None,
    }


def test_unpublished_meeting_report_and_wrong_field(db, sent):
    _bi_report(db, "draft", status="draft")
    _bi_report(db, "rpt-1")
    assert _status(lambda: _comment(db, ADMIN, "bi_report", "draft", field="report_content")) == 404
    assert _status(lambda: _comment(db, ADMIN, "bi_report", "rpt-1", field="detail_text")) == 422


def test_meeting_comment_notifies_owner_then_falls_back_to_submitter(db, sent):
    _bi_report(db)
    _bi_report(db, "no-owner", owner=None)

    data = _get(db, ADMIN, "bi_report", "rpt-1")
    assert data["reports"][0]["default_recipients"] == [{"user_id": str(OWNER), "name": "例会负责人"}]
    main = _comment(db, ADMIN, "bi_report", "rpt-1", field="report_content")
    assert [uid for uid, _ in sent] == [str(OWNER)]
    assert "在例会复盘 周例会 2026-12-20 中给你留了评论" in sent[0][1]
    assert _link(sent[0][1]) == (
        "[查看报告](https://sia.example.com/v2/business/leader-meeting-review/rpt-1"
        f"?date=2026-12-20&comment={main['id']})"
    )

    sent.clear()
    _comment(db, ADMIN, "bi_report", "no-owner", field="report_content")
    assert [uid for uid, _ in sent] == [str(SUBMITTER)]

    sent.clear()
    _comment(db, OWNER, "bi_report", "rpt-1", field="report_content")
    assert sent == []


# ---- 例会管理评价 ----


def _eval(db, unique_id, *, period_key="rpt-1", deleted=0):
    db.add(
        CRMEntityInsight(
            unique_id=unique_id,
            entity_type="USER",
            entity_id=OAUTH[OWNER],
            insight_type="LEADER_MEETING_BEHAVIOR_EVAL",
            period_key=period_key,
            summary="摘要",
            detail_text="全文",
            generated_at=datetime(2026, 12, 24, 8, 0),
            is_deleted=deleted,
        )
    )
    db.commit()


def test_meeting_eval_only_for_global_roles_and_survives_regeneration(db, sent):
    _bi_report(db)
    _eval(db, "eval-old", deleted=1)
    _eval(db, "eval-new")
    old = report_from_insight("eval-old", db.get(CRMEntityInsight, 1))
    new = report_from_insight("eval-new", db.get(CRMEntityInsight, 2))
    assert old.subject_id == new.subject_id
    assert new.fields == ("detail_text",)

    main = _comment(db, ADMIN, "entity_insight", "eval-old", field="detail_text")
    assert sent == []
    assert _get(db, ADMIN, "entity_insight", "eval-new")["reports"][0]["comments"][0]["id"] == main["id"]
    for viewer in (OWNER, SUBMITTER, OTHER):
        assert _get(db, viewer, "entity_insight", "eval-new")["reports"] == []

    _comment(db, ADMIN, "entity_insight", "eval-new", field="detail_text", mentions=[OWNER])
    assert [uid for uid, _ in sent] == [str(OWNER)]
    assert "@管理员在例会管理评价 周例会 2026-12-20 中提到了你" in sent[0][1]
    assert _link(sent[0][1]) == ""


def test_meeting_eval_without_published_report_is_out_of_scope(db, sent):
    _eval(db, "eval-exec", period_key="exec-9")
    assert _status(lambda: _comment(db, ADMIN, "entity_insight", "eval-exec", field="detail_text")) == 404


def test_meeting_eval_link_opens_management_tab(db, sent):
    _bi_report(db)
    _eval(db, "eval-new")
    main = _comment(db, ADMIN, "entity_insight", "eval-new", field="detail_text")
    from app.services.report_annotations.adapters import ReportAccess, resolve_reports

    report = resolve_reports(db, "entity_insight", ["eval-new"])["eval-new"]
    assert ReportAccess(db).build_url(report, main["id"]) == (
        f"https://sia.example.com/v2/business/leader-meeting-review/rpt-1?tab=management&comment={main['id']}"
    )


# ---- review session 报告 ----


def _review(
    db, session_id, *, department_id="dept-a", level="department", report_id=None, leaders=(LEADER,), period="2026-W52"
):
    db.add(
        CRMReviewSession(
            unique_id=session_id,
            department_id=department_id,
            period_type="week",
            period=period,
            t1_time=datetime(2026, 12, 21),
            t2_time=datetime(2026, 12, 22),
            t3_time=datetime(2026, 12, 23),
            t4_time=datetime(2026, 12, 24),
            report_date=date(2026, 12, 24),
            report_year=2026,
            period_start=date(2026, 12, 21),
            period_end=date(2026, 12, 27),
        )
    )
    db.add(
        CRMReviewCxoReport(
            unique_id=report_id or f"{session_id}-report",
            session_id=session_id,
            report_name="销售一部周报",
            report_level=level,
            department_id=department_id,
            period="2026-W52",
            snapshot_date=date(2026, 12, 24),
            report_date=date(2026, 12, 24),
        )
    )
    for uid in (*leaders, OTHER):
        db.add(
            CRMReviewAttendee(
                unique_id=str(uuid4()),
                session_id=session_id,
                user_id=str(uid),
                crm_user_id=f"crm-{uid}",
                is_leader=uid in leaders,
            )
        )
    db.commit()


@pytest.fixture
def review_scope(monkeypatch):
    allowed: dict[UUID, set[str]] = {}

    def resolve(_session, user_id):
        assert isinstance(user_id, UUID)
        depts = allowed.get(user_id, set())
        return SimpleNamespace(can_access_cxo_report=lambda dept: dept in depts)

    monkeypatch.setattr("app.policies.review_session_access.resolve_review_session_view_scope", resolve)
    return allowed


def test_review_department_report_notifies_session_leaders(db, sent, review_scope):
    _review(db, "s-1", leaders=(LEADER, OWNER))
    review_scope.update({ADMIN: {"dept-a"}, LEADER: {"dept-a"}})

    assert _get(db, OTHER, "review_cxo_report", "s-1-report")["reports"] == []
    main = _comment(db, ADMIN, "review_cxo_report", "s-1-report", field="report_content")
    assert sorted(uid for uid, _ in sent) == sorted([str(LEADER), str(OWNER)])
    links = {uid: _link(message) for uid, message in sent}
    assert links[str(LEADER)] == (
        "[查看报告](https://sia.example.com/v2/business/weekly-insight"
        f"?sessionId=s-1&agent=insight&comment={main['id']})"
    )
    assert links[str(OWNER)] == ""

    sent.clear()
    _comment(db, LEADER, "review_cxo_report", "s-1-report", field="report_content")
    assert [uid for uid, _ in sent] == [str(OWNER)]


def test_review_company_report_is_silent_and_reports_do_not_mix(db, sent, review_scope):
    _review(db, "s-co", department_id="__COMPANY__", level="company")
    _review(db, "s-co2", department_id="__COMPANY__", level="company", report_id="s-co-second", period="2026-W51")
    review_scope.update({ADMIN: {"__COMPANY__"}})

    _comment(db, ADMIN, "review_cxo_report", "s-co-report", field="report_content")
    assert sent == []
    data = _get(db, ADMIN, "review_cxo_report", "s-co-report", "s-co-second")
    counts = {item["ref"]: len(item["comments"]) for item in data["reports"]}
    assert counts == {"s-co-report": 1, "s-co-second": 0}


# ---- 周计划报告 ----


def _weekly(db, *, report_type="formal", scope_type="leader", scope_id="dept-a", status="published"):
    row = CRMWeeklyPlanReport(
        period_key="2026-W52",
        scope_type=scope_type,
        scope_id=scope_id,
        scope_name="销售一部",
        report_type=report_type,
        report_key=f"{scope_type}-{report_type}",
        title="",
        markdown="正文",
        status=status,
    )
    db.add(row)
    db.commit()
    return str(row.id)


@pytest.fixture
def weekly_viewers(monkeypatch):
    def build(_session, user):
        uid = UUID(str(user.id))
        return SimpleNamespace(
            is_leader=uid == LEADER,
            leader_scope_dept_ids={"dept-a"} if uid == LEADER else set(),
            is_cxo=False,
            is_admin=uid == ADMIN,
            is_company_wide=uid == ADMIN,
        )

    monkeypatch.setattr("app.services.crm_weekly_plan_service.build_viewer", build)
    monkeypatch.setattr(
        "app.services.crm_weekly_plan_notify_service.resolve_dept_leaders",
        lambda _session, dept: [{"user_id": str(LEADER)}] if dept == "dept-a" else [],
    )


def test_weekly_preview_and_formal_are_separate_threads(db, sent, weekly_viewers):
    preview = _weekly(db, report_type="preview")
    formal = _weekly(db)

    _comment(db, LEADER, "weekly_plan_report", preview, field="markdown")
    data = _get(db, LEADER, "weekly_plan_report", preview, formal)
    counts = {item["ref"]: len(item["comments"]) for item in data["reports"]}
    assert counts == {preview: 1, formal: 0}
    assert _get(db, ADMIN, "weekly_plan_report", preview)["reports"] == []
    assert _status(lambda: _comment(db, LEADER, "weekly_plan_report", formal, field="report_content")) == 422


def test_weekly_department_report_notifies_dept_leader(db, sent, weekly_viewers):
    formal = _weekly(db)
    org = _weekly(db, scope_type="cxo", scope_id="root")
    failed = _weekly(db, scope_id="dept-b", status="failed")

    main = _comment(db, ADMIN, "weekly_plan_report", formal, field="markdown")
    assert [uid for uid, _ in sent] == [str(LEADER)]
    assert "在周计划报告 销售一部 2026-W52 中给你留了评论" in sent[0][1]
    assert _link(sent[0][1]) == (
        "[查看报告](https://sia.example.com/v2/weekly-plan/reports/2026-W52"
        f"?report_type=formal&scope_type=leader&scope_id=dept-a&comment={main['id']})"
    )

    sent.clear()
    _comment(db, ADMIN, "weekly_plan_report", org, field="markdown")
    assert sent == []
    assert _status(lambda: _comment(db, ADMIN, "weekly_plan_report", failed, field="markdown")) == 404
    assert _status(lambda: _comment(db, ADMIN, "weekly_plan_report", "not-a-uuid", field="markdown")) == 404


def test_unknown_subject_type_rejected(db):
    assert _status(lambda: _get(db, ADMIN, "persona_capability", "x")) == 422
