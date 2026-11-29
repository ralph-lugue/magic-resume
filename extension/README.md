# ResuMatch — browser extension (beta)

Tailors a resume from whatever job posting you're currently viewing, using
your ResuMatch account, without leaving the page.

## Setup

1. **On the server side**: an admin must grant you extension access —
   Admin → Users → **Grant extension** on your row (off for everyone by
   default).
2. **Get a token**: log into the web app → **Settings** → **Browser
   extension** → **Generate token**. Copy it (you'll paste it into the
   extension once).
3. **Load the extension** (Chrome, unpacked — no store listing yet):
   - `chrome://extensions` → enable **Developer mode** (top right) → **Load
     unpacked** → select this `extension/` folder.
4. Click the extension's icon in the toolbar → paste the token from step 2 →
   **Connect**. (The app's URL is fixed inside the extension — nothing to
   configure there.)
5. Pick a **profile** and a **template** in the popup — these are remembered
   for every future generation until you change them.

## Using it

Open any job posting page. A small overlay appears bottom-right:

- **Tailor this page** — reads the page's visible text as the job
  description and generates a tailored resume from your selected profile +
  template (same pipeline the web app itself uses). Covers the whole page
  with a loading spinner while it works (it can take 30-45 seconds), then
  shows a link to open the PDF.
- **Fill** — autofills the *current* page:
  - identity fields (name, email, phone, LinkedIn, address, headline) set
    directly from the tailored resume;
  - a "cover letter" field, drafted on demand for that resume;
  - open-ended screening questions ("Why do you want this role?", etc.),
    answered on demand by the AI, the same way the web app's own "Answer
    questions" feature works.

  File uploads (resume, photo) and multiple-choice/yes-no questions (visa
  status, work authorization, etc.) are deliberately left alone rather than
  guessed, and reported as skipped so you know to handle them yourself.

  The resume used is cached **per browser tab**, so you can tailor several
  jobs in parallel across tabs without them overwriting each other. If a
  job's "Apply" link/button opens a new tab, that new tab automatically
  inherits its opener tab's cached resume; failing that (e.g. the
  application page was opened in an unrelated tab), Fill falls back to
  whichever resume was tailored most recently.

## How auth works

The extension does **not** share your login session/cookie with the web
app — a cross-site request from a `chrome-extension://` page can't reliably
carry a `SameSite=Lax` session cookie, and loosening that cookie's
`SameSite` to make it work would weaken CSRF protection for the *entire*
app, not just this feature. Instead, the extension authenticates every
request with the bearer token from Settings. Regenerating that token (in
Settings) immediately invalidates the old one everywhere it's in use.

## Known limitations (beta)

- **Page-text extraction** is a generic `<main>`/`<article>`-or-`<body>`
  text grab — works well on most job boards, but there's no per-site
  scraping logic, so a very cluttered page may include nav/footer text in
  the "job description."
- **Autofill** is heuristic (matches common field name/id/placeholder/
  autocomplete patterns for identity fields, and a best-effort label lookup
  for open-ended questions) — it fills what it recognizes and leaves the
  rest. It does not attempt file-upload fields (attaching a file to a file
  input isn't something a web page or extension can do for security
  reasons) or multiple-choice/yes-no fields (answered manually on purpose).
- Question answers are matched back to the right field by the order they
  were sent in, not by re-parsing the AI's response text — good enough in
  practice, but an unusual page layout could in theory land an answer in
  the wrong field.
- **`host_permissions: ["<all_urls>"]`** and the **`tabs`** permission (used
  to look up a tab's opener for cache inheritance, and clean up per-tab
  cache entries when a tab closes) are intentionally broad — the overlay
  needs to work on arbitrary job-board domains you haven't specified in
  advance. Chrome will show the broadest permission warning ("Read and
  change all your data on all websites") when you load it.
- Not published to the Chrome Web Store — "Load unpacked" only, for now.
