# ainovel/errors.py
# -*- coding: utf-8 -*-
"""异常与错误分类。

模型调用的错误必须能区分「被内容策略拦截 / 限流 / 超时 / 鉴权 / 空回复 /
JSON 非法 / 网络」，因为只有 PolicyBlocked 会触发「本章切本地并锁定」，
其他错误走普通降级，不能全局熔断。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

# 错误类别
KIND_POLICY = "policy_blocked"
KIND_RATE_LIMIT = "rate_limit"
KIND_TIMEOUT = "timeout"
KIND_AUTH = "auth"
KIND_EMPTY = "empty"
KIND_INVALID_JSON = "invalid_json"
KIND_NETWORK = "network"
KIND_QUOTA = "quota"
KIND_PROVIDER = "provider"

ALL_KINDS = (
    KIND_POLICY,
    KIND_RATE_LIMIT,
    KIND_TIMEOUT,
    KIND_AUTH,
    KIND_EMPTY,
    KIND_INVALID_JSON,
    KIND_NETWORK,
    KIND_QUOTA,
    KIND_PROVIDER,
)

# 可以尝试下一条 binding 的错误；policy 不重试同一云端
FALLBACK_KINDS = (
    KIND_POLICY,
    KIND_RATE_LIMIT,
    KIND_TIMEOUT,
    KIND_EMPTY,
    KIND_INVALID_JSON,
    KIND_NETWORK,
    KIND_QUOTA,
)


class AinovelError(Exception):
    """引擎异常的基类。"""

    def __init__(self, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.message = message
        self.extra: Dict[str, Any] = extra

    def to_dict(self) -> Dict[str, Any]:
        return {"error": type(self).__name__, "message": self.message, **self.extra}


class ProjectError(AinovelError):
    """项目目录/结构不合法。"""


class BibleDegradedError(ProjectError):
    """设定库损坏或将被空结构覆盖：拒绝写入，并留下 story_bible/backup 备份。"""

    def __init__(self, message: str, *, paths: Optional[Any] = None,
                 backup_dir: str = "", **extra: Any) -> None:
        super().__init__(message, paths=list(paths or []), backup_dir=backup_dir, **extra)


class ConfigError(AinovelError):
    """配置缺失或非法（roles.json、style_profile.json 等）。"""


class BudgetExceededError(AinovelError):
    """上下文预算无法满足（P0/P1 已无法再裁）。"""


class PolicyBlockedError(AinovelError):
    """云端被内容策略拦截，且没有可用的本地 binding。"""


class LedgerConflictError(AinovelError):
    """账本写入冲突（乐观锁/重复 delta）。"""


class CheckpointError(AinovelError):
    """断点状态不可用。"""


class LLMError(AinovelError):
    """模型调用错误，带可判定的类别。"""

    kind: str = KIND_PROVIDER
    retryable: bool = True

    def __init__(
        self,
        message: str,
        *,
        kind: Optional[str] = None,
        provider: str = "",
        model: str = "",
        status: Optional[int] = None,
        retryable: Optional[bool] = None,
        **extra: Any,
    ) -> None:
        super().__init__(message, **extra)
        if kind:
            self.kind = kind
        self.provider = provider
        self.model = model
        self.status = status
        if retryable is not None:
            self.retryable = retryable

    def to_dict(self) -> Dict[str, Any]:
        data = super().to_dict()
        data.update(
            {
                "kind": self.kind,
                "provider": self.provider,
                "model": self.model,
                "status": self.status,
                "retryable": self.retryable,
            }
        )
        return data


class PolicyBlocked(LLMError):
    kind = KIND_POLICY
    retryable = False


class RateLimitError(LLMError):
    kind = KIND_RATE_LIMIT


class LLMTimeoutError(LLMError):
    kind = KIND_TIMEOUT


class AuthError(LLMError):
    kind = KIND_AUTH
    retryable = False


class EmptyResponseError(LLMError):
    kind = KIND_EMPTY


class InvalidJSONError(LLMError):
    kind = KIND_INVALID_JSON


class NetworkError(LLMError):
    kind = KIND_NETWORK


class QuotaError(LLMError):
    kind = KIND_QUOTA
    retryable = False


_ERROR_BY_KIND = {
    KIND_POLICY: PolicyBlocked,
    KIND_RATE_LIMIT: RateLimitError,
    KIND_TIMEOUT: LLMTimeoutError,
    KIND_AUTH: AuthError,
    KIND_EMPTY: EmptyResponseError,
    KIND_INVALID_JSON: InvalidJSONError,
    KIND_NETWORK: NetworkError,
    KIND_QUOTA: QuotaError,
}


def error_for_kind(kind: str, message: str, **kwargs: Any) -> LLMError:
    """按类别构造异常，测试与 mock provider 用。"""
    cls = _ERROR_BY_KIND.get(kind, LLMError)
    return cls(message, **kwargs)


_POLICY_HINTS = (
    "content_policy_violation",
    "content_filter",
    "responsibleaipolicyviolation",
    "safety",
    "敏感",
    "违规",
    "blocked",
)
_AUTH_HINTS = ("invalid_api_key", "unauthorized", "authentication", "invalid key", "401", "403")
_QUOTA_HINTS = ("insufficient_quota", "quota", "402", "余额")


def classify_http_error(status: int, body: str = "", provider: str = "", model: str = "") -> LLMError:
    """把 HTTP 状态码 + 响应体归类成具体异常。

    真实厂商的 body 里通常带 error.code / error.type / finish_reason，
    用关键字判断即可覆盖 OpenAI / DeepSeek / Azure / Gemini 的主要形态。
    """
    text = (body or "").lower()
    kwargs = dict(provider=provider, model=model, status=status)

    if status in (400, 403) and any(h in text for h in _POLICY_HINTS):
        return PolicyBlocked(f"内容策略拦截(HTTP {status})", **kwargs)
    if status == 429:
        return RateLimitError("请求被限流(HTTP 429)", **kwargs)
    if status in (401, 403) or any(h in text for h in _AUTH_HINTS):
        return AuthError(f"鉴权失败(HTTP {status})", **kwargs)
    if status == 402 or any(h in text for h in _QUOTA_HINTS):
        return QuotaError(f"账户额度不足(HTTP {status})", **kwargs)
    if status == 408 or status == 504:
        return LLMTimeoutError(f"网关超时(HTTP {status})", **kwargs)
    if status >= 500:
        return NetworkError(f"服务端错误(HTTP {status})", **kwargs)
    if status == 400 and "json" in text:
        return InvalidJSONError(f"请求体被拒(HTTP {status})", **kwargs)
    return LLMError(f"请求失败(HTTP {status})", **kwargs)


def classify_finish_reason(finish_reason: str, provider: str = "", model: str = "") -> Optional[LLMError]:
    """根据 finish_reason 判断是否需要归类为拦截/空回复。"""
    reason = (finish_reason or "").lower()
    if reason in ("content_filter", "safety", "blocked"):
        return PolicyBlocked("finish_reason 表示内容被拦截", provider=provider, model=model)
    return None
