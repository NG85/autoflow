"""Unit tests for weekly followup Replay VISIT node integration."""

from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

from app.core.config import settings
from app.services.crm_weekly_followup_replay import (
    build_rollup_replay_watchlist,
    format_replay_visits_for_prompt,
    load_replay_visit_nodes,
    merge_replay_visit_into_summary,
    replay_for_entity,
)
from app.services.crm_weekly_followup_service import (
    CRMWeeklyFollowupService,
    _EntityKey,
)


def _fake_visit(
    *,
    vid: int,
    record_id: str,
    opportunity_id: str | None = "opp-1",
    opportunity_name: str | None = "试点商机",
    account_id: str = "acc-1",
    account_name: str = "测试客户A",
    visit_date: date = date(2026, 12, 24),
):
    return SimpleNamespace(
        id=vid,
        record_id=record_id,
        opportunity_id=opportunity_id,
        opportunity_name=opportunity_name,
        account_id=account_id,
        account_name=account_name,
        partner_id=None,
        partner_name=None,
        visit_communication_date=visit_date,
        last_modified_time=datetime(2026, 12, 24, 18, 0, 0),
        is_first_visit=False,
    )


def _replay_visit(**overrides):
    data = {
        "entity_type": "opportunity",
        "entity_id": "opp-1",
        "timestamp": datetime(2026, 12, 25, 0, 0, 0),
        "visit_date": "2026-12-25",
        "node_diagnosis": "合同条款澄清获客户主动推进，但审批路径仍未闭环。",
        "inferred_stage": "S5 商务决策与合同签约",
        "health_score": 67.5,
        "risk_level": "High",
        "days_since_last_objective": 8,
        "carried_risks": ["审批链路存在静默停留可能"],
        "recommended_actions": ["锁定法务审查完成时间"],
        "visit_count": 1,
        "visit_diagnoses": [
            {
                "visit_date": "2026-12-25",
                "node_diagnosis": "合同条款澄清获客户主动推进，但审批路径仍未闭环。",
            }
        ],
    }
    data.update(overrides)
    return data


def _visit_node(**overrides):
    data = dict(
        entity_type="DEAL",
        entity_id="opp-1",
        node_type="VISIT",
        timestamp=datetime(2026, 12, 25, 0, 0, 0),
        node_diagnosis="本周拜访诊断",
        inferred_stage="S3",
        health_score=40,
        risk_level="Medium",
        step_no=1,
        days_since_last_objective=3,
        carried_risks=["风险A"],
        node_detail={"recommended_actions": ["动作A"]},
    )
    data.update(overrides)
    return SimpleNamespace(**data)


def test_load_replay_visit_nodes_disabled_does_not_query(monkeypatch):
    monkeypatch.setattr(settings, "CRM_WEEKLY_FOLLOWUP_REPLAY_ENABLED", False)
    session = MagicMock()
    result = load_replay_visit_nodes(
        session,
        week_start=date(2026, 12, 20),
        week_end=date(2026, 12, 26),
        opportunity_ids=["opp-1"],
        account_ids=["acc-1"],
    )
    assert result == {}
    session.exec.assert_not_called()


def test_load_replay_visit_nodes_soft_fails_on_query_error(monkeypatch):
    monkeypatch.setattr(settings, "CRM_WEEKLY_FOLLOWUP_REPLAY_ENABLED", True)
    session = MagicMock()
    session.exec.side_effect = RuntimeError("no such table")
    result = load_replay_visit_nodes(
        session,
        week_start=date(2026, 12, 20),
        week_end=date(2026, 12, 26),
        opportunity_ids=["opp-1"],
        account_ids=[],
    )
    assert result == {}


