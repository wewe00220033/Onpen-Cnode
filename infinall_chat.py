#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Infinall AI (app.infinall.ai) — 100% Pure HTTP Client & CLI Entrypoint
Thin compatibility facade backed by modular `infinall_runtime/`.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

if sys.platform == "win32":
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from infinall_runtime import (  # noqa: E402
    AccountStore,
    AuthExpiredError,
    ChatEngine,
    ConfigManager,
    DEFAULT_CONFIG_PATH,
    InfinallError,
    InfinallTerminalError,
    RateLimitError,
    TelemetryStore,
    WafOrCaptchaBlockError,
    atomic_write_json,
    build_auto_diagnosis,
    check_waf_or_captcha,
    decode_jwt_payload,
    format_cairo_epoch,
    load_json_safe,
    make_app_headers as _runtime_headers,
    mask_email,
    mask_token,
    new_session as _runtime_session,
    now_cairo_str,
    resolve_council_params,
    resolve_model as _runtime_resolve_model,
)
from infinall_runtime.prompting import build_system_prompt, wrap_history_with_system  # noqa: E402

_DEFAULT_CFG_MGR = ConfigManager(DEFAULT_CONFIG_PATH)
_BOOT_CFG = _DEFAULT_CFG_MGR.get()

ACCOUNTS_FILE = _BOOT_CFG.resolve_path("accounts_file")
MODELS_CACHE_FILE = _BOOT_CFG.resolve_path("models_cache_file")
COOLDOWNS_FILE = _BOOT_CFG.resolve_path("cooldowns_file")
CHAT_HISTORY_FILE = _BOOT_CFG.resolve_path("chat_history_file")
TEMPMAIL_DIR = _BOOT_CFG.resolve_path("tempmail_dir")

APP_BASE = str(_BOOT_CFG.endpoints["app_base"]).rstrip("/")
API_BASE = str(_BOOT_CFG.endpoints["api_base"]).rstrip("/")

DEFAULT_CHAT_MODEL = str(_BOOT_CFG.defaults["model"])
DEFAULT_THINKING = bool(_BOOT_CFG.defaults["thinking"])
DEFAULT_EFFORT = str(_BOOT_CFG.defaults["effort"])
DEFAULT_WEB_SEARCH = bool(_BOOT_CFG.defaults["web_search"])
DEFAULT_TIMEOUT = float(_BOOT_CFG.timeouts["default_sec"])
STREAM_TIMEOUT = float(_BOOT_CFG.timeouts["stream_sec"])

CHAT_MODELS: Dict[str, Dict[str, Any]] = {
    k: {**v, "aliases": tuple(v.get("aliases") or ())} for k, v in _BOOT_CFG.models.items()
}
IMAGE_MODELS = _BOOT_CFG.image_models
COUNCIL_DEFAULTS = dict(_BOOT_CFG.council_presets.get("council") or {})
COUNCIL_DEEP_PRESET = dict(_BOOT_CFG.council_presets.get("council-deep") or {})


def resolve_model(model_name: Optional[str]) -> str:
    return _runtime_resolve_model(_DEFAULT_CFG_MGR.get(check_reload=True), model_name)


def make_app_headers(
    token: Optional[str] = None,
    device_id: Optional[str] = None,
    referer: Optional[str] = None,
    accept: str = "*/*",
    content_type: Optional[str] = None,
) -> Dict[str, str]:
    return _runtime_headers(
        _DEFAULT_CFG_MGR.get(),
        token=token,
        device_id=device_id,
        referer=referer,
        accept=accept,
        content_type=content_type,
    )


def new_session():
    return _runtime_session(_DEFAULT_CFG_MGR.get())


