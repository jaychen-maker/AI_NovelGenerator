# ainovel/retrieval/rerank.py
# -*- coding: utf-8 -*-
"""重排接口。

默认提供两种：
- none：保持向量分数排序；
- hybrid：向量分数 + 关键词重叠率加权（纯本地、确定性）。

接入重排模型（bge-reranker / LLM 打分）时，实现 `Reranker` 协议并用
`register_reranker("llm", factory)` 注册，然后在 project.json 里把
settings.retrieval.rerank.mode 设为 "llm" 即可，不需要改引擎。
"""

from __future__ import annotations

import json
import os
import re
import urllib.request
from typing import Any, Callable, Dict, List

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
_WORD_RE = re.compile(r"[A-Za-z0-9_]{2,}")


class Reranker:
    name = "base"

    def rerank(self, query: str, hits: List[Dict[str, Any]], k: int) -> List[Dict[str, Any]]:  # pragma: no cover
        raise NotImplementedError


def _tokens(text: str) -> set:
    cjk = _CJK_RE.findall(text or "")
    grams = {"".join(cjk[i:i + 2]) for i in range(len(cjk) - 1)}
    words = {word.lower() for word in _WORD_RE.findall(text or "")}
    return grams | words


class NoopReranker(Reranker):
    name = "none"

    def rerank(self, query: str, hits: List[Dict[str, Any]], k: int) -> List[Dict[str, Any]]:
        return list(hits)[:k]


class HybridReranker(Reranker):
    """向量分数 + 查询词重叠；只重排，不新增召回。"""

    name = "hybrid"

    def __init__(self, vector_weight: float = 0.75) -> None:
        self.vector_weight = min(1.0, max(0.0, float(vector_weight)))

    def rerank(self, query: str, hits: List[Dict[str, Any]], k: int) -> List[Dict[str, Any]]:
        query_tokens = _tokens(query)
        ranked: List[Dict[str, Any]] = []
        for hit in hits:
            text_tokens = _tokens(str(hit.get("text") or ""))
            overlap = len(query_tokens & text_tokens) / max(1, len(query_tokens)) if query_tokens else 0.0
            vector_score = float(hit.get("vector_score", hit.get("score") or 0.0))
            score = self.vector_weight * vector_score + (1 - self.vector_weight) * overlap
            ranked.append({**hit, "score": round(score, 6), "vector_score": round(vector_score, 6),
                           "keyword_overlap": round(overlap, 4)})
        ranked.sort(key=lambda item: item["score"], reverse=True)
        return ranked[:k]


class LLMReranker(Reranker):
    """用 OpenAI 兼容模型给召回块打分；任何失败都回退 hybrid。"""

    name = "llm"

    def __init__(self, config: Dict[str, Any]) -> None:
        self.base_url = str(config.get("base_url") or "").strip()
        self.model = str(config.get("model") or "").strip()
        self.api_key = str(config.get("api_key") or "").strip()
        if not self.api_key and config.get("api_key_env"):
            self.api_key = os.environ.get(str(config["api_key_env"]), "").strip()
        self.timeout = float(config.get("timeout") or 30)
        self.fallback = HybridReranker(float(config.get("vector_weight") or 0.75))

    def _endpoint(self) -> str:
        base = self.base_url.rstrip("/")
        if not base:
            return ""
        if not re.search(r"/v\d+$", base):
            base += "/v1"
        return base + "/chat/completions"

    def rerank(self, query: str, hits: List[Dict[str, Any]], k: int) -> List[Dict[str, Any]]:
        endpoint = self._endpoint()
        if not endpoint or not self.model or not hits:
            return self.fallback.rerank(query, hits, k)
        passages = [
            {"id": index, "text": str(hit.get("text") or "")[:240]}
            for index, hit in enumerate(hits)
        ]
        prompt = (
            "给下面每个片段与查询的相关性打分（0-1，只输出 JSON）。\n"
            f"查询：{query}\n片段：{json.dumps(passages, ensure_ascii=False)}\n"
            '输出格式：{"scores":[{"id":0,"score":0.8}]}'
        )
        payload = json.dumps({
            "model": self.model,
            "temperature": 0,
            "messages": [{"role": "user", "content": prompt}],
        }).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = urllib.request.Request(endpoint, data=payload, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                body = json.loads(response.read().decode("utf-8", errors="replace"))
            content = body["choices"][0]["message"]["content"]
            data = json.loads(content[content.find("{"): content.rfind("}") + 1])
            scores = {int(item["id"]): float(item["score"]) for item in data.get("scores") or []}
            if not scores:
                raise ValueError("empty scores")
            ranked = [
                {**hit, "llm_score": round(scores.get(index, 0.0), 4),
                 "score": round(scores.get(index, 0.0), 6)}
                for index, hit in enumerate(hits)
            ]
            ranked.sort(key=lambda item: item["score"], reverse=True)
            return ranked[:k]
        except Exception:
            return self.fallback.rerank(query, hits, k)


_RERANKERS: Dict[str, Callable[[Dict[str, Any]], Reranker]] = {
    "none": lambda _cfg: NoopReranker(),
    "hybrid": lambda cfg: HybridReranker(float(cfg.get("vector_weight") or 0.75)),
    "llm": lambda cfg: LLMReranker(cfg),
}


def register_reranker(name: str, factory: Callable[[Dict[str, Any]], Reranker]) -> None:
    """注册自定义重排（例如接 bge-reranker 或 LLM 打分）。"""
    _RERANKERS[str(name).lower()] = factory


def build_reranker(config: Dict[str, Any]) -> Reranker:
    cfg = dict(config or {})
    mode = str(cfg.get("mode") or "hybrid").lower()
    if cfg.get("enabled") is False:
        mode = "none"
    factory = _RERANKERS.get(mode)
    if factory is None:
        return NoopReranker()
    try:
        return factory(cfg)
    except Exception:  # pragma: no cover - 自定义重排初始化失败不应阻断生成
        return NoopReranker()
