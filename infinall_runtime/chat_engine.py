"""Pure-HTTP chat execution engine with policy guard, pre/post-delta stream guard, and council router."""

from __future__ import annotations

import json
import mimetypes
import os
import random
import re
import shutil
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from curl_cffi import CurlMime

from .accounts import AccountStore
from .classify import classify_error
from .config import (
    BridgeConfig,
    ConfigManager,
    atomic_write_json,
    load_json_safe,
    mask_email,
    now_cairo_str,
    require_filelock,
    validate_config_dict,
)
from .contracts import (
    AuthExpiredError,
    ErrorClass,
    GuardReport,
    GuardVerdict,
    InfinallError,
    InfinallTerminalError,
    PoolExhaustedError,
    PreDeltaEmptyResponse,
    RateLimitError,
    TransientUpstreamError,
)
from .prompting import wrap_history_with_system
from .telemetry import TelemetryStore
from .transport import (
    check_waf_or_captcha,
    extract_rate_limit_headers,
    make_app_headers,
    new_session,
    parse_retry_after,
    parse_retry_after_detailed,
    reset_session,
)


_STREAM_STATUS_TL = threading.local()


@contextmanager
def bind_stream_status_hook(callback: Optional[Callable[[str], None]]):
    """Bind a per-thread live status callback for streaming Thought/status progress in OpenCode."""
    prev = getattr(_STREAM_STATUS_TL, "cb", None)
    _STREAM_STATUS_TL.cb = callback
    try:
        yield
    finally:
        _STREAM_STATUS_TL.cb = prev


def _emit_stream_status(msg: str) -> None:
    cb = getattr(_STREAM_STATUS_TL, "cb", None)
    if callable(cb) and msg:
        try:
            cb(msg)
        except Exception:
            pass


def resolve_model(cfg: BridgeConfig, model_name: Optional[str]) -> str:
    """Resolve model ID or alias exclusively from SSOT config catalog."""
    default_id = str(cfg.defaults["model"])
    if not model_name or not str(model_name).strip():
        return default_id
    val = str(model_name).strip()
    if "/" in val:
        val = val.split("/", 1)[1]
    low = val.lower()
    for canonical, meta in cfg.models.items():
        if canonical.lower() == low:
            return canonical
        for alias in (meta.get("aliases") or []):
            if str(alias).lower() == low:
                return canonical
    raise InfinallError(f"Unsupported model '{model_name}'. Allowed: {list(cfg.models.keys())}")


def resolve_model_optional(cfg: BridgeConfig, raw_model: str) -> Optional[str]:
    try:
        return resolve_model(cfg, raw_model)
    except InfinallError:
        return None


def resolve_council_params(
    cfg: BridgeConfig,
    model_id: str,
    council_models: Optional[List[str]] = None,
    chairman: Optional[str] = None,
) -> Tuple[Optional[List[str]], Optional[str]]:
    """Resolve and normalize council members/chairman so legacy aliases like gpt-6-astra map to SSOT IDs."""
    preset = cfg.council_presets.get(model_id)
    if not preset:
        return None, None
    raw_members = list(council_models or preset.get("members") or [])
    members = [resolve_model_optional(cfg, str(m)) or str(m) for m in raw_members]
    raw_chair = str(chairman or preset.get("chairman") or "").strip()
    chair = (resolve_model_optional(cfg, raw_chair) or raw_chair) if raw_chair else None
    return members, chair


