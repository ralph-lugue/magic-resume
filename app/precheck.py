"""Zero-token, pre-generation checks over the pasted job description.

These run in pure Python (no LLM call) so they cost nothing and can gate the
expensive tailoring call:

  * duplicate company  — did the user already apply to this employer?
  * language           — does the JD demand a spoken language (e.g. Spanish)?
  * location/region    — does the JD restrict where the candidate must be?

Detection is heuristic and deliberately conservative: a miss just means no
warning (same as before), and any false positive is a warning the user dismisses.
"""
import re

# --- sentence splitting ------------------------------------------------------

_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")


def _sentences(text: str) -> list[str]:
    """Split JD text into trimmed, non-empty sentence-ish snippets."""
    return [s.strip() for s in _SENT_SPLIT.split(text or "") if s.strip()]


def _clip(s: str, limit: int = 240) -> str:
    s = " ".join(s.split())
    return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"


# --- spoken-language requirements -------------------------------------------

# Major spoken languages that show up as job requirements. (Programming
# languages are intentionally excluded. English is excluded too — it's the
# default working language and warning about it is just noise.)
_LANGUAGES = [
    "Spanish", "French", "German", "Italian", "Portuguese", "Dutch",
    "Russian", "Polish", "Ukrainian", "Czech", "Slovak", "Romanian", "Hungarian",
    "Greek", "Turkish", "Arabic", "Hebrew", "Hindi", "Urdu", "Bengali", "Punjabi",
    "Mandarin", "Cantonese", "Chinese", "Japanese", "Korean", "Vietnamese", "Thai",
    "Indonesian", "Malay", "Tagalog", "Filipino", "Swedish", "Norwegian", "Danish",
    "Finnish", "Icelandic", "Swahili", "Afrikaans", "Farsi", "Persian", "Catalan",
    "Serbian", "Croatian", "Bulgarian", "Slovenian", "Lithuanian", "Latvian",
    "Estonian",
]

# Words that mark a language mention as an actual requirement (not e.g. "polish
# your code"). Matched case-insensitively within the same sentence.
_LANG_CONTEXT = re.compile(
    r"(?i)\b(fluent|fluency|native|proficien\w*|bilingual|multilingual|"
    r"mother\s+tongue|written\s+and\s+spoken|command\s+of|speaker|speaking|"
    r"language\s+skills?|knowledge\s+of|must\s+speak|able\s+to\s+speak|"
    r"ability\s+to\s+speak|communicate\s+in|conversational|[BC][12]\s*level|"
    r"level\s*[BC][12])\b"
)


def detect_languages(jd: str) -> list[dict]:
    """Return [{term, text}] for spoken-language requirements found in the JD."""
    findings: list[dict] = []
    seen: set[str] = set()
    for sent in _sentences(jd):
        if not _LANG_CONTEXT.search(sent):
            continue
        for lang in _LANGUAGES:
            if lang.lower() in seen:
                continue
            if re.search(r"\b" + re.escape(lang) + r"\b", sent, re.IGNORECASE):
                findings.append({"term": lang, "text": _clip(sent)})
                seen.add(lang.lower())
    return findings


# --- location / region requirements -----------------------------------------

# Location is about GEOGRAPHY and work authorization only. Work arrangement
# (remote / hybrid / on-site / work-from-home) is handled by detect_work_model,
# so those phrases are deliberately NOT here — a remote role shouldn't raise a
# location warning on its own.
_LOCATION_PATTERNS = re.compile(
    r"(?i)\b("
    r"based\s+in|located\s+in|must\s+be\s+(?:located|based)|"
    r"must\s+(?:reside|live)|residing\s+in|reside\s+in|"
    r"relocat\w*|this\s+(?:position|role|job)\s+is\s+based|"
    r"authoriz\w*\s+to\s+work|eligible\s+to\s+work|right\s+to\s+work|"
    r"work\s+authoriz\w*|visa\s+sponsor\w*|no\s+visa\s+sponsor\w*|"
    r"commutable|must\s+be\s+willing\s+to\s+relocate|"
    r"citizen\w*\s+(?:required|only)|security\s+clearance"
    r")\b"
)


