"""Locked AccountStore with burn-guard, atomic token rotation, server cooldowns, and LRU balancing."""

from __future__ import annotations

import math
import random
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .config import (
    ConfigManager,
    atomic_write_json,
    decode_jwt_payload,
    format_cairo_epoch,
    load_json_safe,
    mask_email,
    now_cairo_str,
    require_filelock,
)
from .contracts import AuthExpiredError, GuardVerdict, InfinallError, PoolExhaustedError, RateLimitError
from .telemetry import TelemetryStore
from .transport import auth_refresh, pop_last_auth_rate_limit


class AccountStore:
    """Thread/process-safe account pool manager under mandatory FileLock."""

    def __init__(
        self,
        cfg_mgr: ConfigManager,
        accounts_file: Optional[Path] = None,
        cooldowns_file: Optional[Path] = None,
        telemetry: Optional[TelemetryStore] = None,
    ) -> None:
        self.cfg_mgr = cfg_mgr
        cfg = cfg_mgr.get()
        self.accounts_file = Path(accounts_file) if accounts_file else cfg.resolve_path("accounts_file")
        self.cooldowns_file = Path(cooldowns_file) if cooldowns_file else cfg.resolve_path("cooldowns_file")
        self.telemetry = telemetry
        self._filelock_cls = require_filelock()
        self.accounts_lock_path = Path(f"{self.accounts_file}.lock")
        self.cooldowns_lock_path = Path(f"{self.cooldowns_file}.lock")
        self._mem_lock = threading.Lock()
        self._acc_cache_sig: Optional[Tuple[int, int]] = None
        self._acc_cache_rows: List[Dict[str, Any]] = []
        self._cd_cache_sig: Optional[Tuple[int, int]] = None
        self._cd_cache_map: Dict[str, float] = {}
        self._cd_reasons: Dict[str, Tuple[float, str]] = {}
        self._lru_mem: Dict[str, float] = {}
        self._lru_last_flush: float = 0.0
        self._refresh_pace_lock = threading.Lock()
        self._last_refresh_http_at: float = 0.0

    def _read_accounts_uncached(self) -> List[Dict[str, Any]]:
        data = load_json_safe(self.accounts_file, [])
        return [dict(a) for a in data if isinstance(a, dict)] if isinstance(data, list) else []

    def _write_accounts_locked(self, accounts: List[Dict[str, Any]]) -> None:
        atomic_write_json(self.accounts_file, accounts)
        try:
            st = self.accounts_file.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            sig = None
        with self._mem_lock:
            self._acc_cache_sig = sig
            self._acc_cache_rows = [dict(a) for a in accounts]

    def load_accounts(self) -> List[Dict[str, Any]]:
        try:
            st = self.accounts_file.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            return []
        with self._mem_lock:
            if self._acc_cache_sig == sig:
                return [dict(a) for a in self._acc_cache_rows]
        rows = self._read_accounts_uncached()
        with self._mem_lock:
            self._acc_cache_sig = sig
            self._acc_cache_rows = [dict(a) for a in rows]
        return [dict(a) for a in rows]

    def mutate(self, fn: Callable[[List[Dict[str, Any]]], Any]) -> Any:
        """Read-modify-write accounts atomically under FileLock so concurrent rotations never collide."""
        with self._filelock_cls(str(self.accounts_lock_path)):
            accounts = self._read_accounts_uncached()
            result = fn(accounts)
            self._write_accounts_locked(accounts)
            return result

    def upsert_account(self, record: Dict[str, Any]) -> None:
        email = str(record.get("email") or "").strip().lower()

        def _apply(accounts: List[Dict[str, Any]]) -> None:
            filtered = [a for a in accounts if str(a.get("email") or "").strip().lower() != email]
            filtered.append(dict(record))
            accounts[:] = filtered

        self.mutate(_apply)

    def mark_account_status(self, email: str, active: bool, status: str) -> None:
        tz = self.cfg_mgr.get().tz
        target_em = email.strip().lower()

        def _apply(accounts: List[Dict[str, Any]]) -> None:
            for acc in accounts:
                if str(acc.get("email") or "").strip().lower() == target_em:
                    acc["active"] = active
                    acc["status"] = status
                    acc["updated_at"] = now_cairo_str(tz)

        self.mutate(_apply)

    def clear_expired_cooldowns(self) -> Dict[str, float]:
        try:
            st = self.cooldowns_file.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            return {}
        now = time.time()
        with self._mem_lock:
            if self._cd_cache_sig == sig:
                if not self._cd_cache_map or all(v > now for v in self._cd_cache_map.values()):
                    return dict(self._cd_cache_map)
        raw_fast = load_json_safe(self.cooldowns_file, {})
        if isinstance(raw_fast, dict):
            parsed = {}
            has_expired = False
            for k, v in raw_fast.items():
                try:
                    fv = float(v)
                except (TypeError, ValueError):
                    has_expired = True
                    continue
                if fv > now:
                    parsed[str(k).lower()] = fv
                else:
                    has_expired = True
            if not has_expired:
                with self._mem_lock:
                    self._cd_cache_sig = sig
                    self._cd_cache_map = dict(parsed)
                return parsed

        with self._filelock_cls(str(self.cooldowns_lock_path)):
            raw = load_json_safe(self.cooldowns_file, {})
            if not isinstance(raw, dict):
                raw = {}
            now = time.time()
            clean: Dict[str, float] = {}
            for k, v in raw.items():
                try:
                    fv = float(v)
                except (TypeError, ValueError):
                    continue
                if fv > now:
                    clean[str(k).lower()] = fv
            if clean != raw:
                atomic_write_json(self.cooldowns_file, clean)
            try:
                st2 = self.cooldowns_file.stat()
                sig2 = (st2.st_mtime_ns, st2.st_size)
            except OSError:
                sig2 = None
            with self._mem_lock:
                self._cd_cache_sig = sig2
                self._cd_cache_map = dict(clean)
            return clean

    def set_cooldown(
        self,
        email: str,
        seconds: Optional[int] = None,
        *,
        jitter_sec: float = 0.0,
        reason: str = "",
    ) -> int:
        cfg = self.cfg_mgr.get()
        fallback = int(cfg.retry.get("headerless_rate_limit_cooldown_sec", cfg.retry["default_rate_limit_cooldown_sec"]))
        min_rl = max(1, int(cfg.retry.get("min_rate_limit_sec", 1)))
        base_dur = max(min_rl, int(seconds if seconds is not None else fallback))
        extra_j = random.uniform(0.0, float(jitter_sec)) if jitter_sec and float(jitter_sec) > 0 else 0.0
        dur = max(min_rl, int(round(base_dur + extra_j)))
        em_l = email.strip().lower()
        with self._filelock_cls(str(self.cooldowns_lock_path)):
            raw = load_json_safe(self.cooldowns_file, {})
            if not isinstance(raw, dict):
                raw = {}
            now = time.time()
            clean = {
                str(k).lower(): float(v)
                for k, v in raw.items()
                if isinstance(v, (int, float)) and float(v) > now
            }
            until = now + dur
            clean[em_l] = until
            atomic_write_json(self.cooldowns_file, clean)
            try:
                st2 = self.cooldowns_file.stat()
                sig2 = (st2.st_mtime_ns, st2.st_size)
            except OSError:
                sig2 = None
            with self._mem_lock:
                self._cd_cache_sig = sig2
                self._cd_cache_map = dict(clean)
                if reason:
                    self._cd_reasons[em_l] = (until, str(reason)[:120])
        return dur

    def refresh_account_token(
        self,
        email: str,
        expected_refresh_token: Optional[str] = None,
    ) -> Tuple[Dict[str, Any], GuardVerdict]:
        """
        Rotate single-use refresh_token atomically under FileLock.
        Concurrent Lock Dedupe: if expected_refresh_token was already rotated by another caller
        while waiting on FileLock, returns the already-fresh stored record without a duplicate HTTP call.
        Burn Guard: ONLY explicit 401/403 from /auth/refresh revokes the account.
        """
        cfg = self.cfg_mgr.get()
        tz = cfg.tz
        target_em = email.strip().lower()

        with self._filelock_cls(str(self.accounts_lock_path)):
            accounts = self._read_accounts_uncached()
            target = next((a for a in accounts if str(a.get("email") or "").strip().lower() == target_em), None)
            if not target:
                raise AuthExpiredError(f"Account not found in {self.accounts_file.name}: {email}", status_code=401)

            rt = str(target.get("refresh_token") or "").strip()
            if not rt:
                target["active"] = False
                target["status"] = "missing_refresh_token"
                target["updated_at"] = now_cairo_str(tz)
                atomic_write_json(self.accounts_file, accounts)
                raise AuthExpiredError(f"Missing refresh_token for {email}", status_code=401)

            if (
                expected_refresh_token is not None
                and rt != expected_refresh_token.strip()
                and target.get("active") is not False
            ):
                return dict(target), GuardVerdict(True, "lock_guard", "allow", "deduped_concurrent_refresh")

            dev_id = str(target.get("device_id") or "")
            min_iv = max(0.0, float(cfg.retry.get("refresh_min_interval_sec", 0.0)))
            inline_delays = [
                float(x)
                for x in (cfg.retry.get("refresh_429_inline_delays_sec") or ())
                if isinstance(x, (int, float)) and float(x) >= 0
            ]
            ref = None
            max_inline_tries = 1 + (len(inline_delays) if inline_delays else 0)
            for try_idx in range(max_inline_tries):
                with self._refresh_pace_lock:
                    if min_iv > 0 and self._last_refresh_http_at > 0:
                        elapsed_iv = time.monotonic() - self._last_refresh_http_at
                        if elapsed_iv < min_iv:
                            time.sleep(min_iv - elapsed_iv)
                    self._last_refresh_http_at = time.monotonic()
                try:
                    ref = auth_refresh(cfg, rt, device_id=dev_id or None)
                    rl_snap = pop_last_auth_rate_limit()
                    if self.telemetry and rl_snap:
                        self.telemetry.record_rate_limit_event("POST /auth/refresh", status_code=200, snapshot=rl_snap)
                    break
                except AuthExpiredError as exc:
                    pop_last_auth_rate_limit()
                    # Burn guard: ONLY 401/403 revokes
                    if exc.status_code in (401, 403):
                        target["active"] = False
                        target["status"] = f"auth_revoked_{exc.status_code}"
                        target["updated_at"] = now_cairo_str(tz)
                        atomic_write_json(self.accounts_file, accounts)
                        if self.telemetry:
                            self.telemetry.record_incident({
                                "kind": "auth_revoked",
                                "account": mask_email(email),
                                "status_code": exc.status_code,
                                "message": str(exc),
                            })
                    raise
                except RateLimitError as exc:
                    rl_snap = exc.rate_limit or pop_last_auth_rate_limit()
                    if self.telemetry:
                        self.telemetry.record_rate_limit_event("POST /auth/refresh", status_code=429, snapshot=rl_snap)
                    can_inline = (
                        try_idx < len(inline_delays)
                        and (not getattr(exc, "has_server_hint", False) or (exc.retry_after_sec or 99) <= 5)
                    )
                    if can_inline:
                        delay = inline_delays[try_idx] + random.uniform(0.0, 0.35)
                        if delay > 0:
                            time.sleep(delay)
                        continue
                    jitter_cap = 0.0 if getattr(exc, "has_server_hint", False) else float(cfg.retry.get("cooldown_jitter_max_sec", 4.0))
                    cd = self.set_cooldown(
                        email,
                        exc.retry_after_sec,
                        jitter_sec=jitter_cap,
                        reason="POST /auth/refresh 429",
                    )
                    if self.telemetry:
                        self.telemetry.record_incident({
                            "kind": "rate_limit_refresh",
                            "account": mask_email(email),
                            "cooldown_sec": cd,
                            "message": f"429 rate limited on /auth/refresh ({cd}s)",
                        })
                    raise
                except InfinallError as exc:
                    pop_last_auth_rate_limit()
                    # Transient error: do NOT revoke or lose token
                    if self.telemetry:
                        self.telemetry.record_incident({
                            "kind": "transient_refresh_error",
                            "account": mask_email(email),
                            "message": str(exc),
                        })
                    raise
                except StopIteration:
                    raise RateLimitError("429 rate limited on /auth/refresh", retry_after_sec=int(cfg.retry.get("refresh_headerless_cooldown_sec", 15)))

            exp = int(ref["expires_at"] or 0)
            target["device_id"] = ref["device_id"]
            target["access_token"] = ref["access_token"]
            target["refresh_token"] = ref["refresh_token"]
            target["expires_at"] = exp
            target["expires_at_cairo"] = format_cairo_epoch(exp, tz)
            target["active"] = True
            target["status"] = "active"
            target["updated_at"] = now_cairo_str(tz)
            self._write_accounts_locked(accounts)
            return dict(target), GuardVerdict(True, "burn_guard", "allow", "token_rotated")

    def ensure_valid_token(self, acc: Dict[str, Any], force_refresh: bool = False) -> Dict[str, Any]:
        cfg = self.cfg_mgr.get()
        buf = float(cfg.timeouts["token_expiry_buffer_sec"])
        email = str(acc.get("email") or "")
        at = str(acc.get("access_token") or "").strip()
        claims = decode_jwt_payload(at)
        exp = int(acc.get("expires_at") or claims.get("exp") or 0)
        if force_refresh or not at or (exp and exp - time.time() < buf):
            expected_rt = None if force_refresh else str(acc.get("refresh_token") or "").strip() or None
            refreshed, _ = self.refresh_account_token(email, expected_refresh_token=expected_rt)
            return refreshed
        return acc

    def touch_last_used(self, email: str) -> None:
        target_em = email.strip().lower()
        now_ts = time.time()
        interval = float(self.cfg_mgr.get().retry.get("lru_persist_interval_sec", 30.0))
        should_flush = False
        with self._mem_lock:
            self._lru_mem[target_em] = now_ts
            if interval <= 0 or (now_ts - self._lru_last_flush) >= interval:
                self._lru_last_flush = now_ts
                snapshot_lru = dict(self._lru_mem)
                should_flush = True
        if not should_flush:
            return

        def _apply(accounts: List[Dict[str, Any]]) -> None:
            for acc in accounts:
                em_k = str(acc.get("email") or "").strip().lower()
                if em_k in snapshot_lru:
                    acc["last_used_at"] = max(float(acc.get("last_used_at") or 0.0), snapshot_lru[em_k])

        self.mutate(_apply)

    def select_account(
        self,
        preferred_email: Optional[str] = None,
        exclude_emails: Tuple[str, ...] = (),
    ) -> Dict[str, Any]:
        """LRU-balanced account selection skipping cooldown & excluded accounts."""
        cooldowns = self.clear_expired_cooldowns()
        accounts = self.load_accounts()
        if not accounts:
            raise AuthExpiredError(f"No accounts in {self.accounts_file.name}. Run `python infinall_create.py` first.")

        excl = {e.strip().lower() for e in exclude_emails if e}
        pref_l = preferred_email.strip().lower() if preferred_email else ""

        def _collect_candidates(acc_list: List[Dict[str, Any]], cd_map: Dict[str, float], skip: set[str]) -> List[Dict[str, Any]]:
            out: List[Dict[str, Any]] = []
            for acc in acc_list:
                if acc.get("active") is False:
                    continue
                em_i = str(acc.get("email") or "").strip().lower()
                if not em_i or em_i in cd_map or em_i in excl or em_i in skip:
                    continue
                if pref_l and em_i != pref_l:
                    continue
                out.append(acc)
            return out

        candidates = _collect_candidates(accounts, cooldowns, set())
        if not candidates and preferred_email:
            diag = self.pool_diagnostics()
            raise PoolExhaustedError(
                f"Preferred account unavailable or on cooldown: {mask_email(preferred_email)}",
                pool_summary=diag,
            )
        if not candidates:
            diag = self.pool_diagnostics()
            raise PoolExhaustedError(self._format_exhaustion_message(diag), pool_summary=diag)

        cfg = self.cfg_mgr.get()
        buf = float(cfg.timeouts["token_expiry_buffer_sec"])
        now_ts = time.time()
        with self._mem_lock:
            lru_snap = dict(self._lru_mem)

        def _sort_key(a: Dict[str, Any]) -> Tuple[int, float]:
            em_k = str(a.get("email") or "").strip().lower()
            at = str(a.get("access_token") or "").strip()
            exp = int(a.get("expires_at") or decode_jwt_payload(at).get("exp") or 0)
            needs_refresh = 1 if (not at or (exp and exp - now_ts < buf)) else 0
            lru_val = max(float(a.get("last_used_at") or 0.0), lru_snap.get(em_k, 0.0))
            return (needs_refresh, lru_val)

        last_err: Optional[Exception] = None
        tried_local: set[str] = set()
        batch = candidates
        for _pass in range(2):
            if not batch:
                break
            batch.sort(key=_sort_key)
            for acc in batch:
                tried_local.add(str(acc.get("email") or "").strip().lower())
                try:
                    ready = self.ensure_valid_token(acc)
                    self.touch_last_used(str(ready["email"]))
                    return ready
                except (AuthExpiredError, RateLimitError, InfinallError) as exc:
                    last_err = exc
                    continue
            # Second pass checks whether another untried account cooled down during prior retries
            batch = _collect_candidates(self.load_accounts(), self.clear_expired_cooldowns(), tried_local)

        diag = self.pool_diagnostics()
        if diag.get("cooldown", 0) > 0 and (
            diag.get("ready", 0) == 0
            or (isinstance(last_err, RateLimitError) and diag.get("active", 0) > 0 and diag.get("revoked", 0) == 0)
        ):
            raise PoolExhaustedError(f"{self._format_exhaustion_message(diag)} (last={last_err})", pool_summary=diag)
        raise PoolExhaustedError(f"No valid accounts left: {last_err}", pool_summary=diag)

    @staticmethod
    def _format_exhaustion_message(diag: Dict[str, Any]) -> str:
        total = int(diag.get("total") or 0)
        active = int(diag.get("active") or 0)
        cooldown = int(diag.get("cooldown") or 0)
        revoked = int(diag.get("revoked") or 0)
        wait_s = diag.get("min_cooldown_remaining_sec")
        if active > 0 and cooldown > 0 and revoked == 0:
            wait_str = f"{wait_s}s" if wait_s is not None else "shortly"
            return (
                f"Pool temporarily cooling down (0/{active} ready, {cooldown} in cooldown, 0 revoked — "
                f"next account ready in {wait_str}). Wait {wait_str} or run `python infinall_chat.py --diagnostics`."
            )
        if active == 0 and total > 0:
            return (
                f"All {total} accounts are inactive/revoked ({revoked} auth revoked). "
                "Run `python infinall_refresh.py` or `python infinall_create.py`."
            )
        wait_part = f" (next ready in {wait_s}s)" if wait_s is not None else ""
        return (
            f"No ready accounts ({cooldown} cooling down, {revoked} revoked out of {total}){wait_part}. "
            "Wait or run `python infinall_refresh.py`."
        )

    def pool_diagnostics(self) -> Dict[str, Any]:
        """Return safe masked per-account telemetry (cooldown remaining, token expiry, revoked counts)."""
        cfg = self.cfg_mgr.get()
        accs = self.load_accounts()
        cooldowns = self.clear_expired_cooldowns()
        now_ts = time.time()
        with self._mem_lock:
            cd_reasons = dict(self._cd_reasons)

        items: List[Dict[str, Any]] = []
        active_cnt = 0
        ready_cnt = 0
        revoked_cnt = 0
        cooldown_rems: List[float] = []

        for a in accs:
            em = str(a.get("email") or "").strip().lower()
            is_active = a.get("active") is not False
            status = str(a.get("status") or ("active" if is_active else "inactive"))
            cd_until = cooldowns.get(em)
            cd_rem = round(max(0.0, cd_until - now_ts), 1) if cd_until and cd_until > now_ts else 0.0
            is_ready = bool(is_active and cd_rem <= 0.0)
            if is_active:
                active_cnt += 1
            elif status.startswith("auth_revoked") or "missing_refresh" in status:
                revoked_cnt += 1
            if is_ready:
                ready_cnt += 1
            if is_active and cd_rem > 0:
                cooldown_rems.append(cd_rem)

            at = str(a.get("access_token") or "").strip()
            exp = int(a.get("expires_at") or decode_jwt_payload(at).get("exp") or 0)
            exp_in = int(exp - now_ts) if exp else None
            cd_reason = ""
            if cd_rem > 0 and em in cd_reasons and cd_reasons[em][0] > now_ts:
                cd_reason = cd_reasons[em][1]
            last_used_ep = float(a.get("last_used_at") or 0.0)
            items.append({
                "email": mask_email(em),
                "active": is_active,
                "status": status,
                "ready": is_ready,
                "cooldown_remaining_sec": cd_rem,
                "cooldown_reason": cd_reason or None,
                "token_expires_in_sec": exp_in,
                "credits": int(a.get("total_credits") or 0),
                "last_used_at_cairo": format_cairo_epoch(int(last_used_ep), cfg.tz) if last_used_ep > 0 else None,
            })

        min_cd = int(math.ceil(min(cooldown_rems))) if cooldown_rems else None
        return {
            "total": len(accs),
            "active": active_cnt,
            "ready": ready_cnt,
            "cooldown": len(cooldowns),
            "revoked": revoked_cnt,
            "min_cooldown_remaining_sec": min_cd,
            "next_ready_in_sec": min_cd,
            "total_credits": sum(int(a.get("total_credits") or 0) for a in accs if a.get("active") is not False),
            "accounts": items,
        }

    def stats(self) -> Dict[str, Any]:
        accs = self.load_accounts()
        cooldowns = self.clear_expired_cooldowns()
        now_ts = time.time()
        active = [a for a in accs if a.get("active") is not False]
        ready = [a for a in active if str(a.get("email") or "").lower() not in cooldowns]
        revoked = [
            a for a in accs
            if a.get("active") is False
            and (
                str(a.get("status") or "").startswith("auth_revoked")
                or "missing_refresh" in str(a.get("status") or "")
            )
        ]
        rems = [max(0.0, float(v) - now_ts) for v in cooldowns.values() if float(v) > now_ts]
        return {
            "total": len(accs),
            "active": len(active),
            "ready": len(ready),
            "cooldown": len(cooldowns),
            "revoked": len(revoked),
            "next_ready_in_sec": int(math.ceil(min(rems))) if rems else None,
            "total_credits": sum(int(a.get("total_credits") or 0) for a in active),
        }
