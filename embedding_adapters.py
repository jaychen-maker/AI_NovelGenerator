# embedding_adapters.py
# -*- coding: utf-8 -*-
"""嵌入接口适配：只用 requests 实现，不再依赖 langchain_openai。

支持 OpenAI 兼容（OpenAI / DeepSeek / LM Studio / vLLM）、Azure OpenAI、
Ollama 原生 /api/embeddings（自动回退新版 /api/embed）、Gemini、SiliconFlow。
任何失败都抛异常，由上层（ainovel/retrieval/embeddings.py）统一降级为关键词检索，
并在界面写明原因，避免“静默返回空向量”。
"""
import logging
import os
import re
import traceback
from typing import Any, Dict, List
from urllib.parse import parse_qs, urlsplit

import requests

DEFAULT_TIMEOUT = 60.0


def ensure_openai_base_url_has_v1(url: str) -> str:
    """
    若用户输入的 url 不包含 '/v1'，则在末尾追加 '/v1'。
    """
    url = (url or "").strip()
    if not url:
        return url
    if not re.search(r'/v\d+$', url):
        if '/v1' not in url:
            url = url.rstrip('/') + '/v1'
    return url


def _timeout() -> float:
    try:
        value = float(os.environ.get("AINOVEL_EMBED_TIMEOUT", "") or DEFAULT_TIMEOUT)
        return value if value > 0 else DEFAULT_TIMEOUT
    except ValueError:
        return DEFAULT_TIMEOUT


def _post_json(url: str, payload: Dict[str, Any],
               headers: Dict[str, str] | None = None) -> Dict[str, Any]:
    response = requests.post(url, json=payload, headers=headers or {}, timeout=_timeout())
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError(f"嵌入接口返回的不是 JSON 对象：{type(data).__name__}")
    return data


def _parse_openai_vectors(result: Dict[str, Any]) -> List[List[float]]:
    data = result.get("data")
    if not isinstance(data, list) or not data:
        raise ValueError(f"嵌入响应缺少 data：{str(result)[:200]}")
    items = sorted(data, key=lambda item: item.get("index", 0) if isinstance(item, dict) else 0)
    vectors: List[List[float]] = []
    for item in items:
        vector = list((item or {}).get("embedding") or [])
        if not vector:
            raise ValueError("嵌入响应里存在空向量")
        vectors.append(vector)
    return vectors


class BaseEmbeddingAdapter:
    """
    Embedding 接口统一基类
    """
    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        raise NotImplementedError

    def embed_query(self, query: str) -> List[float]:
        raise NotImplementedError


class OpenAIEmbeddingAdapter(BaseEmbeddingAdapter):
    """
    OpenAI 兼容 /embeddings（OpenAI、DeepSeek、LM Studio、vLLM 等）
    """
    def __init__(self, api_key: str, base_url: str, model_name: str):
        base = ensure_openai_base_url_has_v1(base_url)
        self.url = base if base.rstrip('/').endswith('/embeddings') else f"{base.rstrip('/')}/embeddings"
        self.headers = {"Content-Type": "application/json"}
        if api_key:
            self.headers["Authorization"] = f"Bearer {api_key}"
        self.model_name = model_name

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        if not texts:
            return []
        result = _post_json(self.url, {"input": list(texts), "model": self.model_name}, self.headers)
        return _parse_openai_vectors(result)

    def embed_query(self, query: str) -> List[float]:
        result = _post_json(self.url, {"input": query, "model": self.model_name}, self.headers)
        return _parse_openai_vectors(result)[0]


class AzureOpenAIEmbeddingAdapter(BaseEmbeddingAdapter):
    """
    Azure OpenAI /openai/deployments/<deployment>/embeddings?api-version=...
    """
    def __init__(self, api_key: str, base_url: str, model_name: str):
        parts = urlsplit((base_url or "").strip())
        match = re.match(r"^/openai/deployments/([^/]+)/embeddings/?$", parts.path)
        if not match:
            raise ValueError(
                "Invalid Azure OpenAI base_url format；示例："
                "https://<resource>.openai.azure.com/openai/deployments/<deployment>/embeddings?api-version=2024-02-01"
            )
        deployment = match.group(1)
        api_version = parse_qs(parts.query).get("api-version", [""])[0]
        if not api_version:
            raise ValueError("Azure OpenAI base_url 缺少 api-version 参数")
        self.azure_endpoint = f"{parts.scheme}://{parts.netloc}"
        self.azure_deployment = deployment
        self.api_version = api_version
        self.url = (f"{self.azure_endpoint}/openai/deployments/{deployment}"
                    f"/embeddings?api-version={api_version}")
        self.headers = {"Content-Type": "application/json"}
        if api_key:
            self.headers["api-key"] = api_key
        self.model_name = model_name

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        if not texts:
            return []
        result = _post_json(self.url, {"input": list(texts), "model": self.model_name}, self.headers)
        return _parse_openai_vectors(result)

    def embed_query(self, query: str) -> List[float]:
        result = _post_json(self.url, {"input": query, "model": self.model_name}, self.headers)
        return _parse_openai_vectors(result)[0]


