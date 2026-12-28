"""今日重点企微 template_card（text_notice）。

jump_list：主入口「查看/更多」。
horizontal：业务入口（关键发现、本周任务等），左灰短标签 + 右蓝说明。
"""

from __future__ import annotations

import re
from typing import Any, Mapping, Optional

from app.platforms.wecom.text_notice import (
    HORIZONTAL_LINK_MAX,
    JUMP_LIST_MAX,
    build_text_notice_card,
    new_task_id,
)
from app.services.company_today_highlights import (
    CXO_CARD_TITLE,
    WEEK_SECTION_TITLE as CXO_WEEK_SECTION_TITLE,
    card_footer_buttons as cxo_card_footer_buttons,
    render_card_plain_text,
)
from app.services.department_today_highlights import (
    DAILY_REPORT_LINK_LABEL,
    TEAM_CARD_TITLE,
    WEEK_SECTION_TITLE as TEAM_WEEK_SECTION_TITLE,
    WEEKLY_REPORT_LINK_LABEL,
    _section_exit_link as _team_section_exit_link,
    _team_tail_lines,
    _watch_section,
    card_footer_buttons,
)
from app.services.sales_today_highlights import (
    NEXT_WEEK_PLAN_TITLE,
    NO_HIGHLIGHTS_BODY,
    NO_HIGHLIGHTS_TITLE,
    TODAY_FOCUS_LINK_LABEL,
    TODAY_FOCUS_TITLE,
    _focus_item_head_and_why,
    _primary_card_section,
    _sales_section_exit_link,
    _text,
    card_action_buttons,
    next_week_plan_link,
    sales_card_title,
)
from app.utils.push_page_urls import (
    build_company_highlights_url,
    build_department_highlights_url,
    build_sales_today_highlights_url,
)

__all__ = [
    "HORIZONTAL_LINK_MAX",
    "JUMP_LIST_MAX",
    "build_cxo_wecom_template_card",
    "build_sales_wecom_template_card",
    "build_team_wecom_template_card",
    "build_text_notice_card",
]

_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")


def _dot_join(*parts: Any) -> str:
    return " · ".join(part for part in (_text(item) for item in parts) if part)


_JUMP_REPORT_TITLE = {
    DAILY_REPORT_LINK_LABEL: "昨日日报",
    WEEKLY_REPORT_LINK_LABEL: "上周周报",
}


def _horizontal_scope_rank(label: str) -> int:
    """横栏顺序：当日报告、本周入口、上周入口。"""
    text = _text(label)
    if "上周" in text and "周报" not in text:
        return 2
    if text in {
        "团队待完成",
        "团队已拜访",
        "团队例会复盘",
        "本周待完成",
        "本周已拜访",
        "本周任务",
        "本周拜访",
        "本周例会",
        "任务",
        "拜访",
        "例会",
        TEAM_WEEK_SECTION_TITLE,
        CXO_WEEK_SECTION_TITLE,
    }:
        return 1
    return 0


def _team_jump_and_horizontal(
    report_links: list[tuple[str, str]],
    footer: list[tuple[str, ...] | tuple[str, str]],
) -> tuple[list[tuple[str, str]], list]:
    """跳转放本日入口，再接昨日日报或上周周报。横栏按当日、本周排列。

    调用方把「查看 / 更多」放在跳转最前。周一的「团队上周拜访」由调用方接在上周周报后面。
    本周待完成、已拜访、例会留在横栏。满员是 3 个跳转加 6 条横栏。
    """
    jump_tail: list[tuple[str, str]] = []
    reports: list[tuple[str, str]] = []
    for label, url in report_links:
        title = _JUMP_REPORT_TITLE.get(label)
        if title:
            jump_tail.append((title, url))
        else:
            reports.append((label, url))
    horizontal = sorted(
        [*reports, *footer],
        key=lambda pair: _horizontal_scope_rank(pair[0] if len(pair) == 2 else pair[1]),
    )
    return jump_tail, horizontal


def _parse_md_link(raw: str) -> Optional[tuple[str, str]]:
    match = _MD_LINK_RE.fullmatch((raw or "").strip())
    if not match:
        return None
    return (match.group(1), match.group(2))


