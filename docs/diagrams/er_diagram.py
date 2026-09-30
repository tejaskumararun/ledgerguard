"""Generates docs/er-diagram.svg (Chen notation) and, if Playwright is
installed, docs/er-diagram.png.

    python docs/diagrams/er_diagram.py            # SVG and PNG
    python docs/diagrams/er_diagram.py --no-png   # SVG only

Edit the NODES / ATTRS / EDGES tables below to change the diagram. The script
prints any overlapping shapes or crossing lines so the layout stays clean.
"""
import math
import sys
from pathlib import Path

try:
    from PIL import ImageFont          # optional: exact text widths for the layout
except ImportError:
    ImageFont = None

OUT_DIR = Path(__file__).resolve().parents[1]
FONT_FILE = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
W, H = 2800, 2010
TITLE = "LedgerGuard: Entity-Relationship Diagram (Chen notation)"

ATTR_FS, ENT_FS, REL_FS, CARD_FS, ROLE_FS = 17, 19, 15, 19, 14


def text_width(text, size, bold=False):
    try:
        font = ImageFont.truetype(FONT_BOLD if bold else FONT_FILE, size)
        return font.getlength(text)
    except (OSError, AttributeError):
        return len(text) * size * 0.6


# --------------------------------------------------------------------------- #
# Diagram content
#   node kinds:      entity | weak | rel | idrel
#   attribute kinds: attr | key | partial | derived | composite | multi
#   An attribute's owner is an entity or relationship name, or "OWNER.attr"
#   for the parts of a composite or multivalued attribute.
# --------------------------------------------------------------------------- #
NODES = {
    # entities
    "APPROVAL_REQUEST": dict(kind="entity", x=1250, y=255),
    "USER":             dict(kind="entity", x=1250, y=760),
    "AUDIT_ENTRY":      dict(kind="entity", x=600,  y=760),
    "ACCOUNT":          dict(kind="entity", x=1250, y=1260),
    "TRANSFER":         dict(kind="entity", x=1870, y=1260),
    "FRAUD_ALERT":      dict(kind="entity", x=2350, y=1260),
    "FRAUD_RULE":       dict(kind="entity", x=2350, y=1700),
    "LEDGER_ENTRY":     dict(kind="weak",   x=1560, y=1720),
    "POLICY":           dict(kind="entity", x=430,  y=1300),
    # relationships
    "REQUESTS":    dict(kind="rel",   x=1105, y=505),
    "DECIDES":     dict(kind="rel",   x=1395, y=505),
    "PERFORMS":    dict(kind="rel",   x=905,  y=760),
    "REVIEWS":     dict(kind="rel",   x=2350, y=760),
    "OWNS":        dict(kind="rel",   x=1105, y=1010),
    "SAVES_PAYEE": dict(kind="rel",   x=1410, y=1010),
    "SENDS":       dict(kind="rel",   x=1560, y=1175),
    "RECEIVES":    dict(kind="rel",   x=1560, y=1345),
    "REVERSES":    dict(kind="rel",   x=1870, y=1030),
    "RAISES":      dict(kind="rel",   x=2110, y=1260),
    "FIRES":       dict(kind="rel",   x=2350, y=1480),
    "POSTS_TO":    dict(kind="rel",   x=1370, y=1505),
    "HAS_ENTRY":   dict(kind="idrel", x=1760, y=1505),
}

