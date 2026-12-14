# ainovel/llm/budget.py
# -*- coding: utf-8 -*-
"""上下文预算：窗口、预留输出、安全边际与各分区配额。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict

from ..util import estimate_tokens

# 分区目标占比（见技术方案 §5.7）
SECTION_WEIGHTS: Dict[str, float] = {
    "style": 0.08,
    "task": 0.10,
    "hard_facts": 0.22,
    "near": 0.28,
    "mid": 0.16,
    "far": 0.06,
    "retrieved": 0.10,
}

# 裁剪顺序：先 P4，再远景/中景，最后近景
TRIM_ORDER = ("retrieved", "far", "mid", "near")


@dataclass
class Budget:
    window: int = 32768
    reserved_output: int = 4096
    safety_ratio: float = 0.05
    target_ratio: float = 0.85

    @property
    def input_budget(self) -> int:
        safety = int(self.window * self.safety_ratio)
        return max(512, self.window - self.reserved_output - safety)

    @property
    def target(self) -> int:
        return max(256, int(self.input_budget * self.target_ratio))

    def allocation(self, section: str) -> int:
        return max(64, int(self.target * SECTION_WEIGHTS.get(section, 0.05)))

    def to_dict(self) -> Dict[str, int]:
        return {
            "window": self.window,
            "reserved_output": self.reserved_output,
            "safety": int(self.window * self.safety_ratio),
            "input_budget": self.input_budget,
            "target": self.target,
        }

    @classmethod
    def from_settings(cls, settings: Dict[str, object]) -> "Budget":
        return cls(
            window=int(settings.get("context_window") or 32768),
            reserved_output=int(settings.get("reserved_output") or 4096),
            safety_ratio=float(settings.get("safety_ratio") or 0.05),
            target_ratio=float(settings.get("target_ratio") or 0.85),
        )


def tokens(text: str) -> int:
    return estimate_tokens(text)