def test_load_replay_visit_nodes_keeps_in_week_visits_and_latest_state(monkeypatch):
    monkeypatch.setattr(settings, "CRM_WEEKLY_FOLLOWUP_REPLAY_ENABLED", True)
    older = _visit_node(
        timestamp=datetime(2026, 12, 22, 0, 0, 0),
        node_diagnosis="较早拜访诊断",
        risk_level="Medium",
    )
    newer = _visit_node(
        timestamp=datetime(2026, 12, 25, 0, 0, 0),
        node_diagnosis="最近拜访诊断",
        risk_level="High",
        health_score=38,
        carried_risks=["风险B"],
        node_detail={"recommended_actions": ["动作B"]},
    )
    weekly_review = _visit_node(
        node_type="WEEKLY_REVIEW",
        timestamp=datetime(2026, 12, 25, 18, 0, 0),
        node_diagnosis="不应采用的周度结论",
        risk_level="High",
    )
    session = MagicMock()
    session.exec.return_value.all.return_value = [older, newer, weekly_review]
    result = load_replay_visit_nodes(
        session,
        week_start=date(2026, 12, 20),
        week_end=date(2026, 12, 26),
        opportunity_ids=["opp-1"],
        account_ids=[],
    )
    item = result[("opportunity", "opp-1")]
    assert item["node_diagnosis"] == "最近拜访诊断"
    assert item["risk_level"] == "High"
    assert item["visit_count"] == 2
    assert [x["node_diagnosis"] for x in item["visit_diagnoses"]] == [
        "较早拜访诊断",
        "最近拜访诊断",
    ]
    assert "不应采用的周度结论" not in str(item)


def test_load_replay_visit_nodes_drops_nodes_outside_week(monkeypatch):
    monkeypatch.setattr(settings, "CRM_WEEKLY_FOLLOWUP_REPLAY_ENABLED", True)
    last_week = _visit_node(
        timestamp=datetime(2026, 12, 18, 0, 0, 0),
        node_diagnosis="上周拜访诊断",
    )
    this_week = _visit_node(
        timestamp=datetime(2026, 12, 25, 0, 0, 0),
        node_diagnosis="本周拜访诊断",
        risk_level="High",
    )
    session = MagicMock()
    session.exec.return_value.all.return_value = [last_week, this_week]
    result = load_replay_visit_nodes(
        session,
        week_start=date(2026, 12, 20),
        week_end=date(2026, 12, 26),
        opportunity_ids=["opp-1"],
        account_ids=[],
    )
    assert result[("opportunity", "opp-1")]["node_diagnosis"] == "本周拜访诊断"
    assert result[("opportunity", "opp-1")]["visit_count"] == 1


def test_replay_for_entity_skips_partner():
    replay_visits = {("opportunity", "opp-1"): _replay_visit()}
    assert replay_for_entity(replay_visits, "partner", "p-1") is None
    assert replay_for_entity(replay_visits, "opportunity", "opp-1")["risk_level"] == "High"


def test_merge_replay_visit_into_claims_summary():
    progress, risks = merge_replay_visit_into_summary(
        "客户确认下周启动POC",
        "安全团队质疑私有化架构",
        _replay_visit(),
    )
    assert "客户确认下周启动POC" in progress
    assert "合同条款澄清获客户主动推进" in progress
    assert "安全团队质疑私有化架构" in risks
    assert "审批链路存在静默停留可能" in risks
    assert len(progress) <= 120
    assert len(risks) <= 120


def test_entity_prompt_includes_replay_visit_block():
    svc = CRMWeeklyFollowupService()
    key = _EntityKey(department_name="华东区", entity_type="account", entity_id="acc-1")
    prompt = svc._build_entity_prompt(
        key,
        [{"account_name": "测试客户A", "context": "本周上门沟通方案"}],
        replay_visit=_replay_visit(entity_type="account", entity_id="acc-1"),
    )
    assert "【本周 Replay 拜访节点" in prompt
    assert "合同条款澄清获客户主动推进" in prompt
    assert "本周上门沟通方案" in prompt
    assert "S5 商务决策与合同签约" in prompt
    assert "WEEKLY_REVIEW" not in prompt
    assert "周度判断" not in prompt


def test_entity_prompt_without_replay_keeps_visit_only_section():
    svc = CRMWeeklyFollowupService()
    key = _EntityKey(department_name="华东区", entity_type="account", entity_id="acc-1")
    prompt = svc._build_entity_prompt(
        key,
        [{"account_name": "测试客户A", "context": "本周上门沟通方案"}],
    )
    assert "【本周 Replay 拜访节点" not in prompt
    assert "本周拜访记录摘要：" in prompt
    assert "本周上门沟通方案" in prompt


