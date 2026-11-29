/**
 * Popup UI: one-time connection setup (just the API token — the backend URL
 * is fixed in background.js, never something a user types), then profile/
 * template pickers whose selection the background worker reads for every
 * "Tailor from this page" click made from the content-script overlay.
 */

const CONFIG_KEY = "rt_config";

const setupEl = document.getElementById("setup");
const mainEl = document.getElementById("main");
const tokenInput = document.getElementById("token");
const saveBtn = document.getElementById("save");
const setupStatus = document.getElementById("setupStatus");
const whoStatus = document.getElementById("whoStatus");
const profileSel = document.getElementById("profile");
const templateSel = document.getElementById("template");
const editConnBtn = document.getElementById("editConn");

function send(msg) {
  return new Promise((resolve) => chrome.runtime.sendMessage(msg, resolve));
}

async function getConfig() {
  const { [CONFIG_KEY]: cfg } = await chrome.storage.local.get(CONFIG_KEY);
  return cfg || { token: "", profileId: "", templateId: "" };
}

async function setConfig(patch) {
  const cfg = await getConfig();
  const next = { ...cfg, ...patch };
  await chrome.storage.local.set({ [CONFIG_KEY]: next });
  return next;
}

async function showSetup(prefill) {
  setupEl.style.display = "block";
  mainEl.style.display = "none";
  if (prefill) tokenInput.value = prefill.token || "";
}

async function showMain() {
  setupEl.style.display = "none";
  mainEl.style.display = "block";

  const who = await send({ type: "WHOAMI" });
  if (!who.ok) {
    whoStatus.innerHTML = '<span class="err">' + who.error + "</span>";
    return showSetup(await getConfig());
  }
  if (!who.data.extension_enabled) {
    whoStatus.innerHTML =
      '<span class="err">Connected as ' + who.data.email + ", but extension access isn't granted yet. Ask your admin.</span>";
    return;
  }
  whoStatus.innerHTML = '<span class="ok">Connected as ' + who.data.email + "</span>";

  const cfg = await getConfig();

  const [profiles, templates] = await Promise.all([send({ type: "LIST_PROFILES" }), send({ type: "LIST_TEMPLATES" })]);
  if (profiles.ok) {
    profileSel.innerHTML = profiles.data.map((p) => `<option value="${p.id}">${p.name}</option>`).join("");
    if (cfg.profileId) profileSel.value = cfg.profileId;
    if (!profileSel.value && profiles.data.length) profileSel.value = String(profiles.data[0].id);
  }
  if (templates.ok) {
    templateSel.innerHTML = templates.data.map((t) => `<option value="${t.id}">${t.name}</option>`).join("");
    if (cfg.templateId !== undefined) templateSel.value = cfg.templateId;
  }
  await setConfig({ profileId: profileSel.value, templateId: templateSel.value });
}

profileSel.addEventListener("change", () => setConfig({ profileId: profileSel.value }));
templateSel.addEventListener("change", () => setConfig({ templateId: templateSel.value }));

saveBtn.addEventListener("click", async () => {
  const token = tokenInput.value.trim();
  if (!token) {
    setupStatus.innerHTML = '<span class="err">Paste your token first.</span>';
    return;
  }
  saveBtn.disabled = true;
  setupStatus.textContent = "Connecting…";
  await setConfig({ token });
  const who = await send({ type: "WHOAMI" });
  saveBtn.disabled = false;
  if (!who.ok) {
    setupStatus.innerHTML = '<span class="err">' + who.error + "</span>";
    return;
  }
  setupStatus.innerHTML = '<span class="ok">Connected.</span>';
  showMain();
});

editConnBtn.addEventListener("click", () => showSetup());

(async function init() {
  const cfg = await getConfig();
  if (cfg.token) {
    showMain();
  } else {
    showSetup(cfg);
  }
})();
