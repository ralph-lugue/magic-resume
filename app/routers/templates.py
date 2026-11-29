"""Internal management of PDF resume templates: create, edit, preview, delete."""
import json

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import (
    HTMLResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .. import llm
from ..config import LLM_TEMPLATE_KEY, TEMPLATE_LIMIT
from ..database import get_db
from ..default_layout import DEFAULT_CSS, DEFAULT_HTML
from ..deps import render, require_allowed
from ..font_themes import THEMES as FONT_THEMES
from ..models import Template, User
from ..pdf import render_html, render_pdf
from ..sample_data import SAMPLE_RESUME
from ..log import get_logger

log = get_logger("templates")

router = APIRouter(prefix="/templates")


def _get_owned(db: Session, template_id: int, user: User) -> Template:
    tpl = db.get(Template, template_id)
    if not tpl or tpl.owner_id != user.id:
        raise HTTPException(status_code=404, detail="Template not found")
    return tpl


def _owned_templates(db: Session, user: User):
    return db.scalars(
        select(Template).where(Template.owner_id == user.id).order_by(Template.created_at.desc())
    ).all()


def _at_limit(user: User) -> bool:
    """Non-admins may generate at most TEMPLATE_LIMIT templates (cumulative)."""
    return not user.is_admin and user.template_count >= TEMPLATE_LIMIT


@router.get("")
def list_templates(request: Request, user: User = Depends(require_allowed), db: Session = Depends(get_db)):
    return render(
        request,
        "templates_list.html",
        user=user,
        templates=_owned_templates(db, user),
        limit=TEMPLATE_LIMIT,
        font_themes=FONT_THEMES,
    )


_LIMIT_MSG = (
    f"You've reached the limit of {TEMPLATE_LIMIT} generated templates. "
    "Ask an admin to reset your template count."
)


def _create_template(db: Session, user: User, name: str, note: str, font_theme: str = "") -> Template:
    """Generate (or fall back to) a layout, persist it, bump the count, return it."""
    name = name.strip() or "Untitled Template"
    note = note.strip()
    font_theme = font_theme.strip()

    html, css = DEFAULT_HTML, DEFAULT_CSS
    in_tok = out_tok = 0
    cost = 0.0
    if llm.is_available():
        try:
            html, css, auto_font_theme, usage = llm.generate_template(name, note)
            in_tok, out_tok = usage["input"], usage["output"]
            cost = usage["cost"]
            # Respect an explicit user pick; otherwise use the model's own
            # best-matching theme for the design it just generated.
            if not font_theme and auto_font_theme:
                font_theme = auto_font_theme
        except Exception:  # noqa: BLE001 — fall back to the built-in layout
            html, css = DEFAULT_HTML, DEFAULT_CSS

    tpl = Template(
        owner_id=user.id, name=name, note=note, html=html, css=css,
        font_theme=font_theme,
        model=LLM_TEMPLATE_KEY if (in_tok or out_tok) else "",
        input_tokens=in_tok, output_tokens=out_tok, cost=cost,
    )
    db.add(tpl)
    db.commit()
    # Increment the per-user template count via an explicit UPDATE by id so it's
    # reliable inside the streaming generator's session context too.
    db.execute(
        update(User).where(User.id == user.id).values(
            template_count=User.template_count + 1,
            input_tokens=User.input_tokens + in_tok,
            output_tokens=User.output_tokens + out_tok,
            cost=User.cost + cost,
        )
    )
    db.commit()
    log.info("template created user=%s template_id=%s ai=%s cost=$%.4f",
             user.id, tpl.id, bool(in_tok or out_tok), cost)
    return tpl


@router.post("/generate")
def generate_template(
    request: Request,
    name: str = Form(...),
    note: str = Form(""),
    font_theme: str = Form(""),
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    """Non-JS fallback: create a template and redirect (capped per user)."""
    if _at_limit(user):
        return render(
            request,
            "templates_list.html",
            user=user,
            templates=_owned_templates(db, user),
            limit=TEMPLATE_LIMIT,
            font_themes=FONT_THEMES,
            error=_LIMIT_MSG,
        )
    tpl = _create_template(db, user, name, note, font_theme)
    return RedirectResponse(f"/templates/{tpl.id}", status_code=303)


@router.post("/generate/stream")
def generate_template_stream(
    name: str = Form(...),
    note: str = Form(""),
    font_theme: str = Form(""),
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    """AJAX generation: stream NDJSON progress, ending with the new template URL."""

    def line(stage: str, **extra) -> str:
        return json.dumps({"stage": stage, **extra}) + "\n"

    def gen():
        if _at_limit(user):
            yield line("error", message=_LIMIT_MSG)
            return

        yield line("status", step="Designing layout")
        try:
            tpl = _create_template(db, user, name, note, font_theme)
        except Exception as exc:  # noqa: BLE001
            yield line("error", message=f"Generation failed: {exc}")
            return

        yield line("status", step="Rendering preview")
        try:
            render_pdf(tpl.html, tpl.css, SAMPLE_RESUME, tpl.font_theme)
        except Exception:  # noqa: BLE001 — preview/pdf will surface any render issue
            pass

        yield line("done", url=f"/templates/{tpl.id}")

    return StreamingResponse(
        gen(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/{template_id}")
def view_template(
    template_id: int,
    request: Request,
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    tpl = _get_owned(db, template_id, user)
    return render(request, "template_detail.html", user=user, tpl=tpl, font_themes=FONT_THEMES)


@router.post("/{template_id}")
def update_template(
    template_id: int,
    request: Request,
    name: str = Form(...),
    note: str = Form(""),
    html: str = Form(...),
    css: str = Form(...),
    font_theme: str = Form(""),
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    tpl = _get_owned(db, template_id, user)
    tpl.name = name.strip() or tpl.name
    tpl.note = note.strip()
    tpl.html = html
    tpl.css = css
    tpl.font_theme = font_theme.strip()
    db.commit()
    return RedirectResponse(f"/templates/{tpl.id}?saved=1", status_code=303)


@router.post("/{template_id}/refine")
def refine_template_route(
    template_id: int,
    instruction: str = Form(""),
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    """Regenerate a template's HTML/CSS from a plain-language change (uses the AI)."""
    tpl = _get_owned(db, template_id, user)
    if not instruction.strip():
        return RedirectResponse(f"/templates/{tpl.id}", status_code=303)
    if not llm.is_available():
        return RedirectResponse(f"/templates/{tpl.id}?error=noapi", status_code=303)
    try:
        html, css, usage = llm.refine_template(tpl.html, tpl.css, instruction)
    except Exception:  # noqa: BLE001
        return RedirectResponse(f"/templates/{tpl.id}?error=refine", status_code=303)
    tpl.html = html
    tpl.css = css
    db.commit()
    log.info("template refined user=%s template_id=%s cost=$%.4f", user.email, tpl.id, usage["cost"])
    # Roll the AI cost into the user's cumulative totals (editing, so it doesn't
    # count against the template-generation limit).
    db.execute(
        update(User).where(User.id == user.id).values(
            input_tokens=User.input_tokens + usage["input"],
            output_tokens=User.output_tokens + usage["output"],
            cost=User.cost + usage["cost"],
        )
    )
    db.commit()
    return RedirectResponse(f"/templates/{tpl.id}?saved=1", status_code=303)


@router.post("/{template_id}/delete")
def delete_template(
    template_id: int,
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    tpl = _get_owned(db, template_id, user)
    db.delete(tpl)
    db.commit()
    return RedirectResponse("/templates", status_code=303)


@router.get("/{template_id}/preview")
def preview_html(
    template_id: int,
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    """Render the template to HTML with sample data (live preview in an iframe)."""
    tpl = _get_owned(db, template_id, user)
    try:
        html = render_html(tpl.html, tpl.css, SAMPLE_RESUME, tpl.font_theme, web=True)
    except Exception as exc:  # noqa: BLE001 — show the error where the preview goes
        log.exception("template preview failed template_id=%s", tpl.id)
        return HTMLResponse(
            "<div style='font-family:sans-serif;padding:24px;color:#842029;background:#f8d7da'>"
            "<strong>This template fails to render.</strong><br><br>"
            f"<code>{type(exc).__name__}: {str(exc)[:400]}</code><br><br>"
            "Fix the HTML/CSS below, or use “Refine with a prompt” and paste this error.</div>"
        )
    return HTMLResponse(html)


@router.get("/{template_id}/pdf")
def preview_pdf(
    template_id: int,
    user: User = Depends(require_allowed),
    db: Session = Depends(get_db),
):
    """Render the template to a PDF with sample data."""
    tpl = _get_owned(db, template_id, user)
    try:
        pdf = render_pdf(tpl.html, tpl.css, SAMPLE_RESUME, tpl.font_theme)
    except Exception:  # noqa: BLE001 — send the user to the visible error instead
        log.exception("template pdf failed template_id=%s", tpl.id)
        return RedirectResponse(f"/templates/{tpl.id}?error=render", status_code=303)
    filename = f"{tpl.name.replace(' ', '_')}.pdf"
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )
