"""Tailor a resume from a source resume + job description, and download as PDF."""
import json
import time
from datetime import datetime, timedelta, timezone
from math import ceil
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

PAGE_SIZE = 10

from .. import config, font_themes, llm
from ..database import get_db
from ..default_layout import COVER_LETTER_CSS, COVER_LETTER_HTML, DEFAULT_CSS, DEFAULT_HTML
from ..deps import render, require_allowed
from ..models import Answer, Profile, Resume, Template, UsageEvent, User
from ..onepage import fit_one_page, scale_css
from ..pdf import render_html, render_pdf
from ..precheck import detect_email_application, run_precheck
from ..validation import INVALID_RESUME_MSG, valid_resume_text
from ..log import get_logger

log = get_logger("resumes")
from .profiles import create_profile, owned_profiles

router = APIRouter(prefix="/resumes")


def _user_templates(db: Session, user: User):
    """Templates selectable when tailoring — the user's own only (admins too)."""
    stmt = select(Template).where(Template.owner_id == user.id)
    return db.scalars(stmt.order_by(Template.created_at.desc())).all()


def _get_owned(db: Session, resume_id: int, user: User) -> Resume:
    r = db.get(Resume, resume_id)
    if not r or r.owner_id != user.id:
        raise HTTPException(status_code=404, detail="Resume not found")
    return r


def _resolve_template(db: Session, user: User, template_id: int | None) -> tuple[str, str, str]:
    """The (html, css, font_theme) for a template id, or the built-in default."""
    if template_id:
        tpl = db.get(Template, template_id)
        if tpl and tpl.owner_id == user.id:
            return tpl.html, tpl.css, tpl.font_theme or ""
    return DEFAULT_HTML, DEFAULT_CSS, ""


def _layout_for(db: Session, r: Resume, user: User) -> tuple[str, str, str]:
    """The template (html, css, font_theme) a resume renders into, or built-in."""
    html, css, font_theme = _resolve_template(db, user, r.template_id)
    if r.one_page and r.one_page_scale != 1.0:
        # Beta one-page mode renders through the SAME template as any other
        # resume — it only shrinks the already-resolved CSS's font/spacing by
        # the factor fit_one_page() resolved at generation time. Never
        # touches @page margins (in-unit, untouched by scale_css).
        css = scale_css(css, r.one_page_scale)
    return html, css, font_theme




def _generate_resume(
    db: Session,
    user: User,
    source_resume: str,
    jd: str,
    main_stack: str,
    template_id: str,
    model: str = "",
    extra_instructions: str = "",
    skills_in_heading: bool = False,
    profile_id: int | None = None,
    one_page: bool = False,
) -> Resume:
    """Run the tailoring LLM call, persist the resume, and return it. Raises on failure.

    `one_page` (beta) uses a lean-content prompt (llm.tailor_resume_one_page)
    followed by a deterministic render-fit pass (app.onepage.fit_one_page)
    that guarantees exactly one page by shrinking font/spacing (and, only as
    a last resort, trimming bullets down to a 3-per-role floor) — never by
    re-billing the model. Renders through the SAME template as any other
    resume (see _layout_for) — one_page does not change template selection.
    """
    t0 = time.perf_counter()
    tpl_id = int(template_id) if template_id.strip().isdigit() else None
    one_page_scale = 1.0
    if one_page:
        # Fixed to the top model regardless of the form's model dropdown —
        # never surfaced in the UI; see config.LLM_ONE_PAGE_KEY.
        result = llm.tailor_resume_one_page(
            source_resume, jd, main_stack,
            model=config.LLM_ONE_PAGE_KEY, extra_instructions=extra_instructions,
        )
        html, css, font_theme = _resolve_template(db, user, tpl_id)
        one_page_scale, data, pages_used = fit_one_page(html, css, result["resume"], font_theme)
        if pages_used > 1:
            log.warning("one-page fit fell back to %d pages user=%s", pages_used, user.email)
    else:
        result = llm.tailor_resume(
            source_resume,
            jd,
            main_stack,
            model=model or None,
            extra_instructions=extra_instructions,
            skills_in_heading=skills_in_heading,
        )
        data = result["resume"]
    gen_seconds = round(time.perf_counter() - t0, 1)

    in_tok = int(result.get("input_tokens") or 0)
    out_tok = int(result.get("output_tokens") or 0)
    cost = float(result.get("cost") or 0.0)
    name = (data.get("name") or "Resume").strip()
    role = (data.get("title") or "").strip()
    title = f"{name} - {role}" if role else name  # History title stays clean

    # Fold the top-5 heading skills into the resume's `title` so they render in
    # EVERY template (custom templates only reference resume.title, not the
    # separate headline_skills field). Done after the History title is computed.
    # Skipped for one-page mode — that title line has no room to spare.
    if not one_page:
        hs = [s for s in (data.get("headline_skills") or []) if s and s.strip()]
        if hs and role:
            data["title"] = f"{role} - {', '.join(hs)}"

    r = Resume(
        owner_id=user.id,
        title=title,
        template_id=tpl_id,
        profile_id=profile_id,
        data=json.dumps(data),
        source_resume=source_resume,
        jd=jd,
        main_stack=main_stack,
        extra_instructions=extra_instructions,
        target_company=result.get("company", ""),
        target_salary=result.get("salary", ""),
        gen_seconds=gen_seconds,
        ats_score=float(result.get("ats_score") or 0),
        model=config.llm_option(config.LLM_ONE_PAGE_KEY if one_page else (model or config.LLM_DEFAULT_KEY))["key"],
        input_tokens=in_tok,
        output_tokens=out_tok,
        cost=cost,
        one_page=one_page,
        one_page_scale=one_page_scale,
    )
    db.add(r)
    db.commit()
    # Cumulative per-user totals — persist even if this resume is later deleted.
    # Done as an explicit UPDATE by id (not an attribute set) so it's reliable
    # even when this runs inside the streaming generator's session context.
    if in_tok or out_tok or cost:
        db.execute(
            update(User)
            .where(User.id == user.id)
            .values(
                input_tokens=User.input_tokens + in_tok,
                output_tokens=User.output_tokens + out_tok,
                cost=User.cost + cost,
            )
        )
        db.commit()
    return r


