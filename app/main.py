"""FastAPI application entry point."""
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from .config import APP_NAME, SESSION_COOKIE, SESSION_MAX_AGE, SESSION_SECRET
from .database import SessionLocal, init_db
from .deps import AccessPending, AuthRequired, Forbidden, get_current_user, render
from .routers import admin, auth, extension, profiles, resumes, settings, templates

app = FastAPI(title=APP_NAME)

# Serve the bundled fonts over HTTP so browser previews/editors can load them
# (the PDF path uses file:// directly).
app.mount("/fonts", StaticFiles(directory=Path(__file__).resolve().parent / "fonts"), name="fonts")
# Favicon + app icon assets (see base.html's <head>).
app.mount("/static", StaticFiles(directory=Path(__file__).resolve().parent / "static"), name="static")

app.add_middleware(
    SessionMiddleware,
    secret_key=SESSION_SECRET,
    session_cookie=SESSION_COOKIE,
    max_age=SESSION_MAX_AGE,
    same_site="lax",
)

# The companion browser extension's popup/background worker calls /api/ext/*
# from a chrome-extension:// origin. That API authenticates with a bearer
# token (see app.routers.extension), never the session cookie, so this does
# NOT set allow_credentials — no cookie is exposed cross-origin, and the rest
# of the app's CSRF posture (SameSite=Lax on the session cookie) is untouched.
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"chrome-extension://.*",
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type"],
    expose_headers=["Content-Disposition"],
)


@app.on_event("startup")
def _startup():
    init_db()


@app.exception_handler(AuthRequired)
async def _auth_required_handler(request: Request, exc: AuthRequired):
    return RedirectResponse("/login", status_code=303)


@app.exception_handler(AccessPending)
async def _access_pending_handler(request: Request, exc: AccessPending):
    # The user is logged in but not yet approved — show a friendly page.
    db = SessionLocal()
    try:
        user = get_current_user(request, db)
    finally:
        db.close()
    return render(request, "pending.html", user=user)


@app.exception_handler(Forbidden)
async def _forbidden_handler(request: Request, exc: Forbidden):
    return HTMLResponse("<h1>403 — Forbidden</h1><p>Admins only.</p>", status_code=403)


@app.get("/")
def index(request: Request):
    if request.session.get("user_id"):
        return RedirectResponse("/resumes/new", status_code=303)
    return RedirectResponse("/login", status_code=303)


app.include_router(auth.router)
app.include_router(resumes.router)
app.include_router(profiles.router)
app.include_router(templates.router)
app.include_router(settings.router)
app.include_router(admin.router)
app.include_router(extension.router)
