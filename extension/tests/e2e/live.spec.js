// End-to-end: live checking in the real extension against a mock Anthropic API that applies fixed rules.
const test = require("node:test");
const assert = require("node:assert");
const path = require("node:path");
const os = require("node:os");
const fs = require("node:fs");
const { chromium } = require("playwright");
const mock = require("./mock-api");

const EXT = path.resolve(__dirname, "../..");
const SHOTS = process.env.SHOTS_DIR || os.tmpdir();
let ctx, sw, api, page;

const LIVE_ON = { liveEnabled: true, liveConsentAt: 1, liveScope: "all", liveSites: {}, liveStyle: true };
async function setSettings(extra = {}) {
  await sw.evaluate(async (s) => { await chrome.storage.local.clear(); await chrome.storage.local.set(s); },
    { authMode: "api_key", apiKey: "test-key", apiBaseUrl: `http://127.0.0.1:${api.port}`, ...LIVE_ON, ...extra });
}
const underlines = () => page.locator("wa-live-host .u");
const card = () => page.locator("wa-live-host .card");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** Bounding box of the n-th underline, in page coordinates. */
async function underlineBoxes() {
  return page.evaluate(() => {
    const host = document.querySelector("wa-live-host");
    if (!host) return [];
    return [...host.shadowRoot.querySelectorAll(".u")].map((u) => {
      const r = u.getBoundingClientRect();
      return { left: r.left, right: r.right, top: r.top, color: getComputedStyle(u).backgroundColor };
    });
  });
}

test.before(async () => {
  api = await mock.start();
  const userDir = fs.mkdtempSync(path.join(os.tmpdir(), "wa-e2e-live-"));
  ctx = await chromium.launchPersistentContext(userDir, {
    channel: "chromium", headless: true,
    args: [`--disable-extensions-except=${EXT}`, `--load-extension=${EXT}`],
  });
  [sw] = ctx.serviceWorkers();
  if (!sw) sw = await ctx.waitForEvent("serviceworker");
  for (const p of ctx.pages()) if (p.url().startsWith("chrome-extension://")) await p.close();
});

test.after(async () => { await ctx?.close(); api?.server.close(); });

test.beforeEach(async () => {
  await setSettings();
  api.liveRequests.length = 0;
  api.live.delay = 0;
  if (page) await page.close();
  page = await ctx.newPage();
  await page.goto(`http://127.0.0.1:${api.port}/live.html`);
});

test("textarea: underlines sit under the right words, hover shows the card, Accept fixes only that word, Ctrl+Z undoes", async () => {
  await page.click("#ta");
  await page.keyboard.type("I wnat it. I has it and he has it.");
  await underlines().nth(1).waitFor();
  assert.equal(await underlines().count(), 2, "wnat + the first 'has' only");
  // Monospace: expected x of a character = content left + index * char width.
  const geo = await page.evaluate(() => {
    const ta = document.querySelector("#ta"); const r = ta.getBoundingClientRect();
    const c = document.createElement("canvas").getContext("2d"); c.font = "16px monospace";
    return { left: r.left + ta.clientLeft + 8, cw: c.measureText("x").width };
  });
  const boxes = (await underlineBoxes()).sort((a, b) => a.left - b.left);
  const text = "I wnat it. I has it and he has it.";
  assert.ok(Math.abs(boxes[0].left - (geo.left + text.indexOf("wnat") * geo.cw)) < 2, `wnat underline at ${boxes[0].left}`);
  assert.ok(Math.abs(boxes[0].right - boxes[0].left - 4 * geo.cw) < 2);
  assert.ok(Math.abs(boxes[1].left - (geo.left + text.indexOf("has") * geo.cw)) < 2, "first 'has', not the second");
  assert.equal(boxes[0].color, "rgb(229, 72, 77)"); // red

  await page.mouse.move(boxes[0].left + 6, boxes[0].top - 4);
  await card().waitFor();
  assert.match(await card().textContent(), /wnat\s*→\s*want/);
  await page.screenshot({ path: path.join(SHOTS, "wa-live-textarea.png") });
  await card().locator('[data-act="accept"]').click();
  assert.equal(await page.inputValue("#ta"), "I want it. I has it and he has it.");
  await underlines().first().waitFor();
  assert.equal(await underlines().count(), 1, "the other issue stays");
  await page.keyboard.press("Control+z");
  assert.equal(await page.inputValue("#ta"), text);
});

