"""100% Pure-HTTP transport & unified auth_refresh (zero duplicate HTTP refresh logic)."""

from __future__ import annotations

import threading
import uuid
from typing import Any, Dict, Optional, Tuple

from curl_cffi import requests as cffi_requests

from .config import BridgeConfig, decode_jwt_payload
from .contracts import AuthExpiredError, InfinallError, RateLimitError, WafOrCaptchaBlockError

_THREAD_LOCAL = threading.local()


def new_session(cfg: BridgeConfig, *, keepalive: bool = True) -> cffi_requests.Session:
    """Return a thread-local keep-alive Session (reusing TLS/HTTP2) or isolated session when keepalive=False."""
    impersonate = str(cfg.endpoints.get("impersonate") or "chrome")
    if not keepalive:
        return cffi_requests.Session(impersonate=impersonate)
    cache = getattr(_THREAD_LOCAL, "sessions", None)
    if cache is None:
        cache = {}
        _THREAD_LOCAL.sessions = cache
    sess = cache.get(impersonate)
    if sess is None:
        sess = cffi_requests.Session(impersonate=impersonate)
        cache[impersonate] = sess
    else:
        try:
            sess.cookies.clear()
        except Exception:
            pass
    return sess


def reset_session(cfg: BridgeConfig) -> None:
    """Close and evict this thread's cached keep-alive Session after a transport drop/reset."""
    cache = getattr(_THREAD_LOCAL, "sessions", None)
    if not cache:
        return
    impersonate = str(cfg.endpoints.get("impersonate") or "chrome")
    sess = cache.pop(impersonate, None)
    if sess is not None:
        try:
            sess.close()
        except Exception:
            pass


def make_app_headers(
    cfg: BridgeConfig,
    token: Optional[str] = None,
    device_id: Optional[str] = None,
    referer: Optional[str] = None,
    accept: str = "*/*",
    content_type: Optional[str] = None,
) -> Dict[str, str]:
    app_base = str(cfg.endpoints["app_base"]).rstrip("/")
    hdrs = {
        "Origin": app_base,
        "Referer": referer or f"{app_base}/",
        "Accept": accept,
        "User-Agent": str(cfg.endpoints["user_agent"]),
        "x-device-id": device_id or str(uuid.uuid4()),
    }
    if token:
        hdrs["Authorization"] = f"Bearer {token}"
    if content_type:
        hdrs["Content-Type"] = content_type
    return hdrs


def check_waf_or_captcha(resp: Any, context: str = "") -> None:
    if resp is None:
        return
    txt = ""
    try:
        txt = (resp.text or "")[:1200].lower()
    except Exception:
        txt = ""
    hdrs = {str(k).lower(): str(v).lower() for k, v in getattr(resp, "headers", {}).items()}

    if hdrs.get("x-amzn-waf-action") in ("challenge", "captcha"):
        raise WafOrCaptchaBlockError(
            f"AWS WAF gate blocked {context} (HTTP {resp.status_code}, action={hdrs.get('x-amzn-waf-action')})."
        )
    if resp.status_code in (403, 451) and any(
        sig in txt for sig in ("awswaf", "cf-turnstile", "captcha", "challenge-platform", "verify you are human")
    ):
        raise WafOrCaptchaBlockError(f"Human/WAF gate blocked {context} (HTTP {resp.status_code}).")


def extract_rate_limit_headers(resp: Any) -> Dict[str, Any]:
    """Extract normalized x-ratelimit-* bucket counters & Retry-After metadata from any HTTP response."""
    raw_hdrs = getattr(resp, "headers", None)
    if not raw_hdrs:
        return {}
    try:
        hdrs = {str(k).lower(): str(v).strip() for k, v in raw_hdrs.items()}
    except Exception:
        return {}

    buckets: Dict[str, Dict[str, Any]] = {}
    for bucket_name, suffix in (
        ("expensive", "-expensive"),
        ("poll", "-poll"),
        ("anon", "-anon"),
        ("auth", "-auth"),
        ("default", ""),
    ):
        b: Dict[str, Any] = {}
        for metric in ("limit", "remaining", "reset"):
            val = hdrs.get(f"x-ratelimit-{metric}{suffix}")
            if val is not None:
                try:
                    b[metric] = int(float(val))
                except ValueError:
                    b[metric] = val
        if b:
            buckets[bucket_name] = b

    retry_after: Optional[int] = None
    ra_raw = hdrs.get("retry-after")
    if ra_raw is not None:
        try:
            retry_after = int(float(ra_raw))
        except ValueError:
            retry_after = None

    if not buckets and retry_after is None:
        return {}
    return {
        "retry_after": retry_after,
        "buckets": buckets,
        "has_server_hint": bool(retry_after is not None or any("reset" in b for b in buckets.values())),
    }


