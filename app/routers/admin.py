"""Admin pages: users and roles, policies, and the audit log.
require_admin guards every route here (it runs require_staff first).
Role and policy changes need a second admin; enabling and disabling a login
is direct."""
from decimal import Decimal

import mysql.connector
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from app.db import call_request_change, fetch_all, fetch_one, get_conn, user_message
from app.formatting import AMOUNT_RE, inr
from app.routers.auth import DUPLICATE_MESSAGES, validate_registration
from app.security import hash_password, require_admin, verify_csrf
from app.templating import flash, render

router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])

ROLES = ("CUSTOMER", "ANALYST", "ADMIN")
STAFF_ROLES = ("ANALYST", "ADMIN")
REASON_MAX = 255


# -- users and roles ---------------------------------------------------------------

def pending_roles(conn) -> dict[int, dict]:
    """user_id -> the role change waiting for a second admin."""
    rows = fetch_all(conn,
                     "SELECT r.approval_id, r.target_id, r.new_value, u.full_name AS requested_by_name "
                     "FROM approval_requests r JOIN users u ON u.user_id = r.requested_by "
                     "WHERE r.change_type = 'CHANGE_ROLE' AND r.status = 'PENDING' "
                     "ORDER BY r.approval_id")
    return {row["target_id"]: row for row in rows}


def users_page(request, conn, status_code=200, **context):
    users = fetch_all(conn,
                      "SELECT u.user_id, u.full_name, u.email, u.phone, u.role, u.is_active, "
                      "       a.account_id, a.account_no, a.status AS wallet_status "
                      "FROM users u LEFT JOIN accounts a ON a.user_id = u.user_id "
                      "ORDER BY u.user_id")
    pending = pending_roles(conn)
    for u in users:
        u["pending_role"] = pending.get(u["user_id"])
    return render(request, "admin/users.html",
                  {"users": users, "roles": ROLES, "staff_roles": STAFF_ROLES,
                   "form": {}, "errors": {}, **context},
                  status_code=status_code)


@router.get("/users")
def users(request: Request, conn=Depends(get_conn)):
    return users_page(request, conn)


@router.post("/users", dependencies=[Depends(verify_csrf)])
def create_staff(request: Request, full_name: str = Form(""), email: str = Form(""),
                 phone: str = Form(""), password: str = Form(""), role: str = Form(""),
                 reason: str = Form(""), user: dict = Depends(require_admin),
                 conn=Depends(get_conn)):
    """Two writes: INSERT the user (as a CUSTOMER with no wallet), then file a
    CHANGE_ROLE request for a second admin. A procedure call can't share an app
    transaction (rule 9), so everything the request could refuse is checked
    first. If it still failed, what's left is a walletless customer who can
    open no page, fixable with a role request from this list."""
    form = {"full_name": full_name.strip(), "email": email.strip().lower(),
            "phone": phone.strip(), "role": role, "reason": reason.strip()}
    errors = validate_registration(form["full_name"], form["email"], form["phone"],
                                   password, password)
    if role not in STAFF_ROLES:
        errors["role"] = "Choose analyst or admin."
    if not 1 <= len(form["reason"]) <= REASON_MAX:
        errors["reason"] = f"Give a reason (at most {REASON_MAX} characters)."
    if errors:
        return users_page(request, conn, 400, form=form, errors=errors)

    password_hash = hash_password(password)
    try:
        cur = conn.cursor()
        cur.execute("INSERT INTO users (full_name, email, phone, password_hash) VALUES (%s, %s, %s, %s)",
                    (form["full_name"], form["email"], form["phone"], password_hash))
        new_user_id = cur.lastrowid
        cur.close()
    except mysql.connector.IntegrityError as err:
        duplicate = next((v for k, v in DUPLICATE_MESSAGES.items() if k in err.msg), None)
        if err.errno != 1062 or duplicate is None:
            raise
        field, message = duplicate
        return users_page(request, conn, 409, form=form, errors={field: message})

    approval_id = call_request_change(conn, user["user_id"], "CHANGE_ROLE", new_user_id,
                                      None, role, form["reason"])
    flash(request, f"{form['full_name']} can log in as a customer for now. Request #{approval_id} "
                   f"makes them {role.lower()} once a second admin approves it.")
    return RedirectResponse("/admin/users", status_code=303)


