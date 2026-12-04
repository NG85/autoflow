"""拜访卡片：入队失败置 failed，不再本地兜底推卡；failed 记录可手动重新入队。"""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from app.core.config import settings
from app.crm import save_engine
from app.services.visit_record_card_push_status import VisitRecordCardPushStatus as Status

SAVED = settings.ALDEBARAN_VISIT_RECORD_MESSAGE_TYPE
REVISED = settings.ALDEBARAN_VISIT_RECORD_REVISED_MESSAGE_TYPE


@pytest.fixture
def statuses():
    record: list = []
    revision: list = []
    with patch(
        "app.services.visit_record_card_push_status.update_visit_record_card_push_status",
        side_effect=lambda _s, record_id, status, commit=True: record.append(status),
    ), patch.object(
        save_engine,
        "_update_revision_card_push_status",
        side_effect=lambda _s, record_id, revision_seq, status: (
            revision.append((revision_seq, status)) if revision_seq is not None else None
        ),
    ):
        yield SimpleNamespace(record=record, revision=revision)


def test_post_process_flag_removed():
    assert not hasattr(settings, "ALDEBARAN_VISIT_RECORD_POST_PROCESS_ENABLED")
    assert not hasattr(save_engine, "fallback_push_visit_record_card")


def test_saved_enqueue_success_awaits_callback(statuses):
    with patch("app.services.aldebaran_service.aldebaran_client") as client:
        assert save_engine.notify_aldebaran_visit_record_saved("r1", db_session=MagicMock()) is True
    client.trigger_visit_record_post_process.assert_called_once()
    assert statuses.record == [Status.PENDING, Status.AWAITING_CALLBACK]


def test_saved_enqueue_failure_marks_failed_without_local_push(statuses, caplog):
    with patch("app.services.aldebaran_service.aldebaran_client") as client, patch.object(
        save_engine, "push_visit_record_message"
    ) as local_push:
        client.trigger_visit_record_post_process.side_effect = RuntimeError("HTTP 503")
        assert save_engine.notify_aldebaran_visit_record_saved("r1", db_session=MagicMock()) is False
    local_push.assert_not_called()
    assert statuses.record == [Status.PENDING, Status.FAILED]
    assert any(
        save_engine.VISIT_CARD_ENQUEUE_FAILED in rec.getMessage() and "record_id=r1" in rec.getMessage()
        for rec in caplog.records
    )


def test_revised_enqueue_failure_marks_revision_failed(statuses):
    with patch("app.services.aldebaran_service.aldebaran_client") as client:
        client.trigger_visit_record_post_process.side_effect = RuntimeError("timeout")
        ok = save_engine.notify_aldebaran_visit_record_revised(
            "r1",
            revision_seq=3,
            revised_by_user_id="u1",
            changes=[],
            db_session=MagicMock(),
        )
    assert ok is False
    assert statuses.record == [Status.PENDING, Status.FAILED]
    assert statuses.revision == [(3, Status.PENDING), (3, Status.FAILED)]


def _session_with_record(card_push_status):
    session = MagicMock()
    row = None
    if card_push_status is not None:
        row = SimpleNamespace(
            card_push_status=card_push_status,
            last_modified_time=datetime(2026, 12, 1, 10, 0),
        )
    session.exec.return_value.first.return_value = row
    return session


def _revisions(*items):
    return patch(
        "app.repositories.visit_record_revisions.visit_record_revisions_repo.list_by_record_id",
        return_value=[
            SimpleNamespace(revision_seq=seq, card_push_status=status, revised_by_id="u9", changes=[{"f": 1}])
            for seq, status in items
        ],
    )


@pytest.mark.parametrize(
    "status,reason",
    [(None, "not_found"), (Status.PUSHED, "not_failed"), (Status.AWAITING_CALLBACK, "not_failed")],
)
def test_requeue_rejects_missing_or_not_failed(status, reason):
    with patch("app.services.aldebaran_service.aldebaran_client") as client, _revisions():
        result = save_engine.requeue_visit_record_card("r1", db_session=_session_with_record(status))
    assert result["requeued"] is False
    assert result["reason"] == reason
    client.trigger_visit_record_post_process.assert_not_called()


