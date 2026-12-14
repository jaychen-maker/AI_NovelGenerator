# ainovel/llm/providers.py
# -*- coding: utf-8 -*-
"""Provider 抽象与两种真实实现 + mock。

- OpenAICompatibleProvider：覆盖 OpenAI / DeepSeek / LM Studio / vLLM / llama.cpp server
  等所有 /v1/chat/completions 兼容接口（云端与本地同一套代码）。
- OllamaProvider：走原生 /api/chat，避免旧版本 /v1 兼容差异。
- MockProvider：离线测试（见 mock.py）。
"""

from __future__ import annotations

import json
import os
import re
import socket
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Optional

from ..domain import LLMRequest, LLMResponse, ModelBinding
from ..errors import (
    EmptyResponseError,
    LLMError,
    LLMTimeoutError,
    NetworkError,
    PolicyBlocked,
    classify_finish_reason,
    classify_http_error,
)
from ..util import estimate_tokens
from .mock import MockProvider  # noqa: F401  (re-export)


class BaseProvider:
    name = "base"

    def complete(self, binding: ModelBinding, request: LLMRequest) -> LLMResponse:  # pragma: no cover
        raise NotImplementedError


def _resolve_api_key(binding: ModelBinding) -> str:
    if binding.api_key:
        return binding.api_key
    if binding.api_key_env:
        return os.environ.get(binding.api_key_env, "")
    return ""


def _post_json(url: str, payload: Dict[str, Any], headers: Dict[str, str], timeout: float,
               binding: ModelBinding) -> Dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")
        except Exception:  # pragma: no cover - 极少数连接被重置
            detail = ""
        raise classify_http_error(exc.code, detail, provider=binding.provider, model=binding.model) from exc
    except socket.timeout as exc:
        raise LLMTimeoutError(f"请求超时（{timeout}s）", provider=binding.provider, model=binding.model) from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, socket.timeout) or "timed out" in str(reason):
            raise LLMTimeoutError(f"连接超时：{reason}", provider=binding.provider, model=binding.model) from exc
        raise NetworkError(f"网络错误：{reason}", provider=binding.provider, model=binding.model) from exc
    except TimeoutError as exc:
        raise LLMTimeoutError(f"请求超时（{timeout}s）", provider=binding.provider, model=binding.model) from exc
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LLMError(
            "响应不是合法 JSON（可能被网关改写）",
            kind="invalid_json",
            provider=binding.provider,
            model=binding.model,
        ) from exc


class OpenAICompatibleProvider(BaseProvider):
    name = "openai_compatible"

    @staticmethod
    def endpoint(base_url: str) -> str:
        url = (base_url or "").strip().rstrip("/")
        if not url:
            raise LLMError("base_url 为空", kind="provider")
        if url.endswith("/chat/completions"):
            return url
        if re.search(r"/v\d+(/)?$", url):
            return url + "/chat/completions"
        return url + "/v1/chat/completions"

    def complete(self, binding: ModelBinding, request: LLMRequest) -> LLMResponse:
        started = time.monotonic()
        headers = {"Content-Type": "application/json"}
        api_key = _resolve_api_key(binding)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        headers.update(binding.extra_headers or {})

        payload: Dict[str, Any] = {
            "model": binding.model,
            "messages": [
                {"role": "system", "content": request.system},
                {"role": "user", "content": request.user},
            ],
            "temperature": request.temperature if request.temperature is not None else binding.temperature,
            "max_tokens": request.max_output or binding.max_output,
            "stream": False,
        }
        if request.expect_json:
            payload["response_format"] = {"type": "json_object"}

        data = _post_json(self.endpoint(binding.base_url), payload, headers, binding.timeout, binding)
        choices = data.get("choices") or []
        if not choices:
            raise NetworkError("响应缺少 choices", provider=binding.provider, model=binding.model)
        choice = choices[0] or {}
        finish_reason = choice.get("finish_reason") or ""
        policy = classify_finish_reason(finish_reason, binding.provider, binding.model)
        if policy is not None:
            raise policy
        content = (choice.get("message") or {}).get("content") or ""
        if isinstance(content, list):  # 少数兼容层返回分段 content
            content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        if not content.strip():
            raise EmptyResponseError(
                f"模型返回空内容（finish_reason={finish_reason}）",
                provider=binding.provider,
                model=binding.model,
            )

        usage = data.get("usage") or {}
        prompt_tokens = int(usage.get("prompt_tokens") or 0) or estimate_tokens(request.system + request.user)
        completion_tokens = int(usage.get("completion_tokens") or 0) or estimate_tokens(content)
        return LLMResponse(
            text=content,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=max(1, int((time.monotonic() - started) * 1000)),
            finish_reason=finish_reason,
            binding=binding.name,
            provider=binding.provider,
            model=binding.model,
            local=binding.local,
        )


class OllamaProvider(BaseProvider):
    name = "ollama"

    @staticmethod
    def endpoint(base_url: str) -> str:
        url = (base_url or "http://127.0.0.1:11434").strip().rstrip("/")
        if url.endswith("/api/chat"):
            return url
        if url.endswith("/v1"):
            url = url[: -len("/v1")]
        return url + "/api/chat"

    def complete(self, binding: ModelBinding, request: LLMRequest) -> LLMResponse:
        started = time.monotonic()
        payload = {
            "model": binding.model,
            "messages": [
                {"role": "system", "content": request.system},
                {"role": "user", "content": request.user},
            ],
            "stream": False,
            "options": {
                "temperature": request.temperature if request.temperature is not None else binding.temperature,
                "num_predict": request.max_output or binding.max_output,
            },
        }
        if request.expect_json:
            payload["format"] = "json"

        data = _post_json(self.endpoint(binding.base_url), payload, {"Content-Type": "application/json"},
                          binding.timeout, binding)
        if data.get("error"):
            raise NetworkError(f"Ollama 错误：{data['error']}", provider=binding.provider, model=binding.model)
        content = (data.get("message") or {}).get("content") or ""
        if not content.strip():
            raise EmptyResponseError("Ollama 返回空内容", provider=binding.provider, model=binding.model)
        return LLMResponse(
            text=content,
            prompt_tokens=int(data.get("prompt_eval_count") or 0) or estimate_tokens(request.system + request.user),
            completion_tokens=int(data.get("eval_count") or 0) or estimate_tokens(content),
            latency_ms=max(1, int((time.monotonic() - started) * 1000)),
            finish_reason=str(data.get("done_reason") or "stop"),
            binding=binding.name,
            provider=binding.provider,
            model=binding.model,
            local=True,
        )


_PROVIDER_CLASSES = {
    "openai_compatible": OpenAICompatibleProvider,
    "openai": OpenAICompatibleProvider,
    "lmstudio": OpenAICompatibleProvider,
    "lm_studio": OpenAICompatibleProvider,
    "vllm": OpenAICompatibleProvider,
    "llamacpp": OpenAICompatibleProvider,
    "ollama": OllamaProvider,
    "mock": MockProvider,
}


def build_provider(binding: ModelBinding, *, registry: Optional[Dict[str, Any]] = None) -> BaseProvider:
    """按 binding 构造 provider；registry 里显式注册的实例优先（测试用）。"""
    if registry:
        if binding.name in registry:
            return registry[binding.name]
        if binding.provider in registry:
            return registry[binding.provider]
    key = (binding.provider or "").lower()
    cls = _PROVIDER_CLASSES.get(key)
    if cls is None:
        raise LLMError(f"未知 provider：{binding.provider}", kind="provider", provider=binding.provider)
    if cls is MockProvider:
        return MockProvider(label=binding.name or "mock")
    return cls()
