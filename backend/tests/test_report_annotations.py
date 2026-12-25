"""报告正文划词评论与建任务：标识、读写、幂等、权限和通知（SQLite 内存库）。"""

from __future__ import annotations

import logging
from datetime import datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine

from app.api.routes.crm.report_annotations import router as routes
from app.core.config import settings
from app.models.crm_entity_insight import CRMEntityInsight
from app.models.crm_sales_visit_records import CRMSalesVisitRecord
from app.models.crm_subject_interaction import CRMSubjectInteraction
from app.models.crm_todo_item import CRMTodoItem
from app.services.report_annotations import adapters
from app.services.report_annotations.adapters import report_from_insight
from app.utils.crm_comments import resolve_comment_notify_recipients
from app.utils.push_page_urls import with_comment_param

LEADER = UUID("11111111-1111-1111-1111-111111111111")
RECORDER = UUID("22222222-2222-2222-2222-222222222222")
BOSS = UUID("33333333-3333-3333-3333-333333333333")
OTHER = UUID("44444444-4444-4444-4444-444444444444")
NAMES = {LEADER: "负责人", RECORDER: "记录人", BOSS: "上级", OTHER: "路人"}
ANCHOR = {"field": "detail_text", "quote": "本周重点推进甲客户", "start_offset": 3, "end_offset": 12}


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    for model in (CRMEntityInsight, CRMSubjectInteraction, CRMTodoItem, CRMSalesVisitRecord):
        model.__table__.create(engine, checkfirst=True)
    monkeypatch.setattr(settings, "REVIEW_REPORT_HOST", "https://sia.example.com")

    from app.repositories.user_profile import user_profile_repo

    def profile(_session, user_id):
        name = NAMES.get(UUID(str(user_id)))
        return SimpleNamespace(name=name, oauth_user_id=f"oauth-{str(user_id)[:4]}") if name else None

    def names(_session, ids):
        found = {}
        for raw in ids:
            name = NAMES.get(UUID(str(raw)))
            if name:
                found[str(UUID(str(raw)))] = name
                found[UUID(str(raw)).hex] = name
        return found

    monkeypatch.setattr(user_profile_repo, "get_by_user_id", profile)
    monkeypatch.setattr(user_profile_repo, "get_names_by_user_ids", names)
    monkeypatch.setattr(
        "app.services.department_today_highlights.leader_oauth_id",
        lambda _session, user_id: "oauth-leader" if UUID(str(user_id)) == LEADER else "",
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


def _insight(db, unique_id, *, entity_type, entity_id, insight_type, period_key=None, deleted=0):
    db.add(
        CRMEntityInsight(
            unique_id=unique_id,
            entity_type=entity_type,
            entity_id=entity_id,
            insight_type=insight_type,
            period_key=period_key,
            summary="摘要",
            detail_text="全文",
            generated_at=datetime(2026, 12, 24, 8, 0),
            is_deleted=deleted,
        )
    )
    db.commit()


def _team(db, unique_id="team-1", deleted=0):
    _insight(
        db,
        unique_id,
        entity_type="USER",
        entity_id="oauth-leader",
        insight_type="KEY_DEAL_REVIEW",
        period_key="2026-12-24",
        deleted=deleted,
    )


def _visit(db, unique_id, insight_type, period_key=None):
    _insight(db, unique_id, entity_type="VISIT", entity_id="rec-1", insight_type=insight_type, period_key=period_key)


def _visit_record(db):
    db.add(
        CRMSalesVisitRecord(
            record_id="rec-1",
            recorder_id=str(RECORDER),
            account_id="acc-1",
            account_name="甲客户",
            opportunity_id="opp-1",
            opportunity_name="乙商机",
        )
    )
    db.commit()


def _visit_viewers(monkeypatch, visible: dict):
    """visible: user_id -> 当前视角能看到的 insight_type 集合。"""
    from app.services import visit_record_recap

    monkeypatch.setattr(
        visit_record_recap,
        "resolve_recap_entry",
        lambda _s, _record, user_id, _ctx=None: visit_record_recap.RecapEntry(
            allowed=UUID(str(user_id)) in visible
        ),
    )

    def resolve(_session, *, viewer_user_id, **_kwargs):
        types = visible.get(UUID(str(viewer_user_id))) or set()
        reports = [SimpleNamespace(insight_type=item) for item in types]
        return ("sales", *(reports + [None, None])[:2])

    monkeypatch.setattr(visit_record_recap, "resolve_viewer_recap", resolve)


def _user(uid):
    return SimpleNamespace(id=uid)


def _comment(db, user, ref, *, reply_to_id=None, anchor=ANCHOR, content="请跟进", mentions=(), comment_id=None):
    payload = routes.AnnotationCommentCreate(
        id=comment_id or str(uuid4()),
        subject_type="entity_insight",
        ref=ref,
        anchor=None if reply_to_id else anchor,
        reply_to_id=reply_to_id,
        content=content,
        mentions=[{"user_id": str(uid), "name": NAMES[uid]} for uid in mentions],
    )
    return routes.create_report_annotation_comment(db, _user(user), payload)["data"]


def _patch(db, user, comment_id, ref, *, content, mentions=()):
    payload = routes.AnnotationCommentUpdate(
        subject_type="entity_insight",
        ref=ref,
        content=content,
        mentions=[{"user_id": str(uid), "name": NAMES[uid]} for uid in mentions],
    )
    return routes.update_report_annotation_comment(db, _user(user), comment_id, payload)["data"]


def _get(db, user, *refs):
    return routes.get_report_annotations(db, _user(user), subject_type="entity_insight", ref=list(refs))["data"]


def _status(call) -> int:
    with pytest.raises(HTTPException) as caught:
        call()
    return caught.value.status_code


# ---- 标识 ----


def test_subject_id_ignores_regeneration_and_visit_period_key():
    team_old = SimpleNamespace(entity_type="user", entity_id="o1", insight_type="key_deal_review", period_key="2026-12-24")
    team_new = SimpleNamespace(entity_type="USER", entity_id="o1", insight_type="KEY_DEAL_REVIEW", period_key="2026-12-24")
    assert report_from_insight("a", team_old).subject_id == report_from_insight("b", team_new).subject_id
    assert report_from_insight("a", team_new).subject_id == "USER|o1|KEY_DEAL_REVIEW|2026-12-24"

    before = SimpleNamespace(
        entity_type="VISIT", entity_id="r1", insight_type="VISIT_SALES_PERFORMANCE_SALES_VIEW", period_key="2026-12-01"
    )
    after = SimpleNamespace(
        entity_type="VISIT", entity_id="r1", insight_type="VISIT_SALES_PERFORMANCE_SALES_VIEW", period_key="2026-12-03"
    )
    assert report_from_insight("a", before).subject_id == report_from_insight("b", after).subject_id
    unified = SimpleNamespace(entity_type="VISIT", entity_id="r1", insight_type="POSTVISIT_REVIEW", period_key=None)
    assert report_from_insight("a", unified).subject_id == "VISIT|r1|POSTVISIT_REVIEW"

    cxo = SimpleNamespace(entity_type="DEPARTMENT", entity_id="d1", insight_type="CXO_KEY_DEAL_REVIEW", period_key=None)
    assert report_from_insight("a", cxo).subject_id == "DEPARTMENT|d1|CXO_KEY_DEAL_REVIEW|"

    long = SimpleNamespace(entity_type="USER", entity_id="x" * 300, insight_type="KEY_DEAL_REVIEW", period_key="p")
    assert len(report_from_insight("a", long).subject_id) == 64

    out_of_scope = SimpleNamespace(entity_type="USER", entity_id="o1", insight_type="SOMETHING_ELSE", period_key="p")
    assert report_from_insight("a", out_of_scope) is None
    wrong_entity = SimpleNamespace(entity_type="DEPARTMENT", entity_id="o1", insight_type="KEY_DEAL_REVIEW", period_key="p")
    assert report_from_insight("a", wrong_entity) is None


def test_out_of_scope_insight_returns_404(db, sent):
    _insight(db, "other-1", entity_type="USER", entity_id="oauth-leader", insight_type="LEADER_MEETING_BEHAVIOR_EVAL")
    assert _status(lambda: _comment(db, LEADER, "other-1")) == 404
    assert _get(db, LEADER, "other-1") == {"reports": []}


# ---- 读取与写入 ----


def test_comments_survive_regeneration_and_old_ref_reads_same_thread(db, sent):
    _team(db, "team-old")
    main = _comment(db, LEADER, "team-old")
    db.exec(text("UPDATE crm_entity_insight SET is_deleted = 1 WHERE unique_id = 'team-old'"))
    _team(db, "team-new")

    data = _get(db, LEADER, "team-new", "team-old")
    assert [report["ref"] for report in data["reports"]] == ["team-new"]
    comments = data["reports"][0]["comments"]
    assert [item["id"] for item in comments] == [main["id"]]
    assert comments[0]["anchor"] == {
        "field": "detail_text",
        "quote": "本周重点推进甲客户",
        "prefix": "",
        "suffix": "",
        "start_offset": 3,
        "end_offset": 12,
    }
    assert comments[0]["mentions"] == []
    assert data["reports"][0]["default_recipients"] == []
    assert data["reports"][0]["task_context"] is None


def test_anchor_keeps_source_ref_internally_and_nulls_are_sql_null(db, sent):
    _team(db)
    main = _comment(db, LEADER, "team-1", anchor={"field": "summary", "quote": " 摘要 ", "source_ref": "x", "foo": 1})
    reply = _comment(db, LEADER, "team-1", reply_to_id=main["id"])
    assert main["anchor"] == {
        "field": "summary",
        "quote": "摘要",
        "prefix": "",
        "suffix": "",
        "start_offset": None,
        "end_offset": None,
    }
    stored = db.get(CRMSubjectInteraction, main["id"])
    assert stored.anchor["source_ref"] == "team-1"
    assert "foo" not in stored.anchor
    assert stored.scene == "report_annotation" and stored.todo_id is None
    nulls = db.exec(
        text("SELECT anchor IS NULL, mentions IS NULL FROM crm_subject_interactions WHERE id = :id").bindparams(
            id=reply["id"]
        )
    ).one()
    assert tuple(nulls) == (1, 1)


def test_reply_rules_and_root_comment(db, sent):
    _team(db)
    main = _comment(db, LEADER, "team-1")
    reply = _comment(db, LEADER, "team-1", reply_to_id=main["id"])
    nested = _comment(db, LEADER, "team-1", reply_to_id=reply["id"])
    assert nested["root_comment_id"] == main["id"]
    assert nested["anchor"] is None

    payload = routes.AnnotationCommentCreate(
        id=str(uuid4()), subject_type="entity_insight", ref="team-1", anchor=ANCHOR, reply_to_id=main["id"], content="x"
    )
    assert _status(lambda: routes.create_report_annotation_comment(db, _user(LEADER), payload)) == 422
    no_anchor = routes.AnnotationCommentCreate(id=str(uuid4()), subject_type="entity_insight", ref="team-1", content="x")
    assert _status(lambda: routes.create_report_annotation_comment(db, _user(LEADER), no_anchor)) == 422
    assert _status(lambda: _comment(db, LEADER, "team-1", reply_to_id=str(uuid4()))) == 422


def test_visit_report_rejects_summary_field(db, sent, monkeypatch):
    _visit_record(db)
    _visit(db, "biz-1", "POSTVISIT_REVIEW")
    _visit_viewers(monkeypatch, {RECORDER: {"POSTVISIT_REVIEW"}})
    assert _status(lambda: _comment(db, RECORDER, "biz-1", anchor={"field": "summary", "quote": "a"})) == 422


def test_duplicate_comment_id_returns_original_or_conflict(db, sent):
    _team(db)
    cid = str(uuid4())
    first = _comment(db, LEADER, "team-1", comment_id=cid, mentions=[BOSS])
    again = _comment(db, LEADER, "team-1", comment_id=cid, mentions=[BOSS])
    assert again["id"] == first["id"]
    assert len(sent) == 1
    assert _status(lambda: _comment(db, LEADER, "team-1", comment_id=cid, content="改过", mentions=[BOSS])) == 409
    assert _status(lambda: _comment(db, LEADER, "team-1", comment_id=cid, mentions=[OTHER])) == 409
    changed_anchor = {**ANCHOR, "quote": "另一段"}
    assert _status(lambda: _comment(db, LEADER, "team-1", comment_id=cid, anchor=changed_anchor, mentions=[BOSS])) == 409


def test_unviewable_report_is_hidden_and_not_writable(db, sent):
    _team(db)
    assert _get(db, OTHER, "team-1") == {"reports": []}
    assert _status(lambda: _comment(db, OTHER, "team-1")) == 404


def test_query_failure_returns_503(db, sent, monkeypatch):
    _team(db)
    _comment(db, LEADER, "team-1")
    from app.services.report_annotations import service

    def boom(*_args, **_kwargs):
        raise adapters.ReportAnnotationUnavailable("down")

    monkeypatch.setattr(service, "_load_rows", boom)
    assert _status(lambda: _get(db, LEADER, "team-1")) == 503


def test_author_name_query_failure_returns_503(db, sent, monkeypatch):
    _team(db)
    main = _comment(db, LEADER, "team-1")
    row = db.get(CRMSubjectInteraction, main["id"])
    row.author = ""
    db.add(row)
    db.commit()
    from app.repositories.user_profile import user_profile_repo

    def broken(*_args, **_kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(user_profile_repo, "get_names_by_user_ids", broken)
    assert _status(lambda: _get(db, LEADER, "team-1")) == 503


def test_recipient_names_query_failure_returns_503(db, sent, monkeypatch):
    _visit_record(db)
    _visit(db, "biz-1", "POSTVISIT_REVIEW")
    _visit_viewers(monkeypatch, {BOSS: {"POSTVISIT_REVIEW"}})
    from app.repositories.user_profile import user_profile_repo

    def broken(*_args, **_kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(user_profile_repo, "get_names_by_user_ids", broken)
    assert _status(lambda: _get(db, BOSS, "biz-1")) == 503


def test_visit_insight_query_failure_returns_503(db, sent, monkeypatch):
    _visit_record(db)
    _visit(db, "biz-1", "POSTVISIT_REVIEW")
    from app.services import visit_record_recap

    monkeypatch.setattr(
        visit_record_recap,
        "resolve_recap_entry",
        lambda *_a, **_k: visit_record_recap.RecapEntry(allowed=True, can_see_visit=True),
    )

    def broken(*_args, **_kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(visit_record_recap, "load_visit_record_insights_by_view", broken)
    assert _status(lambda: _get(db, RECORDER, "biz-1")) == 503


# ---- 修改 ----


def test_patch_rules(db, sent, monkeypatch):
    _team(db)
    _team(db, "team-2")
    db.exec(text("UPDATE crm_entity_insight SET period_key = '2026-12-25' WHERE unique_id = 'team-2'"))
    db.commit()
    main = _comment(db, LEADER, "team-1", mentions=[BOSS])
    sent.clear()

    assert _status(lambda: _patch(db, LEADER, main["id"], "team-2", content="x")) == 404
    assert _status(lambda: _patch(db, OTHER, main["id"], "team-1", content="x")) == 404

    same = _patch(db, LEADER, main["id"], "team-1", content="请跟进", mentions=[BOSS])
    assert same["content"] == "请跟进" and sent == []

    edited = _patch(db, LEADER, main["id"], "team-1", content="请尽快跟进", mentions=[BOSS])
    assert edited["mentions"] == [{"user_id": str(BOSS), "name": "上级"}]
    assert edited["anchor"]["quote"] == ANCHOR["quote"]
    assert [uid for uid, _ in sent] == [str(BOSS)]
    assert "（编辑过）" in sent[0][1].splitlines()[0]


def test_patch_mention_name_only_updates_without_notification(db, sent):
    _team(db)
    main = _comment(db, LEADER, "team-1", mentions=[BOSS])
    sent.clear()
    payload = routes.AnnotationCommentUpdate(
        subject_type="entity_insight",
        ref="team-1",
        content="请跟进",
        mentions=[{"user_id": str(BOSS), "name": "上级新名"}],
    )
    updated = routes.update_report_annotation_comment(db, _user(LEADER), main["id"], payload)["data"]
    assert updated["mentions"] == [{"user_id": str(BOSS), "name": "上级新名"}]
    assert db.get(CRMSubjectInteraction, main["id"]).mentions == [{"user_id": str(BOSS), "name": "上级新名"}]
    assert sent == []


def test_anchor_prefix_suffix_accept_null(db, sent):
    _team(db)
    data = _comment(db, LEADER, "team-1", anchor={**ANCHOR, "prefix": None, "suffix": None})
    assert data["anchor"]["prefix"] == ""
    assert data["anchor"]["suffix"] == ""


def test_cycle_reply_root_is_consistent(db, sent):
    from app.services.report_annotations import service

    _team(db)
    report = service.resolve_reports(db, "entity_insight", ["team-1"])["team-1"]
    first_id = str(UUID("55555555-5555-5555-5555-555555555555"))
    second_id = str(UUID("66666666-6666-6666-6666-666666666666"))
    for row_id, parent_id in ((first_id, second_id), (second_id, first_id)):
        db.add(
            CRMSubjectInteraction(
                id=row_id,
                subject_type="entity_insight",
                subject_id=report.subject_id,
                kind="comment",
                scene="report_annotation",
                reply_to_id=parent_id,
                author_id=str(LEADER),
                author="负责人",
                content="循环",
                created_at=datetime(2026, 12, 24, 9, 0),
            )
        )
    db.commit()
    comments = _get(db, LEADER, "team-1")["reports"][0]["comments"]
    assert len(comments) == 2
    assert comments[0]["root_comment_id"] == comments[1]["root_comment_id"]


def test_other_scene_rows_ignored(db, sent):
    from app.services.report_annotations import service

    _team(db)
    report = service.resolve_reports(db, "entity_insight", ["team-1"])["team-1"]
    db.add(
        CRMSubjectInteraction(
            id=str(UUID("77777777-7777-7777-7777-777777777777")),
            subject_type="entity_insight",
            subject_id=report.subject_id,
            kind="comment",
            scene="other",
            author_id=str(LEADER),
            author="负责人",
            content="别处",
            created_at=datetime(2026, 12, 24, 9, 0),
        )
    )
    db.commit()
    assert _get(db, LEADER, "team-1")["reports"][0]["comments"] == []


def test_whitespace_mentions_rejected():
    for mention in ({"user_id": "   ", "name": "张三"}, {"user_id": "u1", "name": "   "}):
        with pytest.raises(ValidationError):
            routes.AnnotationCommentCreate(
                id=str(uuid4()),
                subject_type="entity_insight",
                ref="team-1",
                anchor=ANCHOR,
                content="请跟进",
                mentions=[mention],
            )


def test_patch_other_users_comment_is_forbidden(db, sent, monkeypatch):
    _visit_record(db)
    _visit(db, "biz-1", "POSTVISIT_REVIEW")
    _visit_viewers(monkeypatch, {RECORDER: {"POSTVISIT_REVIEW"}, BOSS: {"POSTVISIT_REVIEW"}})
    main = _comment(db, BOSS, "biz-1")
    assert _status(lambda: _patch(db, RECORDER, main["id"], "biz-1", content="x")) == 403


# ---- 通知 ----


def test_visit_business_comment_without_mention_notifies_recorder_with_link(db, sent, monkeypatch):
    _visit_record(db)
    _visit(db, "biz-1", "POSTVISIT_REVIEW")
    _visit_viewers(monkeypatch, {RECORDER: {"POSTVISIT_REVIEW"}, BOSS: {"POSTVISIT_REVIEW"}})

    data = _get(db, BOSS, "biz-1")
    assert data["reports"][0]["default_recipients"] == [{"user_id": str(RECORDER), "name": "记录人"}]
    assert data["reports"][0]["task_context"]["opportunity_name"] == "乙商机"

    main = _comment(db, BOSS, "biz-1")
    assert [uid for uid, _ in sent] == [str(RECORDER)]
    lines = sent[0][1].splitlines()
    assert lines[0] == "新评论"
    assert lines[1] == "@上级在拜访复盘 甲客户  乙商机 中给你留了评论"
    assert "原文：本周重点推进甲客户" in lines
    assert lines[-1] == (
        f"[查看报告](https://sia.example.com/v2/behavior/rec-1/recap?tab=business&comment={main['id']})"
    )

    sent.clear()
    _comment(db, RECORDER, "biz-1")
    assert sent == []


def test_leader_performance_comment_skips_recorder_and_mention_has_no_link(db, sent, monkeypatch):
    _visit_record(db)
    _visit(db, "perf-lead", "VISIT_SALES_PERFORMANCE_LEADER_VIEW")
    _visit_viewers(monkeypatch, {BOSS: {"VISIT_SALES_PERFORMANCE_LEADER_VIEW"}})

    _comment(db, BOSS, "perf-lead")
    assert sent == []
    _comment(db, BOSS, "perf-lead", mentions=[RECORDER])
    assert [uid for uid, _ in sent] == [str(RECORDER)]
    assert "查看报告" not in sent[0][1]
    assert "提到了你" in sent[0][1]


def test_mention_overrides_default_and_self_mention_counts_as_none(db, sent, monkeypatch):
    _visit_record(db)
    _visit(db, "biz-1", "POSTVISIT_REVIEW")
    _visit_viewers(monkeypatch, {RECORDER: {"POSTVISIT_REVIEW"}, BOSS: {"POSTVISIT_REVIEW"}})

    _comment(db, BOSS, "biz-1", mentions=[OTHER])
    assert [uid for uid, _ in sent] == [str(OTHER)]
    sent.clear()
    _comment(db, BOSS, "biz-1", mentions=[BOSS])
    assert [uid for uid, _ in sent] == [str(RECORDER)]


def test_reply_notifies_parent_author_and_mentions_once(db, sent, monkeypatch):
    _visit_record(db)
    _visit(db, "biz-1", "POSTVISIT_REVIEW")
    _visit_viewers(monkeypatch, {RECORDER: {"POSTVISIT_REVIEW"}, BOSS: {"POSTVISIT_REVIEW"}})
    main = _comment(db, RECORDER, "biz-1", mentions=[BOSS])
    sent.clear()

    _comment(db, BOSS, "biz-1", reply_to_id=main["id"], mentions=[OTHER, RECORDER])
    assert sorted(uid for uid, _ in sent) == sorted([str(RECORDER), str(OTHER)])
    by_user = dict(sent)
    assert "回复了你的评论" in by_user[str(RECORDER)]
    assert "提到了你" in by_user[str(OTHER)]
    assert "评论：请跟进" in by_user[str(OTHER)]
    assert "原文：本周重点推进甲客户" in by_user[str(OTHER)]

    sent.clear()
    _comment(db, RECORDER, "biz-1", reply_to_id=main["id"])
    assert sent == []


def test_team_comment_without_mention_is_silent(db, sent):
    _team(db)
    main = _comment(db, LEADER, "team-1")
    assert sent == []
    _comment(db, LEADER, "team-1", mentions=[BOSS])
    assert [uid for uid, _ in sent] == [str(BOSS)]
    body = sent[0][1]
    assert "@负责人在团队今日重点 重点商机 2026-12-24 中提到了你" in body
    assert "查看报告" not in body
    assert main["id"]


def test_one_failed_recipient_does_not_block_others(db, sent, monkeypatch):
    from app.services.platform_notification_service import platform_notification_service

    _team(db)
    delivered = []

    def flaky(_session, *, recipient_user_id, message_text):
        if recipient_user_id == str(BOSS):
            raise RuntimeError("im down")
        delivered.append(recipient_user_id)
        return {"success": True}

    monkeypatch.setattr(platform_notification_service, "send_report_annotation_comment_notification", flaky)
    saved = _comment(db, LEADER, "team-1", mentions=[BOSS, OTHER])
    assert delivered == [str(OTHER)]
    assert db.get(CRMSubjectInteraction, saved["id"]) is not None


def test_failed_notification_result_logged_as_not_sent(db, monkeypatch, caplog):
    from app.services.platform_notification_service import platform_notification_service

    _team(db)
    called = []

    def rejected(_session, *, recipient_user_id, message_text):
        called.append(recipient_user_id)
        return {"success": False, "message": "recipient has no oauth open_id"}

    monkeypatch.setattr(platform_notification_service, "send_report_annotation_comment_notification", rejected)
    with caplog.at_level(logging.WARNING):
        _comment(db, LEADER, "team-1", mentions=[BOSS])
    assert called == [str(BOSS)]
    assert "报告评论提醒未发送" in caplog.text
    assert "报告评论提醒已发送" not in caplog.text


# ---- 任务 ----


def _todo(db, unique_id, *, creator_id=None, owner_id=None, deleted=False):
    db.add(
        CRMTodoItem(
            unique_id=unique_id,
            title="跟进甲客户",
            owner_id=owner_id,
            owner_name="负责人",
            creator_id=creator_id,
            status="PENDING",
            is_deleted=deleted,
        )
    )
    db.commit()


def _attach(db, user, todo_id, anchor=ANCHOR):
    payload = routes.AnnotationTaskLink(subject_type="entity_insight", ref="team-1", todo_id=todo_id, anchor=anchor)
    return routes.link_report_annotation_task(db, _user(user), payload)["data"]


def test_task_attach_ownership_idempotency_and_deleted(db, sent):
    _team(db)
    _todo(db, "t-creator", creator_id=LEADER.hex)
    _todo(db, "t-owner", owner_id="oauth-leader")
    _todo(db, "t-other", creator_id=str(OTHER), owner_id=str(OTHER))
    _todo(db, "t-deleted", creator_id=str(LEADER), deleted=True)

    first = _attach(db, LEADER, "t-creator")
    assert first["title"] == "跟进甲客户" and first["is_deleted"] is False
    again = _attach(db, LEADER, "t-creator", anchor={**ANCHOR, "quote": "别的原文"})
    assert again["anchor"]["quote"] == ANCHOR["quote"]
    assert _attach(db, LEADER, "t-owner")["unique_id"] == "t-owner"
    assert _status(lambda: _attach(db, LEADER, "t-other")) == 403
    assert _status(lambda: _attach(db, LEADER, "t-deleted")) == 422
    assert _status(lambda: _attach(db, LEADER, "t-missing")) == 422

    db.exec(text("UPDATE crm_todo_items SET is_deleted = 1 WHERE unique_id = 't-owner'"))
    db.commit()
    tasks = _get(db, LEADER, "team-1")["reports"][0]["tasks"]
    assert [(item["unique_id"], item["is_deleted"]) for item in tasks] == [("t-creator", False), ("t-owner", True)]
    assert tasks[1]["title"] is None and tasks[1]["anchor"]["quote"] == ANCHOR["quote"]


# ---- 字段校验 ----


def test_payload_validation():
    base = {"id": str(uuid4()), "subject_type": "entity_insight", "ref": "r", "content": "x"}
    with pytest.raises(ValidationError):
        routes.AnnotationCommentCreate(**{**base, "id": "not-a-uuid"})
    with pytest.raises(ValidationError):
        routes.AnnotationCommentCreate(**{**base, "content": "x" * 2001})
    routes.AnnotationCommentCreate(**{**base, "content": "x" * 2000})
    with pytest.raises(ValidationError):
        routes.AnnotationCommentCreate(**{**base, "content": "   "})
    mentions = [{"user_id": str(uuid4()), "name": "人"} for _ in range(51)]
    with pytest.raises(ValidationError):
        routes.AnnotationCommentCreate(**{**base, "mentions": mentions})
    routes.AnnotationCommentCreate(**{**base, "mentions": mentions[:50]})
    with pytest.raises(ValidationError):
        routes.AnnotationCommentCreate(**{**base, "mentions": [{"user_id": "u", "name": "x" * 65}]})
    with pytest.raises(ValidationError):
        routes.AnnotationCommentUpdate(subject_type="entity_insight", ref="r", content="x" * 2001)

    anchor = {"field": "detail_text", "quote": "x" * 1000}
    routes.AnnotationAnchor(**anchor)
    for bad in (
        {**anchor, "quote": "x" * 1001},
        {**anchor, "quote": "  "},
        {**anchor, "prefix": "x" * 65},
        {**anchor, "start_offset": 1},
        {**anchor, "start_offset": -1, "end_offset": 2},
        {**anchor, "start_offset": 5, "end_offset": 5},
    ):
        with pytest.raises(ValidationError):
            routes.AnnotationAnchor(**bad)


def test_get_ref_limits(db):
    assert _status(lambda: _get(db, LEADER, *[f"r{i}" for i in range(51)])) == 422
    assert _get(db, LEADER, *(["r1"] * 60)) == {"reports": []}
    assert _status(
        lambda: routes.get_report_annotations(db, _user(LEADER), subject_type="persona_capability", ref=["r"])
    ) == 422


# ---- 工具函数 ----


def test_notify_recipients_support_multiple_defaults():
    assert resolve_comment_notify_recipients(
        specified=[], current_user_id="me", default_user_ids=["a", "me", "b", "a"]
    ) == ["a", "b"]
    assert resolve_comment_notify_recipients(specified=["c"], current_user_id="me", default_user_ids=["a"]) == ["c"]
    assert resolve_comment_notify_recipients(default_user_id="a", current_user_id="me") == ["a"]


def test_with_comment_param():
    assert with_comment_param("https://h/p?date=1", "c-1") == "https://h/p?date=1&comment=c-1"
    assert with_comment_param("https://h/p", "c-1") == "https://h/p?comment=c-1"
    assert with_comment_param("", "c-1") == ""
