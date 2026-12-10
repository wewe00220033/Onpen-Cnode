"""Emulated tool_call parser, Arena JSON/path sanitizer, and chunk-safe StreamSanitizer."""

from __future__ import annotations

import ast
import json
import re
import uuid
from typing import Any, Dict, List, Optional, Tuple

TOOL_LANGS = {"tool_call", "tool", "json_tool", "function_call"}

TOOL_NAME_ALIASES: Dict[str, Tuple[str, ...]] = {
    "bash": ("shell", "bash"),
    "terminal": ("shell", "bash"),
    "run_command": ("shell", "bash"),
    "shell_command": ("shell", "bash"),
    "powershell": ("shell", "bash"),
    "cmd": ("shell", "bash"),
    "exec": ("shell", "bash"),
    "read_file": ("read", "view_file"),
    "view_file": ("read",),
    "open_file": ("read",),
    "cat": ("read",),
    "write_file": ("write", "create_file"),
    "create_file": ("write",),
    "save_file": ("write",),
    "edit_file": ("edit", "str_replace", "replace_file_content"),
    "str_replace": ("edit",),
    "patch": ("patch", "edit"),
    "apply_patch": ("patch", "edit"),
    "find_files": ("glob", "list_dir"),
    "list_files": ("glob",),
    "list_dir": ("glob",),
    "list": ("glob",),
    "ls": ("glob",),
    "search_content": ("grep", "grep_search"),
    "grep_search": ("grep",),
    "ask_user": ("question",),
    "ask_question": ("question",),
    "request_user_input": ("question",),
    "task": ("subagent",),
    "spawn": ("subagent",),
    "delegate": ("subagent",),
    "load_skill": ("skill",),
    "fetch_url": ("webfetch",),
    "web_fetch": ("webfetch",),
    "web_search": ("websearch",),
    "search_web": ("websearch",),
}

ARG_ALIAS_GROUPS: Tuple[Tuple[str, ...], ...] = (
    ("workdir", "cwd", "dir", "directory", "working_directory"),
    ("path", "filePath", "file_path", "filepath", "file", "target_file", "filename"),
    ("command", "cmd", "script", "shell_command", "powershell"),
    ("code", "source"),
    ("patchText", "patch", "diff"),
    ("id", "skill_id", "skill", "name"),
    ("content", "text", "contents", "body", "data"),
    ("oldString", "old_string", "old_text", "oldText"),
    ("newString", "new_string", "new_text", "newText"),
    ("replaceAll", "replace_all", "replaceall"),
    ("pattern", "glob", "query", "regex", "term"),
    ("offset", "start_line", "startLine", "line_start"),
    ("limit", "max_lines", "num_lines", "lines", "max_results"),
    ("url", "uri", "link", "href"),
)


def repair_json_text(raw: str) -> str:
    """Escape raw newlines/invalid escapes inside JSON strings and strip trailing commas."""
    out: List[str] = []
    in_str = False
    escaped = False
    n = len(raw)
    for idx, ch in enumerate(raw):
        if in_str:
            if escaped:
                if ch not in ('"', "\\", "/", "b", "f", "n", "r", "t", "u"):
                    out.append("\\")
                elif ch == "u":
                    tail = raw[idx + 1 : idx + 5]
                    if len(tail) < 4 or not all(c in "0123456789abcdefABCDEF" for c in tail):
                        out.append("\\")
                out.append(ch)
                escaped = False
            elif ch == "\\":
                out.append(ch)
                escaped = True
            elif ch == '"':
                out.append(ch)
                in_str = False
            elif ch == "\n":
                out.append("\\n")
            elif ch == "\r":
                out.append("\\r")
            elif ch == "\t":
                out.append("\\t")
            else:
                out.append(ch)
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
        elif ch == ",":
            k = idx + 1
            while k < n and raw[k] in " \t\r\n":
                k += 1
            if k < n and raw[k] in ("}", "]"):
                continue
            out.append(ch)
        else:
            out.append(ch)
    return "".join(out)


def _repair_smart_unescaped_quotes(raw: str) -> str:
    """Escape accidental unescaped or double-backslashed quotes inside JSON string values when strict parse fails."""
    out: List[str] = []
    in_str = False
    n = len(raw)
    i = 0
    while i < n:
        ch = raw[i]
        if in_str:
            if ch == "\\":
                if i + 1 < n and raw[i + 1] == "\\":
                    # Preserve double backslash unless directly preceding a quote that does NOT close the JSON field
                    if i + 2 < n and raw[i + 2] == '"':
                        tail = raw[i + 3 :].lstrip(" \t\r\n")
                        if not re.match(r'^(?:[:,\]\}]|$)', tail):
                            out.append('\\\\\\"')
                            i += 3
                            continue
                    out.append("\\\\")
                    i += 2
                    continue
                if i + 1 < n:
                    out.append(raw[i : i + 2])
                    i += 2
                    continue
                out.append("\\\\")
                i += 1
                continue
            if ch == '"':
                tail = raw[i + 1 :].lstrip(" \t\r\n")
                looks_like_closer = False
                if not tail or tail[0] in (":", "}", "]"):
                    looks_like_closer = True
                elif tail[0] == ",":
                    after_comma = tail[1:].lstrip(" \t\r\n")
                    if re.match(r'^(?:"[A-Za-z0-9_]+"\s*:|-?\d|true\b|false\b|null\b|\{|\[|\})', after_comma):
                        looks_like_closer = True
                if looks_like_closer:
                    out.append('"')
                    in_str = False
                else:
                    out.append('\\"')
                i += 1
                continue
            out.append(ch)
            i += 1
            continue
        if ch == '"':
            in_str = True
        out.append(ch)
        i += 1
    return "".join(out)


