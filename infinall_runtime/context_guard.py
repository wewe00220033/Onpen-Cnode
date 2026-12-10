"""Lightweight, Fail-Open workspace root discovery & secret-safe Repo-Map builder."""

from __future__ import annotations

import ast
import fnmatch
import json
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .config import redact_secrets

_SYS_CWD_RE = re.compile(r"(?im)^\s*(?:Working directory|cwd)\s*:\s*(.+?)\s*$")
_HEADER_ROOT_RE = re.compile(r"(?im)^(?:#\s*root|Workspace)\s*:\s*(.+?)\s*$")
_WIN_PATH_RE = re.compile(r"(?i)(?:file:///)?([A-Za-z]:[\\/][^\s\"'`<>|*?\r\n]+)")
_JS_SYM_RE = re.compile(
    r"^\s*(?:export\s+)?(?:async\s+)?(?:function\s+([A-Za-z_$][\w$]*)|class\s+([A-Za-z_$][\w$]*)|const\s+([A-Za-z_$][\w$]*)\s*=)"
)

DEFAULT_SKIP_DIRS = frozenset({
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    "env", "dist", "build", ".next", ".nuxt", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", ".har_cache", "backups", "backup", "tmp", "temp", "logs",
})

DEFAULT_SENSITIVE_GLOBS = (
    ".env", ".env.*", "*.jsonl", "*.log", "*.bak*", "*.db", "*.sqlite*", "*.har",
    "*.asar", "*.pyc", "*.pyo", "*accounts*.json", "*secret*", "*token*", "*cookie*",
    "*credentials*", "*.pem", "*.key",
)

