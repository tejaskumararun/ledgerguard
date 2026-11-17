from decimal import Decimal

import mysql.connector
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from app.db import execute, fetch_all, get_conn
from app.formatting import parse_amount
from app.routers.auth import validate
from app.security import hash_password, require_admin
from app.templating import flash, render

router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])

ROLES = ("CUSTOMER", "ANALYST", "ADMIN")


def users_page(request, conn, status_code=200, form=None, errors=None):
    users = fetch_all(conn,
                      "SELECT u.user_id, u.full_name, u.email, u.phone, u.role, u.is_active, "
                      "       a.account_id, a.account_no, a.status AS wallet_status "
                      "FROM users u LEFT JOIN accounts a ON a.user_id = u.user_id "
                      "ORDER BY u.user_id")
    return render(request, "admin/users.html",
                  {"users": users, "roles": ROLES, "form": form or {}, "errors": errors or {}},
                  status_code=status_code)


@router.get("/users")
def users(request: Request, conn=Depends(get_conn)):
    return users_page(request, conn)


@router.post("/users")
def create_staff(request: Request, full_name: str = Form(""), email: str = Form(""),
                 phone: str = Form(""), password: str = Form(""), role: str = Form("ANALYST"),
                 conn=Depends(get_conn)):
    form = {"full_name": full_name.strip(), "email": email.strip().lower(), "phone": phone.strip(),
            "role": role}
    errors = validate(form["full_name"], form["email"], form["phone"], password, password)
    if role not in ("ANALYST", "ADMIN"):
        errors["role"] = "Choose analyst or admin."
    if not errors:
        try:
            execute(conn,
                    "INSERT INTO users (full_name, email, phone, password_hash, role) "
                    "VALUES (%s, %s, %s, %s, %s)",
                    (form["full_name"], form["email"], form["phone"], hash_password(password), role))
            flash(request, f"Created a login for {form['full_name']}.")
            return RedirectResponse("/admin/users", status_code=303)
        except mysql.connector.IntegrityError:
            errors["email"] = "This email or phone is already used."
    return users_page(request, conn, 400, form, errors)


@router.post("/users/{user_id}/active")
def set_active(request: Request, user_id: int, active: int = Form(1), conn=Depends(get_conn)):
    execute(conn, "UPDATE users SET is_active = %s WHERE user_id = %s", (bool(active), user_id))
    flash(request, "Login enabled." if active else "Login disabled.")
    return RedirectResponse("/admin/users", status_code=303)


@router.post("/users/{user_id}/role")
def request_role(request: Request, user_id: int, new_role: str = Form(""), reason: str = Form(""),
                 user: dict = Depends(require_admin), conn=Depends(get_conn)):
    if new_role in ROLES:
        execute(conn,
                "INSERT INTO approval_requests (change_type, target_id, new_value, reason, requested_by) "
                "VALUES ('CHANGE_ROLE', %s, %s, %s, %s)",
                (user_id, new_role, (reason.strip() or "Role change")[:255], user["user_id"]))
        flash(request, "Role change requested. Another admin must approve it.")
    return RedirectResponse("/admin/users", status_code=303)


def policies_page(request, conn, status_code=200, error=None):
    rows = fetch_all(conn, "SELECT * FROM policies ORDER BY policy_id")
    return render(request, "admin/policies.html", {"policies": rows, "error": error},
                  status_code=status_code)


@router.get("/policies")
def policies(request: Request, conn=Depends(get_conn)):
    return policies_page(request, conn)


@router.post("/policies/{policy_id}")
def set_policy(request: Request, policy_id: int, value: str = Form(""), conn=Depends(get_conn)):
    try:
        amount = parse_amount(value, Decimal("10000000"))
    except ValueError as err:
        return policies_page(request, conn, 400, str(err))
    execute(conn, "UPDATE policies SET policy_value = %s WHERE policy_id = %s", (amount, policy_id))
    flash(request, "Policy updated.")
    return RedirectResponse("/admin/policies", status_code=303)


@router.get("/audit")
def audit(request: Request, conn=Depends(get_conn)):
    rows = fetch_all(conn,
                     "SELECT l.*, u.full_name AS actor_name, u.role AS actor_role "
                     "FROM audit_log l LEFT JOIN users u ON u.user_id = l.actor_user_id "
                     "ORDER BY l.audit_id DESC LIMIT 200")
    return render(request, "admin/audit.html", {"rows": rows})