ATTRS = [
    # label, x, y, owner, kind
    ("approval_id",   1005, 130, "APPROVAL_REQUEST", "key"),
    ("change_type",    935, 195, "APPROVAL_REQUEST", "attr"),
    ("target_id",      915, 260, "APPROVAL_REQUEST", "attr"),
    ("field_name",     935, 325, "APPROVAL_REQUEST", "attr"),
    ("new_value",     1000, 390, "APPROVAL_REQUEST", "attr"),
    ("status",        1495, 130, "APPROVAL_REQUEST", "attr"),
    ("reason",        1575, 195, "APPROVAL_REQUEST", "attr"),
    ("requested_at",  1610, 260, "APPROVAL_REQUEST", "attr"),
    ("decided_at",    1590, 325, "APPROVAL_REQUEST", "attr"),
    ("decision_note", 1510, 390, "APPROVAL_REQUEST", "attr"),

    ("user_id",       1035, 640, "USER", "key"),
    ("full_name",     1470, 640, "USER", "attr"),
    ("email",         1610, 700, "USER", "key"),
    ("phone",         1610, 820, "USER", "key"),
    ("password_hash", 1045, 820, "USER", "attr"),
    ("is_active",     1055, 885, "USER", "attr"),
    ("role",          1255, 905, "USER", "attr"),
    ("created_at",    1500, 895, "USER", "attr"),

    ("audit_id",       450, 630, "AUDIT_ENTRY", "key"),
    ("table_name",     600, 600, "AUDIT_ENTRY", "attr"),
    ("record_id",      750, 630, "AUDIT_ENTRY", "attr"),
    ("column_name",    420, 890, "AUDIT_ENTRY", "attr"),
    ("old_value",      600, 920, "AUDIT_ENTRY", "attr"),
    ("new_value",      760, 890, "AUDIT_ENTRY", "attr"),
    ("created_at",     385, 760, "AUDIT_ENTRY", "attr"),

    ("account_id",     985, 1175, "ACCOUNT", "key"),
    ("account_no",     955, 1255, "ACCOUNT", "key"),
    ("account_type",   985, 1335, "ACCOUNT", "attr"),
    ("status",         960, 1415, "ACCOUNT", "attr"),
    ("balance",       1185, 1470, "ACCOUNT", "derived"),
    ("created_at",    1055, 1105, "ACCOUNT", "attr"),
    ("limits",        1010, 1525, "ACCOUNT", "multi"),
    ("limit_type",     775, 1605, "ACCOUNT.limits", "attr"),
    ("current_amount", 930, 1655, "ACCOUNT.limits", "attr"),
    ("pending_amount", 1115, 1655, "ACCOUNT.limits", "attr"),
    ("pending_from",  1260, 1600, "ACCOUNT.limits", "attr"),

    ("nickname",      1600, 975, "SAVES_PAYEE", "attr"),
    ("added_at",      1600, 1045, "SAVES_PAYEE", "attr"),

    ("transfer_id",     1690, 1080, "TRANSFER", "key"),
    ("idempotency_key", 2080, 1080, "TRANSFER", "key"),
    ("transfer_type",   2080, 1160, "TRANSFER", "derived"),
    ("amount",          1720, 1420, "TRANSFER", "attr"),
    ("fee",             2050, 1440, "TRANSFER", "attr"),
    ("note",            2135, 1375, "TRANSFER", "attr"),
    ("created_at",      1930, 1485, "TRANSFER", "attr"),

    ("line_no",       1415, 1845, "LEDGER_ENTRY", "partial"),
    ("entry_side",    1560, 1885, "LEDGER_ENTRY", "derived"),
    ("amount",        1710, 1845, "LEDGER_ENTRY", "attr"),

    ("alert_id",      2465, 1075, "FRAUD_ALERT", "key"),
    ("severity",      2545, 1140, "FRAUD_ALERT", "attr"),
    ("details",       2580, 1210, "FRAUD_ALERT", "attr"),
    ("status",        2580, 1280, "FRAUD_ALERT", "attr"),
    ("review_note",   2555, 1350, "FRAUD_ALERT", "attr"),
    ("reviewed_at",   2525, 1425, "FRAUD_ALERT", "attr"),
    ("created_at",    2255, 1020, "FRAUD_ALERT", "attr"),

    ("rule_id",       2115, 1610, "FRAUD_RULE", "key"),
    ("rule_code",     2090, 1690, "FRAUD_RULE", "key"),
    ("rule_name",     2110, 1770, "FRAUD_RULE", "attr"),
    ("description",   2590, 1610, "FRAUD_RULE", "attr"),
    ("severity",      2610, 1690, "FRAUD_RULE", "attr"),
    ("is_active",     2590, 1770, "FRAUD_RULE", "attr"),
    ("thresholds",    2350, 1800, "FRAUD_RULE", "composite"),
    ("amount_threshold", 2085, 1905, "FRAUD_RULE.thresholds", "attr"),
    ("count_threshold",  2285, 1945, "FRAUD_RULE.thresholds", "attr"),
    ("window_minutes",   2485, 1945, "FRAUD_RULE.thresholds", "attr"),
    ("factor",           2650, 1905, "FRAUD_RULE.thresholds", "attr"),

    ("policy_id",      240, 1210, "POLICY", "key"),
    ("policy_code",    430, 1170, "POLICY", "key"),
    ("policy_value",   625, 1210, "POLICY", "attr"),
    ("unit",           250, 1390, "POLICY", "attr"),
    ("description",    560, 1420, "POLICY", "attr"),
]

