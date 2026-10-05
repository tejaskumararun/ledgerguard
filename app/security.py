"""Password hashing, the logged-in user, role guards and the CSRF token."""
import re
import secrets

from fastapi import Depends, Form, HTTPException, Request
from pwdlib import PasswordHash
from pwdlib.exceptions import UnknownHashError

from app.db import fetch_one, get_conn

# Argon2id with a random salt per password; verifies the hashes in db/seed.sql
_hasher = PasswordHash.recommended()
# Checked when an email is not found, so a wrong email takes as long as a
# wrong password and the response time does not reveal who has an account.
_DUMMY_HASH = _hasher.hash("no-such-user")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    if password_hash is None:
        _hasher.verify(password, _DUMMY_HASH)
        return False
    try:
        return _hasher.verify(password, password_hash)
    except UnknownHashError:         # not an Argon2 hash: treat as a wrong password
        return False


# -- the logged-in user ----------------------------------------------------------

class LoginRequired(Exception):
    """Raised by current_user; main.py turns it into a redirect to /login."""


def current_user(request: Request, conn=Depends(get_conn)) -> dict:
    """Reloads the session's user on every request, so disabling a login or
    approving a role change takes effect at once. account_id is the user's own
    wallet (None for staff): routes take it from here, never from a form or URL."""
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
    request.state.user = user        # the base template shows the name and role
    return user


def require_customer(user: dict = Depends(current_user)) -> dict:
    if user["role"] != "CUSTOMER" or user["account_id"] is None:
        raise HTTPException(status_code=403)
    return user


def require_staff(request: Request, user: dict = Depends(current_user),
                  conn=Depends(get_conn)) -> dict:
    if user["role"] not in ("ANALYST", "ADMIN"):
        raise HTTPException(status_code=403)
    # The top bar shows how many requests wait for a second person. Only staff
    # pages run this count (on the (status, requested_at) index).
    request.state.pending_approvals = fetch_one(
        conn, "SELECT COUNT(*) AS n FROM approval_requests WHERE status = 'PENDING'")["n"]
    return user


def require_admin(user: dict = Depends(require_staff)) -> dict:
    if user["role"] != "ADMIN":
        raise HTTPException(status_code=403)
    return user


def start_session(request: Request, user_id: int, role: str) -> None:
    """A fresh session on login, so a session id planted before login is useless."""
    request.session.clear()
    request.session["user_id"] = user_id
    request.session["role"] = role


def home_for(role: str) -> str:
    """Where each role lands after logging in (docs/SPEC.md section 4.2)."""
    return {"CUSTOMER": "/dashboard", "ANALYST": "/analyst/alerts", "ADMIN": "/approvals"}[role]


BACK_RE = re.compile(r"/analyst/(alerts|accounts|transfers)/[0-9]+")


def safe_back(back: str, default: str) -> str:
    """Where to return after a staff form. Only our own staff pages are
    allowed: redirecting to any URL a form names would be an open redirect,
    letting a phishing link bounce a staff member off our site to another."""
    return back if BACK_RE.fullmatch(back or "") else default


# -- CSRF ------------------------------------------------------------------------

def get_csrf_token(request: Request) -> str:
    """One random token per session, put in a hidden field of every POST form."""
    token = request.session.get("csrf")
    if token is None:
        token = request.session["csrf"] = secrets.token_urlsafe(32)
    return token


def verify_csrf(request: Request, csrf_token: str = Form("")) -> None:
    """Dependency for every POST route: another site cannot read our pages, so it
    cannot know the token, and a forged form post fails here."""
    expected = request.session.get("csrf")
    if not expected or not secrets.compare_digest(csrf_token.encode(), expected.encode()):
        raise HTTPException(status_code=403, detail="This form expired. Reload the page and try again.")