def _try_ast_literal_dict(raw: str) -> Any:
    """Safely parse Python single-quoted dict payloads containing JSON true/false/null keywords."""
    norm = re.sub(r'(?<!["\'])\btrue\b', "True", raw)
    norm = re.sub(r'(?<!["\'])\bfalse\b', "False", norm)
    norm = re.sub(r'(?<!["\'])\bnull\b', "None", norm)
    return ast.literal_eval(norm.strip())


def loads_relaxed_json(raw: str) -> Any:
    try:
        return json.loads(raw)
    except Exception:
        pass
    try:
        return json.loads(repair_json_text(raw))
    except Exception:
        pass
    try:
        return json.loads(repair_json_text(_repair_smart_unescaped_quotes(raw)))
    except Exception:
        pass
    return _try_ast_literal_dict(raw)


def _extract_balanced_json_obj_or_arr(text: str, start_idx: int) -> Optional[Tuple[str, int]]:
    while start_idx < len(text) and text[start_idx] not in ("{", "["):
        if text[start_idx].isspace():
            start_idx += 1
        else:
            return None
    if start_idx >= len(text):
        return None
    stack = [text[start_idx]]
    in_str = False
    esc = False
    for i in range(start_idx + 1, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in ("{", "["):
            stack.append(ch)
        elif ch in ("}", "]"):
            top = stack[-1]
            if (top == "{" and ch == "}") or (top == "[" and ch == "]"):
                stack.pop()
                if not stack:
                    return text[start_idx : i + 1], i + 1
            else:
                return None
    return None


def _parse_fence_opener(line_no_nl: str) -> Optional[Tuple[str, int, str, str]]:
    m = re.match(r"^[ \t]{0,3}(`{3,}|~{3,})[ \t]*([^\r\n]*)$", line_no_nl)
    if not m:
        return None
    fence, rest = m.group(1), m.group(2).strip()
    parts = rest.split(None, 1)
    lang = parts[0].lower() if parts else ""
    same_line = parts[1].strip() if len(parts) > 1 else ""
    return fence[0], len(fence), lang, same_line


def _is_plausible_tool_same_line(same_line: str, is_inline: bool) -> bool:
    """Reject inline prose mentions like 'use ```tool_call``` here' unless JSON actually starts on the same line."""
    s = (same_line or "").lstrip()
    if not s:
        return True
    if s[0] in ("{", "["):
        return True
    if is_inline:
        return False
    return ("```" not in s) and ("~~~" not in s)


def _find_fence_opener(line_no_nl: str) -> Optional[Tuple[str, str, int, str, str]]:
    """Detect both start-of-line fence openers and inline prose...```tool_call openers."""
    direct = _parse_fence_opener(line_no_nl)
    if direct is not None:
        fch, flen, lang, same_line = direct
        if flen < 4 and lang in TOOL_LANGS and not _is_plausible_tool_same_line(same_line, is_inline=False):
            return None
        return ("", *direct)
    m_in = re.match(
        r"^(?P<prefix>.+?)(?<!`)(?<!~)(?P<fence>`{3}|~{3})[ \t]*(?P<lang>tool_call|tool|json_tool|function_call)(?:[ \t]+(?P<rest>[^\r\n]*))?$",
        line_no_nl,
        re.I,
    )
    if not m_in:
        return None
    prefix = m_in.group("prefix")
    if prefix.count("`") % 2 == 1:
        return None
    fence = m_in.group("fence")
    lang = m_in.group("lang").lower()
    rest = (m_in.group("rest") or "").strip()
    if not _is_plausible_tool_same_line(rest, is_inline=True):
        return None
    return prefix, fence[0], len(fence), lang, rest


def detect_unparsed_tool_blocks(
    full_text: str,
    tool_calls: List[dict],
    declared_tools: Optional[list],
) -> bool:
    """Return True only when declared_tools active, tool_calls empty, and a fence/tag actually holds JSON payload."""
    if not declared_tools or tool_calls or not full_text:
        return False
    return bool(
        re.search(
            r"(?:(?:`{3}|~{3})[ \t]*(?:tool_call|tool|json_tool|function_call)\b[\s\S]{0,80}?[\{\[]|<(?:tool_call|function_call)\b[^>]*>[\s\S]{0,80}?[\{\[])",
            full_text,
            re.I,
        )
    )


def _is_fence_closer(line_no_nl: str, fch: str, flen: int, *, allow_inline_tail: bool = False) -> bool:
    pat = r"^[ \t]{0,3}" + re.escape(fch) + r"{" + str(flen) + r",}[ \t]*$"
    if re.match(pat, line_no_nl):
        return True
    if allow_inline_tail and line_no_nl.rstrip().endswith(fch * flen):
        return True
    return False


def _has_valid_json_obj(raw_text: str) -> bool:
    """Return True only when raw_text contains a complete balanced JSON object or array."""
    s = (raw_text or "").strip()
    start = -1
    for i, ch in enumerate(s):
        if ch in ("{", "["):
            start = i
            break
    if start == -1:
        return False
    return _extract_balanced_json_obj_or_arr(s, start) is not None


_XML_TOOL_RE = re.compile(r"<(?:tool_call|function_call)\b[^>]*>([\s\S]*?)</(?:tool_call|function_call)>", re.I)


def handle_truncated_tool_calls(
    full_text: str,
    clean_text: str,
    tool_calls: List[dict],
    declared_tools: Optional[list],
) -> Tuple[str, int]:
    """Detect unclosed/half-JSON tool_call fences and prevent raw broken JSON leakage or silent drops."""
    if not declared_tools or not full_text:
        return clean_text, 0
    trunc_cnt = 0
    in_fence = False
    f_spec = ("`", 3)
    f_lang = ""
    had_inline_pfx = False
    buf_lines: List[str] = []
    for ln in full_text.splitlines(keepends=True):
        no_nl = ln.rstrip("\r\n")
        if in_fence:
            body_so_far = "".join(buf_lines)
            can_inline = f_lang in TOOL_LANGS and _has_valid_json_obj(body_so_far)
            if _is_fence_closer(no_nl, *f_spec, allow_inline_tail=can_inline):
                if f_lang in TOOL_LANGS and not can_inline and not _has_valid_json_obj(body_so_far):
                    trunc_cnt += 1
                in_fence = False
                f_lang = ""
                had_inline_pfx = False
                buf_lines = []
            else:
                buf_lines.append(ln)
            continue
        opened = _find_fence_opener(no_nl)
        if opened:
            _pfx, f_ch, f_len, f_lang, same = opened
            if f_len < 4:
                f_spec = (f_ch, f_len)
                in_fence = True
                had_inline_pfx = bool(_pfx)
                buf_lines = [same + "\n"] if same else []
    body_tail = "".join(buf_lines).strip()
    is_real_unclosed_tool = bool("{" in body_tail or "[" in body_tail or (not body_tail and not had_inline_pfx))
    if in_fence and f_lang in TOOL_LANGS and is_real_unclosed_tool:
        trunc_cnt += 1
        idx = clean_text.rfind(f_spec[0] * f_spec[1])
        if idx != -1:
            clean_text = clean_text[:idx].rstrip()
    if trunc_cnt > 0 and not tool_calls and not clean_text.strip():
        clean_text = "⚠️ [Bridge Notice: Upstream truncated a tool_call block before completing JSON. Re-sending compactly.]"
    return clean_text, trunc_cnt


def _normalize_question_args(t_args: dict) -> dict:
    if not isinstance(t_args, dict):
        return t_args
    raw_qs = t_args.get("questions")
    if not isinstance(raw_qs, list):
        return t_args
    fixed = []
    for q in raw_qs:
        if not isinstance(q, dict):
            continue
        q_text = str(q.get("question") or q.get("title") or "").strip()
        header = str(q.get("header") or q_text[:12] or "Question").strip()
        if len(header) > 12:
            header = header[:12].strip()
        opts = []
        for o in (q.get("options") or []):
            if isinstance(o, str):
                opts.append({"label": o, "description": o})
            elif isinstance(o, dict):
                lbl = str(o.get("label") or o.get("value") or "Option").strip()
                desc = str(o.get("description") or lbl).strip()
                opts.append({"label": lbl, "description": desc})
        fixed.append({
            "question": q_text,
            "header": header,
            "options": opts,
            "multiple": bool(q.get("multiple", q.get("multiSelect", False))),
        })
    return {"questions": fixed} if fixed else t_args


def strip_accidental_path_params(args_obj: dict) -> None:
    """Strip trailing ', offset=N, limit=M' accidentally appended to file paths."""
    for pkey in ("path", "filePath", "file_path", "filepath", "file", "target_file", "filename"):
        val = args_obj.get(pkey)
        if not isinstance(val, str):
            continue
        m = re.match(r"^(?P<clean>.+?)(?P<tail>(?:,\s*(?:offset|limit)\s*=\s*\d+)+)\s*$", val.strip(), re.I)
        if not m:
            continue
        args_obj[pkey] = m.group("clean").strip()
        for k, v in re.findall(r"(offset|limit)\s*=\s*(\d+)", m.group("tail"), re.I):
            k_low = k.lower()
            if k_low not in args_obj:
                args_obj[k_low] = int(v)


def _sanitize_tool_item(
    item: dict,
    canonical_map: Dict[str, str],
    schemas: Dict[str, Dict[str, Any]],
) -> Optional[Tuple[str, dict]]:
    raw_name = str(item.get("name") or "").strip()
    if not raw_name:
        return None
    low = raw_name.lower()
    fn_name = canonical_map.get(low)
    if not fn_name:
        for cand in TOOL_NAME_ALIASES.get(low, ()):
            if cand.lower() in canonical_map:
                fn_name = canonical_map[cand.lower()]
                break
    if not fn_name:
        return None

    t_args = item.get("arguments")
    if t_args is None:
        t_args = {k: v for k, v in item.items() if k not in ("name", "type", "id", "arguments")}
    elif isinstance(t_args, str):
        try:
            t_args = loads_relaxed_json(t_args)
        except Exception:
            t_args = {}
    if not isinstance(t_args, dict):
        return None

    args_obj = dict(t_args)
    strip_accidental_path_params(args_obj)

    props = (schemas.get(fn_name) or {}).get("properties") or {}
    if isinstance(props, dict) and props:
        for aliases in ARG_ALIAS_GROUPS:
            target_k = next((k for k in aliases if k in props), None)
            if target_k and target_k not in args_obj:
                for src_k in aliases:
                    if src_k != target_k and src_k in args_obj and src_k not in props:
                        args_obj[target_k] = args_obj.pop(src_k)
                        break
        for k, pschema in props.items():
            if k not in args_obj or not isinstance(pschema, dict):
                continue
            val = args_obj[k]
            ptype = pschema.get("type")
            if ptype == "boolean" and isinstance(val, str):
                if val.strip().lower() in ("true", "1", "yes"):
                    args_obj[k] = True
                elif val.strip().lower() in ("false", "0", "no"):
                    args_obj[k] = False
            elif ptype == "integer" and isinstance(val, str) and re.fullmatch(r"-?\d+", val.strip()):
                args_obj[k] = int(val.strip())

    if fn_name == "question":
        args_obj = _normalize_question_args(args_obj)
    return fn_name, args_obj


def _build_tool_lookup(declared_tools: Optional[list]) -> Tuple[Dict[str, str], Dict[str, Dict[str, Any]]]:
    canonical_map: Dict[str, str] = {}
    schemas: Dict[str, Dict[str, Any]] = {}
    if not declared_tools:
        return canonical_map, schemas
    for t in declared_tools:
        if not isinstance(t, dict):
            continue
        fn = t.get("function") if t.get("type") == "function" else t
        if isinstance(fn, dict) and fn.get("name"):
            nm = str(fn["name"]).strip()
            canonical_map[nm.lower()] = nm
            if isinstance(fn.get("parameters"), dict):
                schemas[nm] = fn["parameters"]
    return canonical_map, schemas


def _strip_trailing_extra_closers(raw_slice: str) -> Optional[str]:
    """
    Remove ONLY excess trailing closing braces/brackets (e.g. `}}}` at end of valid JSON).
    NEVER closes missing opening brackets (truncated JSON returns None).
    """
    s = (raw_slice or "").strip()
    if not s or s[0] not in ("{", "["):
        return None
    stack: List[str] = []
    in_str = False
    esc = False
    for i, ch in enumerate(s):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in ("{", "["):
            stack.append(ch)
        elif ch in ("}", "]"):
            if not stack:
                return None
            top = stack[-1]
            if (top == "{" and ch == "}") or (top == "[" and ch == "]"):
                stack.pop()
                if not stack:
                    rest = s[i + 1 :].strip()
                    if not rest or all(c in "}] \t\r\n" for c in rest):
                        return s[: i + 1]
                    return None
            else:
                return None
    return None


def _validate_repaired_tool_item(
    item: Dict[str, Any],
    canonical_map: Dict[str, str],
    schemas: Dict[str, Dict[str, Any]],
) -> Optional[Tuple[str, dict]]:
    raw_args = item.get("arguments")
    if raw_args is not None and not isinstance(raw_args, (dict, str)):
        return None
    res = _sanitize_tool_item(item, canonical_map, schemas)
    if not res:
        return None
    fn_name, args_obj = res
    if not isinstance(args_obj, dict):
        return None
    req_fields = (schemas.get(fn_name) or {}).get("required") or []
    if isinstance(req_fields, list):
        for rk in req_fields:
            if isinstance(rk, str) and rk not in args_obj:
                return None
    return fn_name, args_obj


def _parse_local_candidate_json(
    raw_slice: str,
    canonical_map: Dict[str, str],
    schemas: Dict[str, Dict[str, Any]],
) -> List[Tuple[str, dict]]:
    attempts: List[str] = []
    trimmed = _strip_trailing_extra_closers(raw_slice)
    if trimmed:
        attempts.append(trimmed)
    repaired_ws = repair_json_text(raw_slice)
    trimmed_ws = _strip_trailing_extra_closers(repaired_ws)
    if trimmed_ws and trimmed_ws not in attempts:
        attempts.append(trimmed_ws)
    repaired_q = repair_json_text(_repair_smart_unescaped_quotes(raw_slice))
    trimmed_q = _strip_trailing_extra_closers(repaired_q)
    if trimmed_q and trimmed_q not in attempts:
        attempts.append(trimmed_q)

    for cand in attempts:
        try:
            parsed = loads_relaxed_json(cand)
        except Exception:
            continue
        items = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) else [])
        valid: List[Tuple[str, dict]] = []
        for it in items:
            if isinstance(it, dict):
                res = _validate_repaired_tool_item(it, canonical_map, schemas)
                if not res:
                    valid = []
                    break
                valid.append(res)
        if valid:
            return valid
    return []


