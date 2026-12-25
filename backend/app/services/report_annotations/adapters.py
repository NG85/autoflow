"""把前端传来的报告 id 换成稳定标识，并判断权限、默认接收人、报告名和链接。

crm_entity_insight 上有团队今日重点、CXO 今日重点、拜访复盘和例会管理评价。
洞察重新生成时 Aldebaran 软删旧行、插入新 unique_id，所以评论挂在 subject_id 上：
今日重点和管理评价为 entity_type|entity_id|insight_type|period_key，拜访复盘为 VISIT|record_id|insight_type。
拜访复盘不带 period_key：销售表现的 period_key 是拜访日期，改日期后会变。
例会复盘、review session 报告、周计划报告重新生成时不换 id，subject_id 就是 id。

例会复盘和管理评价的页面由 base-api 提供，这里的可见范围照 base-api 的报告详情接口实现。
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Mapping, Optional, Sequence
from uuid import UUID

from sqlalchemy import bindparam, text
from sqlmodel import Session, select

from app.models.crm_entity_insight import CRMEntityInsight
from app.services.company_today_highlights import (
    COMPANY_SCOPE_NAME,
    CXO_CARD_TITLE,
    CXO_REPORT_SLOTS,
    ENTITY_DEPARTMENT,
)
from app.services.leader_insight_reports import ENTITY_USER, LEADER_REPORT_SLOTS
from app.services.visit_record_insight_reader import (
    RECAP_TAB_BUSINESS,
    RECAP_TAB_PERFORMANCE,
    VISIT_INSIGHT_ENTITY_TYPE,
    VISIT_INSIGHT_LEADER_TYPE,
    VISIT_INSIGHT_PERFORMANCE_LEADER_TYPE,
    VISIT_INSIGHT_PERFORMANCE_SALES_TYPE,
    VISIT_INSIGHT_SALES_TYPE,
    VISIT_INSIGHT_UNIFIED_TYPE,
)
from app.utils.crm_comments import comment_subject_label
from app.utils.push_page_urls import (
    build_company_highlights_url,
    build_department_highlights_url,
    build_leader_meeting_cxo_report_url,
    build_leader_meeting_review_report_url,
    build_review_session_report_url,
    build_visit_record_recap_tab_url,
    build_weekly_plan_report_url,
    with_comment_param,
)

logger = logging.getLogger(__name__)

SUBJECT_ENTITY_INSIGHT = "entity_insight"
SUBJECT_BI_REPORT = "bi_report"
SUBJECT_REVIEW_CXO_REPORT = "review_cxo_report"
SUBJECT_WEEKLY_PLAN_REPORT = "weekly_plan_report"
SUBJECT_TYPES = (
    SUBJECT_ENTITY_INSIGHT,
    SUBJECT_BI_REPORT,
    SUBJECT_REVIEW_CXO_REPORT,
    SUBJECT_WEEKLY_PLAN_REPORT,
)

KIND_TEAM = "team"
KIND_CXO = "cxo"
KIND_VISIT = "visit"
KIND_MEETING = "meeting"
KIND_MEETING_EVAL = "meeting_eval"
KIND_REVIEW = "review"
KIND_WEEKLY_PLAN = "weekly_plan"

FIELD_SUMMARY = "summary"
FIELD_DETAIL = "detail_text"
FIELD_REPORT_CONTENT = "report_content"
FIELD_MARKDOWN = "markdown"

SCENE_TEAM = "团队今日重点"
SCENE_VISIT = "拜访复盘"
SCENE_MEETING = "例会复盘"
SCENE_MEETING_EVAL = "例会管理评价"
SCENE_REVIEW = "Review 报告"
SCENE_WEEKLY_PLAN = "周计划报告"

MEETING_REPORT_TYPE = "leader_meeting_review"
MEETING_PUBLISHED = "published"
MEETING_EVAL_INSIGHT_TYPE = "LEADER_MEETING_BEHAVIOR_EVAL"
REVIEW_LEVEL_COMPANY = "company"

_FIELDS = {
    KIND_VISIT: (FIELD_DETAIL,),
    KIND_MEETING_EVAL: (FIELD_DETAIL,),
    KIND_MEETING: (FIELD_REPORT_CONTENT,),
    KIND_REVIEW: (FIELD_REPORT_CONTENT,),
    KIND_WEEKLY_PLAN: (FIELD_MARKDOWN,),
}
# base-api 例会复盘全局可见的角色，含 legacy 别名。
_MEETING_GLOBAL_ROLES = frozenset(
    {"biz_admin", "executive", "sys_admin", "company_admin", "company_executive", "company_sub_admin"}
)

_SUBJECT_ID_MAX = 255

_TEAM_SLOTS = {
    insight_type.upper(): slot for slot in LEADER_REPORT_SLOTS for insight_type in slot.insight_types
}
_CXO_SLOTS = {slot.insight_type.upper(): slot for slot in CXO_REPORT_SLOTS}
_VISIT_TABS = {
    VISIT_INSIGHT_UNIFIED_TYPE: RECAP_TAB_BUSINESS,
    VISIT_INSIGHT_SALES_TYPE: RECAP_TAB_BUSINESS,
    VISIT_INSIGHT_LEADER_TYPE: RECAP_TAB_BUSINESS,
    VISIT_INSIGHT_PERFORMANCE_SALES_TYPE: RECAP_TAB_PERFORMANCE,
    VISIT_INSIGHT_PERFORMANCE_LEADER_TYPE: RECAP_TAB_PERFORMANCE,
}
# 记录人能看到的那几份通知记录人；仅上级可见的两份不通知。
_VISIT_RECORDER_NOTIFIED = frozenset(
    {
        VISIT_INSIGHT_UNIFIED_TYPE,
        VISIT_INSIGHT_SALES_TYPE,
        VISIT_INSIGHT_PERFORMANCE_SALES_TYPE,
    }
)


class ReportAnnotationUnavailable(RuntimeError):
    """查报告、评论或任务失败。接口返回 503，不当作没有。"""


@dataclass(frozen=True)
class Report:
    """entity_id：洞察为实体 id，例会复盘为 report_id，review 为 session_id，周计划为 scope_id。"""

    ref: str
    subject_type: str
    subject_id: str
    kind: str
    entity_type: str = ""
    entity_id: str = ""
    insight_type: str = ""
    period_key: str = ""
    attrs: Mapping[str, str] = field(default_factory=dict, compare=False, hash=False)

    @property
    def fields(self) -> tuple[str, ...]:
        return _FIELDS.get(self.kind, (FIELD_SUMMARY, FIELD_DETAIL))

    def attr(self, key: str) -> str:
        return _text(self.attrs.get(key))


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _short_subject_id(raw: str) -> str:
    if len(raw) <= _SUBJECT_ID_MAX:
        return raw
    return hashlib.sha256(raw.encode()).hexdigest()


def _kind_for(entity_type: str, insight_type: str) -> Optional[str]:
    if insight_type in _TEAM_SLOTS and entity_type == ENTITY_USER:
        return KIND_TEAM
    if insight_type in _CXO_SLOTS and entity_type == ENTITY_DEPARTMENT:
        return KIND_CXO
    if insight_type in _VISIT_TABS and entity_type == VISIT_INSIGHT_ENTITY_TYPE:
        return KIND_VISIT
    if insight_type == MEETING_EVAL_INSIGHT_TYPE and entity_type == ENTITY_USER:
        return KIND_MEETING_EVAL
    return None


def report_from_insight(ref: str, row: Any) -> Optional[Report]:
    """不支持评论的洞察返回 None。"""
    entity_type = _text(getattr(row, "entity_type", None)).upper()
    insight_type = _text(getattr(row, "insight_type", None)).upper()
    entity_id = _text(getattr(row, "entity_id", None))
    period_key = _text(getattr(row, "period_key", None))
    kind = _kind_for(entity_type, insight_type)
    if kind is None or not entity_id:
        return None
    if kind == KIND_VISIT:
        raw = f"{VISIT_INSIGHT_ENTITY_TYPE}|{entity_id}|{insight_type}"
    else:
        raw = f"{entity_type}|{entity_id}|{insight_type}|{period_key}"
    return Report(
        ref=ref,
        subject_type=SUBJECT_ENTITY_INSIGHT,
        subject_id=_short_subject_id(raw),
        kind=kind,
        entity_type=entity_type,
        entity_id=entity_id,
        insight_type=insight_type,
        period_key=period_key,
    )


def _parse_json_object(raw: Any) -> dict[str, Any]:
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", errors="replace")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return {}
    return raw if isinstance(raw, dict) else {}


def _load_insight_reports(session: Session, refs: list[str]) -> dict[str, Report]:
    """含已软删的行：评论挂在 subject_id 上，旧链接里的 unique_id 也要能找到。"""
    rows = session.exec(select(CRMEntityInsight).where(CRMEntityInsight.unique_id.in_(refs))).all()
    found: dict[str, Report] = {}
    for row in rows:
        ref = _text(getattr(row, "unique_id", None))
        report = report_from_insight(ref, row)
        if report is not None:
            found[ref] = report
    return found


def _load_meeting_reports(session: Session, refs: list[str]) -> dict[str, Report]:
    """bi_reports 同一 report_id 可能有多行。已发布的优先，再按更新时间取最新。"""
    rows = (
        session.execute(
            text(
                "SELECT report_id, report_type, report_status, report_name, report_metadata, created_by "
                "FROM bi_reports WHERE report_id IN :report_ids "
                "ORDER BY updated_at DESC, id DESC"
            ).bindparams(bindparam("report_ids", expanding=True)),
            {"report_ids": refs},
        )
        .mappings()
        .all()
    )
    chosen: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        ref = _text(row.get("report_id"))
        if _text(row.get("report_type")) != MEETING_REPORT_TYPE:
            continue
        current = chosen.get(ref)
        if current is None or (
            _text(current.get("report_status")) != MEETING_PUBLISHED
            and _text(row.get("report_status")) == MEETING_PUBLISHED
        ):
            chosen[ref] = row
    found: dict[str, Report] = {}
    for ref, row in chosen.items():
        metadata = _parse_json_object(row.get("report_metadata"))
        found[ref] = Report(
            ref=ref,
            subject_type=SUBJECT_BI_REPORT,
            subject_id=_short_subject_id(ref),
            kind=KIND_MEETING,
            entity_id=ref,
            period_key=_text(metadata.get("report_date")),
            attrs={
                "status": _text(row.get("report_status")),
                "owner_id": _text(metadata.get("owner_id")),
                "created_by": _text(row.get("created_by")),
                "title": _text(row.get("report_name")),
            },
        )
    return found


def _load_review_reports(session: Session, refs: list[str]) -> dict[str, Report]:
    from app.models.crm_review import CRMReviewCxoReport

    rows = session.exec(select(CRMReviewCxoReport).where(CRMReviewCxoReport.unique_id.in_(refs))).all()
    found: dict[str, Report] = {}
    for row in rows:
        ref = _text(row.unique_id)
        title = _text(row.report_name) or " ".join(
            part for part in (_text(row.department_name), _text(row.period)) if part
        )
        found[ref] = Report(
            ref=ref,
            subject_type=SUBJECT_REVIEW_CXO_REPORT,
            subject_id=_short_subject_id(ref),
            kind=KIND_REVIEW,
            entity_id=_text(row.session_id),
            period_key=_text(row.period),
            attrs={"level": _text(row.report_level), "title": title},
        )
    return found


def _load_weekly_plan_reports(session: Session, refs: list[str]) -> dict[str, Report]:
    from app.models.crm_weekly_plan import CRMWeeklyPlanReport

    ids: dict[UUID, str] = {}
    for ref in refs:
        try:
            ids[UUID(ref)] = ref
        except ValueError:
            continue
    if not ids:
        return {}
    rows = session.exec(select(CRMWeeklyPlanReport).where(CRMWeeklyPlanReport.id.in_(list(ids)))).all()
    found: dict[str, Report] = {}
    for row in rows:
        ref = ids.get(row.id) or str(row.id)
        found[ref] = Report(
            ref=ref,
            subject_type=SUBJECT_WEEKLY_PLAN_REPORT,
            subject_id=_short_subject_id(str(row.id)),
            kind=KIND_WEEKLY_PLAN,
            entity_id=_text(row.scope_id),
            period_key=_text(row.period_key),
            attrs={
                "scope_type": _text(row.scope_type),
                "scope_name": _text(row.scope_name),
                "report_type": _text(row.report_type),
                "status": _text(row.status),
                "title": _text(row.title),
            },
        )
    return found


_LOADERS = {
    SUBJECT_ENTITY_INSIGHT: _load_insight_reports,
    SUBJECT_BI_REPORT: _load_meeting_reports,
    SUBJECT_REVIEW_CXO_REPORT: _load_review_reports,
    SUBJECT_WEEKLY_PLAN_REPORT: _load_weekly_plan_reports,
}


def resolve_reports(session: Session, subject_type: str, refs: Sequence[str]) -> dict[str, Report]:
    """按 ref 查报告。查不到或不在范围内的 ref 不出现在结果里。"""
    wanted = list(dict.fromkeys(_text(item) for item in refs if _text(item)))
    loader = _LOADERS.get(subject_type)
    if loader is None or not wanted:
        return {}
    try:
        return loader(session, wanted)
    except Exception as exc:
        raise ReportAnnotationUnavailable("读取报告失败") from exc


class ReportAccess:
    """一次请求内的权限和默认接收人判定。CXO 每人只查一次，拜访按 (record_id, user_id) 只解析一次视角。"""

    def __init__(self, session: Session) -> None:
        self.session = session
        self._cxo_readers: dict[str, bool] = {}
        self._leader_oauth: dict[str, str] = {}
        self._visit_records: dict[str, Any] = {}
        self._visit_views: dict[tuple[str, str], frozenset[str]] = {}
        self._department_names: dict[str, str] = {}
        self._meeting_global: dict[str, bool] = {}
        self._meeting_owner_tokens: dict[str, set[str]] = {}
        self._meeting_published: dict[str, Optional[Report]] = {}
        self._review_sessions: dict[str, Any] = {}
        self._review_scopes: dict[str, Any] = {}
        self._weekly_viewers: dict[str, Any] = {}

    def can_view(self, report: Report, user_id: Any) -> bool:
        uid = _text(user_id)
        if not uid:
            return False
        if report.kind == KIND_TEAM:
            return bool(self._leader_oauth_id(uid)) and self._leader_oauth_id(uid) == report.entity_id
        if report.kind == KIND_CXO:
            return self._cxo_can_read(uid)
        if report.kind == KIND_VISIT:
            return report.insight_type in self._visit_visible_types(report.entity_id, uid)
        if report.kind == KIND_MEETING:
            return report.attr("status") == MEETING_PUBLISHED and self._meeting_visible(report, uid)
        if report.kind == KIND_MEETING_EVAL:
            # 报告页只给全局角色挂管理评价；period_key 不是已发布例会 id 的行页面上看不到。
            return self._meeting_global_access(uid) and self._meeting_is_published(report.period_key)
        if report.kind == KIND_REVIEW:
            return self._review_can_view(report, uid)
        if report.kind == KIND_WEEKLY_PLAN:
            return self._weekly_can_view(report, uid)
        return False

    def default_recipient_ids(self, report: Report, actor_user_id: Any) -> list[str]:
        """没 @ 人的主评论通知谁。已去掉评论人自己。"""
        if report.kind == KIND_VISIT:
            if report.insight_type not in _VISIT_RECORDER_NOTIFIED:
                return []
            record = self._visit_record(report.entity_id)
            candidates = [_text(getattr(record, "recorder_id", None)) if record is not None else ""]
        elif report.kind == KIND_MEETING:
            candidates = [self._meeting_owner_user_id(report)]
        elif report.kind == KIND_REVIEW:
            candidates = self._review_leader_ids(report)
        elif report.kind == KIND_WEEKLY_PLAN:
            candidates = self._weekly_leader_ids(report)
        else:
            return []
        out: list[str] = []
        for candidate in candidates:
            if not candidate or _same_user(candidate, actor_user_id):
                continue
            if any(_same_user(candidate, existing) for existing in out):
                continue
            out.append(candidate)
        return out

    def task_context(self, report: Report) -> Optional[dict[str, Optional[str]]]:
        if report.kind != KIND_VISIT:
            return None
        record = self._visit_record(report.entity_id)
        if record is None:
            return None
        return {
            "account_id": _text(getattr(record, "account_id", None)) or None,
            "account_name": _text(getattr(record, "account_name", None)) or None,
            "opportunity_id": _text(getattr(record, "opportunity_id", None)) or None,
            "opportunity_name": _text(getattr(record, "opportunity_name", None)) or None,
        }

    def scene(self, report: Report) -> str:
        return {
            KIND_TEAM: SCENE_TEAM,
            KIND_CXO: CXO_CARD_TITLE,
            KIND_VISIT: SCENE_VISIT,
            KIND_MEETING: SCENE_MEETING,
            KIND_MEETING_EVAL: SCENE_MEETING_EVAL,
            KIND_REVIEW: SCENE_REVIEW,
            KIND_WEEKLY_PLAN: SCENE_WEEKLY_PLAN,
        }.get(report.kind, "")

    def display_name(self, report: Report) -> str:
        if report.kind == KIND_MEETING:
            title = report.attr("title")
            if report.period_key and report.period_key not in title:
                return " ".join(part for part in (title, report.period_key) if part)
            return title
        if report.kind == KIND_MEETING_EVAL:
            try:
                meeting = self._published_meeting(report.period_key)
            except ReportAnnotationUnavailable:
                meeting = None
            return self.display_name(meeting) if meeting is not None else ""
        if report.kind == KIND_REVIEW:
            return report.attr("title")
        if report.kind == KIND_WEEKLY_PLAN:
            return report.attr("title") or " ".join(
                part for part in (report.attr("scope_name"), report.period_key) if part
            )
        if report.kind == KIND_TEAM:
            slot = _TEAM_SLOTS[report.insight_type]
            return " ".join(part for part in (slot.title, report.period_key) if part)
        if report.kind == KIND_CXO:
            slot = _CXO_SLOTS[report.insight_type]
            scope = self._scope_name(report.entity_id)
            return " ".join(part for part in (slot.title, scope, report.period_key) if part)
        record = self._safe_visit_record(report.entity_id)
        if record is None:
            return ""
        from app.utils.crm_followup_object import resolve_followup_object_from_record

        followup = resolve_followup_object_from_record(record)
        account = (
            (followup.object_name if followup else None)
            or getattr(record, "account_name", None)
            or getattr(record, "partner_name", None)
            or ""
        )
        return comment_subject_label(account, getattr(record, "opportunity_name", None) or "")

    def build_url(self, report: Report, comment_id: str) -> str:
        if report.kind == KIND_TEAM:
            slot = _TEAM_SLOTS[report.insight_type]
            url = build_department_highlights_url(report.period_key, "", slot.key)
        elif report.kind == KIND_CXO:
            slot = _CXO_SLOTS[report.insight_type]
            url = build_company_highlights_url(report.period_key, slot.key)
        elif report.kind == KIND_VISIT:
            url = build_visit_record_recap_tab_url(report.entity_id, _VISIT_TABS[report.insight_type])
        elif report.kind == KIND_MEETING:
            url = build_leader_meeting_review_report_url(report.entity_id, report.period_key)
        elif report.kind == KIND_MEETING_EVAL:
            url = build_leader_meeting_cxo_report_url(report.period_key)
        elif report.kind == KIND_REVIEW:
            url = build_review_session_report_url(report.entity_id)
        elif report.kind == KIND_WEEKLY_PLAN:
            url = build_weekly_plan_report_url(
                report.period_key,
                report_type=report.attr("report_type"),
                scope_type=report.attr("scope_type"),
                scope_id=report.entity_id,
            )
        else:
            url = ""
        return with_comment_param(url, comment_id)

    def _meeting_global_access(self, user_id: str) -> bool:
        """角色查询失败时不放开，和 base-api 的口径一致。"""
        if user_id not in self._meeting_global:
            from app.services.oauth_service import oauth_client

            allowed = False
            try:
                found = oauth_client.query_user_roles_and_permissions(user_id=UUID(user_id))
                roles = found.get("roles") if isinstance(found, Mapping) else None
                codes = {
                    _text(role.get("code")).lower() for role in roles or [] if isinstance(role, Mapping)
                }
                allowed = bool(codes & _MEETING_GLOBAL_ROLES)
            except Exception as exc:
                logger.warning("报告评论查询全局角色失败 user_id=%s: %s", user_id, exc)
            self._meeting_global[user_id] = allowed
        return self._meeting_global[user_id]

    def _meeting_visible(self, report: Report, user_id: str) -> bool:
        """base-api：全局角色看全部；否则提交人本人，或负责人是自己、自己负责部门及下级部门的在职成员。"""
        if self._meeting_global_access(user_id):
            return True
        from app.services.leader_meeting_review_actions import _identity_tokens

        oauth_id = self._leader_oauth_id(user_id)
        if not oauth_id:
            return False
        if _identity_tokens(oauth_id) & _identity_tokens(report.attr("created_by")):
            return True
        owner = _identity_tokens(report.attr("owner_id"))
        return bool(owner) and bool(owner & self._meeting_visible_owner_tokens(user_id, oauth_id))

    def _meeting_visible_owner_tokens(self, user_id: str, oauth_id: str) -> set[str]:
        if user_id in self._meeting_owner_tokens:
            return self._meeting_owner_tokens[user_id]
        from app.models.user_department_relation import UserDepartmentRelation
        from app.models.user_profile import UserProfile
        from app.repositories.department_mirror import department_mirror_repo
        from app.services.leader_meeting_review_actions import _identity_tokens

        # user_department_relation.user_id 是本地 users.id，不是 oauth id。
        local_variants = sorted(_identity_tokens(user_id) | {_text(user_id)})
        try:
            roots = {
                _text(dept)
                for dept in self.session.exec(
                    select(UserDepartmentRelation.department_id).where(
                        UserDepartmentRelation.user_id.in_(local_variants),
                        UserDepartmentRelation.is_leader == True,  # noqa: E712
                        UserDepartmentRelation.is_active == True,  # noqa: E712
                    )
                ).all()
                if _text(dept)
            }
            departments: set[str] = set()
            for root in roots:
                departments.update(department_mirror_repo.get_subtree_department_ids(self.session, root))
            members: set[str] = set()
            if departments:
                member_ids = {
                    _text(uid)
                    for uid in self.session.exec(
                        select(UserDepartmentRelation.user_id).where(
                            UserDepartmentRelation.department_id.in_(sorted(departments)),
                            UserDepartmentRelation.is_active == True,  # noqa: E712
                        )
                    ).all()
                    if _text(uid)
                }
                uuids: list[UUID] = []
                for raw in sorted(member_ids):
                    try:
                        uuids.append(UUID(raw))
                    except (TypeError, ValueError):
                        continue
                if uuids:
                    members = {
                        _text(uid)
                        for uid in self.session.exec(
                            select(UserProfile.oauth_user_id).where(
                                UserProfile.user_id.in_(uuids),
                                UserProfile.is_active == True,  # noqa: E712
                            )
                        ).all()
                        if _text(uid)
                    }
        except Exception as exc:
            raise ReportAnnotationUnavailable("读取部门成员失败") from exc
        tokens = _identity_tokens(oauth_id, *members)
        self._meeting_owner_tokens[user_id] = tokens
        return tokens

    def _published_meeting(self, report_id: str) -> Optional[Report]:
        rid = _text(report_id)
        if not rid:
            return None
        if rid not in self._meeting_published:
            found = resolve_reports(self.session, SUBJECT_BI_REPORT, [rid]).get(rid)
            self._meeting_published[rid] = (
                found if found is not None and found.attr("status") == MEETING_PUBLISHED else None
            )
        return self._meeting_published[rid]

    def _meeting_is_published(self, report_id: str) -> bool:
        return self._published_meeting(report_id) is not None

    def _meeting_owner_user_id(self, report: Report) -> str:
        """负责人取 report_metadata.owner_id，缺失时用 created_by。两者都是 oauth id。"""
        from app.services.leader_meeting_review_actions import local_user_id_for_oauth

        oauth_id = report.attr("owner_id") or report.attr("created_by")
        if not oauth_id:
            return ""
        try:
            return local_user_id_for_oauth(self.session, oauth_id)
        except Exception as exc:
            logger.warning("报告评论解析例会负责人失败 report_id=%s: %s", report.entity_id, exc)
            return ""

    def _review_session(self, session_id: str) -> Any:
        if session_id not in self._review_sessions:
            from app.models.crm_review import CRMReviewSession

            try:
                self._review_sessions[session_id] = self.session.exec(
                    select(CRMReviewSession).where(CRMReviewSession.unique_id == session_id)
                ).first()
            except Exception as exc:
                raise ReportAnnotationUnavailable("读取 review session 失败") from exc
        return self._review_sessions[session_id]

    def _review_can_view(self, report: Report, user_id: str) -> bool:
        """与 GET /crm/review/sessions/{id}/cxo-report 相同：按 session 归属部门判断。"""
        review = self._review_session(report.entity_id)
        if review is None:
            return False
        if user_id not in self._review_scopes:
            from app.policies.review_session_access import resolve_review_session_view_scope

            viewer = _as_uuid(user_id)
            try:
                self._review_scopes[user_id] = (
                    resolve_review_session_view_scope(self.session, viewer) if viewer is not None else None
                )
            except Exception as exc:
                logger.warning("报告评论判断 review 权限失败 user_id=%s: %s", user_id, exc)
                self._review_scopes[user_id] = None
        scope = self._review_scopes[user_id]
        return scope is not None and bool(scope.can_access_cxo_report(getattr(review, "department_id", None)))

    def _review_leader_ids(self, report: Report) -> list[str]:
        """部门报告通知该场负责人，公司级报告不通知。"""
        from app.models.crm_review import CRMReviewAttendee
        from app.policies.review_session_access import COMPANY_CXO_DEPARTMENT_ID

        review = self._review_session(report.entity_id)
        if review is None or report.attr("level") == REVIEW_LEVEL_COMPANY:
            return []
        if _text(getattr(review, "department_id", None)) == COMPANY_CXO_DEPARTMENT_ID:
            return []
        try:
            rows = self.session.exec(
                select(CRMReviewAttendee.user_id).where(
                    CRMReviewAttendee.session_id == report.entity_id,
                    CRMReviewAttendee.is_leader == True,  # noqa: E712
                )
            ).all()
        except Exception as exc:
            raise ReportAnnotationUnavailable("读取 review 负责人失败") from exc
        return [_text(uid) for uid in rows if _text(uid)]

    def _weekly_viewer(self, user_id: str) -> Any:
        if user_id not in self._weekly_viewers:
            from app.models.auth import User
            from app.services.crm_weekly_plan_service import build_viewer

            try:
                user = self.session.get(User, UUID(user_id))
            except Exception:
                user = None
            try:
                self._weekly_viewers[user_id] = build_viewer(
                    self.session, user or SimpleNamespace(id=user_id, is_superuser=False)
                )
            except Exception as exc:
                logger.warning("报告评论判断周计划权限失败 user_id=%s: %s", user_id, exc)
                self._weekly_viewers[user_id] = None
        return self._weekly_viewers[user_id]

    def _weekly_can_view(self, report: Report, user_id: str) -> bool:
        """与 GET /crm/weekly-plan/reports 相同；生成失败的报告没有正文。"""
        from app.models.crm_weekly_plan import REPORT_STATUS_FAILED
        from app.services.crm_weekly_plan_report_service import _can_view_scope

        if report.attr("status") == REPORT_STATUS_FAILED:
            return False
        viewer = self._weekly_viewer(user_id)
        if viewer is None:
            return False
        return _can_view_scope(
            viewer,
            scope_type=report.attr("scope_type"),
            scope_id=report.entity_id,
            report_type=report.attr("report_type"),
        )

    def _weekly_leader_ids(self, report: Report) -> list[str]:
        """部门报告通知部门负责人，组织报告不通知。预览版与正式版相同。"""
        from app.models.crm_weekly_plan import REPORT_SCOPE_LEADER
        from app.services.crm_weekly_plan_notify_service import resolve_dept_leaders

        if report.attr("scope_type") != REPORT_SCOPE_LEADER:
            return []
        try:
            leaders = resolve_dept_leaders(self.session, report.entity_id)
        except Exception as exc:
            raise ReportAnnotationUnavailable("读取部门负责人失败") from exc
        return [_text(item.get("user_id")) for item in leaders if _text(item.get("user_id"))]

    def _leader_oauth_id(self, user_id: str) -> str:
        if user_id not in self._leader_oauth:
            from app.services.department_today_highlights import leader_oauth_id

            try:
                self._leader_oauth[user_id] = _text(leader_oauth_id(self.session, user_id))
            except Exception as exc:
                logger.warning("报告评论读取用户 oauth id 失败 user_id=%s: %s", user_id, exc)
                self._leader_oauth[user_id] = ""
        return self._leader_oauth[user_id]

    def _cxo_can_read(self, user_id: str) -> bool:
        if user_id not in self._cxo_readers:
            from app.services.company_today_highlights import company_highlight_viewer_can_read

            try:
                self._cxo_readers[user_id] = bool(company_highlight_viewer_can_read(self.session, user_id))
            except Exception as exc:
                logger.warning("报告评论判断 CXO 今日重点权限失败 user_id=%s: %s", user_id, exc)
                self._cxo_readers[user_id] = False
        return self._cxo_readers[user_id]

    def _visit_record(self, record_id: str) -> Any:
        """拜访记录。查库失败抛 ReportAnnotationUnavailable，不存在返回 None。"""
        if record_id not in self._visit_records:
            from app.models.crm_sales_visit_records import CRMSalesVisitRecord

            try:
                self._visit_records[record_id] = self.session.exec(
                    select(CRMSalesVisitRecord).where(CRMSalesVisitRecord.record_id == record_id)
                ).first()
            except Exception as exc:
                raise ReportAnnotationUnavailable("读取拜访记录失败") from exc
        return self._visit_records[record_id]

    def _safe_visit_record(self, record_id: str) -> Any:
        try:
            return self._visit_record(record_id)
        except ReportAnnotationUnavailable:
            return None

    def _visit_visible_types(self, record_id: str, user_id: str) -> frozenset[str]:
        """当前用户在复盘页上能看到的两份报告的 insight_type。"""
        key = (record_id, user_id)
        if key in self._visit_views:
            return self._visit_views[key]
        from app.services.visit_record_recap import (
            RecapViewContext,
            resolve_recap_entry,
            resolve_viewer_recap,
        )

        record = self._visit_record(record_id)
        visible: frozenset[str] = frozenset()
        viewer = _as_uuid(user_id)
        if record is not None and viewer is not None:
            context = RecapViewContext(self.session, viewer)
            try:
                entry = resolve_recap_entry(self.session, record, viewer, context)
            except Exception as exc:
                logger.warning("报告评论判断拜访复盘权限失败 record_id=%s: %s", record_id, exc)
                entry = None
            if entry is not None and entry.allowed:
                try:
                    resolved = resolve_viewer_recap(
                        self.session,
                        visit_record_id=record_id,
                        recorder_id=getattr(record, "recorder_id", None),
                        viewer_user_id=viewer,
                        is_collaborative_participant=entry.is_collaborator,
                        is_configured_cc=entry.is_cc,
                        can_see_visit=entry.can_see_visit,
                        context=context,
                        strict=True,
                    )
                except Exception as exc:
                    raise ReportAnnotationUnavailable("读取拜访复盘失败") from exc
                if resolved:
                    _view, business, performance = resolved
                    visible = frozenset(
                        _text(item.insight_type).upper() for item in (business, performance) if item is not None
                    )
        self._visit_views[key] = visible
        return visible

    def _scope_name(self, entity_id: str) -> str:
        from app.policies.review_session_access import COMPANY_CXO_DEPARTMENT_ID

        if entity_id == COMPANY_CXO_DEPARTMENT_ID:
            return COMPANY_SCOPE_NAME
        if entity_id not in self._department_names:
            from app.services.company_today_highlights import load_department_names

            names = load_department_names(self.session, [{"entity_id": entity_id}])
            self._department_names[entity_id] = _text(names.get(entity_id))
        return self._department_names[entity_id] or entity_id


def _as_uuid(user_id: Any) -> Optional[UUID]:
    """拜访、review 的权限判断按 UUID 比较当前用户，与对应页面接口传入的 user.id 一致。"""
    try:
        return user_id if isinstance(user_id, UUID) else UUID(_text(user_id))
    except ValueError:
        return None


def _same_user(left: Any, right: Any) -> bool:
    from app.utils.crm_comments import _user_id_key

    a = _user_id_key(left)
    return bool(a) and a == _user_id_key(right)
