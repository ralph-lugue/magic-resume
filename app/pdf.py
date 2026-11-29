"""Render a template (HTML body + CSS) into a PDF using WeasyPrint.

The template's `html` is itself a Jinja template rendered against resume data,
then wrapped in a minimal HTML document with the template's `css`. WeasyPrint
produces real, selectable text (ATS-friendly) — no text-in-images.
"""
from io import BytesIO

from jinja2 import Environment, select_autoescape

# A sandboxed Jinja environment for rendering the (trusted, internally-managed)
# template bodies. Autoescape is on; content meant to carry markup (summary,
# bullets) is emitted with `|safe` inside the templates.
_env = Environment(autoescape=select_autoescape(["html", "xml"]))

# Pagination overrides applied AFTER the template's own CSS, so content flows
# continuously across pages — no forced page break per section or per company.
# Neutralizes any forced/avoid break rules a template may carry, then keeps
# headings attached to following content and stops a single bullet from
# splitting across a page boundary.
_PAGINATION_CSS = """
*, *::before, *::after {
  break-before: auto !important;
  break-after: auto !important;
  page-break-before: auto !important;
  page-break-after: auto !important;
  break-inside: auto !important;
  page-break-inside: auto !important;
}
h1, h2, h3, h4, h5, h6 {
  break-after: avoid !important;
  page-break-after: avoid !important;
}
li {
  break-inside: avoid !important;
  page-break-inside: avoid !important;
}
"""


def render_html(template_html: str, template_css: str, resume: dict, font_theme: str = "", web: bool = False) -> str:
    """Render the template body against resume data and wrap it in a document.

    `font_theme` (a key from app.font_themes) appends bundled @font-face rules and
    font-family overrides so the résumé uses the selected fonts; "" keeps the
    template's own fonts. `web=True` loads fonts over HTTP (browser previews);
    `web=False` (default) uses file:// for the WeasyPrint PDF.
    """
    from .font_themes import theme_css

    body = _env.from_string(template_html).render(resume=resume)
    font_css = theme_css(font_theme, web=web)
    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'>"
        f"<style>{template_css}</style>"
        f"<style>{_PAGINATION_CSS}</style>"
        f"<style>{font_css}</style>"
        f"</head><body>{body}</body></html>"
    )


def render_pdf(template_html: str, template_css: str, resume: dict, font_theme: str = "") -> bytes:
    """Render the template to PDF bytes."""
    from weasyprint import HTML  # imported lazily so the app starts even if

    html = render_html(template_html, template_css, resume, font_theme)
    buf = BytesIO()
    HTML(string=html).write_pdf(buf)
    return buf.getvalue()
