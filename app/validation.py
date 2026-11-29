"""Lightweight input validation (zero-token, pure Python)."""
import re

# A real resume is at least a few sentences of words — not "---", a URL, or a
# handful of characters. Thresholds are deliberately forgiving so a short but
# genuine resume still passes.
MIN_RESUME_CHARS = 80
MIN_RESUME_WORDS = 12

INVALID_RESUME_MSG = (
    "That doesn't look like resume text — paste the actual resume "
    "(name, experience, etc.), not placeholders or a link."
)


def valid_resume_text(text: str) -> bool:
    """True if `text` plausibly is resume content rather than junk."""
    t = (text or "").strip()
    if len(t) < MIN_RESUME_CHARS:
        return False
    # Words = runs of 2+ letters; filters out '---', '###', digit noise, etc.
    words = re.findall(r"[A-Za-z]{2,}", t)
    return len(words) >= MIN_RESUME_WORDS