def test_rollup_prompt_injects_replay_watchlist_and_account_visit():
    svc = CRMWeeklyFollowupService()
    opp_key = _EntityKey(department_name="华东区", entity_type="opportunity", entity_id="opp-1")
    acc_key = _EntityKey(department_name="华东区", entity_type="account", entity_id="acc-2")
    partner_key = _EntityKey(department_name="华东区", entity_type="partner", entity_id="p-1")
    opp_visit = _fake_visit(vid=1, record_id="V-1")
    acc_visit = _fake_visit(
        vid=2,
        record_id="V-2",
        opportunity_id=None,
        opportunity_name=None,
        account_id="acc-2",
        account_name="纯客户C",
    )
    partner_visit = _fake_visit(
        vid=3,
        record_id="V-3",
        opportunity_id=None,
        opportunity_name=None,
        account_id="",
        account_name="",
    )
    replay_visits = {
        ("opportunity", "opp-1"): _replay_visit(),
        ("account", "acc-2"): _replay_visit(
            entity_type="account",
            entity_id="acc-2",
            node_diagnosis="客户侧推进停滞。",
            risk_level="Medium",
            days_since_last_objective=9,
            visit_diagnoses=[
                {"visit_date": "2026-12-24", "node_diagnosis": "客户侧推进停滞。"}
            ],
        ),
    }
    prompt = svc._build_rollup_prompt(
        week_start=date(2026, 12, 20),
        week_end=date(2026, 12, 26),
        scope="department",
        department_name="华东区",
        record_groups=[
            (opp_key, [opp_visit]),
            (acc_key, [acc_visit]),
            (partner_key, [partner_visit]),
        ],
        visit_context_cache={1: "商机拜访摘要", 2: "纯客户拜访摘要", 3: "伙伴拜访摘要"},
        replay_visits=replay_visits,
        entity_summary_by_key={
            acc_key: ("客户确认继续评估", ""),
        },
    )
    assert "本周 Replay 高风险或停滞实体：" in prompt
    assert "测试客户A / 试点商机" in prompt
    assert "[拜访诊断] 客户侧推进停滞。" in prompt
    assert "伙伴拜访摘要" in prompt


def test_watchlist_ignores_low_risk_fresh_visits():
    key = _EntityKey(department_name="华东区", entity_type="opportunity", entity_id="opp-1")
    visit = _fake_visit(vid=1, record_id="V-1")
    text = build_rollup_replay_watchlist(
        [(key, [visit])],
        {
            ("opportunity", "opp-1"): _replay_visit(
                risk_level="Low",
                days_since_last_objective=1,
            )
        },
        stall_days=7,
    )
    assert text == ""


def test_format_replay_visits_for_prompt_empty():
    assert format_replay_visits_for_prompt(None) == ""
    assert format_replay_visits_for_prompt({}) == ""


def test_merge_keeps_diagnosis_when_claims_already_fill_limit():
    claims_progress = "甲" * 40 + "；" + "乙" * 40 + "；" + "丙" * 37
    assert len(claims_progress) == 119
    diagnosis = "合同条款澄清获客户主动推进，但审批路径仍未闭环。"
    progress, risks = merge_replay_visit_into_summary(
        claims_progress,
        "丁" * 119,
        _replay_visit(node_diagnosis=diagnosis, carried_risks=["审批链路存在静默停留可能"]),
    )
    assert diagnosis in progress
    assert "甲" in progress
    assert "审批链路存在静默停留可能" in risks
    assert "丁" in risks
    assert len(progress) <= 120
    assert len(risks) <= 120


def test_merge_keeps_claims_when_diagnosis_exceeds_limit():
    claims_progress = "客户确认下周启动POC并锁定实施范围"
    diagnosis = "现场拜访实现从邀约到实质对话突破，" + ("推进阻力仍在，" * 20)
    assert len(diagnosis) > 120
    progress, _risks = merge_replay_visit_into_summary(
        claims_progress,
        "",
        _replay_visit(node_diagnosis=diagnosis),
    )
    assert "客户确认下周启动POC" in progress
    assert "现场拜访实现从邀约到实质对话突破" in progress
    assert len(progress) <= 120


