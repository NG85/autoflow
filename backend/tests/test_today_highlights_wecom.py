"""今日重点企微 template_card 组装。"""

from app.platforms.wecom.text_notice import split_horizontal_label
from app.services.today_highlights_wecom import (
    HORIZONTAL_LINK_MAX,
    JUMP_LIST_MAX,
    build_sales_wecom_template_card,
    build_team_wecom_template_card,
    build_text_notice_card,
)


def test_split_horizontal_label_avoids_duplicate_copy():
    assert split_horizontal_label("关键发现（2）") == ("关键发现", "2条")
    assert split_horizontal_label("任务") == ("本周执行", "任务")
    assert split_horizontal_label("拜访") == ("本周执行", "拜访")
    assert split_horizontal_label("例会") == ("本周执行", "例会")
    assert split_horizontal_label("本周任务") == ("本周执行", "任务")
    assert split_horizontal_label("本周拜访") == ("本周执行", "拜访")
    assert split_horizontal_label("本周例会") == ("本周执行", "例会")
    assert split_horizontal_label("本周待完成") == ("本周", "待完成任务")
    assert split_horizontal_label("本周已拜访") == ("本周", "拜访记录")
    assert split_horizontal_label("跟进详情") == ("跟进", "打开详情页")
    assert split_horizontal_label("团队重点商机") == ("当日", "重点商机盘点")
    assert split_horizontal_label("团队人效") == ("当日", "团队人效")
    assert split_horizontal_label("团队经营趋势") == ("当日", "经营趋势")
    assert split_horizontal_label("团队日报") == ("团队日报", "昨日日报")
    assert split_horizontal_label("团队上周拜访") == ("上周", "拜访记录")
    assert split_horizontal_label("团队例会复盘") == ("本周", "例会记录")


def test_text_notice_groups_jump_and_horizontal_with_distinct_key_value():
    card = build_text_notice_card(
        title="我的今日重点｜2026-11-11",
        desc="立即处理",
        sub_title_text="先做这件事\n[查看](https://example.com/x)",
        jump_links=[("更多（2）", "https://example.com/a")],
        horizontal_links=[
            ("关键发现（2）", "https://example.com/b"),
            ("本周待完成", "https://example.com/c"),
            ("本周已拜访", "https://example.com/d"),
        ],
        card_action_url="https://example.com/a",
        task_id="t1",
    )
    assert card["jump_list"] == [
        {"type": 1, "title": "更多（2）", "url": "https://example.com/a"}
    ]
    assert card["card_action"]["url"] == "https://example.com/a"
    horizontal = card["horizontal_content_list"]
    assert len(horizontal) == 3
    assert horizontal[0] == {
        "type": 1,
        "keyname": "关键发现",
        "value": "2条",
        "url": "https://example.com/b",
    }
    assert horizontal[1]["keyname"] == "本周"
    assert horizontal[1]["value"] == "待完成任务"
    assert horizontal[1]["keyname"] != horizontal[1]["value"]
    assert "[查看]" not in card["sub_title_text"]


def test_horizontal_link_rows_cap_at_six():
    links = [(f"入口{i}", f"https://example.com/{i}") for i in range(1, 10)]
    card = build_text_notice_card(
        title="t",
        jump_links=[("查看", "https://example.com/view")],
        horizontal_links=links,
        card_action_url="https://example.com/view",
        task_id="t2",
    )
    assert len(card["jump_list"]) <= JUMP_LIST_MAX
    assert len(card["horizontal_content_list"]) == HORIZONTAL_LINK_MAX