class InfinallClient:
    """Thread/process-safe Pure-HTTP client delegating to modular AccountStore + ChatEngine."""

    def __init__(
        self,
        accounts_file: Optional[Path] = None,
        cooldowns_file: Optional[Path] = None,
        cfg_mgr: Optional[ConfigManager] = None,
        telemetry: Optional[TelemetryStore] = None,
    ) -> None:
        self.cfg_mgr = cfg_mgr or _DEFAULT_CFG_MGR
        cfg = self.cfg_mgr.get()
        self.accounts_file = Path(accounts_file) if accounts_file else cfg.resolve_path("accounts_file")
        self.cooldowns_file = Path(cooldowns_file) if cooldowns_file else cfg.resolve_path("cooldowns_file")
        self.telemetry = telemetry if telemetry is not None else TelemetryStore(self.cfg_mgr)
        self.store = AccountStore(
            self.cfg_mgr,
            accounts_file=self.accounts_file,
            cooldowns_file=self.cooldowns_file,
            telemetry=self.telemetry,
        )
        self.engine = ChatEngine(self.cfg_mgr, self.store, telemetry=self.telemetry)

    def load_accounts(self) -> List[Dict[str, Any]]:
        return self.store.load_accounts()

    def save_accounts(self, accounts: List[Dict[str, Any]]) -> None:
        self.store.mutate(lambda existing: existing.__setitem__(slice(None), accounts))

    def upsert_account(self, record: Dict[str, Any]) -> None:
        self.store.upsert_account(record)

    def clear_expired_cooldowns(self) -> Dict[str, float]:
        return self.store.clear_expired_cooldowns()

    def set_cooldown(self, email: str, seconds: Optional[int] = None) -> int:
        return self.store.set_cooldown(email, seconds=seconds)

    def mark_account_status(self, email: str, active: bool, status: str) -> None:
        self.store.mark_account_status(email, active, status)

    def refresh_account_token(self, email: str) -> Dict[str, Any]:
        acc, _ = self.store.refresh_account_token(email)
        return acc

    def ensure_valid_token(self, acc: Dict[str, Any], force_refresh: bool = False) -> Dict[str, Any]:
        return self.store.ensure_valid_token(acc, force_refresh=force_refresh)

    def select_account(self, preferred_email: Optional[str] = None) -> Dict[str, Any]:
        return self.store.select_account(preferred_email=preferred_email)

    def get_user_me(self, token: str) -> Dict[str, Any]:
        return self.engine.get_user_me(token)

    def get_credits_balance(self, token: str) -> Dict[str, Any]:
        return self.engine.get_credits_balance(token)

    def get_referral(self, token: str) -> Dict[str, Any]:
        return self.engine.get_referral(token)

    def get_memory_state(self, token: str) -> Dict[str, Any]:
        return self.engine.get_memory_state(token)

    def set_timezone(self, token: str, tz_name: Optional[str] = None) -> Dict[str, Any]:
        return self.engine.set_timezone(token, tz_name=tz_name)

    def get_chat_models(self, token: str) -> Dict[str, Any]:
        return self.engine.get_chat_models(token)

    def get_create_models(self, token: str) -> Dict[str, Any]:
        return self.engine.get_create_models(token)

    def chat_stream(self, message: str, **kwargs: Any) -> Iterator[Dict[str, Any]]:
        return self.engine.chat_stream(message=message, **kwargs)

    def chat(self, message: str, **kwargs: Any) -> Dict[str, Any]:
        return self.engine.chat(message=message, **kwargs)


def _print_models(client: InfinallClient) -> None:
    cfg = client.cfg_mgr.get()
    print("== Infinall AI Chat Models (SSOT Catalog) ==")
    for mid, meta in cfg.models.items():
        print(f"  - {mid:<20} | {meta['name']:<38} | {meta['provider']:<10} | window={meta['window']:,}")
    print("\n== Image Models (from /create/models) ==")
    for im in cfg.image_models:
        print(f"  - {im}")
    try:
        acc = client.select_account()
        live = client.get_chat_models(acc["access_token"])
        print(f"\nLive API check ({mask_email(acc['email'])}): {len(live.get('models', []))} chat models, plan={live.get('access', {}).get('plan')}")
    except Exception as exc:
        print(f"\n(Offline catalog shown; live check skipped: {exc})")


