"""crm_postvisit_extract_items：销售视角复盘结构化抽取，以及赞踩、采纳、拒绝。"""

import logging
from unittest.mock import MagicMock

from app.services.visit_record_extract_reader import (
    DEFAULT_PROFILE_ID,
    build_extract_response,
    load_visit_record_extract_response,
    save_visit_record_extract_decisions,
    save_visit_record_extract_feedback,
)


def _row(**overrides):
    base = {
        "unique_id": "ext-1",
        "visit_id": "rec-1",
        "item_type": "KEY_GAP",
        "extract_key": "cfo",
        "payload": {
            "claim": "CFO尚未覆盖",
            "why": "未接触",
            "confidence": 0.8,
            "evidence": [],
            "current_state": "未接触",
        },
        "severity": "MEDIUM",
        "profile_id": DEFAULT_PROFILE_ID,
        "status": "PENDING",
    }
    base.update(overrides)
    return base


def test_card_links_hide_potential_opp_when_empty():
    data = build_extract_response(
        visit_id="rec-1",
        rows=[
            _row(),
            _row(
                unique_id="ext-2",
                item_type="SUGGESTED_ACTION",
                extract_key="act",
                payload={
                    "claim": "确认CFO参与方式",
                    "why": "下一阶段需要",
                    "confidence": 0.7,
                    "evidence": [],
                    "origin": "ai_recommendation",
                    "priority": "P1",
                },
            ),
        ],
    )
    keys = [link["key"] for link in data["card_links"]]
    assert "follow_ups" in keys
    assert "key_issues" in keys
    assert "next_visit" not in keys
    assert "potential_opps" not in keys


def test_key_issue_button_hides_when_action_covers_it():
    data = build_extract_response(
        visit_id="rec-covered",
        rows=[
            _row(extract_key="cfo"),
            _row(
                unique_id="ext-2",
                item_type="SUGGESTED_ACTION",
                extract_key="act",
                payload={
                    "claim": "【康成｜AI销售项目】确认CFO参与方式",
                    "why": "最终审批角色尚未实际覆盖",
                    "confidence": 0.7,
                    "evidence": [],
                    "origin": "ai_recommendation",
                    "related_gap": "cfo",
                    "done_when": "明确CFO是否参与下周评审",
                },
            ),
        ],
    )
    keys = [link["key"] for link in data["card_links"]]
    assert keys == ["follow_ups"]
    assert "KEY_GAP" not in data["items"]
    assert "POTENTIAL_OPP" not in data["items"]


def test_suggested_action_sorts_commitment_first():
    data = build_extract_response(
        visit_id="rec-2",
        rows=[
            _row(
                unique_id="ai",
                item_type="SUGGESTED_ACTION",
                extract_key="ai",
                payload={
                    "claim": "AI建议",
                    "why": "w",
                    "confidence": 0.99,
                    "evidence": [],
                    "origin": "ai_recommendation",
                    "priority": "P1",
                },
            ),
            _row(
                unique_id="commit",
                item_type="SUGGESTED_ACTION",
                extract_key="commit",
                payload={
                    "claim": "周五报价",
                    "why": "已承诺",
                    "confidence": 0.5,
                    "evidence": [],
                    "origin": "sales_commitment",
                    "priority": "P1",
                    "due_hint": "本周五",
                },
            ),
        ],
    )
    claims = [row["claim"] for row in data["items"]["SUGGESTED_ACTION"]]
    assert claims[0] == "周五报价"


def test_card_links_split_follow_ups_and_next_visit():
    data = build_extract_response(
        visit_id="rec-nv",
        rows=[
            _row(
                unique_id="plan",
                item_type="NEXT_VISIT_PLAN",
                extract_key="next",
                payload={
                    "claim": "下次确认CFO参与方式",
                    "why": "审批路径未闭环",
                    "confidence": 0.7,
                    "evidence": [],
                    "must_confirm": ["CFO是否出席"],
                },
            )
        ],
    )
    keys = [link["key"] for link in data["card_links"]]
    assert keys == ["next_visit"]
    assert data["card_links"][0]["title"] == "下次沟通"


