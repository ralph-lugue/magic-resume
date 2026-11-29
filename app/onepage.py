"""One-page resume fitting (beta): render, measure, adjust — deterministically.

An LLM cannot reliably hit an exact page count through content alone; it has
no visibility into actual font metrics or line-wrapping. So this module never
asks the model to "try again" — it takes the SAME layout the resume would
normally render with (the user's chosen Template, or the built-in default —
see app.routers.resumes._layout_for) and progressively shrinks its actual
`pt` values (font-size, spacing — never the page's `in`-based margins) until
it renders to exactly one page. Only if even the smallest still-legible scale
overflows does it fall back to trimming bullets, and only down to a floor of
3 per role — never lower, per product decision: a one-page resume should stay
recognizably the same resume, just typeset smaller, not a gutted outline.

Every step is a plain render+measure; zero extra LLM calls, zero extra tokens
billed.
"""
import copy
import re

from .log import get_logger
from .pdf import render_html

log = get_logger("onepage")

# Scale factors tried in order, most-legible first. 0.65 (~6.8pt body text on
# the built-in layout) is the floor — small but still a normal "shrink to
# fit" print size, not illegible.
_SCALES = [1.0, 0.95, 0.9, 0.85, 0.8, 0.75, 0.7, 0.65]

MIN_BULLETS_PER_ROLE = 3  # never trim a role below this, even as a last resort
_MAX_TRIM_STEPS = 100     # hard safety cap


_PT_RE = re.compile(r"([0-9]+\.?[0-9]*)pt")


def scale_css(css: str, factor: float) -> str:
    """Multiply every `pt` value in `css` by `factor`. Deliberately leaves
    `in`/`%`/unitless values alone, so @page margins (always `in` in this
    codebase) never shrink — only text and pt-based spacing does."""
    return _PT_RE.sub(lambda m: f"{float(m.group(1)) * factor:.2f}pt", css)


def _page_count(html: str, css: str, data: dict, font_theme: str) -> int:
    from weasyprint import HTML  # lazy import, matches app.pdf's pattern

    rendered = render_html(html, css, data, font_theme)
    return len(HTML(string=rendered).render().pages)


def _trim_one_bullet(data: dict) -> bool:
    """Drop the last bullet of the OLDEST role that has MORE than the floor.
    Returns False once every role is already at the floor (nothing left)."""
    experience = data.get("experience") or []
    for role in reversed(experience):  # oldest last in a newest-first list
        bullets = role.get("bullets") or []
        if len(bullets) > MIN_BULLETS_PER_ROLE:
            role["bullets"] = bullets[:-1]
            return True
    return False


def fit_one_page(html: str, css: str, resume: dict, font_theme: str = "") -> tuple[float, dict, int]:
    """Fit `resume` onto one page using the SAME (html, css) it would
    normally render with. Returns (scale_factor, final_resume_data, pages_used).

    `scale_factor` (not a frozen CSS blob) is what gets persisted — at render
    time the caller re-resolves the LIVE template/layout (same as any other
    resume) and applies this factor via scale_css(), so a one-page resume
    keeps rendering through the real, current template, e.g. if the user
    later edits it, exactly like every other resume does.

    `pages_used` is 1 in the overwhelming majority of cases; it can exceed 1
    only in a genuine edge case (an enormous number of employers, each still
    needing its 3-bullet floor) — logged, not raised, so generation never
    fails outright.
    """
    data = copy.deepcopy(resume)

    # Tier 1: shrink the SAME layout's font/spacing, content untouched.
    for factor in _SCALES:
        if _page_count(html, scale_css(css, factor), data, font_theme) <= 1:
            return factor, data, 1

    # Tier 2: still overflowing at the smallest legible scale -> trim bullets,
    # oldest role first, never below MIN_BULLETS_PER_ROLE.
    floor = _SCALES[-1]
    floor_css = scale_css(css, floor)
    for _ in range(_MAX_TRIM_STEPS):
        if _page_count(html, floor_css, data, font_theme) <= 1:
            return floor, data, 1
        if not _trim_one_bullet(data):
            break  # every role is already at the floor; nothing left to cut

    pages = _page_count(html, floor_css, data, font_theme)
    if pages > 1:
        log.warning("one-page fit: still %d pages at the smallest scale and every role at the %d-bullet floor",
                    pages, MIN_BULLETS_PER_ROLE)
    return floor, data, pages
