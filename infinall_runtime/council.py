"""Local Multi-Model Council orchestrator with read-only explore, parallel fan-out, and anonymized chairman synthesis."""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Dict, List, Optional, Tuple

from .contracts import InfinallError, InfinallTerminalError
from .prompting import (
    _compress_text_edges,
    build_system_prompt,
    extract_tool_names,
    neutralize_emulated_tool_blocks,
    prepare_infinall_turns_with_meta,
)
from .toolcall import detect_unparsed_tool_blocks, handle_truncated_tool_calls, parse_emulated_tools


_DEFAULT_CHAIRMAN_PROMPT = (
    "أنت الحكم النهائي (Chairman) في مجلس نماذج الذكاء الاصطناعي.\n"
    "المطلوب مراجعة إجابات الأعضاء المجهولين بموضوعية تامة دون أي إشارة لهوية المنصة أو أسماء داخلية غير مذكورة.\n"
    "قدّم الرد بالعامية المصرية الواضحة في 4 محاور منظمة:\n"
    "1. **نقاط الاتفاق**\n"
    "2. **نقاط الخلاف والمخاطر**\n"
    "3. **الأفكار الفريدة المهمة**\n"
    "4. **القرار النهائي وخطة التنفيذ المقترحة** (محددة وقابلة للتنفيذ عند التحول لنموذج منفرد في نفس المحادثة)."
)

_DEFAULT_EXPLORE_DIRECTIVE = (
    "[MULTI-MODEL COUNCIL EXPLORE MODE]:\n"
    "- Read-only inspection ONLY (`read`, `glob`, `grep`, `webfetch`, `websearch`). NEVER emit write/edit/patch/shell calls.\n"
    "- Emit read-only ```tool_call blocks ONLY if essential workspace/web facts are missing from conversation history.\n"
    "- Once all needed facts are already present (or no files need reading), write your complete independent answer/plan directly WITHOUT any ```tool_call blocks."
)


def is_local_council(cfg: Any, model_id: str) -> bool:
    preset = (cfg.council_presets or {}).get(model_id)
    if not isinstance(preset, dict):
        return False
    return str(preset.get("orchestration") or "").strip().lower() == "local"


def is_upstream_council(cfg: Any, model_id: str) -> bool:
    preset = (cfg.council_presets or {}).get(model_id)
    if not isinstance(preset, dict):
        return False
    orch = str(preset.get("orchestration") or "").strip().lower()
    return orch != "local"


_COUNCIL_BODY_ESCAPE_RE = re.compile(r"infinall(-council(?:-[a-z0-9_]+)?)", re.IGNORECASE)


def neutralize_council_markers(text: str) -> str:
    """Break literal infinall-council comment markers inside member/review prose without changing visible rendering."""
    if not text or "infinall-council" not in text.lower():
        return str(text or "")
    return _COUNCIL_BODY_ESCAPE_RE.sub("infinall\u200b\\1", str(text))


def format_council_member_block(
    label: str,
    seconds: float,
    *,
    ok: bool,
    body: str = "",
    error: str = "",
    model_id: str = "",
) -> str:
    """Shared RTL-safe markdown block for both Local and Site Council member responses with structural markers."""
    sec_str = f"{float(seconds or 0.0):.1f}s"
    if ok:
        content = neutralize_council_markers(neutralize_emulated_tool_blocks(str(body or "").strip()))
    else:
        content = f"❌ **غير متاح في هذه الجولة:** `{neutralize_council_markers(error or 'Unavailable')}`"
    meta = f"stage1;ok={1 if ok else 0}" + (f";model={model_id}" if model_id else "")
    return (
        f"<!-- infinall-council-section:{meta} -->\n"
        f"## {label} · {sec_str}\n\n{content}\n\n---\n"
        f"<!-- /infinall-council-section -->\n\n"
    )