def repair_tool_json_locally(full_text: str, declared_tools: Optional[list] = None) -> Tuple[str, List[dict]]:
    """
    Deterministic local repair pass for closed ```tool_call or <tool_call> blocks that failed strict extraction
    due to trailing extra braces/brackets, trailing commas, or unescaped string control chars.
    Never invents parameters or closes truncated JSON.
    """
    if not declared_tools or not full_text:
        return (full_text or "").strip(), []

    canonical_map, schemas = _build_tool_lookup(declared_tools)
    if not canonical_map:
        return full_text.strip(), []

    tool_calls: List[dict] = []
    first_tool_pos = -1
    outer_fence: Optional[Tuple[str, int]] = None
    pos = 0
    n = len(full_text)

    while pos < n:
        nl = full_text.find("\n", pos)
        line_end = nl + 1 if nl != -1 else n
        no_nl = full_text[pos:line_end].rstrip("\r\n")

        if outer_fence is not None:
            if _is_fence_closer(no_nl, *outer_fence):
                outer_fence = None
            pos = line_end
            continue

        opened = _find_fence_opener(no_nl)
        if not opened:
            pos = line_end
            continue

        prefix_txt, fch, flen, lang, same_line_rest = opened
        if flen >= 4 or lang not in TOOL_LANGS:
            if not prefix_txt:
                outer_fence = (fch, flen)
            pos = line_end
            continue

        fence_start = pos + len(prefix_txt)
        scan_from = (fence_start + no_nl[len(prefix_txt):].find(same_line_rest)) if same_line_rest else line_end
        m_fence_close = re.search(
            r"(?:^|\n)[ \t]{0,3}(" + re.escape(fch) + r"{" + str(flen) + r",})(?=[ \t]*(?:\r?\n|$))",
            full_text[scan_from:],
        )
        if not m_fence_close:
            # Unclosed fence indicates truncated stream -> do NOT locally repair
            break
        raw_slice = full_text[scan_from : scan_from + m_fence_close.start()].strip()
        repaired_list = _parse_local_candidate_json(raw_slice, canonical_map, schemas)
        if repaired_list:
            if first_tool_pos == -1:
                first_tool_pos = fence_start
            for fn_name, args_obj in repaired_list:
                tool_calls.append({
                    "id": f"call_{uuid.uuid4().hex[:12]}",
                    "type": "function",
                    "function": {"name": fn_name, "arguments": json.dumps(args_obj, ensure_ascii=False)},
                })
            pos = scan_from + m_fence_close.end()
            continue

        outer_fence = (fch, flen)
        pos = line_end

    clean = full_text[:first_tool_pos].strip() if first_tool_pos != -1 else full_text.strip()
    if not tool_calls and _XML_TOOL_RE.search(clean):
        def _extract_xml_repaired(m: re.Match[str]) -> str:
            inner = m.group(1).strip()
            repaired_xml = _parse_local_candidate_json(inner, canonical_map, schemas)
            if not repaired_xml:
                return m.group(0)
            for fn_name, args_obj in repaired_xml:
                tool_calls.append({
                    "id": f"call_{uuid.uuid4().hex[:12]}",
                    "type": "function",
                    "function": {"name": fn_name, "arguments": json.dumps(args_obj, ensure_ascii=False)},
                })
            return ""
        clean = _XML_TOOL_RE.sub(_extract_xml_repaired, clean).strip()
    return clean, tool_calls


