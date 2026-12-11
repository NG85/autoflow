"""Aldebaran 待办提案 create / update / accept。

三条都转发当前用户的登录态：优先 Authorization，否则用 oauth cookie。
"""

from __future__ import annotations

import logging
from typing import Any, Mapping, Sequence

import requests

from app.auth.oauth_cookies import get_oauth_access_token_from_request
from app.core.config import settings

logger = logging.getLogger(__name__)

_TIMEOUT_SECONDS = 30


class TodoProposalError(Exception):
    """提案接口调用失败。调用方不要据此改抽取状态。"""


class ProposalAuthError(TodoProposalError):
    """缺少用户登录态。采纳和转任务都需要。"""


def authorization_from_request(request) -> str:
    """用户 Bearer。请求头优先，否则用 oauth cookie。"""
    header = ""
    headers = getattr(request, "headers", None)
    if headers is not None:
        header = str(headers.get("authorization") or "").strip()
    if header:
        return header
    token = get_oauth_access_token_from_request(request)
    if token:
        return f"Bearer {token}"
    raise ProposalAuthError("未登录")


def optional_authorization_from_request(request) -> str:
    """列表挂载提案用：拿不到登录态时返回空串，不抛错。"""
    try:
        return authorization_from_request(request)
    except ProposalAuthError:
        return ""


def create_todo_proposals(
    items: Sequence[Mapping[str, Any]],
    *,
    authorization: str,
) -> dict[str, Any]:
    """POST /api/v1/todo-proposals/create。返回 data。"""
    return _post("create", {"items": list(items)}, authorization=authorization)


def query_todo_proposals(
    payload: Mapping[str, Any],
    *,
    authorization: str,
) -> dict[str, Any]:
    """POST /api/v1/todo-proposals/query。按 source_ref_ids 等条件查提案。"""
    return _post("query", dict(payload), authorization=authorization)


def update_todo_proposals(
    items: Sequence[Mapping[str, Any]],
    *,
    authorization: str,
) -> dict[str, Any]:
    """POST /api/v1/todo-proposals/update。只改仍处于候选的提案。"""
    return _post("update", {"items": list(items)}, authorization=authorization)


def accept_todo_proposals(
    items: Sequence[Mapping[str, Any]],
    *,
    authorization: str,
) -> dict[str, Any]:
    """POST /api/v1/todo-proposals/accept。返回 data。"""
    return _post("accept", {"items": list(items)}, authorization=authorization)


def _post(
    action: str,
    payload: Mapping[str, Any],
    *,
    authorization: str,
) -> dict[str, Any]:
    token = str(authorization or "").strip()
    if not token:
        raise ProposalAuthError("未登录")
    base = str(settings.ALDEBARAN_BASE_URL or "").rstrip("/")
    url = f"{base}/api/v1/todo-proposals/{action}"
    headers = {"Content-Type": "application/json", "Authorization": token}
    try:
        response = requests.post(url, json=dict(payload), headers=headers, timeout=_TIMEOUT_SECONDS)
    except requests.RequestException as exc:
        logger.warning("todo proposal %s request failed: %s", action, exc)
        raise TodoProposalError("提案服务暂时不可用") from exc
    try:
        body = response.json()
    except ValueError as exc:
        logger.warning("todo proposal %s returned non-json status=%s", action, response.status_code)
        raise TodoProposalError("提案服务返回无法解析") from exc
    if response.status_code >= 400 or _failed_envelope(body):
        message = _error_message(body) or f"提案服务返回 {response.status_code}"
        logger.warning("todo proposal %s failed status=%s message=%s", action, response.status_code, message)
        raise TodoProposalError(message)
    data = body.get("data") if isinstance(body, Mapping) else None
    return data if isinstance(data, dict) else {}


def _failed_envelope(body: Any) -> bool:
    if not isinstance(body, Mapping):
        return True
    status = str(body.get("status") or "").strip().lower()
    if status in {"err", "error", "failed"}:
        return True
    code = body.get("code")
    if code not in (None, 0, "0") and status not in {"success", "ok"}:
        return True
    return False


def _error_message(body: Any) -> str:
    if not isinstance(body, Mapping):
        return ""
    for key in ("message", "detail", "error"):
        text = str(body.get(key) or "").strip()
        if text:
            return text[:500]
    return ""
