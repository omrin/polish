// Live checking controller: watches the focused text box, checks changed paragraphs after a pause,
// draws underlines and handles Accept / Dismiss. Sends nothing unless the background says this page is on.
(function () {
  if (globalThis.__waLiveLoaded) return;
  globalThis.__waLiveLoaded = true;
  const L = globalThis.WA_LIVE;
  const R = globalThis.WA_LIVE_RENDER;
  const D = globalThis.WA_DOM;
  const LIM = globalThis.WA_SHARED.live.limits;

  let state = { on: false, reason: "off", style: true, lang: "auto" };
  const cache = new L.LruCache(LIM.cache_blocks);
  const dismissed = new Set();
  const everPassword = new WeakSet();
  let field = null;      // {el, kind: "control"|"rich", model?, restyle}
  let overlay = null;
  let port = null;
  let seq = 0;
  let pending = null;    // {id, blocks}
  let timer = null;
  let lastShown = [];    // [{text, start, issues}]
  let items = [];        // rendered underline items
  let lastError = null;
  let renderScheduled = false;
  let slowPasses = 0;

  const key = (text) => L.cacheKey({ explanationLanguage: state.lang, liveStyle: state.style }, text);
  const issueKey = (i) => `${i.type}|${i.original}|${i.replacement}`;
  const button = () => globalThis.WA_BUTTON;

  // ---------------------------------------------------------------- settings
  async function refreshState() {
    try {
      const s = await chrome.runtime.sendMessage({ type: "WA_LIVE_STATE" });
      if (s) state = s;
    } catch (e) { state = { on: false, reason: "off" }; }
    if (!state.on) detach();
    else attachTo(D.deepActiveElement());
  }
  chrome.storage.onChanged.addListener((changes) => {
    if (Object.keys(changes).some((k) => k.startsWith("live") || k === "explanationLanguage" || k === "authMode")) refreshState();
  });

  // ---------------------------------------------------------------- attach / detach
  function eligible(el) {
    return el && state.on && !L.isSensitiveField(el, everPassword) && location.hostname !== "docs.google.com";
  }

  function attachTo(node) {
    const el = D.editableRoot(node);
    if (!eligible(el)) { if (field && field.el !== el) detach(); return; }
    if (field && field.el === el) return;
    detach();
    field = { el, kind: D.isTextControl(el) ? "control" : "rich", restyle: true };
    if (!overlay) overlay = new R.Overlay();
    overlay.attach();
    overlay.onAccept = accept;
    overlay.onDismiss = dismiss;
    overlay.onClose = () => field && field.el.focus();
    overlay.onNext = (item, dir) => openIssue(item, dir);
    if (field.kind === "rich") {
      field.observer = new MutationObserver(() => { if (!field) return; update(); schedule(LIM.debounce_ms); });
      field.observer.observe(el, { characterData: true, childList: true, subtree: true });
    }
    field.resize = new ResizeObserver(() => { if (field) { field.restyle = true; scheduleRender(); } });
    field.resize.observe(el);
    lastShown = [];
    update();
    schedule(LIM.first_check_ms);
  }

  function detach() {
    clearTimeout(timer);
    cancelPending();
    if (field) {
      if (field.observer) field.observer.disconnect();
      if (field.resize) field.resize.disconnect();
    }
    field = null;
    items = [];
    lastShown = [];
    if (overlay) overlay.detach();
    if (button()) button().setBadge(null);
  }

  // ---------------------------------------------------------------- reading
  function readText() {
    if (field.kind === "control") return field.el.value || "";
    field.model = R.buildModel(field.el);
    return field.model.text;
  }

  /** Recompute what to show from the cache (and carried-over issues while a check is pending), then draw. */
  function update() {
    if (!field || !field.el.isConnected) return detach();
    const text = readText();
    field.text = text;
    if (text.length > LIM.max_field_chars) {
      lastShown = []; items = []; overlay.clear();
      return badge({ state: "paused", title: "Too long to check live. Select text and use the P button instead." });
    }
    const blocks = L.splitBlocks(text);
    const sameShape = lastShown.length === blocks.length;
    const shown = blocks.map((b, i) => {
      let issues = cache.get(key(b.text));
      if (!issues && sameShape && lastShown[i]) {
        issues = lastShown[i].text === b.text ? lastShown[i].issues : L.carryOver(lastShown[i].text, lastShown[i].issues, b.text);
      }
      return { text: b.text, start: b.start, issues: (issues || []).filter((x) => !dismissed.has(issueKey(x))) };
    });
    lastShown = shown;
    render();
    updateBadge();
  }

  function render() {
    if (!field || !overlay) return;
    const t0 = performance.now();
    const list = [];
    for (const b of lastShown) {
      for (const i of b.issues) {
        if (list.length >= LIM.max_issues_shown) break;
        const s = b.start + i.start, e = b.start + i.end;
        const rects = field.kind === "control"
          ? overlay.controlRects(field.el, field.text, s, e, field.restyle)
          : overlay.richRects(field.model, field.el, s, e);
        field.restyle = false;
        list.push({ rects, issue: { ...i, key: `${s}:${issueKey(i)}` }, abs: s, block: b });
      }
    }
    items = list;
    overlay.setUnderlines(list.filter((x) => x.rects.length));
    if (performance.now() - t0 > 8) slowPasses++; else slowPasses = Math.max(0, slowPasses - 1);
  }

  function scheduleRender() {
    if (renderScheduled || !field) return;
    renderScheduled = true;
    requestAnimationFrame(() => {
      renderScheduled = false;
      if (!field) return;
      if (field.kind === "rich") field.model = R.buildModel(field.el);
      render();
    });
  }

  function badge(b) { if (button()) button().setBadge(b); }

  function updateBadge() {
    if (lastError) return;
    const all = lastShown.flatMap((b) => b.issues);
    const errors = all.filter((i) => i.type !== "style").length;
    const style = all.length - errors;
    const open = () => openIssue(null, 1);
    if (pending) return badge({ state: "wait", title: "Polish is checking…" });
    if (errors) return badge({ state: "issues", count: all.length, title: `${errors} spelling/grammar${style ? `, ${style} style` : ""}. Click to review.`, onClick: open });
    if (style) return badge({ state: "style", count: style, title: `${style} style suggestion${style > 1 ? "s" : ""}. Click to review.`, onClick: open });
    badge({ state: "ok", title: "No issues found" });
  }

  // ---------------------------------------------------------------- checking
  function schedule(ms) {
    clearTimeout(timer);
    timer = setTimeout(check, ms);
  }

  function ensurePort() {
    if (port) return port;
    port = chrome.runtime.connect({ name: "wa-live" });
    port.onMessage.addListener(onResult);
    port.onDisconnect.addListener(() => { port = null; pending = null; });
    return port;
  }

  function check() {
    if (!field || document.hidden || pending) return;
    const text = readText();
    field.text = text;
    if (text.length > LIM.max_field_chars) return update();
    const plan = L.planRequest(L.splitBlocks(text), (t) => cache.has(key(t)));
    if (!plan.length) return updateBadge();
    pending = { id: ++seq, blocks: plan };
    lastError = null;
    updateBadge();
    try { ensurePort().postMessage({ t: "check", id: pending.id, blocks: plan }); } catch (e) { port = null; pending = null; }
  }

  function cancelPending() {
    if (pending && port) { try { port.postMessage({ t: "cancel", id: pending.id }); } catch (e) { /* gone */ } }
    pending = null;
  }

  const ERROR_TITLES = {
    no_api_key: "Live checking needs your API key. Open Polish options.",
    auth: "Your API key was rejected. Open Polish options.",
    signed_out: "Sign in to Polish to keep live checking.",
    no_credits: "Out of credits. Live checking is paused.",
    rate_limit: "Live checking paused for a minute (too many checks).",
    daily_limit: "Daily live-checking limit reached.",
    blocked: "Live checking is off on this site.",
  };

  function onResult(msg) {
    if (!pending || msg.id !== pending.id) return;
    const sent = pending.blocks;
    pending = null;
    if (msg.t === "error") {
      if (msg.code === "aborted") return;
      lastError = msg.code;
      badge({ state: "paused", title: ERROR_TITLES[msg.code] || "Live checking hit a problem. It will retry.", onClick: () => chrome.runtime.sendMessage({ type: "WA_OPEN_OPTIONS" }) });
      if (!["no_api_key", "auth", "signed_out", "no_credits", "daily_limit", "blocked"].includes(msg.code)) {
        setTimeout(() => { lastError = null; if (field) schedule(0); }, msg.code === "rate_limit" ? 60000 : 5000);
      }
      return;
    }
    const byBlock = new Map();
    for (const i of msg.issues || []) {
      if (!byBlock.has(i.block)) byBlock.set(i.block, []);
      byBlock.get(i.block).push(i);
    }
    for (const b of sent) {
      const located = L.locateAll(b.text, byBlock.get(b.id) || [])
        .map(({ type, original, replacement, explanation, start, end }) => ({ type, original, replacement, explanation, start, end }));
      cache.set(key(b.text), located);
    }
    if (!field) return;
    update();
    if (L.planRequest(L.splitBlocks(field.text), (t) => cache.has(key(t))).length) schedule(500);
  }

  // ---------------------------------------------------------------- accept / dismiss / keyboard
  function accept(item) {
    if (!field) return;
    const text = readText();
    const b = item.block;
    let blockText = b.text, start = item.abs, relStart = item.issue.start, relEnd = item.issue.end;
    if (text.slice(start, start + item.issue.original.length) !== item.issue.original) {
      // The text moved: find the block again and re-locate the issue in it.
      const now = L.splitBlocks(text).find((x) => x.text.includes(item.issue.original));
      const r = now && L.locateIssue(now.text, item.issue, 0, []);
      if (!r) { update(); return; }
      blockText = now.text; relStart = r.start; relEnd = r.end; start = now.start + r.start;
    }
    const end = start + (relEnd - relStart);
    // Cache the result for the edited paragraph first, so the edit doesn't trigger a new check.
    const newBlock = blockText.slice(0, relStart) + item.issue.replacement + blockText.slice(relEnd);
    const rest = (lastShown.find((x) => x.text === blockText) || { issues: [] }).issues.filter((i) => i.start !== relStart);
    cache.set(key(newBlock), L.carryOver(blockText, rest, newBlock));
    const target = field.kind === "control"
      ? { kind: "control", el: field.el, start, end, text: item.issue.original }
      : { kind: "rich", el: field.el, range: R.rangeFor(field.model, start, end) };
    if (target.kind === "rich" && !target.range) { update(); return; }
    if (!D.applyText(target, item.issue.replacement)) {
      try { navigator.clipboard.writeText(item.issue.replacement); } catch (e) { /* ignore */ }
    }
    update();
  }

  function dismiss(item) {
    dismissed.add(issueKey(item.issue));
    update();
  }

  /** Open the card for the next issue after the caret (or after `from`), for keyboard and badge use. */
  function openIssue(from, dir) {
    if (!field || !items.length) return;
    const visible = items.filter((x) => x.rects.length);
    if (!visible.length) return;
    let idx;
    if (from) idx = (visible.findIndex((x) => x.issue.key === from.issue.key) + dir + visible.length) % visible.length;
    else {
      const caret = field.kind === "control" ? (field.el.selectionStart || 0) : 0;
      idx = Math.max(0, visible.findIndex((x) => x.abs >= caret));
    }
    overlay.showCard(visible[idx], true);
  }

  // ---------------------------------------------------------------- events
  document.addEventListener("focusin", (e) => {
    const t = e.composedPath ? e.composedPath()[0] : e.target;
    if (t && t.tagName === "INPUT" && (t.getAttribute("type") || "").toLowerCase() === "password") everPassword.add(t);
    if (t && t.closest && t.closest("[data-wa]")) return; // our own UI
    if (state.on) attachTo(t);
  }, true);

  document.addEventListener("input", (e) => {
    if (!field) return;
    const t = e.composedPath ? e.composedPath()[0] : e.target;
    if (t !== field.el && !field.el.contains(t)) return;
    if (overlay) overlay.hideCard();
    update();
    if (pending && !pending.blocks.some((b) => field.text.includes(b.text))) cancelPending();
    schedule(LIM.debounce_ms);
  }, true);

  window.addEventListener("scroll", () => { if (field) { if (overlay) overlay.hideCard(); scheduleRender(); } }, true);
  window.addEventListener("resize", () => { if (field) { field.restyle = true; scheduleRender(); } });
  if (document.fonts) document.fonts.addEventListener("loadingdone", () => { if (field) { field.restyle = true; scheduleRender(); } });

  document.addEventListener("visibilitychange", () => {
    if (!field) return;
    if (document.hidden) { clearTimeout(timer); cancelPending(); if (overlay) overlay.clear(); }
    else { schedule(500); scheduleRender(); }
  });

  // Keep underlines glued to the field while it moves (e.g. the page re-lays out).
  setInterval(() => {
    if (!field || !items.length || document.hidden) return;
    const r = field.el.getBoundingClientRect();
    const sig = `${r.left}|${r.top}|${r.width}|${r.height}|${field.el.scrollTop}|${field.el.scrollLeft}`;
    if (sig !== field.sig) { field.sig = sig; field.restyle = true; scheduleRender(); }
  }, 500);

  chrome.runtime.onMessage.addListener((msg) => {
    if (msg && msg.type === "WA_LIVE_NEXT" && field && document.hasFocus()) openIssue(null, 1);
  });

  globalThis.__waLiveTest = { get state() { return state; }, get items() { return items; }, get pending() { return pending; }, cache, refreshState };
  refreshState();
})();
