# ainovel/llm/probe.py
# -*- coding: utf-8 -*-
"""模型连通性探测：测试连接 / 获取模型列表 / 测试嵌入。

约束：
- 只用标准库（urllib），不依赖 GUI，也不引入新依赖；
- 所有函数都返回 dict，不抛异常；失败时带 `error_type`、`http_status`（有的话）
  与中文 `hint`，供设置页常驻横幅与 `ainovel.selftest` 定位问题；
- mock / hash / none / hybrid 等本地实现对「测试连接」返回 skipped，绝不假装成功。
"""

from __future__ import annotations

import json
import os
import re
import socket
import time
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_PROMPT = "只回复 ok"
MINIMAL_MAX_TOKENS = 8

# 不联网的本地实现：测试连接一律 skipped
OFFLINE_PROVIDERS = {"mock", "hash", "none", "hybrid", "offline"}
# 走 Ollama 原生接口
OLLAMA_PROVIDERS = {"ollama"}


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def normalize_provider(provider: str) -> str:
    key = str(provider or "").strip().lower().replace(" ", "").replace("_", "")
    mapping = {
        "lmstudio": "lmstudio",
        "mlstudio": "lmstudio",
        "openai": "openai",
        "openaicompatible": "openai",
        "vllm": "vllm",
        "llamacpp": "vllm",
        "custom": "custom",
        "ollama": "ollama",
        "mock": "mock",
        "hash": "hash",
        "none": "none",
        "hybrid": "hybrid",
        "repo": "repo",
    }
    return mapping.get(key, key)


def needs_network(provider: str) -> bool:
    return normalize_provider(provider) not in OFFLINE_PROVIDERS


def _resolve_key(api_key: str, api_key_env: str) -> str:
    if api_key:
        return str(api_key).strip()
    if api_key_env:
        return str(os.environ.get(str(api_key_env).strip(), "") or "").strip()
    return ""


# --------------------------------------------------------------------------- 地址


def _base_root(base_url: str) -> str:
    url = str(base_url or "").strip().rstrip("/")
    for suffix in ("/chat/completions", "/models", "/api/chat", "/api/tags"):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
    return url.rstrip("/")


def chat_endpoint(base_url: str, provider: str) -> str:
    root = _base_root(base_url)
    if normalize_provider(provider) in OLLAMA_PROVIDERS:
        if root.endswith("/api"):
            return root + "/chat"
        return root + "/api/chat"
    if re.search(r"/v\d+$", root):
        return root + "/chat/completions"
    return root + "/v1/chat/completions"


def models_endpoint(base_url: str, provider: str) -> str:
    root = _base_root(base_url)
    if normalize_provider(provider) in OLLAMA_PROVIDERS:
        if root.endswith("/api"):
            return root + "/tags"
        return root + "/api/tags"
    if re.search(r"/v\d+$", root):
        return root + "/models"
    return root + "/v1/models"


def embedding_endpoint(base_url: str, provider: str) -> str:
    root = _base_root(base_url)
    if normalize_provider(provider) in OLLAMA_PROVIDERS:
        if root.endswith("/api"):
            return root + "/embeddings"
        return root + "/api/embeddings"
    if re.search(r"/v\d+$", root):
        return root + "/embeddings"
    return root + "/v1/embeddings"


# --------------------------------------------------------------------------- 结果与错误


def _result(ok: bool, **fields: Any) -> Dict[str, Any]:
    data: Dict[str, Any] = {"ok": bool(ok), "checked_at": _now()}
    data.update(fields)
    return data


def _hint_for(error_type: str, http_status: int = 0) -> str:
    if error_type == "auth":
        return "api_key 无效或没有权限：检查 api_key / api_key_env 是否填对"
    if error_type == "http":
        if http_status == 404:
            return "地址或模型名不对：注意 base_url 是否要带 /v1，以及模型名是否存在"
        if http_status == 400:
            return "请求被拒绝：多为模型名不存在，或该模型不支持当前参数"
        if http_status == 429:
            return "被限流：稍后重试，或换本地模型"
        if http_status >= 500:
            return "服务端错误：确认本地模型已加载完成、显存足够"
        return "服务返回异常状态码，先看返回内容里的 error 字段"
    if error_type == "network":
        return "连不上服务：确认已启动（Ollama 11434 / LM Studio 1234），地址与端口正确"
    if error_type == "timeout":
        return "请求超时：本地模型首次加载较慢，或服务没有响应"
    if error_type == "invalid_json":
        return "返回不是 JSON：base_url 可能指向了网页，而不是 API 根地址"
    if error_type == "empty":
        return "返回内容为空：换一个模型，或等模型加载完成再试"
    if error_type == "config":
        return "先补全 base_url / model / api_key 再测试"
    if error_type == "mock":
        return "Mock 是离线演示，不会调用真实模型；需要真实生成请选 Ollama / LM Studio / vLLM / 云端"
    return "查看详情里的原始错误"


