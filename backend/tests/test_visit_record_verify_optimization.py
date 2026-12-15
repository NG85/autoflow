"""Unit tests for verify_visit_record & save_engine optimizations."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

from app.api.routes.crm.visit_records.router import verify_visit_record
from app.crm import save_engine


def test_match_visit_method_candidate_prefers_longest_match():
    candidates = ["会议", "线上会议", "线下拜访", "拜访"]
    assert save_engine._match_visit_method_candidate("线上会议", candidates) == "线上会议"
    assert save_engine._match_visit_method_candidate("沟通方式：线上会议", candidates) == "线上会议"
    assert save_engine._match_visit_method_candidate("安排线下拜访", candidates) == "线下拜访"
    assert save_engine._match_visit_method_candidate("未知方式", candidates) == ""


def test_get_visit_method_candidates_caches_within_ttl():
    mock_session = MagicMock()
    mock_session.exec.return_value.all.return_value = ["线上会议", "电话"]

    first = save_engine.get_visit_method_candidates(mock_session, force_refresh=True)
    second = save_engine.get_visit_method_candidates(mock_session)

    assert first == ["线上会议", "电话"]
    assert second == ["线上会议", "电话"]
    assert mock_session.exec.call_count == 1


def test_extract_risk_and_visit_method_single_llm_call():
    llm_payload = json.dumps(
        {
            "evidences": ["客户担心数据迁移失败"],
            "risk": "客户担心数据迁移失败，需提供回滚方案。",
            "visit_communication_method": "线上会议",
        },
        ensure_ascii=False,
    )
    with patch("app.crm.save_engine.call_ark_llm", return_value=llm_payload) as mock_llm:
        risk, method = save_engine.extract_risk_and_visit_method_from_content(
            "今天线上会议，客户担心数据迁移失败",
            method_candidates=["会议", "线上会议", "电话"],
        )
    assert mock_llm.call_count == 1
    assert "数据迁移失败" in risk
    assert method == "线上会议"


def test_process_visit_record_whitespace_only_short_circuits():
    with patch("app.crm.save_engine.extract_followup_record_and_next_steps") as mock_ext:
        res = save_engine.process_visit_record_content_reliable(
            followup_content="   \n\t  ",
            followup_record="  ",
            next_steps="",
        )
    assert res["followup_quality_level_zh"] == "不合格"
    mock_ext.assert_not_called()


def test_verify_visit_record_uses_combined_call_and_soft_degrades_on_aux_error():
    mock_session = MagicMock()
    mock_user = MagicMock()
    quality_out = {
        "followup_record": "拜访正文",
        "followup_record_zh": "拜访正文",
        "followup_record_en": "Visit body",
        "next_steps": "下周发方案",
        "next_steps_zh": "下周发方案",
        "next_steps_en": "Send proposal",
        "followup_quality_level_zh": "合格",
        "followup_quality_reason_zh": "要素完整",
        "followup_quality_level_en": "qualified",
        "followup_quality_reason_en": "Complete",
        "next_steps_quality_level_zh": "合格",
        "next_steps_quality_reason_zh": "明确",
        "next_steps_quality_level_en": "qualified",
        "next_steps_quality_reason_en": "Clear",
    }

    # 1) Combined path
    with (
        patch("app.crm.save_engine.get_visit_method_candidates", return_value=["线上会议", "电话"]),
        patch("app.crm.save_engine.process_visit_record_content_reliable", return_value=quality_out),
        patch(
            "app.crm.save_engine.extract_risk_and_visit_method_from_content",
            return_value=("预算紧张", "线上会议"),
        ) as mock_combined,
    ):
        resp = verify_visit_record(
            db_session=mock_session,
            user=mock_user,
            followup_content="线上会议聊方案，客户预算紧张",
            followup_record=None,
            next_steps=None,
            remarks="",
            visit_communication_method="",
        )
    assert resp["code"] == 0
    assert resp["data"]["remarks"] == "[SIA提取] 预算紧张"
    assert resp["data"]["visit_communication_method"] == "线上会议"
    assert mock_combined.call_count == 1

    # 2) Auxiliary error soft-degrades without breaking quality result
    with (
        patch("app.crm.save_engine.get_visit_method_candidates", return_value=["线上会议"]),
        patch("app.crm.save_engine.process_visit_record_content_reliable", return_value=quality_out),
        patch(
            "app.crm.save_engine.extract_risk_and_visit_method_from_content",
            side_effect=RuntimeError("llm hiccup"),
        ),
    ):
        resp2 = verify_visit_record(
            db_session=mock_session,
            user=mock_user,
            followup_content="线上会议聊方案",
            followup_record=None,
            next_steps=None,
            remarks="",
            visit_communication_method="",
        )
    assert resp2["code"] == 0
    assert resp2["data"]["followup"]["level_zh"] == "合格"
    assert resp2["data"]["remarks"] == ""
    assert resp2["data"]["visit_communication_method"] == ""


def test_safe_parse_json_object_strips_markdown_fence():
    fenced = '```json\n{"followup_quality_zh": {"level": "合格"}}\n```'
    parsed = save_engine._safe_parse_json_object(fenced)
    assert parsed["followup_quality_zh"]["level"] == "合格"


def test_followup_quality_guardrail_enforces_evidence_consistency():
    # LLM contradicts itself: feedbacks=[] but claims 合格 -> forced 不合格
    contradicted = json.dumps(
        {
            "followup_quality_zh": {
                "actions": ["演示了红绿灯质检"],
                "feedbacks": [],
                "level": "合格",
                "reason": "演示了产品",
                "reason_en": "Demonstrated product.",
            }
        },
        ensure_ascii=False,
    )
    with patch("app.crm.save_engine.call_ark_llm", return_value=f"```json\n{contradicted}\n```"):
        res = save_engine.assess_followup_quality_bilingual("演示了红绿灯质检", "")
    assert res["followup_quality_level_zh"] == "不合格"
    assert res["followup_quality_level_en"] == "unqualified"

    # LLM claims 优秀 with only 1 action -> downgraded to 合格
    overrated = json.dumps(
        {
            "followup_quality_zh": {
                "actions": ["演示了红绿灯质检"],
                "feedbacks": ["客户认可红绿灯质检"],
                "level": "优秀",
                "reason": "内容清晰",
                "reason_en": "Clear content.",
            }
        },
        ensure_ascii=False,
    )
    with patch("app.crm.save_engine.call_ark_llm", return_value=overrated):
        res2 = save_engine.assess_followup_quality_bilingual("演示了红绿灯质检，客户认可", "")
    assert res2["followup_quality_level_zh"] == "合格"
    assert res2["followup_quality_level_en"] == "qualified"


def test_next_steps_quality_guardrail_enforces_time_and_closed_case():
    # Missing time_points and not closed_case -> forced 不合格
    no_time = json.dumps(
        {
            "next_steps_quality_zh": {
                "closed_case": False,
                "actions": ["发送报价方案"],
                "time_points": [],
                "outcomes": ["推进报价确认"],
                "level": "合格",
                "reason": "动作具体",
                "reason_en": "Concrete action.",
            }
        },
        ensure_ascii=False,
    )
    with patch("app.crm.save_engine.call_ark_llm", return_value=no_time):
        res = save_engine.assess_next_steps_quality_bilingual("尽快发送报价方案", "")
    assert res["next_steps_quality_level_zh"] == "不合格"

    # closed_case=True allows 合格 without actions/time_points
    closed = json.dumps(
        {
            "next_steps_quality_zh": {
                "closed_case": True,
                "actions": [],
                "time_points": [],
                "outcomes": [],
                "level": "合格",
                "reason": "商机已关闭，无需后续动作",
                "reason_en": "Deal closed; no further action needed.",
            }
        },
        ensure_ascii=False,
    )
    with patch("app.crm.save_engine.call_ark_llm", return_value=closed):
        res2 = save_engine.assess_next_steps_quality_bilingual("客户取消采购，商机关闭，无后续计划", "")
    assert res2["next_steps_quality_level_zh"] == "合格"


def test_quality_assessment_llm_failure_returns_empty_level_not_unqualified():
    # 1) Exception -> level_zh="" & level_en="" (never pollutes DB/KPI with 不合格)
    with patch("app.crm.save_engine.call_ark_llm", side_effect=RuntimeError("llm timeout")):
        fu = save_engine.assess_followup_quality_bilingual("演示了红绿灯质检，客户认可", "")
        ns = save_engine.assess_next_steps_quality_bilingual("下周三前发送报价", "")
    assert fu["followup_quality_level_zh"] == ""
    assert fu["followup_quality_level_en"] == ""
    assert "失败" in fu["followup_quality_reason_zh"]
    assert ns["next_steps_quality_level_zh"] == ""
    assert ns["next_steps_quality_level_en"] == ""

    # 2) Missing wrapper key in JSON -> treated as AI format failure, not 不合格
    with patch("app.crm.save_engine.call_ark_llm", return_value="{}"):
        batch = save_engine.assess_quality_batch("演示了产品，客户认可", "", "", "")
    assert batch["followup_quality_level_zh"] == ""
    assert batch["followup_quality_level_en"] == ""
    # Genuinely empty next_steps still returns 不合格
    assert batch["next_steps_quality_level_zh"] == "不合格"
    assert batch["next_steps_quality_level_en"] == "unqualified"


def test_verify_visit_record_soft_degrades_on_quality_error():
    mock_session = MagicMock()
    mock_user = MagicMock()
    with (
        patch("app.crm.save_engine.get_visit_method_candidates", return_value=["线上会议"]),
        patch(
            "app.crm.save_engine.process_visit_record_content_reliable",
            side_effect=RuntimeError("quality boom"),
        ),
        patch(
            "app.crm.save_engine.extract_risk_and_visit_method_from_content",
            return_value=("客户预算待审批", "线上会议"),
        ),
    ):
        resp = verify_visit_record(
            db_session=mock_session,
            user=mock_user,
            followup_content=None,
            followup_record="今天线上会议演示了方案",
            next_steps="下周二发正式报价",
            remarks="",
            visit_communication_method="",
        )
    assert resp["code"] == 0
    assert resp["data"]["followup"]["level_zh"] == ""
    assert resp["data"]["followup"]["level_en"] == ""
    assert resp["data"]["followup"]["content"] == "今天线上会议演示了方案"
    assert resp["data"]["next_steps"]["level_zh"] == ""
    assert resp["data"]["next_steps"]["content"] == "下周二发正式报价"
    assert resp["data"]["remarks"] == "[SIA提取] 客户预算待审批"
    assert resp["data"]["visit_communication_method"] == "线上会议"


def test_verify_visit_record_respects_configurable_timeout_and_aux_budget():
    import time
    from app.core.config import settings

    assert settings.CRM_VISIT_RECORD_VERIFY_QUALITY_TIMEOUT_SECONDS >= 60.0
    assert settings.CRM_VISIT_RECORD_VERIFY_AUX_TIMEOUT_SECONDS >= 30.0

    mock_session = MagicMock()
    mock_user = MagicMock()
    quality_out = {
        "followup_record": "拜访正文",
        "followup_record_zh": "拜访正文",
        "followup_record_en": "Visit body",
        "next_steps": "下周发方案",
        "next_steps_zh": "下周发方案",
        "next_steps_en": "Send proposal",
        "followup_quality_level_zh": "合格",
        "followup_quality_reason_zh": "要素完整",
        "followup_quality_level_en": "qualified",
        "followup_quality_reason_en": "Complete",
        "next_steps_quality_level_zh": "合格",
        "next_steps_quality_reason_zh": "明确",
        "next_steps_quality_level_en": "qualified",
        "next_steps_quality_reason_en": "Clear",
    }

    def slow_quality(**kwargs):
        time.sleep(0.25)
        return quality_out

    with (
        patch("app.crm.save_engine.get_visit_method_candidates", return_value=["线上会议"]),
        patch("app.crm.save_engine.process_visit_record_content_reliable", side_effect=slow_quality),
        patch(
            "app.crm.save_engine.extract_risk_and_visit_method_from_content",
            return_value=("客户关注交付周期", "线上会议"),
        ),
        patch.object(settings, "CRM_VISIT_RECORD_VERIFY_QUALITY_TIMEOUT_SECONDS", 2.0),
        patch.object(settings, "CRM_VISIT_RECORD_VERIFY_AUX_TIMEOUT_SECONDS", 1.0),
    ):
        resp = verify_visit_record(
            db_session=mock_session,
            user=mock_user,
            followup_content=None,
            followup_record="今天线上会议演示了方案",
            next_steps="下周二发正式报价",
            remarks="",
            visit_communication_method="",
        )
    assert resp["code"] == 0
    assert resp["data"]["followup"]["level_zh"] == "合格"
    assert resp["data"]["remarks"] == "[SIA提取] 客户关注交付周期"
    assert resp["data"]["visit_communication_method"] == "线上会议"

    def very_slow_quality(**kwargs):
        time.sleep(1.5)
        return quality_out

    with (
        patch("app.crm.save_engine.get_visit_method_candidates", return_value=["线上会议"]),
        patch("app.crm.save_engine.process_visit_record_content_reliable", side_effect=very_slow_quality),
        patch(
            "app.crm.save_engine.extract_risk_and_visit_method_from_content",
            return_value=("客户关注交付周期", "线上会议"),
        ),
        patch.object(settings, "CRM_VISIT_RECORD_VERIFY_QUALITY_TIMEOUT_SECONDS", 1.0),
        patch.object(settings, "CRM_VISIT_RECORD_VERIFY_AUX_TIMEOUT_SECONDS", 1.0),
    ):
        resp_timeout = verify_visit_record(
            db_session=mock_session,
            user=mock_user,
            followup_content=None,
            followup_record="今天线上会议演示了方案",
            next_steps="下周二发正式报价",
            remarks="",
            visit_communication_method="",
        )
    assert resp_timeout["code"] == 0
    assert resp_timeout["data"]["followup"]["level_zh"] == ""
    assert "超时" in resp_timeout["data"]["followup"]["reason_zh"]
    # Already-completed aux result is still preserved even when aux_remaining == 0
    assert resp_timeout["data"]["remarks"] == "[SIA提取] 客户关注交付周期"
    assert resp_timeout["data"]["visit_communication_method"] == "线上会议"


def test_call_ark_llm_logs_elapsed_usage_and_reasoning(caplog):
    import logging
    from app.utils import ark_llm

    fake_resp = MagicMock()
    fake_resp.json.return_value = {
        "choices": [
            {
                "message": {
                    "content": '{"ok": true}',
                    "reasoning_content": "先核对规则再输出JSON",
                }
            }
        ],
        "usage": {
            "prompt_tokens": 1200,
            "completion_tokens": 350,
            "total_tokens": 1550,
            "completion_tokens_details": {"reasoning_tokens": 280},
        },
    }

    with (
        caplog.at_level(logging.INFO, logger=ark_llm.__name__),
        patch.object(ark_llm, "_post_ark_llm_request", return_value=fake_resp),
    ):
        out = ark_llm.call_ark_llm("test prompt", temperature=0)

    assert out == '{"ok": true}'
    assert any(
        "Ark LLM completed:" in rec.message
        and "reasoning_chars=12" in rec.message
        and "reasoning_tokens=280" in rec.message
        and "prompt_tokens=1200" in rec.message
        and "completion_tokens=350" in rec.message
        for rec in caplog.records
    )


def test_call_ark_llm_thinking_toggle():
    from app.core.config import settings
    from app.utils import ark_llm

    fake_resp = MagicMock()
    fake_resp.json.return_value = {
        "choices": [{"message": {"content": "ok"}}],
    }

    # 1) Default empty config omits `thinking` field
    with (
        patch.object(settings, "ARK_THINKING_TYPE", ""),
        patch.object(ark_llm, "_post_ark_llm_request", return_value=fake_resp) as mock_post,
    ):
        ark_llm.call_ark_llm("hello")
    assert "thinking" not in mock_post.call_args.args[2]

    # 2) Global config ARK_THINKING_TYPE="disabled" sets thinking={"type": "disabled"}
    with (
        patch.object(settings, "ARK_THINKING_TYPE", "disabled"),
        patch.object(ark_llm, "_post_ark_llm_request", return_value=fake_resp) as mock_post,
    ):
        ark_llm.call_ark_llm("hello")
    assert mock_post.call_args.args[2]["thinking"] == {"type": "disabled"}

    # 3) Per-call override (bool or str) takes precedence over config
    with (
        patch.object(settings, "ARK_THINKING_TYPE", "disabled"),
        patch.object(ark_llm, "_post_ark_llm_request", return_value=fake_resp) as mock_post,
    ):
        ark_llm.call_ark_llm("hello", thinking=True)
    assert mock_post.call_args.args[2]["thinking"] == {"type": "enabled"}

    with (
        patch.object(settings, "ARK_THINKING_TYPE", "enabled"),
        patch.object(ark_llm, "_post_ark_llm_request", return_value=fake_resp) as mock_post,
    ):
        ark_llm.call_ark_llm("hello", thinking="off")
    assert mock_post.call_args.args[2]["thinking"] == {"type": "disabled"}