def _print_quota(client: InfinallClient) -> None:
    accounts = client.load_accounts()
    if not accounts:
        print("No accounts found. Run: python infinall_create.py")
        return
    print(f"== Accounts Pool ({len(accounts)}) ==")
    for acc in accounts:
        em = str(acc.get("email") or "?")
        status = str(acc.get("status") or ("active" if acc.get("active", True) else "inactive"))
        try:
            fresh = client.ensure_valid_token(acc)
            bal = client.get_credits_balance(fresh["access_token"])
            ref = client.get_referral(fresh["access_token"])
            mem = client.get_memory_state(fresh["access_token"])
            print(
                f"  - {em} | status=active | credits={bal.get('total')} "
                f"(free={bal.get('free_credits')}, pro={bal.get('pro_credits')}) "
                f"| ref={ref.get('code')} (rewarded={ref.get('rewarded_count')}) "
                f"| memory_enabled={mem.get('enabled')} | exp={fresh.get('expires_at_cairo')}"
            )
        except Exception as exc:
            print(f"  - {em} | status={status} | error={exc}")


def _print_diagnostics(client: InfinallClient, as_json: bool = False) -> None:
    import urllib.request

    cfg = client.cfg_mgr.get()
    host = str(cfg.server.get("host") or "127.0.0.1")
    port = int(cfg.server.get("port") or 8024)
    diag_payload: Optional[Dict[str, Any]] = None
    source = "offline_store"
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/v1/diagnostics", timeout=1.5) as resp:
            if resp.status == 200:
                diag_payload = json.loads(resp.read().decode("utf-8", errors="replace"))
                source = f"live_bridge:{port}"
    except Exception:
        diag_payload = None

    if not isinstance(diag_payload, dict):
        pool_diag = client.store.pool_diagnostics()
        t_sum = client.telemetry.summary(15)
        diag_payload = {
            "status": "degraded" if pool_diag["active"] == 0 else "ok",
            "service": "infinall-opencode-bridge",
            "port": port,
            "pool": {k: pool_diag[k] for k in ("total", "active", "ready", "cooldown", "revoked", "next_ready_in_sec", "total_credits")},
            "pool_accounts": pool_diag["accounts"],
            "rate_limits": t_sum.get("rate_limits", {}),
            "server_context_limits": t_sum.get("server_context_limits", {}),
            "telemetry": {
                "requests_total": t_sum["requests_total"],
                "requests_ok": t_sum["requests_ok"],
                "requests_failed": t_sum["requests_failed"],
                "events_429_recovered": t_sum.get("events_429_recovered", 0),
                "chat_429_recovered": t_sum.get("chat_429_recovered", 0),
                "refresh_429_hits": t_sum.get("refresh_429_hits", 0),
                "last_error": t_sum.get("last_error"),
                "last_error_stale": t_sum.get("last_error_stale", False),
            },
            "auto_diagnosis": build_auto_diagnosis(pool_diag=pool_diag, telemetry_summary=t_sum),
        }

    diag_payload["source"] = source
    if as_json:
        print(json.dumps(diag_payload, ensure_ascii=False, indent=2))
        return

    ad = diag_payload.get("auto_diagnosis") or {}
    pool = diag_payload.get("pool") or {}
    tel = diag_payload.get("telemetry") or {}
    print(f"== Infinall Auto-Diagnostics ({source}) ==")
    print(f"  State      : {ad.get('state')} [{ad.get('severity')}] | Action: {ad.get('recommended_action')}")
    print(f"  Summary AR : {ad.get('headline_ar')}")
    print(f"  Summary EN : {ad.get('headline_en')}")
    print(
        f"  Pool       : total={pool.get('total')} active={pool.get('active')} "
        f"ready={pool.get('ready')} cooldown={pool.get('cooldown')} revoked={pool.get('revoked')} "
        f"next_ready={pool.get('next_ready_in_sec')} credits={pool.get('total_credits')}"
    )
    print(
        f"  429 Recover: events_recovered={tel.get('events_429_recovered', 0)} "
        f"chat_recovered={tel.get('chat_429_recovered', 0)} refresh_429_hits={tel.get('refresh_429_hits', 0)}"
    )
    for row in diag_payload.get("pool_accounts") or []:
        cd_txt = f"cooldown={row['cooldown_remaining_sec']}s" if row.get("cooldown_remaining_sec") else "ready"
        exp_txt = f"{row['token_expires_in_sec']}s" if row.get("token_expires_in_sec") is not None else "?"
        print(f"    * {row.get('email')} | status={row.get('status')} | {cd_txt} | jwt_exp_in={exp_txt}")
    s_ctx = diag_payload.get("server_context_limits") or {}
    if s_ctx:
        print("  Live Server Context Budgets:")
        for mid, cv in s_ctx.items():
            print(f"    * {mid}: window={cv.get('window')} lean_budget={cv.get('lean_budget')} budget={cv.get('budget')} last_used={cv.get('last_used')}")


