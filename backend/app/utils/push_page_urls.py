"""推送消息中使用的业务页面链接构建（与系统页面链接表保持一致）。"""

from __future__ import annotations

from typing import Optional, Sequence
from urllib.parse import quote, quote_plus

from app.core.config import CRMDailyReportVisitDateField, settings


def _host() -> str:
    return (settings.REVIEW_REPORT_HOST or "").strip().rstrip("/")


def _resolve_path_page_url(path_or_url: str, *, default_path: str) -> str:
    """路径配置与 REVIEW_REPORT_HOST 拼接；也兼容仍配置完整 URL 的环境。"""
    raw = (path_or_url or "").strip() or default_path
    if raw.startswith(("http://", "https://")):
        return raw.rstrip("/")
    host = _host()
    if not host:
        return ""
    path = raw if raw.startswith("/") else f"/{raw}"
    return f"{host}{path}"


def _visit_list_base() -> str:
    return _resolve_path_page_url(
        settings.VISIT_DETAIL_PAGE_URL,
        default_path="/v2/behavior",
    )


def _task_list_base() -> str:
    return _resolve_path_page_url(
        settings.CRM_SALES_TASK_PAGE_URL,
        default_path="/v2/task",
    )


def build_visit_list_page_url(
    *,
    start_date: str,
    end_date: str,
    department_name: Optional[str] = None,
    recorder: Optional[str] = None,
) -> str:
    """拜访列表页（日报卡片 visit_detail_page）。"""
    base = _visit_list_base()
    if not base:
        return ""
    if settings.CRM_DAILY_REPORT_VISIT_DATE_FIELD == CRMDailyReportVisitDateField.LAST_MODIFIED_TIME:
        query = (
            f"last_modified_time_start={quote(start_date, safe='')}"
            f"&last_modified_time_end={quote(end_date, safe='')}"
        )
    else:
        query = (
            f"visit_communication_date_start={quote(start_date, safe='')}"
            f"&visit_communication_date_end={quote(end_date, safe='')}"
        )
    dept = (department_name or "").strip()
    if dept:
        query = f"{query}&department_name={quote_plus(dept)}"
    recorder_name = (recorder or "").strip()
    if recorder_name:
        query = f"{query}&recorder={quote_plus(recorder_name)}"
    return f"{base}?{query}"


def build_week_visit_list_url(
    week_start: str,
    week_end: str,
    department_names: Optional[Sequence[str]] = None,
) -> str:
    """拜访列表按拜访日期筛选。传入部门名时再按部门收窄，和卡片上的团队总数对齐。"""
    base = _visit_list_base()
    start = (week_start or "").strip()
    end = (week_end or "").strip()
    if not base or not start or not end:
        return ""
    query = (
        f"visit_communication_date_start={quote(start, safe='')}"
        f"&visit_communication_date_end={quote(end, safe='')}"
    )
    seen: set[str] = set()
    for raw in department_names or []:
        dept = (raw or "").strip()
        if not dept or dept in seen:
            continue
        seen.add(dept)
        query = f"{query}&department_name={quote_plus(dept)}"
    return f"{base}?{query}"


def build_visit_record_page_url(record_id: str) -> str:
    """拜访详情页（路径参数形式）。"""
    host = _host()
    rid = (record_id or "").strip()
    if not host or not rid:
        return ""
    return f"{host}/v2/behavior/{quote(rid, safe='')}"


def build_visit_record_recap_page_url(record_id: str) -> str:
    """轻量复盘卡「完整复盘报告」：/v2/behavior/{id}/recap。"""
    base = build_visit_record_page_url(record_id)
    if not base:
        return ""
    return f"{base}/recap"


