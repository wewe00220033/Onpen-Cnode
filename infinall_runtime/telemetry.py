"""O(1) persistent JSONL telemetry & incident logger (survives log rotation & restarts, redacts secrets)."""

from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import (
    ConfigManager,
    atomic_write_json,
    load_json_safe,
    now_cairo_iso,
    redact_secrets,
    require_filelock,
)

_DEFAULT_TOTALS = {
    "requests_total": 0,
    "requests_ok": 0,
    "requests_failed": 0,
    "terminal_blocks": 0,
    "titling_bypassed": 0,
    "compaction_count": 0,
    "incidents_total": 0,
    "events_429_recovered": 0,
    "chat_429_recovered": 0,
    "refresh_429_hits": 0,
    "rate_limit_hits_total": 0,
    "last_error": None,
    "last_error_at": None,
    "last_error_epoch": 0,
    "last_error_code": None,
    "last_error_model": None,
    "last_ok_at": None,
    "last_ok_epoch": 0,
}

_NON_FAILURE_INCIDENT_KINDS = frozenset(
    {
        "tool_parse_repaired",
        "tool_parse_repaired_local",
        "post_run_salvaged",
        "rate_limit_recovered",
        "pool_wait_recovered",
        "context_guard_shadow",
        "context_guard_shadow_error",
        "context_guard_blocked",
        "context_guard_enforce_error",
        "plan_store_error",
        "plan_store_reinject",
        "read_loop_nudge",
    }
)


def _format_duration_compact(seconds: Optional[int]) -> str:
    if seconds is None:
        return "unknown"
    s = max(0, int(seconds))
    if s < 60:
        return f"{s}s"
    return f"{s // 60}m{s % 60}s"


def build_auto_diagnosis(
    *,
    pool_diag: Dict[str, Any],
    telemetry_summary: Dict[str, Any],
    bridge_restart_needed: bool = False,
    config_reload_error: Optional[str] = None,
    active_streams: int = 0,
) -> Dict[str, Any]:
    """Synthesize a crisp live root-cause diagnosis & recommended action from pool + telemetry state."""
    total = int(pool_diag.get("total") or 0)
    active = int(pool_diag.get("active") or 0)
    ready = int(pool_diag.get("ready") or 0)
    cooldown = int(pool_diag.get("cooldown") or 0)
    revoked = int(pool_diag.get("revoked") or 0)
    credits = int(pool_diag.get("total_credits") or 0)
    next_ready = pool_diag.get("next_ready_in_sec")
    last_err = telemetry_summary.get("last_error")
    last_err_stale = bool(telemetry_summary.get("last_error_stale", False))
    rl = telemetry_summary.get("rate_limits") or {}
    last_429_ep = rl.get("last_429_endpoint")
    recent_incidents = telemetry_summary.get("recent_incidents") or []
    recent_err_counts: Dict[str, int] = {}
    for inc in recent_incidents[-15:]:
        if isinstance(inc, dict):
            k = str(inc.get("kind") or "unknown")
            recent_err_counts[k] = recent_err_counts.get(k, 0) + 1

    details: List[str] = []
    if config_reload_error:
        state = "config_error"
        severity = "critical"
        action = "fix_bridge_config"
        headline_ar = f"خطأ في إعدادات الكوبري يمنع إعادة التحميل: {str(config_reload_error)[:140]}"
        headline_en = f"Config reload error: {str(config_reload_error)[:140]}"
    elif total == 0:
        state = "pool_empty"
        severity = "critical"
        action = "run_infinall_create"
        headline_ar = "لا توجد أي حسابات مسجلة في المجمع — شغّل `python infinall_create.py` لإنشاء حسابات."
        headline_en = "No accounts in pool. Run `python infinall_create.py`."
    elif active == 0:
        state = "auth_revoked"
        severity = "critical"
        action = "run_infinall_refresh"
        headline_ar = f"كل الحسابات ({total}) غير نشطة ({revoked} متوقفة الصلاحية 401/403) — شغّل `python infinall_refresh.py` أو أنشئ حسابات جديدة."
        headline_en = f"All {total} accounts inactive ({revoked} revoked). Run `infinall_refresh.py` or `infinall_create.py`."
    elif ready == 0 and cooldown > 0:
        wait_txt = _format_duration_compact(next_ready)
        ep_hint = f" (آخر 429 على {last_429_ep})" if last_429_ep else ""
        state = "cooling_down"
        severity = "warning"
        action = f"wait_{int(next_ready or 10)}s"
        headline_ar = (
            f"الحسابات في راحة مؤقتة وليست متوقفة: {active}/{total} نشط، 0 جاهز حالياً — "
            f"أقرب حساب يجهز خلال {wait_txt}{ep_hint}."
        )
        headline_en = (
            f"Pool temporarily cooling down: {ready}/{active} ready ({revoked} revoked) — "
            f"next account ready in {wait_txt}."
        )
    elif bridge_restart_needed:
        state = "restart_pending"
        severity = "warning"
        action = "restart_bridge"
        headline_ar = f"المجمع شغال ({ready}/{active} جاهز) لكن الكود اتحدّث على القرص ومحتاج إعادة تشغيل للكوبري."
        headline_en = f"Pool ready ({ready}/{active}), but bridge code changed on disk — restart bridge to load updates."
    elif cooldown > 0:
        state = "partial_cooldown"
        severity = "info"
        action = "none"
        headline_ar = (
            f"المجمع شغال جزئياً: {ready}/{active} جاهز و{cooldown} في راحة مؤقتة ({_format_duration_compact(next_ready)})."
        )
        headline_en = f"Pool operational with {ready}/{active} ready ({cooldown} cooling down)."
    else:
        state = "healthy"
        severity = "ok"
        action = "none"
        stale_note_ar = " — آخر خطأ مسجّل قديم واتعافى بعده" if (last_err and last_err_stale) else ""
        stale_note_en = " (previous last_error is stale; later requests succeeded)" if (last_err and last_err_stale) else ""
        headline_ar = f"المجمع سليم وجاهز بالكامل: {ready}/{active} حساب جاهز (الرصيد {credits}){stale_note_ar}."
        headline_en = f"Pool healthy: {ready}/{active} ready (credits={credits}){stale_note_en}."

    if telemetry_summary.get("events_429_recovered") or telemetry_summary.get("chat_429_recovered"):
        details.append(
            f"تم التعافي تلقائياً من {int(telemetry_summary.get('events_429_recovered') or 0)} دفعة 429 على /events "
            f"و{int(telemetry_summary.get('chat_429_recovered') or 0)} دفعة 429 على /chat."
        )
    if active_streams > 0:
        details.append(f"يوجد {active_streams} بث نشط حالياً.")
    if revoked > 0:
        details.append(f"عدد الحسابات التي انتهت صلاحيتها (401/403): {revoked} (يُعالج بـ infinall_refresh.py).")
    if last_err and not last_err_stale and state != "cooling_down":
        details.append(f"أحدث خطأ: {str(last_err)[:180]}")

    return {
        "state": state,
        "severity": severity,
        "recommended_action": action,
        "next_ready_in_sec": next_ready,
        "last_error_stale": last_err_stale,
        "headline_ar": headline_ar,
        "headline_en": headline_en,
        "details": details,
        "recent_incident_kinds": recent_err_counts,
    }


