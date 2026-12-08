// Content script: finds the editable field, shows the floating button, runs checks, applies results.
(function () {
  if (globalThis.__waLoaded) return;
  globalThis.__waLoaded = true;

  const { editableRoot, deepActiveElement, isTextControl } = globalThis.WA_DOM;
  let lastEditable = null;
  let card = null;
  let busy = false;

  // ---------- floating button ----------
  const btnHost = document.createElement("wa-button-host");
  btnHost.setAttribute("data-wa", "button");
  const btnRoot = btnHost.attachShadow({ mode: "open" });
  btnRoot.innerHTML = `<style>
      :host { all: initial; }
      .w { position: fixed; z-index: 2147483646; display: flex; gap: 2px; align-items: center;
        background: #fff; border-radius: 14px; box-shadow: 0 1px 4px rgba(0,0,0,.25); padding: 2px; }
      button { all: unset; cursor: pointer; width: 22px; height: 22px; border-radius: 50%; display: grid; place-items: center;
        font: 700 12px/1 system-ui, Arial, sans-serif; color: #fff; background: linear-gradient(135deg, #5ee7c8 0%, #3b8beb 50%, #6a4ce0 100%); }
      button.f img { width: 22px; height: 22px; border-radius: 50%; }
      button.r { background: #fff; color: #3b8beb; font-size: 13px; }
      button:hover { filter: brightness(.92); }
      button.b { width: auto; min-width: 20px; height: 20px; padding: 0 6px; border-radius: 10px; font: 700 11px/1 system-ui, Arial, sans-serif;
        color: #fff; background: #e5484d; margin-right: 2px; }
      button.b.style { background: #3b8beb; }
      button.b.ok { background: #fff; color: #2e9d5b; }
      button.b.wait, button.b.paused { background: #fff; color: #8a94a6; }
    </style>
    <div class="w"><button class="b" hidden aria-live="polite"></button><button class="f" title="Fix grammar & spelling (Alt+Shift+G)" aria-label="Fix grammar and spelling"><img src="${chrome.runtime.getURL("icons/icon48.png")}" alt=""></button><button class="r" title="Rephrase (Alt+Shift+R)" aria-label="Rephrase">✎</button></div>`;
  const btnWrap = btnRoot.querySelector(".w");
  const badge = btnRoot.querySelector(".b");
  let badgeClick = null;
  badge.addEventListener("click", () => badgeClick && badgeClick());
  btnRoot.querySelector(".f").addEventListener("click", () => run("fix"));
  btnRoot.querySelector(".r").addEventListener("click", () => run("rephrase"));
  // Keep focus & selection in the field when the button is pressed.
  btnWrap.addEventListener("mousedown", (e) => e.preventDefault());

  function placeButton() {
    if (!lastEditable || !lastEditable.isConnected) return hideButton();
    const r = lastEditable.getBoundingClientRect();
    if (r.width < 60 || r.height < 16 || r.bottom < 0 || r.top > window.innerHeight) return hideButton();
    if (!btnHost.isConnected) (document.body || document.documentElement).appendChild(btnHost);
    const w = badge.hidden ? 50 : 50 + badge.offsetWidth + 2, h = 26;
    const top = Math.min(r.bottom - h - 4, window.innerHeight - h - 4);
    btnWrap.style.top = Math.max(r.top + 2, top) + "px";
    btnWrap.style.left = Math.max(0, r.right - w - 6) + "px";
  }
  function hideButton() { btnHost.remove(); }

  document.addEventListener("focusin", (e) => {
    const target = e.composedPath ? e.composedPath()[0] : e.target;
    const el = editableRoot(target);
    if (el) { lastEditable = el; placeButton(); }
  }, true);
  document.addEventListener("focusout", () => {
    setTimeout(() => {
      const a = deepActiveElement();
      if (!editableRoot(a) && !(card && card.isOpen())) hideButton();
    }, 200);
  }, true);
  window.addEventListener("scroll", () => btnHost.isConnected && placeButton(), true);
  window.addEventListener("resize", () => btnHost.isConnected && placeButton());
  document.addEventListener("input", () => btnHost.isConnected && placeButton(), true);

  // ---------- reading the text ----------
  function getTarget() {
    const active = editableRoot(deepActiveElement());
    const el = active || lastEditable;
    if (!el || !el.isConnected) return null;
    if (isTextControl(el)) {
      const v = el.value || "";
      let start = el.selectionStart ?? 0, end = el.selectionEnd ?? 0;
      if (start === end) { start = 0; end = v.length; }
      return { kind: "control", el, start, end, text: v.slice(start, end), fullValue: v };
    }
    const sel = window.getSelection();
    let range;
    if (sel && sel.rangeCount && !sel.isCollapsed && el.contains(sel.getRangeAt(0).commonAncestorContainer)) {
      range = sel.getRangeAt(0).cloneRange();
      return { kind: "rich", el, range, text: sel.toString() };
    }
    range = document.createRange();
    range.selectNodeContents(el);
    return { kind: "rich", el, range, text: el.innerText };
  }

  // ---------- applying ----------
  async function applyText(target, newText) {
    if (!globalThis.WA_DOM.applyText(target, newText)) return fallbackCopy(newText);
  }

  async function fallbackCopy(text) {
    try { await navigator.clipboard.writeText(text); } catch (e) { /* ignore */ }
    ensureCard().open(null);
    card.showNotice("Couldn't insert the text (the field changed) — it was copied to your clipboard instead.");
  }

  function ensureCard() {
    if (!card) card = new globalThis.WACard();
    return card;
  }

  // ---------- main flow ----------
  async function run(mode) {
    if (busy) return;
    const c = ensureCard();
    if (location.hostname === "docs.google.com") {
      c.open(null);
      return c.showError("Google Docs isn't supported (it doesn't use normal text fields). Copy the text into another field, or use the desktop app.");
    }
    const target = getTarget();
    const anchor = target ? target.el.getBoundingClientRect() : null;
    c.open(anchor);
    if (!target || !target.text || !target.text.trim()) return c.showError("No text in this field.");
    c.showLoading(mode);
    busy = true;
    let resp;
    try {
      resp = await chrome.runtime.sendMessage({ type: "WA_ANALYZE", text: target.text, mode });
    } catch (e) {
      resp = { error: { code: "extension", message: "The extension was updated — reload this page and try again." } };
    } finally {
      busy = false;
    }
    if (!c.isOpen()) return; // user closed it while waiting
    if (!resp || resp.error) {
      const err = (resp && resp.error) || { message: "Something went wrong." };
      c.onRetry = () => run(mode);
      return c.showError(err.message, err.code, err);
    }
    c.onRetry = null;
    c.onApply = (text) => applyText(target, text);
    c.showResult(resp.result, target.text, mode);
  }

  chrome.runtime.onMessage.addListener((msg) => {
    if (!msg || msg.type !== "WA_RUN") return;
    // Commands are broadcast to every frame; only the focused frame with an editable field acts.
    if (!document.hasFocus() && !editableRoot(deepActiveElement())) return;
    if (!editableRoot(deepActiveElement()) && !lastEditable) return;
    run(msg.mode);
  });

  /** Live checking status in the floating pill: {state: "issues"|"style"|"ok"|"wait"|"paused"|null, count, title, onClick}. */
  function setBadge(b) {
    if (!b || !b.state) { badge.hidden = true; badgeClick = null; placeButton(); return; }
    badge.hidden = false;
    badge.className = `b ${b.state === "issues" ? "" : b.state}`;
    badge.textContent = b.state === "ok" ? "✓" : b.state === "wait" ? "…" : b.state === "paused" ? "⏸" : String(b.count);
    badge.title = b.title || "";
    badge.setAttribute("aria-label", b.title || "");
    badgeClick = b.onClick || null;
    placeButton();
  }

  globalThis.WA_BUTTON = { setBadge, get field() { return lastEditable; } };
  globalThis.__waTest = { run, getTarget };
})();
