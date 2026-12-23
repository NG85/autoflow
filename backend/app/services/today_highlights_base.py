"""Shared pure helpers for sales / department / company today_highlights services."""

from __future__ import annotations

from collections import defaultdict
import json
from typing import Any, Iterable, Mapping, Optional, Sequence

from sqlmodel import Session, select

from app.models.crm_accounts import CRMAccount
from app.models.crm_opportunities import CRMOpportunity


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


def _subject_id(row: Any) -> str:
    return _text(_row_value(row, "subject_id"))


def _group_by_subject(rows: Sequence[Any]) -> dict[str, list[Any]]:
    grouped: dict[str, list[Any]] = defaultdict(list)
    for row in rows:
        subject = _subject_id(row)
        if subject:
            grouped[subject].append(row)
    return grouped


def _section_exit_link(section: Mapping[str, Any]) -> str:
    """正文下唯一出口。一条是「查看」；还有没展开的写成「更多（N）」。"""
    total = len(list(section.get("items") or []))
    url = _text(section.get("url"))
    if total <= 0 or not url:
        return ""
    extra = total - 1
    label = "查看" if extra <= 0 else f"更多（{extra}）"
    return f"[{label}]({url})"


def _aggregate_skip_reason(
    items: Iterable[Mapping[str, Any]],
    success_count: int,
) -> Optional[str]:
    if success_count:
        return None
    reasons = [_text(item.get("skip_reason")) for item in items if item.get("skip_reason")]
    unique = list(dict.fromkeys(reason for reason in reasons if reason))
    if len(unique) == 1:
        return unique[0]
    if unique:
        return "no_deliverable_recipients"
    return "empty_highlights"


def load_account_and_opportunity_names(
    session: Session,
    *,
    account_ids: Iterable[str],
    opportunity_ids: Iterable[str],
) -> tuple[dict[str, str], dict[str, str]]:
    """仅查 unique_id 与名称两列，避免加载完整宽表/JSON 列。"""
    accounts: dict[str, str] = {}
    opportunities: dict[str, str] = {}
    acc_ids = [uid for uid in account_ids if uid]
    opp_ids = [uid for uid in opportunity_ids if uid]
    if acc_ids:
        found = session.exec(
            select(CRMAccount.unique_id, CRMAccount.customer_name).where(
                CRMAccount.unique_id.in_(acc_ids)
            )
        ).all()
        for row in found:
            if isinstance(row, tuple) and len(row) >= 2:
                uid, name = _text(row[0]), _text(row[1])
            else:
                uid = _text(getattr(row, "unique_id", None))
                name = _text(getattr(row, "customer_name", None))
            if uid and name:
                accounts[uid] = name
    if opp_ids:
        found = session.exec(
            select(CRMOpportunity.unique_id, CRMOpportunity.opportunity_name).where(
                CRMOpportunity.unique_id.in_(opp_ids)
            )
        ).all()
        for row in found:
            if isinstance(row, tuple) and len(row) >= 2:
                uid, name = _text(row[0]), _text(row[1])
            else:
                uid = _text(getattr(row, "unique_id", None))
                name = _text(getattr(row, "opportunity_name", None))
            if uid and name:
                opportunities[uid] = name
    return accounts, opportunities
