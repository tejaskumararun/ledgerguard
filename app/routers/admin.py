"""Admin pages: users and roles, policies, the audit log.
require_admin guards every route here (it runs require_staff first).
Step 1 has only a placeholder; steps 9 to 11 build the pages."""
from fastapi import APIRouter, Depends, Request

from app.security import require_admin
from app.templating import render

router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])


@router.get("/users")
def users(request: Request):
    return render(request, "placeholder.html",
                  {"title": "Users", "message": "User and role management arrives in step 9."})