def test_team_wecom_card_puts_reports_in_horizontal(monkeypatch):
    monkeypatch.setattr(
        "app.services.department_today_highlights.build_task_list_page_url",
        lambda **kwargs: "https://example.com/team-task",
    )
    monkeypatch.setattr(
        "app.services.department_today_highlights.build_week_visit_list_url",
        lambda *args, **kwargs: "https://example.com/team-visit",
    )
    monkeypatch.setattr(
        "app.services.department_today_highlights.build_leader_meeting_review_list_url",
        lambda *args, **kwargs: "https://example.com/meeting",
    )
    monkeypatch.setattr(
        "app.services.department_today_highlights.build_team_daily_report_url",
        lambda *args, **kwargs: "https://example.com/daily",
    )
    monkeypatch.setattr(
        "app.services.department_today_highlights._report_card_lines",
        lambda assembled, **kwargs: [
            "[团队重点商机](https://example.com/deal) ｜ [团队人效](https://example.com/eff)"
        ],
    )
    assembled = {
        "report_date": "2026-11-11",
        "department_name": "华东一区",
        "sections": [
            {
                "key": "leader_intervene",
                "title": "今日需介入",
                "url": "https://example.com/intervene",
                "items": [
                    {
                        "related_user_name": "张三",
                        "claim": "跟进 POC",
                        "leader_action": "今天对齐",
                        "department_name": "华东一区",
                    }
                ],
            }
        ],
        "report_entries": [],
        "visit_watch": None,
    }
    card = build_team_wecom_template_card(assembled, owner_name="王经理")
    assert card["card_type"] == "text_notice"
    assert card["jump_list"][0]["title"].startswith(("查看", "更多"))
    assert card["main_title"]["title"] == "团队今日重点｜2026-11-11"
    assert card["main_title"]["desc"] == "今日需介入"
    assert "source" not in card
    assert card["quote_area"]["title"] == "张三"
    assert card["quote_area"]["quote_text"] == "今天对齐"
    assert card["sub_title_text"] == "跟进 POC"
    assert "团队今日需介入" not in card["sub_title_text"]
    assert "[" not in card["sub_title_text"]
    horizontal = card.get("horizontal_content_list") or []
    assert all(row.get("type") == 1 and row.get("url") for row in horizontal)
    assert all(row["keyname"] != row["value"] for row in horizontal)
    urls = {row["url"] for row in horizontal}
    by_url = {row["url"]: row for row in horizontal}
    jump_titles = [item["title"] for item in card["jump_list"]]
    assert jump_titles[0].startswith(("查看", "更多"))
    assert "昨日日报" in jump_titles
    assert "本周待完成" not in jump_titles
    assert "https://example.com/daily" not in urls
    assert by_url["https://example.com/deal"]["keyname"] == "当日"
    assert by_url["https://example.com/deal"]["value"] == "重点商机盘点"
    assert by_url["https://example.com/eff"]["keyname"] == "当日"
    assert by_url["https://example.com/eff"]["value"] == "团队人效"
    assert by_url["https://example.com/team-task"]["keyname"] == "团队本周执行"
    assert by_url["https://example.com/team-task"]["value"] == "任务"
    assert by_url["https://example.com/team-visit"]["keyname"] == "团队本周执行"
    assert by_url["https://example.com/team-visit"]["value"] == "拜访"
    assert by_url["https://example.com/meeting"]["keyname"] == "团队本周执行"
    assert by_url["https://example.com/meeting"]["value"] == "例会"
    assert [row["value"] for row in horizontal] == [
        "重点商机盘点",
        "团队人效",
        "任务",
        "拜访",
        "例会",
    ]
    assert len(card["jump_list"]) <= 3
    assert len(horizontal) <= 6


