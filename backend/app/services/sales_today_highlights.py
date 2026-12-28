"""一线销售今日重点：只读 crm_skill_extract_items，组装轻量卡。

只消费 subject_type=USER、audience=sales。部门 / 公司今日重点不在这里。
入口标题用抽取行上的 card_links 快照，不另维护一份标题表。
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from datetime import date, timedelta
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from sqlmodel import Session, select

from app.core.config import settings
from app.models.crm_accounts import CRMAccount
from app.models.crm_opportunities import CRMOpportunity
from app.models.crm_skill_extract_items import CRMSkillExtractItem
from app.platforms.constants import (
    PLATFORM_DINGTALK,
    PLATFORM_FEISHU,
    PLATFORM_LARK,
    PLATFORM_WECOM,
)
from app.services.notification_delivery_preference import filter_opted_out_recipients
from app.services.notification_scene_catalog import (
    SCENE_SALES_DAILY,
    VARIANT_TODAY_HIGHLIGHTS,
)
from app.services.report_push_policy import load_report_push_policy
from app.services.today_highlights_billing import (
    check_today_highlights_quota,
    report_today_highlights_usage,
)
from app.services.today_highlights_format import CARD_LINK_SEPARATOR
from app.utils.date_utils import beijing_today_date, get_week_range_from_date
from app.utils.push_page_urls import (
    build_leader_meeting_review_list_url,
    build_sales_today_highlights_url,
    build_sales_weekly_plan_url,
    build_task_list_page_url,
    build_visit_list_page_url,
)

logger = logging.getLogger(__name__)

SUBJECT_USER = "USER"
AUDIENCE_SALES = "sales"
STATUS_SUPERSEDED = "SUPERSEDED"
ITEM_IMMEDIATE = "IMMEDIATE_ACTION"
ITEM_KEY_FINDING = "KEY_FINDING"
ITEM_RISK = "OPEN_RISK"
V2_SOURCES = frozenset({"todo", "proposal", "suggestion"})
FRIDAY = 4
WEEK_TASK_LINK_LABEL = "任务"
WEEK_FOLLOWUP_LINK_LABEL = "拜访"
WEEK_MEETING_LINK_LABEL = "例会"
WEEK_SECTION_TITLE = "本周执行情况"
NEXT_WEEK_PLAN_TITLE = "下周行动"
NEXT_WEEK_PLAN_LINK_LABEL = "下周计划"
TODAY_FOCUS_TITLE = "今日关注"
TODAY_FOCUS_LINK_LABEL = "查看今日其他重点"
NO_HIGHLIGHTS_TITLE = "暂无重点事项"
NO_HIGHLIGHTS_BODY = "今天暂无需要特别关注的事项，继续保持正常业务推进。"
INCOMPLETE_TASK_STATUSES = ("IN_PROGRESS", "PENDING")

# 区块顺序与类型是销售卡合同。标题只从 card_links 快照读取。
# 快照 title：immediate_today=立即处理，open_risks / key_findings=关键发现。
# 原 next_week_confirm（下周待确认）已下线，后续由周五「下周计划」页面替代。
# 关键发现的当前类型是 KEY_FINDING。旧行 OPEN_RISK 仍进同一区块。
# 新快照 key 是 key_findings。旧快照 key 仍是 open_risks，标题「商机风险」「建议关注」
# 和 key_findings 合成同一个 open_risks 区块，并按「关键发现」展示。
# 折进团队卡时小节标题固定为「我的立即处理」，和团队块区分。
SALES_CARD_TITLE = "我的今日重点"
EMBEDDED_PERSONAL_TITLE = "我的立即处理"
_WEEKDAY_LABELS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def sales_card_title(assembled: Mapping[str, Any]) -> str:
    """销售个人今日重点卡片标题：我的今日重点｜YYYY-MM-DD 周X。"""
    report_day = _report_day(assembled)
    if report_day is not None:
        weekday = _WEEKDAY_LABELS[report_day.weekday()]
        return f"{SALES_CARD_TITLE}｜{report_day.isoformat()} {weekday}"
    raw = _text(assembled.get("report_date"))
    return f"{SALES_CARD_TITLE}｜{raw}" if raw else SALES_CARD_TITLE
# 每个区块接受的 item_type。第一项是当前类型，后面是仍要读的旧类型。
SECTION_ORDER: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("immediate_today", (ITEM_IMMEDIATE,)),
    ("open_risks", (ITEM_KEY_FINDING, ITEM_RISK)),
)
SECTION_KEYS = {key: types[0] for key, types in SECTION_ORDER}
_ITEM_TYPE_SECTION = {
    item_type: key for key, types in SECTION_ORDER for item_type in types
}
_OPEN_RISKS_TYPES = frozenset(dict(SECTION_ORDER)["open_risks"])
# 抽取快照上的 card key → 今日重点区块。key_findings 与 open_risks 是同一块。
_CARD_KEY_SECTION = {
    "immediate_today": "immediate_today",
    "open_risks": "open_risks",
    "key_findings": "open_risks",
}
_SECTION_TITLE_RENAMES = {
    "open_risks": {
        "商机风险": "关键发现",
        "建议关注": "关键发现",
    }
}


def parse_report_date(value: Any) -> date:
    if value is None or str(value).strip() == "":
        return beijing_today_date()
    if isinstance(value, date):
        return value
    raw = str(value).strip()
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError("report_date must be YYYY-MM-DD") from exc


def is_friday(report_date: date) -> bool:
    return report_date.weekday() == FRIDAY


def _weekly_plan_entry_window(
    session: Session, report_date: date
) -> tuple[bool, bool, Optional[str]]:
    """返回 (是否开窗中, 是否开窗首日, 开窗周期 period_key)。

    周计划开启后，开窗至锁定期间即使没有今日重点也要推送个人卡片，保证填写入口可达；
    开窗后 24 小时内的推送算首日（全员推），之后只推未提交者。
    当天推送先补齐周期，避免首次部署漏推；补推历史日期只读，不补建历史周期。
    """
    if not getattr(settings, "SALES_WEEKLY_PLAN_ENABLED", False):
        return False, False, None
    try:
        from app.services.crm_weekly_plan_service import (
            as_utc,
            ensure_periods,
            get_open_period,
        )

        ref_now = _weekly_plan_ref_now(report_date)
        if _is_live_report_date(report_date):
            ensure_periods(session, ref_now)
        period = get_open_period(session, ref_now)
        if period is None:
            return False, False, None
        open_at = as_utc(period.open_at)
        is_first_day = bool(open_at and ref_now - open_at < timedelta(days=1))
        return True, is_first_day, _text(period.period_key) or None
    except Exception as exc:
        session.rollback()
        logger.warning("check weekly plan entry window failed: %s", exc)
        return False, False, None


def _weekly_plan_entry_open(session: Session, report_date: date) -> bool:
    return _weekly_plan_entry_window(session, report_date)[0]


def _weekly_plan_forces_card(
    block: Optional[Mapping[str, Any]], *, entry_open: bool, is_first_open_day: bool
) -> bool:
    """没有今日重点时是否仍推卡片：须带周计划入口；开窗首日全员推，其余开窗日只推未提交者。"""
    if not entry_open or not block:
        return False
    return is_first_open_day or _text(block.get("status")) != "submitted"


def _is_live_report_date(report_date: date) -> bool:
    """目标日期是否为北京时间今天（当天推送才允许补建周期 / 名单）。"""
    return beijing_today_date() == report_date


def _weekly_plan_ref_now(report_date: date):
    """按目标日期构造周计划参考 UTC 时间；当日走当前时刻，历史/指定日期走该日 12:00 +08。"""
    from datetime import datetime as _datetime, time as _time, timezone as _timezone
    from zoneinfo import ZoneInfo as _ZoneInfo

    tz = _ZoneInfo("Asia/Shanghai")
    now_utc = _datetime.now(_timezone.utc)
    if now_utc.astimezone(tz).date() == report_date:
        return now_utc
    return _datetime.combine(report_date, _time(12, 0), tzinfo=tz).astimezone(_timezone.utc)


def _append_weekly_plan_owner_subjects(
    session: Session,
    grouped: Dict[str, List[Any]],
    recipient_user_ids: Optional[Sequence[str]] = None,
    *,
    now: Optional[Any] = None,
    live: bool = True,
) -> Dict[str, List[Any]]:
    """把应填名单中尚无抽取行的人补进开窗期间的推送对象；live=False（补推历史日期）只读已有名单。"""
    try:
        from uuid import UUID

        from app.models.crm_weekly_plan import CRMWeeklyPlanOwner
        from app.repositories.user_profile import user_profile_repo
        from app.services.crm_weekly_plan_service import ensure_owners, get_open_period, utcnow

        ref_now = now or utcnow()
        period = get_open_period(session, ref_now)
        if period is None:
            return grouped
        if live:
            owners = ensure_owners(session, period, now=ref_now)
        else:
            owners = list(session.exec(
                select(CRMWeeklyPlanOwner).where(CRMWeeklyPlanOwner.period_id == period.id)
            ).all())
        wanted = None
        if recipient_user_ids is not None:
            wanted = {_text(item) for item in recipient_user_ids if _text(item)}
        for owner in owners:
            if owner.excluded:
                continue
            try:
                profile = user_profile_repo.get_by_user_id(session, UUID(str(owner.owner_id)))
            except (ValueError, TypeError):
                profile = None
            oauth_id = _text(getattr(profile, "oauth_user_id", None) if profile else None)
            if not oauth_id:
                continue
            if wanted is not None and oauth_id not in wanted:
                continue
            grouped.setdefault(oauth_id, [])
    except Exception as exc:
        session.rollback()
        logger.warning("append weekly plan owner subjects failed: %s", exc)
    return grouped


def shows_week_visits(report_date: date) -> bool:
    """每天（含周一）都展示本周拜访。"""
    return True


from app.services.today_highlights_base import (  # noqa: E402
    _aggregate_skip_reason,
    _card_link_specs,
    _deleted,
    _group_by_subject,
    _parse_json,
    _payload,
    _row_value,
    _section_exit_link,
    _subject_id,
    _text,
    load_account_and_opportunity_names,
)


def _bound_task_id(row: Any) -> str:
    """立即处理只对应一条已有任务。优先抽取正文里的任务编号。"""
    payload = _payload(row)
    direct = _text(payload.get("todo_id"))
    if direct:
        return direct
    raw = payload.get("todo_ids")
    if isinstance(raw, list):
        for value in raw:
            todo_id = _text(value)
            if todo_id:
                return todo_id
    return _text(_row_value(row, "adopted_todo_id"))


def _v2_source(row: Any) -> str:
    source = _text(_payload(row).get("source")).lower()
    return source if source in V2_SOURCES else ""


def _payload_todo_ids(row: Any) -> list[str]:
    payload = _payload(row)
    found: list[str] = []
    raw = payload.get("todo_ids")
    if isinstance(raw, list):
        for value in raw:
            todo_id = _text(value)
            if todo_id and todo_id not in found:
                found.append(todo_id)
    direct = _text(payload.get("todo_id"))
    if direct and direct not in found:
        found.append(direct)
    return found


def _todo_ids(row: Any) -> list[str]:
    found = _payload_todo_ids(row)
    adopted = _text(_row_value(row, "adopted_todo_id"))
    if adopted and adopted not in found:
        found.append(adopted)
    return found


def _related_todo_ids(row: Any, source: str) -> list[str]:
    """Only rebound or bind-matched tasks belong in related_todos."""
    adopted = _text(_row_value(row, "adopted_todo_id"))
    status = _text(_row_value(row, "status")).upper()
    if source == "todo":
        bound = bool(adopted) or status == "ADOPTED"
        if not bound:
            return []
        payload_ids = _payload_todo_ids(row)
        if adopted and adopted in payload_ids:
            return payload_ids
        if adopted:
            return [adopted]
        return payload_ids
    return [adopted] if adopted else []


def _include_row(row: Any, *, friday: bool) -> bool:
    if _deleted(row):
        return False
    if _text(_row_value(row, "status")).upper() == STATUS_SUPERSEDED:
        return False
    if _text(_row_value(row, "subject_type")).upper() != SUBJECT_USER:
        return False
    if _text(_row_value(row, "audience")).lower() != AUDIENCE_SALES:
        return False
    item_type = _text(_row_value(row, "item_type"))
    if item_type in _OPEN_RISKS_TYPES and not _keep_risk(_payload(row)):
        return False
    if item_type == ITEM_IMMEDIATE and not _v2_source(row) and not _bound_task_id(row):
        return False
    return item_type in _ITEM_TYPE_SECTION


def _keep_risk(payload: Mapping[str, Any]) -> bool:
    if payload.get("gap_only") is True or payload.get("not_formal_risk") is True:
        return False
    change = _text(payload.get("risk_change")).lower()
    return change != "unchanged"


def _snapshot_titles(rows: Sequence[Any]) -> dict[str, str]:
    """按区块取标题。同一块里 key_findings 优先于旧的 open_risks。"""
    found: dict[str, str] = {}
    for row in rows:
        for spec in _card_link_specs(row):
            raw_key = _text(spec.get("key"))
            title = _text(spec.get("title"))
            if raw_key in _CARD_KEY_SECTION and title and raw_key not in found:
                found[raw_key] = title
    titles: dict[str, str] = {}
    for section in SECTION_KEYS:
        renames = _SECTION_TITLE_RENAMES.get(section, {})
        raw = ""
        if section == "open_risks":
            raw = found.get("key_findings") or found.get("open_risks") or ""
        else:
            raw = found.get(section) or ""
        if raw:
            titles[section] = renames.get(raw, raw)
    return titles


def _serialize_item(row: Any, names: Mapping[str, Mapping[str, str]]) -> dict[str, Any]:
    payload = _payload(row)
    account_id = _text(_row_value(row, "account_id") or payload.get("account_id")) or None
    opportunity_id = _text(_row_value(row, "opportunity_id") or payload.get("opportunity_id")) or None
    account_name = (names.get("accounts") or {}).get(account_id or "") or None
    opportunity_name = (names.get("opportunities") or {}).get(opportunity_id or "") or None
    evidence = payload.get("evidence")
    data = {
        "unique_id": _text(_row_value(row, "unique_id")) or None,
        "item_type": _text(_row_value(row, "item_type")),
        "extract_key": _text(_row_value(row, "extract_key")) or None,
        "claim": _text(payload.get("claim")),
        "why": _text(payload.get("why")),
        "confidence": payload.get("confidence"),
        "evidence": evidence if isinstance(evidence, list) else [],
        "account_id": account_id,
        "account_name": account_name,
        "opportunity_id": opportunity_id,
        "opportunity_name": opportunity_name,
        "why_today": _text(payload.get("why_today")) or None,
        "delay_impact": _text(payload.get("delay_impact")) or None,
        "done_when": _text(payload.get("done_when")) or None,
        "source": _text(payload.get("source")) or None,
        "source_label": _text(payload.get("source_label")) or None,
        "todo_ids": _todo_ids(row) or None,
        "proposal_id": _text(payload.get("proposal_id")) or None,
        "proposal_source": _text(payload.get("proposal_source")) or None,
        "why_now": _text(payload.get("why_now")) or None,
        "what_happened": _text(payload.get("what_happened")) or None,
        "risk_status": _text(payload.get("risk_status")).lower() or None,
        "risk_change": _text(payload.get("risk_change")).lower() or None,
        "confirm_prompt": _text(payload.get("confirm_prompt")) or None,
        "coverage": _text(payload.get("coverage")).lower() or None,
        "next_week_when": _text(payload.get("next_week_when")) or None,
    }
    from app.services.leader_intervention_actions import interaction_fields

    data.update(interaction_fields(row))
    data.pop("unresolved_proposal_id", None)
    titles = names.get("todos") or {}
    source = _v2_source(row)
    todo_ids = _todo_ids(row)
    bound = bool(
        _text(_row_value(row, "adopted_todo_id"))
        or (source == "todo" and todo_ids and _text(_row_value(row, "status")).upper() == "ADOPTED")
    )
    if data["item_type"] == ITEM_IMMEDIATE and not source:
        # 历史立即处理仍只暴露绑定任务，对外不返回决定状态。
        task_id = _bound_task_id(row)
        data["status"] = None
        data["adopted_todo_id"] = task_id or None
        data["related_todos"] = [
            {
                "unique_id": task_id,
                "title": _text(titles.get(task_id)) or None,
            }
        ] if task_id else []
        data.pop("proposal_id", None)
        return data
    related = []
    for todo_id in _related_todo_ids(row, source):
        related.append(
            {
                "unique_id": todo_id,
                "title": _text(titles.get(todo_id)) or None,
            }
        )
    data["related_todos"] = related
    if source == "todo" and bound:
        data["status"] = None
    elif source in {"proposal", "suggestion"} and (
        _text(_row_value(row, "status")).upper() == "ADOPTED"
        or _text(_row_value(row, "adopted_todo_id"))
        or _text(payload.get("proposal_status")).upper() == "ACCEPTED"
    ):
        data["status"] = None
    if source == "suggestion":
        data["proposal_id"] = None
        data["proposal_source"] = None
    data.pop("unresolved_proposal_id", None)
    return data


def _sort_key(item: Mapping[str, Any]) -> tuple:
    resolved = 1 if item.get("risk_change") == "resolved" else 0
    try:
        confidence = float(item.get("confidence") or 0)
    except (TypeError, ValueError):
        confidence = 0.0
    return (resolved, -confidence)


def _stamp_key(row: Any) -> tuple[str, str]:
    stamp = _row_value(row, "updated_at") or _row_value(row, "created_at")
    if hasattr(stamp, "isoformat"):
        stamp = stamp.isoformat()
    return (_text(stamp), _text(_row_value(row, "unique_id")))


def _prefer_extract(group: Sequence[Any]) -> Any:
    """同一抽取键只留最新一行。赞踩和采纳留在写出它们的那一行。"""
    return sorted(group, key=_stamp_key)[-1]


def _collapse_extracts(rows: Sequence[Any]) -> list[Any]:
    """同一类型、同一抽取键只留最新一行。"""
    grouped: dict[str, list[Any]] = {}
    for row in rows or []:
        item_type = _text(_row_value(row, "item_type"))
        key = _text(_row_value(row, "extract_key")) or _text(_row_value(row, "unique_id"))
        grouped.setdefault(f"{item_type}|{key}", []).append(row)
    return [_prefer_extract(group) for group in grouped.values()]


def assemble_sales_highlights(
    rows: Sequence[Any],
    report_date: date,
    names: Optional[Mapping[str, Mapping[str, str]]] = None,
) -> dict[str, Any]:
    """按业务日组装销售今日重点。下周待确认已下线；unchanged 风险不进。"""
    friday = is_friday(report_date)
    kept = _collapse_extracts([row for row in rows or [] if _include_row(row, friday=friday)])
    titles = _snapshot_titles(kept)
    name_map = names or {"accounts": {}, "opportunities": {}}
    day = report_date.isoformat()
    by_section: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in kept:
        section_key = _ITEM_TYPE_SECTION.get(_text(_row_value(row, "item_type")))
        if section_key:
            by_section[section_key].append(_serialize_item(row, name_map))

    sections: list[dict[str, Any]] = []
    for key, accepted in SECTION_ORDER:
        items = by_section.get(key) or []
        if not items:
            continue
        items.sort(key=_sort_key)
        title = titles.get(key) or key
        present = [
            item_type
            for item_type in accepted
            if any(item.get("item_type") == item_type for item in items)
        ]
        sections.append(
            {
                "key": key,
                "title": title,
                "item_type": present[0] if len(present) == 1 else accepted[0],
                "item_types": present,
                "items": items,
                "url": build_sales_today_highlights_url(day, key),
            }
        )
    return {
        "report_date": day,
        "is_friday": friday,
        "sections": sections,
        "has_content": bool(sections),
    }


def highlights_payload(assembled: Mapping[str, Any], *, subject_id: str) -> dict[str, Any]:
    items: dict[str, list[dict[str, Any]]] = {}
    links: list[dict[str, Any]] = []
    for section in assembled.get("sections") or []:
        key = section["key"]
        full_items = list(section.get("items") or [])
        items[key] = full_items
        url = _text(section.get("url"))
        links.append(
            {
                "key": key,
                "title": section.get("title") or key,
                "count": len(full_items),
                "url": url or None,
                "item_types": list(section.get("item_types") or [section.get("item_type")]),
            }
        )
    return {
        "report_date": assembled.get("report_date"),
        "subject_id": subject_id,
        "items": items,
        "card_links": links,
    }


def empty_highlights_payload(report_date: date) -> dict[str, Any]:
    return {
        "report_date": report_date.isoformat(),
        "subject_id": "",
        "items": {},
        "card_links": [],
    }


def _section_by_key(assembled: Mapping[str, Any], key: str) -> Optional[Mapping[str, Any]]:
    for section in assembled.get("sections") or []:
        if section.get("key") == key:
            return section
    return None


def _sales_section_exit_link(section: Mapping[str, Any]) -> str:
    """销售立即处理正文下唯一出口：1 条写「查看详情」，多于 1 条写「还有 X 条立即处理」。"""
    total = len(list(section.get("items") or []))
    url = _text(section.get("url"))
    if total <= 0 or not url:
        return ""
    extra = total - 1
    label = "查看详情" if extra <= 0 else f"还有 {extra} 条立即处理"
    return f"[{label}]({url})"


def _primary_card_section(assembled: Mapping[str, Any]) -> tuple[str, Optional[Mapping[str, Any]]]:
    """主卡三态路由：immediate（有立即处理）→ focus（无立即处理有其他事项）→ empty（暂无重点事项）。"""
    if not assembled:
        return ("empty", None)
    immediate = _section_by_key(assembled, "immediate_today")
    if immediate and list(immediate.get("items") or []):
        return ("immediate", immediate)
    open_risks = _section_by_key(assembled, "open_risks")
    if open_risks and list(open_risks.get("items") or []):
        return ("focus", open_risks)
    for candidate in assembled.get("sections") or []:
        if candidate.get("key") != "immediate_today" and list(candidate.get("items") or []):
            return ("focus", candidate)
    return ("empty", None)


def _immediate_heading(section: Mapping[str, Any]) -> str:
    title = _text(section.get("title"))
    key = _text(section.get("key"))
    if not title or title == key:
        return ""
    return title


def _focus_item_head_and_why(section_key: str, item: Mapping[str, Any]) -> tuple[str, str]:
    if section_key == "open_risks":
        claim = _text(item.get("claim"))
        head = f"已闭环：{claim}" if item.get("risk_change") == "resolved" else claim
    else:
        head = _text(item.get("confirm_prompt")) or _text(item.get("claim"))
    why = _text(item.get("why"))
    return (head, why)


def _focus_item_lines(section_key: str, item: Mapping[str, Any]) -> list[str]:
    head, why = _focus_item_head_and_why(section_key, item)
    lines: list[str] = []
    if head:
        lines.append(head)
    if why:
        lines.append(f"> {why}")
    return lines


def render_card_markdown(assembled: Mapping[str, Any]) -> str:
    """主卡三态：立即处理（最高优 1 条）→ 今日关注（最高优 1 条）→ 暂无重点事项。"""
    state, section = _primary_card_section(assembled)
    if state == "empty" or section is None:
        return f"**{NO_HIGHLIGHTS_TITLE}**\n{NO_HIGHLIGHTS_BODY}"
    items = list(section.get("items") or [])
    key = _text(section.get("key"))
    lines: list[str] = []
    if state == "immediate":
        heading = _immediate_heading(section)
        if heading:
            lines.append(f"**{heading}**")
        lines.append(_card_line(key, items[0], None))
        more = _sales_section_exit_link(section)
    else:
        lines.append(f"**{TODAY_FOCUS_TITLE}**")
        lines.extend(_focus_item_lines(key, items[0]))
        url = _text(section.get("url"))
        more = f"[{TODAY_FOCUS_LINK_LABEL}]({url})" if url else ""
    if more:
        # 引用会把下一行吞进去。出口蓝链先空一行，才能离开引用。
        lines.extend(["", more])
    return "\n".join(lines)


def _next_week_plan_period_key(assembled: Mapping[str, Any], report_day: date) -> str:
    key = _text(assembled.get("weekly_plan_period_key"))
    if key:
        return key
    block = assembled.get("weekly_plan_block")
    if isinstance(block, Mapping):
        key = _text(block.get("period_key"))
        if key:
            return key
    iso = report_day.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def next_week_plan_link(assembled: Mapping[str, Any]) -> Optional[tuple[str, str]]:
    """下周计划入口；链到 /v2/weekly-plan/{period_key}。

    实际推送链路会写入 weekly_plan_entry_open：仅当周计划开启（SALES_WEEKLY_PLAN_ENABLED=true）
    且处于开窗期（weekly_plan_entry_open=True）时展示，无需再开 SALES_HIGHLIGHTS_NEXT_WEEK_PLAN_ENABLED；
    周计划关闭或非开窗日（weekly_plan_entry_open=False）不展示，避免推送点进 404 的入口。
    仅在未传入 weekly_plan_entry_open 的直接渲染场景，兼容按 SALES_HIGHLIGHTS_NEXT_WEEK_PLAN_ENABLED 与周五判断。
    """
    report_day = _report_day(assembled)
    if report_day is None:
        return None
    entry_open = assembled.get("weekly_plan_entry_open")
    weekly_plan_enabled = bool(getattr(settings, "SALES_WEEKLY_PLAN_ENABLED", False))
    next_week_enabled = bool(getattr(settings, "SALES_HIGHLIGHTS_NEXT_WEEK_PLAN_ENABLED", False))
    if entry_open is True:
        if not (weekly_plan_enabled or next_week_enabled):
            return None
    elif entry_open is False:
        return None
    else:
        if not next_week_enabled or not is_friday(report_day):
            return None
    url = build_sales_weekly_plan_url(_next_week_plan_period_key(assembled, report_day))
    if not url:
        return None
    return (NEXT_WEEK_PLAN_LINK_LABEL, url)


def week_task_summary_link(owner_name: str, report_date: date) -> Optional[tuple[str, str]]:
    """本周任务：本人、预计完成日在本周一到本周日、状态未完成。已逾期的也在其中。"""
    name = _text(owner_name)
    if not name or name == "Unknown":
        return None
    week_start, week_end = get_week_range_from_date(report_date)
    url = build_task_list_page_url(
        owner_name=name,
        due_date__gte=week_start.isoformat(),
        due_date__lte=week_end.isoformat(),
        status__in=list(INCOMPLETE_TASK_STATUSES),
    )
    if not url:
        return None
    return (WEEK_TASK_LINK_LABEL, url)


def week_followup_link(owner_name: str, report_date: date) -> Optional[tuple[str, str]]:
    """本周拜访：每天（含周一）都放，打开已录入的拜访列表，筛本人、日期在本周一到本周日。"""
    name = _text(owner_name)
    if not name or name == "Unknown":
        return None
    week_start, week_end = get_week_range_from_date(report_date)
    url = build_visit_list_page_url(
        start_date=week_start.isoformat(),
        end_date=week_end.isoformat(),
        recorder=name,
    )
    if not url:
        return None
    return (WEEK_FOLLOWUP_LINK_LABEL, url)


def week_meeting_link(report_date: date) -> Optional[tuple[str, str]]:
    """本周例会：每天（含周一）都放，打开例会复盘列表，筛本周一到本周日。"""
    week_start, week_end = get_week_range_from_date(report_date)
    url = build_leader_meeting_review_list_url(
        week_start.isoformat(),
        week_end.isoformat(),
    )
    if not url:
        return None
    return (WEEK_MEETING_LINK_LABEL, url)


def card_blue_links(assembled: Mapping[str, Any]) -> list[tuple[str, str]]:
    """卡片不再展示关键发现与下周待确认蓝链。保留空列表返回以兼容调用方。"""
    return []


def card_action_buttons(
    assembled: Mapping[str, Any],
    *,
    owner_name: str = "",
) -> list[tuple[str, str]]:
    """底栏本周执行情况：每天（含周一）统一展示本周任务、本周拜访、本周例会。"""
    report_day = _report_day(assembled)
    if report_day is None:
        return []
    buttons: list[tuple[str, str]] = []
    task_link = week_task_summary_link(owner_name, report_day)
    if task_link:
        buttons.append(task_link)
    followup_link = week_followup_link(owner_name, report_day)
    if followup_link:
        buttons.append(followup_link)
    meeting_link = week_meeting_link(report_day)
    if meeting_link:
        buttons.append(meeting_link)
    return buttons


def render_card_links(assembled: Mapping[str, Any]) -> str:
    return CARD_LINK_SEPARATOR.join(f"[{label}]({url})" for label, url in card_blue_links(assembled))


def render_embedded_personal_markdown(assembled: Mapping[str, Any]) -> str:
    """团队卡上的个人区块。只展示立即处理，不含本周按钮，出口仍进一线今日重点页。"""
    if not assembled or not assembled.get("has_content"):
        return ""
    lines = [f"**{EMBEDDED_PERSONAL_TITLE}**"]
    section = _section_by_key(assembled, "immediate_today")
    items = list((section or {}).get("items") or [])
    if section and items:
        lines.append(_card_line("immediate_today", items[0], None))
        more = _sales_section_exit_link(section)
        if more:
            lines.extend(["", more])
    links = render_card_links(assembled)
    if links:
        lines.append(links)
    if len(lines) == 1:
        return ""
    return "\n".join(lines)


def render_embedded_personal_dingtalk(assembled: Mapping[str, Any]) -> str:
    """钉钉团队卡上的个人区块。二级标题，只展示立即处理，不含本周按钮。"""
    if not assembled or not assembled.get("has_content"):
        return ""
    lines = [f"## {EMBEDDED_PERSONAL_TITLE}"]
    section = _section_by_key(assembled, "immediate_today")
    items = list((section or {}).get("items") or [])
    if section and items:
        lines.extend(_dingtalk_item_lines("immediate_today", items[0]))
        exit_link = _sales_section_exit_link(section)
        if exit_link:
            lines.append(exit_link)
    links = render_card_links(assembled)
    if links:
        lines.append(links)
    if len(lines) == 1:
        return ""
    return "\n".join(lines)


def render_action_buttons(buttons: Sequence[tuple[str, str]]) -> str:
    return CARD_LINK_SEPARATOR.join(f"[{label}]({url})" for label, url in buttons)


def render_dingtalk_markdown(
    assembled: Mapping[str, Any],
    *,
    title: str,
    owner_name: str = "",
) -> str:
    """钉钉 sampleMarkdown。标题、主卡三态（立即处理/今日关注/暂无重点事项）、周五下周行动、本周执行用分割线隔开。"""
    matter: list[str] = []
    state, section = _primary_card_section(assembled)
    if state == "immediate" and section is not None:
        items = list(section.get("items") or [])
        heading = _immediate_heading(section)
        key = _text(section.get("key"))
        if heading:
            matter.append(f"## {heading}")
        matter.extend(_dingtalk_item_lines(key, items[0]))
        exit_link = _sales_section_exit_link(section)
        if exit_link:
            matter.append(exit_link)
    elif state == "focus" and section is not None:
        items = list(section.get("items") or [])
        key = _text(section.get("key"))
        matter.append(f"## {TODAY_FOCUS_TITLE}")
        matter.extend(_focus_item_lines(key, items[0]))
        url = _text(section.get("url"))
        if url:
            matter.append(f"[{TODAY_FOCUS_LINK_LABEL}]({url})")
    else:
        matter.append(f"## {NO_HIGHLIGHTS_TITLE}")
        matter.append(NO_HIGHLIGHTS_BODY)

    next_week_zone: list[str] = []
    plan = next_week_plan_link(assembled)
    if plan:
        plan_label, plan_url = plan
        next_week_zone.append(f"## {NEXT_WEEK_PLAN_TITLE}")
        next_week_zone.append(f"[{plan_label}]({plan_url})")

    current: list[str] = []
    week_links = render_action_buttons(card_action_buttons(assembled, owner_name=owner_name))
    if week_links:
        current.append(f"**{WEEK_SECTION_TITLE}**")
        current.append(week_links)

    zones = [
        "\n".join(matter),
        "\n".join(next_week_zone),
        "\n".join(current),
    ]
    parts = [f"# {title}", "---"]
    body = "\n\n---\n\n".join(zone for zone in zones if zone.strip())
    if body:
        parts.append(body)
    return "\n\n".join(parts)


def _dingtalk_item_lines(section_key: str, item: Mapping[str, Any]) -> list[str]:
    if section_key == "immediate_today":
        lines: list[str] = []
        head = _text(item.get("claim"))
        extra = _text(item.get("why_today"))
        if head:
            lines.append(head)
        if extra:
            lines.append(f"> {extra}")
        return lines
    context = " · ".join(
        part
        for part in (_text(item.get("account_name")), _text(item.get("opportunity_name")))
        if part
    )
    if section_key == "open_risks":
        claim = _text(item.get("claim"))
        head = f"已闭环：{claim}" if item.get("risk_change") == "resolved" else claim
        extra = ""
    else:
        head = _text(item.get("confirm_prompt")) or _text(item.get("claim"))
        extra = ""
    lines = []
    if head:
        lines.append(head)
    if extra:
        lines.append(f"> {extra}")
    if context:
        lines.append(f"*{context}*")
    return lines


def _report_day(assembled: Mapping[str, Any]) -> Optional[date]:
    raw = assembled.get("report_date")
    if isinstance(raw, date):
        return raw
    text = _text(raw)
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _card_line(section_key: str, item: Mapping[str, Any], index: Optional[int]) -> str:
    if section_key == "immediate_today":
        head = _text(item.get("claim"))
        extra = _text(item.get("why_today"))
        lines = [head if index is None else f"{index}. {head}"] if head else []
        if extra:
            lines.append(f"> {extra}")
        return "\n".join(lines)
    context = " · ".join(
        part
        for part in (_text(item.get("account_name")), _text(item.get("opportunity_name")))
        if part
    )
    if section_key == "open_risks":
        claim = _text(item.get("claim"))
        head = f"已闭环：{claim}" if item.get("risk_change") == "resolved" else claim
        extra = ""
    else:
        head = _text(item.get("confirm_prompt")) or _text(item.get("claim"))
        extra = ""
    parts = [head if index is None else f"{index}. {head}"]
    if context:
        parts.append(f"   {context}")
    if extra:
        parts.append(f"   {extra}")
    return "\n".join(parts)


def load_sales_extract_rows(
    session: Session,
    report_date: date,
    oauth_user_ids: Optional[Sequence[str]] = None,
) -> Optional[list[Any]]:
    """读取当天一线销售有效抽取。表不可用时返回 None。"""
    ids = [_text(item) for item in (oauth_user_ids or []) if _text(item)]
    try:
        statement = select(CRMSkillExtractItem).where(
            CRMSkillExtractItem.report_date == report_date,
            CRMSkillExtractItem.subject_type == SUBJECT_USER,
            CRMSkillExtractItem.audience == AUDIENCE_SALES,
            CRMSkillExtractItem.is_deleted == 0,
            CRMSkillExtractItem.status != STATUS_SUPERSEDED,
        )
        if oauth_user_ids is not None:
            if not ids:
                return []
            statement = statement.where(CRMSkillExtractItem.subject_id.in_(ids))
        rows = session.exec(statement).all()
        return list(rows)
    except Exception as exc:
        logger.warning("load sales today highlights failed date=%s: %s", report_date, exc)
        return None


def load_display_names(session: Session, rows: Sequence[Any]) -> dict[str, dict[str, str]]:
    account_ids = {
        _text(_row_value(row, "account_id") or _payload(row).get("account_id"))
        for row in rows
    }
    opportunity_ids = {
        _text(_row_value(row, "opportunity_id") or _payload(row).get("opportunity_id"))
        for row in rows
    }
    account_ids.discard("")
    opportunity_ids.discard("")
    todo_ids = []
    for row in rows:
        item_type = _text(_row_value(row, "item_type"))
        if item_type not in {ITEM_IMMEDIATE, ITEM_KEY_FINDING, ITEM_RISK}:
            continue
        for todo_id in _todo_ids(row) or [_bound_task_id(row)]:
            if todo_id and todo_id not in todo_ids:
                todo_ids.append(todo_id)
    accounts: dict[str, str] = {}
    opportunities: dict[str, str] = {}
    todos: dict[str, str] = {}
    try:
        accounts, opportunities = load_account_and_opportunity_names(
            session,
            account_ids=account_ids,
            opportunity_ids=opportunity_ids,
        )
        if todo_ids:
            from app.services.subject_interaction import load_task_summaries

            for todo_id, summary in load_task_summaries(session, todo_ids).items():
                title = _text(summary.get("title"))
                if title:
                    todos[todo_id] = title
    except Exception as exc:
        logger.warning("load highlight display names failed: %s", exc)
    return {"accounts": accounts, "opportunities": opportunities, "todos": todos}


def highlights_for_viewer(
    session: Session,
    viewer_oauth_user_id: Optional[str],
    report_date: date,
) -> dict[str, Any]:
    """只查当前登录人自己的 oauth_user_id。"""
    oauth_id = _text(viewer_oauth_user_id)
    if not oauth_id:
        return empty_highlights_payload(report_date)

    def _with_weekly_block(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            from app.repositories.user_profile import user_profile_repo
            from app.services.crm_weekly_plan_card_service import safe_weekly_plan_card_block

            profile = user_profile_repo.get_by_oauth_user_id(session, oauth_id)
            if profile and getattr(profile, "user_id", None):
                block = safe_weekly_plan_card_block(
                    session, user_id=str(profile.user_id), now=_weekly_plan_ref_now(report_date)
                )
                if block:
                    payload["weekly_plan_block"] = block
        except Exception:
            pass
        return payload

    rows = load_sales_extract_rows(session, report_date, oauth_user_ids=[oauth_id])
    if not rows:
        payload = empty_highlights_payload(report_date)
        payload["subject_id"] = oauth_id
        return _with_weekly_block(payload)
    names = load_display_names(session, rows)
    assembled = assemble_sales_highlights(rows, report_date, names)
    return _with_weekly_block(highlights_payload(assembled, subject_id=oauth_id))


def _recipient_from_profile(profile: Any) -> Optional[dict[str, Any]]:
    from app.models.user_oauth_account import oauth_push_receive_id

    if profile is None or not getattr(profile, "is_active", True):
        return None
    user_id = getattr(profile, "user_id", None)
    if not user_id:
        return None
    account = getattr(profile, "oauth_user", None)
    open_id = oauth_push_receive_id(account)
    platform = _text(getattr(account, "provider", None))
    if not open_id or not platform:
        return None
    return {
        "open_id": open_id,
        "name": _text(getattr(profile, "name", None)) or "Unknown",
        "type": "sales",
        "department": getattr(profile, "department", None),
        "receive_id_type": "open_id",
        "platform": platform,
        "user_id": str(user_id),
        "userId": str(user_id),
    }


def _feishu_button_row(buttons: Sequence[tuple[str, str]]) -> Optional[dict[str, Any]]:
    columns: list[dict[str, Any]] = []
    for raw_label, raw_url in buttons:
        label = _text(raw_label)
        url = _text(raw_url)
        if not label or not url:
            continue
        columns.append(
            {
                "tag": "column",
                "width": "auto",
                "elements": [
                    {
                        "tag": "button",
                        "type": "default",
                        "size": "small",
                        "text": {"tag": "plain_text", "content": label},
                        "behaviors": [
                            {
                                "type": "open_url",
                                "default_url": url,
                                "pc_url": url,
                                "ios_url": url,
                                "android_url": url,
                            }
                        ],
                    }
                ],
            }
        )
    if not columns:
        return None
    return {
        "tag": "column_set",
        "flex_mode": "flow",
        "columns": columns,
    }


def _build_sales_feishu_card(
    assembled: Mapping[str, Any],
    *,
    owner_name: str = "",
) -> dict[str, Any]:
    """飞书 / Lark 销售个人今日重点卡：当日行动区（主区 + 周五加粗下周行动）与弱化底栏（本周执行情况）用单条分割线隔开。"""
    from app.services.platform_notification_service import platform_notification_service

    title = sales_card_title(assembled)
    body = render_card_markdown(assembled)
    card = platform_notification_service.build_feishu_markdown_card(body, title=title)
    elements = card["body"]["elements"]
    plan = next_week_plan_link(assembled)
    buttons = card_action_buttons(assembled, owner_name=owner_name)
    if plan:
        plan_row = _feishu_button_row([plan])
        if plan_row:
            elements.append(
                {
                    "tag": "markdown",
                    "content": f"**{NEXT_WEEK_PLAN_TITLE}**",
                }
            )
            elements.append(plan_row)
    if buttons:
        week_row = _feishu_button_row(buttons)
        if week_row:
            elements.append({"tag": "hr"})
            elements.append(
                {
                    "tag": "markdown",
                    "content": f"<font color='grey'>{WEEK_SECTION_TITLE}</font>",
                }
            )
            elements.append(week_row)
    return card


def _demo_cc_sales_highlight(
    assembled: Mapping[str, Any],
    *,
    owner_name: str = "",
) -> None:
    """演示旁路：每张销售今日重点卡抄一次。"""
    from app.services.platform_notification_service import platform_notification_service
    from app.services.today_highlights_wecom import build_sales_wecom_template_card

    title = sales_card_title(assembled)
    feishu_card = _build_sales_feishu_card(assembled, owner_name=owner_name)
    platform_notification_service.mirror_demo_cc(
        source="sales today highlights",
        feishu_card=feishu_card,
        wecom_card=build_sales_wecom_template_card(assembled, owner_name=owner_name),
        markdown_text=render_dingtalk_markdown(
            assembled, title=title, owner_name=owner_name
        ),
        title=title,
    )


def deliver_highlight_card(
    db_session: Session,
    recipient: Mapping[str, Any],
    assembled: Mapping[str, Any],
) -> dict[str, Any]:
    """飞书 / Lark：正文一条立即处理（或空态引导查看关键发现），周五加下周计划，底栏统一本周执行情况。"""
    from app.services.platform_notification_service import platform_notification_service

    title = sales_card_title(assembled)
    owner_name = _text(recipient.get("name"))
    platform = _text(recipient.get("platform"))
    if platform in (PLATFORM_FEISHU, PLATFORM_LARK):
        card = _build_sales_feishu_card(assembled, owner_name=owner_name)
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
        from app.services.today_highlights_wecom import build_sales_wecom_template_card

        card = build_sales_wecom_template_card(
            assembled,
            owner_name=owner_name,
        )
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

    text = render_dingtalk_markdown(
        assembled,
        title=title,
        owner_name=_text(recipient.get("name")),
    )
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
        "scene": SCENE_SALES_DAILY,
        "variant": VARIANT_TODAY_HIGHLIGHTS,
        "report_date": report_date.isoformat(),
        "recipients_count": 0,
        "success_count": 0,
        "failed_recipients": [],
        "items": [],
    }


def handle_sales_today_highlights(
    db_session: Session,
    *,
    report_date: Optional[date | str] = None,
    recipient_user_ids: Optional[Sequence[str]] = None,
) -> dict[str, Any]:
    """推送一线销售今日重点。变体关闭、空日、无 open_id、本人关掉都不发空卡。

    与团队今日重点各自推送；负责人若当天也有销售抽取，仍收「我的今日重点」。
    """
    from app.repositories.user_profile import user_profile_repo
    from app.services.notification_company import CompanyRun
    from app.services.notification_personal import PersonalRun
    from app.services.notification_registry import ROLE_SELF

    target = parse_report_date(report_date)
    result = _base_result(target)
    policy = load_report_push_policy()
    scene_run = CompanyRun.start(db_session, SCENE_SALES_DAILY, VARIANT_TODAY_HIGHLIGHTS, target.isoformat())
    if not scene_run.variant_enabled(policy.variant_enabled(SCENE_SALES_DAILY, VARIANT_TODAY_HIGHLIGHTS)):
        logger.info("sales today highlights disabled")
        return {**result, "skipped": True, "skip_reason": "variant_disabled"}
    quota_ok, quota_msg = check_today_highlights_quota("sales")
    if not quota_ok:
        logger.warning("sales today highlights blocked by billing: %s", quota_msg)
        return {**result, "skipped": True, "skip_reason": "billing_blocked"}

    rows = load_sales_extract_rows(
        db_session,
        target,
        oauth_user_ids=recipient_user_ids,
    )
    if rows is None:
        return {**result, "skipped": True, "skip_reason": "source_unavailable"}
    grouped = _group_by_subject(rows)
    if recipient_user_ids is not None:
        wanted = {_text(item) for item in recipient_user_ids if _text(item)}
        grouped = {key: value for key, value in grouped.items() if key in wanted}
    weekly_plan_entry_open, weekly_plan_first_day, weekly_plan_period_key = (
        _weekly_plan_entry_window(db_session, target)
    )
    weekly_ref_now = _weekly_plan_ref_now(target)
    if weekly_plan_entry_open:
        grouped = _append_weekly_plan_owner_subjects(
            db_session, grouped, recipient_user_ids, now=weekly_ref_now,
            live=_is_live_report_date(target),
        )
    if not grouped:
        return {**result, "skipped": True, "skip_reason": "empty_highlights"}

    names = load_display_names(db_session, rows)
    items: List[Dict[str, Any]] = []
    failed: List[Dict[str, Any]] = []
    success_count = 0
    recipients_count = 0

    for subject_id, subject_rows in grouped.items():
        assembled = assemble_sales_highlights(subject_rows, target, names)
        assembled["weekly_plan_entry_open"] = weekly_plan_entry_open
        if weekly_plan_period_key:
            assembled["weekly_plan_period_key"] = weekly_plan_period_key
        try:
            from app.services.crm_weekly_plan_card_service import safe_weekly_plan_card_block

            wp_profile = user_profile_repo.get_by_oauth_user_id(db_session, subject_id)
            if wp_profile and getattr(wp_profile, "user_id", None):
                wp_block = safe_weekly_plan_card_block(
                    db_session, user_id=str(wp_profile.user_id), now=weekly_ref_now
                )
                if wp_block:
                    assembled["weekly_plan_block"] = wp_block
        except Exception:
            pass
        item = {"subject_id": subject_id, "sent": False, "skipped": False, "skip_reason": None}
        if not assembled["has_content"] and not (
            next_week_plan_link(assembled)
            and _weekly_plan_forces_card(
                assembled.get("weekly_plan_block"),
                entry_open=weekly_plan_entry_open,
                is_first_open_day=weekly_plan_first_day,
            )
        ):
            item["skipped"] = True
            item["skip_reason"] = "empty_highlights"
            items.append(item)
            continue
        profile = user_profile_repo.get_by_oauth_user_id(db_session, subject_id)
        recipient = _recipient_from_profile(profile)
        if recipient is None:
            item["skipped"] = True
            item["skip_reason"] = "no_open_id"
            items.append(item)
            continue
        run = PersonalRun.for_owner(
            scene_run, recipient["user_id"], role=ROLE_SELF
        )
        kept, reason = run.resolve(
            recipient,
            legacy_opt_out=lambda items_: filter_opted_out_recipients(
                db_session,
                items_,
                scene=SCENE_SALES_DAILY,
                variant=VARIANT_TODAY_HIGHLIGHTS,
                department_ids=[""],
            ),
        )
        if kept is None:
            run.finish([])
            item["skipped"] = True
            item["skip_reason"] = reason
            items.append(item)
            continue
        recipients_count += 1
        _demo_cc_sales_highlight(assembled, owner_name=_text(kept.get("name")))
        sent = deliver_highlight_card(db_session, kept, assembled)
        billed: List[str] = []
        if sent.get("success"):
            success_count += 1
            item["sent"] = True
            try:
                report_today_highlights_usage(
                    "sales",
                    report_date=target,
                    user_id=recipient["user_id"],
                )
                billed.append(recipient["user_id"])
            except Exception:
                logger.exception(
                    "sales today highlights billing failed user_id=%s date=%s",
                    recipient["user_id"],
                    target.isoformat(),
                )
            run.finish([kept], billed_user_ids=billed)
        else:
            item["skipped"] = True
            item["skip_reason"] = "send_failed"
            failed.extend(sent.get("failed_recipients") or [])
            if sent.get("message"):
                failed.append({"recipient_user_id": recipient["user_id"], "message": sent["message"]})
            run.finish([kept], [{"user_id": recipient["user_id"], "error": sent.get("message") or "send failed"}])
        items.append(item)

    skip_reason = _aggregate_skip_reason(items, success_count)
    return {
        **result,
        "success": success_count > 0,
        "skipped": success_count == 0,
        "skip_reason": skip_reason,
        "recipients_count": recipients_count,
        "success_count": success_count,
        "failed_recipients": failed,
        "items": items,
    }