def test_payload_json_string_is_parsed():
    data = build_extract_response(
        visit_id="rec-3",
        rows=[
            _row(
                payload='{"claim": "缺口", "why": "w", "confidence": 0.4, "evidence": []}',
            )
        ],
    )
    assert data["items"]["KEY_GAP"][0]["claim"] == "缺口"


def test_conclusion_item_status_is_cleared():
    data = build_extract_response(
        visit_id="rec-conclusion",
        rows=[
            _row(
                unique_id="con-1",
                item_type="CONCLUSION",
                extract_key="summary",
                status="PENDING",
                payload={
                    "claim": "本轮拜访结论",
                    "why": "信息充分",
                    "confidence": 0.9,
                    "evidence": [],
                },
            ),
            _row(unique_id="gap-1", status="PENDING"),
        ],
    )
    assert data["items"]["CONCLUSION"][0]["status"] is None
    assert data["items"]["KEY_GAP"][0]["status"] == "PENDING"


def test_card_links_snapshot_overrides_fallback_profile():
    data = build_extract_response(
        visit_id="rec-snap",
        rows=[
            _row(
                card_links=[
                    {
                        "key": "only_issues",
                        "title": "快照入口",
                        "item_types": ["KEY_GAP"],
                        "show_if_any": True,
                    }
                ]
            )
        ],
    )
    assert len(data["card_links"]) == 1
    assert data["card_links"][0]["key"] == "only_issues"
    assert data["card_links"][0]["title"] == "快照入口"


def test_load_extract_response_query_params():
    rows = [_row()]
    result = MagicMock()
    result.all.return_value = rows
    session = MagicMock()
    session.exec.return_value = result

    data = load_visit_record_extract_response(session, "rec-1")
    assert data["visit_id"] == "rec-1"
    assert data["profile_id"] == DEFAULT_PROFILE_ID
    assert "KEY_GAP" in data["items"]

    statement = session.exec.call_args.args[0]
    sql = str(statement.compile(compile_kwargs={"literal_binds": True}))
    assert "crm_postvisit_extract_items" in sql
    assert "rec-1" in sql
    assert "sales" in sql
    assert "SUPERSEDED" in sql


def test_load_extract_response_returns_empty_on_error():
    session = MagicMock()
    session.exec.side_effect = RuntimeError("table missing")
    empty = load_visit_record_extract_response(session, "rec-1")
    assert empty["visit_id"] == "rec-1"
    assert empty["items"] == {}
    assert empty["card_links"] == []
    assert load_visit_record_extract_response(None, "rec-1")["items"] == {}
    assert load_visit_record_extract_response(session, "")["visit_id"] == ""


def test_serialize_includes_feedback():
    data = build_extract_response(
        visit_id="rec-1",
        rows=[
            _row(
                feedback="up",
                feedback_comment="有用",
                feedback_user_id="user-1",
                feedback_at="2026-10-08T03:00:00",
            )
        ],
        viewer_user_id="USER-1",
    )
    item = data["items"]["KEY_GAP"][0]
    assert item["feedback"] == "up"
    assert item["feedback_comment"] == "有用"
    assert item["feedback_user_id"] == "user-1"
    assert item["feedback_at"] == "2026-10-08T03:00:00"


def test_serialize_hides_other_users_feedback():
    data = build_extract_response(
        visit_id="rec-1",
        rows=[
            _row(
                feedback="down",
                feedback_comment="别人的意见",
                feedback_user_id="11111111-1111-1111-1111-111111111111",
                feedback_at="2026-10-08T03:00:00",
            )
        ],
        viewer_user_id="22222222222222222222222222222222",
    )
    item = data["items"]["KEY_GAP"][0]
    assert item["feedback"] is None
    assert item["feedback_comment"] is None
    assert item["feedback_user_id"] is None
    assert item["feedback_at"] is None
    assert item["claim"] == "CFO尚未覆盖"


class _StoredItem:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


