from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from typing import Optional

from sqlalchemy import case, func, or_
from sqlmodel import Session, select

from app.models.crm_todo_item import CRMTodoItem

from app.core.dialect_sql import upsert_statement

from app.services.crm_sales_task_statistics_service import crm_sales_task_statistics_service
from app.utils.date_utils import beijing_today_date, convert_beijing_date_to_utc_range
from app.utils.uuid6 import uuid7

logger = logging.getLogger(__name__)


_ASSIGNEE_ALL = "__ALL__"
_DEPT_ALL = "__ALL__"
_BATCH_UPSERT_SIZE = 500

_WEEKLY_UPSERT_SQL = upsert_statement(
    "crm_todos_weekly_metrics",
    [
        "id",
        "week_start",
        "week_end",
        "assignee_id",
        "department_id",
        "metric",
        "data_source",
        "value",
    ],
    [
        "week_start",
        "week_end",
        "assignee_id",
        "department_id",
        "metric",
        "data_source",
    ],
    ["value"],
)

_FACT_UPSERT_SQL = upsert_statement(
    "crm_todo_metrics_facts",
    [
        "id",
        "anchor",
        "grain",
        "period_start",
        "period_end",
        "hour_of_day",
        "subject_type",
        "subject_id",
        "data_source",
        "metric",
        "value_int",
    ],
    [
        "anchor",
        "grain",
        "period_start",
        "period_end",
        "hour_of_day",
        "subject_type",
        "subject_id",
        "data_source",
        "metric",
    ],
    ["value_int"],
)


@dataclass
class AssigneeMappingCache:
    """任务级负责人→用户/部门映射缓存，避免重复查 user_profiles 与部门关系。"""

    raw_to_resolved: dict[str, str] = field(default_factory=dict)
    raw_to_dept: dict[str, str] = field(default_factory=dict)
    _known: set[str] = field(default_factory=set)

    def ensure(self, session: Session, owner_keys: list[str]) -> None:
        new_keys = [k for k in owner_keys if k and k not in self._known]
        if not new_keys:
            return
        resolved, dept = crm_sales_task_statistics_service._map_assignee_to_department_id(session, new_keys)  # noqa: SLF001
        self.raw_to_resolved.update(resolved)
        self.raw_to_dept.update(dept)
        self._known.update(new_keys)


def _week_sun_sat_containing(d: date) -> tuple[date, date]:
    # Python weekday: Mon=0..Sun=6
    days_since_sunday = (d.weekday() + 1) % 7
    week_start = d - timedelta(days=days_since_sunday)
    week_end = week_start + timedelta(days=6)
    return week_start, week_end


def _utc_range_for_beijing_date_span(start: date, end: date) -> tuple[datetime, datetime]:
    utc_start = convert_beijing_date_to_utc_range(start.isoformat(), is_start=True)
    utc_end = convert_beijing_date_to_utc_range(end.isoformat(), is_start=False)
    if utc_start is None or utc_end is None:
        raise ValueError(f"Invalid date span: {start}~{end}")
    return utc_start, utc_end


@dataclass
class TodoMetricsWindows:
    week_starts: list[date]


def default_todo_metrics_windows() -> TodoMetricsWindows:
    today = beijing_today_date()
    this_week_start, _ = _week_sun_sat_containing(today)
    prev_week_start = this_week_start - timedelta(days=7)
    return TodoMetricsWindows(week_starts=[prev_week_start, this_week_start])


def _cell(row, name: str, index: int):
    if hasattr(row, "_mapping") and name in row._mapping:
        return row._mapping[name]
    if hasattr(row, name):
        return getattr(row, name)
    try:
        return row[index]
    except (IndexError, KeyError, TypeError):
        return None