def _render_stream(
    events: Iterator[Dict[str, Any]],
    show_thinking: bool,
    doc_ids: Optional[List[str]] = None,
) -> Tuple[str, Optional[str]]:
    """Unified SSE terminal renderer shared between _run_repl and one-shot CLI (zero duplication)."""
    chunks: List[str] = []
    in_think = False
    err_msg: Optional[str] = None
    try:
        for ev in events:
            et = ev.get("type")
            if et == "thinking" and show_thinking:
                if not in_think:
                    print("[thinking] ", end="", flush=True)
                    in_think = True
                print(ev.get("text", ""), end="", flush=True)
            elif et == "text":
                if in_think:
                    print("\n[reply] ", end="", flush=True)
                    in_think = False
                txt = str(ev.get("text", ""))
                chunks.append(txt)
                print(txt, end="", flush=True)
            elif et == "documents" and doc_ids is not None:
                for d in ev.get("documents") or []:
                    if isinstance(d, dict) and d.get("id") and d["id"] not in doc_ids:
                        doc_ids.append(str(d["id"]))
            elif et == "error":
                err_msg = str(ev.get("message") or "Upstream error")
                print(f"\n[ERROR] {err_msg}", file=sys.stderr)
    except InfinallTerminalError as exc:
        err_msg = str(exc)
        print(f"\n[TERMINAL:{exc.error_code}] {err_msg}", file=sys.stderr)
    print()
    return "".join(chunks), err_msg


def _effective_cli_system(cfg: Any, raw_sys: Optional[str]) -> Optional[str]:
    pi = cfg.prompt_isolation if hasattr(cfg, "prompt_isolation") else {}
    if not pi.get("enabled", True):
        return raw_sys
    return build_system_prompt(
        raw_sys or "",
        None,
        None,
        list(cfg.defaults.get("strip_system_tags") or []),
        prompt_isolation=pi,
    )


