"""一线销售今日重点：组装过滤、本人查询、推送跳过。"""

import json
from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from app.api.routes.notification_schemas import SalesTodayHighlightsPushRequest
from app.services.report_push_policy import parse_report_push_policy
from app.services.sales_today_highlights import (
    assemble_sales_highlights,
    card_action_buttons,
    card_blue_links,
    deliver_highlight_card,
    handle_sales_today_highlights,
    highlights_for_viewer,
    highlights_payload,
    load_sales_extract_rows,
    next_week_plan_link,
    render_card_links,
    render_card_markdown,
    render_dingtalk_markdown,
    render_embedded_personal_markdown,
    week_followup_link,
    week_meeting_link,
    week_task_summary_link,
)
from app.services.sales_week_visits import summarize_week_visit_recaps

MONDAY = date(2026, 10, 12)
FRIDAY = date(2026, 10, 9)
THURSDAY = date(2026, 10, 8)


def _row(
    item_type,
    payload,
    *,
    subject_id="oauth-1",
    card_links=None,
    unique_id="u1",
    account_id=None,
    opportunity_id=None,
    subject_type="USER",
    audience="sales",
    status="PENDING",
    extract_key=None,
    created_at=None,
    feedback=None,
    feedback_comment=None,
    adopted_todo_id=None,
):
    return {
        "unique_id": unique_id,
        "subject_type": subject_type,
        "subject_id": subject_id,
        "audience": audience,
        "status": status,
        "is_deleted": 0,
        "item_type": item_type,
        "extract_key": unique_id if extract_key is None else extract_key,
        "account_id": account_id,
        "opportunity_id": opportunity_id,
        "card_links": card_links or [],
        "payload": payload,
        "created_at": created_at,
        "feedback": feedback,
        "feedback_comment": feedback_comment,
        "adopted_todo_id": adopted_todo_id,
        "reject_reason": None,
        "feedback_at": None,
    }


def _names():
    return {
        "accounts": {"acc-1": "甲客户"},
        "opportunities": {"opp-1": "乙商机"},
    }


def test_schema_defaults():
    payload = SalesTodayHighlightsPushRequest()
    assert payload.type == "sales_today_highlights"
    assert payload.report_date is None
    assert payload.recipient_user_ids is None


def test_thursday_drops_next_week_and_unchanged_risk_keeps_resolved(monkeypatch):
    monkeypatch.setattr(
        "app.services.sales_today_highlights.build_sales_today_highlights_url",
        lambda report_date, section: f"https://example.com/v2/today-highlights?date={report_date}&tab={section}",
    )
    rows = [
        _row(
            "IMMEDIATE_ACTION",
            {"claim": "确认排期", "why_today": "今天不定就延期", "confidence": 0.9, "todo_id": "todo-imm"},
            unique_id="imm",
            account_id="acc-1",
            opportunity_id="opp-1",
            card_links=[{"key": "immediate_today", "title": "立即处理"}],
        ),
        _row(
            "OPEN_RISK",
            {"claim": "没变化", "risk_change": "unchanged", "risk_status": "active", "confidence": 0.8},
            unique_id="same",
        ),
        _row(
            "OPEN_RISK",
            {"claim": "窗口关掉了", "risk_change": "resolved", "risk_status": "resolved", "confidence": 0.4},
            unique_id="closed",
            card_links=[{"key": "open_risks", "title": "商机风险"}],
        ),
        _row(
            "NEXT_WEEK_ACTION_CANDIDATE",
            {"claim": "下周拜访", "confirm_prompt": "这件下周还做吗", "coverage": "partial", "confidence": 0.7},
            unique_id="next",
            card_links=[{"key": "next_week_confirm", "title": "下周待确认"}],
        ),
        _row(
            "OPEN_RISK",
            {"claim": "部门风险", "risk_change": "new"},
            unique_id="dept",
            subject_type="DEPARTMENT",
            audience="leader",
        ),
    ]
    thursday = assemble_sales_highlights(rows, THURSDAY, _names())
    keys = [section["key"] for section in thursday["sections"]]
    assert keys == ["immediate_today", "open_risks"]
    risk_claims = [item["claim"] for item in thursday["sections"][1]["items"]]
    assert risk_claims == ["窗口关掉了"]
    body = render_card_markdown(thursday)
    assert "确认排期" in body
    assert "> 今天不定就延期\n\n[查看详情](" in body
    assert "甲客户" not in body and "乙商机" not in body
    assert "已闭环" not in body
    assert "这件下周还做吗" not in body
    assert card_blue_links(thursday) == []

    friday = assemble_sales_highlights(rows, FRIDAY, _names())
    friday_keys = [section["key"] for section in friday["sections"]]
    assert friday_keys == ["immediate_today", "open_risks"]
    assert "这件下周还做吗" not in render_card_markdown(friday)
    assert card_blue_links(friday) == []
    assert render_card_links(friday) == ""


def test_key_finding_and_legacy_open_risk_share_one_section(monkeypatch):
    monkeypatch.setattr(
        "app.services.sales_today_highlights.build_sales_today_highlights_url",
        lambda report_date, section: f"https://example.com/v2/today-highlights?date={report_date}&tab={section}",
    )
    assembled = assemble_sales_highlights(
        [
            _row(
                "OPEN_RISK",
                {"claim": "旧风险", "risk_change": "worsened", "confidence": 0.5},
                unique_id="old",
                card_links=[{"key": "open_risks", "title": "商机风险"}],
            ),
            _row(
                "KEY_FINDING",
                {"claim": "新发现", "risk_change": "new", "confidence": 0.9},
                unique_id="new",
                card_links=[{"key": "open_risks", "title": "关键发现"}],
            ),
            _row(
                "KEY_FINDING",
                {"claim": "没变化", "risk_change": "unchanged"},
                unique_id="flat",
            ),
            _row(
                "KEY_FINDING",
                {"claim": "只是缺口", "gap_only": True, "risk_change": "new"},
                unique_id="gap",
            ),
        ],
        THURSDAY,
        _names(),
    )
    assert [section["key"] for section in assembled["sections"]] == ["open_risks"]
    section = assembled["sections"][0]
    assert section["title"] == "关键发现"
    assert [item["claim"] for item in section["items"]] == ["新发现", "旧风险"]
    assert [item["item_type"] for item in section["items"]] == ["KEY_FINDING", "OPEN_RISK"]
    payload = highlights_payload(assembled, subject_id="oauth-1")
    assert payload["card_links"][0]["item_types"] == ["KEY_FINDING", "OPEN_RISK"]
    assert card_blue_links(assembled) == []
    assert render_card_markdown(assembled) == (
        "**今日关注**\n"
        "新发现\n\n"
        "[查看今日其他重点](https://example.com/v2/today-highlights?date=2026-10-08&tab=open_risks)"
    )


def test_key_findings_card_stays_with_legacy_risk_titles(monkeypatch):
    monkeypatch.setattr(
        "app.services.sales_today_highlights.build_sales_today_highlights_url",
        lambda report_date, section: f"https://example.com/v2/today-highlights?date={report_date}&tab={section}",
    )
    assembled = assemble_sales_highlights(
        [
            _row(
                "KEY_FINDING",
                {"claim": "预算窗口", "risk_change": "new", "confidence": 0.8},
                unique_id="new",
                card_links=[{"key": "key_findings", "title": "关键发现"}],
            ),
            _row(
                "OPEN_RISK",
                {"claim": "旧商机风险", "risk_change": "stronger", "confidence": 0.5},
                unique_id="old-risk",
                card_links=[{"key": "open_risks", "title": "商机风险"}],
            ),
            _row(
                "OPEN_RISK",
                {"claim": "旧建议关注", "risk_change": "weaker", "confidence": 0.4},
                unique_id="old-watch",
                card_links=[{"key": "open_risks", "title": "建议关注"}],
            ),
        ],
        THURSDAY,
        _names(),
    )
    assert [section["key"] for section in assembled["sections"]] == ["open_risks"]
    section = assembled["sections"][0]
    assert section["title"] == "关键发现"
    assert [item["claim"] for item in section["items"]] == [
        "预算窗口",
        "旧商机风险",
        "旧建议关注",
    ]
    assert section["url"].endswith("tab=open_risks")
    assert card_blue_links(assembled) == []


