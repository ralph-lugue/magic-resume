"""Email/password signup, login, and logout (session-cookie based)."""
from email_validator import EmailNotValidError, validate_email
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database import get_db
from ..deps import get_current_user, render
from ..models import User
from ..security import hash_password, verify_password
from ..log import get_logger

log = get_logger("auth")

router = APIRouter()


@router.get("/signup")
def signup_form(request: Request, user=Depends(get_current_user)):
    if user:
        return RedirectResponse("/templates", status_code=303)
    return render(request, "signup.html")


@router.post("/signup")
def signup(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    email = email.strip().lower()
    try:
        email = validate_email(email, check_deliverability=False).normalized
    except EmailNotValidError:
        return render(request, "signup.html", error="Please enter a valid email address.", email=email)

    if len(password) < 8:
        return render(request, "signup.html", error="Password must be at least 8 characters.", email=email)

    existing = db.scalar(select(User).where(User.email == email))
    if existing:
        return render(request, "signup.html", error="An account with that email already exists.", email=email)

    user = User(email=email, password_hash=hash_password(password))
    db.add(user)
    db.commit()
    log.info("signup email=%s", email)

    request.session["user_id"] = user.id
    return RedirectResponse("/templates", status_code=303)


@router.get("/login")
def login_form(request: Request, user=Depends(get_current_user)):
    if user:
        return RedirectResponse("/templates", status_code=303)
    return render(request, "login.html")


@router.post("/login")
def login(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    email = email.strip().lower()
    user = db.scalar(select(User).where(User.email == email))
    if not user or not verify_password(password, user.password_hash):
        log.info("login failed email=%s", email)
        return render(request, "login.html", error="Invalid email or password.", email=email)
    log.info("login ok email=%s", email)

    request.session["user_id"] = user.id
    return RedirectResponse("/templates", status_code=303)


@router.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)
