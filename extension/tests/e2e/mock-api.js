// Tiny stand-in for api.anthropic.com: serves the test page and canned /v1/messages replies.
const http = require("node:http");
const fs = require("node:fs");
const path = require("node:path");

const FIX = (n) => fs.readFileSync(path.join(__dirname, "../../../desktop/tests/fixtures", n), "utf8");
const PAGE = fs.readFileSync(path.join(__dirname, "fixtures/page.html"));

// Live-check rules: [find, replacement, type, explanation, mustFollow?]
const LIVE_RULES = [
  ["wnat", "want", "spelling", "Spelling."],
  ["has", "have", "grammar", "Use 'have' with 'I'.", "I "],
  ["very unique", "unique", "style", "'Unique' needs no intensifier."],
  ["הולכת", "הולך", "grammar", "התאמה במין."],
];
function parseBlocks(user) {
  const out = [];
  const re = /<block id="(\d+)">([\s\S]*?)<\/block>/g;
  let m;
  while ((m = re.exec(user))) out.push({ id: Number(m[1]), text: m[2] });
  return out;
}
function liveIssues(blocks) {
  const issues = [];
  for (const b of blocks) {
    for (const [find, replacement, type, explanation, mustFollow] of LIVE_RULES) {
      let i = b.text.indexOf(find);
      while (i !== -1) {
        const before = b.text.slice(Math.max(0, i - 20), i);
        if (!mustFollow || b.text.slice(i - mustFollow.length, i) === mustFollow) {
          issues.push({ block: b.id, before, original: find, replacement, type, explanation });
        }
        i = b.text.indexOf(find, i + 1);
      }
    }
  }
  return issues;
}

function start() {
  const requests = [];
  const emails = [];
  const liveRequests = [];
  const live = { delay: 0 };
  const server = http.createServer((req, res) => {
    const cors = { "access-control-allow-origin": "*", "access-control-allow-headers": "*", "access-control-allow-methods": "POST, OPTIONS" };
    if (req.method === "OPTIONS") { res.writeHead(204, cors); return res.end(); }
    if (req.method === "GET") {
      res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
      return res.end(req.url.startsWith("/live.html") ? fs.readFileSync(path.join(__dirname, "fixtures/live.html")) : PAGE);
    }
    let raw = "";
    req.on("data", (c) => (raw += c));
    req.on("end", () => {
      const body = JSON.parse(raw);
      const send = (status, obj) => { res.writeHead(status, { ...cors, "content-type": "application/json" }); res.end(JSON.stringify(obj)); };
      if (req.url.startsWith("/emails")) { emails.push(body); return send(200, { id: "email_1" }); }
      requests.push({ headers: req.headers, body });
      if (req.headers["x-api-key"] === "bad-key")
        return send(401, { type: "error", error: { type: "authentication_error", message: "invalid x-api-key" } });
      const user = body.messages[0].content;
      const schemaProps = body.output_config && body.output_config.format && body.output_config.format.schema.properties;
      if (schemaProps && schemaProps.issues) {
        liveRequests.push({ headers: req.headers, body, blocks: parseBlocks(user) });
        const reply = () => send(200, { id: "msg_live", type: "message", role: "assistant", model: body.model, stop_reason: "end_turn",
          content: [{ type: "text", text: JSON.stringify({ issues: liveIssues(parseBlocks(user)) }) }], usage: { input_tokens: 700, output_tokens: 150 } });
        return live.delay ? setTimeout(reply, live.delay) : reply();
      }
      const fixture = /[֐-׿]/.test(user) ? "response_he.json"
        : /exactly \d+ alternatives/.test(body.system) ? "response_rephrase.json" : "response_en.json";
      send(200, { id: "msg_test", type: "message", role: "assistant", model: body.model, stop_reason: "end_turn",
        content: [{ type: "text", text: FIX(fixture) }], usage: { input_tokens: 600, output_tokens: 500 } });
    });
  });
  return new Promise((resolve) => server.listen(0, "127.0.0.1", () => resolve({ server, requests, emails, liveRequests, live, port: server.address().port })));
}

module.exports = { start };