class OllamaEmbeddingAdapter(BaseEmbeddingAdapter):
    """
    Ollama 原生接口：优先 /api/embeddings（model + prompt），
    新版服务返回 404 时自动回退 /api/embed（model + input → embeddings）。
    """
    def __init__(self, model_name: str, base_url: str):
        self.model_name = model_name
        self.base_url = self._normalize_base(base_url)

    @staticmethod
    def _normalize_base(base_url: str) -> str:
        url = (base_url or "").strip().rstrip("/")
        for suffix in ("/api/embeddings", "/api/embed"):
            if url.endswith(suffix):
                url = url[: -len(suffix)]
        if "/v1" in url:
            url = url[: url.index("/v1")]
        if url.endswith("/api"):
            url = url[:-4]
        return url.rstrip("/")

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        return [self._embed_single(text) for text in texts]

    def embed_query(self, query: str) -> List[float]:
        return self._embed_single(query)

    def _embed_single(self, text: str) -> List[float]:
        attempts = (
            ("/api/embeddings", {"model": self.model_name, "prompt": text},
             lambda data: data.get("embedding")),
            ("/api/embed", {"model": self.model_name, "input": text},
             lambda data: (data.get("embeddings") or [[]])[0]),
        )
        errors: List[str] = []
        for path, payload, extract in attempts:
            try:
                data = _post_json(f"{self.base_url}{path}", payload)
                vector = list(extract(data) or [])
                if vector:
                    return vector
                errors.append(f"{path}: 响应里没有 embedding")
            except Exception as error:  # 旧接口 404 时继续试新接口
                errors.append(f"{path}: {type(error).__name__}: {error}")
        raise RuntimeError("Ollama embedding 调用失败：" + "；".join(errors))


class MLStudioEmbeddingAdapter(OpenAIEmbeddingAdapter):
    """
    LM Studio 使用 OpenAI 兼容 /v1/embeddings，复用同一实现。
    """


class GeminiEmbeddingAdapter(BaseEmbeddingAdapter):
    """
    基于 Google Generative AI (Gemini) 接口的 Embedding 适配器
    使用直接 POST 请求方式，URL 示例：
    https://generativelanguage.googleapis.com/v1beta/models/text-embedding-004:embedContent?key=YOUR_API_KEY
    """
    def __init__(self, api_key: str, model_name: str, base_url: str):
        """
        :param api_key: 传入的 Google API Key
        :param model_name: 这里一般是 "text-embedding-004"
        :param base_url: e.g. https://generativelanguage.googleapis.com/v1beta/models
        """
        self.api_key = api_key
        self.model_name = model_name
        self.base_url = base_url.rstrip("/")

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        return [self._embed_single(text) for text in texts]

    def embed_query(self, query: str) -> List[float]:
        return self._embed_single(query)

    def _embed_single(self, text: str) -> List[float]:
        """
        直接调用 Google Generative Language API (Gemini) 接口，获取文本 embedding
        """
        url = f"{self.base_url}/{self.model_name}:embedContent?key={self.api_key}"
        payload = {
            "model": self.model_name,
            "content": {
                "parts": [
                    {"text": text}
                ]
            }
        }
        try:
            response = requests.post(url, json=payload, timeout=_timeout())
            response.raise_for_status()
            result = response.json()
            return list((result.get("embedding") or {}).get("values") or [])
        except Exception as error:
            logging.error(f"Gemini embed_content request error: {error}\n{traceback.format_exc()}")
            raise


class SiliconFlowEmbeddingAdapter(BaseEmbeddingAdapter):
    """
    基于 SiliconFlow 的 embedding 适配器
    """
    def __init__(self, api_key: str, base_url: str, model_name: str):
        # 自动为 base_url 添加 scheme（如果缺失）
        if not base_url.startswith("http://") and not base_url.startswith("https://"):
            base_url = "https://" + base_url
        self.url = base_url if base_url else "https://api.siliconflow.cn/v1/embeddings"

        self.payload = {
            "model": model_name,
            "input": "Silicon flow embedding online: fast, affordable, and high-quality embedding services. come try it out!",
            "encoding_format": "float"
        }
        self.headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json"
        }

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        return [self.embed_query(text) for text in texts]

    def embed_query(self, query: str) -> List[float]:
        payload = dict(self.payload)
        payload["input"] = query
        try:
            result = _post_json(self.url, payload, self.headers)
            data = result.get("data") or []
            if not data:
                raise ValueError(f"Invalid response format from SiliconFlow API: {result}")
            vector = list(data[0].get("embedding") or [])
            if not vector:
                raise ValueError("SiliconFlow 返回空向量")
            return vector
        except Exception as error:
            logging.error(f"SiliconFlow API request failed: {error}")
            raise


def create_embedding_adapter(
    interface_format: str,
    api_key: str,
    base_url: str,
    model_name: str
) -> BaseEmbeddingAdapter:
    """
    工厂函数：根据 interface_format 返回不同的 embedding 适配器实例
    """
    fmt = interface_format.strip().lower()
    if fmt == "openai":
        return OpenAIEmbeddingAdapter(api_key, base_url, model_name)
    elif fmt == "azure openai":
        return AzureOpenAIEmbeddingAdapter(api_key, base_url, model_name)
    elif fmt == "ollama":
        return OllamaEmbeddingAdapter(model_name, base_url)
    elif fmt == "ml studio":
        return MLStudioEmbeddingAdapter(api_key, base_url, model_name)
    elif fmt == "gemini":
        return GeminiEmbeddingAdapter(api_key, model_name, base_url)
    elif fmt == "siliconflow":
        return SiliconFlowEmbeddingAdapter(api_key, base_url, model_name)
    else:
        raise ValueError(f"Unknown embedding interface_format: {interface_format}")
