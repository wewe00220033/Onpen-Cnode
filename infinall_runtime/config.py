"""Dynamic SSOT ConfigManager with mtime hot-reload, complete validation, and Cairo TZ helpers."""

from __future__ import annotations

import base64
import copy
import json
import os
import re
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .contracts import InfinallConfigError, ModePolicyContract

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = BASE_DIR / "infinall_bridge_config.json"

_ALLOWED_EFFORTS = {"low", "medium", "high", "xhigh", "max"}
_REQ_ENDPOINTS = (
    "app_base", "api_base", "impersonate", "user_agent", "auth_methods", "auth_identify",
    "auth_verify", "auth_refresh", "chat_run", "chat_events", "chat_models",
    "create_models", "memory", "user_me", "credits_balance", "referral", "timezone",
)
_REQ_PATHS = (
    "accounts_file", "cooldowns_file", "models_cache_file", "chat_history_file",
    "shared_markers_file", "bridge_log_file", "turn_logs_file", "incidents_file",
    "telemetry_totals_file", "pid_file", "tempmail_dir", "tempmail_providers",
)
_REQ_COMPACTION_INTS = (
    "keep_recent_turns", "max_history_chars_standard", "max_history_chars_compact",
    "truncate_threshold_chars", "truncate_head_chars", "truncate_tail_chars",
)


def get_zone(tz_name: str) -> ZoneInfo:
    if not isinstance(tz_name, str) or not tz_name.strip():
        raise InfinallConfigError(f"Invalid timezone '{tz_name}'")
    try:
        return ZoneInfo(tz_name.strip())
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise InfinallConfigError(
            f"Timezone '{tz_name}' not found or malformed (install 'tzdata' package cleanly)."
        ) from exc


