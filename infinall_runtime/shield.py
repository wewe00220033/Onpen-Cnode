"""Duplicate-block cooldown shield and orphan blocked-turn history filter."""

from __future__ import annotations

import hashlib
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple


_GUARD_NOTICE_PREFIXES = (
    "⚠️ تعذّر إكمال رد المساعد",
    "⚠️ تعذّر إكمال رد Infinall",
    "⚠️ تعذّر إكمال رد Use.ai",
    "✅ تم تنظيف الخطوة الفاشلة",
    "🗜️ تم تنظيف الخطوة الفاشلة وضغط سياق المحادثة",
    "↩️ تم عزل الخطوة الفاشلة",
    "[LOCAL_GUARD_NOTICE]",
    "[INFINALL_GUARD_NOTICE]",
    "[AUTO-CONTINUE",
    "[متابعة تلقائية",
)


@dataclass(frozen=True)
class ShieldEntry:
    expires_at: float
    err_msg: str
    err_code: str
    model_id: str


def _sha256_short(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8", errors="replace")).hexdigest()[:24]


def compute_root_signature(conv_msgs: List[Dict[str, Any]], flatten_fn: Callable[[Any], str]) -> str:
    """Stable root hash anchored on the earliest clean user turn in OpenCode history."""
    for m in conv_msgs or ():
        if str(m.get("role") or "").lower() != "user":
            continue
        txt = str(flatten_fn(m.get("content", "")) or "").strip()
        if txt and not txt.lstrip().startswith(_GUARD_NOTICE_PREFIXES):
            return _sha256_short(f"user:{txt}")
    return _sha256_short("empty_root")


def make_tail_signature(conv_msgs: List[Dict[str, Any]], flatten_fn: Callable[[Any], str]) -> str:
    """Signature of the latest message including role/tool_call_id so edited prompts miss safely."""
    if not conv_msgs:
        return ""
    last = conv_msgs[-1] or {}
    role = str(last.get("role") or "user").lower()
    cid = str(last.get("tool_call_id") or last.get("name") or "")
    body = str(flatten_fn(last.get("content", "")) or "").strip()
    return f"{role}:{cid}:{body}"


def make_shield_key(root_sig: str, model_id: str, tail_sig: str) -> str:
    return f"{root_sig}:{model_id}:{_sha256_short(tail_sig)}"


class DuplicateBlockShield:
    """
    Stops rapid auto-retries for the same blocked prompt/model before touching any account,
    and strips previously blocked unanswered turns / guard notices from future history.
    """

    def __init__(self, max_roots: int = 500, max_hashes_per_root: int = 50) -> None:
        self._max_roots = max(50, int(max_roots))
        self._max_hashes_per_root = max(10, int(max_hashes_per_root))
        self._lock = threading.Lock()
        self._entries: Dict[str, ShieldEntry] = {}
        self._blocked_prompt_hashes: Dict[str, List[str]] = {}

    def _prune_locked(self, now: float) -> None:
        expired = [k for k, ent in self._entries.items() if ent.expires_at <= now]
        for k in expired:
            self._entries.pop(k, None)

    def check(self, key: str, cooldown_sec: float) -> Optional[ShieldEntry]:
        if cooldown_sec <= 0 or not key:
            return None
        now = time.time()
        with self._lock:
            self._prune_locked(now)
            ent = self._entries.get(key)
            if ent and ent.expires_at > now:
                return ent
            self._entries.pop(key, None)
            return None

    def record(self, key: str, *, err_msg: str, err_code: str, model_id: str, cooldown_sec: float) -> None:
        if cooldown_sec <= 0 or not key:
            return
        now = time.time()
        with self._lock:
            self._prune_locked(now)
            self._entries[key] = ShieldEntry(
                expires_at=now + float(cooldown_sec),
                err_msg=str(err_msg or "Upstream terminal error"),
                err_code=str(err_code or "empty_response"),
                model_id=str(model_id or ""),
            )

    def record_blocked_prompt(self, root_sig: str, prompt_text: str) -> None:
        clean = str(prompt_text or "").strip()
        if not root_sig or not clean:
            return
        ph = _sha256_short(clean)
        with self._lock:
            if root_sig not in self._blocked_prompt_hashes and len(self._blocked_prompt_hashes) >= self._max_roots:
                oldest = next(iter(self._blocked_prompt_hashes))
                self._blocked_prompt_hashes.pop(oldest, None)
            bucket = self._blocked_prompt_hashes.setdefault(root_sig, [])
            if ph not in bucket:
                bucket.append(ph)
                if len(bucket) > self._max_hashes_per_root:
                    del bucket[: len(bucket) - self._max_hashes_per_root]

    def filter_orphan_blocked_turns(
        self,
        root_sig: str,
        conv_msgs: List[Dict[str, Any]],
        flatten_fn: Callable[[Any], str],
    ) -> Tuple[List[Dict[str, Any]], int]:
        """Drop synthetic guard notices and older unanswered blocked user prompts from history."""
        if len(conv_msgs) <= 1:
            return list(conv_msgs), 0

        removed = 0
        last_orig = len(conv_msgs) - 1
        cleaned: List[Dict[str, Any]] = []
        for idx, m in enumerate(conv_msgs):
            if idx < last_orig and str(m.get("role") or "").lower() == "user":
                txt = str(flatten_fn(m.get("content", "")) or "").lstrip()
                if txt.startswith(_GUARD_NOTICE_PREFIXES):
                    removed += 1
                    continue
            cleaned.append(m)

        if not cleaned:
            return [conv_msgs[-1]], removed

        with self._lock:
            blocked = set(self._blocked_prompt_hashes.get(root_sig) or ()) if root_sig else set()

        if not blocked or len(cleaned) <= 1:
            return cleaned, removed

        out: List[Dict[str, Any]] = []
        i = 0
        last_idx = len(cleaned) - 1
        while i < len(cleaned):
            m = cleaned[i]
            if i < last_idx and str(m.get("role") or "").lower() == "user":
                ph = _sha256_short(str(flatten_fn(m.get("content", "")) or "").strip())
                if ph in blocked:
                    nxt = cleaned[i + 1]
                    nxt_role = str(nxt.get("role") or "").lower()
                    nxt_empty_asst = (
                        nxt_role == "assistant"
                        and not str(flatten_fn(nxt.get("content", "")) or "").strip()
                        and not nxt.get("tool_calls")
                    )
                    if nxt_role == "user" or (nxt_empty_asst and i + 2 <= last_idx):
                        step = 2 if nxt_empty_asst else 1
                        removed += step
                        i += step
                        continue
            out.append(m)
            i += 1
        return (out or [cleaned[-1]]), removed