def test_team_wecom_card_empty_state_jumps_to_date_only_page(monkeypatch):
    monkeypatch.setattr(
        "app.services.today_highlights_wecom.build_department_highlights_url",
        lambda day, department_id="", section="": (
            f"https://example.com/v2/department-highlights?date={day}"
        ),
    )
    monkeypatch.setattr(
        "app.services.today_highlights_wecom.card_footer_buttons",
        lambda assembled, owner_name="": [],
    )
    monkeypatch.setattr(
        "app.services.today_highlights_wecom._team_tail_lines",
        lambda assembled, **kwargs: [
            "[团队日报](https://example.com/daily)",
        ],
    )
    assembled = {
        "report_date": "2026-11-11",
        "department_name": "华东一区",
        "sections": [
            {
                "key": "leader_intervene",
                "title": "今日需介入",
                "url": "https://example.com/intervene",
                "items": [],
            }
        ],
        "report_entries": [],
        "visit_watch": None,
    }
    card = build_team_wecom_template_card(assembled, owner_name="王经理")
    assert card["jump_list"][0] == {
        "type": 1,
        "title": "查看",
        "url": "https://example.com/v2/department-highlights?date=2026-11-11",
    }
    assert card["jump_list"][1]["title"] == "昨日日报"
    assert card["jump_list"][1]["url"] == "https://example.com/daily"
    assert card["card_action"]["url"].endswith("date=2026-11-11")
    assert "tab=" not in card["card_action"]["url"]
    assert card["main_title"]["desc"] == "团队报告"
    assert "source" not in card
    assert "quote_area" not in card
    assert "可以先看这些报告" in card["sub_title_text"]


def test_monday_team_wecom_card_puts_last_week_visits_under_weekly_report(monkeypatch):
    monkeypatch.setattr(
        "app.services.department_today_highlights.build_task_list_page_url",
        lambda **kwargs: "https://example.com/team-task",
    )
    monkeypatch.setattr(
        "app.services.department_today_highlights.build_week_visit_list_url",
        lambda *args, **kwargs: "https://example.com/team-visit",
    )
    monkeypatch.setattr(
        "app.services.department_today_highlights.build_leader_meeting_review_list_url",
        lambda *args, **kwargs: "https://example.com/meeting",
    )
    monkeypatch.setattr(
        "app.services.department_today_highlights.build_team_weekly_report_url",
        lambda year, week: "https://example.com/weekly",
    )
    assembled = {
        "report_date": "2026-11-23",
        "department_name": "华东一区",
        "sections": [
            {
                "key": "leader_intervene",
                "title": "今日需介入",
                "url": "https://example.com/intervene",
                "items": [
                    {
                        "related_user_name": "张三",
                        "claim": "跟进 POC",
                        "leader_action": "今天对齐",
                    }
                ],
            }
        ],
        "visit_watch": {
            "label": "上周",
            "visit_total": 3,
            "department_names": ["华东一区"],
            "url": "https://example.com/last-week-visits",
        },
    }
    card = build_team_wecom_template_card(assembled, owner_name="王经理")
    jump_titles = [item["title"] for item in card["jump_list"]]
    assert jump_titles == ["查看", "上周周报", "上周拜访记录"]
    assert card["jump_list"][-1]["url"] == "https://example.com/last-week-visits"
    assert "https://example.com/last-week-visits" not in card["sub_title_text"]
    assert "[" not in card["sub_title_text"]
    assert "总拜访" not in card["sub_title_text"]
    assert "团队上周拜访" not in card["sub_title_text"]
    assert card["sub_title_text"] == "跟进 POC"
    assert "source" not in card
    assert card["main_title"]["desc"] == "今日需介入"
    assert card["quote_area"]["title"] == "张三"
    assert card["quote_area"]["quote_text"] == "今天对齐"
    horizontal = card["horizontal_content_list"]
    by_url = {row["url"]: row for row in horizontal}
    task = by_url["https://example.com/team-task"]
    assert "https://example.com/last-week-visits" not in by_url
    assert task["keyname"] == "团队本周执行"
    assert task["value"] == "任务"
    assert by_url["https://example.com/team-visit"]["value"] == "拜访"
    assert by_url["https://example.com/meeting"]["value"] == "例会"
    assert len(card["jump_list"]) <= 3
    assert len(horizontal) <= 6


