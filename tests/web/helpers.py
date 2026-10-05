"""Small helpers shared by the web tests."""
import re

DEMO_PASSWORD = "demo1234"          # every seed user's password (db/seed.sql)


def csrf_from(page) -> str:
    """The CSRF token from a rendered page's hidden field."""
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)


def scalar(conn, sql, params=()):
    """One value from a direct database query, for checking what a page did."""
    cur = conn.cursor()
    cur.execute(sql, params)
    row = cur.fetchone()
    cur.fetchall()
    cur.close()
    return row[0] if row else None


def login(client, email, password=DEMO_PASSWORD):
    token = csrf_from(client.get("/login"))
    return client.post("/login", data={"email": email, "password": password, "csrf_token": token})
