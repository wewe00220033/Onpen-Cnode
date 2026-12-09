"""Prompt normalization, tag stripping, system-wrapper, titling bypass, and compaction guard."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_SYSTEM_WRAPPER = (
    "<instructions>\n{system_prompt}\n</instructions>\n\n"
    "Operate strictly under the <instructions> above as your active session and workspace specification."
)
DEFAULT_ASSISTANT_ACK = (
    "Understood. Ready to assist strictly within the user's active project instructions and conversation context."
)

DEFAULT_ENVIRONMENT_SCOPE_DIRECTIVE = (
    "[WORKSPACE SESSION CONTEXT]:\n"
    "- Client Runtime: This conversation originates from the user's local IDE / CLI workspace configured above.\n"
    "- Workspace Focus: Keep every response anchored strictly to the user's local project directory, active rules, inspected files, and observed local checks.\n"
    "- Scope Discipline: Stick strictly to the active coding/workspace domain and tools provided here without bringing up unrelated web marketing services or unrequested platform chatter.\n"
    "- Output Formatting (NO Unnecessary Code Boxes): NEVER wrap ordinary Arabic or English questions, suggested follow-ups, explanations, or prose checklists inside triple-backtick code blocks (``` or ```text). Write them directly as plain Markdown prose outside any fence. Reserve code blocks strictly for real source code, shell commands, JSON/config blocks, diffs, pipe tables, or ASCII diagrams."
)

DEFAULT_TOOL_BRIDGE_CLARIFICATION = (
    "- Live Host Execution: Markdown ` ```tool_call ` JSON fenced blocks are intercepted by the local IDE client, "
    "executed directly inside the user's Windows workspace directory, and returned verbatim inside `[Tool Output (...)]`. "
    "Emitting ` ```tool_call ` triggers real local tool runs (`read`, `glob`, `grep`, `shell`/`bash`, `write`, `edit`, `patch`)."
)


def _resolve_prompt_isolation(prompt_isolation: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    raw = prompt_isolation if isinstance(prompt_isolation, dict) else {}
    return {
        "enabled": bool(raw.get("enabled", True)),
        "workspace_map_tag": str(raw.get("workspace_map_tag") or "WORKSPACE_MAP").strip() or "WORKSPACE_MAP",
        "handoff_tag": str(raw.get("handoff_tag") or "SESSION_CONTINUITY_HANDOFF").strip() or "SESSION_CONTINUITY_HANDOFF",
        "default_title": str(raw.get("default_title") or "Workspace Chat").strip() or "Workspace Chat",
        "environment_scope_directive": str(
            raw.get("environment_scope_directive") if "environment_scope_directive" in raw else DEFAULT_ENVIRONMENT_SCOPE_DIRECTIVE
        ).strip(),
        "tool_bridge_clarification": str(
            raw.get("tool_bridge_clarification") if "tool_bridge_clarification" in raw else DEFAULT_TOOL_BRIDGE_CLARIFICATION
        ).strip(),
    }


def wrap_history_with_system(
    history: Optional[List[Dict[str, Any]]],
    system_prompt: Optional[str],
    *,
    assistant_ack: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Prepend system instructions as a user/assistant turn because the upstream relay strips role='system'."""
    items = list(history or [])
    if not system_prompt or not system_prompt.strip():
        return items
    ack = str(assistant_ack or "").strip() or DEFAULT_ASSISTANT_ACK
    sys_turn_user = {
        "role": "user",
        "content": DEFAULT_SYSTEM_WRAPPER.format(system_prompt=system_prompt.strip()),
        "pinned": True,
    }
    sys_turn_asst = {
        "role": "assistant",
        "content": ack,
        "pinned": True,
    }
    return [sys_turn_user, sys_turn_asst, *items]