def pop_last_auth_rate_limit() -> Dict[str, Any]:
    """Return & clear last observed rate-limit header snapshot from auth_refresh in this thread."""
    val = getattr(_THREAD_LOCAL, "last_auth_rate_limit", None)
    _THREAD_LOCAL.last_auth_rate_limit = None
    return dict(val) if isinstance(val, dict) else {}


def parse_retry_after_detailed(
    resp: Any,
    fallback_sec: int,
    min_sec: int = 5,
) -> Tuple[int, bool, Dict[str, Any]]:
    """
    Parse Retry-After / x-ratelimit-reset-* headers.
    Returns (cooldown_seconds, has_server_hint, rate_limit_snapshot).
    """
    snap = extract_rate_limit_headers(resp)
    hdrs = {}
    try:
        hdrs = {str(k).lower(): str(v).strip() for k, v in (getattr(resp, "headers", None) or {}).items()}
    except Exception:
        hdrs = {}
    for hkey in (
        "retry-after",
        "x-ratelimit-reset-expensive",
        "x-ratelimit-reset-auth",
        "x-ratelimit-reset-anon",
        "x-ratelimit-reset-poll",
        "x-ratelimit-reset",
    ):
        val = hdrs.get(hkey)
        if val is not None:
            try:
                parsed = int(float(str(val).strip()))
                if parsed > 0:
                    return max(int(min_sec), parsed), True, snap
            except ValueError:
                continue
    return max(max(1, int(min_sec)), int(fallback_sec)), False, snap


def parse_retry_after(resp: Any, fallback_sec: int, min_sec: int = 5) -> int:
    """Backward-compatible wrapper returning only the resolved integer cooldown seconds."""
    secs, _, _ = parse_retry_after_detailed(resp, fallback_sec, min_sec=min_sec)
    return secs


def auth_refresh(
    cfg: BridgeConfig,
    refresh_token: str,
    device_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Single Pure-HTTP POST /auth/refresh helper used across pool, create, refresh, and HAR import.
    Strictly distinguishes 401/403 (auth revoked) from 429/WAF/5xx/network errors.
    """
    rt = str(refresh_token or "").strip()
    if not rt:
        raise AuthExpiredError("Missing refresh_token", status_code=401)

    dev_id = str(device_id or uuid.uuid4())
    app_base = str(cfg.endpoints["app_base"]).rstrip("/")
    timeout = float(cfg.timeouts["auth_sec"])
    url = cfg.endpoint_url("auth_refresh", base_key="app_base")

    sess = new_session(cfg, keepalive=False)
    domain = app_base.split("://", 1)[-1].split("/", 1)[0]
    sess.cookies.set("refresh_token", rt, domain=domain, path="/")
    try:
        resp = sess.post(
            url,
            headers=make_app_headers(cfg, device_id=dev_id, referer=f"{app_base}/home"),
            timeout=timeout,
        )
    except Exception as exc:
        raise InfinallError(f"Transient network error on POST /auth/refresh: {exc}") from exc

    check_waf_or_captcha(resp, "POST /api/v1/auth/refresh")
    rl_snap = extract_rate_limit_headers(resp)
    _THREAD_LOCAL.last_auth_rate_limit = rl_snap or None

    if resp.status_code == 429:
        min_cd = int(cfg.retry.get("min_cooldown_sec", 5))
        headerless_cd = int(cfg.retry.get("refresh_headerless_cooldown_sec", 15))
        wait_s, has_hint, rl_snap = parse_retry_after_detailed(resp, headerless_cd, min_sec=min_cd)
        raise RateLimitError(
            f"429 rate limited on /auth/refresh ({wait_s}s)",
            retry_after_sec=wait_s,
            has_server_hint=has_hint,
            rate_limit=rl_snap,
        )

    if resp.status_code in (401, 403):
        raise AuthExpiredError(
            f"Refresh rejected (HTTP {resp.status_code}): {(resp.text or '')[:180]}",
            status_code=resp.status_code,
        )

    if resp.status_code != 200:
        raise InfinallError(f"Transient HTTP {resp.status_code} on /auth/refresh: {(resp.text or '')[:180]}")

    payload = (resp.json() or {}).get("data") or {}
    new_at = str(payload.get("accessToken") or "").strip()
    if not new_at:
        raise InfinallError("Missing accessToken in 200 /auth/refresh response")

    new_rt = sess.cookies.get("refresh_token") or rt
    claims = decode_jwt_payload(new_at)
    exp = int(claims.get("exp") or 0)
    return {
        "device_id": dev_id,
        "access_token": new_at,
        "refresh_token": new_rt,
        "expires_at": exp,
        "claims": claims,
    }
