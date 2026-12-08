import { afterEach, describe, expect, it } from "vitest";
import { STARTER_CREDITS } from "../src/lib/pricing";
import { LIVE, PROMPT } from "../src/lib/prompt";
import { accessToken, anthropicReply, balanceOf, call, env, ledgerSum, makeUser, stubFetch } from "./helpers";

let stub: ReturnType<typeof stubFetch> | null = null;
afterEach(() => { stub?.restore(); stub = null; });
const check = (token: string, json: unknown) => call("/v1/check", { method: "POST", token, json });

const HAIKU = "claude-haiku-5-5";
// Haiku 5.5 at 700 in / 150 out: 70 + 75 = 145 µ$ raw, ceil(145 * 2.5 / 10) = 37 milli.
const USAGE = { input: 700, output: 150, model: HAIKU };
const MILLI = 37;
const BLOCKS = [{ id: 1, text: "I has a apple." }, { id: 2, text: "She dont like it." }];
const ISSUES = {
  issues: [
    { block: 1, before: "I ", original: "has", replacement: "have", type: "grammar", explanation: "Use have with I." },
    { block: 2, before: "She ", original: "dont", replacement: "doesn't", type: "grammar", explanation: "Use doesn't with she." },
  ],
};
const reply = (body: unknown = ISSUES, opts: Parameters<typeof anthropicReply>[1] = {}) =>
  anthropicReply(typeof body === "string" ? body : JSON.stringify(body), { ...USAGE, ...opts });

const liveMilli = async (id: string) =>
  (await env.DB.prepare("SELECT live_milli m FROM users WHERE id=?").bind(id).first<{ m: number }>())!.m;
const ledgerRows = async (id: string) =>
  (await env.DB.prepare("SELECT kind, delta_credits, mode, credits_charged, ref, request_id FROM ledger WHERE user_id=? ORDER BY created_at, id").bind(id).all<any>()).results;

async function setup(opts: { credits?: number } = {}) {
  const u = await makeUser(opts);
  const { access } = await accessToken(u.id);
  return { u, access };
}

