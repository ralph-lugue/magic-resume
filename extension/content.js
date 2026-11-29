/**
 * Injected on every page. Adds a small floating overlay with:
 *
 *  - a "Last generated" preview card, showing whatever is cached for THIS TAB
 *    (or inherited from the tab that opened this one, e.g. a JD page's
 *    "Apply" link opening the application form in a new tab) as soon as the
 *    overlay loads, so you can see what Fill would use before you click it.
 *    Multiple tabs can each have their own tailored resume in flight at once.
 *  - "Tailor this page" — grabs the page's text as the job description and
 *    asks the background worker to generate a resume from it (using the
 *    profile/template chosen in the popup). Shows a full-page loading cover
 *    while it runs, since it can take 30-45 seconds.
 *  - "Fill" — autofills the CURRENT page: identity fields (name/email/phone/
 *    address/headline) straight from the resume, the resume's own PDF
 *    attached to the page's resume-upload field, a "cover letter" field
 *    drafted on demand, and open-ended screening questions answered on
 *    demand by the AI. Any other file upload (e.g. a photo) and multiple-
 *    choice/yes-no questions are deliberately left alone (see comments
 *    below) and reported as skipped.
 *
 * The whole UI lives inside a shadow root so a host page's own CSS (resets,
 * `all: unset`, aggressive `!important` rules, etc.) can't hide or restyle
 * it — the most common reason the overlay would otherwise turn invisible or
 * broken-looking on some sites.
 *
 * All actual network calls happen in background.js; this script only reads
 * the page and talks to the background worker via chrome.runtime.sendMessage.
 */