test("Dismiss removes the underline", async () => {
  await page.click("#ta");
  await page.keyboard.type("I wnat it now.");
  await underlines().first().waitFor();
  const [b] = await underlineBoxes();
  await page.mouse.move(b.left + 5, b.top - 4);
  await card().waitFor();
  await card().locator('[data-act="dismiss"]').click();
  await sleep(200);
  assert.equal(await underlines().count(), 0);
});

test("style suggestions are blue", async () => {
  await page.click("#ta");
  await page.keyboard.type("This is a very unique idea.");
  await underlines().first().waitFor();
  const [b] = await underlineBoxes();
  assert.equal(b.color, "rgb(59, 139, 235)");
});

test("contenteditable: underline matches the word, page DOM untouched until Accept", async () => {
  await page.click("#ce");
  await page.keyboard.type("Today I wnat to rest.");
  await underlines().first().waitFor();
  const html = await page.evaluate(() => document.querySelector("#ce").innerHTML);
  const word = await page.evaluate(() => {
    const ce = document.querySelector("#ce"); const t = ce.firstChild; const i = t.data.indexOf("wnat");
    const r = document.createRange(); r.setStart(t, i); r.setEnd(t, i + 4); const b = r.getBoundingClientRect();
    return { left: b.left, right: b.right };
  });
  const [b] = await underlineBoxes();
  assert.ok(Math.abs(b.left - word.left) < 1.5 && Math.abs(b.right - word.right) < 1.5, JSON.stringify({ b, word }));
  assert.equal(await page.evaluate(() => document.querySelector("#ce").innerHTML), html);
  await page.mouse.move(b.left + 5, b.top - 4);
  await card().waitFor();
  await card().locator('[data-act="accept"]').click();
  assert.equal((await page.locator("#ce").innerText()).trim(), "Today I want to rest.");
});

test("Hebrew right-to-left", async () => {
  await page.click("#he");
  await page.keyboard.type("אני הולכת לבית הספר");
  await underlines().first().waitFor();
  const [b] = await underlineBoxes();
  const ta = await page.locator("#he").boundingBox();
  assert.ok(b.left > ta.x + ta.width / 2, "the second word sits right of center in RTL");
  await page.mouse.move(b.left + 5, b.top - 4);
  await card().waitFor();
  assert.equal(await card().getAttribute("dir"), "rtl");
  await page.screenshot({ path: path.join(SHOTS, "wa-live-hebrew.png") });
});

test("only changed paragraphs are sent; underlines follow when text above changes", async () => {
  await page.click("#ta");
  await page.keyboard.type("I wnat it now.");
  await underlines().first().waitFor();
  assert.equal(api.liveRequests.length, 1);
  const before = (await underlineBoxes())[0];
  await page.keyboard.press("Control+Home");
  await page.keyboard.type("Hello there my friend.\n");
  await sleep(1800);
  assert.equal(api.liveRequests.length, 2);
  assert.deepStrictEqual(api.liveRequests[1].blocks.map((b) => b.text), ["Hello there my friend."]);
  const after = (await underlineBoxes())[0];
  assert.ok(after.top > before.top + 10, "underline moved down a line");
});

test("never sends password, one-time-code or over-long fields", async () => {
  await page.click("#pw");
  await page.keyboard.type("I wnat my password");
  await page.click("#otp");
  await page.keyboard.type("123456 wnat");
  await page.locator("#long").fill("I wnat it. ".repeat(560)); // 6,160 characters
  await page.click("#long");
  await page.keyboard.type(" more");
  await sleep(2200);
  assert.equal(api.liveRequests.length, 0);
  const title = await page.evaluate(() => document.querySelector("wa-button-host").shadowRoot.querySelector(".b").title);
  assert.match(title, /Too long to check live/);
});

