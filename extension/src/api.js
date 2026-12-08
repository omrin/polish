// Claude API call + prompt building + response validation. Used by the background service worker.
// Raw fetch is used because an MV3 extension without a bundler cannot load the npm SDK.
(function () {
  const S = globalThis.WA_SHARED;
  const FALLBACK_BETA = "server-side-fallback-2026-07-01";

  const MESSAGES = {
    no_api_key: "Add your Anthropic API key in Options.",
    empty: "No text in this field.",
    too_long: "The text is too long. Select a smaller part.",
    auth: "Invalid API key.",
    rate_limit: "Rate limited — try again in a few seconds.",
    network: "Can't reach the Anthropic API (check your connection or proxy).",
    refusal: "Claude declined to process this text.",
    bad_response: "Unexpected response — try again or shorten the text.",
  };

  class WAError extends Error {
    constructor(code, message) { super(message || MESSAGES[code] || "Something went wrong."); this.code = code; }
  }

  const DEFAULT_SETTINGS = {
    apiKey: "",
    model: S.default_model,
    fastModel: S.fast_model,
    useFastModel: false,
    labels: S.default_labels.slice(),
    explanationLanguage: "auto",
    maxChars: S.limits.max_chars,
    refusalFallback: true,
    apiBaseUrl: "https://api.anthropic.com",
    // Live checking (off until the person turns it on and accepts the privacy note).
    liveEnabled: false,
    liveConsentAt: 0,
    liveScope: "all", // "all" (except blocked sites) | "allowlist"
    liveSites: {},    // host -> true/false overrides
    liveDenylistExtra: [],
    liveStyle: true,
  };

  function buildSystemPrompt(mode, labels, explanationLanguage) {
    if (!(mode in S.rephrasing_instruction)) throw new Error(`unknown mode ${mode}`);
    const lang = S.explanation_language[explanationLanguage] || S.explanation_language.auto;
    const instruction = S.rephrasing_instruction[mode]
      .split("{n}").join(String(labels.length))
      .split("{labels}").join(labels.join(", "));
    return S.system_prompt.split("{explanation_language}").join(lang)
      .split("{rephrasing_instruction}").join(instruction);
  }

  function buildUserMessage(text) { return S.user_template.split("{text}").join(text); }

  const TYPES = new Set(["spelling", "grammar", "punctuation", "style"]);
  const isStr = (v) => typeof v === "string";

  function parseResponse(raw, originalText) {
    let data;
    try { data = JSON.parse(raw); } catch (e) { throw new WAError("bad_response"); }
    if (!data || typeof data !== "object" || Array.isArray(data) || !isStr(data.corrected_text)
        || !Array.isArray(data.corrections || []) || !Array.isArray(data.rephrasings || []))
      throw new WAError("bad_response");
    const corrections = data.corrections || [];
    for (const c of corrections) {
      if (!c || !isStr(c.original) || !isStr(c.replacement) || !isStr(c.explanation) || !TYPES.has(c.type))
        throw new WAError("bad_response");
    }
    const rephrasings = data.rephrasings || [];
    for (const r of rephrasings) if (!r || !isStr(r.label) || !isStr(r.text)) throw new WAError("bad_response");
    const kept = corrections.filter((c) => c.original && originalText.includes(c.original));
    return {
      corrected_text: data.corrected_text,
      corrections: kept,
      rephrasings,
      has_changes: data.corrected_text !== originalText,
      dropped_corrections: corrections.length - kept.length,
    };
  }

  function activeModel(s) { return s.useFastModel ? s.fastModel : s.model; }

  function buildRequest(text, mode, settings) {
    const model = activeModel(settings);
    const body = {
      model,
      max_tokens: 16000,
      system: buildSystemPrompt(mode, settings.labels, settings.explanationLanguage),
      messages: [{ role: "user", content: buildUserMessage(text) }],
      output_config: { effort: "low", format: { type: "json_schema", schema: S.schema } },
    };
    const headers = {
      "content-type": "application/json",
      "x-api-key": settings.apiKey,
      "anthropic-version": "2023-06-01",
      "anthropic-dangerous-direct-browser-access": "true",
    };
    if (settings.refusalFallback && S.fallback_models.includes(model)) {
      headers["anthropic-beta"] = FALLBACK_BETA;
      body.fallbacks = "default";
    }
    return { url: `${settings.apiBaseUrl.replace(/\/$/, "")}/v1/messages`, headers, body };
  }

  async function analyze(text, mode, settingsIn, fetchImpl) {
    const settings = Object.assign({}, DEFAULT_SETTINGS, settingsIn || {});
    const doFetch = fetchImpl || globalThis.fetch.bind(globalThis);
    if (!settings.apiKey) throw new WAError("no_api_key");
    if (!text || !text.trim()) throw new WAError("empty");
    if (text.length > settings.maxChars)
      throw new WAError("too_long", `Text is ${text.length.toLocaleString()} characters; limit is ${settings.maxChars.toLocaleString()}. Select a smaller part.`);
    const req = buildRequest(text, mode, settings);
    let resp;
    try {
      resp = await doFetch(req.url, {
        method: "POST", headers: req.headers, body: JSON.stringify(req.body),
        signal: AbortSignal.timeout(S.limits.timeout_seconds * 1000),
      });
    } catch (e) {
      throw new WAError("network");
    }
    let json = null;
    try { json = await resp.json(); } catch (e) { /* handled below */ }
    if (!resp.ok) {
      if (resp.status === 401) throw new WAError("auth");
      if (resp.status === 403) throw new WAError("auth", "This API key isn't allowed to use that model.");
      if (resp.status === 429) throw new WAError("rate_limit");
      const msg = json && json.error && json.error.message ? json.error.message : resp.statusText;
      throw new WAError("api_error", `API error ${resp.status}: ${msg}`);
    }
    if (!json) throw new WAError("bad_response");
    if (json.stop_reason === "refusal") throw new WAError("refusal");
    if (json.stop_reason === "max_tokens") throw new WAError("too_long", "The response was cut off — select a shorter piece of text.");
    const block = (json.content || []).find((b) => b.type === "text");
    if (!block) throw new WAError("bad_response");
    const result = parseResponse(block.text, text);
    result.model = json.model || req.body.model;
    return result;
  }

  // ------------------------------------------------------------------ live checking
  const LIVE = S.live;
  const LIVE_TYPES = new Set(["spelling", "grammar", "punctuation", "style"]);

  function buildLiveSystemPrompt(style, explanationLanguage) {
    const lang = S.explanation_language[explanationLanguage] || S.explanation_language.auto;
    return LIVE.system_prompt
      .split("{style_instruction}").join(LIVE.style_instruction[style === false ? "off" : "on"])
      .split("{explanation_language}").join(lang)
      .split("{max_issues}").join(String(LIVE.limits.max_issues_per_block));
  }

  const buildLiveUserMessage = (blocks) =>
    blocks.map((b) => LIVE.block_template.split("{id}").join(String(b.id)).split("{text}").join(b.text)).join("\n");

  function buildLiveRequest(blocks, settings) {
    const model = settings.fastModel || S.fast_model;
    const body = {
      model,
      max_tokens: LIVE.max_tokens,
      system: buildLiveSystemPrompt(settings.liveStyle, settings.explanationLanguage),
      messages: [{ role: "user", content: buildLiveUserMessage(blocks) }],
      output_config: { effort: "low", format: { type: "json_schema", schema: LIVE.schema } },
    };
    if (LIVE.disable_thinking_model_prefixes.some((p) => model.startsWith(p))) body.thinking = { type: "disabled" };
    return body;
  }

  /** Validate the model's live answer; returns a list of issues (never throws on a bad answer). */
  function parseLiveResponse(raw, blockIds) {
    let data;
    try { data = JSON.parse(raw); } catch (e) { return []; }
    const ids = blockIds ? new Set(blockIds) : null;
    const list = data && Array.isArray(data.issues) ? data.issues : [];
    return list.filter((i) => i && Number.isInteger(i.block) && (!ids || ids.has(i.block))
      && isStr(i.before) && isStr(i.original) && isStr(i.replacement) && isStr(i.explanation) && LIVE_TYPES.has(i.type));
  }

  /** Own-key live check: straight to Anthropic with the fast model. Returns issues. */
  async function liveCheck(blocks, settingsIn, fetchImpl, signal) {
    const settings = Object.assign({}, DEFAULT_SETTINGS, settingsIn || {});
    if (!settings.apiKey) throw new WAError("no_api_key");
    const doFetch = fetchImpl || globalThis.fetch.bind(globalThis);
    const body = buildLiveRequest(blocks, settings);
    let resp;
    try {
      resp = await doFetch(`${settings.apiBaseUrl.replace(/\/$/, "")}/v1/messages`, {
        method: "POST",
        headers: {
          "content-type": "application/json", "x-api-key": settings.apiKey, "anthropic-version": "2023-06-01",
          "anthropic-dangerous-direct-browser-access": "true",
        },
        body: JSON.stringify(body),
        signal: signal || AbortSignal.timeout(LIVE.timeout_seconds * 1000),
      });
    } catch (e) {
      if (e && e.name === "AbortError") throw new WAError("aborted", "Cancelled.");
      throw new WAError("network");
    }
    let json = null;
    try { json = await resp.json(); } catch (e) { /* handled below */ }
    if (!resp.ok) {
      if (resp.status === 401) throw new WAError("auth");
      if (resp.status === 429) throw new WAError("rate_limit");
      throw new WAError("api_error", `API error ${resp.status}`);
    }
    if (!json || json.stop_reason === "refusal" || json.stop_reason === "max_tokens") return [];
    const block = (json.content || []).find((b) => b.type === "text");
    return block ? parseLiveResponse(block.text, blocks.map((b) => b.id)) : [];
  }

  globalThis.WA_API = { buildLiveSystemPrompt, buildLiveUserMessage, buildLiveRequest, parseLiveResponse, liveCheck, WAError, MESSAGES, DEFAULT_SETTINGS, buildSystemPrompt, buildUserMessage,
    parseResponse, buildRequest, analyze, activeModel };
  if (typeof module !== "undefined") module.exports = globalThis.WA_API;
})();
