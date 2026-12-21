import logging
import time
from typing import Any, Optional

import requests
from tenacity import (
    before_sleep_log,
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from app.core.config import settings


logger = logging.getLogger(__name__)


def _is_retryable_ark_request_error(exc: BaseException) -> bool:
    if isinstance(
        exc,
        (
            requests.exceptions.ConnectionError,
            requests.exceptions.Timeout,
        ),
    ):
        return True
    if isinstance(exc, requests.exceptions.HTTPError):
        resp = exc.response
        if resp is None:
            return True
        return resp.status_code in (429, 502, 503, 504)
    return False


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=60),
    retry=retry_if_exception(_is_retryable_ark_request_error),
    before_sleep=before_sleep_log(logger, logging.WARNING),
    reraise=True,
)
def _post_ark_llm_request(
    url: str,
    headers: dict[str, str],
    data: dict[str, Any],
    connect_timeout: float,
    read_timeout: float,
) -> requests.Response:
    resp = requests.post(
        url,
        headers=headers,
        json=data,
        timeout=(connect_timeout, read_timeout),
    )
    resp.raise_for_status()
    return resp


def _resolve_thinking_type(thinking: Optional[str | bool]) -> Optional[str]:
    """将调用参数或配置值归一化为 Ark/OpenAI-compat 的 thinking.type；None 表示不传该字段。"""
    raw: Optional[str | bool] = settings.ARK_THINKING_TYPE if thinking is None else thinking
    if raw is None:
        return None
    if isinstance(raw, bool):
        return "enabled" if raw else "disabled"
    normalized = str(raw).strip().lower()
    if normalized in ("", "none", "default"):
        return None
    if normalized in ("disabled", "false", "0", "off"):
        return "disabled"
    if normalized in ("enabled", "true", "1", "on"):
        return "enabled"
    if normalized == "auto":
        return "auto"
    logger.warning("Unsupported ARK thinking setting '%s'; omitting thinking field", raw)
    return None


def call_ark_llm(
    prompt: str,
    temperature: float = 0.3,
    thinking: Optional[str | bool] = None,
    # response_format: Optional[dict[str, Any]] = None,
) -> str:
    """
    调用 Ark LLM 的统一工具函数。

    - 读取统一的配置：ARK_API_KEY / ARK_MODEL / ARK_API_URL / ARK_HTTP_*_TIMEOUT / ARK_THINKING_TYPE
    - 采用 chat completions 风格的接口
    - thinking: 可选覆盖配置（"disabled" / "enabled" / "auto" / bool）；None 时读 settings.ARK_THINKING_TYPE
    - 仅返回首个 choice 的 message.content 文本
    - 对网络错误、超时及 429/502/503/504：首轮失败后最多再试 2 次
    """
    api_key: str = (settings.ARK_API_KEY or "").strip()
    if not api_key:
        raise ValueError("ARK_API_KEY 未配置，请在环境变量中设置 ARK_API_KEY")
    model: str = settings.ARK_MODEL
    url: str = settings.ARK_API_URL

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }
    data: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "user", "content": prompt},
        ],
        "temperature": temperature,
    }
    thinking_type = _resolve_thinking_type(thinking)
    if thinking_type is not None:
        data["thinking"] = {"type": thinking_type}
    # if response_format is not None:
    #     data["response_format"] = response_format

    started_at = time.monotonic()
    resp = _post_ark_llm_request(
        url,
        headers,
        data,
        settings.ARK_HTTP_CONNECT_TIMEOUT,
        settings.ARK_HTTP_READ_TIMEOUT,
    )
    elapsed_s = time.monotonic() - started_at

    result = resp.json()
    usage = result.get("usage") if isinstance(result, dict) else None
    usage_dict = usage if isinstance(usage, dict) else {}
    completion_details = usage_dict.get("completion_tokens_details")
    reasoning_tokens = (
        completion_details.get("reasoning_tokens")
        if isinstance(completion_details, dict)
        else None
    )
    if reasoning_tokens is None:
        reasoning_tokens = usage_dict.get("reasoning_tokens")

    # 兼容不同返回结构
    if isinstance(result, dict) and "choices" in result and result["choices"]:
        message = result["choices"][0].get("message") or {}
        content = message.get("content") or ""
        reasoning_content = message.get("reasoning_content") or ""
        logger.info(
            "Ark LLM completed: model=%s thinking=%s elapsed=%.2fs prompt_chars=%d "
            "content_chars=%d reasoning_chars=%d prompt_tokens=%s "
            "completion_tokens=%s reasoning_tokens=%s total_tokens=%s",
            model,
            thinking_type or "default",
            elapsed_s,
            len(prompt),
            len(content),
            len(reasoning_content),
            usage_dict.get("prompt_tokens"),
            usage_dict.get("completion_tokens"),
            reasoning_tokens,
            usage_dict.get("total_tokens"),
        )
        return content

    logger.warning(
        "Ark LLM response missing 'choices' (model=%s elapsed=%.2fs), raw response: %s",
        model,
        elapsed_s,
        result,
    )
    return ""