# relationship, entity, cardinality, total participation of the entity,
# optional (dx, dy) where the line meets the entity, optional role name
EDGES = [
    ("REQUESTS",    "APPROVAL_REQUEST", "N", True),
    ("REQUESTS",    "USER",             "1", False),
    ("DECIDES",     "APPROVAL_REQUEST", "N", False),
    ("DECIDES",     "USER",             "1", False),
    ("PERFORMS",    "USER",             "1", False),
    ("PERFORMS",    "AUDIT_ENTRY",      "N", False),
    ("REVIEWS",     "USER",             "1", False),
    ("REVIEWS",     "FRAUD_ALERT",      "N", False),
    ("OWNS",        "USER",             "1", False),
    ("OWNS",        "ACCOUNT",          "1", False),
    ("SAVES_PAYEE", "USER",             "M", False),
    ("SAVES_PAYEE", "ACCOUNT",          "N", False),
    ("SENDS",       "ACCOUNT",          "1", False),
    ("SENDS",       "TRANSFER",         "N", True),
    ("RECEIVES",    "ACCOUNT",          "1", False),
    ("RECEIVES",    "TRANSFER",         "N", True),
    ("REVERSES",    "TRANSFER",         "1", False, (-45, -29), "original"),
    ("REVERSES",    "TRANSFER",         "1", False, (45, -29), "reversal"),
    ("POSTS_TO",    "ACCOUNT",          "1", False),
    ("POSTS_TO",    "LEDGER_ENTRY",     "N", True),
    ("HAS_ENTRY",   "TRANSFER",         "1", True),
    ("HAS_ENTRY",   "LEDGER_ENTRY",     "N", True),
    ("RAISES",      "TRANSFER",         "1", False),
    ("RAISES",      "FRAUD_ALERT",      "N", True),
    ("FIRES",       "FRAUD_RULE",       "1", False),
    ("FIRES",       "FRAUD_ALERT",      "N", True),
]

# --------------------------------------------------------------------------- #
# Geometry
# --------------------------------------------------------------------------- #
shapes = {}   # id -> dict(kind, x, y, w, h, label)


def add_shape(sid, kind, x, y, label):
    if kind in ("entity", "weak"):
        w, h = text_width(label, ENT_FS, True) + 44, 58
    elif kind in ("rel", "idrel"):
        w, h = text_width(label, REL_FS, True) * 1.55 + 46, 92
    else:
        w, h = text_width(label, ATTR_FS) + (44 if kind == "multi" else 34), (48 if kind == "multi" else 40)
    shapes[sid] = dict(kind=kind, x=x, y=y, w=w, h=h, label=label)


for name, n in NODES.items():
    add_shape(name, n["kind"], n["x"], n["y"], name)

