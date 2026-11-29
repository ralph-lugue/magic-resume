"""Reusable candidate profiles: classify resume text once, reuse when tailoring."""
import json

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .. import config, llm
from ..database import get_db
from ..deps import render, require_allowed
from ..models import Profile, User
from ..validation import valid_resume_text
from ..log import get_logger

log = get_logger("profiles")

router = APIRouter(prefix="/profiles")


def owned_profiles(db: Session, user: User):
    """All of a user's profiles, newest first."""
    return db.scalars(
        select(Profile).where(Profile.owner_id == user.id).order_by(Profile.created_at.desc())
    ).all()


def _get_owned(db: Session, profile_id: int, user: User) -> Profile:
    p = db.get(Profile, profile_id)
    if not p or p.owner_id != user.id:
        raise HTTPException(status_code=404, detail="Profile not found")
    return p


def create_profile(db: Session, user: User, name: str, source_resume: str) -> Profile:
    """Classify resume text into a structured profile, persist it, roll up usage."""
    profile_data, usage = llm.build_profile(source_resume)
    name = (name or profile_data.get("name") or "Profile").strip()[:120]
    p = Profile(
        owner_id=user.id,
        name=name,
        data=json.dumps(profile_data),
        source_resume=source_resume,
        model=config.LLM_PROFILE_KEY,
        input_tokens=usage["input"],
        output_tokens=usage["output"],
        cost=usage["cost"],
    )
    db.add(p)
    db.commit()
    # Roll the extraction cost into the user's cumulative totals (like tailoring).
    db.execute(
        update(User).where(User.id == user.id).values(
            input_tokens=User.input_tokens + usage["input"],
            output_tokens=User.output_tokens + usage["output"],
            cost=User.cost + usage["cost"],
        )
    )
    db.commit()
    log.info("profile created user=%s profile_id=%s cost=$%.4f", user.email, p.id, usage["cost"])
    return p


@router.get("")
def list_profiles(request: Request, user: User = Depends(require_allowed), db: Session = Depends(get_db)):
    profiles = owned_profiles(db, user)
    # Decode each profile's data for display.
    rows = [{"p": p, "data": json.loads(p.data)} for p in profiles]
    return render(request, "profiles_list.html", user=user, rows=rows, available=llm.is_available())


@router.post("")
def create_profile_route(
    request: Request,
    name: str = Form(""),
    source_resume: str = Form(""),
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    if not valid_resume_text(source_resume):
        return RedirectResponse("/profiles?error=invalid", status_code=303)
    if not llm.is_available():
        return RedirectResponse("/profiles", status_code=303)
    create_profile(db, user, name, source_resume.strip())
    return RedirectResponse("/profiles", status_code=303)


@router.post("/from-resume/{resume_id}")
def create_from_resume(
    resume_id: int,
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    """Create a reusable profile from a generated resume's original source text
    (used by the post-generation "new person" prompt)."""
    from ..models import Resume

    r = db.get(Resume, resume_id)
    if not r or r.owner_id != user.id:
        return JSONResponse({"error": "Resume not found."}, status_code=404)
    if not valid_resume_text(r.source_resume):
        return JSONResponse({"error": "This resume has no usable source text."}, status_code=400)
    if not llm.is_available():
        return JSONResponse({"error": "No API key configured."}, status_code=400)
    try:
        name = (json.loads(r.data).get("name") or "").strip()
    except (ValueError, TypeError):
        name = ""
    p = create_profile(db, user, name, r.source_resume.strip())
    return JSONResponse({"id": p.id, "name": p.name})


@router.post("/{profile_id}/reimport")
def reimport_profile(
    profile_id: int,
    source_resume: str = Form(""),
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    """Replace a profile's data by re-extracting from newly pasted resume text
    (keeps the profile's label and id, so tailor-form selections stay valid)."""
    p = _get_owned(db, profile_id, user)
    if not valid_resume_text(source_resume):
        return RedirectResponse(f"/profiles/{p.id}?error=invalid", status_code=303)
    if not llm.is_available():
        return RedirectResponse(f"/profiles/{p.id}?error=noapi", status_code=303)
    profile_data, usage = llm.build_profile(source_resume.strip())
    p.data = json.dumps(profile_data)
    p.source_resume = source_resume.strip()
    p.model = config.LLM_PROFILE_KEY
    p.input_tokens = (p.input_tokens or 0) + usage["input"]
    p.output_tokens = (p.output_tokens or 0) + usage["output"]
    p.cost = (p.cost or 0.0) + usage["cost"]
    db.commit()
    db.execute(
        update(User).where(User.id == user.id).values(
            input_tokens=User.input_tokens + usage["input"],
            output_tokens=User.output_tokens + usage["output"],
            cost=User.cost + usage["cost"],
        )
    )
    db.commit()
    log.info("profile reimported user=%s profile_id=%s cost=$%.4f", user.email, p.id, usage["cost"])
    return RedirectResponse(f"/profiles/{p.id}?saved=1", status_code=303)


@router.post("/{profile_id}/rename")
def rename_profile(
    profile_id: int,
    name: str = Form(""),
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    p = _get_owned(db, profile_id, user)
    if name.strip():
        p.name = name.strip()[:120]
        db.commit()
    return RedirectResponse("/profiles", status_code=303)


@router.post("/{profile_id}/delete")
def delete_profile(
    profile_id: int,
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    p = _get_owned(db, profile_id, user)
    db.delete(p)
    db.commit()
    log.info("profile deleted user=%s profile_id=%s", user.email, profile_id)
    return RedirectResponse("/profiles", status_code=303)


@router.get("/{profile_id}")
def view_profile(
    profile_id: int,
    request: Request,
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    p = _get_owned(db, profile_id, user)
    data = json.loads(p.data)
    return render(request, "profile_detail.html", user=user, p=p, data=data)


@router.post("/{profile_id}")
async def update_profile(
    profile_id: int,
    request: Request,
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    """Save manual edits to a profile's fields (fixing anything the AI got wrong)."""
    p = _get_owned(db, profile_id, user)
    form = await request.form()

    def g(k: str) -> str:
        return (form.get(k) or "").strip()

    def lines(k: str) -> list[str]:
        return [ln.strip() for ln in (form.get(k) or "").splitlines() if ln.strip()]

    def count(k: str) -> int:
        try:
            return int(form.get(k) or 0)
        except (TypeError, ValueError):
            return 0

    data = json.loads(p.data)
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

    p.data = json.dumps(data)
    if g("profile_label"):
        p.name = g("profile_label")[:120]
    db.commit()
    return RedirectResponse(f"/profiles/{p.id}?saved=1", status_code=303)
