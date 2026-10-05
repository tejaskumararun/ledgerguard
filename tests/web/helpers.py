"""Small helpers shared by the web tests."""
import html
import re

DEMO_PASSWORD = "demo1234"          # every seed user's password (db/seed.sql)


def csrf_from(page) -> str:
    """The CSRF token from a rendered page's hidden field."""
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)


def request_key_from(page) -> str:
    """The hidden request_key of a money form."""
    return re.search(r'name="request_key" value="([^"]*)"', page.text).group(1)


def scalar(conn, sql, params=()):
    """One value from a direct database query, for checking what a page did."""
    cur = conn.cursor()
    cur.execute(sql, params)
    row = cur.fetchone()
    cur.fetchall()
    cur.close()
    return row[0] if row else None


def text_of(page) -> str:
    """The page's visible text, roughly as a reader sees it: tags removed,
    entities such as &rarr; decoded, runs of whitespace collapsed. For
    matching sentences that a template wraps over lines or splits over tags."""
    text = html.unescape(re.sub(r"<[^>]+>", " ", page.text))
    return " ".join(text.split())


def login(client, email, password=DEMO_PASSWORD):
    token = csrf_from(client.get("/login"))
    return client.post("/login", data={"email": email, "password": password, "csrf_token": token})


def logout(client):
    """Ends the session (log in as someone else afterwards: /login sends a
    logged-in user home instead of showing the form)."""
    token = csrf_from(client.get("/dashboard"))
    return client.post("/logout", data={"csrf_token": token})