def build_sales_wecom_template_card(
    assembled: Mapping[str, Any],
    *,
    owner_name: str = "",
) -> dict[str, Any]:
    """销售今日重点企微卡。

    主卡三态：
    - immediate：desc「立即处理」，jump「查看详情 / 还有 X 条立即处理」
    - focus：desc「今日关注」，jump「查看今日其他重点」
    - empty：desc「暂无重点事项」，正文为通用推进提示
    周五固定在 jump 追加「下周行动」。
    horizontal：统一展示本周执行（任务、拜访、例会）。
    """
    day = assembled.get("report_date")
    title = sales_card_title(assembled)
    state, section = _primary_card_section(assembled)
    items = list((section or {}).get("items") or [])
    body_lines: list[str] = []
    quote_title = ""
    quote_text = ""
    exit_pair: Optional[tuple[str, str]] = None

    if state == "immediate" and section is not None and items:
        desc = "立即处理"
        item = items[0]
        quote_title = _dot_join(item.get("account_name"), item.get("opportunity_name"))
        quote_text = _text(item.get("claim"))
        why = _text(item.get("why_today"))
        if quote_text and why:
            body_lines.append(why)
        elif why:
            quote_text = why
        exit_pair = _parse_md_link(_sales_section_exit_link(section))
    elif state == "focus" and section is not None and items:
        desc = TODAY_FOCUS_TITLE
        item = items[0]
        quote_title = _dot_join(item.get("account_name"), item.get("opportunity_name"))
        head, why = _focus_item_head_and_why(_text(section.get("key")), item)
        quote_text = head
        if quote_text and why:
            body_lines.append(why)
        elif why:
            quote_text = why
        url = _text(section.get("url"))
        if url:
            exit_pair = (TODAY_FOCUS_LINK_LABEL, url)
    else:
        desc = NO_HIGHLIGHTS_TITLE

    plan = next_week_plan_link(assembled)
    weekly_block = assembled.get("weekly_plan_block") or {}
    weekly_pair: Optional[tuple[str, str]] = None
    if weekly_block.get("url"):
        weekly_pair = (
            str(weekly_block.get("cta_label") or "填写下周计划"),
            str(weekly_block.get("url")),
        )
    week = card_action_buttons(assembled, owner_name=owner_name)

    jump_candidates: list[tuple[str, str]] = []
    if exit_pair:
        jump_candidates.append(exit_pair)
    if weekly_pair:
        jump_candidates.append(weekly_pair)
    elif plan:
        jump_candidates.append((NEXT_WEEK_PLAN_TITLE, plan[1]))

    action = ""
    if exit_pair:
        action = exit_pair[1]
    elif weekly_pair:
        action = weekly_pair[1]
    elif plan:
        action = plan[1]
    elif day:
        action = build_sales_today_highlights_url(str(day), "immediate_today") or ""

    if body_lines:
        sales_body = "\n".join(line for line in body_lines if line)
    elif state in ("immediate", "focus"):
        sales_body = ""
    else:
        sales_body = NO_HIGHLIGHTS_BODY

    return build_text_notice_card(
        title=title,
        desc=desc,
        sub_title_text=sales_body,
        quote_text=quote_text,
        quote_title=quote_title,
        jump_links=jump_candidates,
        horizontal_links=week,
        card_action_url=action,
        task_id=new_task_id("th_s"),
    )


