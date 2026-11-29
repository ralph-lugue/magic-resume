"""Application configuration.

Values come from environment variables where it matters (secrets), with sane
local-development defaults so the app runs out of the box.
"""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = BASE_DIR.parent

# Load environment variables from a local .env file if present.
load_dotenv(PROJECT_DIR / ".env")

# Database. Precedence:
#   1. OFFLINE=1  -> local SQLite file (no Postgres needed; fully offline)
#   2. DATABASE_URL (explicit; e.g. Postgres, or a sqlite:// URL)
#   3. built from POSTGRES_* parts
OFFLINE = os.environ.get("OFFLINE", "").strip().lower() in ("1", "true", "yes", "on")
if OFFLINE:
    DATABASE_URL = f"sqlite:///{PROJECT_DIR / 'resume.db'}"
else:
    DATABASE_URL = os.environ.get("DATABASE_URL")
    if not DATABASE_URL:
        _pg_user = os.environ.get("POSTGRES_USER", "resume")
        _pg_password = os.environ.get("POSTGRES_PASSWORD", "resume")
        _pg_host = os.environ.get("POSTGRES_HOST", "localhost")
        _pg_port = os.environ.get("POSTGRES_PORT", "5432")
        _pg_db = os.environ.get("POSTGRES_DB", "resume")
        DATABASE_URL = (
            f"postgresql+psycopg2://{_pg_user}:{_pg_password}@{_pg_host}:{_pg_port}/{_pg_db}"
        )

# Secret used to sign the session cookie. Override in production.
SESSION_SECRET = os.environ.get(
    "SESSION_SECRET", "dev-secret-change-me-in-production"
)

# Cookie name for the login session.
SESSION_COOKIE = "resume_session"

# How long a login session lasts, in seconds (14 days).
SESSION_MAX_AGE = 60 * 60 * 24 * 14

APP_NAME = "ResuMatch"

# Anthropic API: used to generate resume PDF templates (HTML/CSS) from a name
# and an optional note. If the key is absent, template generation falls back to
# the built-in target-adhering layout.
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")

# "Best" model (higher quality) and "fast" model (cheaper). Tailoring defaults to
# the fast model; the form offers a per-résumé toggle to use the best one.
#
# NOTE: currently DEAD/legacy — nothing in the app reads these two constants.
# The app runs on LLM_PROVIDER="openai" and every model it actually calls comes
# from LLM_OPTIONS below (all GPT-5.x entries, no Claude models in the mix).
# Reviving LLM_PROVIDER="anthropic" would also need real Claude entries added
# to LLM_OPTIONS (with their own price_in/price_out) — the Anthropic call path
# (llm_client._anthropic_json) sources its model id from the selected
# LLM_OPTIONS entry, not from these two vars.
#
# Current Anthropic pricing per 1M tokens (as of 2026-06-24), for when that
# happens: Opus 5 $5.00/$25.00, Sonnet 5 $3.00/$15.00 ($2.00/$10.00 intro
# through 2026-08-31), Haiku 4.5 $1.00/$5.00, Fable 5 $10.00/$50.00.
ANTHROPIC_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5")
ANTHROPIC_MODEL_FAST = os.environ.get("ANTHROPIC_MODEL_FAST", "claude-haiku-4-5")

# ---------------------------------------------------------------------------
# LLM provider & model registry
# ---------------------------------------------------------------------------
# Everything about which AI powers the app lives here, so it's swappable in one
# place:
#   * LLM_PROVIDER  — "openai" or "anthropic".
#   * LLM_OPTIONS   — the selectable models. This ONE list drives the model
#                     dropdown in the UI, the cost estimates, and the actual API
#                     model id used. Add/rename/reprice a model by editing it.
#
# Each option:
#   key       stable id stored in forms/DB (don't change casually)
#   label     shown to the user
#   model     the provider's API model id (override per-model via env)
#   effort    reasoning effort hint: "low" | "medium" | "high" | None
#   detailed  True -> use the longer, heavily-guided tailoring prompt (better for
#             smaller/cheaper models); False -> the leaner prompt
#   price_in  USD per 1M input tokens   (for cost display only)
#   price_out USD per 1M output tokens
LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "openai").strip().lower()