def build_department_highlights_url(
    report_date: str,
    department_id: str = "",
    section: str = "",
) -> str:
    """销售负责人今日重点页。

    - 不传 department_id：打开该负责人的全部部门。
    - 不传 section：只带 date（页面用默认 tab）。
    """
    host = _host()
    day = (report_date or "").strip()
    dept = (department_id or "").strip()
    key = (section or "").strip()
    if not host or not day:
        return ""
    parts = [f"date={quote(day, safe='')}"]
    if dept:
        parts.append(f"department_id={quote(dept, safe='')}")
    if key:
        parts.append(f"tab={quote(key, safe='')}")
    return f"{host}/v2/department-highlights?{'&'.join(parts)}"


def build_company_highlights_url(report_date: str, section: str = "") -> str:
    """CXO 今日重点页：/v2/company-highlights?date=&tab=。

    date 是推送日。不传 section 时只带 date。
    """
    host = _host()
    day = (report_date or "").strip()
    key = (section or "").strip()
    if not host or not day:
        return ""
    if not key:
        return f"{host}/v2/company-highlights?date={quote(day, safe='')}"
    return (
        f"{host}/v2/company-highlights"
        f"?date={quote(day, safe='')}&tab={quote(key, safe='')}"
    )


def build_sales_today_highlights_url(report_date: str, section: str) -> str:
    """一线销售今日重点结构化页：/v2/today-highlights?date=&tab=。"""
    host = _host()
    day = (report_date or "").strip()
    key = (section or "").strip()
    if not host or not day or not key:
        return ""
    return (
        f"{host}/v2/today-highlights"
        f"?date={quote(day, safe='')}&tab={quote(key, safe='')}"
    )


def build_sales_weekly_plan_url(period_key: str, token: str = "") -> str:
    """销售周计划表单页：/v2/weekly-plan/{period_key}。打开后按登录态查看本人可见页面。"""
    host = _host()
    key = (period_key or "").strip()
    if not host or not key:
        return ""
    return f"{host}/v2/weekly-plan/{quote(key, safe='')}"


def build_weekly_plan_report_url(
    period_key: str,
    *,
    report_type: str = "formal",
    scope_type: str = "leader",
    scope_id: str = "",
) -> str:
    """周度报告详情页：/v2/weekly-plan/reports/{period_key}?report_type=&scope_type=&scope_id=。"""
    host = _host()
    key = (period_key or "").strip()
    if not host or not key:
        return ""
    parts = [
        f"report_type={quote((report_type or 'formal').strip(), safe='')}",
        f"scope_type={quote((scope_type or 'leader').strip(), safe='')}",
        f"scope_id={quote((scope_id or '').strip(), safe='')}",
    ]
    return f"{host}/v2/weekly-plan/reports/{quote(key, safe='')}?{'&'.join(parts)}"


def build_visit_record_extract_section_url(record_id: str, section: str) -> str:
    """销售轻量卡抽取入口：/v2/behavior/{id}/extract?tab={card_links.key}。"""
    base = build_visit_record_page_url(record_id)
    key = (section or "").strip()
    if not base or not key:
        return ""
    return f"{base}/extract?tab={quote(key, safe='')}"


def build_visit_record_add_comment_page_url(record_id: str) -> str:
    """拜访卡片内「添加评论/任务」页。"""
    host = _host()
    rid = (record_id or "").strip()
    if not host or not rid:
        return ""
    return f"{host}/v2/behavior/{quote(rid, safe='')}/add-comment"


def build_visit_record_billing_page_url(record_id: str) -> str:
    """拜访计费上报链接（record_id 作为裸 query 值）。"""
    base = _visit_list_base()
    rid = (record_id or "").strip()
    if not base:
        return "about:blank"
    if not rid:
        return base
    sep = "&" if "?" in base else "?"
    return f"{base}{sep}{quote(rid, safe='')}"