def test_save_extract_feedback_updates_existing_row(caplog):
    session = MagicMock()
    current = _StoredItem(
        feedback="up",
        feedback_comment="旧备注",
        feedback_user_id="user-1",
        feedback_at="2026-10-01T00:00:00",
    )
    session.exec.return_value.first.return_value = current
    caplog.set_level(logging.INFO)

    saved = save_visit_record_extract_feedback(
        session,
        visit_id="rec-1",
        unique_id="ext-1",
        feedback="down",
        feedback_comment="  不太准  ",
        user_id="user-9",
    )

    assert saved["feedback"] == "down"
    assert saved["feedback_comment"] == "不太准"
    assert saved["feedback_user_id"] == "user-9"
    assert saved["feedback_at"]
    assert current.feedback == "down"
    assert current.feedback_comment == "不太准"
    assert current.feedback_user_id == "user-9"
    session.add.assert_called_once_with(current)
    session.commit.assert_called_once()
    assert "visit_extract_interaction" in caplog.text
    assert "kind=feedback" in caplog.text
    assert "user-1" in caplog.text
    assert "不太准" in caplog.text


def test_save_extract_feedback_clear_and_missing():
    session = MagicMock()
    current = _StoredItem(
        feedback="up",
        feedback_comment=None,
        feedback_user_id="user-9",
        feedback_at=None,
    )
    session.exec.return_value.first.return_value = current
    cleared = save_visit_record_extract_feedback(
        session,
        visit_id="rec-1",
        unique_id="ext-1",
        feedback=None,
        feedback_comment="忽略",
        user_id="user-9",
    )
    assert cleared["feedback"] is None
    assert cleared["feedback_comment"] is None
    assert cleared["feedback_at"] is None
    assert current.feedback is None
    assert current.feedback_user_id is None

    missing = MagicMock()
    missing.exec.return_value.first.return_value = None
    assert (
        save_visit_record_extract_feedback(
            missing,
            visit_id="rec-1",
            unique_id="gone",
            feedback="up",
            feedback_comment=None,
            user_id="user-9",
        )
        is None
    )
    missing.commit.assert_not_called()


def test_save_decisions_keeps_latest_and_logs_history(caplog):
    session = MagicMock()
    adopted = _StoredItem(
        unique_id="ext-a",
        item_type="SUGGESTED_ACTION",
        status="PENDING",
        adopted_todo_id=None,
        reject_reason=None,
        payload={"claim": "确认材料", "why": "客户要"},
        account_id="acc-1",
    )
    rejected = _StoredItem(
        unique_id="ext-b",
        status="ADOPTED",
        adopted_todo_id="todo-old",
        reject_reason=None,
    )
    session.exec.return_value.all.return_value = [adopted, rejected]
    caplog.set_level(logging.INFO)

    data = save_visit_record_extract_decisions(
        session,
        visit_id="rec-1",
        user_id="user-9",
        items=[
            {"unique_id": "ext-a", "action": "adopt", "reject_reason": "忽略"},
            {"unique_id": "ext-b", "action": "reject", "adopted_todo_id": "todo-x", "reject_reason": "  不相关  "},
            {"unique_id": "missing", "action": "adopt"},
        ],
    )

    assert data["results"][0]["ok"] is True
    assert data["results"][0]["status"] == "ADOPTED"
    assert data["results"][0]["adopted_todo_id"] is None
    assert "proposal_id" not in data["results"][0]
    assert data["results"][0]["reject_reason"] is None
    assert data["results"][1]["status"] == "REJECTED"
    assert data["results"][1]["adopted_todo_id"] is None
    assert data["results"][1]["reject_reason"] == "不相关"
    assert data["results"][2] == {"unique_id": "missing", "ok": False}
    assert adopted.status == "ADOPTED"
    assert adopted.adopted_todo_id is None
    assert adopted.reject_reason is None
    assert rejected.status == "REJECTED"
    assert rejected.adopted_todo_id is None
    assert rejected.reject_reason == "不相关"
    session.commit.assert_called_once()
    assert caplog.text.count("visit_extract_interaction") == 2
    assert "kind=adopt" in caplog.text
    assert "kind=reject" in caplog.text
    assert "todo-old" in caplog.text


