const L = globalThis.WA_LIVE;
const DEF = globalThis.WA_API.DEFAULT_SETTINGS;
const $ = (id) => document.getElementById(id);
const KEYS = ["liveEnabled", "liveConsentAt", "liveScope", "liveSites", "liveDenylistExtra", "liveStyle"];

async function load() {
  const s = Object.assign({}, DEF, await chrome.storage.local.get([...KEYS, "liveUsage"]));
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  let host = "";
  try {
    const u = new URL(tab.url);
    if (u.protocol === "http:" || u.protocol === "https:") host = u.hostname; // not chrome://, extension or file pages
  } catch (e) { /* no URL */ }
  $("live").checked = !!(s.liveEnabled && s.liveConsentAt);
  $("host").textContent = host || "this page";
  $("site-row").hidden = !host;
  $("not-here").hidden = !!host;
  const st = L.siteState(tab ? tab.url : "", { ...s, liveEnabled: true, liveConsentAt: 1 });
  $("site").checked = st.on;
  $("site").disabled = !host || !$("live").checked;
  const notes = { blocked: "Off by default here (banking, sign-in or payment page).", not_allowed: "You check only sites you turn on.", site_off: "You turned this site off.", site_on: "", all: "" };
  $("site-note").textContent = notes[st.reason] || "";
  const day = new Date().toISOString().slice(0, 10);
  const n = s.liveUsage && s.liveUsage.day === day ? s.liveUsage.n : 0;
  $("usage").textContent = $("live").checked ? `${n} live check${n === 1 ? "" : "s"} today` : "";

  $("live").onchange = async () => {
    if ($("live").checked && !s.liveConsentAt) {
      // First time: show the privacy note on the Options page before anything is sent.
      $("live").checked = false;
      await chrome.tabs.create({ url: chrome.runtime.getURL("src/options.html#live-consent") });
      window.close();
      return;
    }
    await chrome.storage.local.set({ liveEnabled: $("live").checked });
    load();
  };
  $("site").onchange = async () => {
    const sites = { ...(s.liveSites || {}) };
    sites[host] = $("site").checked;
    await chrome.storage.local.set({ liveSites: sites });
    load();
  };
}

$("options").addEventListener("click", (e) => { e.preventDefault(); chrome.runtime.openOptionsPage(); window.close(); });
load();
