"""CXO 今日重点：一张卡，展示公司人效和重点商机盘点。周一另加上周经营趋势。哪天发由调度配置决定。

收件人优先用 company_highlights.recipient_user_ids（本地 user_id）。
名单没配时，改走公司日报接收人（notification:daily_report_company:receive）。
洞察由 Aldebaran 写入 crm_entity_insight：entity_type=DEPARTMENT，
period_key 等于推送日（业务日），与其他今日重点相同。公司级 entity_id 为 __COMPANY__。
同一张卡发给全部接收人，不进群，不抄送。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Mapping, Optional, Sequence

from sqlalchemy import func, or_
from sqlmodel import Session, col, select

from app.models.crm_entity_insight import CRMEntityInsight
from app.models.crm_review import CRMReviewCxoReport
from app.platforms.constants import (
    PLATFORM_DINGTALK,
    PLATFORM_FEISHU,
    PLATFORM_LARK,
    PLATFORM_WECOM,
)
from app.policies.review_session_access import COMPANY_CXO_DEPARTMENT_ID
from app.services.today_highlights_format import (
    CARD_LINK_SEPARATOR,
    append_week_execution_footer,
)
from app.services.notification_delivery_preference import filter_opted_out_recipients
from app.services.notification_registry import PATH_CARD
from app.services.notification_scene_catalog import (
    SCENE_COMPANY_HIGHLIGHTS,
    VARIANT_TODAY_HIGHLIGHTS,
)
from app.services.report_push_policy import load_report_push_policy
from app.services.sales_today_highlights import INCOMPLETE_TASK_STATUSES, parse_report_date
from app.services.today_highlights_billing import (
    check_today_highlights_quota,
    report_today_highlights_usage,
)
from app.utils.date_utils import get_week_range_from_date
from app.utils.push_page_urls import (
    build_company_highlights_url,
    build_leader_meeting_review_list_url,
    build_review_session_report_url,
    build_task_list_page_url,
    build_week_visit_list_url,
)

logger = logging.getLogger(__name__)

ENTITY_DEPARTMENT = "DEPARTMENT"
COMPANY_SCOPE_NAME = "公司"
CXO_CARD_TITLE = "CXO今日重点"
INSIGHT_EFFICIENCY = "CXO_EFFICIENCY_INSIGHT"
INSIGHT_KEY_DEAL = "CXO_KEY_DEAL_REVIEW"
WEEK_SECTION_TITLE = "公司本周执行"
WEEK_TASK_LINK_LABEL = "任务"
WEEK_FOLLOWUP_LINK_LABEL = "拜访"
WEEK_MEETING_LINK_LABEL = "例会"
LAST_WEEK_TREND_KEY = "last_week_operating_trend"
LAST_WEEK_TREND_TITLE = "上周经营趋势"
DETAIL_LINK_LABEL = "查看详情"
COMPANY_REPORT_LEVEL = "company"
MONDAY = 0


@dataclass(frozen=True)
class CxoReportSlot:
    key: str
    title: str
    insight_type: str


# 卡片和页面顺序：公司人效，然后重点商机盘点。没有匹配洞察的槽位不出现。
CXO_REPORT_SLOTS: tuple[CxoReportSlot, ...] = (
    CxoReportSlot(
        key="cxo_efficiency_insight",
        title="公司人效",
        insight_type=INSIGHT_EFFICIENCY,
    ),
    CxoReportSlot(
        key="cxo_key_deal_review",
        title="重点商机盘点",
        insight_type=INSIGHT_KEY_DEAL,
    ),
)


def insight_period_key(report_date: date) -> str:
    """period_key 等于业务日，也就是推送日。"""
    return report_date.isoformat()


def last_sunday(report_date: date) -> date:
    """业务日之前最近的一个周日。周一取昨天，周日取再往前一周。"""
    return report_date - timedelta(days=report_date.weekday() + 1)


def previous_iso_week_period(report_date: date) -> str:
    """上个周日所在的 ISO 周，格式 YYYY-Www。"""
    iso = last_sunday(report_date).isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def load_last_week_company_cxo_report(
    session: Session,
    report_date: date,
) -> Optional[dict[str, Any]]:
    """周一读取上一 ISO 周的公司级 CXO 周报。没有报告或没有 session 时返回空。"""
    if report_date.weekday() != MONDAY:
        return None
    period = previous_iso_week_period(report_date)
    try:
        statement = (
            select(CRMReviewCxoReport)
            .where(CRMReviewCxoReport.report_level == COMPANY_REPORT_LEVEL)
            .where(CRMReviewCxoReport.period == period)
            .order_by(
                col(CRMReviewCxoReport.report_date).desc(),
                col(CRMReviewCxoReport.updated_at).desc(),
                col(CRMReviewCxoReport.id).desc(),
            )
        )
        row = session.exec(statement).first()
    except Exception:
        session.rollback()
        logger.exception("cxo last week operating trend load failed")
        return None
    if row is None:
        return None
    session_id = _text(getattr(row, "session_id", None))
    url = build_review_session_report_url(session_id)
    if not session_id or not url:
        return None
    return {
        "key": LAST_WEEK_TREND_KEY,
        "title": LAST_WEEK_TREND_TITLE,
        "summary": _text(getattr(row, "summary", None)) or None,
        "session_id": session_id,
        "period": period,
        "url": url,
    }


def _summary_line(item: Mapping[str, Any]) -> str:
    """卡片只放 summary。有部门名时写在前面，方便多条并排。"""
    summary = _text(item.get("summary"))
    if not summary:
        return ""
    name = _text(item.get("department_name"))
    if name:
        return f"{name}：{summary}"
    return summary


def _section_summary_lines(section: Mapping[str, Any]) -> list[str]:
    lines: list[str] = []
    for item in section.get("items") or []:
        if not isinstance(item, Mapping):
            continue
        line = _summary_line(item)
        if line:
            lines.append(line)
    return lines


def _card_sections(assembled: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [
        section
        for section in (assembled.get("sections") or [])
        if isinstance(section, Mapping)
    ]


def _last_week_trend(assembled: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    trend = assembled.get("last_week_trend")
    return trend if isinstance(trend, Mapping) else None


def _detail_link(url: str) -> str:
    target = _text(url)
    if not target:
        return ""
    return f"[{DETAIL_LINK_LABEL}]({target})"


def _trend_body(assembled: Mapping[str, Any], *, markdown: bool) -> str:
    trend = _last_week_trend(assembled)
    if trend is None:
        return ""
    title = _text(trend.get("title")) or LAST_WEEK_TREND_TITLE
    summary = _text(trend.get("summary"))
    heading = f"**{title}**" if markdown else title
    lines = [heading, summary]
    if markdown:
        lines.append(_detail_link(_text(trend.get("url"))))
    return "\n".join(line for line in lines if line)


def _section_bodies(assembled: Mapping[str, Any]) -> list[str]:
    """每个报告一块正文：加粗标题、摘要，末尾「查看详情」。周一上周经营趋势排第一。"""
    blocks: list[str] = []
    trend = _trend_body(assembled, markdown=True)
    if trend:
        blocks.append(trend)
    for section in _card_sections(assembled):
        title = _text(section.get("title"))
        lines: list[str] = []
        if title:
            lines.append(f"**{title}**")
        lines.extend(_section_summary_lines(section))
        link = _detail_link(_text(section.get("url")))
        if link:
            lines.append(link)
        block = "\n".join(line for line in lines if line)
        if block:
            blocks.append(block)
    return blocks


def render_card_link_line(assembled: Mapping[str, Any]) -> str:
    """报告入口已写进各块「查看详情」。保留空串，避免底栏再收一行同名蓝链。"""
    return ""


def render_card_markdown(assembled: Mapping[str, Any]) -> str:
    """飞书 / Lark 正文。每块摘要后跟「查看详情」。"""
    return "\n\n".join(_section_bodies(assembled))


def render_card_plain_text(
    assembled: Mapping[str, Any],
    *,
    include_titles: bool = True,
) -> str:
    """企微正文。标题下接 summary，链接留在 jump_list。

    企微跳转已经写出报告名时，正文不再重复这些标题。
    """
    blocks: list[str] = []
    trend = _last_week_trend(assembled)
    if trend is not None:
        summary = _text(trend.get("summary"))
        title = _text(trend.get("title")) or LAST_WEEK_TREND_TITLE
        if summary or include_titles:
            lines = [title, summary] if include_titles else ([summary] if summary else [])
            block = "\n".join(line for line in lines if line)
            if block:
                blocks.append(block)
    for section in _card_sections(assembled):
        summaries = _section_summary_lines(section)
        if not summaries:
            continue
        title = _text(section.get("title"))
        lines = [title, *summaries] if include_titles and title else list(summaries)
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _report_day(assembled: Mapping[str, Any]) -> Optional[date]:
    raw = _text(assembled.get("report_date"))
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def card_footer_buttons(assembled: Mapping[str, Any]) -> list[tuple[str, str]]:
    """底栏公司本周执行：每天（含周一）统一展示任务、拜访、例会。范围是公司，不按部门收窄。"""
    report_day = _report_day(assembled)
    if report_day is None:
        return []
    week_start, week_end = get_week_range_from_date(report_day)
    buttons: list[tuple[str, str]] = []
    task_url = build_task_list_page_url(
        due_date__gte=week_start.isoformat(),
        due_date__lte=week_end.isoformat(),
        status__in=list(INCOMPLETE_TASK_STATUSES),
    )
    if task_url:
        buttons.append((WEEK_TASK_LINK_LABEL, task_url))
    visit_url = build_week_visit_list_url(week_start.isoformat(), week_end.isoformat())
    if visit_url:
        buttons.append((WEEK_FOLLOWUP_LINK_LABEL, visit_url))
    meeting_url = build_leader_meeting_review_list_url(
        week_start.isoformat(),
        week_end.isoformat(),
    )
    if meeting_url:
        buttons.append((WEEK_MEETING_LINK_LABEL, meeting_url))
    return buttons


def render_week_execution_links(assembled: Mapping[str, Any]) -> str:
    return CARD_LINK_SEPARATOR.join(
        f"[{label}]({url})" for label, url in card_footer_buttons(assembled)
    )


def render_dingtalk_markdown(assembled: Mapping[str, Any], *, title: str) -> str:
    """标题、各报告块、公司本周执行之间用分割线隔开。每块末尾是「查看详情」。"""
    bodies = _section_bodies(assembled)
    week_links = render_week_execution_links(assembled)
    zones = [*bodies]
    if week_links:
        zones.append(f"**{WEEK_SECTION_TITLE}**\n{week_links}")
    parts = [f"# {title}", "---"]
    body = "\n\n---\n\n".join(zone for zone in zones if zone.strip())
    if body:
        parts.append(body)
    return "\n\n".join(parts)


def _feishu_highlight_card(assembled: Mapping[str, Any], *, title: str) -> dict[str, Any]:
    from app.services.platform_notification_service import platform_notification_service

    body = render_card_markdown(assembled)
    card = platform_notification_service.build_feishu_markdown_card(
        body or "--",
        title=title,
    )
    return append_week_execution_footer(card, WEEK_SECTION_TITLE, card_footer_buttons(assembled))


def pick_report_sections(
    rows: Sequence[Any],
    *,
    push_day: date,
    names: Mapping[str, str],
    slots: Sequence[CxoReportSlot] = CXO_REPORT_SLOTS,
) -> list[dict[str, Any]]:
    """每个槽位收集当天全部部门的最新一条。公司级排在部门前面。"""
    period_key = insight_period_key(push_day)
    day = push_day.isoformat()
    ordered = _newest_first(rows)
    sections: list[dict[str, Any]] = []
    for slot in slots:
        picked = _latest_by_entity(ordered, slot.insight_type, period_key)
        items = [
            _serialize_item(row, names)
            for row in _sorted_rows(picked, names)
            if _has_body(row)
        ]
        if not items:
            continue
        sections.append(
            {
                "key": slot.key,
                "title": slot.title,
                "item_type": slot.insight_type,
                "items": items,
                "url": build_company_highlights_url(day, slot.key),
            }
        )
    return sections


def report_entries_from_sections(sections: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    return [
        {"key": _text(section.get("key")), "label": _text(section.get("title")), "url": url}
        for section in sections
        if (url := _text(section.get("url"))) and _text(section.get("title"))
    ]


def highlights_payload(
    sections: Sequence[Mapping[str, Any]],
    *,
    report_date: date,
) -> dict[str, Any]:
    items: dict[str, list[dict[str, Any]]] = {}
    links: list[dict[str, Any]] = []
    for section in sections:
        full_items = [dict(item) for item in (section.get("items") or []) if isinstance(item, Mapping)]
        key = _text(section.get("key"))
        if not key or not full_items:
            continue
        items[key] = full_items
        url = _text(section.get("url"))
        links.append(
            {
                "key": key,
                "title": _text(section.get("title")) or key,
                "count": len(full_items),
                "url": url or None,
                "item_types": [_text(section.get("item_type")) or key],
            }
        )
    return {
        "report_date": report_date.isoformat(),
        "items": items,
        "card_links": links,
    }


def empty_highlights_payload(report_date: date) -> dict[str, Any]:
    return highlights_payload([], report_date=report_date)


def highlights_for_viewer(
    session: Session,
    user_id: Any,
    report_date: date,
) -> dict[str, Any]:
    """高管角色，或这次的推送接收人，才返回正文。其他人是空页。"""
    if not _viewer_can_read(session, user_id):
        return empty_highlights_payload(report_date)
    rows = load_cxo_insight_rows(session, report_date) or []
    names = load_department_names(session, rows)
    sections = pick_report_sections(rows, push_day=report_date, names=names)
    return highlights_payload(sections, report_date=report_date)


def load_cxo_insight_rows(session: Session, report_date: date) -> Optional[list[Any]]:
    """按推送日读取两个 CXO 洞察。查库失败返回 None。"""
    period_key = insight_period_key(report_date)
    types = [slot.insight_type for slot in CXO_REPORT_SLOTS]
    try:
        statement = (
            select(CRMEntityInsight)
            .where(CRMEntityInsight.entity_type == ENTITY_DEPARTMENT)
            .where(CRMEntityInsight.insight_type.in_(types))
            .where(CRMEntityInsight.period_key == period_key)
            .where(CRMEntityInsight.is_deleted == 0)
            .where(
                or_(
                    CRMEntityInsight.expires_at.is_(None),
                    CRMEntityInsight.expires_at > func.utc_timestamp(),
                )
            )
            .order_by(col(CRMEntityInsight.generated_at).desc(), col(CRMEntityInsight.id).desc())
        )
        return list(session.exec(statement).all())
    except Exception:
        logger.exception("cxo today highlights insight load failed")
        return None


def load_department_names(session: Session, rows: Sequence[Any]) -> dict[str, str]:
    ids = [
        entity_id
        for row in rows
        if (entity_id := _text(_row_value(row, "entity_id")))
        and entity_id != COMPANY_CXO_DEPARTMENT_ID
    ]
    if not ids:
        return {}
    try:
        from app.repositories.department_mirror import department_mirror_repo

        found = department_mirror_repo.get_department_names_by_ids(session, ids) or {}
    except Exception:
        logger.exception("cxo today highlights department names failed")
        return {}
    return {_text(key): _text(value) for key, value in found.items() if _text(key) and _text(value)}



def _ops_cc_company_today_highlights(assembled: Mapping[str, Any]) -> None:
    """运维旁路：CXO 今日重点整次推送只抄一次（与个人发卡解耦）。"""
    from app.platforms.constants import PLATFORM_DINGTALK, PLATFORM_FEISHU, PLATFORM_WECOM
    from app.services.notification_scene_catalog import (
        SCENE_COMPANY_HIGHLIGHTS,
        VARIANT_TODAY_HIGHLIGHTS,
    )
    from app.services.platform_notification_service import (
        _parse_ops_cc_provider,
        ops_cc_scene_allowed,
        platform_notification_service,
    )

    if not ops_cc_scene_allowed(SCENE_COMPANY_HIGHLIGHTS, VARIANT_TODAY_HIGHLIGHTS):
        return

    target_platform, cc_state = _parse_ops_cc_provider()
    if cc_state != "ok" or not target_platform:
        return

    day = assembled.get("report_date")
    title = f"{CXO_CARD_TITLE}｜{day}"
    try:
        if target_platform == PLATFORM_FEISHU:
            card = _feishu_highlight_card(assembled, title=title)
            platform_notification_service._ops_cc_platform_card(
                card,
                scene=SCENE_COMPANY_HIGHLIGHTS,
                variant=VARIANT_TODAY_HIGHLIGHTS,
            )
            return
        if target_platform == PLATFORM_DINGTALK:
            card = _feishu_highlight_card(assembled, title=title)
            text_md = render_dingtalk_markdown(assembled, title=title)
            platform_notification_service._ops_cc_platform_card(
                card,
                scene=SCENE_COMPANY_HIGHLIGHTS,
                variant=VARIANT_TODAY_HIGHLIGHTS,
                dingtalk_text=text_md,
            )
            return
        if target_platform == PLATFORM_WECOM:
            from app.services.today_highlights_wecom import build_cxo_wecom_template_card

            card = build_cxo_wecom_template_card(assembled)
            platform_notification_service._ops_cc_platform_card(
                card,
                scene=SCENE_COMPANY_HIGHLIGHTS,
                variant=VARIANT_TODAY_HIGHLIGHTS,
            )
            return
        logger.warning(
            "Ops CC CXO highlights unsupported platform=%s, skip",
            target_platform,
        )
    except Exception as exc:
        logger.warning(
            "Ops CC CXO highlights failed scene=%s: %s",
            SCENE_COMPANY_HIGHLIGHTS,
            exc,
            exc_info=True,
        )


def _demo_cc_company_today_highlights(
    assembled: Mapping[str, Any], *, source: str = "company today highlights"
) -> None:
    """演示旁路：CXO 今日重点整次推送只抄一次。"""
    from app.services.platform_notification_service import platform_notification_service
    from app.services.today_highlights_wecom import build_cxo_wecom_template_card

    day = assembled.get("report_date")
    title = f"{CXO_CARD_TITLE}｜{day}"
    platform_notification_service.mirror_demo_cc(
        source=source,
        feishu_card=_feishu_highlight_card(assembled, title=title),
        wecom_card=build_cxo_wecom_template_card(assembled),
        markdown_text=render_dingtalk_markdown(assembled, title=title),
        title=title,
    )


def deliver_company_highlight_card(
    db_session: Session,
    recipient: Mapping[str, Any],
    assembled: Mapping[str, Any],
) -> dict[str, Any]:
    """飞书 / Lark 发自由模板卡。不进部门群；运维/演示抄送在 handle 层一次。"""
    from app.services.platform_notification_service import platform_notification_service

    day = assembled.get("report_date")
    title = f"{CXO_CARD_TITLE}｜{day}"
    platform = _text(recipient.get("platform"))
    if platform in (PLATFORM_FEISHU, PLATFORM_LARK):
        card = _feishu_highlight_card(assembled, title=title)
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
        from app.services.today_highlights_wecom import build_cxo_wecom_template_card

        card = build_cxo_wecom_template_card(assembled)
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

    text = render_dingtalk_markdown(assembled, title=title)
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


def handle_company_today_highlights(
    db_session: Session,
    *,
    report_date: Optional[date | str] = None,
    recipient_user_ids: Optional[Sequence[str]] = None,
) -> dict[str, Any]:
    """推送 CXO 今日重点。不按星期拒绝，全体接收人同一张卡。

    recipient_user_ids 是可选本地 user_id，只能从实际收件人里收窄，不能扩大名单。
    策略没写 recipient_user_ids 时，收件人与公司日报相同。
    """
    from app.services.notification_company import CompanyRun
    from app.services.notification_stages import bypass_params, per_recipient_billing

    target = parse_report_date(report_date)
    result = _base_result(target)
    run = CompanyRun.start(
        db_session,
        SCENE_COMPANY_HIGHLIGHTS,
        VARIANT_TODAY_HIGHLIGHTS,
        target.isoformat(),
        request_user_ids=recipient_user_ids,
    )

    policy = load_report_push_policy()
    if not run.variant_enabled(policy.variant_enabled(SCENE_COMPANY_HIGHLIGHTS, VARIANT_TODAY_HIGHLIGHTS)):
        logger.info("cxo today highlights disabled")
        return {**result, "skipped": True, "skip_reason": "variant_disabled"}

    billing = per_recipient_billing(SCENE_COMPANY_HIGHLIGHTS, VARIANT_TODAY_HIGHLIGHTS)
    if billing and billing["quota_check"]:
        quota_ok, quota_msg = check_today_highlights_quota(billing["audience"])
        if not quota_ok:
            logger.warning("cxo today highlights blocked by billing: %s", quota_msg)
            return {**result, "skipped": True, "skip_reason": "billing_blocked"}

    rows = load_cxo_insight_rows(db_session, target)
    if rows is None:
        return {**result, "skipped": True, "skip_reason": "source_unavailable"}
    names = load_department_names(db_session, rows)
    sections = pick_report_sections(rows, push_day=target, names=names)
    entries = report_entries_from_sections(sections)
    last_week_trend = (
        load_last_week_company_cxo_report(db_session, target)
        if target.weekday() == MONDAY
        else None
    )
    if last_week_trend:
        entries.insert(
            0,
            {
                "key": last_week_trend["key"],
                "label": last_week_trend["title"],
                "url": last_week_trend["url"],
            },
        )
    if not entries:
        return {**result, "skipped": True, "skip_reason": "empty_highlights"}

    recipients = run.recipients(lambda: _resolve_recipients(db_session, recipient_user_ids))
    if recipients is None:
        run.finish([])
        return {**result, "skipped": True, "skip_reason": "no_recipients"}
    if not recipients:
        run.finish([])
        return {**result, "skipped": True, "skip_reason": "no_open_id"}
    kept = run.filter_preference(
        recipients,
        lambda items: filter_opted_out_recipients(
            db_session,
            items,
            scene=SCENE_COMPANY_HIGHLIGHTS,
            variant=VARIANT_TODAY_HIGHLIGHTS,
            department_ids=[""],
        ),
    )
    if not kept:
        run.finish([])
        return {**result, "skipped": True, "skip_reason": "opted_out"}

    assembled = {
        "report_date": target.isoformat(),
        "sections": sections,
        "report_entries": entries,
        "last_week_trend": last_week_trend,
    }
    bypass = bypass_params(SCENE_COMPANY_HIGHLIGHTS, VARIANT_TODAY_HIGHLIGHTS, PATH_CARD)
    if bypass["ops_cc_scene"]:
        _ops_cc_company_today_highlights(assembled)
    if bypass["demo_cc_source"]:
        _demo_cc_company_today_highlights(assembled, source=bypass["demo_cc_source"])
    success_count = 0
    failed: list[dict[str, Any]] = []
    sent_user_ids: list[str] = []
    billed_user_ids: list[str] = []
    for recipient in kept:
        user_id = _text(recipient.get("user_id"))
        sent = deliver_company_highlight_card(db_session, recipient, assembled)
        if sent.get("success"):
            success_count += 1
            if user_id and user_id not in sent_user_ids:
                sent_user_ids.append(user_id)
            if billing is None:
                continue
            try:
                report_today_highlights_usage(
                    billing["audience"],
                    report_date=target,
                    user_id=user_id,
                )
                billed_user_ids.append(user_id)
            except Exception:
                logger.exception(
                    "cxo today highlights billing failed user_id=%s date=%s",
                    user_id,
                    target.isoformat(),
                )
        else:
            failed.extend(sent.get("failed_recipients") or [])
            if sent.get("message"):
                failed.append({"recipient_user_id": user_id, "message": sent["message"]})

    run.finish(kept, failed, billed_user_ids=billed_user_ids)
    return {
        **result,
        "success": success_count > 0,
        "skipped": success_count == 0,
        "skip_reason": None if success_count else "send_failed",
        "recipients_count": len(kept),
        "success_count": success_count,
        "failed_recipients": failed,
        "sent_user_ids": sent_user_ids,
    }


def _base_result(report_date: date) -> dict[str, Any]:
    return {
        "success": False,
        "skipped": False,
        "skip_reason": None,
        "scene": SCENE_COMPANY_HIGHLIGHTS,
        "variant": VARIANT_TODAY_HIGHLIGHTS,
        "report_date": report_date.isoformat(),
        "recipients_count": 0,
        "success_count": 0,
        "failed_recipients": [],
        "sent_user_ids": [],
    }


def _policy_recipient_ids() -> list[str]:
    return load_report_push_policy().override_user_ids(
        SCENE_COMPANY_HIGHLIGHTS,
        VARIANT_TODAY_HIGHLIGHTS,
    )


def company_highlight_viewer_can_read(session: Session, user_id: Any) -> bool:
    """biz_admin、sys_admin、executive 能看。推送接收人从卡片进来也能看。"""
    if _viewer_has_executive_role(user_id):
        return True
    return _viewer_is_recipient(session, user_id)


def _viewer_can_read(session: Session, user_id: Any) -> bool:
    return company_highlight_viewer_can_read(session, user_id)


def _viewer_has_executive_role(user_id: Any) -> bool:
    from app.services.leader_meeting_review_actions import viewer_is_company_manager

    return viewer_is_company_manager(user_id)


def viewer_is_company_highlight_recipient(
    session: Session,
    user_id: Any,
    oauth_id: Any = None,
    open_ids: Sequence[str] = (),
    *,
    scene: str = SCENE_COMPANY_HIGHLIGHTS,
) -> bool:
    """当前用户是否在 scene 生效受众的接收人里。不含公司级角色放行。"""
    from app.services.leader_meeting_review_actions import _identity_tokens
    from app.services.notification_company import access_members

    viewer = _identity_tokens(user_id, oauth_id, open_ids)
    if not viewer:
        return False
    named, holders = access_members(session, scene)
    pool: set[str] = _identity_tokens(*named) if named else set()
    for item in holders:
        pool |= _identity_tokens(item.get("user_id"), item.get("userId"), item.get("open_id"))
    return bool(viewer & pool)


def _viewer_is_recipient(session: Session, user_id: Any) -> bool:
    from app.services.notification_company import access_members

    uid = _text(user_id)
    if not uid:
        return False
    named, holders = access_members(session, SCENE_COMPANY_HIGHLIGHTS)
    return uid in set(named) or any(_recipient_user_id(item) == uid for item in holders)


def resolve_company_highlight_recipients(
    db_session: Session,
    recipient_user_ids: Optional[Sequence[str]] = None,
) -> Optional[list[dict[str, Any]]]:
    """CXO 今日重点的接收人。None 表示没有可发的人。空列表表示名单里的人都没有 open_id。

    策略写了 recipient_user_ids 就只用这份名单。没写时走公司日报接收人。
    请求里的 recipient_user_ids 是本地 user_id，只能在这一批人里收窄。
    """
    from app.services.platform_notification_service import platform_notification_service

    policy_ids = _policy_recipient_ids()
    wanted = None
    if recipient_user_ids is not None:
        wanted = {_text(item) for item in recipient_user_ids if _text(item)}
    if policy_ids:
        if wanted is not None:
            policy_ids = [item for item in policy_ids if item in wanted]
        if not policy_ids:
            return None
        return platform_notification_service.recipients_from_user_ids(
            db_session,
            policy_ids,
            recipient_type="named_recipient",
        )
    recipients = platform_notification_service.get_recipients_for_company_daily_report(db_session)
    if wanted is not None:
        recipients = [item for item in recipients if _recipient_user_id(item) in wanted]
    if not recipients:
        return None
    return list(recipients)


def _resolve_recipients(
    db_session: Session,
    recipient_user_ids: Optional[Sequence[str]],
) -> Optional[list[dict[str, Any]]]:
    return resolve_company_highlight_recipients(db_session, recipient_user_ids)


def _recipient_user_id(recipient: Mapping[str, Any]) -> str:
    return _text(recipient.get("user_id") or recipient.get("userId"))


def _newest_first(rows: Sequence[Any]) -> list[Any]:
    def sort_key(row: Any) -> tuple[str, int]:
        stamp = _row_value(row, "generated_at")
        if hasattr(stamp, "isoformat"):
            stamp = stamp.isoformat()
        try:
            ident = int(_row_value(row, "id") or 0)
        except (TypeError, ValueError):
            ident = 0
        return (_text(stamp), ident)

    return sorted(rows, key=sort_key, reverse=True)


def _latest_by_entity(rows: Sequence[Any], insight_type: str, period_key: str) -> list[Any]:
    wanted = insight_type.upper()
    seen: set[str] = set()
    picked: list[Any] = []
    for row in rows:
        entity_type = _text(_row_value(row, "entity_type")).upper()
        if entity_type and entity_type != ENTITY_DEPARTMENT:
            continue
        if _text(_row_value(row, "insight_type")).upper() != wanted:
            continue
        if _text(_row_value(row, "period_key")) != period_key:
            continue
        entity_id = _text(_row_value(row, "entity_id"))
        if not entity_id or entity_id in seen:
            continue
        seen.add(entity_id)
        picked.append(row)
    return picked


def _sorted_rows(rows: Sequence[Any], names: Mapping[str, str]) -> list[Any]:
    def sort_key(row: Any) -> tuple[int, str, str]:
        entity_id = _text(_row_value(row, "entity_id"))
        company = 0 if entity_id == COMPANY_CXO_DEPARTMENT_ID else 1
        return (company, _scope_name(entity_id, names), entity_id)

    return sorted(rows, key=sort_key)


def _serialize_item(row: Any, names: Mapping[str, str]) -> dict[str, Any]:
    entity_id = _text(_row_value(row, "entity_id"))
    summary = _text(_row_value(row, "summary"))
    detail = _text(_row_value(row, "detail_text"))
    return {
        "unique_id": _text(_row_value(row, "unique_id")) or None,
        "summary": summary or None,
        "detail_text": detail or None,
        "department_id": entity_id or None,
        "department_name": _scope_name(entity_id, names),
    }


def _scope_name(entity_id: str, names: Mapping[str, str]) -> str:
    if entity_id == COMPANY_CXO_DEPARTMENT_ID:
        return COMPANY_SCOPE_NAME
    return _text(names.get(entity_id)) or entity_id


def _has_body(row: Any) -> bool:
    return bool(_text(_row_value(row, "summary")) or _text(_row_value(row, "detail_text")))


from app.services.today_highlights_base import _row_value, _text  # noqa: E402
