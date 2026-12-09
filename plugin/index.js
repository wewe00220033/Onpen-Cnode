// OpenCode Server Plugin: infinall-guard
// Strictly isolated to provider "infinall" — combines Recovery/Revert Guard
// ("No response came back from the model" / empty completions -> Revert to composer)
// and Action-First Empty-Promise Auto-Continue Guard.
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import {
  DEFAULT_PLUGIN_CONFIG,
  extractErrorDetails,
  injectInfinallSystemGuard,
  isTerminalInfinallError,
  mergePluginConfig,
  rememberHandledId,
  runRecoveryWorkflow,
  shouldAutoContinueIdle,
  unwrapData,
} from "./guard_core.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));

function loadLocalConfig() {
  try {
    const cfgPath = path.join(__dirname, "plugin_config.json");
    const raw = JSON.parse(fs.readFileSync(cfgPath, "utf8"));
    return mergePluginConfig(raw);
  } catch {
    return { ...DEFAULT_PLUGIN_CONFIG };
  }
}

function makeLogger(cfg) {
  const defaultPath = path.join(os.homedir(), ".config", "opencode", cfg.log_file_name || "infinall_guard.log");
  const file = process.env.INFINALL_GUARD_LOG || defaultPath;
  const maxBytes = Math.max(65536, Number(cfg.max_log_bytes || 1048576));
  return function logEvent(event, data = {}) {
    try {
      fs.mkdirSync(path.dirname(file), { recursive: true });
      try {
        const st = fs.statSync(file);
        if (st.size > maxBytes) {
          try { fs.unlinkSync(`${file}.1`); } catch { /* ignore */ }
          fs.renameSync(file, `${file}.1`);
        }
      } catch { /* no log yet */ }
      fs.appendFileSync(
        file,
        JSON.stringify({ ts: new Date().toISOString(), pid: process.pid, event, ...data }) + "\n",
        "utf8",
      );
    } catch { /* non-fatal */ }
  };
}