@router.post("/users/{user_id}/role", dependencies=[Depends(verify_csrf)])
def request_role(request: Request, user_id: int, new_role: str = Form(""), reason: str = Form(""),
                 user: dict = Depends(require_admin), conn=Depends(get_conn)):
    reason = reason.strip()
    if fetch_one(conn, "SELECT user_id FROM users WHERE user_id = %s", (user_id,)) is None:
        raise HTTPException(status_code=404)
    error = None
    if user_id in pending_roles(conn):
        error = "A role change for this user is already waiting for approval."
    elif not 1 <= len(reason) <= REASON_MAX:
        error = f"Give a reason (at most {REASON_MAX} characters)."
    if error:
        flash(request, error, "error")
        return RedirectResponse("/admin/users", status_code=303)
    # The procedure refuses your own role (5041), an unknown or unchanged role (5048)
    try:
        approval_id = call_request_change(conn, user["user_id"], "CHANGE_ROLE", user_id,
                                          None, new_role, reason)
    except mysql.connector.Error as err:
        message, status = user_message(err)
        if status >= 500:
            raise
        flash(request, message, "error")
        return RedirectResponse("/admin/users", status_code=303)
    flash(request, f"Request #{approval_id} filed. A second admin must approve the role change.")
    return RedirectResponse("/admin/users", status_code=303)


@router.post("/users/{user_id}/active", dependencies=[Depends(verify_csrf)])
def set_active(request: Request, user_id: int, active: str = Form(""),
               user: dict = Depends(require_admin), conn=Depends(get_conn)):
    """Enable or disable a login, directly (docs/SPEC.md 4.3). The audit
    trigger records the admin as the actor, because get_conn set @app_user_id
    (rule 5). current_user reloads is_active on every request, so a disabled
    user is out on their next click."""
    if active not in ("0", "1"):
        raise HTTPException(status_code=400)
    if user_id == user["user_id"]:
        flash(request, "You can't disable your own login.", "error")
        return RedirectResponse("/admin/users", status_code=303)
    cur = conn.cursor()
    cur.execute("UPDATE users SET is_active = %s WHERE user_id = %s", (active == "1", user_id))
    changed = cur.rowcount
    cur.close()
    if changed == 0 and fetch_one(conn, "SELECT user_id FROM users WHERE user_id = %s", (user_id,)) is None:
        raise HTTPException(status_code=404)
    flash(request, "Login enabled." if active == "1" else "Login disabled.")
    return RedirectResponse("/admin/users", status_code=303)


# -- policies ----------------------------------------------------------------------

POLICY_MAX = Decimal("999999999999.99")             # policy_value is DECIMAL(14,2)
POSITIVE_POLICIES = ("DEFAULT_PER_TRANSFER_LIMIT", "DEFAULT_DAILY_LIMIT")


def check_policy_value(policy, value, policies) -> str | None:
    """None if `value` is a sensible new value for `policy`, else a message.
    sp_request_change only checks the shape (a number, 2 decimals); the CHECK
    and the fee min <= max test run at approval. Check meaning up front."""
    if not AMOUNT_RE.fullmatch(value):
        return "Enter a number with at most 2 decimals."
    number = Decimal(value)
    if number > POLICY_MAX:
        return "That number is too large."
    if number == policy["policy_value"]:
        return "That is already the value."
    if policy["unit"] == "PERCENT" and number > 100:
        return "A percentage can be at most 100."
    if policy["unit"] == "HOURS" and number != number.to_integral_value():
        # The procedures read hours with CAST(... AS SIGNED), which rounds
        return "Enter whole hours."
    if policy["policy_code"] in POSITIVE_POLICIES and number <= 0:
        return "A default limit must be above zero, or every wallet would be refused."
    fee_max = policies["WITHDRAWAL_FEE_MAX"]["policy_value"]
    fee_min = policies["WITHDRAWAL_FEE_MIN"]["policy_value"]
    if policy["policy_code"] == "WITHDRAWAL_FEE_MIN" and number > fee_max:
        return f"The minimum fee can't be above the maximum fee ({inr(fee_max)})."
    if policy["policy_code"] == "WITHDRAWAL_FEE_MAX" and number < fee_min:
        return f"The maximum fee can't be below the minimum fee ({inr(fee_min)})."
    return None


