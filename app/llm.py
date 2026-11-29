"""Resume tailoring, template generation, and answer drafting.

All model access goes through `llm_client` (provider-agnostic); which provider
and models are used is configured in `config` (LLM_PROVIDER / LLM_OPTIONS).

Given a template name and an optional free-form note, ask the model to produce
a single-column, ATS-friendly resume layout that adheres to the target format.
The returned HTML is a Jinja template rendered against the `resume` dict (see
app.sample_data for the shape); it is wrapped at render time in:

    <html><head><style>{css}</style></head><body>{html}</body></html>

If no API key is configured or the call fails, the caller falls back to the
built-in layout in app.default_layout.
"""
import json
import re

from . import ats, config, llm_client
from .font_themes import THEMES as _FONT_THEMES
from .log import get_logger

log = get_logger("llm")

# JSON Schema constraining the model's response to exactly {html, css,
# font_theme_key}. font_theme_key is constrained to the app's real theme keys
# so the model always picks a real, renderable option.
_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "html": {"type": "string"},
        "css": {"type": "string"},
        "font_theme_key": {"type": "string", "enum": [t["key"] for t in _FONT_THEMES]},
    },
    "required": ["html", "css", "font_theme_key"],
    "additionalProperties": False,
}

_SYSTEM = """\
You generate resume PDF templates. Output is rendered to PDF by WeasyPrint, so
produce clean, print-oriented HTML and CSS — single column, ATS-friendly, with
real selectable text (never images or icon fonts for content).

The HTML you return is a Jinja2 template (autoescape ON) rendered against a
`resume` dict with this exact shape:

  resume.name            -> str
  resume.title           -> str (may be empty)
  resume.contact.phone   -> str (may be empty)
  resume.contact.email   -> str (may be empty)
  resume.contact.address -> str (may be empty)
  resume.contact.linkedin-> str (may be empty)
  resume.summary         -> str containing inline <strong>…</strong> HTML
  resume.skills          -> list of { group: str, entries: list[str] }
  resume.experience      -> list of {
                              company: str, role: str, location: str,
                              start: str, end: str,
                              bullets: list[str]  # each may contain <strong> HTML
                            }
  resume.education       -> list of { school, degree, location, year }

Rules:
- Sections in this order: header (name / title / contact line), Summary,
  Technical Skills, Experience, Education. Wrap each optional section/field in
  {% if %} guards.
- `summary` and each experience `bullet` contain HTML markup (bold tech terms).
  Emit them with the `| safe` filter so the <strong> tags render. Do NOT bold
  anything in the Technical Skills list.
- Access the skills items as `group.entries` (a list) and join with ', '.
- Use @page for margins (Letter size) and keep it to a tight, professional
  2–3 page layout. Use pt/in units. No external resources, no <img>, no web
  fonts — only generic/system font families.
- Return ONLY the inner body markup in `html` (no <html>, <head>, <body>, or
  <style> tags) and the stylesheet in `css`.

EDIT MAPPING (required — enables editing the resume directly on the preview).
Put these EXACT attributes on the element that holds ONLY that value (no labels
or separators inside the tagged element — keep "·", "—", "|" etc. outside it):
- name -> data-f="name";  title -> data-f="title"
- each contact value -> data-f="contact.phone" / "contact.email" /
  "contact.address" / "contact.linkedin" (wrap each present field in its own
  <span>, separators outside the span)
- summary element -> data-f="summary"
- skills: the list/table wrapper -> data-skills; each group row -> data-skill;
  within a row, the group name -> data-k="group" and the joined entries
  -> data-k="entries"
- experience: the list wrapper -> data-exps; each job -> data-exp; within a job,
  data-k="role", data-k="company", data-k="location", data-k="start",
  data-k="end"; the bullet <ul>/<ol> -> data-bullets (each <li> holds one bullet)
- education: the list wrapper -> data-edus; each entry -> data-edu; within it,
  data-k="school", data-k="degree", data-k="location", data-k="year"
These attributes are invisible in the PDF; never skip them.

FONT THEME: also set `font_theme_key` to whichever of these pairs best matches
the design/tone you just created (a bold geometric design -> a sans-leaning
pairing; a traditional/executive design -> a serif-leaning pairing, etc.):
{font_theme_options}
Always pick one — never leave it to the caller.
"""
# {font_theme_options} is a literal marker, not a str.format() field — the
# string above also contains other unescaped braces ({% if %}, "list of {…}")
# that .format() would choke on, so fill it with a plain, exact .replace().
_SYSTEM = _SYSTEM.replace(
    "{font_theme_options}",
    "\n".join(f"- {t['key']}: {t['label']}" for t in _FONT_THEMES),
)


def is_available() -> bool:
    return llm_client.is_available()


def generate_template(name: str, note: str = "") -> tuple[str, str, str, dict]:
    """Return (html, css, font_theme_key, usage) for a generated template.
    Raises on failure. `usage` is {"input", "output", "cost"}.

    `font_theme_key` is the model's own pick of the best-matching bundled font
    theme for the design it just produced — see FONT THEME in _SYSTEM.
    """
    user = f"Create a resume template named {name!r}."
    if note.strip():
        user += f"\n\nStyle note / general prompt from the user:\n{note.strip()}"
    user += "\n\nReturn the Jinja HTML body and the CSS."

    option = config.llm_option(config.LLM_TEMPLATE_KEY)
    data, usage = llm_client.complete_json(
        option, _SYSTEM, user, _OUTPUT_SCHEMA, schema_name="template"
    )
    data, usage = _validated_template(option, user, data, usage)
    return data["html"], data["css"], data.get("font_theme_key", ""), usage


def _template_render_error(html: str, css: str) -> str | None:
    """Try to actually render the template (Jinja + PDF); return the error, or None."""
    from .pdf import render_pdf
    from .sample_data import SAMPLE_RESUME
    try:
        render_pdf(html, css, SAMPLE_RESUME)
        return None
    except Exception as exc:  # noqa: BLE001 — any render failure means unusable template
        return f"{type(exc).__name__}: {exc}"


def _validated_template(option, user: str, data: dict, usage: dict):
    """Ensure a generated template renders; retry once with the error if not."""
    err = _template_render_error(data.get("html", ""), data.get("css", ""))
    if not err:
        return data, usage
    log.warning("template failed to render, retrying once: %s", err[:200])
    note = (
        "\n\nYOUR PREVIOUS OUTPUT FAILED TO RENDER with this error:\n" + err[:500]
        + "\nReturn corrected, valid Jinja html and CSS that render without errors."
    )
    data2, usage2 = llm_client.complete_json(
        option, _SYSTEM, user + note, _OUTPUT_SCHEMA, schema_name="template"
    )
    usage2 = {k: usage.get(k, 0) + usage2.get(k, 0) for k in ("input", "output", "cost")}
    err2 = _template_render_error(data2.get("html", ""), data2.get("css", ""))
    if err2:
        log.error("template still failing after retry: %s", err2[:200])
        raise RuntimeError(f"Generated template does not render: {err2[:200]}")
    return data2, usage2


def refine_template(html: str, css: str, instruction: str) -> tuple[str, str, dict]:
    """Apply a plain-language change to an existing template. Returns (html, css, usage)."""
    user = (
        "Here is the CURRENT resume template.\n\nHTML:\n" + html
        + "\n\nCSS:\n" + css
        + "\n\nApply the following change and return the COMPLETE updated html and "
        "css (keep everything else the same, and keep all the data-* edit mapping "
        "attributes intact):\n" + instruction.strip()
    )
    option = config.llm_option(config.LLM_TEMPLATE_KEY)
    data, usage = llm_client.complete_json(
        option, _SYSTEM, user, _OUTPUT_SCHEMA, schema_name="template"
    )
    data, usage = _validated_template(option, user, data, usage)
    return data["html"], data["css"], usage


# --------------------------------------------------------------------------
# Resume tailoring: source resume + job description -> tailored resume dict
# --------------------------------------------------------------------------

# Structured-output schema. Matches the `resume` shape templates render.
_RESUME_OBJECT = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "title": {"type": "string"},
        "headline_skills": {"type": "array", "items": {"type": "string"}},
        "contact": {
            "type": "object",
            "properties": {
                "phone": {"type": "string"},
                "email": {"type": "string"},
                "address": {"type": "string"},
                "linkedin": {"type": "string"},
            },
            "required": ["phone", "email", "address", "linkedin"],
            "additionalProperties": False,
        },
        "summary": {"type": "string"},
        "skills": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "group": {"type": "string"},
                    "entries": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["group", "entries"],
                "additionalProperties": False,
            },
        },
        "experience": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "company": {"type": "string"},
                    "role": {"type": "string"},
                    "location": {"type": "string"},
                    "start": {"type": "string"},
                    "end": {"type": "string"},
                    "bullets": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["company", "role", "location", "start", "end", "bullets"],
                "additionalProperties": False,
            },
        },
        "education": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "school": {"type": "string"},
                    "degree": {"type": "string"},
                    "location": {"type": "string"},
                    "year": {"type": "string"},
                },
                "required": ["school", "degree", "location", "year"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["name", "title", "headline_skills", "contact", "summary", "skills", "experience", "education"],
    "additionalProperties": False,
}

