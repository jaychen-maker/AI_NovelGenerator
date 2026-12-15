# ainovel/llm/router.py
# -*- coding: utf-8 -*-
"""角色 → 模型链路由，含错误分类降级与「PolicyBlocked 本章切本地」。

规则（技术方案 §6.3）：
- 链内按顺序尝试，云端在前、本地兜底；
- PolicyBlocked 只影响当前章：切到本地并锁定本章，后续步骤继续本地，避免文风断裂；
- 下一章重新按链选择（除非用户禁用本地）；
- 没有任何本地 binding 时明确抛 PolicyBlockedError，不静默降质。
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional

from ..domain import LLMRequest, LLMResponse, ModelBinding
from ..errors import (
    KIND_AUTH,
    KIND_INVALID_JSON,
    KIND_POLICY,
    KIND_RATE_LIMIT,
    KIND_TIMEOUT,
    LLMError,
    PolicyBlockedError,
)
from ..util import now_iso
from .cost import compute_cost
from .providers import BaseProvider, build_provider
from .roles import default_roles

EventCallback = Callable[[Dict[str, Any]], None]


class ChapterPolicyLock:
    """记录「哪一章已切本地」。可挂持久化回调，让断点续跑仍走本地。"""

    def __init__(self, persist: Optional[Callable[[int, str], None]] = None) -> None:
        self.locked: Dict[int, str] = {}
        self._persist = persist

    def lock(self, chapter: int, role: str = "") -> None:
        self.locked[int(chapter)] = role or "writer"
        if self._persist:
            self._persist(int(chapter), role)

    def set_persist(self, persist: Optional[Callable[[int, str], None]]) -> None:
        self._persist = persist

    def is_locked(self, chapter: int) -> bool:
        return int(chapter) in self.locked

    def unlock(self, chapter: int) -> None:
        self.locked.pop(int(chapter), None)


class RoleRouter:
    def __init__(
        self,
        roles_config: Optional[Dict[str, Any]] = None,
        *,
        providers: Optional[Dict[str, BaseProvider]] = None,
        journal: Any = None,
        policy_lock: Optional[ChapterPolicyLock] = None,
        on_event: Optional[EventCallback] = None,
        retry_delay: float = 0.0,
    ) -> None:
        config = roles_config if roles_config and roles_config.get("roles") else default_roles()
        self.config = config
        self.roles: Dict[str, Any] = config.get("roles") or {}
        self.providers: Dict[str, BaseProvider] = dict(providers or {})
        self.journal = journal
        self.policy_lock = policy_lock or ChapterPolicyLock()
        self.on_event = on_event
        self.retry_delay = retry_delay
        self.max_attempts = int(config.get("max_attempts_per_binding") or 2)
        self.lock_local_after_policy = bool(config.get("lock_local_after_policy", True))
        self.calls: List[Dict[str, Any]] = []

    # ------------------------------------------------------------------ 内部
    def _emit(self, event_type: str, **fields: Any) -> None:
        payload = {"type": event_type, "ts": now_iso(), **fields}
        if self.on_event:
            try:
                self.on_event(payload)
            except Exception:  # pragma: no cover - 回调异常不能打断生成
                pass

    def bindings_for(self, role: str) -> List[ModelBinding]:
        role_cfg = (self.roles.get(role) or {}).get("bindings")
        if not role_cfg:
            role_cfg = ((self.roles.get("writer") or {}).get("bindings") or [])
        return [ModelBinding.from_dict(item) for item in role_cfg if isinstance(item, dict)]

    def _provider_for(self, binding: ModelBinding) -> BaseProvider:
        key = binding.name or binding.provider
        if key in self.providers:
            return self.providers[key]
        provider = build_provider(binding, registry=self.providers)
        self.providers[key] = provider
        return provider

    def _record_failure(self, binding: ModelBinding, request: LLMRequest, error: LLMError, attempt: int) -> None:
        row = {
            "binding": binding.name,
            "provider": binding.provider,
            "model": binding.model,
            "local": binding.local,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "latency_ms": 0,
            "cost_usd": 0.0,
        }
        if self.journal:
            self.journal.record_call(
                SimpleNamespace(**row),
                role=request.role,
                task=request.task,
                chapter=request.chapter,
                status="error",
                kind=error.kind,
            )
        self._emit(
            "model_error",
            chapter=request.chapter,
            role=request.role,
            task=request.task,
            binding=binding.name,
            kind=error.kind,
            attempt=attempt,
            message=error.message,
        )

    # ------------------------------------------------------------------ 主入口
    def call(self, request: LLMRequest) -> LLMResponse:
        bindings = self.bindings_for(request.role)
        if not bindings:
            raise LLMError(f"角色 {request.role} 没有可用模型绑定", kind="provider")

        locked = self.policy_lock.is_locked(request.chapter)
        if locked:
            local_bindings = [b for b in bindings if b.local]
            if not local_bindings:
                raise PolicyBlockedError(
                    f"第 {request.chapter} 章已锁定本地，但角色 {request.role} 没有本地 binding"
                )
            bindings = local_bindings

        last_error: Optional[LLMError] = None
        index = 0
        while index < len(bindings):
            binding = bindings[index]
            provider = self._provider_for(binding)
            policy_switched = False
            for attempt in range(1, self.max_attempts + 1):
                started = time.monotonic()
                try:
                    response = provider.complete(binding, request)
                except LLMError as error:
                    last_error = error
                    self._record_failure(binding, request, error, attempt)
                    if error.kind == KIND_POLICY:
                        # 只锁本章；不重试同一云端，直接切到链上第一条本地 binding。
                        # 用户可在设置里关闭「审查时自动切本地」：本次调用仍切本地，但不锁定后续步骤。
                        if self.lock_local_after_policy:
                            self.policy_lock.lock(request.chapter, request.role)
                        local_rest = [b for b in bindings[index + 1:] if b.local]
                        self._emit(
                            "fallback",
                            chapter=request.chapter,
                            role=request.role,
                            task=request.task,
                            **{"from": binding.name, "to": local_rest[0].name if local_rest else None},
                            reason=KIND_POLICY,
                        )
                        if not local_rest:
                            raise PolicyBlockedError(
                                f"第 {request.chapter} 章的 {request.role} 被内容策略拦截，且链上没有本地模型；"
                                "请配置 Ollama/LM Studio 后重试"
                            ) from error
                        bindings = local_rest
                        policy_switched = True
                        break
                    if error.kind in (KIND_RATE_LIMIT, KIND_TIMEOUT) and attempt < self.max_attempts \
                            and not request.no_retry:
                        if self.retry_delay:
                            time.sleep(self.retry_delay)
                        continue
                    if error.kind == KIND_INVALID_JSON and attempt < self.max_attempts \
                            and not request.no_retry:
                        continue
                    if error.kind == KIND_AUTH:
                        self._emit(
                            "auth_failed",
                            chapter=request.chapter,
                            role=request.role,
                            binding=binding.name,
                            message=error.message,
                        )
                    break
                else:
                    cost = compute_cost(binding, response.prompt_tokens, response.completion_tokens)
                    response.cost_usd = cost
                    response.local = binding.local
                    self.calls.append(
                        {
                            "chapter": request.chapter,
                            "role": request.role,
                            "task": request.task,
                            "binding": binding.name,
                            "model": binding.model,
                            "local": binding.local,
                            "latency_ms": response.latency_ms,
                            "prompt_tokens": response.prompt_tokens,
                            "completion_tokens": response.completion_tokens,
                            "cost_usd": cost,
                        }
                    )
                    if self.journal:
                        self.journal.record_call(response, role=request.role, task=request.task,
                                                 chapter=request.chapter)
                    self._emit(
                        "model_call",
                        chapter=request.chapter,
                        role=request.role,
                        task=request.task,
                        binding=binding.name,
                        model=binding.model,
                        local=binding.local,
                        prompt_tokens=response.prompt_tokens,
                        completion_tokens=response.completion_tokens,
                        latency_ms=response.latency_ms,
                        cost_usd=cost,
                    )
                    return response
            if policy_switched:
                index = 0
                continue
            index += 1

        if last_error is not None:
            raise last_error
        raise LLMError("所有模型绑定均失败", kind="provider")
