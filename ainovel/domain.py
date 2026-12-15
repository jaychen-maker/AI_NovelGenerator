# ainovel/domain.py
# -*- coding: utf-8 -*-
"""领域模型（纯数据，无 IO）。"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional


@dataclass
class ModelBinding:
    """角色模型链中的一条绑定。"""

    name: str
    provider: str  # openai_compatible | ollama | mock
    model: str
    base_url: str = ""
    api_key: str = ""
    api_key_env: str = ""
    temperature: float = 0.8
    max_output: int = 4096
    timeout: float = 180.0
    local: bool = False
    segment_mode: bool = False
    price_in: float = 0.0  # 每 1K prompt token 的单价（USD）
    price_out: float = 0.0  # 每 1K completion token 的单价（USD）
    extra_headers: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data.pop("api_key", None)  # 不落盘、不外泄
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ModelBinding":
        allowed = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in data.items() if k in allowed})


@dataclass
class LLMRequest:
    role: str
    task: str
    system: str
    user: str
    chapter: int = 0
    max_output: Optional[int] = None
    temperature: Optional[float] = None
    timeout: Optional[float] = None  # 单次调用超时（秒）；None 时用 binding.timeout
    no_retry: bool = False  # 只允许一次尝试（审校等旁路调用，超时即降级）
    expect_json: bool = False
    meta: Dict[str, Any] = field(default_factory=dict)


@dataclass
class LLMResponse:
    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 0
    finish_reason: str = ""
    binding: str = ""
    provider: str = ""
    model: str = ""
    cost_usd: float = 0.0
    local: bool = False


@dataclass
class Issue:
    """一致性/文风问题。span 为全文偏移，paragraph 从 0 开始。"""

    code: str
    kind: str  # rule | style | reviewer
    severity: str  # blocker | major | minor
    message: str
    paragraph: Optional[int] = None
    span: Optional[List[int]] = None
    evidence: str = ""
    suggestion: str = ""
    source: str = ""
    chapter: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @property
    def blocking(self) -> bool:
        return self.severity in ("blocker", "major")


@dataclass
class AuditReport:
    chapter: int
    issues: List[Issue] = field(default_factory=list)
    checked_at: str = ""
    degraded: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "chapter": self.chapter,
            "checked_at": self.checked_at,
            "degraded": self.degraded,
            "issues": [i.to_dict() for i in self.issues],
        }

    def by_kind(self, kind: str) -> List[Issue]:
        return [i for i in self.issues if i.kind == kind]

    @property
    def blocking_issues(self) -> List[Issue]:
        return [i for i in self.issues if i.blocking]


@dataclass
class ContextSection:
    name: str
    priority: str  # P0..P4
    text: str
    pinned: bool = False
    trimmed: bool = False
    tokens: int = 0
    sources: List[Dict[str, Any]] = field(default_factory=list)

    def to_manifest(self, preview_chars: int = 120) -> Dict[str, Any]:
        preview = self.text[:preview_chars].replace("\n", " ")
        return {
            "name": self.name,
            "priority": self.priority,
            "pinned": self.pinned,
            "trimmed": self.trimmed,
            "tokens": self.tokens,
            "chars": len(self.text),
            "preview": preview,
        }


@dataclass
class ContextPack:
    chapter: int
    sections: List[ContextSection] = field(default_factory=list)
    budget: Dict[str, Any] = field(default_factory=dict)
    dropped: List[Dict[str, Any]] = field(default_factory=list)
    sources: List[Dict[str, Any]] = field(default_factory=list)
    degraded: List[str] = field(default_factory=list)
    over_budget: bool = False

    @property
    def total_tokens(self) -> int:
        return sum(s.tokens for s in self.sections)

    def section(self, name: str) -> Optional[ContextSection]:
        return next((s for s in self.sections if s.name == name), None)

    def render(self) -> str:
        parts = []
        for section in self.sections:
            if not section.text.strip():
                continue
            parts.append(f"【{section.priority}·{section.name}】\n{section.text.strip()}")
        return "\n\n".join(parts)

    def manifest(self) -> Dict[str, Any]:
        return {
            "chapter": self.chapter,
            "budget": self.budget,
            "total_tokens": self.total_tokens,
            "over_budget": self.over_budget,
            "sections": [s.to_manifest() for s in self.sections],
            "dropped": self.dropped,
            "sources": self.sources,
            "degraded": self.degraded,
        }

    def fingerprint(self) -> str:
        from .util import sha1_of

        return sha1_of(
            self.chapter,
            [(s.name, s.text) for s in self.sections],
        )


@dataclass
class ChapterResult:
    chapter: int
    status: str
    draft_path: str = ""
    final_path: str = ""
    audit_path: str = ""
    plan_path: str = ""
    issues: int = 0
    revisions: int = 0
    patch_incomplete: bool = False
    committed: bool = False
    duplicate_commit: bool = False
    policy_local: bool = False
    words: int = 0
    cost_usd: float = 0.0
    elapsed_ms: int = 0
    tokens: int = 0
    calls: int = 0
    segments: int = 0
    needs_review: bool = False
    review_codes: List[str] = field(default_factory=list)
    degraded: List[str] = field(default_factory=list)
    message: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class RunReport:
    project_dir: str
    chapters: List[ChapterResult] = field(default_factory=list)
    stopped_reason: str = ""
    cost_usd: float = 0.0
    elapsed_ms: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "project_dir": self.project_dir,
            "stopped_reason": self.stopped_reason,
            "cost_usd": round(self.cost_usd, 6),
            "elapsed_ms": self.elapsed_ms,
            "chapters": [c.to_dict() for c in self.chapters],
        }
