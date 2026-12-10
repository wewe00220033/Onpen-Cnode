"""Bridge-internal Durable Plan Store with atomic writes, dual-key lookup, and revision supersession."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import atomic_write_json, now_cairo_iso, redact_secrets, require_filelock
from .prompting import detect_structured_plan, is_synthetic_user_message, parse_structured_plan

_SESSION_LOCKS_GUARD = threading.Lock()
_SESSION_LOCKS: Dict[str, threading.Lock] = {}

_ACTIVE_MARKER_RE = re.compile(
    r"(?:PASS|PHASE|STEP|SPRINT|المرحلة)\s*[-:#]?\s*(\d+)\s*(?:▶|🔥|\b(?:active|current|in_progress)\b|الحالي|جاري)",
    re.IGNORECASE,
)
_USER_PHASE_CMD_RE = re.compile(
    r"(?:نفذ|ابدأ|كمل|اشتغل\s+على|execute|run|start|resume|do)\s+(?:PASS|PHASE|STEP|SPRINT|المرحلة)\s*[-:#]?\s*(\d+)\b",
    re.IGNORECASE,
)
_DONE_MARKER_RE = re.compile(
    r"(?:PASS|PHASE|STEP|SPRINT|المرحلة)\s*[-:#]?\s*(\d+)\s*(?:✅|\b(?:done|completed|passed)\b|مكتمل)",
    re.IGNORECASE,
)


class PlanStoreError(RuntimeError):
    """Base error for Durable Plan Store."""


class PlanStorePathError(PlanStoreError):
    """Raised when configured store path escapes into a user workspace or via traversal/symlink."""


class PlanStoreCorruptionError(PlanStoreError):
    """Raised when an existing plan snapshot is corrupt or fails integrity verification."""


def _get_thread_lock(key_hash: str) -> threading.Lock:
    with _SESSION_LOCKS_GUARD:
        lk = _SESSION_LOCKS.get(key_hash)
        if lk is None:
            lk = threading.Lock()
            _SESSION_LOCKS[key_hash] = lk
        return lk


def _is_subpath(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def resolve_plan_store_dir(
    raw_dir: Optional[str] = None,
    *,
    workspace_root: Optional[Path] = None,
    base_dir: Optional[Path] = None,
) -> Path:
    """Resolve external Durable Plan Store dir and strictly forbid any user workspace path."""
    raw = str(raw_dir or "%LOCALAPPDATA%\\infinall\\plans").strip()
    if ".." in Path(raw).parts:
        raise PlanStorePathError(f"Refusing path traversal in plan_store.dir: {raw!r}")
    expanded = os.path.expandvars(os.path.expanduser(raw))
    cand = Path(expanded)
    if not cand.is_absolute():
        anchor = base_dir if base_dir is not None else Path.home()
        cand = anchor / cand
        if base_dir is not None and not _is_subpath(cand, base_dir):
            raise PlanStorePathError(f"Relative plan_store.dir escapes base_dir: {cand}")

    # Detect symlink/junction before/after resolve
    if cand.exists() and cand.is_symlink():
        target = cand.resolve()
        if workspace_root is not None and _is_subpath(target, workspace_root):
            raise PlanStorePathError(f"plan_store.dir symlink points inside user workspace: {target}")

    resolved = cand.resolve()
    if workspace_root is not None and _is_subpath(resolved, workspace_root):
        raise PlanStorePathError(f"Refusing plan_store.dir inside user workspace: {resolved}")
    return resolved


def _hash_key(session_key: str) -> str:
    return hashlib.sha256(str(session_key).encode("utf-8")).hexdigest()[:32]


def derive_session_keys(
    explicit_session_id: Optional[str] = None,
    root_sig: Optional[str] = None,
    plan_sha256: Optional[str] = None,
) -> List[str]:
    """Return ordered lookup keys: explicit session -> root_sig -> fallback plan_sha256."""
    keys: List[str] = []
    for cand in (explicit_session_id, root_sig):
        s = str(cand or "").strip()
        if s and s not in keys:
            keys.append(s)
    if plan_sha256:
        pk = f"plan:{str(plan_sha256).strip()[:32]}"
        if pk not in keys:
            keys.append(pk)
    return keys


def detect_active_phase_hint(conv_msgs: List[Dict[str, Any]]) -> Optional[str]:
    """Deterministically detect active PASS/PHASE from recent explicit user or marker turns."""
    if not conv_msgs:
        return None
    for msg in reversed(conv_msgs[-8:]):
        role = str(msg.get("role") or "").lower()
        content = msg.get("content")
        txt = content if isinstance(content, str) else str(content or "")
        if not txt or is_synthetic_user_message(txt):
            continue
        if role == "user":
            m_cmd = _USER_PHASE_CMD_RE.search(txt)
            if m_cmd:
                return f"PASS {m_cmd.group(1)}"
        m_act = _ACTIVE_MARKER_RE.search(txt)
        if m_act:
            return f"PASS {m_act.group(1)}"
    return None


def verify_snapshot(snapshot: Dict[str, Any]) -> bool:
    """Verify snapshot schema, per-section sha256, and canonical plan_sha256."""
    if not isinstance(snapshot, dict) or not snapshot.get("plan_id"):
        return False
    sections = snapshot.get("sections")
    if not isinstance(sections, list):
        return False
    active_digests: List[str] = []
    for sec in sections:
        if not isinstance(sec, dict) or not sec.get("section_id") or not sec.get("sha256"):
            return False
        if sec.get("status") == "superseded":
            continue
        title = str(sec.get("title") or "")
        body = str(sec.get("body") or "")
        full_txt = f"{title}\n{body}".strip() if body else title
        expected_h = hashlib.sha256(full_txt.encode("utf-8")).hexdigest()
        if sec["sha256"] != expected_h:
            return False
        active_digests.append(f"{sec['section_id']}:{sec['sha256']}")
    expected_plan = hashlib.sha256("\n".join(active_digests).encode("utf-8")).hexdigest()
    return snapshot.get("plan_sha256") == expected_plan


def _quarantine_corrupt_file(path: Path) -> Path:
    ts = int(time.time())
    q_path = path.with_name(f"{path.stem}.corrupt.{ts}.quarantine.json")
    try:
        os.replace(path, q_path)
    except OSError:
        pass
    return q_path


def load_active_plan(store_dir: Path, session_keys: List[str]) -> Optional[Dict[str, Any]]:
    """Load and verify snapshot across ordered keys; quarantine and raise on corruption."""
    FileLock = require_filelock()
    for sk in session_keys:
        kh = _hash_key(sk)
        path = store_dir / f"{kh}.json"
        if not path.exists():
            continue
        tlock = _get_thread_lock(kh)
        flock = FileLock(str(store_dir / f"{kh}.lock"), timeout=5)
        with tlock, flock:
            if not path.exists():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception as exc:
                _quarantine_corrupt_file(path)
                raise PlanStoreCorruptionError(f"Corrupt plan snapshot quarantined: {path.name}") from exc
            if not verify_snapshot(data):
                _quarantine_corrupt_file(path)
                raise PlanStoreCorruptionError(f"Plan snapshot hash/schema mismatch quarantined: {path.name}")
            return data
    return None


def upsert_detected_plan(
    store_dir: Path,
    session_keys: List[str],
    text: str,
    *,
    source_message_hash: Optional[str] = None,
    max_revisions: int = 10,
) -> Dict[str, Any]:
    """Persist or update structured plan revision atomically (superseding only modified sections)."""
    clean_text = redact_secrets(text)
    parsed = parse_structured_plan(clean_text)
    sections_in = parsed.get("sections") or []
    src_hash = source_message_hash or parsed["source_sha256"]
    keys = list(session_keys)
    plan_fallback = f"plan:{parsed['plan_sha256'][:32]}"
    if plan_fallback not in keys:
        keys.append(plan_fallback)
    primary_key = keys[0]
    kh = _hash_key(primary_key)
    store_dir.mkdir(parents=True, exist_ok=True)
    FileLock = require_filelock()

    existing = load_active_plan(store_dir, keys)
    tlock = _get_thread_lock(kh)
    flock = FileLock(str(store_dir / f"{kh}.lock"), timeout=5)
    with tlock, flock:
        now_iso = now_cairo_iso()
        if existing is None:
            rev_sections = []
            for sec in sections_in:
                rev_sections.append({
                    "section_id": sec["section_id"],
                    "kind": sec["kind"],
                    "title": sec["title"],
                    "body": sec["body"],
                    "constraints": sec.get("constraints", []),
                    "sha256": sec["sha256"],
                    "revision": 1,
                    "status": sec.get("status", "pending"),
                    "supersedes_revision": None,
                    "source_message_hash": src_hash,
                })
            active_digests = [f"{s['section_id']}:{s['sha256']}" for s in rev_sections]
            plan_sha = hashlib.sha256("\n".join(active_digests).encode("utf-8")).hexdigest()
            snap: Dict[str, Any] = {
                "schema_version": 1,
                "session_key_hash": kh,
                "plan_id": f"plan_{parsed['plan_sha256'][:12]}",
                "revision": 1,
                "created_at": now_iso,
                "updated_at": now_iso,
                "source_message_hash": src_hash,
                "plan_sha256": plan_sha,
                "active_constraints": parsed.get("constraints", []),
                "sections": rev_sections,
                "completion_records": [],
                "revision_history": [],
            }
        else:
            snap = dict(existing)
            old_rev = int(snap.get("revision") or 1)
            old_sections = list(snap.get("sections") or [])
            by_id: Dict[str, Dict[str, Any]] = {
                s["section_id"]: s for s in old_sections if s.get("status") != "superseded"
            }
            changed = False
            new_sections: List[Dict[str, Any]] = []
            superseded_archive: List[Dict[str, Any]] = [
                s for s in old_sections if s.get("status") == "superseded"
            ]
            incoming_by_id = {s["section_id"]: s for s in sections_in}

            # Keep untouched existing sections verbatim
            for sec_id, old_sec in by_id.items():
                inc = incoming_by_id.get(sec_id)
                if inc is None:
                    new_sections.append(old_sec)
                elif inc["sha256"] == old_sec["sha256"]:
                    new_sections.append(old_sec)
                else:
                    changed = True
                    archived = dict(old_sec)
                    archived["status"] = "superseded"
                    superseded_archive.append(archived)
                    new_sections.append({
                        "section_id": inc["section_id"],
                        "kind": inc["kind"],
                        "title": inc["title"],
                        "body": inc["body"],
                        "constraints": inc.get("constraints", []),
                        "sha256": inc["sha256"],
                        "revision": old_rev + 1,
                        "status": inc.get("status", "pending"),
                        "supersedes_revision": old_sec.get("revision", old_rev),
                        "source_message_hash": src_hash,
                    })

            # Append brand new sections not seen before
            for inc in sections_in:
                if inc["section_id"] not in by_id:
                    changed = True
                    new_sections.append({
                        "section_id": inc["section_id"],
                        "kind": inc["kind"],
                        "title": inc["title"],
                        "body": inc["body"],
                        "constraints": inc.get("constraints", []),
                        "sha256": inc["sha256"],
                        "revision": old_rev + 1,
                        "status": inc.get("status", "pending"),
                        "supersedes_revision": None,
                        "source_message_hash": src_hash,
                    })

            if not changed:
                return snap

            snap["revision"] = old_rev + 1
            snap["updated_at"] = now_iso
            snap["source_message_hash"] = src_hash
            snap["sections"] = new_sections + superseded_archive[-(max_revisions * 2) :]
            active_digests = [f"{s['section_id']}:{s['sha256']}" for s in new_sections]
            snap["plan_sha256"] = hashlib.sha256("\n".join(active_digests).encode("utf-8")).hexdigest()
            rev_hist = list(snap.get("revision_history") or [])
            rev_hist.append({"revision": snap["revision"], "updated_at": now_iso, "source_message_hash": src_hash})
            snap["revision_history"] = rev_hist[-max_revisions:]

        # Write under both primary key and fallback plan_sha256 key for dual-key resilience
        atomic_write_json(store_dir / f"{kh}.json", snap)
        fb_kh = _hash_key(plan_fallback)
        if fb_kh != kh:
            atomic_write_json(store_dir / f"{fb_kh}.json", snap)
        return snap


def _clean_constraint_line(value: Any) -> str:
    s = str(value or "").strip()
    while s[:1] in ("-", "*", "+", "•"):
        s = s[1:].lstrip()
    return s


def resolve_active_bundle(
    snapshot: Dict[str, Any],
    phase_hint: Optional[str] = None,
    *,
    max_chars: Optional[int] = None,
    max_sections: Optional[int] = 6,
) -> Dict[str, Any]:
    """Resolve a bounded plan bundle in priority order: index, constraints, active section, gates, rest."""
    sections = [s for s in (snapshot.get("sections") or []) if s.get("status") != "superseded"]
    constraints = [c for c in (_clean_constraint_line(x) for x in (snapshot.get("active_constraints") or [])) if c]
    gates = [s for s in sections if s.get("kind") == "gate"]

    active_idx: Optional[int] = None
    if phase_hint:
        hint_up = phase_hint.strip().upper()
        for i, sec in enumerate(sections):
            if sec["section_id"].upper() == hint_up or hint_up in sec["title"].upper():
                active_idx = i
                break

    if active_idx is not None:
        primary = [sections[active_idx]]
        rest = [sections[active_idx + 1]] if active_idx + 1 < len(sections) else []
        mode = "targeted_phase"
    else:
        incomplete = [s for s in sections if s.get("status") != "completed"]
        if not incomplete:
            incomplete = sections[-1:] if sections else []
        primary = incomplete[:1]
        rest = incomplete[1:]
        mode = "failsafe_all_incomplete"

    budget = int(max_chars) if max_chars is not None and int(max_chars) > 0 else None
    section_cap = max(1, int(max_sections)) if max_sections is not None else None
    footer = "<!-- /infinall-plan-injection -->"
    trunc_marker = "\n[...TRUNCATED_BY_PLAN_BUDGET]"
    parts: List[str] = [
        f"<!-- infinall-plan-injection:id={snapshot.get('plan_id')}:rev={snapshot.get('revision')}:mode={mode} -->",
    ]
    truncated = False

    def remaining_room() -> Optional[int]:
        if budget is None:
            return None
        used = len("\n\n".join(parts + [footer]))
        return budget - used - 2

    def add_part(text: str, *, allow_truncate: bool = False) -> bool:
        nonlocal truncated
        text = text.strip()
        if not text:
            return False
        room = remaining_room()
        if room is None or len(text) <= room:
            parts.append(text)
            return True
        if allow_truncate and room > len(trunc_marker) + 80:
            parts.append(text[: room - len(trunc_marker)].rstrip() + trunc_marker)
            truncated = True
            return True
        return False

    index_lines = [f"- {s['section_id']} [{s.get('status', 'pending')}]" for s in sections]
    add_part("[PLAN_INDEX]\n" + "\n".join(index_lines), allow_truncate=True)
    if constraints:
        add_part("[ACTIVE_CONSTRAINTS]\n" + "\n".join(f"- {c}" for c in constraints), allow_truncate=True)

    selected: List[Dict[str, Any]] = []
    seen_ids = set()
    candidates = [(s, True) for s in primary] + [(g, False) for g in gates] + [(s, False) for s in rest]
    for sec, is_primary in candidates:
        sid = sec["section_id"]
        if sid in seen_ids:
            continue
        if section_cap is not None and len(selected) >= section_cap:
            break
        if add_part(f"{sec['title']}\n{sec.get('body', '')}", allow_truncate=is_primary):
            selected.append(sec)
            seen_ids.add(sid)

    parts.append(footer)
    bundle_txt = "\n\n".join(p for p in parts if p)
    return {
        "text": bundle_txt,
        "mode": mode,
        "included_section_ids": [s["section_id"] for s in selected],
        "truncated": truncated,
        "section_cap": section_cap,
        "plan_id": snapshot.get("plan_id"),
        "revision": snapshot.get("revision"),
        "plan_sha256": snapshot.get("plan_sha256"),
    }