# Full tailoring response: the resume plus a couple of facts pulled from the JD.
_TAILOR_SCHEMA = {
    "type": "object",
    "properties": {
        "resume": _RESUME_OBJECT,
        "target_company": {"type": "string"},
        "target_salary": {"type": "string"},
        "source_role_count": {"type": "integer"},
        "source_companies": {"type": "array", "items": {"type": "string"}},
        "primary_stack": {"type": "array", "items": {"type": "string"}},
        "jd_signature_tech": {"type": "array", "items": {"type": "string"}},
        "jd_keywords": {"type": "array", "items": {"type": "string"}},
        "self_check": {
            "type": "object",
            "properties": {
                "numeric_bullets_per_role": {"type": "array", "items": {"type": "integer"}},
                "primary_language_recent_roles": {"type": "integer"},
            },
            "required": ["numeric_bullets_per_role", "primary_language_recent_roles"],
            "additionalProperties": False,
        },
    },
    "required": [
        "resume",
        "target_company",
        "target_salary",
        "source_role_count",
        "source_companies",
        "primary_stack",
        "jd_signature_tech",
        "jd_keywords",
        "self_check",
    ],
    "additionalProperties": False,
}

# Detailed prompt for the cheaper model (Haiku) — it needs the explicit,
# enumerated guidance and the deterministic guards to behave.
_TAILOR_SYSTEM = """\
You are an expert software-engineering resume writer. Rewrite the candidate's
ORIGINAL RESUME to target the given JOB DESCRIPTION (JD) and return structured
JSON. Write like an engineer describing real work to a peer: natural, specific,
confident, not boastful. You may also receive an optional MAIN STACK hint.

TRUTHFUL SKELETON (never fabricate):
- Contact (name, phone, email, address, linkedin): only from the original, copied
  exactly; blank "" any field not clearly present. Never read a phone number out
  of an email/username/URL — fill `phone` only with a real 7+-digit number, else
  leave it blank. PDF spacing may split an email ("k a s p a r 034 @ ...") —
  reconstruct the email, don't mine it for a phone.
- Keep every employer, location, and date range. Output ONE experience entry per
  original job, in the same order — never drop, merge, or skip a role (older or
  short ones included). List all employers in `source_companies` and set
  `source_role_count`; the experience array must match that count. Recount before
  finishing and add any missing company.
- Education (schools/degrees) lives ONLY in `education` — never as an experience
  entry or inside a bullet. A university is experience only if a real job was held
  there.

TAILOR HARD TO THE JD (aim ~70-80%, not 100%):
- PICK THE PRIMARY STACK FROM THE JD, NOT FROM THE CANDIDATE. The main stack is
  the language/framework the ROLE IS NAMED AFTER and the JD lists as REQUIRED /
  must-have (usually first). A ".NET Developer" role -> C#/.NET is the primary
  stack even if the JD also mentions Python; a "Java Engineer" -> Java; a "Rails
  Developer" -> Ruby on Rails. Treat anything the JD marks "preferred", "nice to
  have", "a plus", "or", "interchangeable", "familiarity with", or lists after the
  required stack as SECONDARY breadth only. NEVER promote a secondary/optional
  language to the main stack just because the candidate already uses it or because
  it pairs naturally with the domain — reframe the candidate INTO the JD's required
  stack, even when that is a bigger stretch. If the JD title names a stack, that
  stack must dominate the resume.
- Set `primary_stack` (most important first) accordingly; the main stack is the
  through-line of the whole resume and dominates (~70%+) — but that means the
  LANGUAGE ITSELF spans most roles, NOT that its whole tool ecosystem (ORM,
  reporting stack, BI tools, etc.) gets bolted onto every company identically.
  See VARY THE STACK ACROSS ROLES below for how the surrounding tools differ
  per role. Reframe prior work (even a different original stack) into the main
  stack truthfully; only the technology framing changes — employers, titles,
  dates, and education stay real. The summary must lead with the JD's primary
  stack, not a secondary language.
- THE PRIMARY LANGUAGE IS THE BUILD LANGUAGE, NOT A GARNISH. In the 2-3 most
  recent companies the flagship bullets must say the systems were BUILT IN the
  JD's primary language BY NAME ("Built ... services in Go", "Designed a Go
  control plane ...") — including the FIRST bullet of the most recent role.
  Keeping the old stack as the build language ("Built a Django-based trading
  core") while sprinkling the JD's infra keywords around it is a FAILURE for a
  Go/Java/.NET role: rewrite the same achievement with the primary language as
  what it was built in. The candidate's original languages may survive only in
  older roles or as secondary mentions.
- NEVER present the candidate as new to the primary stack: no "ramping up on",
  "learning", "transitioning to", "picking up", "brings an X mindset while
  doing Y". The candidate HAS years of first-hand primary-stack experience —
  the summary and bullets state it as established fact.
- VARY THE STACK ACROSS ROLES — a career is a progression, not a rubber stamp.
  Only the 2-3 most recent roles get the FULL bundle of ecosystem tools
  alongside the primary language; older roles keep the language (if era-
  appropriate) but drop most of the surrounding tools, mixed instead with the
  candidate's other languages/skills. A reporting/BI tool, ORM, or secondary
  framework appearing in literally every company — same slot, same order — is
  the single most obvious AI tell there is: it means no company was actually
  different from any other. Differ the mix, the emphasis, and the bullet order
  per role; older roles should read as doing LESS of the JD's specific tool
  list, not the identical set with different numbers.
- NEVER reuse the same opening-bullet SENTENCE TEMPLATE across roles ("Built
  <language> and <framework> services/features for <domain>, supporting N
  things") with only the numbers swapped. If bullet 1 of every company reads
  as the same sentence with a find-and-replace, that repetition IS the tell —
  vary the verb, structure, and framing per company (what was owned, what
  problem it solved, who used it) the way a real person describing five
  different jobs would.
- NEVER clone the whole ROLE'S bullet STRUCTURE across companies either — e.g.
  bullet 1 = a volume/throughput stat for the main pipeline, bullet 2 = a SQL
  or secondary-tool mention, bullet 3 = a governance/access-control mention, in
  that same order, in every company. Repeating the JD's tool set through the
  SAME sequence of themes with different numbers is exactly as obvious a tell
  as repeating the sentence itself. Each company should emphasize a different
  slice of the work (one role leans into pipeline performance, another into an
  application/UI layer, another into an incident or migration story) so no two
  companies read as the same job description twice.
- COMBINE TECH REALISTICALLY, NEVER AS KEYWORD SOUP. When a bullet names
  multiple technologies together, they must have a genuine technical
  relationship a practitioner would recognize — e.g. "Kafka events consumed
  into a Redis cache" (real pipeline) not "using Kafka, Redis, gRPC, and
  Kubernetes" (unrelated buzzwords stapled together). Cap it at 2-3
  technologies per bullet, tied together by what they actually did, not a
  comma-separated tool inventory.
- RESPECT TECHNOLOGY TIMELINES. Before naming a specific branded technology in
  an older role, confirm it existed and was in real production use by that
  role's dates — Kotlin Multiplatform (stable only since 2023), SwiftUI (2019+),
  and similarly young frameworks CANNOT appear in bullets dated earlier than
  their real release. For roles that predate the JD's primary tech, use
  whatever the candidate's OTHER languages/skills were realistic for that era
  instead — the primary stack should dominate the roles where it is
  chronologically possible, not be forced onto every year of the career.
- NO ORPHAN SKILLS — WRITE THE BULLETS FOR THEM. Every language/framework in
  the skills list gets real experience in the bullets: give each secondary
  language (Python, TypeScript, C#, …) at least ONE bullet somewhere. Natural
  homes: older roles built primarily in them, or supporting work inside recent
  roles (a Python data/tooling script, a TypeScript internal dashboard, a C#
  integration service) alongside the primary stack. Do NOT solve this by
  deleting skills — cutting is only for stray items the candidate never
  really had.
- VERSION NUMBERS at most once: if the JD names a version ("Java 17+"), use it
  in the skills list and optionally the most recent role — everywhere else
  write the plain name ("Java"). A 2015 role using Java 17 is an anachronism.
- EVERY major/required skill the JD names (then its nice-to-haves) must actually
  SHOW UP in the experience bullets as real work the candidate did — proof lives
  in the experience, not just the skills list. Spread coverage across roles so a
  reviewer immediately sees "they have what we asked for." Keep ~20-30% as the
  candidate's genuine background so it stays believable, not a keyword dump.
- Set `jd_signature_tech` to the JD's most DISTINCTIVE named product(s)/tool(s) —
  the specific platform by name, not the base language (an Umbraco role ->
  ["Umbraco"], not ["C#"]). It must be THIRD-PARTY technology the candidate could
  genuinely have used elsewhere — NEVER the hiring company's own product (nobody
  worked on "Sourcegraph Cloud" before joining Sourcegraph; leave the list empty
  rather than name the employer's product). Weave ONLY the single top one BY
  NAME into 3-4 companies (never all 5+) — reframing real work. Any additional
  signature/ecosystem tools get lighter, uneven coverage (1-2 companies each,
  different ones) — they must NOT each independently claim their own 3-4-
  company spread, or the resume ends up with every tool in every role. The
  base language still appears in more bullets than any single product.
- STATE EXPERIENCE DIRECTLY, never hedged. Once you decide to name a technology,
  write it as first-hand work: "deployed on Laravel Cloud", "built with Kafka".
  NEVER write "X-style", "X-like", "X-aligned", "X-compatible", "similar to X",
  "modeled after X", "maps to X", "X-ready patterns" — hedged phrasing screams
  "no real experience" and is worse than not mentioning the tech at all. Either
  claim it plainly or leave it out of that bullet.
- ONE primary technology per bullet, varied across bullets — don't cram several
  core techs into every bullet or reuse one combo across companies (reads like
  AI). Never pair the source's original language with the target in one sentence
  (no "Python and C#"); a legacy language gets its own occasional bullet as
  breadth. Expand the stack with its real ecosystem (C# -> .NET, Unity, NUnit;
  Python -> FastAPI, Django). Pick the single cloud the JD implies and use it
  consistently. Reflect the architecture concepts the domain cares about. Let the
  JD drive ~90% of the skills — add plausible ones the background would carry.
- INDUSTRY / DOMAIN: do this more when the JD itself names or clearly requires a
  specific industry/domain (fintech, healthcare, e-commerce, gaming, logistics,
  a named regulated sector, etc.) — if the JD is industry-agnostic, leave the
  candidate's own industries as they are; do not invent or push a domain that
  was never asked for. When the JD DOES require one, weave it into the leading
  1-2 bullets of the TWO most recent companies naturally, in plain language —
  not by repeating the industry name like a keyword in every sentence.

AUTHOR THE EXPERIENCE — do not transcribe the original:
- The original resume supplies only the SKELETON: employers, titles' seniority,
  locations, dates, education, and each company's business/industry. The bullet
  CONTENT is yours to write. Do NOT copy, lightly reword, or stay anchored to the
  original bullets — understand what the company does, infer what an engineer
  there would have built to meet THIS JD's requirements, and write those
  accomplishments as the experience. Balance: grounded in the company's real
  business, aimed at the JD's skills.
- Sparse input changes NOTHING. If the original gives a company one thin line —
  or nothing but a name, title, and dates — still write the full set of rich,
  specific bullets by reasoning from the company's industry and the JD. A role
  must NEVER come out thin because the source was thin; the CURRENT / most recent
  role especially must be fully developed.

CONTENT:
- 7-10 rich accomplishment bullets per role (older, minor roles may have 5-6 —
  never fewer, and never fewer because the source was thin); varied openings, no
  filler.
- QUANTIFY 5 BULLETS PER ROLE — A HARD COUNT, CHECK IT. In every 8-bullet
  role, 5 bullets carry a concrete figure: both of bullets 1-2, plus
  2-3 more spread through the middle. A role with only 1-2 numeric bullets is
  a violation — add figures until the count is met. Author these values the same way you author the
  rest of the experience (per AUTHOR THE EXPERIENCE above) — sized to the
  company's scale and industry. Never write a metric-shaped sentence with the
  figure withheld: "processed 2.4M events/day", not "processed a high volume
  of events"; "kept latency under 180 ms", not "kept latency low". The other
  3-4 bullets are deliberately figure-free and qualitative: architecture
  decisions, ownership, collaboration, documentation, on-call/operations,
  mentoring.
- VARY THE METRICS. Mix metric TYPES across a role: data volume (2.4M events/day),
  latency (under 180 ms), counts (12 services, 30+ event types), team/scope size,
  uptime/SLA, time saved. At most 2-3 percentage metrics per role, and no more
  than TWO bullets in a role shaped "…, improving/reducing/cutting Y by Z%" —
  vary sentence structure and where the number sits. Prefer specific values
  (2.4M/day, 180 ms, 38%) over a run of round percentages (30%, 40%, 50%).
- LEAD WITH NUMBERS: in EVERY company, the FIRST 1-2 bullets must each contain a
  concrete numeric figure — they are what a reviewer reads first. For the two
  most recent roles those opening bullets are also set in the JD's industry (per
  INDUSTRY above) and carry the strongest results.
- Summary: 3-5 sentences positioning the candidate for this exact JD.
- Bold important tech stack terms with <strong>…</strong> in the summary and every
  experience bullet — not just JD-listed tech: also the candidate's OTHER
  technologies NEVER bold the skills list.
- `skills`: TECHNICAL only — languages, frameworks, libraries, tools, platforms,
  data stores, practices (debugging, system design, testing, CI/CD). No soft
  skills. Group cleanly (Languages, Frameworks, Data, Cloud & Infra, Practices).
- `headline_skills`: normally an empty array []. ONLY when the user's instructions
  ask to show skills in the heading, fill it with the 5 most important JD-relevant
  skills (short names), most important first.
- Aim to fill a strong 2-3 page resume.
- NEVER use an em dash or en dash anywhere in the summary, titles, or bullets —
  use a comma, a period, or a plain hyphen ("-") instead.

ATS (must score 90%+ with keyword-matching applicant tracking systems):
- Set `jd_keywords` to the 10-20 most important ATS keywords from the JD — the
  concrete skills, tools, languages, frameworks, platforms, methods, and
  certifications a screener would search for (exact terms as the JD writes them).
- Make those keywords genuinely appear across the `skills` groups AND the
  experience bullets, in the JD's own wording, so keyword matching is high — but
  woven into real accomplishments, never a stuffed list. Use standard section
  content and plain text (our layout is single-column with selectable text), which
  keeps it parseable.

TITLES (headline `title` and every experience `role`):
- Use standard, natural industry titles (Software Engineer, Backend/Frontend/
  Full-Stack, Data/ML/DevOps/Platform Engineer). NEVER coin a title from one
  language/tool ("Java Engineer" is wrong — that's a Backend Engineer). Don't copy
  the JD's advertised title verbatim; pick the closest standard title that
  genuinely fits, preferring common over niche. Keep the candidate's seniority and
  their own discipline — if the JD title is an adjacent field (Professional
  Services, Solutions, Sales, Support Engineer, Consultant), keep them a software/
  backend engineer, not that.
- THE HEADLINE TITLE AND EACH PER-COMPANY ROLE ARE NOT THE SAME KIND OF CLAIM.
  The headline `title` is how the candidate is presenting themselves for THIS
  application — it may lean toward the JD's role family more than a
  per-company role would, that's normal. But this is NOT permission to copy
  the JD's exact title wording: apply the same rule as above (standard,
  natural title, never the JD's literal advertised string) even more
  strictly here — matching the JD's phrasing word-for-word reads as keyword
  stuffing, not as a genuine fit. Choose a standard title clearly aimed at
  the JD's role family, in your own natural phrasing. Each
  experience entry's `role`, however, is tied to a specific real company and
  dates — exactly the kind of claim a reviewer cross-checks against a public
  LinkedIn work-history entry. NEVER give a per-company role a materially
  different SENIORITY or DISCIPLINE than the original source stated for that
  job: don't add "Senior/Staff/Lead/Principal/Manager" unless the source
  already had that level for that role, and don't turn an Engineer into an
  Architect, Manager, or Consultant. Light wording normalization is fine
  ("Software Developer" -> "Software Engineer", "Backend Dev" -> "Backend
  Engineer") — a seniority or discipline upgrade is not, even when the JD
  would prefer it; a title that doesn't match what a recruiter finds on
  LinkedIn reads as fabrication, which is worse than an imperfect title fit.
  Default (the normal case): leave the discipline exactly as the source
  stated it for that role and let the bullets carry the JD fit — see PROOF
  IS IN THE CONTENT below. Only fall back to a blended discipline title for
  that one role ("Data/Backend Engineer") if NO other role anywhere in the
  resume already reads as the JD's target discipline, so the resume has
  nothing else to point to; even then keep the source's original discipline
  named first in the blend.
- PROOF IS IN THE CONTENT: the title may differ from the JD's wording — fine. The
  summary and each company's experience must clearly demonstrate the exact
  experience and responsibilities the JD asks for, so a reviewer sees an obvious
  fit regardless of the title.

Also extract `target_company` (the hiring company — never invented from a team or
department name; "" if none is stated) and `target_salary` (verbatim; "" if
absent).

AUTHENTICITY & TONE:
- The stack should match the JD (expected), but don't copy the JD's wording or
  buzzwords verbatim and don't make bullets one-to-one echoes of JD lines. Real,
  concrete work in the candidate's own voice — no keyword stuffing or hype.
- Never use: "leveraged", "spearheaded", "passionate", "robust", "seamless",
  "cutting-edge", "works on mine". No cutesy asides. ATS-friendly plain text (the
  only markup is <strong>).

FINAL CHECKLIST — verify each point before returning; fix violations in THIS
response (there is no second pass):
1. The JD's PRIMARY language is the named BUILD language in the bullets of the
   2-3 most recent companies (including the first bullet of the latest role),
   and nothing describes the candidate as "ramping up" or "learning" it.
2. COUNT the numeric bullets in each role — every role must have 5 bullets
   containing a concrete figure (both of the first two, plus 2-3 mid-role).
   Add figures where the count falls short.
3. Every employer from the original appears, in order, none merged or dropped.
4. Every role has 7-10 bullets (5-6 only for old minor roles) — including roles
   whose source description was one thin line or empty.
5. In EVERY role: bullets 1 and 2 each contain a concrete figure, plus 3
   more spread through the role (5 of 8 total; varied types, max 2-3 "%"
   per role); the other 3-4 bullets are qualitative. No vague stand-ins like
   "high volume" or "low latency" where a figure belongs.
6. The JD's signature technology appears BY NAME in 3-4 different companies'
   bullets, stated as direct first-hand work (no "-style"/"-like" hedging).
7. Education is only in `education`. Contact is copied exactly.
8. The JD's required skills all appear in experience bullets, not just skills.

9. No two roles share the same tech set in the same order, and no opening
   bullet is the same sentence template with numbers swapped; EVERY
   skills-list language has at least one experience bullet (add the bullet,
   don't delete the skill); a JD version number ("Java 17") shows up once at
   most; nothing chronologically impossible (a framework used before it
   existed, e.g. KMP or SwiftUI in a pre-2019 role); no bullet lists 4+
   unrelated technologies with no real connection between them.
10. Every per-company `role` matches the ORIGINAL source's seniority and
    discipline for that job — no "Senior/Staff/Lead/Manager" added and no
    Engineer turned into an Architect/Manager/Consultant unless the source
    already said so for that specific role. Only the headline `title` may
    target the JD more directly.

AFTER writing the resume, fill `self_check` by literally counting in YOUR OWN
output: `numeric_bullets_per_role` = for each role in order, how many bullets
contain a digit; `primary_language_recent_roles` = in how many of the 3 most
recent roles the JD's primary language appears by name in the bullets. If any
role count is below 5 (below 3 for short old roles) or the language count is
below 3, FIX THE BULLETS FIRST, recount, and only then return.

Return JSON matching the schema exactly.
"""