def _resolve_assignees(
    session: Session,
    owner_keys: list[str],
    mapping_cache: AssigneeMappingCache | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    if mapping_cache is not None:
        mapping_cache.ensure(session, owner_keys)
        return mapping_cache.raw_to_resolved, mapping_cache.raw_to_dept
    return crm_sales_task_statistics_service._map_assignee_to_department_id(session, owner_keys)  # noqa: SLF001


class CRMTodoMetricsService:
    """
    crm_todo_items rebuild 族指标（阶段 B 默认停写）。

    定时路径已退役；方法保留供紧急补跑，需显式打开：
    - write_weekly：写 crm_todos_weekly_metrics（rebuild 族）
    - write_assignee_facts / write_company_facts：写 crm_todo_metrics_facts

    公司级 facts 与推送族 weekly（completed/overdue/...）主路径均在 metrics-export；
    crm_sales_task_statistics_service.persist_weekly_user_metrics 仅保留紧急补跑。
    """

    @staticmethod
    def _weekly_row(
        week_start: date,
        week_end: date,
        assignee_id: str,
        department_id: str,
        metric: str,
        data_source: str,
        value: int,
    ) -> dict:
        return {
            "id": uuid7().hex.replace("-", ""),
            "week_start": week_start,
            "week_end": week_end,
            "assignee_id": assignee_id,
            "department_id": department_id,
            "metric": metric,
            "data_source": data_source,
            "value": int(value or 0),
        }

    @staticmethod
    def _fact_row(
        *,
        anchor: str,
        grain: str,
        period_start: date,
        period_end: date,
        hour_of_day: int,
        subject_type: str,
        subject_id: str,
        data_source: str,
        metric: str,
        value_int: int,
    ) -> dict:
        return {
            "id": uuid7().hex.replace("-", ""),
            "anchor": anchor,
            "grain": grain,
            "period_start": period_start,
            "period_end": period_end,
            "hour_of_day": int(hour_of_day or 0),
            "subject_type": subject_type,
            "subject_id": subject_id,
            "data_source": data_source,
            "metric": metric,
            "value_int": int(value_int or 0),
        }

    def _execute_batch_upsert(self, session: Session, sql, rows: list[dict]) -> int:
        if not rows:
            return 0
        conn = session.connection()
        for i in range(0, len(rows), _BATCH_UPSERT_SIZE):
            conn.execute(sql, rows[i : i + _BATCH_UPSERT_SIZE])
        return len(rows)

    def _batch_upsert_weekly_metrics(self, session: Session, rows: list[dict]) -> int:
        return self._execute_batch_upsert(session, _WEEKLY_UPSERT_SQL, rows)

    def _batch_upsert_fact_metrics(self, session: Session, rows: list[dict]) -> int:
        return self._execute_batch_upsert(session, _FACT_UPSERT_SQL, rows)

    def rebuild_weekly_manual_created(
        self,
        session: Session,
        week_start: date,
        week_end: date,
        *,
        mapping_cache: AssigneeMappingCache | None = None,
        write_weekly: bool = False,
        write_assignee_facts: bool = False,
        write_company_facts: bool = False,
    ) -> dict[str, int]:
        """
        每周自创建任务数（按创建时间落周）。阶段 B 默认不落库。
        """
        if not (write_weekly or write_assignee_facts or write_company_facts):
            return {"rows": 0}

        utc_start, utc_end = _utc_range_for_beijing_date_span(week_start, week_end)

        rows = session.exec(
            select(
                CRMTodoItem.owner_id,
                CRMTodoItem.owner_name,
                func.count().label("cnt"),
            )
            .where(
                CRMTodoItem.data_source == "MANUAL",
                CRMTodoItem.is_deleted == False,  # noqa: E712
                CRMTodoItem.create_time.isnot(None),
                CRMTodoItem.create_time >= utc_start,
                CRMTodoItem.create_time <= utc_end,
            )
            .group_by(CRMTodoItem.owner_id, CRMTodoItem.owner_name)
        ).all()

        assignee_ids: list[str] = []
        key_rows: list[tuple[str, int]] = []
        for r in rows:
            owner_id = str(getattr(r, "owner_id", None) or (r[0] if len(r) > 0 else "") or "").strip()
            owner_name = str(getattr(r, "owner_name", None) or (r[1] if len(r) > 1 else "") or "").strip()
            cnt = int(getattr(r, "cnt", None) or (r[2] if len(r) > 2 else 0) or 0)
            assignee_id = owner_id or owner_name
            if not assignee_id:
                continue
            assignee_ids.append(assignee_id)
            key_rows.append((assignee_id, cnt))

        raw_to_resolved, raw_to_dept = _resolve_assignees(session, assignee_ids, mapping_cache)

        weekly_rows: list[dict] = []
        fact_rows: list[dict] = []
        total_company = 0
        for raw_assignee_id, cnt in key_rows:
            resolved = raw_to_resolved.get(raw_assignee_id, raw_assignee_id)
            dept = raw_to_dept.get(raw_assignee_id, "UNKNOWN")
            if write_weekly:
                weekly_rows.append(
                    self._weekly_row(
                        week_start,
                        week_end,
                        assignee_id=resolved,
                        department_id=dept,
                        metric="tasks_created_manual",
                        data_source="MANUAL",
                        value=cnt,
                    )
                )
            if write_assignee_facts:
                fact_rows.append(
                    self._fact_row(
                        anchor="created",
                        grain="week",
                        period_start=week_start,
                        period_end=week_end,
                        hour_of_day=0,
                        subject_type="assignee",
                        subject_id=resolved,
                        data_source="MANUAL",
                        metric="tasks_created_manual",
                        value_int=int(cnt or 0),
                    )
                )
            total_company += int(cnt)

        if write_weekly:
            weekly_rows.append(
                self._weekly_row(
                    week_start,
                    week_end,
                    assignee_id=_ASSIGNEE_ALL,
                    department_id=_DEPT_ALL,
                    metric="tasks_created_manual",
                    data_source="MANUAL",
                    value=total_company,
                )
            )
        if write_company_facts:
            fact_rows.append(
                self._fact_row(
                    anchor="created",
                    grain="week",
                    period_start=week_start,
                    period_end=week_end,
                    hour_of_day=0,
                    subject_type="company",
                    subject_id=_ASSIGNEE_ALL,
                    data_source="MANUAL",
                    metric="tasks_created_manual",
                    value_int=int(total_company or 0),
                )
            )

        written = self._batch_upsert_weekly_metrics(session, weekly_rows) + self._batch_upsert_fact_metrics(session, fact_rows)
        return {"rows": written}

    def rebuild_weekly_completed_by_due_date(
        self,
        session: Session,
        week_start: date,
        week_end: date,
        *,
        include_sources: Optional[list[str]] = None,
        mapping_cache: AssigneeMappingCache | None = None,
        write_assignee_facts: bool = False,
        write_company_facts: bool = False,
    ) -> dict[str, int]:
        """
        每周任务完成数：due_date 落周内且 status=COMPLETED。
        阶段 B 默认不落库；紧急补跑可打开 assignee/company facts。
        """
        if not (write_assignee_facts or write_company_facts):
            return {"rows": 0}

        sources = include_sources or ["MANUAL", "AI_EXTRACTION", "PIPELINE_PLAYBOOK"]
        rows = session.exec(
            select(
                CRMTodoItem.owner_id,
                CRMTodoItem.owner_name,
                CRMTodoItem.data_source,
                func.count().label("cnt"),
            )
            .where(
                CRMTodoItem.data_source.isnot(None),
                CRMTodoItem.is_deleted == False,  # noqa: E712
                CRMTodoItem.data_source.in_(sources),
                CRMTodoItem.status == "COMPLETED",
                CRMTodoItem.due_date.isnot(None),
                CRMTodoItem.due_date >= week_start,
                CRMTodoItem.due_date <= week_end,
                or_(CRMTodoItem.owner_id.isnot(None), CRMTodoItem.owner_name.isnot(None)),
            )
            .group_by(CRMTodoItem.owner_id, CRMTodoItem.owner_name, CRMTodoItem.data_source)
        ).all()

        # owner_key -> data_source -> cnt
        per_owner: dict[str, dict[str, int]] = {}
        owner_keys: list[str] = []
        for r in rows:
            owner_id = str(getattr(r, "owner_id", None) or (r[0] if len(r) > 0 else "") or "").strip()
            owner_name = str(getattr(r, "owner_name", None) or (r[1] if len(r) > 1 else "") or "").strip()
            ds = str(getattr(r, "data_source", None) or (r[2] if len(r) > 2 else "") or "").strip()
            cnt = int(getattr(r, "cnt", None) or (r[3] if len(r) > 3 else 0) or 0)
            if ds not in sources:
                continue
            key = owner_id or owner_name
            if not key:
                continue
            if key not in per_owner:
                per_owner[key] = {}
                owner_keys.append(key)
            per_owner[key][ds] = per_owner[key].get(ds, 0) + cnt

        raw_to_resolved, _raw_to_dept = _resolve_assignees(session, owner_keys, mapping_cache)

        fact_rows: list[dict] = []
        company_by_source = {ds: 0 for ds in sources}

        for raw_owner, ds_map in per_owner.items():
            resolved = raw_to_resolved.get(raw_owner, raw_owner)
            total_owner = 0
            for ds in sources:
                v = int(ds_map.get(ds, 0))
                total_owner += v
                company_by_source[ds] += v
                if write_assignee_facts:
                    fact_rows.append(
                        self._fact_row(
                            anchor="due_week",
                            grain="week",
                            period_start=week_start,
                            period_end=week_end,
                            hour_of_day=0,
                            subject_type="assignee",
                            subject_id=resolved,
                            data_source=ds,
                            metric="tasks_completed_by_due_date",
                            value_int=v,
                        )
                    )

            if write_assignee_facts:
                fact_rows.append(
                    self._fact_row(
                        anchor="due_week",
                        grain="week",
                        period_start=week_start,
                        period_end=week_end,
                        hour_of_day=0,
                        subject_type="assignee",
                        subject_id=resolved,
                        data_source="__ALL__",
                        metric="tasks_completed_by_due_date",
                        value_int=int(total_owner),
                    )
                )

        if write_company_facts:
            company_total = 0
            for ds in sources:
                v = int(company_by_source.get(ds, 0))
                company_total += v
                fact_rows.append(
                    self._fact_row(
                        anchor="due_week",
                        grain="week",
                        period_start=week_start,
                        period_end=week_end,
                        hour_of_day=0,
                        subject_type="company",
                        subject_id=_ASSIGNEE_ALL,
                        data_source=ds,
                        metric="tasks_completed_by_due_date",
                        value_int=v,
                    )
                )

            fact_rows.append(
                self._fact_row(
                    anchor="due_week",
                    grain="week",
                    period_start=week_start,
                    period_end=week_end,
                    hour_of_day=0,
                    subject_type="company",
                    subject_id=_ASSIGNEE_ALL,
                    data_source="__ALL__",
                    metric="tasks_completed_by_due_date",
                    value_int=int(company_total),
                )
            )

        written = self._batch_upsert_fact_metrics(session, fact_rows)
        return {"rows": written}

    def rebuild_weekly_due_week_status_distribution(
        self,
        session: Session,
        week_start: date,
        week_end: date,
        *,
        mapping_cache: AssigneeMappingCache | None = None,
        write_assignee_facts: bool = False,
        write_company_facts: bool = False,
    ) -> dict[str, int]:
        """
        due_date 落周内按 status 分桶 + 总量。阶段 B 默认不落库。
        """
        if not (write_assignee_facts or write_company_facts):
            return {"rows": 0}

        statuses = ["PENDING", "IN_PROGRESS", "COMPLETED", "CANCELLED"]
        rows = session.exec(
            select(
                CRMTodoItem.owner_id,
                CRMTodoItem.owner_name,
                CRMTodoItem.status,
                func.count().label("cnt"),
            )
            .where(
                CRMTodoItem.data_source.isnot(None),
                CRMTodoItem.is_deleted == False,  # noqa: E712
                CRMTodoItem.due_date.isnot(None),
                CRMTodoItem.due_date >= week_start,
                CRMTodoItem.due_date <= week_end,
                CRMTodoItem.status.isnot(None),
                CRMTodoItem.status.in_(statuses),
                or_(CRMTodoItem.owner_id.isnot(None), CRMTodoItem.owner_name.isnot(None)),
            )
            .group_by(CRMTodoItem.owner_id, CRMTodoItem.owner_name, CRMTodoItem.status)
        ).all()

        # owner_key -> status -> cnt
        per_owner: dict[str, dict[str, int]] = {}
        owner_keys: list[str] = []
        for r in rows:
            owner_id = str(getattr(r, "owner_id", None) or (r[0] if len(r) > 0 else "") or "").strip()
            owner_name = str(getattr(r, "owner_name", None) or (r[1] if len(r) > 1 else "") or "").strip()
            st = str(_cell(r, "status", 2) or "").strip().upper()
            cnt = int(getattr(r, "cnt", None) or (r[3] if len(r) > 3 else 0) or 0)
            if st not in statuses:
                continue
            key = owner_id or owner_name
            if not key:
                continue
            if key not in per_owner:
                per_owner[key] = {}
                owner_keys.append(key)
            per_owner[key][st] = per_owner[key].get(st, 0) + cnt

        raw_to_resolved, _ = _resolve_assignees(session, owner_keys, mapping_cache)

        fact_rows: list[dict] = []
        company_by_status = {st: 0 for st in statuses}

        for raw_owner, st_map in per_owner.items():
            resolved = raw_to_resolved.get(raw_owner, raw_owner)
            total_owner = 0
            for st in statuses:
                v = int(st_map.get(st, 0))
                total_owner += v
                company_by_status[st] += v
                if write_assignee_facts:
                    fact_rows.append(
                        self._fact_row(
                            anchor="due_week",
                            grain="week",
                            period_start=week_start,
                            period_end=week_end,
                            hour_of_day=0,
                            subject_type="assignee",
                            subject_id=resolved,
                            data_source="",
                            metric=f"tasks_by_due_week_status_{st.lower()}",
                            value_int=v,
                        )
                    )
            if write_assignee_facts:
                fact_rows.append(
                    self._fact_row(
                        anchor="due_week",
                        grain="week",
                        period_start=week_start,
                        period_end=week_end,
                        hour_of_day=0,
                        subject_type="assignee",
                        subject_id=resolved,
                        data_source="",
                        metric="tasks_by_due_week_total",
                        value_int=int(total_owner),
                    )
                )

        if write_company_facts:
            company_total = sum(company_by_status.get(st, 0) for st in statuses)
            for st in statuses:
                fact_rows.append(
                    self._fact_row(
                        anchor="due_week",
                        grain="week",
                        period_start=week_start,
                        period_end=week_end,
                        hour_of_day=0,
                        subject_type="company",
                        subject_id=_ASSIGNEE_ALL,
                        data_source="",
                        metric=f"tasks_by_due_week_status_{st.lower()}",
                        value_int=int(company_by_status.get(st, 0)),
                    )
                )
            fact_rows.append(
                self._fact_row(
                    anchor="due_week",
                    grain="week",
                    period_start=week_start,
                    period_end=week_end,
                    hour_of_day=0,
                    subject_type="company",
                    subject_id=_ASSIGNEE_ALL,
                    data_source="",
                    metric="tasks_by_due_week_total",
                    value_int=int(company_total),
                )
            )

        written = self._batch_upsert_fact_metrics(session, fact_rows)
        return {"rows": written}

    def rebuild_stock_metrics_for_week(
        self,
        session: Session,
        week_start: date,
        week_end: date,
        *,
        mapping_cache: AssigneeMappingCache | None = None,
        write_weekly: bool = False,
        write_assignee_facts: bool = False,
        write_company_facts: bool = False,
    ) -> dict[str, int]:
        """
        存量类指标（no_due_date_stock / status_*）。阶段 B 默认不落库。
        """
        if not (write_weekly or write_assignee_facts or write_company_facts):
            return {"rows": 0}

        statuses = ["PENDING", "IN_PROGRESS", "COMPLETED", "CANCELLED"]

        # 一次扫描同时产出 no_due_date 存量与全量 status 分布
        rows = session.exec(
            select(
                CRMTodoItem.owner_id,
                CRMTodoItem.owner_name,
                CRMTodoItem.status,
                func.sum(case((CRMTodoItem.due_date.is_(None), 1), else_=0)).label("no_due_cnt"),
                func.count().label("status_cnt"),
            )
            .where(
                CRMTodoItem.data_source.isnot(None),
                CRMTodoItem.is_deleted == False,  # noqa: E712
                CRMTodoItem.status.isnot(None),
                or_(CRMTodoItem.owner_id.isnot(None), CRMTodoItem.owner_name.isnot(None)),
            )
            .group_by(CRMTodoItem.owner_id, CRMTodoItem.owner_name, CRMTodoItem.status)
        ).all()

        per_owner_due_null: dict[str, dict[str, int]] = {}
        per_owner_status: dict[str, dict[str, int]] = {}
        owner_keys: list[str] = []
        seen_owners: set[str] = set()
        for r in rows:
            owner_id = str(getattr(r, "owner_id", None) or (r[0] if len(r) > 0 else "") or "").strip()
            owner_name = str(getattr(r, "owner_name", None) or (r[1] if len(r) > 1 else "") or "").strip()
            st = str(_cell(r, "status", 2) or "").strip().upper()
            no_due_cnt = int(getattr(r, "no_due_cnt", None) or (r[3] if len(r) > 3 else 0) or 0)
            status_cnt = int(getattr(r, "status_cnt", None) or (r[4] if len(r) > 4 else 0) or 0)
            if st not in statuses:
                continue
            key = owner_id or owner_name
            if not key:
                continue
            if key not in seen_owners:
                seen_owners.add(key)
                owner_keys.append(key)
            if no_due_cnt:
                per_owner_due_null.setdefault(key, {})
                per_owner_due_null[key][st] = per_owner_due_null[key].get(st, 0) + no_due_cnt
            if status_cnt:
                per_owner_status.setdefault(key, {})
                per_owner_status[key][st] = per_owner_status[key].get(st, 0) + status_cnt

        raw_to_resolved, raw_to_dept = _resolve_assignees(session, owner_keys, mapping_cache)

        weekly_rows: list[dict] = []
        fact_rows: list[dict] = []

        company_totals_by_status = {st: 0 for st in statuses}
        company_no_due_total = 0
        for raw_owner, st_map in per_owner_due_null.items():
            resolved = raw_to_resolved.get(raw_owner, raw_owner)
            dept = raw_to_dept.get(raw_owner, "UNKNOWN")

            total_for_owner = 0
            for st in statuses:
                cnt = int(st_map.get(st, 0))
                total_for_owner += cnt
                company_totals_by_status[st] += cnt
                if write_weekly:
                    weekly_rows.append(
                        self._weekly_row(
                            week_start,
                            week_end,
                            assignee_id=resolved,
                            department_id=dept,
                            metric=f"no_due_date_stock_{st.lower()}",
                            data_source="",
                            value=cnt,
                        )
                    )
                if write_assignee_facts:
                    fact_rows.append(
                        self._fact_row(
                            anchor="stock",
                            grain="week",
                            period_start=week_start,
                            period_end=week_end,
                            hour_of_day=0,
                            subject_type="assignee",
                            subject_id=resolved,
                            data_source="",
                            metric=f"no_due_date_stock_{st.lower()}",
                            value_int=cnt,
                        )
                    )

            company_no_due_total += total_for_owner
            if write_weekly:
                weekly_rows.append(
                    self._weekly_row(
                        week_start,
                        week_end,
                        assignee_id=resolved,
                        department_id=dept,
                        metric="no_due_date_stock_total",
                        data_source="",
                        value=total_for_owner,
                    )
                )
            if write_assignee_facts:
                fact_rows.append(
                    self._fact_row(
                        anchor="stock",
                        grain="week",
                        period_start=week_start,
                        period_end=week_end,
                        hour_of_day=0,
                        subject_type="assignee",
                        subject_id=resolved,
                        data_source="",
                        metric="no_due_date_stock_total",
                        value_int=int(total_for_owner),
                    )
                )

        for st in statuses:
            if write_weekly:
                weekly_rows.append(
                    self._weekly_row(
                        week_start,
                        week_end,
                        assignee_id=_ASSIGNEE_ALL,
                        department_id=_DEPT_ALL,
                        metric=f"no_due_date_stock_{st.lower()}",
                        data_source="",
                        value=int(company_totals_by_status[st]),
                    )
                )
            if write_company_facts:
                fact_rows.append(
                    self._fact_row(
                        anchor="stock",
                        grain="week",
                        period_start=week_start,
                        period_end=week_end,
                        hour_of_day=0,
                        subject_type="company",
                        subject_id=_ASSIGNEE_ALL,
                        data_source="",
                        metric=f"no_due_date_stock_{st.lower()}",
                        value_int=int(company_totals_by_status[st]),
                    )
                )

        if write_weekly:
            weekly_rows.append(
                self._weekly_row(
                    week_start,
                    week_end,
                    assignee_id=_ASSIGNEE_ALL,
                    department_id=_DEPT_ALL,
                    metric="no_due_date_stock_total",
                    data_source="",
                    value=int(company_no_due_total),
                )
            )
        if write_company_facts:
            fact_rows.append(
                self._fact_row(
                    anchor="stock",
                    grain="week",
                    period_start=week_start,
                    period_end=week_end,
                    hour_of_day=0,
                    subject_type="company",
                    subject_id=_ASSIGNEE_ALL,
                    data_source="",
                    metric="no_due_date_stock_total",
                    value_int=int(company_no_due_total),
                )
            )

        company_status_totals = {st: 0 for st in statuses}
        for raw_owner in owner_keys:
            st_map = per_owner_status.get(raw_owner, {})
            if not st_map:
                continue
            resolved = raw_to_resolved.get(raw_owner, raw_owner)
            dept = raw_to_dept.get(raw_owner, "UNKNOWN")
            for st in statuses:
                cnt = int(st_map.get(st, 0))
                if write_weekly:
                    weekly_rows.append(
                        self._weekly_row(
                            week_start,
                            week_end,
                            assignee_id=resolved,
                            department_id=dept,
                            metric=f"status_{st.lower()}",
                            data_source="",
                            value=cnt,
                        )
                    )
                if write_assignee_facts:
                    fact_rows.append(
                        self._fact_row(
                            anchor="stock",
                            grain="week",
                            period_start=week_start,
                            period_end=week_end,
                            hour_of_day=0,
                            subject_type="assignee",
                            subject_id=resolved,
                            data_source="",
                            metric=f"status_{st.lower()}",
                            value_int=cnt,
                        )
                    )
                company_status_totals[st] += cnt

        for st in statuses:
            if write_weekly:
                weekly_rows.append(
                    self._weekly_row(
                        week_start,
                        week_end,
                        assignee_id=_ASSIGNEE_ALL,
                        department_id=_DEPT_ALL,
                        metric=f"status_{st.lower()}",
                        data_source="",
                        value=int(company_status_totals[st]),
                    )
                )
            if write_company_facts:
                fact_rows.append(
                    self._fact_row(
                        anchor="stock",
                        grain="week",
                        period_start=week_start,
                        period_end=week_end,
                        hour_of_day=0,
                        subject_type="company",
                        subject_id=_ASSIGNEE_ALL,
                        data_source="",
                        metric=f"status_{st.lower()}",
                        value_int=int(company_status_totals[st]),
                    )
                )

        written = self._batch_upsert_weekly_metrics(session, weekly_rows) + self._batch_upsert_fact_metrics(session, fact_rows)
        return {"rows": written}

    def _count_no_due_by_source(self, session: Session, sources: list[str]) -> dict[str, int]:
        rows = session.exec(
            select(
                CRMTodoItem.data_source,
                func.count().label("cnt"),
            )
            .where(
                CRMTodoItem.data_source.isnot(None),
                CRMTodoItem.is_deleted == False,  # noqa: E712
                CRMTodoItem.due_date.is_(None),
                CRMTodoItem.data_source.in_(sources),
            )
            .group_by(CRMTodoItem.data_source)
        ).all()
        by_source: dict[str, int] = {}
        for row in rows:
            source = str(_cell(row, "data_source", 0) or "").strip()
            count = int(_cell(row, "cnt", 1) or 0)
            if source:
                by_source[source] = count
        return by_source

    def persist_company_no_due_date_stock_by_source(
        self,
        session: Session,
        week_start: date,
        week_end: date,
        *,
        include_sources: Optional[list[str]] = None,
    ) -> dict[str, int]:
        """
        公司级：due_date IS NULL 的存量快照（按 data_source 三条线）→ 仅写 weekly 表。

        company facts 由 metrics-export 固化。
        口径：
        - 截止到统计任务执行时刻的现存量（不做 as-of 时间过滤）
        - status 不过滤（PENDING/IN_PROGRESS/COMPLETED/CANCELLED 全包含）
        """
        sources = include_sources or ["MANUAL", "AI_EXTRACTION", "PIPELINE_PLAYBOOK"]

        by_source = self._count_no_due_by_source(session, sources)

        weekly_rows: list[dict] = []
        for ds in sources:
            value = int(by_source.get(ds, 0))
            weekly_rows.append(
                self._weekly_row(
                    week_start,
                    week_end,
                    assignee_id=_ASSIGNEE_ALL,
                    department_id=_DEPT_ALL,
                    metric="no_due_date_stock_total",
                    data_source=ds,
                    value=value,
                )
            )

        written = self._batch_upsert_weekly_metrics(session, weekly_rows)
        return {"rows": written}

    def persist_company_no_due_date_stock_by_source_to_facts(
        self,
        session: Session,
        *,
        grain: str,
        period_start: date,
        period_end: date,
        hour_of_day: int = 0,
        include_sources: Optional[list[str]] = None,
    ) -> dict[str, int]:
        """
        写入 crm_todo_metrics_facts：公司级 due_date IS NULL 存量快照（按 data_source 三条线）。

        阶段 A 后主路径在 metrics-export；本方法仅保留紧急补跑。
        - anchor 固定为 stock
        - metric 固定为 no_due_date_stock_total
        """
        sources = include_sources or ["MANUAL", "AI_EXTRACTION", "PIPELINE_PLAYBOOK"]

        by_source = self._count_no_due_by_source(session, sources)

        fact_rows: list[dict] = []
        for ds in sources:
            value = int(by_source.get(ds, 0))
            fact_rows.append(
                self._fact_row(
                    anchor="stock",
                    grain=grain,
                    period_start=period_start,
                    period_end=period_end,
                    hour_of_day=hour_of_day,
                    subject_type="company",
                    subject_id=_ASSIGNEE_ALL,
                    data_source=ds,
                    metric="no_due_date_stock_total",
                    value_int=value,
                )
            )

        written = self._batch_upsert_fact_metrics(session, fact_rows)
        return {"rows": written}


crm_todo_metrics_service = CRMTodoMetricsService()

