"""Persistent Infinall upstream session tracker for clean fresh-chat handoffs & model switching."""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List

from .config import ConfigManager, atomic_write_json, load_json_safe, now_cairo_iso


@dataclass(frozen=True)
class HandoffPlan:
    conversation_id: str
    is_new_session: bool
    is_handoff: bool
    reason: str  # fresh_init | normal | recovery_new_chat | model_switch | compaction_rollover
    prev_model: str
    new_model: str
    handoff_index: int
    account_convs: Dict[str, str] = field(default_factory=dict)


class InfinallSessionTracker:
    """
    Maps each OpenCode conversation root (`root_sig`) to its active Infinall `conversation_id`.
    Unlike Share-URL cloning on Use.ai, Infinall opens a fresh upstream `conversation_id`
    whenever recovering from a block/error or switching models (`recovery_new_chat` / `model_switch`),
    triggering clean context compaction alongside the user's new prompt and chosen model.
    """

    def __init__(self, cfg_mgr: ConfigManager, max_records: int = 500) -> None:
        self.cfg_mgr = cfg_mgr
        self._max_records = max(50, int(max_records))
        self._lock = threading.Lock()
        self._loaded_path = None
        self._sessions: Dict[str, Dict[str, Any]] = {}

    def _sessions_path(self):
        cfg = self.cfg_mgr.get()
        return cfg.session_file_path()

    def _ensure_loaded_locked(self) -> None:
        p = self._sessions_path()
        if self._loaded_path != p:
            raw = load_json_safe(p, {})
            self._sessions = raw if isinstance(raw, dict) else {}
            self._loaded_path = p

    def _persist_locked(self) -> None:
        if len(self._sessions) > self._max_records:
            ordered = sorted(
                self._sessions.items(),
                key=lambda kv: str((kv[1] or {}).get("updated_at") or ""),
                reverse=True,
            )[: self._max_records]
            self._sessions = dict(ordered)
        atomic_write_json(self._sessions_path(), self._sessions)

    @staticmethod
    def _new_conv_id() -> str:
        return f"conversation-{uuid.uuid4()}"

    def plan_handoff(
        self,
        *,
        root_sig: str,
        model_id: str,
        history_len: int,
        is_compaction: bool = False,
        force_new_on_compaction: bool = False,
        raw_hist_chars: int = 0,
        std_budget: int = 0,
        rollover_step_chars: int = 0,
    ) -> HandoffPlan:
        """
        Determine whether to continue in existing Infinall conversation or open a fresh session.
        Uses a lock-reserved epoch watermark + shrinkage ratchet so parallel/subsequent turns past
        std_budget do not trigger compaction_rollover on every step while still handling shrinkage cleanly.
        """
        if is_compaction:
            return HandoffPlan(
                conversation_id=self._new_conv_id(),
                is_new_session=True,
                is_handoff=False,
                reason="compaction_probe",
                prev_model="",
                new_model=model_id,
                handoff_index=0,
            )

        with self._lock:
            self._ensure_loaded_locked()
            cur = dict(self._sessions.get(root_sig) or {})
            prev_conv = str(cur.get("conversation_id") or "").strip()
            prev_model = str(cur.get("last_model") or "").strip()
            last_failed = bool(cur.get("last_failed", False))
            handoff_count = int(cur.get("handoff_count", 0) or 0)
            last_rollover = int(cur.get("last_rollover_chars", 0) or 0)
            cur_chars = max(0, int(raw_hist_chars or 0))
            budget = max(0, int(std_budget or 0))

            def _reserve_watermark(new_val: int) -> None:
                if root_sig and cur and int(cur.get("last_rollover_chars", 0) or 0) != new_val:
                    cur["last_rollover_chars"] = new_val
                    self._sessions[root_sig] = cur
                    self._persist_locked()

            if budget > 0 and cur_chars < last_rollover:
                last_rollover = cur_chars
                _reserve_watermark(last_rollover)

            if not prev_conv:
                return HandoffPlan(
                    conversation_id=self._new_conv_id(),
                    is_new_session=True,
                    is_handoff=False,
                    reason="fresh_init",
                    prev_model="",
                    new_model=model_id,
                    handoff_index=handoff_count,
                )

            if last_failed:
                _reserve_watermark(cur_chars if cur_chars > 0 else last_rollover)
                return HandoffPlan(
                    conversation_id=self._new_conv_id(),
                    is_new_session=True,
                    is_handoff=True,
                    reason="recovery_new_chat",
                    prev_model=prev_model or model_id,
                    new_model=model_id,
                    handoff_index=handoff_count + 1,
                )

            if prev_model and prev_model != model_id:
                _reserve_watermark(cur_chars if cur_chars > 0 else last_rollover)
                return HandoffPlan(
                    conversation_id=self._new_conv_id(),
                    is_new_session=True,
                    is_handoff=True,
                    reason="model_switch",
                    prev_model=prev_model,
                    new_model=model_id,
                    handoff_index=handoff_count + 1,
                )

            if budget > 0 and cur_chars > 0:
                step = max(200, int(rollover_step_chars or max(1, budget // 2)))
                should_rollover = (cur_chars > budget) and (last_rollover == 0 or cur_chars >= last_rollover + step)
            else:
                should_rollover = bool(force_new_on_compaction)

            if should_rollover and history_len > 2:
                _reserve_watermark(cur_chars if cur_chars > 0 else last_rollover)
                return HandoffPlan(
                    conversation_id=self._new_conv_id(),
                    is_new_session=True,
                    is_handoff=True,
                    reason="compaction_rollover",
                    prev_model=prev_model or model_id,
                    new_model=model_id,
                    handoff_index=handoff_count + 1,
                )

            return HandoffPlan(
                conversation_id=prev_conv,
                is_new_session=False,
                is_handoff=False,
                reason="normal",
                prev_model=prev_model or model_id,
                new_model=model_id,
                handoff_index=handoff_count,
                account_convs=dict(cur.get("account_convs") or ({str(cur["last_account"]): prev_conv} if cur.get("last_account") else {})),
            )

    def record_outcome(
        self,
        *,
        root_sig: str,
        plan: HandoffPlan,
        ok: bool,
        error_code: str = "",
        history_len: int = 0,
        account_email: str = "",
        actual_conversation_id: str = "",
    ) -> None:
        if not root_sig or plan.reason == "compaction_probe":
            return
        cfg = self.cfg_mgr.get()
        eff_conv = actual_conversation_id or plan.conversation_id
        with self._lock:
            self._ensure_loaded_locked()
            cur = dict(self._sessions.get(root_sig) or {})
            acc_map = {} if plan.is_new_session else dict(cur.get("account_convs") or {})
            if account_email and eff_conv:
                acc_map[account_email] = eff_conv
            cur.update({
                "conversation_id": eff_conv,
                "last_model": plan.new_model,
                "last_account": account_email or str(cur.get("last_account") or ""),
                "account_convs": acc_map,
                "last_failed": not ok,
                "last_error_code": "" if ok else str(error_code or "error"),
                "handoff_count": plan.handoff_index,
                "last_handoff_reason": plan.reason,
                "turn_count": int(cur.get("turn_count", 0) or 0) + 1,
                "last_history_len": int(history_len),
                "updated_at": now_cairo_iso(cfg.tz),
            })
            self._sessions[root_sig] = cur
            self._persist_locked()

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            self._ensure_loaded_locked()
            failed_threads = sum(1 for v in self._sessions.values() if isinstance(v, dict) and v.get("last_failed"))
            return {"tracked_threads": len(self._sessions), "pending_recovery_threads": failed_threads}