def parse_emulated_tools(full_text: str, declared_tools: Optional[list] = None) -> Tuple[str, List[dict]]:
    if not declared_tools:
        return full_text.strip(), []

    canonical_map, schemas = _build_tool_lookup(declared_tools)

    tool_calls: List[dict] = []
    first_tool_pos = -1
    outer_fence: Optional[Tuple[str, int]] = None
    pos = 0
    n = len(full_text)

    while pos < n:
        nl = full_text.find("\n", pos)
        line_end = nl + 1 if nl != -1 else n
        no_nl = full_text[pos:line_end].rstrip("\r\n")

        if outer_fence is not None:
            if _is_fence_closer(no_nl, *outer_fence):
                outer_fence = None
            pos = line_end
            continue

        opened = _find_fence_opener(no_nl)
        if not opened:
            pos = line_end
            continue

        prefix_txt, fch, flen, lang, same_line_rest = opened
        # An outer 4+ backtick/tilde fence protects inner code examples (including ```tool_call)
        if flen >= 4 or lang not in TOOL_LANGS:
            if not prefix_txt:
                outer_fence = (fch, flen)
            pos = line_end
            continue

        fence_start = pos + len(prefix_txt)
        scan_from = (fence_start + no_nl[len(prefix_txt):].find(same_line_rest)) if same_line_rest else line_end
        extracted = _extract_balanced_json_obj_or_arr(full_text, scan_from)
        fallback_close = None
        if not extracted:
            m_fence_close = re.search(
                r"(?:^|\n)[ \t]{0,3}(" + re.escape(fch) + r"{" + str(flen) + r",})(?=[ \t]*(?:\r?\n|$))",
                full_text[scan_from:],
            )
            if m_fence_close:
                raw_slice = full_text[scan_from : scan_from + m_fence_close.start()].strip()
                if raw_slice.startswith(("{", "[")):
                    extracted = (raw_slice, scan_from + m_fence_close.end())
                    fallback_close = True
        if extracted:
            raw_json, json_end = extracted
            try:
                parsed = loads_relaxed_json(raw_json)
            except Exception:
                parsed = None
            items = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) else [])
            sanitized_list: List[Tuple[str, dict]] = []
            for it in items:
                if isinstance(it, dict):
                    res = _sanitize_tool_item(it, canonical_map, schemas)
                    if res:
                        sanitized_list.append(res)

            after = full_text[json_end:]
            m_close = None if fallback_close else re.match(
                r"([ \t]*(?:\r?\n[ \t]*)*)(" + re.escape(fch) + r"{" + str(flen) + r",})(?=[ \t]*(?:\r?\n|$|\S))",
                after,
            )
            if sanitized_list and (fallback_close or m_close or not after.strip()):
                if first_tool_pos == -1:
                    first_tool_pos = fence_start
                for fn_name, args_obj in sanitized_list:
                    tool_calls.append({
                        "id": f"call_{uuid.uuid4().hex[:12]}",
                        "type": "function",
                        "function": {"name": fn_name, "arguments": json.dumps(args_obj, ensure_ascii=False)},
                    })
                pos = json_end + (m_close.end() if m_close else 0)
                continue

        outer_fence = (fch, flen)
        pos = line_end

    clean = full_text[:first_tool_pos].strip() if first_tool_pos != -1 else full_text.strip()
    # Fallback XML <tool_call>...</tool_call> extraction for frontier models (e.g., Kimi/GLM)
    if _XML_TOOL_RE.search(clean):
        def _extract_xml_match(m: re.Match[str]) -> str:
            inner = m.group(1).strip()
            extracted = _extract_balanced_json_obj_or_arr(inner, 0)
            if not extracted:
                return m.group(0)
            try:
                parsed = loads_relaxed_json(extracted[0])
            except Exception:
                return m.group(0)
            items = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) else [])
            added = 0
            for it in items:
                if isinstance(it, dict):
                    res = _sanitize_tool_item(it, canonical_map, schemas)
                    if res:
                        fn_name, args_obj = res
                        tool_calls.append({
                            "id": f"call_{uuid.uuid4().hex[:12]}",
                            "type": "function",
                            "function": {"name": fn_name, "arguments": json.dumps(args_obj, ensure_ascii=False)},
                        })
                        added += 1
            return "" if added > 0 else m.group(0)
        clean = _XML_TOOL_RE.sub(_extract_xml_match, clean).strip()
    return clean, tool_calls


