"""Register, log in and log out."""
import re
import secrets

import mysql.connector
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from app.db import fetch_one, get_conn
from app.security import (hash_password, home_for, start_session, verify_csrf,
                          verify_password)
from app.templating import flash, render

router = APIRouter()

EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")     # the CHECK is LIKE '%_@_%._%'
PHONE_RE = re.compile(r"[0-9]{10}")
ACCOUNT_NO_TRIES = 5
DUPLICATE_MESSAGES = {
    "uq_users_email": ("email", "An account with this email already exists."),
    "uq_users_phone": ("phone", "This phone number is already registered."),
}


# -- registration ------------------------------------------------------------------

def new_account_no() -> str:
    """A random 10-digit wallet number from 2000000000 to 9999999999. Numbers
    starting with 1 belong to the house accounts. Random, so numbers can't be
    guessed or counted."""
    return str(2_000_000_000 + secrets.randbelow(8_000_000_000))


def validate_registration(full_name, email, phone, password, password2) -> dict:
    """Field name -> error message. Empty when the form is fine."""
    errors = {}
    if not 1 <= len(full_name) <= 100:
        errors["full_name"] = "Enter your name (at most 100 characters)."
    if len(email) > 255 or not EMAIL_RE.fullmatch(email):
        errors["email"] = "Enter a valid email address."
    if not PHONE_RE.fullmatch(phone):
        errors["phone"] = "Enter a 10-digit phone number."
    if len(password) < 8:
        errors["password"] = "Use at least 8 characters."
    elif password != password2:
        errors["password2"] = "The two passwords don't match."
    return errors


def create_customer(conn, full_name, email, phone, password_hash) -> tuple[int, str]:
    """Inserts the user and their wallet in ONE transaction: both rows or
    neither. The only multi-statement write the app does itself (docs/SPEC.md
    3.3). Returns (user_id, account_no). A taken email or phone raises 1062."""
    conn.start_transaction()
    try:
        cur = conn.cursor()
        cur.execute("INSERT INTO users (full_name, email, phone, password_hash) "
                    "VALUES (%s, %s, %s, %s)", (full_name, email, phone, password_hash))
        user_id = cur.lastrowid
        for attempt in range(1, ACCOUNT_NO_TRIES + 1):
            account_no = new_account_no()
            try:
                cur.execute("INSERT INTO accounts (account_no, user_id) VALUES (%s, %s)",
                            (account_no, user_id))
                break
            except mysql.connector.IntegrityError as err:
                # A duplicate key fails only this statement: the transaction and
                # the user row survive, so we can try another number.
                if (err.errno != 1062 or "uq_accounts_account_no" not in err.msg
                        or attempt == ACCOUNT_NO_TRIES):
                    raise
        conn.commit()
        cur.close()
        return user_id, account_no
    except Exception:
        conn.rollback()                 # undoes the user row too: no user without a wallet
        raise


@router.get("/register")
def register_form(request: Request):
    if request.session.get("user_id"):
        return RedirectResponse(home_for(request.session["role"]), status_code=303)
    return render(request, "register.html", {"form": {}, "errors": {}})


@router.post("/register", dependencies=[Depends(verify_csrf)])
def register(request: Request, full_name: str = Form(""), email: str = Form(""),
             phone: str = Form(""), password: str = Form(""), password2: str = Form(""),
             conn=Depends(get_conn)):
    form = {"full_name": full_name.strip(), "email": email.strip().lower(),
            "phone": phone.strip()}             # never echo the passwords back
    errors = validate_registration(**form, password=password, password2=password2)
    if errors:
        return render(request, "register.html", {"form": form, "errors": errors},
                      status_code=400)

    # Hash before the transaction starts: Argon2 is slow on purpose, and
    # there's no reason to hold row locks while it runs.
    password_hash = hash_password(password)
    try:
        user_id, account_no = create_customer(conn, **form, password_hash=password_hash)
    except mysql.connector.IntegrityError as err:
        if err.errno != 1062:
            raise
        # No SELECT-first check for a taken email: two sign-ups at once could both
        # pass it. The UNIQUE key is race-free, and its name says which field.
        for key, (field, message) in DUPLICATE_MESSAGES.items():
            if key in err.msg:
                return render(request, "register.html",
                              {"form": form, "errors": {field: message}}, status_code=409)
        # Only left: an account number collided ACCOUNT_NO_TRIES times
        return render(request, "register.html",
                      {"form": form, "errors": {},
                       "error": "We couldn't open your wallet just now. Please try again."},
                      status_code=503)

    start_session(request, user_id, "CUSTOMER")
    flash(request, f"Welcome to LedgerGuard. Your wallet number is {account_no}.")
    return RedirectResponse("/dashboard", status_code=303)


# -- log in and log out ----------------------------------------------------------------

@router.get("/login")
def login_form(request: Request):
    if request.session.get("user_id"):
        return RedirectResponse(home_for(request.session["role"]), status_code=303)
    return render(request, "login.html")


@router.post("/login", dependencies=[Depends(verify_csrf)])
def login(request: Request, email: str = Form(""), password: str = Form(""),
          conn=Depends(get_conn)):
    email = email.strip().lower()
    user = fetch_one(conn,
                     "SELECT user_id, role, is_active, password_hash FROM users WHERE email = %s",
                     (email,))
    # One message for both cases, so the form does not reveal who has an account
    if not verify_password(password, user["password_hash"] if user else None):
        return render(request, "login.html",
                      {"error": "Wrong email or password.", "email": email}, status_code=400)
    if not user["is_active"]:
        return render(request, "login.html",
                      {"error": "This login has been disabled. Contact support.", "email": email},
                      status_code=403)

    start_session(request, user["user_id"], user["role"])
    return RedirectResponse(home_for(user["role"]), status_code=303)


@router.post("/logout", dependencies=[Depends(verify_csrf)])
def logout(request: Request):
    request.session.clear()
    flash(request, "You have logged out.")
    return RedirectResponse("/login", status_code=303)