describe("POST /v1/check", () => {
  it("forces the fast model and the live request shape", async () => {
    const { access } = await setup();
    stub = stubFetch({ "/v1/messages": reply() });
    const r = await check(access, { blocks: BLOCKS });
    expect(r.status).toBe(200);
    const j: any = await r.json();
    expect(j.result).toEqual(ISSUES);
    expect(j.model).toBe(HAIKU);

    expect(stub.calls.length).toBe(1);
    const sent = stub.calls[0];
    expect(sent.headers.get("authorization")).toBe("Bearer test-anthropic-key");
    expect(sent.headers.get("anthropic-beta")).toBeNull();
    expect(sent.body).toMatchObject({
      model: HAIKU, max_tokens: LIVE.max_tokens, thinking: { type: "disabled" },
      output_config: { effort: "low", format: { type: "json_schema", schema: LIVE.schema } },
    });
    for (const k of ["fallbacks", "betas", "temperature", "top_p", "top_k"]) expect(sent.body).not.toHaveProperty(k);
    expect(sent.body.messages).toEqual([{ role: "user", content: '<block id="1">I has a apple.</block>\n<block id="2">She dont like it.</block>' }]);
    expect(sent.body.system).toContain(LIVE.style_instruction.on);
    expect(sent.body.system).toContain("At most 8 issues per block");
    expect(sent.body.system).not.toMatch(/\{(style_instruction|explanation_language|max_issues)\}/);
  });

  it("passes style off and the explanation language into the system prompt", async () => {
    const { access } = await setup();
    stub = stubFetch({ "/v1/messages": reply({ issues: [] }) });
    expect((await check(access, { blocks: BLOCKS, style: false, explanation_language: "he" })).status).toBe(200);
    const sys: string = stub.calls[0].body.system;
    expect(sys).toContain(LIVE.style_instruction.off);
    expect(sys).not.toContain(LIVE.style_instruction.on);
    expect(sys).toContain(PROMPT.explanation_language.he);
  });

  it("requires a valid access token", async () => {
    expect((await call("/v1/check", { method: "POST", json: { blocks: BLOCKS } })).status).toBe(401);
  });

  it("400 on bad or extra fields, without calling the API", async () => {
    const { u, access } = await setup();
    stub = stubFetch({});
    const bad = [
      { blocks: BLOCKS, model: "claude-fable-5-1" },
      { blocks: [{ id: 1, text: "hi", extra: 1 }] },
      { blocks: [] },
      { blocks: [{ id: 0, text: "hello" }] },
      { blocks: [{ id: 65, text: "hello" }] },
      { blocks: [{ id: 1.5, text: "hello" }] },
      { blocks: [{ id: 1, text: "" }] },
      { blocks: [{ id: 1, text: "x".repeat(801) }] },
      { blocks: [{ id: 1, text: "a" }, { id: 1, text: "b" }] },
      { blocks: BLOCKS, style: "yes" },
      { blocks: BLOCKS, explanation_language: "fr" },
      {},
    ];
    for (const b of bad) expect((await check(access, b)).status, JSON.stringify(b)).toBe(400);
    expect(stub.calls.length).toBe(0);
    expect(await balanceOf(u.id)).toBe(STARTER_CREDITS);
  });

  it("413 over 3000 characters or over 6 blocks, without charging", async () => {
    const { u, access } = await setup();
    stub = stubFetch({});
    const big = Array.from({ length: 4 }, (_, i) => ({ id: i + 1, text: "x".repeat(751) }));
    const r = await check(access, { blocks: big });
    expect(r.status).toBe(413);
    expect(((await r.json()) as any).error.code).toBe("text_too_long");
    const many = Array.from({ length: 7 }, (_, i) => ({ id: i + 1, text: "hello" }));
    expect((await check(access, { blocks: many })).status).toBe(413);
    // Exactly at the limits is fine.
    stub.restore();
    stub = stubFetch({ "/v1/messages": reply({ issues: [] }) });
    const full = Array.from({ length: 6 }, (_, i) => ({ id: i + 1, text: "x".repeat(500) }));
    expect((await check(access, { blocks: full })).status).toBe(200);
    expect(await ledgerSum(u.id)).toBe(await balanceOf(u.id));
  });

  it("tops up the meter with one credit through the ledger, then meters actual usage", async () => {
    const { u, access } = await setup();
    stub = stubFetch({ "/v1/messages": reply() });
    const j: any = await (await check(access, { blocks: BLOCKS })).json();
    expect(j.usage).toEqual({ input_tokens: 700, output_tokens: 150, milli_charged: MILLI, live_milli: 1000 - MILLI, balance_credits: STARTER_CREDITS - 1 });
    expect(await liveMilli(u.id)).toBe(1000 - MILLI);
    expect(await balanceOf(u.id)).toBe(STARTER_CREDITS - 1);

    const rows = (await ledgerRows(u.id)).filter((r: any) => r.kind === "hold" || r.kind === "settle");
    expect(rows.length).toBe(2);
    const h = rows.find((r: any) => r.kind === "hold");
    const s = rows.find((r: any) => r.kind === "settle");
    expect(h).toMatchObject({ delta_credits: -1, ref: `hold:${h.request_id}` });
    expect(s).toMatchObject({ delta_credits: 0, credits_charged: 1, mode: "live_topup", request_id: h.request_id, ref: `settle:${h.request_id}` });
    expect(await ledgerSum(u.id)).toBe(await balanceOf(u.id));
  });

  it("a second check uses the meter without new ledger rows", async () => {
    const { u, access } = await setup();
    stub = stubFetch({ "/v1/messages": reply() });
    expect((await check(access, { blocks: BLOCKS })).status).toBe(200);
    const before = (await ledgerRows(u.id)).length;
    const j: any = await (await check(access, { blocks: BLOCKS })).json();
    expect(j.usage).toMatchObject({ milli_charged: MILLI, live_milli: 1000 - 2 * MILLI, balance_credits: STARTER_CREDITS - 1 });
    expect((await ledgerRows(u.id)).length).toBe(before);
    expect(await ledgerSum(u.id)).toBe(await balanceOf(u.id));
  });

  it("tops up again (with a distinct request id) while the meter is still not positive", async () => {
    const { u, access } = await setup();
    await env.DB.prepare("UPDATE users SET live_milli = -1500 WHERE id = ?").bind(u.id).run();
    stub = stubFetch({ "/v1/messages": reply() });
    const j: any = await (await check(access, { blocks: BLOCKS })).json();
    expect(j.usage).toMatchObject({ live_milli: 500 - MILLI, balance_credits: STARTER_CREDITS - 2 });
    const holds = (await ledgerRows(u.id)).filter((r: any) => r.kind === "hold");
    expect(holds.length).toBe(2);
    expect(new Set(holds.map((r: any) => r.request_id)).size).toBe(2);
    expect(await ledgerSum(u.id)).toBe(await balanceOf(u.id));
  });

  it("402 with a buy link at zero balance and an empty meter", async () => {
    const { u, access } = await setup({ credits: 0 });
    stub = stubFetch({});
    const r = await check(access, { blocks: BLOCKS });
    expect(r.status).toBe(402);
    expect(((await r.json()) as any).error).toMatchObject({ code: "insufficient_credits", buy_url: "https://polish.test/account#buy" });
    expect(stub.calls.length).toBe(0);
    expect(await liveMilli(u.id)).toBe(0);
    expect(await ledgerSum(u.id)).toBe(0);
  });

  it("keeps checking on a positive meter even at zero credits", async () => {
    const { u, access } = await setup({ credits: 0 });
    await env.DB.prepare("UPDATE users SET live_milli = 100 WHERE id = ?").bind(u.id).run();
    stub = stubFetch({ "/v1/messages": reply() });
    const j: any = await (await check(access, { blocks: BLOCKS })).json();
    expect(j.usage).toMatchObject({ live_milli: 100 - MILLI, balance_credits: 0 });
  });

  it("an upstream 500 charges nothing beyond the top-up", async () => {
    const { u, access } = await setup();
    stub = stubFetch({ "/v1/messages": reply("", { status: 500 }) });
    const r = await check(access, { blocks: BLOCKS });
    expect(r.status).toBe(502);
    expect(((await r.json()) as any).error.code).toBe("upstream_error");
    expect(await balanceOf(u.id)).toBe(STARTER_CREDITS - 1);
    expect(await liveMilli(u.id)).toBe(1000);
    const lu = await env.DB.prepare("SELECT COUNT(*) n FROM live_usage WHERE user_id = ?").bind(u.id).first<{ n: number }>();
    expect(lu!.n).toBe(0);
    expect(await ledgerSum(u.id)).toBe(await balanceOf(u.id));

    // The next check reuses that meter balance: no second top-up.
    stub.restore();
    stub = stubFetch({ "/v1/messages": reply() });
    const j: any = await (await check(access, { blocks: BLOCKS })).json();
    expect(j.usage).toMatchObject({ live_milli: 1000 - MILLI, balance_credits: STARTER_CREDITS - 1 });
  });

  it("maps upstream 429 to a retryable 429", async () => {
    const { access } = await setup();
    stub = stubFetch({ "/v1/messages": reply("", { status: 429 }) });
    const r = await check(access, { blocks: BLOCKS });
    expect(r.status).toBe(429);
    expect(r.headers.get("retry-after")).toBe("5");
    expect(((await r.json()) as any).error).toMatchObject({ code: "rate_limited", retry_after: 5 });
  });

  it("stays silent on a refusal or truncation, but still meters the usage", async () => {
    const { u, access } = await setup();
    stub = stubFetch({ "/v1/messages": reply("", { stop: "refusal" }) });
    let r = await check(access, { blocks: BLOCKS });
    expect(r.status).toBe(200);
    expect(((await r.json()) as any).result).toEqual({ issues: [] });
    expect(await liveMilli(u.id)).toBe(1000 - MILLI);

    stub.restore();
    stub = stubFetch({ "/v1/messages": reply('{"issues":[{"block":1', { stop: "max_tokens" }) });
    r = await check(access, { blocks: BLOCKS });
    expect(r.status).toBe(200);
    expect(((await r.json()) as any).result).toEqual({ issues: [] });
    expect(await liveMilli(u.id)).toBe(1000 - 2 * MILLI);
  });

  it("returns no issues for bad JSON and drops malformed issues", async () => {
    const { access } = await setup();
    stub = stubFetch({ "/v1/messages": reply("not json") });
    let j: any = await (await check(access, { blocks: BLOCKS })).json();
    expect(j.result).toEqual({ issues: [] });

    const good = ISSUES.issues[0];
    stub.restore();
    stub = stubFetch({ "/v1/messages": reply({ issues: [
      good,
      { ...good, block: 9 }, // not a block we sent
      { ...good, block: "1" },
      { ...good, type: "tone" },
      { ...good, explanation: null },
      { ...good, before: undefined },
      "junk",
      { ...good, extra: "dropped" },
    ] }) });
    j = await (await check(access, { blocks: BLOCKS })).json();
    expect(j.result.issues).toEqual([good, good]);
  });

  it("rate-limits to 20 checks a minute", async () => {
    const { access } = await setup();
    stub = stubFetch({ "/v1/messages": reply({ issues: [] }) });
    const codes: number[] = [];
    for (let i = 0; i < 21; i++) codes.push((await check(access, { blocks: BLOCKS })).status);
    expect(codes.slice(0, 20).every((c) => c === 200)).toBe(true);
    expect(codes[20]).toBe(429);
    expect(stub.calls.length).toBe(20);
  });

  it("updates live_usage and daily_usage", async () => {
    const { u, access } = await setup();
    const today = new Date().toISOString().slice(0, 10);
    const daily = async () =>
      (await env.DB.prepare("SELECT requests, raw_cost_micro FROM daily_usage WHERE day = ?").bind(today).first<{ requests: number; raw_cost_micro: number }>())
      ?? { requests: 0, raw_cost_micro: 0 };
    const d0 = await daily();
    stub = stubFetch({ "/v1/messages": reply() });
    await check(access, { blocks: BLOCKS });
    await check(access, { blocks: BLOCKS });
    const lu = await env.DB.prepare("SELECT * FROM live_usage WHERE user_id = ? AND day = ?").bind(u.id, today).first<any>();
    expect(lu).toMatchObject({ requests: 2, input_tokens: 1400, output_tokens: 300, raw_cost_micro: 290, milli_charged: 2 * MILLI });
    const d1 = await daily();
    expect(d1.requests - d0.requests).toBe(2);
    expect(d1.raw_cost_micro - d0.raw_cost_micro).toBe(290);
  });

  it("pauses at the daily cost cap", async () => {
    const { access } = await setup();
    const today = new Date().toISOString().slice(0, 10);
    await env.DB.prepare("INSERT INTO daily_usage (day, requests, raw_cost_micro) VALUES (?, 1, ?) ON CONFLICT(day) DO UPDATE SET raw_cost_micro = excluded.raw_cost_micro")
      .bind(today, 51_000_000).run();
    stub = stubFetch({});
    const r = await check(access, { blocks: BLOCKS });
    expect(r.status).toBe(503);
    expect(((await r.json()) as any).error.code).toBe("service_paused");
    await env.DB.prepare("DELETE FROM daily_usage").run();
  });
});
