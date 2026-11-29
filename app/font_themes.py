"""Selectable résumé font themes, backed by bundled open-source fonts.

The font files live in app/fonts/ (shipped with the repo), so rendering is
identical on any machine/server regardless of installed system fonts, and the
text stays real/selectable (ATS-friendly). Each theme pairs a heading font with
a body font; picking one on a Template restyles the whole résumé.
"""
from pathlib import Path

_FONT_DIR = Path(__file__).resolve().parent / "fonts"

# family name -> list of (css weight, css style, filename in app/fonts/)
_FACES = {
    "RT Sans": [
        (400, "normal", "NimbusSans-Regular.otf"),
        (700, "normal", "NimbusSans-Bold.otf"),
        (400, "italic", "NimbusSans-Italic.otf"),
        (700, "italic", "NimbusSans-BoldItalic.otf"),
    ],
    "RT Serif": [
        (400, "normal", "NimbusRoman-Regular.otf"),
        (700, "normal", "NimbusRoman-Bold.otf"),
        (400, "italic", "NimbusRoman-Italic.otf"),
        (700, "italic", "NimbusRoman-BoldItalic.otf"),
    ],
    "RT Palatino": [
        (400, "normal", "P052-Roman.otf"),
        (700, "normal", "P052-Bold.otf"),
        (400, "italic", "P052-Italic.otf"),
        (700, "italic", "P052-BoldItalic.otf"),
    ],
    "RT Century": [
        (400, "normal", "C059-Roman.otf"),
        (700, "normal", "C059-Bold.otf"),
        (400, "italic", "C059-Italic.otf"),
        (700, "italic", "C059-BdIta.otf"),
    ],
    "RT Gothic": [
        (400, "normal", "URWGothic-Book.otf"),
        (700, "normal", "URWGothic-Demi.otf"),
        (400, "italic", "URWGothic-BookOblique.otf"),
        (700, "italic", "URWGothic-DemiOblique.otf"),
    ],
    "RT Bookman": [
        (400, "normal", "URWBookman-Light.otf"),
        (700, "normal", "URWBookman-Demi.otf"),
        (400, "italic", "URWBookman-LightItalic.otf"),
        (700, "italic", "URWBookman-DemiItalic.otf"),
    ],
}

# Generic fallback per family (used if a bundled file is somehow unavailable).
_FALLBACK = {
    "RT Sans": "sans-serif", "RT Gothic": "sans-serif",
    "RT Serif": "serif", "RT Palatino": "serif",
    "RT Century": "serif", "RT Bookman": "serif",
}

# key -> theme. `key` is stored on the Template; "" / "default" means "don't
# override" (keep the template's own CSS / the built-in layout as-is).
# Each pairs a heading family with a body family — mixing the 6 bundled
# families gives distinct visual styles without needing extra font files.
THEMES = [
    {"key": "sans", "label": "Modern Sans", "heading": "RT Sans", "body": "RT Sans"},
    {"key": "serif", "label": "Classic Serif", "heading": "RT Serif", "body": "RT Serif"},
    {"key": "book", "label": "Book (sans headings, serif body)", "heading": "RT Sans", "body": "RT Palatino"},
    {"key": "elegant", "label": "Elegant (Century)", "heading": "RT Century", "body": "RT Century"},
    {"key": "geometric", "label": "Geometric", "heading": "RT Gothic", "body": "RT Gothic"},
    {"key": "slab", "label": "Bookman", "heading": "RT Bookman", "body": "RT Bookman"},
    {"key": "executive", "label": "Executive (Century headings, Palatino body)", "heading": "RT Century", "body": "RT Palatino"},
    {"key": "minimal", "label": "Minimal (Gothic headings, Sans body)", "heading": "RT Gothic", "body": "RT Sans"},
    {"key": "bold-headings", "label": "Bold Headings (Bookman headings, Sans body)", "heading": "RT Bookman", "body": "RT Sans"},
    {"key": "traditional", "label": "Traditional (Serif headings, Century body)", "heading": "RT Serif", "body": "RT Century"},
    {"key": "crisp", "label": "Crisp (Gothic headings, Palatino body)", "heading": "RT Gothic", "body": "RT Palatino"},
    {"key": "refined", "label": "Refined (Century headings, Sans body)", "heading": "RT Century", "body": "RT Sans"},
]

_BY_KEY = {t["key"]: t for t in THEMES}


def _face_rules(family: str, web: bool) -> str:
    """@font-face rules. `web=True` uses the /fonts HTTP route (browsers block
    file:// from an http page); `web=False` uses file:// for WeasyPrint (PDF)."""
    rules = []
    for weight, style, filename in _FACES.get(family, []):
        src = f"/fonts/{filename}" if web else (_FONT_DIR / filename).as_uri()
        rules.append(
            f"@font-face{{font-family:'{family}';font-weight:{weight};"
            f"font-style:{style};src:url({src}) format('opentype');}}"
        )
    return "".join(rules)


def theme_css(key: str, web: bool = False, scope: str | None = None) -> str:
    """CSS (@font-face + font-family overrides) for a theme.

    - web:   True -> load fonts over HTTP (browser previews); False -> file://
             (WeasyPrint PDF, the default).
    - scope: CSS prefix (e.g. "#doc") to confine the overrides to one element;
             None applies them globally (standalone rendered documents).

    Returns "" for an empty/unknown key so the template's own fonts are kept.
    """
    theme = _BY_KEY.get((key or "").strip())
    if not theme:
        return ""
    families = {theme["heading"], theme["body"]}
    faces = "".join(_face_rules(f, web) for f in families)
    body = f"'{theme['body']}', {_FALLBACK[theme['body']]}"
    head = f"'{theme['heading']}', {_FALLBACK[theme['heading']]}"

    if scope:
        s = scope
        body_sel = ", ".join(f"{s} {t}" for t in ("", "p", "li", "td", "div", "span")).replace(f"{s} ,", f"{s},")
        head_sel = ", ".join(
            f"{s} {t}" for t in (".name", ".title", ".section", ".company",
                                 ".d-name", ".d-title", ".d-section", ".d-role", "h1", "h2", "h3")
        )
    else:
        body_sel = "body, .resume, p, li, td, div, span"
        head_sel = ("h1, h2, h3, h4, h5, h6, .name, .title, .section, .company, "
                    ".d-name, .d-title, .d-section, .d-role")

    overrides = (
        f"{body_sel} {{ font-family: {body} !important; }}"
        f"{head_sel} {{ font-family: {head} !important; }}"
    )
    return faces + overrides