export default {
  id: DEFAULT_PLUGIN_CONFIG.plugin_id,
  async setup(ctx) {
    let disposed = false;
    const cfg = loadLocalConfig();
    const log = makeLogger(cfg);
    const shared = (globalThis.__infinallGuardShared = globalThis.__infinallGuardShared || {
      activeSessions: new Set(),
      recentSessions: new Map(),
      handledIds: new Set(),
      nudgedIds: new Set(),
      uiHandledAt: new Map(),
      subscribers: new Map(),
      eventOwner: null,
    });
    if (!shared.handledIds) shared.handledIds = new Set();
    if (!shared.nudgedIds) shared.nudgedIds = new Set();
    if (!shared.uiHandledAt) shared.uiHandledAt = new Map();
    if (!shared.subscribers) shared.subscribers = new Map();
    const handledIds = shared.handledIds;
    const nudgedIds = shared.nudgedIds;
    const uiHandledAt = shared.uiHandledAt;
    const maxMapEntries = Math.max(50, Number(cfg.max_handled_ids || 300));
    function setBounded(map, key, val) {
      map.set(key, val);
      while (map.size > maxMapEntries) {
        const oldest = map.keys().next().value;
        map.delete(oldest);
      }
    }
    const activeSessions = new Set();
    const setupToken = Symbol("infinall_guard_setup");
    const abortController = new AbortController();

    async function processSessionEvent(sessionID, eventError = null, source = "idle") {
      if (disposed || !sessionID || activeSessions.has(sessionID) || shared.activeSessions.has(sessionID)) return;
      const lastRunAt = shared.recentSessions.get(sessionID) || 0;
      const recentWindow = Math.max(500, Number(cfg.dedupe_recent_ms ?? 5000));
      const idleCoalesceWindow = Math.min(recentWindow, 1500);
      if (source === "experimental.idle" && Date.now() - lastRunAt < idleCoalesceWindow) return;
      if (source !== "experimental.idle" && Date.now() - lastRunAt < recentWindow) return;
      activeSessions.add(sessionID);
      shared.activeSessions.add(sessionID);
      try {
        const graceMs = Math.max(100, Number(cfg.desktop_ui_grace_ms ?? 1200));
        const dedupeMs = Math.max(1000, Number(cfg.ui_dedupe_window_ms ?? 15000));
        const hasNativeForm = typeof ctx?.session?.form?.create === "function"
          && typeof ctx?.session?.form?.get === "function";
        if (!hasNativeForm) {
          await new Promise((r) => setTimeout(r, graceMs));
          if (disposed) return;
          const uiTs = uiHandledAt.get(sessionID) || 0;
          if (Date.now() - uiTs < dedupeMs) {
            log("desktop_ui_handling", { sessionID, source });
            return;
          }
        }

        const session = unwrapData(await ctx.session.get({ sessionID }));
        const rawCtx = await ctx.session.context({ sessionID });
        const messages = Array.isArray(rawCtx) ? rawCtx : (Array.isArray(rawCtx?.data) ? rawCtx.data : []);

        const recOutcome = await runRecoveryWorkflow({
          ctx,
          sessionID,
          messages,
          session,
          eventError,
          handledIds,
          config: cfg,
          log,
          isDisposed: () => disposed,
          allowDiagnosticNotice: source === "session.execution.failed" || source === "experimental.idle",
        });
        if (recOutcome?.action && recOutcome.action !== "skip") {
          setBounded(shared.recentSessions, sessionID, Date.now());
          log("recovery_workflow_done", { sessionID, source, action: recOutcome.action });
          return;
        }

        // Only evaluate Action-First idle continuation on clean assistant turns (no errors)
        if (source === "experimental.idle" && !eventError && typeof ctx?.session?.synthetic === "function") {
          const idleCheck = shouldAutoContinueIdle({ messages, session, nudgedIds, config: cfg });
          if (idleCheck.action === "continue") {
            if (idleCheck.msgId) rememberHandledId(nudgedIds, idleCheck.msgId, cfg.max_handled_ids);
            setBounded(shared.recentSessions, sessionID, Date.now());
            const isPartialCutoff = idleCheck.reasonKind === "unclosed_fence" || idleCheck.reasonKind === "incomplete_stub";
            const prompt = idleCheck.preferArabic
              ? (isPartialCutoff
                  ? `[متابعة تلقائية ${idleCheck.round}/${idleCheck.maxContinues}]: ردك انقطع أو لم يكتمل كل المطلوب. كمّل فوراً من نقطة التوقف بالظبط دون إعادة ما سبق حتى تنتهي 100% من كل البنود وبالمصري الواضح.`
                  : `[متابعة تلقائية ${idleCheck.round}/${idleCheck.maxContinues}]: نفّذ استدعاء الأداة المطلوب فوراً في كتل tool_call بدون وعود نصية متوقفة، أو قدّم النتيجة النهائية كاملة إذا انتهى كل الفحص وبالمصري الواضح.`)
              : (isPartialCutoff
                  ? `[AUTO-CONTINUE ${idleCheck.round}/${idleCheck.maxContinues}]: Your reply stopped mid-block or omitted remaining items. Continue immediately from the exact stopping point without repeating prior text until 100% of requested items are finished.`
                  : `[AUTO-CONTINUE ${idleCheck.round}/${idleCheck.maxContinues}]: Do not pause on an empty promise. Invoke your concrete tool_call(s) immediately now, or deliver the complete final answer if finished.`);
            await ctx.session.synthetic({
              sessionID,
              description: idleCheck.preferArabic
                ? `🔄 متابعة تلقائية (${idleCheck.round}/${idleCheck.maxContinues})`
                : `Auto-continue (${idleCheck.round}/${idleCheck.maxContinues})`,
              text: prompt,
              metadata: { source: `${cfg.plugin_id}:action`, round: idleCheck.round, reasonKind: idleCheck.reasonKind },
            });
            log("action_auto_continue", { sessionID, round: idleCheck.round, reasonKind: idleCheck.reasonKind });
          }
        }
      } catch (err) {
        log("guard_hook_error", { sessionID, source, error: String(err?.message || err) });
      } finally {
        activeSessions.delete(sessionID);
        shared.activeSessions.delete(sessionID);
      }
    }

    function promoteNextSubscriber() {
      if (shared.eventOwner) return;
      for (const [tok, entry] of shared.subscribers.entries()) {
        if (!entry.isDisposed()) {
          entry.start();
          break;
        }
        shared.subscribers.delete(tok);
      }
    }

    function startSubscriberLoop() {
      if (disposed || shared.eventOwner || typeof ctx?.event?.subscribe !== "function") return;
      shared.eventOwner = setupToken;
      (async () => {
        try {
          const stream = ctx.event.subscribe({
            types: cfg.event_types,
            signal: abortController.signal,
          });
          for await (const ev of stream) {
            if (disposed || shared.eventOwner !== setupToken) break;
            if (ev?.type === "form.created") {
              const frm = ev?.data?.form || ev?.data;
              const sid = frm?.sessionID;
              if (sid && String(frm?.id || "").startsWith("frm_infinall_")) {
                setBounded(uiHandledAt, sid, Date.now());
              }
              continue;
            }
            if (ev?.type === "session.revert.staged") {
              const sid = ev?.data?.sessionID;
              if (sid) setBounded(uiHandledAt, sid, Date.now());
              continue;
            }
            if (ev?.type === "session.retry.scheduled") {
              const sid = ev?.data?.sessionID || ev?.sessionID;
              const retryErr = ev?.data?.error || ev?.error || null;
              const details = extractErrorDetails(retryErr);
              const rawB = String(retryErr?.response?.body || retryErr?.data?.responseBody || "");
              const isInfinallRetry = rawB.includes("infinall_terminal_error")
                || isTerminalInfinallError(details.code, details.message, cfg);
              if (sid && isInfinallRetry) {
                log("retry_intercepted", { sessionID: sid, attempt: ev?.data?.attempt ?? null, code: details.code });
                if (typeof ctx?.session?.interrupt === "function") {
                  ctx.session.interrupt({ sessionID: sid }).catch(() => {});
                }
                Promise.resolve().then(() => processSessionEvent(sid, retryErr, "session.retry.scheduled"));
              }
              continue;
            }
            const sessionID = ev?.data?.sessionID || ev?.sessionID;
            const evErr = ev?.type === "session.execution.failed" ? (ev?.data?.error || ev?.error || null) : null;
            Promise.resolve().then(() => processSessionEvent(sessionID, evErr, ev?.type || "event"));
          }
        } catch (err) {
          if (!disposed && !abortController.signal.aborted) {
            log("event_stream_error", { error: String(err?.message || err) });
          }
        } finally {
          shared.subscribers.delete(setupToken);
          if (shared.eventOwner === setupToken) {
            shared.eventOwner = null;
          }
          promoteNextSubscriber();
        }
      })();
    }

    if (typeof ctx?.event?.subscribe === "function") {
      shared.subscribers.set(setupToken, { isDisposed: () => disposed, start: startSubscriberLoop });
      if (!shared.eventOwner) {
        startSubscriberLoop();
      }
    }

    await ctx.session.hook(
      "context",
      async (ev) => {
        if (disposed) return;
        injectInfinallSystemGuard(ev, cfg);
      },
      { providerID: cfg.target_provider || "infinall" },
    );

    await ctx.session.hook("experimental.idle", async (ev) => {
      if (disposed) return;
      if (Array.isArray(ev?.background) && ev.background.length > 0) return;
      await processSessionEvent(ev?.sessionID, null, "experimental.idle");
    });

    log("plugin_setup", {
      targetProvider: cfg.target_provider,
      appVersion: ctx?.app?.version ?? null,
      hasNativeForm: typeof ctx?.session?.form?.create === "function",
      hasInterrupt: typeof ctx?.session?.interrupt === "function",
      hasCompact: typeof ctx?.session?.compact === "function",
    });

    return () => {
      disposed = true;
      shared.subscribers.delete(setupToken);
      const wasOwner = shared.eventOwner === setupToken;
      if (wasOwner) {
        shared.eventOwner = null;
      }
      abortController.abort();
      if (wasOwner) {
        promoteNextSubscriber();
      }
    };
  },
};