def test_immediate_item_carries_decision_and_feedback():
    assembled = assemble_sales_highlights(
        [
            _row(
                "IMMEDIATE_ACTION",
                {"claim": "确认排期", "why_today": "今天不定就延期"},
                status="ADOPTED",
                feedback="up",
                feedback_comment="判断准确",
                adopted_todo_id="todo-1",
            )
        ],
        THURSDAY,
        _names(),
    )
    item = assembled["sections"][0]["items"][0]
    assert item["status"] is None
    assert item["feedback"] == "up"
    assert item["feedback_comment"] == "判断准确"
    assert item["adopted_todo_id"] == "todo-1"
    assert [todo["unique_id"] for todo in item["related_todos"]] == ["todo-1"]
    risk = assemble_sales_highlights(
        [
            _row(
                "OPEN_RISK",
                {"claim": "窗口关掉了", "risk_change": "resolved"},
                unique_id="risk-1",
                status="REJECTED",
                feedback="down",
            )
        ],
        THURSDAY,
        _names(),
    )
    risk_item = risk["sections"][0]["items"][0]
    assert risk_item["status"] == "REJECTED"
    assert risk_item["feedback"] == "down"


def test_reextract_shows_the_latest_immediate_row():
    assembled = assemble_sales_highlights(
        [
            _row(
                "IMMEDIATE_ACTION",
                {"claim": "旧建议", "why_today": "昨天"},
                unique_id="old",
                extract_key="same",
                status="ADOPTED",
                adopted_todo_id="todo-1",
                feedback="down",
                created_at="2026-10-08T08:00:00",
            ),
            _row(
                "IMMEDIATE_ACTION",
                {"claim": "新建议", "why_today": "今天", "todo_id": "todo-new"},
                unique_id="new",
                extract_key="same",
                status="PENDING",
                created_at="2026-10-08T10:00:00",
            ),
        ],
        THURSDAY,
        _names(),
    )
    items = assembled["sections"][0]["items"]
    assert len(items) == 1
    assert items[0]["unique_id"] == "new"
    assert items[0]["claim"] == "新建议"
    assert items[0]["why_today"] == "今天"
    assert items[0]["status"] is None
    assert items[0]["adopted_todo_id"] == "todo-new"
    assert [todo["unique_id"] for todo in items[0]["related_todos"]] == ["todo-new"]
    assert items[0]["feedback"] is None


def test_v2_unlinked_todo_is_shown_without_task_entry():
    assembled = assemble_sales_highlights(
        [
            _row(
                "IMMEDIATE_ACTION",
                {
                    "claim": "确认排期",
                    "why_today": "今天不定就延期",
                    "source": "todo",
                    "source_label": "待办",
                    "todo_ids": ["todo-missing"],
                    "todo_id": "todo-missing",
                },
                unique_id="loose-v2",
                status="PENDING",
            )
        ],
        THURSDAY,
        _names(),
    )
    items = assembled["sections"][0]["items"]
    assert len(items) == 1
    assert items[0]["unique_id"] == "loose-v2"
    assert items[0]["status"] == "PENDING"
    assert items[0]["related_todos"] == []
    assert items[0]["source"] == "todo"
    assert items[0]["source_label"] == "待办"


def test_v2_bound_todo_group_shows_matched_tasks_without_status():
    assembled = assemble_sales_highlights(
        [
            _row(
                "IMMEDIATE_ACTION",
                {
                    "claim": "收口两条待办",
                    "why_today": "今天必须处理",
                    "source": "todo",
                    "source_label": "待办",
                    "todo_ids": ["todo-a", "todo-b"],
                    "todo_id": "todo-a",
                },
                unique_id="bound-v2",
                status="ADOPTED",
                adopted_todo_id="todo-a",
            )
        ],
        THURSDAY,
        {
            "accounts": {},
            "opportunities": {},
            "todos": {"todo-a": "案例触达", "todo-b": "清账"},
        },
    )
    item = assembled["sections"][0]["items"][0]
    assert item["status"] is None
    assert [todo["unique_id"] for todo in item["related_todos"]] == ["todo-a", "todo-b"]


def test_v2_suggestion_immediate_keeps_pending_status():
    assembled = assemble_sales_highlights(
        [
            _row(
                "IMMEDIATE_ACTION",
                {
                    "claim": "今天确认窗口",
                    "why_today": "客户在等",
                    "source": "suggestion",
                    "source_label": "建议",
                    "unresolved_proposal_id": "should-hide",
                },
                unique_id="sug-v2",
                status="PENDING",
            )
        ],
        THURSDAY,
        _names(),
    )
    item = assembled["sections"][0]["items"][0]
    assert item["status"] == "PENDING"
    assert item["related_todos"] == []
    assert item["proposal_id"] is None
    assert "unresolved_proposal_id" not in item


def test_immediate_without_a_task_is_omitted():
    assembled = assemble_sales_highlights(
        [
            _row(
                "IMMEDIATE_ACTION",
                {"claim": "还没绑任务", "why_today": "今天"},
                unique_id="loose",
            ),
            _row(
                "OPEN_RISK",
                {"claim": "窗口关掉了", "risk_change": "new"},
                unique_id="risk",
                card_links=[{"key": "open_risks", "title": "关键发现"}],
            ),
        ],
        THURSDAY,
        _names(),
    )
    assert [section["key"] for section in assembled["sections"]] == ["open_risks"]
    assert "还没绑任务" not in render_card_markdown(assembled)


def test_same_claim_stays_two_tasks():
    assembled = assemble_sales_highlights(
        [
            _row(
                "IMMEDIATE_ACTION",
                {"claim": "收口两条待办", "why_today": "今天"},
                unique_id="a",
                extract_key="todo_a",
                status="ADOPTED",
                adopted_todo_id="todo-a",
            ),
            _row(
                "IMMEDIATE_ACTION",
                {"claim": "收口两条待办", "why_today": "今天"},
                unique_id="b",
                extract_key="todo_b",
                status="ADOPTED",
                adopted_todo_id="todo-b",
            ),
        ],
        THURSDAY,
        {
            "accounts": {},
            "opportunities": {},
            "todos": {"todo-a": "案例触达", "todo-b": "清账"},
        },
    )
    items = assembled["sections"][0]["items"]
    assert len(items) == 2
    assert [item["status"] for item in items] == [None, None]
    assert [item["adopted_todo_id"] for item in items] == ["todo-a", "todo-b"]
    assert [[todo["unique_id"] for todo in item["related_todos"]] for item in items] == [
        ["todo-a"],
        ["todo-b"],
    ]
    body = render_card_markdown(assembled)
    assert body.count("收口两条待办") == 1
    assert "案例触达" not in body
    assert "清账" not in body


def test_rejected_immediate_stays_rejected_when_a_sibling_is_adopted():
    assembled = assemble_sales_highlights(
        [
            _row(
                "IMMEDIATE_ACTION",
                {"claim": "收口两条待办", "todo_ids": ["todo-a"]},
                unique_id="a",
                extract_key="todo_a",
                status="REJECTED",
                created_at="2026-10-08T09:00:00",
            ),
            _row(
                "IMMEDIATE_ACTION",
                {"claim": "收口两条待办", "todo_ids": ["todo-b"]},
                unique_id="b",
                extract_key="todo_b",
                status="ADOPTED",
                adopted_todo_id="todo-b",
                created_at="2026-10-08T10:00:00",
            ),
        ],
        THURSDAY,
        {"accounts": {}, "opportunities": {}, "todos": {"todo-a": "案例触达", "todo-b": "清账"}},
    )
    items = assembled["sections"][0]["items"]
    assert [item["unique_id"] for item in items] == ["a", "b"]
    assert [item["status"] for item in items] == [None, None]
    assert [item["adopted_todo_id"] for item in items] == ["todo-a", "todo-b"]
    assert [[todo["unique_id"] for todo in item["related_todos"]] for item in items] == [
        ["todo-a"],
        ["todo-b"],
    ]