attr_index = {}                      # "OWNER.label" -> shape id, for composite parents
lines = []                           # dict(a, b, double, pa, pb)
for i, (label, x, y, owner, kind) in enumerate(ATTRS):
    sid = f"a{i}:{owner}.{label}"
    add_shape(sid, kind, x, y, label)
    attr_index[f"{owner}.{label}"] = sid
for i, (label, x, y, owner, kind) in enumerate(ATTRS):
    sid = f"a{i}:{owner}.{label}"
    parent = attr_index.get(owner, owner)
    lines.append(dict(a=sid, b=parent, double=False,
                      pa=(x, y), pb=(shapes[parent]["x"], shapes[parent]["y"])))
for edge in EDGES:
    rel, ent, card, total = edge[:4]
    off = edge[4] if len(edge) > 4 else (0, 0)
    lines.append(dict(a=rel, b=ent, double=total,
                      pa=(shapes[rel]["x"], shapes[rel]["y"]),
                      pb=(shapes[ent]["x"] + off[0], shapes[ent]["y"] + off[1])))


def inside(sid, px, py, margin=0.0):
    s = shapes[sid]
    dx, dy = px - s["x"], py - s["y"]
    hw, hh = s["w"] / 2 + margin, s["h"] / 2 + margin
    if s["kind"] in ("entity", "weak"):
        return abs(dx) <= hw and abs(dy) <= hh
    if s["kind"] in ("rel", "idrel"):
        return abs(dx) / hw + abs(dy) / hh <= 1
    return (dx / hw) ** 2 + (dy / hh) ** 2 <= 1