def format_peer_review_section(reviews: List[Dict[str, str]], rankings: Optional[List[Dict[str, Any]]] = None, labels_cfg: Optional[Dict[str, str]] = None) -> str:
    """Shared RTL-safe Stage 2 Peer Review & Rankings formatter with structural markers (zero pipe tables)."""
    if not reviews and not rankings:
        return ""
    lcfg = labels_cfg or {}
    lines: List[str] = [
        "<!-- infinall-council-section:stage2 -->",
        "## 🔍 مراجعة الأقران والتقييم (Stage 2)\n",
    ]
    if rankings:
        lines.append("<!-- infinall-council-rankings:start -->")
        lines.append("**ترتيب التقييم المجهول (`Rankings`):**")
        for idx_r, r in enumerate(rankings, 1):
            mdl = str(r.get("model") or "")
            disp = str(lcfg.get(mdl) or mdl or f"Member {idx_r}")
            tag = str(r.get("label") or "")
            avg = r.get("average_rank")
            cnt = r.get("rankings_count")
            avg_txt = f" — متوسط الترتيب: `{avg}`" if avg is not None else ""
            cnt_txt = f" (`{cnt}` تقييم)" if cnt else ""
            tag_txt = f" (`{tag}`)" if tag else ""
            lines.append(f"- **#{idx_r}** {disp}{tag_txt}{avg_txt}{cnt_txt}")
        lines.append("<!-- infinall-council-rankings:end -->")
        lines.append("")
    for rv in reviews:
        ev_name = str(rv.get("evaluator") or "")
        ev_lbl = str(lcfg.get(ev_name) or ev_name or "Evaluator")
        ev_body = neutralize_council_markers(neutralize_emulated_tool_blocks(str(rv.get("evaluation") or "").strip()))
        if ev_body:
            lines.append(f"### تقييم {ev_lbl}\n{ev_body}\n")
    lines.append("\n---\n")
    lines.append("<!-- /infinall-council-section -->\n\n")
    return "\n".join(lines)


