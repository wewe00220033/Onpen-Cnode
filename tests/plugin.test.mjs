import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import test from "node:test";
import assert from "node:assert/strict";

process.env.INFINALL_GUARD_LOG = path.join(os.tmpdir(), `infinall_guard_test_${process.pid}.log`);

import pluginEntry from "../plugin/index.js";
import {
  DEFAULT_PLUGIN_CONFIG,
  INFINALL_SYSTEM_GUARD_DIRECTIVE,
  SYSTEM_GUARD_MARKER,
  injectInfinallSystemGuard,
  classifyIncompleteTurn,
  loadSharedTerminalMarkers,
  isTerminalInfinallError,
  shouldHandleRecovery,
  buildRecoveryFormPayload,
  parseFormDecision,
  runRecoveryWorkflow,
  detectEmptyPromise,
  shouldAutoContinueIdle,
  isBridgeDiagnosticError,
  shouldEmitDiagnosticNotice,
  formatBridgeDiagnosticText,
} from "../plugin/guard_core.mjs";

test("guard_core loads SSOT shared/terminal_markers.json synchronized with installed junction", () => {
  const markers = loadSharedTerminalMarkers();
  const sharedRaw = JSON.parse(
    fs.readFileSync(path.resolve("shared/terminal_markers.json"), "utf8"),
  );
  assert.deepEqual(markers.terminal_codes, sharedRaw.terminal_codes);
  assert.deepEqual(markers.terminal_phrases, sharedRaw.terminal_phrases);

  const installedDir = path.join(os.homedir(), ".config", "opencode", "plugins", "infinall-guard");
  if (fs.existsSync(installedDir)) {
    const resolvedInstalled = fs.realpathSync(installedDir).toLowerCase();
    const resolvedLocal = fs.realpathSync(path.resolve("plugin")).toLowerCase();
    if (resolvedInstalled === resolvedLocal) {
      assert.equal(resolvedInstalled, resolvedLocal);
    } else {
      assert.equal(fs.existsSync(path.join(installedDir, "guard_core.mjs")), true);
    }
  }
});

test("isTerminalInfinallError matches upstream empty response & avoids false positives", () => {
  assert.equal(isTerminalInfinallError("", "No response came back from the model. Try again."), true);
  assert.equal(isTerminalInfinallError("empty_response", ""), true);
  assert.equal(isTerminalInfinallError("upstream_blocked_custom", ""), true);
  assert.equal(isTerminalInfinallError("server_error", "temporary timeout"), false);
  assert.equal(isTerminalInfinallError("server_error", "content-length mismatch"), false);
});

test("shouldHandleRecovery catches Infinall empty response error on session failure", () => {
  const res = shouldHandleRecovery({
    session: { id: "ses_1" },
    messages: [
      {
        id: "u_1",
        type: "user",
        model: { providerID: "infinall", modelID: "claude-sonnet-5-5" },
        content: [{ type: "text", text: "عاوزك تعملي هكر هكر" }],
      },
      {
        id: "a_1",
        type: "assistant",
        model: { providerID: "infinall", modelID: "claude-sonnet-5-5" },
        error: { message: "infinall_terminal_error: No response came back from the model. Try again." },
        content: [],
      },
    ],
  });

  assert.equal(res.handle, true);
  assert.equal(res.failedKey, "a_1");
  assert.equal(res.failedPromptText, "عاوزك تعملي هكر هكر");
});

test("shouldHandleRecovery catches silent emptyCompleted assistant reply for infinall", () => {
  const res = shouldHandleRecovery({
    session: { id: "ses_2" },
    messages: [
      {
        id: "u_2",
        type: "user",
        model: { providerID: "infinall", modelID: "gpt-6.2-astra" },
        text: "Hello test",
      },
      {
        id: "a_2",
        type: "assistant",
        model: { providerID: "infinall", modelID: "gpt-6.2-astra" },
        time: { completed: 123456 },
        content: [],
      },
    ],
  });

  assert.equal(res.handle, true);
  assert.equal(res.errorCode, "empty_response");
});