class _ProbeError(Exception):
    def __init__(self, error_type: str, message: str, http_status: int = 0) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.message = message
        self.http_status = int(http_status or 0)


def _request(url: str, *, payload: Optional[Dict[str, Any]] = None,
             headers: Optional[Dict[str, str]] = None,
             timeout: float = 20.0) -> Tuple[int, str]:
    body = None
    request_headers = {"Accept": "application/json"}
    request_headers.update(headers or {})
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/json")
    request = urllib.request.Request(url, data=body, headers=request_headers,
                                     method="POST" if body else "GET")
    try:
        with urllib.request.urlopen(request, timeout=float(timeout or 20)) as response:
            return int(getattr(response, "status", 200)), response.read(400_000).decode(
                "utf-8", errors="replace")
    except urllib.error.HTTPError as error:
        detail = ""
        try:
            detail = error.read(2000).decode("utf-8", errors="replace")
        except Exception:  # pragma: no cover - 连接被重置
            detail = ""
        kind = "auth" if int(error.code) in (401, 403) else "http"
        raise _ProbeError(kind, f"HTTP {error.code} · {detail[:300]}", error.code) from error
    except (socket.timeout, TimeoutError) as error:
        raise _ProbeError("timeout", f"请求超时（{timeout}s）") from error
    except urllib.error.URLError as error:
        reason = getattr(error, "reason", error)
        if isinstance(reason, (socket.timeout, TimeoutError)) or "timed out" in str(reason):
            raise _ProbeError("timeout", f"连接超时：{reason}") from error
        raise _ProbeError("network", f"网络错误：{reason}") from error
    except OSError as error:
        raise _ProbeError("network", f"网络错误：{error}") from error


def _json_body(raw: str) -> Any:
    try:
        return json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError as error:
        raise _ProbeError("invalid_json", f"返回不是合法 JSON：{raw[:200]}") from error


def _failure(error: BaseException, endpoint: str, **extra: Any) -> Dict[str, Any]:
    if isinstance(error, _ProbeError):
        error_type, message, status = error.error_type, error.message, error.http_status
    else:
        error_type, message, status = "unknown", f"{type(error).__name__}: {error}", 0
    reserved = ("error_type", "http_status", "message", "hint", "endpoint")
    fields = {key: value for key, value in extra.items() if key not in reserved}
    return _result(False, error_type=error_type, http_status=status, message=message,
                   hint=_hint_for(error_type, status), endpoint=endpoint, **fields)


def _skip(provider: str, message: str) -> Dict[str, Any]:
    return _result(False, skipped=True, error_type="mock", message=message,
                   hint=_hint_for("mock"), provider=provider)


# --------------------------------------------------------------------------- 测试连接


def probe_chat(
    *,
    base_url: str = "",
    model: str = "",
    api_key: str = "",
    api_key_env: str = "",
    provider: str = "openai",
    timeout: float = 30.0,
    max_tokens: int = MINIMAL_MAX_TOKENS,
    prompt: str = DEFAULT_PROMPT,
) -> Dict[str, Any]:
    """真实发一次最小对话请求（默认 max_tokens=8，「只回复 ok」）。"""
    kind = normalize_provider(provider)
    if kind in OFFLINE_PROVIDERS:
        return _skip(kind, "Mock 模式无需连接（演示模式不会调用真实模型）")
    if not str(base_url or "").strip():
        return _failure(_ProbeError("config", "缺少 base_url"), "")
    if not str(model or "").strip():
        return _failure(_ProbeError("config", "缺少 model"), chat_endpoint(base_url, kind))

    endpoint = chat_endpoint(base_url, kind)
    key = _resolve_key(api_key, api_key_env)
    headers: Dict[str, str] = {}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    messages = [{"role": "user", "content": prompt}]
    if kind in OLLAMA_PROVIDERS:
        payload: Dict[str, Any] = {
            "model": model, "messages": messages, "stream": False,
            "options": {"num_predict": int(max_tokens), "temperature": 0},
        }
    else:
        payload = {
            "model": model, "messages": messages, "stream": False,
            "max_tokens": int(max_tokens), "temperature": 0,
        }

    started = time.monotonic()
    try:
        status, raw = _request(endpoint, payload=payload, headers=headers, timeout=timeout)
        data = _json_body(raw)
    except BaseException as error:  # 统一转成可展示的失败结果
        return _failure(error, endpoint, provider=kind, model=model)
    latency = max(1, int((time.monotonic() - started) * 1000))

    content = ""
    if isinstance(data, dict):
        if kind in OLLAMA_PROVIDERS:
            content = str((data.get("message") or {}).get("content") or "")
            if data.get("error"):
                return _failure(_ProbeError("http", f"Ollama 错误：{data['error']}"), endpoint,
                                provider=kind, model=model)
        else:
            choices = data.get("choices") or []
            if choices and isinstance(choices[0], dict):
                piece = (choices[0].get("message") or {}).get("content") or ""
                if isinstance(piece, list):
                    piece = "".join(str(part.get("text", "")) for part in piece
                                    if isinstance(part, dict))
                content = str(piece)
    if not content.strip():
        return _failure(_ProbeError("empty", "请求成功但返回内容为空"), endpoint,
                        provider=kind, model=model, latency_ms=latency, http_status=status)
    return _result(True, provider=kind, model=model, endpoint=endpoint, http_status=status,
                   latency_ms=latency, content=content.strip()[:200],
                   prompt=prompt, max_tokens=int(max_tokens))