# The `key` is also the API model id. `effort` is the reasoning effort for these
# GPT reasoning models. `detailed` uses the longer, heavily guided tailoring
# prompt (better for the smaller mini/nano models). Prices are USD per 1M tokens
# from the OpenAI pricing page (input / output), for cost display only.
# Within a family: astra > sol > terra > luna by capability and price (the 6
# family so far only ships astra/sol/luna — no terra tier).
# Updated 2026-09 for OpenAI's Sep 22, 2026 GPT-6 Sol + Luna launch (GPT-6
# Astra shipped Sep 3, 2026) and the pricing change on GPT-5.6 Sol that came
# with it (was $5/$30, now $4/$20 promotional at least through Nov 21, 2026 —
# recheck the OpenAI pricing page after that date). Old model keys are kept
# (not removed) so past resumes/usage rows generated with them keep a correct
# label and cost, even though they've dropped off the "recommended" top of
# the dropdown.
LLM_OPTIONS = [
    {"key": "gpt-6-astra", "label": "GPT-6 Astra (top)", "model": "gpt-6-astra",
     "effort": "medium", "detailed": False, "price_in": 10.0, "price_out": 50.0},
    {"key": "gpt-6-sol", "label": "GPT-6 Sol (balanced)", "model": "gpt-6-sol",
     "effort": "medium", "detailed": False, "price_in": 2.0, "price_out": 10.0},
    {"key": "gpt-6-luna", "label": "GPT-6 Luna (fast/cheap)", "model": "gpt-6-luna",
     "effort": "medium", "detailed": False, "price_in": 0.1, "price_out": 0.5},
    {"key": "gpt-5.6-sol", "label": "GPT-5.6 Sol", "model": "gpt-5.6-sol",
     "effort": "medium", "detailed": False, "price_in": 4.0, "price_out": 20.0},
    {"key": "gpt-5.6-terra", "label": "GPT-5.6 Terra", "model": "gpt-5.6-terra",
     "effort": "medium", "detailed": False, "price_in": 2.0, "price_out": 12.0},
    {"key": "gpt-5.6-luna", "label": "GPT-5.6 Luna", "model": "gpt-5.6-luna",
     "effort": "medium", "detailed": False, "price_in": 0.2, "price_out": 1.2},
    {"key": "gpt-5.5", "label": "GPT-5.5", "model": "gpt-5.5",
     "effort": "medium", "detailed": False, "price_in": 5.0, "price_out": 30.0},
    {"key": "gpt-5.4", "label": "GPT-5.4", "model": "gpt-5.4",
     "effort": "medium", "detailed": False, "price_in": 2.5, "price_out": 15.0},
    {"key": "gpt-5.4-mini", "label": "GPT-5.4 Mini", "model": "gpt-5.4-mini",
     "effort": "low", "detailed": True, "price_in": 0.75, "price_out": 4.5},
    {"key": "gpt-5.4-nano", "label": "GPT-5.4 Nano (cheapest)", "model": "gpt-5.4-nano",
     "effort": "low", "detailed": True, "price_in": 0.2, "price_out": 1.25},
]

# Which option is the default ("best") and which is the cheap one used for the
# lighter jobs (drafting answers).
LLM_DEFAULT_KEY = os.environ.get("LLM_DEFAULT", "gpt-6-luna")
LLM_CHEAP_KEY = os.environ.get("LLM_CHEAP", "gpt-6-luna")
# Model for generating/refining PDF templates — a design task worth a step up
# from Luna (decoupled from tailoring so it doesn't change tailoring cost).
LLM_TEMPLATE_KEY = os.environ.get("LLM_TEMPLATE", "gpt-6-sol")
# Model for extracting a profile from résumé text — accuracy matters (contact,
# dates), so use a stronger model than the cheap tailoring helpers.
LLM_PROFILE_KEY = os.environ.get("LLM_PROFILE", "gpt-6-luna")
# Model for drafting a cover letter from the tailored resume + JD.
LLM_COVERLETTER_KEY = os.environ.get("LLM_COVERLETTER", "gpt-6-luna")
# Model for beta one-page generation — fixed to the top model regardless of
# the user's model dropdown selection (never exposed/selectable in the UI):
# fitting a full career onto one page well is worth the strongest model.
LLM_ONE_PAGE_KEY = os.environ.get("LLM_ONE_PAGE", "gpt-6-astra")


def llm_option(key: str | None) -> dict:
    """Look up a model option by key, falling back to the default option."""
    for opt in LLM_OPTIONS:
        if opt["key"] == key:
            return opt
    for opt in LLM_OPTIONS:
        if opt["key"] == LLM_DEFAULT_KEY:
            return opt
    return LLM_OPTIONS[0]

# Admin account, seeded on startup. New users sign up without usage permission;
# an admin grants it from the users panel.
ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "GUJ9fiiusvXf")

# Max templates a (non-admin) user may generate before an admin resets the count.
TEMPLATE_LIMIT = int(os.environ.get("TEMPLATE_LIMIT", "3"))
