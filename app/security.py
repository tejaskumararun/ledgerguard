from fastapi import Depends, HTTPException, Request
from pwdlib import PasswordHash

from app.db import fetch_one, get_conn

hasher = PasswordHash.recommended()   # Argon2


def hash_password(password: str) -> str:
    return hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return hasher.verify(password, password_hash)
    except Exception:
        return False


class LoginRequired(Exception):
    pass


def current_user(request: Request, conn=Depends(get_conn)) -> dict:
    user_id = request.session.get("user_id")
    if user_id is None:
        raise LoginRequired
    user = fetch_one(
        conn,
        "SELECT u.user_id, u.full_name, u.email, u.role, u.is_active, a.account_id "
        "FROM users u LEFT JOIN accounts a ON a.user_id = u.user_id "
        "WHERE u.user_id = %s",
        (user_id,))
    if user is None or not user["is_active"]:
        request.session.clear()
        raise LoginRequired
    request.state.user = user
    return user


def require_customer(user: dict = Depends(current_user)) -> dict:
    if user["role"] != "CUSTOMER" or user["account_id"] is None:
        raise HTTPException(status_code=403)
    return user


def require_staff(request: Request, user: dict = Depends(current_user),
                  conn=Depends(get_conn)) -> dict:
    if user["role"] not in ("ANALYST", "ADMIN"):
        raise HTTPException(status_code=403)
    # number shown next to Approvals in the menu
    request.state.pending_approvals = fetch_one(
        conn, "SELECT COUNT(*) AS n FROM approval_requests WHERE status = 'PENDING'")["n"]
    return user


def require_admin(user: dict = Depends(require_staff)) -> dict:
    if user["role"] != "ADMIN":
        raise HTTPException(status_code=403)
    return user


def home_for(role: str) -> str:
    return {"CUSTOMER": "/dashboard", "ANALYST": "/analyst/alerts", "ADMIN": "/approvals"}[role]