SOURCE_EXTS = frozenset({".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".json", ".md", ".bat", ".cmd", ".ps1"})


def _is_too_broad_root(cand: Path) -> bool:
    try:
        res = cand.resolve()
    except OSError:
        return True
    if res.parent == res:
        return True
    if res == Path.home().resolve():
        return True
    low = str(res).lower().rstrip("\\/")
    return low in ("c:\\windows", "c:\\program files", "c:\\program files (x86)", "/usr", "/etc", "/var")


def discover_workspace_root(conv_msgs: List[dict], raw_sys: str) -> Optional[Path]:
    """Safely infer project root from system CWD or prompt paths without escaping into drive/home roots."""
    for pat, source in ((_SYS_CWD_RE, raw_sys), (_HEADER_ROOT_RE, raw_sys)):
        m = pat.search(source or "")
        if m:
            raw = m.group(1).strip().strip("\"'")
            try:
                p = Path(raw).resolve(strict=True)
                if p.is_dir() and not _is_too_broad_root(p):
                    return p
            except OSError:
                pass

    for msg in reversed(conv_msgs[-4:]):
        content = msg.get("content", "")
        txt = content if isinstance(content, str) else str(content)
        for m in _WIN_PATH_RE.finditer(txt):
            raw = m.group(1).rstrip(".,;:)]}'\"")
            try:
                p = Path(raw)
                cand = p if p.is_dir() else p.parent
                if cand.is_dir() and not _is_too_broad_root(cand):
                    return cand.resolve()
            except OSError:
                continue
    return None


def _matches_any(rel_posix: str, name: str, globs: Iterable[str]) -> bool:
    low_rel = rel_posix.lower()
    low_name = name.lower()
    for g in globs:
        pat = g.lower()
        if fnmatch.fnmatch(low_name, pat) or fnmatch.fnmatch(low_rel, pat):
            return True
    return False


def _load_ignore_patterns(root: Path) -> Tuple[set[str], List[str]]:
    dirs = set(DEFAULT_SKIP_DIRS)
    globs = list(DEFAULT_SENSITIVE_GLOBS)
    for fn in (".infinallignore", ".gitignore"):
        ig = root / fn
        if not ig.is_file():
            continue
        try:
            for ln in ig.read_text(encoding="utf-8", errors="replace").splitlines():
                s = ln.strip()
                if not s or s.startswith("#") or s.startswith("!"):
                    continue
                if s.endswith("/"):
                    dirs.add(s.rstrip("/").lstrip("/"))
                else:
                    globs.append(s.lstrip("/"))
        except OSError:
            continue
    return dirs, globs


def _extract_symbols(path: Path, max_syms: int = 8) -> List[str]:
    suf = path.suffix.lower()
    if suf not in (".py", ".js", ".mjs", ".cjs", ".ts", ".tsx"):
        return []
    try:
        if path.stat().st_size > 180_000:
            return []
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    syms: List[str] = []
    if suf == ".py":
        try:
            tree = ast.parse(text)
            for node in tree.body:
                if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    syms.append(f"{'class' if isinstance(node, ast.ClassDef) else 'def'} {node.name}")
                if len(syms) >= max_syms:
                    break
            return syms
        except SyntaxError:
            pass

    for ln in text.splitlines()[:220]:
        m = _JS_SYM_RE.match(ln)
        if m:
            nm = m.group(1) or m.group(2) or m.group(3)
            if nm:
                syms.append(nm)
        if len(syms) >= max_syms:
            break
    return syms


def build_workspace_overview(
    workspace_root: Path,
    *,
    max_chars: int = 4200,
    max_files: int = 80,
    map_tag: str = "WORKSPACE_MAP",
) -> str:
    """Build a compact, secret-safe <WORKSPACE_MAP> block; Fail-Open returns '' on error."""
    tag = re.sub(r"[^A-Za-z0-9_]", "", str(map_tag or "WORKSPACE_MAP")) or "WORKSPACE_MAP"
    try:
        if not workspace_root or not workspace_root.is_dir() or _is_too_broad_root(workspace_root):
            return ""
        skip_dirs, skip_globs = _load_ignore_patterns(workspace_root)
        collected: List[Tuple[int, str, Path]] = []

        for dirpath, dirnames, filenames in os.walk(workspace_root):
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in skip_dirs and not d.startswith(".backup") and not _matches_any(d, d, skip_globs)
            )
            rel_dir = Path(dirpath).relative_to(workspace_root)
            depth = 0 if str(rel_dir) == "." else len(rel_dir.parts)
            if depth > 4:
                dirnames[:] = []
                continue

            for fn in sorted(filenames):
                full = Path(dirpath) / fn
                rel_posix = (rel_dir / fn).as_posix() if str(rel_dir) != "." else fn
                if _matches_any(rel_posix, fn, skip_globs):
                    continue
                if full.suffix.lower() not in SOURCE_EXTS and fn not in ("README", "Makefile", "Dockerfile"):
                    continue
                collected.append((depth, rel_posix, full))
                if len(collected) >= max_files * 3:
                    break
            if len(collected) >= max_files * 3:
                break

        if not collected:
            return ""

        collected.sort(key=lambda item: (item[0], 0 if item[2].suffix in (".py", ".ts", ".js", ".mjs") else 1, item[1]))
        lines: List[str] = [
            f"<{tag} root=\"{workspace_root}\">",
            "Verified local project layout & top-level symbols (always `read` exact lines before editing):",
        ]
        used = sum(len(x) + 1 for x in lines) + 40
        for _d, rel_posix, full in collected[:max_files]:
            syms = _extract_symbols(full, max_syms=6)
            sym_str = f"  [{', '.join(syms)}]" if syms else ""
            row = redact_secrets(f"- {rel_posix}{sym_str}")
            if used + len(row) + 1 > max_chars:
                lines.append(f"... ({max(0, len(collected) - len(lines) + 2)} more project files available via glob/read)")
                break
            lines.append(row)
            used += len(row) + 1
        lines.append(f"</{tag}>")
        return "\n".join(lines)
    except Exception:
        return ""


@dataclass(frozen=True)
class InputBudget:
    system_chars: int
    canonical_tool_schema_chars: int
    history_chars: int
    last_prompt_chars: int
    injected_plan_chars: int
    protocol_overhead_chars: int
    safety_reserve_chars: int

    @property
    def total_input_chars(self) -> int:
        return (
            self.system_chars
            + self.canonical_tool_schema_chars
            + self.history_chars
            + self.last_prompt_chars
            + self.protocol_overhead_chars
            + self.safety_reserve_chars
        )


@dataclass(frozen=True)
class CoverageResult:
    ok: bool
    missing_section_ids: Tuple[str, ...] = ()
    store_backed: bool = False
    snapshot_valid: bool = True


@dataclass(frozen=True)
class PreflightDecision:
    state: str  # "SAFE" | "WARNING" | "BLOCKED" | "RECOVERY_REQUIRED"
    reason: str
    total_input_chars: int
    safe_ceiling_chars: int
    missing_section_ids: Tuple[str, ...] = ()
    user_message: str = ""
    titling_bypassed: bool = False
    warning_acknowledged: bool = False


def resolve_safe_ceiling(cfg_raw: Dict[str, Any], model_id: str) -> int:
    """Resolve conservative total-input character ceiling for model_id."""
    cg = cfg_raw.get("context_guard") if isinstance(cfg_raw.get("context_guard"), dict) else {}
    per_model = cg.get("per_model_safe_ceiling_chars") if isinstance(cg.get("per_model_safe_ceiling_chars"), dict) else {}
    if model_id in per_model and isinstance(per_model[model_id], int) and per_model[model_id] > 0:
        return int(per_model[model_id])
    models = cfg_raw.get("models") if isinstance(cfg_raw.get("models"), dict) else {}
    m_cfg = models.get(model_id) if isinstance(models.get(model_id), dict) else {}
    window = int(m_cfg.get("window") or 128000)
    cpt = float(cg.get("chars_per_token_safe") or 2.4)
    hard_cap = int(cg.get("hard_ceiling_chars") or 420000)
    derived = int(window * cpt)
    return min(hard_cap, max(32000, derived))


def measure_total_input(
    system_prompt: str,
    tools: Optional[List[Dict[str, Any]]],
    history_turns: Optional[List[Dict[str, Any]]],
    last_prompt: str,
    *,
    injected_plan_chars: int = 0,
    protocol_overhead_chars: int = 2000,
    safety_reserve_chars: int = 12000,
) -> InputBudget:
    """Measure full upstream payload size across system, canonical tool schemas, history, prompt, and reserve."""
    sys_c = len(str(system_prompt or ""))
    if tools:
        canon_tools = json.dumps(tools, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        tool_c = len(canon_tools)
    else:
        tool_c = 0
    hist_c = sum(len(str(t.get("content") or "")) + 24 for t in (history_turns or []))
    last_c = len(str(last_prompt or ""))
    return InputBudget(
        system_chars=sys_c,
        canonical_tool_schema_chars=tool_c,
        history_chars=hist_c,
        last_prompt_chars=last_c,
        injected_plan_chars=max(0, int(injected_plan_chars)),
        protocol_overhead_chars=max(0, int(protocol_overhead_chars)),
        safety_reserve_chars=max(0, int(safety_reserve_chars)),
    )


def validate_plan_coverage(
    joined_text: str,
    expected_section_ids: Iterable[str],
    *,
    store_backed: bool = False,
    snapshot_valid: bool = True,
) -> CoverageResult:
    """Verify every expected section_id is present in joined payload or backed by valid Durable Plan Store."""
    txt_up = str(joined_text or "").upper()
    missing = tuple(sid for sid in expected_section_ids if sid and sid.upper() not in txt_up)
    if not snapshot_valid:
        return CoverageResult(ok=False, missing_section_ids=missing, store_backed=store_backed, snapshot_valid=False)
    if missing and not store_backed:
        return CoverageResult(ok=False, missing_section_ids=missing, store_backed=False, snapshot_valid=True)
    return CoverageResult(ok=True, missing_section_ids=missing, store_backed=store_backed, snapshot_valid=True)


def evaluate_preflight(
    budget: InputBudget,
    safe_ceiling_chars: int,
    *,
    coverage: Optional[CoverageResult] = None,
    is_titling: bool = False,
    store_corrupt: bool = False,
    has_unverified_truncation: bool = False,
    warning_acknowledged: bool = False,
    warning_ratio: float = 0.85,
) -> PreflightDecision:
    """Deterministic Preflight Gate returning SAFE, WARNING, BLOCKED, or RECOVERY_REQUIRED."""
    total = budget.total_input_chars
    if is_titling:
        return PreflightDecision(
            state="SAFE",
            reason="titling_bypass",
            total_input_chars=total,
            safe_ceiling_chars=safe_ceiling_chars,
            titling_bypassed=True,
        )
    if store_corrupt or (coverage is not None and not coverage.snapshot_valid):
        return PreflightDecision(
            state="RECOVERY_REQUIRED",
            reason="plan_store_corrupt_or_hash_mismatch",
            total_input_chars=total,
            safe_ceiling_chars=safe_ceiling_chars,
            missing_section_ids=coverage.missing_section_ids if coverage else (),
            user_message=(
                "⚠️ **نقطة توقف (RECOVERY_REQUIRED):** ملف الخطة المحفوظ تالف أو بصمته غير متطابقة. "
                "أعد إرسال الخطة أو أكد المتابعة قبل التنفيذ."
            ),
        )
    if total > safe_ceiling_chars:
        return PreflightDecision(
            state="BLOCKED",
            reason=f"total_input_exceeds_ceiling:{total}>{safe_ceiling_chars}",
            total_input_chars=total,
            safe_ceiling_chars=safe_ceiling_chars,
            user_message=(
                f"🛑 **توقف آمن (BLOCKED):** إجمالي حجم السياق ({total:,} حرف) يتجاوز الحد الآمن للموديل "
                f"({safe_ceiling_chars:,} حرف). قسّم الخطة إلى أجزاء أصغر قبل المتابعة."
            ),
        )
    if coverage is not None and not coverage.ok:
        return PreflightDecision(
            state="BLOCKED",
            reason="missing_active_plan_sections_without_store",
            total_input_chars=total,
            safe_ceiling_chars=safe_ceiling_chars,
            missing_section_ids=coverage.missing_section_ids,
            user_message=(
                "⚠️ **توقف آمن (BLOCKED):** بعض أقسام الخطة النشطة مفقودة من السياق "
                f"({', '.join(coverage.missing_section_ids)}). أعد إرسالها حتى لا يتم التخمين."
            ),
        )
    if has_unverified_truncation and not warning_acknowledged:
        return PreflightDecision(
            state="WARNING",
            reason="unverified_user_instruction_truncation",
            total_input_chars=total,
            safe_ceiling_chars=safe_ceiling_chars,
            user_message=(
                "⚠️ **تحذير سياق (WARNING):** تم اكتشاف قص محتمل لتعليماتك. "
                "اكتب `كمل` للمتابعة أو قسّم الرسالة."
            ),
        )
    eff_warn_ratio = min(1.0, max(0.1, float(warning_ratio)))
    if safe_ceiling_chars > 0 and total >= int(safe_ceiling_chars * eff_warn_ratio) and not warning_acknowledged:
        return PreflightDecision(
            state="WARNING",
            reason=f"near_safe_ceiling:{total}>={int(safe_ceiling_chars * eff_warn_ratio)}",
            total_input_chars=total,
            safe_ceiling_chars=safe_ceiling_chars,
            user_message=(
                f"⚠️ **تحذير اقتراب من الحد الآمن (WARNING):** السياق وصل إلى {total:,} من أصل "
                f"{safe_ceiling_chars:,} حرف. اكتب `كمل` للمتابعة أو قسّم الخطة."
            ),
        )
    return PreflightDecision(
        state="SAFE",
        reason="within_ceiling_and_verified",
        total_input_chars=total,
        safe_ceiling_chars=safe_ceiling_chars,
        warning_acknowledged=warning_acknowledged,
    )


def format_local_guard_pause_payload(
    decision: PreflightDecision,
    model_id: str,
    *,
    stream: bool = False,
) -> Any:
    """Format OpenCode-safe HTTP 200 assistant response (SSE lines or JSON dict) with 0 upstream calls."""
    cid = f"chatcmpl-guard-{uuid.uuid4().hex[:12]}"
    created = int(time.time())
    msg_text = decision.user_message or f"[{decision.state}] {decision.reason}"
    if not stream:
        return {
            "id": cid,
            "object": "chat.completion",
            "created": created,
            "model": model_id,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": msg_text},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        }
    c1 = {
        "id": cid,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model_id,
        "choices": [{"index": 0, "delta": {"role": "assistant", "content": msg_text}, "finish_reason": None}],
    }
    c2 = {
        "id": cid,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model_id,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
    }
    return [
        f"data: {json.dumps(c1, ensure_ascii=False)}\n\n",
        f"data: {json.dumps(c2, ensure_ascii=False)}\n\n",
        "data: [DONE]\n\n",
    ]