def build_task_list_page_url(
    *,
    owner_name: Optional[str] = None,
    department_name: Optional[str] = None,
    due_date__gte: Optional[str] = None,
    due_date__lte: Optional[str] = None,
    is_overdue: Optional[bool] = None,
    status__in: Optional[list[str]] = None,
) -> str:
    """任务列表页（日报 / 销售任务周卡片等）。"""
    base = _task_list_base()
    if not base:
        return ""
    parts: list[str] = []
    if department_name:
        parts.append(f"department_name={quote_plus(department_name.strip())}")
    if owner_name:
        parts.append(f"owner_name={quote_plus(owner_name.strip())}")
    if due_date__gte:
        parts.append(f"due_date__gte={quote(due_date__gte, safe='')}")
    if due_date__lte:
        parts.append(f"due_date__lte={quote(due_date__lte, safe='')}")
    if is_overdue is not None:
        parts.append(f"is_overdue={'true' if is_overdue else 'false'}")
    for status in status__in or []:
        value = (status or "").strip()
        if value:
            parts.append(f"status__in={quote(value, safe='')}")
    if not parts:
        return base
    return f"{base}?{'&'.join(parts)}"


def build_task_detail_page_url(task_id: str) -> str:
    """单任务详情页（任务创建通知兜底链接）。"""
    base = _task_list_base()
    tid = (task_id or "").strip()
    if not base or not tid:
        return base
    return f"{base}/{quote(tid, safe='')}"


def build_team_daily_report_url(report_date: str) -> str:
    """团队日报页：/v2/business/reports?tab=daily-team&date=。"""
    host = _host()
    day = (report_date or "").strip()
    if not host or not day:
        return ""
    return f"{host}/v2/business/reports?tab=daily-team&date={quote(day, safe='')}"


def build_team_weekly_report_url(year: int, week: int) -> str:
    """团队周报页：/v2/business/reports?tab=weekly-team&year=&week=。"""
    host = _host()
    if not host or year <= 0 or week <= 0:
        return ""
    return f"{host}/v2/business/reports?tab=weekly-team&year={year}&week={week}"


def build_company_daily_report_url(report_date: str) -> str:
    """公司日报页：/v2/business/reports?tab=daily-company&date=。"""
    host = _host()
    day = (report_date or "").strip()
    if not host or not day:
        return ""
    return f"{host}/v2/business/reports?tab=daily-company&date={quote(day, safe='')}"


def build_company_weekly_report_url(year: int, week: int) -> str:
    """公司周报页：/v2/business/reports?tab=weekly-company&year=&week=。"""
    host = _host()
    if not host or year <= 0 or week <= 0:
        return ""
    return f"{host}/v2/business/reports?tab=weekly-company&year={year}&week={week}"


def build_leader_meeting_review_list_url(start_date: str, end_date: str) -> str:
    """例会复盘列表。只带起止日期，两端都包含，不必按周对齐。上传人由打开页面的查询接口按权限决定。"""
    host = _host()
    start = (start_date or "").strip()
    end = (end_date or "").strip()
    if not host or not start or not end:
        return ""
    return (
        f"{host}/v2/business/leader-meeting-review"
        f"?start_date={quote(start, safe='')}"
        f"&end_date={quote(end, safe='')}"
    )


def build_leader_meeting_review_report_url(report_id: str, report_date: str = "") -> str:
    """单份例会复盘报告。对照拜访复盘的 /v2/behavior/{id}/recap。"""
    host = _host()
    rid = (report_id or "").strip()
    if not host or not rid:
        return ""
    path = f"{host}/v2/business/leader-meeting-review/{quote(rid, safe='')}"
    day = (report_date or "").strip()
    if not day:
        return path
    return f"{path}?date={quote(day, safe='')}"


def build_leader_meeting_review_section_url(report_id: str, report_date: str, section: str) -> str:
    """抽取页某一类。对照拜访复盘的 /v2/behavior/{id}/extract?tab=。"""
    host = _host()
    rid = (report_id or "").strip()
    day = (report_date or "").strip()
    key = (section or "").strip()
    if not host or not rid or not key:
        return ""
    path = f"{host}/v2/business/leader-meeting-review/{quote(rid, safe='')}/extract?tab={quote(key, safe='')}"
    if not day:
        return path
    return f"{path}&date={quote(day, safe='')}"