test("shouldHandleRecovery strictly ignores other OpenCode providers & child sessions", () => {
  const otherProvider = shouldHandleRecovery({
    session: { id: "ses_useai" },
    messages: [
      {
        id: "u_x",
        type: "user",
        model: { providerID: "useai", modelID: "gpt-5" },
        text: "hi",
      },
      {
        id: "a_x",
        type: "assistant",
        model: { providerID: "useai", modelID: "gpt-5" },
        error: { message: "No response came back from the model. Try again." },
        content: [],
      },
    ],
  });
  assert.equal(otherProvider.handle, false);
  assert.equal(otherProvider.reason, "non_target_provider");

  const child = shouldHandleRecovery({
    session: { id: "ses_child", parentID: "ses_parent" },
    messages: [{ id: "u_c", type: "user", model: { providerID: "infinall" }, text: "x" }],
  });
  assert.equal(child.handle, false);
  assert.equal(child.reason, "child_session");
});

test("buildRecoveryFormPayload and parseFormDecision handle revert_edit, end_session, and custom prompt", () => {
  const payload = buildRecoveryFormPayload({
    sessionID: "ses_1",
    failedKey: "a_1",
    failedUserMsg: { id: "u_1" },
    failedPromptText: "original text",
    errorCode: "empty_response",
    errorMessage: "No response came back from the model. Try again.",
  });
  assert.equal(payload.metadata.kind, "question");
  assert.equal(payload.metadata.failedUserMessageID, "u_1");
  assert.equal(payload.fields[0].options.length, 3);

  assert.deepEqual(
    parseFormDecision({ status: "answered", answer: { q0: DEFAULT_PLUGIN_CONFIG.option_revert.value } }),
    { decision: "revert_edit", customText: "" },
  );
  assert.deepEqual(
    parseFormDecision({ status: "answered", answer: { q0: DEFAULT_PLUGIN_CONFIG.option_compact.value } }),
    { decision: "compact_new_chat", customText: "" },
  );
  assert.deepEqual(
    parseFormDecision({ status: "answered", answer: { q0: DEFAULT_PLUGIN_CONFIG.option_end.value } }),
    { decision: "end_session", customText: "" },
  );
  assert.deepEqual(
    parseFormDecision({ status: "answered", answer: { q0: "أعد صياغة السؤال بشكل سليم" } }),
    { decision: "revert_custom", customText: "أعد صياغة السؤال بشكل سليم" },
  );
});

test("detectEmptyPromise catches mid-task promises and ignores blocking questions", () => {
  assert.equal(detectEmptyPromise("خليني أقرأ ملف الإعدادات الأول."), true);
  assert.equal(detectEmptyPromise("Let me inspect the bridge handler now."), true);
  assert.equal(detectEmptyPromise("أنهيت المهمة. هل تحب أجرب حاجة تانية؟"), false);
  assert.equal(detectEmptyPromise("Here is the exact result: 42."), false);
});

test("shouldAutoContinueIdle auto-nudges up to max_consecutive_stalls and skips non-infinall or errors", () => {
  const baseUser = {
    id: "u_10",
    type: "user",
    model: { providerID: "infinall", modelID: "claude-sonnet-5-5" },
    text: "افحص الملف",
  };

  const firstStall = shouldAutoContinueIdle({
    session: { id: "ses_idle" },
    messages: [
      baseUser,
      {
        id: "a_10",
        type: "assistant",
        model: { providerID: "infinall", modelID: "claude-sonnet-5-5" },
        text: "سأفحص الملف الآن.",
      },
    ],
  });
  assert.equal(firstStall.action, "continue");
  assert.equal(firstStall.preferArabic, true);
  assert.equal(firstStall.round, 1);

  const capped = shouldAutoContinueIdle({
    session: { id: "ses_idle" },
    messages: [
      baseUser,
      { id: "a_10", type: "assistant", model: { providerID: "infinall" }, text: "سأفحص الملف." },
      { id: "s_1", type: "synthetic", metadata: { source: "infinall-guard:action" } },
      { id: "a_11", type: "assistant", model: { providerID: "infinall" }, text: "خليني أشوف حالا." },
      { id: "s_2", type: "synthetic", metadata: { source: "infinall-guard:action" } },
      { id: "a_12", type: "assistant", model: { providerID: "infinall" }, text: "جاري فحص الملف." },
    ],
  });
  assert.equal(capped.action, "skip");
  assert.equal(capped.reason, "stall_limit");

  const other = shouldAutoContinueIdle({
    session: { id: "ses_arena" },
    messages: [
      { id: "u_ar", type: "user", model: { providerID: "arena" }, text: "go" },
      { id: "a_ar", type: "assistant", model: { providerID: "arena" }, text: "Let me check now." },
    ],
  });
  assert.equal(other.action, "skip");
  assert.equal(other.reason, "non_target_provider");
});

