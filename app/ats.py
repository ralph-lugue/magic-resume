"""Deterministic ATS-readiness estimate for a tailored résumé.

Not an official ATS engine — real systems differ — but a stable, zero-cost proxy
for the factors that matter most to keyword-matching ATS: how many of the JD's
key terms actually appear in the résumé, plus standard sections, parseable
contact info, and ATS-safe formatting (our render is single-column selectable
text, so that part is always satisfied).

Weights sum to 100:
    keyword coverage   60
    sections           28   (summary 6, skills 8, experience 10, education 4)
    contact             8   (email 5, phone-or-linkedin 3)
    formatting          4
"""
import re


def _resume_text(resume: dict) -> str:
    """All the searchable text of a résumé, lower-cased."""
    parts = [resume.get("title", ""), resume.get("summary", "")]
    parts += [s for s in (resume.get("headline_skills") or [])]
    for g in resume.get("skills", []) or []:
        parts.append(g.get("group", ""))
        parts += g.get("entries", []) or []
    for job in resume.get("experience", []) or []:
        parts += [job.get("role", ""), job.get("company", "")]
        parts += job.get("bullets", []) or []
    # Strip the <strong> markup so it doesn't interfere with matching.
    text = " ".join(parts)
    text = re.sub(r"</?strong>", "", text, flags=re.IGNORECASE)
    return text.lower()


def _keyword_hits(text: str, keywords: list[str]) -> tuple[list[str], list[str]]:
    """Split keywords into (present, missing) by whole-ish word match in text."""
    present, missing = [], []
    for kw in keywords:
        k = (kw or "").strip()
        if not k:
            continue
        # Word-boundary-ish match that tolerates .#+ in tech names (C#, .NET, C++).
        pat = re.compile(r"(?<![\w.#+])" + re.escape(k.lower()) + r"(?![\w.#+])")
        (present if pat.search(text) else missing).append(k)
    return present, missing


def keyword_coverage(resume: dict, jd_keywords: list[str]) -> tuple[float, list[str]]:
    """Fraction of jd_keywords present in the résumé, plus the missing ones."""
    kws = [k for k in (jd_keywords or []) if k and k.strip()]
    if not kws:
        return 1.0, []
    present, missing = _keyword_hits(_resume_text(resume), kws)
    return len(present) / len(kws), missing


def score(resume: dict, jd_keywords: list[str]) -> dict:
    """Return {score, coverage, missing, breakdown} for a tailored résumé."""
    coverage, missing = keyword_coverage(resume, jd_keywords)
    kw_points = 60 * coverage

    contact = resume.get("contact") or {}
    sec = (
        (6 if resume.get("summary") else 0)
        + (8 if resume.get("skills") else 0)
        + (10 if resume.get("experience") else 0)
        + (4 if resume.get("education") else 0)
    )
    con = (5 if contact.get("email") else 0) + (3 if (contact.get("phone") or contact.get("linkedin")) else 0)
    fmt = 4  # single-column, selectable text, standard headings (our render)

    total = min(100, round(kw_points + sec + con + fmt))
    return {
        "score": total,
        "coverage": round(coverage * 100),
        "missing": missing,
        "breakdown": {"keywords": round(kw_points), "sections": sec, "contact": con, "format": fmt},
    }
