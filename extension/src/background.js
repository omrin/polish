importScripts("shared.js", "api.js", "account.js", "live_core.js");

const { analyze, DEFAULT_SETTINGS } = globalThis.WA_API;
const ACC = globalThis.WA_ACCOUNT;
const ALL_DEFAULTS = Object.assign({}, DEFAULT_SETTINGS, ACC.DEFAULT_ACCOUNT);

const store = { set: (o) => chrome.storage.local.set(o) };
const deps = () => ({ identity: chrome.identity, store, fetchImpl: (...a) => fetch(...a) });

chrome.runtime.onInstalled.addListener((details) => {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({ id: "wa-fix", title: "Fix grammar & spelling", contexts: ["editable"] });
    chrome.contextMenus.create({ id: "wa-rephrase", title: "Rephrase…", contexts: ["editable"] });
  });
  if (details.reason === "install") {
    getSettings().then((s) => { if (!s.refreshToken && !s.apiKey) chrome.runtime.openOptionsPage(); });
  }
});

function runInTab(tabId, mode, frameId) {
  const opts = typeof frameId === "number" ? { frameId } : undefined;
  chrome.tabs.sendMessage(tabId, { type: "WA_RUN", mode }, opts).catch(() => {});
}

chrome.contextMenus.onClicked.addListener((info, tab) => {
  if (!tab) return;
  runInTab(tab.id, info.menuItemId === "wa-rephrase" ? "rephrase" : "fix", info.frameId);
});

chrome.commands.onCommand.addListener((command, tab) => {
  if (command === "next-issue") {
    const send = (t) => t && chrome.tabs.sendMessage(t.id, { type: "WA_LIVE_NEXT" }).catch(() => {});
    if (tab) return send(tab);
    return chrome.tabs.query({ active: true, currentWindow: true }).then(([t]) => send(t));
  }
  const mode = command === "rephrase" ? "rephrase" : "fix";
  if (tab) return runInTab(tab.id, mode);
  chrome.tabs.query({ active: true, currentWindow: true }).then(([t]) => t && runInTab(t.id, mode));
});


async function getSettings() {
  const stored = await chrome.storage.local.get(Object.keys(ALL_DEFAULTS));
  const s = Object.assign({}, ALL_DEFAULTS, stored);
  s.authMode = ACC.effectiveMode(stored);
  return s;
}

const asError = (e) => ({ code: e.code || "error", message: e.message, buyUrl: e.buyUrl });

function handle(fn, sendResponse) {
  fn().then((r) => sendResponse(r), (e) => {
    console.warn("[Polish]", e && e.code, e && e.message);
    sendResponse({ error: asError(e) });
  });
  return true; // async response
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || sender.id !== chrome.runtime.id) return false;
  switch (msg.type) {
    case "WA_ANALYZE":
      return handle(async () => {
        const s = await getSettings();
        const result = s.authMode === "api_key"
          ? await analyze(msg.text, msg.mode, s)
          : await ACC.analyzeViaServer(msg.text, msg.mode, s, deps());
        return { result };
      }, sendResponse);
    case "WA_SIGN_IN":
      return handle(async () => ({ ok: true, account: await ACC.signIn(await getSettings(), deps()) }), sendResponse);
    case "WA_SIGN_OUT":
      return handle(async () => { await ACC.signOut(await getSettings(), deps()); return { ok: true }; }, sendResponse);
    case "WA_GET_ACCOUNT":
      return handle(async () => ({ account: await ACC.fetchAccount(await getSettings(), deps()) }), sendResponse);
    case "WA_OPEN_URL": {
      const url = String(msg.url || "");
      if (/^https?:\/\//.test(url)) chrome.tabs.create({ url });
      return false;
    }
    case "WA_OPEN_OPTIONS":
      chrome.runtime.openOptionsPage();
      return false;
    default:
      return false;
  }
});

// ======================================================================= live checking
// Content scripts connect a port named "wa-live" and send {t:"check", id, blocks} / {t:"cancel", id}.
// Every request passes the privacy gates again here, then the concurrency, rate and daily limits.
const LIVE = globalThis.WA_LIVE;
const LL = globalThis.WA_SHARED.live.limits;
const liveRate = new LIVE.RateWindow(LL.requests_per_minute);
const liveInFlight = new Map(); // key -> AbortController
const liveQueue = [];          // {key, port, msg}
let livePausedUntil = 0;
let liveActive = 0;

