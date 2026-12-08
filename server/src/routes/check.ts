import Anthropic from "@anthropic-ai/sdk";
import { Hono } from "hono";
import { z } from "zod";
import type { AppEnv } from "../env";
import { origin } from "../env";
import { ApiError, err } from "../errors";
import { buildLiveRequest, callClaude, type ClaudeReply } from "../lib/anthropic";
import { nowSec, ulid } from "../lib/ids";
import { balance, hold } from "../lib/ledger";
import { logEvent } from "../lib/log";
import { MILLI_PER_CREDIT, milliFor, rawCostMicro } from "../lib/pricing";
import { LIVE } from "../lib/prompt";
import { bearerUser } from "../middleware/auth";
import { rateLimit } from "../middleware/ratelimit";

const MAX_BLOCKS = LIVE.limits.max_blocks_per_request; // 6
const MAX_CHARS = LIVE.limits.max_chars_per_request; // 3000
const MAX_TOPUPS = 3; // the first top-up plus at most two repeats

const Block = z.object({
  id: z.number().int().min(1).max(64),
  text: z.string().min(1).max(800),
}).strict();

// The block count is checked after parsing so that too many blocks is a 413, like too much text.
const Body = z.object({
  blocks: z.array(Block).min(1),
  explanation_language: z.enum(["auto", "en", "he"]).optional().default("auto"),
  style: z.boolean().optional().default(true),
}).strict();

const ISSUE_TYPES = new Set<string>(LIVE.schema.properties.issues.items.properties.type.enum);

export interface LiveIssue { block: number; before: string; original: string; replacement: string; type: string; explanation: string }

/** Keep only well-formed issues that point at a block we sent. Anything else is dropped silently. */
export function cleanIssues(raw: unknown, ids: Set<number>): LiveIssue[] {
  const list = (raw as { issues?: unknown } | null)?.issues;
  if (!Array.isArray(list)) return [];
  const out: LiveIssue[] = [];
  for (const i of list) {
    if (!i || typeof i !== "object") continue;
    const { block, before, original, replacement, type, explanation } = i as Record<string, unknown>;
    if (typeof block !== "number" || !Number.isInteger(block) || !ids.has(block)) continue;
    if (typeof before !== "string" || typeof original !== "string" || typeof replacement !== "string") continue;
    if (typeof type !== "string" || !ISSUE_TYPES.has(type) || typeof explanation !== "string") continue;
    out.push({ block, before, original, replacement, type, explanation });
  }
  return out;
}

/**
 * Make sure the user's live meter is positive. Each top-up moves one credit through the ledger
 * (an atomic hold, then a 'live_topup' settle charging it) and adds 1000 milli to the meter in the same batch.
 * A crash between the hold and the settle leaves a stale hold, which releaseStaleHolds refunds.
 */
async function ensureMeter(db: D1Database, userId: string, buyUrl: string): Promise<{ milli: number; topups: number }> {
  const row = await db.prepare("SELECT live_milli FROM users WHERE id = ?").bind(userId).first<{ live_milli: number }>();
  let milli = row?.live_milli ?? 0;
  let topups = 0;
  while (milli <= 0 && topups < MAX_TOPUPS) {
    const rid = ulid();
    const held = await hold(db, userId, rid, 1, 1, buyUrl); // 402 insufficient_credits at zero balance
    const [, upd] = await db.batch([
      db.prepare(
        `INSERT INTO ledger (id, user_id, kind, delta_credits, ref, request_id, credits_charged, mode, created_at)
         VALUES (?, ?, 'settle', ?, ?, ?, ?, 'live_topup', ?) ON CONFLICT(ref) DO NOTHING RETURNING id`,
      ).bind(ulid(), userId, held - 1, `settle:${rid}`, rid, 1, nowSec()),
      db.prepare("UPDATE users SET live_milli = live_milli + ? WHERE id = ? RETURNING live_milli").bind(MILLI_PER_CREDIT, userId),
    ]);
    milli = (upd.results[0] as { live_milli: number }).live_milli;
    topups++;
  }
  return { milli, topups };
}

export const check = new Hono<AppEnv>();