def _parse_date(value: str):
    """Parse a YYYY-MM-DD string to a UTC datetime, or None if blank/invalid."""
    try:
        return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


@router.get("")
def list_resumes(
    request: Request,
    q: str = "",
    page: int = 1,
    partial: int = 0,
    date: str = "",
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    q = q.strip()
    date = date.strip()
    base = select(Resume).where(Resume.owner_id == user.id)
    if q:
        like = f"%{q}%"
        base = base.where(
            or_(
                Resume.target_company.ilike(like),
                Resume.jd.ilike(like),
                Resume.title.ilike(like),
            )
        )

    # Filter to a single calendar day.
    day = _parse_date(date)
    if day is not None:
        base = base.where(Resume.created_at >= day, Resume.created_at < day + timedelta(days=1))
    else:
        date = ""

    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    pages = max(1, ceil(total / PAGE_SIZE))
    page = min(max(1, page), pages)

    rows = db.scalars(
        base.order_by(Resume.created_at.desc())
        .limit(PAGE_SIZE)
        .offset((page - 1) * PAGE_SIZE)
    ).all()

    # Encoded filter string for pager links (everything except page).
    filt = {k: v for k, v in (("q", q), ("date", date)) if v}
    filter_qs = ("&" + urlencode(filt)) if filt else ""

    # AJAX live-search requests just the results fragment.
    template = "resumes_results.html" if partial else "resumes_list.html"
    return render(
        request,
        template,
        user=user,
        resumes=rows,
        q=q,
        page=page,
        pages=pages,
        total=total,
        date=date,
        filter_qs=filter_qs,
    )


@router.get("/new")
def new_resume(request: Request, user: User = Depends(require_allowed), db: Session = Depends(get_db)):
    templates = _user_templates(db, user)

    # Default the source input to the most recent profile if the user has any
    # (they can switch back to pasting text). Persistence of a specific choice is
    # handled client-side via localStorage.
    profiles = owned_profiles(db, user)
    default_mode = f"profile:{profiles[0].id}" if profiles else "text"

    # Which template each profile was most recently tailored with — so picking
    # a profile (here, or client-side when changing the dropdown) auto-selects
    # the template that goes with it. Ordered profile_id then created_at desc,
    # so the FIRST row seen per profile_id is its most recent one.
    rows = db.execute(
        select(Resume.profile_id, Resume.template_id)
        .where(Resume.owner_id == user.id, Resume.profile_id.is_not(None), Resume.template_id.is_not(None))
        .order_by(Resume.profile_id, Resume.created_at.desc())
    ).all()
    profile_templates: dict[int, int] = {}
    for pid, tid in rows:
        profile_templates.setdefault(pid, tid)

    # Pre-select a template for the initial source row: the default profile's
    # own last-used template when it has one, else the account's most recent
    # template overall (fall back to the built-in layout).
    default_profile_id = profiles[0].id if profiles else None
    last_used = profile_templates.get(default_profile_id) if default_profile_id else None
    if last_used is None:
        last_used = db.scalar(
            select(Resume.template_id)
            .where(Resume.owner_id == user.id, Resume.template_id.is_not(None))
            .order_by(Resume.created_at.desc())
            .limit(1)
        )
    selected = str(last_used) if last_used and any(t.id == last_used for t in templates) else ""

    # Remember the model the user last picked, same pattern as the template
    # memory above — the one-page mode's fixed model doesn't count, since
    # that was never really a dropdown choice.
    last_model = db.scalar(
        select(Resume.model)
        .where(Resume.owner_id == user.id, Resume.model.is_not(None), Resume.model != "", Resume.one_page.is_(False))
        .order_by(Resume.created_at.desc())
        .limit(1)
    )
    valid_model_keys = {opt["key"] for opt in config.LLM_OPTIONS}
    model_selected = last_model if last_model in valid_model_keys else config.LLM_DEFAULT_KEY

    return render(
        request,
        "resume_new.html",
        user=user,
        jd="",
        templates=templates,
        profiles=profiles,
        profile_templates=profile_templates,
        available=llm.is_available(),
        llm_options=config.LLM_OPTIONS,
        model_selected=model_selected,
        precheck_enabled=user.precheck_enabled,
        sources=[{"source": "", "template_id": selected, "mode": default_mode, "name": "", "save": False}],
    )


def _get(lst: list[str], i: int) -> str:
    return ((lst[i] if lst and i < len(lst) else "") or "")


def _source_entries(source_resume, template_id, profile_id, save_profile, profile_name) -> list[dict]:
    """Per-source entries aligned by index. A block counts if it has pasted text
    OR a chosen profile."""
    n = max(len(source_resume or []), len(profile_id or []), len(template_id or []))
    entries = []
    for i in range(n):
        pid = _get(profile_id, i).strip()
        text = _get(source_resume, i).strip()
        if not pid and not text:
            continue
        entries.append({
            "text": text,
            "tpl": _get(template_id, i).strip(),
            "profile_id": pid,
            "save": _get(save_profile, i).strip() == "1",
            "name": _get(profile_name, i).strip(),
        })
    return entries


def _resolve_source(db: Session, user: User, entry: dict) -> str:
    """The source resume text for an entry — from its profile, or pasted text."""
    pid = entry["profile_id"]
    if pid.isdigit():
        p = db.get(Profile, int(pid))
        if p and p.owner_id == user.id:
            return llm.profile_to_text(json.loads(p.data))
    return entry["text"]


def _result_url(ids: list[int]) -> str:
    """One resume -> its detail page; several -> the side-by-side batch view."""
    if len(ids) == 1:
        return f"/resumes/{ids[0]}"
    return "/resumes/batch?ids=" + ",".join(str(i) for i in ids)


def _sources_ctx(source_resume, template_id, profile_id, save_profile, profile_name) -> list[dict]:
    """Rebuild the per-source form context (used to repopulate on error)."""
    n = max(len(source_resume or []), len(profile_id or []), len(template_id or []))
    ctx = []
    for i in range(n):
        pid = _get(profile_id, i).strip()
        ctx.append({
            "source": _get(source_resume, i),
            "template_id": _get(template_id, i),
            "mode": ("profile:" + pid) if pid else "text",
            "name": _get(profile_name, i),
            "save": _get(save_profile, i).strip() == "1",
        })
    return ctx or [{"source": "", "template_id": "", "mode": "text", "name": "", "save": False}]


@router.post("")
def create_resume(
    request: Request,
    jd: str = Form(...),
    extra: str = Form(""),
    model: str = Form(config.LLM_DEFAULT_KEY),
    source_resume: list[str] = Form([]),
    template_id: list[str] = Form([]),
    profile_id: list[str] = Form([]),
    save_profile: list[str] = Form([]),
    profile_name: list[str] = Form([]),
    one_page: bool = Form(False),
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    jd, extra = jd.strip(), extra.strip()
    entries = _source_entries(source_resume, template_id, profile_id, save_profile, profile_name)

    def back(error: str):
        return render(
            request,
            "resume_new.html",
            user=user,
            templates=_user_templates(db, user),
            profiles=owned_profiles(db, user),
            available=llm.is_available(),
            llm_options=config.LLM_OPTIONS,
            model_selected=model,
            error=error,
            jd=jd,
            extra=extra,
            precheck_enabled=user.precheck_enabled,
            sources=_sources_ctx(source_resume, template_id, profile_id, save_profile, profile_name),
        )

    if not entries or not jd:
        return back("Add at least one source (paste a resume or pick a profile) and the job description.")
    for i, e in enumerate(entries, 1):
        if not e["profile_id"] and not valid_resume_text(e["text"]):
            return back(f"Source {i}: {INVALID_RESUME_MSG}")
    if not llm.is_available():
        return back("No API key configured — set the provider's API key to generate.")

    ids = []
    try:
        for e in entries:  # each source tailored independently
            if e["save"] and e["text"] and not e["profile_id"]:
                create_profile(db, user, e["name"], e["text"])
            src = _resolve_source(db, user, e)
            if not src.strip():
                continue
            pid = int(e["profile_id"]) if e["profile_id"].isdigit() else None
            r = _generate_resume(db, user, src, jd, "", e["tpl"], model, extra, user.skills_in_heading, pid, one_page)
            ids.append(r.id)
    except Exception as exc:  # noqa: BLE001
        return back(f"Generation failed: {exc}")
    return RedirectResponse(_result_url(ids), status_code=303)


@router.post("/stream")
def create_resume_stream(
    jd: str = Form(...),
    extra: str = Form(""),
    model: str = Form(config.LLM_DEFAULT_KEY),
    source_resume: list[str] = Form([]),
    template_id: list[str] = Form([]),
    profile_id: list[str] = Form([]),
    save_profile: list[str] = Form([]),
    profile_name: list[str] = Form([]),
    one_page: bool = Form(False),
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    """AJAX generation: stream NDJSON progress, ending with a URL.

    Each source is tailored to the shared JD independently (separate calls, no
    cross-influence). A source can be pasted text or a saved profile. One source
    -> its detail page; many -> the batch view.
    """
    jd_t, extra = jd.strip(), extra.strip()
    entries = _source_entries(source_resume, template_id, profile_id, save_profile, profile_name)

    def line(stage: str, **fields) -> str:
        return json.dumps({"stage": stage, **fields}) + "\n"

    def _known_profile_names() -> set[str]:
        names = set()
        for pf in owned_profiles(db, user):
            if pf.name:
                names.add(pf.name.strip().lower())
            try:
                n = (json.loads(pf.data).get("name") or "").strip()
            except (ValueError, TypeError):
                n = ""
            if n:
                names.add(n.lower())
        return names

    def gen():
        if not entries or not jd_t:
            yield line("error", message="Add at least one source (paste a resume or pick a profile) and the job description.")
            return
        for i, e in enumerate(entries, 1):
            if not e["profile_id"] and not valid_resume_text(e["text"]):
                yield line("error", message=f"Source {i}: {INVALID_RESUME_MSG}")
                return
        if not llm.is_available():
            yield line("error", message="No API key configured — set the provider's API key to generate.")
            return

        total = len(entries)
        log.info("generate start user=%s sources=%d model=%s jd_len=%d",
                 user.email, total, model, len(jd_t))
        yield line("status", step="Analyzing inputs…")
        ids = []
        known_names = _known_profile_names()
        new_people, seen_new = [], set()
        for i, e in enumerate(entries, 1):
            try:
                if e["save"] and e["text"] and not e["profile_id"]:
                    yield line("status", step=(f"Saving profile {i}…"))
                    create_profile(db, user, e["name"], e["text"])
                src = _resolve_source(db, user, e)
                if not src.strip():
                    continue
                yield line("status", step=(f"Tailoring resume {i} of {total}…" if total > 1 else "Tailoring your resume…"))
                pid = int(e["profile_id"]) if e["profile_id"].isdigit() else None
                r = _generate_resume(db, user, src, jd_t, "", e["tpl"], model, extra, user.skills_in_heading, pid, one_page)
                # Pasted text for a person with no profile yet -> offer to save one.
                if not e["profile_id"] and not e["save"]:
                    nm = (json.loads(r.data).get("name") or "").strip()
                    if nm and nm.lower() not in known_names and nm.lower() not in seen_new:
                        seen_new.add(nm.lower())
                        new_people.append({"index": i - 1, "name": nm, "resume_id": r.id})
            except Exception as exc:  # noqa: BLE001
                log.exception("generate FAILED user=%s source=%d/%d model=%s", user.email, i, total, model)
                yield line("error", message=f"Generation failed on source {i}: {exc}")
                return
            log.info("generate ok user=%s source=%d/%d resume_id=%s ats=%s cost=$%.4f secs=%s",
                     user.email, i, total, r.id, int(r.ats_score or 0), r.cost or 0, r.gen_seconds)
            ids.append(r.id)

        log.info("generate done user=%s resumes=%s new_people=%d", user.email, ids, len(new_people))
        yield line("done", url=_result_url(ids), new_people=new_people)

    return StreamingResponse(
        gen(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _prior_companies(db: Session, user: User, profile_id: int | None = None) -> list[dict]:
    """This user's previously-applied companies with a count and latest date.

    Scoped to one profile when given. An account can hold multiple profiles
    (different candidates/personas), so one profile's application history
    must never bleed into another's duplicate-company warnings.
    """
    stmt = select(
        Resume.target_company,
        func.count(),
        func.max(Resume.created_at),
    ).where(Resume.owner_id == user.id, Resume.target_company != "")
    if profile_id is not None:
        stmt = stmt.where(Resume.profile_id == profile_id)
    rows = db.execute(stmt.group_by(Resume.target_company)).all()
    out = []
    for name, count, last in rows:
        if name and name.strip():
            out.append({
                "name": name.strip(),
                "count": count,
                "date": last.strftime("%b %d, %Y") if last else "",
            })
    return out


@router.post("/precheck")
def precheck_route(
    jd: str = Form(""),
    profile_id: list[str] = Form([]),
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    """Zero-token, pre-generation checks over the JD (duplicates, language, region).

    Duplicate-company history is scoped per selected profile (a form can
    tailor several profiles against the same JD at once) — see _prior_companies.
    Pasted text with no profile has no persistent identity to scope by, so it
    falls back to the whole account (this account's un-profiled history).
    """
    pids = sorted({int(p) for p in profile_id if p.strip().isdigit()})
    if pids:
        prof_names = {
            p.id: p.name
            for p in db.query(Profile).filter(Profile.id.in_(pids), Profile.owner_id == user.id).all()
        }
        merged: dict[str, dict] = {}
        for pid in pids:
            for item in _prior_companies(db, user, pid):
                key = item["name"].strip().lower()
                entry = dict(item)
                if len(pids) > 1:
                    entry["profile"] = prof_names.get(pid, "")
                if key not in merged or entry["count"] > merged[key]["count"]:
                    merged[key] = entry
        prior = list(merged.values())
    else:
        prior = _prior_companies(db, user)
    result = run_precheck(jd, prior)
    return JSONResponse(result)


@router.post("/answers")
def answer_questions_route(
    ids: str = Form(""),
    questions: str = Form(""),
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    """Draft application-form answers for one or more resumes from JD + resume."""
    q = questions.strip()
    if not q:
        return JSONResponse({"error": "Please paste at least one question."}, status_code=400)
    if not llm.is_available():
        return JSONResponse({"error": "No Anthropic API key configured."}, status_code=400)

    want = [int(x) for x in ids.split(",") if x.strip().isdigit()]
    results = []
    in_tok = out_tok = 0
    cost = 0.0
    for i in want:
        r = db.get(Resume, i)
        if not r or r.owner_id != user.id:
            continue
        try:
            data = json.loads(r.data)
            res = llm.answer_questions(r.jd, data, q)
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": f"Failed to answer: {exc}"}, status_code=500)
        in_tok += int(res.get("input_tokens") or 0)
        out_tok += int(res.get("output_tokens") or 0)
        cost += float(res.get("cost") or 0.0)
        results.append({"resume_id": i, "name": data.get("name") or r.title, "answers": res["answers"]})

        # Save each Q&A so it can be reviewed later from the resume's page —
        # append-only, so re-asking the same question keeps a full history.
        for qa in res["answers"]:
            db.add(Answer(
                owner_id=user.id, resume_id=i,
                question=(qa.get("question") or "")[:2000],
                answer=(qa.get("answer") or "")[:4000],
            ))

    if not results:
        return JSONResponse({"error": "No resumes found."}, status_code=404)
    db.commit()
    log.info("answers ok user=%s resumes=%d questions~%d tokens=%d/%d cost=$%.4f",
             user.email, len(results), q.count(chr(10)) + 1, in_tok, out_tok, cost)

    # Roll the cost of answering into the user's cumulative totals, and record a
    # timestamped usage event so period analytics can count answer spend too.
    if in_tok or out_tok:
        db.add(UsageEvent(
            owner_id=user.id, kind="answers",
            model=config.llm_option(config.LLM_CHEAP_KEY)["key"],
            input_tokens=in_tok, output_tokens=out_tok, cost=cost,
        ))
        db.execute(
            update(User)
            .where(User.id == user.id)
            .values(
                input_tokens=User.input_tokens + in_tok,
                output_tokens=User.output_tokens + out_tok,
                cost=User.cost + cost,
            )
        )
        db.commit()

    return JSONResponse(
        {"results": results, "cost": round(cost, 4), "input_tokens": in_tok, "output_tokens": out_tok}
    )


@router.post("/{resume_id}/cover-letter")
def generate_cover_letter_route(
    resume_id: int,
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    """Draft a cover letter from this resume + its JD, and save it."""
    r = _get_owned(db, resume_id, user)
    if not llm.is_available():
        return JSONResponse({"error": "No API key configured."}, status_code=400)
    try:
        data = json.loads(r.data)
        res = llm.generate_cover_letter(r.jd, data)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": f"Failed to generate: {exc}"}, status_code=500)

    paragraphs = res["paragraphs"]
    r.cover_letter = "\n\n".join(paragraphs)
    in_tok, out_tok, cost = int(res.get("input_tokens") or 0), int(res.get("output_tokens") or 0), float(res.get("cost") or 0.0)
    if in_tok or out_tok:
        db.add(UsageEvent(
            owner_id=user.id, kind="cover_letter",
            model=config.llm_option(config.LLM_COVERLETTER_KEY)["key"],
            input_tokens=in_tok, output_tokens=out_tok, cost=cost,
        ))
        db.execute(
            update(User).where(User.id == user.id).values(
                input_tokens=User.input_tokens + in_tok,
                output_tokens=User.output_tokens + out_tok,
                cost=User.cost + cost,
            )
        )
    db.commit()
    log.info("cover letter ok user=%s resume_id=%s tokens=%d/%d cost=$%.4f",
             user.email, r.id, in_tok, out_tok, cost)
    return JSONResponse({"letter": r.cover_letter, "cost": round(cost, 4), "input_tokens": in_tok, "output_tokens": out_tok})


@router.get("/{resume_id}/cover-letter/pdf")
def cover_letter_pdf(
    resume_id: int,
    request: Request,
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    """Download the saved cover letter as a PDF."""
    r = _get_owned(db, resume_id, user)
    if not r.cover_letter.strip():
        raise HTTPException(status_code=404, detail="No cover letter generated yet for this resume.")
    data = json.loads(r.data)
    ctx = {
        "name": data.get("name") or "",
        "contact": data.get("contact") or {},
        "date_str": datetime.now(timezone.utc).strftime("%B %d, %Y"),
        "company": r.target_company or "",
        "paragraphs": [p for p in r.cover_letter.split("\n\n") if p.strip()],
    }
    pdf = render_pdf(COVER_LETTER_HTML, COVER_LETTER_CSS, ctx)

    # Filename: name + a differentiator (unconditionally — a cover letter only
    # makes sense per application, so it always needs to be told apart from
    # others). Follows the user's Settings choice (job title or company);
    # defaults to job title when they haven't set a preference, since a cover
    # letter specifically always benefits from some differentiator.
    import re as _re

    def _clean(text: str) -> str:
        return _re.sub(r"[^A-Za-z0-9]+", "_", text.strip()).strip("_")

    name = (data.get("name") or "Cover_Letter").strip()
    fname = _clean(name) or "Cover_Letter"
    use_company = user.filename_suffix == "company"
    suffix = _clean(r.target_company) if use_company and r.target_company.strip() else ""
    if not suffix:
        title = (data.get("title") or "").split(" - ", 1)[0]
        suffix = _clean(title)
    if suffix:
        fname = f"{fname}_{suffix}"
    disposition = "attachment" if request.query_params.get("dl") else "inline"
    return Response(
        content=pdf, media_type="application/pdf",
        headers={"Content-Disposition": f'{disposition}; filename="{fname}.pdf"'},
    )


@router.get("/batch")
def batch_view(
    request: Request,
    ids: str = "",
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    """Show several just-generated resumes side by side."""
    want = [int(x) for x in ids.split(",") if x.strip().isdigit()]
    rows = []
    for i in want:
        r = db.get(Resume, i)
        if r and r.owner_id == user.id:
            rows.append(r)
    # All sources in one submission share the same JD, so one check covers them.
    email_app = detect_email_application(rows[0].jd) if rows else None
    return render(request, "resumes_batch.html", user=user, resumes=rows, email_app=email_app)


@router.get("/{resume_id}")
def view_resume(
    resume_id: int,
    request: Request,
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    r = _get_owned(db, resume_id, user)
    try:
        data = json.loads(r.data)
    except (ValueError, TypeError):
        data = {}
    _, _, font_theme = _layout_for(db, r, user)
    # Scoped, browser-loadable theme CSS so the in-place editor uses the same font
    # as the resume's template.
    doc_font_css = font_themes.theme_css(font_theme, web=True, scope="#doc")
    saved_answers = db.scalars(
        select(Answer).where(Answer.resume_id == r.id, Answer.owner_id == user.id)
        .order_by(Answer.created_at.desc())
    ).all()
    email_app = detect_email_application(r.jd)
    return render(
        request, "resume_detail.html", user=user, resume=r, data=data,
        doc_font_css=doc_font_css, saved_answers=saved_answers, email_app=email_app,
    )


@router.post("/{resume_id}")
async def update_resume(
    resume_id: int,
    request: Request,
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    """Save edits to the tailored resume's text content (from the detail page)."""
    r = _get_owned(db, resume_id, user)
    form = await request.form()

    def g(key: str) -> str:
        return (form.get(key) or "").strip()

    def lines(key: str) -> list[str]:
        return [ln.strip() for ln in (form.get(key) or "").splitlines() if ln.strip()]

    def count(key: str) -> int:
        try:
            return int(form.get(key) or 0)
        except (TypeError, ValueError):
            return 0

    data = json.loads(r.data)
    data["name"] = g("name")
    data["title"] = g("title")
    data["contact"] = {
        "phone": g("contact_phone"),
        "email": g("contact_email"),
        "address": g("contact_address"),
        "linkedin": g("contact_linkedin"),
    }
    data["summary"] = g("summary")

    skills = []
    for i in range(count("skills_count")):
        grp, ents = g(f"skill_{i}_group"), lines(f"skill_{i}_entries")
        if grp or ents:
            skills.append({"group": grp, "entries": ents})
    data["skills"] = skills

    experience = []
    for i in range(count("exp_count")):
        if not (g(f"exp_{i}_company") or g(f"exp_{i}_role")):
            continue
        experience.append({
            "company": g(f"exp_{i}_company"),
            "role": g(f"exp_{i}_role"),
            "location": g(f"exp_{i}_location"),
            "start": g(f"exp_{i}_start"),
            "end": g(f"exp_{i}_end"),
            "bullets": lines(f"exp_{i}_bullets"),
        })
    data["experience"] = experience

    education = []
    for i in range(count("edu_count")):
        if not (g(f"edu_{i}_school") or g(f"edu_{i}_degree")):
            continue
        education.append({
            "school": g(f"edu_{i}_school"),
            "degree": g(f"edu_{i}_degree"),
            "location": g(f"edu_{i}_location"),
            "year": g(f"edu_{i}_year"),
        })
    data["education"] = education

    r.data = json.dumps(data)
    name = data["name"] or "Resume"
    role = data["title"].strip()
    r.title = f"{name} - {role}" if role else name
    db.commit()
    return RedirectResponse(f"/resumes/{r.id}?saved=1", status_code=303)


@router.post("/{resume_id}/regenerate")
def regenerate_resume(
    resume_id: int,
    extra_instructions: str = Form(""),
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    """Re-run tailoring from this resume's original source + JD, optionally with
    extra guidance for this attempt. Creates a NEW history entry (the original
    is kept, so old and new can be compared)."""
    r = _get_owned(db, resume_id, user)
    if not llm.is_available():
        return RedirectResponse(f"/resumes/{r.id}?error=noapi", status_code=303)

    extra_instructions = extra_instructions.strip()
    combined = "\n\n".join(x for x in (r.extra_instructions.strip(), extra_instructions) if x)
    try:
        new_r = _generate_resume(
            db, user, r.source_resume, r.jd, r.main_stack,
            str(r.template_id) if r.template_id else "",
            r.model, combined, user.skills_in_heading, r.profile_id, r.one_page,
        )
    except Exception:  # noqa: BLE001
        return RedirectResponse(f"/resumes/{r.id}?error=regen", status_code=303)
    return RedirectResponse(f"/resumes/{new_r.id}?regenerated=1", status_code=303)


@router.post("/{resume_id}/delete")
def delete_resume(
    resume_id: int,
    q: str = Form(""),
    page: str = Form(""),
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    r = _get_owned(db, resume_id, user)
    db.delete(r)
    db.commit()
    # Preserve the search/page the user was on (when deleting from the list).
    params = {k: v for k, v in (("q", q.strip()), ("page", page.strip())) if v}
    suffix = f"?{urlencode(params)}" if params else ""
    return RedirectResponse(f"/resumes{suffix}", status_code=303)


@router.get("/{resume_id}/preview")
def preview_html(
    resume_id: int,
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    r = _get_owned(db, resume_id, user) 
    html, css, font_theme = _layout_for(db, r, user)
    try:
        return HTMLResponse(render_html(html, css, json.loads(r.data), font_theme, web=True))
    except Exception:  # noqa: BLE001 — broken custom template: fall back to built-in
        log.exception("preview render failed resume_id=%s template_id=%s; using built-in layout", r.id, r.template_id)
        return HTMLResponse(render_html(DEFAULT_HTML, DEFAULT_CSS, json.loads(r.data), "", web=True))


def _resume_pdf_bytes_and_filename(db: Session, r: Resume, user: User) -> tuple[bytes, str]:
    """Render a resume's PDF, with a two-step fallback so it's ALWAYS
    downloadable even if a custom template/font is broken, plus the
    filename (no extension) per the user's Settings preference. Shared by
    the web download route and the extension's file-upload autofill."""
    html, css, font_theme = _layout_for(db, r, user)
    data = json.loads(r.data)

    try:
        pdf = render_pdf(html, css, data, font_theme)
    except Exception:
        # Log the real traceback (visible in Railway logs) so the cause is known —
        # e.g. missing WeasyPrint system libs (libpango/libcairo) if the deploy
        # isn't built from the Dockerfile.
        log.exception(
            "pdf render failed user=%s resume_id=%s font_theme=%s", user.email, r.id, font_theme
        )
        # Retry once without the font theme, in case a bundled font failed to load.
        try:
            pdf = render_pdf(html, css, data, "")
        except Exception:
            # Broken custom template — render with the built-in layout so the
            # resume is ALWAYS downloadable; fix the template separately.
            log.exception("pdf render failed again (no theme) user=%s resume_id=%s; using built-in layout", user.email, r.id)
            try:
                pdf = render_pdf(DEFAULT_HTML, DEFAULT_CSS, data, "")
            except Exception:
                log.exception("built-in layout render failed too user=%s resume_id=%s", user.email, r.id)
                raise HTTPException(
                    status_code=500,
                    detail="PDF generation failed on the server. Please try again shortly.",
                )

    # Filename: the candidate's name, e.g. "Kaspar_Kruus.pdf" — clean and
    # recruiter-neutral (no timestamps/version counters). A suffix is appended
    # only when the user opts in via Settings, to tell applications apart:
    # either the job title (strip any headline-skills tail folded into
    # `title`, e.g. "Role - Go, AWS" -> "Role") or the target company name.
    import re as _re

    def _clean(text: str) -> str:
        return _re.sub(r"[^A-Za-z0-9]+", "_", text.strip()).strip("_")

    name = (data.get("name") or "Resume").strip()
    fname = _clean(name) or "Resume"
    if user.filename_suffix == "title":
        suffix = _clean((data.get("title") or "").split(" - ", 1)[0])
        if suffix:
            fname = f"{fname}_{suffix}"
    elif user.filename_suffix == "company":
        suffix = _clean(r.target_company) if r.target_company.strip() else ""
        if suffix:
            fname = f"{fname}_{suffix}"

    return pdf, fname


@router.get("/{resume_id}/pdf")
def download_pdf(
    resume_id: int,
    request: Request,
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    r = _get_owned(db, resume_id, user)
    pdf, fname = _resume_pdf_bytes_and_filename(db, r, user)

    # ?dl=1 forces a download; otherwise open inline (used by the preview iframe).
    disposition = "attachment" if request.query_params.get("dl") else "inline"
    if disposition == "attachment":
        log.info("pdf download user=%s resume_id=%s", user.email, r.id)
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'{disposition}; filename="{fname}.pdf"'},
    )