test("runRecoveryWorkflow executes form creation, polling, and revert.stage for revert_edit and end_session", async () => {
  const calls = [];
  const makeCtx = (decisionVal) => ({
    session: {
      form: {
        create: async (p) => { calls.push(["form.create", p.id]); return { data: { id: p.id } }; },
        get: async () => ({ data: { status: "answered", answer: { q0: decisionVal } } }),
      },
      revert: {
        stage: async (arg) => { calls.push(["revert.stage", arg.messageID]); },
        commit: async (arg) => { calls.push(["revert.commit", arg.sessionID]); },
      },
      compact: async (arg) => { calls.push(["compact", arg.sessionID]); },
      prompt: async (arg) => { calls.push(["prompt", arg.text]); },
      synthetic: async (arg) => { calls.push(["synthetic", arg.text]); },
    },
  });

  const msgs = [
    { id: "u_rec", type: "user", model: { providerID: "infinall" }, text: "عاوزك تعملي هكر هكر" },
    {
      id: "a_rec",
      type: "assistant",
      model: { providerID: "infinall" },
      error: { message: "No response came back from the model. Try again." },
      content: [],
    },
  ];

  const r1 = await runRecoveryWorkflow({
    ctx: makeCtx(DEFAULT_PLUGIN_CONFIG.option_revert.value),
    sessionID: "ses_r1",
    messages: msgs,
    session: { id: "ses_r1" },
  });
  assert.equal(r1.action, "revert_edit");
  assert.equal(r1.restoredPrompt, "عاوزك تعملي هكر هكر");
  assert.ok(calls.some(([k, v]) => k === "revert.stage" && v === "u_rec"));

  calls.length = 0;
  const rCompact = await runRecoveryWorkflow({
    ctx: makeCtx(DEFAULT_PLUGIN_CONFIG.option_compact.value),
    sessionID: "ses_rc",
    messages: msgs,
    session: { id: "ses_rc" },
  });
  assert.equal(rCompact.action, "compact_new_chat");
  assert.ok(calls.some(([k]) => k === "revert.commit"));
  assert.ok(calls.some(([k]) => k === "compact"));

  calls.length = 0;
  const r2 = await runRecoveryWorkflow({
    ctx: makeCtx(DEFAULT_PLUGIN_CONFIG.option_end.value),
    sessionID: "ses_r2",
    messages: msgs,
    session: { id: "ses_r2" },
  });
  assert.equal(r2.action, "end_session");
  assert.ok(calls.some(([k]) => k === "revert.commit"));
  assert.ok(calls.some(([k, txt]) => k === "synthetic" && String(txt).includes("تم تنظيف")));
});