# Broad regions/blocs aren't an actionable relocation constraint — "eligible to
# work in Europe" or "based in the EU" is too broad to warn about. A specific
# country or city is. (A country like "the US" stays specific.)
_BROAD_REGIONS = {
    "europe", "european", "european union", "eu", "eea", "emea", "apac",
    "america", "americas", "north america", "latin america", "latam", "mena",
    "asia", "africa", "worldwide", "global", "anywhere", "schengen", "gcc",
    # The US is the user's home country — a whole-country "US" isn't an
    # actionable relocation constraint (a specific city or foreign country is).
    "us", "usa", "united states", "united states of america", "the us",
}
_PLACE_RE = re.compile(
    r"(?:\bin|\bto|\bwithin|\bacross)\s+(?:the\s+)?"
    r"([A-Z][A-Za-z.&'-]+(?:\s+[A-Z][A-Za-z.&'-]+){0,3})"
)
# A location line that talks about the client/customer (not the candidate) is
# not a constraint on where the applicant must be — unless it also addresses the
# candidate ("you must…", "required to…").
_CLIENT_RE = re.compile(r"(?i)\b(?:our\s+)?(?:client|customer|end[-\s]?client)s?\b")
_CANDIDATE_RE = re.compile(
    r"(?i)\b(you|your|candidate|applicant|must|require[ds]?|need\s+to|"
    r"expected\s+to|should\s+be|willing\s+to)\b"
)


def _only_broad_region(sent: str) -> bool:
    """True if the sentence's only named places are broad regions (e.g. Europe)."""
    places = _PLACE_RE.findall(sent)
    if not places:
        return False  # no explicit place (e.g. "must relocate") — keep it
    norm = [re.sub(r"[^a-z ]", "", p.lower()).strip() for p in places]
    return all(p in _BROAD_REGIONS for p in norm if p)


# Filler words that don't make a place "specific" on their own.
_PLACE_FILLER = {"the", "of", "and", "remote", "only", "preferred", "area",
                 "region", "based", "hybrid", "onsite", "on", "site"}


def _place_is_specific(text: str) -> bool:
    """True if `text` names a specific city/country (not a broad region or the US)."""
    norm = " ".join(re.sub(r"[^a-z ]", " ", (text or "").lower()).split())
    if not norm or norm in _BROAD_REGIONS:
        return False
    remaining = [w for w in norm.split() if w not in _BROAD_REGIONS and w not in _PLACE_FILLER]
    return bool(remaining)


# A labeled location field, e.g. "Location: Amsterdam, Netherlands" (the value
# may sit on the same line or the next line). Job postings often state the
# location this way, with no "based in"-style phrase to catch.
_LOCATION_LABEL_RE = re.compile(
    r"(?i)^\s*(?:job\s+|work\s+|office\s+)?location\s*[:\-–]\s*(.*)$"
)


def detect_location_labels(jd: str) -> list[dict]:
    """Find labeled `Location:` fields that name a specific place."""
    lines = [ln.strip() for ln in (jd or "").splitlines()]
    findings: list[dict] = []
    for i, line in enumerate(lines):
        m = _LOCATION_LABEL_RE.match(line)
        if not m:
            continue
        value = m.group(1).strip()
        if not value:  # label alone — the place is on a following line
            for j in range(i + 1, min(i + 3, len(lines))):
                if lines[j]:
                    value = lines[j]
                    break
        value = value.strip(" .,-")
        if value and _place_is_specific(value):
            findings.append({"term": "location", "text": "Location: " + _clip(value)})
    return findings


