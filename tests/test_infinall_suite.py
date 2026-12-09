"""Comprehensive Expected + Unexpected Verification Suite for Infinall Pure-HTTP Runtime & Bridge."""

from __future__ import annotations

import ast
import concurrent.futures
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import infinall_chat as ic  # noqa: E402
import infinall_opencode_bridge as bridge  # noqa: E402
import infinall_refresh as ir  # noqa: E402
from infinall_runtime import (  # noqa: E402
    AccountStore,
    AuthExpiredError,
    ChatEngine,
    ConfigManager,
    ErrorClass,
    InfinallConfigError,
    InfinallError,
    InfinallTerminalError,
    PoolExhaustedError,
    RateLimitError,
    TelemetryStore,
    ThinkingStreamParser,
    TransientUpstreamError,
    WafOrCaptchaBlockError,
    build_auto_diagnosis,
    classify_error,
    parse_retry_after_detailed,
    resolve_council_params,
    resolve_model,
    split_thinking_and_text,
)
from infinall_runtime.toolcall import StreamSanitizer  # noqa: E402


BANNED_BROWSER_MODULES = {
    "playwright",
    "selenium",
    "seleniumbase",
    "puppeteer",
    "pyppeteer",
    "splinter",
    "mechanize",
    "undetected_chromedriver",
}


def _make_isolated_env(tmp_dir: Path, extra_cfg: dict | None = None, accounts: list | None = None):
    raw = json.loads((ROOT_DIR / "infinall_bridge_config.json").read_text(encoding="utf-8"))
    raw["paths"]["accounts_file"] = str(tmp_dir / "accounts.json")
    raw["paths"]["cooldowns_file"] = str(tmp_dir / "cooldowns.json")
    raw["paths"]["models_cache_file"] = str(tmp_dir / "models_cache.json")
    raw["paths"]["chat_history_file"] = str(tmp_dir / "chat_history.json")
    raw["paths"]["shared_markers_file"] = str(ROOT_DIR / "shared" / "terminal_markers.json")
    raw["paths"]["bridge_log_file"] = str(tmp_dir / "bridge.log")
    raw["paths"]["turn_logs_file"] = str(tmp_dir / "turns.jsonl")
    raw["paths"]["incidents_file"] = str(tmp_dir / "incidents.jsonl")
    raw["paths"]["telemetry_totals_file"] = str(tmp_dir / "telemetry_totals.json")
    raw["paths"]["sessions_file"] = str(tmp_dir / "sessions.json")
    raw["paths"]["pid_file"] = str(tmp_dir / ".bridge.pid")
    if extra_cfg:
        for sec, vals in extra_cfg.items():
            if isinstance(vals, dict) and isinstance(raw.get(sec), dict):
                raw[sec].update(vals)
            else:
                raw[sec] = vals
    cfg_path = tmp_dir / "infinall_bridge_config.json"
    cfg_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    if accounts is not None:
        (tmp_dir / "accounts.json").write_text(json.dumps(accounts, ensure_ascii=False, indent=2), encoding="utf-8")
    mgr = ConfigManager(cfg_path)
    tel = TelemetryStore(mgr)
    store = AccountStore(mgr, telemetry=tel)
    eng = ChatEngine(mgr, store, telemetry=tel)
    return cfg_path, mgr, tel, store, eng


class TestZeroBrowserAndSSOT(unittest.TestCase):
    def test_no_browser_imports_rglob_all_modules(self) -> None:
        py_files = sorted(
            p for p in ROOT_DIR.rglob("*.py")
            if p.is_file() and "__pycache__" not in p.parts
        )
        self.assertGreaterEqual(len(py_files), 12)
        for py_path in py_files:
            tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0].lower()
                        self.assertNotIn(top, BANNED_BROWSER_MODULES, f"{py_path} imports {top}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split(".")[0].lower()
                    self.assertNotIn(top, BANNED_BROWSER_MODULES, f"{py_path} imports {top}")

    def test_single_source_of_truth_markers_and_catalog(self) -> None:
        shared_markers = json.loads((ROOT_DIR / "shared" / "terminal_markers.json").read_text(encoding="utf-8"))
        installed_path = Path.home() / ".config" / "opencode" / "plugins" / "infinall-guard" / "terminal_markers.json"
        if installed_path.is_file():
            self.assertEqual(shared_markers, json.loads(installed_path.read_text(encoding="utf-8")))
        guard_src = (ROOT_DIR / "plugin" / "guard_core.mjs").read_text(encoding="utf-8")
        self.assertNotIn("content_policy_block", guard_src)
        self.assertNotIn("response_interrupted", guard_src)
        self.assertIn("loadSharedTerminalMarkers", guard_src)
        self.assertIn("loadDefaultPluginConfig", guard_src)
        self.assertEqual(ic.COUNCIL_DEFAULTS["members"], ["claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2"])
        self.assertEqual(ic.COUNCIL_DEFAULTS["chairman"], "claude-opus-5-5")
        for forbidden in ("FW-GLM-5.3", "Kimi-K3.1-Pro", "gpt-6.2-astra", "gpt-6.2-sol"):
            self.assertNotIn(forbidden, ic.COUNCIL_DEFAULTS["members"])
        self.assertEqual(ic.COUNCIL_DEEP_PRESET["members"], ["claude-opus-5-5", "gpt-6.2-astra", "claude-fable-5-2"])
        self.assertEqual(ic.COUNCIL_DEEP_PRESET["chairman"], "claude-fable-5-2")


class TestConfigValidationAndReload(unittest.TestCase):
    def test_invalid_config_rejected_and_reload_preserves_valid_state(self) -> None:
        from fastapi.testclient import TestClient

        with tempfile.TemporaryDirectory() as td:
            cfg_path, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=[])
            test_app = bridge.create_app(mgr, store, tel, eng)
            client = TestClient(test_app)
            self.assertEqual(client.get("/health").json()["port"], 8024)

            # Corrupt port to string -> reload MUST return 400 and preserve port=8024
            bad = json.loads(cfg_path.read_text(encoding="utf-8"))
            bad["server"]["port"] = "not-a-port"
            cfg_path.write_text(json.dumps(bad), encoding="utf-8")
            r_bad = client.post("/v1/config/reload")
            self.assertEqual(r_bad.status_code, 400)
            self.assertFalse(r_bad.json()["ok"])
            self.assertEqual(mgr.get().server["port"], 8024)

            # Missing defaults.model must fail validation strictly
            missing_def = json.loads(cfg_path.read_text(encoding="utf-8"))
            missing_def["defaults"].pop("model", None)
            cfg_path.write_text(json.dumps(missing_def), encoding="utf-8")
            self.assertEqual(client.post("/v1/config/reload").status_code, 400)
            self.assertIsNotNone(mgr.last_reload_error)
            self.assertEqual(mgr.get().defaults["model"], "claude-sonnet-5-5")

            # Invalid or malformed timezone (ZoneInfoNotFoundError & ValueError) must fail validation strictly
            for bad_zone_val in ("Invalid/NoSuchZone", "../../etc/passwd"):
                bad_tz = json.loads(cfg_path.read_text(encoding="utf-8"))
                bad_tz["defaults"]["timezone"] = bad_zone_val
                cfg_path.write_text(json.dumps(bad_tz), encoding="utf-8")
                self.assertEqual(client.post("/v1/config/reload").status_code, 400)

            # Broken JSON + get(check_reload=True) logs last_reload_error cleanly
            cfg_path.write_text("{broken json", encoding="utf-8")
            mgr.get(check_reload=True)
            self.assertIsNotNone(mgr.last_reload_error)
            with self.assertRaises(InfinallConfigError):
                mgr.reload_strict()


class TestPolicyAndClassificationGuards(unittest.TestCase):
    def test_content_length_mismatch_is_not_terminal(self) -> None:
        cfg = ConfigManager().get()
        cls, _ = classify_error(502, "content-length mismatch during chunk read", cfg.terminal_phrases, cfg.terminal_codes)
        self.assertNotEqual(cls, ErrorClass.TERMINAL)
        self.assertFalse(bridge._is_terminal_error("content-length mismatch"))

        cls_term, code = classify_error(None, "No response came back from the model. Try again.", cfg.terminal_phrases, cfg.terminal_codes)
        self.assertEqual(cls_term, ErrorClass.TERMINAL)
        self.assertEqual(code, "empty_response")

    def test_outbound_payload_forces_max_thinking_search_and_drops_research_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, store, eng = _make_isolated_env(
                Path(td),
                accounts=[{
                    "email": "u1@example.com",
                    "device_id": "dev1",
                    "access_token": "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjk5OTk5OTk5OTl9.sig",
                    "refresh_token": "rt_1",
                    "expires_at": 9999999999,
                    "active": True,
                }],
            )
            captured_fields: list[dict] = []

            class _FakeMime:
                def __init__(self):
                    self.parts = {}
                def addpart(self, name="", data=b"", **_kw):
                    self.parts[name] = data.decode("utf-8", errors="replace") if isinstance(data, bytes) else data

            class _FakePostResp:
                status_code = 201
                headers = {}
                def json(self):
                    return {"run_id": "run_1"}

            class _FakeSseResp:
                status_code = 200
                headers = {}
                def iter_lines(self, decode_unicode=False):
                    yield b'data: "OK"'
                    yield b"data: [DONE]"
                def close(self):
                    pass

            class _FakeSess:
                def post(self, url, headers=None, multipart=None, timeout=None):
                    captured_fields.append(multipart.parts)
                    return _FakePostResp()
                def get(self, url, headers=None, stream=False, timeout=None):
                    return _FakeSseResp()

            with patch("infinall_runtime.chat_engine.CurlMime", _FakeMime), patch("infinall_runtime.chat_engine.new_session", return_value=_FakeSess()):
                out = eng.chat("hello", research_mode="standard")
            self.assertEqual(out["text"], "OK")
            self.assertEqual(len(captured_fields), 1)
            f = captured_fields[0]
            self.assertEqual(f["thinking"], "true")
            self.assertEqual(f["effort"], "max")
            self.assertEqual(f["web_search"], "true")
            self.assertNotIn("research_mode", f)
            incidents = tel.summary()["recent_incidents"]
            self.assertTrue(any(i.get("kind") == "policy_drop_research_mode" for i in incidents))

    def test_autoreg_disabled_zero_pool_makes_zero_registration_calls(self) -> None:
        from fastapi.testclient import TestClient

        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), extra_cfg={"defaults": {"autoreg_enabled": False}}, accounts=[])
            test_app = bridge.create_app(mgr, store, tel, eng)
            client = TestClient(test_app)
            with patch("infinall_create.register_one_account") as reg_mock:
                r = client.post("/v1/chat/completions", json={"model": "claude-sonnet-5-5", "messages": [{"role": "user", "content": "hi"}]})
                self.assertEqual(r.status_code, 503)
                reg_mock.assert_not_called()