class StreamSanitizer:
    """
    Holds back ```tool_call and <tool_call> fences cleanly during live SSE streaming while guarding against:
      1. 4-backtick outer markdown blocks wrapping tool_call examples.
      2. Fence opener lines split across chunk boundaries.
      3. Inline closing backticks after valid JSON (allow_inline_tail) and nested backticks inside JSON strings.
      4. Silently hiding malformed/unclosed fences that fail parse_emulated_tools -> retained in suppressed_text!
    """

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self._buf = ""
        self._outer_fence: Optional[Tuple[str, int]] = None
        self._in_tool = False
        self._in_xml_tool = False
        self._tool_spec: Tuple[str, int] = ("`", 3)
        self._emitted_tool = False
        self._suppressed: List[str] = []
        self._tool_body: List[str] = []

    @property
    def suppressed_text(self) -> str:
        tail = self._buf if (self._in_tool or self._in_xml_tool or self._emitted_tool) else ""
        return "".join(self._suppressed) + tail

    def feed(self, chunk: str) -> str:
        if not self.enabled or not chunk:
            return chunk
        if self._emitted_tool:
            self._suppressed.append(chunk)
            return ""
        self._buf += chunk
        out: List[str] = []

        while "\n" in self._buf:
            idx = self._buf.find("\n")
            line = self._buf[: idx + 1]
            self._buf = self._buf[idx + 1 :]
            no_nl = line.rstrip("\r\n")

            if self._in_tool:
                self._suppressed.append(line)
                # Track JSON body separately (strip trailing closer candidate for balance check)
                body_str = "".join(self._tool_body)
                stripped_closer = re.sub(re.escape(self._tool_spec[0]) + r"{" + str(self._tool_spec[1]) + r",}[ \t]*$", "", no_nl)
                can_inline = _has_valid_json_obj(body_str + stripped_closer)
                if _is_fence_closer(no_nl, *self._tool_spec, allow_inline_tail=can_inline) and _has_valid_json_obj(body_str + stripped_closer):
                    self._in_tool = False
                    self._tool_body = []
                    self._emitted_tool = True
                else:
                    self._tool_body.append(line)
                continue

            if self._in_xml_tool:
                self._suppressed.append(line)
                if re.search(r"</(?:tool_call|function_call)>", no_nl, re.I):
                    self._in_xml_tool = False
                    self._emitted_tool = True
                continue

            if self._outer_fence is not None:
                out.append(line)
                if _is_fence_closer(no_nl, *self._outer_fence):
                    self._outer_fence = None
                continue

            if re.match(r"^[ \t]*<(?:tool_call|function_call)\b", no_nl, re.I):
                self._suppressed.append(line)
                if re.search(r"</(?:tool_call|function_call)>", no_nl, re.I):
                    self._emitted_tool = True
                else:
                    self._in_xml_tool = True
                continue

            opened = _find_fence_opener(no_nl)
            if opened:
                prefix_txt, fch, flen, lang, same = opened
                if flen == 3 and lang in TOOL_LANGS:
                    if prefix_txt:
                        out.append(prefix_txt)
                    self._in_tool = True
                    self._tool_spec = (fch, flen)
                    self._suppressed.append(line[len(prefix_txt) :])
                    self._tool_body = [same + "\n"] if same else []
                    if same and re.search(re.escape(fch) + r"{3,}[ \t]*$", same):
                        stripped_same = re.sub(re.escape(fch) + r"{3,}[ \t]*$", "", same)
                        if _has_valid_json_obj(stripped_same):
                            self._in_tool = False
                            self._tool_body = []
                            self._emitted_tool = True
                    continue
                if not prefix_txt:
                    self._outer_fence = (fch, flen)
            out.append(line)

        if not self._in_tool and not self._in_xml_tool and not self._emitted_tool and self._buf:
            # Hold only potential split fence/xml opener suffix cleanly without delaying regular prose
            m_hold = re.search(
                r"(?:`{1,3}|~{1,3}|(?:`{3}|~{3})[ \t]*(?:tool_call|tool|json_tool|function_call|t|to|too|j|js|jso|f|fu|fun|func|funct|functi|functio|function|[a-z_]{0,14})?|<[a-zA-Z_/]{0,14})$",
                self._buf,
                re.I,
            )
            if m_hold:
                emit_head = self._buf[: m_hold.start()]
                if emit_head:
                    out.append(emit_head)
                self._buf = self._buf[m_hold.start() :]
            else:
                out.append(self._buf)
                self._buf = ""
        return "".join(out)

    def flush(self) -> str:
        if self._in_tool or self._in_xml_tool or self._emitted_tool:
            if self._buf:
                self._suppressed.append(self._buf)
                self._buf = ""
            return ""
        rem = self._buf
        self._buf = ""
        return rem


