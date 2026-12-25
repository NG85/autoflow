"""转任务：有预建提案则 update+accept；无提案则报错，由前端走 base-api。"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.services.extract_todo_proposals import (
    SCENE_INTERVENTION,
    SCENE_SALES,
    SCENE_VISIT,
    ProposalMissingError,
    TODO_PROPOSALS_STATUS_FAILED,
    TODO_PROPOSALS_STATUS_OK,
    TODO_PROPOSALS_STATUS_SKIPPED,
    build_lookup_item,
    enrich_grouped_items_with_todo_proposals,
    promote_adopted_item,
    proposal_eligible,
)
from app.services.todo_proposal_client import ProposalAuthError, TodoProposalError


def _row(**overrides):
    data = {
        "unique_id": "ext-1",
        "item_type": "SUGGESTED_ACTION",
        "status": "PENDING",
        "adopted_todo_id": None,
        "reject_reason": "旧原因",
        "account_id": "acc-1",
        "opportunity_id": "opp-1",
        "subject_id": "oauth-owner",
        "payload": {"claim": "确认材料", "why": "客户要", "priority": "P0"},
    }
    data.update(overrides)
    return SimpleNamespace(**data)


def _session():
    session = MagicMock()
    session.exec.return_value.first.return_value = SimpleNamespace(
        customer_name="客户A",
        opportunity_name="商机B",
    )
    return session


def test_visit_lookup_uses_postvisit_source_and_plain_title(monkeypatch):
    monkeypatch.setattr(
        "app.services.department_today_highlights.leader_oauth_id",
        lambda session, user_id: "oauth-recorder",
    )
    monkeypatch.setattr(
        "app.services.extract_todo_proposals._profile_name",
        lambda session, oauth_id: "张三" if oauth_id == "oauth-recorder" else "",
    )
    built = build_lookup_item(_session(), SCENE_VISIT, _row(), actor_user_id="user-1")
    item = built["item"]
    assert item["title"] == "确认材料"
    assert item["source_ref_id"] == "ext-1"
    assert item["proposal_source"] == "EXTRACT_ADOPT_POSTVISIT"
    assert item["sub_source"] == "USER_ADOPT"
    assert item["source_ref_type"] == "postvisit_extract_item"
    assert item["owners"] == [{"user_id": "oauth-recorder", "user_name": "张三"}]
    assert item["priority"] == "HIGH"
    assert item["account_id"] == "acc-1"
    assert item["opportunity_id"] == "opp-1"
    assert item["account_name"] == "客户A"
    assert item["opportunity_name"] == "商机B"


def test_sales_proposal_uses_extract_adopt_source():
    built = build_lookup_item(
        _session(),
        SCENE_SALES,
        _row(item_type="KEY_FINDING", payload={"confirm_prompt": "下周确认", "claim": "备用"}),
        owner_oauth_id="oauth-owner",
    )
    item = built["item"]
    assert item["title"] == "备用"
    assert item["proposal_source"] == "EXTRACT_ADOPT"
    assert item["sub_source"] == "USER_ADOPT"
    assert item["source_ref_type"] == "skill_extract_item"
    assert item["owners"][0]["user_id"] == "oauth-owner"


def test_potential_opp_is_not_convertible():
    assert not proposal_eligible(SCENE_VISIT, _row(item_type="POTENTIAL_OPP"))
    assert not proposal_eligible(SCENE_VISIT, _row(item_type="CONCLUSION"))
    assert proposal_eligible(SCENE_VISIT, _row(item_type="KEY_GAP"))


def test_intervention_skips_a_name_used_as_user_id(monkeypatch):
    monkeypatch.setattr("app.services.extract_todo_proposals._profile_name", lambda session, oauth_id: "")
    built = build_lookup_item(
        _session(),
        SCENE_INTERVENTION,
        _row(
            item_type="TODAY_INTERVENTION",
            payload={"leader_action": "今天确认", "related_user_id": "张三"},
        ),
        owner_oauth_id="oauth-leader",
    )
    assert built["item"]["owners"] == [{"user_id": "oauth-leader"}]


def test_promote_queries_then_accepts(monkeypatch):
    row = _row()
    session = _session()
    queried = {}

    def query(payload, *, authorization):
        queried["payload"] = payload
        queried["authorization"] = authorization
        return {
            "items": [
                {
                    "proposal_id": "prop-1",
                    "proposal_status": "CANDIDATE",
                    "source_ref_id": "ext-1",
                }
            ],
            "total": 1,
        }

    accepted = {}

    def accept(items, *, authorization):
        accepted["items"] = items
        accepted["authorization"] = authorization
        return {"accepted": [{"proposal_id": "prop-1", "accepted_todo_id": "todo-9"}], "failed": []}

    updated = {}

    def update(items, *, authorization):
        updated["items"] = items
        updated["authorization"] = authorization
        return {"updated": items, "failed": []}

    monkeypatch.setattr("app.services.extract_todo_proposals.query_todo_proposals", query)
    monkeypatch.setattr("app.services.extract_todo_proposals.update_todo_proposals", update)
    monkeypatch.setattr("app.services.extract_todo_proposals.accept_todo_proposals", accept)
    result = promote_adopted_item(
        session,
        SCENE_VISIT,
        row,
        authorization="Bearer user-token",
        actor_user_id="user-1",
        overrides={"title": "最终标题", "priority": "MEDIUM"},
    )
    assert result["todo_id"] == "todo-9"
    assert result["proposal_id"] == "prop-1"
    assert row.status == "ADOPTED"
    assert row.adopted_todo_id == "todo-9"
    assert row.reject_reason is None
    assert queried["payload"]["source_ref_ids"] == ["ext-1"]
    assert queried["payload"]["proposal_source"] == ["EXTRACT_ADOPT_POSTVISIT"]
    assert accepted["items"][0]["title"] == "最终标题"
    assert accepted["items"][0]["priority"] == "MEDIUM"
    assert updated["items"][0]["title"] == "最终标题"
    session.commit.assert_called_once()


def test_enrich_list_items_attaches_todo_proposal(monkeypatch):
    grouped = {
        "open_risks": [
            {"unique_id": "ext-1", "item_type": "KEY_FINDING", "claim": "风险"},
            {"unique_id": "ext-skip", "item_type": "IMMEDIATE_ACTION", "claim": "立刻"},
        ]
    }

    def query(payload, *, authorization):
        assert payload["source_ref_ids"] == ["ext-1"]
        assert authorization == "Bearer t"
        return {
            "items": [
                {
                    "proposal_id": "prop-1",
                    "proposal_status": "CANDIDATE",
                    "source_ref_id": "ext-1",
                    "title": "风险",
                }
            ],
            "total": 1,
        }

    monkeypatch.setattr("app.services.extract_todo_proposals.query_todo_proposals", query)
    status = enrich_grouped_items_with_todo_proposals(
        grouped, scene=SCENE_SALES, authorization="Bearer t"
    )
    assert status == TODO_PROPOSALS_STATUS_OK
    assert grouped["open_risks"][0]["todo_proposal"]["proposal_id"] == "prop-1"
    assert "todo_proposal" not in grouped["open_risks"][1]


def test_enrich_list_items_sets_null_when_missing(monkeypatch):
    grouped = {"open_risks": [{"unique_id": "ext-1", "item_type": "OPEN_RISK"}]}
    monkeypatch.setattr(
        "app.services.extract_todo_proposals.query_todo_proposals",
        lambda payload, *, authorization: {"items": [], "total": 0},
    )
    status = enrich_grouped_items_with_todo_proposals(
        grouped, scene=SCENE_SALES, authorization="Bearer t"
    )
    assert status == TODO_PROPOSALS_STATUS_OK
    assert grouped["open_risks"][0]["todo_proposal"] is None


def test_enrich_list_items_skipped_without_authorization():
    grouped = {"open_risks": [{"unique_id": "ext-1", "item_type": "OPEN_RISK"}]}
    status = enrich_grouped_items_with_todo_proposals(
        grouped, scene=SCENE_SALES, authorization=None
    )
    assert status == TODO_PROPOSALS_STATUS_SKIPPED
    assert grouped["open_risks"][0]["todo_proposal"] is None


def test_enrich_list_items_failed_when_query_errors(monkeypatch):
    grouped = {"open_risks": [{"unique_id": "ext-1", "item_type": "OPEN_RISK"}]}

    def query(payload, *, authorization):
        raise TodoProposalError("aldebaran down")

    monkeypatch.setattr("app.services.extract_todo_proposals.query_todo_proposals", query)
    status = enrich_grouped_items_with_todo_proposals(
        grouped, scene=SCENE_SALES, authorization="Bearer t"
    )
    assert status == TODO_PROPOSALS_STATUS_FAILED
    assert grouped["open_risks"][0]["todo_proposal"] is None


def test_promote_fails_when_query_empty(monkeypatch):
    row = _row()
    session = _session()
    monkeypatch.setattr(
        "app.services.extract_todo_proposals.query_todo_proposals",
        lambda payload, *, authorization: {"items": [], "total": 0},
    )
    with pytest.raises(ProposalMissingError, match="未找到可转正的候选提案"):
        promote_adopted_item(
            session,
            SCENE_VISIT,
            row,
            authorization="Bearer user-token",
            actor_user_id="user-1",
        )


def test_promote_uses_already_accepted_proposal(monkeypatch):
    row = _row()
    session = _session()
    monkeypatch.setattr(
        "app.services.extract_todo_proposals.query_todo_proposals",
        lambda payload, *, authorization: {
            "items": [
                {
                    "proposal_id": "prop-done",
                    "proposal_status": "ACCEPTED",
                    "source_ref_id": "ext-1",
                    "accepted_todo_id": "todo-done",
                }
            ],
            "total": 1,
        },
    )
    called = {"accept": 0}
    monkeypatch.setattr(
        "app.services.extract_todo_proposals.accept_todo_proposals",
        lambda *args, **kwargs: called.__setitem__("accept", called["accept"] + 1),
    )
    result = promote_adopted_item(session, SCENE_VISIT, row, authorization="Bearer t")
    assert result["todo_id"] == "todo-done"
    assert result["proposal_id"] == "prop-done"
    assert called["accept"] == 0
    assert row.status == "ADOPTED"
    assert row.adopted_todo_id == "todo-done"


def test_promote_returns_an_existing_task_without_accepting(monkeypatch):
    row = _row(adopted_todo_id="todo-kept", status="ADOPTED")
    monkeypatch.setattr(
        "app.services.leader_intervention_actions.require_active_todo",
        lambda session, todo_id: todo_id,
    )
    called = {"accept": 0, "query": 0}
    monkeypatch.setattr(
        "app.services.extract_todo_proposals.accept_todo_proposals",
        lambda *args, **kwargs: called.__setitem__("accept", called["accept"] + 1),
    )
    monkeypatch.setattr(
        "app.services.extract_todo_proposals.query_todo_proposals",
        lambda *args, **kwargs: called.__setitem__("query", called["query"] + 1),
    )
    result = promote_adopted_item(MagicMock(), SCENE_VISIT, row, authorization="Bearer t")
    assert result["todo_id"] == "todo-kept"
    assert called["accept"] == 0
    assert called["query"] == 0


def test_promote_without_login_is_an_auth_error(monkeypatch):
    monkeypatch.setattr(
        "app.services.extract_todo_proposals.query_todo_proposals",
        lambda payload, *, authorization: {
            "items": [
                {
                    "proposal_id": "prop-1",
                    "proposal_status": "CANDIDATE",
                    "source_ref_id": "ext-1",
                }
            ],
            "total": 1,
        },
    )

    def accept(items, *, authorization):
        raise ProposalAuthError("未登录")

    monkeypatch.setattr("app.services.extract_todo_proposals.accept_todo_proposals", accept)
    with pytest.raises(ProposalAuthError):
        promote_adopted_item(_session(), SCENE_VISIT, _row(), authorization="", actor_user_id="user-1")


def test_enrich_proposal_id_branch_uses_primary_owner_only(monkeypatch):
    grouped = {
        "items": [
            {
                "unique_id": "ext-1",
                "item_type": "IMMEDIATE_ACTION",
                "source": "proposal",
                "proposal_id": "prop-1",
                "proposal_source": "PLAYBOOK",
                "status": "PENDING",
            }
        ]
    }
    queried = {}

    def query(payload, *, authorization):
        queried["payload"] = payload
        return {
            "items": [
                {
                    "proposal_id": "prop-1",
                    "proposal_status": "CANDIDATE",
                    "proposal_source": "PLAYBOOK",
                    "owner_id": "oauth-owner",
                    "owner_ids": ["oauth-other"],
                    "source_ref_id": None,
                }
            ],
            "total": 1,
        }

    monkeypatch.setattr("app.services.extract_todo_proposals.query_todo_proposals", query)
    status = enrich_grouped_items_with_todo_proposals(
        grouped,
        scene=SCENE_SALES,
        authorization="Bearer t",
        subject_id="oauth-other",
    )
    assert status == TODO_PROPOSALS_STATUS_OK
    assert queried["payload"]["proposal_ids"] == ["prop-1"]
    assert "proposal_source" not in queried["payload"]
    item = grouped["items"][0]
    assert item["todo_proposal"] is None
    assert item["proposal_id"] is None
    assert item["proposal_source"] is None


def test_enrich_accepted_proposal_clears_status_and_blocks_promote(monkeypatch):
    grouped = {
        "items": [
            {
                "unique_id": "ext-1",
                "item_type": "IMMEDIATE_ACTION",
                "source": "proposal",
                "proposal_id": "prop-1",
                "proposal_source": "PLAYBOOK",
                "status": "PENDING",
            }
        ]
    }
    summary = {
        "proposal_id": "prop-1",
        "proposal_status": "ACCEPTED",
        "proposal_source": "PLAYBOOK",
        "owner_id": "oauth-owner",
        "accepted_todo_id": "todo-done",
        "source_ref_id": None,
    }
    monkeypatch.setattr(
        "app.services.extract_todo_proposals.query_todo_proposals",
        lambda payload, *, authorization: {"items": [summary], "total": 1},
    )
    status = enrich_grouped_items_with_todo_proposals(
        grouped,
        scene=SCENE_SALES,
        authorization="Bearer t",
        subject_id="oauth-owner",
    )
    assert status == TODO_PROPOSALS_STATUS_OK
    item = grouped["items"][0]
    assert item["status"] is None
    assert item["todo_proposal"]["accepted_todo_id"] == "todo-done"
    row = _row(
        item_type="IMMEDIATE_ACTION",
        payload={
            "claim": "确认材料",
            "why": "客户要",
            "source": "proposal",
            "proposal_id": "prop-1",
        },
    )
    with pytest.raises(ValueError, match="提案已转正"):
        promote_adopted_item(
            _session(),
            SCENE_SALES,
            row,
            authorization="Bearer t",
            actor_user_id="user-1",
        )
