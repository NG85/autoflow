"""Unit tests for CRMWeeklyFollowupService + AldebaranClient claims integration."""

from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

from app.services.aldebaran_service import AldebaranClient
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
    account_name: str = "测试客户A",
    visit_date: date = date(2026, 12, 10),
    is_first_visit: bool = False,
):
    return SimpleNamespace(
        id=vid,
        record_id=record_id,
        opportunity_id=opportunity_id,
        opportunity_name=opportunity_name,
        account_id="acc-1",
        account_name=account_name,
        partner_id=None,
        partner_name=None,
        external_collaboration_partner_id=None,
        external_collaboration_partner_name=None,
        visit_communication_date=visit_date,
        last_modified_time=datetime(2026, 12, 10, 18, 0, 0),
        is_first_visit=is_first_visit,
    )


def test_aldebaran_client_query_opportunity_claims_batches_and_soft_fails():
    session = MagicMock()
    resp_ok = MagicMock()
    resp_ok.raise_for_status.return_value = None
    resp_ok.json.return_value = {
        "status": "success",
        "data": {
            "claims_by_opportunity": {
                "opp-1": [{"claim_id": "CLM-1", "statement": "确认POC"}],
            }
        },
    }
    resp_fail = MagicMock()
    resp_fail.raise_for_status.side_effect = RuntimeError("timeout")
    session.post.side_effect = [resp_ok, resp_fail]

    client = AldebaranClient(base_url="http://aldebaran.test", session=session)
    result = client.query_opportunity_claims(
        ["opp-1", "opp-2", "opp-3"],
        report_date="2026-12-12",
        lookback_days=7,
        batch_size=2,
    )
    assert session.post.call_count == 2
    assert list(result.keys()) == ["opp-1"]
    assert result["opp-1"][0]["claim_id"] == "CLM-1"


def test_entity_prompt_uses_claim_first_sections():
    svc = CRMWeeklyFollowupService()
    key = _EntityKey(department_name="华东区", entity_type="opportunity", entity_id="opp-1")
    claims = [
        {
            "claim_id": "CLM-P",
            "claim_type": "customer_commitment",
            "polarity": "Support",
            "statement": "客户确认下周启动POC",
            "exact_quote": "下周一拉群启动POC",
            "verification_status": "Claimed",
            "evidence_grade": "E2",
            "is_in_progress": False,
            "event_date": "2026-12-10",
            "source_record_id": "VISIT-1",
        },
        {
            "claim_id": "CLM-R",
            "claim_type": "internal_objection",
            "polarity": "Refute",
            "statement": "安全团队质疑私有化架构",
            "exact_quote": "安全评审还没过",
            "verification_status": "Claimed",
            "evidence_grade": "E2",
            "is_in_progress": True,
            "event_date": "2026-12-11",
            "source_record_id": "VISIT-1",
        },
    ]
    prompt = svc._build_entity_prompt(
        key,
        [{"opportunity_name": "试点商机", "account_name": "测试客户A", "context": "当天补充拜访"}],
        claims=claims,
    )
    assert "【本周结构化商机声明" in prompt
    assert "推进与共识类" in prompt
    assert "风险/异议/阻塞/进行中类" in prompt
    assert "客户确认下周启动POC" in prompt
    assert "安全团队质疑私有化架构" in prompt
    assert "当天补充拜访" in prompt