def build_team_wecom_template_card(
    assembled: Mapping[str, Any],
    *,
    owner_name: str = "",
) -> dict[str, Any]:
    """团队今日重点企微卡。

    jump：查看 / 更多，然后是昨日日报或上周周报。周一再接上周拜访记录。
    有需介入时，标题下是「今日需介入」。引用是人和要做的事，说明写在正文里。
    拜访对照的总数和点名不进正文。
    horizontal：当日报告、本周入口。
    """
    day = assembled.get("report_date")
    title = f"{TEAM_CARD_TITLE}｜{day}"
    sections = list(assembled.get("sections") or [])
    section = sections[0] if sections else None
    items = list((section or {}).get("items") or [])

    body_lines: list[str] = []
    quote_title = ""
    quote_text = ""
    has_intervention = bool(section and items)
    if has_intervention:
        item = items[0]
        who = _text(item.get("related_user_name")) or _text(item.get("related_user_id"))
        quote_title = _dot_join(who, item.get("account_name"), item.get("opportunity_name"))
        action = _text(item.get("leader_action"))
        claim = _text(item.get("claim"))
        reason = claim if claim and claim != who else ""
        quote_text = action or reason
        if action and reason:
            body_lines.append(reason)
    watch_links: list[tuple[str, str]] = []
    last_week_visits: list[tuple[str, str]] = []
    watch = _watch_section(assembled, dingtalk=True)
    if watch:
        for line in watch.split("\n"):
            parsed = _parse_md_link(line.strip())
            if not parsed:
                continue
            label, url = parsed
            if "上周" in label and "周报" not in label:
                last_week_visits.append(("上周拜访记录", url))
            else:
                watch_links.append(parsed)

    report_raw = _team_tail_lines(
        assembled,
        has_other_blocks=bool(items) or bool(watch_links) or bool(last_week_visits),
        dingtalk=True,
    )
    report_links: list[tuple[str, str]] = []
    for line in report_raw:
        for part in re.split(r"\s*｜\s*", line):
            parsed = _parse_md_link(part.strip())
            if parsed:
                report_links.append(parsed)

    exit_pair = (
        _parse_md_link(_team_section_exit_link(section)) if section and items else None
    )
    footer = card_footer_buttons(assembled, owner_name=owner_name)
    seen_urls = {url for _, url in footer}
    week_links = [
        *[(TEAM_WEEK_SECTION_TITLE, label, url) for label, url in footer],
        *[
            pair
            for pair in watch_links
            if pair[1] and pair[1] not in seen_urls
        ],
    ]
    # 空态只打开团队重点页（date），不指定 tab / department_id。
    default_page_url = build_department_highlights_url(str(day)) if day else ""

    jump_candidates: list[tuple[str, str]] = []
    if exit_pair:
        jump_candidates.append(exit_pair)
    elif default_page_url:
        jump_candidates.append(("查看", default_page_url))
    jump_tail, horizontal = _team_jump_and_horizontal(report_links, week_links)
    jump_candidates.extend(jump_tail)
    jump_candidates.extend(last_week_visits)

    action = ""
    if exit_pair:
        action = exit_pair[1]
    elif default_page_url:
        action = default_page_url

    if not has_intervention and not body_lines and report_links:
        body_lines.append("今天没有需介入事项，可以先看这些报告。")
    if body_lines:
        body = "\n".join(line for line in body_lines if line)
    elif has_intervention:
        body = ""
    else:
        body = "今天没有需介入事项。"

    return build_text_notice_card(
        title=title,
        desc="今日需介入" if has_intervention else "团队报告",
        sub_title_text=body,
        quote_text=quote_text,
        quote_title=quote_title,
        jump_links=jump_candidates,
        horizontal_links=horizontal,
        card_action_url=action,
        task_id=new_task_id("th_t"),
    )


def build_cxo_wecom_template_card(assembled: Mapping[str, Any]) -> dict[str, Any]:
    """CXO 今日重点企微卡。正文是各报告 summary，两份报告都进 jump_list，整卡打开第一份。"""
    day = assembled.get("report_date")
    title = f"{CXO_CARD_TITLE}｜{day}"
    jumps = [
        (_text(item.get("label")), _text(item.get("url")))
        for item in (assembled.get("report_entries") or [])
        if isinstance(item, Mapping) and _text(item.get("label")) and _text(item.get("url"))
    ]
    action = jumps[0][1] if jumps else (build_company_highlights_url(str(day)) if day else "")
    week = [
        (CXO_WEEK_SECTION_TITLE, label, url)
        for label, url in cxo_card_footer_buttons(assembled)
    ]
    return build_text_notice_card(
        title=title,
        desc="经营阅读",
        sub_title_text=render_card_plain_text(assembled, include_titles=False),
        jump_links=jumps,
        horizontal_links=week,
        card_action_url=action,
        task_id=new_task_id("th_c"),
    )
