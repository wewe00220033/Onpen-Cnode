"""Lightweight, Fail-Open workspace root discovery & secret-safe Repo-Map builder."""

from __future__ import annotations

import ast
import fnmatch
import os
import re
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