def test_rollup_prompt_injects_claim_clusters_and_reuses_entity_summary():
    svc = CRMWeeklyFollowupService()
    key1 = _EntityKey(department_name="华东区", entity_type="opportunity", entity_id="opp-1")
    key2 = _EntityKey(department_name="华东区", entity_type="opportunity", entity_id="opp-2")
    key3 = _EntityKey(department_name="华东区", entity_type="account", entity_id="acc-3")

    v1 = _fake_visit(vid=1, record_id="V-1", opportunity_id="opp-1", account_name="客户A")
    v2 = _fake_visit(vid=2, record_id="V-2", opportunity_id="opp-2", account_name="客户B")
    v3 = _fake_visit(vid=3, record_id="V-3", opportunity_id=None, opportunity_name=None, account_name="纯客户C")

    claims_by_opp = {
        "opp-1": [
            {
                "claim_id": "CLM-1",
                "claim_type": "competitor",
                "polarity": "Refute",
                "statement": "竞品降价",
                "source_record_id": "V-1",
            }
        ],
        "opp-2": [
            {
                "claim_id": "CLM-2",
                "claim_type": "competitor",
                "polarity": "Refute",
                "statement": "竞品介入",
                "source_record_id": "V-2",
            },
            {
                "claim_id": "CLM-3",
                "claim_type": "customer_commitment",
                "polarity": "Support",
                "statement": "确认报价单",
                "source_record_id": "V-2",
            },
        ],
    }

    prompt = svc._build_rollup_prompt(
        week_start=date(2026, 12, 6),
        week_end=date(2026, 12, 12),
        scope="department",
        department_name="华东区",
        record_groups=[(key1, [v1]), (key2, [v2]), (key3, [v3])],
        visit_context_cache={1: "RAW_VISIT_1_SHOULD_BE_SKIPPED", 2: "RAW_VISIT_2_SHOULD_BE_SKIPPED", 3: "纯客户C原始拜访摘要"},
        claims_by_opp_id=claims_by_opp,
        entity_summary_by_key={
            key1: ("客户A推进到方案确认", "竞品降价施压"),
        },
    )
    # Deterministic cluster aggregation
    assert "本周结构化进展与卡点分布" in prompt
    assert "competitor(2家: 客户A、客户B)" in prompt
    assert "customer_commitment(1家: 客户B)" in prompt
    # opp-1 reuses Layer 1 summary instead of raw visit text
    assert "[进展] 客户A推进到方案确认" in prompt
    assert "[风险] 竞品降价施压" in prompt
    assert "RAW_VISIT_1_SHOULD_BE_SKIPPED" not in prompt
    # opp-2 (no Layer 1 summary) uses compressed claims instead of raw visit text
    assert "[competitor/Refute] 竞品介入" in prompt
    assert "RAW_VISIT_2_SHOULD_BE_SKIPPED" not in prompt
    # non-opp acc-3 falls back to original visit text
    assert "纯客户C原始拜访摘要" in prompt


def test_compose_entity_summary_from_claims_dedups_by_type_and_handles_risk_only():
    claims = [
        {
            "claim_type": "customer_commitment",
            "polarity": "Support",
            "statement": "客户确认下周启动POC。",
            "is_in_progress": False,
        },
        {
            "claim_type": "customer_commitment",  # duplicate type should be deduped
            "polarity": "Support",
            "statement": "客户再次口头确认POC",
            "is_in_progress": False,
        },
        {
            "claim_type": "solution_requirement",
            "polarity": "Support",
            "statement": "明确私有化部署与高可用需求",
            "is_in_progress": False,
        },
        {
            "claim_type": "competitor",
            "polarity": "Refute",
            "statement": "竞品A降价15%抢单",
            "is_in_progress": False,
        },
        {
            "claim_type": "commercial_terms",
            "polarity": "Support",
            "statement": "预算审批走流程中",
            "is_in_progress": True,
        },
    ]
    progress, risks = CRMWeeklyFollowupService._compose_entity_summary_from_claims(claims)
    assert progress == "客户确认下周启动POC；明确私有化部署与高可用需求"
    assert risks == "竞品A降价15%抢单；预算审批走流程中（进行中）"

    # Risk-only case falls back to conservative progress text
    prog2, rsk2 = CRMWeeklyFollowupService._compose_entity_summary_from_claims(
        [
            {
                "claim_type": "internal_objection",
                "polarity": "Refute",
                "statement": "安全团队提出异议",
                "is_in_progress": False,
            }
        ]
    )
    assert "推进有限" in prog2
    assert rsk2 == "安全团队提出异议"