def build_leader_meeting_cxo_report_url(report_id: str) -> str:
    """打开这场例会的报告页，并选中「管理评价」。跟着 report_id，不按日期筛。"""
    url = build_leader_meeting_review_report_url(report_id)
    if not url:
        return ""
    return f"{url}?tab=management"


def build_leader_meeting_cxo_section_url(insight_id: str, section: str) -> str:
    """CXO 管理评价抽取页的一类。"""
    host = _host()
    iid = (insight_id or "").strip()
    key = (section or "").strip()
    if not host or not iid or not key:
        return ""
    return (
        f"{host}/v2/business/leader-meeting-review/cxo/{quote(iid, safe='')}"
        f"/extract?tab={quote(key, safe='')}"
    )


def build_weekly_review_1_page_url(execution_id: str) -> str:
    """周报表1（review1 / review1s）。"""
    host = _host()
    eid = (execution_id or "").strip()
    if not host or not eid:
        return host or ""
    return f"{host}/v2/business/weekly-review/{quote(eid, safe='')}"


def build_weekly_review_5_page_url(execution_id: str) -> str:
    """周报表5（review5）。"""
    host = _host()
    eid = (execution_id or "").strip()
    if not host or not eid:
        return host or ""
    return f"{host}/v2/business/behavior-analysis/{quote(eid, safe='')}"


def build_weekly_followup_summary_page_url(
    *,
    week_start: str,
    week_end: str,
    department_name: Optional[str] = None,
) -> str:
    """周跟进汇总页（部门 / 公司周报卡片、周跟进评论通知）。"""
    host = _host()
    if not host:
        return ""
    parts = [
        f"week_start={quote(week_start, safe='')}",
        f"week_end={quote(week_end, safe='')}",
    ]
    dept = (department_name or "").strip()
    if dept:
        parts.append(f"department_name={quote_plus(dept)}")
    return f"{host}/v2/business/followup-summary/detail?{'&'.join(parts)}"


def build_visit_guide_page_url(chat_id: Optional[str] = None) -> str:
    """客户拜访攻略页（计费 review_detail）。"""
    host = _host()
    if not host:
        return ""
    cid = (chat_id or "").strip()
    if cid:
        return f"{host}/v2/business/visit-guide/{quote(cid, safe='')}"
    return f"{host}/v2/business/visit-guide/history"


def build_sia_chat_page_url(chat_id: Optional[str] = None) -> str:
    """智能问答页（计费 review_detail）。"""
    host = _host()
    if not host:
        return ""
    cid = (chat_id or "").strip()
    if cid:
        return f"{host}/v2/c/{quote(cid, safe='')}"
    return f"{host}/v2/c"


def build_visit_record_recap_tab_url(record_id: str, tab: str) -> str:
    """拜访复盘页的某个 tab：/v2/behavior/{id}/recap?tab=business|performance。"""
    base = build_visit_record_recap_page_url(record_id)
    key = (tab or "").strip()
    if not base or not key:
        return base
    return f"{base}?tab={quote(key, safe='')}"


def build_review_session_page_url(session_id: str) -> str:
    """经营洞察页：/v2/business/weekly-insight?sessionId=。"""
    sid = (session_id or "").strip()
    base = _resolve_path_page_url(
        getattr(settings, "REVIEW_SESSION_PAGE_URL", ""),
        default_path="/v2/business/weekly-insight",
    )
    if not base or not sid:
        return ""
    return f"{base}?sessionId={quote(sid, safe='')}"


def build_review_session_report_url(session_id: str) -> str:
    """review session 的 CXO / 部门报告：经营洞察页。CXO session 整页是报告，普通 session 挂在 insight 下方。"""
    page = build_review_session_page_url(session_id)
    if not page:
        return ""
    return f"{page}&agent=insight"


def with_comment_param(url: str, comment_id: str) -> str:
    """报告页链接追加 comment=，打开侧栏并定位到这条评论。"""
    base = (url or "").strip()
    cid = (comment_id or "").strip()
    if not base or not cid:
        return base
    separator = "&" if "?" in base else "?"
    return f"{base}{separator}comment={quote(cid, safe='')}"