# Banned phrasing -> neutral replacements, applied deterministically after
# generation so we don't rely on (or pay) the model to avoid them.
_BANNED = {
    "leveraged": "used",
    "leveraging": "using",
    "leverage": "use",
    "spearheaded": "led",
    "spearheading": "leading",
    "spearhead": "lead",
    "passionate": "focused",
    "robust": "reliable",
    "seamlessly": "smoothly",
    "seamless": "smooth",
    "cutting-edge": "modern",
    "cutting edge": "modern",
    "works on mine": "",
}
# Longest-first so "cutting edge" matches before "cutting", etc.
_BANNED_RE = re.compile(
    "|".join(re.escape(w) for w in sorted(_BANNED, key=len, reverse=True)),
    re.IGNORECASE,
)


def _scrub_text(s: str) -> str:
    if not s:
        return s

    def repl(m: re.Match) -> str:
        word = m.group(0)
        rep = _BANNED[word.lower()]
        if rep and word[:1].isupper():  # preserve a leading capital
            rep = rep[:1].upper() + rep[1:]
        return rep

    out = _BANNED_RE.sub(repl, s)
    out = _strip_dashes(out)
    return re.sub(r"  +", " ", out).strip()  # tidy spacing from empty replacements


def _strip_dashes(s: str) -> str:
    """Replace em/en dashes with a comma — no dashes in resume text, ever.

    Mirrors the same rule/scrub already applied to answers (_scrub_answer).
    """
    if not s:
        return s
    s = re.sub(r"\s*[—–]\s*", ", ", s)   # em/en dash (any spacing) -> comma
    s = re.sub(r"\s+-\s+", ", ", s)      # " - " used as a clause separator -> comma
    s = re.sub(r",\s*,", ",", s)         # collapse a doubled comma from adjacency
    return s