def format_cairo_epoch(epoch: Optional[int], tz_name: str = "Africa/Cairo") -> str:
    if not epoch:
        return "-"
    dt = datetime.fromtimestamp(int(epoch), tz=get_zone(tz_name))
    offset = dt.utcoffset() or timedelta(0)
    hours = int(offset.total_seconds() // 3600)
    sign = "+" if hours >= 0 else ""
    return dt.strftime(f"%Y-%m-%d %H:%M:%S UTC{sign}{hours}")


def now_cairo_str(tz_name: str = "Africa/Cairo") -> str:
    return format_cairo_epoch(int(time.time()), tz_name=tz_name)


def now_cairo_iso(tz_name: str = "Africa/Cairo") -> str:
    return datetime.now(get_zone(tz_name)).isoformat()


def decode_jwt_payload(token: str) -> Dict[str, Any]:
    if not token or token.count(".") < 2:
        return {}
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        return json.loads(base64.urlsafe_b64decode(part.encode("ascii")).decode("utf-8"))
    except Exception:
        return {}


def mask_token(token: str) -> str:
    if not token:
        return "(none)"
    return token if len(token) <= 18 else f"{token[:10]}...{token[-6:]}"


def mask_email(email: Optional[str]) -> str:
    s = str(email or "").strip()
    if not s or "@" not in s:
        return s
    local, domain = s.split("@", 1)
    prefix = local[:2] if len(local) > 2 else local[:1]
    return f"{prefix}***@{domain}"


def redact_secrets(text: str) -> str:
    s = str(text or "")
    s = re.sub(r"eyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]*", "<JWT_REDACTED>", s)
    s = re.sub(r"(refresh_token=)[^;\s\"']+", r"\1<REDACTED>", s, flags=re.I)
    s = re.sub(r"(Bearer\s+)[A-Za-z0-9._-]+", r"\1<REDACTED>", s, flags=re.I)
    return s


def load_json_safe(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def require_filelock() -> Any:
    try:
        from filelock import FileLock
        return FileLock
    except ImportError as exc:
        raise InfinallConfigError(
            "Mandatory dependency 'filelock' is missing; refusing unlocked account operations."
        ) from exc


def validate_config_dict(raw: Any) -> Dict[str, Any]:
    """Validate structure, types, model catalog integrity, timezone, and council references."""
    if not isinstance(raw, dict):
        raise InfinallConfigError("Config root must be a JSON object.")

    for req_sec in ("server", "endpoints", "paths", "defaults", "retry", "timeouts", "compaction", "models", "council_presets"):
        if req_sec not in raw or not isinstance(raw[req_sec], dict):
            raise InfinallConfigError(f"Missing or invalid config section '{req_sec}'.")

    srv = raw["server"]
    port = srv.get("port")
    if not isinstance(port, int) or isinstance(port, bool) or not (1 <= port <= 65535):
        raise InfinallConfigError(f"Invalid server.port={port!r}; must be integer 1..65535.")
    if not isinstance(srv.get("host"), str) or not srv["host"].strip():
        raise InfinallConfigError("server.host must be a non-empty string.")

    ep = raw["endpoints"]
    for ek in _REQ_ENDPOINTS:
        if not isinstance(ep.get(ek), str) or not ep[ek].strip():
            raise InfinallConfigError(f"Missing or invalid endpoints.{ek}.")

    paths = raw["paths"]
    for pk in _REQ_PATHS:
        if pk not in paths or not paths[pk]:
            raise InfinallConfigError(f"Missing paths.{pk}.")
    if not isinstance(paths["tempmail_providers"], list) or not paths["tempmail_providers"]:
        raise InfinallConfigError("paths.tempmail_providers must be a non-empty list.")

    models = raw["models"]
    if not models:
        raise InfinallConfigError("models catalog cannot be empty.")

    defs = raw["defaults"]
    def_model = defs.get("model")
    if not isinstance(def_model, str) or def_model not in models:
        raise InfinallConfigError(f"defaults.model={def_model!r} must exist in models catalog.")
    tz_val = defs.get("timezone")
    if not isinstance(tz_val, str) or not tz_val.strip():
        raise InfinallConfigError("defaults.timezone must be a non-empty string.")
    get_zone(tz_val)

    for bkey in ("thinking", "web_search", "allow_research_mode", "autoreg_enabled"):
        if not isinstance(defs.get(bkey), bool):
            raise InfinallConfigError(f"defaults.{bkey} must be boolean.")
    for obkey in ("memory_enabled", "auto_skills_enabled", "stream_thinking_status"):
        if obkey in defs and not isinstance(defs.get(obkey), bool):
            raise InfinallConfigError(f"defaults.{obkey} must be boolean.")
    if str(defs.get("effort") or "").lower() not in _ALLOWED_EFFORTS:
        raise InfinallConfigError(f"defaults.effort must be one of {sorted(_ALLOWED_EFFORTS)}.")
    min_pool = defs.get("min_pool_size")
    if not isinstance(min_pool, int) or isinstance(min_pool, bool) or min_pool < 0:
        raise InfinallConfigError("defaults.min_pool_size must be a non-negative integer.")
    if not isinstance(defs.get("strip_system_tags"), list):
        raise InfinallConfigError("defaults.strip_system_tags must be a list.")

    retry = raw["retry"]
    for rk in ("max_account_attempts", "max_stream_reconnects", "default_rate_limit_cooldown_sec", "otp_timeout_sec", "max_referrals_per_account"):
        val = retry.get(rk)
        if not isinstance(val, int) or isinstance(val, bool) or val < 0:
            raise InfinallConfigError(f"retry.{rk} must be a non-negative integer.")
    for rf in ("reconnect_backoff_sec", "batch_signup_delay_sec"):
        val = retry.get(rf)
        if not isinstance(val, (int, float)) or isinstance(val, bool) or val < 0:
            raise InfinallConfigError(f"retry.{rf} must be a non-negative number.")
    for ork in (
        "duplicate_block_cooldown_sec",
        "incomplete_retry_shield_sec",
        "max_blocked_roots",
        "max_blocked_hashes_per_root",
        "pre_delta_rollover_failovers",
        "pre_delta_empty_failovers",
        "pre_delta_incomplete_failovers",
        "headerless_rate_limit_cooldown_sec",
        "refresh_headerless_cooldown_sec",
        "max_events_429_retries",
        "refresh_min_interval_sec",
        "cooldown_jitter_max_sec",
        "max_inline_pool_wait_sec",
        "repair_429_wait_cap_sec",
    ):
        if ork in retry:
            val = retry.get(ork)
            if not isinstance(val, (int, float)) or isinstance(val, bool) or val < 0:
                raise InfinallConfigError(f"retry.{ork} must be a non-negative number.")
    if "run_status_probe_interval" in retry:
        rsp = retry.get("run_status_probe_interval")
        if not isinstance(rsp, int) or isinstance(rsp, bool) or rsp < 1:
            raise InfinallConfigError("retry.run_status_probe_interval must be an integer >= 1.")
    for rlk in ("events_429_backoff_sec", "chat_429_inline_delays_sec", "refresh_429_inline_delays_sec"):
        if rlk in retry:
            arr = retry.get(rlk)
            if (
                not isinstance(arr, list)
                or not arr
                or any(not isinstance(x, (int, float)) or isinstance(x, bool) or x < 0 for x in arr)
            ):
                raise InfinallConfigError(f"retry.{rlk} must be a non-empty list of non-negative numbers.")

    tmo = raw["timeouts"]
    for tk in ("default_sec", "stream_sec", "auth_sec", "meta_sec", "sse_keepalive_sec", "token_expiry_buffer_sec"):
        val = tmo.get(tk)
        if not isinstance(val, (int, float)) or isinstance(val, bool) or val <= 0:
            raise InfinallConfigError(f"timeouts.{tk} must be positive number.")
    for otk in ("graceful_drain_sec", "http_keep_alive_sec", "graceful_shutdown_sec", "drain_buffer_sec"):
        if otk in tmo:
            val = tmo.get(otk)
            if not isinstance(val, (int, float)) or isinstance(val, bool) or val <= 0:
                raise InfinallConfigError(f"timeouts.{otk} must be positive number.")

    comp = raw["compaction"]
    for ck in _REQ_COMPACTION_INTS:
        val = comp.get(ck)
        if not isinstance(val, int) or isinstance(val, bool) or val <= 0:
            raise InfinallConfigError(f"compaction.{ck} must be a positive integer.")
    if not isinstance(comp.get("titling_max_tokens"), list):
        raise InfinallConfigError("compaction.titling_max_tokens must be a list of integers.")
    for ock in ("max_history_chars_handoff", "older_tool_max_chars", "keep_recent_full_tools", "middle_ledger_max_chars", "preserve_recent_tool_chars", "anchor_max_chars", "pinned_goal_max_chars", "structured_plan_max_chars", "structured_plan_pinned_max_chars"):
        if ock in comp:
            val = comp.get(ock)
            if not isinstance(val, int) or isinstance(val, bool) or val <= 0:
                raise InfinallConfigError(f"compaction.{ock} must be a positive integer.")
    for nck in ("read_loop_max_consecutive_turns", "read_loop_duplicate_threshold"):
        if nck in comp:
            val = comp.get(nck)
            if not isinstance(val, int) or isinstance(val, bool) or val < 0:
                raise InfinallConfigError(f"compaction.{nck} must be a non-negative integer.")
    if "structured_plan_history_ratio" in comp:
        val = comp.get("structured_plan_history_ratio")
        if not isinstance(val, (int, float)) or isinstance(val, bool) or not (0 < float(val) <= 1.0):
            raise InfinallConfigError("compaction.structured_plan_history_ratio must be a number in (0, 1].")
    if "rollover_step_chars" in comp:
        val = comp.get("rollover_step_chars")
        if not isinstance(val, int) or isinstance(val, bool) or val <= 0:
            raise InfinallConfigError("compaction.rollover_step_chars must be a positive integer.")
    if "rollover_step_ratio" in comp:
        val = comp.get("rollover_step_ratio")
        if not isinstance(val, (int, float)) or isinstance(val, bool) or val <= 0:
            raise InfinallConfigError("compaction.rollover_step_ratio must be a positive number.")
    if "per_model_history_chars" in comp:
        pm = comp.get("per_model_history_chars")
        if not isinstance(pm, dict) or any(not isinstance(v, int) or isinstance(v, bool) or v <= 0 for v in pm.values()):
            raise InfinallConfigError("compaction.per_model_history_chars must map model names to positive integers.")
    if "per_model_history_scale" in comp:
        ps = comp.get("per_model_history_scale")
        if not isinstance(ps, dict) or any(not isinstance(v, (int, float)) or isinstance(v, bool) or v <= 0 for v in ps.values()):
            raise InfinallConfigError("compaction.per_model_history_scale must map model names to positive numbers.")

    for pname, pcfg in raw["council_presets"].items():
        if not isinstance(pcfg, dict):
            raise InfinallConfigError(f"council_presets.{pname} must be an object.")
        members = pcfg.get("members")
        chair = pcfg.get("chairman")
        if not isinstance(members, list) or not members:
            raise InfinallConfigError(f"council_presets.{pname}.members must be a non-empty list.")
        for mid in members:
            if mid not in models:
                raise InfinallConfigError(f"council_presets.{pname} member '{mid}' not in models catalog.")
        if not isinstance(chair, str) or chair not in models:
            raise InfinallConfigError(f"council_presets.{pname}.chairman '{chair}' not in models catalog.")
        for fnk in ("member_timeout_sec", "chairman_timeout_sec", "stream_keepalive_sec"):
            if fnk in pcfg:
                fv = pcfg.get(fnk)
                if not isinstance(fv, (int, float)) or isinstance(fv, bool) or fv <= 0:
                    raise InfinallConfigError(f"council_presets.{pname}.{fnk} must be positive number.")
        for ink in ("member_reply_max_chars_for_chairman", "history_member_digest_chars", "quorum_min_members"):
            if ink in pcfg:
                iv = pcfg.get(ink)
                if not isinstance(iv, int) or isinstance(iv, bool) or iv <= 0:
                    raise InfinallConfigError(f"council_presets.{pname}.{ink} must be positive integer.")
        if "readonly_tools" in pcfg:
            rt = pcfg.get("readonly_tools")
            if not isinstance(rt, list) or any(not isinstance(x, str) or not x.strip() for x in rt):
                raise InfinallConfigError(f"council_presets.{pname}.readonly_tools must be a list of strings.")
        if "peer_review" in pcfg:
            pr = str(pcfg.get("peer_review") or "").strip().lower()
            if pr not in ("off", "on", "auto"):
                raise InfinallConfigError(f"council_presets.{pname}.peer_review must be 'off', 'on', or 'auto'.")
        if "history_mode" in pcfg:
            hm = str(pcfg.get("history_mode") or "").strip().lower()
            if hm not in ("site", "local"):
                raise InfinallConfigError(f"council_presets.{pname}.history_mode must be 'site' or 'local'.")
        if "history_stage1_mode" in pcfg:
            s1m = str(pcfg.get("history_stage1_mode") or "").strip().lower()
            if s1m not in ("drop", "digest", "full"):
                raise InfinallConfigError(f"council_presets.{pname}.history_stage1_mode must be 'drop', 'digest', or 'full'.")
        if "history_stage2_mode" in pcfg:
            s2m = str(pcfg.get("history_stage2_mode") or "").strip().lower()
            if s2m not in ("drop", "rankings_only", "digest", "full"):
                raise InfinallConfigError(f"council_presets.{pname}.history_stage2_mode must be 'drop', 'rankings_only', 'digest', or 'full'.")
        if "history_final_mode" in pcfg:
            fm = str(pcfg.get("history_final_mode") or "").strip().lower()
            if fm not in ("full", "digest"):
                raise InfinallConfigError(f"council_presets.{pname}.history_final_mode must be 'full' or 'digest'.")

    if "prompt_isolation" in raw:
        pi = raw.get("prompt_isolation")
        if not isinstance(pi, dict):
            raise InfinallConfigError("prompt_isolation must be a JSON object.")
        if "enabled" in pi and not isinstance(pi.get("enabled"), bool):
            raise InfinallConfigError("prompt_isolation.enabled must be boolean.")
        for bpk in ("sync_account_settings", "wipe_server_memory"):
            if bpk in pi and not isinstance(pi.get(bpk), bool):
                raise InfinallConfigError(f"prompt_isolation.{bpk} must be boolean.")
        for sk in (
            "workspace_map_tag",
            "handoff_tag",
            "default_title",
            "environment_scope_directive",
            "tool_bridge_clarification",
            "assistant_ack_tools",
            "assistant_ack_chat",
        ):
            if sk in pi and not isinstance(pi.get(sk), str):
                raise InfinallConfigError(f"prompt_isolation.{sk} must be a string.")

    ms_raw = raw.get("models_sync")
    if isinstance(ms_raw, dict) and "visible_opencode_models" in ms_raw:
        vis = ms_raw.get("visible_opencode_models")
        if not isinstance(vis, list) or any(not isinstance(x, str) or not x.strip() for x in vis):
            raise InfinallConfigError("models_sync.visible_opencode_models must be a list of non-empty strings.")

    if "context_guard" in raw:
        cg = raw.get("context_guard")
        if not isinstance(cg, dict):
            raise InfinallConfigError("context_guard must be a JSON object.")
        for bck in ("enabled", "shadow_mode", "fail_closed"):
            if bck in cg and not isinstance(cg.get(bck), bool):
                raise InfinallConfigError(f"context_guard.{bck} must be boolean.")
        for ick in ("safety_reserve_chars", "protocol_overhead_chars", "hard_ceiling_chars"):
            if ick in cg:
                iv = cg.get(ick)
                if not isinstance(iv, int) or isinstance(iv, bool) or iv < 0:
                    raise InfinallConfigError(f"context_guard.{ick} must be a non-negative integer.")
        if "chars_per_token_safe" in cg:
            cpt = cg.get("chars_per_token_safe")
            if not isinstance(cpt, (int, float)) or isinstance(cpt, bool) or cpt <= 0:
                raise InfinallConfigError("context_guard.chars_per_token_safe must be a positive number.")
        if "warning_ratio" in cg:
            wr = cg.get("warning_ratio")
            if not isinstance(wr, (int, float)) or isinstance(wr, bool) or not (0 < float(wr) <= 1.0):
                raise InfinallConfigError("context_guard.warning_ratio must be a number in (0, 1].")
        if "per_model_safe_ceiling_chars" in cg:
            pmsc = cg.get("per_model_safe_ceiling_chars")
            if not isinstance(pmsc, dict) or any(not isinstance(v, int) or isinstance(v, bool) or v <= 0 for v in pmsc.values()):
                raise InfinallConfigError("context_guard.per_model_safe_ceiling_chars must map model names to positive integers.")

    if "plan_store" in raw:
        ps_cfg = raw.get("plan_store")
        if not isinstance(ps_cfg, dict):
            raise InfinallConfigError("plan_store must be a JSON object.")
        for bpk in ("enabled", "auto_reinject"):
            if bpk in ps_cfg and not isinstance(ps_cfg.get(bpk), bool):
                raise InfinallConfigError(f"plan_store.{bpk} must be boolean.")
        if "dir" in ps_cfg and (not isinstance(ps_cfg.get("dir"), str) or not ps_cfg["dir"].strip()):
            raise InfinallConfigError("plan_store.dir must be a non-empty string.")
        for ipk in ("max_revisions", "retention_days"):
            if ipk in ps_cfg:
                iv = ps_cfg.get(ipk)
                if not isinstance(iv, int) or isinstance(iv, bool) or iv <= 0:
                    raise InfinallConfigError(f"plan_store.{ipk} must be a positive integer.")

    if "pool_prewarm" in raw:
        pw = raw.get("pool_prewarm")
        if not isinstance(pw, dict):
            raise InfinallConfigError("pool_prewarm must be a JSON object.")
        for bpw in ("enabled", "busy_first_ordering"):
            if bpw in pw and not isinstance(pw.get(bpw), bool):
                raise InfinallConfigError(f"pool_prewarm.{bpw} must be boolean.")
        for ipw in ("ready_target", "target_pool_size", "refresh_per_cycle"):
            if ipw in pw:
                iv = pw.get(ipw)
                if not isinstance(iv, int) or isinstance(iv, bool) or iv < 0:
                    raise InfinallConfigError(f"pool_prewarm.{ipw} must be a non-negative integer.")
        for npw in (
            "prewarm_interval_sec",
            "startup_delay_sec",
            "refresh_ahead_sec",
            "registration_spacing_sec",
            "cooldown_escalation_window_sec",
            "cooldown_max_sec",
            "transient_refresh_cooldown_sec",
            "transient_to_revoked_window_sec",
        ):
            if npw in pw:
                nv = pw.get(npw)
                if not isinstance(nv, (int, float)) or isinstance(nv, bool) or nv < 0:
                    raise InfinallConfigError(f"pool_prewarm.{npw} must be a non-negative number.")
        if "prewarm_interval_sec" in pw and float(pw["prewarm_interval_sec"]) <= 0:
            raise InfinallConfigError("pool_prewarm.prewarm_interval_sec must be positive.")

    return copy.deepcopy(raw)


@dataclass(frozen=True)
class BridgeConfig:
    """Validated immutable snapshot loaded from infinall_bridge_config.json + shared markers."""

    base_dir: Path
    raw: Dict[str, Any]
    terminal_codes: Tuple[str, ...]
    terminal_phrases: Tuple[str, ...]
    default_empty_message: str

    @property
    def server(self) -> Dict[str, Any]:
        return self.raw["server"]

    @property
    def endpoints(self) -> Dict[str, Any]:
        return self.raw["endpoints"]

    @property
    def defaults(self) -> Dict[str, Any]:
        return self.raw["defaults"]

    @property
    def retry(self) -> Dict[str, Any]:
        return self.raw["retry"]

    @property
    def timeouts(self) -> Dict[str, Any]:
        return self.raw["timeouts"]

    @property
    def compaction(self) -> Dict[str, Any]:
        return self.raw["compaction"]

    @property
    def context_guard(self) -> Dict[str, Any]:
        return dict(self.raw.get("context_guard") or {})

    @property
    def plan_store(self) -> Dict[str, Any]:
        return dict(self.raw.get("plan_store") or {})

    @property
    def pool_prewarm(self) -> Dict[str, Any]:
        return dict(self.raw.get("pool_prewarm") or {})

    @property
    def models(self) -> Dict[str, Dict[str, Any]]:
        return self.raw["models"]

    @property
    def image_models(self) -> Tuple[str, ...]:
        return tuple(self.raw.get("image_models") or ())

    @property
    def council_presets(self) -> Dict[str, Dict[str, Any]]:
        return self.raw["council_presets"]

    @property
    def telemetry(self) -> Dict[str, Any]:
        return self.raw.get("telemetry") or {}

    @property
    def models_sync(self) -> Dict[str, Any]:
        return self.raw.get("models_sync") or {}

    @property
    def prompt_isolation(self) -> Dict[str, Any]:
        return self.raw.get("prompt_isolation") or {}

    @property
    def tz(self) -> str:
        return str(self.defaults["timezone"])

    def resolve_path(self, key: str) -> Path:
        raw_p = str(self.raw["paths"][key])
        p = Path(os.path.expandvars(raw_p))
        return p if p.is_absolute() else (self.base_dir / p)

    def session_file_path(self) -> Path:
        raw_p = str(self.raw.get("paths", {}).get("sessions_file") or "infinall_sessions.json")
        p = Path(os.path.expandvars(raw_p))
        return p if p.is_absolute() else (self.base_dir / p)

    def shield_settings(self) -> Dict[str, Any]:
        r = self.retry
        return {
            "duplicate_block_cooldown_sec": float(r.get("duplicate_block_cooldown_sec", 60)),
            "incomplete_retry_shield_sec": float(r.get("incomplete_retry_shield_sec", 12)),
            "max_blocked_roots": int(r.get("max_blocked_roots", 500)),
            "max_blocked_hashes_per_root": int(r.get("max_blocked_hashes_per_root", 50)),
        }

    def history_char_budget(
        self,
        model_id: str,
        *,
        is_compaction: bool = False,
        is_handoff: bool = False,
    ) -> Tuple[int, int]:
        """Return (active_history_chars_budget, standard_rollover_threshold) scaled cleanly by model window."""
        c = self.compaction
        base_std = int(c["max_history_chars_standard"])
        per_map = c.get("per_model_history_chars") or {}
        scale_map = c.get("per_model_history_scale") or {}
        if model_id in per_map:
            std = int(per_map[model_id])
        elif model_id in scale_map:
            std = max(200, int(base_std * float(scale_map[model_id])))
        else:
            std = base_std
        if is_compaction:
            comp_ratio = float(c["max_history_chars_compact"]) / max(1, base_std)
            return min(std, max(200, int(std * comp_ratio))), std
        if is_handoff:
            hoff_raw = int(c.get("max_history_chars_handoff") or base_std)
            hoff_ratio = float(hoff_raw) / max(1, base_std)
            return min(std, max(200, int(std * hoff_ratio))), std
        return std, std

    def endpoint_url(self, key: str, base_key: str = "app_base", **fmt: Any) -> str:
        path_tpl = str(self.endpoints[key])
        if path_tpl.startswith(("http://", "https://")):
            return path_tpl.format(**fmt) if fmt else path_tpl
        base = str(self.endpoints[base_key]).rstrip("/")
        rel = path_tpl.format(**fmt) if fmt else path_tpl
        return f"{base}{rel}"

    def mode_policy(self) -> ModePolicyContract:
        d = self.defaults
        return ModePolicyContract(
            thinking=bool(d["thinking"]),
            effort=str(d["effort"]).lower(),
            web_search=bool(d["web_search"]),
            allow_research_mode=bool(d["allow_research_mode"]),
            memory_enabled=bool(d.get("memory_enabled", True)),
            autoreg_enabled=bool(d["autoreg_enabled"]),
            timezone=self.tz,
        )

    def to_compat_dict(self) -> Dict[str, Any]:
        d = self.defaults
        c = self.compaction
        return {
            "host": str(self.server["host"]),
            "port": int(self.server["port"]),
            "thinking": bool(d["thinking"]),
            "effort": str(d["effort"]),
            "web_search": bool(d["web_search"]),
            "allow_research_mode": bool(d["allow_research_mode"]),
            "memory_enabled": bool(d.get("memory_enabled", True)),
            "autoreg_enabled": bool(d["autoreg_enabled"]),
            "min_pool_size": int(d["min_pool_size"]),
            "compact_keep_recent_turns": int(c["keep_recent_turns"]),
            "max_history_chars_standard": int(c["max_history_chars_standard"]),
            "max_history_chars_compact": int(c["max_history_chars_compact"]),
            "strip_system_tags": list(d["strip_system_tags"]),
            "terminal_error_markers": list(self.terminal_phrases),
            "terminal_codes": list(self.terminal_codes),
            "council_deep": dict(self.council_presets.get("council-deep") or {}),
            "council": dict(self.council_presets.get("council") or {}),
        }

    def council_history_policies(self) -> Dict[str, Dict[str, Any]]:
        """Build per-mode & per-preset history compaction policies from council_presets."""
        out: Dict[str, Dict[str, Any]] = {}
        for pname, pcfg in (self.council_presets or {}).items():
            if not isinstance(pcfg, dict):
                continue
            orch = str(pcfg.get("orchestration") or "").strip().lower()
            h_mode = str(pcfg.get("history_mode") or ("local" if orch == "local" else "site")).strip().lower()
            default_s1 = "digest" if h_mode == "local" else "drop"
            default_s2 = "full" if h_mode == "local" else "drop"
            default_cap = 2000 if h_mode == "local" else 400
            pol = {
                "preset": pname,
                "history_mode": h_mode,
                "stage1_mode": str(pcfg.get("history_stage1_mode") or default_s1).strip().lower(),
                "stage2_mode": str(pcfg.get("history_stage2_mode") or default_s2).strip().lower(),
                "final_mode": str(pcfg.get("history_final_mode") or "full").strip().lower(),
                "member_digest_chars": int(pcfg.get("history_member_digest_chars") or default_cap),
                "marker": str(pcfg.get("council_marker") or "<!-- infinall-council:v1 -->").strip(),
            }
            out[pname] = pol
            if h_mode and h_mode not in out:
                out[h_mode] = pol
        return out


class ConfigManager:
    """Thread-safe hot-reloading manager backed by infinall_bridge_config.json + shared markers."""

    def __init__(self, config_path: Path = DEFAULT_CONFIG_PATH) -> None:
        self.config_path = Path(config_path)
        self.base_dir = self.config_path.parent
        self._lock = threading.RLock()
        self._mtime: Optional[float] = None
        self._markers_mtime: Optional[float] = None
        self.last_reload_error: Optional[str] = None
        self._cfg: BridgeConfig = self._load_strict()

    def _load_strict(self) -> BridgeConfig:
        if not self.config_path.is_file():
            raise InfinallConfigError(f"Config file not found: {self.config_path}")
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise InfinallConfigError(f"Invalid JSON in {self.config_path}: {exc}") from exc

        validated = validate_config_dict(raw)
        env_port = os.environ.get("INFINALL_BRIDGE_PORT")
        if env_port is not None:
            try:
                p_int = int(env_port)
            except ValueError as exc:
                raise InfinallConfigError(f"Invalid INFINALL_BRIDGE_PORT={env_port!r}") from exc
            validated["server"]["port"] = p_int
            validate_config_dict(validated)

        markers_path = Path(os.path.expandvars(str(validated["paths"]["shared_markers_file"])))
        if not markers_path.is_absolute():
            markers_path = self.base_dir / markers_path
        if not markers_path.is_file():
            raise InfinallConfigError(f"Shared markers file not found: {markers_path}")
        try:
            markers_raw = json.loads(markers_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise InfinallConfigError(f"Invalid JSON in {markers_path}: {exc}") from exc

        phrases = tuple(str(x).lower() for x in (markers_raw.get("terminal_phrases") or []) if str(x).strip())
        codes = tuple(str(x).lower() for x in (markers_raw.get("terminal_codes") or []) if str(x).strip())
        def_empty = str(markers_raw.get("default_empty_message") or "").strip()
        if not def_empty:
            raise InfinallConfigError(f"Missing default_empty_message in {markers_path}")

        self._mtime = self.config_path.stat().st_mtime
        self._markers_mtime = markers_path.stat().st_mtime
        return BridgeConfig(
            base_dir=self.base_dir,
            raw=validated,
            terminal_codes=codes,
            terminal_phrases=phrases,
            default_empty_message=def_empty,
        )

    def get(self, check_reload: bool = False) -> BridgeConfig:
        with self._lock:
            if check_reload:
                try:
                    m_cfg = self.config_path.stat().st_mtime
                    m_mrk = self._cfg.resolve_path("shared_markers_file").stat().st_mtime
                    if m_cfg != self._mtime or m_mrk != self._markers_mtime:
                        self._cfg = self._load_strict()
                        self.last_reload_error = None
                except Exception as exc:
                    self.last_reload_error = str(exc)
            return self._cfg

    def reload_strict(self) -> BridgeConfig:
        """Reload explicitly; on error preserves previous valid snapshot and records error."""
        with self._lock:
            try:
                new_cfg = self._load_strict()
                self._cfg = new_cfg
                self.last_reload_error = None
                return new_cfg
            except Exception as exc:
                self.last_reload_error = str(exc)
                raise