def test_card_shows_top_immediate_and_blue_links_for_the_rest(monkeypatch):
    monkeypatch.setattr(
        "app.services.sales_today_highlights.build_sales_today_highlights_url",
        lambda report_date, section: f"https://example.com/v2/today-highlights?date={report_date}&tab={section}",
    )
    risks = [
        _row(
            "OPEN_RISK",
            {"claim": f"风险{index}", "risk_change": "new", "confidence": index / 10},
            unique_id=f"r{index}",
            card_links=[{"key": "open_risks", "title": "自定义风险"}],
        )
        for index in range(1, 5)
    ]
    immediates = [
        _row(
            "IMMEDIATE_ACTION",
            {"claim": "稍后处理", "why_today": "不急", "confidence": 0.2, "todo_id": "todo-later"},
            unique_id="later",
            card_links=[{"key": "immediate_today", "title": "立即处理"}],
        ),
        _row(
            "IMMEDIATE_ACTION",
            {"claim": "先做这个", "why_today": "今天不定就延期", "confidence": 0.9, "todo_id": "todo-now"},
            unique_id="now",
            account_id="acc-1",
            opportunity_id="opp-1",
            card_links=[{"key": "immediate_today", "title": "立即处理"}],
        ),
    ]
    assembled = assemble_sales_highlights([*immediates, *risks], THURSDAY, _names())
    body = render_card_markdown(assembled)
    assert "先做这个" in body
    assert "稍后处理" not in body
    assert "风险1" not in body
    assert "**立即处理**" in body
    assert "[立即处理]" not in body
    assert "[还有 1 条立即处理](https://example.com/v2/today-highlights?date=2026-10-08&tab=immediate_today)" in body
    assert body.rstrip().endswith(
        "[还有 1 条立即处理](https://example.com/v2/today-highlights?date=2026-10-08&tab=immediate_today)"
    )
    assert card_blue_links(assembled) == []
    assert render_card_links(assembled) == ""
    assert len(assembled["sections"][1]["items"]) == 4

    only = assemble_sales_highlights(
        [
            _row(
                "IMMEDIATE_ACTION",
                {"claim": "只有这一条", "why_today": "今天要定", "confidence": 0.8, "todo_id": "todo-solo"},
                unique_id="solo",
                card_links=[{"key": "immediate_today", "title": "立即处理"}],
            )
        ],
        THURSDAY,
        _names(),
    )
    solo_body = render_card_markdown(only)
    assert "还有" not in solo_body
    assert "更多" not in solo_body
    assert "[立即处理]" not in solo_body
    assert "**立即处理**" in solo_body
    assert (
        "[查看详情](https://example.com/v2/today-highlights?date=2026-10-08&tab=immediate_today)"
        in solo_body
    )


def test_dingtalk_card_puts_title_in_the_body(monkeypatch):
    captured = {}

    def _send(db_session, **kwargs):
        captured.update(kwargs)
        return {"success": True}

    monkeypatch.setattr(
        "app.utils.push_page_urls.settings.REVIEW_REPORT_HOST",
        "https://example.com",
    )
    monkeypatch.setattr(
        "app.services.platform_notification_service.platform_notification_service.send_platform_notification",
        _send,
    )
    assembled = assemble_sales_highlights(
        [
            _row(
                "IMMEDIATE_ACTION",
                {"claim": "先做这个", "why_today": "今天要定", "confidence": 0.9, "todo_id": "todo-now"},
                card_links=[{"key": "immediate_today", "title": "立即处理"}],
            )
        ],
        THURSDAY,
    )
    deliver_highlight_card(
        MagicMock(),
        {"platform": "dingtalk", "user_id": "user-1", "name": "张三"},
        assembled,
    )
    content = captured["content"]
    assert content.startswith("# 我的今日重点｜2026-10-08 周四\n\n---\n")
    assert "## 立即处理\n" in content
    assert "> 今天要定" in content
    assert "[查看详情](" in content
    assert "下周计划" not in content
    assert "\n\n---\n\n**本周执行情况**\n[任务]" in content
    assert "[拜访](" in content
    assert "[例会](" in content
    assert "- [任务]" not in content


def test_week_task_summary_link_filters_own_incomplete_due_this_week(monkeypatch):
    monkeypatch.setattr(
        "app.utils.push_page_urls.settings.REVIEW_REPORT_HOST",
        "https://example.com",
    )
    monkeypatch.setattr(
        "app.utils.push_page_urls.settings.CRM_SALES_TASK_PAGE_URL",
        "/v2/task",
    )
    link = week_task_summary_link("张三", THURSDAY)
    assert link is not None
    label, url = link
    assert label == "任务"
    assert url.startswith("https://example.com/v2/task?")
    assert "owner_name=" in url
    assert "due_date__gte=2026-10-05" in url
    assert "due_date__lte=2026-10-11" in url
    assert "is_overdue" not in url
    assert "ai_status__in" not in url
    assert "status__in=IN_PROGRESS" in url
    assert "status__in=PENDING" in url
    assert week_task_summary_link("", THURSDAY) is None
    assert week_task_summary_link("Unknown", THURSDAY) is None

    meeting = week_meeting_link(MONDAY)
    assert meeting == (
        "例会",
        "https://example.com/v2/business/leader-meeting-review?start_date=2026-10-12&end_date=2026-10-18",
    )

    monday_assembled = assemble_sales_highlights(
        [
            _row(
                "IMMEDIATE_ACTION",
                {"claim": "周一先做", "confidence": 0.9, "todo_id": "todo-mon"},
                card_links=[{"key": "immediate_today", "title": "立即处理"}],
            )
        ],
        MONDAY,
    )
    assert [label for label, _url in card_action_buttons(monday_assembled, owner_name="张三")] == [
        "任务",
        "拜访",
        "例会",
    ]

    assembled = assemble_sales_highlights(
        [
            _row(
                "IMMEDIATE_ACTION",
                {"claim": "先做这个", "confidence": 0.9, "todo_id": "todo-thu"},
                card_links=[{"key": "immediate_today", "title": "立即处理"}],
            )
        ],
        THURSDAY,
    )
    assert card_blue_links(assembled) == []
    assert [label for label, _url in card_action_buttons(assembled, owner_name="张三")] == [
        "任务",
        "拜访",
        "例会",
    ]
    friday = assemble_sales_highlights(
        [
            _row(
                "IMMEDIATE_ACTION",
                {"claim": "先做这个", "confidence": 0.9, "todo_id": "todo-fri"},
                card_links=[{"key": "immediate_today", "title": "立即处理"}],
            )
        ],
        FRIDAY,
    )
    assert card_blue_links(friday) == []
    assert [label for label, _url in card_action_buttons(friday, owner_name="张三")] == [
        "任务",
        "拜访",
        "例会",
    ]
    assert "任务" not in render_card_links(friday)
    assert week_followup_link("张三", MONDAY) is not None
    assert week_followup_link("张三", THURSDAY) is not None
    assert week_followup_link("", FRIDAY) is None
    assert week_followup_link("Unknown", FRIDAY) is None