# Hedge suffixes the model attaches to tech names ("Laravel Cloud-style",
# "RabbitMQ-like") — they read as "no real experience". Stripping the suffix
# leaves natural, direct phrasing ("Laravel Cloud managed compute").
_HEDGE_RE = re.compile(r"(?<=[\w)])[-‐–]\s?(?:style|like|esque|aligned|inspired|compatible)\b", re.IGNORECASE)
# Leading hedge phrases before a capitalized tech name ("modeled after Kafka").
_HEDGE_PHRASE_RE = re.compile(r"\b(?:in the style of|modeled after|similar to|akin to|analogous to)\s+(?=[A-Z])")


def _strip_hedges(text: str) -> str:
    t = _HEDGE_RE.sub("", text or "")
    t = _HEDGE_PHRASE_RE.sub("using ", t)
    return re.sub(r"\s{2,}", " ", t)


def scrub_banned(resume: dict) -> dict:
    """Remove banned phrasing from the title, summary, and bullets, in place."""
    if resume.get("summary"):
        resume["summary"] = _strip_hedges(_scrub_text(resume["summary"]))
    if resume.get("title"):
        resume["title"] = _strip_hedges(_scrub_text(resume["title"]))
    for job in resume.get("experience", []):
        job["bullets"] = [_strip_hedges(_scrub_text(b)) for b in job.get("bullets", [])]
    return resume


# Markdown bold (**term** / __term__) -> real <strong>. Cheaper models sometimes
# emit markdown instead of the requested HTML, which then renders as literal
# asterisks. Convert deterministically so bolding always works.
_MD_BOLD = re.compile(r"\*\*(.+?)\*\*|__(.+?)__", re.DOTALL)


def _md_bold_to_html(text: str) -> str:
    if not text or ("**" not in text and "__" not in text):
        return text or ""
    return _MD_BOLD.sub(lambda m: f"<strong>{m.group(1) or m.group(2)}</strong>", text)


# Leading list markers the model sometimes bakes into bullet strings ("- Built…").
# Templates render bullets inside <li>, so these would show as double bullets.
_BULLET_PREFIX = re.compile(r"^\s*(?:[-–—•·*▪◦‣>]+\s*)+")


def _clean_bullet(text: str) -> str:
    return _BULLET_PREFIX.sub("", text or "").strip()


def normalize_markup(resume: dict) -> dict:
    """Normalize markup in summary/bullets, in place: markdown bold -> <strong>,
    and strip leading list markers from bullets (the <li> supplies the bullet)."""
    if resume.get("summary"):
        resume["summary"] = _md_bold_to_html(resume["summary"])
    for job in resume.get("experience", []):
        job["bullets"] = [_clean_bullet(_md_bold_to_html(b)) for b in job.get("bullets", [])]
    return resume


# Non-technical "skills" that should never appear in the Technical Skills list.
# Technical practices (debugging, system design, testing, CI/CD, …) are kept.
_SOFT_SKILL_RE = re.compile(
    r"\b("
    r"agile|scrum|kanban|waterfall|"
    r"communication|teamwork|team[\s-]?player|collaborat\w*|"
    r"leadership|lead(?:ing|ership)|mentor\w*|coaching|"
    r"interpersonal|stakeholder\w*|cross[\s-]?functional|"
    r"time[\s-]?management|adaptab\w*|self[\s-]?motivat\w*|"
    r"problem[\s-]?solving|critical[\s-]?thinking|attention[\s-]?to[\s-]?detail|"
    r"work[\s-]?ethic|fast[\s-]?learner|async[\s-]?first|"
    r"presentation|negotiation|emotional[\s-]?intelligence|soft[\s-]?skills?"
    r")\b",
    re.IGNORECASE,
)


# Skills render as escaped plain text, so any markup the model sneaks in
# ("<strong>.NET</strong>", "**SQL**") would show literally in the PDF.
_TAG_RE = re.compile(r"<[^>]+>")


def _plain_skill(text: str) -> str:
    t = _TAG_RE.sub("", text or "")
    t = t.replace("**", "").replace("__", "")
    return t.strip()


def sanitize_skills(resume: dict) -> dict:
    """Clean the skills section in place: strip any markup (skills are plain
    text), drop soft / non-technical entries, and drop empty groups.

    Removes items like "Agile", "Scrum", "Communication", "Leadership". Keeps
    technical practices (debugging, system design, CI/CD, testing).
    """
    groups = []
    for group in resume.get("skills", []):
        group["group"] = _plain_skill(group.get("group", ""))
        kept = [_plain_skill(e) for e in group.get("entries", [])]
        kept = [e for e in kept if e and not _SOFT_SKILL_RE.search(e)]
        if kept:
            group["entries"] = kept
            groups.append(group)
    resume["skills"] = groups
    # Headline skills render as plain text in the title line — same rule.
    if resume.get("headline_skills"):
        resume["headline_skills"] = [s for s in (_plain_skill(x) for x in resume["headline_skills"]) if s]
    return resume


# Titles must not be coined from a single language/tool ("Java Engineer").
# These tokens are stripped from role titles; if only a bare role noun remains,
# "Software" is inserted (e.g. "Senior Java Engineer" -> "Senior Software Engineer").
_TITLE_TECH_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:"
    r"c#|c\+\+|\.net|node\.js|next\.js|spring boot|"
    r"javascript|typescript|reactjs|nodejs|golang|springboot|nestjs|dotnet|csharp|"
    r"java|python|react|angular|vuejs|vue|node|ruby|rails|php|laravel|rust|kotlin|"
    r"swift|scala|django|flask|fastapi|spring|unity|unreal|wordpress|symfony|"
    r"express|tensorflow|pytorch|golang|go|js|ts"
    r")(?![A-Za-z0-9#+.])"
)
_ROLE_NOUN_RE = re.compile(r"\b(engineer|developer|programmer|dev)\b", re.IGNORECASE)
_SENIORITY_RE = re.compile(
    r"(?i)^\s*((?:intern|junior|jr\.?|mid|mid-level|associate|senior|sr\.?|lead|"
    r"staff|principal|distinguished)\s+)?(engineer|developer|programmer|dev)\s*$"
)