def policies_page(request, conn, status_code=200, **context):
    policies = fetch_all(conn, "SELECT * FROM policies ORDER BY policy_id")
    pending = fetch_all(conn,
                        "SELECT r.approval_id, r.target_id, r.new_value, u.full_name AS requested_by_name "
                        "FROM approval_requests r JOIN users u ON u.user_id = r.requested_by "
                        "WHERE r.change_type = 'UPDATE_POLICY' AND r.status = 'PENDING' "
                        "ORDER BY r.approval_id")
    for policy in policies:
        policy["pending"] = [p for p in pending if p["target_id"] == policy["policy_id"]]
        # '0.5', not '0.50' (normalize alone would give '1E+1' for 10)
        policy["number_text"] = format(policy["policy_value"].normalize(), "f")
    return render(request, "admin/policies.html",
                  {"policies": policies, "form": {}, "errors": {}, **context},
                  status_code=status_code)


@router.get("/policies")
def policies(request: Request, conn=Depends(get_conn)):
    return policies_page(request, conn)


@router.post("/policies", dependencies=[Depends(verify_csrf)])
def request_policy_change(request: Request, policy_id: int = Form(0), new_value: str = Form(""),
                          reason: str = Form(""), user: dict = Depends(require_admin),
                          conn=Depends(get_conn)):
    """A policy change becomes an UPDATE_POLICY request that only a different
    admin can approve (sp_decide_change refuses analysts with 5041)."""
    all_policies = {p["policy_code"]: p for p in fetch_all(conn, "SELECT * FROM policies")}
    policy = next((p for p in all_policies.values() if p["policy_id"] == policy_id), None)
    if policy is None:
        raise HTTPException(status_code=404)
    new_value, reason = new_value.strip().replace(",", ""), reason.strip()
    form = {"policy_id": policy_id, "new_value": new_value, "reason": reason}
    errors = {}
    problem = check_policy_value(policy, new_value, all_policies)
    if problem:
        errors["new_value"] = problem
    if not 1 <= len(reason) <= REASON_MAX:
        errors["reason"] = f"Give a reason (at most {REASON_MAX} characters)."
    if errors:
        return policies_page(request, conn, 400, form=form, errors=errors)

    try:
        approval_id = call_request_change(conn, user["user_id"], "UPDATE_POLICY", policy_id,
                                          None, new_value, reason)
    except mysql.connector.Error as err:
        message, status = user_message(err)
        if status >= 500:
            raise
        return policies_page(request, conn, status, form=form, errors={"new_value": message})
    flash(request, f"Request #{approval_id} filed. A different admin must approve it.")
    return RedirectResponse("/admin/policies", status_code=303)


# -- audit log ---------------------------------------------------------------------

AUDIT_TABLES = ("accounts", "users", "fraud_rules", "fraud_alerts", "wallet_limits", "policies")
AUDIT_PAGE = 50


@router.get("/audit")
def audit(request: Request, table: str = "", record: str = "", before: str = "",
          conn=Depends(get_conn)):
    """Newest first, 50 at a time. Paging is by keyset (audit_id < the last id
    shown) rather than OFFSET: OFFSET n makes MySQL read and discard n rows on
    every page, while the keyset jumps straight there on the primary key, and
    rows added meanwhile don't shift the pages."""
    table = table if table in AUDIT_TABLES else ""
    record_id = int(record) if record.isdigit() else None
    before_id = int(before) if before.isdigit() else None
    rows = fetch_all(
        conn,
        "SELECT al.audit_id, al.table_name, al.record_id, al.column_name, al.old_value, "
        "       al.new_value, al.actor_user_id, al.created_at, "
        "       u.full_name AS actor_name, u.role AS actor_role "
        "FROM audit_log al LEFT JOIN users u ON u.user_id = al.actor_user_id "
        "WHERE (%s = '' OR al.table_name = %s) "
        "  AND (%s IS NULL OR al.record_id = %s) "
        "  AND (%s IS NULL OR al.audit_id < %s) "
        "ORDER BY al.audit_id DESC "
        "LIMIT %s",
        (table, table, record_id, record_id, before_id, before_id, AUDIT_PAGE + 1))
    # One extra row tells us whether an older page exists, without a COUNT(*)
    older = rows[AUDIT_PAGE - 1]["audit_id"] if len(rows) > AUDIT_PAGE else None
    return render(request, "admin/audit.html",
                  {"rows": rows[:AUDIT_PAGE], "tables": AUDIT_TABLES, "table": table,
                   "record": "" if record_id is None else record_id,
                   "older": older, "paged": before_id is not None})