class SiteCouncilRenderer:
    """Normalizes upstream website `council` SSE events (Stage 1/2/3) into deduplicated markdown for OpenCode 1-click Copy."""

    def __init__(self, cfg: Any, model_id: str) -> None:
        preset = dict((cfg.council_presets or {}).get(model_id) or {})
        self.labels_cfg: Dict[str, str] = dict(preset.get("model_labels") or {})
        self.chairman_id: str = str(preset.get("chairman") or "")
        self.chairman_label: str = str(
            preset.get("chairman_label") or f"👑 الحكم النهائي ({self.chairman_id or 'Chairman'})"
        )
        self.marker: str = str(preset.get("council_marker") or "<!-- infinall-council:v1 -->").strip()
        self.history_mode: str = str(preset.get("history_mode") or "site").strip().lower()
        self._seen_keys: set[str] = set()
        self._reviews: List[Dict[str, str]] = []
        self._rankings: List[Dict[str, Any]] = []
        self._stage2_emitted: bool = False
        self._stage2_skipped_note: str = ""
        self._stage3_header_emitted: bool = False
        self._stage3_streamed: bool = False
        self._footer_emitted: bool = False
        self._ok_answers: int = 0
        self._t0: float = time.perf_counter()

    def _label_for(self, model_name: str, fallback_tag: str = "") -> str:
        base = str(self.labels_cfg.get(model_name) or model_name)
        return f"{base} (`{fallback_tag}`)" if fallback_tag else base

    def _flush_stage2_if_pending(self) -> str:
        if self._stage2_emitted:
            return ""
        self._stage2_emitted = True
        if self._reviews or self._rankings:
            return format_peer_review_section(self._reviews, self._rankings, self.labels_cfg)
        if self._stage2_skipped_note:
            return (
                "<!-- infinall-council-section:stage2_note -->\n"
                f"> ⚠️ **ملاحظة (وضع مختصر على الموقع):** {self._stage2_skipped_note}\n\n---\n"
                "<!-- /infinall-council-section -->\n\n"
            )
        return ""

    def _ensure_stage3_header(self) -> str:
        out: List[str] = []
        s2 = self._flush_stage2_if_pending()
        if s2:
            out.append(s2)
        if not self._stage3_header_emitted:
            self._stage3_header_emitted = True
            chair_meta = f"stage3;chairman={self.chairman_id}" if self.chairman_id else "stage3"
            out.append(f"<!-- infinall-council-section:{chair_meta} -->\n## {self.chairman_label}\n\n")
        return "".join(out)

    def consume(self, ev: Dict[str, Any]) -> str:
        et = str(ev.get("type") or "")
        if et == "start":
            new_chair = str(ev.get("chairman") or "").strip()
            if new_chair and new_chair != self.chairman_id:
                self.chairman_id = new_chair
                disp = str(self.labels_cfg.get(new_chair) or new_chair)
                self.chairman_label = f"👑 الحكم النهائي — {disp}"
            return ""
        if et == "answer":
            mdl = str(ev.get("model") or "member")
            key = f"s1:{mdl}"
            if key in self._seen_keys:
                return ""
            self._seen_keys.add(key)
            ok = bool(ev.get("success"))
            if ok:
                self._ok_answers += 1
            lbl = self._label_for(mdl, str(ev.get("label") or ""))
            return format_council_member_block(
                lbl,
                float(ev.get("seconds") or 0.0),
                ok=ok,
                body=str(ev.get("response") or ""),
                error=str(ev.get("error") or ""),
                model_id=mdl,
            )
        if et == "review":
            ev_name = str(ev.get("evaluator") or "evaluator")
            key = f"s2:{ev_name}"
            if key not in self._seen_keys:
                self._seen_keys.add(key)
                self._reviews.append({"evaluator": ev_name, "evaluation": str(ev.get("evaluation") or "")})
            return ""
        if et == "rankings":
            r_list = ev.get("rankings")
            if isinstance(r_list, list) and "s2:rankings" not in self._seen_keys:
                self._seen_keys.add("s2:rankings")
                self._rankings = list(r_list)
            return ""
        if et == "stage":
            st = ev.get("stage")
            status = str(ev.get("status") or "")
            if st == 2 and status == "skipped":
                self._stage2_skipped_note = str(ev.get("note") or "Peer review skipped.")
                return ""
            if st == 2 and status == "done":
                return self._flush_stage2_if_pending()
            if st == 3 and status == "running":
                return self._ensure_stage3_header()
            return ""
        if et == "text":
            txt = neutralize_council_markers(str(ev.get("text") or ""))
            if not txt:
                return ""
            hdr = self._ensure_stage3_header()
            self._stage3_streamed = True
            return hdr + txt
        if et == "final":
            if self._stage3_streamed:
                return ""
            resp_txt = neutralize_council_markers(neutralize_emulated_tool_blocks(str(ev.get("response") or "").strip()))
            if not resp_txt:
                return ""
            hdr = self._ensure_stage3_header()
            self._stage3_streamed = True
            return hdr + resp_txt
        return ""

    def finish(self) -> str:
        if self._footer_emitted:
            return ""
        self._footer_emitted = True
        parts: List[str] = []
        if not self._stage2_emitted and (self._reviews or self._rankings or self._stage2_skipped_note):
            s2 = self._flush_stage2_if_pending()
            if s2:
                parts.append(s2)
        if self._stage3_header_emitted:
            parts.append("\n<!-- /infinall-council-section -->")
        prefix = "".join(parts)
        if not self.marker:
            return prefix
        dt = time.perf_counter() - self._t0
        mode_tag = f"<!-- infinall-council-history:mode={self.history_mode} -->\n"
        return f"{prefix}\n\n{mode_tag}<!-- infinall-council:dt={dt:.1f}s -->\n{self.marker}"


def filter_readonly_tools(tools: Optional[list], allowed_names: List[str]) -> Optional[List[dict]]:
    if not tools or not allowed_names:
        return None
    allow = {str(n).strip().lower() for n in allowed_names if str(n).strip()}
    out: List[dict] = []
    for item in tools:
        if not isinstance(item, dict):
            continue
        fn = item.get("function") if item.get("type") == "function" else item
        if not isinstance(fn, dict):
            continue
        nm = str(fn.get("name") or "").strip().lower()
        if nm in allow:
            out.append(item)
    return out or None


def _pick_distinct_accounts(acc_store: Any, count: int) -> List[Optional[str]]:
    try:
        pool_emails = [
            str(a.get("email") or "").strip()
            for a in getattr(acc_store, "list_ready", lambda: [])()
            if isinstance(a, dict) and a.get("email")
        ]
    except Exception:
        pool_emails = []
    if not pool_emails:
        return [None] * max(1, count)
    return [pool_emails[i % len(pool_emails)] for i in range(max(1, count))]