def test_week_followup_link_opens_own_visit_list(monkeypatch):
    from app.core.config import CRMDailyReportVisitDateField

    monkeypatch.setattr(
        "app.utils.push_page_urls.settings.REVIEW_REPORT_HOST",
        "https://example.com",
    )
    monkeypatch.setattr(
        "app.utils.push_page_urls.settings.VISIT_DETAIL_PAGE_URL",
        "/v2/behavior",
    )
    monkeypatch.setattr(
        "app.utils.push_page_urls.settings.CRM_DAILY_REPORT_VISIT_DATE_FIELD",
        CRMDailyReportVisitDateField.VISIT_COMMUNICATION_DATE,
    )
    link = week_followup_link("张三", FRIDAY)
    assert link is not None
    label, url = link
    assert label == "拜访"
    assert url == (
        "https://example.com/v2/behavior"
        "?visit_communication_date_start=2026-10-05"
        "&visit_communication_date_end=2026-10-11"
        "&recorder=%E5%BC%A0%E4%B8%89"
    )

    summary = summarize_week_visit_recaps(
        ["rec-1", "rec-2", "rec-3", ""],
        [
            {"entity_id": "rec-1", "severity": "high"},
            {"entity_id": "rec-1", "severity": "low"},
            {"entity_id": "rec-2", "severity": "MEDIUM"},
            {"entity_id": "other", "severity": "HIGH"},
        ],
    )
    assert summary["visit_total"] == 4
    assert summary["recap_total"] == 2
    assert summary["recap_by_severity"] == [
        {"severity": "HIGH", "count": 1},
        {"severity": "MEDIUM", "count": 1},
        {"severity": "LOW", "count": 0},
    ]


def test_empty_sections_have_no_content():
    rows = [
        _row(
            "OPEN_RISK",
            {"claim": "没变化", "risk_change": "unchanged"},
            unique_id="same",
        )
    ]
    assembled = assemble_sales_highlights(rows, THURSDAY)
    assert assembled["has_content"] is False
    assert render_card_markdown(assembled) == (
        "**暂无重点事项**\n今天暂无需要特别关注的事项，继续保持正常业务推进。"
    )
    dingtalk = render_dingtalk_markdown(assembled, title="我的今日重点｜2026-10-08", owner_name="张三")
    assert "## 暂无重点事项\n今天暂无需要特别关注的事项，继续保持正常业务推进。" in dingtalk


def test_viewer_query_uses_own_oauth_id(monkeypatch):
    seen = {}

    def fake_load(session, report_date, oauth_user_ids=None):
        seen["ids"] = list(oauth_user_ids or [])
        seen["date"] = report_date
        return [
            _row(
                "IMMEDIATE_ACTION",
                {"claim": "只属于我", "why_today": "今天", "todo_id": "todo-mine"},
                subject_id="oauth-me",
                card_links=[{"key": "immediate_today", "title": "立即处理"}],
            )
        ]

    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_sales_extract_rows",
        fake_load,
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_display_names",
        lambda session, rows: {"accounts": {}, "opportunities": {}},
    )
    data = highlights_for_viewer(MagicMock(), "oauth-me", FRIDAY)
    assert seen["ids"] == ["oauth-me"]
    assert data["subject_id"] == "oauth-me"
    assert data["items"]["immediate_today"][0]["claim"] == "只属于我"
    assert "oauth-other" not in str(data)


def test_load_filters_subject_when_ids_given():
    session = MagicMock()
    captured = {}

    def exec_(statement):
        captured["statement"] = statement
        result = MagicMock()
        result.all.return_value = []
        return result

    session.exec.side_effect = exec_
    load_sales_extract_rows(session, FRIDAY, oauth_user_ids=["oauth-me"])
    compiled = captured["statement"].compile(compile_kwargs={"literal_binds": True})
    sql = str(compiled)
    assert "subject_id" in sql
    assert "oauth-me" in sql


def test_variant_disabled_skips_without_reading_rows(monkeypatch):
    called = {"load": 0}

    def fake_load(*args, **kwargs):
        called["load"] += 1
        return []

    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_report_push_policy",
        lambda: parse_report_push_policy({"sales_daily": {"today_highlights": False}}),
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_sales_extract_rows",
        fake_load,
    )
    result = handle_sales_today_highlights(MagicMock(), report_date=FRIDAY)
    assert result["skipped"] is True
    assert result["skip_reason"] == "variant_disabled"
    assert called["load"] == 0


def test_empty_day_skips_without_sending(monkeypatch):
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_report_push_policy",
        lambda: parse_report_push_policy({"sales_daily": {"today_highlights": True}}),
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_sales_extract_rows",
        lambda *args, **kwargs: [
            _row("OPEN_RISK", {"claim": "没变化", "risk_change": "unchanged"}, unique_id="same")
        ],
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_display_names",
        lambda *args, **kwargs: {"accounts": {}, "opportunities": {}},
    )
    sent = {"count": 0}
    monkeypatch.setattr(
        "app.services.sales_today_highlights.deliver_highlight_card",
        lambda *args, **kwargs: sent.__setitem__("count", sent["count"] + 1) or {"success": True},
    )
    result = handle_sales_today_highlights(MagicMock(), report_date=THURSDAY)
    assert result["skipped"] is True
    assert result["skip_reason"] == "empty_highlights"
    assert sent["count"] == 0
    assert "今天没有重点" not in str(result)


def test_friday_weekly_plan_enabled_sends_empty_card(monkeypatch):
    from app.core.config import settings

    profile = SimpleNamespace(
        is_active=True,
        user_id=uuid4(),
        name="张三",
        department="销售",
        oauth_user=SimpleNamespace(open_id="ou_1", provider="feishu"),
    )
    monkeypatch.setattr(settings, "SALES_WEEKLY_PLAN_ENABLED", True)
    monkeypatch.setattr(settings, "SALES_HIGHLIGHTS_NEXT_WEEK_PLAN_ENABLED", False)
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_report_push_policy",
        lambda: parse_report_push_policy({"sales_daily": {"today_highlights": True}}),
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_sales_extract_rows",
        lambda *args, **kwargs: [
            _row("OPEN_RISK", {"claim": "没变化", "risk_change": "unchanged"}, unique_id="same")
        ],
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_display_names",
        lambda *args, **kwargs: {"accounts": {}, "opportunities": {}},
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights._weekly_plan_entry_window",
        lambda *args, **kwargs: (True, True, "2026-W41"),
    )
    seen_ref = {}
    monkeypatch.setattr(
        "app.services.sales_today_highlights._append_weekly_plan_owner_subjects",
        lambda session, grouped, recipient_user_ids=None, **kwargs: (
            seen_ref.update(kwargs) or grouped
        ),
    )
    monkeypatch.setattr(
        "app.repositories.user_profile.user_profile_repo.get_by_oauth_user_id",
        lambda session, oauth_id: profile,
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.filter_opted_out_recipients",
        lambda session, recipients, **kwargs: recipients,
    )
    monkeypatch.setattr(
        "app.services.crm_weekly_plan_card_service.safe_weekly_plan_card_block",
        lambda *args, **kwargs: {
            "status": "pending",
            "url": "https://example.test/v2/weekly-plan/2026-W41",
            "prompt": "填写下周计划",
            "cta_label": "填写下周计划",
        },
    )
    sent = {"count": 0, "assembled": None}

    def fake_deliver(session, recipient, assembled):
        sent["count"] += 1
        sent["assembled"] = assembled
        return {"success": True}

    monkeypatch.setattr("app.services.sales_today_highlights.deliver_highlight_card", fake_deliver)
    monkeypatch.setattr(
        "app.services.sales_today_highlights.report_today_highlights_usage",
        lambda *args, **kwargs: None,
    )
    result = handle_sales_today_highlights(MagicMock(), report_date=FRIDAY)
    assert result["success"] is True
    assert sent["count"] == 1
    assert sent["assembled"]["weekly_plan_block"]["url"].endswith("/v2/weekly-plan/2026-W41")
    assert seen_ref["now"].date() == FRIDAY


