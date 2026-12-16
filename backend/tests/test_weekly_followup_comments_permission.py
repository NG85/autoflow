import importlib
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.api.routes.crm.models import (
    CRMComment,
    SaveWeeklyFollowupCommentsIn,
    WeeklyFollowupTriggerTaskIn,
)

wf_router = importlib.import_module("app.api.routes.crm.weekly_followup.router")


def _make_entity(**overrides):
    defaults = {
        "id": uuid4(),
        "owner_user_id": str(uuid4()),
        "department_id": "dept-a",
        "department_name": "华东一组",
        "comments": [],
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _make_user(user_id=None, name="测试用户"):
    return SimpleNamespace(id=user_id or uuid4(), name=name)


def test_mentioned_user_without_record_permission_can_reply(monkeypatch):
    mentioned_user = _make_user()
    entity = _make_entity(
        comments=[
            {
                "id": "c1",
                "author_id": str(uuid4()),
                "author": "主管",
                "content": "@小王 帮忙补充一下",
                "type": "comment",
                "mentioned_user_ids": [str(mentioned_user.id)],
            }
        ]
    )

    def should_not_call(*args, **kwargs):
        raise AssertionError("mentioned participant should pass fast-path without team lookup")

    monkeypatch.setattr(wf_router, "_can_view_weekly_followup", should_not_call)

    assert wf_router._can_comment_on_weekly_followup_entity(object(), mentioned_user, entity) is True


def test_owner_can_comment_on_own_entity(monkeypatch):
    owner = _make_user()
    entity = _make_entity(owner_user_id=str(owner.id))

    def should_not_call(*args, **kwargs):
        raise AssertionError("owner should pass fast-path without team lookup")

    monkeypatch.setattr(wf_router, "_can_view_weekly_followup", should_not_call)

    assert wf_router._can_comment_on_weekly_followup_entity(object(), owner, entity) is True


def test_company_admin_can_comment_on_any_entity(monkeypatch):
    admin = _make_user()
    entity = _make_entity(department_id="dept-other", department_name="其他部门")

    monkeypatch.setattr(
        wf_router,
        "_can_view_weekly_followup",
        lambda db, u: (True, True, None, None),
    )

    assert wf_router._can_comment_on_weekly_followup_entity(object(), admin, entity) is True


def test_team_leader_can_comment_on_subtree_but_not_other_department(monkeypatch):
    leader = _make_user()
    monkeypatch.setattr(
        wf_router,
        "_can_view_weekly_followup",
        lambda db, u: (True, False, "dept-parent", "大区"),
    )
    monkeypatch.setattr(
        wf_router.department_mirror_repo,
        "get_subtree_department_ids",
        lambda db, dept_id: ["dept-parent", "dept-child"],
    )

    child_entity = _make_entity(department_id="dept-child", department_name="子团队")
    other_entity = _make_entity(department_id="dept-other", department_name="无关团队")

    assert wf_router._can_comment_on_weekly_followup_entity(object(), leader, child_entity) is True
    assert wf_router._can_comment_on_weekly_followup_entity(object(), leader, other_entity) is False


def test_unrelated_user_cannot_comment(monkeypatch):
    stranger = _make_user()
    entity = _make_entity(
        comments=[
            {
                "id": "c1",
                "author_id": str(uuid4()),
                "content": "内部评论",
                "type": "comment",
                "mentioned_user_ids": [str(uuid4())],
            }
        ]
    )
    monkeypatch.setattr(
        wf_router,
        "_can_view_weekly_followup",
        lambda db, u: (False, False, "dept-other", "其他部门"),
    )

    assert wf_router._can_comment_on_weekly_followup_entity(object(), stranger, entity) is False


def test_save_weekly_followup_comments_rejects_unauthorized_user_with_403(monkeypatch):
    stranger = _make_user()
    entity = _make_entity()

    class _FakeExecResult:
        def __init__(self, row):
            self._row = row

        def first(self):
            return self._row

    class _FakeSession:
        def __init__(self, row):
            self._row = row
            self.last_stmt = None
            self.committed = False

        def exec(self, stmt):
            self.last_stmt = stmt
            return _FakeExecResult(self._row)

        def commit(self):
            self.committed = True

    db = _FakeSession(entity)
    monkeypatch.setattr(wf_router, "_can_comment_on_weekly_followup_entity", lambda s, u, e: False)

    payload = SaveWeeklyFollowupCommentsIn(
        comments=[CRMComment(content="越权评论", type="comment")],
    )

    with pytest.raises(HTTPException) as exc_info:
        wf_router.save_weekly_followup_comments(db, stranger, entity.id, payload)

    assert exc_info.value.status_code == 403
    assert db.committed is False
    # Verify row lock is requested to prevent lost updates
    assert db.last_stmt is not None and db.last_stmt._for_update_arg is not None


def test_trigger_weekly_followup_summary_rejects_non_superuser():
    from app.api.admin_routes import crm_task as admin_crm_task

    normal_user = SimpleNamespace(id=uuid4(), name="普通用户", is_superuser=False)

    with pytest.raises(HTTPException) as exc_info:
        admin_crm_task.trigger_weekly_followup_summary_task(
            object(),
            normal_user,
            WeeklyFollowupTriggerTaskIn(),
        )

    assert exc_info.value.status_code == 403


def test_trigger_leader_engagement_rejects_non_superuser():
    from app.api.admin_routes import crm_task as admin_crm_task

    normal_user = SimpleNamespace(id=uuid4(), name="普通用户", is_superuser=False)

    with pytest.raises(HTTPException) as exc_info:
        admin_crm_task.trigger_weekly_followup_leader_engagement_report_task(
            normal_user,
            WeeklyFollowupTriggerTaskIn(),
        )

    assert exc_info.value.status_code == 403


def test_trigger_routes_live_under_admin_crm_task():
    from app.api.admin_routes import crm_task as admin_crm_task

    admin_paths = {route.path for route in admin_crm_task.router.routes}
    wf_paths = {route.path for route in wf_router.router.routes}

    assert "/crm/weekly-followup/trigger" in admin_paths
    assert "/crm/weekly-followup/leader-engagement/trigger" in admin_paths
    assert "/crm/weekly-followup/trigger" not in wf_paths
    assert "/crm/weekly-followup/leader-engagement/trigger" not in wf_paths