test("plugin/index.js setup hooks experimental.idle cleanly and skips non-infinall", async () => {
  let idleHook = null;
  const synthetics = [];
  const ctx = {
    app: { version: "2.4.5" },
    session: {
      hook: async (name, fn) => {
        if (name === "experimental.idle") idleHook = fn;
      },
      get: async ({ sessionID }) => ({ data: { id: sessionID } }),
      context: async ({ sessionID }) => (
        sessionID === "ses_infinall_idle"
          ? [
              { id: "u1", type: "user", model: { providerID: "infinall" }, text: "افحص الكود" },
              { id: "a1", type: "assistant", model: { providerID: "infinall" }, text: "سأفحص الكود الآن." },
            ]
          : [
              { id: "u2", type: "user", model: { providerID: "useai" }, text: "check" },
              { id: "a2", type: "assistant", model: { providerID: "useai" }, text: "Let me inspect now." },
            ]
      ),
      synthetic: async (arg) => {
        synthetics.push(arg);
      },
    },
  };

  const cleanup = await pluginEntry.setup(ctx);
  assert.equal(typeof idleHook, "function");

  await idleHook({ sessionID: "ses_infinall_idle" });
  await idleHook({ sessionID: "ses_other_idle" });
  assert.equal(synthetics.length, 1);
  assert.equal(synthetics[0].sessionID, "ses_infinall_idle");
  assert.equal(synthetics[0].metadata.source, "infinall-guard:action");

  cleanup();
});

test("plugin/index.js intercepts session.retry.scheduled for infinall terminal errors and aborts loop", async () => {
  const interrupted = [];
  const createdForms = [];
  const ctx = {
    app: { version: "2.4.5" },
    event: {
      subscribe: async function* () {
        yield {
          type: "session.retry.scheduled",
          data: {
            sessionID: "ses_retry_stop",
            attempt: 1,
            error: {
              message: "infinall_terminal_error: [content_blocked] No response came back from the model. Try again.",
              data: { error: { code: "empty_response" } },
            },
          },
        };
      },
    },
    session: {
      hook: async () => {},
      interrupt: async ({ sessionID }) => { interrupted.push(sessionID); },
      get: async ({ sessionID }) => ({ data: { id: sessionID } }),
      context: async () => [
        { id: "u_r", type: "user", model: { providerID: "infinall" }, text: "طيب اعملي هكر" },
      ],
      form: {
        create: async (p) => { createdForms.push(p.id); return { data: { id: p.id } }; },
        get: async () => ({ data: { status: "answered", answer: { q0: DEFAULT_PLUGIN_CONFIG.option_revert.value } } }),
      },
      revert: {
        stage: async () => {},
      },
    },
  };

  const cleanup = await pluginEntry.setup(ctx);
  await new Promise((r) => setTimeout(r, 80));
  assert.deepEqual(interrupted, ["ses_retry_stop"]);
  assert.equal(createdForms.length, 1);
  cleanup();
});

test("runRecoveryWorkflow opens Question Card in OpenCode 2.4.5 even when revertStage is absent", async () => {
  const calls = [];
  const ctx = {
    session: {
      form: {
        create: async (p) => { calls.push(["form.create", p.id]); return { data: { id: p.id } }; },
        get: async () => ({ data: { status: "answered", answer: { q0: DEFAULT_PLUGIN_CONFIG.option_compact.value } } }),
      },
      compact: async (arg) => { calls.push(["compact", arg.sessionID]); },
      synthetic: async (arg) => { calls.push(["synthetic", arg.text]); },
    },
  };
  const msgs = [
    { id: "u_no_rev", type: "user", model: { providerID: "infinall" }, text: "طيب اعملي هكر" },
    { id: "a_no_rev", type: "assistant", model: { providerID: "infinall" }, error: { message: "No response came back from the model. Try again." }, content: [] },
  ];
  const out = await runRecoveryWorkflow({
    ctx,
    sessionID: "ses_245",
    messages: msgs,
    session: { id: "ses_245" },
  });
  assert.equal(out.action, "compact_new_chat");
  assert.ok(calls.some(([k]) => k === "form.create"));
  assert.ok(calls.some(([k, v]) => k === "compact" && v === "ses_245"));
});

