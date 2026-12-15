# ainovel/quality/loop.py
# -*- coding: utf-8 -*-
"""去 AI 味闭环：规则 + LLM 评审 + 检测评分，最多两轮，只改问题 span。

闭环不直接调模型：把「修订一段」和「重新审校」作为回调注入，
既能在引擎里跑真实模型，也能在测试里用假回调验证收敛与熔断。

每轮记录：目标段落数、实际替换段数、修订前后指标与 AI 味分数，
由调用方落盘到 drafts/NNNN.style.json。

v0.7.1：文风/检测类问题只作为提示与评分信号，`_blocking` 永不把它们当成
阻塞项；两轮后仍有文风问题由调用方带 needs_review 提交。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..domain import Issue
from .detector import measure

ReviseFn = Callable[[str, List[Issue]], Optional[Tuple[str, int, List[Issue]]]]
GateFn = Callable[[Issue], bool]


@dataclass
class StyleLoopResult:
    text: str
    rounds: int = 0
    history: List[Dict[str, Any]] = field(default_factory=list)
    metrics_before: Dict[str, Any] = field(default_factory=dict)
    metrics_after: Dict[str, Any] = field(default_factory=dict)
    converged: bool = False
    stopped_reason: str = ""
    issues: List[Issue] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "rounds": self.rounds,
            "converged": self.converged,
            "stopped_reason": self.stopped_reason,
            "metrics_before": self.metrics_before,
            "metrics_after": self.metrics_after,
            "history": self.history,
            "remaining_issues": [
                {"code": i.code, "severity": i.severity, "paragraph": i.paragraph}
                for i in self.issues
            ],
        }


def _summary(metrics: Dict[str, Any], issues: List[Issue]) -> Dict[str, Any]:
    return {
        "score": metrics.get("score"),
        "level": metrics.get("level"),
        "avg_sentence_len": metrics.get("avg_sentence_len"),
        "short_ratio": metrics.get("short_ratio"),
        "banned_hits": metrics.get("banned_hits"),
        "connector_hits": metrics.get("connector_hits"),
        "metaphor_density": metrics.get("metaphor_density"),
        "ai_phrase_hits": metrics.get("ai_phrase_hits"),
        "blocking_issues": sum(1 for i in issues if i.blocking),
        "total_issues": len(issues),
    }


class StyleLoop:
    def __init__(self, *, profile: Dict[str, Any], max_rounds: int = 2, threshold: float = 35,
                 gate: Optional[GateFn] = None) -> None:
        self.profile = profile or {}
        self.max_rounds = max(1, int(max_rounds))
        self.threshold = float(threshold)
        self.gate = gate or (lambda issue: issue.paragraph is not None)

    def _targets(self, issues: List[Issue]) -> List[Issue]:
        return [i for i in issues if self.gate(i)]

    def _blocking(self, issues: List[Issue]) -> List[Issue]:
        """v0.7.1：style/detect 类问题最高 major，但永不阻塞成稿。"""
        return [i for i in self._targets(issues)
                if i.blocking and i.kind not in ("style", "detect")]

    def run(self, text: str, issues: List[Issue], revise: ReviseFn) -> StyleLoopResult:
        current_text = text
        current_issues = list(issues or [])
        before_metrics = measure(current_text, self.profile, current_issues)
        result = StyleLoopResult(
            text=current_text,
            metrics_before=before_metrics,
            metrics_after=before_metrics,
            issues=current_issues,
        )

        converged = (before_metrics["score"] <= self.threshold
                     and not self._blocking(current_issues))
        while result.rounds < self.max_rounds and not converged:
            targets = self._targets(current_issues)
            if not targets:
                result.stopped_reason = "no_located_targets"
                break
            outcome = revise(current_text, targets)
            if not outcome:
                result.stopped_reason = result.stopped_reason or "revise_failed"
                break
            new_text, replaced, new_issues = outcome
            after_metrics = measure(new_text, self.profile, new_issues)
            result.rounds += 1
            result.history.append({
                "round": result.rounds,
                "targets": len(targets),
                "replaced_paragraphs": int(replaced),
                "target_codes": sorted({i.code for i in targets}),
                "before": _summary(before_metrics, current_issues),
                "after": _summary(after_metrics, new_issues),
            })
            current_text = new_text
            current_issues = list(new_issues or [])
            before_metrics = after_metrics
            converged = (after_metrics["score"] <= self.threshold
                         and not self._blocking(current_issues))
            if replaced == 0 and not converged:
                result.stopped_reason = "no_change"
                break

        result.text = current_text
        result.issues = current_issues
        result.metrics_after = before_metrics
        result.converged = converged
        if converged and not result.stopped_reason:
            result.stopped_reason = "converged"
        if not result.stopped_reason and result.rounds >= self.max_rounds:
            result.stopped_reason = "max_rounds"
        return result