class ChatEngine:
    """Coordinates Infinall API calls with strict policy enforcement and account/stream safety guards."""

    def __init__(
        self,
        cfg_mgr: ConfigManager,
        account_store: AccountStore,
        telemetry: Optional[TelemetryStore] = None,
    ) -> None:
        self.cfg_mgr = cfg_mgr
        self.accounts = account_store
        self.telemetry = telemetry
        self._iso_lock = threading.Lock()
        self._isolated_accounts: Dict[str, Tuple[bool, bool]] = {}

    # -- Policy Guard --

    def enforce_policy(
        self,
        cfg: BridgeConfig,
        *,
        web_search: Optional[bool],
        thinking: Optional[bool],
        effort: Optional[str],
        research_mode: Optional[str],
    ) -> Tuple[bool, bool, Optional[str], Optional[str], GuardReport]:
        policy = cfg.mode_policy()
        report = GuardReport()

        eff_ws = policy.web_search if web_search is None else bool(web_search)
        eff_th = policy.thinking if thinking is None else bool(thinking)
        eff_effort = str(effort or policy.effort).lower() if eff_th else None
        report.record(GuardVerdict(True, "policy_guard", "allow", f"thinking={eff_th},effort={eff_effort},web_search={eff_ws}"))

        eff_research = research_mode
        if research_mode and not policy.allow_research_mode:
            eff_research = None
            v = GuardVerdict(True, "policy_guard", "drop_param", "research_mode dropped because allow_research_mode=false")
            report.record(v)
            if self.telemetry:
                self.telemetry.record_incident({
                    "kind": "policy_drop_research_mode",
                    "requested": str(research_mode),
                    "message": v.reason,
                })
        return eff_ws, eff_th, eff_effort, eff_research, report

    # -- Metadata & Memory APIs --

    def _api_get(self, url: str, token: str, dev_id: Optional[str] = None) -> Dict[str, Any]:
        cfg = self.cfg_mgr.get()
        sess = new_session(cfg)
        resp = sess.get(
            url,
            headers=make_app_headers(cfg, token=token, device_id=dev_id),
            timeout=float(cfg.timeouts["meta_sec"]),
        )
        check_waf_or_captcha(resp, f"GET {url}")
        rl_snap = extract_rate_limit_headers(resp)
        if self.telemetry and rl_snap:
            self.telemetry.record_rate_limit_event(f"GET {url}", status_code=resp.status_code, snapshot=rl_snap)
        if resp.status_code == 401:
            raise AuthExpiredError(f"401 Unauthorized on {url}", status_code=401)
        if resp.status_code == 429:
            min_cd = int(cfg.retry.get("min_cooldown_sec", 5))
            hdrless_cd = int(cfg.retry.get("headerless_rate_limit_cooldown_sec", cfg.retry["default_rate_limit_cooldown_sec"]))
            cd, has_hint, rl_snap = parse_retry_after_detailed(resp, hdrless_cd, min_sec=min_cd)
            if self.telemetry:
                self.telemetry.record_rate_limit_event(f"GET {url}", status_code=429, snapshot=rl_snap)
            raise RateLimitError(
                f"429 Rate Limit on {url}",
                retry_after_sec=cd,
                has_server_hint=has_hint,
                rate_limit=rl_snap,
            )
        if resp.status_code != 200:
            raise InfinallError(f"HTTP {resp.status_code} on {url}: {resp.text[:220]}")
        return resp.json()

    def get_user_me(self, token: str) -> Dict[str, Any]:
        cfg = self.cfg_mgr.get()
        return self._api_get(cfg.endpoint_url("user_me", "api_base"), token).get("data") or {}

    def get_credits_balance(self, token: str) -> Dict[str, Any]:
        cfg = self.cfg_mgr.get()
        return self._api_get(cfg.endpoint_url("credits_balance", "api_base"), token).get("data") or {}

    def get_referral(self, token: str) -> Dict[str, Any]:
        cfg = self.cfg_mgr.get()
        return self._api_get(cfg.endpoint_url("referral", "api_base"), token).get("data") or {}

    def get_memory_state(self, token: str) -> Dict[str, Any]:
        cfg = self.cfg_mgr.get()
        return self._api_get(cfg.endpoint_url("memory", "app_base"), token)

    def sync_account_isolation(
        self,
        cfg: BridgeConfig,
        acc: Dict[str, Any],
        *,
        force: bool = False,
    ) -> Dict[str, Any]:
        """Disable server-side auto-memory & auto_skills and wipe polluted cross-project memories once per account."""
        pi = cfg.prompt_isolation
        if not pi.get("enabled", True) or not pi.get("sync_account_settings", True):
            return {"skipped": "disabled"}
        em = str(acc.get("email") or "").strip()
        tok = str(acc.get("access_token") or "").strip()
        if not em or not tok:
            return {"skipped": "missing_credentials"}

        want_mem = bool(cfg.defaults.get("memory_enabled", False))
        want_skills = bool(cfg.defaults.get("auto_skills_enabled", False))
        target_pair = (want_mem, want_skills)
        target_dict = {"memory_enabled": want_mem, "auto_skills": want_skills}

        em_low = em.lower()
        if not force:
            with self._iso_lock:
                if self._isolated_accounts.get(em_low) == target_pair:
                    return {"cached": True, **target_dict}
            if isinstance(acc.get("server_isolated"), dict) and acc.get("server_isolated") == target_dict:
                with self._iso_lock:
                    self._isolated_accounts[em_low] = target_pair
                return {"persisted_cached": True, **target_dict}

        sess = new_session(cfg)
        if not (callable(getattr(sess, "patch", None)) and callable(getattr(sess, "delete", None))):
            return {"skipped": "session_lacks_patch_delete"}

        app_base = str(cfg.endpoints["app_base"]).rstrip("/")
        settings_ep = str(cfg.endpoints.get("chat_settings") or "/api/v1/chat/api/settings")
        settings_url = settings_ep if settings_ep.startswith(("http://", "https://")) else f"{app_base}{settings_ep}"
        hdrs = make_app_headers(cfg, token=tok, device_id=acc.get("device_id"), content_type="application/json")
        timeout_sec = float(cfg.timeouts["meta_sec"])

        deleted_count = 0
        try:
            r_set = sess.patch(settings_url, headers=hdrs, json=target_dict, timeout=timeout_sec)
            check_waf_or_captcha(r_set, "PATCH /api/v1/chat/api/settings")
            if r_set.status_code == 401:
                raise AuthExpiredError("401 Unauthorized on /chat/api/settings", status_code=401)
            if r_set.status_code not in (200, 204):
                return {"error": f"settings HTTP {r_set.status_code}"}

            if not want_mem and pi.get("wipe_server_memory", True):
                mem_url = cfg.endpoint_url("memory", "app_base")
                r_del = sess.delete(mem_url, headers=hdrs, timeout=timeout_sec)
                check_waf_or_captcha(r_del, "DELETE /api/v1/chat/api/memory")
                if r_del.status_code == 200:
                    try:
                        deleted_count = int((r_del.json() or {}).get("deleted") or 0)
                    except Exception:
                        deleted_count = 0
                    if deleted_count > 0 and self.telemetry:
                        self.telemetry.record_incident({
                            "kind": "server_memory_wiped",
                            "account": mask_email(em),
                            "deleted": deleted_count,
                        })
        except AuthExpiredError:
            raise
        except Exception as exc:
            return {"error": str(exc)}

        with self._iso_lock:
            self._isolated_accounts[em_low] = target_pair
        try:
            def _mark_isolated(accounts: List[Dict[str, Any]]) -> None:
                for a in accounts:
                    if str(a.get("email") or "").strip().lower() == em_low:
                        a["server_isolated"] = dict(target_dict)
                        break

            self.accounts.mutate(_mark_isolated)
        except Exception:
            pass
        return {"ok": True, "deleted": deleted_count, **target_dict}

    def sync_pool_isolation(self, *, force: bool = False) -> Dict[str, Any]:
        cfg = self.cfg_mgr.get(check_reload=True)
        results: List[Dict[str, Any]] = []
        for acc in self.accounts.load_accounts():
            em = str(acc.get("email") or "")
            if not em or not acc.get("active", True) or acc.get("revoked"):
                continue
            try:
                fresh = self.accounts.ensure_valid_token(acc)
                res = self.sync_account_isolation(cfg, fresh, force=force)
                results.append({"account": mask_email(em), **res})
            except Exception as exc:
                results.append({"account": mask_email(em), "error": str(exc)})
        return {"ok": True, "accounts": results}

    def set_timezone(self, token: str, tz_name: Optional[str] = None) -> Dict[str, Any]:
        cfg = self.cfg_mgr.get()
        sess = new_session(cfg)
        eff_tz = tz_name or str(cfg.defaults["timezone"])
        resp = sess.post(
            cfg.endpoint_url("timezone", "api_base"),
            headers=make_app_headers(cfg, token=token, content_type="application/json"),
            json={"timezone": eff_tz},
            timeout=float(cfg.timeouts["meta_sec"]),
        )
        return resp.json() if resp.status_code in (200, 201) else {}

    def get_chat_models(self, token: str) -> Dict[str, Any]:
        cfg = self.cfg_mgr.get()
        return self._api_get(cfg.endpoint_url("chat_models", "app_base"), token)

    def get_create_models(self, token: str) -> Dict[str, Any]:
        cfg = self.cfg_mgr.get()
        return self._api_get(cfg.endpoint_url("create_models", "app_base"), token)

    # -- Chat Run + Streaming --

    def _post_chat_run(
        self,
        cfg: BridgeConfig,
        *,
        acc: Dict[str, Any],
        message: str,
        model: str,
        conversation_id: str,
        history: List[Dict[str, Any]],
        doc_ids: List[str],
        user_seq: int,
        web_search: bool,
        thinking: bool,
        effort: Optional[str],
        research_mode: Optional[str],
        council_models: Optional[List[str]],
        chairman: Optional[str],
        title: str,
        files: Optional[List[Path]],
    ) -> Dict[str, Any]:
        preset_cfg = (cfg.council_presets or {}).get(model)
        if isinstance(preset_cfg, dict) and str(preset_cfg.get("orchestration") or "").strip().lower() == "local":
            raise InfinallError(f"Local council preset '{model}' cannot be posted directly to upstream /chat.")
        sess = new_session(cfg)
        mp = CurlMime()
        tz_name = str(cfg.defaults["timezone"])
        fields: Dict[str, str] = {
            "message": message,
            "conversation_id": conversation_id,
            "model": model,
            "history": json.dumps(history, ensure_ascii=False),
            "doc_ids": json.dumps(doc_ids, ensure_ascii=False),
            "user_seq": str(user_seq),
            "brand_id": "",
            "web_search": "true" if web_search else "false",
            "thinking": "true" if thinking else "false",
            "title": title,
            "time_zone": tz_name,
        }
        if thinking and effort:
            fields["effort"] = effort
        if research_mode:
            fields["research_mode"] = research_mode

        members, chair = resolve_council_params(cfg, model, council_models, chairman)
        if members:
            fields["council_models"] = json.dumps(members, ensure_ascii=False)
        if chair:
            fields["chairman"] = chair

        for k, v in fields.items():
            mp.addpart(name=k, data=v.encode("utf-8"))

        attachments_meta: List[Dict[str, Any]] = []
        for fpath in files or []:
            p = Path(fpath)
            if not p.is_file():
                raise InfinallError(f"Attachment file not found: {p}")
            mime_type = mimetypes.guess_type(p.name)[0] or "text/plain"
            mp.addpart(name="files", filename=p.name, content_type=mime_type, data=p.read_bytes())
            attachments_meta.append({"name": p.name, "kind": "text" if mime_type.startswith("text/") else "file"})

        if attachments_meta:
            mp.addpart(name="attachments_meta", data=json.dumps(attachments_meta, ensure_ascii=False).encode("utf-8"))

        app_base = str(cfg.endpoints["app_base"]).rstrip("/")
        try:
            resp = sess.post(
                cfg.endpoint_url("chat_run", "app_base"),
                headers=make_app_headers(
                    cfg,
                    token=acc["access_token"],
                    device_id=acc.get("device_id"),
                    referer=f"{app_base}/chat",
                ),
                multipart=mp,
                timeout=float(cfg.timeouts["default_sec"]),
            )
        except Exception as exc:
            reset_session(cfg)
            raise TransientUpstreamError(f"POST /chat network error: {exc}") from exc
        check_waf_or_captcha(resp, "POST /api/v1/chat/api/chat")
        rl_snap = extract_rate_limit_headers(resp)
        if self.telemetry and rl_snap:
            self.telemetry.record_rate_limit_event("POST /chat", status_code=resp.status_code, snapshot=rl_snap)

        if resp.status_code == 401:
            raise AuthExpiredError("401 TOKEN_EXPIRED on /chat/api/chat", status_code=401)
        if resp.status_code == 429:
            min_cd = int(cfg.retry.get("min_cooldown_sec", 5))
            hdrless_cd = int(cfg.retry.get("headerless_rate_limit_cooldown_sec", cfg.retry["default_rate_limit_cooldown_sec"]))
            reset_sec, has_hint, rl_snap = parse_retry_after_detailed(resp, hdrless_cd, min_sec=min_cd)
            if self.telemetry:
                self.telemetry.record_rate_limit_event("POST /chat", status_code=429, snapshot=rl_snap)
            raise RateLimitError(
                f"429 rate limited ({reset_sec}s)",
                retry_after_sec=reset_sec,
                has_server_hint=has_hint,
                rate_limit=rl_snap,
            )

        if resp.status_code not in (200, 201):
            err_cls, code = classify_error(
                resp.status_code,
                (resp.text or "")[:350],
                phrases=cfg.terminal_phrases,
                codes=cfg.terminal_codes,
            )
            if err_cls == ErrorClass.TERMINAL:
                raise InfinallTerminalError((resp.text or "")[:300], error_code=code)
            if resp.status_code in (500, 502, 503, 504):
                raise TransientUpstreamError(f"POST /chat failed ({resp.status_code}): {(resp.text or '')[:300]}")
            raise InfinallError(f"POST /chat failed ({resp.status_code}): {(resp.text or '')[:300]}")
        return resp.json()

    def _probe_conversation_tail(
        self,
        cfg: BridgeConfig,
        acc: Dict[str, Any],
        conversation_id: str,
        emitted_text: str,
        *,
        user_message: str = "",
        conv_is_fresh: bool = False,
    ) -> Optional[str]:
        """Stage-B server truth probe: recover missing suffix or full saved reply if SSE dropped early."""
        if not conversation_id:
            return None
        app_base = str(cfg.endpoints["app_base"]).rstrip("/")
        url = f"{app_base}/api/v1/chat/api/conversations/{conversation_id}"
        conv = None
        msgs = None
        for attempt in range(2):
            try:
                conv = self._api_get(url, str(acc["access_token"]), acc.get("device_id"))
            except Exception:
                return None
            if not isinstance(conv, dict):
                return None
            msgs = conv.get("messages")
            if isinstance(msgs, list) and msgs and isinstance(msgs[-1], dict) and msgs[-1].get("role") == "assistant":
                break
            if attempt == 0:
                time.sleep(0.8)
        if not isinstance(msgs, list) or not msgs:
            return None
        last_msg = msgs[-1]
        if not isinstance(last_msg, dict) or last_msg.get("role") != "assistant":
            return None
        if last_msg.get("error"):
            return None
        srv_text = str(last_msg.get("content") or "")
        if not srv_text.strip():
            return None
        has_completion_meta = bool(
            last_msg.get("routedModel")
            or (isinstance(last_msg.get("council"), dict) and last_msg["council"].get("done"))
        )
        if emitted_text:
            if srv_text.startswith(emitted_text):
                suffix = srv_text[len(emitted_text) :]
                if suffix or has_completion_meta:
                    return suffix
            for anchor_len in (120, 60):
                if len(emitted_text) >= anchor_len:
                    anchor = emitted_text[-anchor_len:]
                    idx = srv_text.find(anchor)
                    if idx != -1:
                        suffix = srv_text[idx + anchor_len :]
                        if suffix or has_completion_meta:
                            return suffix
            return None

        # Pre-delta recovery: ensure this assistant reply belongs to the current prompt, not an earlier turn
        if conv_is_fresh:
            return srv_text
        if len(msgs) >= 2 and isinstance(msgs[-2], dict) and msgs[-2].get("role") == "user":
            prev_u = str(msgs[-2].get("content") or "").strip()
            needle = re.sub(r"\s+", " ", (user_message or "").strip())[:80]
            if needle and needle in re.sub(r"\s+", " ", prev_u):
                return srv_text
        return None

    @staticmethod
    def _is_complete_sse_payload(payload: str) -> bool:
        """Return True when buffered SSE data already forms a complete message ([DONE] or valid JSON)."""
        s = payload.strip()
        if not s:
            return False
        if s == "[DONE]":
            return True
        if s[0] not in ("{", "[", '"'):
            return False
        try:
            json.loads(s)
            return True
        except Exception:
            return False

    def _salvage_active_run(
        self,
        cfg: BridgeConfig,
        acc: Dict[str, Any],
        conversation_id: str,
        user_seq: int = 0,
    ) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
        """Recover an already-created run via GET /api/runs when POST /chat hits 502/504 or timeout."""
        if not conversation_id:
            return acc, None
        app_base = str(cfg.endpoints["app_base"]).rstrip("/")
        url = (
            cfg.endpoint_url("chat_runs", "app_base")
            if "chat_runs" in cfg.endpoints
            else f"{app_base}/api/v1/chat/api/runs"
        )
        cur_acc = acc
        refreshed = False
        polls = 0
        while polls < 2:
            try:
                data = self._api_get(url, str(cur_acc["access_token"]), cur_acc.get("device_id"))
            except AuthExpiredError:
                if refreshed:
                    return cur_acc, None
                refreshed = True
                try:
                    expected_rt = str(cur_acc.get("refresh_token") or "").strip() or None
                    cur_acc, _ = self.accounts.refresh_account_token(
                        str(cur_acc["email"]),
                        expected_refresh_token=expected_rt,
                    )
                except Exception:
                    return cur_acc, None
                continue
            except Exception:
                polls += 1
                if polls < 2:
                    time.sleep(0.5)
                    continue
                return cur_acc, None

            runs = data.get("runs") if isinstance(data, dict) else None
            if not isinstance(runs, list):
                return cur_acc, None
            matches = [
                r for r in runs
                if isinstance(r, dict)
                and str(r.get("conversation_id") or "") == conversation_id
                and str(r.get("id") or "").strip()
            ]
            if user_seq > 0 and matches:
                seq_matches = [
                    r for r in matches
                    if isinstance(r.get("assistant_seq"), int) and int(r["assistant_seq"]) > user_seq
                ]
                if seq_matches:
                    matches = seq_matches
                elif any(isinstance(r.get("assistant_seq"), int) for r in matches):
                    matches = []
            if matches:
                chosen = max(
                    matches,
                    key=lambda r: int(r["assistant_seq"]) if isinstance(r.get("assistant_seq"), int) else 0,
                )
                return cur_acc, {
                    "run_id": str(chosen["id"]).strip(),
                    "salvaged": True,
                    "assistant_seq": chosen.get("assistant_seq"),
                }
            polls += 1
            if polls < 2:
                time.sleep(0.5)
        return cur_acc, None

    def _probe_run_status(
        self,
        cfg: BridgeConfig,
        acc: Dict[str, Any],
        run_id: str,
    ) -> Optional[Dict[str, Any]]:
        """Lightweight truth probe on GET /api/v1/chat/api/runs/{run_id} during sustained 429/5xx bursts."""
        if not run_id:
            return None
        app_base = str(cfg.endpoints["app_base"]).rstrip("/")
        if "chat_run_status" in cfg.endpoints:
            url = cfg.endpoint_url("chat_run_status", "app_base", run_id=run_id)
        else:
            runs_u = (
                cfg.endpoint_url("chat_runs", "app_base")
                if "chat_runs" in cfg.endpoints
                else f"{app_base}/api/v1/chat/api/runs"
            )
            url = f"{runs_u.rstrip('/')}/{run_id}"
        try:
            data = self._api_get(url, str(acc["access_token"]), acc.get("device_id"))
        except Exception:
            return None
        return data if isinstance(data, dict) else None

    @staticmethod
    def _event_carries_output(ev: Dict[str, Any]) -> bool:
        """Return True iff an SSE payload carries real generated content (text, council answer/review/final)."""
        et = str(ev.get("type") or "")
        if et in ("text", "final_delta") and str(ev.get("text") or ""):
            return True
        if et == "answer" and str(ev.get("response") or ""):
            return True
        if et == "review" and str(ev.get("evaluation") or ""):
            return True
        if et == "final" and str(ev.get("response") or ""):
            return True
        return False

    def _stream_run_events(
        self,
        cfg: BridgeConfig,
        acc: Dict[str, Any],
        run_id: str,
        *,
        conversation_id: Optional[str] = None,
        user_message: str = "",
        conv_is_fresh: bool = False,
        model_hint: str = "",
    ) -> Iterator[Dict[str, Any]]:
        """
        Stream SSE events for run_id with ?after=<id> resume on transient drops & 429 bursts.
        Post-Delta Guard: if 401 or exhausted 429 occurs after emission started, refresh/wait ONLY on same
        account and resume the SAME run_id instead of spawning a duplicate run on another account!
        Includes Stage-B run-status & conversation truth probes when SSE fails prematurely before [DONE].
        """
        after_id = 0
        max_reconnects = int(cfg.retry["max_stream_reconnects"])
        max_clean_rotations = int(cfg.retry.get("max_clean_sse_rotations", 60))
        max_socket_drops = max(8, max_reconnects * 2)
        backoff_base = float(cfg.retry["reconnect_backoff_sec"])
        events_429_schedule = [
            float(x)
            for x in (cfg.retry.get("events_429_backoff_sec") or (1.0, 2.0, 3.0, 5.0))
            if isinstance(x, (int, float)) and float(x) >= 0
        ] or [1.0, 2.0, 3.0, 5.0]
        max_events_429_burst = max(1, int(cfg.retry.get("max_events_429_retries", 10)))
        max_events_429_total = max_events_429_burst * 5
        probe_interval = max(1, int(cfg.retry.get("run_status_probe_interval", 3)))
        connect_timeout = float(cfg.timeouts["default_sec"])
        read_timeout = float(cfg.timeouts["stream_sec"])
        sock_read_timeout = min(180.0, read_timeout) if read_timeout > 0 else 180.0
        deadline = time.monotonic() + max(30.0, read_timeout)
        finished = False
        emitted_delta = False
        emitted_parts: List[str] = []
        stream_refreshes_used = 0
        last_refresh_ts = 0.0
        cur_acc = dict(acc)
        last_drop_reason = ""
        consecutive_idle = 0
        socket_drops = 0
        clean_rotations = 0
        consecutive_429 = 0
        total_429 = 0
        in_429_burst = False

        while not finished and time.monotonic() < deadline:
            url = cfg.endpoint_url("chat_events", "app_base", run_id=run_id, after_id=after_id)
            sess = new_session(cfg)
            resp = None
            try:
                resp = sess.get(
                    url,
                    headers=make_app_headers(
                        cfg,
                        token=cur_acc["access_token"],
                        device_id=cur_acc.get("device_id"),
                        accept="text/event-stream",
                    ),
                    stream=True,
                    timeout=(connect_timeout, sock_read_timeout),
                )
            except Exception as exc:
                reset_session(cfg)
                last_drop_reason = str(exc)
                consecutive_idle += 1
                if consecutive_idle <= max_reconnects and time.monotonic() < deadline:
                    time.sleep(min(3.0, backoff_base * min(consecutive_idle, 3)))
                    continue
                break

            saw_activity = False
            stream_exc = False
            try:
                if resp.status_code == 401:
                    can_refresh_now = stream_refreshes_used == 0 or (
                        stream_refreshes_used < 2 and (time.monotonic() - last_refresh_ts) >= 30.0
                    )
                    if not can_refresh_now:
                        if emitted_delta:
                            yield {
                                "type": "error",
                                "message": "401 persisted mid-stream after single-account token refresh",
                                "code": "stream_aborted",
                                "post_delta": True,
                            }
                            return
                        raise AuthExpiredError("401 on /events persisted after single-account token refresh", status_code=401)
                    try:
                        expected_rt = str(cur_acc.get("refresh_token") or "").strip() or None
                        cur_acc, _ = self.accounts.refresh_account_token(
                            str(cur_acc["email"]),
                            expected_refresh_token=expected_rt,
                        )
                    except Exception as exc:
                        if emitted_delta:
                            # B1 Guard: refresh failure after delta MUST abort as error event, NEVER trigger outer account failover!
                            yield {
                                "type": "error",
                                "message": f"Post-delta token refresh failed: {exc}",
                                "code": "stream_aborted",
                                "post_delta": True,
                            }
                            return
                        raise AuthExpiredError(f"401 on /events before first delta (refresh failed: {exc})", status_code=401) from exc
                    stream_refreshes_used += 1
                    last_refresh_ts = time.monotonic()
                    continue

                if resp.status_code == 429:
                    consecutive_429 += 1
                    total_429 += 1
                    in_429_burst = True
                    wait_hdr, has_hint, rl_snap = parse_retry_after_detailed(resp, 0, min_sec=1)
                    if self.telemetry:
                        self.telemetry.record_rate_limit_event("GET /events", status_code=429, snapshot=rl_snap)
                    sched_delay = events_429_schedule[min(consecutive_429 - 1, len(events_429_schedule) - 1)]
                    delay = float(wait_hdr) if has_hint else (float(sched_delay) + random.uniform(0.0, 0.35))
                    rem_budget = deadline - time.monotonic()
                    can_retry_429 = (
                        consecutive_429 <= max_events_429_burst
                        and total_429 <= max_events_429_total
                        and rem_budget > max(1.0, delay)
                    )
                    if can_retry_429:
                        if consecutive_429 % probe_interval == 0:
                            run_stat = self._probe_run_status(cfg, cur_acc, run_id)
                            if isinstance(run_stat, dict):
                                st_val = str(run_stat.get("status") or "").strip().lower()
                                if st_val == "error":
                                    err_msg_r = str(run_stat.get("error") or run_stat.get("message") or "Upstream run failed.")
                                    yield {
                                        "type": "error",
                                        "message": err_msg_r,
                                        "code": "upstream_error",
                                        "post_delta": emitted_delta,
                                    }
                                    return
                                if st_val == "done" and isinstance(run_stat.get("content"), str) and run_stat.get("content"):
                                    full_c = str(run_stat["content"])
                                    emitted_so_far = "".join(emitted_parts)
                                    tail_rec = (
                                        full_c[len(emitted_so_far):]
                                        if full_c.startswith(emitted_so_far)
                                        else (full_c if not emitted_delta else "")
                                    )
                                    if tail_rec:
                                        emitted_delta = True
                                        emitted_parts.append(tail_rec)
                                        yield {"type": "text", "text": tail_rec, "recovered": True}
                                    finished = True
                                    yield {"type": "done", "recovered": True}
                                    return
                        last_drop_reason = f"HTTP 429 burst #{consecutive_429}"
                        if consecutive_429 == 1:
                            _emit_stream_status("⏳ السيرفر ينظم طابور البث (/events 429) — استكمال على نفس الـ run...\n")
                        if delay > 0:
                            time.sleep(delay)
                        continue
                    if emitted_delta:
                        yield {
                            "type": "error",
                            "message": f"GET /events rate limited after {consecutive_429 - 1} burst retries (post-delta)",
                            "code": "stream_incomplete",
                            "post_delta": True,
                        }
                        return
                    hdrless_cd = int(cfg.retry.get("headerless_rate_limit_cooldown_sec", 12))
                    cd_sec = wait_hdr if has_hint else hdrless_cd
                    raise RateLimitError(
                        f"GET /events failed (429 after {consecutive_429 - 1} retries)",
                        retry_after_sec=cd_sec,
                        has_server_hint=has_hint,
                        rate_limit=rl_snap,
                    )

                if resp.status_code in (500, 502, 503, 504):
                    if consecutive_idle < max_reconnects and time.monotonic() < deadline:
                        last_drop_reason = f"HTTP {resp.status_code}"
                        consecutive_idle += 1
                        time.sleep(min(3.0, backoff_base * min(consecutive_idle, 3)))
                        continue
                if resp.status_code == 200:
                    consecutive_429 = 0
                    rl_200 = extract_rate_limit_headers(resp)
                    if in_429_burst:
                        in_429_burst = False
                        if self.telemetry:
                            self.telemetry.record_rate_limit_event("GET /events", status_code=200, recovered=True, snapshot=rl_200)
                    elif self.telemetry and rl_200:
                        self.telemetry.record_rate_limit_event("GET /events", status_code=200, snapshot=rl_200)
                if resp.status_code != 200:
                    err_cls, code = classify_error(
                        resp.status_code,
                        (resp.text or "")[:300],
                        phrases=cfg.terminal_phrases,
                        codes=cfg.terminal_codes,
                    )
                    if err_cls == ErrorClass.TERMINAL:
                        raise InfinallTerminalError((resp.text or "")[:300], error_code=code)
                    raise InfinallError(f"GET /events failed ({resp.status_code}): {(resp.text or '')[:250]}")

                current_id = after_id
                frame_data: List[str] = []

                def _consume_frame() -> Iterator[Dict[str, Any]]:
                    nonlocal after_id, current_id, emitted_delta, finished
                    if not frame_data:
                        return
                    payload_str = "\n".join(frame_data)
                    frame_data.clear()
                    if payload_str.strip() == "[DONE]":
                        finished = True
                        yield {"type": "done"}
                        return
                    try:
                        obj = json.loads(payload_str)
                    except Exception:
                        return
                    if isinstance(obj, str):
                        if obj:
                            emitted_delta = True
                            emitted_parts.append(obj)
                        yield {"type": "text", "text": obj, "id": current_id}
                    elif isinstance(obj, dict):
                        if isinstance(obj.get("id"), int):
                            current_id = max(current_id, int(obj["id"]))
                            after_id = max(after_id, current_id)
                        etype = obj.get("type")
                        if etype == "final_delta":
                            t_val = str(obj.get("text") or "")
                            if t_val:
                                emitted_delta = True
                                emitted_parts.append(t_val)
                            yield {"type": "text", "text": t_val, "id": current_id}
                        elif etype == "text":
                            t_val = str(obj.get("text") or "")
                            if t_val:
                                emitted_delta = True
                                emitted_parts.append(t_val)
                            yield obj
                        elif etype == "thinking":
                            yield {"type": "thinking", "text": str(obj.get("text") or ""), "id": current_id}
                        elif etype == "thinking_start":
                            yield obj
                        elif etype == "context":
                            if self.telemetry and model_hint:
                                self.telemetry.record_context_limits(model_hint, obj)
                            yield obj
                        elif etype in ("run_end", "done"):
                            run_end_status = str(obj.get("status") or "").strip().lower()
                            if etype == "run_end" and run_end_status == "interrupted":
                                obj = {**obj, "incomplete": True, "reason": str(obj.get("reason") or "run_interrupted")}
                            elif etype == "run_end" and run_end_status == "error":
                                err_end_msg = str(obj.get("message") or obj.get("error") or "Upstream run ended with error.")
                                finished = True
                                yield {
                                    "type": "error",
                                    "message": err_end_msg,
                                    "code": str(obj.get("code") or "upstream_error"),
                                    "post_delta": emitted_delta,
                                }
                                return
                            if not obj.get("incomplete") and not emitted_delta:
                                if conversation_id:
                                    recovered_tail = self._probe_conversation_tail(
                                        cfg,
                                        cur_acc,
                                        conversation_id,
                                        "".join(emitted_parts),
                                        user_message=user_message,
                                        conv_is_fresh=conv_is_fresh,
                                    )
                                    if recovered_tail:
                                        emitted_delta = True
                                        finished = True
                                        yield {"type": "text", "text": recovered_tail, "recovered": True}
                                        yield {"type": "done", "recovered": True}
                                        return
                                finished = True
                                yield {
                                    "type": "error",
                                    "message": cfg.default_empty_message,
                                    "code": "empty_response",
                                    "pre_delta_empty": True,
                                }
                                return
                            finished = True
                            yield obj
                            return
                        elif etype == "error":
                            yield obj
                            finished = True
                            return
                        else:
                            if self._event_carries_output(obj):
                                emitted_delta = True
                            yield obj

                try:
                    for raw_line in resp.iter_lines(decode_unicode=False):
                        line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                        if not line:
                            if frame_data:
                                for ev in _consume_frame():
                                    yield ev
                                    if finished:
                                        return
                            frame_data.clear()
                            continue
                        saw_activity = True
                        if line.startswith(":"):
                            continue
                        if line.startswith("id:"):
                            if frame_data:
                                for ev in _consume_frame():
                                    yield ev
                                    if finished:
                                        return
                            raw_fid = line[3:].strip()
                            if raw_fid:
                                try:
                                    current_id = max(current_id, int(raw_fid))
                                    after_id = max(after_id, current_id)
                                except ValueError:
                                    pass
                            continue
                        if not line.startswith("data:"):
                            continue
                        data_val = line[5:]
                        if data_val.startswith(" "):
                            data_val = data_val[1:]
                        if frame_data and self._is_complete_sse_payload("\n".join(frame_data)):
                            for ev in _consume_frame():
                                yield ev
                                if finished:
                                    return
                        frame_data.append(data_val)
                        if self._is_complete_sse_payload("\n".join(frame_data)):
                            for ev in _consume_frame():
                                yield ev
                                if finished:
                                    return
                    if frame_data and not finished:
                        for ev in _consume_frame():
                            yield ev
                            if finished:
                                return
                except Exception as exc:
                    if frame_data and not finished and self._is_complete_sse_payload("\n".join(frame_data)):
                        for ev in _consume_frame():
                            yield ev
                            if finished:
                                return
                    stream_exc = True
                    last_drop_reason = str(exc)
            finally:
                try:
                    if resp is not None:
                        resp.close()
                except Exception:
                    pass

            if finished:
                return
            if saw_activity:
                consecutive_idle = 0
                if not stream_exc and clean_rotations < max_clean_rotations and time.monotonic() < deadline:
                    # Server/CDN closed SSE chunk cleanly after sending pings/events; resume ?after= immediately
                    clean_rotations += 1
                    time.sleep(0.15)
                    continue
                if stream_exc and socket_drops < max_socket_drops and time.monotonic() < deadline:
                    # Mid-stream TCP/proxy reset right after activity: resume ?after= seamlessly
                    socket_drops += 1
                    time.sleep(0.35)
                    continue
            else:
                consecutive_idle += 1
                if consecutive_idle <= max_reconnects and time.monotonic() < deadline:
                    time.sleep(min(3.0, backoff_base * min(consecutive_idle, 3)))
                    continue
            break

        if not finished and conversation_id:
            recovered_tail = self._probe_conversation_tail(
                cfg,
                cur_acc,
                conversation_id,
                "".join(emitted_parts),
                user_message=user_message,
                conv_is_fresh=conv_is_fresh,
            )
            if recovered_tail is not None:
                if recovered_tail:
                    emitted_delta = True
                    yield {"type": "text", "text": recovered_tail, "recovered": True}
                finished = True
                yield {"type": "done", "recovered": True}
                return

        if not finished:
            msg = f"Stream ended incomplete after retries ({last_drop_reason or 'no_done_marker'})."
            if emitted_delta:
                # Post-Delta Contract Guard: surface error cleanly with post_delta=True so caller never fails over!
                yield {
                    "type": "error",
                    "message": msg,
                    "code": "stream_incomplete",
                    "post_delta": True,
                }
                return
            yield {"type": "done", "incomplete": True, "emitted_delta": False, "reason": last_drop_reason}

    def chat_stream(
        self,
        message: str,
        model: Optional[str] = None,
        system_prompt: Optional[str] = None,
        history: Optional[List[Dict[str, Any]]] = None,
        conversation_id: Optional[str] = None,
        doc_ids: Optional[List[str]] = None,
        user_seq: int = 0,
        web_search: Optional[bool] = None,
        thinking: Optional[bool] = None,
        effort: Optional[str] = None,
        research_mode: Optional[str] = None,
        council_models: Optional[List[str]] = None,
        chairman: Optional[str] = None,
        title: Optional[str] = None,
        files: Optional[List[Path]] = None,
        account_email: Optional[str] = None,
        account_convs: Optional[Dict[str, str]] = None,
        pre_delta_failovers: int = 0,
        has_tools: Optional[bool] = None,
    ) -> Iterator[Dict[str, Any]]:
        """Execute chat stream with policy guard, per-account conversation mapping, single-run pre-delta retry, and zero terminal burn."""
        cfg = self.cfg_mgr.get(check_reload=True)
        resolved_model = resolve_model(cfg, model)
        eff_ws, eff_th, eff_effort, eff_research, _ = self.enforce_policy(
            cfg,
            web_search=web_search,
            thinking=thinking,
            effort=effort,
            research_mode=research_mode,
        )
        base_conv_id = conversation_id or f"conversation-{uuid.uuid4()}"
        acc_conv_map = dict(account_convs or {})
        pi_cfg = cfg.prompt_isolation
        eff_ack: Optional[str] = None
        if pi_cfg.get("enabled", True):
            ack_key = "assistant_ack_tools" if has_tools else "assistant_ack_chat"
            eff_ack = str(pi_cfg.get(ack_key) or "").strip() or None
        prepared_history = wrap_history_with_system(history, system_prompt, assistant_ack=eff_ack)
        eff_title = title or str(cfg.defaults.get("title") or "Chat")
        max_attempts = max(1, int(cfg.retry["max_account_attempts"]))
        empty_failover_budget = max(0, int(pre_delta_failovers or 0))
        inc_failover_budget = max(0, int(cfg.retry.get("pre_delta_incomplete_failovers", 1)))
        empty_failovers_used = 0
        inc_failovers_used = 0
        force_fresh_conv = False
        tried_emails: List[str] = []
        last_transient_err: Optional[Exception] = None
        last_rate_err: Optional[RateLimitError] = None
        chat_429_delays = [
            float(x)
            for x in (cfg.retry.get("chat_429_inline_delays_sec") or ())
            if isinstance(x, (int, float)) and float(x) >= 0
        ]
        pool_wait_remaining = max(0.0, float(cfg.retry.get("max_inline_pool_wait_sec", 0.0)))

        for attempt_idx in range(max_attempts):
            acc: Optional[Dict[str, Any]] = None
            while True:
                try:
                    acc = self.accounts.select_account(preferred_email=account_email, exclude_emails=tuple(tried_emails))
                    break
                except PoolExhaustedError as exc:
                    ps = exc.pool_summary or {}
                    wait_s = ps.get("next_ready_in_sec")
                    cd_cnt = int(ps.get("cooldown") or 0)
                    # Only wait inline before any /chat rate-limit failure in this stream, up to pool_wait_remaining
                    if (
                        not account_email
                        and not tried_emails
                        and last_rate_err is None
                        and cd_cnt > 0
                        and wait_s is not None
                        and 0 < float(wait_s) <= pool_wait_remaining
                    ):
                        sleep_for = min(pool_wait_remaining, float(wait_s) + 0.45)
                        _emit_stream_status(
                            f"⏳ السيرفر في تهدئة مؤقتة (429) — انتظار تلقائي {sleep_for:.0f}ث لتعافي الحساب بدون قطع الجلسة...\n"
                        )
                        time.sleep(sleep_for)
                        pool_wait_remaining = max(0.0, pool_wait_remaining - sleep_for)
                        if self.telemetry:
                            self.telemetry.record_incident({
                                "kind": "pool_wait_recovered",
                                "code": "pool_wait",
                                "model": resolved_model,
                                "message": f"Waited {sleep_for:.1f}s inline for cooling account readiness",
                            })
                        continue
                    if last_transient_err is not None:
                        acc = None
                        break
                    raise
            if acc is None:
                break
            try:
                self.sync_account_isolation(cfg, acc)
            except AuthExpiredError:
                expected_rt = str(acc.get("refresh_token") or "").strip() or None
                acc, _ = self.accounts.refresh_account_token(str(acc["email"]), expected_refresh_token=expected_rt)
                try:
                    self.sync_account_isolation(cfg, acc)
                except Exception:
                    pass
            except Exception:
                pass
            em = str(acc["email"])
            tried_emails.append(em)
            self.accounts.mark_account_busy(em)
            if force_fresh_conv:
                conv_is_fresh = True
                conv_id = f"conversation-{uuid.uuid4()}"
            elif acc_conv_map:
                conv_is_fresh = em not in acc_conv_map
                conv_id = acc_conv_map.get(em) or f"conversation-{uuid.uuid4()}"
            else:
                conv_is_fresh = not bool(conversation_id)
                conv_id = base_conv_id

            try:
                refreshed_once = False
                conv_reset_once = False
                transient_retried_once = False
                chat_429_idx = 0
                while True:
                    try:
                        run_resp = self._post_chat_run(
                            cfg,
                            acc=acc,
                            message=message,
                            model=resolved_model,
                            conversation_id=conv_id,
                            history=prepared_history,
                            doc_ids=doc_ids or [],
                            user_seq=user_seq,
                            web_search=eff_ws,
                            thinking=eff_th,
                            effort=eff_effort,
                            research_mode=eff_research,
                            council_models=council_models,
                            chairman=chairman,
                            title=eff_title,
                            files=files,
                        )
                        self.accounts.reset_rate_limit_strikes(em)
                        if chat_429_idx > 0 and self.telemetry:
                            self.telemetry.record_rate_limit_event("POST /chat", status_code=201, recovered=True)
                        break
                    except RateLimitError as exc:
                        can_inline_429 = (
                            not getattr(exc, "has_server_hint", False)
                            and chat_429_idx < len(chat_429_delays)
                        )
                        if can_inline_429:
                            wait_d = chat_429_delays[chat_429_idx] + random.uniform(0.0, 0.35)
                            chat_429_idx += 1
                            if chat_429_idx == 1:
                                _emit_stream_status(f"🔄 ضغط لحظي على /chat (429) — إعادة المحاولة بعد {wait_d:.1f}ث...\n")
                            if wait_d > 0:
                                time.sleep(wait_d)
                            continue
                        raise
                    except AuthExpiredError:
                        if refreshed_once:
                            raise
                        refreshed_once = True
                        expected_rt = str(acc.get("refresh_token") or "").strip() or None
                        acc, _ = self.accounts.refresh_account_token(em, expected_refresh_token=expected_rt)
                    except TransientUpstreamError as exc:
                        err_msg = str(exc)
                        err_l = err_msg.lower()
                        can_salvage = conv_is_fresh or any(
                            sig in err_l for sig in ("(502)", "(504)", "timed out", "timeout")
                        )
                        if can_salvage:
                            acc, salvaged = self._salvage_active_run(cfg, acc, conv_id, user_seq=user_seq)
                            if salvaged:
                                run_resp = salvaged
                                if self.telemetry:
                                    self.telemetry.record_incident({
                                        "kind": "post_run_salvaged",
                                        "code": "post_run_salvaged",
                                        "account": mask_email(em),
                                        "model": resolved_model,
                                        "message": err_msg[:220],
                                    })
                                break
                        if not transient_retried_once:
                            transient_retried_once = True
                            time.sleep(min(2.0, float(cfg.retry["reconnect_backoff_sec"])))
                            continue
                        raise
                    except InfinallError as exc:
                        # Infinall binds conversation_id per-account; if stale or cross-account 404 arrives, open fresh conversation_id once
                        if not conv_reset_once and ("(404)" in str(exc) or "Conversation not found" in str(exc)):
                            conv_reset_once = True
                            conv_is_fresh = True
                            conv_id = f"conversation-{uuid.uuid4()}"
                            continue
                        raise

                run_id = str(run_resp.get("run_id") or "")
                if not run_id:
                    raise InfinallError(f"Missing run_id in response: {run_resp}")

                yield {
                    "type": "run_started",
                    "run_id": run_id,
                    "conversation_id": conv_id,
                    "requested_model": resolved_model,
                    "account_email": em,
                    "effort": eff_effort,
                    "web_search": eff_ws,
                }

                # Pre-delta AuthExpiredError from _stream_run_events can retry/failover cleanly;
                # post-delta 401/incomplete/drop is sealed inside _stream_run_events and NEVER triggers a 2nd run!
                emitted_any_delta = False
                try:
                    for ev in self._stream_run_events(
                        cfg,
                        acc,
                        run_id,
                        conversation_id=conv_id,
                        user_message=message,
                        conv_is_fresh=conv_is_fresh,
                        model_hint=resolved_model,
                    ):
                        et_ev = ev.get("type")
                        if self._event_carries_output(ev):
                            emitted_any_delta = True
                        if et_ev == "error":
                            msg = str(ev.get("message") or "Upstream error")
                            cls, code = classify_error(
                                None,
                                msg,
                                phrases=cfg.terminal_phrases,
                                codes=cfg.terminal_codes,
                                err_code=str(ev.get("code") or ""),
                            )
                            if cls == ErrorClass.TERMINAL or ev.get("post_delta") or emitted_any_delta:
                                eff_code = code if cls == ErrorClass.TERMINAL else (str(ev.get("code") or "stream_aborted"))
                                can_failover_empty = (
                                    cls == ErrorClass.TERMINAL
                                    and eff_code == "empty_response"
                                    and not emitted_any_delta
                                    and not ev.get("post_delta")
                                    and not account_email
                                    and (attempt_idx + 1) < max_attempts
                                    and empty_failovers_used < empty_failover_budget
                                    and self.accounts.stats()["ready"] > len(tried_emails)
                                )
                                if can_failover_empty:
                                    empty_failovers_used += 1
                                    force_fresh_conv = True
                                    if self.telemetry:
                                        self.telemetry.record_incident({
                                            "kind": "pre_delta_empty_failover",
                                            "code": eff_code,
                                            "account": mask_email(em),
                                            "model": resolved_model,
                                            "message": msg,
                                        })
                                    raise PreDeltaEmptyResponse(msg)
                                if self.telemetry:
                                    self.telemetry.record_incident({
                                        "kind": "terminal_error" if cls == ErrorClass.TERMINAL else "post_delta_abort",
                                        "code": eff_code,
                                        "account": mask_email(em),
                                        "model": resolved_model,
                                        "message": msg,
                                    })
                                raise InfinallTerminalError(msg, error_code=eff_code)
                            if cls == ErrorClass.RATE_LIMIT:
                                raise RateLimitError(msg)
                            raise TransientUpstreamError(msg)
                        elif et_ev in ("done", "run_end") and ev.get("incomplete"):
                            if emitted_any_delta or ev.get("emitted_delta"):
                                msg = f"Stream ended incomplete ({ev.get('reason') or 'stream_incomplete'})."
                                if self.telemetry:
                                    self.telemetry.record_incident({
                                        "kind": "stream_incomplete",
                                        "code": "stream_incomplete",
                                        "account": mask_email(em),
                                        "model": resolved_model,
                                        "message": msg,
                                    })
                                raise InfinallTerminalError(msg, error_code="stream_incomplete")
                            can_failover_inc = (
                                not account_email
                                and (attempt_idx + 1) < max_attempts
                                and inc_failovers_used < inc_failover_budget
                                and self.accounts.stats()["ready"] > len(tried_emails)
                            )
                            if can_failover_inc:
                                inc_failovers_used += 1
                                force_fresh_conv = True
                                if self.telemetry:
                                    self.telemetry.record_incident({
                                        "kind": "pre_delta_incomplete_failover",
                                        "code": "stream_timeout_empty",
                                        "account": mask_email(em),
                                        "model": resolved_model,
                                        "message": str(ev.get("reason") or "no_done_marker"),
                                    })
                                raise TransientUpstreamError(f"Pre-delta stream incomplete ({ev.get('reason') or 'no_done_marker'}).")
                            ev = {**ev, "code": str(ev.get("code") or "stream_timeout_empty")}
                        yield ev
                    self.accounts.reset_rate_limit_strikes(em)
                    return
                except InfinallTerminalError:
                    raise
                except Exception as exc:
                    if emitted_any_delta:
                        # Hard Seal: once ANY text chunk reached caller, NEVER switch accounts or start run #2!
                        raise InfinallTerminalError(f"Post-delta stream failure: {exc}", error_code="stream_aborted") from exc
                    raise

            except InfinallTerminalError:
                # Guard: NEVER switch account, cooldown, or retry on terminal errors
                raise
            except TransientUpstreamError as exc:
                last_transient_err = exc
                if account_email:
                    raise
                continue
            except RateLimitError as exc:
                last_rate_err = exc
                jitter_cap = 0.0 if getattr(exc, "has_server_hint", False) else float(cfg.retry.get("cooldown_jitter_max_sec", 4.0))
                self.accounts.set_cooldown(
                    em,
                    exc.retry_after_sec,
                    jitter_sec=jitter_cap,
                    reason=str(exc)[:100],
                )
                if account_email:
                    raise
                continue
            except AuthExpiredError:
                if account_email:
                    raise
                continue
            finally:
                self.accounts.release_account_busy(em)

        if last_transient_err is not None:
            raise last_transient_err
        if last_rate_err is not None:
            raise last_rate_err
        raise InfinallError("Failed to execute chat across available accounts.")

    def chat(self, message: str, **kwargs: Any) -> Dict[str, Any]:
        cfg = self.cfg_mgr.get(check_reload=True)
        t0 = time.perf_counter()
        text_parts: List[str] = []
        think_parts: List[str] = []
        doc_ids: List[str] = []
        routed_model = resolve_model(cfg, kwargs.get("model"))
        run_id = ""
        conv_id = kwargs.get("conversation_id") or ""
        acc_email = ""
        context_info: Dict[str, Any] = {}
        error_msg = ""
        error_code = ""
        incomplete = False

        for ev in self.chat_stream(message=message, **kwargs):
            et = ev.get("type")
            if et == "run_started":
                run_id = str(ev.get("run_id") or "")
                conv_id = str(ev.get("conversation_id") or conv_id)
                acc_email = str(ev.get("account_email") or "")
            elif et == "model":
                routed_model = str(ev.get("model") or routed_model)
            elif et == "context":
                context_info = ev
            elif et == "documents":
                for d in ev.get("documents") or []:
                    if isinstance(d, dict) and d.get("id"):
                        doc_ids.append(str(d["id"]))
            elif et == "thinking":
                think_parts.append(str(ev.get("text") or ""))
            elif et == "text":
                text_parts.append(str(ev.get("text") or ""))
            elif et == "error":
                error_msg = str(ev.get("message") or ev)
                error_code = str(ev.get("code") or "")
            elif et in ("done", "run_end") and ev.get("incomplete"):
                incomplete = True
                error_code = str(ev.get("code") or error_code or "stream_incomplete")

        if error_msg:
            cls, code = classify_error(
                None,
                error_msg,
                phrases=cfg.terminal_phrases,
                codes=cfg.terminal_codes,
                err_code=error_code,
            )
            if cls == ErrorClass.TERMINAL:
                raise InfinallTerminalError(error_msg, error_code=code)
            raise InfinallError(error_msg)

        if incomplete:
            raise InfinallTerminalError("Stream ended incomplete before completion marker.", error_code=error_code or "stream_incomplete")

        out = {
            "text": "".join(text_parts),
            "thinking": "".join(think_parts),
            "model": routed_model,
            "run_id": run_id,
            "conversation_id": conv_id,
            "doc_ids": doc_ids,
            "context": context_info,
            "account_email": acc_email,
            "elapsed_ms": int((time.perf_counter() - t0) * 1000),
        }
        if self.telemetry:
            self.telemetry.record_turn({
                "kind": "cli_chat",
                "status": "ok",
                "model": routed_model,
                "account": mask_email(acc_email),
                "run_id": run_id,
                "latency_ms": out["elapsed_ms"],
                "reply_chars": len(out["text"]),
            })
        return out

    def sync_models_catalog(self, force: bool = False) -> Dict[str, Any]:
        """
        Additive-only dynamic sync from upstream /api/chat/models -> models_cache,
        infinall_bridge_config.json, and opencode.json (preserving existing entries & user overrides).
        """
        cfg = self.cfg_mgr.get(check_reload=True)
        ms = cfg.models_sync
        if not force and not ms.get("enabled", True):
            return {"ok": True, "skipped": "disabled", "added_bridge": [], "added_opencode": []}

        cache_path = cfg.resolve_path("models_cache_file")
        ttl_sec = float(ms.get("ttl_sec", 3600))
        cache_fresh = False
        if not force and cache_path.is_file():
            try:
                if (time.time() - cache_path.stat().st_mtime) < ttl_sec:
                    cache_fresh = True
            except OSError:
                pass

        chat_models_payload: Dict[str, Any] = {}
        create_models_payload: Dict[str, Any] = {}
        if cache_fresh:
            cached = load_json_safe(cache_path, {})
            if isinstance(cached, dict) and isinstance(cached.get("chat"), dict):
                chat_models_payload = cached["chat"]
                create_models_payload = cached.get("create") if isinstance(cached.get("create"), dict) else {}

        if not chat_models_payload:
            acc = self.accounts.select_account()
            tok = str(acc["access_token"])
            chat_models_payload = self.get_chat_models(tok)
            try:
                create_models_payload = self.get_create_models(tok)
            except Exception:
                old_cache = load_json_safe(cache_path, {})
                create_models_payload = (old_cache.get("create") if isinstance(old_cache, dict) else {}) or {}
            old_meta = load_json_safe(cache_path, {})
            managed_list = list(old_meta.get("managed_opencode_models") or []) if isinstance(old_meta, dict) else []
            atomic_write_json(
                cache_path,
                {
                    "synced_at": now_cairo_str(cfg.tz),
                    "chat": chat_models_payload,
                    "create": create_models_payload,
                    "managed_opencode_models": managed_list,
                },
            )

        filelock_cls = require_filelock()
        added_bridge: List[str] = []
        default_win = int(ms.get("default_window") or 128000)
        cfg_path = self.cfg_mgr.config_path
        with filelock_cls(f"{cfg_path}.lock"):
            raw_cfg = load_json_safe(cfg_path, {})
            if isinstance(raw_cfg, dict) and isinstance(raw_cfg.get("models"), dict):
                comp_scales = raw_cfg.setdefault("compaction", {}).setdefault("per_model_history_scale", {})
                for item in (chat_models_payload.get("models") or []):
                    if not isinstance(item, dict) or item.get("locked"):
                        continue
                    mid = str(item.get("id") or "").strip()
                    if not mid or mid in raw_cfg["models"]:
                        continue
                    raw_cfg["models"][mid] = {
                        "name": str(item.get("name") or mid),
                        "provider": str(item.get("provider") or "Infinall"),
                        "window": default_win,
                        "aliases": [],
                    }
                    if isinstance(comp_scales, dict):
                        comp_scales.setdefault(mid, 1.0)
                    added_bridge.append(mid)
                if added_bridge:
                    validate_config_dict(raw_cfg)
                    atomic_write_json(cfg_path, raw_cfg)
                    self.cfg_mgr.reload_strict()

        cur_cfg = self.cfg_mgr.get(check_reload=True)
        added_opencode: List[str] = []
        updated_opencode: List[str] = []
        pruned_opencode: List[str] = []
        raw_oc = str(ms.get("opencode_config_path") or "").strip()
        prov_id = str(ms.get("opencode_provider_id") or "infinall").strip()
        vis_raw = [str(x).strip() for x in (ms.get("visible_opencode_models") or []) if str(x).strip()]
        visible_set = set(vis_raw)
        effort = str(cur_cfg.defaults["effort"])
        if raw_oc and prov_id:
            oc_path = Path(os.path.expandvars(raw_oc))
            if oc_path.is_file():
                with filelock_cls(f"{oc_path}.lock"):
                    oc_data = load_json_safe(oc_path, {})
                    prov_map = (oc_data.get("provider") or {}).get(prov_id) if isinstance(oc_data, dict) else None
                    oc_models = prov_map.get("models") if isinstance(prov_map, dict) else None
                    if isinstance(oc_models, dict):
                        cache_obj = load_json_safe(cache_path, {})
                        managed = set(cache_obj.get("managed_opencode_models") or []) if isinstance(cache_obj, dict) else set()
                        want_var = {"max": {"reasoningEffort": effort}}
                        if visible_set:
                            for existing_mid in list(oc_models.keys()):
                                if existing_mid not in visible_set:
                                    oc_models.pop(existing_mid, None)
                                    pruned_opencode.append(existing_mid)
                        for mid, meta in cur_cfg.models.items():
                            if visible_set and mid not in visible_set:
                                continue
                            if mid not in oc_models:
                                disp_name = str(meta.get("name") or mid)
                                oc_models[mid] = {
                                    "name": disp_name if f"({prov_id})" in disp_name.lower() else f"{disp_name} ({prov_id.title()})",
                                    "modalities": {"input": ["text"], "output": ["text"]},
                                    "limit": {"context": int(meta.get("window") or default_win), "output": 32000},
                                    "variants": dict(want_var),
                                }
                                added_opencode.append(mid)
                                managed.add(mid)
                            elif (mid in managed or visible_set) and isinstance(oc_models[mid], dict):
                                if mid in managed:
                                    disp_name = str(meta.get("name") or mid)
                                    want_disp = disp_name if f"({prov_id})" in disp_name.lower() else f"{disp_name} ({prov_id.title()})"
                                    if oc_models[mid].get("name") != want_disp:
                                        oc_models[mid]["name"] = want_disp
                                        updated_opencode.append(mid)
                                if oc_models[mid].get("variants") != want_var:
                                    oc_models[mid]["variants"] = dict(want_var)
                                    updated_opencode.append(mid)
                        if visible_set and isinstance(prov_map, dict):
                            ordered_models = {mid: oc_models[mid] for mid in vis_raw if mid in oc_models}
                            for mid, val in oc_models.items():
                                if mid not in ordered_models:
                                    ordered_models[mid] = val
                            if list(ordered_models.keys()) != list(oc_models.keys()):
                                prov_map["models"] = ordered_models
                                updated_opencode.append("_order")
                        if added_opencode or updated_opencode or pruned_opencode:
                            bak_oc = oc_path.with_name(f"{oc_path.name}.bak_infinall_sync")
                            if not bak_oc.exists():
                                shutil.copy2(oc_path, bak_oc)
                            atomic_write_json(oc_path, oc_data)
                            if isinstance(cache_obj, dict) and cache_path.is_file():
                                cache_obj["managed_opencode_models"] = sorted(managed)
                                atomic_write_json(cache_path, cache_obj)

        return {
            "ok": True,
            "cached": cache_fresh,
            "added_bridge": added_bridge,
            "added_opencode": added_opencode,
            "updated_opencode": updated_opencode,
            "pruned_opencode": pruned_opencode,
            "models_count": len(cur_cfg.models),
        }