async function liveGate(sender) {
  const s = await getSettings();
  const urls = [sender.url, sender.tab && sender.tab.url].filter(Boolean);
  for (const u of urls) {
    const st = LIVE.siteState(u, s);
    if (!st.on) return { ok: false, code: st.reason, settings: s };
  }
  if (!urls.length) return { ok: false, code: "blocked", settings: s };
  return { ok: true, settings: s };
}

async function liveCountToday() {
  const day = new Date().toISOString().slice(0, 10);
  const { liveUsage } = await chrome.storage.local.get("liveUsage");
  const u = liveUsage && liveUsage.day === day ? liveUsage : { day, n: 0 };
  return { day, n: u.n };
}

async function liveRun(job) {
  const { key, port, msg, sender } = job;
  const gate = await liveGate(sender);
  if (!gate.ok) return port.postMessage({ t: "error", id: msg.id, code: gate.code });
  if (Date.now() < livePausedUntil) return port.postMessage({ t: "error", id: msg.id, code: "rate_limit" });
  const today = await liveCountToday();
  if (today.n >= LL.requests_per_day) return port.postMessage({ t: "error", id: msg.id, code: "daily_limit" });
  if (!liveRate.allow()) return port.postMessage({ t: "error", id: msg.id, code: "rate_limit" });
  await chrome.storage.local.set({ liveUsage: { day: today.day, n: today.n + 1 } });

  const ctrl = new AbortController();
  liveInFlight.set(key, ctrl);
  const signal = AbortSignal.any([ctrl.signal, AbortSignal.timeout(globalThis.WA_SHARED.live.timeout_seconds * 1000)]);
  const blocks = (msg.blocks || []).slice(0, LL.max_blocks_per_request)
    .map((b) => ({ id: b.id, text: String(b.text).slice(0, LL.max_block_chars) }));
  try {
    const s = gate.settings;
    const issues = s.authMode === "api_key"
      ? await WA_API.liveCheck(blocks, s, (...a) => fetch(...a), signal)
      : await ACC.liveCheckViaServer(blocks, s, deps(), signal);
    port.postMessage({ t: "result", id: msg.id, issues });
  } catch (e) {
    const code = (e && e.code) || "error";
    if (code === "rate_limit") livePausedUntil = Date.now() + 60000;
    if (code !== "aborted") port.postMessage({ t: "error", id: msg.id, code });
  } finally {
    liveInFlight.delete(key);
  }
}

function livePump() {
  while (liveActive < LL.concurrency && liveQueue.length) {
    const job = liveQueue.shift();
    liveActive++;
    liveRun(job).catch(() => {}).finally(() => { liveActive--; livePump(); });
  }
}

chrome.runtime.onConnect.addListener((port) => {
  if (port.name !== "wa-live" || !port.sender || port.sender.id !== chrome.runtime.id) return;
  const pid = `${port.sender.tab ? port.sender.tab.id : "x"}:${port.sender.frameId ?? 0}`;
  port.onMessage.addListener((msg) => {
    if (!msg || typeof msg !== "object") return;
    const key = `${pid}:${msg.id}`;
    if (msg.t === "cancel") {
      const c = liveInFlight.get(key);
      if (c) c.abort();
      const i = liveQueue.findIndex((j) => j.key === key);
      if (i >= 0) liveQueue.splice(i, 1);
      return;
    }
    if (msg.t !== "check" || !Array.isArray(msg.blocks) || !msg.blocks.length) return;
    // A newer request from the same frame replaces its queued one.
    for (let i = liveQueue.length - 1; i >= 0; i--) if (liveQueue[i].pid === pid) liveQueue.splice(i, 1);
    if (liveQueue.length >= 4) liveQueue.shift();
    liveQueue.push({ key, pid, port, msg, sender: port.sender });
    livePump();
  });
  port.onDisconnect.addListener(() => {
    for (const [k, c] of liveInFlight) if (k.startsWith(pid + ":")) c.abort();
    for (let i = liveQueue.length - 1; i >= 0; i--) if (liveQueue[i].pid === pid) liveQueue.splice(i, 1);
  });
});

// The content script asks whether live checking may run on its page (it re-asks when settings change).
chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || msg.type !== "WA_LIVE_STATE" || sender.id !== chrome.runtime.id) return false;
  liveGate(sender).then((g) => sendResponse({
    on: g.ok, reason: g.ok ? "on" : g.code,
    style: g.settings.liveStyle !== false, lang: g.settings.explanationLanguage || "auto",
  }));
  return true;
});
