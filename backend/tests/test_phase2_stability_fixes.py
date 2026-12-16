import importlib
import inspect
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from app.api.routes.notification import push_notification_api
from app.permissions.crm_account_scope_translator import translate_crm_account_scope_to_sql
from app.permissions.crm_opportunity_scope_translator import (
    translate_crm_opportunity_scope_to_sql,
)
from app.services.oauth_service import OAuthClient
from app.services.visit_record_card_push_status import VisitRecordCardPushStatus

visit_records_router = importlib.import_module("app.api.routes.crm.visit_records.router")


def test_push_notification_api_is_sync_to_avoid_blocking_event_loop():
    assert not inspect.iscoroutinefunction(push_notification_api)


def test_oauth_query_roles_error_code_not_cached_and_does_not_crash():
    client = OAuthClient(base_url="http://oauth.local")
    uid = uuid4()
    responses = [
        {"code": 500, "result": None},
        {"code": 0, "result": {"roles": ["SALES"], "permissions": ["p:1"]}},
    ]
    calls = []

    def fake_post(**kwargs):
        calls.append(kwargs)
        return responses.pop(0)

    client._post_permission_json = fake_post  # type: ignore[method-assign]

    first = client.query_user_roles_and_permissions(user_id=uid)
    assert first == {"roles": [], "permissions": []}

    second = client.query_user_roles_and_permissions(user_id=uid)
    assert second == {"roles": ["SALES"], "permissions": ["p:1"]}
    assert len(calls) == 2

    # Defensive copy: mutating caller result must not poison cache
    second["roles"].append("POISON")
    third = client.query_user_roles_and_permissions(user_id=uid)
    assert third == {"roles": ["SALES"], "permissions": ["p:1"]}
    assert len(calls) == 2


def test_oauth_get_data_scope_cache_key_includes_crm_user_id():
    client = OAuthClient(base_url="http://oauth.local")
    uid = uuid4()
    calls = []

    def fake_post(**kwargs):
        crm_uid = (kwargs.get("json_body") or {}).get("crm_user_id")
        calls.append(crm_uid)
        return {
            "code": 0,
            "result": {
                "entity": "follow_up",
                "merge": "OR",
                "filters": [{"source": "self_creator", "crm_id": crm_uid or "none"}],
            },
        }

    client._post_permission_json = fake_post  # type: ignore[method-assign]

    r1 = client.get_data_scope(user_id=uid, entity="follow_up", crm_user_id="crm-1")
    r2 = client.get_data_scope(user_id=uid, entity="follow_up", crm_user_id="crm-2")
    r3 = client.get_data_scope(user_id=uid, entity="follow_up", crm_user_id="crm-1")

    assert r1["filters"][0]["crm_id"] == "crm-1"
    assert r2["filters"][0]["crm_id"] == "crm-2"
    assert r3["filters"][0]["crm_id"] == "crm-1"
    assert calls == ["crm-1", "crm-2"]


def test_commit_async_link_visit_commits_before_enqueue_and_marks_failed_on_error(monkeypatch):
    events = []
    status_calls = []

    def fake_update_status(db_session, record_id, status, commit=True):
        status_calls.append((record_id, status, commit))
        events.append(("status", status, commit))

    monkeypatch.setattr(
        visit_records_router,
        "update_visit_record_card_push_status",
        fake_update_status,
    )

    db = MagicMock()
    db.commit.side_effect = lambda: events.append(("commit",))

    def fake_enqueue(record_id, **kwargs):
        events.append(("enqueue", record_id))

    visit_records_router._commit_async_link_visit(db, "rec_1", fake_enqueue)
    assert events == [
        ("status", VisitRecordCardPushStatus.CONTENT_PROCESSING, False),
        ("commit",),
        ("enqueue", "rec_1"),
    ]

    # When enqueue fails, compensate with FAILED status
    events.clear()

    def failing_enqueue(record_id, **kwargs):
        events.append(("enqueue_fail", record_id))
        raise RuntimeError("redis down")

    with pytest.raises(RuntimeError, match="redis down"):
        visit_records_router._commit_async_link_visit(db, "rec_2", failing_enqueue)

    assert events == [
        ("status", VisitRecordCardPushStatus.CONTENT_PROCESSING, False),
        ("commit",),
        ("enqueue_fail", "rec_2"),
        ("status", VisitRecordCardPushStatus.FAILED, True),
    ]


def test_crm_scope_translators_use_boolean_false_for_delete_flag():
    acc = translate_crm_account_scope_to_sql(
        [{"source": "crm_data_authority", "crm_id": "u1"}],
        "OR",
    )
    opp = translate_crm_opportunity_scope_to_sql(
        [{"source": "crm_data_authority", "crm_id": "u1"}],
        "OR",
    )
    assert "d.delete_flag = FALSE" in acc.sql
    assert "d.delete_flag = FALSE" in opp.sql


def test_clear_oauth_cookie_on_legacy_logout_is_idempotent_per_request(monkeypatch):
    from types import SimpleNamespace
    from app.auth import oauth_shadow

    logout_calls = []
    cookie_calls = []

    monkeypatch.setattr(oauth_shadow, "is_legacy_oauth_shadow_enabled", lambda: True)
    monkeypatch.setattr(oauth_shadow, "get_oauth_access_token_from_request", lambda req: "tok-1")
    monkeypatch.setattr(
        oauth_shadow.oauth_session_client,
        "logout",
        lambda token: logout_calls.append(token),
    )
    monkeypatch.setattr(
        oauth_shadow,
        "clear_oauth_access_cookie",
        lambda resp: cookie_calls.append(resp),
    )

    req = SimpleNamespace(state=SimpleNamespace())
    resp = object()

    oauth_shadow.clear_oauth_cookie_on_legacy_logout(req, resp)
    oauth_shadow.clear_oauth_cookie_on_legacy_logout(req, resp)

    assert logout_calls == ["tok-1"]
    assert len(cookie_calls) == 1


