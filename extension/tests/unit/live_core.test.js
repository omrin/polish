const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");
require("../../src/shared.js");
const L = require("../../src/live_core.js");

const F = JSON.parse(fs.readFileSync(path.join(__dirname, "../../../desktop/tests/fixtures/live_cases.json"), "utf8"));

for (const c of F.locate) {
  test(`locate: ${c.name}`, () => {
    const got = L.locateAll(c.block, c.issues).map((i) => ({ prefix: c.block.slice(0, i.start), match: c.block.slice(i.start, i.end) }));
    assert.deepStrictEqual(got, c.expect);
  });
}

for (const c of F.split) {
  test(`split: ${c.name}`, () => {
    const got = L.splitBlocks(c.text).map((b) => ({ prefix: c.text.slice(0, b.start), text: b.text, skip: !!b.skip }));
    assert.deepStrictEqual(got, c.expect);
  });
}

test("split: long paragraph into sentence chunks", () => {
  const s = F.split_long;
  const text = s.sentence.repeat(s.count);
  const blocks = L.splitBlocks(text, s.max);
  assert.equal(blocks.length, s.expect_chunks);
  assert.deepStrictEqual(blocks.map((b) => b.text.length), s.expect_chunk_lengths);
  assert.equal(blocks.map((b) => b.text).join(""), text);
  assert.equal(blocks[1].start, 600);
});

test("split: a single over-long sentence is skipped", () => {
  const blocks = L.splitBlocks("word ".repeat(200), 600);
  assert.equal(blocks.length, 1);
  assert.equal(blocks[0].skip, "too_long");
});

for (const c of F.carry) {
  test(`carry: ${c.name}`, () => {
    const got = L.carryOver(c.old, c.issues.map(([start, end]) => ({ start, end })), c.new).map((i) => [i.start, i.end]);
    assert.deepStrictEqual(got, c.expect);
  });
}

test("LRU cache evicts the oldest", () => {
  const c = new L.LruCache(2);
  c.set("a", 1); c.set("b", 2); c.get("a"); c.set("c", 3);
  assert.ok(c.has("a") && c.has("c") && !c.has("b"));
});

test("planRequest: skips cached and skipped blocks, respects caps", () => {
  const blocks = ["one two three", "cached block here", "x", "four five six", "seven eight nine"].map((t) => ({ text: t, skip: L.skipReason(t) }));
  const plan = L.planRequest(blocks, (t) => t === "cached block here", { max_blocks_per_request: 2, max_chars_per_request: 3000 });
  assert.deepStrictEqual(plan, [{ id: 1, text: "one two three" }, { id: 2, text: "four five six" }]);
  const tiny = L.planRequest(blocks, () => false, { max_blocks_per_request: 6, max_chars_per_request: 20 });
  assert.deepStrictEqual(tiny.map((b) => b.text), ["one two three"]);
});

test("RateWindow", () => {
  const r = new L.RateWindow(2);
  assert.ok(r.allow(0) && r.allow(1));
  assert.ok(!r.allow(2));
  assert.ok(r.allow(60001));
});

function el(tag, attrs = {}, extra = {}) {
  return { tagName: tag, getAttribute: (n) => (n in attrs ? attrs[n] : null), closest: () => null, ...extra };
}

test("isSensitiveField matrix", () => {
  const yes = [
    el("INPUT", { type: "password" }), el("INPUT", { type: "email" }), el("INPUT", { type: "search" }),
    el("INPUT", { autocomplete: "one-time-code" }), el("INPUT", { autocomplete: "off" }), el("INPUT", { name: "card_number" }),
    el("INPUT", { placeholder: "Your password" }), el("INPUT", { maxlength: "6" }), el("TEXTAREA", { inputmode: "numeric" }),
    el("TEXTAREA", { "data-gramm": "false" }), el("TEXTAREA", {}, { readOnly: true }),
    el("TEXTAREA", {}, { closest: (sel) => (sel.includes("spellcheck") ? {} : null) }),
    el("DIV", {}, { closest: (sel) => (sel.includes("monaco") ? {} : null) }),
    el("TEXTAREA", { autocomplete: "cc-number" }),
  ];
  const no = [el("TEXTAREA"), el("INPUT", { type: "text", name: "subject" }), el("TEXTAREA", { autocomplete: "off" }), el("DIV", { contenteditable: "true" })];
  yes.forEach((e, i) => assert.equal(L.isSensitiveField(e), true, `yes[${i}]`));
  no.forEach((e, i) => assert.equal(L.isSensitiveField(e), false, `no[${i}]`));
  const pw = el("INPUT", { type: "text" });
  assert.equal(L.isSensitiveField(pw, new Set([pw])), true);
});

test("siteState: consent, denylist, scope and per-site overrides", () => {
  const on = { liveEnabled: true, liveConsentAt: 1, liveScope: "all", liveSites: {} };
  assert.deepStrictEqual(L.siteState("https://mail.google.com/x", on), { on: true, reason: "all" });
  assert.equal(L.siteState("https://mail.google.com/x", { ...on, liveConsentAt: 0 }).on, false);
  for (const u of ["https://www.leumi.co.il/a", "https://login.example.com/", "https://shop.com/checkout/1", "https://x.okta.com", "file:///c:/x.html", "https://docs.google.com/document/d/1"]) {
    assert.equal(L.siteState(u, on).reason, "blocked", u);
  }
  assert.equal(L.siteState("https://mail.google.com/x", { ...on, liveScope: "allowlist" }).reason, "not_allowed");
  assert.equal(L.siteState("https://mail.google.com/x", { ...on, liveScope: "allowlist", liveSites: { "mail.google.com": true } }).on, true);
  assert.equal(L.siteState("https://mail.google.com/x", { ...on, liveSites: { "mail.google.com": false } }).reason, "site_off");
  assert.equal(L.siteState("https://intranet.sheba.example/x", { ...on, liveDenylistExtra: ["sheba.example"] }).reason, "blocked");
});
