"""One-off diagnostic: compare the OLD (whole-JD substring) vs NEW
(context-restricted) duplicate-company detection against real JDs stored in
the database, checked against each account's OWN distinct company names
(mirroring what a real precheck actually compares against). Read-only —
never writes anything.

Bounded/sampled per account so this finishes in seconds even for accounts with
thousands of resumes (a couple of accounts here are from live dev-testing
throughout this build, not real usage, and would otherwise dominate runtime
with no extra signal).

Prints aggregate counts only (no JD text, no other users' personal data) so
the output is safe to paste back into chat.

Usage:  python scripts/audit_duplicate_detection.py
"""
import random
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402

from app.database import SessionLocal  # noqa: E402
from app.models import Resume  # noqa: E402
from app.precheck import _company_context_lines, _norm  # noqa: E402

_TECH_NAMES = {
    "gitlab", "github", "slack", "datadog", "redis", "docker", "kubernetes",
    "salesforce", "stripe", "twilio", "okta", "snowflake", "mongodb",
    "elastic", "hashicorp", "cloudflare", "zoom", "atlassian", "jira",
    "confluence", "jenkins", "terraform", "aws", "azure", "gcp", "google",
    "microsoft", "oracle", "ibm", "sap", "adobe",
}

SAMPLE_PER_OWNER = 150     # resumes checked per account
COMPANY_CAP = 300          # distinct companies checked against per account


def main():
    random.seed(42)
    db = SessionLocal()
    try:
        rows = db.execute(
            select(Resume.owner_id, Resume.jd, Resume.target_company)
            .where(Resume.jd != "", Resume.target_company != "")
        ).all()
    finally:
        db.close()

    print(f"Resumes with both a JD and a target_company: {len(rows)}")
    if not rows:
        print("Nothing to audit — table is empty from this connection.")
        return

    by_owner: dict[int, list] = defaultdict(list)
    for owner_id, jd_text, company in rows:
        by_owner[owner_id].append((jd_text, company))
    print(f"Distinct accounts:                       {len(by_owner)}")

    total_checks = 0
    old_flags = new_flags = both = old_only = new_only = 0
    old_only_tech_hits = 0
    sampled_total = 0

    for owner_id, items in by_owner.items():
        # This account's own distinct companies (a real precheck's "prior" set).
        companies: dict[str, str] = {}
        for _jd, name in items:
            key = _norm(name)
            if len(key) >= 3 and key not in companies:
                companies[key] = name.strip()
        company_keys = list(companies.keys())
        if len(company_keys) > COMPANY_CAP:
            company_keys = random.sample(company_keys, COMPANY_CAP)

        sample = items if len(items) <= SAMPLE_PER_OWNER else random.sample(items, SAMPLE_PER_OWNER)
        sampled_total += len(sample)

        for jd_text, own_company in sample:
            own_key = _norm(own_company)
            jd_norm_whole = _norm(jd_text)
            jd_norm_ctx = _norm(_company_context_lines(jd_text))
            for key in company_keys:
                if key == own_key:
                    continue  # matching one's OWN target company isn't a "duplicate" finding
                total_checks += 1
                pat = r"\b" + re.escape(key) + r"\b"
                was_old = bool(re.search(pat, jd_norm_whole))
                was_new = bool(re.search(pat, jd_norm_ctx))
                old_flags += was_old
                new_flags += was_new
                if was_old and was_new:
                    both += 1
                elif was_old and not was_new:
                    old_only += 1
                    if key in _TECH_NAMES:
                        old_only_tech_hits += 1
                elif was_new and not was_old:
                    new_only += 1

    print(f"Resumes sampled (of {len(rows)} total):          {sampled_total}")
    print(f"Company-name checks performed:           {total_checks}")
    print(f"Flagged by OLD logic (whole-JD search):  {old_flags}")
    print(f"Flagged by NEW logic (context-only):     {new_flags}")
    print(f"  agree (both flagged):                  {both}")
    print(f"  OLD flagged, NEW did not (removed):    {old_only}")
    print(f"    of which a KNOWN tech/product name:  {old_only_tech_hits}  <- likely false positives fixed")
    print(f"  NEW flagged, OLD did not:               {new_only}  (should be 0 — new is stricter)")


if __name__ == "__main__":
    main()
