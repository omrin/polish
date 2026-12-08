const test = require("node:test");
const assert = require("node:assert");
require("../../src/shared.js");
require("../../src/api.js");
const ACC = require("../../src/account.js");
const API = globalThis.WA_API;

test("live request: fast model, thinking off for Haiku, no fallbacks, blocks wrapped", () => {
  const r = API.buildLiveRequest([{ id: 1, text: "I wnat it" }, { id: 2, text: "Second one here" }], { fastModel: "claude-haiku-5-5", liveStyle: false, explanationLanguage: "he" });
  assert.equal(r.model, "claude-haiku-5-5");
  assert.deepStrictEqual(r.thinking, { type: "disabled" });
  assert.ok(!("fallbacks" in r) && !("temperature" in r));
  assert.equal(r.messages[0].content, '<block id="1">I wnat it</block>\n<block id="2">Second one here</block>');
  assert.match(r.system, /never use this type/);
  assert.match(r.system, /written in Hebrew/);
  assert.doesNotMatch(r.system, /\{[a-z_]+\}/);
  assert.deepStrictEqual(r.output_config.format.schema, globalThis.WA_SHARED.live.schema);
  const custom = API.buildLiveRequest([{ id: 1, text: "x y z w" }], { fastModel: "claude-sonnet-5-5" });
  assert.ok(!("thinking" in custom));
});

test("parseLiveResponse keeps only valid issues for sent blocks", () => {
  const good = { block: 1, before: "", original: "a", replacement: "b", type: "spelling", explanation: "x" };
  const raw = JSON.stringify({ issues: [good, { ...good, block: 9 }, { ...good, type: "tone" }, { ...good, original: 5 }] });
  assert.deepStrictEqual(API.parseLiveResponse(raw, [1]), [good]);
  assert.deepStrictEqual(API.parseLiveResponse("not json", [1]), []);
});

test("own-key liveCheck maps errors and stays silent on refusals", async () => {
  const resp = (status, json) => async () => ({ ok: status < 300, status, json: async () => json });
  await assert.rejects(API.liveCheck([{ id: 1, text: "a b" }], { apiKey: "" }, resp(200, {})), (e) => e.code === "no_api_key");
  await assert.rejects(API.liveCheck([{ id: 1, text: "a b" }], { apiKey: "k" }, resp(401, {})), (e) => e.code === "auth");
  await assert.rejects(API.liveCheck([{ id: 1, text: "a b" }], { apiKey: "k" }, resp(429, {})), (e) => e.code === "rate_limit");
  assert.deepStrictEqual(await API.liveCheck([{ id: 1, text: "a b" }], { apiKey: "k" }, resp(200, { stop_reason: "refusal", content: [] })), []);
});

test("account liveCheckViaServer posts to /v1/check and maps 402", async () => {
  const calls = [];
  const fetchImpl = async (url, init) => {
    calls.push({ url, body: JSON.parse(init.body) });
    return { ok: false, status: 402, json: async () => ({ error: { code: "insufficient_credits", buy_url: "https://x/buy" } }) };
  };
  const settings = { ...ACC.DEFAULT_ACCOUNT, serverBaseUrl: "https://svc.test", refreshToken: "rt", accessToken: "at", accessTokenExp: Math.floor(Date.now() / 1000) + 3600, liveStyle: true };
  await assert.rejects(ACC.liveCheckViaServer([{ id: 1, text: "a b c" }], settings, { fetchImpl, store: { set: async () => {} } }), (e) => e.code === "no_credits");
  assert.equal(calls[0].url, "https://svc.test/v1/check");
  assert.deepStrictEqual(calls[0].body, { blocks: [{ id: 1, text: "a b c" }], explanation_language: "auto", style: true });
});