def _prepare_member_payload(
    *,
    cfg: Any,
    model_id: str,
    conv_msgs: List[dict],
    raw_sys: str,
    active_tools: Optional[list],
    tool_choice: Any,
    ws_overview: str,
    handoff_info: Dict[str, Any],
    extra_directive: str = "",
    max_history_override: Optional[int] = None,
) -> Tuple[str, List[Dict[str, Any]], str]:
    comp = cfg.compaction
    strip_tags = list(cfg.defaults["strip_system_tags"])
    eff_sys_raw = f"{raw_sys}\n\n{extra_directive}".strip() if extra_directive else raw_sys
    sys_prompt = build_system_prompt(
        eff_sys_raw,
        active_tools,
        tool_choice,
        strip_tags,
        workspace_overview=ws_overview,
        prompt_isolation=cfg.prompt_isolation,
    )
    max_hist, _ = cfg.history_char_budget(
        model_id,
        is_compaction=False,
        is_handoff=bool(handoff_info.get("is_handoff")),
    )
    if max_history_override is not None and max_history_override > 0:
        max_hist = min(max_hist, max_history_override)
    history_turns, last_prompt, _ = prepare_infinall_turns_with_meta(
        conv_msgs,
        has_tools=bool(active_tools),
        max_history_chars=max_hist,
        keep_recent=int(comp["keep_recent_turns"]),
        strip_tags=strip_tags,
        truncate_threshold=int(comp["truncate_threshold_chars"]),
        truncate_head=int(comp["truncate_head_chars"]),
        truncate_tail=int(comp["truncate_tail_chars"]),
        handoff_info=handoff_info,
        middle_ledger_max_chars=int(comp.get("middle_ledger_max_chars") or 5200),
        preserve_recent_tool_chars=int(comp.get("preserve_recent_tool_chars") or 24000),
        anchor_max_chars=int(comp.get("anchor_max_chars") or 12000),
        keep_recent_full_tools=int(comp.get("keep_recent_full_tools") or 6),
        tool_names=extract_tool_names(active_tools),
    )
    return sys_prompt, history_turns, last_prompt


def _run_member_sync(
    *,
    eng: Any,
    cfg: Any,
    member_id: str,
    conv_msgs: List[dict],
    raw_sys: str,
    ws_overview: str,
    handoff_info: Dict[str, Any],
    preferred_email: Optional[str],
    eff_ws: bool,
    eff_th: bool,
    eff_effort: Optional[str],
    eff_research: Optional[str],
    has_tools: bool = False,
    active_tools: Optional[list] = None,
    tool_choice: Any = None,
    extra_directive: str = "",
) -> Dict[str, Any]:
    t0 = time.perf_counter()
    try:
        sys_p, hist, last_p = _prepare_member_payload(
            cfg=cfg,
            model_id=member_id,
            conv_msgs=conv_msgs,
            raw_sys=raw_sys,
            active_tools=active_tools,
            tool_choice=tool_choice,
            ws_overview=ws_overview,
            handoff_info=handoff_info,
            extra_directive=extra_directive,
        )
        chunks: List[str] = []
        used_acc = preferred_email or ""
        conv_id = ""
        err_msg = ""
        for ev in eng.chat_stream(
            message=last_p,
            model=member_id,
            system_prompt=sys_p,
            history=hist,
            web_search=eff_ws,
            thinking=eff_th,
            effort=eff_effort,
            research_mode=eff_research,
            account_email=preferred_email,
            pre_delta_failovers=int(cfg.retry.get("pre_delta_rollover_failovers", 1)),
            has_tools=has_tools,
        ):
            et = ev.get("type")
            if et == "run_started":
                used_acc = str(ev.get("account_email") or used_acc)
                conv_id = str(ev.get("conversation_id") or conv_id)
            elif et == "text":
                t = str(ev.get("text") or "")
                if t:
                    chunks.append(t)
            elif et == "error":
                err_msg = str(ev.get("message") or "Upstream error")
                break
            elif et in ("done", "run_end") and ev.get("incomplete"):
                err_msg = f"Stream incomplete ({ev.get('reason') or 'stream_incomplete'})"
                break
        txt = "".join(chunks)
        dt = time.perf_counter() - t0
        if err_msg and not txt.strip():
            return {"ok": False, "model": member_id, "text": "", "error": err_msg, "seconds": dt, "account": used_acc, "conv_id": conv_id}
        if not txt.strip():
            return {"ok": False, "model": member_id, "text": "", "error": cfg.default_empty_message, "seconds": dt, "account": used_acc, "conv_id": conv_id}
        return {"ok": True, "model": member_id, "text": txt, "error": "", "seconds": dt, "account": used_acc, "conv_id": conv_id}
    except (InfinallTerminalError, InfinallError, Exception) as exc:
        return {
            "ok": False,
            "model": member_id,
            "text": "",
            "error": str(exc),
            "seconds": time.perf_counter() - t0,
            "account": preferred_email or "",
            "conv_id": "",
        }


