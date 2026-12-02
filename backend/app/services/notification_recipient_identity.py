"""个人推送按人去重：一人只收一份，发到最新绑定的可推送账号。"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple
from uuid import UUID

from sqlalchemy import or_
from sqlmodel import Session, select

from app.models.user_oauth_account import (
    UserOAuthAccount,
    oauth_push_receive_id,
    select_latest_oauth_account,
)

logger = logging.getLogger(__name__)


def _parse_user_id(recipient: Dict[str, Any]) -> Optional[UUID]:
    raw = recipient.get("user_id") or recipient.get("userId")
    if not raw:
        return None
    try:
        return UUID(str(raw))
    except (TypeError, ValueError):
        return None


def _user_ids_by_receive_id(
    db_session: Session, recipients: Sequence[Dict[str, Any]]
) -> Dict[Tuple[str, str], UUID]:
    wanted = {
        (str(r.get("platform") or ""), str(r.get("open_id") or ""))
        for r in recipients
        if r.get("platform") and r.get("open_id")
    }
    if not wanted:
        return {}
    receive_ids = sorted({receive_id for _, receive_id in wanted})
    rows = db_session.exec(
        select(UserOAuthAccount).where(
            or_(
                UserOAuthAccount.open_id.in_(receive_ids),
                UserOAuthAccount.user_id_in_platform.in_(receive_ids),
                UserOAuthAccount.union_id.in_(receive_ids),
            )
        )
    ).all()
    found: Dict[Tuple[str, str], set] = {}
    for row in rows:
        for receive_id in (row.open_id, row.user_id_in_platform, row.union_id):
            key = (str(row.provider or ""), str(receive_id or ""))
            if key in wanted:
                found.setdefault(key, set()).add(row.user_id)
    return {key: next(iter(uids)) for key, uids in found.items() if len(uids) == 1}


def _latest_accounts(
    db_session: Session,
    user_ids: Iterable[UUID],
    is_supported: Callable[[str], bool],
) -> Dict[UUID, UserOAuthAccount]:
    ids = list(dict.fromkeys(user_ids))
    if not ids:
        return {}
    rows = db_session.exec(
        select(UserOAuthAccount).where(UserOAuthAccount.user_id.in_(ids))
    ).all()
    by_user: Dict[UUID, List[UserOAuthAccount]] = {}
    for row in rows:
        if row.provider and is_supported(row.provider):
            by_user.setdefault(row.user_id, []).append(row)
    latest: Dict[UUID, UserOAuthAccount] = {}
    for uid, accounts in by_user.items():
        account = select_latest_oauth_account(accounts)
        if account is not None and oauth_push_receive_id(account):
            latest[uid] = account
    return latest


def collapse_to_latest_platform(
    db_session: Session,
    recipients: Iterable[Dict[str, Any]],
    *,
    is_supported: Callable[[str], bool],
    priority: Optional[Mapping[str, int]] = None,
) -> List[Dict[str, Any]]:
    """同一 user_id 只留一条，改投到此人最新绑定且当前可推送的账号。

    priority 是身份到序号的映射，同一人命中多个身份时保留序号小的那条；未列出的身份排在最后。
    没有 user_id 且按收件人 ID 也查不到本地账号的，按 (platform, open_id) 去重后原样保留。
    此人没有可推送账号时保留原条目，交给后续发送按原平台处理。
    """
    items = [dict(r) for r in recipients or [] if isinstance(r, dict)]
    if not items:
        return []
    rank = priority or {}
    last = max(rank.values(), default=0) + 1
    ordered = sorted(
        enumerate(items),
        key=lambda pair: (rank.get(pair[1].get("type"), last), pair[0]),
    )

    unresolved = [r for r in items if _parse_user_id(r) is None]
    by_receive_id = _user_ids_by_receive_id(db_session, unresolved) if unresolved else {}

    def resolve(recipient: Dict[str, Any]) -> Optional[UUID]:
        uid = _parse_user_id(recipient)
        if uid is not None:
            return uid
        key = (str(recipient.get("platform") or ""), str(recipient.get("open_id") or ""))
        return by_receive_id.get(key)

    resolved = [(recipient, resolve(recipient)) for _, recipient in ordered]
    latest = _latest_accounts(
        db_session, (uid for _, uid in resolved if uid is not None), is_supported
    )

    out: List[Dict[str, Any]] = []
    seen_users: set = set()
    seen_targets: set = set()
    for recipient, uid in resolved:
        if uid is not None:
            if uid in seen_users:
                logger.info(
                    "Skip duplicate recipient user_id=%s type=%s platform=%s",
                    uid,
                    recipient.get("type"),
                    recipient.get("platform"),
                )
                continue
            seen_users.add(uid)
            account = latest.get(uid)
            if account is not None:
                recipient["platform"] = account.provider
                recipient["open_id"] = oauth_push_receive_id(account)
            if not recipient.get("user_id"):
                recipient["user_id"] = str(uid)
        target = (recipient.get("platform"), recipient.get("open_id"))
        if target in seen_targets:
            continue
        seen_targets.add(target)
        out.append(recipient)
    return out
