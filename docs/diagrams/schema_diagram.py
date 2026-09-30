"""Generates docs/schema-diagram.svg (relational schema with foreign keys)
and, if Playwright is installed, docs/schema-diagram.png.

    python docs/diagrams/schema_diagram.py
"""
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parents[1]
W, H = 1900, 1240
TITLE = "LedgerGuard: Relational Schema (11 tables, 15 foreign keys; all id columns are UNSIGNED)"
FONT = "DejaVu Sans, Arial, Helvetica, sans-serif"
INK, MUTED, LINE = "#1d1d1f", "#6e6e73", "#3c3c43"
HEAD_FILL, HEAD_INK, BOX_STROKE = "#1a4a9c", "#ffffff", "#1a4a9c"
PK_FILL, FK_INK = "#fff4d6", "#8a5a00"
ROW_H, HEAD_H, BOX_W = 27, 36, 360

# table -> (x, y, [(column, type, keys)])
TABLES = {
    "users": (70, 110, [
        ("user_id", "INT", "PK"), ("full_name", "VARCHAR(100)", ""),
        ("email", "VARCHAR(255)", "UK"), ("phone", "VARCHAR(15)", "UK"),
        ("password_hash", "VARCHAR(255)", ""), ("role", "ENUM", ""),
        ("is_active", "BOOLEAN", ""), ("created_at", "DATETIME(6)", "")]),
    "audit_log": (70, 430, [
        ("audit_id", "BIGINT", "PK"), ("table_name", "VARCHAR(30)", ""),
        ("record_id", "BIGINT", ""), ("column_name", "VARCHAR(30)", ""),
        ("old_value", "VARCHAR(255)", ""), ("new_value", "VARCHAR(255)", ""),
        ("actor_user_id", "INT NULL", "FK"), ("created_at", "DATETIME(6)", "")]),
    "approval_requests": (70, 750, [
        ("approval_id", "BIGINT", "PK"), ("change_type", "ENUM", ""),
        ("target_id", "BIGINT", ""), ("field_name", "VARCHAR(30) NULL", ""),
        ("new_value", "VARCHAR(255) NULL", ""), ("reason", "VARCHAR(255)", ""),
        ("status", "ENUM", ""), ("requested_by", "INT", "FK"),
        ("requested_at", "DATETIME(6)", ""), ("decided_by", "INT NULL", "FK"),
        ("decided_at", "DATETIME(6) NULL", ""), ("decision_note", "VARCHAR(255)", "")]),
    "accounts": (540, 110, [
        ("account_id", "INT", "PK"), ("account_no", "CHAR(10)", "UK"),
        ("user_id", "INT NULL", "FK UK"), ("account_type", "ENUM", ""),
        ("status", "ENUM", ""), ("balance", "DECIMAL(14,2)", ""),
        ("created_at", "DATETIME(6)", "")]),
    "payees": (540, 430, [
        ("user_id", "INT", "PK FK UK1"), ("payee_account_id", "INT", "PK FK"),
        ("nickname", "VARCHAR(50)", "UK1"), ("added_at", "DATETIME(6)", "")]),
    "wallet_limits": (540, 640, [
        ("account_id", "INT", "PK FK"), ("limit_type", "ENUM", "PK"),
        ("current_amount", "DECIMAL(14,2)", ""), ("pending_amount", "DECIMAL(14,2) NULL", ""),
        ("pending_from", "DATETIME(6) NULL", "")]),
    "transfers": (1010, 110, [
        ("transfer_id", "BIGINT", "PK"), ("idempotency_key", "VARCHAR(64)", "UK"),
        ("from_account_id", "INT", "FK"), ("to_account_id", "INT", "FK"),
        ("amount", "DECIMAL(14,2)", ""), ("fee", "DECIMAL(14,2)", ""),
        ("reverses_transfer_id", "BIGINT NULL", "FK UK"), ("note", "VARCHAR(140)", ""),
        ("created_at", "DATETIME(6)", "")]),
    "ledger_entries": (1010, 480, [
        ("transfer_id", "BIGINT", "PK FK UK1"), ("line_no", "TINYINT", "PK"),
        ("account_id", "INT", "FK UK1"), ("amount", "DECIMAL(14,2)", "")]),
    "policies": (1010, 740, [
        ("policy_id", "SMALLINT", "PK"), ("policy_code", "VARCHAR(40)", "UK"),
        ("policy_value", "DECIMAL(14,2)", ""), ("unit", "ENUM", ""),
        ("description", "VARCHAR(255)", "")]),
    "fraud_alerts": (1480, 110, [
        ("alert_id", "BIGINT", "PK"), ("transfer_id", "BIGINT", "FK UK1"),
        ("rule_id", "SMALLINT", "FK UK1"), ("severity", "ENUM", ""),
        ("details", "VARCHAR(255)", ""), ("status", "ENUM", ""),
        ("reviewed_by", "INT NULL", "FK"), ("reviewed_at", "DATETIME(6)", ""),
        ("review_note", "VARCHAR(255)", ""), ("created_at", "DATETIME(6)", "")]),
    "fraud_rules": (1480, 515, [
        ("rule_id", "SMALLINT", "PK"), ("rule_code", "VARCHAR(30)", "UK"),
        ("rule_name", "VARCHAR(80)", ""), ("description", "VARCHAR(255)", ""),
        ("severity", "ENUM", ""), ("amount_threshold", "DECIMAL(14,2)", ""),
        ("count_threshold", "INT", ""), ("window_minutes", "INT", ""),
        ("factor", "DECIMAL(6,2)", ""), ("is_active", "BOOLEAN", "")]),
}


