"""Admin panel: users (permissions) and analytics (AI usage, per-user activity)."""
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from .. import config
from ..database import get_db
from ..deps import render, require_admin
from ..models import Profile, Resume, Template, UsageEvent, User
from ..security import hash_password
from ..log import get_logger

log = get_logger("admin")

router = APIRouter(prefix="/admin")


def _window(range_key: str, date_str: str):
    """Resolve a period selector to (start_dt, end_dt, day_list, label, range_key)."""
    today = datetime.now(timezone.utc).date()
    one = timedelta(days=1)

    if range_key == "day" and date_str:
        try:
            d = datetime.strptime(date_str, "%Y-%m-%d").date()
            start_d, end_d, label = d, d + one, d.strftime("%b %d, %Y")
        except ValueError:
            range_key, start_d, end_d, label = "7d", today - timedelta(days=6), today + one, "Last 7 days"
    elif range_key == "today":
        start_d, end_d, label = today, today + one, "Today"
    elif range_key == "yesterday":
        start_d, end_d, label = today - one, today, "Yesterday"
    elif range_key == "30d":
        start_d, end_d, label = today - timedelta(days=29), today + one, "Last 30 days"
    else:
        range_key, start_d, end_d, label = "7d", today - timedelta(days=6), today + one, "Last 7 days"

    days = []
    d = start_d
    while d < end_d:
        days.append(d.isoformat())
        d += one
    start = datetime(start_d.year, start_d.month, start_d.day, tzinfo=timezone.utc)
    end = datetime(end_d.year, end_d.month, end_d.day, tzinfo=timezone.utc)
    return start, end, days, label, range_key


def _in_window(col, start, end):
    return (col >= start) & (col < end)


