"""一线销售：立即处理只赞踩；关键发现可以采纳或拒绝；下周待确认已下线不可写。"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.services.leader_intervention_actions import save_feedback
from app.services.sales_immediate_actions import (
    load_own_highlight_item,
    save_sales_highlight_decisions,
)


def _item(**overrides):
    data = {
        "unique_id": "item-1",
        "subject_type": "USER",
        "subject_id": "oauth-1",
        "audience": "sales",
        "item_type": "IMMEDIATE_ACTION",
        "status": "PENDING",
        "is_deleted": 0,
        "payload": {"claim": "确认排期"},
        "reject_reason": None,
        "adopted_todo_id": None,
        "feedback": None,
        "feedback_comment": None,
        "feedback_user_id": None,
        "feedback_at": None,
        "updated_at": None,
    }
    data.update(overrides)
    return SimpleNamespace(**data)


def _session_with(row):
    session = MagicMock()
    session.exec.return_value.first.return_value = row
    session.exec.return_value.all.return_value = [row] if row is not None else []
    return session


def test_feedback_updates_own_immediate_item():
    row = _item(status="ADOPTED", adopted_todo_id="todo-kept")
    session = _session_with(row)
    found = load_own_highlight_item(session, "oauth-1", "item-1")
    assert found is row
    saved = save_feedback(
        session,
        found,
        user_id="user-9",
        feedback="up",
        feedback_comment="有用",
    )
    assert saved["feedback"] == "up"
    assert row.status == "ADOPTED"
    assert row.adopted_todo_id == "todo-kept"
    assert row.payload == {"claim": "确认排期"}


def test_other_person_and_superseded_are_not_writable():
    session = _session_with(_item(subject_id="oauth-other"))
    assert load_own_highlight_item(session, "oauth-1", "item-1") is None
    session = _session_with(_item(subject_type="DEPARTMENT", audience="leader"))
    assert load_own_highlight_item(session, "oauth-1", "item-1") is None
    session = _session_with(_item(status="SUPERSEDED"))
    assert load_own_highlight_item(session, "oauth-1", "item-1") is None


def test_risk_and_key_finding_can_be_adopted():
    for item_type in ("KEY_FINDING", "OPEN_RISK"):
        row = _item(item_type=item_type)
        session = _session_with(row)
        assert load_own_highlight_item(session, "oauth-1", "item-1") is row
        result = save_sales_highlight_decisions(
            session,
            "oauth-1",
            "user-9",
            [{"unique_id": "item-1", "action": "adopt"}],
        )
        assert result["results"][0]["ok"] is True
        assert row.status == "ADOPTED"


def test_next_week_candidate_is_not_writable():
    row = _item(item_type="NEXT_WEEK_ACTION_CANDIDATE")
    session = _session_with(row)
    assert load_own_highlight_item(session, "oauth-1", "item-1") is None
    result = save_sales_highlight_decisions(
        session,
        "oauth-1",
        "user-9",
        [{"unique_id": "item-1", "action": "reject", "reject_reason": "已下线"}],
    )
    assert result["results"] == [{"unique_id": "item-1", "ok": False}]
    assert row.status == "PENDING"
    session.commit.assert_not_called()


def test_immediate_decision_does_not_change_the_row():
    row = _item(status="PENDING", adopted_todo_id=None, payload={"claim": "确认排期", "todo_id": "todo-1"})
    session = _session_with(row)
    result = save_sales_highlight_decisions(
        session,
        "oauth-1",
        "user-9",
        [{"unique_id": "item-1", "action": "reject", "reject_reason": "不做"}],
    )
    assert result["results"] == [{"unique_id": "item-1", "ok": False}]
    assert row.status == "PENDING"
    assert row.reject_reason is None
    session.commit.assert_not_called()


def test_adopt_without_todo_keeps_the_existing_link():
    row = _item(item_type="OPEN_RISK", status="ADOPTED", adopted_todo_id="todo-kept")
    session = _session_with(row)
    result = save_sales_highlight_decisions(
        session,
        "oauth-1",
        "user-9",
        [{"unique_id": "item-1", "action": "adopt"}],
    )
    assert result["results"][0]["ok"] is True
    assert result["results"][0]["adopted_todo_id"] == "todo-kept"
    assert row.adopted_todo_id == "todo-kept"


def test_adopt_and_reject_keep_feedback():
    row = _item(item_type="OPEN_RISK", feedback="up", feedback_comment="有用")
    session = _session_with(row)
    adopted = save_sales_highlight_decisions(
        session,
        "oauth-1",
        "user-9",
        [{"unique_id": "item-1", "action": "adopt"}],
    )
    assert adopted["results"][0]["ok"] is True
    assert adopted["results"][0]["status"] == "ADOPTED"
    assert row.feedback == "up"
    rejected = save_sales_highlight_decisions(
        session,
        "oauth-1",
        "user-9",
        [{"unique_id": "item-1", "action": "reject", "reject_reason": "今天不做"}],
    )
    assert rejected["results"][0]["status"] == "REJECTED"
    assert row.adopted_todo_id is None
    assert row.feedback == "up"


def test_adopt_without_todo_id_only_updates_local_status():
    row = _item(item_type="OPEN_RISK")
    session = _session_with(row)
    result = save_sales_highlight_decisions(
        session,
        "oauth-1",
        "user-9",
        [{"unique_id": "item-1", "action": "adopt"}],
    )
    assert result["results"][0]["ok"] is True
    assert "proposal_id" not in result["results"][0]
    assert row.status == "ADOPTED"
    assert row.adopted_todo_id is None


def test_v2_immediate_proposal_candidate_can_adopt_but_accepted_is_blocked():
    candidate = _item(
        payload={
            "claim": "确认材料",
            "source": "proposal",
            "proposal_id": "prop-1",
            "proposal_status": "CANDIDATE",
        }
    )
    session = _session_with(candidate)
    result = save_sales_highlight_decisions(
        session,
        "oauth-1",
        "user-9",
        [{"unique_id": "item-1", "action": "adopt", "adopted_todo_id": "todo-1"}],
    )
    assert result["results"][0]["ok"] is True
    assert candidate.status == "ADOPTED"
    assert candidate.adopted_todo_id == "todo-1"

    accepted = _item(
        payload={
            "claim": "确认材料",
            "source": "proposal",
            "proposal_id": "prop-2",
            "proposal_status": "ACCEPTED",
        }
    )
    session = _session_with(accepted)
    result = save_sales_highlight_decisions(
        session,
        "oauth-1",
        "user-9",
        [{"unique_id": "item-1", "action": "reject"}],
    )
    assert result["results"][0]["ok"] is False
    assert accepted.status == "PENDING"


def test_accepted_suggestion_is_blocked_when_proposal_query_returns_accepted(monkeypatch):
    row = _item(payload={"claim": "确认材料", "source": "suggestion"})
    session = _session_with(row)
    queried = {}

    def query(payload, *, authorization):
        queried["payload"] = payload
        return {
            "items": [{"proposal_status": "ACCEPTED", "source_ref_id": "item-1"}],
            "total": 1,
        }

    monkeypatch.setattr(
        "app.services.sales_immediate_actions.query_todo_proposals", query
    )
    result = save_sales_highlight_decisions(
        session,
        "oauth-1",
        "user-9",
        [{"unique_id": "item-1", "action": "reject"}],
        authorization="Bearer t",
    )
    assert result["results"][0]["ok"] is False
    assert row.status == "PENDING"
    assert queried["payload"]["source_ref_ids"] == ["item-1"]
    assert queried["payload"]["proposal_source"] == ["EXTRACT_ADOPT"]


def test_suggestion_decision_is_blocked_without_authorization():
    row = _item(payload={"claim": "确认材料", "source": "suggestion"})
    session = _session_with(row)
    result = save_sales_highlight_decisions(
        session,
        "oauth-1",
        "user-9",
        [{"unique_id": "item-1", "action": "reject"}],
    )
    assert result["results"][0]["ok"] is False
    assert row.status == "PENDING"


def test_suggestion_decision_is_blocked_when_proposal_query_fails(monkeypatch):
    row = _item(payload={"claim": "确认材料", "source": "suggestion"})
    session = _session_with(row)

    def query(payload, *, authorization):
        raise RuntimeError("aldebaran down")

    monkeypatch.setattr(
        "app.services.sales_immediate_actions.query_todo_proposals", query
    )
    result = save_sales_highlight_decisions(
        session,
        "oauth-1",
        "user-9",
        [{"unique_id": "item-1", "action": "reject"}],
        authorization="Bearer t",
    )
    assert result["results"][0]["ok"] is False
    assert row.status == "PENDING"


def test_candidate_suggestion_can_be_rejected_when_proposal_query_succeeds(monkeypatch):
    row = _item(payload={"claim": "确认材料", "source": "suggestion"})
    session = _session_with(row)

    def query(payload, *, authorization):
        return {
            "items": [{"proposal_status": "CANDIDATE", "source_ref_id": "item-1"}],
            "total": 1,
        }

    monkeypatch.setattr(
        "app.services.sales_immediate_actions.query_todo_proposals", query
    )
    result = save_sales_highlight_decisions(
        session,
        "oauth-1",
        "user-9",
        [{"unique_id": "item-1", "action": "reject"}],
        authorization="Bearer t",
    )
    assert result["results"][0]["ok"] is True
    assert row.status == "REJECTED"


def test_adopt_writes_adopted_todo_id_when_provided():
    row = _item(item_type="OPEN_RISK")
    session = _session_with(row)
    result = save_sales_highlight_decisions(
        session,
        "oauth-1",
        "user-9",
        [{"unique_id": "item-1", "action": "adopt", "adopted_todo_id": "todo-from-base"}],
    )
    assert result["results"][0]["ok"] is True
    assert result["results"][0]["adopted_todo_id"] == "todo-from-base"
    assert row.status == "ADOPTED"
    assert row.adopted_todo_id == "todo-from-base"


def test_someone_elses_item_is_not_adopted():
    row = _item(subject_id="oauth-other")
    session = _session_with(row)
    result = save_sales_highlight_decisions(
        session,
        "oauth-1",
        "user-9",
        [{"unique_id": "item-1", "action": "adopt"}],
    )
    assert result["results"] == [{"unique_id": "item-1", "ok": False}]
    assert row.status == "PENDING"
    session.commit.assert_not_called()