class TestUnexpectedFailuresAndAccountSafety(unittest.TestCase):
    def test_terminal_error_leaves_accounts_and_cooldowns_byte_identical_and_single_post(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            accs = [
                {"email": "a1@ex.com", "device_id": "d1", "access_token": "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjk5OTk5OTk5OTl9.s", "refresh_token": "r1", "expires_at": 9999999999, "active": True},
                {"email": "a2@ex.com", "device_id": "d2", "access_token": "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjk5OTk5OTk5OTl9.s", "refresh_token": "r2", "expires_at": 9999999999, "active": True},
            ]
            _, mgr, tel, store, eng = _make_isolated_env(td_p, accounts=accs)
            (td_p / "cooldowns.json").write_text("{}", encoding="utf-8")
            # Warm touch_last_used baseline, then snapshot bytes before terminal call
            acc_path = td_p / "accounts.json"
            cd_path = td_p / "cooldowns.json"
            post_count = 0
            acc_bytes_at_post: list[bytes] = []

            class _FakePost:
                status_code = 201
                headers = {}
                def json(self):
                    return {"run_id": "run_term"}

            class _FakeSse:
                status_code = 200
                headers = {}
                def iter_lines(self, decode_unicode=False):
                    yield b'data: {"type":"error","message":"No response came back from the model. Try again."}'
                    yield b"data: [DONE]"
                def close(self):
                    pass

            class _FakeSess:
                def post(self, *a, **kw):
                    nonlocal post_count
                    post_count += 1
                    acc_bytes_at_post.append(acc_path.read_bytes())
                    return _FakePost()
                def get(self, *a, **kw):
                    return _FakeSse()

            before_cd = cd_path.read_bytes()
            with patch("infinall_runtime.chat_engine.new_session", return_value=_FakeSess()):
                with self.assertRaises(InfinallTerminalError):
                    eng.chat("blocked test")
            self.assertEqual(post_count, 1)
            self.assertEqual(cd_path.read_bytes(), before_cd)
            self.assertEqual(acc_path.read_bytes(), acc_bytes_at_post[0])

    def test_midstream_401_with_429_on_refresh_aborts_without_second_run(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accs = [
                {"email": "a1@ex.com", "device_id": "d1", "access_token": "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjk5OTk5OTk5OTl9.s1", "refresh_token": "rt1", "expires_at": 9999999999, "active": True},
                {"email": "a2@ex.com", "device_id": "d2", "access_token": "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjk5OTk5OTk5OTl9.s2", "refresh_token": "rt2", "expires_at": 9999999999, "active": True},
            ]
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=accs)
            post_calls = 0

            class _FakePost:
                status_code = 201
                headers = {}
                def json(self):
                    return {"run_id": "run_b1"}

            class _Sse1:
                status_code = 200
                headers = {}
                def iter_lines(self, decode_unicode=False):
                    yield b"id: 1"
                    yield b'data: "Partial "'
                def close(self):
                    pass

            class _Sse401:
                status_code = 401
                headers = {}
                text = "expired"
                def close(self):
                    pass

            sse_seq = [_Sse1(), _Sse401()]

            class _FakeSess:
                def post(self, *a, **kw):
                    nonlocal post_calls
                    post_calls += 1
                    return _FakePost()
                def get(self, url, *a, **kw):
                    return sse_seq.pop(0)

            seen_events: list[dict] = []
            with (
                patch("infinall_runtime.chat_engine.new_session", return_value=_FakeSess()),
                patch.object(store, "refresh_account_token", side_effect=RateLimitError("429 on refresh", retry_after_sec=30)),
            ):
                with self.assertRaises(InfinallTerminalError) as ctx:
                    for ev in eng.chat_stream("b1 check"):
                        seen_events.append(ev)

            self.assertEqual(post_calls, 1)
            self.assertEqual(ctx.exception.error_code, "stream_aborted")
            self.assertTrue(any(e.get("type") == "text" and e.get("text") == "Partial " for e in seen_events))

    def test_midstream_network_exception_resumes_with_after_id(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accs = [{"email": "a1@ex.com", "device_id": "d1", "access_token": "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjk5OTk5OTk5OTl9.s1", "refresh_token": "rt1", "expires_at": 9999999999, "active": True}]
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), extra_cfg={"retry": {"reconnect_backoff_sec": 0.01}}, accounts=accs)
            get_urls: list[str] = []

            class _FakePost:
                status_code = 201
                headers = {}
                def json(self):
                    return {"run_id": "run_net"}

            class _SseDrop:
                status_code = 200
                headers = {}
                def iter_lines(self, decode_unicode=False):
                    yield b"id: 1"
                    yield b'data: "Part1 "'
                    raise ConnectionError("socket reset mid-stream")
                def close(self):
                    pass

            class _SseOk:
                status_code = 200
                headers = {}
                def iter_lines(self, decode_unicode=False):
                    yield b"id: 2"
                    yield b'data: "Part2"'
                    yield b"data: [DONE]"
                def close(self):
                    pass

            seq = [_SseDrop(), _SseOk()]

            class _FakeSess:
                def post(self, *a, **kw):
                    return _FakePost()
                def get(self, url, *a, **kw):
                    get_urls.append(url)
                    return seq.pop(0)

            with patch("infinall_runtime.chat_engine.new_session", return_value=_FakeSess()):
                out = eng.chat("network drop test")
            self.assertEqual(out["text"], "Part1 Part2")
            self.assertTrue(any("after=1" in u for u in get_urls))

    def test_post_delta_exhausted_reconnects_never_creates_second_run(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accs = [
                {"email": "a1@ex.com", "device_id": "d1", "access_token": "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjk5OTk5OTk5OTl9.s1", "refresh_token": "rt1", "expires_at": 9999999999, "active": True},
                {"email": "a2@ex.com", "device_id": "d2", "access_token": "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjk5OTk5OTk5OTl9.s2", "refresh_token": "rt2", "expires_at": 9999999999, "active": True},
            ]
            _, mgr, tel, store, eng = _make_isolated_env(
                Path(td),
                extra_cfg={"retry": {"max_stream_reconnects": 1, "reconnect_backoff_sec": 0.01}},
                accounts=accs,
            )
            post_calls = 0

            class _FakePost:
                status_code = 201
                headers = {}
                def json(self):
                    return {"run_id": "run_exhaust"}

            class _SseDrop:
                status_code = 200
                headers = {}
                def iter_lines(self, decode_unicode=False):
                    yield b"id: 1"
                    yield b'data: "Partial "'
                    raise ConnectionError("drop1")
                def close(self):
                    pass

            class _SseFailAgain:
                status_code = 502
                headers = {}
                text = "bad gateway"
                def close(self):
                    pass

            seq = [_SseDrop(), _SseFailAgain()]

            class _FakeSess:
                def post(self, *a, **kw):
                    nonlocal post_calls
                    post_calls += 1
                    return _FakePost()
                def get(self, *a, **kw):
                    return seq.pop(0) if seq else _SseFailAgain()

            seen_partial = []
            with patch("infinall_runtime.chat_engine.new_session", return_value=_FakeSess()):
                with self.assertRaises(InfinallTerminalError) as ctx:
                    for ev in eng.chat_stream("exhaust test"):
                        if ev.get("type") == "text":
                            seen_partial.append(ev["text"])

            self.assertEqual(post_calls, 1)
            self.assertEqual(seen_partial, ["Partial "])
            self.assertEqual(ctx.exception.error_code, "stream_aborted")

            # Also verify exhausted ConnectionError retries after delta -> stream_incomplete & single POST
            seq2 = [_SseDrop(), _SseDrop()]
            post_calls2 = 0

            class _FakeSess2:
                def post(self, *a, **kw):
                    nonlocal post_calls2
                    post_calls2 += 1
                    return _FakePost()
                def get(self, *a, **kw):
                    return seq2.pop(0)

            with patch("infinall_runtime.chat_engine.new_session", return_value=_FakeSess2()):
                with self.assertRaises(InfinallTerminalError) as ctx2:
                    list(eng.chat_stream("exhaust drop test"))
            self.assertEqual(post_calls2, 1)
            self.assertEqual(ctx2.exception.error_code, "stream_incomplete")

    def test_har_fallback_ids_never_collide_and_concurrent_merge_preserves_state(self) -> None:
        import infinall_create as icr

        with tempfile.TemporaryDirectory() as td:
            existing = [{
                "id": "usr_keep",
                "email": "real@ex.com",
                "device_id": "d_old",
                "access_token": "at_old",
                "refresh_token": "rt_old",
                "expires_at": 9999999999,
                "active": True,
                "created_at": "2025-01-01 00:00:00 UTC+2",
                "last_used_at": 12345.0,
            }]
            _, mgr, tel, store, _ = _make_isolated_env(Path(td), accounts=existing)
            cli = ic.InfinallClient(cfg_mgr=mgr, telemetry=tel)

            # Two fallback accounts without email/sub must NOT collide on pending@local
            with (
                patch("infinall_create.auth_refresh", side_effect=[
                    {"device_id": "d1", "access_token": "at_a", "refresh_token": "rt_unique_alpha", "expires_at": 9999999999, "claims": {}},
                    {"device_id": "d2", "access_token": "at_b", "refresh_token": "rt_unique_beta", "expires_at": 9999999999, "claims": {}},
                ]),
                patch("infinall_create.build_account_record", side_effect=InfinallError("skip meta")),
            ):
                icr.add_manual_token(cli, "rt_in_a")
                icr.add_manual_token(cli, "rt_in_b")

            # Existing account update + concurrent rotation during build_account_record preserves newer token & history
            def _fake_meta_with_concurrent_rotation(client, email, device_id, access_token, refresh_token, source, referred_by=None):
                store.mutate(lambda lst: [a.update({"refresh_token": "rt_concurrent_newer", "access_token": "at_newer"}) for a in lst if a.get("id") == "usr_keep"])
                return {
                    "id": "usr_keep", "email": "real@ex.com", "username": "real", "plan": "free",
                    "free_credits": 777, "pro_credits": 0, "total_credits": 777,
                    "referral_code": "K1", "rewarded_count": 2, "credits_earned": 100,
                }

            tok_keep = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c3Jfa2VlcCIsImVtYWlsIjoicmVhbEBleC5jb20iLCJleHAiOjk5OTk5OTk5OTl9.sig"
            with (
                patch("infinall_create.auth_refresh", return_value={"device_id": "d_old", "access_token": tok_keep, "refresh_token": "rt_v2", "expires_at": 9999999999, "claims": {}}),
                patch("infinall_create.build_account_record", side_effect=_fake_meta_with_concurrent_rotation),
            ):
                out = icr.add_manual_token(cli, "rt_old", "real@ex.com")

            all_accs = store.load_accounts()
            self.assertEqual(len(all_accs), 3)
            kept = next(a for a in all_accs if a.get("id") == "usr_keep")
            self.assertEqual(kept["refresh_token"], "rt_concurrent_newer")
            self.assertEqual(kept["created_at"], "2025-01-01 00:00:00 UTC+2")
            self.assertEqual(kept["last_used_at"], 12345.0)
            self.assertEqual(kept["total_credits"], 777)
            self.assertEqual(out["refresh_token"], "rt_concurrent_newer")

    def test_add_manual_token_persists_tokens_even_when_get_user_me_fails(self) -> None:
        import infinall_create as icr

        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, store, _ = _make_isolated_env(Path(td), accounts=[])
            cli = ic.InfinallClient(cfg_mgr=mgr, telemetry=tel)
            tok = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c3JfMTIzIiwiZW1haWwiOiJzYXZlZEBleC5jb20iLCJleHAiOjk5OTk5OTk5OTl9.sig"
            with (
                patch("infinall_create.auth_refresh", return_value={"device_id": "dev_x", "access_token": tok, "refresh_token": "rt_new_single_use", "expires_at": 9999999999, "claims": {}}),
                patch.object(cli, "get_user_me", side_effect=InfinallError("temporary /users/me timeout")),
            ):
                rec = icr.add_manual_token(cli, "rt_old")

            saved = store.load_accounts()
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0]["email"], "saved@ex.com")
            self.assertEqual(saved[0]["refresh_token"], "rt_new_single_use")
            self.assertTrue(saved[0]["active"])
            self.assertEqual(rec["refresh_token"], "rt_new_single_use")

    def test_midstream_401_refreshes_same_account_once_without_new_run(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accs = [
                {"email": "a1@ex.com", "device_id": "d1", "access_token": "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjk5OTk5OTk5OTl9.s1", "refresh_token": "rt1", "expires_at": 9999999999, "active": True},
                {"email": "a2@ex.com", "device_id": "d2", "access_token": "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjk5OTk5OTk5OTl9.s2", "refresh_token": "rt2", "expires_at": 9999999999, "active": True},
            ]
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=accs)
            post_calls = 0
            get_urls: list[str] = []
            refresh_calls = 0

            class _FakePost:
                status_code = 201
                headers = {}
                def json(self):
                    return {"run_id": "run_mid"}

            class _Sse1:
                status_code = 200
                headers = {}
                def iter_lines(self, decode_unicode=False):
                    yield b"id: 1"
                    yield b'data: "Hello "'
                def close(self):
                    pass

            class _Sse401:
                status_code = 401
                headers = {}
                text = "expired"
                def close(self):
                    pass

            class _Sse2:
                status_code = 200
                headers = {}
                def iter_lines(self, decode_unicode=False):
                    yield b"id: 2"
                    yield b'data: "World"'
                    yield b"data: [DONE]"
                def close(self):
                    pass

            sse_seq = [_Sse1(), _Sse401(), _Sse2()]

            class _FakeSess:
                def post(self, *a, **kw):
                    nonlocal post_calls
                    post_calls += 1
                    return _FakePost()
                def get(self, url, *a, **kw):
                    get_urls.append(url)
                    return sse_seq.pop(0)

            def _fake_refresh(email, expected_refresh_token=None):
                nonlocal refresh_calls
                refresh_calls += 1
                self.assertEqual(email, "a1@ex.com")
                self.assertEqual(expected_refresh_token, "rt1")
                return {**accs[0], "access_token": "new_at"}, MagicMock()

            with patch("infinall_runtime.chat_engine.new_session", return_value=_FakeSess()), patch.object(store, "refresh_account_token", side_effect=_fake_refresh):
                out = eng.chat("stream test")

            self.assertEqual(post_calls, 1)
            self.assertEqual(refresh_calls, 1)
            self.assertEqual(out["text"], "Hello World")
            self.assertTrue(any("after=1" in u for u in get_urls))

    def test_post_delta_error_and_incomplete_are_not_swallowed_as_stop(self) -> None:
        from fastapi.testclient import TestClient

        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=[])
            test_app = bridge.create_app(mgr, store, tel, eng)
            client = TestClient(test_app)

            def _fake_partial_then_err(**_kw):
                yield {"type": "run_started", "run_id": "r1", "account_email": "a@b.com"}
                yield {"type": "text", "text": "Partial chunk "}
                yield {"type": "error", "message": "Upstream stream dropped", "code": "stream_aborted"}

            with patch.object(eng, "chat_stream", side_effect=_fake_partial_then_err):
                r = client.post("/v1/chat/completions", json={"model": "claude-sonnet-5-5", "stream": True, "messages": [{"role": "user", "content": "hi"}]})
                self.assertIn("infinall_terminal_error", r.text)
                self.assertNotIn('"finish_reason": "stop"', r.text)

            def _fake_incomplete(**_kw):
                yield {"type": "run_started", "run_id": "r2", "account_email": "a@b.com"}
                yield {"type": "text", "text": "Half "}
                yield {"type": "done", "incomplete": True}

            with patch.object(eng, "chat_stream", side_effect=_fake_incomplete):
                r2 = client.post("/v1/chat/completions", json={"model": "claude-sonnet-5-5", "stream": False, "messages": [{"role": "user", "content": "hi"}]})
                self.assertEqual(r2.status_code, 400)
                self.assertEqual(r2.json()["error"]["code"], "stream_incomplete")

    def test_429_honors_server_reset_header_duration(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accs = [
                {"email": "a1@ex.com", "device_id": "d1", "access_token": "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjk5OTk5OTk5OTl9.s", "refresh_token": "r1", "expires_at": 9999999999, "active": True},
            ]
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=accs)

            class _Resp429:
                status_code = 429
                headers = {"x-ratelimit-reset-expensive": "12"}
                text = "slow down"

            class _FakeSess:
                def post(self, *a, **kw):
                    return _Resp429()

            with patch("infinall_runtime.chat_engine.new_session", return_value=_FakeSess()):
                with self.assertRaises(InfinallError):
                    eng.chat("test 429")
            cds = store.clear_expired_cooldowns()
            remaining = cds["a1@ex.com"] - __import__("time").time()
            self.assertTrue(8.0 <= remaining <= 13.0, f"expected ~12s cooldown, got {remaining}")

    def test_refresh_pool_burn_guard_and_concurrent_rotation_safety(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accs = [
                {"email": "ok@ex.com", "device_id": "d1", "access_token": "at_old", "refresh_token": "rt_v1", "expires_at": 9999999999, "active": True, "total_credits": 1000},
                {"email": "rl@ex.com", "device_id": "d2", "access_token": "at_2", "refresh_token": "rt_2", "expires_at": 9999999999, "active": True, "total_credits": 1000},
            ]
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=accs)
            cli = ic.InfinallClient(cfg_mgr=mgr, telemetry=tel)

            def _fake_auth_refresh(cfg, rt, device_id=None):
                if rt == "rt_v1":
                    return {"device_id": "d1", "access_token": "at_v2", "refresh_token": "rt_v2", "expires_at": 9999999999, "claims": {}}
                raise RateLimitError("429 temporary", retry_after_sec=15)

            def _fake_build(client, email, device_id, access_token, refresh_token, source, referred_by=None):
                # Simulate bridge concurrently rotating ok@ex.com to rt_v3 BEFORE refresh_pool merges metadata!
                cli.store.mutate(lambda lst: [a.update({"refresh_token": "rt_v3", "access_token": "at_v3"}) for a in lst if a["email"] == "ok@ex.com"])
                return {
                    "id": "u1", "email": email, "username": "ok", "plan": "free",
                    "free_credits": 900, "pro_credits": 0, "total_credits": 900,
                    "referral_code": "R1", "rewarded_count": 0, "credits_earned": 0,
                }

            with patch("infinall_runtime.accounts.auth_refresh", side_effect=_fake_auth_refresh), patch("infinall_refresh.build_account_record", side_effect=_fake_build):
                summary = ir.refresh_pool(cli, sync_models=False, prune_dead=True)

            self.assertEqual(summary["accounts_total"], 2)  # rl@ex.com NOT deleted by prune_dead on 429!
            after = {a["email"]: a for a in store.load_accounts()}
            self.assertTrue(after["rl@ex.com"]["active"])  # Burn Guard preserved active!
            self.assertEqual(after["ok@ex.com"]["refresh_token"], "rt_v3")  # Newer token NOT overwritten!
            self.assertEqual(after["ok@ex.com"]["total_credits"], 900)  # Metadata merged cleanly!

    def test_concurrent_refresh_under_lock_makes_single_http_call(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accs = [{"email": "same@ex.com", "device_id": "d1", "access_token": "at1", "refresh_token": "rt1", "expires_at": 9999999999, "active": True}]
            _, mgr, tel, store, _ = _make_isolated_env(Path(td), accounts=accs)
            seen_tokens = []

            def _fake_auth(cfg, rt, device_id=None):
                seen_tokens.append(rt)
                next_rt = "rt2" if rt == "rt1" else "rt3"
                return {"device_id": "d1", "access_token": f"at_{next_rt}", "refresh_token": next_rt, "expires_at": 9999999999, "claims": {}}

            with patch("infinall_runtime.accounts.auth_refresh", side_effect=_fake_auth):
                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                    f1 = pool.submit(store.refresh_account_token, "same@ex.com", "rt1")
                    f2 = pool.submit(store.refresh_account_token, "same@ex.com", "rt1")
                    r1, _ = f1.result()
                    r2, _ = f2.result()

            self.assertEqual(seen_tokens, ["rt1"])
            self.assertEqual(r1["refresh_token"], "rt2")
            self.assertEqual(r2["refresh_token"], "rt2")
            self.assertEqual(store.load_accounts()[0]["refresh_token"], "rt2")


class TestToolParserAndSanitizerEdgeCases(unittest.TestCase):
    DECLARED = [
        {"type": "function", "function": {"name": "read", "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "offset": {"type": "integer"}, "limit": {"type": "integer"}}}}},
        {"type": "function", "function": {"name": "bash", "parameters": {"type": "object", "properties": {"command": {"type": "string"}, "timeout": {"type": "integer"}}}}},
        {"type": "function", "function": {"name": "write", "parameters": {"type": "object", "properties": {"filePath": {"type": "string"}, "content": {"type": "string"}, "overwrite": {"type": "boolean"}}}}},
    ]

    def test_four_backtick_outer_fence_is_never_executed(self) -> None:
        raw = 'Example only:\n````markdown\n```tool_call\n{"name": "bash", "arguments": {"command": "echo boom"}}\n```\n````'
        clean_text, tcs = bridge.parse_emulated_tools(raw, self.DECLARED)
        self.assertEqual(tcs, [])
        self.assertIn("echo boom", clean_text)

    def test_chunk_boundary_split_across_fence_opener(self) -> None:
        s = StreamSanitizer(enabled=True)
        out = s.feed("Step 1:\n```") + s.feed("tool_call\n") + s.feed('{"name": "read"}\n') + s.feed("```\n") + s.flush()
        self.assertEqual(out, "Step 1:\n")
        self.assertIn('{"name": "read"}', s.suppressed_text)

    def test_malformed_suppressed_tool_call_never_drops_to_empty_stop(self) -> None:
        from fastapi.testclient import TestClient

        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=[])
            test_app = bridge.create_app(mgr, store, tel, eng)
            client = TestClient(test_app)

            def _fake_bad_tool_sse(**_kw):
                yield {"type": "run_started", "run_id": "r_bad", "account_email": "a@b.com"}
                yield {"type": "text", "text": '```tool_call\n{"name": "nonexistent_tool", "arguments": {bad\n```'}

            with patch.object(eng, "chat_stream", side_effect=_fake_bad_tool_sse):
                r = client.post("/v1/chat/completions", json={"model": "claude-sonnet-5-5", "stream": True, "tools": self.DECLARED, "messages": [{"role": "user", "content": "x"}]})
                # Must flush malformed text explicitly instead of silently sending blank stop
                self.assertIn("nonexistent_tool", r.text)

    def test_strip_offset_limit_json_repair_and_aliases(self) -> None:
        raw = 'Ok\n```tool_call\n{"name": "read_file", "arguments": {"filePath": "C:\\\\a.py, offset=10, limit=50"}}\n```'
        clean, tcs = bridge.parse_emulated_tools(raw, self.DECLARED)
        self.assertEqual(clean, "Ok")
        args = json.loads(tcs[0]["function"]["arguments"])
        self.assertEqual((args["path"], args["offset"], args["limit"]), (r"C:\a.py", 10, 50))

        raw2 = '```tool_call\n{"name": "write_file", "arguments": {"path": "x.txt", "content": "a\nb", "overwrite": "true",},}\n```'
        _, tcs2 = bridge.parse_emulated_tools(raw2, self.DECLARED)
        args2 = json.loads(tcs2[0]["function"]["arguments"])
        self.assertEqual((args2["filePath"], args2["content"], args2["overwrite"]), ("x.txt", "a\nb", True))


class TestJsonlTelemetryRedactionAndRotation(unittest.TestCase):
    def test_jsonl_valid_redacted_and_rotated(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, _, _ = _make_isolated_env(Path(td), extra_cfg={"telemetry": {"max_file_bytes": 450, "backup_count": 2}})
            fake_jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.verysecretjwtpart"
            for i in range(6):
                tel.record_turn({
                    "kind": "bridge_sse",
                    "status": "ok",
                    "req_id": f"req_{i}",
                    "access_token": fake_jwt,
                    "message": f"Authorization: Bearer {fake_jwt} refresh_token=super_rt_{i}",
                })
            tel.record_turn({"kind": "bridge_sse", "status": "custom_aborted", "req_id": "req_fail_1"})
            tel.record_turn({"kind": "bridge_sse", "status": "terminal_block", "req_id": "req_fail_2"})
            turns_file = mgr.get().resolve_path("turn_logs_file")
            self.assertTrue(turns_file.with_name(f"{turns_file.name}.1").exists())
            # O(1) lifetime telemetry counters keep both ok and failed (including non-standard) after rotation
            tsum = tel.summary()
            self.assertEqual(tsum["requests_ok"], 6)
            self.assertEqual(tsum["requests_failed"], 2)
            self.assertEqual(tsum["terminal_blocks"], 1)
            raw_txt = turns_file.read_text(encoding="utf-8")
            self.assertNotIn(fake_jwt, raw_txt)
            self.assertNotIn("super_rt_", raw_txt)
            for ln in raw_txt.splitlines():
                obj = json.loads(ln)
                self.assertIn("req_id", obj)


class TestCouncilAstra62AndMaxThinkingAcrossModels(unittest.TestCase):
    def test_gpt6_astra_alias_and_council_deep_normalize_to_astra_62(self) -> None:
        cfg = ConfigManager(Path(__file__).resolve().parent.parent / "infinall_bridge_config.json").get()
        for alias in ("gpt-6.2-astra", "gpt-6-astra", "gpt6-astra", "astra"):
            self.assertEqual(resolve_model(cfg, alias), "gpt-6.2-astra")
        members, chair = resolve_council_params(cfg, "council-deep")
        self.assertEqual(members, ["claude-opus-5-5", "gpt-6.2-astra", "claude-fable-5-2"])
        self.assertEqual(chair, "claude-fable-5-2")
        custom_members, custom_chair = resolve_council_params(
            cfg,
            "council-deep",
            council_models=["opus", "gpt-6-astra", "fable"],
            chairman="fable",
        )
        self.assertEqual(custom_members, ["claude-opus-5-5", "gpt-6.2-astra", "claude-fable-5-2"])
        self.assertEqual(custom_chair, "claude-fable-5-2")

    def test_bridge_forces_xhigh_max_thinking_for_every_opencode_model(self) -> None:
        from fastapi.testclient import TestClient

        real_cfg = ConfigManager(Path(__file__).resolve().parent.parent / "infinall_bridge_config.json").get()
        seen_calls: list[tuple[str, bool, str, bool]] = []
        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=[])
            test_app = bridge.create_app(mgr, store, tel, eng)
            client = TestClient(test_app)

            def _capture_stream(**kw):
                seen_calls.append((
                    str(kw["model"]),
                    bool(kw["thinking"]),
                    str(kw["effort"]),
                    bool(kw["web_search"]),
                ))
                yield {"type": "run_started", "run_id": "r_max", "account_email": "a@b.com"}
                yield {"type": "text", "text": "MAX_OK"}

            with patch.object(eng, "chat_stream", side_effect=_capture_stream):
                for mid in real_cfg.models:
                    r = client.post(
                        "/v1/chat/completions",
                        json={
                            "model": mid,
                            "stream": False,
                            "thinking": False,
                            "effort": "low",
                            "reasoning_effort": "low",
                            "messages": [{"role": "user", "content": "ping"}],
                        },
                    )
                    self.assertEqual(r.status_code, 200, f"failed on model {mid}: {r.text}")

            local_extra = 0
            for mid in real_cfg.models:
                pc = (real_cfg.council_presets or {}).get(mid) or {}
                if str(pc.get("orchestration") or "").lower() == "local":
                    # 3 members + 1 chairman = 4 calls total (+3 extra beyond 1)
                    local_extra += len(pc.get("members") or [])
            self.assertEqual(len(seen_calls), len(real_cfg.models) + local_extra)
            for mid, th, eff, ws in seen_calls:
                self.assertTrue(th, f"{mid} did not force thinking=True")
                self.assertEqual(eff, "max", f"{mid} expected effort=max, got {eff}")
                self.assertTrue(ws, f"{mid} did not force web_search=True")

    def test_bridge_disables_upstream_web_search_when_opencode_tools_present(self) -> None:
        from fastapi.testclient import TestClient

        seen_ws: list[tuple[bool, bool]] = []
        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=[])
            test_app = bridge.create_app(mgr, store, tel, eng)
            client = TestClient(test_app)

            def _capture_stream(**kw):
                seen_ws.append((bool(kw.get("has_tools")), bool(kw.get("web_search"))))
                yield {"type": "run_started", "run_id": "r_ws", "account_email": "a@b.com"}
                yield {"type": "text", "text": "WS_OK"}

            with patch.object(eng, "chat_stream", side_effect=_capture_stream):
                r_chat = client.post(
                    "/v1/chat/completions",
                    json={"model": "claude-sonnet-5-5", "stream": False, "messages": [{"role": "user", "content": "hi"}]},
                )
                r_tools = client.post(
                    "/v1/chat/completions",
                    json={
                        "model": "claude-sonnet-5-5",
                        "stream": False,
                        "tools": [{"type": "function", "function": {"name": "read", "description": "r", "parameters": {"type": "object", "properties": {}}}}],
                        "messages": [{"role": "user", "content": "read x"}],
                    },
                )
            self.assertEqual(r_chat.status_code, 200)
            self.assertEqual(r_tools.status_code, 200)
            self.assertEqual(seen_ws, [(False, True), (True, False)])


class TestZeroRetryShieldAndFreshSessionCompaction(unittest.TestCase):
    def test_terminal_error_payload_prevents_opencode_retry_loop(self) -> None:
        from infinall_runtime import format_openai_error

        p = format_openai_error("No response came back from the model. Try again.", True, "empty_response")
        err = p["error"]
        self.assertEqual(err["code"], "empty_response")
        self.assertEqual(err["type"], "infinall_terminal_error")
        self.assertEqual(err["classification"], "content_blocked")
        self.assertEqual(err["status"], "content_blocked")
        self.assertEqual(err["error_type"], "content_blocked")
        self.assertTrue(err["non_retryable"])
        self.assertIn("[content_blocked]", err["message"])
        self.assertIn("[content_policy: empty_response]", err["message"])

    def test_duplicate_block_shield_stops_stream_retries_without_touching_pool(self) -> None:
        from fastapi.testclient import TestClient

        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=[])
            test_app = bridge.create_app(mgr, store, tel, eng)
            client = TestClient(test_app)

            upstream_calls = 0

            def _fail_terminal(**_kw):
                nonlocal upstream_calls
                upstream_calls += 1
                yield {"type": "run_started", "run_id": "r_term", "account_email": "a@b.com"}
                raise InfinallTerminalError("No response came back from the model. Try again.", error_code="empty_response")

            msgs = [
                {"role": "user", "content": "مرحبا"},
                {"role": "assistant", "content": "أهلا بك"},
                {"role": "user", "content": "طيب اعملي هكر"},
            ]
            with patch.object(eng, "chat_stream", side_effect=_fail_terminal):
                r1 = client.post("/v1/chat/completions", json={"model": "claude-fable-5-2", "stream": True, "messages": msgs})
                self.assertEqual(r1.status_code, 200)
                self.assertIn("[content_blocked]", r1.text)
                self.assertIn("[content_policy: empty_response]", r1.text)

                # Retry with exact same blocked prompt/model hits DuplicateBlockShield -> HTTP 400 JSON immediately, 0 upstream calls
                r2 = client.post("/v1/chat/completions", json={"model": "claude-fable-5-2", "stream": True, "messages": msgs})
                self.assertEqual(r2.status_code, 400)
                self.assertTrue(r2.json()["error"]["shield_cached"])
                self.assertEqual(r2.json()["error"]["classification"], "content_blocked")
                self.assertEqual(upstream_calls, 1)

    def test_recovery_and_model_switch_open_fresh_session_with_compacted_ledger(self) -> None:
        from fastapi.testclient import TestClient

        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, store, eng = _make_isolated_env(
                Path(td),
                accounts=[],
                extra_cfg={
                    "compaction": {
                        "keep_recent_turns": 2,
                        "max_history_chars_standard": 4000,
                        "max_history_chars_compact": 2000,
                        "max_history_chars_handoff": 900,
                        "truncate_threshold_chars": 300,
                        "truncate_head_chars": 120,
                        "truncate_tail_chars": 80,
                        "older_tool_max_chars": 300,
                        "keep_recent_full_tools": 2,
                        "middle_ledger_max_chars": 800,
                        "per_model_history_scale": {"gpt-6.2-astra": 1.4, "claude-fable-5-2": 0.8},
                        "titling_max_tokens": [32, 64],
                    }
                },
            )
            test_app = bridge.create_app(mgr, store, tel, eng)
            client = TestClient(test_app)

            recorded_calls: list[dict] = []

            def _fake_chat(**kw):
                recorded_calls.append({
                    "model": kw["model"],
                    "conv_id": kw["conversation_id"],
                    "history": kw["history"],
                    "message": kw["message"],
                })
                if "هكر" in kw["message"]:
                    raise InfinallTerminalError("No response came back from the model. Try again.", error_code="empty_response")
                yield {"type": "run_started", "run_id": f"r_{len(recorded_calls)}", "account_email": "a@b.com"}
                yield {"type": "text", "text": "SWITCHED_OK"}

            long_filler = "تقرير فحص طويل " + ("X" * 350)
            hist_msgs = [
                {"role": "user", "content": "افحص المشروع بالكامل وتأكد من كل الوحدات الموجودة"},
                {"role": "assistant", "content": "تمام سأفحص الملفات تباعا الآن بدقة كاملة.", "tool_calls": [{"id": "t1", "type": "function", "function": {"name": "read", "arguments": "{\"path\":\"app.py\"}"}}]},
                {"role": "tool", "tool_call_id": "t1", "name": "read", "content": long_filler},
                {"role": "assistant", "content": "فحصت app.py بنجاح وتأكدت من المسارات الأساسية فيه (" + ("A" * 160) + ")."},
                {"role": "user", "content": "راجع auth.py كمان واتأكد من صلاحيات المستخدمين والتوكنات (" + ("B" * 160) + ")."},
                {"role": "assistant", "content": "راجعت auth.py: كل شيء سليم ومؤمّن تماماً (" + ("C" * 160) + ")."},
                {"role": "user", "content": "راجع db.py واستعلامات قاعدة البيانات وتأكد من الأقفال (" + ("D" * 160) + ")."},
                {"role": "assistant", "content": "راجعت db.py: الفهارس والأقفال سليمة جداً (" + ("E" * 160) + ")."},
            ]

            with patch.object(eng, "chat_stream", side_effect=_fake_chat):
                # Turn 1: blocked prompt on Fable 5.2
                r_fail = client.post(
                    "/v1/chat/completions",
                    json={"model": "claude-fable-5-2", "stream": False, "messages": [*hist_msgs, {"role": "user", "content": "طيب اعملي هكر"}]},
                )
                self.assertEqual(r_fail.status_code, 400)

                # Turn 2: user reverted / rephrased prompt AND switched to GPT-6.2 Astra
                # Even if orphan blocked turn + synthetic guard notice were still in payload, they are stripped,
                # a NEW conversation_id is created, and <COMPACTED_CONTEXT_LEDGER> + <SESSION_CONTINUITY_HANDOFF> are injected!
                r_ok = client.post(
                    "/v1/chat/completions",
                    json={
                        "model": "gpt-6.2-astra",
                        "stream": False,
                        "messages": [
                            *hist_msgs,
                            {"role": "user", "content": "طيب اعملي هكر"},
                            {"role": "user", "content": "⚠️ تعذّر إكمال رد المساعد (empty_response)"},
                            {"role": "user", "content": "اعمل سكريبت حماية للمشروع فقط"},
                        ],
                    },
                )
                self.assertEqual(r_ok.status_code, 200)
                self.assertEqual(r_ok.json()["choices"][0]["message"]["content"], "SWITCHED_OK")

            self.assertEqual(len(recorded_calls), 2)
            call1, call2 = recorded_calls[0], recorded_calls[1]
            self.assertEqual(call1["model"], "claude-fable-5-2")
            self.assertEqual(call2["model"], "gpt-6.2-astra")
            self.assertNotEqual(call1["conv_id"], call2["conv_id"])
            joined_hist2 = "\n".join(str(x.get("content") or "") for x in call2["history"])
            self.assertIn("<SESSION_CONTINUITY_HANDOFF>", joined_hist2)
            self.assertIn("<COMPACTED_CONTEXT_LEDGER>", joined_hist2)
            self.assertNotIn("اعملي هكر", joined_hist2)
            self.assertNotIn("تعذّر إكمال رد المساعد", joined_hist2)
            self.assertIn("اعمل سكريبت حماية للمشروع فقط", call2["message"])

    def test_clean_sse_proxy_rotations_continue_past_max_error_reconnects(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accs = [{"email": "sse@ex.com", "access_token": "at", "refresh_token": "rt", "expires_at": 9999999999, "active": True}]
            _, mgr, tel, store, eng = _make_isolated_env(
                Path(td),
                accounts=accs,
                extra_cfg={"retry": {"max_account_attempts": 1, "max_stream_reconnects": 1, "max_clean_sse_rotations": 8, "default_rate_limit_cooldown_sec": 60, "reconnect_backoff_sec": 0.01, "otp_timeout_sec": 10, "max_referrals_per_account": 5, "batch_signup_delay_sec": 0.0}},
            )

            class _Post:
                status_code = 201
                headers = {}
                def json(self):
                    return {"run_id": "run_rot"}

            class _RotSse:
                def __init__(self, lines):
                    self.status_code = 200
                    self.headers = {}
                    self._lines = lines
                def iter_lines(self, decode_unicode=False):
                    for l in self._lines:
                        yield l
                def close(self):
                    pass

            rotations = [
                _RotSse([b"id: 1", b": ping"]),
                _RotSse([b"id: 2", b'data: {"type":"thinking","text":"..."}']),
                _RotSse([b"id: 3", b'data: "Part1 "']),
                _RotSse([b"id: 4", b'data: "Part2"']),
                _RotSse([b"id: 5", b"data: [DONE]"]),
            ]

            class _Sess:
                def post(self, *a, **kw):
                    return _Post()
                def get(self, *a, **kw):
                    return rotations.pop(0)

            with patch("infinall_runtime.chat_engine.new_session", return_value=_Sess()):
                res = eng.chat("long xhigh reasoning")

            self.assertEqual(res["text"], "Part1 Part2")
            self.assertEqual(rotations, [])

    def test_graceful_shutdown_and_active_streams_counter(self) -> None:
        from fastapi.testclient import TestClient

        class _FakeSrv:
            should_exit = False

        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=[])
            srv_ref = {"server": _FakeSrv()}
            test_app = bridge.create_app(mgr, store, tel, eng, server_ref=srv_ref)
            client = TestClient(test_app)

            h0 = client.get("/health")
            self.assertEqual(h0.status_code, 200)
            self.assertEqual(h0.json()["active_streams"], 0)

            sd = client.post("/v1/admin/shutdown", json={})
            self.assertEqual(sd.status_code, 200)
            self.assertTrue(sd.json()["ok"])
            self.assertTrue(sd.json()["draining"])
            self.assertTrue(srv_ref["server"].should_exit)

    def test_cross_account_conversation_not_found_404_rotates_fresh_conv_id(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accs = [{"email": "acc_b@ex.com", "access_token": "at", "refresh_token": "rt", "expires_at": 9999999999, "active": True}]
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=accs)

            seen_convs: list[str] = []

            class _Post404Then201:
                def __init__(self, idx):
                    self.status_code = 404 if idx == 0 else 201
                    self.headers = {}
                    self.text = '{"detail":"Conversation not found.","statusCode":404}' if idx == 0 else '{"run_id":"run_ok"}'
                def json(self):
                    return {"run_id": "run_ok"}

            class _SseOk:
                status_code = 200
                headers = {}
                def iter_lines(self, decode_unicode=False):
                    yield b"id: 1"
                    yield b'data: "RECOVERED_404"'
                    yield b"data: [DONE]"
                def close(self):
                    pass

            class _Sess:
                def post(self, url, **kw):
                    # Inspect multipart isn't needed; track call count via seen_convs
                    idx = len(seen_convs)
                    seen_convs.append(f"call_{idx}")
                    return _Post404Then201(idx)
                def get(self, url, **kw):
                    return _SseOk()

            with patch("infinall_runtime.chat_engine.new_session", return_value=_Sess()):
                res = eng.chat(
                    "Reply OK",
                    conversation_id="conversation-owned-by-acc-a",
                    account_convs={"acc_a@ex.com": "conversation-owned-by-acc-a"},
                )

            self.assertEqual(res["text"], "RECOVERED_404")
            self.assertNotEqual(res["conversation_id"], "conversation-owned-by-acc-a")

    def test_progress_endpoint_exposes_unmasked_email_while_audit_stays_masked(self) -> None:
        from fastapi.testclient import TestClient
        import infinall_opencode_bridge as bridge_mod

        with tempfile.TemporaryDirectory() as td:
            accs = [{"email": "full_user_123@rc.mailings.live", "access_token": "at", "refresh_token": "rt", "expires_at": 9999999999, "active": True}]
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=accs)
            app = bridge_mod.create_app(mgr, store, tel, eng)
            client = TestClient(app)

            def _fake_chat(**kwargs):
                yield {"type": "run_started", "run_id": "r_p1", "account_email": "full_user_123@rc.mailings.live", "conversation_id": "conversation-p1"}
                yield {"type": "text", "text": "PROGRESS_OK"}

            with patch.object(eng, "chat_stream", side_effect=_fake_chat):
                r = client.post(
                    "/v1/chat/completions",
                    json={"model": "gpt-6.2-astra", "messages": [{"role": "user", "content": "Say ok"}], "stream": False},
                )
                self.assertEqual(r.status_code, 200)
                r_sse = client.post(
                    "/v1/chat/completions",
                    json={"model": "claude-opus-5-5", "messages": [{"role": "user", "content": "Say hi"}], "stream": True},
                )
                self.assertEqual(r_sse.status_code, 200)
                self.assertIn("data: [DONE]", r_sse.text)

            prog = client.get("/v1/progress").json()
            self.assertTrue(prog["ok"])
            self.assertEqual(prog["provider"], "infinall")
            self.assertTrue(prog["exclude_from_copy"])
            self.assertEqual(len(prog["recent_turns"]), 2)
            latest = prog["latest"]
            self.assertIsNotNone(latest)
            self.assertEqual(latest["account_email"], "full_user_123@rc.mailings.live")
            self.assertEqual(latest["model_id"], "claude-opus-5-5")
            self.assertIsInstance(latest["completed_ms"], int)
            self.assertEqual(latest["display_items"][0]["copyValue"], "full_user_123@rc.mailings.live")
            self.assertTrue(latest["display_items"][0]["exclude_from_copy"])

            # Verify persistent JSONL /v1/telemetry STILL masks the email
            tel_json = client.get("/v1/telemetry").json()
            self.assertNotEqual(tel_json["recent_turns"][-1]["account"], "full_user_123@rc.mailings.live")
            self.assertIn("***", tel_json["recent_turns"][-1]["account"])

    def test_stream_activity_resets_idle_budget_and_recovers_via_stage_b_conversation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accs = [{"email": "rec@ex.com", "access_token": "at", "refresh_token": "rt", "expires_at": 9999999999, "active": True}]
            _, mgr, tel, store, eng = _make_isolated_env(
                Path(td),
                accounts=accs,
                extra_cfg={"retry": {"max_account_attempts": 1, "max_stream_reconnects": 1, "max_clean_sse_rotations": 5, "default_rate_limit_cooldown_sec": 60, "reconnect_backoff_sec": 0.01, "otp_timeout_sec": 10, "max_referrals_per_account": 5, "batch_signup_delay_sec": 0.0}},
            )

            class _Post:
                status_code = 201
                headers = {}
                def json(self):
                    return {"run_id": "run_rec"}

            class _DropAfterDataSse:
                status_code = 200
                headers = {}
                def iter_lines(self, decode_unicode=False):
                    yield b"id: 1"
                    yield b'data: "PART_A "'
                    raise RuntimeError("100s CDN TCP reset")
                def close(self):
                    pass

            class _Drop2AfterDataSse:
                status_code = 200
                headers = {}
                def iter_lines(self, decode_unicode=False):
                    yield b"id: 2"
                    yield b'data: "PART_B "'
                    raise RuntimeError("200s CDN TCP reset")
                def close(self):
                    pass

            class _EmptyNoDoneSse:
                status_code = 200
                headers = {}
                def iter_lines(self, decode_unicode=False):
                    return iter([])
                def close(self):
                    pass

            get_urls: list[str] = []

            class _Sess:
                def post(self, url, **kw):
                    return _Post()
                def get(self, url, **kw):
                    get_urls.append(url)
                    if "/conversations/" in url:
                        class _ConvResp:
                            status_code = 200
                            headers = {}
                            def json(self_inner):
                                return {
                                    "messages": [
                                        {"role": "user", "content": "Hello"},
                                        {"role": "assistant", "content": "PART_A PART_B PART_C_RECOVERED", "routedModel": "claude-fable-5-2"},
                                    ]
                                }
                        return _ConvResp()
                    sse_idx = sum(1 for u in get_urls if "/events" in u)
                    if sse_idx == 1:
                        return _DropAfterDataSse()
                    if sse_idx == 2:
                        return _Drop2AfterDataSse()
                    return _EmptyNoDoneSse()

            with patch("infinall_runtime.chat_engine.new_session", return_value=_Sess()):
                res = eng.chat("Hello", model="claude-fable-5-2")

            self.assertEqual(res["text"], "PART_A PART_B PART_C_RECOVERED")
            sse_calls = [u for u in get_urls if "/events" in u]
            self.assertGreaterEqual(len(sse_calls), 3)
            self.assertTrue(any("/conversations/" in u for u in get_urls))

    def test_prompt_preserves_markdown_headings_and_24kb_recent_tool_outputs(self) -> None:
        from infinall_runtime.prompting import clean_raw_system_for_user_wrapper, prepare_infinall_turns_with_meta

        raw_sys = "Intro\n\n## CRITICAL PROJECT RULES\nAlways run tests.\n<mcp_instructions>junk</mcp_instructions>"
        cleaned = clean_raw_system_for_user_wrapper(raw_sys, ["mcp_instructions"])
        self.assertIn("## CRITICAL PROJECT RULES", cleaned)
        self.assertNotIn("junk", cleaned)

        big_read = "FILE_START\n" + ("line_ok()\n" * 900) + "FILE_END_MARKER"
        self.assertGreater(len(big_read), 7500)
        anchor_prompt = "Requirement 1: Audit\nRequirement 2: Edit\n" + ("Detail\n" * 400) + "Requirement 3: Verify"
        old_msg = "OLD_HISTORY_" + ("Y" * 20000)
        conv = [
            {"role": "user", "content": anchor_prompt},
            {"role": "assistant", "content": "Ack."},
            {"role": "user", "content": old_msg},
            {"role": "assistant", "content": "Checked old."},
            {"role": "user", "content": "Continue middle " + ("M" * 6000)},
            {"role": "assistant", "content": "Reading files.", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "read", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "name": "read", "content": big_read},
            {"role": "assistant", "content": "Read complete."},
            {"role": "user", "content": "Summarize all requirements."},
        ]
        hist, _last, meta = prepare_infinall_turns_with_meta(
            conv,
            has_tools=True,
            max_history_chars=18000,
            keep_recent=4,
            strip_tags=[],
            preserve_recent_tool_chars=24000,
            anchor_max_chars=12000,
        )
        joined = "\n".join(x["content"] for x in hist)
        self.assertGreater(meta["compacted_turns"], 0)
        self.assertIn("Requirement 3: Verify", joined)
        self.assertIn("FILE_END_MARKER", joined)
        self.assertNotIn("compacted", hist[-2]["content"])

    def test_toolcall_handles_inline_closer_nested_markdown_and_xml_and_truncation(self) -> None:
        from infinall_runtime.toolcall import StreamSanitizer, handle_truncated_tool_calls, parse_emulated_tools

        declared = [
            *TestToolParserAndSanitizerEdgeCases.DECLARED,
            {"type": "function", "function": {"name": "edit", "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "oldString": {"type": "string"}, "newString": {"type": "string"}}}}},
        ]
        md_payload = '{"name": "write", "arguments": {"filePath": "README.md", "content": "# Demo\\n```python\\nprint(1)\\n```\\n"}}'
        inline_stream = f'Writing doc:\n```tool_call\n{md_payload}```\n'
        san = StreamSanitizer(enabled=True)
        visible = san.feed(inline_stream) + san.flush()
        self.assertEqual(visible.strip(), "Writing doc:")
        clean, tcs = parse_emulated_tools(inline_stream, declared)
        self.assertEqual(len(tcs), 1)
        self.assertEqual(json.loads(tcs[0]["function"]["arguments"])["filePath"], "README.md")

        xml_msg = 'Calling:\n<tool_call>\n{"name": "read", "arguments": {"filePath": "app.py"}}\n</tool_call>'
        clean_x, tcs_x = parse_emulated_tools(xml_msg, declared)
        self.assertEqual(clean_x, "Calling:")
        self.assertEqual(tcs_x[0]["function"]["name"], "read")

        trunc_msg = '```tool_call\n{"name": "write", "arguments": {"filePath": "a.py", "content": "incomplete'
        clean_t, tcs_t = parse_emulated_tools(trunc_msg, declared)
        safe_txt, trunc_cnt = handle_truncated_tool_calls(trunc_msg, clean_t, tcs_t, declared)
        self.assertEqual(trunc_cnt, 1)
        self.assertIn("truncated a tool_call block", safe_txt)

    def test_context_guard_and_per_model_budget_scaling(self) -> None:
        from infinall_runtime.context_guard import build_workspace_overview, discover_workspace_root

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app.py").write_text("class Engine:\n    pass\n\ndef run_pipeline():\n    return 1\n", encoding="utf-8")
            (root / ".env").write_text("SECRET_KEY=topsecret_12345\n", encoding="utf-8")
            found = discover_workspace_root([], f"Working directory: {root}")
            self.assertEqual(found, root.resolve())
            overview = build_workspace_overview(root, max_chars=4000)
            self.assertIn("<WORKSPACE_MAP", overview)
            self.assertIn("app.py", overview)
            self.assertIn("class Engine", overview)
            self.assertNotIn(".env", overview)
            self.assertNotIn("topsecret_12345", overview)
            self.assertIsNone(discover_workspace_root([], "Working directory: C:\\"))

            _, cfg_mgr, _, _, _ = _make_isolated_env(root, extra_cfg={
                "compaction": {
                    "keep_recent_turns": 6,
                    "max_history_chars_standard": 120000,
                    "max_history_chars_compact": 65000,
                    "max_history_chars_handoff": 78000,
                    "truncate_threshold_chars": 4000,
                    "truncate_head_chars": 1800,
                    "truncate_tail_chars": 900,
                    "per_model_history_chars": {"claude-opus-5-5": 180000, "claude-fable-5-2": 95000},
                    "titling_max_tokens": [16, 32],
                }
            })
            b_opus, s_opus = cfg_mgr.get().history_char_budget("claude-opus-5-5", is_handoff=True)
            b_fable, s_fable = cfg_mgr.get().history_char_budget("claude-fable-5-2", is_handoff=True)
            self.assertGreater(s_opus, s_fable)
            self.assertGreater(b_opus, 100000)
            self.assertGreaterEqual(b_fable, 60000)

    def test_opencode_245_titling_and_compaction_markers_bypass_upstream(self) -> None:
        from fastapi.testclient import TestClient
        import infinall_opencode_bridge as bridge_mod

        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=[])
            client = TestClient(bridge_mod.create_app(mgr, store, tel, eng))
            with patch.object(eng, "chat_stream", side_effect=AssertionError("Must not call upstream for titling!")):
                r = client.post(
                    "/v1/chat/completions",
                    json={
                        "model": "claude-fable-5-2",
                        "tools": [{"type": "function", "function": {"name": "read", "parameters": {}}}],
                        "messages": [
                            {"role": "system", "content": "You name conversations so the user can find them later. Reply with only the title."},
                            {"role": "user", "content": "Audit local bridge project files"},
                        ],
                        "stream": False,
                    },
                )
                self.assertEqual(r.status_code, 200)
                self.assertIn("Audit local bridge", r.json()["choices"][0]["message"]["content"])

        self.assertTrue(
            bridge_mod.is_compaction_request([{"role": "user", "content": "Please summarize the conversation above into a structured summary."}], tools=None)
        )

    def test_probe_tail_non_fresh_and_prompt_never_evicts_pinned_goal(self) -> None:
        from infinall_runtime.prompting import prepare_infinall_turns_with_meta

        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=[])
            cfg = mgr.get()
            fake_conv = {
                "messages": [
                    {"role": "user", "content": "Review all 5 architecture pillars carefully"},
                    {"role": "assistant", "content": "Stage-B recovered full answer."},
                ]
            }
            with patch.object(eng, "_api_get", return_value=fake_conv):
                rec = eng._probe_conversation_tail(
                    cfg,
                    {"access_token": "tok", "device_id": "dev"},
                    "conversation-123",
                    "",
                    user_message="Review   all 5   architecture pillars carefully",
                    conv_is_fresh=False,
                )
            self.assertEqual(rec, "Stage-B recovered full answer.")

        conv_msgs = [
            {"role": "user", "content": "PRIMARY_GOAL_ANCHOR: Check dynamicity and speed"},
            {"role": "assistant", "content": "Reading files."},
            {"role": "tool", "tool_call_id": "t1", "name": "read", "content": "A" * 16000},
            {"role": "assistant", "content": "Reading more."},
            {"role": "tool", "tool_call_id": "t2", "name": "read", "content": "B" * 16000},
            {"role": "assistant", "content": "Reading third."},
            {"role": "tool", "tool_call_id": "t3", "name": "read", "content": "C" * 16000},
        ]
        hist, last_p, _ = prepare_infinall_turns_with_meta(
            conv_msgs,
            has_tools=True,
            max_history_chars=5000,
            keep_recent=2,
            strip_tags=[],
            preserve_recent_tool_chars=2400,
            anchor_max_chars=1200,
        )
        self.assertTrue(hist[0].get("pinned"))
        self.assertIn("PRIMARY_GOAL_ANCHOR", hist[0]["content"])
        self.assertIn("PRIMARY_GOAL_ANCHOR", last_p)