def test_adopt_writes_adopted_todo_id_for_non_potential_opp_and_ignores_opp_id():
    session = MagicMock()
    row_todo = _StoredItem(
        unique_id="ext-a",
        item_type="SUGGESTED_ACTION",
        status="PENDING",
        adopted_todo_id=None,
        reject_reason=None,
        payload={"claim": "确认材料"},
    )
    row_ignore_opp = _StoredItem(
        unique_id="ext-b",
        item_type="SUGGESTED_ACTION",
        status="PENDING",
        adopted_todo_id=None,
        reject_reason=None,
        payload={"claim": "补齐资料"},
    )
    row_keep_existing = _StoredItem(
        unique_id="ext-c",
        item_type="KEY_GAP",
        status="ADOPTED",
        adopted_todo_id="todo-existing",
        reject_reason=None,
    )
    session.exec.return_value.all.return_value = [row_todo, row_ignore_opp, row_keep_existing]
    data = save_visit_record_extract_decisions(
        session,
        visit_id="rec-1",
        user_id="user-9",
        items=[
            {
                "unique_id": "ext-a",
                "action": "adopt",
                "adopted_todo_id": "todo-from-base",
                "adopted_opportunity_id": "opp-should-ignore",
            },
            {
                "unique_id": "ext-b",
                "action": "adopt",
                "adopted_opportunity_id": "opp-should-ignore",
            },
            {
                "unique_id": "ext-c",
                "action": "adopt",
            },
        ],
    )
    assert [r["ok"] for r in data["results"]] == [True, True, True]
    assert row_todo.status == "ADOPTED"
    assert row_todo.adopted_todo_id == "todo-from-base"
    assert row_ignore_opp.status == "ADOPTED"
    assert row_ignore_opp.adopted_todo_id is None
    assert row_keep_existing.adopted_todo_id == "todo-existing"


def test_save_decisions_skips_commit_when_nothing_matches():
    session = MagicMock()
    session.exec.return_value.all.return_value = []

    data = save_visit_record_extract_decisions(
        session,
        visit_id="rec-1",
        user_id="user-9",
        items=[{"unique_id": "gone", "action": "reject", "reject_reason": "没有这条"}],
    )

    assert data["results"] == [{"unique_id": "gone", "ok": False}]
    session.commit.assert_not_called()


def test_potential_opp_adopt_writes_opportunity_id_to_adopted_todo_id():
    session = MagicMock()
    opp_by_explicit = _StoredItem(
        unique_id="opp-ext-1",
        item_type="POTENTIAL_OPP",
        status="PENDING",
        adopted_todo_id=None,
        reject_reason=None,
    )
    opp_ignore_todo_param = _StoredItem(
        unique_id="opp-ext-2",
        item_type="POTENTIAL_OPP",
        status="PENDING",
        adopted_todo_id=None,
        reject_reason=None,
    )
    opp_keep_existing = _StoredItem(
        unique_id="opp-ext-3",
        item_type="POTENTIAL_OPP",
        status="ADOPTED",
        adopted_todo_id="opp-existing",
        reject_reason=None,
    )
    action_row = _StoredItem(
        unique_id="act-ext-1",
        item_type="SUGGESTED_ACTION",
        status="PENDING",
        adopted_todo_id=None,
        reject_reason=None,
    )
    session.exec.return_value.all.return_value = [
        opp_by_explicit,
        opp_ignore_todo_param,
        opp_keep_existing,
        action_row,
    ]

    data = save_visit_record_extract_decisions(
        session,
        visit_id="rec-1",
        user_id="user-9",
        items=[
            {
                "unique_id": "opp-ext-1",
                "action": "adopt",
                "adopted_opportunity_id": "opp-uid-1",
                "adopted_todo_id": "ignored-todo-id",
            },
            {
                "unique_id": "opp-ext-2",
                "action": "adopt",
                "adopted_todo_id": "opp-uid-should-not-write",
            },
            {
                "unique_id": "opp-ext-3",
                "action": "adopt",
            },
            {
                "unique_id": "act-ext-1",
                "action": "adopt",
                "adopted_opportunity_id": "opp-should-not-write",
                "adopted_todo_id": "todo-should-not-write",
            },
        ],
    )

    assert opp_by_explicit.status == "ADOPTED"
    assert opp_by_explicit.adopted_todo_id == "opp-uid-1"
    assert opp_ignore_todo_param.status == "ADOPTED"
    assert opp_ignore_todo_param.adopted_todo_id is None
    assert opp_keep_existing.adopted_todo_id == "opp-existing"
    assert action_row.status == "ADOPTED"
    assert action_row.adopted_todo_id == "todo-should-not-write"
    assert [r["adopted_todo_id"] for r in data["results"]] == [
        "opp-uid-1",
        None,
        "opp-existing",
        "todo-should-not-write",
    ]
    assert data["results"][0]["adopted_opportunity_id"] == "opp-uid-1"
    assert data["results"][1]["adopted_opportunity_id"] is None
    assert data["results"][2]["adopted_opportunity_id"] == "opp-existing"
    assert "adopted_opportunity_id" not in data["results"][3]


