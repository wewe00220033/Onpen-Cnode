#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Infinall AI — OpenAI-Compatible Async Bridge for OpenCode (Modular Thin Server)
Zero isolated-state leaks (all per-app state scoped inside create_app), DRY error/usage helpers,
zero hardcoded literals, and full persistent JSONL telemetry.
"""

from __future__ import annotations

import argparse
import asyncio
import faulthandler
import json
import logging
import os
import pathlib
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional, Tuple

_BRIDGE_DIR = pathlib.Path(__file__).resolve().parent
if str(_BRIDGE_DIR) not in sys.path:
    sys.path.insert(0, str(_BRIDGE_DIR))

if sys.stdout is None:
    sys.stdout = open(_BRIDGE_DIR / "infinall_bridge_stdout.log", "a", encoding="utf-8", errors="replace")
if sys.stderr is None:
    sys.stderr = open(_BRIDGE_DIR / "infinall_bridge_stderr.log", "a", encoding="utf-8", errors="replace")
if sys.platform == "win32":
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

try:
    faulthandler.enable(file=sys.stderr, all_threads=True)
except Exception:
    pass

from infinall_runtime import (  # noqa: E402
    AccountStore,
    ChatEngine,
    ConfigManager,
    DEFAULT_CONFIG_PATH,
    DuplicateBlockShield,
    ErrorClass,
    InfinallConfigError,
    InfinallError,
    InfinallSessionTracker,
    InfinallTerminalError,
    PoolExhaustedError,
    RateLimitError,
    SiteCouncilRenderer,
    TelemetryStore,
    bind_stream_status_hook,
    build_auto_diagnosis,
    build_workspace_overview,
    classify_error,
    compute_root_signature,
    discover_workspace_root,
    format_openai_error,
    is_local_council,
    is_upstream_council,
    make_shield_key,
    make_tail_signature,
    mask_email,
    now_cairo_str,
    prepare_infinall_turns_with_meta,
    resolve_model_optional,
    run_local_council,
)
from infinall_runtime.context_guard import (  # noqa: E402
    evaluate_preflight,
    format_local_guard_pause_payload,
    measure_total_input,
    resolve_safe_ceiling,
)
from infinall_runtime.plan_store import (  # noqa: E402
    derive_session_keys,
    detect_active_phase_hint,
    load_active_plan,
    resolve_active_bundle,
    resolve_plan_store_dir,
    upsert_detected_plan,
)
from infinall_runtime.prompting import (  # noqa: E402
    build_system_prompt,
    detect_read_loop,
    detect_structured_plan,
    extract_tool_names,
    flatten_content as _flatten_content,
    format_message_as_text,
    generate_instant_title,
    is_compaction_request,
    is_synthetic_user_message,
    is_titling_request,
    prepare_infinall_turns,
    strip_plan_injection_blocks,
    strip_system_tags as _strip_system_tags,
)
from infinall_runtime.toolcall import (  # noqa: E402
    StreamSanitizer,
    ThinkingStreamParser,
    detect_unparsed_tool_blocks,
    handle_truncated_tool_calls,
    parse_emulated_tools,
    repair_json_text as _repair_json_text,
    repair_tool_json_locally,
    split_thinking_and_text,
    strip_accidental_path_params as _strip_accidental_path_params,
)

import uvicorn  # noqa: E402
from fastapi import FastAPI, Request  # noqa: E402
from fastapi.responses import JSONResponse, StreamingResponse  # noqa: E402
from starlette.background import BackgroundTask  # noqa: E402

CFG_MGR = ConfigManager(DEFAULT_CONFIG_PATH)
TELEMETRY_STORE = TelemetryStore(CFG_MGR)
ACCOUNT_STORE = AccountStore(CFG_MGR, telemetry=TELEMETRY_STORE)
ENGINE = ChatEngine(CFG_MGR, ACCOUNT_STORE, telemetry=TELEMETRY_STORE)

_BOOT_CFG = CFG_MGR.get()
CONFIG_PATH = CFG_MGR.config_path
PID_PATH = _BOOT_CFG.resolve_path("pid_file")


def _compute_runtime_mtime() -> float:
    max_mt = 0.0
    for p in (
        pathlib.Path(__file__),
        _BRIDGE_DIR / "shared" / "terminal_markers.json",
        *(_BRIDGE_DIR / "infinall_runtime").glob("*.py"),
    ):
        try:
            mt = p.stat().st_mtime
            if mt > max_mt:
                max_mt = mt
        except OSError:
            pass
    return max_mt


_BOOT_CODE_MTIME = _compute_runtime_mtime()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(_BOOT_CFG.resolve_path("bridge_log_file"), encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
LOG = logging.getLogger("infinall_bridge")


# -- Compatibility helpers imported by test suite --

def load_cfg() -> Dict[str, Any]:
    return CFG_MGR.get(check_reload=True).to_compat_dict()


def resolve_bridge_model(raw_model: str) -> Optional[str]:
    return resolve_model_optional(CFG_MGR.get(), raw_model)


def _is_terminal_error(err_msg: str, cfg: Optional[Dict[str, Any]] = None) -> bool:
    rt_cfg = CFG_MGR.get()
    phrases = (cfg or {}).get("terminal_error_markers") or rt_cfg.terminal_phrases
    codes = (cfg or {}).get("terminal_codes") or rt_cfg.terminal_codes
    cls, _ = classify_error(None, err_msg, phrases=phrases, codes=codes)
    return cls == ErrorClass.TERMINAL


def _format_error_payload(err_msg: str, is_terminal: bool, err_code: str = "empty_response") -> Dict[str, Any]:
    return format_openai_error(err_msg, is_terminal=is_terminal, err_code=err_code)


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        res = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True)
        return str(pid) in (res.stdout or "")
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def compute_total_drain_wait_sec(cfg: Any) -> float:
    """Compute SSOT total drain + Uvicorn shutdown + buffer window in seconds."""
    tmo = getattr(cfg, "timeouts", {}) or {}
    return (
        float(tmo.get("graceful_drain_sec", 180.0))
        + float(tmo.get("graceful_shutdown_sec", 180.0))
        + float(tmo.get("drain_buffer_sec", 25.0))
    )


def _acquire_pid_guard(
    pid_file: pathlib.Path,
    replace: bool = False,
    host: Optional[str] = None,
    port: Optional[int] = None,
    drain_wait_sec: Optional[float] = None,
) -> None:
    """Acquire bridge PID lock, gracefully draining the previous server before any fallback kill."""
    boot = CFG_MGR.get()
    tz = boot.tz
    eff_host = str(host or boot.server["host"])
    eff_port = int(port if port is not None else boot.server["port"])
    eff_drain = float(drain_wait_sec if drain_wait_sec is not None else compute_total_drain_wait_sec(boot))
    if pid_file.exists():
        try:
            old_pid = int(pid_file.read_text(encoding="utf-8").strip().splitlines()[0])
        except Exception:
            old_pid = 0
        if old_pid and old_pid != os.getpid() and _pid_is_alive(old_pid):
            if not replace:
                raise RuntimeError(f"Another Infinall bridge instance is active (PID={old_pid}). Use --replace to take over.")
            try:
                import urllib.request
                req = urllib.request.Request(
                    f"http://{eff_host}:{eff_port}/v1/admin/shutdown",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=2):
                    pass
                deadline = time.monotonic() + max(1.0, eff_drain)
                while _pid_is_alive(old_pid) and time.monotonic() < deadline:
                    time.sleep(0.25)
            except Exception:
                pass
            if _pid_is_alive(old_pid):
                try:
                    if os.name == "nt":
                        subprocess.run(["taskkill", "/F", "/PID", str(old_pid)], capture_output=True)
                    else:
                        os.kill(old_pid, signal.SIGTERM)
                    time.sleep(0.6)
                except Exception:
                    pass
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    pid_file.write_text(f"{os.getpid()}\n{now_cairo_str(tz)}\n", encoding="utf-8")


def _format_upstream_reasoning_event(
    ev: Dict[str, Any],
    *,
    eff_th: bool,
    eff_effort: str,
    allow_start_status: bool,
    sent_start_ref: List[bool],
    seen_activity: set[str],
) -> str:
    """Convert genuine upstream SSE thinking/activity/research events into live OpenCode reasoning_content."""
    et = str(ev.get("type") or "")
    if et == "thinking":
        return str(ev.get("text") or "")
    if et == "thinking_start":
        if eff_th and allow_start_status and not sent_start_ref[0]:
            sent_start_ref[0] = True
            eff_lbl = str(ev.get("effort") or eff_effort or "max")
            return f"⚙️ جاري التفكير العميق (effort={eff_lbl})...\n"
        return ""
    if et == "activity":
        aid = str(ev.get("activity_id") or "")
        msg = str(ev.get("message") or "").strip()
        state = str(ev.get("state") or "").strip()
        detail = str(ev.get("detail") or "").strip()
        sig = f"{aid}|{msg}|{state}"
        if not msg or sig in seen_activity:
            return ""
        if len(seen_activity) < 64:
            seen_activity.add(sig)
        icon = "✅" if state == "done" else "🔎"
        extra = f" ({detail})" if detail and detail != msg else ""
        return f"{icon} {msg}{extra}\n"
    if et in ("todo", "research") and isinstance(ev.get("message") or ev.get("text") or ev.get("title"), str):
        txt = str(ev.get("message") or ev.get("text") or ev.get("title") or "").strip()
        sig = f"{et}|{txt[:80]}"
        if txt and sig not in seen_activity:
            if len(seen_activity) < 64:
                seen_activity.add(sig)
            return f"🔍 {txt}\n"
    return ""


def _sse_data(
    req_id: str,
    created: int,
    model_id: str,
    delta: Dict[str, Any],
    finish_reason: Optional[str] = None,
    usage: Optional[dict] = None,
) -> str:
    obj: Dict[str, Any] = {
        "id": req_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model_id,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    if usage is not None:
        obj["usage"] = usage
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


def create_app(
    cfg_mgr: Optional[ConfigManager] = None,
    account_store: Optional[AccountStore] = None,
    telemetry_store: Optional[TelemetryStore] = None,
    chat_engine: Optional[ChatEngine] = None,
    lifespan=None,
    shield: Optional[DuplicateBlockShield] = None,
    session_tracker: Optional[InfinallSessionTracker] = None,
    server_ref: Optional[Dict[str, Any]] = None,
) -> FastAPI:
    """Isolated FastAPI app factory with all locks, autoreg, shield, session tracker, and telemetry scoped per instance."""
    mgr = cfg_mgr or CFG_MGR
    tel = telemetry_store or TelemetryStore(mgr)
    acc = account_store or AccountStore(mgr, telemetry=tel)
    eng = chat_engine or ChatEngine(mgr, acc, telemetry=tel)
    boot_sh = mgr.get().shield_settings()
    sh_guard = shield or DuplicateBlockShield(
        max_roots=boot_sh["max_blocked_roots"],
        max_hashes_per_root=boot_sh["max_blocked_hashes_per_root"],
    )
    sess_tracker = session_tracker or InfinallSessionTracker(mgr)
    srv_handle = server_ref if server_ref is not None else {}

    autoreg_lock = threading.Lock()
    autoreg_state = {"running": False, "last_signup_mono": 0.0}
    stream_lock = threading.Lock()
    stream_state = {"active_streams": 0, "draining": False, "drain_started": False}

    def _refill_pool_bg() -> None:
        cfg_cur = mgr.get()
        if not cfg_cur.defaults["autoreg_enabled"]:
            return
        pw = cfg_cur.pool_prewarm
        spacing = max(0.0, float(pw.get("registration_spacing_sec", cfg_cur.retry.get("batch_signup_delay_sec", 25.0)) or 0.0))
        target_pool = max(int(cfg_cur.defaults["min_pool_size"]), int(pw.get("target_pool_size", 0) or 0))
        with autoreg_lock:
            if autoreg_state["running"]:
                return
            if spacing > 0 and autoreg_state["last_signup_mono"] > 0:
                if (time.monotonic() - autoreg_state["last_signup_mono"]) < spacing:
                    return
            autoreg_state["running"] = True
        try:
            from infinall_chat import InfinallClient
            from infinall_create import register_one_account

            if acc.stats()["active"] >= target_pool:
                return
            cli = InfinallClient(cfg_mgr=mgr, telemetry=tel)
            with autoreg_lock:
                autoreg_state["last_signup_mono"] = time.monotonic()
            register_one_account(cli, provider="auto", referral_code="auto")
        except Exception as exc:
            LOG.warning(f"Background auto-refill skipped/failed: {exc}")
            tel.record_incident({"kind": "autoreg_error", "message": str(exc)})
        finally:
            with autoreg_lock:
                autoreg_state["running"] = False

    def _record_and_format_error(
        *,
        req_id: str,
        model_id: str,
        kind: str,
        err_msg: str,
        err_code: str,
        is_term: bool,
        incomplete: bool,
        used_acc: str,
        partial_chars: int,
        t0: float,
        root_sig: str = "",
        shield_key: str = "",
        last_user_text: str = "",
        cooldown_sec: float = 0.0,
        incomplete_cooldown_sec: float = 0.0,
        is_compaction: bool = False,
        handoff_plan=None,
        conv_len: int = 0,
        declared_tools: int = 0,
        allow_prompt_block: bool = True,
    ) -> Dict[str, Any]:
        status_label = "terminal_block" if is_term else ("incomplete" if incomplete else "error")
        if is_term and not is_compaction:
            if partial_chars == 0 and shield_key and cooldown_sec > 0:
                sh_guard.record(shield_key, err_msg=err_msg, err_code=err_code, model_id=model_id, cooldown_sec=cooldown_sec)
            elif partial_chars > 0 and err_code == "stream_incomplete" and shield_key and incomplete_cooldown_sec > 0:
                sh_guard.record(shield_key, err_msg=err_msg, err_code=err_code, model_id=model_id, cooldown_sec=incomplete_cooldown_sec)
            if root_sig and last_user_text and allow_prompt_block:
                sh_guard.record_blocked_prompt(root_sig, last_user_text)
        if handoff_plan is not None and root_sig:
            sess_tracker.record_outcome(
                root_sig=root_sig, plan=handoff_plan, ok=False, error_code=err_code,
                history_len=conv_len, account_email=used_acc,
            )
        tel.record_incident({
            "kind": status_label,
            "req_id": req_id,
            "model": model_id,
            "account": mask_email(used_acc),
            "code": err_code,
            "handoff_reason": handoff_plan.reason if handoff_plan else "none",
            "partial_chars": partial_chars,
            "message": err_msg,
        })
        tel.record_turn({
            "kind": kind,
            "status": status_label,
            "req_id": req_id,
            "model": model_id,
            "account": mask_email(used_acc),
            "latency_ms": int((time.perf_counter() - t0) * 1000),
            "tool_calls": 0,
            "declared_tools": int(declared_tools),
            "error_code": err_code,
            "handoff_reason": handoff_plan.reason if handoff_plan else "none",
        })
        tel.record_progress_turn(
            req_id=req_id,
            model_id=model_id,
            account_email=used_acc,
            status=status_label,
            latency_ms=int((time.perf_counter() - t0) * 1000),
            error_code=err_code,
            handoff_reason=handoff_plan.reason if handoff_plan else "none",
            prev_model=handoff_plan.prev_model if handoff_plan else None,
        )
        if is_term and err_code == "stream_incomplete" and partial_chars > 2000:
            err_msg = f"{err_msg} (Generated {partial_chars} chars before cutoff — split large outputs or edits into smaller batches.)"
        return format_openai_error(err_msg, is_term, err_code)

    def _record_success_turn(
        *,
        req_id: str,
        root_sig: str,
        model_id: str,
        turn_kind: str,
        used_acc: str,
        actual_conv_id: str,
        t0: float,
        tool_calls: List[dict],
        clean_text: str,
        handoff_plan,
        comp_meta: Dict[str, Any],
        conv_len: int,
        dropped_orphans: int,
        declared_tools: int = 0,
    ) -> None:
        latency_ms = int((time.perf_counter() - t0) * 1000)
        sess_tracker.record_outcome(
            root_sig=root_sig,
            plan=handoff_plan,
            ok=True,
            history_len=conv_len,
            account_email=used_acc,
            actual_conversation_id=actual_conv_id,
        )
        tel.record_turn({
            "kind": turn_kind,
            "status": "ok",
            "req_id": req_id,
            "model": model_id,
            "account": mask_email(used_acc),
            "latency_ms": latency_ms,
            "tool_calls": len(tool_calls),
            "declared_tools": int(declared_tools),
            "reply_chars": len(clean_text),
            "handoff_reason": handoff_plan.reason,
            "prev_model": handoff_plan.prev_model,
            "kept_turns": comp_meta["kept_turns"],
            "compacted_turns": comp_meta["compacted_turns"],
            "middle_ledger_injected": comp_meta["middle_ledger_injected"],
            "dropped_orphans": dropped_orphans,
        })
        tel.record_progress_turn(
            req_id=req_id,
            model_id=model_id,
            account_email=used_acc,
            status="ok",
            latency_ms=latency_ms,
            handoff_reason=handoff_plan.reason,
            prev_model=handoff_plan.prev_model,
        )

    def _compute_usage(sys_prompt: str, last_prompt: str, history_turns: List[dict], full_text: str) -> Dict[str, int]:
        p_est = max(1, (len(sys_prompt or "") + len(last_prompt) + sum(len(m["content"]) for m in history_turns)) // 4)
        c_est = max(1, len(full_text) // 4)
        return {"prompt_tokens": p_est, "completion_tokens": c_est, "total_tokens": p_est + c_est}

    def _run_context_guard_shadow_safe(
        *,
        cfg: Any,
        tel: Any,
        req_id: str,
        model_id: str,
        system_prompt: str,
        tools: Optional[list],
        history_turns: List[Dict[str, Any]],
        last_prompt: str,
        is_titling: bool,
        is_internal_compaction: bool,
    ) -> None:
        """Run Shadow Mode context_guard evaluation strictly isolated from live request execution."""
        cg_cfg: Any = {}
        try:
            cg_cfg = cfg.context_guard
            if not isinstance(cg_cfg, dict):
                return
            if not (bool(cg_cfg.get("enabled", False)) and bool(cg_cfg.get("shadow_mode", False))):
                return
            shadow_wr = float(cg_cfg.get("warning_ratio", 0.85))
            shadow_budget = measure_total_input(
                system_prompt,
                tools,
                history_turns,
                last_prompt,
                protocol_overhead_chars=int(cg_cfg.get("protocol_overhead_chars", 2000)),
                safety_reserve_chars=int(cg_cfg.get("safety_reserve_chars", 12000)),
            )
            shadow_ceil = resolve_safe_ceiling(cfg.raw, model_id)
            if is_titling:
                has_trunc = False
                has_plan_sig = False
            else:
                has_trunc = ("[TRUNCATED_AT_BOUNDARY]" in last_prompt) or any(
                    "[compacted " in str(ht.get("content") or "")
                    for ht in history_turns
                    if str(ht.get("role") or "").lower() == "user"
                )
                has_plan_sig = bool(
                    detect_structured_plan(last_prompt)["is_plan"]
                    or any(
                        detect_structured_plan(str(ht.get("content") or ""))["is_plan"]
                        for ht in history_turns
                        if str(ht.get("role") or "").lower() == "user"
                    )
                )
            shadow_dec = evaluate_preflight(
                shadow_budget,
                shadow_ceil,
                is_titling=is_titling,
                has_unverified_truncation=has_trunc,
                warning_ratio=shadow_wr,
            )
            tel.record_incident({
                "kind": "context_guard_shadow",
                "req_id": req_id,
                "model": model_id,
                "state": shadow_dec.state,
                "reason": shadow_dec.reason,
                "total_input_chars": shadow_dec.total_input_chars,
                "safe_ceiling_chars": shadow_dec.safe_ceiling_chars,
                "warning_ratio": shadow_wr,
                "is_titling": bool(is_titling),
                "is_internal_compaction": bool(is_internal_compaction),
                "has_structured_plan": has_plan_sig,
                "shadow_mode": True,
            })
        except Exception as exc:
            try:
                tel.record_incident({
                    "kind": "context_guard_shadow_error",
                    "req_id": req_id,
                    "model": model_id,
                    "is_titling": bool(is_titling),
                    "shadow_mode": bool(cg_cfg.get("shadow_mode", False)) if isinstance(cg_cfg, dict) else False,
                    "error_type": type(exc).__name__,
                })
            except Exception:
                pass

    def _run_context_guard_fail_closed(
        *,
        cfg: Any,
        tel: Any,
        req_id: str,
        model_id: str,
        system_prompt: str,
        tools: Optional[list],
        history_turns: List[Dict[str, Any]],
        last_prompt: str,
        is_internal_compaction: bool,
    ) -> Optional[Any]:
        """Enforce the final post-compaction input ceiling before any upstream call."""
        try:
            cg_cfg = cfg.context_guard
            if not isinstance(cg_cfg, dict):
                return None
            if not (bool(cg_cfg.get("enabled", False)) and bool(cg_cfg.get("fail_closed", False))):
                return None
            if is_internal_compaction:
                return None
            budget = measure_total_input(
                system_prompt,
                tools,
                history_turns,
                last_prompt,
                protocol_overhead_chars=int(cg_cfg.get("protocol_overhead_chars", 2000)),
                safety_reserve_chars=int(cg_cfg.get("safety_reserve_chars", 12000)),
            )
            ceiling = resolve_safe_ceiling(cfg.raw, model_id)
            decision = evaluate_preflight(
                budget,
                ceiling,
                warning_ratio=float(cg_cfg.get("warning_ratio", 0.85)),
            )
        except Exception as exc:
            try:
                tel.record_incident({
                    "kind": "context_guard_enforce_error",
                    "req_id": req_id,
                    "model": model_id,
                    "error_type": type(exc).__name__,
                })
            except Exception:
                pass
            return None
        if decision.state != "BLOCKED":
            return None
        try:
            tel.record_incident({
                "kind": "context_guard_blocked",
                "req_id": req_id,
                "model": model_id,
                "state": decision.state,
                "reason": decision.reason,
                "total_input_chars": decision.total_input_chars,
                "safe_ceiling_chars": decision.safe_ceiling_chars,
                "upstream_calls": 0,
            })
        except Exception:
            pass
        return decision

    sub_app = FastAPI(title="Infinall AI OpenCode Bridge", version="2.0", lifespan=lifespan)

    def _draining_503() -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={"error": {"message": "Bridge is draining for restart; retry shortly.", "type": "server_draining"}},
            headers={"Retry-After": "2"},
        )

    @sub_app.middleware("http")
    async def _drain_guard(request: Request, call_next):
        with stream_lock:
            is_draining = bool(stream_state["draining"])
        if is_draining and request.url.path == "/v1/chat/completions":
            return _draining_503()
        return await call_next(request)

    @sub_app.get("/health")
    async def health():
        cfg = mgr.get(check_reload=True)
        pool_diag = await asyncio.to_thread(acc.pool_diagnostics)
        stats = {
            k: pool_diag[k]
            for k in ("total", "active", "ready", "cooldown", "revoked", "next_ready_in_sec", "total_credits")
        }
        t_sum = await asyncio.to_thread(tel.summary, 15)
        restart_needed = _compute_runtime_mtime() > (_BOOT_CODE_MTIME + 1e-6)
        auto_diag = build_auto_diagnosis(
            pool_diag=pool_diag,
            telemetry_summary=t_sum,
            bridge_restart_needed=restart_needed,
            config_reload_error=mgr.last_reload_error,
            active_streams=stream_state["active_streams"],
        )
        return {
            "status": "degraded" if stats["active"] == 0 else "ok",
            "service": "infinall-opencode-bridge",
            "port": int(cfg.server["port"]),
            "defaults": {
                "thinking": bool(cfg.defaults["thinking"]),
                "effort": str(cfg.defaults["effort"]),
                "web_search": bool(cfg.defaults["web_search"]),
                "research_mode_disabled": not bool(cfg.defaults["allow_research_mode"]),
                "autoreg_enabled": bool(cfg.defaults["autoreg_enabled"]),
                "memory_enabled": bool(cfg.defaults.get("memory_enabled", True)),
            },
            "models": list(cfg.models.keys()),
            "pool": stats,
            "sessions": await asyncio.to_thread(sess_tracker.stats),
            "active_streams": stream_state["active_streams"],
            "draining": bool(stream_state["draining"]),
            "autoreg_running": autoreg_state["running"],
            "bridge_restart_needed": restart_needed,
            "boot_pid": os.getpid(),
            "config_reload_error": mgr.last_reload_error,
            "auto_diagnosis": auto_diag,
            "rate_limits": t_sum.get("rate_limits", {}),
            "telemetry": {
                "requests_total": t_sum["requests_total"],
                "requests_ok": t_sum["requests_ok"],
                "requests_failed": t_sum["requests_failed"],
                "terminal_blocks": t_sum["terminal_blocks"],
                "titling_bypassed": t_sum["titling_bypassed"],
                "compaction_count": t_sum["compaction_count"],
                "incidents_total": t_sum["incidents_total"],
                "events_429_recovered": t_sum.get("events_429_recovered", 0),
                "chat_429_recovered": t_sum.get("chat_429_recovered", 0),
                "refresh_429_hits": t_sum.get("refresh_429_hits", 0),
                "rate_limit_hits_total": t_sum.get("rate_limit_hits_total", 0),
                "last_error": t_sum["last_error"],
                "last_error_at": t_sum.get("last_error_at"),
                "last_error_stale": t_sum.get("last_error_stale", False),
                "last_ok_at": t_sum.get("last_ok_at"),
            },
            "timestamp": now_cairo_str(cfg.tz),
        }

    @sub_app.get("/v1/diagnostics")
    async def diagnostics():
        cfg = mgr.get(check_reload=True)
        pool_diag = await asyncio.to_thread(acc.pool_diagnostics)
        stats = {
            k: pool_diag[k]
            for k in ("total", "active", "ready", "cooldown", "revoked", "next_ready_in_sec", "total_credits")
        }
        t_sum = await asyncio.to_thread(tel.summary, 20)
        restart_needed = _compute_runtime_mtime() > (_BOOT_CODE_MTIME + 1e-6)
        auto_diag = build_auto_diagnosis(
            pool_diag=pool_diag,
            telemetry_summary=t_sum,
            bridge_restart_needed=restart_needed,
            config_reload_error=mgr.last_reload_error,
            active_streams=stream_state["active_streams"],
        )
        return {
            "status": "degraded" if stats["active"] == 0 else "ok",
            "service": "infinall-opencode-bridge",
            "port": int(cfg.server["port"]),
            "defaults": {
                "thinking": bool(cfg.defaults["thinking"]),
                "effort": str(cfg.defaults["effort"]),
                "web_search": bool(cfg.defaults["web_search"]),
                "research_mode_disabled": not bool(cfg.defaults["allow_research_mode"]),
                "autoreg_enabled": bool(cfg.defaults["autoreg_enabled"]),
                "memory_enabled": bool(cfg.defaults.get("memory_enabled", True)),
            },
            "models": list(cfg.models.keys()),
            "pool": stats,
            "pool_accounts": pool_diag["accounts"],
            "sessions": await asyncio.to_thread(sess_tracker.stats),
            "active_streams": stream_state["active_streams"],
            "draining": bool(stream_state["draining"]),
            "autoreg_running": autoreg_state["running"],
            "bridge_restart_needed": restart_needed,
            "boot_pid": os.getpid(),
            "config_reload_error": mgr.last_reload_error,
            "auto_diagnosis": auto_diag,
            "rate_limits": t_sum.get("rate_limits", {}),
            "server_context_limits": t_sum.get("server_context_limits", {}),
            "telemetry": {
                "requests_total": t_sum["requests_total"],
                "requests_ok": t_sum["requests_ok"],
                "requests_failed": t_sum["requests_failed"],
                "terminal_blocks": t_sum["terminal_blocks"],
                "titling_bypassed": t_sum["titling_bypassed"],
                "compaction_count": t_sum["compaction_count"],
                "incidents_total": t_sum["incidents_total"],
                "events_429_recovered": t_sum.get("events_429_recovered", 0),
                "chat_429_recovered": t_sum.get("chat_429_recovered", 0),
                "refresh_429_hits": t_sum.get("refresh_429_hits", 0),
                "rate_limit_hits_total": t_sum.get("rate_limit_hits_total", 0),
                "last_error": t_sum["last_error"],
                "last_error_at": t_sum.get("last_error_at"),
                "last_error_stale": t_sum.get("last_error_stale", False),
                "last_ok_at": t_sum.get("last_ok_at"),
            },
            "recent_incidents": t_sum["recent_incidents"],
            "recent_turns": t_sum["recent_turns"],
            "timestamp": now_cairo_str(cfg.tz),
        }

    @sub_app.get("/v1/telemetry")
    async def telemetry_route():
        return await asyncio.to_thread(tel.summary, 30)

    @sub_app.get("/v1/progress")
    async def progress_route():
        return await asyncio.to_thread(tel.progress_snapshot, True, "bottom", 40)

    @sub_app.post("/v1/config/reload")
    async def reload_config():
        try:
            new_cfg = mgr.reload_strict()
            return {"ok": True, "config": new_cfg.to_compat_dict()}
        except InfinallConfigError as exc:
            tel.record_incident({"kind": "invalid_config_reload", "message": str(exc)})
            return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})

    @sub_app.post("/v1/admin/shutdown")
    async def admin_shutdown(request: Request):
        client_host = (request.client.host if request.client else "") or ""
        if client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
            return JSONResponse(status_code=403, content={"ok": False, "error": "Localhost only"})
        cfg = mgr.get(check_reload=True)
        force = request.query_params.get("force", "false").lower() in ("1", "true", "yes")
        raw_wait = request.query_params.get("wait_sec")
        wait_sec = max(
            0.25,
            float(raw_wait if raw_wait is not None else cfg.timeouts.get("graceful_drain_sec", 180.0)),
        )
        srv_obj = srv_handle.get("server")
        start_watcher = False
        with stream_lock:
            stream_state["draining"] = True
            active = int(stream_state["active_streams"])
            if not force and active > 0 and not stream_state["drain_started"]:
                stream_state["drain_started"] = True
                start_watcher = True

        if force or active <= 0:
            if srv_obj is not None:
                srv_obj.should_exit = True
            return {"ok": True, "draining": True, "active_streams": active, "should_exit": True}

        def _drain_then_exit() -> None:
            deadline = time.monotonic() + wait_sec
            while time.monotonic() < deadline:
                with stream_lock:
                    cur_active = int(stream_state["active_streams"])
                if cur_active <= 0:
                    break
                time.sleep(0.15)
            if srv_obj is not None:
                srv_obj.should_exit = True

        if start_watcher:
            threading.Thread(target=_drain_then_exit, daemon=True).start()
        return {"ok": True, "draining": True, "active_streams": active, "should_exit": False}

    @sub_app.post("/v1/admin/sync-models")
    async def admin_sync_models(request: Request):
        client_host = (request.client.host if request.client else "") or ""
        if client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
            return JSONResponse(status_code=403, content={"ok": False, "error": "Localhost only"})
        force = request.query_params.get("force", "true").lower() in ("1", "true", "yes")
        try:
            res = await asyncio.to_thread(eng.sync_models_catalog, force)
            if res.get("added_bridge") or res.get("added_opencode"):
                tel.record_incident({"kind": "models_synced", **res})
            return res
        except Exception as exc:
            tel.record_incident({"kind": "models_sync_error", "message": str(exc)})
            return JSONResponse(status_code=500, content={"ok": False, "error": str(exc)})

    @sub_app.post("/v1/admin/sync-isolation")
    async def admin_sync_isolation(request: Request):
        client_host = (request.client.host if request.client else "") or ""
        if client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
            return JSONResponse(status_code=403, content={"ok": False, "error": "Localhost only"})
        force = request.query_params.get("force", "false").lower() in ("1", "true", "yes")
        try:
            return await asyncio.to_thread(eng.sync_pool_isolation, force=force)
        except Exception as exc:
            return JSONResponse(status_code=500, content={"ok": False, "error": str(exc)})

    @sub_app.get("/v1/models")
    async def list_models():
        cfg = mgr.get(check_reload=True)
        now_ts = int(time.time())
        prov_id = str(cfg.models_sync.get("opencode_provider_id") or "infinall")
        return {
            "object": "list",
            "data": [{"id": mid, "object": "model", "created": now_ts, "owned_by": prov_id} for mid in cfg.models],
        }

    @sub_app.post("/v1/chat/completions")
    async def chat_completions(request: Request):
        t0 = time.perf_counter()
        cfg = mgr.get(check_reload=True)
        body = await request.json()
        raw_model = str(body.get("model") or cfg.defaults["model"]).strip()
        model_id = resolve_model_optional(cfg, raw_model)
        if not model_id:
            return JSONResponse(
                status_code=400,
                content={"error": {"message": f"Unsupported model '{raw_model}'. Allowed: {list(cfg.models)}", "type": "invalid_request_error"}},
            )

        messages = body.get("messages") or []
        tools = body.get("tools") or None
        tool_choice = body.get("tool_choice")
        stream = bool(body.get("stream", False))
        req_id = f"chatcmpl-{uuid.uuid4().hex[:16]}"
        created = int(time.time())
        titling_toks = list(cfg.compaction.get("titling_max_tokens") or [])

        if is_titling_request(messages, tools, body, titling_max_tokens=titling_toks):
            def_title = str(cfg.prompt_isolation.get("default_title") or "Workspace Chat")
            title = generate_instant_title(messages, default_title=def_title)
            _run_context_guard_shadow_safe(
                cfg=cfg,
                tel=tel,
                req_id=req_id,
                model_id=raw_model,
                system_prompt="",
                tools=tools,
                history_turns=messages,
                last_prompt="",
                is_titling=True,
                is_internal_compaction=False,
            )
            tel.record_turn({
                "kind": "titling_bypass",
                "status": "ok",
                "req_id": req_id,
                "model": raw_model,
                "latency_ms": 0,
                "title": title,
            })
            if stream:
                async def _titling_sse():
                    yield _sse_data(req_id, created, raw_model, {"role": "assistant", "content": ""})
                    yield _sse_data(req_id, created, raw_model, {"content": title})
                    yield _sse_data(req_id, created, raw_model, {}, finish_reason="stop")
                    yield "data: [DONE]\n\n"

                return StreamingResponse(_titling_sse(), media_type="text/event-stream; charset=utf-8")
            return JSONResponse({
                "id": req_id,
                "object": "chat.completion",
                "created": created,
                "model": raw_model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": title}, "finish_reason": "stop"}],
            })

        is_compaction = is_compaction_request(messages, tools)
        sys_parts: List[str] = []
        conv_msgs: List[dict] = []
        for m in messages:
            if m.get("role") == "system":
                sys_parts.append(_flatten_content(m.get("content", "")))
            else:
                conv_msgs.append(m)

        root_sig = compute_root_signature(conv_msgs, _flatten_content)
        dropped_orphans = 0
        if conv_msgs:
            conv_msgs, dropped_orphans = sh_guard.filter_orphan_blocked_turns(root_sig, conv_msgs, _flatten_content)

        tail_sig = make_tail_signature(conv_msgs, _flatten_content)
        shield_key = make_shield_key(root_sig, model_id, tail_sig)
        last_user_text = ""
        for _cm in reversed(conv_msgs):
            if str(_cm.get("role") or "").lower() == "user":
                last_user_text = _flatten_content(_cm.get("content", ""))
                break

        sh_cfg = cfg.shield_settings()
        sh_cd = float(sh_cfg["duplicate_block_cooldown_sec"])
        sh_inc_cd = min(sh_cd, float(sh_cfg.get("incomplete_retry_shield_sec", 12.0)))
        shield_hit = None if is_compaction else sh_guard.check(shield_key, sh_cd)
        if shield_hit is not None:
            tel.record_incident({
                "kind": "shield_hit",
                "req_id": req_id,
                "model": model_id,
                "code": shield_hit.err_code,
                "message": shield_hit.err_msg,
            })
            tel.record_turn({
                "kind": "shield_cached",
                "status": "terminal_block",
                "req_id": req_id,
                "model": model_id,
                "latency_ms": int((time.perf_counter() - t0) * 1000),
                "error_code": shield_hit.err_code,
            })
            return JSONResponse(
                status_code=400,
                content=format_openai_error(shield_hit.err_msg, True, shield_hit.err_code, shield_cached=True),
            )

        strip_tags = list(cfg.defaults["strip_system_tags"])
        raw_sys = "\n\n".join([s for s in sys_parts if s.strip()])
        active_tools = None if is_compaction else tools

        comp = cfg.compaction
        _, std_budget = cfg.history_char_budget(model_id, is_compaction=False, is_handoff=False)
        tool_cap_each = int(comp.get("preserve_recent_tool_chars") or 24000)
        older_tool_cap = int(comp.get("older_tool_max_chars") or 2400)
        recent_turn_window = max(2, int(comp.get("keep_recent_turns") or 6)) * 2
        older_cutoff = max(0, (len(conv_msgs) - 1) - recent_turn_window)
        raw_hist_chars = 0
        for idx_cm, m in enumerate(conv_msgs[:-1]):
            c_len = len(_flatten_content(m.get("content", "")))
            if str(m.get("role") or "").lower() == "tool":
                cap_here = older_tool_cap if idx_cm < older_cutoff else tool_cap_each
                raw_hist_chars += min(cap_here, c_len)
            else:
                cap_here = max(older_tool_cap * 2, int(comp.get("truncate_threshold_chars") or 4000)) if idx_cm < older_cutoff and idx_cm > 1 else c_len
                raw_hist_chars += min(cap_here, c_len)
        rollover_step = int(
            comp.get("rollover_step_chars")
            or max(200, int(std_budget * float(comp.get("rollover_step_ratio", 0.5))))
        )
        handoff_plan = sess_tracker.plan_handoff(
            root_sig=root_sig,
            model_id=model_id,
            history_len=len(conv_msgs),
            is_compaction=is_compaction,
            force_new_on_compaction=raw_hist_chars > std_budget,
            raw_hist_chars=raw_hist_chars,
            std_budget=std_budget,
            rollover_step_chars=rollover_step,
        )
        max_hist, _ = cfg.history_char_budget(
            model_id,
            is_compaction=is_compaction,
            is_handoff=handoff_plan.is_handoff,
        )

        ws_overview = ""
        ws_map_tag = str(cfg.prompt_isolation.get("workspace_map_tag") or "WORKSPACE_MAP")
        if active_tools and handoff_plan.reason in ("fresh_init", "compaction_rollover", "recovery_new_chat"):
            ws_root = discover_workspace_root(conv_msgs, raw_sys)
            if ws_root is not None and f"<{ws_map_tag}" not in raw_sys and "<INFINALL_WORKSPACE_MAP" not in raw_sys:
                ws_overview = build_workspace_overview(ws_root, max_chars=4200, max_files=80, map_tag=ws_map_tag)

        sys_prompt = build_system_prompt(
            raw_sys,
            active_tools,
            tool_choice,
            strip_tags,
            workspace_overview=ws_overview,
            prompt_isolation=cfg.prompt_isolation,
        )

        local_council_active = (not is_compaction) and is_local_council(cfg, model_id)
        upstream_council_active = (not is_compaction) and (not local_council_active) and is_upstream_council(cfg, model_id)
        council_policies = cfg.council_history_policies()
        active_preset_cfg = dict((cfg.council_presets or {}).get(model_id) or {})
        c_marker = str(active_preset_cfg.get("council_marker") or "<!-- infinall-council:v1 -->").strip()
        c_digest_chars = int(active_preset_cfg.get("history_member_digest_chars") or 2000)
        c_legacy_mode = str(active_preset_cfg.get("history_mode") or "legacy").strip().lower() if model_id in (cfg.council_presets or {}) else "legacy"
        handoff_info_ctx = {
            "is_handoff": handoff_plan.is_handoff,
            "reason": handoff_plan.reason,
            "prev_model": handoff_plan.prev_model,
            "new_model": model_id,
            "handoff_index": handoff_plan.handoff_index,
            "handoff_tag": str(cfg.prompt_isolation.get("handoff_tag") or "SESSION_CONTINUITY_HANDOFF"),
        }

        ps_cfg = cfg.plan_store if isinstance(cfg.plan_store, dict) else {}
        ps_enabled = bool(ps_cfg.get("enabled", False))
        ps_reinject = bool(ps_enabled and ps_cfg.get("auto_reinject", False))
        plan_aware_active = bool(ps_reinject and not is_compaction)
        active_phase_hint = detect_active_phase_hint(conv_msgs) if plan_aware_active else None
        ps_store_dir: Optional[Path] = None
        ps_keys: List[str] = []
        ps_snapshot: Optional[Dict[str, Any]] = None
        if ps_enabled and not is_compaction:
            try:
                ws_root_ps = discover_workspace_root(conv_msgs, raw_sys)
                ps_store_dir = resolve_plan_store_dir(
                    ps_cfg.get("dir"),
                    workspace_root=ws_root_ps,
                    base_dir=cfg.base_dir,
                )
                explicit_sid = str(body.get("session_id") or request.headers.get("x-opencode-session") or "").strip() or None
                ps_keys = derive_session_keys(explicit_session_id=explicit_sid, root_sig=root_sig)
                max_revs = int(ps_cfg.get("max_revisions") or 10)
                best_plan_txt: Optional[str] = None
                best_plan_score = 0
                for cm in conv_msgs:
                    if str(cm.get("role") or "").lower() != "user":
                        continue
                    raw_c = _flatten_content(cm.get("content", "")).strip()
                    if is_synthetic_user_message(raw_c):
                        continue
                    c_txt = _strip_system_tags(raw_c, strip_tags).strip()
                    c_txt = strip_plan_injection_blocks(c_txt).strip()
                    if not c_txt or is_synthetic_user_message(c_txt):
                        continue
                    det = detect_structured_plan(c_txt)
                    if det["is_plan"] and int(det["score"]) >= best_plan_score:
                        best_plan_score = int(det["score"])
                        best_plan_txt = c_txt
                if best_plan_txt is not None:
                    ps_snapshot = upsert_detected_plan(ps_store_dir, ps_keys, best_plan_txt, max_revisions=max_revs)
                if ps_snapshot is None and ps_keys:
                    ps_snapshot = load_active_plan(ps_store_dir, ps_keys)
            except Exception as ps_exc:
                try:
                    tel.record_incident({
                        "kind": "plan_store_error",
                        "req_id": req_id,
                        "model": model_id,
                        "error_type": type(ps_exc).__name__,
                    })
                except Exception:
                    pass

        history_turns, last_prompt, comp_meta = prepare_infinall_turns_with_meta(
            conv_msgs,
            has_tools=bool(active_tools),
            max_history_chars=max_hist,
            keep_recent=int(comp["keep_recent_turns"]),
            strip_tags=strip_tags,
            truncate_threshold=int(comp["truncate_threshold_chars"]),
            truncate_head=int(comp["truncate_head_chars"]),
            truncate_tail=int(comp["truncate_tail_chars"]),
            handoff_info=handoff_info_ctx,
            middle_ledger_max_chars=int(comp.get("middle_ledger_max_chars") or 5200),
            preserve_recent_tool_chars=int(comp.get("preserve_recent_tool_chars") or 24000),
            anchor_max_chars=int(comp.get("anchor_max_chars") or 12000),
            keep_recent_full_tools=int(comp.get("keep_recent_full_tools") or 6),
            council_marker=c_marker,
            council_member_digest_chars=c_digest_chars,
            council_policies=council_policies,
            council_default_mode=c_legacy_mode,
            tool_names=extract_tool_names(active_tools),
            pinned_goal_max_chars=int(comp.get("pinned_goal_max_chars") or 2400),
            plan_aware=plan_aware_active,
            structured_plan_max_chars=int(comp.get("structured_plan_max_chars") or 30000),
            structured_plan_history_ratio=float(comp.get("structured_plan_history_ratio") or 0.28),
            structured_plan_pinned_max_chars=int(comp.get("structured_plan_pinned_max_chars") or 8000),
            active_phase_hint=active_phase_hint,
        )

        if ps_reinject and ps_snapshot is not None and comp_meta.get("compacted_turns", 0) > 0:
            try:
                bundle = resolve_active_bundle(
                    ps_snapshot,
                    phase_hint=active_phase_hint,
                    max_chars=int(comp.get("structured_plan_max_chars") or 30000),
                    max_sections=int(comp.get("structured_plan_max_sections") or 6),
                )
                bundle_txt = str(bundle.get("text") or "").strip()
                if bundle_txt and "<!-- infinall-plan-injection:" not in last_prompt:
                    last_prompt = f"{bundle_txt}\n\n{last_prompt}"
                    try:
                        tel.record_incident({
                            "kind": "plan_store_reinject",
                            "req_id": req_id,
                            "model": model_id,
                            "plan_id": bundle.get("plan_id"),
                            "mode": bundle.get("mode"),
                            "included_section_ids": bundle.get("included_section_ids"),
                            "compacted_turns": int(comp_meta.get("compacted_turns", 0)),
                            "injected_chars": len(bundle_txt),
                        })
                    except Exception:
                        pass
            except Exception as reinj_exc:
                try:
                    tel.record_incident({
                        "kind": "plan_store_error",
                        "req_id": req_id,
                        "model": model_id,
                        "error_type": type(reinj_exc).__name__,
                    })
                except Exception:
                    pass

        if active_tools:
            try:
                rl_hit = detect_read_loop(
                    conv_msgs,
                    max_consecutive_reads=int(comp.get("read_loop_max_consecutive_turns", 8)),
                    duplicate_threshold=int(comp.get("read_loop_duplicate_threshold", 2)),
                )
                if rl_hit and "<READ_LOOP_GUARD>" not in last_prompt:
                    last_prompt = f"{last_prompt}\n\n{rl_hit['nudge']}"
                    tel.record_incident({
                        "kind": "read_loop_nudge",
                        "req_id": req_id,
                        "model": model_id,
                        "reason": rl_hit["reason"],
                        "consecutive_read_turns": rl_hit["consecutive_read_turns"],
                    })
            except Exception:
                pass

        _run_context_guard_shadow_safe(
            cfg=cfg,
            tel=tel,
            req_id=req_id,
            model_id=model_id,
            system_prompt=sys_prompt,
            tools=active_tools,
            history_turns=history_turns,
            last_prompt=last_prompt,
            is_titling=False,
            is_internal_compaction=bool(is_compaction),
        )

        guard_block = _run_context_guard_fail_closed(
            cfg=cfg,
            tel=tel,
            req_id=req_id,
            model_id=model_id,
            system_prompt=sys_prompt,
            tools=active_tools,
            history_turns=history_turns,
            last_prompt=last_prompt,
            is_internal_compaction=bool(is_compaction),
        )
        if guard_block is not None:
            guard_payload = format_local_guard_pause_payload(guard_block, raw_model, stream=stream)
            if stream:
                async def _guard_sse(lines: List[str] = guard_payload):
                    for ln in lines:
                        yield ln

                return StreamingResponse(_guard_sse(), media_type="text/event-stream; charset=utf-8")
            return JSONResponse(status_code=200, content=guard_payload)

        disable_ws_with_tools = bool(
            (cfg.prompt_isolation or {}).get("disable_upstream_web_search_with_tools", True)
        )
        ws_override = False if (tools and disable_ws_with_tools) else None
        research_req = body.get("research_mode")
        eff_ws, eff_th, eff_effort, eff_research, _ = eng.enforce_policy(
            cfg,
            web_search=ws_override,
            thinking=None,
            effort=None,
            research_mode=str(research_req) if research_req else None,
        )

        def _run_sync_stream(q: asyncio.Queue, loop: asyncio.AbstractEventLoop, abort_ev: threading.Event):
            def _safe_q_put(item: Tuple[str, Any]) -> bool:
                try:
                    if loop.is_closed():
                        return False
                    loop.call_soon_threadsafe(q.put_nowait, item)
                    return True
                except RuntimeError:
                    return False

            chunks: List[str] = []
            reason_chunks: List[str] = []
            sent_think_start = [False]
            seen_activity: set[str] = set()
            allow_think_status = bool(cfg.defaults.get("stream_thinking_status", True))
            live_think_active = bool(
                stream and eff_th and allow_think_status and not is_compaction and not (local_council_active or upstream_council_active)
            )
            sent_status_sigs: set[str] = set()

            def _emit_live_status(status_msg: str) -> None:
                if not live_think_active or not status_msg or abort_ev.is_set():
                    return
                sig = status_msg.strip()
                if sig in sent_status_sigs:
                    return
                if len(sent_status_sigs) < 32:
                    sent_status_sigs.add(sig)
                reason_chunks.append(status_msg)
                if not _safe_q_put(("reason", status_msg)):
                    abort_ev.set()

            if live_think_active:
                _emit_live_status(f"🔌 جاري تجهيز الاتصال بـ `{model_id}`...\n")
            err_msg: Optional[str] = None
            err_code: str = "upstream_error"
            is_term = False
            incomplete = False
            used_acc = ""
            actual_conv_id = handoff_plan.conversation_id
            pre_tool_calls: Optional[List[dict]] = None
            pre_clean_text: Optional[str] = None
            try:
                if local_council_active:
                    def _emit_c_delta(piece: str) -> bool:
                        if piece:
                            chunks.append(piece)
                            if not _safe_q_put(("delta", piece)):
                                abort_ev.set()
                                return False
                        return True

                    def _emit_c_ping() -> bool:
                        return _safe_q_put(("ping", ""))

                    c_out = run_local_council(
                        eng=eng,
                        acc_store=acc,
                        cfg=cfg,
                        model_id=model_id,
                        conv_msgs=conv_msgs,
                        raw_sys=raw_sys,
                        active_tools=active_tools,
                        tool_choice=tool_choice,
                        ws_overview=ws_overview,
                        handoff_info=handoff_info_ctx,
                        eff_ws=eff_ws,
                        eff_th=eff_th,
                        eff_effort=eff_effort,
                        eff_research=eff_research,
                        emit_delta=_emit_c_delta,
                        emit_ping=_emit_c_ping,
                        abort_ev=abort_ev,
                    )
                    if c_out.get("err_msg"):
                        err_msg = str(c_out["err_msg"])
                        err_code = str(c_out.get("err_code") or "council_error")
                        is_term = bool(c_out.get("is_term", False))
                    else:
                        if c_out.get("full_text") and not chunks:
                            chunks.append(str(c_out["full_text"]))
                        pre_tool_calls = list(c_out.get("tool_calls") or [])
                        pre_clean_text = str(c_out.get("clean_text") or c_out.get("full_text") or "")
                        used_acc = str(c_out.get("used_acc") or "")
                        actual_conv_id = str(c_out.get("conv_id") or actual_conv_id)
                else:
                    empty_budget = int(cfg.retry.get("pre_delta_empty_failovers", 1))
                    rollover_budget = int(cfg.retry.get("pre_delta_rollover_failovers", empty_budget))
                    eff_pre_delta_failovers = max(empty_budget, rollover_budget) if handoff_plan.is_handoff else empty_budget
                    chat_kw: Dict[str, Any] = {
                        "message": last_prompt,
                        "model": model_id,
                        "system_prompt": sys_prompt,
                        "history": history_turns,
                        "conversation_id": handoff_plan.conversation_id,
                        "web_search": eff_ws,
                        "thinking": eff_th,
                        "effort": eff_effort,
                        "research_mode": eff_research,
                        "pre_delta_failovers": eff_pre_delta_failovers,
                        "has_tools": bool(active_tools),
                    }
                    if handoff_plan.account_convs:
                        chat_kw["account_convs"] = handoff_plan.account_convs
                    site_renderer = SiteCouncilRenderer(cfg, model_id) if upstream_council_active else None
                    with bind_stream_status_hook(_emit_live_status if live_think_active else None):
                        for ev in eng.chat_stream(**chat_kw):
                            if abort_ev.is_set():
                                break
                            et = ev.get("type")
                            if et == "run_started":
                                used_acc = str(ev.get("account_email") or "")
                                if ev.get("conversation_id"):
                                    actual_conv_id = str(ev.get("conversation_id"))
                                _emit_live_status("📡 تم إرسال الطلب للسيرفر — بانتظار بدء البث والخطوات...\n")
                            elif site_renderer is not None and et in ("start", "answer", "review", "rankings", "stage", "final", "text"):
                                rendered_chunk = site_renderer.consume(ev)
                                if rendered_chunk:
                                    chunks.append(rendered_chunk)
                                    if not _safe_q_put(("delta", rendered_chunk)):
                                        abort_ev.set()
                                        break
                            elif et == "text":
                                txt = str(ev.get("text") or "")
                                if txt:
                                    chunks.append(txt)
                                    if not _safe_q_put(("delta", txt)):
                                        abort_ev.set()
                                        break
                            elif et in ("thinking", "thinking_start", "activity", "research", "todo"):
                                r_piece = _format_upstream_reasoning_event(
                                    ev,
                                    eff_th=eff_th,
                                    eff_effort=eff_effort,
                                    allow_start_status=allow_think_status,
                                    sent_start_ref=sent_think_start,
                                    seen_activity=seen_activity,
                                )
                                if r_piece:
                                    reason_chunks.append(r_piece)
                                    if not _safe_q_put(("reason", r_piece)):
                                        abort_ev.set()
                                        break
                            elif et == "context":
                                continue
                            elif et == "error":
                                err_msg = str(ev.get("message") or "Upstream error")
                                cls, code = classify_error(
                                    None, err_msg, cfg.terminal_phrases, cfg.terminal_codes, err_code=str(ev.get("code") or "")
                                )
                                is_term = cls == ErrorClass.TERMINAL
                                err_code = code
                                break
                            elif et in ("done", "run_end") and ev.get("incomplete"):
                                incomplete = True
                                ev_code = str(ev.get("code") or "")
                                if ev_code == "stream_timeout_empty" or (not ev.get("emitted_delta") and not chunks):
                                    err_msg = (
                                        "Upstream stream ended with 0 output before first token "
                                        f"({ev.get('reason') or 'timeout'}). Split large batches into smaller steps."
                                    )
                                    err_code = "stream_timeout_empty"
                                else:
                                    err_msg = f"Stream ended incomplete ({ev.get('reason') or 'stream_incomplete'})."
                                    err_code = "stream_incomplete"
                                is_term = True
                                break
                    if site_renderer is not None and not err_msg and not abort_ev.is_set():
                        tail_c = site_renderer.finish()
                        if tail_c:
                            chunks.append(tail_c)
                            _safe_q_put(("delta", tail_c))
            except InfinallTerminalError as exc:
                err_msg = str(exc)
                err_code = exc.error_code
                is_term = True
            except RateLimitError as exc:
                err_msg = str(exc)
                err_code = "rate_limited"
            except PoolExhaustedError as exc:
                err_msg = str(exc)
                ps = exc.pool_summary or {}
                err_code = "pool_cooling_down" if (ps.get("cooldown", 0) > 0 and ps.get("active", 0) > 0) else "pool_exhausted"
            except InfinallError as exc:
                err_msg = str(exc)
                cls, code = classify_error(None, err_msg, cfg.terminal_phrases, cfg.terminal_codes)
                is_term = cls == ErrorClass.TERMINAL
                err_code = code if is_term else "upstream_error"
            except Exception as exc:
                err_msg = f"Bridge transport error: {exc}"
            finally:
                with stream_lock:
                    stream_state["active_streams"] = max(0, stream_state["active_streams"] - 1)
                if cfg.defaults["autoreg_enabled"] and acc.stats()["active"] < int(cfg.defaults["min_pool_size"]):
                    threading.Thread(target=_refill_pool_bg, daemon=True).start()
                _safe_q_put(
                    ("end", ("".join(chunks), err_msg, is_term, err_code, incomplete, used_acc, actual_conv_id, pre_tool_calls, pre_clean_text, "".join(reason_chunks))),
                )

        async def _maybe_repair_tool_output(
            cur_full_text: str,
            cur_clean_text: str,
            cur_tool_calls: List[dict],
            cur_trunc_cnt: int,
            cur_acc: str,
            cur_conv: str,
        ) -> Tuple[str, str, List[dict], int]:
            if is_compaction or not active_tools or cur_tool_calls:
                return cur_full_text, cur_clean_text, cur_tool_calls, cur_trunc_cnt
            has_broken = cur_trunc_cnt > 0 or detect_unparsed_tool_blocks(cur_full_text, cur_tool_calls, active_tools)
            if not has_broken:
                return cur_full_text, cur_clean_text, cur_tool_calls, cur_trunc_cnt

            if cur_trunc_cnt == 0:
                loc_clean, loc_tcs = repair_tool_json_locally(cur_full_text, active_tools)
                if loc_tcs:
                    tel.record_incident({
                        "kind": "tool_parse_repaired_local",
                        "req_id": req_id,
                        "model": model_id,
                        "recovered_tools": len(loc_tcs),
                    })
                    return cur_full_text, loc_clean, loc_tcs, 0

            declared_names = [
                str((t.get("function") if t.get("type") == "function" else t).get("name") or "").strip()
                for t in active_tools
                if isinstance(t, dict)
            ]
            names_pat = "|".join(re.escape(nm) for nm in declared_names if nm)
            matches_real_tool = bool(
                names_pat and re.search(rf'"name"\s*:\s*"(?:{names_pat})"', cur_full_text, re.I)
            )
            if matches_real_tool:
                def _run_repair_sync() -> str:
                    rep_hist = list(history_turns) + [
                        {"role": "user", "content": last_prompt, "pinned": False},
                        {"role": "assistant", "content": cur_full_text, "pinned": False},
                    ]
                    rep_msg = (
                        "Your previous ```tool_call JSON block failed JSON parsing and NO tool was executed. "
                        "Re-emit ONLY the exact corrected ```tool_call JSON block(s) with valid JSON escaping (\\n, \\\", \\\\) and NO surrounding prose."
                    )
                    kw_rep: Dict[str, Any] = {
                        "message": rep_msg,
                        "model": model_id,
                        "system_prompt": sys_prompt,
                        "history": rep_hist,
                        "conversation_id": cur_conv or handoff_plan.conversation_id,
                        "web_search": eff_ws,
                        "thinking": eff_th,
                        "effort": eff_effort,
                        "research_mode": eff_research,
                        "has_tools": True,
                    }
                    if handoff_plan.account_convs:
                        kw_rep["account_convs"] = handoff_plan.account_convs
                    if cur_acc:
                        kw_rep["account_email"] = cur_acc
                    parts_rep: List[str] = []
                    for ev in eng.chat_stream(**kw_rep):
                        if ev.get("type") == "text" and ev.get("text"):
                            parts_rep.append(str(ev["text"]))
                    return "".join(parts_rep)

                try:
                    try:
                        rep_txt = await asyncio.to_thread(_run_repair_sync)
                    except (RateLimitError, PoolExhaustedError) as rl_exc:
                        cap_s = max(0.0, float(cfg.retry.get("repair_429_wait_cap_sec", 15.0) or 0.0))
                        if stream:
                            cap_s = min(cap_s, 10.0)
                        hint_s = getattr(rl_exc, "retry_after_sec", None)
                        if hint_s is None and hasattr(rl_exc, "pool_summary") and isinstance(rl_exc.pool_summary, dict):
                            hint_s = rl_exc.pool_summary.get("next_ready_in_sec")
                        wait_s = min(cap_s, float(hint_s) if hint_s else cap_s)
                        if wait_s <= 0:
                            raise
                        await asyncio.sleep(wait_s)
                        rep_txt = await asyncio.to_thread(_run_repair_sync)
                    rep_clean, rep_tcs = parse_emulated_tools(rep_txt, active_tools)
                    rep_clean, rep_trunc = handle_truncated_tool_calls(rep_txt, rep_clean, rep_tcs, active_tools)
                    if rep_tcs:
                        tel.record_incident({
                            "kind": "tool_parse_repaired",
                            "req_id": req_id,
                            "model": model_id,
                            "recovered_tools": len(rep_tcs),
                        })
                        return rep_txt, rep_clean, rep_tcs, rep_trunc
                    tel.record_incident({
                        "kind": "tool_parse_repair_failed",
                        "req_id": req_id,
                        "model": model_id,
                        "message": "Repair pass yielded no valid tool_calls.",
                    })
                except Exception as exc:
                    tel.record_incident({
                        "kind": "tool_parse_repair_failed",
                        "req_id": req_id,
                        "model": model_id,
                        "message": str(exc),
                    })
                    LOG.warning(f"Tool JSON self-repair skipped: {exc}")

            notice = (
                "\n\n⚠️ [BRIDGE_TOOL_PARSE_ERROR]: Malformed ```tool_call JSON failed parsing, so NO tool/edit executed. "
                "Re-emit valid JSON ```tool_call block(s) now."
            )
            if "[BRIDGE_TOOL_PARSE_ERROR]" not in cur_clean_text and "Upstream truncated a tool_call" not in cur_clean_text:
                cur_clean_text = (cur_clean_text.rstrip() + notice).strip()
            return cur_full_text, cur_clean_text, cur_tool_calls, cur_trunc_cnt

        keepalive_sec = float(cfg.timeouts["sse_keepalive_sec"])
        turn_kind = "compaction" if is_compaction else ("bridge_sse" if stream else "bridge_sync")

        with stream_lock:
            if stream_state["draining"]:
                return _draining_503()
            stream_state["active_streams"] += 1

        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue()
        abort_ev = threading.Event()
        try:
            threading.Thread(target=_run_sync_stream, args=(q, loop, abort_ev), daemon=True).start()
        except BaseException:
            with stream_lock:
                stream_state["active_streams"] = max(0, stream_state["active_streams"] - 1)
            raise

        if stream:
            async def _sse_gen():
                yield ": connected\n\n"
                sanitizer = StreamSanitizer(enabled=bool(active_tools) and not (local_council_active or upstream_council_active))
                think_parser = ThinkingStreamParser(enabled=bool(eff_th) and not (local_council_active or upstream_council_active))
                sent_role = False
                streamed_chars = 0
                full_text = ""
                upstream_reasoning = ""
                err_msg = None
                is_term = False
                err_code = "empty_response"
                incomplete = False
                used_acc = ""
                actual_conv_id = handoff_plan.conversation_id
                pre_tool_calls: Optional[List[dict]] = None
                pre_clean_text: Optional[str] = None
                try:
                    while True:
                        try:
                            kind, val = await asyncio.wait_for(q.get(), timeout=keepalive_sec)
                        except asyncio.TimeoutError:
                            yield ": keepalive\n\n"
                            continue
                        if kind == "ping":
                            yield ": council-keepalive\n\n"
                        elif kind == "reason":
                            if val:
                                if not sent_role:
                                    yield _sse_data(req_id, created, raw_model, {"role": "assistant", "content": ""})
                                    sent_role = True
                                yield _sse_data(req_id, created, raw_model, {"reasoning_content": val})
                        elif kind == "delta":
                            for pkind, ptxt in think_parser.feed(val):
                                if pkind == "reason":
                                    if ptxt:
                                        if not sent_role:
                                            yield _sse_data(req_id, created, raw_model, {"role": "assistant", "content": ""})
                                            sent_role = True
                                        yield _sse_data(req_id, created, raw_model, {"reasoning_content": ptxt})
                                else:
                                    clean_part = sanitizer.feed(ptxt)
                                    if clean_part:
                                        if not sent_role:
                                            yield _sse_data(req_id, created, raw_model, {"role": "assistant", "content": ""})
                                            sent_role = True
                                        streamed_chars += len(clean_part)
                                        yield _sse_data(req_id, created, raw_model, {"content": clean_part})
                        elif kind == "end":
                            full_text, err_msg, is_term, err_code, incomplete, used_acc, actual_conv_id, pre_tool_calls, pre_clean_text, upstream_reasoning = val
                            break

                    allow_pblock_sse = not (
                        (conv_msgs and str(conv_msgs[-1].get("role") or "").lower() == "tool")
                        or handoff_plan.reason == "compaction_rollover"
                    )
                    if err_msg:
                        payload = _record_and_format_error(
                            req_id=req_id, model_id=model_id, kind=turn_kind,
                            err_msg=err_msg, err_code=err_code, is_term=is_term,
                            incomplete=incomplete, used_acc=used_acc, partial_chars=len(full_text), t0=t0,
                            root_sig=root_sig, shield_key=shield_key, last_user_text=last_user_text,
                            cooldown_sec=(min(10.0, sh_cd) if err_code == "empty_response" and not allow_pblock_sse else sh_cd),
                            incomplete_cooldown_sec=sh_inc_cd, is_compaction=is_compaction, handoff_plan=handoff_plan,
                            conv_len=len(conv_msgs), declared_tools=len(active_tools or []), allow_prompt_block=allow_pblock_sse,
                        )
                        yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                        yield "data: [DONE]\n\n"
                        return

                    broken_stub_only = (
                        streamed_chars == 0
                        and not pre_tool_calls
                        and not sanitizer.suppressed_text.strip()
                        and bool(re.fullmatch(r"<\s*/?\s*[a-zA-Z_]{0,15}", (full_text or "").strip()))
                    )
                    if not broken_stub_only:
                        for pkind, ptxt in think_parser.flush():
                            if pkind == "reason":
                                if ptxt:
                                    if not sent_role:
                                        yield _sse_data(req_id, created, raw_model, {"role": "assistant", "content": ""})
                                        sent_role = True
                                    yield _sse_data(req_id, created, raw_model, {"reasoning_content": ptxt})
                            else:
                                clean_part = sanitizer.feed(ptxt)
                                if clean_part:
                                    if not sent_role:
                                        yield _sse_data(req_id, created, raw_model, {"role": "assistant", "content": ""})
                                        sent_role = True
                                    streamed_chars += len(clean_part)
                                    yield _sse_data(req_id, created, raw_model, {"content": clean_part})

                        tail = sanitizer.flush()
                        if tail:
                            if not sent_role:
                                yield _sse_data(req_id, created, raw_model, {"role": "assistant", "content": ""})
                                sent_role = True
                            streamed_chars += len(tail)
                            yield _sse_data(req_id, created, raw_model, {"content": tail})

                    if pre_tool_calls is not None:
                        tool_calls = pre_tool_calls
                        clean_text = pre_clean_text if pre_clean_text is not None else full_text
                        trunc_cnt = 0
                    elif broken_stub_only:
                        clean_text, tool_calls, trunc_cnt = "", [], 0
                    else:
                        _, parse_source_text = split_thinking_and_text(full_text) if eff_th else ("", full_text)
                        clean_text, tool_calls = (parse_source_text, []) if is_compaction else parse_emulated_tools(parse_source_text, active_tools)
                        trunc_cnt = 0
                        if not is_compaction:
                            clean_text, trunc_cnt = handle_truncated_tool_calls(parse_source_text, clean_text, tool_calls, active_tools)

                        if streamed_chars == 0 and not tool_calls and active_tools and not is_compaction:
                            parse_source_text, clean_text, tool_calls, trunc_cnt = await _maybe_repair_tool_output(
                                parse_source_text, clean_text, tool_calls, trunc_cnt, used_acc, actual_conv_id
                            )
                        elif streamed_chars > 0 and not tool_calls and active_tools and not is_compaction:
                            if detect_unparsed_tool_blocks(parse_source_text, tool_calls, active_tools) or trunc_cnt > 0:
                                err_note = (
                                    "\n\n⚠️ [BRIDGE_TOOL_PARSE_ERROR]: Malformed ```tool_call JSON failed parsing, so NO tool/edit executed. "
                                    "Re-emit valid JSON ```tool_call block(s) now."
                                )
                                yield _sse_data(req_id, created, raw_model, {"content": err_note})
                                streamed_chars += len(err_note)

                    if not tool_calls and sanitizer.suppressed_text.strip():
                        unsent = sanitizer.suppressed_text
                        if not sent_role:
                            yield _sse_data(req_id, created, raw_model, {"role": "assistant", "content": ""})
                            sent_role = True
                        if "[BRIDGE_TOOL_PARSE_ERROR]" in clean_text and "[BRIDGE_TOOL_PARSE_ERROR]" not in unsent:
                            unsent = f"{unsent}\n\n⚠️ [BRIDGE_TOOL_PARSE_ERROR]: Malformed ```tool_call JSON failed parsing, so NO tool/edit executed."
                        streamed_chars += len(unsent)
                        yield _sse_data(req_id, created, raw_model, {"content": unsent})

                    if streamed_chars == 0 and not clean_text.strip() and not tool_calls:
                        payload = _record_and_format_error(
                            req_id=req_id, model_id=model_id, kind=turn_kind,
                            err_msg=cfg.default_empty_message, err_code="empty_response",
                            is_term=True, incomplete=False, used_acc=used_acc, partial_chars=0, t0=t0,
                            root_sig=root_sig, shield_key=shield_key, last_user_text=last_user_text,
                            cooldown_sec=(min(10.0, sh_cd) if not allow_pblock_sse else sh_cd),
                            is_compaction=is_compaction, handoff_plan=handoff_plan, conv_len=len(conv_msgs),
                            declared_tools=len(active_tools or []), allow_prompt_block=allow_pblock_sse,
                        )
                        yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                        yield "data: [DONE]\n\n"
                        return

                    if not sent_role:
                        yield _sse_data(req_id, created, raw_model, {"role": "assistant", "content": ""})

                    _record_success_turn(
                        req_id=req_id,
                        root_sig=root_sig,
                        model_id=model_id,
                        turn_kind=turn_kind,
                        used_acc=used_acc,
                        actual_conv_id=actual_conv_id,
                        t0=t0,
                        tool_calls=tool_calls,
                        clean_text=clean_text,
                        handoff_plan=handoff_plan,
                        comp_meta=comp_meta,
                        conv_len=len(conv_msgs),
                        dropped_orphans=dropped_orphans,
                        declared_tools=len(active_tools or []),
                    )

                    usage = _compute_usage(sys_prompt, last_prompt, history_turns, full_text)
                    if tool_calls:
                        indexed = [{**tc, "index": idx} for idx, tc in enumerate(tool_calls)]
                        yield _sse_data(req_id, created, raw_model, {"tool_calls": indexed})
                        yield _sse_data(req_id, created, raw_model, {}, finish_reason="tool_calls", usage=usage)
                    else:
                        yield _sse_data(req_id, created, raw_model, {}, finish_reason="stop", usage=usage)

                    yield "data: [DONE]\n\n"
                except asyncio.CancelledError:
                    abort_ev.set()
                    raise

            gen = _sse_gen()

            async def _close_gen():
                try:
                    await gen.aclose()
                except Exception:
                    pass

            keepalive_hdr = max(30, int(float(cfg.timeouts.get("http_keep_alive_sec", 300))))
            return StreamingResponse(
                gen,
                media_type="text/event-stream; charset=utf-8",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                    "Keep-Alive": f"timeout={keepalive_hdr}",
                },
                background=BackgroundTask(_close_gen),
            )

        full_text = ""
        upstream_reasoning_sync = ""
        err_msg = None
        is_term = False
        err_code = "upstream_error"
        incomplete = False
        used_acc = ""
        actual_conv_id = handoff_plan.conversation_id
        pre_tool_calls_sync: Optional[List[dict]] = None
        pre_clean_text_sync: Optional[str] = None
        while True:
            kind, val = await q.get()
            if kind == "end":
                full_text, err_msg, is_term, err_code, incomplete, used_acc, actual_conv_id, pre_tool_calls_sync, pre_clean_text_sync, upstream_reasoning_sync = val
                break

        allow_pblock_sync = not (
            (conv_msgs and str(conv_msgs[-1].get("role") or "").lower() == "tool")
            or handoff_plan.reason == "compaction_rollover"
        )
        if err_msg:
            payload = _record_and_format_error(
                req_id=req_id, model_id=model_id, kind=turn_kind,
                err_msg=err_msg, err_code=err_code, is_term=is_term,
                incomplete=incomplete, used_acc=used_acc, partial_chars=len(full_text), t0=t0,
                root_sig=root_sig, shield_key=shield_key, last_user_text=last_user_text,
                cooldown_sec=(min(10.0, sh_cd) if err_code == "empty_response" and not allow_pblock_sync else sh_cd),
                incomplete_cooldown_sec=sh_inc_cd, is_compaction=is_compaction, handoff_plan=handoff_plan,
                conv_len=len(conv_msgs), declared_tools=len(active_tools or []), allow_prompt_block=allow_pblock_sync,
            )
            return JSONResponse(status_code=400 if is_term else 503, content=payload)

        tag_reason_sync = ""
        if pre_tool_calls_sync is not None:
            tool_calls = pre_tool_calls_sync
            clean_text = pre_clean_text_sync if pre_clean_text_sync is not None else full_text
            trunc_cnt = 0
        else:
            if eff_th:
                tag_reason_sync, parse_source_sync = split_thinking_and_text(full_text)
            else:
                parse_source_sync = full_text
            clean_text, tool_calls = (parse_source_sync, []) if is_compaction else parse_emulated_tools(parse_source_sync, active_tools)
            trunc_cnt = 0
            if not is_compaction:
                clean_text, trunc_cnt = handle_truncated_tool_calls(parse_source_sync, clean_text, tool_calls, active_tools)
            parse_source_sync, clean_text, tool_calls, trunc_cnt = await _maybe_repair_tool_output(
                parse_source_sync, clean_text, tool_calls, trunc_cnt, used_acc, actual_conv_id
            )
        combined_reason_sync = "\n".join(x for x in (upstream_reasoning_sync.strip(), tag_reason_sync.strip()) if x).strip()
        if not clean_text.strip() and not tool_calls:
            payload = _record_and_format_error(
                req_id=req_id, model_id=model_id, kind=turn_kind,
                err_msg=cfg.default_empty_message, err_code="empty_response",
                is_term=True, incomplete=False, used_acc=used_acc, partial_chars=0, t0=t0,
                root_sig=root_sig, shield_key=shield_key, last_user_text=last_user_text,
                cooldown_sec=(min(10.0, sh_cd) if not allow_pblock_sync else sh_cd),
                is_compaction=is_compaction, handoff_plan=handoff_plan, conv_len=len(conv_msgs),
                declared_tools=len(active_tools or []), allow_prompt_block=allow_pblock_sync,
            )
            return JSONResponse(status_code=400, content=payload)

        usage = _compute_usage(sys_prompt, last_prompt, history_turns, full_text)
        _record_success_turn(
            req_id=req_id,
            root_sig=root_sig,
            model_id=model_id,
            turn_kind=turn_kind,
            used_acc=used_acc,
            actual_conv_id=actual_conv_id,
            t0=t0,
            tool_calls=tool_calls,
            clean_text=clean_text,
            handoff_plan=handoff_plan,
            comp_meta=comp_meta,
            conv_len=len(conv_msgs),
            dropped_orphans=dropped_orphans,
            declared_tools=len(active_tools or []),
        )

        msg_payload: Dict[str, Any] = {"role": "assistant", "content": clean_text}
        if combined_reason_sync:
            msg_payload["reasoning_content"] = combined_reason_sync
        if tool_calls:
            msg_payload["tool_calls"] = tool_calls
            return JSONResponse({
                "id": req_id,
                "object": "chat.completion",
                "created": created,
                "model": raw_model,
                "choices": [{"index": 0, "message": msg_payload, "finish_reason": "tool_calls"}],
                "usage": usage,
            })
        return JSONResponse({
            "id": req_id,
            "object": "chat.completion",
            "created": created,
            "model": raw_model,
            "choices": [{"index": 0, "message": msg_payload, "finish_reason": "stop"}],
            "usage": usage,
        })

    return sub_app


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    def _bg_startup_sync():
        try:
            res = ENGINE.sync_models_catalog(force=False)
            if res.get("added_bridge") or res.get("added_opencode"):
                LOG.info(f"Startup dynamic model sync applied: {res}")
        except Exception as exc:
            LOG.warning(f"Startup model sync skipped: {exc}")
        try:
            iso_res = ENGINE.sync_pool_isolation(force=False)
            LOG.info(f"Startup account isolation sync: {iso_res}")
        except Exception as exc:
            LOG.warning(f"Startup isolation sync skipped: {exc}")

    threading.Thread(target=_bg_startup_sync, daemon=True).start()
    prewarm_stop = threading.Event()

    def _prewarm_loop() -> None:
        cfg_init = CFG_MGR.get()
        pw_init = cfg_init.pool_prewarm
        startup_delay = max(0.0, float(pw_init.get("startup_delay_sec", 20.0) or 0.0))
        if prewarm_stop.wait(startup_delay):
            return
        last_reg_mono = 0.0
        while not prewarm_stop.is_set():
            cfg_now = CFG_MGR.get()
            pw_now = cfg_now.pool_prewarm
            interval = max(1.0, float(pw_now.get("prewarm_interval_sec", 45.0) or 45.0))
            try:
                if bool(pw_now.get("enabled", False)):
                    ACCOUNT_STORE.prewarm_once()
                    spacing = max(0.0, float(pw_now.get("registration_spacing_sec", cfg_now.retry.get("batch_signup_delay_sec", 25.0)) or 0.0))
                    if (
                        bool(cfg_now.defaults.get("autoreg_enabled", False))
                        and (last_reg_mono <= 0.0 or (time.monotonic() - last_reg_mono) >= spacing)
                    ):
                        target_pool = max(int(cfg_now.defaults["min_pool_size"]), int(pw_now.get("target_pool_size", 0) or 0))
                        if ACCOUNT_STORE.stats()["active"] < target_pool:
                            from infinall_chat import InfinallClient
                            from infinall_create import register_one_account

                            last_reg_mono = time.monotonic()
                            register_one_account(InfinallClient(cfg_mgr=CFG_MGR, telemetry=TELEMETRY_STORE), provider="auto", referral_code="auto")
            except Exception as exc:
                LOG.warning(f"Pool prewarm cycle error: {exc}")
            if prewarm_stop.wait(interval):
                break

    prewarm_thread = threading.Thread(target=_prewarm_loop, daemon=True)
    prewarm_thread.start()
    yield
    prewarm_stop.set()
    prewarm_thread.join(timeout=2.0)
    try:
        if PID_PATH.exists():
            lines = PID_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
            if lines and lines[0].strip() == str(os.getpid()):
                PID_PATH.unlink(missing_ok=True)
    except Exception:
        pass


_SERVER_HANDLE: Dict[str, Any] = {}
app = create_app(CFG_MGR, ACCOUNT_STORE, TELEMETRY_STORE, ENGINE, lifespan=_lifespan, server_ref=_SERVER_HANDLE)


def build_uvicorn_config(app_obj: FastAPI, cfg: Any) -> uvicorn.Config:
    """Build Uvicorn configuration driven solely by SSOT timeouts."""
    return uvicorn.Config(
        app_obj,
        host=str(cfg.server["host"]),
        port=int(cfg.server["port"]),
        log_config=None,
        timeout_keep_alive=max(30, int(float(cfg.timeouts.get("http_keep_alive_sec", 300)))),
        timeout_graceful_shutdown=max(20, int(float(cfg.timeouts.get("graceful_shutdown_sec", 180)))),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Infinall AI OpenCode Bridge Server")
    parser.add_argument("--replace", action="store_true", help="Gracefully drain then replace any running bridge PID")
    args = parser.parse_args()

    boot_cfg = CFG_MGR.get()
    host = str(boot_cfg.server["host"])
    port = int(boot_cfg.server["port"])
    try:
        _acquire_pid_guard(PID_PATH, replace=args.replace, host=host, port=port)
    except RuntimeError as exc:
        LOG.error(str(exc))
        sys.stderr.write(str(exc) + "\n")
        raise SystemExit(1)

    LOG.info(f"Starting Infinall AI OpenCode Bridge v2 on http://{host}:{port}")
    u_cfg = build_uvicorn_config(app, boot_cfg)
    server = uvicorn.Server(u_cfg)
    _SERVER_HANDLE["server"] = server
    server.run()