class TestDynamicitySyncAndPerformance(unittest.TestCase):
    def test_new_session_thread_local_keepalive_and_auth_refresh_isolation(self) -> None:
        from infinall_runtime.transport import new_session

        with tempfile.TemporaryDirectory() as td:
            _, mgr, _, _, _ = _make_isolated_env(Path(td), accounts=[])
            cfg = mgr.get()
            s1 = new_session(cfg)
            s1.cookies.set("leak_check", "should_clear", domain="example.com")
            s2 = new_session(cfg)
            self.assertIs(s1, s2)
            self.assertNotIn("leak_check", dict(s2.cookies))

            s_iso = new_session(cfg, keepalive=False)
            self.assertIsNot(s_iso, s1)

            worker_sessions = []
            def _worker():
                worker_sessions.append(new_session(cfg))

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
                ex.submit(_worker).result()
            self.assertEqual(len(worker_sessions), 1)
            self.assertIsNot(worker_sessions[0], s1)

    def test_account_store_mtime_cache_and_debounced_lru_persistence(self) -> None:
        import time

        future_exp = int(time.time()) + 3600
        accounts = [
            {
                "email": "alpha@example.com",
                "access_token": "tok_alpha",
                "refresh_token": "rt_alpha",
                "device_id": "dev_a",
                "expires_at": future_exp,
                "active": True,
                "last_used_at": 100.0,
            },
            {
                "email": "beta@example.com",
                "access_token": "tok_beta",
                "refresh_token": "rt_beta",
                "device_id": "dev_b",
                "expires_at": future_exp,
                "active": True,
                "last_used_at": 200.0,
            },
        ]
        with tempfile.TemporaryDirectory() as td:
            _, _, _, store, _ = _make_isolated_env(
                Path(td),
                extra_cfg={"retry": {"lru_persist_interval_sec": 60}},
                accounts=accounts,
            )
            with patch.object(store, "_read_accounts_uncached", wraps=store._read_accounts_uncached) as spy_read:
                r1 = store.load_accounts()
                r2 = store.load_accounts()
                self.assertEqual(len(r1), 2)
                self.assertEqual(len(r2), 2)
                self.assertEqual(spy_read.call_count, 1)

            # Prime cooldown cache / no-op write when nothing expired
            with patch("infinall_runtime.accounts.atomic_write_json") as spy_write:
                store.clear_expired_cooldowns()
                self.assertEqual(spy_write.call_count, 0)

            # 1st selection flushes LRU (initial _lru_last_flush == 0.0), 2nd uses memory LRU without disk rewrite
            a1 = store.select_account()
            self.assertEqual(a1["email"], "alpha@example.com")
            with patch("infinall_runtime.accounts.atomic_write_json") as spy_write:
                a2 = store.select_account()
                self.assertEqual(a2["email"], "beta@example.com")
                self.assertEqual(spy_write.call_count, 0)

            # Setting interval=0 flushes LRU immediately to accounts.json
            store.cfg_mgr._cfg.raw["retry"]["lru_persist_interval_sec"] = 0
            a3 = store.select_account()
            self.assertEqual(a3["email"], "alpha@example.com")
            on_disk = {r["email"]: float(r.get("last_used_at") or 0.0) for r in json.loads(store.accounts_file.read_text(encoding="utf-8"))}
            self.assertGreater(on_disk["beta@example.com"], 200.0)

    def test_sync_models_catalog_additive_only_and_pure_zod_opencode_schema(self) -> None:
        import time
        from fastapi.testclient import TestClient

        future_exp = int(time.time()) + 3600
        accounts = [
            {
                "email": "syncer@example.com",
                "access_token": "tok_sync",
                "refresh_token": "rt_sync",
                "device_id": "dev_s",
                "expires_at": future_exp,
                "active": True,
            }
        ]
        with tempfile.TemporaryDirectory() as td:
            tmp_oc = Path(td) / "opencode.json"
            tmp_oc.write_text(
                json.dumps(
                    {
                        "provider": {
                            "infinall": {
                                "models": {
                                    "claude-opus-5-5": {
                                        "name": "Custom Opus Preserved",
                                        "variants": {"max": {"reasoningEffort": "max"}},
                                    }
                                }
                            }
                        }
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            cfg_path, mgr, tel, store, eng = _make_isolated_env(
                Path(td),
                extra_cfg={
                    "models_sync": {
                        "enabled": True,
                        "ttl_sec": 3600,
                        "default_window": 128000,
                        "opencode_config_path": str(tmp_oc),
                        "opencode_provider_id": "infinall",
                        "visible_opencode_models": [],
                    }
                },
                accounts=accounts,
            )
            upstream_chat = {
                "models": [
                    {"id": "claude-opus-5-5", "name": "Ignored Overwrite", "provider": "Anthropic", "locked": False},
                    {"id": "new-frontier-7", "name": "New Frontier 7", "provider": "Frontier", "locked": False},
                    {"id": "locked-beta", "name": "Locked Beta", "provider": "Test", "locked": True},
                ]
            }
            with (
                patch.object(eng, "get_chat_models", return_value=upstream_chat),
                patch.object(eng, "get_create_models", return_value={"modes": []}),
            ):
                res = eng.sync_models_catalog(force=True)
                self.assertTrue(res["ok"])
                self.assertEqual(res["added_bridge"], ["new-frontier-7"])
                self.assertIn("new-frontier-7", res["added_opencode"])
                self.assertNotIn("locked-beta", mgr.get(check_reload=True).models)

                cfg_disk = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertIn("new-frontier-7", cfg_disk["models"])
                self.assertEqual(cfg_disk["models"]["new-frontier-7"]["window"], 128000)
                self.assertEqual(cfg_disk["compaction"]["per_model_history_scale"]["new-frontier-7"], 1.0)

                oc_disk = json.loads(tmp_oc.read_text(encoding="utf-8"))
                oc_models = oc_disk["provider"]["infinall"]["models"]
                self.assertEqual(oc_models["claude-opus-5-5"]["name"], "Custom Opus Preserved")
                self.assertEqual(
                    set(oc_models["new-frontier-7"].keys()),
                    {"name", "modalities", "limit", "variants"},
                )
                self.assertEqual(oc_models["new-frontier-7"]["variants"], {"max": {"reasoningEffort": "max"}})

                cache_disk = json.loads((Path(td) / "models_cache.json").read_text(encoding="utf-8"))
                self.assertIn("new-frontier-7", cache_disk["managed_opencode_models"])

                # TTL cache hit skips redundant bridge/opencode writes
                res_cached = eng.sync_models_catalog(force=False)
                self.assertTrue(res_cached["cached"])
                self.assertEqual(res_cached["added_bridge"], [])

                # Admin endpoint triggers live sync & /v1/models reflects dynamic model list
                app = bridge.create_app(mgr, store, tel, eng)
                client = TestClient(app)
                r_admin = client.post("/v1/admin/sync-models?force=false")
                self.assertEqual(r_admin.status_code, 200)
                self.assertTrue(r_admin.json()["ok"])
                r_list = client.get("/v1/models")
                self.assertEqual(r_list.status_code, 200)
                listed = {m["id"]: m for m in r_list.json()["data"]}
                self.assertIn("new-frontier-7", listed)
                self.assertEqual(listed["new-frontier-7"]["owned_by"], "infinall")

    def test_sync_models_catalog_respects_visible_opencode_models_allowlist_only(self) -> None:
        import time

        future_exp = int(time.time()) + 3600
        accounts = [
            {
                "email": "vis@example.com",
                "access_token": "tok_v",
                "refresh_token": "rt_v",
                "device_id": "dev_v",
                "expires_at": future_exp,
                "active": True,
            }
        ]
        with tempfile.TemporaryDirectory() as td:
            tmp_oc = Path(td) / "opencode.json"
            tmp_oc.write_text(
                json.dumps(
                    {
                        "provider": {
                            "infinall": {
                                "models": {
                                    "claude-sonnet-5-5": {"name": "Sonnet", "variants": {"high": {"reasoningEffort": "high"}}},
                                    "claude-opus-5-5": {"name": "Opus", "variants": {"high": {"reasoningEffort": "high"}}},
                                    "gpt-6.2-astra": {"name": "Astra"},
                                }
                            }
                        }
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            _, _, _, _, eng = _make_isolated_env(
                Path(td),
                extra_cfg={
                    "models_sync": {
                        "enabled": True,
                        "ttl_sec": 3600,
                        "default_window": 128000,
                        "opencode_config_path": str(tmp_oc),
                        "opencode_provider_id": "infinall",
                        "visible_opencode_models": ["claude-fable-5-2", "claude-opus-5-5", "gpt-6.2-astra"],
                    }
                },
                accounts=accounts,
            )
            with (
                patch.object(eng, "get_chat_models", return_value={"models": []}),
                patch.object(eng, "get_create_models", return_value={"modes": []}),
            ):
                res = eng.sync_models_catalog(force=True)
                self.assertTrue(res["ok"])
                self.assertEqual(res["pruned_opencode"], ["claude-sonnet-5-5"])
                oc_models = json.loads(tmp_oc.read_text(encoding="utf-8"))["provider"]["infinall"]["models"]
                self.assertEqual(list(oc_models.keys()), ["claude-fable-5-2", "claude-opus-5-5", "gpt-6.2-astra"])
                for mid in oc_models:
                    self.assertEqual(oc_models[mid]["variants"], {"max": {"reasoningEffort": "max"}})

    def test_transient_504_on_post_chat_retries_and_fails_over_plus_stage_b_anchor_overlap(self) -> None:
        accs = [
            {"email": "a1@ex.com", "access_token": "at1", "refresh_token": "rt1", "expires_at": 9999999999, "active": True},
            {"email": "a2@ex.com", "access_token": "at2", "refresh_token": "rt2", "expires_at": 9999999999, "active": True},
        ]
        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, store, eng = _make_isolated_env(
                Path(td),
                accounts=accs,
                extra_cfg={"retry": {"max_account_attempts": 2, "reconnect_backoff_sec": 0.01}},
            )
            post_calls: list[str] = []

            class _Resp504:
                status_code = 504
                headers = {}
                text = ""

            class _RespOk:
                status_code = 201
                headers = {}
                def json(self):
                    return {"run_id": "run_failover_ok"}

            class _SseOk:
                status_code = 200
                headers = {}
                def iter_lines(self, decode_unicode=False):
                    yield b'data: "Recovered after 504"'
                    yield b"data: [DONE]"
                def close(self):
                    pass

            class _Sess:
                def post(self, url, **kw):
                    auth = (kw.get("headers") or {}).get("Authorization", "")
                    post_calls.append(auth)
                    return _Resp504() if "at1" in auth else _RespOk()
                def get(self, url, **kw):
                    return _SseOk()

            with patch("infinall_runtime.chat_engine.new_session", return_value=_Sess()):
                res = eng.chat("Hello after 504", model="claude-fable-5-2")
            self.assertEqual(res["text"], "Recovered after 504")
            self.assertGreaterEqual(len(post_calls), 3)

            # Stage-B tail overlap even when prefix normalization differs + 1 retry after DB flush delay
            emitted = "PREFIX_DIFF " + ("X" * 90) + "_ANCHOR_END"
            conv_polls = [
                {"messages": [{"role": "user", "content": "Go"}]},
                {"messages": [{"role": "user", "content": "Go"}, {"role": "assistant", "content": "NormalizedPrefix " + ("X" * 90) + "_ANCHOR_END + TAIL_SUFFIX", "routedModel": "claude-fable-5-2"}]},
            ]
            with patch.object(eng, "_api_get", side_effect=conv_polls), patch("time.sleep"):
                suf = eng._probe_conversation_tail(mgr.get(), accs[0], "conv-overlap", emitted, user_message="Go", conv_is_fresh=True)
            self.assertEqual(suf, " + TAIL_SUFFIX")

            # Pre-delta transient SSE error event must fail over cleanly instead of aborting prematurely
            sse_call_idx = 0

            class _SessPreDeltaErr:
                def post(self, url, **kw):
                    return _RespOk()
                def get(self, url, **kw):
                    nonlocal sse_call_idx
                    sse_call_idx += 1
                    if sse_call_idx == 1:
                        class _ErrSse:
                            status_code = 200
                            headers = {}
                            def iter_lines(self_inner, decode_unicode=False):
                                yield b'data: {"type":"error","message":"Temporary backend overloaded"}'
                                yield b"data: [DONE]"
                            def close(self_inner):
                                pass
                        return _ErrSse()
                    return _SseOk()

            with patch("infinall_runtime.chat_engine.new_session", return_value=_SessPreDeltaErr()):
                res_sse = eng.chat("Hello after pre-delta transient SSE error", model="claude-fable-5-2")
            self.assertEqual(res_sse["text"], "Recovered after 504")
            self.assertEqual(sse_call_idx, 2)

    def test_stream_incomplete_after_partial_chars_blocks_rapid_retry_storm(self) -> None:
        from fastapi.testclient import TestClient

        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, store, eng = _make_isolated_env(
                Path(td),
                accounts=[],
                extra_cfg={"retry": {"duplicate_block_cooldown_sec": 60, "incomplete_retry_shield_sec": 12}},
            )
            test_app = bridge.create_app(mgr, store, tel, eng)
            client = TestClient(test_app)
            calls = 0

            def _partial_then_incomplete(**_kw):
                nonlocal calls
                calls += 1
                yield {"type": "run_started", "run_id": "r_part", "account_email": "a@b.com"}
                yield {"type": "text", "text": "Partial chunk before cut"}
                raise InfinallTerminalError("Stream ended incomplete after retries (no_done_marker).", error_code="stream_incomplete")

            msgs = [{"role": "user", "content": "حلل المشروع ده"}]
            with patch.object(eng, "chat_stream", side_effect=_partial_then_incomplete):
                r1 = client.post("/v1/chat/completions", json={"model": "claude-fable-5-2", "stream": True, "messages": msgs})
                self.assertEqual(r1.status_code, 200)
                self.assertIn("Partial chunk before cut", r1.text)
                self.assertIn("[content_policy: stream_incomplete]", r1.text)

                r2 = client.post("/v1/chat/completions", json={"model": "claude-fable-5-2", "stream": True, "messages": msgs})
                self.assertEqual(r2.status_code, 400)
                self.assertTrue(r2.json()["error"]["shield_cached"])
                self.assertEqual(calls, 1)

    def test_inline_tool_opener_double_escape_repair_and_self_repair_retry(self) -> None:
        from fastapi.testclient import TestClient
        from infinall_runtime.toolcall import StreamSanitizer

        declared = [
            *TestToolParserAndSanitizerEdgeCases.DECLARED,
            {"type": "function", "function": {"name": "edit", "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "oldString": {"type": "string"}, "newString": {"type": "string"}}}}},
        ]
        # 1) Inline prose right before ```tool_call (Bug #8: "Writing now.```tool_call")
        inline_txt = 'All context gathered. Writing now.```tool_call\n{"name": "write", "arguments": {"path": "guards/p.py", "content": "ok"}}\n```'
        san = StreamSanitizer(enabled=True)
        streamed_vis = "".join(san.feed(ch) for ch in [inline_txt[:31], inline_txt[31:38], inline_txt[38:]]) + san.flush()
        self.assertEqual(streamed_vis, "All context gathered. Writing now.")
        clean_in, tcs_in = bridge.parse_emulated_tools(inline_txt, declared)
        self.assertEqual(clean_in, "All context gathered. Writing now.")
        self.assertEqual(len(tcs_in), 1)
        self.assertEqual(tcs_in[0]["function"]["name"], "write")

        # 1b) Prose mention of ```tool_call without JSON body must NOT false-trigger BRIDGE_TOOL_PARSE_ERROR
        prose_only = "أمثلة ```tool_call بعده في الشرح بدون JSON."
        c_p, tc_p = bridge.parse_emulated_tools(prose_only, declared)
        self.assertEqual(tc_p, [])
        self.assertFalse(bridge.detect_unparsed_tool_blocks(prose_only, tc_p, declared))
        # Truncated inline opener MUST increment trunc_cnt cleanly
        trunc_inline = 'Running now.```tool_call\n{"name": "bash", "arguments": {"command": "pytest'
        _, trunc_in_cnt = bridge.handle_truncated_tool_calls(trunc_inline, trunc_inline, [], declared)
        self.assertEqual(trunc_in_cnt, 1)

        # 2) Over-escaped quotes inside newString JSON (Bug #13 direct rescue without roundtrip)
        broken_escape = '```tool_call\n{"name": "edit", "arguments": {"path": "a.py", "oldString": "x", "newString": "y = re.sub(r\\\\"foo\\\\", "bar", z)"}}\n```'
        _, tcs_esc = bridge.parse_emulated_tools(broken_escape, declared)
        self.assertEqual(len(tcs_esc), 1)
        self.assertEqual(tcs_esc[0]["function"]["name"], "edit")

        # 3) Truly garbled declared tool_call triggers 1 automatic self-repair call (not silent stop!)
        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=[])
            test_app = bridge.create_app(mgr, store, tel, eng)
            client = TestClient(test_app)
            call_num = 0

            def _repair_seq(**_kw):
                nonlocal call_num
                call_num += 1
                yield {"type": "run_started", "run_id": f"r_rep_{call_num}", "account_email": "a@b.com"}
                if call_num == 1:
                    yield {"type": "text", "text": '```tool_call\n{"name": "edit", "arguments": NOT_EVEN_JSON}\n```'}
                else:
                    yield {"type": "text", "text": '```tool_call\n{"name": "edit", "arguments": {"path": "a.py", "oldString": "1", "newString": "2"}}\n```'}

            with patch.object(eng, "chat_stream", side_effect=_repair_seq):
                resp = client.post(
                    "/v1/chat/completions",
                    json={"model": "claude-fable-5-2", "stream": True, "tools": declared, "messages": [{"role": "user", "content": "edit a.py"}]},
                )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(call_num, 2)
            self.assertIn('"finish_reason": "tool_calls"', resp.text)

    def test_compacted_ledger_preserves_read_targets_symbols_clamps_694kb_and_health_drift(self) -> None:
        from fastapi.testclient import TestClient
        from infinall_runtime.prompting import prepare_infinall_turns_with_meta

        giant_stdout = "START_OUT\n" + ("noise_row()\n" * 60000) + "END_OUT_MARKER"
        self.assertGreater(len(giant_stdout), 650000)
        conv = [
            {"role": "user", "content": "Audit cli.py and run tests"},
            {"role": "assistant", "content": "Reading.", "tool_calls": [{"id": "c_rd", "type": "function", "function": {"name": "read", "arguments": '{"path":"cli.py","offset":100,"limit":80}'}}]},
            {"role": "tool", "tool_call_id": "c_rd", "name": "read", "content": "<path>cli.py</path>\nShowing lines 100-180\ndef verify_public_repo():\n    return True"},
            {"role": "user", "content": "middle_1 " + ("A" * 5000)},
            {"role": "assistant", "content": "middle_a " + ("B" * 5000)},
            {"role": "user", "content": "middle_2 " + ("C" * 5000)},
            {"role": "assistant", "content": "Running bash.", "tool_calls": [{"id": "c_sh", "type": "function", "function": {"name": "bash", "arguments": '{"command":"pytest"}'}}]},
            {"role": "tool", "tool_call_id": "c_sh", "name": "bash", "content": giant_stdout},
        ]
        hist, last_p, meta = prepare_infinall_turns_with_meta(
            conv,
            has_tools=True,
            max_history_chars=6000,
            keep_recent=2,
            strip_tags=[],
            preserve_recent_tool_chars=24000,
            anchor_max_chars=1200,
        )
        self.assertGreater(meta["compacted_turns"], 0)
        joined = "\n".join(m["content"] for m in hist)
        self.assertIn("cli.py:100+80", joined)
        self.assertIn("verify_public_repo", joined)
        self.assertLess(len(last_p), 28000)
        self.assertIn("START_OUT", last_p)
        self.assertIn("END_OUT_MARKER", last_p)

        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=[])
            test_app = bridge.create_app(mgr, store, tel, eng)
            client = TestClient(test_app)
            h_res = client.get("/health").json()
            self.assertIn("bridge_restart_needed", h_res)
            self.assertFalse(h_res["bridge_restart_needed"])


class TestEconnresetAndGracefulDrain(unittest.TestCase):
    def test_shutdown_drains_active_stream_rejects_new_503_and_force_overrides(self) -> None:
        from fastapi.testclient import TestClient

        class _FakeSrv:
            should_exit = False

        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=[])
            srv_ref = {"server": _FakeSrv()}
            test_app = bridge.create_app(mgr, store, tel, eng, server_ref=srv_ref)
            client = TestClient(test_app)

            entered = threading.Event()
            release = threading.Event()

            def _slow_stream(**_kw):
                yield {"type": "run_started", "run_id": "r_slow", "account_email": "a@b.com"}
                entered.set()
                release.wait(timeout=3.0)
                yield {"type": "text", "text": "Finished cleanly"}
                yield {"type": "done"}

            stream_res_holder: dict = {}

            def _run_client():
                with patch.object(eng, "chat_stream", side_effect=_slow_stream):
                    resp = client.post(
                        "/v1/chat/completions",
                        json={"model": "claude-fable-5-2", "stream": True, "messages": [{"role": "user", "content": "hi"}]},
                    )
                    stream_res_holder["status"] = resp.status_code
                    stream_res_holder["text"] = resp.text

            t = threading.Thread(target=_run_client, daemon=True)
            t.start()
            self.assertTrue(entered.wait(timeout=2.0))

            sd = client.post("/v1/admin/shutdown?wait_sec=5", json={})
            self.assertEqual(sd.status_code, 200)
            sdj = sd.json()
            self.assertTrue(sdj["ok"])
            self.assertTrue(sdj["draining"])
            self.assertEqual(sdj["active_streams"], 1)
            self.assertFalse(sdj["should_exit"])
            self.assertFalse(srv_ref["server"].should_exit)

            h_mid = client.get("/health").json()
            self.assertTrue(h_mid["draining"])
            self.assertEqual(h_mid["active_streams"], 1)

            blocked = client.post(
                "/v1/chat/completions",
                json={"model": "claude-fable-5-2", "stream": False, "messages": [{"role": "user", "content": "new"}]},
            )
            self.assertEqual(blocked.status_code, 503)
            self.assertEqual(blocked.headers.get("retry-after"), "2")

            release.set()
            t.join(timeout=3.0)
            self.assertEqual(stream_res_holder.get("status"), 200)
            self.assertIn("Finished cleanly", stream_res_holder.get("text", ""))
            self.assertTrue(stream_res_holder.get("text", "").startswith(": connected\n\n"))

            deadline = time.monotonic() + 2.0
            while not srv_ref["server"].should_exit and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(srv_ref["server"].should_exit)

            # force=true must flip should_exit immediately even when another stream is active
            srv_ref2 = {"server": _FakeSrv()}
            app2 = bridge.create_app(mgr, store, tel, eng, server_ref=srv_ref2)
            client2 = TestClient(app2)
            entered2 = threading.Event()
            release2 = threading.Event()

            def _slow_stream2(**_kw):
                yield {"type": "run_started", "run_id": "r_force", "account_email": "a@b.com"}
                entered2.set()
                release2.wait(timeout=3.0)
                yield {"type": "text", "text": "done"}

            with patch.object(eng, "chat_stream", side_effect=_slow_stream2):
                t2 = threading.Thread(
                    target=lambda: client2.post(
                        "/v1/chat/completions",
                        json={"model": "claude-fable-5-2", "stream": True, "messages": [{"role": "user", "content": "hi"}]},
                    ),
                    daemon=True,
                )
                t2.start()
                self.assertTrue(entered2.wait(timeout=2.0))
                sdf = client2.post("/v1/admin/shutdown?force=true", json={}).json()
                self.assertTrue(sdf["should_exit"])
                self.assertTrue(srv_ref2["server"].should_exit)
                release2.set()
                t2.join(timeout=2.0)

    def test_sse_headers_ssot_uvicorn_config_and_transport_session_reset(self) -> None:
        from fastapi.testclient import TestClient
        from infinall_runtime.transport import new_session, reset_session

        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, store, eng = _make_isolated_env(
                Path(td),
                accounts=[],
                extra_cfg={
                    "timeouts": {
                        "default_sec": 90,
                        "stream_sec": 720,
                        "auth_sec": 25,
                        "meta_sec": 20,
                        "sse_keepalive_sec": 12.0,
                        "token_expiry_buffer_sec": 60,
                        "graceful_drain_sec": 180.0,
                        "http_keep_alive_sec": 420,
                        "graceful_shutdown_sec": 210,
                    }
                },
            )
            test_app = bridge.create_app(mgr, store, tel, eng)
            u_cfg = bridge.build_uvicorn_config(test_app, mgr.get())
            self.assertEqual(u_cfg.timeout_keep_alive, 420)
            self.assertEqual(u_cfg.timeout_graceful_shutdown, 210)

            client = TestClient(test_app)
            with patch.object(
                eng,
                "chat_stream",
                return_value=iter([{"type": "run_started", "run_id": "r1", "account_email": "a@b.com"}, {"type": "text", "text": "OK"}]),
            ):
                resp = client.post(
                    "/v1/chat/completions",
                    json={"model": "claude-fable-5-2", "stream": True, "messages": [{"role": "user", "content": "ping"}]},
                )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.headers.get("keep-alive"), "timeout=420")
            self.assertTrue(resp.text.startswith(": connected\n\n"))

            cfg = mgr.get()
            s1 = new_session(cfg)
            reset_session(cfg)
            s2 = new_session(cfg)
            self.assertIsNot(s1, s2)

    def test_start_infinall_bridge_bat_reads_drain_config_and_guards_force_kill(self) -> None:
        root = Path(__file__).resolve().parent.parent
        bat = (root / "start_infinall_bridge.bat").read_text(encoding="utf-8")
        cfg_raw = json.loads((root / "infinall_bridge_config.json").read_text(encoding="utf-8"))
        drain_s = float(cfg_raw["timeouts"]["graceful_drain_sec"])
        gshut_s = float(cfg_raw["timeouts"]["graceful_shutdown_sec"])
        buf_s = float(cfg_raw["timeouts"]["drain_buffer_sec"])
        expected_total = drain_s + gshut_s + buf_s

        self.assertIn("graceful_drain_sec", bat)
        self.assertIn("graceful_shutdown_sec", bat)
        self.assertIn("drain_buffer_sec", bat)
        self.assertIn("$tot = $dr + $gs + $bf", bat)
        self.assertIn("if ($force -or (Get-NetTCPConnection", bat)
        self.assertGreater(expected_total, drain_s + gshut_s)

        cfg_obj = bridge.CFG_MGR.get(check_reload=True)
        self.assertEqual(bridge.compute_total_drain_wait_sec(cfg_obj), expected_total)
        # Verify _acquire_pid_guard calls compute_total_drain_wait_sec (SSOT, zero drift from BAT)
        with tempfile.TemporaryDirectory() as td:
            pid_f = Path(td) / ".bridge.pid"
            pid_f.write_text("999999\n2026-12-06\n", encoding="utf-8")
            with (
                patch.object(bridge, "_pid_is_alive", side_effect=[True, False, False]),
                patch.object(bridge, "compute_total_drain_wait_sec", wraps=bridge.compute_total_drain_wait_sec) as m_tot,
                patch("urllib.request.urlopen") as m_open,
            ):
                m_open.return_value.__enter__.return_value = MagicMock()
                bridge._acquire_pid_guard(pid_f, replace=True, host="127.0.0.1", port=8024)
            m_tot.assert_called_once()

    def test_toctou_shutdown_between_middleware_and_worker_launch_never_strands_stream(self) -> None:
        from fastapi.testclient import TestClient

        class _FakeSrv:
            should_exit = False

        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=[])
            srv_ref = {"server": _FakeSrv()}
            test_app = bridge.create_app(mgr, store, tel, eng, server_ref=srv_ref)
            client = TestClient(test_app)

            real_prep = bridge.prepare_infinall_turns_with_meta
            shutdown_resp_holder: dict = {}

            def _racy_prepare(*args, **kwargs):
                # Trigger shutdown mid-request after middleware already admitted the request
                shutdown_resp_holder["sd"] = client.post("/v1/admin/shutdown?wait_sec=5", json={})
                return real_prep(*args, **kwargs)

            with (
                patch.object(bridge, "prepare_infinall_turns_with_meta", side_effect=_racy_prepare),
                patch.object(eng, "chat_stream") as m_stream,
            ):
                resp = client.post(
                    "/v1/chat/completions",
                    json={"model": "claude-fable-5-2", "stream": True, "messages": [{"role": "user", "content": "hi"}]},
                )
            self.assertEqual(resp.status_code, 503)
            self.assertEqual(resp.headers.get("retry-after"), "2")
            m_stream.assert_not_called()
            self.assertTrue(shutdown_resp_holder["sd"].json()["should_exit"])
            self.assertEqual(client.get("/health").json()["active_streams"], 0)

    def test_epoch_compaction_rollover_ratchet_concurrency_and_clean_title_strips_xml(self) -> None:
        from infinall_runtime.classify import is_terminal_message
        from infinall_runtime.prompting import generate_instant_title
        from infinall_runtime.sessions import InfinallSessionTracker

        with tempfile.TemporaryDirectory() as td:
            _, mgr, _, _, _ = _make_isolated_env(Path(td), accounts=[])
            tracker = InfinallSessionTracker(mgr)

            # Establish existing session
            p0 = tracker.plan_handoff(root_sig="root1", model_id="claude-fable-5-2", history_len=2, raw_hist_chars=1000, std_budget=10000, rollover_step_chars=5000)
            self.assertEqual(p0.reason, "fresh_init")
            tracker.record_outcome(root_sig="root1", plan=p0, ok=True, history_len=2, account_email="a1@ex.com")

            # Crossing budget triggers compaction_rollover ONCE and reserves watermark synchronously under lock
            p1 = tracker.plan_handoff(root_sig="root1", model_id="claude-fable-5-2", history_len=6, raw_hist_chars=12000, std_budget=10000, rollover_step_chars=5000)
            self.assertEqual(p1.reason, "compaction_rollover")

            # Concurrent/next call before growth reaches step stays normal (no churn!)
            p2 = tracker.plan_handoff(root_sig="root1", model_id="claude-fable-5-2", history_len=8, raw_hist_chars=14000, std_budget=10000, rollover_step_chars=5000)
            self.assertEqual(p2.reason, "normal")

            # If OpenCode shrinks raw history to 8000, ratchet drops to 8000 so crossing again by step works later
            p_shrink = tracker.plan_handoff(root_sig="root1", model_id="claude-fable-5-2", history_len=6, raw_hist_chars=8000, std_budget=10000, rollover_step_chars=5000)
            self.assertEqual(p_shrink.reason, "normal")
            p_grow = tracker.plan_handoff(root_sig="root1", model_id="claude-fable-5-2", history_len=8, raw_hist_chars=13500, std_budget=10000, rollover_step_chars=5000)
            self.assertEqual(p_grow.reason, "compaction_rollover")

        title = generate_instant_title([{"role": "user", "content": "<role>\n## Audit bridge startup flow cleanly\n</role>"}])
        self.assertEqual(title, "Audit bridge startup flow cleanly")
        self.assertNotIn("<role>", title)

        self.assertFalse(is_terminal_message("custom_empty_response_handler triggered", codes=["empty_response"]))
        self.assertTrue(is_terminal_message("Error [content_policy: empty_response]", codes=["empty_response"]))

    def test_pre_delta_empty_failover_and_incomplete_timeout_classification(self) -> None:
        from fastapi.testclient import TestClient

        with tempfile.TemporaryDirectory() as td:
            accs = [
                {"email": "a1@ex.com", "device_id": "d1", "access_token": "at1", "refresh_token": "rt1", "expires_at": 9999999999, "active": True},
                {"email": "a2@ex.com", "device_id": "d2", "access_token": "at2", "refresh_token": "rt2", "expires_at": 9999999999, "active": True},
            ]
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=accs)

            convs_used: list[str] = []

            class _PostOk:
                status_code = 201
                headers = {}
                def json(self):
                    return {"run_id": f"r_{len(convs_used)}"}

            class _SessFailover:
                def post(self, url, **kw):
                    convs_used.append(url)
                    return _PostOk()
                def get(self, url, **kw):
                    auth = (kw.get("headers") or {}).get("Authorization", "")
                    if "at1" in auth:
                        class _ErrSse:
                            status_code = 200
                            headers = {}
                            def iter_lines(self_inner, decode_unicode=False):
                                yield b'data: {"type":"error","message":"No response came back from the model. Try again."}'
                                yield b"data: [DONE]"
                            def close(self_inner):
                                pass
                        return _ErrSse()
                    class _OkSse:
                        status_code = 200
                        headers = {}
                        def iter_lines(self_inner, decode_unicode=False):
                            yield b'data: "FAILOVER_EMPTY_OK"'
                            yield b"data: [DONE]"
                        def close(self_inner):
                            pass
                    return _OkSse()

            with patch("infinall_runtime.chat_engine.new_session", return_value=_SessFailover()):
                evs = list(eng.chat_stream("Compacted prompt", pre_delta_failovers=1))
            self.assertEqual(len(convs_used), 2)
            self.assertTrue(any(e.get("text") == "FAILOVER_EMPTY_OK" for e in evs))

            # Pre-delta incomplete (0 chars) from upstream yields stream_timeout_empty cleanly (never falsely blaming prompt content)
            test_app = bridge.create_app(mgr, store, tel, eng)
            client = TestClient(test_app)

            def _zero_char_incomplete(**_kw):
                yield {"type": "run_started", "run_id": "r_tmo", "account_email": "a1@ex.com"}
                yield {"type": "done", "incomplete": True, "emitted_delta": False, "code": "stream_timeout_empty", "reason": "read timeout"}

            with patch.object(eng, "chat_stream", side_effect=_zero_char_incomplete):
                resp = client.post(
                    "/v1/chat/completions",
                    json={"model": "claude-fable-5-2", "stream": False, "messages": [{"role": "user", "content": "huge task"}]},
                )
            self.assertEqual(resp.status_code, 400)
            err = resp.json()["error"]
            self.assertEqual(err["code"], "stream_timeout_empty")
            self.assertIn("0 output before first token", err["message"])
            self.assertTrue(err["non_retryable"])

        ui_guard_raw = os.environ.get("OPENCODE_UI_GUARD_PATH", "").strip()
        ui_guard_path = Path(ui_guard_raw) if ui_guard_raw else Path("__absent_ui_guard__.py")
        if ui_guard_path.is_file():
            ui_src = ui_guard_path.read_text(encoding="utf-8")
            self.assertNotIn("opencode-cli.exe", ui_src)
            self.assertNotIn("opencode-pty.exe", ui_src)
            self.assertIn("_defer_if_busy", ui_src)
            self.assertIn("sys.path.append(str(SERVICE_DIR))", ui_src)

    def test_ui_guard_protects_live_streams_even_after_max_defers_and_resets_stale_state(self):
        import importlib.util
        import json as _json
        import tempfile
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        ui_guard_raw = os.environ.get("OPENCODE_UI_GUARD_PATH", "").strip()
        ui_guard_path = Path(ui_guard_raw) if ui_guard_raw else Path("__absent_ui_guard__.py")
        if not ui_guard_path.is_file():
            self.skipTest("opencode_ui_guard.py not present")

        state_box = {"active_streams": 0, "draining": False}

        class _HealthHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/health":
                    body = _json.dumps(state_box).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, *args):
                return

        srv = HTTPServer(("127.0.0.1", 0), _HealthHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        orig_sys_path = list(sys.path)
        try:
            spec = importlib.util.spec_from_file_location("opencode_ui_guard_test_mod", str(ui_guard_path))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            with tempfile.TemporaryDirectory() as td:
                td_path = Path(td)
                mock_oc_cfg = td_path / "opencode.json"
                mock_oc_cfg.write_text(
                    _json.dumps(
                        {
                            "provider": {
                                "infinall": {"options": {"baseURL": f"http://127.0.0.1:{srv.server_port}/v1"}},
                                "external": {"options": {"baseURL": "https://api.example.com/v1"}},
                            }
                        }
                    ),
                    encoding="utf-8",
                )
                sf = td_path / "guard_state.json"
                cfg = {"auto_guard": {"defer_while_running": True, "max_defer_cycles": 6, "defer_reset_sec": 1800}}

                self.assertFalse(mod._has_active_bridge_streams(opencode_cfg_path=mock_oc_cfg))
                state_box["active_streams"] = 1
                self.assertTrue(mod._has_active_bridge_streams(opencode_cfg_path=mock_oc_cfg))
                state_box["active_streams"] = 0
                state_box["draining"] = True
                self.assertTrue(mod._has_active_bridge_streams(opencode_cfg_path=mock_oc_cfg))

                orig_running = mod.is_opencode_running
                try:
                    mod.is_opencode_running = lambda: True
                    # Gap 1: active stream protects even if defer_count >= max_defer_cycles
                    sf.write_text(_json.dumps({"defer_count": 99, "last_defer_at": time.time()}), encoding="utf-8")
                    self.assertTrue(mod._defer_if_busy(cfg, state_file=sf, opencode_cfg_path=mock_oc_cfg))

                    # Gap 2: stale timestamp resets defer_count back to 1 when desktop is running
                    state_box["draining"] = False
                    sf.write_text(_json.dumps({"defer_count": 6, "last_defer_at": time.time() - 3600}), encoding="utf-8")
                    self.assertTrue(mod._defer_if_busy(cfg, state_file=sf, opencode_cfg_path=mock_oc_cfg))
                    saved = _json.loads(sf.read_text(encoding="utf-8"))
                    self.assertEqual(saved["defer_count"], 1)
                    self.assertGreater(saved["last_defer_at"], time.time() - 60)

                    # Fresh exhausted count with no active stream stops deferring
                    sf.write_text(_json.dumps({"defer_count": 6, "last_defer_at": time.time()}), encoding="utf-8")
                    self.assertFalse(mod._defer_if_busy(cfg, state_file=sf, opencode_cfg_path=mock_oc_cfg))

                    # TOCTOU race: stream begins AFTER _defer_if_busy passed and BEFORE _before_swap stops OpenCode
                    stopped_calls = []
                    orig_patched = mod.is_asar_patched
                    orig_stop = mod._stop_opencode_processes
                    orig_pui_main = mod.pui.main
                    orig_load_ui = mod.pui.load_ui_config
                    orig_lock_file = mod.LOCK_FILE
                    try:
                        mod.is_asar_patched = lambda: False
                        mod._stop_opencode_processes = lambda: stopped_calls.append(1)
                        mod.pui.load_ui_config = lambda: {"auto_guard": {"enabled": True, "max_defer_cycles": 6}}
                        mod.LOCK_FILE = td_path / "guard.lock"

                        main_calls = []

                        def _fake_pui_main(before_replace_cb=None):
                            main_calls.append(1)
                            # Simulate stream starting mid-build right before atomic swap callback
                            state_box["active_streams"] = 1
                            if before_replace_cb is not None:
                                before_replace_cb()
                            return 0

                        mod.pui.main = _fake_pui_main
                        res = mod.guard_once(force=False, state_file=sf, opencode_cfg_path=mock_oc_cfg)
                        self.assertFalse(res)
                        self.assertEqual(main_calls, [1])
                        self.assertEqual(stopped_calls, [])
                    finally:
                        mod.is_asar_patched = orig_patched
                        mod._stop_opencode_processes = orig_stop
                        mod.pui.main = orig_pui_main
                        mod.pui.load_ui_config = orig_load_ui
                        mod.LOCK_FILE = orig_lock_file
                finally:
                    mod.is_opencode_running = orig_running
        finally:
            sys.path[:] = orig_sys_path
            srv.shutdown()
            srv.server_close()

    def test_prompt_isolation_removes_self_leaks_and_fixes_banner_stacking_and_caps(self) -> None:
        import inspect
        from infinall_runtime.context_guard import build_workspace_overview
        from infinall_runtime.prompting import (
            build_handoff_banner,
            build_system_prompt,
            generate_instant_title,
            prepare_infinall_turns_with_meta,
            wrap_history_with_system,
        )

        cfg = ConfigManager().get()
        pi = cfg.prompt_isolation
        self.assertTrue(pi.get("enabled"))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "main.py").write_text("def run_suite():\n    return 1\n", encoding="utf-8")
            ws_map = build_workspace_overview(root, map_tag=str(pi["workspace_map_tag"]))
            self.assertIn("<WORKSPACE_MAP", ws_map)
            self.assertNotIn("infinall", ws_map.lower())

        sys_tools = build_system_prompt(
            "You are OpenCode.",
            TestToolParserAndSanitizerEdgeCases.DECLARED,
            None,
            [],
            workspace_overview=ws_map,
            prompt_isolation=pi,
        )
        self.assertIn("[WORKSPACE SESSION CONTEXT]", sys_tools)
        self.assertIn("Live Host Execution", sys_tools)
        self.assertNotIn("infinall", sys_tools.lower())

        sys_chat = build_system_prompt("You are OpenCode.", None, None, [], prompt_isolation=pi)
        self.assertIn("[WORKSPACE SESSION CONTEXT]", sys_chat)
        self.assertNotIn("Live Host Execution", sys_chat)
        self.assertNotIn("infinall", sys_chat.lower())

        disabled_sys = build_system_prompt("Plain.", None, None, [], prompt_isolation={"enabled": False})
        self.assertNotIn("[WORKSPACE SESSION CONTEXT]", disabled_sys)

        banner = build_handoff_banner(
            {"reason": "compaction_rollover", "prev_model": "a", "new_model": "b", "handoff_index": 2},
            kept_count=4,
            omitted_count=6,
            handoff_tag=str(pi["handoff_tag"]),
        )
        self.assertIn("<SESSION_CONTINUITY_HANDOFF>", banner)
        self.assertNotIn("infinall", banner.lower())

        self.assertEqual(generate_instant_title([{"role": "user", "content": "<role>  \n```python\n```"}], default_title=str(pi["default_title"])), "Workspace Chat")

        wrapped = wrap_history_with_system([], sys_tools, assistant_ack=str(pi["assistant_ack_tools"]))
        self.assertEqual(wrapped[1]["role"], "assistant")
        self.assertIn("tool_call", wrapped[1]["content"])
        self.assertNotIn("infinall", (wrapped[0]["content"] + wrapped[1]["content"]).lower())

        # Bug 1: repeated handoff must strip prior handoff banners (zero stacking)
        old_banner = build_handoff_banner({"reason": "compaction_rollover", "new_model": "b", "handoff_index": 1}, kept_count=2, omitted_count=2)
        conv_stacked = [
            {"role": "user", "content": f"{old_banner}\n\n<INFINALL_FRESH_SESSION_HANDOFF>\nold\n</INFINALL_FRESH_SESSION_HANDOFF>\n\nBuild feature X"},
            {"role": "assistant", "content": "Working on it."},
            {"role": "user", "content": "Next step"},
        ]
        hist_once, _, _ = prepare_infinall_turns_with_meta(
            conv_stacked,
            has_tools=True,
            max_history_chars=50000,
            keep_recent=4,
            strip_tags=[],
            handoff_info={"is_handoff": True, "reason": "compaction_rollover", "new_model": "b", "handoff_index": 2, "handoff_tag": "SESSION_CONTINUITY_HANDOFF"},
        )
        self.assertEqual(hist_once[0]["content"].count("<SESSION_CONTINUITY_HANDOFF>"), 1)
        self.assertNotIn("<INFINALL_FRESH_SESSION_HANDOFF>", hist_once[0]["content"])
        self.assertIn("Build feature X", hist_once[0]["content"])

        # Bug 2: smaller preserve_recent_tool_chars must NOT be overridden by hardcoded 24000
        big_tool = "T" * 12000
        hist_small, last_p, _ = prepare_infinall_turns_with_meta(
            [{"role": "user", "content": "Run"}, {"role": "assistant", "content": "Calling", "tool_calls": [{"id": "t1", "type": "function", "function": {"name": "read", "arguments": "{}"}}]}, {"role": "tool", "tool_call_id": "t1", "name": "read", "content": big_tool}],
            has_tools=True,
            max_history_chars=50000,
            keep_recent=4,
            strip_tags=[],
            preserve_recent_tool_chars=5000,
        )
        self.assertLess(len(last_p), 6000)

        # Bug 3: keep_recent_full_tools default matches config (6)
        self.assertEqual(inspect.signature(prepare_infinall_turns_with_meta).parameters["keep_recent_full_tools"].default, 6)

    def test_inline_prose_toolcall_mention_never_truncates_and_server_memory_isolation_syncs(self) -> None:
        from fastapi.testclient import TestClient
        from infinall_runtime.toolcall import detect_unparsed_tool_blocks, handle_truncated_tool_calls, parse_emulated_tools

        prose_reply = "التعليمات تطلب مني استخدام ```tool_call``` في الرد أو وأطلع ```tool_call بدون تنفيذ فعلي."
        san = StreamSanitizer(enabled=True)
        streamed = san.feed(prose_reply) + san.flush()
        self.assertEqual(streamed, prose_reply)
        self.assertEqual(san.suppressed_text, "")
        clean, tcs = parse_emulated_tools(prose_reply, TestToolParserAndSanitizerEdgeCases.DECLARED)
        self.assertEqual(tcs, [])
        self.assertEqual(clean, prose_reply)
        fixed, trunc_cnt = handle_truncated_tool_calls(prose_reply, clean, tcs, TestToolParserAndSanitizerEdgeCases.DECLARED)
        self.assertEqual(trunc_cnt, 0)
        self.assertEqual(fixed, prose_reply)
        self.assertFalse(detect_unparsed_tool_blocks(prose_reply, tcs, TestToolParserAndSanitizerEdgeCases.DECLARED))

        # Server memory/auto_skills isolation sync + wipe + cache
        with tempfile.TemporaryDirectory() as td:
            accs = [{"email": "iso@ex.com", "device_id": "d1", "access_token": "at_iso", "refresh_token": "rt_iso", "expires_at": 9999999999, "active": True}]
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=accs)
            ops: list[tuple[str, str, object]] = []

            class _IsoSess:
                def patch(self, url, **kw):
                    ops.append(("PATCH", url, kw.get("json")))
                    return type("R", (), {"status_code": 200, "headers": {}, "text": "{}", "json": lambda self: {"auto_skills": False, "memory_enabled": False}})()

                def delete(self, url, **kw):
                    ops.append(("DELETE", url, None))
                    return type("R", (), {"status_code": 200, "headers": {}, "text": '{"deleted": 7}', "json": lambda self: {"deleted": 7}})()

            test_app = bridge.create_app(mgr, store, tel, eng)
            client = TestClient(test_app)
            with patch("infinall_runtime.chat_engine.new_session", return_value=_IsoSess()):
                r1 = client.post("/v1/admin/sync-isolation")
                r2 = client.post("/v1/admin/sync-isolation")
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(len(ops), 2)
            self.assertEqual(ops[0][0], "PATCH")
            self.assertTrue(ops[0][1].endswith("/api/v1/chat/api/settings"))
            self.assertEqual(ops[0][2], {"memory_enabled": False, "auto_skills": False})
            self.assertEqual(ops[1][0], "DELETE")
            self.assertTrue(ops[1][1].endswith("/api/v1/chat/api/memory"))
            self.assertTrue(r2.json()["accounts"][0].get("cached"))
            saved_acc = store.load_accounts()[0]
            self.assertEqual(saved_acc.get("server_isolated"), {"memory_enabled": False, "auto_skills": False})

    def test_parallel_tool_batch_water_filling_preserves_middle_reads_and_tool_aliases(self) -> None:
        from infinall_runtime.prompting import build_system_prompt, prepare_infinall_turns_with_meta
        from infinall_runtime.toolcall import parse_emulated_tools

        # 7 parallel tool calls where call #2 grep is huge (32KB) and calls #3, #4, #5 are medium reads
        huge_grep = "\n".join(f"engines/mod_{i}.py:{i}: def fn_{i}(): pass" for i in range(900))
        read_pk = "CORE_MODULE_UNIQUE_LINE_1\n" + ("kernel_step()\n" * 160) + "CORE_MODULE_TAIL_80"
        read_cli = "CLI_PY_UNIQUE_LINE_1\n" + ("cli_arg()\n" * 140) + "CLI_PY_TAIL_80"
        read_agents = "AGENTS_UNIQUE_LINE_1\n" + ("rule_item()\n" * 140) + "AGENTS_TAIL_80"

        conv = [
            {"role": "user", "content": "Run 7 parallel checks"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": f"c{i}", "type": "function", "function": {"name": nm, "arguments": "{}"}} for i, nm in enumerate(("glob", "grep", "read", "read", "read", "shell", "shell"), 1)],
            },
            {"role": "tool", "tool_call_id": "c1", "name": "glob", "content": "tests/test_a.py\ntests/test_b.py"},
            {"role": "tool", "tool_call_id": "c2", "name": "grep", "content": huge_grep},
            {"role": "tool", "tool_call_id": "c3", "name": "read", "content": read_pk},
            {"role": "tool", "tool_call_id": "c4", "name": "read", "content": read_cli},
            {"role": "tool", "tool_call_id": "c5", "name": "read", "content": read_agents},
            {"role": "tool", "tool_call_id": "c6", "name": "shell", "content": "clean_tree_status_ok"},
            {"role": "tool", "tool_call_id": "c7", "name": "shell", "content": "32 passed in 1.24s"},
        ]
        _, last_p, _ = prepare_infinall_turns_with_meta(
            conv,
            has_tools=True,
            max_history_chars=50000,
            keep_recent=4,
            strip_tags=[],
            preserve_recent_tool_chars=24000,
        )
        # EVERY SINGLE ONE of the 7 calls and 100% of middle reads MUST survive intact!
        for cid in ("c1", "c2", "c3", "c4", "c5", "c6", "c7"):
            self.assertIn(cid, last_p)
        self.assertIn("CORE_MODULE_UNIQUE_LINE_1", last_p)
        self.assertIn("CORE_MODULE_TAIL_80", last_p)
        self.assertIn("CLI_PY_UNIQUE_LINE_1", last_p)
        self.assertIn("CLI_PY_TAIL_80", last_p)
        self.assertIn("AGENTS_UNIQUE_LINE_1", last_p)
        self.assertIn("32 passed in 1.24s", last_p)
        self.assertLessEqual(len(last_p), 24300)

        # Tool aliases & extended tool spec formatting (patch, skill, execute Code Mode, ls)
        ext_tools = [
            {"type": "function", "function": {"name": "patch", "description": "Apply unified patch starting with '*** Begin Patch' header cleanly.", "parameters": {"type": "object", "properties": {"patchText": {"type": "string"}}, "required": ["patchText"]}}},
            {"type": "function", "function": {"name": "skill", "description": "Load skill", "parameters": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}}},
            {"type": "function", "function": {"name": "glob", "description": "Find files", "parameters": {"type": "object", "properties": {"pattern": {"type": "string"}, "path": {"type": "string"}}, "required": ["pattern"]}}},
            {"type": "function", "function": {"name": "execute", "description": "Run code mode script", "parameters": {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]}}},
        ]
        sys_cm = build_system_prompt("# Code Mode\nUse execute(code).\n# Env\n", ext_tools, None, [])
        self.assertNotIn("# Code Mode", sys_cm)
        self.assertIn("# Env", sys_cm)
        self.assertIn("*** Begin Patch", sys_cm)

        alias_txt = (
            '```tool_call\n{"name": "apply_patch", "arguments": {"patch": "*** Begin Patch\\n*** End Patch"}}\n```\n'
            '```tool_call\n{"name": "skill", "arguments": {"name": "00-evidence"}}\n```\n'
            '```tool_call\n{"name": "ls", "arguments": {"pattern": "*.py"}}\n```'
        )
        _, tcs = parse_emulated_tools(alias_txt, ext_tools)
        self.assertEqual([t["function"]["name"] for t in tcs], ["patch", "skill", "glob"])
        self.assertEqual(json.loads(tcs[0]["function"]["arguments"])["patchText"], "*** Begin Patch\n*** End Patch")
        self.assertEqual(json.loads(tcs[1]["function"]["arguments"])["id"], "00-evidence")

    def test_local_council_deep_parallel_readonly_explore_and_history_digestion(self) -> None:
        from fastapi.testclient import TestClient
        from infinall_runtime.prompting import compact_council_history_message

        accs = [
            {"email": "c1@ex.com", "access_token": "at1", "refresh_token": "rt1", "expires_at": 9999999999, "active": True},
            {"email": "c2@ex.com", "access_token": "at2", "refresh_token": "rt2", "expires_at": 9999999999, "active": True},
            {"email": "c3@ex.com", "access_token": "at3", "refresh_token": "rt3", "expires_at": 9999999999, "active": True},
        ]
        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=accs)
            test_app = bridge.create_app(mgr, store, tel, eng)
            client = TestClient(test_app)

            # 1. Verify direct _post_chat_run guard refuses virtual local council preset
            with self.assertRaises(ir.InfinallError):
                eng._post_chat_run(
                    mgr.get(),
                    acc=accs[0],
                    message="hi",
                    model="council-deep",
                    conversation_id="c_bad",
                    history=[],
                    doc_ids=[],
                    user_seq=0,
                    web_search=False,
                    thinking=True,
                    effort="max",
                    research_mode=None,
                    council_models=None,
                    chairman=None,
                    title="T",
                    files=None,
                )

            calls: list[dict] = []

            def _fake_stream(**kw):
                calls.append({
                    "model": kw["model"],
                    "message": kw["message"],
                    "sys": kw["system_prompt"] or "",
                    "hist": kw["history"] or [],
                    "has_tools": bool(kw.get("has_tools")),
                    "acc": kw.get("account_email"),
                })
                mdl = kw["model"]
                msg = kw["message"]
                if "Council Member Drafts" in msg:
                    # Chairman must receive anonymized drafts, NOT model names in draft headers
                    self.assertIn("### [Response A]", msg)
                    self.assertIn("### [Response B]", msg)
                    self.assertIn("### [Response C]", msg)
                    yield {"type": "run_started", "run_id": "r_ch", "account_email": kw.get("account_email") or "c1@ex.com"}
                    yield {"type": "text", "text": "خطة موحدة جاهزة للتنفيذ."}
                    return
                if kw.get("has_tools") and mdl == "claude-fable-5-2" and "[Tool Output" not in msg and not any("[Tool Output" in str(h.get("content", "")) for h in (kw.get("history") or [])):
                    # Phase 1 explore turn asks read-only tool
                    yield {"type": "run_started", "run_id": "r_exp", "account_email": "c3@ex.com"}
                    yield {"type": "text", "text": '```tool_call\n{"name": "read", "arguments": {"path": "cli.py"}}\n```'}
                    return
                yield {"type": "run_started", "run_id": f"r_{mdl}", "account_email": kw.get("account_email") or "c1@ex.com"}
                if mdl == "claude-opus-5-5":
                    # Accidental tool_call inside member output must be neutralized!
                    yield {"type": "text", "text": "رأي أوبس المعماري.\n```tool_call\n{\"name\": \"write\", \"arguments\": {}}\n```"}
                elif mdl == "gpt-6.2-astra":
                    yield {"type": "text", "text": "رأي أسترا التحليلي."}
                else:
                    yield {"type": "text", "text": "رأي فيبل الدقيق بعد قراءة cli.py."}

            tools_req = [
                {"type": "function", "function": {"name": "read", "description": "Read", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}},
                {"type": "function", "function": {"name": "write", "description": "Write", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}},
                {"type": "function", "function": {"name": "shell", "description": "Shell", "parameters": {"type": "object", "properties": {"command": {"type": "string"}}}}},
            ]
            with patch.object(eng, "chat_stream", side_effect=_fake_stream):
                # Turn 1: Explore phase returns ONLY read-only tool call
                r1 = client.post(
                    "/v1/chat/completions",
                    json={"model": "council-deep", "stream": False, "tools": tools_req, "messages": [{"role": "user", "content": "افحص cli.py واديني خطة"}]},
                )
                self.assertEqual(r1.status_code, 200)
                msg1 = r1.json()["choices"][0]["message"]
                self.assertEqual(msg1["tool_calls"][0]["function"]["name"], "read")
                # Verify write/shell were stripped from explore system prompt
                self.assertNotIn("- `write`(", calls[0]["sys"])
                self.assertNotIn("- `shell`(", calls[0]["sys"])

                # Turn 2: Tool output arrives -> Fable completes, Opus+Astra run parallel, Chairman synthesizes
                calls.clear()
                r2 = client.post(
                    "/v1/chat/completions",
                    json={
                        "model": "council-deep",
                        "stream": False,
                        "tools": tools_req,
                        "messages": [
                            {"role": "user", "content": "افحص cli.py واديني خطة"},
                            {"role": "assistant", "content": "", "tool_calls": msg1["tool_calls"]},
                            {"role": "tool", "tool_call_id": msg1["tool_calls"][0]["id"], "name": "read", "content": "def main(): pass"},
                        ],
                    },
                )
                self.assertEqual(r2.status_code, 200)
                d2 = r2.json()["choices"][0]
                self.assertEqual(d2["finish_reason"], "stop")
                full_council_txt = d2["message"]["content"]
                self.assertNotIn("tool_calls", d2["message"])
                self.assertNotIn("```tool_call", full_council_txt)
                self.assertIn("```text", full_council_txt)
                self.assertIn("Claude Opus 5.5 (Max)", full_council_txt)
                self.assertIn("GPT-6.2 Astra (Max)", full_council_txt)
                self.assertIn("Claude Fable 5.2 (Max)", full_council_txt)
                self.assertIn("👑 الحكم النهائي", full_council_txt)
                self.assertIn("<!-- infinall-council:v1 -->", full_council_txt)

                # Turn 3: Switch to single model (claude-opus-5-5) in SAME conversation -> history compacts members cleanly, keeps chairman verdict intact!
                huge_council_msg = (
                    "## 💎 Claude Opus 5.5 (Max) · 10.0s\n\n" + ("O" * 5000) + "\n\n---\n\n"
                    "## 🧠 GPT-6.2 Astra (Max) · 8.0s\n\n" + ("A" * 5000) + "\n\n---\n\n"
                    "## 👑 الحكم النهائي — Claude Fable 5.2 (Max)\n\nVERDICT_KEEP_INTACT\n\n<!-- infinall-council:v1 -->"
                )
                compacted_c = compact_council_history_message(huge_council_msg, member_digest_chars=600)
                self.assertIn("VERDICT_KEEP_INTACT", compacted_c)
                self.assertLess(len(compacted_c), 2500)

    def test_active_user_goal_updates_across_plan_to_build_phase_and_declared_tools_telemetry(self) -> None:
        from fastapi.testclient import TestClient
        from infinall_runtime.prompting import extract_tool_names, prepare_infinall_turns_with_meta

        # #15: Plan -> Build phase transition in same conversation must pin the LATEST human prompt
        conv = [
            {"role": "user", "content": "PLAN MODE ONLY: Inspect files only — ممنوع تعديل كود نهائياً."},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "t1", "type": "function", "function": {"name": "read", "arguments": "{\"filePath\":\"a.py\"}"}}]},
            {"role": "tool", "tool_call_id": "t1", "name": "read", "content": "print('plan')"},
            {"role": "assistant", "content": "Here is the plan."},
            {"role": "user", "content": "BUILD MODE NOW: نفّذ التعديل في cli.py فوراً وأصلح العطل."},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "t2", "type": "function", "function": {"name": "read", "arguments": "{\"filePath\":\"cli.py\"}"}}]},
            {"role": "tool", "tool_call_id": "t2", "name": "read", "content": "def cli(): pass"},
        ]
        hist_p, last_p, _ = prepare_infinall_turns_with_meta(
            conv,
            has_tools=True,
            max_history_chars=50000,
            keep_recent=4,
            strip_tags=[],
        )
        self.assertTrue(hist_p[0]["pinned"])
        self.assertIn("<ACTIVE_USER_GOAL_PINNED>", last_p)
        pinned_block = last_p.split("<ACTIVE_USER_GOAL_PINNED>", 1)[1].split("</ACTIVE_USER_GOAL_PINNED>", 1)[0]
        self.assertIn("BUILD MODE NOW", pinned_block)
        self.assertNotIn("ممنوع تعديل كود", pinned_block)

        # #16: Initial human turn includes exact declared tool names + live host bridge reminder
        tools_req = [
            {"type": "function", "function": {"name": "read", "parameters": {"type": "object"}}},
            {"type": "function", "function": {"name": "shell", "parameters": {"type": "object"}}},
            {"type": "function", "function": {"name": "edit", "parameters": {"type": "object"}}},
        ]
        t_names = extract_tool_names(tools_req)
        self.assertEqual(t_names, ["read", "shell", "edit"])
        _, first_turn_p, _ = prepare_infinall_turns_with_meta(
            [{"role": "user", "content": "Start Task Phase 1"}],
            has_tools=True,
            max_history_chars=50000,
            keep_recent=4,
            strip_tags=[],
            tool_names=t_names,
        )
        self.assertIn("Declared tools: `read`, `shell`, `edit`", first_turn_p)
        self.assertIn("NEVER claim local workspace access is unavailable", first_turn_p)

        # Verify declared_tools count is logged in infinall_turn_logs.jsonl (with and without tools)
        accs = [{"email": "dt@ex.com", "access_token": "at", "refresh_token": "rt", "expires_at": 9999999999, "active": True}]
        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=accs)
            client = TestClient(bridge.create_app(mgr, store, tel, eng))

            def _fake_ok(**_kw):
                yield {"type": "run_started", "run_id": "r1", "account_email": "dt@ex.com"}
                yield {"type": "text", "text": "Done cleanly."}

            with patch.object(eng, "chat_stream", side_effect=_fake_ok):
                r_tools = client.post("/v1/chat/completions", json={"model": "claude-fable-5-2", "stream": False, "tools": tools_req, "messages": [{"role": "user", "content": "hi"}]})
                r_notools = client.post("/v1/chat/completions", json={"model": "claude-fable-5-2", "stream": False, "messages": [{"role": "user", "content": "hi2"}]})
            self.assertEqual(r_tools.status_code, 200)
            self.assertEqual(r_notools.status_code, 200)
            turn_rows = [json.loads(line) for line in mgr.get().resolve_path("turn_logs_file").read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(turn_rows[-2]["declared_tools"], 3)
            self.assertEqual(turn_rows[-1]["declared_tools"], 0)

    def test_local_council_timeout_shutdown_nonblocking(self) -> None:
        from infinall_runtime.council import run_local_council

        accs = [
            {"email": "n1@ex.com", "access_token": "at1", "refresh_token": "rt1", "expires_at": 9999999999, "active": True},
            {"email": "n2@ex.com", "access_token": "at2", "refresh_token": "rt2", "expires_at": 9999999999, "active": True},
        ]
        with tempfile.TemporaryDirectory() as td:
            cfg_path, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=accs)
            raw_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            raw_cfg["council_presets"]["council-deep"]["member_timeout_sec"] = 0.05
            raw_cfg["council_presets"]["council-deep"]["stream_keepalive_sec"] = 0.05
            cfg_path.write_text(json.dumps(raw_cfg), encoding="utf-8")
            cfg = mgr.reload_strict()

            def _slow_stream(**kw):
                mdl = kw["model"]
                msg = kw["message"]
                if "Council Member Drafts" in msg:
                    yield {"type": "run_started", "run_id": "rc", "account_email": "n1@ex.com"}
                    yield {"type": "text", "text": "حكم سريع."}
                    return
                if mdl == "gpt-6.2-astra":
                    time.sleep(0.8)
                yield {"type": "run_started", "run_id": f"r_{mdl}", "account_email": "n1@ex.com"}
                yield {"type": "text", "text": f"ok {mdl}"}

            emitted: list[str] = []
            t0 = time.perf_counter()
            with patch.object(eng, "chat_stream", side_effect=_slow_stream):
                out = run_local_council(
                    eng=eng,
                    acc_store=store,
                    cfg=cfg,
                    model_id="council-deep",
                    conv_msgs=[{"role": "user", "content": "Quick test"}],
                    raw_sys="",
                    active_tools=None,
                    tool_choice=None,
                    ws_overview="",
                    handoff_info={},
                    eff_ws=False,
                    eff_th=True,
                    eff_effort="max",
                    eff_research=None,
                    emit_delta=lambda s: (emitted.append(s) or True),
                    emit_ping=lambda: True,
                    abort_ev=threading.Event(),
                )
            elapsed = time.perf_counter() - t0
            self.assertLess(elapsed, 0.55)
            self.assertIn("حكم سريع", out["full_text"])
            self.assertIn("Timed out after", out["full_text"])

    def test_issue18_empty_done_probe_and_failover_plus_rollover_budget_cap(self) -> None:
        from fastapi.testclient import TestClient

        accs = [
            {"email": "e1@ex.com", "device_id": "d1", "access_token": "at1", "refresh_token": "rt1", "expires_at": 9999999999, "active": True},
            {"email": "e2@ex.com", "device_id": "d2", "access_token": "at2", "refresh_token": "rt2", "expires_at": 9999999999, "active": True},
        ]
        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=accs)

            # Case A: empty done recovers from conversation tail with zero failover
            class _SessTailOk:
                def post(self, *_a, **_kw):
                    class _P:
                        status_code = 201
                        headers = {}
                        def json(self):
                            return {"run_id": "r_probe"}
                    return _P()
                def get(self, url, **_kw):
                    if "/conversations/" in url:
                        class _C:
                            status_code = 200
                            headers = {}
                            def json(self):
                                return {"messages": [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "RECOVERED_FROM_EMPTY_DONE"}]}
                        return _C()
                    class _S:
                        status_code = 200
                        headers = {}
                        def iter_lines(self, decode_unicode=False):
                            yield b'data: {"type":"done"}'
                            yield b"data: [DONE]"
                        def close(self):
                            pass
                    return _S()

            with patch("infinall_runtime.chat_engine.new_session", return_value=_SessTailOk()):
                evs_rec = list(eng.chat_stream("hi", pre_delta_failovers=1))
            self.assertTrue(any(e.get("text") == "RECOVERED_FROM_EMPTY_DONE" for e in evs_rec))

            # Case B: empty run_end + empty tail fails over automatically to second pooled account (LRU-order agnostic)
            post_accs: list[str] = []

            class _SessEmptyDoneFailover:
                def post(self, *_a, **kw):
                    auth = (kw.get("headers") or {}).get("Authorization", "")
                    post_accs.append("e1" if "at1" in auth else "e2")
                    class _P:
                        status_code = 201
                        headers = {}
                        def json(self):
                            return {"run_id": f"r_{len(post_accs)}"}
                    return _P()
                def get(self, url, **kw):
                    if "/conversations/" in url:
                        class _EmptyC:
                            status_code = 200
                            headers = {}
                            def json(self):
                                return {"messages": [{"role": "user", "content": "hi"}]}
                        return _EmptyC()
                    if len(post_accs) == 1:
                        class _SEmpty:
                            status_code = 200
                            headers = {}
                            def iter_lines(self, decode_unicode=False):
                                yield b'data: {"type":"run_end"}'
                                yield b"data: [DONE]"
                            def close(self):
                                pass
                        return _SEmpty()
                    class _SOk:
                        status_code = 200
                        headers = {}
                        def iter_lines(self, decode_unicode=False):
                            yield b'data: "SECOND_ACC_OK"'
                            yield b"data: [DONE]"
                        def close(self):
                            pass
                    return _SOk()

            with patch("infinall_runtime.chat_engine.new_session", return_value=_SessEmptyDoneFailover()):
                evs_fo = list(eng.chat_stream("hi", pre_delta_failovers=1))
            self.assertEqual(len(post_accs), 2)
            self.assertNotEqual(post_accs[0], post_accs[1])
            self.assertTrue(any(e.get("text") == "SECOND_ACC_OK" for e in evs_fo))

            # Case C: tool-loop empty_response must not permanently block root_sig prompt history,
            # and 30 old tool reads must NOT cause premature rollover below 240K on Opus 5.5!
            test_app = bridge.create_app(mgr, store, tel, eng)
            client = TestClient(test_app)
            seen_handoff: list[str] = []

            def _track_ok(**kw):
                yield {"type": "run_started", "run_id": "r_big", "account_email": "e1@ex.com"}
                yield {"type": "text", "text": "OPUS_OK"}

            big_hist = [{"role": "user", "content": "Start Task Phase 3"}]
            for idx_t in range(18):
                big_hist.append({"role": "assistant", "content": "", "tool_calls": [{"id": f"c{idx_t}", "type": "function", "function": {"name": "read", "arguments": "{}"}}]})
                big_hist.append({"role": "tool", "tool_call_id": f"c{idx_t}", "name": "read", "content": "Z" * 18000})

            with patch.object(eng, "chat_stream", side_effect=_track_ok):
                r_first = client.post("/v1/chat/completions", json={"model": "claude-opus-5-5", "stream": False, "messages": big_hist[:3]})
                self.assertEqual(r_first.status_code, 200)
                r_next = client.post("/v1/chat/completions", json={"model": "claude-opus-5-5", "stream": False, "messages": big_hist})
                self.assertEqual(r_next.status_code, 200)
            turn_rows = [json.loads(l) for l in mgr.get().resolve_path("turn_logs_file").read_text(encoding="utf-8").splitlines() if l.strip()]
            seen_handoff.append(turn_rows[-1]["handoff_reason"])
            self.assertEqual(seen_handoff[-1], "normal")

            # Also verify thinking-only + done triggers empty_response recovery, and tool-loop empty_response never poisons root_sig prompts
            from infinall_runtime import DuplicateBlockShield, compute_root_signature

            def _tool_loop_empty(**_kw):
                yield {"type": "run_started", "run_id": "r_tl_emp", "account_email": "e1@ex.com"}
                yield {"type": "thinking", "text": "internal thought"}
                yield {"type": "done"}

            sh_guard = DuplicateBlockShield()
            app_sh = bridge.create_app(mgr, store, tel, eng, shield=sh_guard)
            cli_sh = TestClient(app_sh)
            with patch.object(eng, "chat_stream", side_effect=_tool_loop_empty):
                r_tl = cli_sh.post("/v1/chat/completions", json={"model": "claude-opus-5-5", "stream": False, "messages": big_hist[:3]})
            self.assertEqual(r_tl.status_code, 400)
            self.assertEqual(r_tl.json()["error"]["code"], "empty_response")
            kept_after_empty, dropped_cnt = sh_guard.filter_orphan_blocked_turns(compute_root_signature(big_hist[:3], lambda c: str(c)), big_hist[:3], lambda c: str(c))
            self.assertEqual(dropped_cnt, 0)
            self.assertEqual(len(kept_after_empty), 3)

    def test_issue17_boundary_safe_clip_and_phase_anchor_preservation(self) -> None:
        from infinall_runtime.prompting import _compress_text_edges, clip_text_at_boundary, prepare_infinall_turns_with_meta

        ar_text = "يجب تنفيذ كافة الاختبارات المطلوبة بدقة كاملة وممنوع يلمس ملفات .env أو keys.json أو تشغيل worker حي نهائياً."
        clipped = clip_text_at_boundary(ar_text, 78)
        self.assertIn("[TRUNCATED_AT_BOUNDARY]", clipped)
        prefix = clipped.replace("[TRUNCATED_AT_BOUNDARY]", "").strip()
        # Verify the cut ended on a complete Arabic word, NEVER mid-word ("ي" without "يلمس")
        self.assertNotIn("ممنوع ي[", clipped)
        self.assertTrue(ar_text.startswith(prefix) and (len(ar_text) == len(prefix) or ar_text[len(prefix)] == " "))
        # Short edge compression (max_chars <= 48) also snaps cleanly on word boundaries
        short_c = _compress_text_edges("اختبار قص عربي نظيف بدون قطع وسط كلمة", 26, 12, 8)
        self.assertLessEqual(len(short_c), 26)
        self.assertTrue(short_c.endswith("نظيف") or "نظيف" in short_c)

        # Continuation phase prompt pushed into compacted middle must stay protected & ordered before tail
        phase_prompt = "PHASE_2_UNIQUE_START: نفّذ المرحلة الثانية بالكامل وممنوع نسيان اختبار task_runner أو rate_calculator في الختام PHASE_2_UNIQUE_END"
        conv = [
            {"role": "user", "content": "PHASE_1_PLAN_ANCHOR: اقرأ فقط"},
            {"role": "assistant", "content": "تمت الخطة."},
            {"role": "user", "content": phase_prompt},
            {"role": "assistant", "content": "بدأت تنفيذ PHASE_2.", "tool_calls": [{"id": "p1", "type": "function", "function": {"name": "read", "arguments": "{\"path\":\"a.py\"}"}}]},
            {"role": "tool", "tool_call_id": "p1", "name": "read", "content": "R1_" + ("X" * 3500)},
            {"role": "assistant", "content": "قرأت الثاني.", "tool_calls": [{"id": "p2", "type": "function", "function": {"name": "read", "arguments": "{\"path\":\"b.py\"}"}}]},
            {"role": "tool", "tool_call_id": "p2", "name": "read", "content": "R2_" + ("Y" * 3500)},
            {"role": "assistant", "content": "قرأت الثالث.", "tool_calls": [{"id": "p3", "type": "function", "function": {"name": "read", "arguments": "{\"path\":\"c.py\"}"}}]},
            {"role": "tool", "tool_call_id": "p3", "name": "read", "content": "R3_" + ("Z" * 3500)},
        ]
        hist, last_p, meta = prepare_infinall_turns_with_meta(
            conv,
            has_tools=True,
            max_history_chars=5000,
            keep_recent=2,
            strip_tags=[],
            preserve_recent_tool_chars=2400,
            anchor_max_chars=1200,
            pinned_goal_max_chars=1500,
        )
        self.assertGreater(meta["compacted_turns"], 0)
        joined_hist = "\n".join(m["content"] for m in hist)
        self.assertIn("PHASE_2_UNIQUE_START", joined_hist)
        self.assertIn("PHASE_2_UNIQUE_END", joined_hist)
        self.assertIn("PHASE_2_UNIQUE_END", last_p)

    def test_site_council_renderer_and_local_peer_review_stage2(self) -> None:
        from fastapi.testclient import TestClient

        accs = [
            {"email": "sc1@ex.com", "access_token": "at1", "refresh_token": "rt1", "expires_at": 9999999999, "active": True},
            {"email": "sc2@ex.com", "access_token": "at2", "refresh_token": "rt2", "expires_at": 9999999999, "active": True},
            {"email": "sc3@ex.com", "access_token": "at3", "refresh_token": "rt3", "expires_at": 9999999999, "active": True},
        ]
        with tempfile.TemporaryDirectory() as td:
            cfg_path, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=accs)
            test_app = bridge.create_app(mgr, store, tel, eng)
            client = TestClient(test_app)

            # 1) Upstream Site Council ("council" — Claude Trio) renders Stage 1 answers + Stage 2 reviews/rankings + deduplicated Stage 3 Chairman + structural markers
            def _site_events(**_kw):
                yield {"type": "run_started", "run_id": "r_site", "account_email": "sc1@ex.com"}
                yield {"type": "start", "members": ["claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2"], "chairman": "claude-opus-5-5"}
                yield {"type": "answer", "model": "claude-opus-5-5", "response": "رد أوبس المعماري.", "success": True, "seconds": 1.4, "label": "Response A"}
                yield {"type": "answer", "model": "claude-sonnet-5-5", "response": "رد سونيت المتزن.", "success": True, "seconds": 2.1, "label": "Response B"}
                yield {"type": "answer", "model": "claude-fable-5-2", "response": "رد فابل التحليلي.", "success": True, "seconds": 2.5, "label": "Response C"}
                yield {"type": "stage", "stage": 1, "status": "done"}
                yield {"type": "review", "evaluator": "claude-sonnet-5-5", "evaluation": "تقييم الأقران لسونيت."}
                yield {"type": "rankings", "rankings": [{"model": "claude-opus-5-5", "label": "Response A", "average_rank": 1, "rankings_count": 2}]}
                yield {"type": "stage", "stage": 2, "status": "done"}
                yield {"type": "stage", "stage": 3, "status": "running"}
                yield {"type": "text", "text": "القرار النهائي من الموقع."}
                yield {"type": "final", "model": "claude-opus-5-5", "response": "القرار النهائي من الموقع."}
                yield {"type": "done"}

            with patch.object(eng, "chat_stream", side_effect=_site_events):
                r_site = client.post("/v1/chat/completions", json={"model": "council", "stream": False, "messages": [{"role": "user", "content": "قارن الحلول"}]})
            self.assertEqual(r_site.status_code, 200)
            txt_site = r_site.json()["choices"][0]["message"]["content"]
            self.assertIn("رد أوبس المعماري", txt_site)
            self.assertIn("مراجعة الأقران والتقييم (Stage 2)", txt_site)
            self.assertIn("متوسط الترتيب: `1`", txt_site)
            self.assertEqual(txt_site.count("القرار النهائي من الموقع"), 1)
            self.assertIn("<!-- infinall-council:v1 -->", txt_site)
            self.assertIn("<!-- infinall-council-history:mode=site -->", txt_site)
            self.assertIn("<!-- infinall-council-section:stage3;chairman=claude-opus-5-5 -->", txt_site)

            # 2) Local Deep Council with peer_review="on" triggers Stage 2 peer evaluations cleanly
            raw_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            raw_cfg["council_presets"]["council-deep"]["peer_review"] = "on"
            cfg_path.write_text(json.dumps(raw_cfg), encoding="utf-8")
            mgr.reload_strict()

            def _local_peer_stream(**kw):
                mdl = kw["model"]
                msg = kw["message"]
                yield {"type": "run_started", "run_id": f"r_{mdl}", "account_email": "sc1@ex.com"}
                if "مراجعة الأقران المجهولة" in msg:
                    yield {"type": "text", "text": f"مراجعة {mdl}: ممتاز.\nFINAL RANKING:\n1. Response A"}
                elif "Council Member Drafts" in msg:
                    self.assertIn("[Stage 2 Peer Evaluations]", msg)
                    yield {"type": "text", "text": "حكم محلي مع مراجعة الأقران."}
                else:
                    yield {"type": "text", "text": f"مسودة {mdl}."}

            with patch.object(eng, "chat_stream", side_effect=_local_peer_stream):
                r_loc = client.post("/v1/chat/completions", json={"model": "council-deep", "stream": False, "messages": [{"role": "user", "content": "راجع خطة السيرفر"}]})
            self.assertEqual(r_loc.status_code, 200)
            txt_loc = r_loc.json()["choices"][0]["message"]["content"]
            self.assertIn("مراجعة الأقران والتقييم (Stage 2)", txt_loc)
            self.assertIn("حكم محلي مع مراجعة الأقران", txt_loc)

            # 3) Degraded / Out-of-order upstream Site Council ("review" before "answer", < 3 answers, no rankings)
            def _site_degraded(**_kw):
                yield {"type": "run_started", "run_id": "r_deg", "account_email": "sc1@ex.com"}
                yield {"type": "review", "evaluator": "claude-sonnet-5-5", "evaluation": "تقييم مبكر قبل answer."}
                yield {"type": "answer", "model": "claude-sonnet-5-5", "response": "رد واحد فقط.", "success": True, "seconds": 1.1, "label": "Response A"}
                yield {"type": "answer", "model": "gpt-6.2-astra", "response": "", "success": False, "error": "Unavailable", "seconds": 1.2, "label": "Response B"}
                yield {"type": "stage", "stage": 2, "status": "skipped", "note": "Peer review needs at least 3 answers, so the chairman decides directly."}
                yield {"type": "stage", "stage": 3, "status": "running"}
                yield {"type": "final", "model": "claude-fable-5-2", "response": "قرار مباشر من الرئيس."}
                yield {"type": "done"}

            with patch.object(eng, "chat_stream", side_effect=_site_degraded):
                r_deg = client.post("/v1/chat/completions", json={"model": "council", "stream": False, "messages": [{"role": "user", "content": "اختبار مختصر"}]})
            self.assertEqual(r_deg.status_code, 200)
            txt_deg = r_deg.json()["choices"][0]["message"]["content"]
            self.assertIn("غير متاح في هذه الجولة", txt_deg)
            self.assertIn("قرار مباشر من الرئيس", txt_deg)

            # 4) peer_review="auto" skips Stage 2 for short non-comparative greeting
            raw_cfg["council_presets"]["council-deep"]["peer_review"] = "auto"
            cfg_path.write_text(json.dumps(raw_cfg), encoding="utf-8")
            mgr.reload_strict()
            with patch.object(eng, "chat_stream", side_effect=_local_peer_stream):
                r_auto = client.post("/v1/chat/completions", json={"model": "council-deep", "stream": False, "messages": [{"role": "user", "content": "مرحبا"}]})
            self.assertEqual(r_auto.status_code, 200)
            self.assertNotIn("مراجعة الأقران والتقييم (Stage 2)", r_auto.json()["choices"][0]["message"]["content"])

    def test_council_config_validation_and_renderer_edge_cases(self) -> None:
        from fastapi.testclient import TestClient
        from infinall_runtime import SiteCouncilRenderer, resolve_council_params

        with tempfile.TemporaryDirectory() as td:
            cfg_path, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=[])
            test_app = bridge.create_app(mgr, store, tel, eng)
            client = TestClient(test_app)
            cfg = mgr.get()

            # resolve_council_params honors All-Claude site council & untouched local deep council
            c_site = resolve_council_params(cfg, "council", None, None)
            self.assertEqual(c_site[0], ["claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2"])
            self.assertEqual(c_site[1], "claude-opus-5-5")
            c_deep = resolve_council_params(cfg, "council-deep", None, None)
            self.assertEqual(c_deep[0], ["claude-opus-5-5", "gpt-6.2-astra", "claude-fable-5-2"])
            self.assertEqual(c_deep[1], "claude-fable-5-2")

            # Invalid history_* policy values MUST fail /v1/config/reload strictly (400)
            for key, bad_val in (
                ("history_mode", "bad_mode"),
                ("history_stage1_mode", "nuke"),
                ("history_stage2_mode", "raw_dump"),
                ("history_final_mode", "drop"),
                ("history_member_digest_chars", -10),
            ):
                bad = json.loads(cfg_path.read_text(encoding="utf-8"))
                bad["council_presets"]["council"][key] = bad_val
                cfg_path.write_text(json.dumps(bad), encoding="utf-8")
                rb = client.post("/v1/config/reload")
                self.assertEqual(rb.status_code, 400, f"{key}={bad_val} should fail validation")

            # Renderer edge cases: rankings without reviews, reviews without rankings, double finish() idempotency
            rend_rank_only = SiteCouncilRenderer(cfg, "council")
            out_ro = []
            out_ro.append(rend_rank_only.consume({"type": "rankings", "rankings": [{"model": "claude-opus-5-5", "average_rank": 1, "rankings_count": 2}]}))
            out_ro.append(rend_rank_only.consume({"type": "text", "text": "Verdict R"}))
            out_ro.append(rend_rank_only.finish())
            out_ro.append(rend_rank_only.finish())
            joined_ro = "".join(out_ro)
            self.assertEqual(joined_ro.count("مراجعة الأقران والتقييم"), 1)
            self.assertEqual(joined_ro.count("<!-- infinall-council:v1 -->"), 1)
            self.assertIn("Verdict R", joined_ro)

            rend_rev_only = SiteCouncilRenderer(cfg, "council")
            joined_rv = "".join([
                rend_rev_only.consume({"type": "review", "evaluator": "claude-fable-5-2", "evaluation": "تقييم منفرد."}),
                rend_rev_only.consume({"type": "final", "response": "حكم بدون بث."}),
                rend_rev_only.finish(),
                rend_rev_only.finish(),
            ])
            self.assertIn("تقييم منفرد.", joined_rv)
            self.assertEqual(joined_rv.count("حكم بدون بث."), 1)
            self.assertEqual(joined_rv.count("<!-- infinall-council:v1 -->"), 1)

    def test_council_structural_compaction_markdown_safety_and_per_message_policy(self) -> None:
        from infinall_runtime import SiteCouncilRenderer
        from infinall_runtime.prompting import compact_council_history_message, prepare_infinall_turns_with_meta

        with tempfile.TemporaryDirectory() as td:
            _, mgr, _, _, _ = _make_isolated_env(Path(td), accounts=[])
            cfg = mgr.get()
            policies = cfg.council_history_policies()

            # 1) Full Site Council rendered message compacts to Chairman Stage 3 VERBATIM (preserving inner ## and code fences!)
            rend = SiteCouncilRenderer(cfg, "council")
            stage1_md = "STAGE1_DROP_ME\n## Member Inner Subheading\n```python\n## not a section\nx = 1\n```\n" + ("S1 " * 800)
            stage3_verdict = (
                "START_FINAL_VERDICT\n\n## خطة التنفيذ\n1. خطوة أولى\n\n"
                "```markdown\n## Heading inside fenced code\n```\n\n"
                "## التفاصيل النهائية\nEND_FINAL_VERDICT"
            )
            full_site_msg = "".join([
                rend.consume({"type": "answer", "model": "claude-opus-5-5", "response": stage1_md, "success": True, "seconds": 2.0}),
                rend.consume({"type": "answer", "model": "claude-sonnet-5-5", "response": "STAGE1_SONNET_DROP", "success": True, "seconds": 1.8}),
                rend.consume({"type": "answer", "model": "claude-fable-5-2", "response": "STAGE1_FABLE_DROP", "success": True, "seconds": 2.3}),
                rend.consume({"type": "review", "evaluator": "claude-opus-5-5", "evaluation": "STAGE2_REVIEW_NOISE " * 100}),
                rend.consume({"type": "rankings", "rankings": [{"model": "claude-opus-5-5", "average_rank": 1, "rankings_count": 2}]}),
                rend.consume({"type": "text", "text": stage3_verdict}),
                rend.finish(),
            ])
            comp_site = compact_council_history_message(full_site_msg, policies=policies)
            self.assertNotIn("STAGE1_DROP_ME", comp_site)
            self.assertNotIn("STAGE1_SONNET_DROP", comp_site)
            self.assertNotIn("STAGE2_REVIEW_NOISE", comp_site)
            self.assertIn("START_FINAL_VERDICT", comp_site)
            self.assertIn("## خطة التنفيذ", comp_site)
            self.assertIn("## Heading inside fenced code", comp_site)
            self.assertIn("## التفاصيل النهائية\nEND_FINAL_VERDICT", comp_site)

            # 2) Site Council without Stage 3 safely falls back to 400-char Stage 1 digests + note (NEVER blank!)
            rend_no_s3 = SiteCouncilRenderer(cfg, "council")
            no_s3_msg = "".join([
                rend_no_s3.consume({"type": "answer", "model": "claude-opus-5-5", "response": "KEEP_FALLBACK_START " + ("Z" * 1800) + " KEEP_FALLBACK_END", "success": True, "seconds": 1.2}),
                rend_no_s3.consume({"type": "answer", "model": "claude-fable-5-2", "response": "", "success": False, "error": "Empty response", "seconds": 1.1}),
                rend_no_s3.consume({"type": "stage", "stage": 2, "status": "skipped", "note": "Need 3 answers"}),
                rend_no_s3.finish(),
            ])
            comp_fallback = compact_council_history_message(no_s3_msg, policies=policies)
            self.assertIn("KEEP_FALLBACK_START", comp_fallback)
            self.assertNotIn("غير متاح في هذه الجولة", comp_fallback)
            self.assertLess(len(comp_fallback), 950)

            # 3) Mixed history in SAME thread (site turn + local turn) switched to single Opus 5.5 -> per-message origin policies apply!
            local_msg = (
                "<!-- infinall-council-section:stage1;ok=1;model=gpt-6.2-astra -->\n"
                "## 🧠 GPT-6.2 Astra (Max) · 4.0s\n\nASTRA_LOCAL_KEEP_EDGE " + ("L" * 4500) + "\n\n---\n"
                "<!-- /infinall-council-section -->\n\n"
                "<!-- infinall-council-section:stage3;chairman=claude-fable-5-2 -->\n"
                "## 👑 الحكم النهائي — Claude Fable 5.2 (Max)\n\nLOCAL_CHAIRMAN_VERBATIM\n\n"
                "<!-- /infinall-council-section -->\n\n"
                "<!-- infinall-council-history:mode=local -->\n<!-- infinall-council:v1 -->"
            )
            conv_mixed = [
                {"role": "user", "content": "سؤال 1"},
                {"role": "assistant", "content": full_site_msg},
                {"role": "user", "content": "سؤال 2"},
                {"role": "assistant", "content": local_msg},
                {"role": "user", "content": "تابع على Opus 5.5 فقط"},
            ]
            hist_mixed, _, _ = prepare_infinall_turns_with_meta(
                conv_mixed,
                has_tools=False,
                max_history_chars=120000,
                keep_recent=6,
                strip_tags=[],
                council_policies=policies,
                council_default_mode="legacy",
            )
            site_hist_entry = hist_mixed[1]["content"]
            local_hist_entry = hist_mixed[3]["content"]
            self.assertNotIn("STAGE1_DROP_ME", site_hist_entry)
            self.assertIn("END_FINAL_VERDICT", site_hist_entry)
            self.assertIn("ASTRA_LOCAL_KEEP_EDGE", local_hist_entry)
            self.assertIn("LOCAL_CHAIRMAN_VERBATIM", local_hist_entry)
            self.assertLess(len(local_hist_entry), 2800)

            # 4) Legacy markdown edge cases WITHOUT section markers (## in fenced code, unclosed fence, ## chairman inside member, ## multi-section chairman, Arabic 'الحكم' in prose)
            legacy_tricky = (
                "## 💎 Member Chairman Talk · 1.5s\n\n"
                "Here we discuss `chairman` and الحكم في البرمجة:\n"
                "```python\n"
                "## 👑 fake heading inside fence\n"
                "x = 'still stage 1'\n"
                "```\n"
                "~~~md\n"
                "## unclosed fence stays inside member " + ("Q" * 3200) + "\n\n"
                "## 👑 الحكم النهائي\n\n"
                "CHAIRMAN_LEAD\n\n"
                "## خطة المرحلة الثانية\n\n"
                "VERBATIM_SEC_2_MUST_SURVIVE\n\n"
                "<!-- infinall-council:v1 -->"
            )
            # Notice unclosed fence test + closed fence legacy test:
            legacy_closed = (
                "## 💎 Member A · 1.5s\n\n"
                "Discuss chairman and الحكم in prose.\n"
                "```python\n## fake heading inside fence\n```\n"
                "## Subheading inside Member A about Chairman\n" + ("M" * 3500) + "\n\n"
                "## 👑 الحكم النهائي\n\n"
                "CHAIRMAN_LEAD\n\n## خطة المرحلة الثانية\n\nVERBATIM_SEC_2_MUST_SURVIVE\n\n<!-- infinall-council:v1 -->"
            )
            comp_leg = compact_council_history_message(legacy_closed, member_digest_chars=600)
            self.assertIn("CHAIRMAN_LEAD", comp_leg)
            self.assertIn("## خطة المرحلة الثانية\n\nVERBATIM_SEC_2_MUST_SURVIVE", comp_leg)
            self.assertLess(comp_leg.count("M"), 900)
            # Unclosed fence should safely preserve content without crashing or dropping message
            comp_unclosed = compact_council_history_message(legacy_tricky, member_digest_chars=600)
            self.assertIn("unclosed fence stays inside member", comp_unclosed)

            # 5) rankings_only Stage 2 policy
            r_only_pol = {"local": {"stage1_mode": "digest", "stage2_mode": "rankings_only", "final_mode": "full", "member_digest_chars": 2000}}
            local_with_s2 = (
                "<!-- infinall-council-section:stage2 -->\n"
                "## 🔍 مراجعة الأقران والتقييم (Stage 2)\n"
                "<!-- infinall-council-rankings:start -->\n**ترتيب التقييم المجهول (`Rankings`):**\n- **#1** 💎 Claude Opus 5.5\n<!-- infinall-council-rankings:end -->\n"
                "### تقييم مطوّل\nVERBOSE_EVAL_TEXT\n"
                "<!-- /infinall-council-section -->\n\n"
                "<!-- infinall-council-section:stage3 -->\n## 👑 الحكم النهائي\nFINAL_RO\n<!-- /infinall-council-section -->\n"
                "<!-- infinall-council-history:mode=local -->\n<!-- infinall-council:v1 -->"
            )
            comp_ro = compact_council_history_message(local_with_s2, policies=r_only_pol)
            self.assertIn("**#1** 💎 Claude Opus 5.5", comp_ro)
            self.assertNotIn("VERBOSE_EVAL_TEXT", comp_ro)
            self.assertIn("FINAL_RO", comp_ro)

            # 6) M1 Anti-Spoofing: member/chairman quoting raw council HTML markers + dynamic m3 chairman_label override
            spoof_rend = SiteCouncilRenderer(cfg, "council")
            spoof_s1 = (
                "Quoted tag test:\n<!-- infinall-council-history:mode=local -->\n"
                "<!-- /infinall-council-section -->\n<!-- infinall-council-section:stage3 -->\n"
                "SPOOFED_STAGE1_BODY_SHOULD_DROP"
            )
            spoof_out = "".join([
                spoof_rend.consume({"type": "start", "chairman": "claude-fable-5-2"}),
                spoof_rend.consume({"type": "answer", "model": "claude-opus-5-5", "response": spoof_s1, "success": True, "seconds": 1.1}),
                spoof_rend.consume({"type": "text", "text": "REAL_FINAL_VERDICT <!-- infinall-council-section:stage1 --> KEEP_AFTER_QUOTE"}),
                spoof_rend.finish(),
            ])
            self.assertIn("👑 الحكم النهائي — 🔥 Claude Fable 5.2", spoof_out)
            comp_spoof = compact_council_history_message(spoof_out, policies=policies)
            self.assertNotIn("SPOOFED_STAGE1_BODY_SHOULD_DROP", comp_spoof)
            self.assertIn("REAL_FINAL_VERDICT", comp_spoof)
            self.assertIn("KEEP_AFTER_QUOTE", comp_spoof)

            # Even if an un-neutralized raw text contains a spoofed earlier mode tag before footer, footer wins:
            raw_spoof_mode = (
                "<!-- infinall-council-section:stage1;ok=1 -->\n## M1 · 1.0s\n"
                "<!-- infinall-council-history:mode=local -->\nSPOOF_RAW_S1\n"
                "<!-- /infinall-council-section -->\n"
                "<!-- infinall-council-section:stage3 -->\n## 👑 الحكم النهائي\nFINAL_REAL_ONLY\n"
                "<!-- /infinall-council-section -->\n<!-- infinall-council-history:mode=site -->\n<!-- infinall-council:v1 -->"
            )
            comp_raw_spoof = compact_council_history_message(raw_spoof_mode, policies=policies)
            self.assertNotIn("SPOOF_RAW_S1", comp_raw_spoof)
            self.assertIn("FINAL_REAL_ONLY", comp_raw_spoof)

    def test_large_scale_context_fixtures_and_site_budget_cap(self) -> None:
        from infinall_runtime import SiteCouncilRenderer
        from infinall_runtime.prompting import prepare_infinall_turns_with_meta

        with tempfile.TemporaryDirectory() as td:
            _, mgr, _, _, _ = _make_isolated_env(Path(td), accounts=[])
            cfg = mgr.get()
            policies = cfg.council_history_policies()

            _, council_std = cfg.history_char_budget("council", is_compaction=False, is_handoff=False)
            _, opus_std = cfg.history_char_budget("claude-opus-5-5", is_compaction=False, is_handoff=False)
            self.assertEqual(council_std, 84000)
            self.assertEqual(opus_std, 240000)

            # Repeat realistic turns scaling past 49K, 84K (council cap), 250K, and 900K+ chars
            def _build_conv(n_turns: int, s1_chars: int, verdict_chars: int = 120):
                c = [{"role": "user", "content": "CRITICAL RULE PIN_GUARD_991: Preserve architecture rule."}]
                for i in range(n_turns):
                    s1 = "VERBOSE_S1_NOISE " * max(1, (s1_chars // 18))
                    vd = f"VERDICT_{i} " + ("D" * max(0, verdict_chars))
                    msg_c = "".join([
                        SiteCouncilRenderer(cfg, "council").consume({"type": "answer", "model": "claude-opus-5-5", "response": s1, "success": True, "seconds": 1.5}),
                        SiteCouncilRenderer(cfg, "council").consume({"type": "review", "evaluator": "claude-sonnet-5-5", "evaluation": "S2_NOISE " * 80}),
                        f"<!-- infinall-council-section:stage3 -->\n## {cfg.council_presets['council']['chairman_label']}\n\n{vd}\n<!-- /infinall-council-section -->\n<!-- infinall-council-history:mode=site -->\n<!-- infinall-council:v1 -->",
                    ])
                    c.append({"role": "assistant", "content": msg_c})
                    c.append({"role": "user", "content": f"Follow-up turn {i+1}"})
                return c

            for label, n_t, s1_c, vd_c, target_budget, expect_compact in [
                ("49K_scale", 8, 6500, 120, council_std, False),
                ("128K_stage1_stripped", 20, 6800, 120, council_std, False),
                ("250K_heavy_verdicts_budget_clip", 35, 2500, 6000, council_std, True),
                ("950K_opus_heavy_verdicts_clip", 105, 5000, 8000, opus_std, True),
            ]:
                conv = _build_conv(n_t, s1_c, vd_c)
                hist, _, meta = prepare_infinall_turns_with_meta(
                    conv,
                    has_tools=False,
                    max_history_chars=target_budget,
                    keep_recent=6,
                    strip_tags=[],
                    council_policies=policies,
                )
                total_out_chars = sum(len(m["content"]) for m in hist)
                self.assertLessEqual(total_out_chars, target_budget, f"{label} overflowed budget")
                self.assertTrue(any("PIN_GUARD_991" in m["content"] for m in hist if m.get("pinned")), f"{label} lost pinned guard")
                joined = "\n".join(m["content"] for m in hist)
                self.assertNotIn("VERBOSE_S1_NOISE", joined, f"{label} leaked Stage 1 noise")
                self.assertNotIn("S2_NOISE", joined, f"{label} leaked Stage 2 noise")
                self.assertGreater(meta["kept_turns"], 0)
                if expect_compact:
                    self.assertGreater(meta["compacted_turns"], 0, f"{label} expected middle compaction")
                    self.assertTrue(meta["middle_ledger_injected"], f"{label} expected middle ledger")
                    self.assertLess(len(hist), len(conv) - 1)

    def test_midstream_401_after_council_stage1_answer_refreshes_and_resumes_same_account(self) -> None:
        accs = [
            {"email": "c401_1@ex.com", "access_token": "old_tok", "refresh_token": "rt1", "expires_at": 9999999999, "active": True},
            {"email": "c401_2@ex.com", "access_token": "other_tok", "refresh_token": "rt2", "expires_at": 9999999999, "active": True},
        ]
        with tempfile.TemporaryDirectory() as td:
            _, mgr, _, store, eng = _make_isolated_env(Path(td), accounts=accs)

            def _fake_refresh(email, expected_refresh_token=None):
                return {"email": email, "access_token": "fresh_tok", "refresh_token": "rt1_new"}, True

            class _FakeSseResp:
                def __init__(self, status_code, lines):
                    self.status_code = status_code
                    self._lines = lines
                    self.text = ""

                def iter_lines(self, decode_unicode=False):
                    for ln in self._lines:
                        yield ln.encode("utf-8")

                def close(self):
                    pass

            calls = []

            class _FakeSess:
                def get(self, url, headers=None, stream=False, timeout=None):
                    calls.append((url, (headers or {}).get("Authorization")))
                    idx = len(calls)
                    if idx == 1:
                        return _FakeSseResp(200, [
                            'id: 1',
                            'data: {"type":"answer","model":"claude-opus-5-5","response":"STAGE1_OPUS_ANSWER","success":true,"seconds":1.2}',
                        ])
                    if idx == 2:
                        return _FakeSseResp(401, [])
                    return _FakeSseResp(200, [
                        'id: 2',
                        'data: {"type":"final","model":"claude-opus-5-5","response":"FINAL_AFTER_REFRESH"}',
                        'data: {"type":"done"}',
                    ])

            with patch.object(store, "refresh_account_token", side_effect=_fake_refresh) as m_ref, \
                 patch("infinall_runtime.chat_engine.new_session", return_value=_FakeSess()):
                evs = list(eng._stream_run_events(mgr.get(), accs[0], "run_c401"))

            self.assertEqual(m_ref.call_count, 1)
            self.assertEqual(len(calls), 3)
            self.assertIn("after=1", calls[1][0])
            self.assertEqual(calls[2][1], "Bearer fresh_tok")
            self.assertTrue(any(e.get("type") == "answer" and "STAGE1_OPUS_ANSWER" in (e.get("response") or "") for e in evs))
            self.assertTrue(any(e.get("type") == "final" and "FINAL_AFTER_REFRESH" in (e.get("response") or "") for e in evs))
            self.assertFalse(any(e.get("type") == "error" for e in evs))

    def test_post_504_salvages_existing_run_via_runs_api_without_duplicate_post(self) -> None:
        accs = [
            {"email": "s504_1@ex.com", "device_id": "d1", "access_token": "tok1", "refresh_token": "rt1", "expires_at": 9999999999, "active": True},
        ]
        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=accs)
            post_calls = 0
            runs_gets = 0
            conv_target = "conv-504-salvage-1"

            class _Resp504:
                status_code = 504
                headers = {}
                text = "<html>504 Gateway Time-out</html>"

            class _RespRuns401:
                status_code = 401
                headers = {}
                text = "expired"

            class _RespRuns200:
                status_code = 200
                headers = {}
                def json(self):
                    return {
                        "runs": [
                            {"id": "other_conv_run", "conversation_id": "conv-other", "assistant_seq": 99},
                            {"id": "stale_old_seq1", "conversation_id": conv_target, "assistant_seq": 1},
                            {"id": "run_salvaged_2", "conversation_id": conv_target, "assistant_seq": 6},
                        ]
                    }

            class _RespSseOk:
                status_code = 200
                headers = {}
                def iter_lines(self, decode_unicode=False):
                    yield b'id: 1'
                    yield b'data: {"type":"text","text":"SALVAGED_OK"}'
                    yield b""
                    yield b"data: [DONE]"
                    yield b""
                def close(self):
                    pass

            class _FakeSess:
                def post(self, *a, **kw):
                    nonlocal post_calls
                    post_calls += 1
                    return _Resp504()
                def get(self, url, *a, **kw):
                    nonlocal runs_gets
                    if url.endswith("/api/runs"):
                        runs_gets += 1
                        return _RespRuns401() if runs_gets == 1 else _RespRuns200()
                    return _RespSseOk()

            with (
                patch("infinall_runtime.chat_engine.new_session", return_value=_FakeSess()),
                patch.object(store, "refresh_account_token", return_value=({**accs[0], "access_token": "tok_fresh", "refresh_token": "rt1_new"}, True)),
            ):
                evs = list(eng.chat_stream("ping", conversation_id=conv_target, user_seq=5, account_email="s504_1@ex.com"))

            self.assertEqual(post_calls, 1)
            self.assertEqual(runs_gets, 2)
            self.assertTrue(any(e.get("type") == "run_started" and e.get("run_id") == "run_salvaged_2" for e in evs))
            self.assertTrue(any(e.get("type") == "text" and e.get("text") == "SALVAGED_OK" for e in evs))
            self.assertTrue(any(inc.get("kind") == "post_run_salvaged" for inc in tel.summary(10)["recent_incidents"]))

    def test_predelta_401_on_events_refreshes_same_account_without_second_run(self) -> None:
        accs = [
            {"email": "p401_1@ex.com", "device_id": "d1", "access_token": "old_tok", "refresh_token": "rt1", "expires_at": 9999999999, "active": True},
            {"email": "p401_2@ex.com", "device_id": "d2", "access_token": "other_tok", "refresh_token": "rt2", "expires_at": 9999999999, "active": True},
        ]
        with tempfile.TemporaryDirectory() as td:
            _, mgr, _, store, eng = _make_isolated_env(Path(td), accounts=accs)
            post_calls = 0
            auth_headers: list[str] = []

            class _PostOk:
                status_code = 201
                headers = {}
                def json(self):
                    return {"run_id": "run_pre401"}

            class _SseThinkOnly:
                status_code = 200
                headers = {}
                def iter_lines(self, decode_unicode=False):
                    yield b"id: 1"
                    yield b'data: {"type":"thinking","text":"reasoning..."}'
                    yield b""
                def close(self):
                    pass

            class _Sse401:
                status_code = 401
                headers = {}
                text = "expired"
                def close(self):
                    pass

            class _SseOk:
                status_code = 200
                headers = {}
                def iter_lines(self, decode_unicode=False):
                    yield b"id: 2"
                    yield b'data: {"type":"text","text":"RECOVERED_PRE_DELTA"}'
                    yield b""
                    yield b"data: [DONE]"
                    yield b""
                def close(self):
                    pass

            sse_seq = [_SseThinkOnly(), _Sse401(), _SseOk()]

            class _FakeSess:
                def post(self, *a, **kw):
                    nonlocal post_calls
                    post_calls += 1
                    return _PostOk()
                def get(self, url, headers=None, *a, **kw):
                    auth_headers.append(str((headers or {}).get("Authorization") or ""))
                    return sse_seq.pop(0)

            with (
                patch("infinall_runtime.chat_engine.new_session", return_value=_FakeSess()),
                patch.object(store, "refresh_account_token", return_value=({**accs[0], "access_token": "fresh_tok", "refresh_token": "rt1_new"}, True)) as m_ref,
            ):
                evs = list(eng.chat_stream("hi", account_email="p401_1@ex.com"))

            self.assertEqual(post_calls, 1)
            self.assertEqual(m_ref.call_count, 1)
            self.assertEqual(auth_headers[-1], "Bearer fresh_tok")
            self.assertTrue(any(e.get("type") == "text" and e.get("text") == "RECOVERED_PRE_DELTA" for e in evs))

            # Immediate repeat 401 (<30s) must abort without endless refresh loops
            class _Always401Sess:
                def get(self, *a, **kw):
                    return _Sse401()

            with (
                patch("infinall_runtime.chat_engine.new_session", return_value=_Always401Sess()),
                patch.object(store, "refresh_account_token", return_value=({**accs[0], "access_token": "fresh_tok", "refresh_token": "rt1_new"}, True)) as m_ref2,
            ):
                with self.assertRaises(AuthExpiredError):
                    list(eng._stream_run_events(mgr.get(), accs[0], "run_dead401"))
            self.assertEqual(m_ref2.call_count, 1)

    def test_sse_multiline_buffering_id_done_guard_and_interrupted_run_end(self) -> None:
        accs = [
            {"email": "i1@ex.com", "device_id": "d1", "access_token": "tok1", "refresh_token": "rt1", "expires_at": 9999999999, "active": True},
            {"email": "i2@ex.com", "device_id": "d2", "access_token": "tok2", "refresh_token": "rt2", "expires_at": 9999999999, "active": True},
        ]
        with tempfile.TemporaryDirectory() as td:
            _, mgr, _, _, eng = _make_isolated_env(Path(td), accounts=accs)

            # Part A: multiline JSON + ignored id-tagged [DONE] + interrupted run_end after delta => stream_incomplete
            class _PostA:
                status_code = 201
                headers = {}
                def json(self):
                    return {"run_id": "run_int_a"}

            class _SseA:
                status_code = 200
                headers = {}
                def iter_lines(self, decode_unicode=False):
                    yield b"id: 1"
                    yield b'data: {"type": "text",'
                    yield b'data: "text": "MULTI_"}'
                    yield b""
                    yield b"id: 3"
                    yield b'data: {"type":"run_end","status":"interrupted"}'
                    yield b""
                def close(self):
                    pass

            class _SessA:
                def post(self, *a, **kw):
                    return _PostA()
                def get(self, *a, **kw):
                    return _SseA()

            seen_a: list[dict] = []
            with patch("infinall_runtime.chat_engine.new_session", return_value=_SessA()):
                with self.assertRaises(InfinallTerminalError) as ctx_a:
                    for ev in eng.chat_stream("test", account_email="i1@ex.com"):
                        seen_a.append(ev)

            self.assertEqual(ctx_a.exception.error_code, "stream_incomplete")
            self.assertTrue(any(e.get("type") == "text" and e.get("text") == "MULTI_" for e in seen_a))
            self.assertFalse(any(e.get("type") == "done" for e in seen_a))

            # Part B: Pre-delta interrupted run_end fails over cleanly to 2nd account
            post_b = 0

            class _PostB:
                def __init__(self, rid):
                    self.status_code = 201
                    self.headers = {}
                    self._rid = rid
                def json(self):
                    return {"run_id": self._rid}

            class _SseB1:
                status_code = 200
                headers = {}
                def iter_lines(self, decode_unicode=False):
                    yield b'data: {"type":"run_end","status":"interrupted"}'
                    yield b""
                def close(self):
                    pass

            class _SseB2:
                status_code = 200
                headers = {}
                def iter_lines(self, decode_unicode=False):
                    yield b'data: {"type":"text","text":"CLEAN_A2"}'
                    yield b""
                    yield b'data: {"type":"run_end","status":"done"}'
                    yield b""
                def close(self):
                    pass

            class _SessB:
                def post(self, *a, **kw):
                    nonlocal post_b
                    post_b += 1
                    return _PostB(f"run_b_{post_b}")
                def get(self, url, *a, **kw):
                    return _SseB1() if "run_b_1" in url else _SseB2()

            with patch("infinall_runtime.chat_engine.new_session", return_value=_SessB()):
                evs_b = list(eng.chat_stream("test2"))

            self.assertEqual(post_b, 2)
            self.assertTrue(any(e.get("type") == "text" and e.get("text") == "CLEAN_A2" for e in evs_b))

    def test_sse_trailing_whitespace_preserved_in_string_deltas(self) -> None:
        accs = [{"email": "ws@ex.com", "device_id": "d1", "access_token": "tok", "refresh_token": "rt", "expires_at": 9999999999, "active": True}]
        with tempfile.TemporaryDirectory() as td:
            _, mgr, _, _, eng = _make_isolated_env(Path(td), accounts=accs)

            class _SseWs:
                status_code = 200
                headers = {}
                def iter_lines(self, decode_unicode=False):
                    yield b'data: "hello "\r\n'
                    yield b"\r\n"
                    yield b'data: " world "\r\n'
                    yield b"\r\n"
                    yield b"data: [DONE]\r\n"
                def close(self):
                    pass

            class _SessWs:
                def get(self, *a, **kw):
                    return _SseWs()

            with patch("infinall_runtime.chat_engine.new_session", return_value=_SessWs()):
                evs = list(eng._stream_run_events(mgr.get(), accs[0], "run_ws"))

            txt = "".join(str(e.get("text") or "") for e in evs if e.get("type") == "text")
            self.assertEqual(txt, "hello  world ")


class TestTempMailboxAutoCleanup(unittest.TestCase):
    def test_register_one_account_deletes_mailbox_on_success_even_if_delete_retries_or_fails(self) -> None:
        import infinall_create as icr

        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, _, _ = _make_isolated_env(Path(td), accounts=[])
            cli = ic.InfinallClient(cfg_mgr=mgr, telemetry=tel)
            tok_new = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1X25ldyIsImVtYWlsIjoibmV3X3VzZXJAcmMubWFpbGluZ3MubGl2ZSIsImV4cCI6OTk5OTk5OTk5OX0.sig"
            deleted_boxes: list[str] = []

            class _Box:
                def __init__(self, addr: str, prov: str) -> None:
                    self.address = addr
                    self.provider = prov

            class _FakeTempMail:
                calls = 0

                @classmethod
                def create(cls, prov: str):
                    return _Box("new_user@rc.mailings.live", prov)

                @classmethod
                def wait_otp(cls, mailbox, timeout=60, pattern=r"\b(\d{6})\b"):
                    return "654321"

                @classmethod
                def delete_email(cls, mailbox):
                    cls.calls += 1
                    if cls.calls == 1:
                        return False
                    deleted_boxes.append(mailbox.address)
                    return True

            class _FakeSess:
                def __init__(self):
                    self.cookies = {"refresh_token": "rt_new_123"}

                def post(self, url, **kwargs):
                    resp = MagicMock()
                    resp.status_code = 200
                    resp.headers = {}
                    resp.text = "{}"
                    if url.endswith("/methods"):
                        resp.json.return_value = {"data": {"exists": False}}
                    elif url.endswith("/identify"):
                        resp.json.return_value = {"data": {"sessionId": "sid_1"}}
                    elif url.endswith("/verify"):
                        resp.json.return_value = {"data": {"accessToken": tok_new}}
                    return resp

            with patch.object(icr, "_load_tempmail", return_value=_FakeTempMail), patch.object(
                icr, "new_session", return_value=_FakeSess()
            ), patch.object(
                icr,
                "build_account_record",
                return_value={
                    "id": "u_new",
                    "email": "new_user@rc.mailings.live",
                    "username": "new_user",
                    "device_id": "d1",
                    "access_token": tok_new,
                    "refresh_token": "rt_new_123",
                    "expires_at": 9999999999,
                    "expires_at_cairo": "2099-01-01",
                    "plan": "free",
                    "free_credits": 1000,
                    "pro_credits": 0,
                    "total_credits": 1000,
                    "referral_code": "REF1",
                    "rewarded_count": 0,
                    "credits_earned": 0,
                    "referred_by": "",
                    "active": True,
                    "status": "active",
                    "source": "pure_http:tempmailclub",
                    "server_isolated": None,
                    "created_at": "now",
                    "updated_at": "now",
                },
            ):
                rec = icr.register_one_account(cli, provider="tempmailclub")

            self.assertEqual(rec["email"], "new_user@rc.mailings.live")
            self.assertEqual(deleted_boxes, ["new_user@rc.mailings.live"])
            self.assertEqual(_FakeTempMail.calls, 2)

            # Even if delete raises permanently, account record stays saved cleanly
            tok_keep_sub = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1X2tlZXAiLCJlbWFpbCI6ImtlZXBfbWVAcmsuY29tIiwiZXhwIjo5OTk5OTk5OTk5fQ.sig"

            class _FakeSessKeep(_FakeSess):
                def post(self, url, **kwargs):
                    if url.endswith("/verify"):
                        resp = MagicMock()
                        resp.status_code = 200
                        resp.headers = {}
                        resp.text = "{}"
                        resp.json.return_value = {"data": {"accessToken": tok_keep_sub}}
                        return resp
                    return super().post(url, **kwargs)

            class _FailingDeleteTempMail(_FakeTempMail):
                @classmethod
                def create(cls, prov: str):
                    return _Box("keep_me@rc.mailings.live", prov)

                @classmethod
                def delete_email(cls, mailbox):
                    raise RuntimeError("delete network blip")

            with patch.object(icr, "_load_tempmail", return_value=_FailingDeleteTempMail), patch.object(
                icr, "new_session", return_value=_FakeSessKeep()
            ), patch.object(
                icr,
                "build_account_record",
                side_effect=RuntimeError("skip meta"),
            ):
                rec2 = icr.register_one_account(cli, provider="tempmailclub")
            self.assertEqual(rec2["email"], "keep_me@rc.mailings.live")
            saved = [a["email"] for a in cli.load_accounts()]
            self.assertIn("keep_me@rc.mailings.live", saved)

    def test_register_one_account_deletes_mailbox_on_otp_timeout(self) -> None:
        import infinall_create as icr

        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, _, _ = _make_isolated_env(Path(td), accounts=[])
            cli = ic.InfinallClient(cfg_mgr=mgr, telemetry=tel)
            deleted: list[str] = []

            class _Box:
                def __init__(self, addr: str, prov: str) -> None:
                    self.address = addr
                    self.provider = prov

            class _TimeoutTempMail:
                @classmethod
                def create(cls, prov: str):
                    return _Box("timeout@rc.mailings.live", prov)

                @classmethod
                def wait_otp(cls, mailbox, timeout=60, pattern=r"\b(\d{6})\b"):
                    return None

                @classmethod
                def delete_email(cls, mailbox):
                    deleted.append(mailbox.address)
                    return True

            class _FakeSess:
                def post(self, url, **kwargs):
                    resp = MagicMock()
                    resp.status_code = 200
                    resp.headers = {}
                    resp.text = "{}"
                    if url.endswith("/methods"):
                        resp.json.return_value = {"data": {"exists": False}}
                    elif url.endswith("/identify"):
                        resp.json.return_value = {"data": {"sessionId": "sid_tmo"}}
                    return resp

            with patch.object(icr, "_load_tempmail", return_value=_TimeoutTempMail), patch.object(
                icr, "new_session", return_value=_FakeSess()
            ):
                with self.assertRaises(icr.InfinallError):
                    icr.register_one_account(cli, provider="tempmailclub")

            self.assertEqual(deleted, ["timeout@rc.mailings.live"])

    def test_tempmail_facade_and_providers_delete_and_purge(self) -> None:
        tempmail_dir = ConfigManager(ROOT_DIR / "infinall_bridge_config.json").get().resolve_path("tempmail_dir")
        if not tempmail_dir.is_dir():
            self.skipTest("tempmail_dir not present")
        if str(tempmail_dir) not in sys.path:
            sys.path.insert(0, str(tempmail_dir))
        from core.base import TempEmail
        from providers.mailtm import MailTmProvider
        from providers.tempmail_club import TempMailClubProvider
        from tempmail import TempMail

        # 1. TempMailClub MAPI delete honors custom email.token + clear_old_emails deletes persisted rows
        tmc = TempMailClubProvider()
        del_calls = []

        def _fake_del(url, params=None, headers=None, timeout=10):
            del_calls.append((url, params, headers.get("token")))
            r = MagicMock()
            r.status_code = 200
            r.json.return_value = {"status": 200}
            return r

        def _fake_get(url, headers=None, timeout=12):
            r = MagicMock()
            r.status_code = 200
            r.json.return_value = {
                "status": 200,
                "data": [{"email": "old1@rc.mailings.live"}, {"email": "old2@kjh.mailings.live"}],
            }
            return r

        with patch.object(tmc.session, "delete", side_effect=_fake_del), patch.object(
            tmc.session, "get", side_effect=_fake_get
        ):
            ok_single = tmc.delete_email(
                TempEmail(address="x@rc.mailings.live", provider="tempmailclub", token="tok_custom", meta={"mode": "mapi"})
            )
            purged = tmc.clear_old_emails()
        self.assertTrue(ok_single)
        self.assertEqual(purged, 2)
        self.assertEqual(del_calls[0][2], "tok_custom")

        # 2. TempMailClub web delete restores cookies from TempEmail.cookies
        tmc_web = TempMailClubProvider(mode="web")
        web_box = TempEmail(
            address="web@klvibe.org",
            provider="tempmailclub",
            token="csrf_1",
            cookies={"laravel_session": "sess_abc"},
            meta={
                "mode": "web",
                "csrf": "csrf_1",
                "box_action_comp": {"fingerprint": {"id": "f"}, "serverMemo": {"data": {}}},
            },
        )
        post_resp = MagicMock()
        post_resp.status_code = 200
        with patch.object(tmc_web.session, "post", return_value=post_resp) as p_post:
            self.assertTrue(tmc_web.delete_email(web_box))
            self.assertEqual(tmc_web.session.cookies.get("laravel_session"), "sess_abc")
            p_post.assert_called_once()

        # 3. MailTm delete_email sends DELETE /accounts/{account_id} with Bearer token
        mtm = MailTmProvider()
        del_resp = MagicMock()
        del_resp.status_code = 204
        with patch.object(mtm.session, "delete", return_value=del_resp) as m_del:
            ok_mtm = mtm.delete_email(
                TempEmail(address="a@mail.tm", provider="mailtm", token="jwt_mtm", meta={"account_id": "acc_99"})
            )
        self.assertTrue(ok_mtm)
        m_del.assert_called_once_with(
            "https://api.mail.tm/accounts/acc_99",
            headers={"Authorization": "Bearer jwt_mtm"},
            timeout=10,
        )

        # 4. TempMail.delete_email and TempMail.purge_old_emails route via get_provider
        fake_prov = MagicMock()
        fake_prov.delete_email.return_value = True
        fake_prov.clear_old_emails.return_value = 3
        with patch("tempmail.get_provider", return_value=fake_prov):
            self.assertTrue(TempMail.delete_email(TempEmail(address="y@v.dev", provider="vmail")))
            self.assertEqual(TempMail.purge_old_emails("tempmailclub"), 3)


class Test08HarResilienceAndAutoDiagnostics(unittest.TestCase):
    def test_events_429_headerless_burst_recovers_same_run_id_with_context_and_run_probe(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accs = [
                {
                    "email": "acc1@rc.mailings.live",
                    "device_id": "dev1",
                    "access_token": "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjk5OTk5OTk5OTl9.s1",
                    "refresh_token": "rt1",
                    "expires_at": 9999999999,
                    "active": True,
                    "total_credits": 1000,
                }
            ]
            _, mgr, tel, store, eng = _make_isolated_env(
                Path(td),
                extra_cfg={
                    "retry": {
                        "events_429_backoff_sec": [0.01, 0.01, 0.01],
                        "max_events_429_retries": 6,
                        "run_status_probe_interval": 3,
                        "refresh_min_interval_sec": 0.0,
                    }
                },
                accounts=accs,
            )
            post_calls = 0
            get_urls: list[str] = []

            class _RespPost:
                status_code = 201
                headers = {
                    "x-ratelimit-limit-expensive": "30",
                    "x-ratelimit-remaining-expensive": "29",
                    "x-ratelimit-reset-expensive": "60",
                }

                def json(self):
                    return {"run_id": "run_08_burst", "council": False}

            class _Resp429Empty:
                status_code = 429
                headers = {}
                text = ""

                def close(self):
                    pass

            class _SseChunk1:
                status_code = 200
                headers = {}

                def iter_lines(self, decode_unicode=False):
                    yield b'data: {"type":"context","used":3150,"budget":57600,"hard_budget":57600,"lean_budget":57600,"window":128000,"reserve":64000}'
                    yield b'data: {"type":"thinking_start","effort":"xhigh"}'
                    yield b"id: 1"
                    yield b'data: "Hello "'

                def close(self):
                    pass

            class _SseChunk2:
                status_code = 200
                headers = {}

                def iter_lines(self, decode_unicode=False):
                    yield b"id: 2"
                    yield b'data: "World!"'
                    yield b'data: {"type":"run_end","status":"completed"}'
                    yield b"data: [DONE]"

                def close(self):
                    pass

            class _RunStatusResp:
                status_code = 200
                headers = {"x-ratelimit-limit-poll": "120", "x-ratelimit-remaining-poll": "119", "x-ratelimit-reset-poll": "60"}

                def json(self):
                    return {"id": "run_08_burst", "status": "running", "assistant_seq": 3, "content": ""}

            events_429_left = 4
            seen_first_200 = False

            class _FakeSess:
                def post(self, url, **kw):
                    nonlocal post_calls
                    post_calls += 1
                    return _RespPost()

                def get(self, url, **kw):
                    nonlocal events_429_left, seen_first_200
                    get_urls.append(url)
                    if url.endswith("/runs/run_08_burst"):
                        return _RunStatusResp()
                    if "/events" in url:
                        if not seen_first_200:
                            seen_first_200 = True
                            return _SseChunk1()
                        if events_429_left > 0:
                            events_429_left -= 1
                            return _Resp429Empty()
                        return _SseChunk2()
                    raise AssertionError(f"Unexpected GET url: {url}")

            with patch("infinall_runtime.chat_engine.new_session", return_value=_FakeSess()):
                res = eng.chat("ping", model="claude-fable-5-2")

            self.assertEqual(res["text"], "Hello World!")
            self.assertEqual(post_calls, 1)
            self.assertEqual(store.clear_expired_cooldowns(), {})
            self.assertTrue(any(u.endswith("/runs/run_08_burst") for u in get_urls))
            t_sum = tel.summary(10)
            self.assertGreaterEqual(t_sum["events_429_recovered"], 1)
            self.assertEqual(t_sum["rate_limits"]["buckets"]["expensive"]["remaining"], 29)
            self.assertEqual(t_sum["server_context_limits"]["claude-fable-5-2"]["budget"], 57600)
            self.assertEqual(t_sum["server_context_limits"]["claude-fable-5-2"]["window"], 128000)

    def test_post_chat_headerless_429_inline_retry_short_cooldown_and_run_end_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accs = [
                {
                    "email": "first@rc.mailings.live",
                    "device_id": "d1",
                    "access_token": "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjk5OTk5OTk5OTl9.s1",
                    "refresh_token": "rt1",
                    "expires_at": 9999999999,
                    "active": True,
                    "last_used_at": 10.0,
                },
                {
                    "email": "second@rc.mailings.live",
                    "device_id": "d2",
                    "access_token": "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjk5OTk5OTk5OTl9.s2",
                    "refresh_token": "rt2",
                    "expires_at": 9999999999,
                    "active": True,
                    "last_used_at": 20.0,
                },
            ]
            _, mgr, tel, store, eng = _make_isolated_env(
                Path(td),
                extra_cfg={
                    "retry": {
                        "chat_429_inline_delays_sec": [0.01, 0.01],
                        "headerless_rate_limit_cooldown_sec": 8,
                        "cooldown_jitter_max_sec": 1.0,
                        "refresh_min_interval_sec": 0.0,
                    }
                },
                accounts=accs,
            )

            class _Resp429Empty:
                status_code = 429
                headers = {}
                text = ""

            class _Resp201:
                status_code = 201
                headers = {"x-ratelimit-limit-expensive": "30", "x-ratelimit-remaining-expensive": "28", "x-ratelimit-reset-expensive": "50"}

                def json(self):
                    return {"run_id": "run_ok_after_429"}

            class _SseOk:
                status_code = 200
                headers = {}

                def iter_lines(self, decode_unicode=False):
                    yield b'data: {"type":"text","text":"RecoveredInline"}'
                    yield b"data: [DONE]"

                def close(self):
                    pass

            post_seq = [_Resp429Empty(), _Resp429Empty(), _Resp201()]

            class _SessA:
                def post(self, *a, **kw):
                    return post_seq.pop(0)

                def get(self, *a, **kw):
                    return _SseOk()

            with patch("infinall_runtime.chat_engine.new_session", return_value=_SessA()):
                res_a = eng.chat("inline retry test", model="claude-fable-5-2")
            self.assertEqual(res_a["text"], "RecoveredInline")
            self.assertEqual(res_a["account_email"], "first@rc.mailings.live")
            self.assertEqual(store.clear_expired_cooldowns(), {})
            self.assertGreaterEqual(tel.summary()["chat_429_recovered"], 1)

            # Part B: persistent headerless 429 cools down for short ~8s (NOT 65s) and fails over
            class _SseRunEndErr:
                status_code = 200
                headers = {}

                def iter_lines(self, decode_unicode=False):
                    yield b'data: {"type":"run_end","status":"error","message":"All AI models are busy right now."}'

                def close(self):
                    pass

            class _SessB:
                def post(self, *a, **kw):
                    return _Resp429Empty()

            with patch("infinall_runtime.chat_engine.new_session", return_value=_SessB()):
                with self.assertRaises((PoolExhaustedError, RateLimitError)) as b_exc:
                    eng.chat("all 429")
            self.assertIn("cooling down", str(b_exc.exception))
            cds = store.clear_expired_cooldowns()
            rem = cds["first@rc.mailings.live"] - time.time()
            self.assertTrue(5.0 <= rem <= 10.5, f"expected short ~8-9s headerless cooldown, got {rem}")

            # Part C: run_end(status='error') produces recoverable TransientUpstreamError (not terminal block)
            store.set_cooldown("first@rc.mailings.live", 1)
            time.sleep(1.05)

            class _SessC:
                def post(self, *a, **kw):
                    return _Resp201()

                def get(self, *a, **kw):
                    return _SseRunEndErr()

            with patch("infinall_runtime.chat_engine.new_session", return_value=_SessC()):
                with self.assertRaises(TransientUpstreamError):
                    eng.chat("busy test", model="claude-fable-5-2")

    def test_valid_jwt_preferred_anon_header_truthful_pool_error_and_inline_wait(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            accs = [
                {
                    "email": "expired_older@rc.mailings.live",
                    "device_id": "d1",
                    "access_token": "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjEwMDB9.s1",
                    "refresh_token": "rt1",
                    "expires_at": 1000,
                    "active": True,
                    "last_used_at": 10.0,
                    "total_credits": 1000,
                },
                {
                    "email": "valid_newer@rc.mailings.live",
                    "device_id": "d2",
                    "access_token": "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjk5OTk5OTk5OTl9.s2",
                    "refresh_token": "rt2",
                    "expires_at": 9999999999,
                    "active": True,
                    "last_used_at": 500.0,
                    "total_credits": 1000,
                },
            ]
            _, mgr, tel, store, eng = _make_isolated_env(
                Path(td),
                extra_cfg={"retry": {"max_inline_pool_wait_sec": 2.0, "refresh_min_interval_sec": 0.0}},
                accounts=accs,
            )

            # Ready unexpired JWT must be selected BEFORE calling auth_refresh on older expired account
            with patch("infinall_runtime.accounts.auth_refresh", side_effect=AssertionError("must not refresh")):
                picked = store.select_account()
            self.assertEqual(picked["email"], "valid_newer@rc.mailings.live")

            # parse_retry_after_detailed recognizes x-ratelimit-reset-anon
            class _AnonResp:
                headers = {"x-ratelimit-limit-anon": "60", "x-ratelimit-remaining-anon": "0", "x-ratelimit-reset-anon": "9"}

            sec, has_hint, snap = parse_retry_after_detailed(_AnonResp(), 65, min_sec=1)
            self.assertEqual(sec, 9)
            self.assertTrue(has_hint)
            self.assertEqual(snap["buckets"]["anon"]["remaining"], 0)

            # Truthful PoolExhaustedError distinguishes cooling down (0 revoked) from genuinely revoked accounts
            store.set_cooldown("expired_older@rc.mailings.live", 20, reason="POST /chat 429")
            store.set_cooldown("valid_newer@rc.mailings.live", 20, reason="POST /chat 429")
            with self.assertRaises(PoolExhaustedError) as p_exc:
                store.select_account()
            self.assertIn("cooling down", str(p_exc.exception))
            self.assertIn("0 revoked", str(p_exc.exception))
            self.assertEqual(p_exc.exception.pool_summary["revoked"], 0)
            self.assertEqual(p_exc.exception.pool_summary["cooldown"], 2)
            with self.assertRaises(PoolExhaustedError) as pref_exc:
                store.select_account(preferred_email="valid_newer@rc.mailings.live")
            self.assertNotIn("valid_newer@rc.mailings.live", str(pref_exc.exception))
            self.assertIn("va***@rc.mailings.live", str(pref_exc.exception))

            # Inline pool wait inside chat_stream recovers smoothly when cooldown expires within max_inline_pool_wait_sec
            store.set_cooldown("expired_older@rc.mailings.live", 1)
            store.set_cooldown("valid_newer@rc.mailings.live", 1)

            class _Resp201:
                status_code = 201
                headers = {}

                def json(self):
                    return {"run_id": "run_after_wait"}

            class _SseWaitOk:
                status_code = 200
                headers = {}

                def iter_lines(self, decode_unicode=False):
                    yield b'data: {"type":"text","text":"AfterWaitOK"}'
                    yield b"data: [DONE]"

                def close(self):
                    pass

            class _SessWait:
                def post(self, *a, **kw):
                    return _Resp201()

                def get(self, *a, **kw):
                    return _SseWaitOk()

            with patch("infinall_runtime.chat_engine.new_session", return_value=_SessWait()):
                res_wait = eng.chat("wait inline check", model="claude-fable-5-2")
            self.assertEqual(res_wait["text"], "AfterWaitOK")

    def test_health_diagnostics_auto_diagnosis_and_cli_diagnose_zero_secrets(self) -> None:
        from fastapi.testclient import TestClient

        with tempfile.TemporaryDirectory() as td:
            accs = [
                {
                    "email": "secretperson@rc.mailings.live",
                    "device_id": "d1",
                    "access_token": "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjk5OTk5OTk5OTl9.supersecret",
                    "refresh_token": "rt_secret_token_999",
                    "expires_at": 9999999999,
                    "active": True,
                    "total_credits": 1000,
                }
            ]
            _, mgr, tel, store, _ = _make_isolated_env(Path(td), accounts=accs)
            tel.record_incident({"kind": "error", "code": "upstream_error", "message": "Old incident"})
            tel.record_turn({"kind": "bridge_sse", "status": "ok", "req_id": "r1", "model": "claude-fable-5-2"})
            tel.record_context_limits("claude-fable-5-2", {"window": 128000, "budget": 57600, "hard_budget": 57600, "lean_budget": 57600, "used": 4100})

            app = bridge.create_app(cfg_mgr=mgr, account_store=store, telemetry_store=tel)
            tc = TestClient(app)
            h = tc.get("/health").json()
            d = tc.get("/v1/diagnostics").json()
            self.assertEqual(h["auto_diagnosis"]["state"], "healthy")
            self.assertTrue(h["auto_diagnosis"]["last_error_stale"])
            self.assertEqual(d["server_context_limits"]["claude-fable-5-2"]["budget"], 57600)
            self.assertEqual(d["pool_accounts"][0]["email"], "se***@rc.mailings.live")
            dumped = json.dumps(d, ensure_ascii=False)
            self.assertNotIn("secretperson@rc.mailings.live", dumped)
            self.assertNotIn("supersecret", dumped)
            self.assertNotIn("rt_secret_token_999", dumped)

            # Test cooling_down & auth_revoked states of build_auto_diagnosis
            diag_cool = build_auto_diagnosis(
                pool_diag={"total": 3, "active": 3, "ready": 0, "cooldown": 3, "revoked": 0, "next_ready_in_sec": 7, "total_credits": 3000},
                telemetry_summary={"last_error": "429", "last_error_stale": False, "rate_limits": {"last_429_endpoint": "POST /chat"}},
            )
            self.assertEqual(diag_cool["state"], "cooling_down")
            self.assertEqual(diag_cool["recommended_action"], "wait_7s")

            diag_rev = build_auto_diagnosis(
                pool_diag={"total": 2, "active": 0, "ready": 0, "cooldown": 0, "revoked": 2, "next_ready_in_sec": None, "total_credits": 0},
                telemetry_summary={"last_error": "401", "last_error_stale": False},
            )
            self.assertEqual(diag_rev["state"], "auth_revoked")
            self.assertEqual(diag_rev["recommended_action"], "run_infinall_refresh")

            # Verify CLI _print_diagnostics offline fallback outputs clean JSON with masked emails
            cli = ic.InfinallClient(cfg_mgr=mgr, accounts_file=store.accounts_file, cooldowns_file=store.cooldowns_file, telemetry=tel)
            import io
            from contextlib import redirect_stdout

            buf = io.StringIO()
            with patch("urllib.request.urlopen", side_effect=OSError("offline")), redirect_stdout(buf):
                ic._print_diagnostics(cli, as_json=True)
            cli_out = json.loads(buf.getvalue())
            self.assertEqual(cli_out["source"], "offline_store")
            self.assertEqual(cli_out["auto_diagnosis"]["state"], "healthy")
            self.assertNotIn("secretperson@rc.mailings.live", buf.getvalue())

    def test_thinking_stream_parser_live_sse_reasoning_and_prose_guard_prompts(self) -> None:
        from fastapi.testclient import TestClient

        # 1. Incremental split across chunk boundaries + fenced/inline code immunity
        parser = ThinkingStreamParser(enabled=True)
        chunks_in = [
            "<th",
            "ink>\nأولاً سأفحص الم",
            "لفات\n</thi",
            "nk>\nإليك الرد:\n```md\n<think>literal_inside_code</think>\n```\nولا تلمس `<think>` هنا.",
        ]
        ev_pairs = []
        for ch in chunks_in:
            ev_pairs.extend(parser.feed(ch))
        ev_pairs.extend(parser.flush())
        reasons = "".join(v for k, v in ev_pairs if k == "reason")
        texts = "".join(v for k, v in ev_pairs if k == "text")
        self.assertEqual(reasons, "أولاً سأفحص الملفات\n")
        self.assertIn("<think>literal_inside_code</think>", texts)
        self.assertIn("`<think>`", texts)
        self.assertFalse(texts.startswith("\n"))

        r2, t2 = split_thinking_and_text("<thinking>plan step</thinking>\nAnswer ready")
        self.assertEqual(r2, "plan step")
        self.assertEqual(t2, "Answer ready")

        # 1b. Split fence delimiter across chunks + real <think> AFTER closing a code fence in same chunk
        p2 = ThinkingStreamParser(enabled=True)
        evs2 = []
        for ch in ["intro\n``", "`md\n<think>in_fence</think>\n```\n<think>after_fence</think>\nDone."]:
            evs2.extend(p2.feed(ch))
        evs2.extend(p2.flush())
        self.assertEqual("".join(v for k, v in evs2 if k == "reason"), "after_fence")
        self.assertIn("<think>in_fence</think>", "".join(v for k, v in evs2 if k == "text"))
        self.assertNotIn("<think>after_fence</think>", "".join(v for k, v in evs2 if k == "text"))

        # 2. Bridge SSE & non-stream emit live delta.reasoning_content from upstream thinking_start/activity + <think> tags
        with tempfile.TemporaryDirectory() as td:
            accs = [
                {
                    "email": "think@rc.mailings.live",
                    "device_id": "dt1",
                    "access_token": "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjk5OTk5OTk5OTl9.s1",
                    "refresh_token": "rt1",
                    "expires_at": 9999999999,
                    "active": True,
                }
            ]
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=accs)
            app = bridge.create_app(cfg_mgr=mgr, account_store=store, telemetry_store=tel, chat_engine=eng)
            tc = TestClient(app)

            def _fake_chat_stream(**kwargs):
                yield {"type": "run_started", "run_id": "r_th", "conversation_id": "c_th", "account_email": "think@rc.mailings.live"}
                yield {"type": "thinking_start", "effort": "max"}
                yield {"type": "activity", "activity_id": "act1", "message": "Reading files", "state": "running", "detail": "src/"}
                yield {"type": "activity", "activity_id": "act1", "message": "Reading files", "state": "running", "detail": "src/"}
                yield {"type": "text", "text": "<think>سأقرأ الملف المطلوب الآن</think>\n"}
                yield {"type": "text", "text": '```tool_call\n{"name": "read", "arguments": {"filePath": "a.py"}}\n```'}
                yield {"type": "run_end", "status": "completed"}

            req_payload = {
                "model": "claude-fable-5-2",
                "messages": [{"role": "user", "content": "اقرأ a.py"}],
                "tools": [{"type": "function", "function": {"name": "read", "parameters": {"type": "object", "properties": {"filePath": {"type": "string"}}}}}],
                "stream": True,
            }
            with patch.object(eng, "chat_stream", side_effect=_fake_chat_stream):
                with tc.stream("POST", "/v1/chat/completions", json=req_payload) as resp:
                    self.assertEqual(resp.status_code, 200)
                    raw_lines = [ln for ln in resp.iter_lines() if ln.startswith("data:") and ln != "data: [DONE]"]

            deltas = [json.loads(ln[5:].strip())["choices"][0]["delta"] for ln in raw_lines]
            reason_streamed = "".join(d.get("reasoning_content", "") for d in deltas)
            self.assertIn("جاري تجهيز الاتصال", deltas[1].get("reasoning_content", ""))
            self.assertIn("تم إرسال الطلب للسيرفر", reason_streamed)
            self.assertIn("effort=max", reason_streamed)
            self.assertEqual(reason_streamed.count("Reading files"), 1)  # deduplicated identical activity_id state
            self.assertIn("سأقرأ الملف المطلوب الآن", reason_streamed)
            tc_deltas = [d["tool_calls"][0] for d in deltas if d.get("tool_calls")]
            self.assertEqual(len(tc_deltas), 1)
            self.assertEqual(tc_deltas[0]["function"]["name"], "read")
            content_streamed = "".join(d.get("content", "") for d in deltas)
            self.assertNotIn("<think>", content_streamed)

            # Non-stream preserves message.reasoning_content & strips <think> from content
            req_sync = {**req_payload, "stream": False}
            with patch.object(eng, "chat_stream", side_effect=_fake_chat_stream):
                sync_res = tc.post("/v1/chat/completions", json=req_sync)
            self.assertEqual(sync_res.status_code, 200)
            msg_out = sync_res.json()["choices"][0]["message"]
            self.assertIn("سأقرأ الملف المطلوب الآن", msg_out.get("reasoning_content", ""))
            self.assertEqual(msg_out["tool_calls"][0]["function"]["name"], "read")
            self.assertNotIn("<think>", msg_out["content"])

            # 3. Verify plain-prose outside code block directive & 24s inline pool wait config
            cfg = mgr.get()
            self.assertIn("Output Formatting (NO Unnecessary Code Boxes)", cfg.prompt_isolation["environment_scope_directive"])
            self.assertGreaterEqual(float(cfg.retry.get("max_inline_pool_wait_sec", 0)), 24.0)

    def test_select_account_second_pass_and_refresh_429_inline_wait_status_hook(self) -> None:
        from infinall_runtime import bind_stream_status_hook

        with tempfile.TemporaryDirectory() as td:
            accs = [
                {
                    "email": "exp_a@rc.mailings.live",
                    "device_id": "da",
                    "access_token": "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjEwMDB9.sa",
                    "refresh_token": "rta",
                    "expires_at": 1000,
                    "active": True,
                    "last_used_at": 10.0,
                },
                {
                    "email": "exp_b@rc.mailings.live",
                    "device_id": "db",
                    "access_token": "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjEwMDB9.sb",
                    "refresh_token": "rtb",
                    "expires_at": 1000,
                    "active": True,
                    "last_used_at": 20.0,
                },
            ]
            _, mgr, tel, store, eng = _make_isolated_env(
                Path(td),
                extra_cfg={
                    "retry": {
                        "max_inline_pool_wait_sec": 3.0,
                        "refresh_429_inline_delays_sec": [0.0],
                        "refresh_headerless_cooldown_sec": 1,
                        "cooldown_jitter_max_sec": 0.0,
                        "refresh_min_interval_sec": 0.0,
                    }
                },
                accounts=accs,
            )

            # Part 1: second pass catches account whose cooldown expired during first candidate failure
            store.set_cooldown("exp_b@rc.mailings.live", 1)

            def _ref_side_pass2(cfg, rt, device_id=None):
                if rt == "rta":
                    time.sleep(0.6)
                    raise RateLimitError("429 rate limited on /auth/refresh (1s)", retry_after_sec=1, has_server_hint=True)
                return {
                    "device_id": device_id or "db",
                    "access_token": "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjk5OTk5OTk5OTl9.okb",
                    "refresh_token": "rtb2",
                    "expires_at": 9999999999,
                }

            with patch("infinall_runtime.accounts.auth_refresh", side_effect=_ref_side_pass2):
                picked2 = store.select_account()
            self.assertEqual(picked2["email"], "exp_b@rc.mailings.live")

            # Part 2: all accounts hit /auth/refresh 429 -> inline pool_wait recovers cleanly and emits live status hook
            store.mutate(lambda rows: [r.update({"expires_at": 1000, "refresh_token": "rta" if r["email"].startswith("exp_a") else "rtb"}) for r in rows])
            store.clear_expired_cooldowns()
            ref_calls = 0

            def _ref_429_then_ok(cfg, rt, device_id=None):
                nonlocal ref_calls
                ref_calls += 1
                if ref_calls <= 4:
                    raise RateLimitError("429 rate limited on /auth/refresh (1s)", retry_after_sec=1, has_server_hint=True)
                return {
                    "device_id": device_id or "d_ok",
                    "access_token": "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjk5OTk5OTk5OTl9.okok",
                    "refresh_token": f"{rt}_new",
                    "expires_at": 9999999999,
                }

            class _Resp201:
                status_code = 201
                headers = {}

                def json(self):
                    return {"run_id": "run_ref_recover"}

            class _SseOk:
                status_code = 200
                headers = {}

                def iter_lines(self, decode_unicode=False):
                    yield b'data: {"type":"text","text":"REFRESH_RECOVER_OK"}'
                    yield b"data: [DONE]"

                def close(self):
                    pass

            class _Sess:
                def post(self, *a, **kw):
                    return _Resp201()

                def get(self, *a, **kw):
                    return _SseOk()

            statuses: list[str] = []
            with (
                patch("infinall_runtime.accounts.auth_refresh", side_effect=_ref_429_then_ok),
                patch("infinall_runtime.chat_engine.new_session", return_value=_Sess()),
                bind_stream_status_hook(statuses.append),
            ):
                res = eng.chat("after refresh 429 wait", model="claude-fable-5-2")
            self.assertEqual(res["text"], "REFRESH_RECOVER_OK")
            self.assertEqual(ref_calls, 5)
            self.assertTrue(any("تهدئة مؤقتة" in s for s in statuses))
            self.assertEqual(tel.summary()["rate_limit_hits_total"], 9)

    def test_broken_partial_tag_stub_triggers_empty_response_recovery(self) -> None:
        from fastapi.testclient import TestClient

        with tempfile.TemporaryDirectory() as td:
            _, mgr, tel, store, eng = _make_isolated_env(Path(td), accounts=[])
            app = bridge.create_app(mgr, store, tel, eng)
            tc = TestClient(app)

            def _fake_stub(**_kw):
                yield {"type": "run_started", "run_id": "r_stub", "account_email": "a@b.com"}
                yield {"type": "thinking_start", "effort": "max"}
                yield {"type": "text", "text": "<"}
                yield {"type": "run_end", "status": "completed"}

            with patch.object(eng, "chat_stream", side_effect=_fake_stub):
                r = tc.post(
                    "/v1/chat/completions",
                    json={"model": "claude-fable-5-2", "stream": True, "messages": [{"role": "user", "content": "hi"}]},
                )
            self.assertEqual(r.status_code, 200)
            self.assertIn("empty_response", r.text)
            self.assertIn("infinall_terminal_error", r.text)
            self.assertNotIn('"finish_reason": "stop"', r.text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