def seg_intersect(p1, p2, p3, p4):
    def orient(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    d1, d2 = orient(p3, p4, p1), orient(p3, p4, p2)
    d3, d4 = orient(p1, p2, p3), orient(p1, p2, p4)
    return (d1 * d2 < 0) and (d3 * d4 < 0)


def check_layout():
    problems = []
    ids = list(shapes)
    ring = [k * math.pi / 16 for k in range(32)]
    for i, a in enumerate(ids):
        sa = shapes[a]
        for b in ids[i + 1:]:
            sb = shapes[b]
            if (abs(sa["x"] - sb["x"]) < (sa["w"] + sb["w"]) / 2 + 8 and
                    abs(sa["y"] - sb["y"]) < (sa["h"] + sb["h"]) / 2 + 6):
                hit = any(inside(b, sa["x"] + sa["w"] / 2 * math.cos(t) * 1.05,
                                 sa["y"] + sa["h"] / 2 * math.sin(t) * 1.1) for t in ring)
                hit = hit or any(inside(a, sb["x"] + sb["w"] / 2 * math.cos(t) * 1.05,
                                        sb["y"] + sb["h"] / 2 * math.sin(t) * 1.1) for t in ring)
                if hit:
                    problems.append(f"overlap: {a} / {b}")
    for ln in lines:
        (ax, ay), (bx, by) = ln["pa"], ln["pb"]
        for sid in ids:
            if sid in (ln["a"], ln["b"]):
                continue
            for k in range(1, 60):
                t = k / 60
                if inside(sid, ax + (bx - ax) * t, ay + (by - ay) * t, margin=3):
                    problems.append(f"line {ln['a']}->{ln['b']} crosses {sid}")
                    break
    for i, l1 in enumerate(lines):
        for l2 in lines[i + 1:]:
            if len({l1["a"], l1["b"], l2["a"], l2["b"]}) < 4:
                continue
            if seg_intersect(l1["pa"], l1["pb"], l2["pa"], l2["pb"]):
                problems.append(f"lines cross: {l1['a']}->{l1['b']} and {l2['a']}->{l2['b']}")
    for sid, s in shapes.items():
        if s["x"] - s["w"] / 2 < 10 or s["x"] + s["w"] / 2 > W - 10 or \
           s["y"] - s["h"] / 2 < 70 or s["y"] + s["h"] / 2 > H - 10:
            problems.append(f"outside canvas: {sid}")
    for sid, s in shapes.items():                         # keep clear of the legend
        if s["x"] - s["w"] / 2 < LEGEND[0] + LEGEND[2] + 10 and s["y"] + s["h"] / 2 > LEGEND[1] - 10:
            problems.append(f"under legend: {sid}")
    return problems


# --------------------------------------------------------------------------- #
# SVG
# --------------------------------------------------------------------------- #
INK = "#1d1d1f"
LINE = "#3c3c43"
ENT_FILL, ENT_STROKE = "#e8f0fe", "#1a4a9c"
REL_FILL, REL_STROKE = "#fff4d6", "#8a5a00"
ATT_FILL, ATT_STROKE = "#ffffff", "#5b5b63"
CARD_INK = "#b3261e"
FONT = "DejaVu Sans, Arial, Helvetica, sans-serif"
LEGEND = (30, 1600, 560, 380)        # x, y, width, height


def esc(t):
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def boundary_point(sid, tx, ty, start=None):
    """Where the line from the shape (or from `start` inside it) towards (tx, ty) leaves it."""
    s = shapes[sid]
    sx, sy = start if start else (s["x"], s["y"])
    dx, dy = tx - sx, ty - sy
    dist = math.hypot(dx, dy) or 1
    ux, uy = dx / dist, dy / dist
    lo, hi = 0.0, dist
    for _ in range(40):
        mid = (lo + hi) / 2
        if inside(sid, sx + ux * mid, sy + uy * mid, margin=0.5):
            lo = mid
        else:
            hi = mid
    return sx + ux * lo, sy + uy * lo, ux, uy


def svg():
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
           f'viewBox="0 0 {W} {H}" font-family="{FONT}">',
           f'<rect width="{W}" height="{H}" fill="#ffffff"/>',
           f'<text x="30" y="46" font-size="26" font-weight="700" fill="{INK}">{esc(TITLE)}</text>']

    for ln in lines:                                      # lines first, shapes on top
        (ax, ay), (bx, by) = ln["pa"], ln["pb"]
        if ln["double"]:
            L = math.hypot(bx - ax, by - ay)
            ox, oy = -(by - ay) / L * 3.2, (bx - ax) / L * 3.2
            for sgn in (1, -1):
                out.append(f'<line x1="{ax + sgn*ox:.1f}" y1="{ay + sgn*oy:.1f}" '
                           f'x2="{bx + sgn*ox:.1f}" y2="{by + sgn*oy:.1f}" stroke="{LINE}" stroke-width="1.6"/>')
        else:
            out.append(f'<line x1="{ax:.1f}" y1="{ay:.1f}" x2="{bx:.1f}" y2="{by:.1f}" '
                       f'stroke="{LINE}" stroke-width="1.6"/>')

    for sid, s in shapes.items():
        x, y, w, h, kind, label = s["x"], s["y"], s["w"], s["h"], s["kind"], s["label"]
        if kind in ("entity", "weak"):
            out.append(f'<rect x="{x - w/2:.1f}" y="{y - h/2:.1f}" width="{w:.1f}" height="{h}" '
                       f'fill="{ENT_FILL}" stroke="{ENT_STROKE}" stroke-width="2"/>')
            if kind == "weak":
                out.append(f'<rect x="{x - w/2 + 6:.1f}" y="{y - h/2 + 6:.1f}" width="{w - 12:.1f}" '
                           f'height="{h - 12}" fill="none" stroke="{ENT_STROKE}" stroke-width="1.6"/>')
            out.append(f'<text x="{x}" y="{y + ENT_FS*0.36:.1f}" font-size="{ENT_FS}" font-weight="700" '
                       f'text-anchor="middle" fill="{INK}">{esc(label)}</text>')
        elif kind in ("rel", "idrel"):
            pts = f"{x},{y - h/2} {x + w/2},{y} {x},{y + h/2} {x - w/2},{y}"
            out.append(f'<polygon points="{pts}" fill="{REL_FILL}" stroke="{REL_STROKE}" stroke-width="2"/>')
            if kind == "idrel":
                i = 9
                pts2 = f"{x},{y - h/2 + i} {x + w/2 - i*1.7},{y} {x},{y + h/2 - i} {x - w/2 + i*1.7},{y}"
                out.append(f'<polygon points="{pts2}" fill="none" stroke="{REL_STROKE}" stroke-width="1.6"/>')
            out.append(f'<text x="{x}" y="{y + REL_FS*0.36:.1f}" font-size="{REL_FS}" font-weight="700" '
                       f'text-anchor="middle" fill="{INK}">{esc(label)}</text>')
        else:
            dash = ' stroke-dasharray="7 5"' if kind == "derived" else ""
            out.append(f'<ellipse cx="{x}" cy="{y}" rx="{w/2:.1f}" ry="{h/2}" fill="{ATT_FILL}" '
                       f'stroke="{ATT_STROKE}" stroke-width="1.5"{dash}/>')
            if kind == "multi":
                out.append(f'<ellipse cx="{x}" cy="{y}" rx="{w/2 - 5:.1f}" ry="{h/2 - 5}" fill="none" '
                           f'stroke="{ATT_STROKE}" stroke-width="1.3"/>')
            ty = y + ATTR_FS * 0.36
            out.append(f'<text x="{x}" y="{ty:.1f}" font-size="{ATTR_FS}" text-anchor="middle" '
                       f'fill="{INK}">{esc(label)}</text>')
            if kind in ("key", "partial"):
                tw = text_width(label, ATTR_FS)
                dash = ' stroke-dasharray="5 4"' if kind == "partial" else ""
                out.append(f'<line x1="{x - tw/2:.1f}" y1="{ty + 3:.1f}" x2="{x + tw/2:.1f}" '
                           f'y2="{ty + 3:.1f}" stroke="{INK}" stroke-width="1.4"{dash}/>')

    for edge in EDGES:                                    # cardinalities and role names
        rel, ent, card = edge[:3]
        off = edge[4] if len(edge) > 4 else (0, 0)
        role = edge[5] if len(edge) > 5 else None
        r, e = shapes[rel], shapes[ent]
        if off == (0, 0):
            bx, by, ux, uy = boundary_point(ent, r["x"], r["y"])
        else:
            bx, by = e["x"] + off[0], e["y"] + off[1]
            dx, dy = r["x"] - bx, r["y"] - by
            dist = math.hypot(dx, dy)
            ux, uy = dx / dist, dy / dist
        side = 1 if (off[0] >= 0) else -1
        px, py = -uy * side, ux * side
        lx, ly = bx + ux * 22 + px * 13, by + uy * 22 + py * 13
        out.append(f'<text x="{lx:.1f}" y="{ly + CARD_FS*0.36:.1f}" font-size="{CARD_FS}" '
                   f'font-weight="700" text-anchor="middle" fill="{CARD_INK}">{card}</text>')
        if role:
            mx, my = (bx + r["x"]) / 2, (by + r["y"]) / 2
            anchor = "start" if off[0] > 0 else "end"
            out.append(f'<text x="{mx + (12 if off[0] > 0 else -12):.1f}" y="{my + 5:.1f}" '
                       f'font-size="{ROLE_FS}" font-style="italic" text-anchor="{anchor}" '
                       f'fill="#4a4a50">{esc(role)}</text>')

    out.append(legend())
    out.append("</svg>")
    return "\n".join(out)


