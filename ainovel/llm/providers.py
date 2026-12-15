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

    def stream_complete(
        self,
        binding: ModelBinding,
        request: LLMRequest,
        on_chunk: Optional[Any] = None,
        should_stop: Optional[Any] = None,
    ) -> LLMResponse:
        """默认没有流式实现时退化为一次性返回，保证接口可用。"""
        response = self.complete(binding, request)
        if on_chunk and response.text:
            on_chunk(response.text)
        return response


def _resolve_api_key(binding: ModelBinding) -> str:
    if binding.api_key:
        return binding.api_key
    if binding.api_key_env:
        return os.environ.get(binding.api_key_env, "")
    return ""


def _translate_error(exc: BaseException, binding: ModelBinding, timeout: float) -> LLMError:
    """把 urllib / socket 异常翻译成 ainovel 的错误分类。"""
    if isinstance(exc, urllib.error.HTTPError):
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")
        except Exception:  # pragma: no cover - 极少数连接被重置
            detail = ""
        return classify_http_error(exc.code, detail, provider=binding.provider, model=binding.model)
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return LLMTimeoutError(f"请求超时（{timeout}s）", provider=binding.provider, model=binding.model)
    if isinstance(exc, urllib.error.URLError):
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, socket.timeout) or "timed out" in str(reason):
            return LLMTimeoutError(f"连接超时：{reason}", provider=binding.provider, model=binding.model)
        return NetworkError(f"网络错误：{reason}", provider=binding.provider, model=binding.model)
    return LLMError(f"请求失败：{exc}", kind="network", provider=binding.provider, model=binding.model)


def _post_json(url: str, payload: Dict[str, Any], headers: Dict[str, str], timeout: float,
               binding: ModelBinding) -> Dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as exc:
        raise _translate_error(exc, binding, timeout) from exc
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LLMError(
            "响应不是合法 JSON（可能被网关改写）",
            kind="invalid_json",
            provider=binding.provider,
            model=binding.model,
        ) from exc


