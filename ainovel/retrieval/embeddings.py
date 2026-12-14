# ainovel/retrieval/embeddings.py
# -*- coding: utf-8 -*-
"""嵌入适配：优先复用仓库根目录的 embedding_adapters.py；失败时用离线哈希嵌入。

为什么按文件路径加载：`import embedding_adapters` 会在模块顶层 import
langchain_openai，进而牵出整个 GUI/配置依赖；ainovel 必须能只靠标准库运行。
所以这里用 importlib 按路径加载，加载失败（缺 langchain/requests）就降级：

1. provider="repo"：调用仓库的 create_embedding_adapter（OpenAI/Azure/Ollama/
   LM Studio/Gemini/SiliconFlow 六种接口）；
2. provider="hash"：确定性哈希嵌入（离线、零依赖），用于 mock demo 与测试；
3. 任何一层失败都返回 None + 原因，由调用方回退关键词检索。
"""

from __future__ import annotations

import hashlib
import importlib.util
import math
import os
import re
import sys
from typing import Any, Dict, List, Optional, Tuple

CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
WORD_RE = re.compile(r"[A-Za-z0-9_]{2,}")
DEFAULT_DIM = 384


class EmbeddingUnavailable(RuntimeError):
    """嵌入后端不可用（缺依赖、未配置或调用失败）。"""


class BaseEmbedder:
    name = "base"

    def embed_documents(self, texts: List[str]) -> List[List[float]]:  # pragma: no cover
        raise NotImplementedError

    def embed_query(self, text: str) -> List[float]:  # pragma: no cover
        raise NotImplementedError

    def info(self) -> Dict[str, Any]:  # pragma: no cover
        raise NotImplementedError


def _tokens(text: str) -> List[str]:
    cjk = CJK_RE.findall(text or "")
    bigrams = ["".join(cjk[i:i + 2]) for i in range(len(cjk) - 1)]
    unigrams = list(cjk)
    words = [w.lower() for w in WORD_RE.findall(text or "")]
    return unigrams + bigrams + words


class HashingEmbedder(BaseEmbedder):
    """零依赖确定性嵌入：token 哈希到固定维度并 L2 归一化。

    不是语义模型，只保证「同词相近、可复现、可离线测试」；真实写作请在
    project.json 的 settings.retrieval.embedding 里换成 provider="repo"。
    """

    name = "hash"

    def __init__(self, model: str = f"ainovel-hash-{DEFAULT_DIM}", dim: int = DEFAULT_DIM) -> None:
        match = re.search(r"(\d+)$", model or "")
        self.dim = int(dim or (match.group(1) if match else DEFAULT_DIM))
        self.model = model or f"ainovel-hash-{self.dim}"

    def embed_query(self, text: str) -> List[float]:
        vector = [0.0] * self.dim
        for token in _tokens(text):
            digest = hashlib.md5(token.encode("utf-8")).digest()
            index = int.from_bytes(digest[:4], "big") % self.dim
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vector[index] += sign
        norm = math.sqrt(sum(value * value for value in vector))
        if norm <= 0:
            return vector
        return [value / norm for value in vector]

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        return [self.embed_query(text) for text in texts]

    def info(self) -> Dict[str, Any]:
        return {"provider": self.name, "model": self.model, "dim": self.dim, "normalize": True}