def row_y(table, column):
    x, y, cols = TABLES[table]
    idx = [c[0] for c in cols].index(column)
    return y + HEAD_H + idx * ROW_H + ROW_H / 2


def left(table):
    return TABLES[table][0]


def right(table):
    return TABLES[table][0] + BOX_W


def elbow(src_table, src_col, src_side, channel_x, dst_table, dst_col, dst_side, dy=0.0):
    """Source column edge -> vertical channel -> referenced column edge."""
    sx = right(src_table) if src_side == "right" else left(src_table)
    dx = right(dst_table) if dst_side == "right" else left(dst_table)
    sy, ty = row_y(src_table, src_col), row_y(dst_table, dst_col) + dy
    return [(sx, sy), (channel_x, sy), (channel_x, ty), (dx, ty)]


# Foreign keys as orthogonal routes. Channels and entry offsets are chosen so
# that no two routes cross: in each channel group, the route whose vertical is
# farther from the target box enters higher.
def routes():
    r = {}
    # into users.user_id, right side (gap between columns 1 and 2)
    r["accounts.user_id"] = elbow("accounts", "user_id", "left", 495, "users", "user_id", "right", 0)
    r["payees.user_id"] = elbow("payees", "user_id", "left", 470, "users", "user_id", "right", 6)
    # into users.user_id, left side
    r["audit_log.actor_user_id"] = elbow("audit_log", "actor_user_id", "left", 44,
                                         "users", "user_id", "left", 9)
    r["approval_requests.requested_by"] = elbow("approval_requests", "requested_by", "left", 30,
                                                "users", "user_id", "left", 3)
    r["approval_requests.decided_by"] = elbow("approval_requests", "decided_by", "left", 16,
                                              "users", "user_id", "left", -3)
    r["fraud_alerts.reviewed_by"] = [(right("fraud_alerts"), row_y("fraud_alerts", "reviewed_by")),
                                     (1865, row_y("fraud_alerts", "reviewed_by")),
                                     (1865, 78), (58, 78),
                                     (58, row_y("users", "user_id") - 9),
                                     (left("users"), row_y("users", "user_id") - 9)]
    # into accounts.account_id, right side (gap between columns 2 and 3)
    r["transfers.from_account_id"] = elbow("transfers", "from_account_id", "left", 985,
                                           "accounts", "account_id", "right", -10)
    r["transfers.to_account_id"] = elbow("transfers", "to_account_id", "left", 962,
                                         "accounts", "account_id", "right", -5)
    r["ledger_entries.account_id"] = elbow("ledger_entries", "account_id", "left", 944,
                                           "accounts", "account_id", "right", 0)
    r["wallet_limits.account_id"] = elbow("wallet_limits", "account_id", "right", 928,
                                          "accounts", "account_id", "right", 5)
    r["payees.payee_account_id"] = elbow("payees", "payee_account_id", "right", 912,
                                         "accounts", "account_id", "right", 10)
    # into transfers.transfer_id, right side (gap between columns 3 and 4)
    r["fraud_alerts.transfer_id"] = elbow("fraud_alerts", "transfer_id", "left", 1450,
                                          "transfers", "transfer_id", "right", -8)
    r["ledger_entries.transfer_id"] = elbow("ledger_entries", "transfer_id", "right", 1410,
                                            "transfers", "transfer_id", "right", 0)
    r["transfers.reverses_transfer_id"] = elbow("transfers", "reverses_transfer_id", "right", 1390,
                                                "transfers", "transfer_id", "right", 8)
    # into fraud_rules.rule_id, left side
    r["fraud_alerts.rule_id"] = elbow("fraud_alerts", "rule_id", "left", 1462,
                                      "fraud_rules", "rule_id", "left", 0)
    return r


def esc(t):
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def check_routes(r):
    """Report any two route segments that cross."""
    segs = []
    for name, pts in r.items():
        for a, b in zip(pts, pts[1:]):
            segs.append((name, a, b))

    def cross(s1, s2):
        (a, b), (c, d) = s1, s2
        if a[0] == b[0] and c[1] == d[1]:          # vertical vs horizontal
            v, h = (a, b), (c, d)
        elif a[1] == b[1] and c[0] == d[0]:
            v, h = (c, d), (a, b)
        else:
            return False
        x, (y1, y2) = v[0][0], sorted((v[0][1], v[1][1]))
        y, (x1, x2) = h[0][1], sorted((h[0][0], h[1][0]))
        return x1 < x < x2 and y1 < y < y2

    problems = []
    for i, (n1, a, b) in enumerate(segs):
        for n2, c, d in segs[i + 1:]:
            if n1 != n2 and cross((a, b), (c, d)):
                problems.append(f"{n1} crosses {n2}")
    return problems


