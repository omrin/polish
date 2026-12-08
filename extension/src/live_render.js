// Live checking: geometry, underline overlay and the hover card. Never modifies the page's own DOM:
// everything is drawn in one fixed, click-through shadow host above the page.
(function () {
  const RED = "#e5484d";
  const BLUE = "#3b8beb";
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const HEBREW = /[֐-׿]/;
  const dirOf = (t) => (HEBREW.test(t) ? "rtl" : "ltr");

  // ------------------------------------------------------------ contenteditable text model
  const BLOCK_TAGS = new Set(["DIV", "P", "LI", "H1", "H2", "H3", "H4", "H5", "H6", "TR", "TD", "TH", "UL", "OL", "SECTION", "ARTICLE", "BLOCKQUOTE", "PRE", "TABLE"]);
  const SKIP = '[contenteditable="false"], [aria-hidden="true"], blockquote, .gmail_quote, .gmail_signature, code, pre, script, style';

  /** Text of a rich editor as Polish sees it, plus where each character lives in the DOM. */
  function buildModel(root) {
    let text = "";
    const segments = [];
    const newline = () => { if (text && !text.endsWith("\n")) text += "\n"; };
    (function walk(node) {
      for (let n = node.firstChild; n; n = n.nextSibling) {
        if (n.nodeType === 3) {
          if (n.data.length) { segments.push({ node: n, start: text.length, len: n.data.length }); text += n.data; }
        } else if (n.nodeType === 1) {
          if (n.tagName === "BR") { text += "\n"; continue; }
          if (n.matches(SKIP)) { newline(); continue; }
          const block = BLOCK_TAGS.has(n.tagName);
          if (block) newline();
          walk(n);
          if (block) newline();
        }
      }
    })(root);
    return { text, segments };
  }

  function locate(model, pos, preferEnd) {
    const segs = model.segments;
    let lo = 0, hi = segs.length - 1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      const s = segs[mid];
      if (pos < s.start) hi = mid - 1;
      else if (pos > s.start + s.len || (!preferEnd && pos === s.start + s.len)) lo = mid + 1;
      else return { node: s.node, offset: pos - s.start };
    }
    return null;
  }

  /** DOM Range for [start, end) of the model text, or null if it doesn't map. */
  function rangeFor(model, start, end) {
    const a = locate(model, start, false);
    const b = locate(model, end, true);
    if (!a || !b) return null;
    const r = document.createRange();
    try { r.setStart(a.node, a.offset); r.setEnd(b.node, b.offset); } catch (e) { return null; }
    return r;
  }

  // ------------------------------------------------------------ geometry helpers
  function clip(rects, box) {
    const out = [];
    for (const r of rects) {
      const left = Math.max(r.left, box.left), right = Math.min(r.right, box.right);
      const top = Math.max(r.top, box.top), bottom = Math.min(r.bottom, box.bottom);
      if (right - left >= 1 && bottom - top >= 1 && r.bottom <= box.bottom + 1 && r.top >= box.top - 1) out.push({ left, top, right, bottom });
    }
    return out;
  }

  /** Merge rects that sit on the same line (one underline per line). */
  function mergeLines(list) {
    const lines = [];
    for (const r of list) {
      if (r.width === 0 && r.height === 0) continue;
      const line = lines.find((l) => Math.abs(l.bottom - r.bottom) < 3);
      if (line) { line.left = Math.min(line.left, r.left); line.right = Math.max(line.right, r.right); line.top = Math.min(line.top, r.top); }
      else lines.push({ left: r.left, right: r.right, top: r.top, bottom: r.bottom });
    }
    return lines;
  }

  const MIRROR_PROPS = [
    "direction", "unicodeBidi", "fontFamily", "fontSize", "fontStyle", "fontVariant", "fontWeight", "fontStretch",
    "fontFeatureSettings", "fontKerning", "lineHeight", "letterSpacing", "wordSpacing", "textTransform", "textIndent",
    "textAlign", "tabSize", "paddingTop", "paddingRight", "paddingBottom", "paddingLeft", "wordBreak", "overflowWrap", "writingMode",
  ];

  /** Invisible copy of a textarea/input used to measure where each character is drawn. */
  class TextMirror {
    constructor(parent) {
      this.div = document.createElement("div");
      this.div.setAttribute("aria-hidden", "true");
      Object.assign(this.div.style, { position: "fixed", visibility: "hidden", overflow: "hidden", boxSizing: "border-box", pointerEvents: "none", margin: "0", border: "0" });
      this.node = document.createTextNode("");
      this.div.appendChild(this.node);
      parent.appendChild(this.div);
      this.value = null;
      this.styledFor = null;
    }

    sync(el, value, restyle) {
      const d = this.div.style;
      if (restyle || this.styledFor !== el) {
        const cs = getComputedStyle(el);
        for (const p of MIRROR_PROPS) d[p] = cs[p];
        const single = el.tagName === "INPUT" || el.getAttribute("wrap") === "off";
        d.whiteSpace = single ? "pre" : "pre-wrap";
        d.display = el.tagName === "INPUT" ? "flex" : "block";
        d.alignItems = "center";
        this.styledFor = el;
      }
      const r = el.getBoundingClientRect();
      d.left = `${r.left + el.clientLeft}px`;
      d.top = `${r.top + el.clientTop}px`;
      d.width = `${el.clientWidth}px`;
      d.height = `${el.clientHeight}px`;
      if (value !== this.value) { this.node.data = value + "​"; this.value = value; }
      this.div.scrollTop = el.scrollTop;
      this.div.scrollLeft = el.scrollLeft;
    }

    rects(start, end) {
      const range = document.createRange();
      try { range.setStart(this.node, start); range.setEnd(this.node, end); } catch (e) { return []; }
      const box = this.div.getBoundingClientRect();
      const cs = getComputedStyle(this.div);
      const inner = {
        left: box.left + parseFloat(cs.paddingLeft) - 1, right: box.right - parseFloat(cs.paddingRight) + 1,
        top: box.top, bottom: box.bottom,
      };
      return clip(mergeLines([...range.getClientRects()]), inner);
    }
  }

  // ------------------------------------------------------------ overlay + card
  const CSS = `
    :host { all: initial; }
    .layer { position: fixed; inset: 0; pointer-events: none; }
    .u { position: fixed; height: 2px; border-radius: 1px; pointer-events: none; }
    .u.hot { height: 3px; }
    .card { position: fixed; pointer-events: auto; min-width: 220px; max-width: 340px; background: #fff; color: #263238;
      border: 1px solid #d7dde6; border-radius: 10px; box-shadow: 0 8px 24px rgba(0,0,0,.16); padding: 10px 12px;
      font: 14px/1.45 system-ui, -apple-system, "Segoe UI", Arial, sans-serif; }
    .tag { font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: .04em; }
    .fix { margin: 6px 0 4px; font-size: 15px; }
    .fix del { color: #c62828; background: #fdecea; } .fix ins { color: #1b5e20; background: #e3f6e5; text-decoration: none; font-weight: 600; }
    .why { color: #607d8b; font-size: 13px; }
    .row { display: flex; gap: 8px; margin-top: 10px; }
    button { font: inherit; font-size: 13px; padding: 5px 12px; border-radius: 6px; border: 1px solid #b0bec5; background: #f5f7f8; cursor: pointer; }
    button.ok { background: linear-gradient(135deg, #5ee7c8 0%, #3b8beb 50%, #6a4ce0 100%); color: #fff; border-color: transparent; font-weight: 600; }
    button:focus-visible { outline: 2px solid #3b8beb; outline-offset: 2px; }
    .brand { float: inline-end; margin-inline-start: 12px; font-size: 11px; color: #90a4ae; }
  `;

  class Overlay {
    constructor() {
      this.host = document.createElement("wa-live-host");
      this.host.setAttribute("data-wa", "live");
      Object.assign(this.host.style, { position: "fixed", inset: "0", pointerEvents: "none", zIndex: "2147483645" });
      this.root = this.host.attachShadow({ mode: "open" });
      this.root.innerHTML = `<style>${CSS}</style><div class="layer"></div>`;
      this.layer = this.root.querySelector(".layer");
      this.mirror = new TextMirror(this.root);
      this.items = [];
      this.card = null;
      this.cardItem = null;
      this.hoverTimer = null;
      this.leaveTimer = null;
      this.onMove = this.onMove.bind(this);
      this.moveScheduled = false;
      this.lastPoint = null;
    }

    attach() {
      if (!this.host.isConnected) document.documentElement.appendChild(this.host);
      document.addEventListener("mousemove", this.onMoveThrottled = (e) => {
        this.lastPoint = { x: e.clientX, y: e.clientY };
        if (this.moveScheduled) return;
        this.moveScheduled = true;
        requestAnimationFrame(() => { this.moveScheduled = false; this.onMove(); });
      }, { capture: true, passive: true });
    }

    detach() {
      this.clear();
      if (this.onMoveThrottled) document.removeEventListener("mousemove", this.onMoveThrottled, true);
      this.host.remove();
    }

    controlRects(el, value, start, end, restyle) {
      this.mirror.sync(el, value, restyle);
      return this.mirror.rects(start, end);
    }

    richRects(model, el, start, end) {
      const r = rangeFor(model, start, end);
      if (!r) return [];
      const box = el.getBoundingClientRect();
      const view = { left: 0, top: 0, right: window.innerWidth, bottom: window.innerHeight };
      const inner = { left: Math.max(box.left, view.left), top: Math.max(box.top, view.top), right: Math.min(box.right, view.right), bottom: Math.min(box.bottom, view.bottom) };
      return clip(mergeLines([...r.getClientRects()]), inner);
    }

    /** items: [{rects, issue}] */
    setUnderlines(items) {
      this.items = items;
      this.layer.textContent = "";
      for (const it of items) {
        it.els = [];
        for (const r of it.rects) {
          const u = document.createElement("div");
          u.className = "u";
          u.style.cssText = `left:${r.left}px;top:${r.bottom - 1}px;width:${r.right - r.left}px;background:${it.issue.type === "style" ? BLUE : RED}`;
          this.layer.appendChild(u);
          it.els.push(u);
        }
      }
      if (this.cardItem) {
        const again = items.find((i) => i.issue.key === this.cardItem.issue.key);
        if (!again) this.hideCard();
        else { again.els.forEach((el) => el.classList.add("hot")); this.cardItem = again; }
      }
    }

    clear() {
      this.items = [];
      this.layer.textContent = "";
      this.hideCard();
    }

    itemAt(x, y) {
      for (const it of this.items) {
        for (const r of it.rects) {
          if (x >= r.left - 2 && x <= r.right + 2 && y >= r.top - 2 && y <= r.bottom + 4) return it;
        }
      }
      return null;
    }

    onMove() {
      const p = this.lastPoint;
      if (!p || !this.items.length) return;
      const inCard = this.card && (() => { const b = this.card.getBoundingClientRect(); return p.x >= b.left && p.x <= b.right && p.y >= b.top && p.y <= b.bottom; })();
      const it = inCard ? this.cardItem : this.itemAt(p.x, p.y);
      const same = (a, b) => !!a && !!b && a.issue.key === b.issue.key;
      if (it && same(this.cardItem, it)) { clearTimeout(this.leaveTimer); this.leaveTimer = null; return; }
      if (it && !inCard) {
        if (same(this.hoverItem, it) && this.hoverTimer) return; // already waiting on this word
        clearTimeout(this.hoverTimer);
        this.hoverItem = it;
        this.hoverTimer = setTimeout(() => {
          this.hoverTimer = null;
          // Underlines may have been redrawn meanwhile: compare by issue, then use the current item.
          const now = this.lastPoint && this.itemAt(this.lastPoint.x, this.lastPoint.y);
          if (same(now, it)) this.showCard(now, false);
        }, 250);
        return;
      }
      this.hoverItem = null;
      clearTimeout(this.hoverTimer); this.hoverTimer = null;
      if (this.card && !this.leaveTimer) this.leaveTimer = setTimeout(() => { this.leaveTimer = null; this.hideCard(); }, 300);
    }

    /** Show the suggestion card for an underline. focus=true for keyboard use. */
    showCard(item, focus) {
      this.hideCard();
      const i = item.issue;
      const typeLabel = { spelling: "Spelling", grammar: "Grammar", punctuation: "Punctuation", style: "Clarity" }[i.type] || i.type;
      const card = document.createElement("div");
      card.className = "card";
      card.setAttribute("role", "dialog");
      card.setAttribute("aria-label", `${typeLabel} suggestion`);
      card.dir = dirOf(i.original + i.replacement);
      card.innerHTML = `<span class="brand">Polish</span><div class="tag" style="color:${i.type === "style" ? BLUE : RED}">${esc(typeLabel)}</div>
        <div class="fix"><del>${esc(i.original)}</del> → <ins>${esc(i.replacement)}</ins></div>
        <div class="why">${esc(i.explanation)}</div>
        <div class="row" dir="ltr"><button class="ok" data-act="accept">Accept</button><button data-act="dismiss">Dismiss</button></div>`;
      this.root.appendChild(card);
      const r = item.rects[0] || { left: 20, bottom: 20, top: 20 };
      const w = card.offsetWidth, h = card.offsetHeight;
      const wanted = card.dir === "rtl" ? r.right - w : r.left; // line the card up with the word's reading start
      const left = Math.min(Math.max(8, wanted), window.innerWidth - w - 8);
      let top = r.bottom + 6;
      if (top + h > window.innerHeight - 8) top = Math.max(8, r.top - h - 6);
      card.style.left = `${left}px`;
      card.style.top = `${top}px`;
      card.addEventListener("mousedown", (e) => e.preventDefault()); // keep the caret in the field
      card.querySelector('[data-act="accept"]').addEventListener("click", () => { this.hideCard(); this.onAccept && this.onAccept(item); });
      card.querySelector('[data-act="dismiss"]').addEventListener("click", () => { this.hideCard(); this.onDismiss && this.onDismiss(item); });
      card.addEventListener("keydown", (e) => {
        if (e.key === "Escape") { e.preventDefault(); this.hideCard(); this.onClose && this.onClose(true); }
        else if (e.key === "Enter") { e.preventDefault(); this.hideCard(); this.onAccept && this.onAccept(item); }
        else if (e.key === "d" || e.key === "D") { e.preventDefault(); this.hideCard(); this.onDismiss && this.onDismiss(item); }
        else if (e.key === "Tab" && this.onNext) { e.preventDefault(); this.onNext(item, e.shiftKey ? -1 : 1); }
      });
      for (const el of item.els || []) el.classList.add("hot");
      this.card = card;
      this.cardItem = item;
      if (focus) card.querySelector('[data-act="accept"]').focus();
    }

    hideCard() {
      clearTimeout(this.leaveTimer); this.leaveTimer = null;
      clearTimeout(this.hoverTimer);
      if (this.cardItem) for (const el of this.cardItem.els || []) el.classList.remove("hot");
      if (this.card) this.card.remove();
      this.card = null;
      this.cardItem = null;
    }
  }

  globalThis.WA_LIVE_RENDER = { Overlay, TextMirror, buildModel, rangeFor, mergeLines, dirOf };
})();