@router.get("/analytics")
def analytics(
    request: Request,
    range: str = "7d",
    date: str = "",
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    start, end, days, label, range_key = _window(range.strip(), date.strip())

    # ---- Daily series (resumes count, tokens, cost) --------------------------
    day_col = func.date(Resume.created_at)
    rows = db.execute(
        select(
            day_col,
            func.count(),
            func.coalesce(func.sum(Resume.input_tokens + Resume.output_tokens), 0),
            func.coalesce(func.sum(Resume.cost), 0.0),
        )
        .where(_in_window(Resume.created_at, start, end))
        .group_by(day_col)
    ).all()
    by_day = {str(r[0])[:10]: r for r in rows}

    # Cost per day across ALL AI activity (tailoring + templates + profiles + answers).
    def _day_cost(model_cls):
        dcol = func.date(model_cls.created_at)
        return db.execute(
            select(dcol, func.coalesce(func.sum(model_cls.cost), 0.0))
            .where(_in_window(model_cls.created_at, start, end))
            .group_by(dcol)
        ).all()

    cost_by_day: dict[str, float] = {}
    for model_cls in (Resume, Template, Profile, UsageEvent):
        for d, cst in _day_cost(model_cls):
            k = str(d)[:10]
            cost_by_day[k] = cost_by_day.get(k, 0.0) + float(cst or 0)

    series = {
        "days": days,
        "resumes": [by_day.get(d, (0, 0, 0, 0))[1] for d in days],
        "tokens": [int(by_day.get(d, (0, 0, 0, 0))[2] or 0) for d in days],
        "cost": [round(cost_by_day.get(d, 0.0), 4) for d in days],
    }

    # ---- Per-user aggregates -------------------------------------------------
    ats_expr = func.avg(case((Resume.ats_score > 0, Resume.ats_score)))
    r_rows = db.execute(
        select(
            Resume.owner_id,
            func.count(),
            func.coalesce(func.sum(Resume.input_tokens), 0),
            func.coalesce(func.sum(Resume.output_tokens), 0),
            func.coalesce(func.sum(Resume.cost), 0.0),
            func.avg(Resume.gen_seconds),
            ats_expr,
        )
        .where(_in_window(Resume.created_at, start, end))
        .group_by(Resume.owner_id)
    ).all()

    def _counts(model):
        return db.execute(
            select(
                model.owner_id,
                func.count(),
                func.coalesce(func.sum(model.input_tokens + model.output_tokens), 0),
                func.coalesce(func.sum(model.cost), 0.0),
            )
            .where(_in_window(model.created_at, start, end))
            .group_by(model.owner_id)
        ).all()

    t_rows, p_rows, a_rows = _counts(Template), _counts(Profile), _counts(UsageEvent)

    per_user: dict[int, dict] = {}

    def _u(uid):
        return per_user.setdefault(uid, {
            "resumes": 0, "in_tok": 0, "out_tok": 0, "cost": 0.0,
            "avg_secs": None, "avg_ats": None, "templates": 0, "profiles": 0,
            "answers": 0,
        })

    for uid, n, i, o, cst, secs, ats in r_rows:
        u = _u(uid)
        u.update(resumes=n, in_tok=int(i), out_tok=int(o), cost=float(cst),
                 avg_secs=round(float(secs), 1) if secs else None,
                 avg_ats=round(float(ats)) if ats else None)
    for uid, n, tok, cst in t_rows:
        u = _u(uid); u["templates"] = n; u["cost"] += float(cst)
        u["in_tok"] += int(tok)  # combined tokens for the row total
    for uid, n, tok, cst in p_rows:
        u = _u(uid); u["profiles"] = n; u["cost"] += float(cst)
        u["in_tok"] += int(tok)
    for uid, n, tok, cst in a_rows:
        u = _u(uid); u["answers"] = n; u["cost"] += float(cst)
        u["in_tok"] += int(tok)

    emails = dict(db.execute(select(User.id, User.email).where(User.id.in_(per_user.keys()))).all()) if per_user else {}
    user_rows = sorted(
        [{"email": emails.get(uid, f"#{uid}"), **vals} for uid, vals in per_user.items()],
        key=lambda r: r["cost"], reverse=True,
    )

    # ---- KPIs + AI-spend split ----------------------------------------------
    def _tot(model):
        n, tok, cst = db.execute(
            select(
                func.count(),
                func.coalesce(func.sum(model.input_tokens + model.output_tokens), 0),
                func.coalesce(func.sum(model.cost), 0.0),
            ).where(_in_window(model.created_at, start, end))
        ).one()
        return {"count": n, "tokens": int(tok), "cost": float(cst)}

    tot_r, tot_t, tot_p = _tot(Resume), _tot(Template), _tot(Profile)

    def _tot_events(kind):
        n, tok, cst = db.execute(
            select(func.count(), func.coalesce(func.sum(UsageEvent.input_tokens + UsageEvent.output_tokens), 0),
                   func.coalesce(func.sum(UsageEvent.cost), 0.0))
            .where(_in_window(UsageEvent.created_at, start, end), UsageEvent.kind == kind)
        ).one()
        return {"count": n, "tokens": int(tok), "cost": float(cst)}

    tot_a = _tot_events("answers")
    tot_cl = _tot_events("cover_letter")
    active_users = len(per_user)
    total_users = db.scalar(select(func.count()).select_from(User)) or 0
    avg_secs = db.scalar(select(func.avg(Resume.gen_seconds)).where(_in_window(Resume.created_at, start, end)))
    avg_ats = db.scalar(select(ats_expr).where(_in_window(Resume.created_at, start, end)))
    in_tok, out_tok = db.execute(
        select(
            func.coalesce(func.sum(Resume.input_tokens), 0),
            func.coalesce(func.sum(Resume.output_tokens), 0),
        ).where(_in_window(Resume.created_at, start, end))
    ).one()

    kpis = {
        "resumes": tot_r["count"],
        "tokens": tot_r["tokens"] + tot_t["tokens"] + tot_p["tokens"] + tot_a["tokens"] + tot_cl["tokens"],
        "in_tok": int(in_tok),
        "out_tok": int(out_tok),
        "cost": tot_r["cost"] + tot_t["cost"] + tot_p["cost"] + tot_a["cost"] + tot_cl["cost"],
        "active_users": active_users,
        "total_users": total_users,
        "avg_secs": round(float(avg_secs), 1) if avg_secs else None,
        "avg_ats": round(float(avg_ats)) if avg_ats else None,
        # Per-resume unit economics (tailoring only).
        "avg_cost_resume": (tot_r["cost"] / tot_r["count"]) if tot_r["count"] else None,
        "avg_tok_resume": (tot_r["tokens"] // tot_r["count"]) if tot_r["count"] else None,
    }
    split = {"Tailoring": tot_r, "Templates": tot_t, "Profiles": tot_p, "Answers": tot_a, "Cover letters": tot_cl}

    # ---- Usage by model --------------------------------------------------
    def _by_model(model_cls, event_kind=None):
        stmt = select(
            model_cls.model,
            func.count(),
            func.coalesce(func.sum(model_cls.input_tokens + model_cls.output_tokens), 0),
            func.coalesce(func.sum(model_cls.cost), 0.0),
        ).where(_in_window(model_cls.created_at, start, end))
        if event_kind is not None:
            stmt = stmt.where(model_cls.kind == event_kind)
        return db.execute(stmt.group_by(model_cls.model)).all()

    model_agg: dict[str, dict] = {}
    for kind, mrows in (("resumes", _by_model(Resume)), ("templates", _by_model(Template)),
                        ("profiles", _by_model(Profile)), ("answers", _by_model(UsageEvent, "answers")),
                        ("cover_letters", _by_model(UsageEvent, "cover_letter"))):
        for mkey, n, tok, cst in mrows:
            k = (mkey or "").strip() or "unknown"
            m = model_agg.setdefault(k, {"resumes": 0, "templates": 0, "profiles": 0, "answers": 0, "cover_letters": 0, "tokens": 0, "cost": 0.0})
            m[kind] += n
            m["tokens"] += int(tok)
            m["cost"] += float(cst)
    _labels = {o["key"]: o["label"] for o in config.LLM_OPTIONS}
    model_rows = sorted(
        [{"key": k, "label": _labels.get(k, "Unknown (older data)" if k == "unknown" else k), **v}
         for k, v in model_agg.items()],
        key=lambda r: r["cost"], reverse=True,
    )

    return render(
        request,
        "admin_analytics.html",
        user=admin,
        series=series,
        kpis=kpis,
        split=split,
        user_rows=user_rows,
        model_rows=model_rows,
        label=label,
        range_key=range_key,
        date=date if range_key == "day" else "",
    )


@router.get("/users")
def users_panel(
    request: Request,
    q: str = "",
    msg: str = "",
    error: str = "",
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    stmt = select(User).order_by(User.created_at.desc())
    if q.strip():
        stmt = stmt.where(User.email.ilike(f"%{q.strip()}%"))
    users = db.scalars(stmt).all()

    # Per-user tailored-resume and profile counts.
    user_ids = [u.id for u in users]
    resume_counts, profile_counts = {}, {}
    if user_ids:
        rows = db.execute(
            select(Resume.owner_id, func.count())
            .where(Resume.owner_id.in_(user_ids))
            .group_by(Resume.owner_id)
        ).all()
        resume_counts = {owner_id: count for owner_id, count in rows}
        rows = db.execute(
            select(Profile.owner_id, func.count())
            .where(Profile.owner_id.in_(user_ids))
            .group_by(Profile.owner_id)
        ).all()
        profile_counts = {owner_id: count for owner_id, count in rows}

    return render(
        request,
        "admin_users.html",
        user=admin,
        users=users,
        q=q,
        resume_counts=resume_counts,
        profile_counts=profile_counts,
        total_tailored=sum(resume_counts.values()),
        msg=msg,
        error=error,
    )


@router.post("/users/{user_id}/toggle")
def toggle_allowed(
    user_id: int,
    q: str = Form(""),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    target = db.get(User, user_id)
    # Don't toggle admins (they're always allowed) or a missing user.
    if target and not target.is_admin:
        target.is_allowed = not target.is_allowed
        db.commit()
        log.info("admin=%s set is_allowed=%s for user=%s", admin.email, target.is_allowed, target.email)
    suffix = f"?{urlencode({'q': q})}" if q.strip() else ""
    return RedirectResponse(f"/admin/users{suffix}", status_code=303)


@router.post("/users/{user_id}/toggle-extension")
def toggle_extension(
    user_id: int,
    q: str = Form(""),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Grant/revoke this user's access to the browser extension API (default off)."""
    target = db.get(User, user_id)
    if target:
        target.extension_enabled = not target.extension_enabled
        db.commit()
        log.info("admin=%s set extension_enabled=%s for user=%s", admin.email, target.extension_enabled, target.email)
    suffix = f"?{urlencode({'q': q})}" if q.strip() else ""
    return RedirectResponse(f"/admin/users{suffix}", status_code=303)


@router.post("/users/{user_id}/reset-templates")
def reset_template_count(
    user_id: int,
    q: str = Form(""),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    target = db.get(User, user_id)
    if target:
        target.template_count = 0
        db.commit()
    suffix = f"?{urlencode({'q': q})}" if q.strip() else ""
    return RedirectResponse(f"/admin/users{suffix}", status_code=303)


@router.post("/users/{user_id}/reset-password")
def reset_password(
    user_id: int,
    password: str = Form(...),
    q: str = Form(""),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Set a specific (non-admin) user's password to a value the admin chooses."""
    target = db.get(User, user_id)
    params: dict = {}
    if q.strip():
        params["q"] = q.strip()

    if not target or target.is_admin:
        params["error"] = "That account's password can't be reset here."
    elif len(password) < 8:
        params["error"] = "Password must be at least 8 characters."
    else:
        target.password_hash = hash_password(password)
        db.commit()
        log.info("admin=%s reset password for user=%s", admin.email, target.email)
        params["msg"] = f"Password updated for {target.email}."

    suffix = f"?{urlencode(params)}" if params else ""
    return RedirectResponse(f"/admin/users{suffix}", status_code=303)