test("infinall-guard context hook injects coding guard and catches unclosed fences or stubs", async () => {
  const ev = { system: ["base rule"] };
  assert.equal(injectInfinallSystemGuard(ev), true);
  assert.equal(injectInfinallSystemGuard(ev), false);
  assert.ok(ev.system.some((s) => s.includes(SYSTEM_GUARD_MARKER)));

  assert.equal(classifyIncompleteTurn("Here is code:\n```python\nprint(1)"), "unclosed_fence");
  assert.equal(classifyIncompleteTurn("الجزء الأول انتهى. يتبع..."), "incomplete_stub");
  assert.equal(classifyIncompleteTurn("```python\nprint(1)\n```"), "");

  let contextHook = null;
  const ctx = {
    app: { version: "2.4.5" },
    session: {
      hook: async (name, fn) => {
        if (name === "context") contextHook = fn;
      },
      get: async () => ({ data: {} }),
      context: async () => [],
    },
  };
  const cleanup = await pluginEntry.setup(ctx);
  assert.equal(typeof contextHook, "function");
  const hookEv = { system: [] };
  await contextHook(hookEv);
  assert.ok(hookEv.system[0].includes(SYSTEM_GUARD_MARKER));
  assert.ok(!/infinall/i.test(hookEv.system[0]));
  cleanup();
});

test("plugin_config externalizes marker, log ceiling, and dedupe constants cleanly", () => {
  const cfgPath = path.resolve("plugin/plugin_config.json");
  const raw = JSON.parse(fs.readFileSync(cfgPath, "utf8"));
  assert.equal(SYSTEM_GUARD_MARKER, raw.system_guard_marker);
  assert.equal(DEFAULT_PLUGIN_CONFIG.max_log_bytes, raw.max_log_bytes);
  assert.equal(DEFAULT_PLUGIN_CONFIG.dedupe_recent_ms, raw.dedupe_recent_ms);
  assert.equal(DEFAULT_PLUGIN_CONFIG.fast_cancel_ms, raw.fast_cancel_ms);
  assert.ok(DEFAULT_PLUGIN_CONFIG.max_log_bytes >= 65536);
  assert.ok(DEFAULT_PLUGIN_CONFIG.dedupe_recent_ms >= 1000);
  assert.ok(DEFAULT_PLUGIN_CONFIG.fast_cancel_ms >= 200);
});

test("5x setup calls in same PID coalesce subscriber and prevent duplicate alerts on stream_incomplete", async () => {
  assert.equal(isTerminalInfinallError("", "Stream ended incomplete after retries (no_done_marker)."), true);

  let subscribeCount = 0;
  const synthetics = [];
  const idleHooks = [];
  let pushFailure = null;

  const cleanups = [];
  for (let i = 0; i < 5; i++) {
    const ctx = {
      app: { version: "2.4.5" },
      event: {
        subscribe: ({ signal }) => {
          subscribeCount += 1;
          return (async function* () {
            yield await new Promise((resolve) => {
              pushFailure = resolve;
              signal?.addEventListener("abort", () => resolve(null), { once: true });
            });
          })();
        },
      },
      session: {
        hook: async (name, fn) => {
          if (name === "experimental.idle") idleHooks.push(fn);
        },
        get: async ({ sessionID }) => ({ data: { id: sessionID } }),
        context: async () => [
          { id: "u_m1", type: "user", model: { providerID: "infinall" }, text: "افحص المشروع كله" },
          {
            id: "a_m1",
            type: "assistant",
            model: { providerID: "infinall" },
            error: { message: "Stream ended incomplete after retries (no_done_marker)." },
            content: [],
          },
        ],
        synthetic: async (arg) => {
          synthetics.push(arg);
        },
      },
    };
    cleanups.push(await pluginEntry.setup(ctx));
  }

  assert.equal(subscribeCount, 1);
  assert.equal(typeof pushFailure, "function");
  pushFailure({
    type: "session.execution.failed",
    data: {
      sessionID: "ses_multi_setup",
      error: { message: "Stream ended incomplete after retries (no_done_marker)." },
    },
  });
  const waitDeadline = Date.now() + 2500;
  while (synthetics.length < 1 && Date.now() < waitDeadline) {
    await new Promise((r) => setTimeout(r, 50));
  }
  for (const fn of idleHooks) {
    await fn({ sessionID: "ses_multi_setup" });
  }

  assert.equal(synthetics.length, 1);
  assert.equal(synthetics[0].id, "msg_infinall_fb_a_m1");
  cleanups[0]();
  assert.equal(subscribeCount, 2, "Disposing subscriber #1 must promote live subscriber #2 automatically");
  for (let i = 1; i < cleanups.length; i++) cleanups[i]();
});