def legend():
    x0, y0, lw, lh = LEGEND
    g = [f'<g font-size="15" fill="{INK}">',
         f'<rect x="{x0}" y="{y0}" width="{lw}" height="{lh}" rx="10" fill="#fafafa" stroke="#c7c7cc"/>',
         f'<text x="{x0+18}" y="{y0+32}" font-size="17" font-weight="700">Notation</text>']
    rows = [
        ("rect", "Entity"), ("weak", "Weak entity (identified through its owner)"),
        ("rel", "Relationship"), ("idrel", "Identifying relationship"),
        ("attr", "Attribute"), ("key", "Key attribute (underlined; an entity can have several)"),
        ("partial", "Partial key (dashed underline)"), ("derived", "Derived attribute (dashed)"),
        ("multi", "Multivalued attribute (double outline)"),
        ("double", "Total participation (double line)"),
        ("card", "1, M, N: cardinality; italics: role names"),
    ]
    for i, (kind, text) in enumerate(rows):
        cx, cy = x0 + 52, y0 + 64 + i * 28
        if kind == "rect":
            g.append(f'<rect x="{cx-26}" y="{cy-9}" width="52" height="18" fill="{ENT_FILL}" stroke="{ENT_STROKE}" stroke-width="1.6"/>')
        elif kind == "weak":
            g.append(f'<rect x="{cx-26}" y="{cy-10}" width="52" height="20" fill="{ENT_FILL}" stroke="{ENT_STROKE}" stroke-width="1.6"/>'
                     f'<rect x="{cx-22}" y="{cy-6}" width="44" height="12" fill="none" stroke="{ENT_STROKE}" stroke-width="1.2"/>')
        elif kind in ("rel", "idrel"):
            g.append(f'<polygon points="{cx},{cy-11} {cx+28},{cy} {cx},{cy+11} {cx-28},{cy}" fill="{REL_FILL}" stroke="{REL_STROKE}" stroke-width="1.6"/>')
            if kind == "idrel":
                g.append(f'<polygon points="{cx},{cy-6} {cx+17},{cy} {cx},{cy+6} {cx-17},{cy}" fill="none" stroke="{REL_STROKE}" stroke-width="1.2"/>')
        elif kind in ("attr", "key", "partial", "derived", "multi"):
            dash = ' stroke-dasharray="5 4"' if kind == "derived" else ""
            g.append(f'<ellipse cx="{cx}" cy="{cy}" rx="28" ry="10" fill="#fff" stroke="{ATT_STROKE}" stroke-width="1.4"{dash}/>')
            if kind == "multi":
                g.append(f'<ellipse cx="{cx}" cy="{cy}" rx="23" ry="6" fill="none" stroke="{ATT_STROKE}" stroke-width="1.2"/>')
            if kind in ("key", "partial"):
                dash = ' stroke-dasharray="4 3"' if kind == "partial" else ""
                g.append(f'<line x1="{cx-14}" y1="{cy+4}" x2="{cx+14}" y2="{cy+4}" stroke="{INK}" stroke-width="1.3"{dash}/>')
        elif kind == "double":
            g.append(f'<line x1="{cx-28}" y1="{cy-3}" x2="{cx+28}" y2="{cy-3}" stroke="{LINE}" stroke-width="1.5"/>'
                     f'<line x1="{cx-28}" y1="{cy+3}" x2="{cx+28}" y2="{cy+3}" stroke="{LINE}" stroke-width="1.5"/>')
        elif kind == "card":
            g.append(f'<text x="{cx}" y="{cy+6}" font-size="17" font-weight="700" text-anchor="middle" fill="{CARD_INK}">1  N</text>')
        g.append(f'<text x="{cx+46}" y="{cy+5}">{esc(text)}</text>')
    g.append("</g>")
    return "".join(g)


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
    problems = check_layout()
    for p in problems:
        print("LAYOUT:", p)
    svg_path = OUT_DIR / "er-diagram.svg"
    svg_path.write_text(svg(), encoding="utf-8")
    if "--no-png" not in sys.argv:
        render_png(svg_path, OUT_DIR / "er-diagram.png")
    print(f"{len(problems)} layout problems; wrote {svg_path}")