_OPEN_THINK_RE = re.compile(r"<(think|thinking)>", re.I)
_PARTIAL_OPEN_THINK_RE = re.compile(r"<(?:t(?:h(?:i(?:n(?:k(?:i(?:n(?:g)?)?)?)?)?)?)?)?$", re.I)


class ThinkingStreamParser:
    """
    Incremental chunk-safe splitter separating <think>...</think> and <thinking>...</thinking>
    into ('reason', text) vs ('text', text), while never touching tags inside fenced or inline code.
    """

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self._buf = ""
        self._in_think = False
        self._think_tag = "think"
        self._just_opened_think = False
        self._just_closed_think = False
        self._fence: Optional[Tuple[str, int]] = None
        self._inline_tick = 0
        self._cur_line = ""
        self._at_line_start = True

    def _advance_code_state(self, emitted_piece: str, *, stop_when_plain: bool = False) -> int:
        """Track line-level fenced blocks (```/~~~) and inline backticks outside <think>."""
        i = 0
        n = len(emitted_piece)
        while i < n:
            ch = emitted_piece[i]
            if ch == "\n":
                self._cur_line = ""
                self._at_line_start = True
                self._inline_tick = 0
                i += 1
                if stop_when_plain and self._fence is None and self._inline_tick == 0:
                    return i
                continue

            if ch in (" ", "\t") and self._at_line_start:
                self._cur_line += ch
                if len(self._cur_line) > 3:
                    self._at_line_start = False
                i += 1
                continue

            if ch in ("`", "~") and (i == 0 or emitted_piece[i - 1] != "\\"):
                run = 1
                while i + run < n and emitted_piece[i + run] == ch:
                    run += 1
                if self._fence is None and self._inline_tick == 0 and self._at_line_start and run >= 3:
                    nl = emitted_piece.find("\n", i + run)
                    rest = emitted_piece[i + run : nl if nl != -1 else n]
                    if ch == "~" or "`" not in rest:
                        self._fence = (ch, run)
                        self._cur_line += ch * run
                        self._at_line_start = False
                        i += run
                        continue
                if self._fence is not None and self._fence[0] == ch and self._at_line_start and run >= self._fence[1]:
                    nl = emitted_piece.find("\n", i + run)
                    rest = emitted_piece[i + run : nl if nl != -1 else n]
                    if re.match(r"^[ \t]*$", rest):
                        self._fence = None
                        self._cur_line += ch * run
                        self._at_line_start = False
                        i += run
                        if stop_when_plain and self._inline_tick == 0:
                            return i
                        continue
                if ch == "`" and self._fence is None:
                    if self._inline_tick == 0:
                        self._inline_tick = run
                    elif run == self._inline_tick:
                        self._inline_tick = 0
                        self._cur_line += ch * run
                        self._at_line_start = False
                        i += run
                        if stop_when_plain and self._fence is None:
                            return i
                        continue
                self._cur_line += ch * run
                self._at_line_start = False
                i += run
                continue

            self._cur_line += ch
            self._at_line_start = False
            i += 1
        return i

    def feed(self, chunk: str) -> List[Tuple[str, str]]:
        if not chunk:
            return []
        if not self.enabled:
            return [("text", chunk)]
        self._buf += chunk
        out: List[Tuple[str, str]] = []

        while self._buf:
            if self._in_think:
                if self._just_opened_think:
                    if self._buf.startswith("\r\n"):
                        self._buf = self._buf[2:]
                        continue
                    if self._buf[0] in ("\n", "\r"):
                        self._buf = self._buf[1:]
                        continue
                    self._just_opened_think = False
                close_re = re.compile(rf"</{self._think_tag}>", re.I)
                mc = close_re.search(self._buf)
                if mc:
                    before = self._buf[: mc.start()]
                    if before:
                        out.append(("reason", before))
                    self._buf = self._buf[mc.end() :]
                    self._in_think = False
                    self._just_closed_think = True
                    continue
                partial_close = re.search(rf"<(?:/(?:{self._think_tag[:1]}(?:.*))?)?$", self._buf, re.I)
                if partial_close and len(self._buf) - partial_close.start() <= len(self._think_tag) + 3:
                    cand = self._buf[partial_close.start() :].lower()
                    full_close = f"</{self._think_tag}>"
                    if full_close.startswith(cand):
                        safe_head = self._buf[: partial_close.start()]
                        if safe_head:
                            out.append(("reason", safe_head))
                        self._buf = self._buf[partial_close.start() :]
                        break
                out.append(("reason", self._buf))
                self._buf = ""
                break

            if self._just_closed_think:
                stripped_ws = self._buf.lstrip("\r\n")
                if not stripped_ws:
                    self._buf = ""
                    break
                self._buf = stripped_ws
                self._just_closed_think = False

            if self._fence is None and self._inline_tick == 0:
                mo = _OPEN_THINK_RE.search(self._buf)
                if mo:
                    before = self._buf[: mo.start()]
                    if before:
                        self._advance_code_state(before)
                        # Confirm opening tag did NOT land inside a fence/inline span started by `before`
                        if self._fence is not None or self._inline_tick != 0:
                            upto = self._buf[: mo.end()]
                            self._advance_code_state(mo.group(0))
                            out.append(("text", upto))
                            self._buf = self._buf[mo.end() :]
                            continue
                        out.append(("text", before))
                    self._think_tag = mo.group(1).lower()
                    self._in_think = True
                    self._just_opened_think = True
                    self._buf = self._buf[mo.end() :]
                    continue
                mp = _PARTIAL_OPEN_THINK_RE.search(self._buf)
                if mp:
                    safe_head = self._buf[: mp.start()]
                    if safe_head:
                        self._advance_code_state(safe_head)
                        out.append(("text", safe_head))
                    self._buf = self._buf[mp.start() :]
                    break

            if self._fence is None and self._inline_tick == 0:
                if self._at_line_start and re.match(r"^(?:`{1,2}|~{1,2})$", self._buf):
                    break
                mf_part = re.search(r"(?:^|\n)[ \t]{0,3}(?:`{1,2}|~{1,2})$", self._buf)
                if mf_part:
                    cut = mf_part.start() + (1 if self._buf[mf_part.start()] == "\n" else 0)
                    head_part = self._buf[:cut]
                    if head_part:
                        self._advance_code_state(head_part)
                        out.append(("text", head_part))
                    self._buf = self._buf[cut:]
                    break

            # Advance line/fence state incrementally; if we exit fence/inline mid-buffer, re-scan tail for <think>
            if self._fence is not None or self._inline_tick != 0:
                consumed = self._advance_code_state(self._buf, stop_when_plain=True)
                out.append(("text", self._buf[:consumed]))
                self._buf = self._buf[consumed:]
                continue
            if "`" in self._buf or "~" in self._buf or "\n" in self._buf:
                self._advance_code_state(self._buf)
            out.append(("text", self._buf))
            self._buf = ""

        return out

    def flush(self) -> List[Tuple[str, str]]:
        if not self._buf:
            return []
        rem = self._buf
        self._buf = ""
        return [("reason" if self._in_think else "text", rem)]


def split_thinking_and_text(raw: str) -> Tuple[str, str]:
    """Extract concatenated <think>/<thinking> reasoning and clean remaining text cleanly."""
    parser = ThinkingStreamParser(enabled=True)
    reason_parts: List[str] = []
    text_parts: List[str] = []
    for kind, part in parser.feed(raw or "") + parser.flush():
        if kind == "reason":
            reason_parts.append(part)
        else:
            text_parts.append(part)
    return "".join(reason_parts).strip(), "".join(text_parts)