def _run_repl(client: InfinallClient, args: argparse.Namespace) -> int:
    cfg = client.cfg_mgr.get()
    hist_path = cfg.resolve_path("chat_history_file")
    history_store = load_json_safe(hist_path, {})
    if not isinstance(history_store, dict):
        history_store = {}

    if args.resume and "last" in history_store:
        sess_data = history_store["last"]
        conv_id = sess_data.get("conversation_id") or f"conversation-{uuid.uuid4()}"
        history = sess_data.get("messages") or []
        doc_ids = sess_data.get("doc_ids") or []
        print(f"Resumed session {conv_id} ({len(history)//2} turns)")
    else:
        conv_id = f"conversation-{uuid.uuid4()}"
        history = []
        doc_ids = []
        print(f"Started Infinall Pure-HTTP Chat | model={_runtime_resolve_model(cfg, args.model)} | /exit to quit")

    attach_once: List[Path] = [Path(f) for f in (args.file or [])]
    while True:
        try:
            prompt = input("\nأنت > ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not prompt:
            continue
        if prompt.lower() in ("/exit", "exit", "quit", "/quit"):
            break

        user_seq = len(history)
        eff_sys = _effective_cli_system(cfg, args.system) if user_seq == 0 else None
        print("Assistant > ", end="", flush=True)
        reply_text, _ = _render_stream(
            client.chat_stream(
                message=prompt,
                model=args.model,
                system_prompt=eff_sys,
                history=history,
                conversation_id=conv_id,
                doc_ids=doc_ids,
                user_seq=user_seq,
                web_search=args.web_search,
                thinking=args.thinking,
                effort=args.effort,
                research_mode="standard" if args.research else None,
                files=attach_once,
                account_email=args.account,
            ),
            show_thinking=args.show_thinking,
            doc_ids=doc_ids,
        )
        attach_once = []
        if user_seq == 0 and eff_sys:
            ack_txt = str((cfg.prompt_isolation or {}).get("assistant_ack_chat") or "").strip() or None
            history = wrap_history_with_system(history, eff_sys, assistant_ack=ack_txt)
        history.append({"role": "user", "content": prompt, "pinned": False})
        history.append({"role": "assistant", "content": reply_text, "pinned": False})
        history_store["last"] = {
            "conversation_id": conv_id,
            "model": _runtime_resolve_model(cfg, args.model),
            "doc_ids": doc_ids,
            "messages": history,
            "updated_at": now_cairo_str(cfg.tz),
        }
        atomic_write_json(hist_path, history_store)
    return 0


def build_parser() -> argparse.ArgumentParser:
    cfg = _DEFAULT_CFG_MGR.get()
    def_model = str(cfg.defaults["model"])
    def_ws = bool(cfg.defaults["web_search"])
    def_th = bool(cfg.defaults["thinking"])
    def_eff = str(cfg.defaults["effort"])

    p = argparse.ArgumentParser(description="Infinall AI 100% Pure-HTTP Client & CLI")
    p.add_argument("prompt", nargs="?", help="One-shot prompt (omit for interactive chat)")
    p.add_argument("-m", "--model", default=def_model, help=f"Model ID or alias (default: {def_model})")
    p.add_argument("-s", "--system", default=None, help="System instructions (wrapped safely for Infinall)")
    p.add_argument("-f", "--file", action="append", default=[], help="Attach file(s) via multipart")
    p.add_argument("--web-search", dest="web_search", action="store_true", default=def_ws, help="Enable web search")
    p.add_argument("--no-web-search", dest="web_search", action="store_false", help="Disable web search")
    p.add_argument("--thinking", dest="thinking", action="store_true", default=def_th, help="Enable thinking mode")
    p.add_argument("--no-thinking", dest="thinking", action="store_false", help="Disable thinking mode")
    p.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"], default=def_eff, help=f"Thinking effort (default: {def_eff})")
    p.add_argument("--research", action="store_true", help="Request deep research mode (blocked if allow_research_mode=false)")
    p.add_argument("--council-models", default=None, help="Comma-separated 3 models for --model council")
    p.add_argument("--chairman", default=None, help="Chairman model for --model council")
    p.add_argument("--account", default=None, help="Use a specific account email")
    p.add_argument("--resume", action="store_true", help="Resume last interactive session")
    p.add_argument("--show-thinking", action="store_true", help="Print thinking tokens while streaming")
    p.add_argument("--no-stream", action="store_true", help="Wait for complete reply before printing")
    p.add_argument("--json", action="store_true", help="Output JSON result (for one-shot mode)")
    p.add_argument("--models", action="store_true", help="List available models")
    p.add_argument("--quota", action="store_true", help="Check live balance, memory state, and token status")
    p.add_argument("--diagnostics", "--diagnose", dest="diagnostics", action="store_true", help="Run live automatic pool & rate-limit diagnostics")
    return p


def main() -> int:
    args = build_parser().parse_args()
    client = InfinallClient()

    if args.models:
        _print_models(client)
        return 0
    if args.quota:
        _print_quota(client)
        return 0
    if args.diagnostics:
        _print_diagnostics(client, as_json=bool(args.json))
        return 0
    if not args.prompt:
        return _run_repl(client, args)

    council_list = [x.strip() for x in args.council_models.split(",") if x.strip()] if args.council_models else None
    files = [Path(f) for f in args.file]

    eff_cli_sys = _effective_cli_system(client.cfg_mgr.get(), args.system)
    if args.no_stream or args.json:
        res = client.chat(
            message=args.prompt,
            model=args.model,
            system_prompt=eff_cli_sys,
            web_search=args.web_search,
            thinking=args.thinking,
            effort=args.effort,
            research_mode="standard" if args.research else None,
            council_models=council_list,
            chairman=args.chairman,
            files=files,
            account_email=args.account,
        )
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(res["text"])
        return 0

    _, err_msg = _render_stream(
        client.chat_stream(
            message=args.prompt,
            model=args.model,
            system_prompt=eff_cli_sys,
            web_search=args.web_search,
            thinking=args.thinking,
            effort=args.effort,
            research_mode="standard" if args.research else None,
            council_models=council_list,
            chairman=args.chairman,
            files=files,
            account_email=args.account,
        ),
        show_thinking=args.show_thinking,
    )
    return 1 if err_msg else 0


if __name__ == "__main__":
    raise SystemExit(main())