@pytest.mark.asyncio
async def test_api_key_orphaned_user_returns_none_without_crashing():
    from types import SimpleNamespace
    from app.auth.api_keys import api_key_manager

    class _FakeResult:
        def first(self):
            return SimpleNamespace(user_id=uuid4())

    class _FakeAsyncSession:
        async def exec(self, stmt):
            return _FakeResult()

        async def get(self, model, pk):
            return None

    user = await api_key_manager.get_active_user_by_raw_api_key(
        _FakeAsyncSession(), "ta-valid-format-key"
    )
    assert user is None


def test_snapshot_cache_repo_for_update_adds_row_lock():
    from app.repositories.crm_review_branch_snapshot import (
        crm_review_opp_branch_snapshot_cache_repo,
    )

    captured = {}

    class _FakeExec:
        def all(self):
            return []

    class _FakeSession:
        def exec(self, stmt):
            captured["stmt"] = stmt
            return _FakeExec()

    crm_review_opp_branch_snapshot_cache_repo.get_by_owner_period_and_snapshot_unique_ids(
        _FakeSession(),
        owner_crm_user_id="crm-1",
        snapshot_period="2026-Q4",
        snapshot_unique_ids=["snap-1"],
        for_update=True,
    )
    assert captured["stmt"]._for_update_arg is not None


def test_document_qa_trigger_moved_to_admin_and_requires_superuser():
    from types import SimpleNamespace
    from fastapi import HTTPException
    from app.api.admin_routes import crm_task as admin_crm_task
    from app.api.routes.crm.models import DocumentQATriggerTaskIn

    documents_router = importlib.import_module("app.api.routes.crm.documents.router")
    admin_paths = {route.path for route in admin_crm_task.router.routes}
    doc_paths = {route.path for route in documents_router.router.routes}

    assert "/crm/document-qa/trigger" in admin_paths
    assert "/crm/document-qa/trigger" not in doc_paths

    normal_user = SimpleNamespace(id=uuid4(), is_superuser=False)
    with pytest.raises(HTTPException) as exc_info:
        admin_crm_task.trigger_document_qa_extract_task(
            object(),
            normal_user,
            DocumentQATriggerTaskIn(document_content_id=123),
        )
    assert exc_info.value.status_code == 403


def test_deprecated_visit_record_endpoints_removed():
    visit_paths = {route.path for route in visit_records_router.router.routes}
    assert "/crm/fenbeitong/checkins" not in visit_paths
    assert "/crm/daily_customer_followups/query" not in visit_paths


def test_user_can_append_chat_enforces_owner_and_anonymous_browser_scope():
    from types import SimpleNamespace
    from app.rag.chat.chat_service import user_can_append_chat

    owner_id = uuid4()
    other_id = uuid4()
    owner = SimpleNamespace(id=owner_id, is_superuser=False)
    other = SimpleNamespace(id=other_id, is_superuser=False)
    superuser = SimpleNamespace(id=uuid4(), is_superuser=True)

    owned_chat = SimpleNamespace(user_id=owner_id, browser_id="b-owner")
    assert user_can_append_chat(owned_chat, owner, "b-any") is True
    assert user_can_append_chat(owned_chat, superuser, "b-any") is True
    assert user_can_append_chat(owned_chat, other, "b-owner") is False
    assert user_can_append_chat(owned_chat, None, "b-owner") is False

    anon_chat = SimpleNamespace(user_id=None, browser_id="b-1")
    assert user_can_append_chat(anon_chat, None, "b-1") is True
    assert user_can_append_chat(anon_chat, None, "b-2") is False
    assert user_can_append_chat(anon_chat, superuser, "b-2") is True

    legacy_anon_chat = SimpleNamespace(user_id=None, browser_id=None)
    assert user_can_append_chat(legacy_anon_chat, None, "b-any") is True


def test_celery_worker_tuning_and_cron_no_retry_on_soft_timeout_or_value_error(monkeypatch):
    from celery.exceptions import SoftTimeLimitExceeded
    from app.celery import app as celery_app
    from app.core.config import settings
    from app.tasks import cron_jobs

    assert celery_app.conf.worker_prefetch_multiplier == 1
    assert (
        celery_app.conf.broker_transport_options["visibility_timeout"]
        > settings.CELERY_DOCUMENT_INDEX_TASK_TIME_LIMIT
    )
    assert cron_jobs.purge_notification_deliveries.ignore_result is True
    assert cron_jobs.create_crm_daily_datasource.ignore_result is True

    retry_called = False

    def _fake_retry(*args, **kwargs):
        nonlocal retry_called
        retry_called = True
        raise AssertionError("retry should not be called")

    monkeypatch.setattr(cron_jobs.generate_crm_daily_statistics, "retry", _fake_retry)
    with pytest.raises(ValueError):
        cron_jobs.generate_crm_daily_statistics.run(report_type="invalid_type")
    assert retry_called is False

    monkeypatch.setattr(
        cron_jobs,
        "_daily_report_types_to_run",
        lambda _: (_ for _ in ()).throw(SoftTimeLimitExceeded()),
    )
    with pytest.raises(SoftTimeLimitExceeded):
        cron_jobs.generate_crm_daily_statistics.run()
    assert retry_called is False