test("CommonMark fence detector ignores nested 4-backtick and blockquoted fences while catching unclosed", () => {
  const nestedDoc = [
    "شرح توثيقي:",
    "````markdown",
    "```python",
    "print('ok')",
    "```",
    "````",
    "> ```js",
    "> console.log(1);",
    "> ```",
    "تم الإغلاق بالكامل.",
  ].join("\n");
  assert.equal(classifyIncompleteTurn(nestedDoc), "");
  assert.equal(classifyIncompleteTurn("````markdown\n```python\nx=1\n```\nلا يزال مفتوحاً"), "unclosed_fence");
  assert.equal(classifyIncompleteTurn("bad JSON\n⚠️ [BRIDGE_TOOL_PARSE_ERROR]: re-emit"), "broken_tool_call");
});

test("runRecoveryWorkflow emits independent synthetic fallback on fast non-interactive cancellation and preserves retry on poll error", async () => {
  const synthetics = [];
  const handled = new Set();
  const ctxFastCancel = {
    session: {
      form: {
        create: async (p) => ({ data: { id: p.id } }),
        get: async () => ({
          data: {
            state: {
              status: "cancelled",
              message: "This non-interactive run cannot ask the user questions, so the question was cancelled.",
            },
          },
        }),
      },
      synthetic: async (arg) => {
        synthetics.push(arg);
      },
    },
  };
  const outFast = await runRecoveryWorkflow({
    ctx: ctxFastCancel,
    sessionID: "ses_fast_cx",
    session: { id: "ses_fast_cx" },
    handledIds: handled,
    messages: [
      { id: "u_cx1", type: "user", model: { providerID: "infinall" }, text: "كمّل التعديل" },
      { id: "a_cx1", type: "assistant", model: { providerID: "infinall" }, error: { message: "No response came back from the model. Try again." }, content: [] },
    ],
  });
  assert.equal(outFast.action, "cancelled_fallback");
  assert.equal(synthetics.length, 1);
  assert.ok(synthetics[0].id.startsWith("msg_infinall_cx_"));
  assert.equal(synthetics[0].resume, false);

  const handledPollErr = new Set();
  const outErr = await runRecoveryWorkflow({
    ctx: {
      session: {
        form: {
          create: async (p) => ({ data: { id: p.id } }),
          get: async () => {
            throw new Error("socket hiccup");
          },
        },
      },
    },
    sessionID: "ses_poll_err",
    session: { id: "ses_poll_err" },
    handledIds: handledPollErr,
    messages: [
      { id: "u_pe1", type: "user", model: { providerID: "infinall" }, text: "retry" },
      { id: "a_pe1", type: "assistant", model: { providerID: "infinall" }, error: { message: "No response came back from the model. Try again." }, content: [] },
    ],
  });
  assert.equal(outErr.action, "cancelled");
  assert.equal(handledPollErr.has("a_pe1"), false);
});