def test_thursday_weekly_plan_enabled_still_skips_empty_card(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "SALES_WEEKLY_PLAN_ENABLED", True)
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_report_push_policy",
        lambda: parse_report_push_policy({"sales_daily": {"today_highlights": True}}),
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_sales_extract_rows",
        lambda *args, **kwargs: [
            _row("OPEN_RISK", {"claim": "没变化", "risk_change": "unchanged"}, unique_id="same")
        ],
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_display_names",
        lambda *args, **kwargs: {"accounts": {}, "opportunities": {}},
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights._weekly_plan_entry_window",
        lambda *args, **kwargs: (False, False, None),
    )
    sent = {"count": 0}
    monkeypatch.setattr(
        "app.services.sales_today_highlights.deliver_highlight_card",
        lambda *args, **kwargs: sent.__setitem__("count", sent["count"] + 1) or {"success": True},
    )
    result = handle_sales_today_highlights(MagicMock(), report_date=THURSDAY)
    assert result["skipped"] is True
    assert result["skip_reason"] == "empty_highlights"
    assert sent["count"] == 0


def test_opt_out_skips_send(monkeypatch):
    profile = SimpleNamespace(
        is_active=True,
        user_id=uuid4(),
        name="张三",
        department="销售",
        oauth_user=SimpleNamespace(open_id="ou_1", provider="feishu"),
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_report_push_policy",
        lambda: parse_report_push_policy({"sales_daily": {"today_highlights": True}}),
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_sales_extract_rows",
        lambda *args, **kwargs: [
            _row(
                "IMMEDIATE_ACTION",
                {"claim": "今天打电话", "why_today": "承诺今天", "todo_id": "todo-call"},
                card_links=[{"key": "immediate_today", "title": "立即处理"}],
            )
        ],
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_display_names",
        lambda *args, **kwargs: {"accounts": {}, "opportunities": {}},
    )
    monkeypatch.setattr(
        "app.repositories.user_profile.user_profile_repo.get_by_oauth_user_id",
        lambda session, oauth_id: profile,
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.filter_opted_out_recipients",
        lambda session, recipients, **kwargs: [],
    )
    sent = {"count": 0}
    monkeypatch.setattr(
        "app.services.sales_today_highlights.deliver_highlight_card",
        lambda *args, **kwargs: sent.__setitem__("count", sent["count"] + 1) or {"success": True},
    )
    result = handle_sales_today_highlights(MagicMock(), report_date=THURSDAY)
    assert result["skip_reason"] == "opted_out"
    assert sent["count"] == 0


def test_oauth_id_resolves_open_id_and_uses_snapshot_title(monkeypatch):
    profile = SimpleNamespace(
        is_active=True,
        user_id=uuid4(),
        name="张三",
        department="销售",
        oauth_user=SimpleNamespace(open_id="ou_1", provider="feishu"),
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.build_sales_today_highlights_url",
        lambda report_date, section: f"https://example.com/today?tab={section}",
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_report_push_policy",
        lambda: parse_report_push_policy({"sales_daily": {"today_highlights": True}}),
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_sales_extract_rows",
        lambda *args, **kwargs: [
            _row(
                "IMMEDIATE_ACTION",
                {"claim": "今天打电话", "why_today": "承诺今天", "todo_id": "todo-call"},
                card_links=[{"key": "immediate_today", "title": "立即处理"}],
            )
        ],
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_display_names",
        lambda *args, **kwargs: {"accounts": {}, "opportunities": {}},
    )
    monkeypatch.setattr(
        "app.repositories.user_profile.user_profile_repo.get_by_oauth_user_id",
        lambda session, oauth_id: profile if oauth_id == "oauth-1" else None,
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.filter_opted_out_recipients",
        lambda session, recipients, **kwargs: list(recipients),
    )
    captured = {}

    def fake_deliver(session, recipient, assembled):
        captured["recipient"] = recipient
        captured["links"] = card_blue_links(assembled)
        captured["body"] = render_card_markdown(assembled)
        return {"success": True}

    monkeypatch.setattr(
        "app.services.sales_today_highlights.deliver_highlight_card",
        fake_deliver,
    )
    result = handle_sales_today_highlights(
        MagicMock(),
        report_date="2026-10-08",
        recipient_user_ids=["oauth-1"],
    )
    assert result["success"] is True
    assert result["success_count"] == 1
    assert captured["recipient"]["open_id"] == "ou_1"
    assert captured["recipient"]["user_id"] == str(profile.user_id)
    assert captured["links"] == []
    assert "立即处理" in captured["body"]
    assert "今天打电话" in captured["body"]
    assert "商机风险" not in captured["body"]


def test_missing_open_id_skips(monkeypatch):
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_report_push_policy",
        lambda: parse_report_push_policy({"sales_daily": {"today_highlights": True}}),
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_sales_extract_rows",
        lambda *args, **kwargs: [
            _row("IMMEDIATE_ACTION", {"claim": "今天打电话", "why_today": "承诺今天", "todo_id": "todo-call"})
        ],
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_display_names",
        lambda *args, **kwargs: {"accounts": {}, "opportunities": {}},
    )
    monkeypatch.setattr(
        "app.repositories.user_profile.user_profile_repo.get_by_oauth_user_id",
        lambda session, oauth_id: None,
    )
    result = handle_sales_today_highlights(MagicMock(), report_date=THURSDAY)
    assert result["skip_reason"] == "no_open_id"
    assert result["success_count"] == 0


def test_invalid_report_date():
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        handle_sales_today_highlights(MagicMock(), report_date="10/08")


def test_highlights_task_runs_apart_from_daily_report(monkeypatch):
    from app.tasks.cron_jobs import push_crm_today_highlights

    class _Session:
        def __enter__(self):
            return MagicMock()

        def __exit__(self, *args):
            return False

    monkeypatch.setattr("app.tasks.cron_jobs.Session", lambda engine: _Session())
    seen = {}

    def fake_sales(session, report_date=None, recipient_user_ids=None):
        seen["sales"] = report_date
        seen.setdefault("order", []).append("sales")
        return {"success": True, "skipped": False, "skip_reason": None, "success_count": 1}

    def fake_department(session, *, report_date=None, department_id=None):
        seen["department"] = report_date
        seen.setdefault("order", []).append("department")
        return {
            "success": True,
            "skipped": False,
            "skip_reason": None,
            "success_count": 2,
        }

    def fake_company(session, *, report_date=None, recipient_user_ids=None):
        seen["company"] = report_date
        seen.setdefault("order", []).append("company")
        return {
            "success": True,
            "skipped": False,
            "skip_reason": None,
            "success_count": 1,
        }

    monkeypatch.setattr(
        "app.services.sales_today_highlights.handle_sales_today_highlights",
        fake_sales,
    )
    monkeypatch.setattr(
        "app.services.department_today_highlights.handle_department_today_highlights",
        fake_department,
    )
    monkeypatch.setattr(
        "app.services.company_today_highlights.handle_company_today_highlights",
        fake_company,
    )
    result = push_crm_today_highlights(report_date_str="2026-10-08")
    assert seen["order"] == ["company", "department", "sales"]
    assert seen["sales"] == date(2026, 10, 8)
    assert seen["department"] == date(2026, 10, 8)
    assert result["sales_today_highlights"]["success_count"] == 1
    assert result["department_today_highlights"]["success_count"] == 2
    assert result["company_today_highlights"]["success_count"] == 1

    seen.clear()
    result = push_crm_today_highlights()
    assert seen["sales"] is None
    assert seen["department"] is None
    assert seen["company"] is None
    assert result["report_date"] is None

    seen.clear()
    result = push_crm_today_highlights(report_date_str="2026-10-08", audience="sales")
    assert seen["sales"] == date(2026, 10, 8)
    assert "department" not in seen
    assert "company" not in seen
    assert result["department_today_highlights"] is None
    assert result["company_today_highlights"] is None

    seen.clear()
    result = push_crm_today_highlights(
        report_date_str="2026-10-08",
        audiences=["department", "sales"],
    )
    assert seen["order"] == ["department", "sales"]
    assert result["company_today_highlights"] is None

    seen.clear()
    result = push_crm_today_highlights(report_date_str="2026-10-08", audience="company")
    assert seen["order"] == ["company"]
    assert result["sales_today_highlights"] is None
    assert result["department_today_highlights"] is None

    bad = push_crm_today_highlights(report_date_str="10/08")
    assert bad["success"] is False
    assert bad["sales_today_highlights"] is None
    assert bad["department_today_highlights"] is None
    assert bad["company_today_highlights"] is None