def detect_locations(jd: str) -> list[dict]:
    """Return [{text}] for location/region/work-authorization requirements.

    Skips broad regions (Europe/EU/APAC…) and lines describing the client's
    location rather than a requirement on the candidate.
    """
    findings: list[dict] = []
    seen: set[str] = set()
    for sent in _sentences(jd):
        m = _LOCATION_PATTERNS.search(sent)
        if not m:
            continue
        trigger = m.group(1).lower()
        # Broad region only (e.g. "eligible to work in Europe") — not actionable.
        if _only_broad_region(sent):
            continue
        # Describes the client's/customer's location, not the candidate's.
        if ("based" in trigger or "located" in trigger) and \
                _CLIENT_RE.search(sent) and not _CANDIDATE_RE.search(sent):
            continue
        key = _clip(sent).lower()
        if key in seen:
            continue
        findings.append({"term": trigger, "text": _clip(sent)})
        seen.add(key)

    # Also pick up labeled "Location: <place>" fields (no requirement phrase).
    for f in detect_location_labels(jd):
        if f["text"].lower() not in seen:
            findings.append(f)
            seen.add(f["text"].lower())
    return findings


# --- work model (travel / hybrid / on-site / remote) -------------------------

# Each rule needs its trigger AND (where the word is ambiguous) a context word in
# the same sentence, so "hybrid cloud" / "remote server" / "travel industry" /
# "on-site support" don't get mistaken for a work-arrangement requirement.
_TRAVEL_RE = re.compile(
    r"(?i)\b(willing\s+to\s+travel|abilit\w*\s+to\s+travel|able\s+to\s+travel|"
    r"must\s+be\s+able\s+to\s+travel|travel\s+(?:required|is\s+required|up\s+to|"
    r"expectation|expected)|(?:occasional|frequent|regular|international|domestic|"
    r"some|extensive)\s+travel|\d{1,3}\s*%\s*travel|travel\s*[:\-]?\s*(?:up\s+to\s+)?"
    r"\d{1,3}\s*%)\b"
)
_HYBRID_RE = re.compile(r"(?i)\bhybrid\b")
_HYBRID_CTX = re.compile(
    r"(?i)\b(work\w*|office|remote|on-?site|onsite|schedule|arrangement|commut\w*|"
    r"week|days?|in\s+person|in-person)\b"
)
_ONSITE_RE = re.compile(
    r"(?i)\b(on-?site|onsite|in-?office|in\s+the\s+office|office-based|in-?person|"
    r"from\s+the\s+office)\b"
)
_ONSITE_CTX = re.compile(
    r"(?i)\b(work\w*|required|presence|based|days?|week|role|position|only|"
    r"mandatory|attend|report|expected)\b"
)
_REMOTE_RE = re.compile(
    r"(?i)\b(fully\s+remote|100\s*%\s*remote|remote-?first|remote-?friendly|"
    r"remote\s+(?:position|role|work\w*|only)|(?:position|role)\s+is\s+remote)\b"
)


def detect_work_model(jd: str) -> list[dict]:
    """Return [{model, text}] for work-arrangement / travel requirements."""
    findings: list[dict] = []
    seen: set[str] = set()
    for sent in _sentences(jd):
        labels = []
        if _TRAVEL_RE.search(sent):
            labels.append("Travel")
        if _HYBRID_RE.search(sent) and _HYBRID_CTX.search(sent):
            labels.append("Hybrid")
        if _ONSITE_RE.search(sent) and _ONSITE_CTX.search(sent):
            labels.append("On-site")
        if _REMOTE_RE.search(sent):
            labels.append("Remote")
        # "hybrid ... days in the office" already implies office time — don't also
        # report On-site for the same sentence.
        if "Hybrid" in labels and "On-site" in labels:
            labels.remove("On-site")
        for lab in labels:
            if lab in seen:
                continue
            findings.append({"model": lab, "text": _clip(sent)})
            seen.add(lab)
    return findings


# --- previously-applied company ---------------------------------------------

def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", (s or "").lower()).split())