def run_local_council(
    *,
    eng: Any,
    acc_store: Any,
    cfg: Any,
    model_id: str,
    conv_msgs: List[dict],
    raw_sys: str,
    active_tools: Optional[list],
    tool_choice: Any,
    ws_overview: str,
    handoff_info: Dict[str, Any],
    eff_ws: bool,
    eff_th: bool,
    eff_effort: Optional[str],
    eff_research: Optional[str],
    emit_delta: Callable[[str], bool],
    emit_ping: Callable[[], bool],
    abort_ev: Any,
) -> Dict[str, Any]:
    """
    Execute a 3+1 local council:
      1) Optional read-only exploration turn via chairman (returns tool_calls to OpenCode if needed).
      2) Parallel fan-out across remaining members at full Max effort & per-member context budgets.
      3) Live-streamed Chairman synthesis at bottom under `<!-- infinall-council:v1 -->` for 1-click Copy.
    """
    preset = dict((cfg.council_presets or {}).get(model_id) or {})
    members = [str(m) for m in (preset.get("members") or []) if str(m).strip()]
    chairman = str(preset.get("chairman") or (members[-1] if members else "")).strip()
    labels_cfg = dict(preset.get("model_labels") or {})
    chairman_label = str(preset.get("chairman_label") or f"👑 الحكم النهائي — {chairman} (Max)")
    marker = str(preset.get("council_marker") or "<!-- infinall-council:v1 -->").strip()
    history_mode = str(preset.get("history_mode") or "local").strip().lower()
    tool_mode = str(preset.get("tool_mode") or "readonly_explore_then_council").strip()
    ro_allowed = list(preset.get("readonly_tools") or ["read", "glob", "grep", "webfetch", "websearch", "useai-compound_useai_read"])
    ro_tools = filter_readonly_tools(active_tools, ro_allowed) if tool_mode == "readonly_explore_then_council" else None
    member_timeout = float(preset.get("member_timeout_sec") or 240.0)
    member_draft_cap = int(preset.get("member_reply_max_chars_for_chairman") or 15000)
    quorum_min = max(1, int(preset.get("quorum_min_members") or 1))
    keepalive_sec = max(1.0, float(preset.get("stream_keepalive_sec") or 4.0))
    anonymize = bool(preset.get("anonymize_for_chairman", True))
    peer_mode = str(preset.get("peer_review") or "off").strip().lower()
    chairman_prompt = str(preset.get("chairman_prompt") or _DEFAULT_CHAIRMAN_PROMPT).strip()

    accounts_order = _pick_distinct_accounts(acc_store, max(1, len(members)))
    results_by_model: Dict[str, Dict[str, Any]] = {}

    # Phase 1: if OpenCode read-only tools are active, run chairman once with ro_tools.
    # If chairman emits read-only tool_calls, hand them right back to OpenCode; otherwise reuse its text as member reply!
    if ro_tools and chairman:
        chair_acc = accounts_order[members.index(chairman)] if chairman in members else accounts_order[0]
        explore_res = _run_member_sync(
            eng=eng,
            cfg=cfg,
            member_id=chairman,
            conv_msgs=conv_msgs,
            raw_sys=raw_sys,
            ws_overview=ws_overview,
            handoff_info=handoff_info,
            preferred_email=chair_acc,
            eff_ws=eff_ws,
            eff_th=eff_th,
            eff_effort=eff_effort,
            eff_research=eff_research,
            has_tools=True,
            active_tools=ro_tools,
            tool_choice=tool_choice,
            extra_directive=_DEFAULT_EXPLORE_DIRECTIVE,
        )
        if abort_ev.is_set():
            return {"cancelled": True}
        if explore_res.get("ok"):
            raw_exp = str(explore_res["text"])
            clean_exp, parsed_tcs = parse_emulated_tools(raw_exp, ro_tools)
            if parsed_tcs:
                ro_names = {
                    str((t.get("function") if t.get("type") == "function" else t).get("name") or "").strip().lower()
                    for t in ro_tools
                }
                safe_tcs = [
                    tc for tc in parsed_tcs
                    if str((tc.get("function") or {}).get("name") or "").strip().lower() in ro_names
                ]
                if safe_tcs:
                    return {
                        "full_text": raw_exp,
                        "clean_text": clean_exp,
                        "tool_calls": safe_tcs,
                        "used_acc": explore_res.get("account", ""),
                        "conv_id": explore_res.get("conv_id", ""),
                    }
            # No read-only tool calls emitted: check if broken tool fence or complete member text
            clean_exp, trunc_cnt = handle_truncated_tool_calls(raw_exp, clean_exp, parsed_tcs, ro_tools)
            has_unparsed = detect_unparsed_tool_blocks(raw_exp, parsed_tcs, ro_tools)
            if trunc_cnt == 0 and not has_unparsed and raw_exp.strip():
                explore_res["text"] = neutralize_emulated_tool_blocks(clean_exp or raw_exp)
                results_by_model[chairman] = explore_res

    # Phase 2: parallel fan-out across remaining members (all without active tools)
    pending_members = [m for m in members if m not in results_by_model]
    if pending_members:
        pool = ThreadPoolExecutor(max_workers=len(pending_members))
        try:
            futs = {}
            for m in pending_members:
                idx = members.index(m) if m in members else 0
                pref = accounts_order[idx % len(accounts_order)]
                futs[
                    pool.submit(
                        _run_member_sync,
                        eng=eng,
                        cfg=cfg,
                        member_id=m,
                        conv_msgs=conv_msgs,
                        raw_sys=raw_sys,
                        ws_overview=ws_overview,
                        handoff_info=handoff_info,
                        preferred_email=pref,
                        eff_ws=eff_ws,
                        eff_th=eff_th,
                        eff_effort=eff_effort,
                        eff_research=eff_research,
                        has_tools=False,
                        active_tools=None,
                    )
                ] = m

            deadline = time.monotonic() + member_timeout
            remaining = set(futs.keys())
            while remaining and not abort_ev.is_set():
                wait_slice = min(keepalive_sec, max(0.05, deadline - time.monotonic()))
                if deadline <= time.monotonic():
                    for f in remaining:
                        m = futs[f]
                        results_by_model[m] = {
                            "ok": False,
                            "model": m,
                            "text": "",
                            "error": f"Timed out after {int(member_timeout)}s",
                            "seconds": member_timeout,
                            "account": "",
                            "conv_id": "",
                        }
                    break
                done_now = []
                try:
                    for f in as_completed(list(remaining), timeout=wait_slice):
                        done_now.append(f)
                        break
                except TimeoutError:
                    emit_ping()
                    continue
                for f in done_now:
                    remaining.discard(f)
                    m = futs[f]
                    try:
                        res = f.result()
                    except Exception as exc:
                        res = {"ok": False, "model": m, "text": "", "error": str(exc), "seconds": 0.0, "account": "", "conv_id": ""}
                    if res.get("ok"):
                        res["text"] = neutralize_emulated_tool_blocks(str(res.get("text") or ""))
                    results_by_model[m] = res
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    if abort_ev.is_set():
        return {"cancelled": True}

    ok_members = [results_by_model[m] for m in members if results_by_model.get(m, {}).get("ok")]
    if len(ok_members) < quorum_min:
        errs = "; ".join(f"{m}: {results_by_model.get(m, {}).get('error', 'failed')}" for m in members)
        return {
            "err_msg": f"Council failed quorum ({len(ok_members)}/{quorum_min}): {errs}",
            "err_code": "council_quorum_failed",
            "is_term": False,
            "full_text": "",
            "tool_calls": [],
        }

    # Stream rendered member sections cleanly in deterministic config order
    rendered_parts: List[str] = []
    for m in members:
        res = results_by_model.get(m) or {"ok": False, "error": "Missing", "seconds": 0.0, "text": ""}
        lbl = str(labels_cfg.get(m) or f"{m} (Max)")
        block = format_council_member_block(
            lbl,
            float(res.get("seconds") or 0.0),
            ok=bool(res.get("ok")),
            body=str(res.get("text") or ""),
            error=str(res.get("error") or ""),
            model_id=m,
        )
        rendered_parts.append(block)
        if not emit_delta(block):
            return {"cancelled": True}

    # Optional Stage 2: Anonymized Peer Review across Stage-1 members (config: peer_review = off | on | auto)
    draft_blocks: List[str] = []
    member_tags: Dict[str, str] = {}
    for idx_m, m in enumerate(members):
        res = results_by_model.get(m) or {}
        if not res.get("ok"):
            continue
        tag = f"Response {chr(65 + idx_m)}" if anonymize else str(labels_cfg.get(m) or m)
        member_tags[m] = tag
        txt = str(res["text"]).strip()
        if len(txt) > member_draft_cap:
            txt = _compress_text_edges(txt, member_draft_cap, int(member_draft_cap * 0.65), int(member_draft_cap * 0.25))
        draft_blocks.append(f"### [{tag}]\n{txt}")

    joined_drafts = "\n\n".join(draft_blocks)
    last_u_txt = str(conv_msgs[-1].get("content") or "") if conv_msgs else ""
    want_peer = (
        len(ok_members) >= 3
        and not abort_ev.is_set()
        and (
            peer_mode == "on"
            or (peer_mode == "auto" and (len(last_u_txt) > 400 or any(k in last_u_txt.lower() for k in ("مقارن", "راجع", "خطة", "compare", "review", "architecture"))))
        )
    )
    peer_reviews: List[Dict[str, str]] = []
    if want_peer:
        def _run_peer_sync(ev_member: str, acc_hint: str) -> Dict[str, str]:
            peer_prompt = (
                "أنت الآن في مرحلة **مراجعة الأقران المجهولة (Stage 2)**.\n"
                f"قيّم باختصار ودقة نقاط القوة والضعف في الإجابات أدناه واختم بترتيب `FINAL RANKING:` (الأفضل للأقل):\n\n{joined_drafts}"
            )
            chunks_p: List[str] = []
            try:
                for pev in eng.chat_stream(
                    message=peer_prompt,
                    model=ev_member,
                    system_prompt="Provide an objective, concise peer evaluation in Arabic with FINAL RANKING at the end.",
                    history=[],
                    web_search=False,
                    thinking=eff_th,
                    effort=eff_effort,
                    research_mode=None,
                    account_email=acc_hint,
                    pre_delta_failovers=int(cfg.retry.get("pre_delta_empty_failovers", 1)),
                    has_tools=False,
                ):
                    if pev.get("type") == "text" and pev.get("text"):
                        chunks_p.append(str(pev["text"]))
            except Exception:
                return {"evaluator": ev_member, "evaluation": ""}
            return {"evaluator": ev_member, "evaluation": "".join(chunks_p).strip()}

        reviewers = [m for m in members if results_by_model.get(m, {}).get("ok")]
        p_pool = ThreadPoolExecutor(max_workers=len(reviewers))
        try:
            pfuts = {
                p_pool.submit(_run_peer_sync, rm, accounts_order[idx_r % len(accounts_order)]): rm
                for idx_r, rm in enumerate(reviewers)
            }
            for pf in as_completed(list(pfuts.keys()), timeout=member_timeout):
                if abort_ev.is_set():
                    break
                try:
                    rv = pf.result()
                    if rv.get("evaluation"):
                        peer_reviews.append(rv)
                except Exception:
                    pass
        except TimeoutError:
            pass
        finally:
            p_pool.shutdown(wait=False, cancel_futures=True)

        if peer_reviews:
            s2_block = format_peer_review_section(peer_reviews, labels_cfg=labels_cfg)
            rendered_parts.append(s2_block)
            if not emit_delta(s2_block):
                return {"cancelled": True}

    # Phase 3: Chairman synthesis streamed live
    _, chair_std = cfg.history_char_budget(chairman, is_compaction=False, is_handoff=False)
    peer_digest = "\n\n".join(f"[{labels_cfg.get(r['evaluator'], r['evaluator'])} Review]:\n{r['evaluation'][:2500]}" for r in peer_reviews)
    reserved_for_drafts = len(joined_drafts) + len(peer_digest) + len(chairman_prompt) + 3200
    chair_hist_cap = max(4000, chair_std - reserved_for_drafts)

    chair_sys, chair_hist, chair_last = _prepare_member_payload(
        cfg=cfg,
        model_id=chairman,
        conv_msgs=conv_msgs,
        raw_sys=f"{raw_sys}\n\n{chairman_prompt}".strip(),
        active_tools=None,
        tool_choice=None,
        ws_overview="",
        handoff_info=handoff_info,
        max_history_override=chair_hist_cap,
    )
    peer_ctx_section = f"\n\n[Stage 2 Peer Evaluations]:\n{peer_digest}" if peer_digest else ""
    synth_prompt = (
        f"[Original Request / Context Tail]:\n{chair_last}\n\n"
        f"[Council Member Drafts ({len(draft_blocks)} responses)]:\n{joined_drafts}"
        f"{peer_ctx_section}\n\n"
        "أصدر الآن الحكم النهائي الموحّد وفق المحاور الأربعة المحددة."
    )

    chair_hdr = f"<!-- infinall-council-section:stage3;chairman={chairman} -->\n## {chairman_label}\n\n"
    rendered_parts.append(chair_hdr)
    if not emit_delta(chair_hdr):
        return {"cancelled": True}

    chair_chunks: List[str] = []
    chair_acc = accounts_order[0]
    chair_conv = ""
    chair_err = ""
    t_chair0 = time.perf_counter()
    try:
        for ev in eng.chat_stream(
            message=synth_prompt,
            model=chairman,
            system_prompt=chair_sys,
            history=chair_hist,
            web_search=eff_ws,
            thinking=eff_th,
            effort=eff_effort,
            research_mode=eff_research,
            account_email=chair_acc,
            pre_delta_failovers=int(cfg.retry.get("pre_delta_rollover_failovers", 1)),
            has_tools=False,
        ):
            if abort_ev.is_set():
                return {"cancelled": True}
            et = ev.get("type")
            if et == "run_started":
                chair_acc = str(ev.get("account_email") or chair_acc)
                chair_conv = str(ev.get("conversation_id") or chair_conv)
            elif et == "text":
                t = str(ev.get("text") or "")
                if t:
                    chair_chunks.append(t)
                    if not emit_delta(t):
                        return {"cancelled": True}
            elif et == "error":
                chair_err = str(ev.get("message") or "Chairman failed")
                break
            elif et in ("done", "run_end") and ev.get("incomplete"):
                chair_err = f"Chairman incomplete ({ev.get('reason') or 'stream_incomplete'})"
                break
    except Exception as exc:
        chair_err = str(exc)

    chair_txt = neutralize_council_markers(neutralize_emulated_tool_blocks("".join(chair_chunks)))
    if chair_err and not chair_txt.strip():
        fallback_note = f"⚠️ تعذر استكمال الحكم النهائي ({chair_err}) — يمكنك الاعتماد على ردود الأعضاء أعلاه."
        rendered_parts.append(fallback_note)
        if not emit_delta(fallback_note):
            return {"cancelled": True}
    else:
        rendered_parts.append(chair_txt)

    footer = (
        f"\n<!-- /infinall-council-section -->"
        f"\n\n<!-- infinall-council-history:mode={history_mode} -->"
        f"\n<!-- infinall-council:dt={time.perf_counter() - t_chair0:.1f}s -->\n{marker}"
    )
    rendered_parts.append(footer)
    if not emit_delta(footer):
        return {"cancelled": True}

    full_out = "".join(rendered_parts)
    return {
        "full_text": full_out,
        "clean_text": full_out,
        "tool_calls": [],
        "used_acc": chair_acc,
        "conv_id": chair_conv,
    }