(function () {
  if (window.__resuMatchInjected) return;
  window.__resuMatchInjected = true;

  function send(msg) {
    return new Promise((resolve) => chrome.runtime.sendMessage(msg, resolve));
  }

  // ---- shadow-isolated overlay UI --------------------------------------
  //
  // Docked as a slim tab at the vertical MIDDLE of the right edge, not a
  // bottom-right floating box: bottom corners are exactly where cookie-
  // consent banners, chat widgets (Intercom/Drift/etc.) and "back to top"
  // buttons tend to live on real sites, and those often share our max
  // z-index and get injected later in the DOM, so they win the paint order
  // and visually bury a bottom-anchored overlay. The vertical-middle edge is
  // essentially never claimed by other page chrome. The tab is always
  // visible; clicking it slides the full panel out to its left.

  const host = document.createElement("div");
  host.style.cssText = "position:fixed;top:50%;right:0;transform:translateY(-50%);z-index:2147483647;all:initial;";
  const root = host.attachShadow({ mode: "open" });

  const style = document.createElement("style");
  style.textContent = `
    :host { all: initial; }
    * { box-sizing: border-box; font: 13px -apple-system, Segoe UI, Roboto, Arial, sans-serif; }
    .dock { display: flex; align-items: center; }
    .tab {
      writing-mode: vertical-rl; text-orientation: mixed;
      background: #2563eb; color: #fff; font-weight: 700; letter-spacing: .03em;
      padding: 16px 7px; border-radius: 10px 0 0 10px; cursor: pointer; user-select: none;
      box-shadow: -2px 2px 10px rgba(0,0,0,.18);
    }
    .tab:hover { background: #1d4fd1; }
    .panel {
      display: none; flex-direction: column; align-items: stretch; gap: 8px;
      width: 260px; max-height: 80vh; overflow-y: auto;
      background: #fff; color: #1a1a1a; border-radius: 12px 0 0 12px;
      padding: 10px; box-shadow: -4px 4px 20px rgba(0,0,0,.25); border: 1px solid #e5e7eb; border-right: none;
    }
    .dock.open .panel { display: flex; }
    .head { display: flex; align-items: center; justify-content: space-between; }
    .brand { font-weight: 700; color: #2563eb; }
    .close-btn {
      border: none; background: transparent; color: #9ca3af; cursor: pointer;
      font-size: 15px; line-height: 1; padding: 2px 4px;
    }
    .close-btn:hover { color: #374151; }
    .cache-card {
      background: #f8f9fb; border: 1px solid #e9ecf2; border-radius: 8px; padding: 8px;
      display: none;
    }
    .cache-card.show { display: block; }
    .cache-name { font-weight: 600; }
    .cache-meta { color: #6b7280; font-size: 12px; margin-top: 2px; }
    .cache-link { color: #2563eb; text-decoration: none; font-size: 12px; }
    .cache-empty { color: #9ca3af; font-size: 12px; padding: 2px 0; }
    .btn-row { display: flex; gap: 6px; }
    button.action {
      flex: 1; padding: 8px 10px; border: none; border-radius: 8px; cursor: pointer;
      font-weight: 600; color: #fff;
    }
    button.action:disabled { opacity: .6; cursor: default; }
    .btn-tailor { background: #2563eb; }
    .btn-fill { background: #374151; }
    .status { font-size: 12px; padding: 2px 0; display: none; }
    .status.show { display: block; }
    .status.err { color: #dc2626; }
  `;

  const dock = document.createElement("div");
  dock.className = "dock";
  dock.innerHTML = `
    <div class="panel">
      <div class="head">
        <span class="brand">ResuMatch</span>
        <button type="button" class="close-btn" title="Close">×</button>
      </div>
      <div class="cache-card">
        <div class="cache-name"></div>
        <div class="cache-meta"></div>
        <a class="cache-link" target="_blank">Open PDF</a>
      </div>
      <div class="cache-empty">Nothing generated yet this session.</div>
      <div class="btn-row">
        <button type="button" class="action btn-tailor">Tailor this page</button>
        <button type="button" class="action btn-fill">Fill</button>
      </div>
      <div class="status"></div>
    </div>
    <div class="tab" title="Open ResuMatch">ResuMatch</div>
  `;
  root.appendChild(style);
  root.appendChild(dock);
  document.documentElement.appendChild(host);

  const panel = dock.querySelector(".panel");
  const tab = dock.querySelector(".tab");
  const closeBtn = dock.querySelector(".close-btn");
  tab.addEventListener("click", () => dock.classList.toggle("open"));
  closeBtn.addEventListener("click", () => dock.classList.remove("open"));

  const tailorBtn = panel.querySelector(".btn-tailor");
  const fillBtn = panel.querySelector(".btn-fill");
  const statusEl = panel.querySelector(".status");
  const cacheCard = panel.querySelector(".cache-card");
  const cacheEmpty = panel.querySelector(".cache-empty");
  const cacheName = panel.querySelector(".cache-name");
  const cacheMeta = panel.querySelector(".cache-meta");
  const cacheLink = panel.querySelector(".cache-link");

  function showStatus(text, isError) {
    statusEl.textContent = text;
    statusEl.className = "status show" + (isError ? " err" : "");
  }

  function relativeTime(ms) {
    const mins = Math.max(0, Math.round((Date.now() - ms) / 60000));
    if (mins < 1) return "just now";
    if (mins < 60) return mins + "m ago";
    const hrs = Math.round(mins / 60);
    return hrs + "h ago";
  }

  async function getBaseUrl() {
    const r = await send({ type: "GET_BASE_URL" });
    return r.ok ? r.data : "";
  }

  async function refreshCache() {
    const res = await send({ type: "GET_LAST" });
    const data = res.ok ? res.data : null;
    if (!data) {
      cacheCard.classList.remove("show");
      cacheEmpty.style.display = "block";
      return null;
    }
    cacheEmpty.style.display = "none";
    cacheCard.classList.add("show");
    cacheName.textContent = data.name || "Untitled";
    cacheMeta.textContent = data.title ? data.title + " · " : "";
    cacheMeta.textContent += data.savedAt ? relativeTime(data.savedAt) : "cached this session";
    if (data.pdf_url) {
      const base = await getBaseUrl();
      cacheLink.href = new URL(data.pdf_url, base).href;
      cacheLink.style.display = "inline";
    } else {
      cacheLink.style.display = "none";
    }
    return data;
  }

  // Show whatever is already cached (possibly inherited from the tab that
  // opened this one) the moment the overlay loads, not only after Tailor
  // runs here.
  refreshCache();

  // ---- full-page loading cover, shown while tailoring runs --------------

  const coverHost = document.createElement("div");
  coverHost.style.cssText = "position:fixed;inset:0;z-index:2147483646;all:initial;display:none;";
  const coverRoot = coverHost.attachShadow({ mode: "open" });
  coverRoot.innerHTML = `
    <style>
      :host { all: initial; }
      .cover {
        position: fixed; inset: 0; background: rgba(255,255,255,.88);
        display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 14px;
        font: 14px -apple-system, Segoe UI, Roboto, Arial, sans-serif; color: #1a1a1a;
      }
      .spinner {
        width: 34px; height: 34px; border-radius: 50%;
        border: 3px solid #dbeafe; border-top-color: #2563eb;
        animation: spin 0.8s linear infinite;
      }
      @keyframes spin { to { transform: rotate(360deg); } }
      .cover-text { font-weight: 600; }
    </style>
    <div class="cover">
      <div class="spinner"></div>
      <div class="cover-text">Tailoring your resume…</div>
    </div>
  `;
  document.documentElement.appendChild(coverHost);

  function showCover(text) {
    if (text) coverRoot.querySelector(".cover-text").textContent = text;
    coverHost.style.display = "block";
  }
  function hideCover() {
    coverHost.style.display = "none";
  }

  // ---- "Tailor this page" ----------------------------------------------

  function extractPageText() {
    // Prefer an obvious main-content container if the page has one; falls
    // back to the whole visible body text otherwise. Best-effort — job
    // boards vary too much to do more without per-site rules.
    const main = document.querySelector("main, article, [role=main]");
    return (main || document.body).innerText.trim();
  }

  tailorBtn.addEventListener("click", async () => {
    tailorBtn.disabled = true;
    fillBtn.disabled = true;
    const jdText = extractPageText();
    if (!jdText || jdText.length < 80) {
      showStatus("Couldn't find enough page text to use as a job description.", true);
      tailorBtn.disabled = false;
      fillBtn.disabled = false;
      return;
    }
    showCover("Tailoring your resume…");
    const res = await send({ type: "GENERATE", jdText });
    hideCover();
    tailorBtn.disabled = false;
    fillBtn.disabled = false;
    if (!res.ok) {
      showStatus(res.error, true);
      return;
    }
    showStatus("Saved for this tab, " + res.data.name + ". Open the application page (or stay here) and click Fill.");
    await refreshCache();
  });

  // ---- "Fill" — creative autofill from the cached resume ----------------

  // Sets a value the way a real user typing would, so React/Vue-controlled
  // inputs (most modern ATS forms) actually pick up the change — a plain
  // `input.value = x` is silently ignored by those frameworks.
  function setNativeValue(el, value) {
    const proto = el.tagName === "TEXTAREA" ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, "value").set;
    setter.call(el, value);
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function fieldMatches(el, patterns) {
    const hay = [el.name, el.id, el.getAttribute("autocomplete"), el.placeholder, el.getAttribute("aria-label")]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
    return patterns.some((p) => p.test(hay));
  }

  function isVisible(el) {
    const style = window.getComputedStyle(el);
    return style.display !== "none" && style.visibility !== "hidden" && !el.disabled;
  }

  function isTextLike(el) {
    if (el.tagName === "TEXTAREA") return true;
    const t = (el.getAttribute("type") || "text").toLowerCase();
    return ["text", "email", "tel", "url", "search", "", "textarea"].includes(t);
  }

  // Best-effort label lookup: <label for>, a wrapping <label>, aria-label(ledby),
  // then the nearest preceding text-only sibling/ancestor, then placeholder.
  // Same heuristic real "fill this form" extensions use, since ATS markup
  // varies far too much for anything more precise.
  function findQuestionText(el) {
    if (el.id) {
      const lbl = document.querySelector(`label[for="${(window.CSS && CSS.escape) ? CSS.escape(el.id) : el.id}"]`);
      if (lbl && lbl.innerText && lbl.innerText.trim()) return lbl.innerText.trim();
    }
    const wrapping = el.closest("label");
    if (wrapping) {
      const clone = wrapping.cloneNode(true);
      clone.querySelectorAll("input, textarea, select, button").forEach((n) => n.remove());
      const text = clone.innerText && clone.innerText.trim();
      if (text) return text;
    }
    if (el.getAttribute("aria-label")) return el.getAttribute("aria-label").trim();
    const labelledby = el.getAttribute("aria-labelledby");
    if (labelledby) {
      const text = labelledby
        .split(/\s+/)
        .map((id) => (document.getElementById(id) ? document.getElementById(id).innerText : ""))
        .filter(Boolean)
        .join(" ")
        .trim();
      if (text) return text;
    }
    let node = el;
    for (let hop = 0; hop < 4 && node; hop++) {
      let sib = node.previousElementSibling;
      while (sib) {
        if (!sib.querySelector("input, textarea, select, button")) {
          const text = sib.innerText && sib.innerText.trim();
          if (text && text.length > 6 && text.length < 300) return text;
        }
        sib = sib.previousElementSibling;
      }
      node = node.parentElement;
    }
    return el.placeholder ? el.placeholder.trim() : "";
  }

  function looksLikeQuestion(text) {
    return !!text && text.length > 8 && text.length < 500 && (text.trim().endsWith("?") || text.length > 20);
  }

  async function fillIdentity(resume) {
    const contact = resume.contact || {};
    const [firstName, ...rest] = (resume.name || "").split(/\s+/);
    const lastName = rest.join(" ");
    const rules = [
      { patterns: [/full.?name/, /^name$/], value: resume.name },
      { patterns: [/first.?name/, /given.?name/], value: firstName },
      { patterns: [/last.?name/, /family.?name/, /sur.?name/], value: lastName },
      { patterns: [/e.?mail/], value: contact.email },
      { patterns: [/phone|mobile|tel(?!ework)/], value: contact.phone },
      { patterns: [/linkedin/], value: contact.linkedin },
      { patterns: [/location|address|city/], value: contact.address },
      { patterns: [/headline|professional.?title|current.?title/], value: resume.title },
    ];

    const inputs = Array.from(document.querySelectorAll("input, textarea")).filter(
      (el) => isVisible(el) && isTextLike(el) && !el.value
    );
    const matched = new Set();
    let filled = 0;
    for (const el of inputs) {
      for (const rule of rules) {
        if (rule.value && fieldMatches(el, rule.patterns)) {
          setNativeValue(el, rule.value);
          matched.add(el);
          filled++;
          break;
        }
      }
    }
    const remaining = inputs.filter((el) => !matched.has(el));
    return { filled, remaining };
  }

  // Attaches the tailored resume PDF to a page's own resume-upload field.
  // Browsers won't let a script hand a real *arbitrary local file* to a file
  // input (no OS file-picker access) — but they DO let script-created data
  // be attached via the DataTransfer API, which is exactly how drag-and-drop
  // file uploads work under the hood. Since we already have the PDF bytes
  // (we generated them), we can build a real File object in memory and set
  // it the same way a drag-and-drop would.
  async function fillResumeFile(resumeId, resumeName) {
    const fileInputs = Array.from(document.querySelectorAll("input[type=file]")).filter(isVisible);
    const targets = fileInputs.filter((el) => {
      const hay = (
        findQuestionText(el) + " " + (el.name || "") + " " + (el.id || "") + " " + (el.getAttribute("accept") || "")
      ).toLowerCase();
      return /resume|\bcv\b/.test(hay) && !/photo|picture|avatar|headshot|\bimage\b/.test(hay);
    });
    if (!targets.length || !resumeId) return { filled: 0, remaining: fileInputs };

    const res = await send({ type: "GET_RESUME_FILE", resumeId });
    if (!res.ok || !res.data || !res.data.base64) return { filled: 0, remaining: fileInputs };
    const binary = atob(res.data.base64);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
    const filename = (resumeName ? resumeName.replace(/\s+/g, "_") : "Resume") + ".pdf";
    const file = new File([bytes], filename, { type: "application/pdf" });

    let filled = 0;
    const filledEls = [];
    for (const el of targets) {
      try {
        const dt = new DataTransfer();
        dt.items.add(file);
        el.files = dt.files;
        el.dispatchEvent(new Event("change", { bubbles: true }));
        el.dispatchEvent(new Event("input", { bubbles: true }));
        filled++;
        filledEls.push(el);
      } catch (e) {
        /* some sites lock down file inputs against script writes; leave it for the user */
      }
    }
    const filledSet = new Set(filledEls);
    return { filled, remaining: fileInputs.filter((el) => !filledSet.has(el)) };
  }

  async function fillCoverLetter(remaining, resumeId) {
    const targets = remaining.filter((el) => /cover.?letter/i.test(findQuestionText(el) + " " + (el.name || "") + " " + (el.id || "")));
    if (!targets.length || !resumeId) return { filled: 0, remaining };
    const res = await send({ type: "GET_COVER_LETTER", resumeId });
    if (!res.ok || !res.data || !res.data.letter) return { filled: 0, remaining };
    targets.forEach((el) => setNativeValue(el, res.data.letter));
    const targetSet = new Set(targets);
    return { filled: targets.length, remaining: remaining.filter((el) => !targetSet.has(el)) };
  }

  async function fillQuestions(remaining, resumeId) {
    const withQuestions = remaining
      .map((el) => ({ el, q: findQuestionText(el) }))
      .filter((x) => looksLikeQuestion(x.q));
    if (!withQuestions.length || !resumeId) return { filled: 0, skipped: 0 };
    const questionsText = withQuestions.map((x, i) => `${i + 1}. ${x.q}`).join("\n");
    const res = await send({ type: "GET_ANSWERS", resumeId, questions: questionsText });
    if (!res.ok || !res.data || !Array.isArray(res.data.answers)) {
      return { filled: 0, skipped: withQuestions.length };
    }
    // Best-effort positional pairing: the AI answers each question in the
    // order it received them, so answers[i] lines up with withQuestions[i].
    let filled = 0;
    res.data.answers.forEach((a, i) => {
      const target = withQuestions[i];
      if (target && a.answer) {
        setNativeValue(target.el, a.answer);
        filled++;
      }
    });
    return { filled, skipped: withQuestions.length - filled };
  }

  fillBtn.addEventListener("click", async () => {
    fillBtn.disabled = true;
    tailorBtn.disabled = true;
    const cached = await refreshCache();
    if (!cached) {
      fillBtn.disabled = false;
      tailorBtn.disabled = false;
      showStatus("Nothing generated yet for this tab. Go tailor a resume on a job posting first, then come back here to Fill.", true);
      return;
    }

    // Multiple-choice/yes-no questions (visa status, work authorization,
    // etc.) are deliberately left for the user to answer themselves rather
    // than guessed, since a wrong compliance answer is worse than an empty
    // one. Any file upload that isn't recognized as the resume field (e.g. a
    // photo) is left alone too, since there's nothing to put in it.
    const choiceCount = document.querySelectorAll(
      "input[type=radio]:not([disabled]), input[type=checkbox]:not([disabled]), select:not([disabled])"
    ).length;

    showStatus("Filling in your details…");
    const identity = await fillIdentity(cached);
    showStatus("Attaching your resume file…");
    const resumeFile = await fillResumeFile(cached.resume_id, cached.name);
    showStatus("Drafting your cover letter and answers…");
    const afterLetter = await fillCoverLetter(identity.remaining, cached.resume_id);
    const questions = await fillQuestions(afterLetter.remaining, cached.resume_id);

    fillBtn.disabled = false;
    tailorBtn.disabled = false;

    const parts = [];
    if (identity.filled) parts.push(`${identity.filled} field(s)`);
    if (resumeFile.filled) parts.push("your resume file");
    if (afterLetter.filled) parts.push("a cover letter");
    if (questions.filled) parts.push(`${questions.filled} question(s)`);
    const notes = [];
    if (resumeFile.remaining.length) notes.push(`${resumeFile.remaining.length} other file upload(s)`);
    if (choiceCount) notes.push(`${choiceCount} multiple-choice question(s)`);

    let msg = parts.length ? `Filled ${parts.join(", ")} from ${cached.name}.` : "No matching fields found on this page.";
    if (notes.length) msg += ` Skipped ${notes.join(" and ")}, please handle those yourself.`;
    showStatus(msg, !parts.length);
  });
})();
