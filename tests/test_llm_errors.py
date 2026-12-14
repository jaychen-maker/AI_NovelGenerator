# tests/test_llm_errors.py
# -*- coding: utf-8 -*-
"""错误分类与 OpenAI 兼容适配（不联网，monkeypatch urlopen）。"""

from __future__ import annotations

import io
import json

import pytest

from ainovel.domain import LLMRequest, ModelBinding
from ainovel.errors import (
    KIND_AUTH,
    KIND_EMPTY,
    KIND_POLICY,
    KIND_RATE_LIMIT,
    AuthError,
    EmptyResponseError,
    PolicyBlocked,
    RateLimitError,
    classify_finish_reason,
    classify_http_error,
)
from ainovel.llm.providers import OllamaProvider, OpenAICompatibleProvider


class _FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
        return False


def _request():
    return LLMRequest(role="writer", task="draft", system="系统", user="写正文", chapter=1)


def test_endpoint_normalization():
    assert OpenAICompatibleProvider.endpoint("http://127.0.0.1:1234") == \
        "http://127.0.0.1:1234/v1/chat/completions"
    assert OpenAICompatibleProvider.endpoint("https://api.deepseek.com/v1") == \
        "https://api.deepseek.com/v1/chat/completions"
    assert OpenAICompatibleProvider.endpoint("http://x/v1/chat/completions") == \
        "http://x/v1/chat/completions"
    assert OllamaProvider.endpoint("http://127.0.0.1:11434") == "http://127.0.0.1:11434/api/chat"
    assert OllamaProvider.endpoint("http://127.0.0.1:11434/v1") == "http://127.0.0.1:11434/api/chat"


def test_http_error_classification():
    assert classify_http_error(400, '{"error":{"code":"content_policy_violation"}}').kind == KIND_POLICY
    assert classify_http_error(429, "rate_limit_exceeded").kind == KIND_RATE_LIMIT
    assert classify_http_error(401, "invalid_api_key").kind == KIND_AUTH
    assert isinstance(classify_http_error(429, ""), RateLimitError)
    assert isinstance(classify_http_error(401, ""), AuthError)


def test_finish_reason_policy_classification():
    assert isinstance(classify_finish_reason("content_filter"), PolicyBlocked)
    assert classify_finish_reason("stop") is None


def test_openai_provider_raises_policy(monkeypatch):
    payload = {
        "choices": [{"message": {"content": ""}, "finish_reason": "content_filter"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 0},
    }
    monkeypatch.setattr("urllib.request.urlopen",
                        lambda *a, **k: _FakeResponse(json.dumps(payload).encode()))
    provider = OpenAICompatibleProvider()
    binding = ModelBinding(name="cloud", provider="openai_compatible", model="m",
                           base_url="https://example.com/v1", api_key="k")
    with pytest.raises(PolicyBlocked):
        provider.complete(binding, _request())


def test_openai_provider_empty_response(monkeypatch):
    payload = {"choices": [{"message": {"content": "  "}, "finish_reason": "stop"}]}
    monkeypatch.setattr("urllib.request.urlopen",
                        lambda *a, **k: _FakeResponse(json.dumps(payload).encode()))
    provider = OpenAICompatibleProvider()
    binding = ModelBinding(name="cloud", provider="openai_compatible", model="m",
                           base_url="https://example.com/v1", api_key="k")
    with pytest.raises(EmptyResponseError) as exc:
        provider.complete(binding, _request())
    assert exc.value.kind == KIND_EMPTY


def test_openai_provider_success(monkeypatch):
    payload = {
        "choices": [{"message": {"content": "他推开门。"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 120, "completion_tokens": 30},
    }
    monkeypatch.setattr("urllib.request.urlopen",
                        lambda *a, **k: _FakeResponse(json.dumps(payload).encode()))
    provider = OpenAICompatibleProvider()
    binding = ModelBinding(name="cloud", provider="openai_compatible", model="m",
                           base_url="https://example.com/v1", api_key="k")
    response = provider.complete(binding, _request())
    assert response.text == "他推开门。"
    assert response.prompt_tokens == 120
    assert response.completion_tokens == 30
