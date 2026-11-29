/**
 * Background service worker (Manifest V3).
 *
 * Owns two kinds of state:
 *  - config (API token, chosen profile/template) — chrome.storage.local,
 *    persists across browser restarts, set from the popup. The backend URL
 *    is NOT part of this — it's a single fixed deployment (BASE_URL below),
 *    not something a user should ever need to type in.
 *  - "last generated" resume — chrome.storage.session, cached PER TAB so
 *    multiple job applications can be tailored in parallel (one per tab)
 *    without clobbering each other. When a job's "Apply" link/button opens a
 *    new tab, that new tab inherits its opener's cached resume automatically,
 *    since the JD page and the application page are usually different tabs
 *    for the same job. As a last-resort fallback (e.g. the apply page was
 *    opened in an unrelated tab, pasted URL, etc.) Fill uses the single
 *    most-recently-generated resume across all tabs.
 */

const BASE_URL = "https://resume-tailor-openai-production.up.railway.app";

const CONFIG_KEY = "rt_config"; // { token, profileId, templateId }
const CACHE_KEY = "rt_cache"; // { [tabId]: { resume_id, name, title, contact, pdf_url, view_url, savedAt } }
const LATEST_KEY = "rt_latest"; // same shape, whichever tab generated most recently

async function getConfig() {
  const { [CONFIG_KEY]: cfg } = await chrome.storage.local.get(CONFIG_KEY);
  return cfg || { token: "", profileId: "", templateId: "" };
}

async function apiFetch(path, options = {}) {
  const cfg = await getConfig();
  if (!cfg.token) {
    throw new Error("Paste your ResuMatch API token in the extension popup first.");
  }
  const resp = await fetch(BASE_URL + path, {
    ...options,
    headers: {
      Authorization: "Bearer " + cfg.token,
      ...(options.body ? { "Content-Type": "application/json" } : {}),
      ...(options.headers || {}),
    },
  });
  let body = null;
  try {
    body = await resp.json();
  } catch (e) {
    /* non-JSON error page; body stays null */
  }
  if (!resp.ok) {
    const detail = (body && body.detail) || `Request failed (${resp.status})`;
    throw new Error(detail);
  }
  return body;
}

async function apiFetchBinary(path) {
  const cfg = await getConfig();
  if (!cfg.token) {
    throw new Error("Paste your ResuMatch API token in the extension popup first.");
  }
  const resp = await fetch(BASE_URL + path, { headers: { Authorization: "Bearer " + cfg.token } });
  if (!resp.ok) throw new Error(`Request failed (${resp.status})`);
  const buf = await resp.arrayBuffer();
  return bufferToBase64(buf);
}

function bufferToBase64(buf) {
  const bytes = new Uint8Array(buf);
  let binary = "";
  const chunk = 0x8000; // avoid a giant single call to String.fromCharCode
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

// ---- per-tab cache -----------------------------------------------------

async function getCacheMap() {
  const { [CACHE_KEY]: m } = await chrome.storage.session.get(CACHE_KEY);
  return m || {};
}

async function setTabCache(tabId, data) {
  const m = await getCacheMap();
  m[tabId] = data;
  await chrome.storage.session.set({ [CACHE_KEY]: m, [LATEST_KEY]: data });
}

async function getTabCache(tabId) {
  const m = await getCacheMap();
  if (m[tabId]) return m[tabId];
  // Walk up the opener chain (a few hops max) in case this tab was opened
  // from a job-posting tab that already has a cached resume — covers "click
  // Apply, opens a new tab" without needing the content script to know
  // anything about tab relationships itself.
  try {
    let tab = await chrome.tabs.get(tabId);
    let hops = 0;
    while (tab && tab.openerTabId && hops < 5) {
      if (m[tab.openerTabId]) return m[tab.openerTabId];
      tab = await chrome.tabs.get(tab.openerTabId);
      hops++;
    }
  } catch (e) {
    /* tab may already be gone; fall through to the global fallback */
  }
  const { [LATEST_KEY]: latest } = await chrome.storage.session.get(LATEST_KEY);
  return latest || null;
}

chrome.tabs.onRemoved.addListener(async (tabId) => {
  const m = await getCacheMap();
  if (tabId in m) {
    delete m[tabId];
    await chrome.storage.session.set({ [CACHE_KEY]: m });
  }
});

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  (async () => {
    try {
      const tabId = sender.tab && sender.tab.id;
      if (msg.type === "WHOAMI") {
        sendResponse({ ok: true, data: await apiFetch("/api/ext/whoami") });
      } else if (msg.type === "LIST_PROFILES") {
        sendResponse({ ok: true, data: await apiFetch("/api/ext/profiles") });
      } else if (msg.type === "LIST_TEMPLATES") {
        sendResponse({ ok: true, data: await apiFetch("/api/ext/templates") });
      } else if (msg.type === "GENERATE") {
        const cfg = await getConfig();
        if (!cfg.profileId) throw new Error("Pick a profile in the extension popup first.");
        const data = await apiFetch("/api/ext/generate", {
          method: "POST",
          body: JSON.stringify({
            jd_text: msg.jdText,
            profile_id: Number(cfg.profileId),
            template_id: cfg.templateId || "",
          }),
        });
        data.savedAt = Date.now();
        if (tabId != null) await setTabCache(tabId, data);
        sendResponse({ ok: true, data });
      } else if (msg.type === "GET_LAST") {
        const data = tabId != null ? await getTabCache(tabId) : null;
        sendResponse({ ok: true, data });
      } else if (msg.type === "GET_ANSWERS") {
        sendResponse({
          ok: true,
          data: await apiFetch("/api/ext/answers", {
            method: "POST",
            body: JSON.stringify({ resume_id: msg.resumeId, questions: msg.questions }),
          }),
        });
      } else if (msg.type === "GET_COVER_LETTER") {
        sendResponse({
          ok: true,
          data: await apiFetch("/api/ext/cover-letter", {
            method: "POST",
            body: JSON.stringify({ resume_id: msg.resumeId }),
          }),
        });
      } else if (msg.type === "GET_RESUME_FILE") {
        const base64 = await apiFetchBinary(`/api/ext/resume/${msg.resumeId}/file`);
        sendResponse({ ok: true, data: { base64 } });
      } else if (msg.type === "GET_BASE_URL") {
        sendResponse({ ok: true, data: BASE_URL });
      } else {
        sendResponse({ ok: false, error: "Unknown message type: " + msg.type });
      }
    } catch (err) {
      sendResponse({ ok: false, error: err.message || String(err) });
    }
  })();
  return true; // keep the message channel open for the async response
});