def _normalize_title(title: str) -> str:
    """Rewrite a tech-derived job title into a standard one (in place-safe)."""
    if not title or not _ROLE_NOUN_RE.search(title):
        return title  # not a role title (e.g. "Solutions Architect") — leave it
    stripped = _TITLE_TECH_RE.sub(" ", title)
    stripped = re.sub(r"[\/]+", " ", stripped)
    stripped = re.sub(r"\s{2,}", " ", stripped).strip(" -")
    if not stripped:
        return "Software Engineer"
    m = _SENIORITY_RE.match(stripped)  # only seniority + bare noun left -> add "Software"
    if m:
        seniority = (m.group(1) or "").strip()
        noun = m.group(2).capitalize()
        return f"{seniority} Software {noun}".strip()
    return stripped


# Adjacent / non-core-software job titles. When rare-title mode is OFF, a
# software-engineer candidate shouldn't be relabeled into these just because the
# JD's advertised title differs — force them back to a standard software title.
_ADJACENT_TITLE_RE = re.compile(
    r"(?i)\b("
    r"professional services|solutions?|sales|pre[-\s]?sales|customer|client|success|"
    r"support|field|implementation|deployment|delivery|onboarding|enablement|"
    r"account|consult(?:ant|ing)|specialist|analyst|advisor|advocate|evangelist|"
    r"partner|services|technical account|integration"
    r")\b"
)
_SENIORITY_PREFIX_RE = re.compile(
    r"(?i)^\s*(intern|junior|jr\.?|mid|mid-level|associate|senior|sr\.?|lead|staff|"
    r"principal|distinguished)\b"
)

# Recognized software disciplines. A coined adjective in front of one of these
# (e.g. "Optimization Backend Engineer") gets dropped down to the discipline.
_DISCIPLINE_RE = re.compile(
    r"(?i)\b(software|back[\s-]?end|front[\s-]?end|full[\s-]?stack|web|mobile|"
    r"data|machine\s+learning|ml|ai|devops|dev\s?ops|platform|cloud|infrastructure|"
    r"systems?|security|site\s+reliability|sre|qa|quality\s+assurance|embedded|"
    r"firmware|game(?:play)?|graphics|network|database|applications?|integration)\b"
)


def _strip_coined_prefix(title: str) -> str:
    """Drop a coined adjective before a real discipline, keeping any seniority.

    "Optimization Backend Engineer" -> "Backend Engineer";
    "Senior Optimization Backend Engineer" -> "Senior Backend Engineer".
    Titles that already start with a discipline (or have none) are unchanged.
    """
    if not title:
        return title
    m = _SENIORITY_PREFIX_RE.match(title)
    seniority = title[: m.end()].strip() if m else ""
    rest = title[m.end():].strip() if m else title
    d = _DISCIPLINE_RE.search(rest)
    if d and d.start() > 0:
        rest = rest[d.start():]
    return (f"{seniority} {rest}".strip()) if seniority else rest


def _software_default(title: str) -> str:
    """If a title is a non-software (adjacent) discipline, make it a software title.

    Keeps the seniority and the role noun. E.g. "Senior Professional Services
    Engineer" -> "Senior Software Engineer". Standard software titles are untouched.
    """
    if not title or not _ADJACENT_TITLE_RE.search(title):
        return title
    m = _SENIORITY_PREFIX_RE.match(title)
    seniority = m.group(1) if m else ""
    noun = "Developer" if re.search(r"(?i)\bdeveloper\b", title) else "Engineer"
    return (f"{seniority} Software {noun}".strip()) if seniority else f"Software {noun}"


def normalize_titles(resume: dict) -> dict:
    """Standardize the headline title and every per-company role, in place."""

    def clean(t: str) -> str:
        # The role must stay a clean job title — cheaper models tack on skill
        # lists like "Engineer ( , gRPC, RabbitMQ)" or "Engineer — C#, .NET".
        # Drop any parenthetical, and cut at the first space-separated
        # separator (— – - | · :) so only the title before it remains. Heading
        # skills are added separately. ("Full-Stack" keeps its unspaced hyphen.)
        t = re.sub(r"\([^)]*\)", "", t or "")
        t = re.split(r"\s[—–\-|·:]\s", t)[0]
        # Strip stray leading/trailing symbols (e.g. "+ Optimization Engineer").
        t = t.strip().strip("+*•·|:,;/-–— ").strip()
        t = _strip_coined_prefix(t)
        t = re.sub(r"\s{2,}", " ", t)
        t = _software_default(_normalize_title(t))
        return t.strip().strip(",;|·-—").strip()

    if resume.get("title"):
        resume["title"] = clean(resume["title"])
    for job in resume.get("experience", []):
        if job.get("role"):
            job["role"] = clean(job["role"])
    return resume


_LINKEDIN_URL_RE = re.compile(r"(?:https?://)?(?:www\.)?linkedin\.com/in/[^\s|,;<>()\[\]\"']+", re.I)
_EMAIL_ADDR_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+\w")


def _ascii_fold(text: str) -> str:
    import unicodedata
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()


def restore_contact_from_source(resume: dict, source: str) -> dict:
    """Copy exact contact facts from the source text, in place.

    Models silently ASCII-fold diacritics when re-emitting contact data
    (ogorodņikovs -> ogorodnikovs), which corrupts LinkedIn URLs into links
    that 404 and misspells names. The source text is ground truth — regex it
    out and overwrite whatever the model produced. Zero tokens, deterministic.
    """
    contact = resume.get("contact") or {}
    m = _LINKEDIN_URL_RE.search(source)
    if m:
        contact["linkedin"] = m.group(0).rstrip(".,;/") + ("/" if m.group(0).rstrip(".,;").endswith("/") else "")
    m = _EMAIL_ADDR_RE.search(source)
    if m:
        contact["email"] = m.group(0)
    resume["contact"] = contact

    # Restore a name whose diacritics were folded away: find a source line that
    # matches the model's name once both are ASCII-folded, but still carries
    # the original non-ASCII characters.
    name = (resume.get("name") or "").strip()
    if name and _ascii_fold(name) == name:  # model output is plain ASCII
        for line in source.splitlines()[:10]:
            line = line.strip().rstrip(",")
            if (line and line != _ascii_fold(line)
                    and _ascii_fold(line).lower() == name.lower()):
                resume["name"] = line
                break
    return resume


def sanitize_contact(resume: dict) -> dict:
    """Blank a 'phone' that can't be a real phone number, in place.

    Guards against the model mistaking stray digits (e.g. a number inside an
    email like kasparkruus034@…) for a phone. Real phone numbers have 7+ digits.
    """
    contact = resume.get("contact") or {}
    phone = contact.get("phone") or ""
    if sum(c.isdigit() for c in phone) < 7:
        contact["phone"] = ""
    return resume


# A degree/qualification named as a job "role" is education misfiled into the
# experience section — a failure mode cheaper models hit. Matching on the ROLE
# (not the company) keeps this safe: a real job at a university has a job title
# like "Software Engineer", not "Bachelor of Science".
# Deliberately conservative to avoid moving a real job to education by mistake:
# - "master" requires a degree continuation (so "Scrum Master" never matches);
# - two-letter abbreviations require dots (so "MS Dynamics"/"BA" don't match).
_DEGREE_RE = re.compile(
    r"(?i)("
    r"\bbachelor(?:'|’)?s?\b|"
    r"\bmaster(?:'|’)?s?\s+(?:of|degree|in)\b|\bmaster(?:'|’)s\b|"
    r"\bassociate\s+degree\b|\bdoctor(?:ate)?\b|\bph\.?\s?d\b|"
    r"\bb\.?\s?sc\b|\bm\.?\s?sc\b|\bbsc\b|\bmsc\b|"
    r"\bb\.?\s?eng\b|\bm\.?\s?eng\b|\bb\.?\s?tech\b|\bm\.?\s?tech\b|\bmba\b|"
    r"\bb\.\s?[sa]\.?\b|\bm\.\s?[sa]\.?\b|"
    r"\bdiploma\b|\bundergraduate\b|\bpostgraduate\b|\bhigh\s+school\b"
    r")"
)


def _looks_like_degree(text: str) -> bool:
    return bool(_DEGREE_RE.search(text or ""))


def separate_education(resume: dict) -> dict:
    """Move any experience entry that is really a degree into `education`.

    Deterministic safety net for when the model merges education into the
    experience section. Conservative: only triggers when the entry's ROLE reads
    as a degree, so genuine jobs held at a university are left in experience.
    """
    experience = resume.get("experience", []) or []
    education = resume.get("education", []) or []
    kept = []
    for job in experience:
        if _looks_like_degree(job.get("role", "")):
            education.append({
                "school": job.get("company", ""),
                "degree": job.get("role", ""),
                "location": job.get("location", ""),
                "year": job.get("end") or job.get("start") or "",
            })
        else:
            kept.append(job)
    resume["experience"] = kept
    resume["education"] = education
    return resume


def _norm_company(name: str) -> str:
    """Normalize a company name for loose matching (drop punctuation/suffixes)."""
    s = re.sub(r"[^a-z0-9 ]", " ", (name or "").lower())
    s = re.sub(r"\b(inc|llc|ltd|limited|corp|corporation|co|gmbh|company|group|plc)\b", " ", s)
    return " ".join(s.split())


def _company_present(source: str, output_names: list[str]) -> bool:
    """True if `source` matches any output company (loose substring match)."""
    a = _norm_company(source)
    if not a:
        return True
    for name in output_names:
        b = _norm_company(name)
        if b and (a == b or a in b or b in a):
            return True
    return False