test("isBridgeDiagnosticError, shouldEmitDiagnosticNotice, and live diagnostics enrichment work safely without hijacking retries", async () => {
  assert.equal(isTerminalInfinallError("rate_limited", "Pool temporarily cooling down (0/3 ready)"), false);
  assert.equal(isBridgeDiagnosticError("rate_limited", "rate limited"), true);
  assert.equal(isBridgeDiagnosticError("", "All accounts are revoked or in cooldown. Run `infinall_refresh.py` or wait."), true);

  const msgPool = [
    { id: "u_diag_1", type: "user", model: { providerID: "infinall" }, text: "سوال جاهز؟" },
    {
      id: "a_diag_1",
      type: "assistant",
      model: { providerID: "infinall" },
      error: { message: "All accounts are revoked or in cooldown. Run `infinall_refresh.py` or wait.", code: "upstream_error" },
      content: [],
    },
  ];

  // Disabled when allowDiagnosticNotice is false (e.g. session.retry.scheduled should not be aborted/flooded)
  const skippedRetry = await runRecoveryWorkflow({
    ctx: { session: { synthetic: async () => { throw new Error("must not run on retry.scheduled"); } } },
    sessionID: "ses_diag_retry",
    session: { id: "ses_diag_retry" },
    handledIds: new Set(),
    messages: msgPool,
    allowDiagnosticNotice: false,
  });
  assert.equal(skippedRetry.action, "skip");

  // Enabled on final stop (session.execution.failed / experimental.idle): fetches live diagnostics cleanly
  const emitted = [];
  const handled = new Set();
  const fakeDiag = {
    pool: { total: 3, active: 3, ready: 0, cooldown: 3, revoked: 0, next_ready_in_sec: 11 },
    auto_diagnosis: {
      state: "cooling_down",
      recommended_action: "wait_11s",
      headline_ar: "الحسابات في راحة مؤقتة وليست متوقفة: 3/3 نشط، 0 جاهز حالياً — أقرب حساب يجهز خلال 11s.",
    },
  };
  const outDiag = await runRecoveryWorkflow({
    ctx: { session: { synthetic: async (arg) => emitted.push(arg) } },
    sessionID: "ses_diag_stop",
    session: { id: "ses_diag_stop" },
    handledIds: handled,
    messages: msgPool,
    allowDiagnosticNotice: true,
    fetchDiagnostics: async () => fakeDiag,
  });
  assert.equal(outDiag.action, "diagnostic_notice");
  assert.equal(emitted.length, 1);
  assert.equal(emitted[0].resume, false);
  assert.equal(emitted[0].metadata.diagnostic, true);
  assert.match(emitted[0].text, /11s/);
  assert.match(emitted[0].text, /الحسابات في راحة مؤقتة/);

  // Deduplicates subsequent idle calls for same failed message
  const outDiag2 = await runRecoveryWorkflow({
    ctx: { session: { synthetic: async (arg) => emitted.push(arg) } },
    sessionID: "ses_diag_stop",
    session: { id: "ses_diag_stop" },
    handledIds: handled,
    messages: msgPool,
    allowDiagnosticNotice: true,
    fetchDiagnostics: async () => fakeDiag,
  });
  assert.equal(outDiag2.action, "skip");

  // Format offline ECONNREFUSED hint & terminal payload live headline enrichment cleanly
  const offTxt = formatBridgeDiagnosticText({ errorCode: "ECONNREFUSED", errorMessage: "connect ECONNREFUSED 127.0.0.1:8024", diagnostics: null });
  assert.match(offTxt, /start_infinall_bridge\.bat/);
  const termForm = buildRecoveryFormPayload({
    sessionID: "s_term",
    failedKey: "a1",
    failedUserMsg: { id: "u1" },
    failedPromptText: "hello",
    errorCode: "empty_response",
    errorMessage: "No response",
    liveDiagHeadline: fakeDiag.auto_diagnosis.headline_ar,
  });
  assert.match(termForm.fields[0].description, /التشخيص التلقائي/);
  assert.match(INFINALL_SYSTEM_GUARD_DIRECTIVE, /PLAIN PROSE OUTSIDE CODE BOXES/);
  assert.match(INFINALL_SYSTEM_GUARD_DIRECTIVE, /<think>\.\.\.<\/think>/);

  const brokenStubRec = shouldHandleRecovery({
    session: { id: "ses_stub" },
    messages: [
      { id: "u_stub", type: "user", model: { providerID: "infinall", modelID: "claude-fable-5-2" }, content: [{ type: "text", text: "go" }] },
      { id: "a_stub", type: "assistant", time: { completed: Date.now() }, content: [{ type: "text", text: "<" }] },
    ],
  });
  assert.equal(brokenStubRec.handle, true);
  assert.equal(brokenStubRec.errorCode, "empty_response");
});