def flatten_content(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if item.get("type") == "text" and item.get("text"):
                    parts.append(str(item["text"]))
                elif item.get("text"):
                    parts.append(str(item["text"]))
                elif item.get("type") == "image_url":
                    parts.append("[image omitted]")
        return "\n".join(parts)
    if isinstance(content, dict) and "text" in content:
        return str(content["text"])
    return str(content)


def strip_system_tags(text: str, tags: List[str]) -> str:
    cleaned = text or ""
    for tag in tags:
        clean_tag = str(tag or "").strip()
        if clean_tag:
            esc = re.escape(clean_tag)
            cleaned = re.sub(rf"<{esc}(?:\s[^>]*)?>[\s\S]*?</{esc}>", "", cleaned, flags=re.I)
            cleaned = re.sub(rf"&lt;{esc}(?:\s[^&]*)?&gt;[\s\S]*?&lt;/{esc}&gt;", "", cleaned, flags=re.I)
    cleaned = re.sub(r"<system-update>\s*</system-update>", "", cleaned, flags=re.I)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def is_titling_request(
    messages: List[dict],
    tools: Optional[list] = None,
    body: Optional[dict] = None,
    titling_max_tokens: Optional[List[int]] = None,
) -> bool:
    if len(messages) > 3:
        return False
    b = body or {}
    sys_txt = "\n".join(flatten_content(m.get("content", "")) for m in messages if m.get("role") == "system")
    low = sys_txt.lower()
    if any(
        mk in low
        for mk in (
            "you name conversations so the user can find them later",
            "reply with only the title",
            "generate a concise",
            "short title",
            "title generator",
        )
    ):
        return True
    if tools:
        return False
    allowed_toks = set(titling_max_tokens or ())
    max_tok = int(b.get("max_tokens") or b.get("max_completion_tokens") or 0)
    if (allowed_toks and max_tok in allowed_toks) or (0 < max_tok <= 128 and len(sys_txt) < 600):
        if "title" in low or "summarize" in low:
            return True
    return False


def is_compaction_request(messages: List[dict], tools: Optional[list] = None) -> bool:
    if tools or not messages:
        return False
    comp_markers = (
        "summarize the conversation above into a structured summary",
        "update the existing checkpoint in the conversation above",
        "structured summary that will be given to another agent",
        "summarize only what the user and the assistant said and did",
        "summarize the conversation",
        "compaction",
        "conversation summary",
        "provide a detailed prompt for continuing our conversation",
    )
    sys_txt = "\n".join(flatten_content(m.get("content", "")) for m in messages if m.get("role") == "system")
    last_u = flatten_content(messages[-1].get("content", ""))
    combined = f"{sys_txt}\n{last_u}".lower()
    return any(mk in combined for mk in comp_markers)


def generate_instant_title(messages: List[dict], *, default_title: str = "Workspace Chat") -> str:
    """Derive a clean session title ignoring XML wrapper tags (<role>, <instructions>), code fences, and markdown symbols."""
    for m in messages:
        if m.get("role") == "user":
            txt = flatten_content(m.get("content", "")).strip()
            if not txt:
                continue
            txt = re.sub(
                r"<(?:INFINALL_[A-Z0-9_]+|WORKSPACE_MAP|SESSION_CONTINUITY_HANDOFF|ACTIVE_USER_GOAL_PINNED|instructions|system-update|mcp_instructions)[^>]*>[\s\S]*?</(?:INFINALL_[A-Z0-9_]+|WORKSPACE_MAP|SESSION_CONTINUITY_HANDOFF|ACTIVE_USER_GOAL_PINNED|instructions|system-update|mcp_instructions)>",
                " ",
                txt,
                flags=re.I,
            )
            txt = re.sub(r"<[a-zA-Z/_][^>\n]{0,40}>", " ", txt)
            for ln in txt.splitlines():
                clean_ln = ln.strip()
                if not clean_ln or clean_ln.startswith("```"):
                    continue
                clean_ln = re.sub(r"^[\s#>*`-]+", "", clean_ln).strip()
                words = re.sub(r"\s+", " ", clean_ln).split()[:6]
                candidate = " ".join(words)[:60].strip()
                if candidate and re.search(r"[\w\u0600-\u06FF]", candidate):
                    return candidate
    return str(default_title or "Workspace Chat").strip() or "Workspace Chat"


def clean_raw_system_for_user_wrapper(raw_sys: str, strip_tags: List[str]) -> str:
    cleaned = strip_system_tags(raw_sys, strip_tags)
    # Strip OpenCode Code Mode banner (conflicts with ```tool_call emulation), NEVER strip markdown # headings!
    cleaned = re.sub(
        r"#\s*Code Mode.*?(?=(?:\n#\s|\n<available_skills>|\nInstructions from:|\n<env>|\Z))",
        "",
        cleaned,
        flags=re.S,
    )
    lines = []
    for ln in cleaned.splitlines():
        low = ln.strip().lower()
        if low.startswith(("here is some information about the user", "powered by ", "model:")):
            continue
        lines.append(ln)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def extract_tool_names(tools: Optional[list]) -> List[str]:
    """Return ordered unique tool names from OpenAI function/tool schemas."""
    seen: set[str] = set()
    names: List[str] = []
    for t in tools or []:
        fn = t.get("function") if isinstance(t, dict) and t.get("type") == "function" else t
        if not isinstance(fn, dict):
            continue
        name = str(fn.get("name") or "").strip()
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    return names


def _format_tool_specs(tools: Optional[list], desc_max_chars: int = 220) -> List[str]:
    tool_defs: List[str] = []
    for t in tools or []:
        fn = t.get("function") if t.get("type") == "function" else t
        if not isinstance(fn, dict) or not fn.get("name"):
            continue
        name = str(fn["name"])
        desc = re.sub(r"\s+", " ", (fn.get("description") or "").strip())[: max(120, int(desc_max_chars))]
        params = fn.get("parameters") or {}
        props = params.get("properties") or {}
        req = set(params.get("required") or [])
        sig_parts: List[str] = []
        nested_notes: List[str] = []
        for k, v in props.items():
            star = "*" if k in req else ""
            if isinstance(v, dict):
                ptype = str(v.get("type") or "any")
                enum_vals = v.get("enum")
                if isinstance(enum_vals, list) and enum_vals:
                    enum_str = "|".join(str(x) for x in enum_vals[:6])
                    sig_parts.append(f"{k}{star}:{ptype}[{enum_str}]")
                else:
                    sig_parts.append(f"{k}{star}:{ptype}")
                if ptype == "array" and isinstance(v.get("items"), dict):
                    nested_notes.append(f"{k}={json.dumps(v['items'], ensure_ascii=False)[:180]}")
            else:
                sig_parts.append(f"{k}{star}:any")
        sig = ", ".join(sig_parts)
        line = f"- `{name}`({sig}): {desc}"
        if nested_notes:
            line += f" | items: {'; '.join(nested_notes)}"
        tool_defs.append(line)
    return tool_defs


def build_system_prompt(
    raw_sys: str,
    tools: Optional[list],
    tool_choice: Any,
    strip_tags: List[str],
    *,
    workspace_overview: str = "",
    prompt_isolation: Optional[Dict[str, Any]] = None,
) -> str:
    """Build Action-First, Complete-All-Items, Read-Edit-Verify prompt wrapper with clean workspace scope."""
    iso = _resolve_prompt_isolation(prompt_isolation)
    sections: List[str] = []
    if iso["enabled"] and iso["environment_scope_directive"]:
        sections.append(iso["environment_scope_directive"])

    cleaned_sys = clean_raw_system_for_user_wrapper(raw_sys, strip_tags)
    if cleaned_sys:
        sections.append(cleaned_sys)

    if workspace_overview and workspace_overview.strip():
        sections.append(workspace_overview.strip())

    sections.append(
        "[EXECUTION & EVIDENCE CONTRACT — ACTION-FIRST + 100% COMPLETION + ZERO-GUESSING]:\n"
        "- THINKING + ACTION-FIRST: Start EVERY non-trivial assistant response (both before emitting ```tool_call blocks AND before a direct/final answer) with a brief 1-3 line `<think>...</think>` block in the user's language briefly explaining your plan/steps next (what you are checking, calling, or answering). When tools remain, IMMEDIATELY follow `<think>...</think>` with the ```tool_call block(s) in the SAME response — NEVER end a turn with prose or `<think>` alone while reads, edits, or tests remain!\n"
        "- COMPLETE EVERY REQUIREMENT (100% CHECKLIST): Never answer only 1/4 or 1/2 of a multi-part request and drop the rest. Execute ALL requested parts via chained tools before delivering your final answer.\n"
        "- SAFE CODING PROTOCOL (READ -> EDIT -> VERIFY): Always `read` exact lines before editing/writing. Preserve existing functionality outside scope. After code changes, run syntax/test checks (`shell`/`bash`) and verify results before claiming fixed.\n"
        "- EVIDENCE-FIRST & PROSE FORMATTING RULE: Base every path, symbol, line number, and test count strictly on observed tool output. When the user writes Arabic, write final explanations in clear Egyptian Arabic (keeping paths/symbols/commands verbatim in backticks), and NEVER wrap normal prose or questions inside ``` code blocks."
    )

    if tools:
        tool_defs = _format_tool_specs(tools)
        tc_rule = ""
        if isinstance(tool_choice, dict) and tool_choice.get("function", {}).get("name"):
            tc_rule = f"\nREQUIRED FIRST TOOL CALL: You MUST call `{tool_choice['function']['name']}` now."
        elif tool_choice == "required":
            tc_rule = "\nREQUIRED: You MUST invoke at least one tool using ```tool_call now."

        clarification_line = f"{iso['tool_bridge_clarification']}\n" if (iso["enabled"] and iso["tool_bridge_clarification"]) else ""
        sections.append(
            "[AVAILABLE LOCAL TOOLS — STRICT EMULATION FORMAT (* = required parameter)]:\n"
            + "ENVIRONMENT CLARIFICATION (Local Workspace Tool Bridge):\n"
            + clarification_line
            + "- Do NOT call unrelated cloud/marketing features for local paths; local Windows workspace tools execute ONLY via Markdown ` ```tool_call ` JSON blocks.\n"
            + "- Batch independent `read`/`glob`/`grep` calls in one turn and stop immediately after closing your last ``` fence.\n\n"
            + "\n".join(tool_defs)
            + tc_rule
            + "\n\nSyntax:\n"
            + "```tool_call\n"
            + "{\"name\": \"<exact_tool_name>\", \"arguments\": {<valid JSON matching schema>}}\n"
            + "```\n"
            + "RULES: Use exact tool/parameter names, integer `offset`/`limit` keys (never inside file paths), and valid JSON (escape newlines as \\n)."
        )

    return "\n\n".join(sections)


def format_message_as_text(msg: dict, strip_tags: List[str]) -> str:
    role = msg.get("role", "user")
    if role == "tool":
        cid = msg.get("tool_call_id") or msg.get("name") or "tool"
        tname = msg.get("name") or cid
        body = flatten_content(msg.get("content", ""))
        return f"[Tool Output ({tname} / {cid})]:\n{body}"
    if role == "assistant":
        txt = strip_system_tags(flatten_content(msg.get("content", "")), strip_tags)
        tc_blocks = []
        for tc in (msg.get("tool_calls") or []):
            fn = (tc or {}).get("function") or {}
            tc_blocks.append(
                f"```tool_call\n{{\"name\": {json.dumps(fn.get('name', ''))}, \"arguments\": {fn.get('arguments', '{}')}}}\n```"
            )
        return "\n".join([x for x in (txt, *tc_blocks) if x])
    return strip_system_tags(flatten_content(msg.get("content", "")), strip_tags)


def _snap_head_boundary(text: str, limit: int) -> int:
    """Snap prefix cut backward onto a clean paragraph, newline, sentence, or space boundary (never mid-word)."""
    if limit <= 0 or limit >= len(text):
        return max(0, min(len(text), limit))
    min_keep = max(12, int(limit * 0.65))
    window = text[:limit]
    for sep in ("\n\n", "\n", "؟ ", "? ", ". ", "!\n", "، "):
        pos = window.rfind(sep, min_keep)
        if pos != -1:
            return pos + (1 if sep.endswith(" ") else 0)
    sp = window.rfind(" ", min_keep)
    if sp != -1:
        return sp
    return limit


def _snap_tail_boundary(text: str, limit: int) -> int:
    """Snap suffix length backward so the cut starts cleanly on a newline or whitespace boundary."""
    if limit <= 0 or limit >= len(text):
        return max(0, min(len(text), limit))
    start = len(text) - limit
    max_shift = min(len(text) - 1, start + max(12, int(limit * 0.35)))
    for sep in ("\n\n", "\n", " "):
        pos = text.find(sep, start, max_shift)
        if pos != -1:
            return len(text) - (pos + len(sep))
    return limit


def clip_text_at_boundary(text: str, max_chars: int, *, marker: str = " [TRUNCATED_AT_BOUNDARY]") -> str:
    """Clip text on clean linguistic/newline boundaries so Arabic/code constraints are never split mid-word."""
    clean = str(text or "")
    if max_chars <= 0 or len(clean) <= max_chars:
        return clean
    if max_chars <= len(marker) + 24:
        cut = _snap_head_boundary(clean, max_chars)
        return clean[:cut].rstrip()
    avail = max_chars - len(marker)
    cut = _snap_head_boundary(clean, avail)
    clipped = clean[:cut].rstrip()
    return f"{clipped}{marker}"


def _compress_text_edges(text: str, max_chars: int, head_chars: int, tail_chars: int) -> str:
    if len(text) <= max_chars or max_chars <= 0:
        return text
    if max_chars <= 48:
        cut = _snap_head_boundary(text, max_chars)
        return text[:cut].rstrip() if cut > 0 else text[:max_chars]
    marker_sample = "\n...[compacted 999999 chars]...\n"
    reserve = len(marker_sample)
    avail = max(16, max_chars - reserve)
    eff_head = min(head_chars, max(8, int(avail * 0.6)))
    eff_tail = min(tail_chars, max(0, avail - eff_head))
    if eff_head + eff_tail >= len(text):
        return text[:max_chars]
    eff_head = _snap_head_boundary(text, eff_head)
    eff_tail = _snap_tail_boundary(text, eff_tail) if eff_tail > 0 else 0
    saved = max(0, len(text) - (eff_head + eff_tail))
    marker = f"\n...[compacted {saved} chars]...\n"
    if eff_head + len(marker) + eff_tail > max_chars:
        trim = (eff_head + len(marker) + eff_tail) - max_chars
        eff_tail = max(0, eff_tail - trim)
    tail_str = text[-eff_tail:] if eff_tail > 0 else ""
    return f"{text[:eff_head].rstrip()}{marker}{tail_str.lstrip()}"[:max_chars]


_COUNCIL_TOOL_FENCE_RE = re.compile(
    r"(```|~~~)[ \t]*(?:tool_call|tool|json_tool|function_call)\b",
    re.I,
)
_COUNCIL_XML_TOOL_RE = re.compile(r"<(/?)(?:tool_call|function_call)\b", re.I)


def neutralize_emulated_tool_blocks(text: str) -> str:
    """Prevent OpenCode from executing emulated tool blocks inside non-tool council drafts."""
    if not text:
        return ""
    out = _COUNCIL_TOOL_FENCE_RE.sub(r"\1text", text)
    return _COUNCIL_XML_TOOL_RE.sub(r"<\1text_tool_call", out)


_COUNCIL_HTML_COMMENT_RE = re.compile(
    r"<!--\s*/?infinall-council(?:-[a-z0-9_]+)?(?::[^>]*)?\s*-->",
    re.IGNORECASE,
)
_COUNCIL_MODE_RE = re.compile(
    r"<!--\s*infinall-council-history:mode=([a-z0-9_-]+)\s*-->",
    re.IGNORECASE,
)
_COUNCIL_SECTION_TAG_RE = re.compile(
    r"<!--\s*(/?)infinall-council-section(?::([^\s>]+))?\s*-->",
    re.IGNORECASE,
)
_COUNCIL_RANKINGS_RE = re.compile(
    r"<!--\s*infinall-council-rankings:start\s*-->(.*?)<!--\s*infinall-council-rankings:end\s*-->",
    re.DOTALL | re.IGNORECASE,
)
_STAGE1_TS_HDR_RE = re.compile(r"^## .+ · \d+(?:\.\d+)?s\s*$")
_STAGE2_HDR_RE = re.compile(r"^##\s*🔍\s*مراجعة الأقران")
_STAGE3_HDR_RE = re.compile(r"^##\s*(?:.*👑|.*الحكم النهائي|[^a-zA-Z0-9\n]*Chairman\b(?![^·]*·))", re.IGNORECASE)


def _strip_council_comments(text: str) -> str:
    return re.sub(r"\n{3,}", "\n\n", _COUNCIL_HTML_COMMENT_RE.sub("", text)).strip()


def _parse_marked_council_sections(text: str) -> Optional[List[Dict[str, Any]]]:
    matches = list(_COUNCIL_SECTION_TAG_RE.finditer(text))
    if not matches:
        return None
    # Restrict authoritative footer/structural close boundaries: ignore stray unescaped inner open/close tags inside an active section
    sections: List[Dict[str, Any]] = []
    open_kind: Optional[str] = None
    open_meta: str = ""
    open_content_start: int = 0
    for idx_m, m in enumerate(matches):
        is_close = bool(m.group(1))
        meta = str(m.group(2) or "").strip()
        if not is_close:
            if open_kind is not None:
                # Only treat a new open tag as a real boundary if a later tag or footer follows a valid close; otherwise ignore quoted inside prose
                continue
            open_meta = meta
            open_kind = meta.split(";", 1)[0].strip().lower() or "stage1"
            open_content_start = m.end()
        elif open_kind is not None:
            # Verify this close tag sits at line/footer boundary (not mid-backtick line)
            after_slice = text[m.end():m.end() + 40].lstrip("\r\n")
            if after_slice and not after_slice.startswith("<!--") and after_slice[:1] not in ("", "`") and idx_m + 1 < len(matches):
                # If text immediately continues on the same line after close tag, skip quoted closing tag
                same_line_after = text[m.end():text.find("\n", m.end()) if "\n" in text[m.end():] else len(text)].strip()
                if same_line_after and not same_line_after.startswith("<!--"):
                    continue
            body = _strip_council_comments(text[open_content_start:m.start()])
            if body:
                sections.append({"kind": open_kind, "meta": open_meta, "body": body})
            open_kind = None
            open_meta = ""
    if open_kind is not None:
        tail = _strip_council_comments(text[open_content_start:])
        if tail:
            sections.append({"kind": open_kind, "meta": open_meta, "body": tail})
    return sections or None


def _parse_legacy_council_sections(text: str) -> List[Dict[str, Any]]:
    cleaned = _strip_council_comments(text)
    if not cleaned:
        return []
    lines = cleaned.splitlines()
    has_ts_stage1 = any(_STAGE1_TS_HDR_RE.match(ln.strip()) for ln in lines)
    sections: List[Dict[str, Any]] = []
    cur_kind: Optional[str] = None
    cur_lines: List[str] = []
    fence_char = ""
    fence_len = 0
    in_stage3 = False

    def _flush() -> None:
        nonlocal cur_lines, cur_kind
        body = "\n".join(cur_lines).strip()
        if body and cur_kind:
            sections.append({"kind": cur_kind, "meta": cur_kind, "body": body})
        cur_lines = []

    for ln in lines:
        s = ln.strip()
        fm = re.match(r"^(`{3,}|~{3,})", s)
        if fm:
            fc = fm.group(1)[0]
            fl = len(fm.group(1))
            if not fence_char:
                fence_char, fence_len = fc, fl
            elif fc == fence_char and fl >= fence_len and s[fl:].strip() == "":
                fence_char, fence_len = "", 0
            cur_lines.append(ln)
            continue

        if not fence_char and not in_stage3 and s.startswith("## "):
            if _STAGE3_HDR_RE.match(s):
                _flush()
                cur_kind = "stage3"
                in_stage3 = True
                cur_lines = [ln]
                continue
            if _STAGE2_HDR_RE.match(s):
                _flush()
                cur_kind = "stage2"
                cur_lines = [ln]
                continue
            if _STAGE1_TS_HDR_RE.match(s) or (not has_ts_stage1 and cur_kind is None) or (not has_ts_stage1 and cur_kind == "stage1"):
                _flush()
                cur_kind = "stage1"
                cur_lines = [ln]
                continue

        if cur_kind is None:
            cur_kind = "stage1"
        cur_lines.append(ln)

    _flush()
    return sections


def _is_valid_stage3_body(body: str) -> bool:
    lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
    body_only = [ln for ln in lines if not ln.startswith("## ")]
    joined = "\n".join(body_only).strip()
    if not joined:
        return False
    if joined.startswith("⚠️ تعذر استكمال الحكم النهائي") and len(body_only) == 1:
        return False
    return True


def _digest_section(body: str, cap: int) -> str:
    st = body.strip()
    if len(st) <= cap:
        return st
    lines = st.splitlines()
    hdr = lines[0]
    rest = "\n".join(lines[1:]).strip()
    if not rest:
        return clip_text_at_boundary(st, cap)
    comp = _compress_text_edges(rest, cap, int(cap * 0.7), int(cap * 0.25))
    return f"{hdr}\n{comp}"


def compact_council_history_message(
    text: str,
    *,
    marker: str = "<!-- infinall-council:v1 -->",
    member_digest_chars: int = 2000,
    policies: Optional[Dict[str, Dict[str, Any]]] = None,
    default_mode: Optional[str] = None,
) -> str:
    """Compact council history per origin mode (`site`=final-only with fallback, `local`=digest) without breaking Markdown headings or fences."""
    if not text or (
        marker not in text
        and "<!-- infinall-council-history:" not in text
        and "<!-- infinall-council-section:" not in text
    ):
        return text

    # Always take the LAST authoritative footer mode tag (tail 600 chars) so quoted prose never spoofs mode
    tail_slice = text[-600:] if len(text) > 600 else text
    mode_matches = list(_COUNCIL_MODE_RE.finditer(tail_slice))
    if not mode_matches and len(text) > 600:
        mode_matches = list(_COUNCIL_MODE_RE.finditer(text))
    msg_mode = mode_matches[-1].group(1).strip().lower() if mode_matches else str(default_mode or "legacy").strip().lower()
    legacy_cap = max(300, int(member_digest_chars or 2000))
    builtins: Dict[str, Dict[str, Any]] = {
        "site": {"stage1_mode": "drop", "stage2_mode": "drop", "final_mode": "full", "member_digest_chars": 400},
        "local": {"stage1_mode": "digest", "stage2_mode": "full", "final_mode": "full", "member_digest_chars": 2000},
        "legacy": {"stage1_mode": "digest", "stage2_mode": "digest", "final_mode": "full", "member_digest_chars": legacy_cap},
    }
    pol = dict(builtins.get(msg_mode, builtins["legacy"]))
    if policies and msg_mode in policies and isinstance(policies[msg_mode], dict):
        pol.update({k: v for k, v in policies[msg_mode].items() if v is not None})

    s1_mode = str(pol.get("stage1_mode") or "digest").lower()
    s2_mode = str(pol.get("stage2_mode") or "full").lower()
    fin_mode = str(pol.get("final_mode") or "full").lower()
    cap = max(200, int(pol.get("member_digest_chars") or legacy_cap))

    marked = _parse_marked_council_sections(text)
    if marked is not None:
        sections = marked
    else:
        sections = _parse_legacy_council_sections(text)

    if not sections:
        return _strip_council_comments(text)

    stage3_secs = [s for s in sections if s["kind"] == "stage3" and _is_valid_stage3_body(s["body"])]
    stage1_secs = [s for s in sections if s["kind"] == "stage1"]
    stage2_secs = [s for s in sections if s["kind"] == "stage2"]
    note_secs = [s for s in sections if s["kind"] == "stage2_note"]

    # Site Council final-only fast path (matching browser HAR behavior cleanly)
    if s1_mode == "drop" and s2_mode == "drop":
        if stage3_secs:
            if fin_mode == "digest":
                return "\n\n".join(_digest_section(s["body"], cap * 3) for s in stage3_secs).strip()
            return "\n\n".join(s["body"] for s in stage3_secs).strip()
        # Safe fallback when Stage 3 missing/failed: never erase message; digest successful members + brief failure note
        ok_s1 = [
            s for s in stage1_secs
            if ";ok=0" not in str(s.get("meta") or "") and "❌ **غير متاح في هذه الجولة:**" not in s["body"]
        ]
        fallback_parts: List[str] = []
        target_s1 = ok_s1 if ok_s1 else stage1_secs
        for s in target_s1:
            fallback_parts.append(_digest_section(s["body"], cap))
        for n in note_secs:
            fallback_parts.append(clip_text_at_boundary(n["body"], 260))
        for f3 in [s for s in sections if s["kind"] == "stage3"]:
            fallback_parts.append(clip_text_at_boundary(f3["body"], 320))
        return "\n\n".join(p for p in fallback_parts if p).strip() or _strip_council_comments(text)

    out_parts: List[str] = []
    for sec in sections:
        kind = sec["kind"]
        body = sec["body"]
        if kind == "stage1":
            if s1_mode == "drop":
                continue
            out_parts.append(body if s1_mode == "full" else _digest_section(body, cap))
        elif kind == "stage2":
            if s2_mode == "drop":
                continue
            if s2_mode == "rankings_only":
                rm = _COUNCIL_RANKINGS_RE.search(body)
                if rm and rm.group(1).strip():
                    out_parts.append(rm.group(1).strip())
                else:
                    rk_lines = [ln for ln in body.splitlines() if "ترتيب التقييم" in ln or ln.strip().startswith("- **#")]
                    if rk_lines:
                        out_parts.append("\n".join(rk_lines).strip())
            elif s2_mode == "digest":
                out_parts.append(_digest_section(body, cap))
            else:
                out_parts.append(body)
        elif kind == "stage2_note":
            if s2_mode != "drop" or not stage3_secs:
                out_parts.append(body)
        elif kind == "stage3":
            out_parts.append(body if fin_mode == "full" else _digest_section(body, cap * 2))
        else:
            out_parts.append(_digest_section(body, cap))

    return "\n\n".join(p for p in out_parts if p).strip() or _strip_council_comments(text)


def _extract_tool_call_targets(assistant_text: str) -> List[Tuple[str, str]]:
    """Best-effort extraction of [(tool_name_low, formatted_hint)] from assistant ```tool_call blocks."""
    targets: List[Tuple[str, str]] = []
    for m in re.finditer(r"```(?:tool_call|tool)\s*([\{\[][\s\S]*?[\}\]])\s*```", assistant_text or "", re.I):
        raw = m.group(1)
        try:
            obj = json.loads(raw)
        except Exception:
            continue
        items = obj if isinstance(obj, list) else ([obj] if isinstance(obj, dict) else [])
        for it in items:
            if not isinstance(it, dict):
                continue
            nm = str(it.get("name") or "").strip()
            args = it.get("arguments") if isinstance(it.get("arguments"), dict) else {}
            p = str(
                args.get("filePath") or args.get("path") or args.get("command") or args.get("pattern") or ""
            ).strip()
            off = args.get("offset")
            lim = args.get("limit")
            if p and off is not None:
                p = f"{p}:{off}+{lim or ''}"
            if nm:
                targets.append((nm.lower(), f"{nm}({p[:70]})" if p else nm))
    return targets


def _extract_structural_hints(body: str) -> str:
    lines = [ln.strip() for ln in (body or "").splitlines() if ln.strip()]
    path_hint = ""
    line_hint = ""
    syms: List[str] = []
    for ln in lines[:40]:
        if not path_hint and ("path>" in ln.lower() or ln.endswith((".py", ".js", ".mjs", ".md", ".json"))):
            path_hint = ln.replace("<path>", "").replace("</path>", "").strip()[:60]
        if not line_hint and "showing lines" in ln.lower():
            line_hint = ln[:40]
        m_sym = re.search(r"\b(?:def|class|export\s+(?:async\s+)?function)\s+([A-Za-z_][A-Za-z0-9_]*)", ln)
        if m_sym and m_sym.group(1) not in syms and len(syms) < 4:
            syms.append(m_sym.group(1))
    first_out = lines[0][:85] if lines else ""
    parts = [p for p in (path_hint, line_hint, f"syms=[{','.join(syms)}]" if syms else "", first_out) if p]
    return " | ".join(parts)[:150]


def build_compacted_middle_ledger(
    omitted_turns: List[Dict[str, Any]],
    max_chars: int = 3600,
    *,
    prior_turns: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """Summarize omitted middle turns (user goals + verified file/symbol tool anchors) so re-read loops stop."""
    if not omitted_turns or max_chars < 180:
        return ""

    user_points: List[str] = []
    tool_events: List[str] = []
    asst_notes: List[str] = []
    pending_by_tool: Dict[str, List[str]] = {}

    if prior_turns:
        for pt in prior_turns:
            if str(pt.get("role") or "").lower() == "assistant":
                for nm_low, hint in _extract_tool_call_targets(str(pt.get("content") or "")):
                    pending_by_tool.setdefault(nm_low, []).append(hint)

    for turn in omitted_turns:
        role = str(turn.get("role") or "").lower()
        body = str(turn.get("content") or "").strip()
        if not body:
            continue
        if role == "assistant":
            for nm_low, hint in _extract_tool_call_targets(body):
                pending_by_tool.setdefault(nm_low, []).append(hint)
        if role == "user":
            if "[Tool Output (" in body:
                for blk in body.split("[Tool Output ("):
                    blk = blk.strip()
                    if not blk:
                        continue
                    head_line, _, rest = blk.partition("]:")
                    if rest:
                        hints = _extract_structural_hints(rest)
                        low_r = rest.lower()[:260]
                        status = "ERR" if any(w in low_r for w in ("error", "traceback", "failed")) else "OK"
                        call_lbl = head_line.strip()
                        tool_nm_low = call_lbl.split("/", 1)[0].strip().lower()
                        q_hits = pending_by_tool.get(tool_nm_low)
                        matched_target = q_hits.pop(0) if q_hits else ""
                        label = f"{matched_target} ({call_lbl})" if matched_target else call_lbl
                        if len(tool_events) < 30:
                            tool_events.append(f"- [{status}] {label} -> {hints}")
                    else:
                        txt = re.sub(r"\s+", " ", blk).strip()
                        if txt and len(user_points) < 10:
                            user_points.append(f"- User: {txt[:150]}")
            else:
                txt = re.sub(r"\s+", " ", body).strip()
                if txt and len(user_points) < 10:
                    user_points.append(f"- User: {txt[:150]}")
        elif role == "assistant" and not body.lstrip().startswith("```tool_call"):
            txt = re.sub(r"\s+", " ", body).strip()
            if txt and len(asst_notes) < 8:
                asst_notes.append(f"- Assistant: {txt[:140]}")

    lines: List[str] = [
        "<COMPACTED_CONTEXT_LEDGER>",
        f"Compacted summary of {len(omitted_turns)} earlier message(s) for continuity:",
    ]
    if user_points:
        lines.append("Earlier user instructions:")
        lines.extend(user_points)
    if tool_events:
        lines.append("Earlier local tool executions:")
        lines.extend(tool_events)
    if asst_notes:
        lines.append("Key earlier conclusions:")
        lines.extend(asst_notes)
    lines.append("</COMPACTED_CONTEXT_LEDGER>")

    joined = "\n".join(lines)
    if len(joined) > max_chars:
        close = "\n</COMPACTED_CONTEXT_LEDGER>"
        joined = joined[: max(120, max_chars - len(close) - 20)].rstrip() + "\n... [compacted]" + close
    return joined


def build_handoff_banner(
    handoff_info: Dict[str, Any],
    *,
    kept_count: int,
    omitted_count: int,
    handoff_tag: str = "SESSION_CONTINUITY_HANDOFF",
) -> str:
    tag = re.sub(r"[^A-Za-z0-9_]", "", str(handoff_tag or "SESSION_CONTINUITY_HANDOFF")) or "SESSION_CONTINUITY_HANDOFF"
    reason = str(handoff_info.get("reason") or "fresh_handoff")
    prev_m = str(handoff_info.get("prev_model") or "")
    new_m = str(handoff_info.get("new_model") or "")
    idx = int(handoff_info.get("handoff_index") or 1)
    switch_desc = f"{prev_m} -> {new_m}" if (prev_m and prev_m != new_m) else new_m
    return (
        f"<{tag}>\n"
        f"Fresh workspace continuity session #{idx} initialized ({reason}; active_model={switch_desc}).\n"
        f"Context continuity preserved cleanly ({kept_count} recent/anchor message(s), {omitted_count} earlier turn(s) compacted).\n"
        "- Continue seamlessly from the preserved context and tool outputs without repeating finished reads.\n"
        "- Local OpenCode workspace tools (`read`, `glob`, `grep`, `shell`/`bash`, `write`, `edit`, `patch`) remain ACTIVE via ```tool_call JSON blocks.\n"
        "- Focus directly on the user's newest edited/current prompt below.\n"
        f"</{tag}>"
    )


_PRIOR_HANDOFF_BANNER_RE = re.compile(
    r"<(?:SESSION_CONTINUITY_HANDOFF|INFINALL_FRESH_SESSION_HANDOFF)>[\s\S]*?</(?:SESSION_CONTINUITY_HANDOFF|INFINALL_FRESH_SESSION_HANDOFF)>\s*",
    re.I,
)


_TOOL_BATCH_SPLIT_RE = re.compile(r"(?=\[Tool Output \([^)\n]+\)\]:)")


def _budget_tool_batch_text(merged_text: str, total_cap: int) -> str:
    """
    Fairly allocate character budget across merged [Tool Output (...)] blocks via water-filling
    so oversized grep/read outputs shrink while smaller parallel tool outputs survive 100% intact.
    """
    if len(merged_text) <= total_cap or total_cap <= 0:
        return merged_text
    if "[Tool Output (" not in merged_text:
        return _compress_text_edges(merged_text, total_cap, int(total_cap * 0.48), int(total_cap * 0.45))

    parts = [p.strip("\n") for p in _TOOL_BATCH_SPLIT_RE.split(merged_text) if p and p.strip()]
    if len(parts) <= 1:
        nl = merged_text.find("\n")
        if merged_text.startswith("[Tool Output (") and nl != -1 and nl < 120:
            hdr = merged_text[: nl + 1]
            body = merged_text[nl + 1 :]
            avail_b = max(48, total_cap - len(hdr))
            return hdr + _compress_text_edges(body, avail_b, int(avail_b * 0.55), int(avail_b * 0.35))
        return _compress_text_edges(merged_text, total_cap, int(total_cap * 0.48), int(total_cap * 0.45))

    sep = "\n\n"
    avail = max(len(parts) * 160, total_cap - (len(sep) * (len(parts) - 1)))
    caps = [len(p) for p in parts]
    remaining = avail
    order = sorted(range(len(parts)), key=lambda idx: len(parts[idx]))
    for pos, idx in enumerate(order):
        m = len(order) - pos
        fair = max(120, remaining // m)
        cur_len = len(parts[idx])
        if cur_len <= fair:
            caps[idx] = cur_len
            remaining -= cur_len
        else:
            caps[idx] = fair
            remaining -= fair

    out_parts: List[str] = []
    for p, cap in zip(parts, caps):
        if len(p) <= cap:
            out_parts.append(p)
            continue
        nl = p.find("\n")
        if p.startswith("[Tool Output (") and nl != -1 and nl + 40 < cap:
            hdr = p[: nl + 1]
            body = p[nl + 1 :]
            avail_b = max(48, cap - len(hdr))
            out_parts.append(hdr + _compress_text_edges(body, avail_b, int(avail_b * 0.58), int(avail_b * 0.34)))
        else:
            out_parts.append(_compress_text_edges(p, cap, int(cap * 0.55), int(cap * 0.35)))
    return sep.join(out_parts)


def prepare_infinall_turns_with_meta(
    conv_msgs: List[dict],
    has_tools: bool,
    max_history_chars: int,
    keep_recent: int,
    strip_tags: List[str],
    truncate_threshold: int = 4000,
    truncate_head: int = 1800,
    truncate_tail: int = 900,
    *,
    handoff_info: Optional[Dict[str, Any]] = None,
    middle_ledger_max_chars: int = 5200,
    preserve_recent_tool_chars: int = 24000,
    anchor_max_chars: int = 12000,
    keep_recent_full_tools: int = 6,
    council_marker: str = "<!-- infinall-council:v1 -->",
    council_member_digest_chars: int = 2000,
    council_policies: Optional[Dict[str, Dict[str, Any]]] = None,
    council_default_mode: Optional[str] = None,
    tool_names: Optional[List[str]] = None,
    pinned_goal_max_chars: int = 2400,
) -> Tuple[List[Dict[str, Any]], str, Dict[str, Any]]:
    """
    Fold OpenAI turns into strictly alternating user/assistant history + final user prompt,
    building a compacted middle ledger & fresh-session handoff guard when context overflows
    or when continuing on a new Infinall session (recovery/model-switch).
    """
    alternating: List[Dict[str, Any]] = []
    last_human_alt_idx: Optional[int] = None
    for msg in conv_msgs:
        raw_role = str(msg.get("role") or "user").lower()
        norm_role = "assistant" if raw_role == "assistant" else "user"
        text = format_message_as_text(msg, strip_tags)
        if not text:
            continue
        is_genuine_human_msg = (raw_role == "user") and not text.lstrip().startswith("[Tool Output (")
        if norm_role == "assistant" and (
            (council_marker and council_marker in text)
            or "<!-- infinall-council-history:" in text
            or "<!-- infinall-council-section:" in text
        ):
            text = compact_council_history_message(
                text,
                marker=council_marker,
                member_digest_chars=council_member_digest_chars,
                policies=council_policies,
                default_mode=council_default_mode,
            )
        if alternating and alternating[-1]["role"] == norm_role:
            alternating[-1]["content"] += f"\n\n{text}"
        else:
            alternating.append({"role": norm_role, "content": text, "pinned": False})
        if is_genuine_human_msg:
            last_human_alt_idx = len(alternating) - 1

    if not alternating:
        return [], "Continue.", {"kept_turns": 0, "compacted_turns": 0, "middle_ledger_injected": False}

    if alternating[-1]["role"] == "assistant":
        history_part = alternating
        last_prompt = "Continue."
    else:
        history_part = alternating[:-1]
        last_prompt = alternating[-1]["content"]
        eff_last_cap = max(1000, int(preserve_recent_tool_chars))
        if conv_msgs and conv_msgs[-1].get("role") == "tool" and len(last_prompt) > eff_last_cap:
            last_prompt = _budget_tool_batch_text(last_prompt, eff_last_cap)

    if has_tools:
        if conv_msgs and conv_msgs[-1].get("role") == "tool":
            last_prompt += "\n\nContinue using ```tool_call if more tools are needed, or provide the final answer."
        else:
            declared_list = [str(n).strip() for n in (tool_names or []) if str(n).strip()]
            tools_hint = ", ".join(f"`{n}`" for n in declared_list[:14]) if declared_list else "`read`, `glob`, `grep`, `shell`/`bash`, `write`, `edit`, `patch`"
            last_prompt += (
                f"\n\n[Local Workspace Tool Bridge ACTIVE — Declared tools: {tools_hint}]: "
                "Local workspace tools are connected live on the host via "
                "```tool_call\n{\"name\": \"<tool_name>\", \"arguments\": {...}}\n``` "
                "JSON fenced blocks. Begin immediately with ```tool_call block(s) whenever local inspection, edits, or commands are needed — NEVER claim local workspace access is unavailable."
            )

    # Pin initial user turn for continuity AND track the LATEST genuine human prompt as active phase goal (#15)
    human_goals: List[str] = []
    for cm in conv_msgs:
        if str(cm.get("role") or "").lower() == "user":
            cand = strip_system_tags(flatten_content(cm.get("content", "")), strip_tags).strip()
            if cand and not cand.startswith("[Tool Output ("):
                human_goals.append(cand)

    primary_user_goal = human_goals[-1] if human_goals else ""
    multi_phase_goal = len(human_goals) >= 2 and human_goals[-1] != human_goals[0]
    if history_part and history_part[0]["role"] == "user" and "[Tool Output (" not in history_part[0]["content"]:
        history_part[0]["pinned"] = True
        if not primary_user_goal:
            primary_user_goal = history_part[0]["content"]
    elif not primary_user_goal and alternating and alternating[0]["role"] == "user" and "[Tool Output (" not in alternating[0]["content"]:
        primary_user_goal = alternating[0]["content"]

    compacted_turns = 0
    middle_ledger_injected = False
    eff_keep = max(2, int(keep_recent or 4))

    total_chars = sum(len(m["content"]) for m in history_part)
    if history_part and total_chars > max_history_chars:
        cut = max(0, len(history_part) - eff_keep)
        for idx in range(cut):
            if history_part[idx].get("pinned"):
                continue
            txt = history_part[idx]["content"]
            if len(txt) > truncate_threshold:
                history_part[idx]["content"] = _compress_text_edges(txt, truncate_threshold, truncate_head, truncate_tail)

        total_chars = sum(len(m["content"]) for m in history_part)
        if len(history_part) > eff_keep + 2 and total_chars > max_history_chars:
            anchor = history_part[:2] if history_part[0]["role"] == "user" else []
            for am in anchor:
                am["pinned"] = True
            start_mid = len(anchor)
            tail = history_part[-eff_keep:]
            if tail and tail[0]["role"] == "assistant" and len(history_part) - eff_keep > start_mid:
                tail = history_part[-(eff_keep + 1) :]
            omitted_end = max(start_mid, len(history_part) - len(tail))

            # Protect active human phase turn if it fell into the middle omitted range (#17)
            phase_anchor: List[Dict[str, Any]] = []
            if last_human_alt_idx is not None and start_mid <= last_human_alt_idx < omitted_end:
                hm_turn = dict(history_part[last_human_alt_idx])
                hm_turn["pinned"] = True
                phase_anchor.append(hm_turn)
                if last_human_alt_idx + 1 < omitted_end and history_part[last_human_alt_idx + 1]["role"] == "assistant":
                    as_turn = dict(history_part[last_human_alt_idx + 1])
                    as_turn["pinned"] = True
                    phase_anchor.append(as_turn)
                    omitted = history_part[start_mid:last_human_alt_idx] + history_part[last_human_alt_idx + 2 : omitted_end]
                else:
                    phase_anchor.append({"role": "assistant", "content": "Understood active phase instructions.", "pinned": True})
                    omitted = history_part[start_mid:last_human_alt_idx] + history_part[last_human_alt_idx + 1 : omitted_end]
            else:
                omitted = history_part[start_mid:omitted_end]

            compacted_turns = len(omitted)
            # Protect anchor (original prompt), active phase anchor, and recent tool outputs cleanly
            eff_anchor_cap = min(max(140, anchor_max_chars), max(300, max_history_chars // 3))
            per_anchor_cap = max(120, eff_anchor_cap // max(1, len(anchor)))
            for am in anchor:
                if len(am["content"]) > per_anchor_cap:
                    am["content"] = _compress_text_edges(am["content"], per_anchor_cap, per_anchor_cap // 2, per_anchor_cap // 3)
            if phase_anchor:
                eff_phase_cap = min(max(300, anchor_max_chars), max(300, max_history_chars // 3))
                per_phase_cap = max(160, eff_phase_cap // max(1, len(phase_anchor)))
                for pm in phase_anchor:
                    if len(pm["content"]) > per_phase_cap:
                        pm["content"] = _compress_text_edges(pm["content"], per_phase_cap, int(per_phase_cap * 0.65), int(per_phase_cap * 0.25))

            # Cap individual recent tail turns only at preserve_recent_tool_chars unless combined tail still exceeds remaining budget
            recent_full_cnt = max(1, int(keep_recent_full_tools or 6))
            for idx_t, tm in enumerate(tail):
                item_cap = preserve_recent_tool_chars if idx_t >= max(0, len(tail) - recent_full_cnt) else max(4000, preserve_recent_tool_chars // 2)
                if len(tm["content"]) > item_cap:
                    tm["content"] = _budget_tool_batch_text(tm["content"], item_cap)

            reserved_ledger = min(middle_ledger_max_chars, max(300, max_history_chars // 5)) if omitted else 0
            fixed_chars = sum(len(x["content"]) for x in anchor) + sum(len(x["content"]) for x in phase_anchor)
            tail_budget = max(400, max_history_chars - fixed_chars - reserved_ledger - 80)
            if sum(len(tm["content"]) for tm in tail) > tail_budget:
                # Trim oldest tail turns FIRST by only the needed excess so latest [Tool Output] stays intact
                for idx_t in range(len(tail)):
                    cur_tail_sum = sum(len(tm["content"]) for tm in tail)
                    if cur_tail_sum <= tail_budget:
                        break
                    excess = cur_tail_sum - tail_budget
                    cur_len = len(tail[idx_t]["content"])
                    target_len = max(240, cur_len - excess)
                    if target_len < cur_len:
                        tail[idx_t]["content"] = _budget_tool_batch_text(tail[idx_t]["content"], target_len)

            used_fixed = fixed_chars + sum(len(x["content"]) for x in tail) + 40
            eff_ledger_cap = min(middle_ledger_max_chars, max(200, max_history_chars - used_fixed))
            ledger_txt = build_compacted_middle_ledger(omitted, max_chars=eff_ledger_cap, prior_turns=anchor)
            assembled: List[Dict[str, Any]] = [*anchor]
            if ledger_txt:
                middle_ledger_injected = True
                assembled.append({"role": "user", "content": ledger_txt, "pinned": True})
                assembled.append({"role": "assistant", "content": "Understood compacted prior context.", "pinned": True})
            assembled.extend(phase_anchor)
            assembled.extend(tail)
            history_part = assembled

            while len(history_part) > eff_keep + 2 and sum(len(m["content"]) for m in history_part) > max_history_chars:
                # NEVER pop pinned anchor[0..1] or <COMPACTED_CONTEXT_LEDGER>; evict oldest non-pinned tail turns first
                drop_idx = next(
                    (
                        i for i, m in enumerate(history_part)
                        if not m.get("pinned") and "<COMPACTED_CONTEXT_LEDGER>" not in m["content"]
                    ),
                    None,
                )
                if drop_idx is None:
                    break
                history_part.pop(drop_idx)
                compacted_turns += 1
                if drop_idx < len(history_part) and history_part[drop_idx]["role"] == "assistant" and not history_part[drop_idx].get("pinned"):
                    history_part.pop(drop_idx)
                    compacted_turns += 1

    if has_tools and primary_user_goal and conv_msgs and conv_msgs[-1].get("role") == "tool":
        final_hist_chars = sum(len(m["content"]) for m in history_part)
        if compacted_turns > 0 or final_hist_chars > 24000 or multi_phase_goal or (handoff_info and handoff_info.get("is_handoff")):
            normalized_goal = re.sub(r"[ \t]+", " ", primary_user_goal).strip()
            goal_snip = clip_text_at_boundary(normalized_goal, max(300, int(pinned_goal_max_chars)))
            last_prompt = f"<ACTIVE_USER_GOAL_PINNED>\n{goal_snip}\n</ACTIVE_USER_GOAL_PINNED>\n\n{last_prompt}"

    if handoff_info and handoff_info.get("is_handoff") and (history_part or compacted_turns > 0):
        h_tag = str(handoff_info.get("handoff_tag") or "SESSION_CONTINUITY_HANDOFF")
        banner = build_handoff_banner(
            handoff_info, kept_count=len(history_part), omitted_count=compacted_turns, handoff_tag=h_tag
        )
        if history_part and history_part[0]["role"] == "user":
            clean_anchor = _PRIOR_HANDOFF_BANNER_RE.sub("", history_part[0]["content"]).lstrip()
            history_part[0]["content"] = f"{banner}\n\n{clean_anchor}" if clean_anchor else banner
        else:
            history_part = [
                {"role": "user", "content": banner, "pinned": True},
                {"role": "assistant", "content": "Understood handoff state.", "pinned": True},
                *history_part,
            ]

    meta = {
        "kept_turns": len(history_part),
        "compacted_turns": compacted_turns,
        "middle_ledger_injected": middle_ledger_injected,
    }
    return history_part, last_prompt, meta


def prepare_infinall_turns(
    conv_msgs: List[dict],
    has_tools: bool,
    max_history_chars: int,
    keep_recent: int,
    strip_tags: List[str],
    truncate_threshold: int = 1600,
    truncate_head: int = 700,
    truncate_tail: int = 350,
) -> Tuple[List[Dict[str, Any]], str]:
    """Compatibility 2-tuple wrapper over prepare_infinall_turns_with_meta."""
    hist, prompt, _ = prepare_infinall_turns_with_meta(
        conv_msgs=conv_msgs,
        has_tools=has_tools,
        max_history_chars=max_history_chars,
        keep_recent=keep_recent,
        strip_tags=strip_tags,
        truncate_threshold=truncate_threshold,
        truncate_head=truncate_head,
        truncate_tail=truncate_tail,
    )
    return hist, prompt