test("nothing is sent while live checking is off, or on a site turned off", async () => {
  await setSettings({ liveEnabled: false });
  await page.reload();
  await page.click("#ta");
  await page.keyboard.type("I wnat it now.");
  await sleep(1800);
  await setSettings({ liveSites: { "127.0.0.1": false } });
  await page.reload();
  await page.click("#ta");
  await page.keyboard.type("I wnat it now.");
  await sleep(1800);
  assert.equal(api.liveRequests.length, 0);
});

test("a newer edit cancels the stale check", async () => {
  api.live.delay = 1500;
  await page.click("#ta");
  await page.keyboard.type("I wnat it now.");
  await sleep(1300); // first request is in flight
  await page.keyboard.press("Control+a");
  await page.keyboard.type("We wnat more.");
  await underlines().first().waitFor({ timeout: 8000 });
  await sleep(500);
  const value = await page.inputValue("#ta");
  const [b] = await underlineBoxes();
  await page.mouse.move(b.left + 5, b.top - 4);
  await card().waitFor();
  assert.match(await card().textContent(), /wnat\s*→\s*want/);
  assert.equal(value, "We wnat more.");
});

test("first use asks for consent on the Options page", async () => {
  await sw.evaluate(async () => { await chrome.storage.local.clear(); await chrome.storage.local.set({ authMode: "api_key", apiKey: "k" }); });
  const id = new URL(sw.url()).host;
  const opt = await ctx.newPage();
  await opt.goto(`chrome-extension://${id}/src/options.html#live-consent`);
  await opt.locator("#consent").waitFor();
  assert.match(await opt.locator("#consent").textContent(), /patient-identifiable/);
  await opt.click("#consent-yes");
  const s = await sw.evaluate(() => chrome.storage.local.get(["liveEnabled", "liveConsentAt", "liveScope"]));
  assert.equal(s.liveEnabled, true);
  assert.ok(s.liveConsentAt > 0);
  assert.equal(s.liveScope, "all");
  await opt.close();
});

test("Options: the consent box is hidden until asked for, and 'Not now' closes it", async () => {
  const id = new URL(sw.url()).host;
  const opt = await ctx.newPage();
  await opt.goto(`chrome-extension://${id}/src/options.html`);
  await opt.locator("#liveEnabled").waitFor();
  assert.equal(await opt.locator("#consent").isVisible(), false, "no dialog on a plain visit");
  await sw.evaluate(() => chrome.storage.local.set({ liveEnabled: false, liveConsentAt: 0 }));
  await opt.reload();
  await opt.locator("#liveEnabled").click(); // stays unticked until the person accepts the privacy note
  await opt.locator("#consent").waitFor();
  assert.match(await opt.locator("#consent-dest").textContent(), /API key|Polish service/);
  // Radio buttons sit next to their labels (they used to be stretched across the dialog).
  const radio = await opt.locator("#cscope-all").boundingBox();
  assert.ok(radio.width < 30, `radio width ${radio.width}`);
  await opt.screenshot({ path: path.join(SHOTS, "wa-options-consent.png") });
  await opt.click("#consent-no");
  assert.equal(await opt.locator("#consent").isVisible(), false, "Not now closes the dialog");
  assert.equal(await opt.locator("#liveEnabled").isChecked(), false);
  await opt.close();
});

test("Popup on a non-web page says Polish doesn't run there (no internal ids)", async () => {
  const id = new URL(sw.url()).host;
  const pop = await ctx.newPage();
  await pop.goto(`chrome-extension://${id}/src/popup.html`); // the active tab is an extension page, like Options
  await pop.locator("#not-here").waitFor();
  assert.equal(await pop.locator("#site-row").isVisible(), false);
  assert.doesNotMatch(await pop.locator("body").innerText(), new RegExp(id));
  await pop.close();
});