# --------------------------------------------------------------------------- 模型列表


def parse_models(data: Any) -> List[str]:
    """同时兼容 OpenAI（data[].id）与 Ollama（models[].name）。"""
    items: Any = []
    if isinstance(data, dict):
        for key in ("data", "models", "results"):
            candidate = data.get(key)
            if isinstance(candidate, list):
                items = candidate
                break
    elif isinstance(data, list):
        items = data
    models: List[str] = []
    for item in items or []:
        if isinstance(item, str):
            models.append(item)
            continue
        if not isinstance(item, dict):
            continue
        for key in ("id", "name", "model", "model_name"):
            value = item.get(key)
            if value:
                models.append(str(value))
                break
    return sorted({model.strip() for model in models if model.strip()})


def list_models(
    *,
    base_url: str = "",
    api_key: str = "",
    api_key_env: str = "",
    provider: str = "openai",
    timeout: float = 8.0,
) -> Dict[str, Any]:
    kind = normalize_provider(provider)
    if kind in OFFLINE_PROVIDERS:
        return _skip(kind, "Mock 模式没有远端模型列表")
    if not str(base_url or "").strip():
        return _failure(_ProbeError("config", "缺少 base_url"), "")
    endpoint = models_endpoint(base_url, kind)
    key = _resolve_key(api_key, api_key_env)
    headers: Dict[str, str] = {}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    started = time.monotonic()
    try:
        status, raw = _request(endpoint, headers=headers, timeout=timeout)
        data = _json_body(raw)
    except BaseException as error:
        return _failure(error, endpoint, provider=kind)
    latency = max(1, int((time.monotonic() - started) * 1000))
    models = parse_models(data)
    if not models:
        return _failure(_ProbeError("empty", "返回里没有可用模型名"),
                        endpoint, provider=kind, latency_ms=latency, http_status=status)
    return _result(True, provider=kind, endpoint=endpoint, http_status=status,
                   latency_ms=latency, models=models, count=len(models))


# --------------------------------------------------------------------------- 嵌入


def probe_embedding(
    *,
    base_url: str = "",
    model: str = "",
    api_key: str = "",
    api_key_env: str = "",
    provider: str = "openai",
    timeout: float = 30.0,
    text: str = "连通性测试",
) -> Dict[str, Any]:
    kind = normalize_provider(provider)
    if kind in OFFLINE_PROVIDERS:
        return _skip(kind, "本地确定性嵌入（hash）不需要联网")
    if not str(base_url or "").strip():
        return _failure(_ProbeError("config", "缺少 base_url"), "")
    if not str(model or "").strip():
        return _failure(_ProbeError("config", "缺少嵌入 model"), embedding_endpoint(base_url, kind))
    endpoint = embedding_endpoint(base_url, kind)
    key = _resolve_key(api_key, api_key_env)
    headers: Dict[str, str] = {}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if kind in OLLAMA_PROVIDERS:
        payload: Dict[str, Any] = {"model": model, "prompt": text}
    else:
        payload = {"model": model, "input": [text]}
    started = time.monotonic()
    try:
        status, raw = _request(endpoint, payload=payload, headers=headers, timeout=timeout)
        data = _json_body(raw)
    except BaseException as error:
        return _failure(error, endpoint, provider=kind, model=model)
    latency = max(1, int((time.monotonic() - started) * 1000))

    vector: List[float] = []
    if isinstance(data, dict):
        if kind in OLLAMA_PROVIDERS:
            vector = list(data.get("embedding") or [])
            if not vector:
                vector = list((data.get("embeddings") or [[]])[0] or [])
        else:
            rows = data.get("data") or []
            if rows and isinstance(rows[0], dict):
                vector = list(rows[0].get("embedding") or [])
    if not vector:
        return _failure(_ProbeError("empty", "返回里没有向量"), endpoint,
                        provider=kind, model=model, latency_ms=latency, http_status=status)
    return _result(True, provider=kind, model=model, endpoint=endpoint, http_status=status,
                   latency_ms=latency, dim=len(vector), preview=[round(v, 4) for v in vector[:4]])
