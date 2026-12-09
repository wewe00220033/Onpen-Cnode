"""Typed contracts, verdicts, records, and exception hierarchy for Infinall runtime."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class ErrorClass(str, Enum):
    TERMINAL = "terminal"
    RATE_LIMIT = "rate_limit"
    AUTH = "auth"
    WAF = "waf"
    TRANSIENT = "transient"
    INCOMPLETE = "incomplete"


class InfinallError(RuntimeError):
    """Base error for Infinall client & bridge operations."""


class InfinallConfigError(InfinallError):
    """Raised when configuration or lock requirements fail validation."""


class InfinallTerminalError(InfinallError):
    """Non-retryable upstream refusal / empty response (NEVER burn accounts)."""

    def __init__(self, message: str, error_code: str = "empty_response") -> None:
        super().__init__(message)
        self.error_code = error_code


class AuthExpiredError(InfinallError):
    """Raised when access/refresh credentials are missing, expired, or revoked."""

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class PoolExhaustedError(AuthExpiredError):
    """Raised when no pool accounts are currently ready; carries structured pool diagnostics."""

    def __init__(
        self,
        message: str,
        pool_summary: Optional[Dict[str, Any]] = None,
        status_code: Optional[int] = None,
    ) -> None:
        super().__init__(message, status_code=status_code)
        self.pool_summary = dict(pool_summary or {})


class RateLimitError(InfinallError):
    """Raised when server returns HTTP 429; carries cooldown duration & server header hints."""

    def __init__(
        self,
        message: str,
        retry_after_sec: Optional[int] = None,
        *,
        has_server_hint: bool = False,
        rate_limit: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.retry_after_sec = retry_after_sec
        self.has_server_hint = bool(has_server_hint)
        self.rate_limit = dict(rate_limit or {}) if rate_limit else None


class WafOrCaptchaBlockError(InfinallError):
    """Raised when WAF/CAPTCHA gate blocks Pure-HTTP requests."""


class TransientUpstreamError(InfinallError):
    """Pre-delta transient upstream/network 5xx failure safe to retry or fail over."""


class PreDeltaEmptyResponse(TransientUpstreamError):
    """Pre-delta empty upstream completion (0 text tokens) safe to probe and fail over."""


@dataclass(frozen=True)
class ModePolicyContract:
    """Enforces owner runtime rules: Thinking Max, web_search ON, research_mode OFF."""

    thinking: bool
    effort: str
    web_search: bool
    allow_research_mode: bool
    memory_enabled: bool
    autoreg_enabled: bool
    timezone: str


@dataclass(frozen=True)
class GuardVerdict:
    """Structured decision emitted by every runtime guard (modeled after Arena)."""

    passed: bool
    guard: str
    action: str  # allow | warn | drop_param | deny_retry | deny_block | keep_account
    reason: str = ""
    detail: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "guard": self.guard,
            "passed": self.passed,
            "action": self.action,
            "reason": self.reason,
            "detail": self.detail,
        }


@dataclass
class GuardReport:
    """Collects guard verdicts evaluated during a single request/turn."""

    verdicts: List[GuardVerdict] = field(default_factory=list)

    def record(self, verdict: GuardVerdict) -> GuardVerdict:
        self.verdicts.append(verdict)
        return verdict

    def blocked(self) -> List[GuardVerdict]:
        return [v for v in self.verdicts if not v.passed]


@dataclass(frozen=True)
class ChatRequest:
    """Normalized outbound Infinall chat payload contract."""

    message: str
    model: str
    conversation_id: str
    history: List[Dict[str, Any]]
    doc_ids: List[str]
    user_seq: int
    web_search: bool
    thinking: bool
    effort: Optional[str]
    research_mode: Optional[str]
    council_models: Optional[List[str]]
    chairman: Optional[str]
    title: str
    timezone: str


@dataclass(frozen=True)
class StreamEvent:
    """Normalized SSE / client event envelope."""

    type: str
    text: str = ""
    id: int = 0
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AccountRecord:
    """Normalized pool account snapshot."""

    email: str
    device_id: str
    access_token: str
    refresh_token: str
    expires_at: int = 0
    active: bool = True
    status: str = "active"
    total_credits: int = 0
    last_used_at: float = 0.0
