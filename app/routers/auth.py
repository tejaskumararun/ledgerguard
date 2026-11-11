import random
import re

import mysql.connector
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from app.db import fetch_one, get_conn
from app.security import hash_password, home_for, verify_password
from app.templating import flash, render

router = APIRouter()

EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
PHONE_RE = re.compile(r"[0-9]{10}")


def validate(full_name, email, phone, password, password2) -> dict:
    errors = {}
    if not 1 <= len(full_name) <= 100:
        errors["full_name"] = "Enter your name (at most 100 characters)."
    if not EMAIL_RE.fullmatch(email):
        errors["email"] = "Enter a valid email address."
    if not PHONE_RE.fullmatch(phone):
        errors["phone"] = "Enter a 10-digit phone number."
    if len(password) < 8:
        errors["password"] = "Use at least 8 characters."
    elif password != password2:
        errors["password2"] = "The two passwords don't match."
    return errors


@router.get("/register")
def register_form(request: Request):
    return render(request, "register.html", {"form": {}, "errors": {}})


@router.post("/register")
def register(request: Request, full_name: str = Form(""), email: str = Form(""),
             phone: str = Form(""), password: str = Form(""), password2: str = Form(""),
             conn=Depends(get_conn)):
    form = {"full_name": full_name.strip(), "email": email.strip().lower(), "phone": phone.strip()}
    errors = validate(**form, password=password, password2=password2)
    if errors:
        return render(request, "register.html", {"form": form, "errors": errors}, status_code=400)

    # the user and the wallet are created together in one transaction
    account_no = str(random.randint(2000000000, 9999999999))
    conn.start_transaction()
    try:
        cur = conn.cursor()
        cur.execute("INSERT INTO users (full_name, email, phone, password_hash) "
                    "VALUES (%s, %s, %s, %s)",
                    (form["full_name"], form["email"], form["phone"], hash_password(password)))
        user_id = cur.lastrowid
        cur.execute("INSERT INTO accounts (account_no, user_id) VALUES (%s, %s)",
                    (account_no, user_id))
        cur.close()
        conn.commit()
    except mysql.connector.IntegrityError as err:
        conn.rollback()
        if "uq_users_email" in err.msg:
            errors["email"] = "An account with this email already exists."
        elif "uq_users_phone" in err.msg:
            errors["phone"] = "This phone number is already registered."
        else:
            raise
        return render(request, "register.html", {"form": form, "errors": errors}, status_code=409)

    request.session.clear()
    request.session["user_id"] = user_id
    request.session["role"] = "CUSTOMER"
    flash(request, f"Welcome to LedgerGuard. Your wallet number is {account_no}.")
    return RedirectResponse("/dashboard", status_code=303)


@router.get("/login")
def login_form(request: Request):
    if request.session.get("user_id"):
        return RedirectResponse(home_for(request.session["role"]), status_code=303)
    return render(request, "login.html")


@router.post("/login")
def login(request: Request, email: str = Form(""), password: str = Form(""),
          conn=Depends(get_conn)):
    email = email.strip().lower()
    user = fetch_one(conn, "SELECT user_id, role, is_active, password_hash FROM users WHERE email = %s",
                     (email,))
    if user is None or not verify_password(password, user["password_hash"]):
        return render(request, "login.html",
                      {"error": "Wrong email or password.", "email": email}, status_code=400)
    if not user["is_active"]:
        return render(request, "login.html",
                      {"error": "This login has been disabled.", "email": email}, status_code=403)

    request.session.clear()
    request.session["user_id"] = user["user_id"]
    request.session["role"] = user["role"]
    return RedirectResponse(home_for(user["role"]), status_code=303)


@router.post("/logout")
def logout(request: Request):
    request.session.clear()
    flash(request, "You have logged out.")
    return RedirectResponse("/login", status_code=303)
