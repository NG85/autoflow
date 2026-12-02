"""销售负责人今日重点：需介入只读 USER + audience=leader 的 TODAY_INTERVENTION。

subject_id 是负责人 oauth id。不进部门群，不抄送。
一线 audience=sales 的抽取不进入需介入列表；销售个人卡由 sales_today_highlights 另行推送。
入口标题用抽取行上的 card_links 快照。
"""

from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from datetime import date, timedelta
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from sqlmodel import Session, select

from app.models.crm_accounts import CRMAccount
from app.models.crm_opportunities import CRMOpportunity
from app.models.crm_skill_extract_items import CRMSkillExtractItem
from app.platforms.constants import (
    PLATFORM_DINGTALK,
    PLATFORM_FEISHU,
    PLATFORM_LARK,
    PLATFORM_WECOM,
)
from app.services.leader_insight_reports import (
    load_leader_insight_reports,
    load_leader_insight_sections,
    report_entry_lines,
)
from app.services.leader_visit_watch import load_leader_visit_watch, visit_watch_lines
from app.services.notification_delivery_preference import filter_opted_out_recipients
from app.services.notification_scene_catalog import (
    SCENE_DEPARTMENT_HIGHLIGHTS,
    VARIANT_TODAY_HIGHLIGHTS,
)
from app.services.report_push_policy import load_report_push_policy
from app.services.today_highlights_billing import (
    check_today_highlights_quota,
    report_today_highlights_usage,
)
from app.services.today_highlights_format import CARD_LINK_SEPARATOR
from app.services.sales_today_highlights import (
    INCOMPLETE_TASK_STATUSES,
    parse_report_date,
    render_embedded_personal_dingtalk,
    render_embedded_personal_markdown,
)
from app.utils.date_utils import get_week_range_from_date
from app.utils.push_page_urls import (
    build_department_highlights_url,
    build_leader_meeting_review_list_url,
    build_task_list_page_url,
    build_team_daily_report_url,
    build_team_weekly_report_url,
    build_week_visit_list_url,
)

logger = logging.getLogger(__name__)

SUBJECT_USER = "USER"
AUDIENCE_LEADER = "leader"
STATUS_SUPERSEDED = "SUPERSEDED"
ITEM_INTERVENTION = "TODAY_INTERVENTION"
SECTION_KEY = "leader_intervene"
INTERVENTION_TITLE = "团队今日需介入"
REPORTS_ONLY_LEAD = "今天没有需介入事项，可以先看这些报告。"
TEAM_CARD_TITLE = "团队今日重点"
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _row_value(row: Any, name: str) -> Any:
    if isinstance(row, Mapping):
        return row.get(name)
    return getattr(row, name, None)