def test_requeue_saved_event_uses_fresh_dedupe_key(statuses):
    with patch("app.services.aldebaran_service.aldebaran_client") as client, _revisions(
        (1, Status.PUSHED)
    ):
        first = save_engine.requeue_visit_record_card("r1", db_session=_session_with_record(Status.FAILED))
        second = save_engine.requeue_visit_record_card("r1", db_session=_session_with_record(Status.FAILED))
    assert first["requeued"] is True
    assert first["message_type"] == SAVED
    assert first["card_push_status"] == Status.AWAITING_CALLBACK
    keys = [c.kwargs["dedupe_key"] for c in client.trigger_visit_record_post_process.call_args_list]
    assert all(key.startswith(f"{SAVED}:r1:requeue:") for key in keys)
    assert keys[0] != keys[1]
    assert client.trigger_visit_record_post_process.call_args.kwargs["message_type"] is None


def test_requeue_failed_revision_resends_revised_event(statuses):
    with patch("app.services.aldebaran_service.aldebaran_client") as client, _revisions(
        (1, Status.PUSHED), (2, Status.FAILED)
    ):
        result = save_engine.requeue_visit_record_card("r1", db_session=_session_with_record(Status.FAILED))
    kwargs = client.trigger_visit_record_post_process.call_args.kwargs
    assert result["requeued"] is True
    assert result["revision_seq"] == 2
    assert kwargs["message_type"] == REVISED
    assert kwargs["payload"] == {
        "record_id": "r1",
        "revision_seq": 2,
        "revised_by_user_id": "u9",
        "changes": [{"f": 1}],
    }
    assert kwargs["dedupe_key"].startswith(f"{REVISED}:r1:rev:2:requeue:")
    assert statuses.revision == [(2, Status.PENDING), (2, Status.AWAITING_CALLBACK)]


def test_requeue_enqueue_failure_stays_failed(statuses):
    with patch("app.services.aldebaran_service.aldebaran_client") as client, _revisions():
        client.trigger_visit_record_post_process.side_effect = RuntimeError("down")
        result = save_engine.requeue_visit_record_card("r1", db_session=_session_with_record(Status.FAILED))
    assert result == {
        "requeued": False,
        "reason": "enqueue_failed",
        "message_type": SAVED,
        "revision_seq": None,
        "card_push_status": Status.FAILED,
    }
    assert statuses.record == [Status.PENDING, Status.FAILED]


@pytest.mark.parametrize(
    "result,status_code",
    [
        ({"requeued": False, "reason": "not_found"}, 404),
        ({"requeued": False, "reason": "not_failed", "card_push_status": "pushed"}, 409),
        ({"requeued": False, "reason": "enqueue_failed"}, 502),
    ],
)
def test_requeue_api_error_codes(result, status_code):
    from app.api.routes.notification import requeue_visit_record_card_api

    with patch(
        "app.api.routes.notification._user_has_function_permission", return_value=True
    ), patch.object(save_engine, "requeue_visit_record_card", return_value=result):
        with pytest.raises(HTTPException) as exc:
            requeue_visit_record_card_api("r1", MagicMock(), MagicMock())
    assert exc.value.status_code == status_code


def test_requeue_api_requires_retry_permission():
    from app.api.routes.notification import requeue_visit_record_card_api
    from app.platforms.notification_types import PERM_NOTIFICATION_DELIVERIES_RETRY

    with patch(
        "app.api.routes.notification._user_has_function_permission", return_value=False
    ) as check, patch.object(save_engine, "requeue_visit_record_card") as requeue:
        with pytest.raises(HTTPException) as exc:
            requeue_visit_record_card_api("r1", MagicMock(), MagicMock())
    assert exc.value.status_code == 403
    assert check.call_args.args[1] == PERM_NOTIFICATION_DELIVERIES_RETRY == "notification:deliveries:retry"
    requeue.assert_not_called()


def test_requeue_api_success():
    from app.api.routes.notification import requeue_visit_record_card_api

    payload = {"requeued": True, "reason": None, "card_push_status": "awaiting_callback"}
    with patch(
        "app.api.routes.notification._user_has_function_permission", return_value=True
    ), patch.object(save_engine, "requeue_visit_record_card", return_value=payload):
        body = requeue_visit_record_card_api("r1", MagicMock(), MagicMock())
    assert body == {"code": 0, "message": "ok", "data": payload}