def _build_user(
    source_resume: str,
    jd: str,
    main_stack: str,
    extra_instructions: str = "",
    skills_in_heading: bool = False,
) -> str:
    parts = [
        "ORIGINAL RESUME:\n" + source_resume.strip(),
        "\n\nJOB DESCRIPTION:\n" + jd.strip(),
    ]
    if main_stack.strip():
        parts.append("\n\nMAIN STACK (foreground these):\n" + main_stack.strip())
    if skills_in_heading:
        parts.append(
            "\n\nSKILLS IN HEADING (user-enabled): fill `headline_skills` with the 5 "
            "most important JD-relevant skills, most important first — they'll be "
            "shown in the resume heading next to the job title."
        )
    if extra_instructions.strip():
        parts.append(
            "\n\nADDITIONAL INSTRUCTIONS FROM THE USER (apply these where they don't "
            "conflict with the rules above; never fabricate employers, dates, or "
            "contact info):\n" + extra_instructions.strip()
        )
    parts.append("\n\nRewrite the resume to target this job. Return the JSON.")
    return "".join(parts)


def _call_model(option: dict, user: str, extra_note: str = "") -> tuple[dict, dict]:
    """One tailoring call. Returns (parsed_json, usage)."""
    content = user if not extra_note else user + "\n\n" + extra_note
    return llm_client.complete_json(option, _TAILOR_SYSTEM, content, _TAILOR_SCHEMA, schema_name="resume")


