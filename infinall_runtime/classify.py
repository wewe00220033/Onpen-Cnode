"""Single Source of Truth error classifier shared with plugin/guard_core.mjs."""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, Optional, Tuple

from .contracts import ErrorClass


def is_terminal_message(
    message: str,
    phrases: Iterable[str] = (),
    codes: Iterable[str] = (),
    err_code: str = "",
) -> bool:
    """Check strictly against unambiguous terminal markers (never match bare 'content' or code substrings inside prose)."""
    low_msg = str(message or "").lower()
    low_code = str(err_code or "").strip().lower()
    code_set = {str(c).strip().lower() for c in codes if str(c).strip()}
    if low_code and (low_code in code_set or low_code.startswith("upstream_blocked")):
        return True
    for phrase in phrases:
        p = str(phrase or "").strip().lower()
        if p and p in low_msg:
            return True
    for c in code_set:
        if c and re.search(rf"(?<![a-z0-9_]){re.escape(c)}(?![a-z0-9_])", low_msg):
            return True
    return False


def classify_error(
    status_code: Optional[int],
    message: str,
    phrases: Iterable[str] = (),
    codes: Iterable[str] = (),
    err_code: str = "",
) -> Tuple[ErrorClass, str]:
    """Unified classification across upstream HTTP status codes and SSE error messages."""
    low = str(message or "").lower()
    if is_terminal_message(message, phrases=phrases, codes=codes, err_code=err_code):
        code = err_code or ("stream_incomplete" if "incomplete" in low else "empty_response")
        return ErrorClass.TERMINAL, code
    if status_code in (403, 451) and any(w in low for w in ("waf", "captcha", "turnstile", "challenge", "awswaf")):
        return ErrorClass.WAF, "waf_blocked"
    if status_code == 429 or "rate limit" in low:
        return ErrorClass.RATE_LIMIT, "rate_limited"
    if status_code in (401, 403) or "token_expired" in low or "unauthorized" in low:
        return ErrorClass.AUTH, "auth_expired"
    if "incomplete" in low or err_code == "stream_incomplete":
        return ErrorClass.INCOMPLETE, "stream_incomplete"
    return ErrorClass.TRANSIENT, err_code or "upstream_error"


def format_openai_error(
    err_msg: str,
    is_terminal: bool,
    err_code: str = "empty_response",
    *,
    shield_cached: bool = False,
    handoff_mode: str = "fresh_chat_with_compaction",
) -> Dict[str, Any]:
    """
    Produce uniform OpenAI/OpenCode error JSON payload.
    Terminal blocks keep `[content_policy: <code>]` so OpenCode 2.4.5 treats them as non-retryable
    without Attempt 2 retries, while `empty_response` is classified separately from real
    content blocks (no `[content_blocked]` tag, no `content_blocked` classification).
    """
    if is_terminal:
        code_val = err_code or "empty_response"
        is_empty_resp = str(code_val).strip().lower() == "empty_response"
        core_msg = str(err_msg or "").strip()
        if core_msg.startswith("infinall_terminal_error:"):
            core_msg = core_msg[len("infinall_terminal_error:") :].strip()
        if is_empty_resp:
            core_msg = core_msg.replace("[content_blocked]", "").strip()
            prefix = "infinall_terminal_error:"
        else:
            prefix = (
                "infinall_terminal_error: [content_blocked]"
                if "[content_blocked]" not in core_msg
                else "infinall_terminal_error:"
            )
        msg = f"{prefix} {core_msg}".strip()
        if "content_policy" not in msg.lower():
            msg = f"{msg} [content_policy: {code_val}]"
        classification = "empty_response" if is_empty_resp else "content_blocked"
        return {
            "error": {
                "message": msg,
                "type": "infinall_terminal_error",
                "code": code_val,
                "classification": classification,
                "status": classification,
                "error_type": classification,
                "non_retryable": True,
                "shield_cached": bool(shield_cached),
                "handoff_mode": handoff_mode,
            }
        }
    return {
        "error": {
            "message": str(err_msg),
            "type": "server_error",
            "code": err_code or "upstream_error",
            "non_retryable": False,
        }
    }
