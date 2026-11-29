"""Shared dependencies: current-user lookup, auth gate, and templating."""
from fastapi import Depends, Request
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from .config import APP_NAME, BASE_DIR
from .database import get_db
from .models import User

templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
templates.env.globals["app_name"] = APP_NAME


class AuthRequired(Exception):
    """Raised by `require_user` when no one is logged in; handled by a redirect."""


class Forbidden(Exception):
    """Raised when a logged-in user lacks admin rights for an admin-only page."""


class AccessPending(Exception):
    """Raised when a logged-in user hasn't been granted usage permission yet."""


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    """Return the logged-in user, or None."""
    user_id = request.session.get("user_id")
    if not user_id:
        return None
    return db.get(User, user_id)


def require_user(user: User | None = Depends(get_current_user)) -> User:
    """Dependency for protected routes: the current user, or redirect to login."""
    if user is None:
        raise AuthRequired()
    return user


def require_allowed(user: User = Depends(require_user)) -> User:
    """Routes that require usage permission (granted by an admin)."""
    if not (user.is_allowed or user.is_admin):
        raise AccessPending()
    return user


def require_admin(user: User = Depends(require_user)) -> User:
    """Admin-only routes."""
    if not user.is_admin:
        raise Forbidden()
    return user


def render(request: Request, name: str, user: User | None = None, **ctx):
    """Render a Jinja template with the common context filled in."""
    context = {"request": request, "user": user, **ctx}
    return templates.TemplateResponse(name, context)
