import dspy
from dspy.clients import DSPY_CACHE
from llama_index.llms.openai import OpenAI
from llama_index.llms.openai_like import OpenAILike

from app.rag.llms.dspy import (
    DEFAULT_OPENAI_LIKE_MAX_TOKENS,
    get_dspy_lm_by_llama_llm,
)
from app.rag.llms.provider import LLMProvider
from app.rag.llms.resolver import resolve_llm


def test_openai_like_forwards_extra_body_and_max_tokens():
    llm = resolve_llm(
        provider=LLMProvider.OPENAI_LIKE,
        model="DeepSeek-V4-Flash-0731",
        credentials="sk-test",
        config={
            "api_base": "https://aiping.cn/api/v1",
            "is_chat_model": True,
            "max_tokens": 65536,
            "additional_kwargs": {
                "extra_body": {"thinking": {"type": "disabled"}},
            },
        },
    )

    dspy_lm = get_dspy_lm_by_llama_llm(llm)

    assert isinstance(dspy_lm, dspy.LM)
    assert dspy_lm.model == "openai/DeepSeek-V4-Flash-0731"
    assert dspy_lm.kwargs["max_tokens"] == 65536
    assert dspy_lm.kwargs["api_base"] == "https://aiping.cn/api/v1/"
    assert dspy_lm.kwargs["extra_body"] == {"thinking": {"type": "disabled"}}

    # Ensure DSPy cache key hashing works with nested extra_body dicts.
    cache_key = DSPY_CACHE.cache_key(
        dict(model=dspy_lm.model, messages=[{"role": "user", "content": "hi"}], **dspy_lm.kwargs)
    )
    assert isinstance(cache_key, str) and len(cache_key) == 64


def test_openai_like_falls_back_to_default_max_tokens_when_unset():
    llm = OpenAILike(
        model="DeepSeek-V4-Flash-0731",
        api_key="sk-test",
        api_base="https://aiping.cn/api/v1/",
        is_chat_model=True,
    )

    dspy_lm = get_dspy_lm_by_llama_llm(llm)

    assert dspy_lm.kwargs["max_tokens"] == DEFAULT_OPENAI_LIKE_MAX_TOKENS
    assert "extra_body" not in dspy_lm.kwargs


def test_openai_forwards_extra_body():
    llm = OpenAI(
        model="gpt-4o-mini",
        api_key="sk-test",
        max_tokens=4096,
        additional_kwargs={
            "extra_body": {"thinking": {"type": "disabled"}},
        },
    )

    dspy_lm = get_dspy_lm_by_llama_llm(llm)

    assert dspy_lm.kwargs["max_tokens"] == 4096
    assert dspy_lm.kwargs["extra_body"] == {"thinking": {"type": "disabled"}}