def test_embedded_personal_block_keeps_sales_links_without_week_buttons(monkeypatch):
    monkeypatch.setattr(
        "app.services.sales_today_highlights.build_sales_today_highlights_url",
        lambda report_date, section: f"https://example.com/today?date={report_date}&tab={section}",
    )
    assembled = assemble_sales_highlights(
        [
            _row(
                "IMMEDIATE_ACTION",
                {"claim": "今天回访", "why_today": "答应今天", "confidence": 0.9, "todo_id": "todo-visit"},
                card_links=[
                    {"key": "immediate_today", "title": "立即处理"},
                    {"key": "open_risks", "title": "建议关注"},
                ],
            ),
            _row(
                "OPEN_RISK",
                {"claim": "价格松动", "risk_change": "new", "confidence": 0.4},
                unique_id="risk",
                card_links=[{"key": "open_risks", "title": "建议关注"}],
            ),
        ],
        THURSDAY,
        _names(),
    )
    body = render_embedded_personal_markdown(assembled)
    assert body.startswith("**我的立即处理**")
    assert "今天回访" in body
    assert "[查看详情](https://example.com/today?date=2026-10-08&tab=immediate_today)" in body
    assert "关键发现" not in body
    assert "任务" not in body
    assert "拜访" not in body
    assert "例会" not in body


def test_friday_adds_next_week_plan_section_and_feishu_footer_has_three_buttons(monkeypatch):
    monkeypatch.setattr(
        "app.utils.push_page_urls.settings.REVIEW_REPORT_HOST",
        "https://example.com",
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.settings.SALES_HIGHLIGHTS_NEXT_WEEK_PLAN_ENABLED",
        False,
    )
    captured_card = {}

    monkeypatch.setattr(
        "app.services.platform_notification_service.platform_notification_service._get_platform_tokens",
        lambda platforms: {"feishu": "tok"},
    )

    def _fake_send(platform, recipients, tokens, card):
        captured_card["card"] = card
        return (1, [])

    monkeypatch.setattr(
        "app.services.platform_notification_service.platform_notification_service._send_messages_to_platform",
        _fake_send,
    )

    assembled = assemble_sales_highlights(
        [
            _row(
                "IMMEDIATE_ACTION",
                {"claim": "周五收口", "why_today": "今天要定", "confidence": 0.9, "todo_id": "todo-1"},
                unique_id="i1",
                card_links=[{"key": "immediate_today", "title": "立即处理"}],
            ),
            _row(
                "IMMEDIATE_ACTION",
                {"claim": "第二条", "why_today": "也要做", "confidence": 0.7, "todo_id": "todo-2"},
                unique_id="i2",
                card_links=[{"key": "immediate_today", "title": "立即处理"}],
            ),
            _row(
                "OPEN_RISK",
                {"claim": "预算风险", "risk_change": "new", "confidence": 0.8},
                unique_id="r1",
                card_links=[{"key": "open_risks", "title": "关键发现"}],
            ),
            _row(
                "NEXT_WEEK_ACTION_CANDIDATE",
                {"claim": "下周拜访", "confirm_prompt": "下周做吗", "confidence": 0.7},
                unique_id="n1",
                card_links=[{"key": "next_week_confirm", "title": "下周待确认"}],
            ),
        ],
        FRIDAY,
        _names(),
    )
    assembled["weekly_plan_block"] = {
        "status": "pending",
        "prompt": "填写下周计划",
        "cta_label": "填写下周计划",
        "url": "https://example.com/v2/weekly-plan/2026-W41",
    }

    # 默认开关关闭时，周五不展示下周行动 / 下周计划
    assert next_week_plan_link(assembled) is None
    deliver_highlight_card(
        MagicMock(),
        {"platform": "feishu", "open_id": "ou_1", "user_id": "u1", "name": "张三"},
        assembled,
    )
    disabled_elements = captured_card["card"]["body"]["elements"]
    disabled_markdowns = [el["content"] for el in disabled_elements if el.get("tag") == "markdown"]
    assert all("下周行动" not in md for md in disabled_markdowns)
    assert all("填写下周计划" not in json.dumps(el, ensure_ascii=False) for el in disabled_elements)
    assert "下周行动" not in render_dingtalk_markdown(
        assembled, title="我的今日重点｜2026-10-09", owner_name="张三"
    )
    assert "填写下周计划" not in render_dingtalk_markdown(
        assembled, title="我的今日重点｜2026-10-09", owner_name="张三"
    )

    # 打开开关后，周五展示下周行动 + 下周计划小按钮
    monkeypatch.setattr(
        "app.services.sales_today_highlights.settings.SALES_HIGHLIGHTS_NEXT_WEEK_PLAN_ENABLED",
        True,
    )
    assert next_week_plan_link(assembled) == (
        "下周计划",
        "https://example.com/v2/weekly-plan/2026-W41",
    )

    deliver_highlight_card(
        MagicMock(),
        {"platform": "feishu", "open_id": "ou_1", "user_id": "u1", "name": "张三"},
        assembled,
    )
    assert captured_card["card"]["header"]["title"]["content"] == "我的今日重点｜2026-10-09 周五"
    elements = captured_card["card"]["body"]["elements"]
    markdowns = [el["content"] for el in elements if el.get("tag") == "markdown"]
    assert "**立即处理**" in markdowns[0]
    assert "[还有 1 条立即处理](https://example.com/v2/today-highlights?date=2026-10-09&tab=immediate_today)" in markdowns[0]
    assert "关键发现" not in markdowns[0]
    assert "下周待确认" not in "\n".join(markdowns)
    assert markdowns[1] == "**下周行动**"
    assert "填写下周计划" not in "\n".join(markdowns)
    assert markdowns[2] == "<font color='grey'>本周执行情况</font>"
    assert len([el for el in elements if el.get("tag") == "hr"]) == 1
    hr_index = next(i for i, el in enumerate(elements) if el.get("tag") == "hr")
    assert elements[hr_index + 1]["content"] == "<font color='grey'>本周执行情况</font>"
    column_sets = [el for el in elements if el.get("tag") == "column_set"]
    assert len(column_sets) == 2
    plan_btn = column_sets[0]["columns"][0]["elements"][0]
    assert plan_btn["text"]["content"] == "下周计划"
    assert plan_btn["behaviors"][0]["default_url"] == (
        "https://example.com/v2/weekly-plan/2026-W41"
    )
    button_labels = [col["elements"][0]["text"]["content"] for col in column_sets[1]["columns"]]
    assert button_labels == ["任务", "拜访", "例会"]

    dingtalk = render_dingtalk_markdown(assembled, title="我的今日重点｜2026-10-09", owner_name="张三")
    assert "## 下周行动\n[下周计划](https://example.com/v2/weekly-plan/2026-W41)" in dingtalk
    assert "填写下周计划" not in dingtalk
    assert "下周待确认" not in dingtalk
    assert "**本周执行情况**\n[任务](" in dingtalk
    assert "[拜访](" in dingtalk
    assert "[例会](" in dingtalk