def _repo_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def load_repo_embedding_module():
    """按文件路径加载仓库的 embedding_adapters；缺依赖时抛 EmbeddingUnavailable。"""
    path = os.path.join(_repo_root(), "embedding_adapters.py")
    if not os.path.isfile(path):
        raise EmbeddingUnavailable("找不到仓库根目录的 embedding_adapters.py")
    spec = importlib.util.spec_from_file_location("_ainovel_embedding_adapters", path)
    if spec is None or spec.loader is None:  # pragma: no cover
        raise EmbeddingUnavailable("无法加载 embedding_adapters.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("_ainovel_embedding_adapters", module)
    try:
        spec.loader.exec_module(module)
    except Exception as error:  # ImportError(langchain/requests) 或其它初始化异常
        raise EmbeddingUnavailable(
            f"embedding_adapters 依赖不可用：{type(error).__name__}: {error}"
        ) from error
    return module


class RepoEmbedder(BaseEmbedder):
    """包装仓库 embedding_adapters 的统一适配器。"""

    name = "repo"

    def __init__(self, config: Dict[str, Any]) -> None:
        module = load_repo_embedding_module()
        interface_format = str(config.get("interface_format") or "openai")
        api_key = str(config.get("api_key") or "")
        if not api_key and config.get("api_key_env"):
            api_key = os.environ.get(str(config["api_key_env"]), "")
        self.model = str(config.get("model") or "")
        try:
            self._adapter = module.create_embedding_adapter(
                interface_format,
                api_key,
                str(config.get("base_url") or ""),
                self.model,
            )
        except Exception as error:
            raise EmbeddingUnavailable(
                f"创建嵌入适配器失败（{interface_format}）：{type(error).__name__}: {error}"
            ) from error
        self.interface_format = interface_format
        self.base_url = str(config.get("base_url") or "")
        self._dim = int(config.get("dim") or 0)

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        try:
            vectors = self._adapter.embed_documents(list(texts))
        except Exception as error:
            raise EmbeddingUnavailable(f"批量嵌入失败：{type(error).__name__}: {error}") from error
        vectors = [list(v or []) for v in (vectors or [])]
        if len(vectors) != len(texts) or any(not v for v in vectors):
            raise EmbeddingUnavailable("嵌入返回为空或数量不匹配")
        return vectors

    def embed_query(self, text: str) -> List[float]:
        try:
            vector = list(self._adapter.embed_query(text) or [])
        except Exception as error:
            raise EmbeddingUnavailable(f"查询嵌入失败：{type(error).__name__}: {error}") from error
        if not vector:
            raise EmbeddingUnavailable("查询嵌入返回为空")
        return vector

    def info(self) -> Dict[str, Any]:
        if not self._dim:
            self._dim = len(self.embed_query("维度探测"))
        return {
            "provider": self.name,
            "interface_format": self.interface_format,
            "model": self.model,
            "base_url": self.base_url,
            "dim": self._dim,
            "normalize": False,
        }


_EMBEDDER_CACHE: Dict[str, Tuple[BaseEmbedder, Dict[str, Any]]] = {}


def _cache_key(embedding: Dict[str, Any]) -> str:
    return "|".join(str(embedding.get(key) or "") for key in (
        "provider", "model", "dim", "interface_format", "base_url", "api_key_env",
    ))


def build_embedder(config: Dict[str, Any]) -> Tuple[Optional[BaseEmbedder], Dict[str, Any], str]:
    """按配置构造嵌入器；返回 (embedder, info, 失败原因)。失败不抛异常。"""
    embedding = dict(config or {})
    provider = str(embedding.get("provider") or "hash").lower()
    cache_key = _cache_key(embedding)
    if cache_key in _EMBEDDER_CACHE:
        embedder, info = _EMBEDDER_CACHE[cache_key]
        return embedder, dict(info), ""
    if provider in ("hash", "offline", "mock"):
        embedder = HashingEmbedder(
            model=str(embedding.get("model") or f"ainovel-hash-{DEFAULT_DIM}"),
            dim=int(embedding.get("dim") or DEFAULT_DIM),
        )
        info = embedder.info()
        _EMBEDDER_CACHE[cache_key] = (embedder, info)
        return embedder, dict(info), ""
    if provider in ("repo", "embedding_adapters"):
        try:
            embedder = RepoEmbedder(embedding)
            info = embedder.info()
            _EMBEDDER_CACHE[cache_key] = (embedder, info)
            return embedder, dict(info), ""
        except EmbeddingUnavailable as error:
            return None, {"provider": provider, "model": embedding.get("model") or ""}, str(error)
    return None, {"provider": provider, "model": embedding.get("model") or ""}, f"未知嵌入 provider：{provider}"
