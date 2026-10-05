"""The Jinja2 environment, flash messages and render(), shared by main.py and
the routers (kept out of main.py so the routers need not import it)."""
from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates

from app.formatting import inr, when
from app.security import get_csrf_token

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.filters["inr"] = inr
templates.env.filters["when"] = when


def flash(request: Request, message: str, kind: str = "success") -> None:
    """A one-line message shown on the next page rendered (after a redirect)."""
    request.session.setdefault("flashes", []).append([kind, message])


def render(request: Request, name: str, context: dict | None = None, status_code: int = 200):
    ctx = {
        "user": getattr(request.state, "user", None),
        "csrf_token": get_csrf_token(request),
        "flashes": request.session.pop("flashes", []),
    }
    ctx.update(context or {})
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)
