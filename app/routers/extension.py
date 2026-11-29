"""JSON API for the companion browser extension (see /extension in the repo).

Deliberately separate from the HTML routes in app.routers.resumes: those raise
AuthRequired/AccessPending, which the app's exception handlers turn into
redirects to an HTML login page — useless to a fetch() call from an
extension's background/content script. Every route here instead returns a
clean JSON 401/403 so the extension can show its own "please log in" /
"ask your admin" states.

Auth model: a per-user API token (Authorization: Bearer <token>), generated
once in Settings — NOT the session cookie. A cross-site fetch() from a
chrome-extension:// origin can't reliably carry a SameSite=Lax cookie, and
loosening the cookie's SameSite to None to work around that would weaken CSRF
protection for the whole app, not just this one feature. On top of holding a
valid token, access is gated by User.extension_enabled, a per-user grant an
admin sets individually in Admin > Users (default off for everyone).
"""
import json

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .. import config, llm
from ..database import get_db
from ..log import get_logger
from ..models import Profile, UsageEvent, User
from .profiles import owned_profiles
from .resumes import _generate_resume, _get_owned, _resume_pdf_bytes_and_filename, _user_templates

log = get_logger("extension")

router = APIRouter(prefix="/api/ext")


def _ext_user(request: Request, db: Session = Depends(get_db)) -> User:
    """The user identified by 'Authorization: Bearer <token>', or a clean 401
    (never a redirect — this is a JSON API, not an HTML one)."""
    auth = request.headers.get("authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    user = db.scalar(select(User).where(User.extension_token == token)) if token else None
    if not user:
        raise HTTPException(status_code=401, detail="Invalid or missing extension token")
    return user


def _ext_authorized(user: User = Depends(_ext_user)) -> User:
    """Holds a valid token AND has been granted extension access."""
    if not user.extension_enabled:
        raise HTTPException(status_code=403, detail="Extension access not granted for this account — ask your admin")
    return user


@router.get("/whoami")
def whoami(user: User = Depends(_ext_user)):
    """Token + grant status, for the popup to render the right state."""
    return {"email": user.email, "extension_enabled": bool(user.extension_enabled)}


@router.get("/profiles")
def list_profiles(user: User = Depends(_ext_authorized), db: Session = Depends(get_db)):
    return [{"id": p.id, "name": p.name} for p in owned_profiles(db, user)]


@router.get("/templates")
def list_templates(user: User = Depends(_ext_authorized), db: Session = Depends(get_db)):
    return [{"id": "", "name": "Built-in default layout"}] + [
        {"id": t.id, "name": t.name} for t in _user_templates(db, user)
    ]


class GenerateBody(BaseModel):
    jd_text: str
    profile_id: int
    template_id: str = ""


@router.post("/generate")
def generate(body: GenerateBody, user: User = Depends(_ext_authorized), db: Session = Depends(get_db)):
    """Tailor a resume from the current page's text + a saved profile.

    Reuses the EXACT same pipeline the web app's own tailoring form uses
    (_generate_resume) — same prompt, same PDF rendering, same history entry —
    just returning JSON instead of a redirect.
    """
    jd = (body.jd_text or "").strip()
    if not jd:
        raise HTTPException(status_code=400, detail="No job description text was captured from the page.")

    profile = db.get(Profile, body.profile_id)
    if not profile or profile.owner_id != user.id:
        raise HTTPException(status_code=404, detail="Profile not found")

    source_resume = llm.profile_to_text(json.loads(profile.data))
    if not llm.is_available():
        raise HTTPException(status_code=400, detail="No API key configured on the server.")

    try:
        r = _generate_resume(
            db, user, source_resume, jd, "", body.template_id,
            "", "", user.skills_in_heading, profile.id,
        )
    except Exception as exc:  # noqa: BLE001
        log.exception("extension generate failed user=%s profile=%s", user.email, profile.id)
        raise HTTPException(status_code=500, detail=f"Generation failed: {exc}") from exc

    data = json.loads(r.data)
    log.info("extension generate ok user=%s resume_id=%s profile=%s", user.email, r.id, profile.id)
    return {
        "resume_id": r.id,
        "name": data.get("name", ""),
        "title": data.get("title", ""),
        "contact": data.get("contact", {}),
        "pdf_url": f"/resumes/{r.id}/pdf?dl=1",
        "view_url": f"/resumes/{r.id}",
    }


@router.get("/resume/{resume_id}/file")
def resume_file(resume_id: int, user: User = Depends(_ext_authorized), db: Session = Depends(get_db)):
    """The tailored resume's PDF bytes, for the content script to attach
    directly to a page's resume-upload field (not just link/download it).
    Same renderer + fallback chain as the web app's own download route."""
    r = _get_owned(db, resume_id, user)
    pdf, fname = _resume_pdf_bytes_and_filename(db, r, user)
    log.info("extension file fetch user=%s resume_id=%s", user.email, r.id)
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{fname}.pdf"',
            "Access-Control-Expose-Headers": "Content-Disposition",
        },
    )


