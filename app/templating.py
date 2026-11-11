from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates

from app.formatting import inr, when

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.filters["inr"] = inr
templates.env.filters["when"] = when


def flash(request: Request, message: str, kind: str = "success") -> None:
    request.session.setdefault("flashes", []).append([kind, message])


def render(request: Request, name: str, context: dict | None = None, status_code: int = 200):
    ctx = {
        "user": getattr(request.state, "user", None),
        "pending_approvals": getattr(request.state, "pending_approvals", None),
        "flashes": request.session.pop("flashes", []),
    }
    ctx.update(context or {})
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)