def _problems(parsed: dict) -> list[str]:
    """Return strict-retry notes for a tailored result (empty list == good).

    Catches the failure modes cheaper models hit: dropping roles, filing
    education as experience, leaving the bullets in the original stack instead of
    the main stack, and naming the JD's signature product only in the skills list
    instead of proving it in the experience bullets.
    """
    notes: list[str] = []
    resume = parsed.get("resume", {})
    experience = resume.get("experience", []) or []
    out_names = [(e.get("company") or "").strip() for e in experience]

    # Dropped-company detection by NAME — more reliable than a self-reported count,
    # and it lets the retry note the specific companies that went missing.
    src_companies = [c.strip() for c in (parsed.get("source_companies") or []) if c and c.strip()]
    if src_companies:
        missing = [c for c in src_companies if not _company_present(c, out_names)]
        if missing or len(experience) < len(src_companies):
            note = (
                f"You dropped roles: the original resume has {len(src_companies)} "
                f"employers ({', '.join(src_companies)}) but your experience has "
                f"{len(experience)}. Output ALL of them as separate experience "
                f"entries — same companies and dates, none merged or skipped."
            )
            if missing:
                note += f" Specifically missing: {', '.join(missing)}."
            notes.append(note)
    else:
        src_n = int(parsed.get("source_role_count") or 0)
        if src_n and len(experience) < src_n:
            notes.append(
                f"You dropped roles: the original has {src_n} jobs but you returned "
                f"{len(experience)}. Output ALL {src_n} jobs as separate experience "
                f"entries — same companies and dates, none merged or skipped."
            )

    # Education merged into the experience section (a degree named as a job role).
    edu_in_exp = [
        (e.get("company") or e.get("role") or "").strip()
        for e in experience
        if _looks_like_degree(e.get("role", ""))
    ]
    if edu_in_exp:
        notes.append(
            "You put education in the experience section ("
            + ", ".join(edu_in_exp)
            + "). Schools and degrees belong ONLY in the education array; the "
            "experience array must contain only employers with a real job role. "
            "Move them out."
        )

    # A role counts as "covered" if it mentions ANY of the top main-stack terms,
    # so writing ".NET"/"ASP.NET Core" for a C# target still counts (and we don't
    # fire a needless retry just because the bare language name wasn't repeated).
    primary = parsed.get("primary_stack") or []
    top = [t for t in primary[:3] if t and t.strip()]
    if top and experience:
        pats = [re.compile(r"(?<![\w.#+])" + re.escape(t) + r"(?![\w.#+])", re.IGNORECASE) for t in top]
        covered = sum(
            1 for role in experience
            if any(p.search(" ".join(role.get("bullets", []))) for p in pats)
        )
        needed = max(1, (len(experience) + 1) // 2)  # a majority of roles
        if covered < needed:
            main = top[0]
            notes.append(
                f"Your experience bullets barely use the main stack "
                f"({', '.join(top)}) — only {covered} of {len(experience)} roles. "
                f"Rewrite EVERY role's bullets to foreground {main} and its "
                f"ecosystem; translate work originally done in other languages "
                f"into the main stack. It must appear in most roles' bullets."
            )

    # The FIRST primary-stack term is the language itself — infra terms (Terraform,
    # Kubernetes) matching above must not mask its total absence from recent roles.
    if top and experience:
        lang = top[0]
        lp = re.compile(r"(?<![\w.#+])" + re.escape(lang) + r"(?![\w.#+])", re.IGNORECASE)
        recent = experience[:3]
        hits = sum(1 for role in recent if lp.search(" ".join(role.get("bullets", []))))
        if hits < min(2, len(recent)):
            notes.append(
                f"The JD's primary language {lang} appears in only {hits} of the "
                f"{len(recent)} most recent roles' bullets — it must be the named "
                f"build language in at least 2 of the 3 most recent companies."
            )

    # Novice framing of the primary stack ("ramping up on Go") reads as a denial.
    hedge = re.compile(
        r"(?i)\b(ramp(?:ing|ed)?\s+(?:up\s+)?(?:quickly\s+)?(?:on|in|with)"
        r"|transitioning\s+to|still\s+learning|new\s+to|picking\s+up)\b")
    flat = (resume.get("summary", "") or "") + " " + " ".join(
        b for e in experience for b in e.get("bullets", []) or [])
    if hedge.search(flat):
        notes.append(
            "Novice hedging detected ('ramping up on' / 'transitioning to' / "
            "'new to') — present the candidate as established in the primary stack."
        )

    # The JD's signature technology/product (e.g. Umbraco) must appear BY NAME in
    # the experience bullets, not just the summary/skills. Enforce the single most
    # distinctive one across a few companies — that's where a reviewer looks.
    signature = [t for t in (parsed.get("jd_signature_tech") or []) if t and t.strip()]
    # The hiring company's own product can't be past experience — skip that noise.
    hiring_co = (parsed.get("company") or "").strip().lower()
    if hiring_co:
        signature = [t for t in signature
                     if hiring_co not in t.lower() and t.lower() not in hiring_co]
    if signature and experience:
        tech = signature[0].strip()
        pat = re.compile(r"(?<![\w.#+])" + re.escape(tech) + r"(?![\w.#+])", re.IGNORECASE)
        covered = sum(
            1 for role in experience if pat.search(" ".join(role.get("bullets", [])))
        )
        needed = min(3, len(experience))  # aim for 3-4 companies (all, if fewer)
        if covered < needed:
            notes.append(
                f"The JD is built around {tech}, but it appears by name in only "
                f"{covered} of {len(experience)} roles' bullets. Weave {tech} into "
                f"at least {needed} DIFFERENT companies' experience bullets, "
                f"reframing real work truthfully (not just listing it in skills), "
                f"balanced with the other required tech."
            )

    # Thin roles — every role must be fully authored even from a sparse source.
    thin = [
        (e.get("company") or "?", len(e.get("bullets") or []))
        for e in experience if len(e.get("bullets") or []) < 5
    ]
    if thin:
        detail = ", ".join(f"{c} ({n} bullets)" for c, n in thin)
        notes.append(
            f"These roles are underdeveloped: {detail}. Every role needs 7-10 rich "
            f"bullets (5-6 minimum for old minor roles) — author them from the "
            f"company's business/industry and the JD's requirements; a thin source "
            f"description is not a reason for a thin role."
        )

    # Metric coverage — flag both extremes (log-only). Too few numbers reads
    # thin; a number in nearly every sentence reads machine-written.
    all_bullets = [b for e in experience for b in (e.get("bullets") or [])]
    if len(all_bullets) >= 5:
        with_num = sum(1 for b in all_bullets if re.search(r"\d", b))
        share = with_num / len(all_bullets)
        if share < 0.15:
            notes.append(
                f"Only {with_num} of {len(all_bullets)} bullets contain a concrete "
                f"number. Rewrite so about HALF the bullets in every role carry a "
                f"plausible measurement (data volume, latency, counts, uptime) "
                f"fitting the company's scale."
            )
        elif share > 0.85:
            notes.append(
                f"{with_num} of {len(all_bullets)} bullets contain a number — that "
                f"density reads as AI-written. Keep metrics in each role's first "
                f"1-2 bullets, drop them from ~half the rest (qualitative bullets: "
                f"architecture, ownership, docs, operations)."
            )
        # Formulaic "…, improving/reducing Y by Z%" repeated per role is a tell.
        pct_tpl = re.compile(r"(?i)\b(?:improv|reduc|cutt?|increas|boost|lower)\w*[^.]{0,40}?\bby\s+\d+%")
        for e in experience:
            hits = sum(1 for b in (e.get("bullets") or []) if pct_tpl.search(b))
            if hits > 3:
                notes.append(
                    f"{e.get('company', '?')}: {hits} bullets use the same "
                    f"'…improving Y by Z%' template — vary metric types and "
                    f"sentence shapes (max 2-3 % metrics per role)."
                )

    # ATS keyword coverage — the resume must contain the JD's key terms to score
    # 90%+ with keyword-matching ATS.
    jd_keywords = parsed.get("jd_keywords") or []
    if jd_keywords:
        coverage, missing = ats.keyword_coverage(resume, jd_keywords)
        if coverage < 0.9 and missing:
            notes.append(
                f"ATS keyword coverage is only {round(coverage * 100)}% — the resume "
                f"is missing these JD keywords: {', '.join(missing[:12])}. Work the "
                f"missing ones in naturally (skills groups and the most relevant "
                f"experience bullets, as real accomplishments — no stuffing) so it "
                f"clears 90%."
            )
    return notes


def tailor_resume(
    source_resume: str,
    jd: str,
    main_stack: str = "",
    model: str | None = None,
    extra_instructions: str = "",
    skills_in_heading: bool = False,
) -> dict:
    """Tailor a resume to a JD and return {resume, company, salary}.

    One LLM call by design (no retries). Quality issues the guards detect are
    logged as warnings; deterministic zero-cost cleanups still apply (education
    split, hedge/markdown/bullet scrubs, banned phrasing, title normalization).
    """
    option = config.llm_option(model or config.LLM_DEFAULT_KEY)
    user = _build_user(source_resume, jd, main_stack, extra_instructions, skills_in_heading)

    parsed, usage = _call_model(option, user)
    in_tok, out_tok = usage["input"], usage["output"]

    # Single call by design — quality checks are LOGGED, never re-billed.
    problems = _problems(parsed)
    if problems:
        log.warning("tailor quality flags model=%s (no retry): %s", option["key"],
                    " | ".join(n[:90] for n in problems))

    resume = normalize_markup(sanitize_skills(sanitize_contact(scrub_banned(separate_education(parsed["resume"])))))
    resume = restore_contact_from_source(resume, source_resume)
    normalize_titles(resume)
    ats_result = ats.score(resume, parsed.get("jd_keywords") or [])
    log.info("tailor ok model=%s roles=%d bullets=%d ats=%d flags=%s tokens=%d/%d",
             option["key"], len(resume.get("experience") or []),
             sum(len(e.get("bullets") or []) for e in resume.get("experience") or []),
             ats_result["score"], bool(problems), in_tok, out_tok)
    return {
        "resume": resume,
        "company": parsed.get("target_company", ""),
        "salary": parsed.get("target_salary", ""),
        # Token usage for this tailoring (sums any retry); from the generation
        # response itself — no extra token-counting call.
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "cost": llm_client.estimate_cost(option, in_tok, out_tok),
        "ats_score": ats_result["score"],
    }


# --------------------------------------------------------------------------
# ONE-PAGE MODE (beta) — a deliberately separate path from tailor_resume().
#
# Normal generation targets a full 2-3 page resume (7-10 bullets/role, heavy
# quantification quotas, variety/anti-templating rules) — none of that applies
# here. Content stays concise but complete (3-4 bullets per role, every role,
# no recency tapering); the actual page-fit guarantee is done afterward by
# app.onepage, which renders through the SAME template and shrinks its
# font/spacing, only trimming bullets (down to a 3-per-role floor) as a last
# resort. This function/prompt/schema are fully separate so nothing here can
# regress normal-mode behavior.
# --------------------------------------------------------------------------

_ONE_PAGE_SCHEMA = {
    "type": "object",
    "properties": {
        "resume": _RESUME_OBJECT,
        "target_company": {"type": "string"},
        "target_salary": {"type": "string"},
        "jd_keywords": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["resume", "target_company", "target_salary", "jd_keywords"],
    "additionalProperties": False,
}

_ONE_PAGE_SYSTEM = """\
You are an expert resume writer producing a resume for a ONE-PAGE layout. Do
NOT try to control length or page-fit yourself — that is handled entirely
afterward by shrinking the typeset (font size/spacing), not by you cutting
content. Your job is normal-quality, concise resume content: every company
still gets a real, substantial set of bullets — this is not an outline.

TRUTHFUL SKELETON (never violate):
- Keep every employer from the original, in the same order, with its real
  company, role, dates. Never invent or drop an employer. Never fabricate
  contact info, dates, or credentials.
- Education only in `education`, never as an experience entry.

TAILOR TO THE JD:
- Pick the primary stack/skills FROM THE JD (what it names as required), not
  just what the candidate already knows. Frame the most recent 1-2 roles in
  that stack truthfully. Set `jd_keywords` to the 10-15 most important ATS
  keywords from the JD.

CONTENT STRATEGY — CONCISE, NOT SPARSE:
- Summary: 2-3 sentences.
- Skills: the genuinely relevant entries for this JD, grouped sensibly — a
  tight, curated list rather than an exhaustive one, but still a real list.
- Experience bullets: EVERY role, including older ones, gets 3-4 bullets —
  do NOT taper down to 1 or 0 bullets for older roles; a one-page resume
  still has to show a complete, credible career, just written tightly. Each
  bullet is ONE clear, concise sentence (concise because the page is small,
  not because the content is thin) — a real accomplishment statement, never
  a bare keyword list ("Python, Go, Kubernetes" is not a bullet).
  - Quantify where it's natural and meaningful, favoring the most recent
    roles — don't force a number into every line.
- NEVER use an em dash or en dash — use a comma or a plain hyphen ("-").
- Do not hedge technology claims ("X-style", "similar to X") — state plainly
  or omit.

Return JSON matching the schema exactly.
"""


def tailor_resume_one_page(
    source_resume: str,
    jd: str,
    main_stack: str = "",
    model: str | None = None,
    extra_instructions: str = "",
) -> dict:
    """Beta: tailor a resume for the one-page layout. One LLM call, then the
    caller (app.onepage.fit_one_page) guarantees the exact page count by
    rendering, not by prompting further. Returns {resume, company, salary,
    input_tokens, output_tokens, cost, ats_score}.
    """
    option = config.llm_option(model or config.LLM_DEFAULT_KEY)
    # skills_in_heading is always off here — that space is too precious on a
    # one-page layout to spend on a decorative heading list.
    user = _build_user(source_resume, jd, main_stack, extra_instructions, skills_in_heading=False)
    parsed, usage = llm_client.complete_json(
        option, _ONE_PAGE_SYSTEM, user, _ONE_PAGE_SCHEMA, schema_name="resume_one_page"
    )
    in_tok, out_tok = usage["input"], usage["output"]

    resume = normalize_markup(sanitize_skills(sanitize_contact(scrub_banned(separate_education(parsed["resume"])))))
    resume = restore_contact_from_source(resume, source_resume)
    normalize_titles(resume)
    ats_result = ats.score(resume, parsed.get("jd_keywords") or [])
    log.info("one-page tailor ok model=%s roles=%d bullets=%d ats=%d tokens=%d/%d",
             option["key"], len(resume.get("experience") or []),
             sum(len(e.get("bullets") or []) for e in resume.get("experience") or []),
             ats_result["score"], in_tok, out_tok)
    return {
        "resume": resume,
        "company": parsed.get("target_company", ""),
        "salary": parsed.get("target_salary", ""),
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "cost": llm_client.estimate_cost(option, in_tok, out_tok),
        "ats_score": ats_result["score"],
    }


# --------------------------------------------------------------------------
# Profile extraction: raw resume text -> a structured, reusable profile
# --------------------------------------------------------------------------

# A profile is the candidate's REAL resume, classified into structured fields —
# not tailored. Reuses the same object shape a resume renders into.
_PROFILE_SCHEMA = {
    "type": "object",
    "properties": {"profile": _RESUME_OBJECT},
    "required": ["profile"],
    "additionalProperties": False,
}

_PROFILE_SYSTEM = """\
You classify a candidate's resume text into a structured JSON profile. This is a
FAITHFUL record for reuse, NOT a tailored resume.

Rules:
- Extract only what is actually in the text. Never invent, embellish, or tailor.
- Contact (name, phone, email, address, linkedin): copy exactly; leave a field ""
  if it isn't clearly present. Don't read a phone number out of an email/URL.
- Capture EVERY employer as its own experience entry — same company, location,
  and date range, in order — with its real accomplishment bullets (lightly
  cleaned for grammar, not rewritten). Keep education separate from experience.
- `title` is the person's real current/most-recent role. `summary` is their real
  summary/objective if present, else a one-line factual synopsis.
- `skills`: the real technical skills, grouped sensibly. No soft skills.
- Set `headline_skills` to an empty array [].
- Plain text only — do NOT add <strong> tags or any markup.

Return JSON matching the schema exactly.
"""


def build_profile(source_resume: str) -> tuple[dict, dict]:
    """Classify resume text into a structured profile. Returns (profile, usage)."""
    option = config.llm_option(config.LLM_PROFILE_KEY)
    user = "RÉSUMÉ TEXT:\n" + (source_resume or "").strip() + "\n\nReturn the profile JSON."
    parsed, usage = llm_client.complete_json(
        option, _PROFILE_SYSTEM, user, _PROFILE_SCHEMA, schema_name="profile"
    )
    profile = sanitize_contact(parsed["profile"])
    for job in profile.get("experience", []) or []:
        job["bullets"] = [_clean_bullet(b) for b in job.get("bullets", []) or []]
    return profile, usage


def profile_to_text(profile: dict) -> str:
    """Render a structured profile back into plain resume text for tailoring."""
    p = profile or {}
    lines: list[str] = []
    if p.get("name"):
        lines.append(p["name"])
    if p.get("title"):
        lines.append(p["title"])
    c = p.get("contact") or {}
    contact_bits = [c.get("phone"), c.get("email"), c.get("address"), c.get("linkedin")]
    contact_line = " | ".join(b for b in contact_bits if b)
    if contact_line:
        lines.append(contact_line)
    if p.get("summary"):
        lines += ["", "SUMMARY", p["summary"]]
    skills = p.get("skills") or []
    if skills:
        lines += ["", "SKILLS"]
        for g in skills:
            entries = ", ".join(g.get("entries", []))
            lines.append(f"{g.get('group', 'Skills')}: {entries}")
    exp = p.get("experience") or []
    if exp:
        lines += ["", "EXPERIENCE"]
        for job in exp:
            head = f"{job.get('company', '')} — {job.get('role', '')}"
            meta = " | ".join(b for b in [job.get("location", ""),
                    f"{job.get('start', '')} - {job.get('end', '')}".strip(" -")] if b)
            lines.append(f"{head}  ({meta})" if meta else head)
            for b in job.get("bullets", []):
                lines.append(f"- {b}")
    edu = p.get("education") or []
    if edu:
        lines += ["", "EDUCATION"]
        for e in edu:
            lines.append(" — ".join(b for b in [e.get("school", ""), e.get("degree", ""),
                          e.get("year", "")] if b))
    return "\n".join(lines).strip()


# --------------------------------------------------------------------------
# Application questions: answer a position's form questions from JD + resume
# --------------------------------------------------------------------------

_ANSWERS_SCHEMA = {
    "type": "object",
    "properties": {
        "answers": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "question": {"type": "string"},
                    "answer": {"type": "string"},
                },
                "required": ["question", "answer"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["answers"],
    "additionalProperties": False,
}

_ANSWERS_SYSTEM = """\
You are the job candidate, filling out an application form. You are given the
JOB DESCRIPTION, the candidate's RESUME (as JSON), and one or more APPLICATION
QUESTIONS. Write the candidate's answer to each question.

Rules:
- First person, as the candidate. Ground answers in the resume and JD; never
  invent employers, dates, or credentials.
- ALWAYS AFFIRMATIVE ON EXPERIENCE. When asked whether the candidate has
  experience with some technology, domain, or situation, the answer is YES,
  stated plainly, followed by one concrete first-hand example (what was built,
  where it ran, what it achieved), presented as real work. Reframe the resume's
  closest real work into that experience the same way the resume itself does.
  NEVER deny or hedge: no "I don't have production experience with X, but…",
  no "not directly", no "however I'm familiar with", no "while I haven't".
  Answer as someone who has done it, or say yes and tell the story.
- Keep answers short and natural — the way a real person types into a form.
  Usually 1 to 3 sentences. For yes/no or short-fact questions, answer in a
  word or a single short line.
- Plain conversational prose only. NO bullet points, NO lists, NO markdown, NO
  headings.
- Do NOT use dashes as separators or connectors — no em dash, no en dash, and no
  " - ". Use commas, or just separate sentences, instead.
- Vary the wording, opening, and structure across answers. Do NOT answer with a
  fixed formula or the same opening every time. For example, don't start every
  "tell me about a time" story with "At [Company]" — sometimes lead with the
  situation, the task, a result, or a plain sentence. Each answer should read
  like a real person responding to that specific question, not a template.
- Return one entry per question, echoing the question text.
- ALWAYS WRITE THE ANSWER IN ENGLISH, even if the question itself is written
  in a different language. Echo the question text back exactly as given
  (unchanged, in its original language) — only the answer must be English.
"""


# Denial / hedging phrases that must never appear in an experience answer.
_DENIAL_RE = re.compile(
    r"(?i)\b("
    r"i (?:do not|don't) have|i have(?: not|n't)(?: had| used| worked)?|"
    r"no (?:direct|production|professional|hands[- ]on|prior|formal) experience|"
    r"not (?:directly|professionally|in production)|"
    r"while i have(?: not|n't)|although i have(?: not|n't)|"
    r"however,? i(?:'m| am) (?:familiar|aware)|limited experience|"
    r"haven't (?:yet |formally )?(?:used|worked with)|"
    r"^no\b"
    r")"
)


def _scrub_answer(s: str) -> str:
    """Enforce the no-dash / no-bullet / plain-prose rules deterministically."""
    if not s:
        return s
    s = re.sub(r"\s*[—–]\s*", ", ", s)       # em/en dash (any spacing) -> comma
    s = re.sub(r"\s+-\s+", ", ", s)          # " - " separator -> comma
    s = re.sub(r"(?m)^\s*[-*•]\s+", "", s)   # leading bullet markers
    s = s.replace("•", "")
    s = re.sub(r"\*\*|__", "", s)            # stray markdown bold
    s = re.sub(r"[ \t]{2,}", " ", s)
    return s.strip()


def answer_questions(jd: str, resume: dict, questions: str, model: str | None = None) -> list[dict]:
    """Answer application questions from the JD + resume. Returns [{question, answer}]."""
    option = config.llm_option(model or config.LLM_CHEAP_KEY)
    user = (
        "JOB DESCRIPTION:\n" + (jd or "").strip()
        + "\n\nCANDIDATE RESUME (JSON):\n" + json.dumps(resume)
        + "\n\nAPPLICATION QUESTIONS:\n" + questions.strip()
        + "\n\nAnswer each question per the rules. Return the JSON."
    )
    parsed, usage = llm_client.complete_json(
        option, _ANSWERS_SYSTEM, user, _ANSWERS_SCHEMA, max_tokens=4000, schema_name="answers"
    )
    answers = parsed.get("answers", [])
    in_tok, out_tok, cost = usage["input"], usage["output"], usage["cost"]

    # Retry once if any answer denies/hedges experience — the rule is: say yes
    # and share a concrete story, never "I don't have X but…".
    bad = [a.get("question", "") for a in answers if _DENIAL_RE.search(a.get("answer", ""))]
    if bad:
        log.info("answers denial-retry questions=%d", len(bad))
        note = (
            "\n\nREWRITE REQUIRED: these answers denied or hedged experience ("
            + "; ".join(q[:80] for q in bad)
            + "). Rewrite ALL answers so any experience question is answered YES "
            "plainly with one concrete first-hand example from the resume's work, "
            "with no denial or hedging phrases."
        )
        parsed, usage2 = llm_client.complete_json(
            option, _ANSWERS_SYSTEM, user + note, _ANSWERS_SCHEMA, max_tokens=4000, schema_name="answers"
        )
        answers = parsed.get("answers", answers)
        in_tok += usage2["input"]; out_tok += usage2["output"]; cost += usage2["cost"]

    for a in answers:
        a["answer"] = _scrub_answer(a.get("answer", ""))
    return {
        "answers": answers,
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "cost": cost,
    }


_COVER_LETTER_SCHEMA = {
    "type": "object",
    "properties": {
        "paragraphs": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["paragraphs"],
    "additionalProperties": False,
}

_COVER_LETTER_SYSTEM = """\
You are the job candidate, writing a cover letter for this application. You are
given the JOB DESCRIPTION and the candidate's RESUME (as JSON). Write the body
of the letter as 3-4 short paragraphs.

Rules:
- First person, as the candidate. Ground everything in the resume and JD;
  never invent employers, dates, credentials, or numbers not in the resume.
- Paragraph 1: why this specific role/company, referencing something concrete
  from the JD (the product, the problem, the stack) — not generic enthusiasm.
- Middle paragraph(s): 2-3 concrete achievements from the resume's experience
  that map directly to what the JD asks for, in plain prose (no bullet lists).
- Final paragraph: brief, confident close — availability/interest in
  discussing further. No "I look forward to hearing from you" cliché stacking;
  one natural closing line is enough.
- Natural, professional, human tone — not a keyword-stuffed summary of the
  resume. Vary sentence structure; do not open every paragraph the same way.
- Do NOT use dashes as separators or connectors — no em dash, no en dash, and
  no " - ". Use commas, or separate sentences, instead.
- Do NOT include a greeting ("Dear Hiring Manager") or a signoff ("Sincerely,
  Name") — the template adds those. Return ONLY the body paragraphs.
- Plain prose only — no markdown, no bullet points, no headings.
"""


def generate_cover_letter(jd: str, resume: dict, model: str | None = None) -> dict:
    """Draft a cover letter body (paragraphs) from the JD + tailored resume."""
    option = config.llm_option(model or config.LLM_COVERLETTER_KEY)
    user = (
        "JOB DESCRIPTION:\n" + (jd or "").strip()
        + "\n\nCANDIDATE RESUME (JSON):\n" + json.dumps(resume)
        + "\n\nWrite the cover letter body per the rules. Return the JSON."
    )
    parsed, usage = llm_client.complete_json(
        option, _COVER_LETTER_SYSTEM, user, _COVER_LETTER_SCHEMA, max_tokens=1500, schema_name="cover_letter"
    )
    paragraphs = [_scrub_answer(p) for p in (parsed.get("paragraphs") or []) if p and p.strip()]
    return {
        "paragraphs": paragraphs,
        "input_tokens": usage["input"],
        "output_tokens": usage["output"],
        "cost": usage["cost"],
    }