def _parse_json(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8")
    if isinstance(value, str) and value.strip():
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return None
    return value


def _payload(row: Any) -> dict[str, Any]:
    parsed = _parse_json(_row_value(row, "payload"))
    return parsed if isinstance(parsed, dict) else {}


def _card_link_specs(row: Any) -> list[dict[str, Any]]:
    parsed = _parse_json(_row_value(row, "card_links"))
    if not isinstance(parsed, list):
        return []
    return [item for item in parsed if isinstance(item, dict) and item.get("key")]


def _deleted(row: Any) -> bool:
    flag = _row_value(row, "is_deleted")
    return flag in (1, True, "1", "true", "True")


def _include_row(row: Any) -> bool:
    if _deleted(row):
        return False
    if _text(_row_value(row, "status")).upper() == STATUS_SUPERSEDED:
        return False
    if _text(_row_value(row, "subject_type")).upper() != SUBJECT_USER:
        return False
    if _text(_row_value(row, "audience")).lower() != AUDIENCE_LEADER:
        return False
    return _text(_row_value(row, "item_type")) == ITEM_INTERVENTION


def _snapshot_title(rows: Sequence[Any]) -> str:
    for row in rows:
        for spec in _card_link_specs(row):
            if _text(spec.get("key")) == SECTION_KEY:
                title = _text(spec.get("title"))
                if title:
                    return title
    return ""


def _interaction_defaults(row: Any) -> dict[str, Any]:
    from app.services.leader_intervention_actions import interaction_fields

    fields = interaction_fields(row)
    fields["comments"] = []
    fields["tasks"] = []
    return fields


def _confidence(item: Mapping[str, Any]) -> float:
    try:
        return float(item.get("confidence") or 0)
    except (TypeError, ValueError):
        return 0.0


def _serialize_item(row: Any, names: Mapping[str, Mapping[str, str]]) -> dict[str, Any]:
    payload = _payload(row)
    account_id = _text(_row_value(row, "account_id") or payload.get("account_id")) or None
    opportunity_id = _text(_row_value(row, "opportunity_id") or payload.get("opportunity_id")) or None
    related_user_id = _text(payload.get("related_user_id")) or None
    evidence = payload.get("evidence")
    people = names.get("people") or {}
    related_user_name = people.get(related_user_id or "") or None
    if not related_user_name and related_user_id and _CJK_RE.search(related_user_id):
        related_user_name = related_user_id
    return {
        "unique_id": _text(_row_value(row, "unique_id")) or None,
        "item_type": ITEM_INTERVENTION,
        "extract_key": _text(_row_value(row, "extract_key")) or None,
        "claim": _text(payload.get("claim")),
        "why": _text(payload.get("why")),
        "confidence": payload.get("confidence"),
        "evidence": evidence if isinstance(evidence, list) else [],
        "account_id": account_id,
        "account_name": (names.get("accounts") or {}).get(account_id or "") or None,
        "opportunity_id": opportunity_id,
        "opportunity_name": (names.get("opportunities") or {}).get(opportunity_id or "") or None,
        "related_user_id": related_user_id,
        "related_user_name": related_user_name,
        "management_issue": _text(payload.get("management_issue")) or None,
        "today_window": _text(payload.get("today_window")) or None,
        "leader_action": _text(payload.get("leader_action")) or None,
        "verify_after": _text(payload.get("verify_after")) or None,
        "intervention_type": _text(payload.get("intervention_type")).lower() or None,
        **_interaction_defaults(row),
    }


def _row_sort_key(row: Any) -> tuple[str, str]:
    stamp = _row_value(row, "updated_at") or _row_value(row, "created_at")
    if hasattr(stamp, "isoformat"):
        stamp = stamp.isoformat()
    return (_text(stamp), _text(_row_value(row, "unique_id")))


def _prefer_one(group: Sequence[Any]) -> Any:
    """同一抽取键只留最新一行。这一行的采纳和赞踩不从旧行带过来。"""
    return sorted(group, key=_row_sort_key)[-1]


def _collapse_rows(rows: Sequence[Any]) -> list[Any]:
    """同一天、同一负责人、同一抽取键只留最新一行。"""
    from app.services.subject_interaction import intervention_anchor

    grouped: dict[str, list[Any]] = {}
    for row in rows or []:
        if not _include_row(row):
            continue
        anchor = intervention_anchor(
            _row_value(row, "report_date"),
            _subject_id(row),
            _row_value(row, "extract_key"),
            _row_value(row, "unique_id"),
        )
        grouped.setdefault(anchor, []).append(row)
    return [_prefer_one(group) for group in grouped.values()]


def assemble_department_highlights(
    rows: Sequence[Any],
    report_date: date,
    department_id: str,
    names: Optional[Mapping[str, Mapping[str, str]]] = None,
    *,
    department_name: str = "",
) -> dict[str, Any]:
    """组装一位负责人当天的今日需介入。主体是负责人 oauth id。"""
    kept = _collapse_rows(rows)
    name_map = names or {"accounts": {}, "opportunities": {}, "people": {}}
    items = [_serialize_item(row, name_map) for row in kept]
    items.sort(key=_confidence, reverse=True)
    title = _snapshot_title(kept)
    day = report_date.isoformat()
    dept = _text(department_id)
    url = build_department_highlights_url(day, dept, SECTION_KEY) if items else ""
    section = None
    if items:
        section = {
            "key": SECTION_KEY,
            "title": title or SECTION_KEY,
            "item_type": ITEM_INTERVENTION,
            "items": items,
            "url": url,
        }
    return {
        "report_date": day,
        "department_id": dept,
        "department_name": _text(department_name),
        "sections": [section] if section else [],
        "has_content": bool(items),
    }


def assemble_leader_highlights(
    department_cards: Sequence[Mapping[str, Any]],
    report_date: date,
) -> dict[str, Any]:
    """把一位负责人名下多个部门收成一张卡。多部门时主条带部门名。"""
    entries: list[dict[str, Any]] = []
    for card in department_cards or []:
        sections = list(card.get("sections") or [])
        if not sections:
            continue
        section = sections[0]
        dept_name = _text(card.get("department_name"))
        dept_id = _text(card.get("department_id"))
        escalated = bool(card.get("escalated"))
        for item in section.get("items") or []:
            copied = dict(item)
            copied["_department_name"] = dept_name
            copied["_department_id"] = dept_id
            copied["_section_title"] = section.get("title")
            copied["_force_department"] = escalated
            entries.append(copied)
    entries.sort(key=_confidence, reverse=True)
    department_ids = list(dict.fromkeys(entry["_department_id"] for entry in entries if entry["_department_id"]))
    show_department = len(department_ids) > 1
    items: list[dict[str, Any]] = []
    for entry in entries:
        item = {key: value for key, value in entry.items() if not str(key).startswith("_")}
        if (show_department or entry["_force_department"]) and entry["_department_name"]:
            item["department_name"] = entry["_department_name"]
        items.append(item)
    title = _text(entries[0].get("_section_title")) if entries else ""
    department_names = list(
        dict.fromkeys(
            _text(card.get("department_name"))
            for card in department_cards or []
            if _text(card.get("department_name"))
        )
    )
    day = report_date.isoformat()
    if len(items) == 1 and len(department_ids) == 1:
        link_department = department_ids[0]
    else:
        link_department = ""
    url = build_department_highlights_url(day, link_department, SECTION_KEY) if items else ""
    section = None
    if items:
        section = {
            "key": SECTION_KEY,
            "title": title or SECTION_KEY,
            "item_type": ITEM_INTERVENTION,
            "items": items,
            "url": url,
        }
    return {
        "report_date": day,
        "department_id": department_ids[0] if len(department_ids) == 1 else "",
        "department_name": "",
        "department_names": department_names,
        "department_ids": department_ids,
        "sections": [section] if section else [],
        "has_content": bool(items),
    }


def department_highlights_payload(assembled: Mapping[str, Any]) -> dict[str, Any]:
    items: dict[str, list[dict[str, Any]]] = {}
    links: list[dict[str, Any]] = []
    for section in assembled.get("sections") or []:
        full_items = list(section.get("items") or [])
        key = section["key"]
        items[key] = full_items
        url = _text(section.get("url"))
        links.append(
            {
                "key": key,
                "title": section.get("title") or key,
                "count": len(full_items),
                "url": url or None,
                "item_types": [section.get("item_type")],
            }
        )
    return {
        "items": items,
        "card_links": links,
    }


def _intervention_markdown(assembled: Mapping[str, Any]) -> str:
    """介入块：标题、展开的一条、出口链接。"""
    sections = list(assembled.get("sections") or [])
    if not sections:
        return ""
    section = sections[0]
    items = list(section.get("items") or [])
    if not items:
        return ""
    lines: list[str] = [f"**{INTERVENTION_TITLE}**"]
    lines.append(_card_line(items[0]))
    more = _section_exit_link(section)
    if more:
        # 情况说明是引用。出口蓝链先空一行，避免被引用吞进去。
        lines.extend(["", more])
    return "\n".join(lines)


def _personal_markdown(assembled: Mapping[str, Any]) -> str:
    personal = assembled.get("personal_highlights")
    if not isinstance(personal, Mapping):
        return ""
    return render_embedded_personal_markdown(personal)


def _previous_iso_week(report_day: date) -> tuple[int, int]:
    """业务日往前 7 天所在的 ISO 周年和周序。周一因此落到刚结束的那一周。"""
    iso = (report_day - timedelta(days=7)).isocalendar()
    return iso.year, iso.week


def _team_report_line(assembled: Mapping[str, Any]) -> str:
    """周一链到上一 ISO 周的团队周报。其余日子链到前一天的团队日报。"""
    report_day = _report_day(assembled)
    if report_day is None:
        return ""
    if report_day.weekday() == 0:
        year, week = _previous_iso_week(report_day)
        url = build_team_weekly_report_url(year, week)
        label = WEEKLY_REPORT_LINK_LABEL
    else:
        url = build_team_daily_report_url((report_day - timedelta(days=1)).isoformat())
        label = DAILY_REPORT_LINK_LABEL
    if not url:
        return ""
    return f"[{label}]({url})"


def _team_tail_lines(
    assembled: Mapping[str, Any],
    *,
    has_other_blocks: bool,
    dingtalk: bool = False,
) -> list[str]:
    """报告入口和日报或周报写成一行蓝链。没有需介入时，前面仍带标题和说明。"""
    lines = list(
        _report_card_lines(
            assembled,
            has_other_blocks=has_other_blocks,
            dingtalk=dingtalk,
        )
    )
    daily = _team_report_line(assembled)
    if not daily:
        return lines
    if lines and lines[-1].startswith("["):
        lines[-1] = f"{lines[-1]}{CARD_LINK_SEPARATOR}{daily}"
        return lines
    return [*lines, daily]


def _team_parts(assembled: Mapping[str, Any], *, dingtalk: bool = False) -> list[str]:
    """需介入与拜访对照拆开。两者都有时各成一段，报告蓝链跟在后一段。"""
    intervention = _intervention_markdown(assembled)
    watch = _watch_section(assembled, dingtalk=dingtalk)
    tail = "\n".join(
        _team_tail_lines(
            assembled,
            has_other_blocks=bool(intervention or watch),
            dingtalk=dingtalk,
        )
    )
    if intervention and watch:
        second = "\n\n".join(part for part in (watch, tail) if part)
        return [intervention, second]
    single = "\n\n".join(part for part in (intervention, watch, tail) if part)
    return [single] if single else []


def _team_markdown(assembled: Mapping[str, Any]) -> str:
    """团队正文。需介入与拜访对照之间用分隔线。"""
    return "\n\n---\n\n".join(_team_parts(assembled))


def render_card_sections(
    assembled: Mapping[str, Any],
    *,
    owner_name: str = "",
) -> list[str]:
    """飞书按块发送。需介入与拜访对照分块；本周标题在按钮前。"""
    personal = _personal_markdown(assembled)
    week = _week_heading(assembled, owner_name=owner_name)
    return [part for part in (personal, *_team_parts(assembled), week) if part]


def _reports_only_heading(*, dingtalk: bool) -> str:
    """没有需介入条目时仍写出标题，和上面的「我的立即处理」对齐。"""
    if dingtalk:
        return f"## {INTERVENTION_TITLE}"
    return f"**{INTERVENTION_TITLE}**"


def _report_card_lines(
    assembled: Mapping[str, Any],
    *,
    has_other_blocks: bool,
    dingtalk: bool = False,
) -> list[str]:
    """报告入口一行蓝链。只有报告时先写需介入标题和一句说明，避免和立即处理粘在一起。"""
    entries = [
        {**dict(item), "label": _team_link_label(item.get("label"))}
        for item in (assembled.get("report_entries") or [])
        if isinstance(item, Mapping)
    ]
    links = report_entry_lines(entries)
    if not links:
        return []
    if has_other_blocks:
        return links
    return [_reports_only_heading(dingtalk=dingtalk), REPORTS_ONLY_LEAD, *links]


def render_card_markdown(assembled: Mapping[str, Any], *, owner_name: str = "") -> str:
    """扁平正文。需介入与拜访对照之间保留分隔线；飞书分块仍走 render_card_sections。"""
    personal = _personal_markdown(assembled)
    team = _team_markdown(assembled)
    week = _week_heading(assembled, owner_name=owner_name)
    return "\n\n".join(part for part in (personal, team, week) if part)


def _section_exit_link(section: Mapping[str, Any]) -> str:
    """正文下唯一出口。一条是「查看」；还有没展开的写成「更多（N）」。"""
    total = len(list(section.get("items") or []))
    url = _text(section.get("url"))
    if total <= 0 or not url:
        return ""
    extra = total - 1
    label = "查看" if extra <= 0 else f"更多（{extra}）"
    return f"[{label}]({url})"


WEEK_SECTION_TITLE = "团队本周"
TODAY_SECTION_TITLE = "当日"
TASK_BUTTON_LABEL = "团队待完成"
VISIT_BUTTON_LABEL = "团队已拜访"
MEETING_BUTTON_LABEL = "团队例会复盘"
DAILY_REPORT_LINK_LABEL = "团队日报"
WEEKLY_REPORT_LINK_LABEL = "团队周报"


def _team_link_label(label: Any) -> str:
    """卡片蓝链加「团队」前缀。本来就有的不加。"""
    text = _text(label)
    if not text or text.startswith("团队"):
        return text
    return f"团队{text}"


def _report_day(assembled: Mapping[str, Any]) -> Optional[date]:
    raw = _text(assembled.get("report_date"))
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _visit_department_names(assembled: Mapping[str, Any]) -> list[str]:
    names = [_text(name) for name in (assembled.get("department_names") or []) if _text(name)]
    single = _text(assembled.get("department_name"))
    if single and single not in names:
        names.append(single)
    return list(dict.fromkeys(names))


def _meeting_review_button(report_day: date) -> Optional[tuple[str, str]]:
    """例会复盘：周一不放。其余日子筛本周一到本周日。"""
    if report_day.weekday() == 0:
        return None
    week_start, week_end = get_week_range_from_date(report_day)
    url = build_leader_meeting_review_list_url(week_start.isoformat(), week_end.isoformat())
    if not url:
        return None
    return (MEETING_BUTTON_LABEL, url)


def _week_task_button(report_day: date) -> Optional[tuple[str, str]]:
    """待完成：预计完成日在本周一到本周日、状态未完成。不按负责人姓名收窄，可见范围由任务页权限决定。"""
    week_start, week_end = get_week_range_from_date(report_day)
    url = build_task_list_page_url(
        due_date__gte=week_start.isoformat(),
        due_date__lte=week_end.isoformat(),
        status__in=list(INCOMPLETE_TASK_STATUSES),
    )
    if not url:
        return None
    return (TASK_BUTTON_LABEL, url)


def _week_visit_button(assembled: Mapping[str, Any], report_day: date) -> Optional[tuple[str, str]]:
    """已拜访：周一不放。周五对照里不再另放「团队本周拜访」蓝链。"""
    if report_day.weekday() == 0:
        return None
    week_start, week_end = get_week_range_from_date(report_day)
    url = build_week_visit_list_url(
        week_start.isoformat(),
        week_end.isoformat(),
        _visit_department_names(assembled),
    )
    if not url:
        return None
    return (VISIT_BUTTON_LABEL, url)


def card_footer_buttons(
    assembled: Mapping[str, Any],
    *,
    owner_name: str = "",
) -> list[tuple[str, str]]:
    """本周按钮。周一不放已拜访和例会复盘。"""
    report_day = _report_day(assembled)
    if report_day is None:
        return []
    buttons: list[tuple[str, str]] = []
    task = _week_task_button(report_day)
    if task:
        buttons.append(task)
    visit = _week_visit_button(assembled, report_day)
    if visit:
        buttons.append(visit)
    meeting = _meeting_review_button(report_day)
    if meeting:
        buttons.append(meeting)
    return buttons


def _week_heading(assembled: Mapping[str, Any], *, owner_name: str = "") -> str:
    if not card_footer_buttons(assembled, owner_name=owner_name):
        return ""
    return f"**{WEEK_SECTION_TITLE}**"


def _watch_section(assembled: Mapping[str, Any], *, dingtalk: bool = False) -> str:
    """周五对照不再写「团队本周拜访」蓝链，底部「团队已拜访」承担这个入口。"""
    report_day = _report_day(assembled)
    include_detail = not (report_day is not None and report_day.weekday() == 4)
    return "\n".join(
        visit_watch_lines(
            assembled.get("visit_watch"),
            dingtalk=dingtalk,
            include_detail=include_detail,
        )
    )


_DINGTALK_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")


def _other_period_label(label: str) -> bool:
    """昨日、上周、下周的入口单独成一块。当日和本周留在上一块。"""
    text = _text(label)
    if text in {DAILY_REPORT_LINK_LABEL, WEEKLY_REPORT_LINK_LABEL}:
        return True
    return any(mark in text for mark in ("昨日", "上周", "下周"))


def _markdown_link_row(line: str) -> Optional[list[tuple[str, str]]]:
    parts = [part.strip() for part in re.split(r"\s*｜\s*", (line or "").strip()) if part.strip()]
    if not parts:
        return None
    links: list[tuple[str, str]] = []
    for part in parts:
        match = _DINGTALK_LINK_RE.fullmatch(part)
        if not match:
            return None
        links.append((match.group(1), match.group(2)))
    return links


def _partition_dingtalk_lines(
    lines: list[str],
) -> tuple[list[str], list[tuple[str, str]], list[tuple[str, str]]]:
    prose: list[str] = []
    current: list[tuple[str, str]] = []
    later: list[tuple[str, str]] = []
    for line in lines:
        links = _markdown_link_row(line)
        if links is None:
            prose.append(line)
            continue
        for label, url in links:
            if _other_period_label(label):
                later.append((label, url))
            else:
                current.append((label, url))
    return prose, current, later


def _dingtalk_zone(lines: list[str]) -> str:
    kept = list(lines)
    while kept and not kept[0].strip():
        kept.pop(0)
    while kept and not kept[-1].strip():
        kept.pop()
    return "\n".join(kept)


def _dingtalk_message(title: str, zones: list[str]) -> str:
    parts = [f"# {title}", "---"]
    body = "\n\n---\n\n".join(zone for zone in zones if zone.strip())
    if body:
        parts.append(body)
    return "\n\n".join(parts)


def render_dingtalk_markdown(
    assembled: Mapping[str, Any],
    *,
    title: str,
    owner_name: str = "",
) -> str:
    """钉钉 sampleMarkdown。

    分割线只换块：要处理的事项、今天和本周、更早或其他时间。
    同一块里用小标题区分当日和本周，不再加线。
    本周拜访跟本周入口在一块，上周拜访跟上周入口在一块。
    """
    personal = render_embedded_personal_dingtalk(assembled.get("personal_highlights") or {})
    sections = list(assembled.get("sections") or [])
    section = sections[0] if sections else None
    items = list((section or {}).get("items") or [])
    matter: list[str] = []
    if section and items:
        matter.append(f"## {INTERVENTION_TITLE}")
        matter.extend(_dingtalk_item_lines(items[0]))
        exit_link = _section_exit_link(section)
        if exit_link:
            matter.append(exit_link)
    watch_lines = _watch_section(assembled, dingtalk=True).split("\n")
    if watch_lines == [""]:
        watch_lines = []
    report_lines = _team_tail_lines(
        assembled,
        has_other_blocks=bool(items) or bool(watch_lines),
        dingtalk=True,
    )
    report_prose, report_links, report_later = _partition_dingtalk_lines(report_lines)
    watch_prose, watch_links, watch_later = _partition_dingtalk_lines(watch_lines)
    matter.extend(report_prose)
    watch_raw = assembled.get("visit_watch")
    watch_label = _text(watch_raw.get("label")) if isinstance(watch_raw, Mapping) else ""
    buttons = card_footer_buttons(assembled, owner_name=owner_name)
    current: list[str] = []
    later: list[str] = []
    if watch_label == "上周":
        later.extend(watch_prose)
    else:
        current.extend(watch_prose)
    today_links = [*report_links, *watch_links]
    if today_links:
        current.append(f"**{TODAY_SECTION_TITLE}**")
        current.append(
            CARD_LINK_SEPARATOR.join(f"[{label}]({url})" for label, url in today_links)
        )
    if buttons:
        current.append(f"**{WEEK_SECTION_TITLE}**")
        current.append(
            CARD_LINK_SEPARATOR.join(f"[{label}]({url})" for label, url in buttons)
        )
    later.extend(
        f"[{label}]({url})"
        for label, url in [*report_later, *watch_later]
    )
    zones = [
        personal.strip(),
        _dingtalk_zone(matter),
        _dingtalk_zone(current),
        _dingtalk_zone(later),
    ]
    return _dingtalk_message(title, zones)


def _sales_name(item: Mapping[str, Any]) -> str:
    return _text(item.get("related_user_name")) or _text(item.get("related_user_id"))


def _sales_heading(item: Mapping[str, Any]) -> str:
    """销售姓名后接客户和商机。没有客户商机时只写姓名。"""
    who = _sales_name(item)
    if not who:
        return ""
    context = " · ".join(
        part
        for part in (_text(item.get("account_name")), _text(item.get("opportunity_name")))
        if part
    )
    if not context:
        return f"销售：{who}"
    return f"销售：{who}　　{context}"


def _intervention_lines(item: Mapping[str, Any]) -> list[str]:
    """先写建议动作，情况说明用引用放在后面。"""
    who = _sales_name(item)
    claim = _text(item.get("claim"))
    action = _text(item.get("leader_action"))
    lines: list[str] = []
    heading = _sales_heading(item)
    if heading:
        lines.append(heading)
    if action:
        lines.append(action)
    if claim and claim != who:
        lines.append(f"> {claim}")
    return lines


def _dingtalk_item_lines(item: Mapping[str, Any]) -> list[str]:
    return _intervention_lines(item)


def _card_line(item: Mapping[str, Any]) -> str:
    return "\n".join(_intervention_lines(item))


def _subject_id(row: Any) -> str:
    return _text(_row_value(row, "subject_id"))


def load_department_extract_rows(
    session: Session,
    report_date: date,
    oauth_user_ids: Optional[Sequence[str]] = None,
) -> Optional[list[Any]]:
    """读取当天负责人的今日需介入。subject_id 是负责人 oauth id。表不可用时返回 None。"""
    ids = [_text(item) for item in (oauth_user_ids or []) if _text(item)]
    try:
        statement = select(CRMSkillExtractItem).where(
            CRMSkillExtractItem.report_date == report_date,
            CRMSkillExtractItem.subject_type == SUBJECT_USER,
            CRMSkillExtractItem.audience == AUDIENCE_LEADER,
            CRMSkillExtractItem.is_deleted == 0,
            CRMSkillExtractItem.status != STATUS_SUPERSEDED,
        )
        if oauth_user_ids is not None:
            if not ids:
                return []
            statement = statement.where(CRMSkillExtractItem.subject_id.in_(ids))
        return list(session.exec(statement).all())
    except Exception as exc:
        logger.warning(
            "load department today highlights failed date=%s: %s",
            report_date,
            exc,
        )
        return None


def load_display_names(session: Session, rows: Sequence[Any]) -> dict[str, dict[str, str]]:
    from app.repositories.user_profile import user_profile_repo

    account_ids: set[str] = set()
    opportunity_ids: set[str] = set()
    people_ids: set[str] = set()
    for row in rows:
        payload = _payload(row)
        account_ids.add(_text(_row_value(row, "account_id") or payload.get("account_id")))
        opportunity_ids.add(_text(_row_value(row, "opportunity_id") or payload.get("opportunity_id")))
        people_ids.add(_text(payload.get("related_user_id")))
    account_ids.discard("")
    opportunity_ids.discard("")
    people_ids.discard("")
    accounts: dict[str, str] = {}
    opportunities: dict[str, str] = {}
    people: dict[str, str] = {}
    try:
        if account_ids:
            found = session.exec(
                select(CRMAccount).where(CRMAccount.unique_id.in_(list(account_ids)))
            ).all()
            for row in found:
                uid = _text(getattr(row, "unique_id", None))
                name = _text(getattr(row, "customer_name", None))
                if uid and name:
                    accounts[uid] = name
        if opportunity_ids:
            found = session.exec(
                select(CRMOpportunity).where(CRMOpportunity.unique_id.in_(list(opportunity_ids)))
            ).all()
            for row in found:
                uid = _text(getattr(row, "unique_id", None))
                name = _text(getattr(row, "opportunity_name", None))
                if uid and name:
                    opportunities[uid] = name
        if people_ids:
            profiles = user_profile_repo.get_by_oauth_user_ids(session, list(people_ids))
            for profile in profiles:
                oauth_id = _text(getattr(profile, "oauth_user_id", None))
                name = _text(getattr(profile, "name", None))
                if oauth_id and name:
                    people[oauth_id] = name
    except Exception as exc:
        logger.warning("load department highlight names failed: %s", exc)
    return {"accounts": accounts, "opportunities": opportunities, "people": people}


def _group_by_subject(rows: Sequence[Any]) -> dict[str, list[Any]]:
    grouped: dict[str, list[Any]] = defaultdict(list)
    for row in rows:
        subject = _subject_id(row)
        if subject:
            grouped[subject].append(row)
    return grouped


def department_ids_led_by(session: Session, user_id: Any) -> set[str]:
    """当前用户负责的部门 unique_id。OAuth 名单优先，失败再看本人档案。"""
    from app.repositories.department_mirror import department_mirror_repo
    from app.repositories.user_profile import user_profile_repo
    from app.services.oauth_service import oauth_client

    uid = _text(user_id)
    names: set[str] = set()
    oauth_map: Mapping[str, Any] = {}
    oauth_failed = False
    try:
        oauth_map = oauth_client.get_departments_with_leaders() or {}
    except Exception as exc:
        oauth_failed = True
        logger.warning("load led departments failed user=%s: %s", uid, exc)
    for name, leaders in oauth_map.items():
        for leader in leaders or []:
            if not isinstance(leader, Mapping):
                continue
            leader_id = _text(leader.get("userId") or leader.get("user_id"))
            if uid and leader_id == uid:
                dept_name = _text(name)
                if dept_name:
                    names.add(dept_name)
    if not names and (oauth_failed or not oauth_map):
        profile = None
        try:
            from uuid import UUID

            profile = user_profile_repo.get_by_user_id(session, UUID(uid))
        except (TypeError, ValueError):
            profile = None
        if (
            profile is not None
            and getattr(profile, "is_active", True)
            and getattr(profile, "direct_manager_id", None) in (None, "")
        ):
            own_dept = _text(getattr(profile, "department", None))
            if own_dept:
                names.add(own_dept)
    ids: set[str] = set()
    for name in names:
        ids.update(department_mirror_repo.get_department_ids_by_name(session, name))
    return ids


def escalated_child_department_ids(session: Session, led: set[str]) -> set[str]:
    """没有负责人、推送时会上探一级的直接下级部门。"""
    if not led:
        return set()
    try:
        from app.models.department_mirror import DepartmentMirror
        from app.services.platform_notification_service import platform_notification_service

        rows = session.exec(
            select(
                DepartmentMirror.unique_id,
                DepartmentMirror.department_name,
            ).where(
                DepartmentMirror.is_active == True,  # noqa: E712
                DepartmentMirror.parent_id.in_(list(led)),
            )
        ).all()
    except Exception as exc:
        logger.warning("读取上探部门失败: %s", exc)
        return set()
    if not isinstance(rows, list):
        return set()
    extra: set[str] = set()
    for row in rows:
        if isinstance(row, Mapping):
            child_id = _text(row.get("unique_id"))
            name = _text(row.get("department_name"))
        elif hasattr(row, "_mapping"):
            mapped = row._mapping
            child_id = _text(mapped.get("unique_id"))
            name = _text(mapped.get("department_name"))
        elif isinstance(row, (tuple, list)):
            child_id = _text(row[0] if len(row) > 0 else None)
            name = _text(row[1] if len(row) > 1 else None)
        else:
            continue
        if not child_id or child_id in led or not name:
            continue
        try:
            recipients = platform_notification_service.resolve_department_report_recipients(session, name) or []
        except Exception as exc:
            logger.warning("判断下级部门负责人失败 dept=%s: %s", child_id, exc)
            continue
        if recipients:
            continue
        extra.add(child_id)
    return extra


def department_ids_in_scope(session: Session, user_id: Any) -> set[str]:
    """能看、能写的部门：自己负责的，加上上探到自己的下级部门。"""
    led = department_ids_led_by(session, user_id)
    return led | escalated_child_department_ids(session, led)


def leader_oauth_id(session: Session, user_id: Any) -> str:
    """登录用户对应的 oauth id。抽取行的 subject_id 用这个值。"""
    from app.repositories.user_profile import user_profile_repo

    uid = _text(user_id)
    if not uid:
        return ""
    profile = None
    try:
        from uuid import UUID

        profile = user_profile_repo.get_by_user_id(session, UUID(uid))
    except (TypeError, ValueError):
        profile = None
    if profile is None:
        try:
            profile = user_profile_repo.get_by_user_id(session, uid)
        except Exception:
            profile = None
    return _text(getattr(profile, "oauth_user_id", None)) if profile else ""


def empty_leader_highlights_payload(report_date: date, *, subject_id: str = "") -> dict[str, Any]:
    return {
        "report_date": report_date.isoformat(),
        "subject_id": subject_id,
        "items": {},
        "card_links": [],
    }


def highlights_for_leader(
    session: Session,
    user_id: Any,
    report_date: date,
) -> dict[str, Any]:
    """返回当前负责人自己的今日需介入和报告。subject_id 是其 oauth id。"""
    oauth_id = leader_oauth_id(session, user_id)
    if not oauth_id:
        return empty_leader_highlights_payload(report_date)
    rows = load_department_extract_rows(session, report_date, oauth_user_ids=[oauth_id]) or []
    names = load_display_names(session, rows) if rows else {"accounts": {}, "opportunities": {}, "people": {}}
    assembled = assemble_department_highlights(
        rows,
        report_date,
        "",
        names,
    )
    sections = list(assembled.get("sections") or [])
    sections.extend(load_leader_insight_sections(session, oauth_id, report_date))
    if not sections:
        return empty_leader_highlights_payload(report_date, subject_id=oauth_id)
    payload = department_highlights_payload({"sections": sections})
    payload["report_date"] = report_date.isoformat()
    payload["subject_id"] = oauth_id
    if payload["items"].get("leader_intervene"):
        try:
            from app.services.leader_intervention_actions import attach_item_interactions

            attach_item_interactions(session, [payload])
        except Exception as exc:
            logger.warning("拼今日需介入评论和任务失败: %s", exc)
    return payload


def _push_recipient(raw: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    open_id = _text(raw.get("open_id"))
    platform = _text(raw.get("platform"))
    user_id = _text(raw.get("user_id") or raw.get("userId"))
    if not open_id or not platform or not user_id:
        return None
    return {
        "open_id": open_id,
        "name": _text(raw.get("name")) or "Unknown",
        "type": "department_manager",
        "department": raw.get("department"),
        "receive_id_type": raw.get("receive_id_type") or "open_id",
        "platform": platform,
        "user_id": user_id,
        "userId": user_id,
    }



def _demo_cc_department_highlight(
    assembled: Mapping[str, Any],
    *,
    owner_name: str = "",
) -> None:
    """演示旁路：每张团队今日重点卡抄一次。"""
    from app.services.platform_notification_service import platform_notification_service
    from app.services.today_highlights_wecom import build_team_wecom_template_card

    day = assembled.get("report_date")
    title = f"{TEAM_CARD_TITLE}｜{day}"
    sections = render_card_sections(assembled, owner_name=owner_name)
    body = sections[0] if sections else ""
    extra = sections[1:]
    buttons = card_footer_buttons(assembled, owner_name=owner_name)
    feishu_card = platform_notification_service.build_feishu_markdown_card(
        body,
        title=title,
        extra_sections=extra or None,
        divide_extra_sections=bool(extra),
        footer_buttons=buttons or None,
    )
    platform_notification_service.mirror_demo_cc(
        source="department today highlights",
        feishu_card=feishu_card,
        wecom_card=build_team_wecom_template_card(assembled, owner_name=owner_name),
        markdown_text=render_dingtalk_markdown(
            assembled, title=title, owner_name=owner_name
        ),
        title=title,
    )


def deliver_department_highlight_card(
    db_session: Session,
    recipient: Mapping[str, Any],
    assembled: Mapping[str, Any],
) -> dict[str, Any]:
    """飞书 / Lark 发无模板卡。不走会抄送运维的批量发送，也不进群。"""
    from app.services.platform_notification_service import platform_notification_service

    day = assembled.get("report_date")
    title = f"{TEAM_CARD_TITLE}｜{day}"
    owner_name = _text(recipient.get("name"))
    sections = render_card_sections(assembled, owner_name=owner_name)
    body = sections[0] if sections else ""
    extra = sections[1:]
    buttons = card_footer_buttons(assembled, owner_name=owner_name)
    platform = _text(recipient.get("platform"))
    if platform in (PLATFORM_FEISHU, PLATFORM_LARK):
        card = platform_notification_service.build_feishu_markdown_card(
            body,
            title=title,
            extra_sections=extra or None,
            divide_extra_sections=bool(extra),
            footer_buttons=buttons or None,
        )
        tokens = platform_notification_service._get_platform_tokens([platform])
        if platform not in tokens:
            return {"success": False, "message": "Failed to get token"}
        success_count, failed = platform_notification_service._send_messages_to_platform(
            platform,
            [dict(recipient)],
            tokens,
            card,
        )
        return {
            "success": success_count > 0,
            "message": None if success_count else "send failed",
            "failed_recipients": failed,
        }

    if platform == PLATFORM_WECOM:
        from app.services.today_highlights_wecom import build_team_wecom_template_card

        card = build_team_wecom_template_card(assembled, owner_name=owner_name)
        tokens = platform_notification_service._get_platform_tokens([platform])
        if platform not in tokens:
            return {"success": False, "message": "wecom push is not configured"}
        chatid = _text(recipient.get("open_id"))
        if not chatid:
            return {"success": False, "message": "recipient has no oauth open_id"}
        try:
            platform_notification_service._send_message(
                chatid,
                tokens[platform],
                card,
                platform,
                receive_id_type=_text(recipient.get("receive_id_type")) or "open_id",
                msg_type="template_card",
            )
            return {"success": True, "message": None, "failed_recipients": []}
        except Exception as exc:
            return {
                "success": False,
                "message": str(exc),
                "failed_recipients": [
                    {
                        "open_id": chatid,
                        "name": recipient.get("name"),
                        "platform": platform,
                        "error": str(exc),
                    }
                ],
            }

    text = render_dingtalk_markdown(assembled, title=title, owner_name=owner_name)
    if platform == PLATFORM_DINGTALK:
        return platform_notification_service.send_platform_notification(
            db_session,
            recipient_user_id=_text(recipient.get("user_id")),
            content=text or title,
            content_type="markdown",
            title=title,
            delivery="card",
        )
    return {"success": False, "message": "unsupported platform"}


def _base_result(report_date: date) -> dict[str, Any]:
    return {
        "success": False,
        "skipped": False,
        "skip_reason": None,
        "scene": SCENE_DEPARTMENT_HIGHLIGHTS,
        "variant": VARIANT_TODAY_HIGHLIGHTS,
        "report_date": report_date.isoformat(),
        "recipients_count": 0,
        "success_count": 0,
        "failed_recipients": [],
        "items": [],
        "sent_oauth_user_ids": [],
    }


def _parent_department(chain: Sequence[tuple[str, str]] | Sequence[Sequence[str]]) -> Optional[tuple[str, str]]:
    """祖先链从自身到根。上一级是链上的第二项，只上探这一级。"""
    if len(chain) < 2:
        return None
    parent_id = _text(chain[1][0])
    parent_name = _text(chain[1][1])
    if not parent_id or not parent_name or parent_name == "未知部门":
        return None
    return parent_id, parent_name


def _pushable_recipients(raw_recipients: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [rec for rec in (_push_recipient(raw) for raw in raw_recipients) if rec]


def _skipped_department(department_id: str, reason: str) -> dict[str, Any]:
    return {
        "department_id": department_id,
        "sent": False,
        "skipped": True,
        "skip_reason": reason,
    }


def _aggregate_skip_reason(items: Iterable[Mapping[str, Any]], success_count: int) -> Optional[str]:
    if success_count:
        return None
    reasons = [_text(item.get("skip_reason")) for item in items if item.get("skip_reason")]
    unique = list(dict.fromkeys(reason for reason in reasons if reason))
    if len(unique) == 1:
        return unique[0]
    if unique:
        return "no_deliverable_recipients"
    return "empty_highlights"


def _visit_only_leader_buckets(
    db_session: Session,
    report_date: date,
    department_id: str = "",
    scene_run: Any = None,
) -> dict[str, dict[str, Any]]:
    """没有需介入抽取的负责人，仍按有负责人的部门准备卡片（拜访对照或报告入口）。

    传 scene_run 时每个负责人建一个按人的 run（流水线模式按生效受众判断），记在 bucket["run"]。
    """
    from app.repositories.department_mirror import department_mirror_repo
    from app.services.oauth_service import oauth_client
    from app.services.platform_notification_service import platform_notification_service

    allowed_name = ""
    if department_id:
        try:
            names = department_mirror_repo.get_department_names_by_ids(db_session, [department_id])
        except Exception:
            logger.exception("visit-only department name failed id=%s", department_id)
            return {}
        allowed_name = _text((names or {}).get(department_id))
        if not allowed_name:
            return {}
    try:
        oauth_map = oauth_client.get_departments_with_leaders() or {}
    except Exception:
        logger.exception("visit-only leader departments failed")
        return {}
    leaders: dict[str, dict[str, Any]] = {}
    for raw_name, raw_leaders in oauth_map.items():
        dept_name = _text(raw_name)
        if not dept_name or not raw_leaders:
            continue
        if allowed_name and dept_name != allowed_name:
            continue
        try:
            raw_recipients = platform_notification_service.resolve_department_report_recipients(
                db_session,
                dept_name,
            )
            dept_ids = list(department_mirror_repo.get_department_ids_by_name(db_session, dept_name) or [])
        except Exception:
            logger.exception("visit-only recipients failed department=%s", dept_name)
            continue
        recipients = _pushable_recipients(raw_recipients)
        if not recipients:
            continue
        runs: dict[str, Any] = {}
        if scene_run is None:
            kept = _leader_opt_out(db_session, recipients)
        else:
            kept = []
            for recipient in recipients:
                run = _leader_run(scene_run, recipient["user_id"])
                admitted, _reason = run.resolve(
                    recipient, legacy_opt_out=lambda items_: _leader_opt_out(db_session, items_)
                )
                if admitted is not None:
                    kept.append(admitted)
                    runs[recipient["user_id"]] = run
        if not kept:
            continue
        dept_id = department_id or (_text(dept_ids[0]) if dept_ids else "")
        placeholder = {
            "report_date": report_date.isoformat(),
            "department_id": dept_id,
            "department_name": dept_name,
            "sections": [],
            "has_content": False,
        }
        for recipient in kept:
            bucket = leaders.setdefault(
                recipient["user_id"],
                {"recipient": recipient, "cards": []},
            )
            if recipient["user_id"] in runs:
                bucket.setdefault("run", runs[recipient["user_id"]])
            bucket["cards"].append(placeholder)
    return leaders


def _leader_opt_out(db_session: Session, recipients: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按负责人一人一卡：退订只认本人，不分部门。"""
    return filter_opted_out_recipients(
        db_session,
        recipients,
        scene=SCENE_DEPARTMENT_HIGHLIGHTS,
        variant=VARIANT_TODAY_HIGHLIGHTS,
    )


def _leader_run(scene_run: Any, user_id: str):
    from app.services.notification_personal import PersonalRun
    from app.services.notification_registry import ROLE_DEPARTMENT_LEADER

    return PersonalRun.for_owner(scene_run, user_id, role=ROLE_DEPARTMENT_LEADER)


def handle_department_today_highlights(
    db_session: Session,
    *,
    report_date: Optional[date | str] = None,
    recipient_user_ids: Optional[Sequence[str]] = None,
) -> dict[str, Any]:
    """推送销售负责人今日重点。按负责人 oauth 一人一天一张卡，不进部门群。

    recipient_user_ids 是可选 OAuth id。不传则发给当天有卡片的全部负责人。
    """
    from app.services.notification_company import CompanyRun

    target = parse_report_date(report_date)
    result = _base_result(target)
    policy = load_report_push_policy()
    scene_run = CompanyRun.start(
        db_session, SCENE_DEPARTMENT_HIGHLIGHTS, VARIANT_TODAY_HIGHLIGHTS, target.isoformat()
    )
    if not scene_run.variant_enabled(
        policy.variant_enabled(SCENE_DEPARTMENT_HIGHLIGHTS, VARIANT_TODAY_HIGHLIGHTS)
    ):
        logger.info("department today highlights disabled")
        return {**result, "skipped": True, "skip_reason": "variant_disabled"}
    quota_ok, quota_msg = check_today_highlights_quota("department")
    if not quota_ok:
        logger.warning("department today highlights blocked by billing: %s", quota_msg)
        return {**result, "skipped": True, "skip_reason": "billing_blocked"}

    rows = load_department_extract_rows(
        db_session,
        target,
        oauth_user_ids=recipient_user_ids,
    )
    if rows is None:
        return {**result, "skipped": True, "skip_reason": "source_unavailable"}
    grouped = _group_by_subject(rows)
    wanted: Optional[set[str]] = None
    if recipient_user_ids is not None:
        wanted = {_text(item) for item in recipient_user_ids if _text(item)}
        grouped = {key: value for key, value in grouped.items() if key in wanted}

    from app.repositories.user_profile import user_profile_repo
    from app.services.sales_today_highlights import _recipient_from_profile

    names = load_display_names(db_session, rows)
    items: List[Dict[str, Any]] = []
    failed: List[Dict[str, Any]] = []
    success_count = 0
    recipients_count = 0
    sent_oauth_user_ids: list[str] = []
    leaders: dict[str, dict[str, Any]] = {}
    skipped_runs: dict[str, Any] = {}

    for subject_id, subject_rows in grouped.items():
        assembled = assemble_department_highlights(
            subject_rows,
            target,
            "",
            names,
        )
        if not assembled["has_content"]:
            items.append(_skipped_department(subject_id, "empty_highlights"))
            continue
        profile = user_profile_repo.get_by_oauth_user_id(db_session, subject_id)
        recipient = _recipient_from_profile(profile)
        if recipient is None:
            items.append(_skipped_department(subject_id, "no_open_id"))
            continue
        dept_name = _text(getattr(profile, "department", None))
        if dept_name:
            assembled = {**assembled, "department_name": dept_name}
        run = _leader_run(scene_run, recipient["user_id"])
        kept, reason = run.resolve(recipient, legacy_opt_out=lambda items_: _leader_opt_out(db_session, items_))
        if kept is None:
            skipped_runs[recipient["user_id"]] = run
            items.append(_skipped_department(subject_id, reason))
            continue
        leaders[recipient["user_id"]] = {
            "recipient": kept,
            "cards": [assembled],
            "oauth_user_id": subject_id,
            "run": run,
        }
    if wanted is None or wanted:
        for user_id, bucket in _visit_only_leader_buckets(db_session, target, "", scene_run).items():
            if wanted is not None:
                oauth_id = _text(bucket.get("oauth_user_id")) or leader_oauth_id(db_session, user_id)
                if oauth_id not in wanted:
                    continue
            leaders.setdefault(user_id, bucket)
    # 抽取路径被跳过、又没从拜访对照路径补回的负责人，记一条跳过
    for user_id, run in skipped_runs.items():
        if user_id not in leaders:
            run.finish([])

    for user_id, bucket in leaders.items():
        card = assemble_leader_highlights(bucket["cards"], target)
        department_names = [
            _text(item.get("department_name"))
            for item in bucket["cards"]
            if _text(item.get("department_name"))
        ]
        watch = load_leader_visit_watch(
            db_session,
            department_names,
            target,
            leader_user_id=user_id,
        )
        reports = load_leader_insight_reports(
            db_session,
            leader_oauth_id(db_session, user_id),
            target,
        )
        if not card.get("has_content") and not watch and not reports:
            items.append(
                {
                    "recipient_user_id": user_id,
                    "sent": False,
                    "skipped": True,
                    "skip_reason": "empty_highlights",
                }
            )
            continue
        oauth_id = _text(bucket.get("oauth_user_id")) or leader_oauth_id(db_session, user_id)
        if watch:
            card["visit_watch"] = watch
        if reports:
            card["report_entries"] = reports
        recipients_count += 1
        _demo_cc_department_highlight(
            card,
            owner_name=_text(bucket["recipient"].get("name")),
        )
        sent = deliver_department_highlight_card(db_session, bucket["recipient"], card)
        department_ids = list(card.get("department_ids") or [])
        item = {
            "recipient_user_id": user_id,
            "department_ids": department_ids,
            "sent": bool(sent.get("success")),
            "skipped": not sent.get("success"),
            "skip_reason": None if sent.get("success") else "send_failed",
        }
        run = bucket.get("run")
        if sent.get("success"):
            success_count += 1
            if oauth_id and oauth_id not in sent_oauth_user_ids:
                sent_oauth_user_ids.append(oauth_id)
            billed: list[str] = []
            try:
                report_today_highlights_usage(
                    "department",
                    report_date=target,
                    user_id=user_id,
                )
                billed.append(user_id)
            except Exception:
                logger.exception(
                    "department today highlights billing failed user_id=%s date=%s",
                    user_id,
                    target.isoformat(),
                )
            if run is not None:
                run.finish([bucket["recipient"]], billed_user_ids=billed)
        else:
            failed.extend(sent.get("failed_recipients") or [])
            if sent.get("message"):
                failed.append({"recipient_user_id": user_id, "message": sent["message"]})
            if run is not None:
                run.finish(
                    [bucket["recipient"]],
                    [{"user_id": user_id, "error": sent.get("message") or "send failed"}],
                )
        items.append(item)

    return {
        **result,
        "success": success_count > 0,
        "skipped": success_count == 0,
        "skip_reason": _aggregate_skip_reason(items, success_count),
        "recipients_count": recipients_count,
        "success_count": success_count,
        "failed_recipients": failed,
        "items": items,
        "sent_oauth_user_ids": sent_oauth_user_ids,
    }