def _stream_post(url: str, payload: Dict[str, Any], headers: Dict[str, str], timeout: float,
                 binding: ModelBinding, on_chunk: Optional[Any], should_stop: Optional[Any],
                 *, ollama: bool) -> tuple:
    """读取流式响应：OpenAI 兼容走 SSE（data:），Ollama 走 JSONL。

    返回 (全文, finish_reason, usage, 是否被调用方停止)。
    """
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    pieces: list[str] = []
    finish = ""
    usage: Dict[str, Any] = {}
    stopped = False
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            for raw in resp:
                if should_stop and should_stop():
                    stopped = True
                    break
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                if ollama:
                    try:
                        chunk = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(chunk, dict):
                        continue
                    if chunk.get("error"):
                        raise NetworkError(f"Ollama 错误：{chunk['error']}",
                                           provider=binding.provider, model=binding.model)
                    piece = (chunk.get("message") or {}).get("content") or ""
                    if chunk.get("done"):
                        finish = str(chunk.get("done_reason") or "stop")
                    if chunk.get("prompt_eval_count") is not None:
                        usage["prompt_tokens"] = int(chunk.get("prompt_eval_count") or 0)
                    if chunk.get("eval_count") is not None:
                        usage["completion_tokens"] = int(chunk.get("eval_count") or 0)
                else:
                    if line.startswith(":"):
                        continue
                    if not line.startswith("data:"):
                        continue
                    data = line[len("data:"):].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(chunk.get("usage"), dict):
                        usage = chunk["usage"]
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    choice = choices[0] or {}
                    finish = choice.get("finish_reason") or finish
                    piece = (choice.get("delta") or {}).get("content") or ""
                if not piece:
                    continue
                pieces.append(piece)
                if on_chunk:
                    on_chunk(piece)
    except (urllib.error.URLError, OSError) as exc:
        raise _translate_error(exc, binding, timeout) from exc
    return "".join(pieces), finish, usage, stopped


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

    def _headers(self, binding: ModelBinding) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        api_key = _resolve_api_key(binding)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        headers.update(binding.extra_headers or {})
        return headers

    def _payload(self, binding: ModelBinding, request: LLMRequest, *, stream: bool) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "model": binding.model,
            "messages": [
                {"role": "system", "content": request.system},
                {"role": "user", "content": request.user},
            ],
            "temperature": request.temperature if request.temperature is not None else binding.temperature,
            "max_tokens": request.max_output or binding.max_output,
            "stream": stream,
        }
        if request.expect_json:
            payload["response_format"] = {"type": "json_object"}
        return payload

    def complete(self, binding: ModelBinding, request: LLMRequest) -> LLMResponse:
        started = time.monotonic()
        headers = self._headers(binding)
        payload = self._payload(binding, request, stream=False)

        data = _post_json(self.endpoint(binding.base_url), payload, headers,
                          request.timeout or binding.timeout, binding)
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

    def stream_complete(
        self,
        binding: ModelBinding,
        request: LLMRequest,
        on_chunk: Optional[Any] = None,
        should_stop: Optional[Any] = None,
    ) -> LLMResponse:
        """SSE 流式：逐段回调 on_chunk；should_stop() 为真时立即停并返回已写内容。"""
        started = time.monotonic()
        headers = self._headers(binding)
        payload = self._payload(binding, request, stream=True)
        text, finish_reason, usage, stopped = _stream_post(
            self.endpoint(binding.base_url), payload, headers,
            request.timeout or binding.timeout, binding,
            on_chunk, should_stop, ollama=False,
        )
        if not text.strip() and not stopped:
            raise EmptyResponseError(
                f"模型返回空内容（finish_reason={finish_reason}）",
                provider=binding.provider,
                model=binding.model,
            )
        if not stopped:
            policy = classify_finish_reason(finish_reason, binding.provider, binding.model)
            if policy is not None:
                raise policy
        prompt_tokens = int(usage.get("prompt_tokens") or 0) or estimate_tokens(request.system + request.user)
        completion_tokens = int(usage.get("completion_tokens") or 0) or estimate_tokens(text)
        return LLMResponse(
            text=text,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=max(1, int((time.monotonic() - started) * 1000)),
            finish_reason="stopped" if stopped else (finish_reason or "stop"),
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

    def _payload(self, binding: ModelBinding, request: LLMRequest, *, stream: bool) -> Dict[str, Any]:
        payload = {
            "model": binding.model,
            "messages": [
                {"role": "system", "content": request.system},
                {"role": "user", "content": request.user},
            ],
            "stream": stream,
            "options": {
                "temperature": request.temperature if request.temperature is not None else binding.temperature,
                "num_predict": request.max_output or binding.max_output,
            },
        }
        if request.expect_json:
            payload["format"] = "json"
        return payload

    def complete(self, binding: ModelBinding, request: LLMRequest) -> LLMResponse:
        started = time.monotonic()
        payload = self._payload(binding, request, stream=False)

        data = _post_json(self.endpoint(binding.base_url), payload, {"Content-Type": "application/json"},
                          request.timeout or binding.timeout, binding)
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

    def stream_complete(
        self,
        binding: ModelBinding,
        request: LLMRequest,
        on_chunk: Optional[Any] = None,
        should_stop: Optional[Any] = None,
    ) -> LLMResponse:
        """Ollama 原生 JSONL 流式；停止后返回已写部分。"""
        started = time.monotonic()
        payload = self._payload(binding, request, stream=True)
        text, finish_reason, usage, stopped = _stream_post(
            self.endpoint(binding.base_url), payload, {"Content-Type": "application/json"},
            request.timeout or binding.timeout, binding, on_chunk, should_stop, ollama=True,
        )
        if not text.strip() and not stopped:
            raise EmptyResponseError("Ollama 返回空内容", provider=binding.provider, model=binding.model)
        return LLMResponse(
            text=text,
            prompt_tokens=int(usage.get("prompt_tokens") or 0) or estimate_tokens(request.system + request.user),
            completion_tokens=int(usage.get("completion_tokens") or 0) or estimate_tokens(text),
            latency_ms=max(1, int((time.monotonic() - started) * 1000)),
            finish_reason="stopped" if stopped else (finish_reason or "stop"),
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