def svg():
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" '
           f'font-family="{FONT}">',
           '<defs><marker id="arrow" viewBox="0 0 10 10" refX="9.5" refY="5" markerWidth="8" '
           'markerHeight="8" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" fill="#3c3c43"/></marker></defs>',
           f'<rect width="{W}" height="{H}" fill="#ffffff"/>',
           f'<text x="70" y="46" font-size="24" font-weight="700" fill="{INK}">{esc(TITLE)}</text>']

    for name, points in routes().items():
        d = "M" + " L".join(f"{x:.1f} {y:.1f}" for x, y in points)
        out.append(f'<path d="{d}" fill="none" stroke="{LINE}" stroke-width="1.5" marker-end="url(#arrow)"/>')
        sx, sy = points[0]
        out.append(f'<circle cx="{sx}" cy="{sy}" r="3.5" fill="{LINE}"/>')

    for table, (x, y, cols) in TABLES.items():
        h = HEAD_H + ROW_H * len(cols)
        out.append(f'<rect x="{x}" y="{y}" width="{BOX_W}" height="{h}" rx="8" fill="#ffffff" '
                   f'stroke="{BOX_STROKE}" stroke-width="2"/>')
        out.append(f'<path d="M{x} {y+8} a8 8 0 0 1 8 -8 h{BOX_W-16} a8 8 0 0 1 8 8 v{HEAD_H-8} h-{BOX_W} z" '
                   f'fill="{HEAD_FILL}"/>')
        out.append(f'<text x="{x+14}" y="{y+24}" font-size="18" font-weight="700" fill="{HEAD_INK}">'
                   f'{esc(table)}</text>')
        for i, (col, typ, keys) in enumerate(cols):
            ry = y + HEAD_H + i * ROW_H
            if "PK" in keys:
                out.append(f'<rect x="{x+1}" y="{ry}" width="{BOX_W-2}" height="{ROW_H}" fill="{PK_FILL}"/>')
            if i:
                out.append(f'<line x1="{x}" y1="{ry}" x2="{x+BOX_W}" y2="{ry}" stroke="#e5e5ea"/>')
            weight = ' font-weight="700"' if "PK" in keys else ""
            deco = ' text-decoration="underline"' if "PK" in keys else ""
            out.append(f'<text x="{x+14}" y="{ry+18.5}" font-size="15"{weight}{deco} fill="{INK}">{esc(col)}</text>')
            out.append(f'<text x="{x+200}" y="{ry+18.5}" font-size="13" fill="{MUTED}">{esc(typ)}</text>')
            if keys:
                colour = FK_INK if "FK" in keys else INK
                out.append(f'<text x="{x+BOX_W-12}" y="{ry+18.5}" font-size="12" font-weight="700" '
                           f'text-anchor="end" fill="{colour}">{esc(keys)}</text>')
        out.append(f'<rect x="{x}" y="{y}" width="{BOX_W}" height="{h}" rx="8" fill="none" '
                   f'stroke="{BOX_STROKE}" stroke-width="2"/>')

    lx, ly = 540, 1150
    out.append(f'<g font-size="14" fill="{INK}">'
               f'<rect x="{lx}" y="{ly-22}" width="1170" height="60" rx="8" fill="#fafafa" stroke="#c7c7cc"/>'
               f'<rect x="{lx+18}" y="{ly-8}" width="40" height="20" fill="{PK_FILL}" stroke="#c7c7cc"/>'
               f'<text x="{lx+68}" y="{ly+7}">PK: primary key (underlined)</text>'
               f'<text x="{lx+310}" y="{ly+7}"><tspan font-weight="700" fill="{FK_INK}">FK</tspan>: foreign key</text>'
               f'<text x="{lx+460}" y="{ly+7}"><tspan font-weight="700">UK</tspan>: unique, '
               f'<tspan font-weight="700">UK1</tspan>: unique together</text>'
               f'<circle cx="{lx+745}" cy="{ly+2}" r="3.5" fill="{LINE}"/>'
               f'<path d="M{lx+749} {ly+2} H{lx+815}" stroke="{LINE}" stroke-width="1.5" marker-end="url(#arrow)"/>'
               f'<text x="{lx+827}" y="{ly+7}">foreign key points to the key it references</text>'
               f'</g>')
    out.append("</svg>")
    return "\n".join(out)


def render_png(svg_path, png_path):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("Playwright not installed: skipped PNG")
        return
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": W, "height": H}, device_scale_factor=2)
        page.goto(svg_path.resolve().as_uri())
        page.screenshot(path=str(png_path))
        browser.close()


if __name__ == "__main__":
    for problem in check_routes(routes()):
        print("ROUTE:", problem)
    svg_path = OUT_DIR / "schema-diagram.svg"
    svg_path.write_text(svg(), encoding="utf-8")
    render_png(svg_path, OUT_DIR / "schema-diagram.png")
    print(f"{len(routes())} foreign keys drawn; wrote {svg_path}")