class AnswersBody(BaseModel):
    resume_id: int
    questions: str


@router.post("/answers")
def answers(body: AnswersBody, user: User = Depends(_ext_authorized), db: Session = Depends(get_db)):
    """Draft short answers for open-ended screening questions the content
    script found on the current application page. Same model/prompt as the
    web app's own "Answer questions" widget, just returning plain JSON."""
    q = (body.questions or "").strip()
    if not q:
        raise HTTPException(status_code=400, detail="No questions were captured from the page.")
    if not llm.is_available():
        raise HTTPException(status_code=400, detail="No API key configured on the server.")

    r = _get_owned(db, body.resume_id, user)
    try:
        data = json.loads(r.data)
        res = llm.answer_questions(r.jd, data, q)
    except Exception as exc:  # noqa: BLE001
        log.exception("extension answers failed user=%s resume=%s", user.email, r.id)
        raise HTTPException(status_code=500, detail=f"Failed to answer: {exc}") from exc

    in_tok, out_tok = int(res.get("input_tokens") or 0), int(res.get("output_tokens") or 0)
    cost = float(res.get("cost") or 0.0)
    if in_tok or out_tok:
        db.add(UsageEvent(
            owner_id=user.id, kind="answers",
            model=config.llm_option(config.LLM_CHEAP_KEY)["key"],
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
    log.info("extension answers ok user=%s resume=%s questions=%d", user.email, r.id, len(res["answers"]))
    return {"answers": res["answers"]}


class CoverLetterBody(BaseModel):
    resume_id: int


@router.post("/cover-letter")
def cover_letter(body: CoverLetterBody, user: User = Depends(_ext_authorized), db: Session = Depends(get_db)):
    """Draft (or reuse an already-drafted) cover letter for this resume, so
    the content script can drop it into a "Cover letter" field on the page."""
    r = _get_owned(db, body.resume_id, user)
    if r.cover_letter.strip():
        return {"letter": r.cover_letter}
    if not llm.is_available():
        raise HTTPException(status_code=400, detail="No API key configured on the server.")

    try:
        data = json.loads(r.data)
        res = llm.generate_cover_letter(r.jd, data)
    except Exception as exc:  # noqa: BLE001
        log.exception("extension cover-letter failed user=%s resume=%s", user.email, r.id)
        raise HTTPException(status_code=500, detail=f"Failed to generate: {exc}") from exc

    r.cover_letter = "\n\n".join(res["paragraphs"])
    in_tok, out_tok = int(res.get("input_tokens") or 0), int(res.get("output_tokens") or 0)
    cost = float(res.get("cost") or 0.0)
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
    log.info("extension cover-letter ok user=%s resume=%s", user.email, r.id)
    return {"letter": r.cover_letter}