# A company name mentioned inside a requirements/skills bullet is almost always
# a TOOL, not the hiring company ("Experience with GitLab CI/CD" — GitLab here
# is a product, not the employer). Restrict matching to lines that plausibly
# NAME the hiring company instead of searching the whole JD body.
_BULLET_LINE_RE = re.compile(r"^\s*[•\-\*•▪◦‣]\s+|^\s*\d+[.)]\s+")
_COMPANY_CONTEXT_RE = re.compile(
    r"(?i)\babout\s+(?:us|the\s+company)\b|\bis\s+(?:looking\s+for|hiring|seeking)\b|"
    r"\bjoin\s+(?:us|our\s+team)\b|\bwe\s+are\b|\bwho\s+we\s+are\b|\bcompany\s+overview\b"
)


def _company_context_lines(jd: str) -> str:
    """The subset of JD text where a hiring-company NAME plausibly appears:
    the header area (first few lines, e.g. a pasted posting's title/logo/name)
    and any line that reads like company self-introduction. Bullet/numbered
    list lines (where a JD lists its tech stack) are always excluded."""
    lines = [ln for ln in (jd or "").splitlines()]
    non_blank = [ln for ln in lines if ln.strip()]
    header = non_blank[:4]
    context = [ln for ln in lines if not _BULLET_LINE_RE.match(ln) and _COMPANY_CONTEXT_RE.search(ln)]
    return "\n".join(header + context)


def detect_prior_companies(jd: str, prior: list[dict]) -> list[dict]:
    """Which previously-applied companies appear in this JD.

    `prior` is a list of dicts with at least {name, date, count} — any extra
    keys (e.g. a `profile` tag, when checking more than one profile at once)
    are passed through unchanged so the caller's context survives. Matching is
    a whole-word, case-insensitive search — zero tokens — but ONLY within the
    parts of the JD that plausibly name the hiring company (see
    _company_context_lines), so a tool/product mentioned in a requirements
    bullet ("GitLab CI/CD", "Redis", "Datadog") never gets mistaken for a
    prior employer. Very short names (< 3 chars) are skipped to avoid noise.
    """
    jd_norm = _norm(_company_context_lines(jd))
    findings: list[dict] = []
    seen: set[str] = set()
    for item in prior:
        name = (item.get("name") or "").strip()
        key = _norm(name)
        if len(key) < 3 or key in seen:
            continue
        if re.search(r"\b" + re.escape(key) + r"\b", jd_norm):
            findings.append({**item, "name": name})
            seen.add(key)
    return findings


def run_precheck(jd: str, prior: list[dict]) -> dict:
    """All zero-token pre-generation checks. Returns a JSON-serializable dict."""
    return {
        "duplicates": detect_prior_companies(jd, prior),
        "languages": detect_languages(jd),
        "locations": detect_locations(jd),
        "work_models": detect_work_model(jd),
    }


# --- apply-by-email instructions --------------------------------------------
# Not part of run_precheck: this isn't a warning to gate generation on, it's
# an instruction to act on AFTER the resume exists — shown post-generation
# (and again whenever the resume is revisited) so it isn't missed.

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+\w")
_EMAIL_APPLY_CONTEXT_RE = re.compile(
    r"(?i)\b(e-?mail|send|submit|forward|apply|attach|cv|r[ée]sum[ée])\b"
)


def detect_email_application(jd: str) -> dict | None:
    """Does the JD ask candidates to apply by sending something to an email
    address (as opposed to an ATS 'Apply' button)? Zero-token: a sentence
    containing an email address AND application-context wording.

    Returns {"email": str, "sentence": str (the exact instruction)} or None.
    """
    for sent in _sentences(jd):
        m = _EMAIL_RE.search(sent)
        if m and _EMAIL_APPLY_CONTEXT_RE.search(sent):
            return {"email": m.group(0), "sentence": _clip(sent, 300)}
    return None