def test_next_week_plan_link_uses_open_window_period_key_on_monday(monkeypatch):
    monkeypatch.setattr(
        "app.utils.push_page_urls.settings.REVIEW_REPORT_HOST",
        "https://example.com",
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.settings.SALES_HIGHLIGHTS_NEXT_WEEK_PLAN_ENABLED",
        True,
    )
    # 周一：ISO 周已进入下一周，开窗周期仍是 2026-W51
    assembled = assemble_sales_highlights(
        [
            _row(
                "OPEN_RISK",
                {"claim": "预算风险", "risk_change": "new", "confidence": 0.8},
                unique_id="r1",
                card_links=[{"key": "open_risks", "title": "关键发现"}],
            )
        ],
        date(2026, 12, 21),
        _names(),
    )
    assembled["weekly_plan_entry_open"] = True

    # 没有 weekly_plan_block 时优先用透传的开窗周期，不回退到周一所在 ISO 周
    assembled["weekly_plan_period_key"] = "2026-W51"
    assert next_week_plan_link(assembled) == (
        "下周计划",
        "https://example.com/v2/weekly-plan/2026-W51",
    )

    # 只有 block.period_key 时也取 block 周期
    assembled.pop("weekly_plan_period_key")
    assembled["weekly_plan_block"] = {"period_key": "2026-W51"}
    assert next_week_plan_link(assembled) == (
        "下周计划",
        "https://example.com/v2/weekly-plan/2026-W51",
    )

    # 两者都缺失时才回退到 report_day 的 ISO 周（2026-W52）
    assembled.pop("weekly_plan_block")
    assert next_week_plan_link(assembled) == (
        "下周计划",
        "https://example.com/v2/weekly-plan/2026-W52",
    )


def test_no_immediate_action_shows_today_focus_and_still_sends(monkeypatch):
    monkeypatch.setattr(
        "app.utils.push_page_urls.settings.REVIEW_REPORT_HOST",
        "https://example.com",
    )
    assembled = assemble_sales_highlights(
        [
            _row(
                "OPEN_RISK",
                {"claim": "预算风险", "why": "客户预算审批延后", "risk_change": "new", "confidence": 0.8},
                unique_id="r1",
                card_links=[{"key": "open_risks", "title": "关键发现"}],
            )
        ],
        THURSDAY,
        _names(),
    )
    assert assembled["has_content"] is True
    body = render_card_markdown(assembled)
    assert body == (
        "**今日关注**\n"
        "预算风险\n"
        "> 客户预算审批延后\n\n"
        "[查看今日其他重点](https://example.com/v2/today-highlights?date=2026-10-08&tab=open_risks)"
    )
    dingtalk = render_dingtalk_markdown(assembled, title="我的今日重点｜2026-10-08", owner_name="张三")
    assert "## 今日关注\n预算风险\n> 客户预算审批延后\n[查看今日其他重点](https://example.com/v2/today-highlights?date=2026-10-08&tab=open_risks)" in dingtalk
    assert "**本周执行情况**" in dingtalk
    assert "[任务](" in dingtalk
    assert "[拜访](" in dingtalk
    assert "[例会](" in dingtalk


def test_leader_still_receives_sales_card_alongside_team(monkeypatch):
    sent = []
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_report_push_policy",
        lambda: parse_report_push_policy({"sales_daily": {"today_highlights": True}}),
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_sales_extract_rows",
        lambda *args, **kwargs: [
            _row(
                "IMMEDIATE_ACTION",
                {"claim": "负责人自己的", "why_today": "今天", "todo_id": "todo-leader"},
                subject_id="oauth-leader",
                unique_id="leader",
            ),
            _row(
                "IMMEDIATE_ACTION",
                {"claim": "一线的", "why_today": "今天", "todo_id": "todo-sales"},
                subject_id="oauth-sales",
                unique_id="sales",
            ),
        ],
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_display_names",
        lambda *args, **kwargs: {"accounts": {}, "opportunities": {}},
    )
    monkeypatch.setattr(
        "app.repositories.user_profile.user_profile_repo.get_by_oauth_user_id",
        lambda session, oauth_id: SimpleNamespace(
            is_active=True,
            user_id=oauth_id,
            name="张三",
            department="销售",
            oauth_user=SimpleNamespace(open_id=f"ou_{oauth_id}", provider="feishu"),
        ),
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.filter_opted_out_recipients",
        lambda session, recipients, **kwargs: list(recipients),
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.deliver_highlight_card",
        lambda session, recipient, assembled: sent.append(recipient["user_id"]) or {"success": True},
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.report_today_highlights_usage",
        lambda *args, **kwargs: None,
    )
    result = handle_sales_today_highlights(MagicMock(), report_date=THURSDAY)
    assert set(sent) == {"oauth-leader", "oauth-sales"}
    assert result["success_count"] == 2


def test_team_push_failure_still_sends_sales_cards(monkeypatch):
    from app.tasks.cron_jobs import push_crm_today_highlights

    class _Session:
        def __enter__(self):
            return MagicMock()

        def __exit__(self, *args):
            return False

    def fake_sales(session, report_date=None, recipient_user_ids=None):
        return {"success": True, "skipped": False, "skip_reason": None, "success_count": 1}

    def explode(session, *, report_date=None):
        raise RuntimeError("department broke")

    monkeypatch.setattr("app.tasks.cron_jobs.Session", lambda engine: _Session())
    monkeypatch.setattr(
        "app.services.sales_today_highlights.handle_sales_today_highlights",
        fake_sales,
    )
    monkeypatch.setattr(
        "app.services.department_today_highlights.handle_department_today_highlights",
        explode,
    )
    monkeypatch.setattr(
        "app.services.company_today_highlights.handle_company_today_highlights",
        lambda session, *, report_date=None, recipient_user_ids=None: {
            "success": True,
            "skipped": True,
            "skip_reason": "empty_highlights",
            "success_count": 0,
        },
    )
    result = push_crm_today_highlights(report_date_str="2026-10-08")
    assert result["department_today_highlights"]["skip_reason"] == "push_failed"
    assert result["sales_today_highlights"]["success_count"] == 1
    assert result["company_today_highlights"]["skip_reason"] == "empty_highlights"


def test_weekly_plan_forces_card_only_with_entry_and_unsubmitted_after_first_day():
    from app.services.sales_today_highlights import _weekly_plan_forces_card

    pending = {"status": "pending"}
    submitted = {"status": "submitted"}
    assert _weekly_plan_forces_card(pending, entry_open=True, is_first_open_day=True) is True
    assert _weekly_plan_forces_card(submitted, entry_open=True, is_first_open_day=True) is True
    assert _weekly_plan_forces_card(pending, entry_open=True, is_first_open_day=False) is True
    assert _weekly_plan_forces_card(submitted, entry_open=False, is_first_open_day=False) is False
    assert _weekly_plan_forces_card(submitted, entry_open=True, is_first_open_day=False) is False
    assert _weekly_plan_forces_card(None, entry_open=True, is_first_open_day=True) is False


def test_weekly_plan_entry_window_rolls_back_on_db_error(monkeypatch):
    from datetime import date

    from app.services import sales_today_highlights as highlights

    monkeypatch.setattr(highlights.settings, "SALES_WEEKLY_PLAN_ENABLED", True)

    def _boom(*args, **kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr("app.services.crm_weekly_plan_service.ensure_periods", _boom)
    monkeypatch.setattr(highlights, "_is_live_report_date", lambda d: True)
    session = MagicMock()
    assert highlights._weekly_plan_entry_window(session, date(2026, 12, 18)) == (False, False, None)
    session.rollback.assert_called_once()


@pytest.mark.parametrize(
    ("first_open_day", "block_status", "report_date", "expected_sent"),
    [
        (True, "submitted", THURSDAY, 1),   # 自定义开窗首日（非周五）已提交也全员推
        (False, "submitted", FRIDAY, 0),    # 非首日已提交不给空卡（即便是周五）
        (False, "pending", FRIDAY, 1),      # 非首日未提交仍推
        (True, None, FRIDAY, 0),            # 拿不到填写入口不因周计划推空卡
    ],
)
def test_weekly_plan_empty_card_push_follows_window(
    monkeypatch, first_open_day, block_status, report_date, expected_sent
):
    from app.core.config import settings

    profile = SimpleNamespace(
        is_active=True,
        user_id=uuid4(),
        name="张三",
        department="销售",
        oauth_user=SimpleNamespace(open_id="ou_1", provider="feishu"),
    )
    monkeypatch.setattr(settings, "SALES_WEEKLY_PLAN_ENABLED", True)
    monkeypatch.setattr(settings, "SALES_HIGHLIGHTS_NEXT_WEEK_PLAN_ENABLED", False)
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_report_push_policy",
        lambda: parse_report_push_policy({"sales_daily": {"today_highlights": True}}),
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_sales_extract_rows",
        lambda *args, **kwargs: [
            _row("OPEN_RISK", {"claim": "没变化", "risk_change": "unchanged"}, unique_id="same")
        ],
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_display_names",
        lambda *args, **kwargs: {"accounts": {}, "opportunities": {}},
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights._weekly_plan_entry_window",
        lambda *args, **kwargs: (True, first_open_day, "2026-W41"),
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights._append_weekly_plan_owner_subjects",
        lambda session, grouped, recipient_user_ids=None, **kwargs: grouped,
    )
    monkeypatch.setattr(
        "app.repositories.user_profile.user_profile_repo.get_by_oauth_user_id",
        lambda session, oauth_id: profile,
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.filter_opted_out_recipients",
        lambda session, recipients, **kwargs: recipients,
    )
    block = None if block_status is None else {
        "status": block_status,
        "url": "https://example.test/v2/weekly-plan/2026-W41",
        "cta_label": "填写下周计划",
    }
    monkeypatch.setattr(
        "app.services.crm_weekly_plan_card_service.safe_weekly_plan_card_block",
        lambda *args, **kwargs: block,
    )
    sent = {"count": 0}
    monkeypatch.setattr(
        "app.services.sales_today_highlights.deliver_highlight_card",
        lambda *args, **kwargs: sent.__setitem__("count", sent["count"] + 1) or {"success": True},
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.report_today_highlights_usage",
        lambda *args, **kwargs: None,
    )
    result = handle_sales_today_highlights(MagicMock(), report_date=report_date)
    assert sent["count"] == expected_sent
    if not expected_sent:
        assert result["items"][0]["skip_reason"] == "empty_highlights"