class TelemetryStore:
    """Thread/process-safe rotating JSONL audit store with O(1) lifetime counters."""

    def __init__(self, cfg_mgr: ConfigManager, recent_cap: int = 40) -> None:
        self.cfg_mgr = cfg_mgr
        self._lock = threading.RLock()
        self._filelock_cls = require_filelock()
        self._recent_turns: deque[Dict[str, Any]] = deque(maxlen=recent_cap)
        self._recent_incidents: deque[Dict[str, Any]] = deque(maxlen=recent_cap)
        self._progress_turns: deque[Dict[str, Any]] = deque(maxlen=max(recent_cap, 50))
        self._rate_limits_mem: Dict[str, Any] = {"buckets": {}, "last_429_at": None, "last_429_endpoint": None}
        self._server_ctx_mem: Dict[str, Dict[str, Any]] = {}
        self._hydrate_totals_and_tails()

    def _totals_path(self) -> Path:
        return self.cfg_mgr.get().resolve_path("telemetry_totals_file")

    def _hydrate_totals_and_tails(self) -> None:
        cfg = self.cfg_mgr.get()
        raw_tot = load_json_safe(self._totals_path(), {})
        if isinstance(raw_tot, dict):
            if isinstance(raw_tot.get("rate_limits"), dict):
                rl = raw_tot["rate_limits"]
                self._rate_limits_mem = {
                    "buckets": dict(rl.get("buckets") or {}),
                    "last_429_at": rl.get("last_429_at"),
                    "last_429_endpoint": rl.get("last_429_endpoint"),
                }
            if isinstance(raw_tot.get("server_context_limits"), dict):
                self._server_ctx_mem = {
                    str(k): dict(v) for k, v in raw_tot["server_context_limits"].items() if isinstance(v, dict)
                }
        for row in self._read_tail(cfg.resolve_path("turn_logs_file"), self._recent_turns.maxlen or 40):
            self._recent_turns.append(row)
        for row in self._read_tail(cfg.resolve_path("incidents_file"), self._recent_incidents.maxlen or 40):
            self._recent_incidents.append(row)

    def _load_totals(self) -> Dict[str, Any]:
        raw = load_json_safe(self._totals_path(), {})
        out: Dict[str, Any] = dict(_DEFAULT_TOTALS)
        if isinstance(raw, dict):
            for k in out:
                if k in raw:
                    out[k] = raw[k]
            out["rate_limits"] = (
                dict(raw["rate_limits"])
                if isinstance(raw.get("rate_limits"), dict)
                else dict(self._rate_limits_mem)
            )
            out["server_context_limits"] = (
                dict(raw["server_context_limits"])
                if isinstance(raw.get("server_context_limits"), dict)
                else dict(self._server_ctx_mem)
            )
        else:
            out["rate_limits"] = dict(self._rate_limits_mem)
            out["server_context_limits"] = dict(self._server_ctx_mem)
        return out

    def _sanitize_obj(self, obj: Any) -> Any:
        if isinstance(obj, dict):
            out: Dict[str, Any] = {}
            redact_keys = {str(k).lower() for k in (self.cfg_mgr.get().telemetry.get("redact_keys") or ())}
            for k, v in obj.items():
                out[k] = "<REDACTED>" if str(k).lower() in redact_keys else self._sanitize_obj(v)
            return out
        if isinstance(obj, list):
            return [self._sanitize_obj(x) for x in obj]
        if isinstance(obj, str):
            return redact_secrets(obj)
        return obj

    def _rotate_if_needed(self, path: Path, max_bytes: int, backup_count: int) -> None:
        if not path.exists() or max_bytes <= 0:
            return
        try:
            if path.stat().st_size < max_bytes:
                return
        except OSError:
            return
        for idx in range(backup_count, 0, -1):
            src = path.with_name(f"{path.name}.{idx - 1}" if idx > 1 else path.name)
            dst = path.with_name(f"{path.name}.{idx}")
            if src.exists():
                try:
                    os.replace(src, dst)
                except OSError:
                    pass

    def _append_and_bump(self, path: Path, record: Dict[str, Any], is_incident: bool) -> None:
        cfg = self.cfg_mgr.get()
        t_cfg = cfg.telemetry
        max_bytes = int(t_cfg.get("max_file_bytes") or 5 * 1024 * 1024)
        backups = int(t_cfg.get("backup_count") or 3)
        safe = self._sanitize_obj(record)
        safe.setdefault("timestamp", now_cairo_iso(cfg.tz))
        line = json.dumps(safe, ensure_ascii=False) + "\n"
        path.parent.mkdir(parents=True, exist_ok=True)

        totals_path = self._totals_path()
        lock = self._filelock_cls(f"{totals_path}.lock")
        with self._lock, lock:
            self._rotate_if_needed(path, max_bytes, backups)
            with open(path, "a", encoding="utf-8", newline="\n") as fh:
                fh.write(line)

            totals = self._load_totals()
            now_epoch = int(time.time())
            if is_incident:
                totals["incidents_total"] = int(totals["incidents_total"]) + 1
                kind_s = str(safe.get("kind") or "")
                if kind_s == "rate_limit_refresh":
                    totals["refresh_429_hits"] = int(totals.get("refresh_429_hits") or 0) + 1
                    totals["rate_limit_hits_total"] = int(totals.get("rate_limit_hits_total") or 0) + 1
                if kind_s not in _NON_FAILURE_INCIDENT_KINDS and safe.get("message"):
                    totals["last_error"] = str(safe["message"])[:200]
                    totals["last_error_at"] = safe.get("timestamp") or now_cairo_iso(cfg.tz)
                    totals["last_error_epoch"] = now_epoch
                    totals["last_error_code"] = str(safe.get("code") or kind_s or "")[:60] or None
                    totals["last_error_model"] = str(safe.get("model") or "")[:60] or None
                self._recent_incidents.append(safe)
            else:
                totals["requests_total"] = int(totals["requests_total"]) + 1
                st = str(safe.get("status") or "").strip().lower()
                if st == "ok":
                    totals["requests_ok"] = int(totals["requests_ok"]) + 1
                    totals["last_ok_at"] = safe.get("timestamp") or now_cairo_iso(cfg.tz)
                    totals["last_ok_epoch"] = now_epoch
                else:
                    # Guard (M4): any non-'ok' turn outcome counts strictly as a failed request
                    totals["requests_failed"] = int(totals["requests_failed"]) + 1
                if st == "terminal_block":
                    totals["terminal_blocks"] = int(totals["terminal_blocks"]) + 1
                if safe.get("kind") == "titling_bypass":
                    totals["titling_bypassed"] = int(totals["titling_bypassed"]) + 1
                if safe.get("kind") == "compaction":
                    totals["compaction_count"] = int(totals["compaction_count"]) + 1
                self._recent_turns.append(safe)
            atomic_write_json(totals_path, totals)

    def record_rate_limit_event(
        self,
        endpoint: str,
        *,
        status_code: int = 200,
        recovered: bool = False,
        snapshot: Optional[Dict[str, Any]] = None,
    ) -> None:
        cfg = self.cfg_mgr.get()
        buckets_in = (snapshot or {}).get("buckets") or {}
        now_iso = now_cairo_iso(cfg.tz)
        ep_clean = str(endpoint or "").strip()[:80]
        with self._lock:
            mem_buckets = self._rate_limits_mem.setdefault("buckets", {})
            limits_changed = False
            for bname, bvals in buckets_in.items():
                if not isinstance(bvals, dict):
                    continue
                prev_b = mem_buckets.get(bname)
                if prev_b is None or prev_b.get("limit") != bvals.get("limit"):
                    limits_changed = True
                mem_buckets[bname] = {**bvals, "updated_at": now_iso}
            if status_code == 429:
                self._rate_limits_mem["last_429_at"] = now_iso
                self._rate_limits_mem["last_429_endpoint"] = ep_clean

        if status_code != 429 and not recovered and not limits_changed:
            return

        totals_path = self._totals_path()
        lock = self._filelock_cls(f"{totals_path}.lock")
        with self._lock, lock:
            totals = self._load_totals()
            if status_code == 429:
                totals["rate_limit_hits_total"] = int(totals.get("rate_limit_hits_total") or 0) + 1
                if "/auth/refresh" in ep_clean:
                    totals["refresh_429_hits"] = int(totals.get("refresh_429_hits") or 0) + 1
            if recovered:
                if "/events" in ep_clean:
                    totals["events_429_recovered"] = int(totals.get("events_429_recovered") or 0) + 1
                elif "/chat" in ep_clean:
                    totals["chat_429_recovered"] = int(totals.get("chat_429_recovered") or 0) + 1
            totals["rate_limits"] = dict(self._rate_limits_mem)
            atomic_write_json(totals_path, totals)

    def record_context_limits(self, model_id: str, ctx_payload: Dict[str, Any]) -> None:
        mid = str(model_id or "").strip()
        if not mid or not isinstance(ctx_payload, dict):
            return
        cfg = self.cfg_mgr.get()
        entry: Dict[str, Any] = {
            "window": ctx_payload.get("window"),
            "budget": ctx_payload.get("budget"),
            "hard_budget": ctx_payload.get("hard_budget"),
            "lean_budget": ctx_payload.get("lean_budget"),
            "reserve": ctx_payload.get("reserve"),
            "last_used": ctx_payload.get("used"),
            "updated_at": now_cairo_iso(cfg.tz),
        }
        entry = {k: v for k, v in entry.items() if v is not None}
        if not entry:
            return

        with self._lock:
            prev = self._server_ctx_mem.get(mid) or {}
            structural_keys = ("window", "budget", "hard_budget", "lean_budget", "reserve")
            should_persist = any(prev.get(k) != entry.get(k) for k in structural_keys)
            self._server_ctx_mem[mid] = entry
            if len(self._server_ctx_mem) > 24:
                for k_drop in list(self._server_ctx_mem.keys())[:-24]:
                    self._server_ctx_mem.pop(k_drop, None)

        if not should_persist:
            return
        totals_path = self._totals_path()
        lock = self._filelock_cls(f"{totals_path}.lock")
        with self._lock, lock:
            totals = self._load_totals()
            totals["server_context_limits"] = dict(self._server_ctx_mem)
            atomic_write_json(totals_path, totals)

    def record_turn(self, record: Dict[str, Any]) -> None:
        self._append_and_bump(self.cfg_mgr.get().resolve_path("turn_logs_file"), record, is_incident=False)

    def record_progress_turn(
        self,
        *,
        req_id: str,
        model_id: str,
        account_email: str,
        status: str,
        latency_ms: int = 0,
        error_code: str = "",
        handoff_reason: str = "none",
        prev_model: Optional[str] = None,
        completed_ms: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Keep an in-memory bounded ring of recent completed turns with the exact account_email
        for local GET /v1/progress footer display (kept out of redacted JSONL audit logs).
        """
        raw_email = str(account_email or "").strip()
        if not raw_email:
            return None
        tone = "muted" if str(status).strip().lower() == "ok" else "err"
        entry: Dict[str, Any] = {
            "req_id": str(req_id),
            "completed_ms": int(completed_ms if completed_ms is not None else round(time.time() * 1000)),
            "model_id": str(model_id),
            "account_email": raw_email,
            "status": str(status),
            "error_code": str(error_code) if error_code else None,
            "handoff_reason": str(handoff_reason or "none"),
            "prev_model": prev_model,
            "latency_ms": int(latency_ms),
            "exclude_from_copy": True,
            "display_items": [
                {
                    "kind": "email",
                    "text": raw_email,
                    "copyValue": raw_email,
                    "tone": tone,
                    "exclude_from_copy": True,
                }
            ],
        }
        with self._lock:
            self._progress_turns.append(entry)
        return dict(entry)

    def progress_snapshot(
        self,
        enabled: bool = True,
        position: str = "bottom",
        limit: int = 40,
    ) -> Dict[str, Any]:
        with self._lock:
            items = list(self._progress_turns)[-max(1, int(limit)) :]
        prov_id = str(self.cfg_mgr.get().models_sync.get("opencode_provider_id") or "infinall")
        return {
            "ok": True,
            "provider": prov_id,
            "enabled": bool(enabled),
            "position": "top" if str(position).strip().lower() == "top" else "bottom",
            "exclude_from_copy": True,
            "recent_turns": items,
            "latest": items[-1] if items else None,
            "generated_at_epoch": int(time.time()),
        }

    def record_incident(self, record: Dict[str, Any]) -> None:
        self._append_and_bump(self.cfg_mgr.get().resolve_path("incidents_file"), record, is_incident=True)

    def _read_tail(self, path: Path, limit: int) -> List[Dict[str, Any]]:
        if not path.is_file():
            return []
        rows: List[Dict[str, Any]] = []
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        for ln in lines[-limit:]:
            ln = ln.strip()
            if not ln:
                continue
            try:
                obj = json.loads(ln)
                if isinstance(obj, dict):
                    rows.append(obj)
            except Exception:
                continue
        return rows

    def summary(self, recent_limit: int = 15) -> Dict[str, Any]:
        """O(1) telemetry readout unaffected by JSONL log rotation."""
        totals_path = self._totals_path()
        lock = self._filelock_cls(f"{totals_path}.lock")
        with self._lock, lock:
            totals = self._load_totals()
            turns = list(self._recent_turns)[-recent_limit:]
            incidents = list(self._recent_incidents)[-recent_limit:]
            rl_merged = dict(totals.get("rate_limits") or {})
            if self._rate_limits_mem.get("buckets"):
                rl_merged["buckets"] = dict(self._rate_limits_mem["buckets"])
            if self._rate_limits_mem.get("last_429_at"):
                rl_merged["last_429_at"] = self._rate_limits_mem["last_429_at"]
                rl_merged["last_429_endpoint"] = self._rate_limits_mem.get("last_429_endpoint")
            ctx_merged = dict(totals.get("server_context_limits") or {})
            for mid, cv in self._server_ctx_mem.items():
                ctx_merged[mid] = dict(cv)

        last_err = totals.get("last_error")
        last_err_ep = int(totals.get("last_error_epoch") or 0)
        last_ok_ep = int(totals.get("last_ok_epoch") or 0)
        last_err_stale = bool(last_err and last_ok_ep > 0 and last_ok_ep >= last_err_ep)
        return {
            "requests_total": int(totals["requests_total"]),
            "requests_ok": int(totals["requests_ok"]),
            "requests_failed": int(totals["requests_failed"]),
            "terminal_blocks": int(totals["terminal_blocks"]),
            "titling_bypassed": int(totals["titling_bypassed"]),
            "compaction_count": int(totals["compaction_count"]),
            "incidents_total": int(totals["incidents_total"]),
            "events_429_recovered": int(totals.get("events_429_recovered") or 0),
            "chat_429_recovered": int(totals.get("chat_429_recovered") or 0),
            "refresh_429_hits": int(totals.get("refresh_429_hits") or 0),
            "rate_limit_hits_total": int(totals.get("rate_limit_hits_total") or 0),
            "last_error": last_err,
            "last_error_at": totals.get("last_error_at"),
            "last_error_code": totals.get("last_error_code"),
            "last_error_model": totals.get("last_error_model"),
            "last_ok_at": totals.get("last_ok_at"),
            "last_error_stale": last_err_stale,
            "rate_limits": rl_merged,
            "server_context_limits": ctx_merged,
            "recent_incidents": incidents,
            "recent_turns": turns,
            "generated_at_epoch": int(time.time()),
        }