def test_load_extract_resolves_potential_opp_as_opportunity_only():
    extract_rows = [
        _row(
            unique_id="opp-1",
            item_type="POTENTIAL_OPP",
            extract_key="opp_a",
            status="ADOPTED",
            adopted_todo_id="opp-uid-1",
            payload={"claim": "新商机A", "confidence": 0.9},
        ),
        _row(
            unique_id="opp-2",
            item_type="POTENTIAL_OPP",
            extract_key="opp_b",
            status="ADOPTED",
            adopted_todo_id="missing-opp-2",
            payload={"claim": "商机不存在B", "confidence": 0.8},
        ),
        _row(
            unique_id="opp-3",
            item_type="POTENTIAL_OPP",
            extract_key="opp_c",
            status="PENDING",
            adopted_todo_id=None,
            payload={"claim": "待处理C", "confidence": 0.6},
        ),
    ]
    extract_result = MagicMock()
    extract_result.all.return_value = extract_rows
    opp_result = MagicMock()
    opp_result.all.return_value = ["opp-uid-1"]

    session = MagicMock()
    session.exec.side_effect = [extract_result, opp_result]

    data = load_visit_record_extract_response(session, "rec-1")
    by_id = {item["unique_id"]: item for item in data["items"]["POTENTIAL_OPP"]}

    assert by_id["opp-1"]["adopted_opportunity_id"] == "opp-uid-1"
    assert by_id["opp-1"]["adopted_target_type"] == "opportunity"
    assert by_id["opp-1"]["adopted_todo_id"] == "opp-uid-1"

    assert by_id["opp-2"]["adopted_opportunity_id"] is None
    assert by_id["opp-2"]["adopted_target_type"] is None

    assert by_id["opp-3"]["adopted_opportunity_id"] is None
    assert by_id["opp-3"]["adopted_target_type"] is None

    # 只查抽取表和商机表，不再回退查 todo 表
    assert session.exec.call_count == 2
    opp_sql = str(session.exec.call_args_list[1].args[0].compile(compile_kwargs={"literal_binds": True}))
    assert "crm_opportunities" in opp_sql
    assert "opp-uid-1" in opp_sql
    assert "missing-opp-2" in opp_sql


def test_load_extract_skips_target_lookup_when_potential_opp_has_no_adopted_id():
    extract_result = MagicMock()
    extract_result.all.return_value = [
        _row(
            unique_id="opp-1",
            item_type="POTENTIAL_OPP",
            extract_key="opp_a",
            status="PENDING",
            adopted_todo_id=None,
            payload={"claim": "新商机A", "confidence": 0.9},
        )
    ]
    session = MagicMock()
    session.exec.return_value = extract_result

    data = load_visit_record_extract_response(session, "rec-1")
    item = data["items"]["POTENTIAL_OPP"][0]
    assert item["adopted_opportunity_id"] is None
    assert item["adopted_target_type"] is None
    assert session.exec.call_count == 1