def test_sales_wecom_card_friday_shows_remaining_next_week_plan_and_week_execution(monkeypatch):
    monkeypatch.setattr(
        "app.utils.push_page_urls.settings.REVIEW_REPORT_HOST",
        "https://example.com",
    )
    monkeypatch.setattr(
        "app.services.sales_today_highlights.settings.SALES_HIGHLIGHTS_NEXT_WEEK_PLAN_ENABLED",
        False,
    )
    assembled = {
        "report_date": "2026-10-09",
        "has_content": True,
        "sections": [
            {
                "key": "immediate_today",
                "title": "立即处理",
                "url": "https://example.com/v2/today-highlights?date=2026-10-09&tab=immediate_today",
                "items": [
                    {
                        "claim": "今天确认报价",
                        "why_today": "客户今天封标",
                        "account_name": "甲客户",
                        "opportunity_name": "乙商机",
                    },
                    {
                        "claim": "第二条任务",
                        "why_today": "今天也要跟进",
                    },
                ],
            },
            {
                "key": "open_risks",
                "title": "关键发现",
                "url": "https://example.com/v2/today-highlights?date=2026-10-09&tab=open_risks",
                "items": [{"claim": "预算风险"}],
            },
        ],
    }
    card_off = build_sales_wecom_template_card(assembled, owner_name="张三")
    assert [item["title"] for item in card_off["jump_list"]] == ["还有 1 条立即处理"]

    monkeypatch.setattr(
        "app.services.sales_today_highlights.settings.SALES_HIGHLIGHTS_NEXT_WEEK_PLAN_ENABLED",
        True,
    )
    card = build_sales_wecom_template_card(assembled, owner_name="张三")
    assert card["main_title"]["title"] == "我的今日重点｜2026-10-09 周五"
    assert card["main_title"]["desc"] == "立即处理"
    assert [item["title"] for item in card["jump_list"]] == ["还有 1 条立即处理", "下周行动"]
    assert card["jump_list"][1]["url"] == "https://example.com/v2/today-highlights/next-week-plan?date=2026-10-09"
    horizontal = card["horizontal_content_list"]
    assert [(row["keyname"], row["value"]) for row in horizontal] == [
        ("本周执行", "任务"),
        ("本周执行", "拜访"),
        ("本周执行", "例会"),
    ]
    assert all("关键发现" not in row["keyname"] for row in horizontal)


def test_sales_wecom_card_without_immediate_shows_today_focus_and_empty_state(monkeypatch):
    monkeypatch.setattr(
        "app.utils.push_page_urls.settings.REVIEW_REPORT_HOST",
        "https://example.com",
    )
    assembled = {
        "report_date": "2026-10-12",
        "has_content": True,
        "sections": [
            {
                "key": "open_risks",
                "title": "关键发现",
                "url": "https://example.com/v2/today-highlights?date=2026-10-12&tab=open_risks",
                "items": [
                    {
                        "claim": "预算风险",
                        "why": "客户预算审批延后",
                        "account_name": "甲客户",
                        "opportunity_name": "乙商机",
                    }
                ],
            }
        ],
    }
    card = build_sales_wecom_template_card(assembled, owner_name="张三")
    assert card["main_title"]["desc"] == "今日关注"
    assert card["quote_area"]["title"] == "甲客户 · 乙商机"
    assert card["quote_area"]["quote_text"] == "预算风险"
    assert card["sub_title_text"] == "客户预算审批延后"
    assert [item["title"] for item in card["jump_list"]] == ["查看今日其他重点"]
    assert card["card_action"]["url"] == "https://example.com/v2/today-highlights?date=2026-10-12&tab=open_risks"
    assert [(row["keyname"], row["value"]) for row in card["horizontal_content_list"]] == [
        ("本周执行", "任务"),
        ("本周执行", "拜访"),
        ("本周执行", "例会"),
    ]

    empty_card = build_sales_wecom_template_card(
        {"report_date": "2026-10-12", "has_content": False, "sections": []},
        owner_name="张三",
    )
    assert empty_card["main_title"]["desc"] == "暂无重点事项"
    assert empty_card["sub_title_text"] == "今天暂无需要特别关注的事项，继续保持正常业务推进。"
    assert "quote_area" not in empty_card