def test_open_window_renders_single_entry_to_open_period_without_secondary_switch(monkeypatch):
    """只开 SALES_WEEKLY_PLAN_ENABLED 时，开窗日（含非周五与跨周延后锁定）三端卡片均只出唯一入口且指向开窗周期。"""
    from app.core.config import settings
    from app.services.sales_today_highlights import _build_sales_feishu_card
    from app.services.today_highlights_wecom import build_sales_wecom_template_card

    profile = SimpleNamespace(
        is_active=True,
        user_id=uuid4(),
        name="张三",
        department="销售",
        oauth_user=SimpleNamespace(open_id="ou_1", provider="feishu"),
    )
    monkeypatch.setattr(settings, "REVIEW_REPORT_HOST", "https://example.com")
    monkeypatch.setattr(settings, "SALES_WEEKLY_PLAN_ENABLED", True)
    monkeypatch.setattr(settings, "SALES_HIGHLIGHTS_NEXT_WEEK_PLAN_ENABLED", False)
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_report_push_policy",
        lambda: parse_report_push_policy({"sales_daily": {"today_highlights": True}}),
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_sales_extract_rows",
        lambda *args, **kwargs: [
            _row(
                "IMMEDIATE_ACTION",
                {
                    "claim": "今天联系客户推进签约",
                    "why_today": "今天必须确认",
                    "confidence": 0.9,
                    "todo_id": "todo-imm",
                },
                account_id="acc-1",
                opportunity_id="opp-1",
                card_links=[{"key": "immediate_today", "title": "立即处理"}],
            )
        ],
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.load_display_names",
        lambda *args, **kwargs: {"accounts": {"acc-1": "华东客户"}, "opportunities": {"opp-1": "续约单"}},
    )
    # report_date 为周一 2026-10-12（ISO 2026-W42），但仍在 2026-W41 的延后锁定窗口内
    monday_next_week = date(2026, 10, 12)
    monkeypatch.setattr(
        "app.services.sales_today_highlights._weekly_plan_entry_window",
        lambda *args, **kwargs: (True, False, "2026-W41"),
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights._append_weekly_plan_owner_subjects",
        lambda session, grouped, recipient_user_ids=None, **kwargs: grouped,
    )
    monkeypatch.setattr(
        "app.repositories.user_profile.user_profile_repo.get_by_oauth_user_id",
        lambda session, oauth_id: profile,
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.filter_opted_out_recipients",
        lambda session, recipients, **kwargs: recipients,
    )
    monkeypatch.setattr(
        "app.services.crm_weekly_plan_card_service.safe_weekly_plan_card_block",
        lambda *args, **kwargs: {
            "period_key": "2026-W41",
            "status": "pending",
            "prompt": "填写下周计划",
            "cta_label": "填写下周计划",
            "url": "https://example.com/v2/weekly-plan/2026-W41",
        },
    )
    captured = {}

    def fake_deliver(session, recipient, assembled):
        captured["assembled"] = assembled
        return {"success": True}

    monkeypatch.setattr("app.services.sales_today_highlights.deliver_highlight_card", fake_deliver)
    monkeypatch.setattr(
        "app.services.sales_today_highlights.report_today_highlights_usage",
        lambda *args, **kwargs: None,
    )

    result = handle_sales_today_highlights(MagicMock(), report_date=monday_next_week)
    assert result["success_count"] == 1
    assembled = captured["assembled"]
    expected_url = "https://example.com/v2/weekly-plan/2026-W41"

    # 飞书：只有唯一「下周行动 / 下周计划」入口，指向开窗周期 2026-W41，不出现「填写下周计划」或「**周计划**」
    feishu_card = _build_sales_feishu_card(assembled, owner_name="张三")
    feishu_text = json.dumps(feishu_card, ensure_ascii=False)
    assert feishu_text.count("/v2/weekly-plan/") == 4  # 单个飞书按钮的 default/pc/ios/android 4 个字段
    assert expected_url in feishu_text
    assert "/v2/weekly-plan/2026-W42" not in feishu_text
    assert "**下周行动**" in feishu_text
    assert "填写下周计划" not in feishu_text
    assert "**周计划**" not in feishu_text

    # 钉钉：只有唯一「## 下周行动 / [下周计划](url)」入口，指向 2026-W41
    dingtalk = render_dingtalk_markdown(
        assembled, title="我的今日重点｜2026-10-12 周一", owner_name="张三"
    )
    assert dingtalk.count("/v2/weekly-plan/") == 1
    assert f"## 下周行动\n[下周计划]({expected_url})" in dingtalk
    assert "填写下周计划" not in dingtalk
    assert "## 周计划" not in dingtalk

    # 企微：jump_list 只有 1 个周计划入口「下周行动」，指向 2026-W41
    wecom_card = build_sales_wecom_template_card(assembled, owner_name="张三")
    wecom_text = json.dumps(wecom_card, ensure_ascii=False)
    plan_jumps = [j for j in wecom_card.get("jump_list") or [] if "/v2/weekly-plan/" in j.get("url", "")]
    assert plan_jumps == [{"type": 1, "title": "下周行动", "url": expected_url}]
    assert "填写下周计划" not in wecom_text

    # 非开窗日：只开 SALES_WEEKLY_PLAN_ENABLED 时不展示入口
    closed = dict(assembled, weekly_plan_entry_open=False)
    assert next_week_plan_link(closed) is None

    # 周计划关闭时，即便旧开关打开，真实推送链路（含周五）也不展示入口，避免点进 404
    monkeypatch.setattr(settings, "SALES_WEEKLY_PLAN_ENABLED", False)
    monkeypatch.setattr(settings, "SALES_HIGHLIGHTS_NEXT_WEEK_PLAN_ENABLED", True)
    monkeypatch.setattr(
        "app.services.sales_today_highlights._weekly_plan_entry_window",
        lambda *args, **kwargs: (False, False, None),
    )
    captured.clear()
    res_disabled = handle_sales_today_highlights(MagicMock(), report_date=FRIDAY)
    assert res_disabled["success_count"] == 1
    assert next_week_plan_link(captured["assembled"]) is None
    assert "/v2/weekly-plan/" not in json.dumps(
        _build_sales_feishu_card(captured["assembled"], owner_name="张三"), ensure_ascii=False
    )
