// Live checking: pure logic shared by the content script and the background worker (and unit tests).
// No DOM writes here. desktop/wa_core/live.py implements the same algorithms; both are tested
// against desktop/tests/fixtures/live_cases.json.
(function () {
  const S = globalThis.WA_SHARED;
  const LIM = S.live.limits;

  // ---------------------------------------------------------------- blocks
  const BREAKS = new RegExp("[\\r\\n\\u000b\\u000c\\u0085\\u2028\\u2029]+", "g");
  const SENTENCE_END = /[.!?…]["')\]]*\s+/g;
  const LETTER = /\p{L}/u;

  function skipReason(text) {
    if (text.length < LIM.min_block_chars) return "short";
    if (text.trim().split(/\s+/).length < 2) return "short";
    if (!LETTER.test(text)) return "no_letters";
    if (text.includes("<block") || text.includes("</block")) return "markup";
    return null;
  }

  function block(start, text, forceSkip) {
    return { start, end: start + text.length, text, skip: forceSkip || skipReason(text) };
  }

  /** Split a field's text into paragraph blocks (long paragraphs into sentence chunks). Offsets are UTF-16 units. */
  function splitBlocks(text, max = LIM.max_block_chars) {
    const out = [];
    let pos = 0;
    const lines = [];
    BREAKS.lastIndex = 0;
    let m;
    while ((m = BREAKS.exec(text))) {
      lines.push([pos, text.slice(pos, m.index)]);
      pos = m.index + m[0].length;
    }
    lines.push([pos, text.slice(pos)]);
    for (const [start, line] of lines) {
      if (!line.trim()) continue;
      if (line.length <= max) { out.push(block(start, line)); continue; }
      // Long paragraph: split at sentence ends and pack greedily.
      const pieces = [];
      let from = 0;
      SENTENCE_END.lastIndex = 0;
      while ((m = SENTENCE_END.exec(line))) {
        pieces.push([from, line.slice(from, m.index + m[0].length)]);
        from = m.index + m[0].length;
      }
      if (from < line.length) pieces.push([from, line.slice(from)]);
      let cur = null;
      const flush = () => { if (cur) out.push(block(start + cur[0], cur[1])); cur = null; };
      for (const [off, piece] of pieces) {
        if (piece.length > max) { flush(); out.push(block(start + off, piece, "too_long")); continue; }
        if (cur && cur[1].length + piece.length > max) flush();
        cur = cur ? [cur[0], cur[1] + piece] : [off, piece];
      }
      flush();
    }
    return out;
  }

  // ---------------------------------------------------------------- span matching
  const REMOVED = /[­​-‏‪-‮⁦-⁩﻿]/;
  const SPACES = /[\s     ]/;
  const QUOTES = { "‘": "'", "’": "'", "‚": "'", "‛": "'", "“": '"', "”": '"', "„": '"', "‟": '"' };

  /** Normalized copy plus map from each normalized index to its raw index. */
  function normMap(s) {
    let norm = "";
    const map = [];
    let prevSpace = false;
    for (let i = 0; i < s.length; i++) {
      const ch = s[i];
      if (REMOVED.test(ch)) continue;
      if (SPACES.test(ch)) {
        if (prevSpace) continue;
        norm += " "; map.push(i); prevSpace = true; continue;
      }
      prevSpace = false;
      norm += QUOTES[ch] || ch; map.push(i);
    }
    return { norm, map };
  }

  const isWordChar = (ch) => !!ch && /[\p{L}\p{N}]/u.test(ch);

  function occurrences(hay, needle) {
    const res = [];
    if (!needle) return res;
    let i = hay.indexOf(needle);
    while (i !== -1) { res.push(i); i = hay.indexOf(needle, i + 1); }
    return res;
  }

  function candidates(text, original) {
    const exact = occurrences(text, original).map((s) => ({ start: s, end: s + original.length }));
    if (exact.length) return exact;
    const t = normMap(text), o = normMap(original).norm;
    if (!o) return [];
    let found = occurrences(t.norm, o);
    if (!found.length) found = occurrences(t.norm.toLowerCase(), o.toLowerCase());
    return found.map((i) => ({ start: t.map[i], end: t.map[i + o.length - 1] + 1 }));
  }

  function commonSuffix(a, b) {
    let n = 0;
    while (n < a.length && n < b.length && a[a.length - 1 - n] === b[b.length - 1 - n]) n++;
    return n;
  }

  const overlaps = (a, b) => a.start < b.end && b.start < a.end;

  /**
   * Find the exact range of an issue in a block. Returns {start, end} or null.
   * cursor: end of the previously located issue (reading-order tie-break). taken: ranges already used.
   */
  function locateIssue(text, issue, cursor = 0, taken = []) {
    const { original, replacement } = issue;
    if (!original || original === replacement || original.length > 120 || /[\r\n]/.test(original)) return null;
    let cands = candidates(text, original);
    if (!cands.length) return null;
    if (isWordChar(original[0]) && isWordChar(original[original.length - 1])) {
      const whole = cands.filter((c) => !isWordChar(text[c.start - 1]) && !isWordChar(text[c.end]));
      if (whole.length) cands = whole;
    }
    const before = normMap(issue.before || "").norm;
    const score = (c) => {
      if (!before) return text.slice(0, c.start).trim() === "" ? 1 : 0;
      return commonSuffix(before, normMap(text.slice(0, c.start)).norm);
    };
    let best = -1, pick = [];
    for (const c of cands) {
      const s = score(c);
      if (s > best) { best = s; pick = [c]; } else if (s === best) pick.push(c);
    }
    const chosen = pick.find((c) => c.start >= cursor) || pick[0];
    if (taken.some((t) => overlaps(t, chosen))) return null;
    return { start: chosen.start, end: chosen.end };
  }

  /** Locate all issues of one block in reading order. Returns issues with start/end added. */
  function locateAll(text, issues, maxIssues = LIM.max_issues_per_block) {
    const out = [];
    let cursor = 0;
    for (const issue of issues) {
      if (out.length >= maxIssues) break;
      const r = locateIssue(text, issue, cursor, out);
      if (!r) continue;
      out.push({ ...issue, start: r.start, end: r.end });
      cursor = r.end;
    }
    return out.sort((a, b) => a.start - b.start);
  }

  /** Keep issues that the edit from oldText to newText didn't touch, shifted to their new position. */
  function carryOver(oldText, issues, newText) {
    if (oldText === newText) return issues.slice();
    const max = Math.min(oldText.length, newText.length);
    let p = 0;
    while (p < max && oldText[p] === newText[p]) p++;
    let s = 0;
    while (s < max - p && oldText[oldText.length - 1 - s] === newText[newText.length - 1 - s]) s++;
    const delta = newText.length - oldText.length;
    const out = [];
    for (const i of issues) {
      if (i.end <= p) out.push({ ...i });
      else if (i.start >= oldText.length - s) out.push({ ...i, start: i.start + delta, end: i.end + delta });
    }
    return out;
  }

  // ---------------------------------------------------------------- cache, planning, rate limits
  class LruCache {
    constructor(max = LIM.cache_blocks) { this.max = max; this.map = new Map(); }
    has(k) { return this.map.has(k); }
    get(k) {
      if (!this.map.has(k)) return undefined;
      const v = this.map.get(k); this.map.delete(k); this.map.set(k, v); return v;
    }
    set(k, v) {
      this.map.delete(k); this.map.set(k, v);
      while (this.map.size > this.max) this.map.delete(this.map.keys().next().value);
    }
  }

  const cacheKey = (settings, text) => `${settings.explanationLanguage || "auto"}|${settings.liveStyle === false ? 0 : 1}|${text}`;

  /** Pick the dirty blocks for one request, in document order, within the per-request caps. */
  function planRequest(blocks, isCached, lim = LIM) {
    const picked = [];
    let chars = 0;
    for (const b of blocks) {
      if (b.skip || isCached(b.text)) continue;
      if (picked.length >= lim.max_blocks_per_request) break;
      if (picked.length && chars + b.text.length > lim.max_chars_per_request) break;
      picked.push({ id: picked.length + 1, text: b.text });
      chars += b.text.length;
    }
    return picked;
  }

  class RateWindow {
    constructor(perMinute) { this.perMinute = perMinute; this.times = []; }
    allow(now = Date.now()) {
      this.times = this.times.filter((t) => now - t < 60000);
      if (this.times.length >= this.perMinute) return false;
      this.times.push(now);
      return true;
    }
  }

  // ---------------------------------------------------------------- privacy gates
  const SENSITIVE_NAME = /pass|pwd|otp|one.?time|2fa|totp|mfa|\bpin\b|cvv|cvc|csc|card|cc.?(num|exp|name)|iban|swift|routing|account.?(no|num)|ssn|passport|secret|token|api.?key|security|user.?name|login|e-?mail/i;
  const SENSITIVE_INPUTMODE = new Set(["numeric", "decimal", "tel", "email", "url"]);
  const CODE_EDITORS = ".monaco-editor, .cm-editor, .CodeMirror, .ace_editor";

  /** True when Polish must never read this field for live checking. `el` is a DOM element (or a look-alike in tests). */
  function isSensitiveField(el, everPassword) {
    const attr = (n) => (el.getAttribute ? el.getAttribute(n) : null);
    const tag = (el.tagName || "").toUpperCase();
    if (el.disabled || el.readOnly) return true;
    if (everPassword && everPassword.has && everPassword.has(el)) return true;
    if (tag === "INPUT") {
      const type = (attr("type") || "").toLowerCase();
      if (type !== "" && type !== "text") return true;
      const ml = parseInt(attr("maxlength") || "", 10);
      if (!Number.isNaN(ml) && ml < 60) return true;
      const form = el.form || (el.closest && el.closest("form"));
      if (form && form.querySelector && form.querySelector('input[type="password"]')) return true;
      const label = [attr("name"), attr("id"), attr("aria-label"), attr("placeholder")].filter(Boolean).join(" ");
      if (SENSITIVE_NAME.test(label)) return true;
      const ac = (attr("autocomplete") || "").trim().toLowerCase();
      if (ac && ac !== "on") return true;
    } else {
      const ac = (attr("autocomplete") || "").trim().toLowerCase();
      if (ac && ac !== "on" && ac !== "off") return true;
    }
    if (SENSITIVE_INPUTMODE.has((attr("inputmode") || "").toLowerCase())) return true;
    if (attr("data-polish") === "false" || attr("data-gramm") === "false") return true;
    if (el.closest) {
      if (el.closest('[spellcheck="false"]')) return true;
      if (el.closest(CODE_EDITORS)) return true;
    } else if (attr("spellcheck") === "false") return true;
    return false;
  }

  const DENY_HOSTS = [
    "paypal.com", "chase.com", "bankofamerica.com", "wellsfargo.com", "citi.com", "leumi.co.il", "bankhapoalim.co.il",
    "discountbank.co.il", "mizrahi-tefahot.co.il", "fibi.co.il", "max.co.il", "cal-online.co.il", "isracard.co.il",
    "1password.com", "lastpass.com", "bitwarden.com", "dashlane.com", "keepersecurity.com", "accounts.google.com",
    "login.microsoftonline.com", "login.live.com", "appleid.apple.com", "docs.google.com",
  ];
  const DENY_SUFFIX = [".okta.com", ".auth0.com"];
  const DENY_PREFIX = ["hsbc.", "barclays."];
  const DENY_LABEL = /^(bank|banking|login|signin|auth|sso|pay|payments|checkout|secure)$/;
  const DENY_PATH = /\/(login|signin|sign-in|checkout|payment)(\/|$)/i;

  function hostMatches(host, rule) {
    return host === rule || host.endsWith("." + rule);
  }

  function isDenied(url, extra = []) {
    let u;
    try { u = new URL(url); } catch (e) { return true; }
    if (u.protocol !== "https:" && u.protocol !== "http:") return true;
    const host = u.hostname.toLowerCase();
    if (DENY_HOSTS.some((h) => hostMatches(host, h))) return true;
    if (extra.some((h) => h && hostMatches(host, String(h).toLowerCase().trim()))) return true;
    if (DENY_SUFFIX.some((s) => host.endsWith(s))) return true;
    if (DENY_PREFIX.some((p) => host.startsWith(p) || host.includes("." + p))) return true;
    if (host.split(".").some((l) => DENY_LABEL.test(l))) return true;
    if (DENY_PATH.test(u.pathname)) return true;
    return false;
  }

  /** Whether live checking may run on this page: {on, reason}. */
  function siteState(url, s) {
    if (!s.liveEnabled || !s.liveConsentAt) return { on: false, reason: "off" };
    let host = "";
    try { host = new URL(url).hostname.toLowerCase(); } catch (e) { return { on: false, reason: "blocked" }; }
    const explicit = (s.liveSites || {})[host];
    if (explicit === true) return { on: true, reason: "site_on" }; // the user turned this site on themselves
    if (explicit === false) return { on: false, reason: "site_off" };
    if (isDenied(url, s.liveDenylistExtra || [])) return { on: false, reason: "blocked" };
    if (s.liveScope === "allowlist") return { on: false, reason: "not_allowed" };
    return { on: true, reason: "all" };
  }

  globalThis.WA_LIVE = {
    splitBlocks, normMap, locateIssue, locateAll, carryOver, LruCache, cacheKey, planRequest, RateWindow,
    isSensitiveField, isDenied, siteState, skipReason,
  };
  if (typeof module !== "undefined") module.exports = globalThis.WA_LIVE;
})();