def test_merge_strips_internal_evidence_and_keeps_claims_risks():
    claims_risks = "安全团队质疑私有化架构，需补充测评材料"
    carried = (
        "[RISK-03] 口头点头与单方结论型假性推进风险：客户对部署口径均为口头确认"
        " [依据: CLM-D699B9DCD17C6374 / CLM-F5ABCAFB1C3EF7B5]"
    )
    _progress, risks = merge_replay_visit_into_summary(
        "客户确认下周启动POC",
        claims_risks,
        _replay_visit(carried_risks=[carried]),
    )
    assert "安全团队质疑私有化架构" in risks
    assert "口头点头与单方结论型假性推进风险" in risks
    assert "依据" not in risks
    assert "CLM-" not in risks
    assert "RISK-03" not in risks
    assert len(risks) <= 120


def test_watchlist_matches_lowercase_high_risk_and_uses_opportunity_label():
    key = _EntityKey(department_name="华东区", entity_type="opportunity", entity_id="opp-1")
    visit = _fake_visit(vid=1, record_id="V-1")
    text = build_rollup_replay_watchlist(
        [(key, [visit])],
        {
            ("opportunity", "opp-1"): _replay_visit(
                risk_level="high",
                days_since_last_objective=1,
            )
        },
        stall_days=7,
    )
    assert "测试客户A / 试点商机" in text
    assert "风险high" in text


def test_load_replay_visit_nodes_breaks_timestamp_tie_with_step_no(monkeypatch):
    monkeypatch.setattr(settings, "CRM_WEEKLY_FOLLOWUP_REPLAY_ENABLED", True)
    earlier_step = _visit_node(
        timestamp=datetime(2026, 12, 25, 0, 0, 0),
        step_no=1,
        node_diagnosis="同日较早节点",
        risk_level="Medium",
    )
    later_step = _visit_node(
        timestamp=datetime(2026, 12, 25, 0, 0, 0),
        step_no=2,
        node_diagnosis="同日较晚节点",
        risk_level="High",
    )
    session = MagicMock()
    session.exec.return_value.all.return_value = [later_step, earlier_step]
    result = load_replay_visit_nodes(
        session,
        week_start=date(2026, 12, 20),
        week_end=date(2026, 12, 26),
        opportunity_ids=["opp-1"],
        account_ids=[],
    )
    item = result[("opportunity", "opp-1")]
    assert item["node_diagnosis"] == "同日较晚节点"
    assert item["step_no"] == 2
    assert item["visit_count"] == 2


def test_rollup_claims_summary_appends_replay_diagnosis_when_missing():
    svc = CRMWeeklyFollowupService()
    opp_key = _EntityKey(department_name="华东区", entity_type="opportunity", entity_id="opp-1")
    opp_visit = _fake_visit(vid=1, record_id="V-1")
    prompt = svc._build_rollup_prompt(
        week_start=date(2026, 12, 20),
        week_end=date(2026, 12, 26),
        scope="department",
        department_name="华东区",
        record_groups=[(opp_key, [opp_visit])],
        visit_context_cache={1: "商机拜访摘要"},
        claims_by_opp_id={
            "opp-1": [
                {
                    "claim_id": "CLM-1",
                    "claim_type": "customer_commitment",
                    "polarity": "Support",
                    "statement": "确认下周启动POC",
                    "source_record_id": "V-1",
                }
            ]
        },
        entity_summary_by_key={opp_key: ("客户确认下周启动POC", "审批尚未闭环")},
        replay_visits={("opportunity", "opp-1"): _replay_visit()},
    )
    assert "[进展] 客户确认下周启动POC" in prompt
    assert "[拜访诊断] 合同条款澄清获客户主动推进，但审批路径仍未闭环。" in prompt
    assert "商机拜访摘要" not in prompt
