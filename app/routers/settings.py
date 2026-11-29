"""Per-user preferences and personal AI-usage analytics."""
import secrets

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from .. import config
from ..database import get_db
from ..deps import render, require_allowed
from ..models import Profile, Resume, Template, UsageEvent, User
from .admin import _in_window, _window

router = APIRouter(prefix="/settings")


@router.get("")
def view_settings(request: Request, user: User = Depends(require_allowed)):
    return render(request, "settings.html", user=user, saved=request.query_params.get("saved"))


@router.post("")
def save_settings(
    precheck_enabled: bool = Form(False),
    skills_in_heading: bool = Form(False),
    filename_suffix: str = Form(""),
    interview_prompt: str = Form(""),
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    u = db.get(User, user.id)
    u.precheck_enabled = precheck_enabled
    u.skills_in_heading = skills_in_heading
    u.filename_suffix = filename_suffix if filename_suffix in ("title", "company") else ""
    u.interview_prompt = interview_prompt.strip()
    db.commit()
    return RedirectResponse("/settings?saved=1", status_code=303)


@router.post("/extension-token")
def generate_extension_token(user: User = Depends(require_allowed), db: Session = Depends(get_db)):
    """(Re)generate this user's browser-extension API token. Shown once here;
    the previous token (if any) stops working immediately."""
    u = db.get(User, user.id)
    u.extension_token = secrets.token_urlsafe(32)
    db.commit()
    return RedirectResponse("/settings?saved=1#extension", status_code=303)


@router.get("/usage")
def usage_page(
    request: Request,
    range: str = "7d",
    date: str = "",
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    """Personal AI-usage analytics: KPIs, daily chart, activity/model breakdown,
    and an itemized ledger of every AI generation in the period."""
    start, end, days, label, range_key = _window(range.strip(), date.strip())

    def own(model_cls):
        return (model_cls.owner_id == user.id) & _in_window(model_cls.created_at, start, end)

    # ---- Totals per activity --------------------------------------------
    def _tot(model_cls):
        n, tok, cst = db.execute(
            select(
                func.count(),
                func.coalesce(func.sum(model_cls.input_tokens + model_cls.output_tokens), 0),
                func.coalesce(func.sum(model_cls.cost), 0.0),
            ).where(own(model_cls))
        ).one()
        return {"count": n, "tokens": int(tok), "cost": float(cst)}

    tot_r, tot_t, tot_p = _tot(Resume), _tot(Template), _tot(Profile)

    def _tot_events(kind):
        n, tok, cst = db.execute(
            select(func.count(), func.coalesce(func.sum(UsageEvent.input_tokens + UsageEvent.output_tokens), 0),
                   func.coalesce(func.sum(UsageEvent.cost), 0.0))
            .where(own(UsageEvent), UsageEvent.kind == kind)
        ).one()
        return {"count": n, "tokens": int(tok), "cost": float(cst)}

    tot_a = _tot_events("answers")
    tot_cl = _tot_events("cover_letter")
    split = {"Tailoring": tot_r, "Templates": tot_t, "Profiles": tot_p, "Answers": tot_a, "Cover letters": tot_cl}

    ats_expr = func.avg(case((Resume.ats_score > 0, Resume.ats_score)))
    avg_secs = db.scalar(select(func.avg(Resume.gen_seconds)).where(own(Resume)))
    avg_ats = db.scalar(select(ats_expr).where(own(Resume)))
    in_tok, out_tok = db.execute(
        select(
            func.coalesce(func.sum(Resume.input_tokens), 0),
            func.coalesce(func.sum(Resume.output_tokens), 0),
        ).where(own(Resume))
    ).one()

    kpis = {
        "resumes": tot_r["count"],
        "tokens": tot_r["tokens"] + tot_t["tokens"] + tot_p["tokens"] + tot_a["tokens"] + tot_cl["tokens"],
        "in_tok": int(in_tok),
        "out_tok": int(out_tok),
        "cost": tot_r["cost"] + tot_t["cost"] + tot_p["cost"] + tot_a["cost"] + tot_cl["cost"],
        "avg_secs": round(float(avg_secs), 1) if avg_secs else None,
        "avg_ats": round(float(avg_ats)) if avg_ats else None,
        # Per-resume unit economics (tailoring only).
        "avg_cost_resume": (tot_r["cost"] / tot_r["count"]) if tot_r["count"] else None,
        "avg_tok_resume": (tot_r["tokens"] // tot_r["count"]) if tot_r["count"] else None,
        # Lifetime, from the user row (includes everything ever).
        "life_tokens": (user.input_tokens or 0) + (user.output_tokens or 0),
        "life_cost": user.cost or 0.0,
    }

    # ---- Daily series (resume count + all-activity cost) ----------------
    day_col = func.date(Resume.created_at)
    rrows = db.execute(
        select(day_col, func.count()).where(own(Resume)).group_by(day_col)
    ).all()
    res_by_day = {str(d)[:10]: n for d, n in rrows}
    cost_by_day: dict[str, float] = {}
    for model_cls in (Resume, Template, Profile, UsageEvent):
        dcol = func.date(model_cls.created_at)
        for d, cst in db.execute(
            select(dcol, func.coalesce(func.sum(model_cls.cost), 0.0)).where(own(model_cls)).group_by(dcol)
        ).all():
            k = str(d)[:10]
            cost_by_day[k] = cost_by_day.get(k, 0.0) + float(cst or 0)
    series = {
        "days": days,
        "resumes": [res_by_day.get(d, 0) for d in days],
        "cost": [round(cost_by_day.get(d, 0.0), 4) for d in days],
        "tokens": [0 for _ in days],  # not shown per-day on the personal page
    }

    # ---- By model --------------------------------------------------------
    _labels = {o["key"]: o["label"] for o in config.LLM_OPTIONS}
    model_agg: dict[str, dict] = {}
    for kind, model_cls in (("resumes", Resume), ("templates", Template), ("profiles", Profile), ("answers", UsageEvent)):
        rows = db.execute(
            select(
                model_cls.model,
                func.count(),
                func.coalesce(func.sum(model_cls.input_tokens + model_cls.output_tokens), 0),
                func.coalesce(func.sum(model_cls.cost), 0.0),
            ).where(own(model_cls)).group_by(model_cls.model)
        ).all()
        for mkey, n, tok, cst in rows:
            k = (mkey or "").strip() or "unknown"
            m = model_agg.setdefault(k, {"count": 0, "tokens": 0, "cost": 0.0})
            m["count"] += n
            m["tokens"] += int(tok)
            m["cost"] += float(cst)
    model_rows = sorted(
        [{"label": _labels.get(k, "Unknown (older data)" if k == "unknown" else k), **v}
         for k, v in model_agg.items()],
        key=lambda r: r["cost"], reverse=True,
    )

    # ---- By profile (which saved profiles drive the tailoring) ----------
    ats_by_profile = func.avg(case((Resume.ats_score > 0, Resume.ats_score)))
    prow = db.execute(
        select(
            Resume.profile_id,
            func.count(),
            func.coalesce(func.sum(Resume.input_tokens + Resume.output_tokens), 0),
            func.coalesce(func.sum(Resume.cost), 0.0),
            ats_by_profile,
            func.max(Resume.created_at),
        )
        .where(own(Resume))
        .group_by(Resume.profile_id)
    ).all()
    profile_names = {pf.id: pf.name for pf in db.scalars(select(Profile).where(Profile.owner_id == user.id)).all()}
    profile_rows = []
    for pid, n, tok, cst, ats, last in prow:
        if pid is None:
            name = "Pasted text (no profile)"
        else:
            name = profile_names.get(pid, f"Deleted profile #{pid}")
        profile_rows.append({
            "name": name, "is_profile": pid is not None,
            "resumes": n, "tokens": int(tok), "cost": float(cst),
            "avg_ats": round(float(ats)) if ats else None,
            "last": last,
        })
    profile_rows.sort(key=lambda r: r["resumes"], reverse=True)

    # ---- Itemized ledger (newest first, capped) --------------------------
    items = []
    for r in db.scalars(select(Resume).where(own(Resume))).all():
        items.append({"at": r.created_at, "kind": "Resume", "label": r.title,
                      "model": r.model, "tokens": (r.input_tokens or 0) + (r.output_tokens or 0),
                      "cost": r.cost or 0, "url": f"/resumes/{r.id}", "extra": f"ATS {int(r.ats_score)}%" if r.ats_score else ""})
    for t in db.scalars(select(Template).where(own(Template))).all():
        items.append({"at": t.created_at, "kind": "Template", "label": t.name,
                      "model": t.model, "tokens": (t.input_tokens or 0) + (t.output_tokens or 0),
                      "cost": t.cost or 0, "url": f"/templates/{t.id}", "extra": ""})
    for p in db.scalars(select(Profile).where(own(Profile))).all():
        items.append({"at": p.created_at, "kind": "Profile", "label": p.name,
                      "model": p.model, "tokens": (p.input_tokens or 0) + (p.output_tokens or 0),
                      "cost": p.cost or 0, "url": f"/profiles/{p.id}", "extra": ""})
    _event_kind_labels = {
        "answers": ("Answers", "Application answers"),
        "cover_letter": ("Cover letter", "Cover letter draft"),
    }
    for e in db.scalars(select(UsageEvent).where(own(UsageEvent))).all():
        kind_label, item_label = _event_kind_labels.get(e.kind, ("Other", e.kind))
        items.append({"at": e.created_at, "kind": kind_label, "label": item_label,
                      "model": e.model, "tokens": (e.input_tokens or 0) + (e.output_tokens or 0),
                      "cost": e.cost or 0, "url": "", "extra": ""})
    items.sort(key=lambda x: x["at"] or 0, reverse=True)
    truncated = len(items) > 100
    items = items[:100]
    for it in items:
        it["model_label"] = _labels.get(it["model"], it["model"] or "—")

    return render(
        request,
        "settings_usage.html",
        user=user,
        kpis=kpis,
        split=split,
        series=series,
        model_rows=model_rows,
        profile_rows=profile_rows,
        items=items,
        truncated=truncated,
        label=label,
        range_key=range_key,
        date=date if range_key == "day" else "",
    )
