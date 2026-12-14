# ainovel/llm/cost.py
# -*- coding: utf-8 -*-
"""成本估算：按模型单价（USD / 1K token）计算，本地模型记 0 但保留 token 与耗时。"""

from __future__ import annotations

from typing import Any, Dict, Optional

from ..domain import ModelBinding

# 常见模型的默认单价（USD / 1K token），仅用于估算，可在 roles.json 里覆盖
_PRICES: Dict[str, tuple] = {
    "deepseek-chat": (0.00027, 0.0011),
    "deepseek-reasoner": (0.00055, 0.00219),
    "gpt-4o": (0.0025, 0.01),
    "gpt-4o-mini": (0.00015, 0.0006),
    "gpt-5": (0.00125, 0.01),
    "gemini-2.5-pro": (0.00125, 0.01),
    "gemini-2.5-flash": (0.0003, 0.0025),
    "claude-sonnet-4": (0.003, 0.015),
    "qwen": (0.0, 0.0),
}


def default_prices(model: str) -> tuple:
    name = (model or "").lower().split(":")[0]
    for key, price in _PRICES.items():
        if key in name:
            return price
    if any(tag in name for tag in ("ollama", "lmstudio", "vllm", "local")):
        return (0.0, 0.0)
    return (0.0, 0.0)


def compute_cost(binding: ModelBinding, prompt_tokens: int, completion_tokens: int) -> float:
    if binding.local:
        return 0.0
    price_in, price_out = binding.price_in, binding.price_out
    if price_in == 0.0 and price_out == 0.0:
        price_in, price_out = default_prices(binding.model)
    cost = prompt_tokens / 1000.0 * price_in + completion_tokens / 1000.0 * price_out
    return round(cost, 8)


def estimate_batch_cost(
    *,
    chapters: int,
    avg_prompt_tokens: int,
    avg_completion_tokens: int,
    bindings: Optional[list] = None,
) -> Dict[str, Any]:
    """批量前的成本区间：给出最便宜与最贵 binding 的估算。"""
    bindings = bindings or []
    if not bindings:
        return {
            "chapters": chapters,
            "estimated_cost_usd": [0.0, 0.0],
            "assumptions": {
                "avg_prompt_tokens": avg_prompt_tokens,
                "avg_completion_tokens": avg_completion_tokens,
            },
        }
    costs = []
    for binding in bindings:
        per_chapter = compute_cost(binding, avg_prompt_tokens, avg_completion_tokens)
        costs.append({"binding": binding.name, "model": binding.model, "per_chapter_usd": per_chapter,
                      "total_usd": round(per_chapter * chapters, 6)})
    totals = [c["total_usd"] for c in costs]
    return {
        "chapters": chapters,
        "estimated_cost_usd": [min(totals), max(totals)],
        "per_binding": costs,
        "assumptions": {
            "avg_prompt_tokens": avg_prompt_tokens,
            "avg_completion_tokens": avg_completion_tokens,
        },
    }