check.post("/", bearerUser, async (c) => {
  const started = Date.now();
  const userId = c.get("userId")!;
  const parsed = Body.safeParse(await c.req.json().catch(() => null));
  if (!parsed.success) throw err.badRequest();
  const { blocks, explanation_language, style } = parsed.data;
  const ids = new Set(blocks.map((b) => b.id));
  if (ids.size !== blocks.length) throw err.badRequest("Block ids must be unique.");
  const chars = blocks.reduce((n, b) => n + b.text.length, 0);
  if (blocks.length > MAX_BLOCKS || chars > MAX_CHARS) {
    throw new ApiError(413, "text_too_long", `Send at most ${MAX_BLOCKS} blocks and ${MAX_CHARS.toLocaleString("en-US")} characters per request.`);
  }

  await rateLimit(c.env.DB, `check_min:${userId}`, 20, 60);
  await rateLimit(c.env.DB, `check_day:${userId}`, 1500, 86400);

  const today = new Date().toISOString().slice(0, 10);
  const cap = Number(c.env.MAX_DAILY_RAW_COST_USD || "0") * 1_000_000;
  if (cap > 0) {
    const d = await c.env.DB.prepare("SELECT raw_cost_micro FROM daily_usage WHERE day = ?").bind(today).first<{ raw_cost_micro: number }>();
    if ((d?.raw_cost_micro ?? 0) >= cap) throw new ApiError(503, "service_paused", "Polish is paused for maintenance. Try again later.");
  }

  const rid = c.get("rid");
  const model = c.env.FAST_MODEL;
  const meter = await ensureMeter(c.env.DB, userId, `${origin(c.env)}/account#buy`);

  // Metadata only: never the text.
  const log = (status: number, extra: Record<string, string | number | null> = {}) =>
    logEvent({ rid, uid: userId, route: "check", status, blocks: blocks.length, chars, style, topups: meter.topups, ms: Date.now() - started, ...extra });

  let reply: ClaudeReply;
  try {
    reply = await callClaude(c.env, buildLiveRequest(blocks, model, style, explanation_language), { timeoutSeconds: LIVE.timeout_seconds });
  } catch (e) {
    // Nothing more is charged; a top-up already made stays on the meter for the next check.
    const status = e instanceof Anthropic.APIError ? (e as any).status : undefined;
    log(502, { err_code: status ? `upstream_${status}` : "upstream_network" });
    if (status === 429) throw new ApiError(429, "rate_limited", "Polish is busy right now. Try again in a few seconds.", { retry_after: 5 });
    throw new ApiError(502, "upstream_error", "The AI service didn't respond. Try again.");
  }

  // Anthropic bills every completed call, including refusals and truncated replies, so meter them all.
  const { input_tokens, output_tokens } = reply.usage;
  const raw = rawCostMicro(reply.usage, reply.model);
  const milli = milliFor(reply.usage, reply.model);
  const db = c.env.DB;
  const [upd] = await db.batch([
    db.prepare("UPDATE users SET live_milli = live_milli - ? WHERE id = ? RETURNING live_milli").bind(milli, userId),
    db.prepare(
      `INSERT INTO live_usage (user_id, day, requests, input_tokens, output_tokens, raw_cost_micro, milli_charged)
       VALUES (?, ?, 1, ?, ?, ?, ?)
       ON CONFLICT(user_id, day) DO UPDATE SET requests = requests + 1,
         input_tokens = input_tokens + excluded.input_tokens, output_tokens = output_tokens + excluded.output_tokens,
         raw_cost_micro = raw_cost_micro + excluded.raw_cost_micro, milli_charged = milli_charged + excluded.milli_charged`,
    ).bind(userId, today, input_tokens, output_tokens, raw, milli),
    db.prepare(
      `INSERT INTO daily_usage (day, requests, raw_cost_micro) VALUES (?, 1, ?)
       ON CONFLICT(day) DO UPDATE SET requests = requests + 1, raw_cost_micro = raw_cost_micro + excluded.raw_cost_micro`,
    ).bind(today, raw),
  ]);
  const liveMilli = (upd.results[0] as { live_milli: number }).live_milli;

  // Live checking stays silent on refusals, truncation and malformed output: no underlines, no error.
  let issues: LiveIssue[] = [];
  if (reply.stop_reason !== "refusal" && reply.stop_reason !== "max_tokens") {
    try {
      issues = cleanIssues(JSON.parse(reply.text ?? ""), ids);
    } catch {
      issues = [];
    }
  }
  log(200, { model: reply.model, in: input_tokens, out: output_tokens, milli, live_milli: liveMilli, issues: issues.length, stop: reply.stop_reason });

  return c.json({
    result: { issues },
    model: reply.model,
    usage: { input_tokens, output_tokens, milli_charged: milli, live_milli: liveMilli, balance_credits: await balance(db, userId) },
  });
});
