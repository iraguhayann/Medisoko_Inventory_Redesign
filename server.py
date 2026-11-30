"""Medisoko backend: pharmacies request prices, wholesalers quote, pharmacies order.

Zero dependencies: only Python 3.9+ (http.server + sqlite3).
Run:  python seed.py   (once, demo data)   then   python server.py
"""
import datetime
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("MEDISOKO_DB", os.path.join(HERE, "medisoko.db"))
FRONTEND = next((p for p in (os.path.join(HERE, "index.html"),
                              os.path.join(HERE, "..", "frontend", "index.html"))
                 if os.path.exists(p)), None)
PAY_METHODS = ("Mobile Money", "Bank transfer", "Cash", "Credit (30 days)")

SCHEMA = """
CREATE TABLE IF NOT EXISTS orgs(id INTEGER PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN('pharmacy','wholesaler','admin')),
  name TEXT NOT NULL, district TEXT, phone TEXT, licence TEXT, verified INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, pw_hash TEXT NOT NULL,
  salt TEXT NOT NULL, role TEXT NOT NULL, org_id INTEGER NOT NULL REFERENCES orgs(id));
CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), expires_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS products(id TEXT PRIMARY KEY, name TEXT, strength TEXT, form TEXT, pack TEXT, base_price INTEGER,
  units_per_pack INTEGER NOT NULL DEFAULT 1, unit_label TEXT NOT NULL DEFAULT 'unit');
CREATE TABLE IF NOT EXISTS price_lists(wholesaler_id INTEGER, product_id TEXT, price INTEGER, in_stock INTEGER NOT NULL DEFAULT 0,
  packs_on_hand INTEGER NOT NULL DEFAULT 0, loose_units INTEGER NOT NULL DEFAULT 0,
  allow_loose_sales INTEGER NOT NULL DEFAULT 0, unit_price INTEGER, reorder_level INTEGER NOT NULL DEFAULT 0,
  updated_at INTEGER, PRIMARY KEY(wholesaler_id, product_id));
CREATE TABLE IF NOT EXISTS requests(id INTEGER PRIMARY KEY, pharmacy_id INTEGER NOT NULL, created_at INTEGER NOT NULL,
  needed_by TEXT, quote_deadline INTEGER NOT NULL DEFAULT 0, note TEXT, cancelled INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS request_items(id INTEGER PRIMARY KEY, request_id INTEGER NOT NULL, product_id TEXT,
  name TEXT NOT NULL, detail TEXT, qty INTEGER NOT NULL CHECK(qty>0),
  purchase_unit TEXT NOT NULL DEFAULT 'pack', units_per_pack INTEGER NOT NULL DEFAULT 1, unit_label TEXT NOT NULL DEFAULT 'units');
CREATE TABLE IF NOT EXISTS request_wholesalers(request_id INTEGER, wholesaler_id INTEGER, declined INTEGER NOT NULL DEFAULT 0,
  missed_at INTEGER, missed_reason TEXT, outcome TEXT, missed_seen_at INTEGER, PRIMARY KEY(request_id, wholesaler_id));
CREATE TABLE IF NOT EXISTS quotes(id INTEGER PRIMARY KEY, request_id INTEGER NOT NULL, wholesaler_id INTEGER NOT NULL,
  delivery_days INTEGER, valid_until TEXT, note TEXT, created_at INTEGER NOT NULL, UNIQUE(request_id, wholesaler_id));
CREATE TABLE IF NOT EXISTS quote_lines(quote_id INTEGER, item_id INTEGER, available INTEGER NOT NULL, price INTEGER, expiry TEXT,
  PRIMARY KEY(quote_id, item_id));
CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY, request_id INTEGER NOT NULL, wholesaler_id INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'sent', paid INTEGER NOT NULL DEFAULT 0, pay_method TEXT, created_at INTEGER NOT NULL,
  confirmed_at INTEGER, dispatched_at INTEGER, delivered_at INTEGER, paid_at INTEGER, UNIQUE(request_id, wholesaler_id));
CREATE TABLE IF NOT EXISTS order_lines(order_id INTEGER, item_id INTEGER, qty INTEGER, price INTEGER, PRIMARY KEY(order_id, item_id));
CREATE TABLE IF NOT EXISTS history(id INTEGER PRIMARY KEY, request_id INTEGER NOT NULL, at INTEGER NOT NULL, text TEXT NOT NULL);
"""


# ---------- small helpers ----------
class ApiError(Exception):
    def __init__(self, status, msg):
        self.status, self.msg = status, msg


def now():
    return int(time.time() * 1000)


def connect():
    db = sqlite3.connect(DB_PATH, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def init_db(db):
    db.executescript(SCHEMA)
    # Upgrade databases created by earlier Medisoko versions without deleting data.
    product_cols = {r[1] for r in db.execute("PRAGMA table_info(products)")}
    for name, declaration in (("units_per_pack", "INTEGER NOT NULL DEFAULT 1"),
                              ("unit_label", "TEXT NOT NULL DEFAULT 'unit'")):
        if name not in product_cols:
            db.execute(f"ALTER TABLE products ADD COLUMN {name} {declaration}")
    price_cols = {r[1] for r in db.execute("PRAGMA table_info(price_lists)")}
    migrations = (("packs_on_hand", "INTEGER NOT NULL DEFAULT 0"),
                  ("loose_units", "INTEGER NOT NULL DEFAULT 0"),
                  ("allow_loose_sales", "INTEGER NOT NULL DEFAULT 0"),
                  ("unit_price", "INTEGER"),
                  ("reorder_level", "INTEGER NOT NULL DEFAULT 0"),
                  ("updated_at", "INTEGER"))
    for name, declaration in migrations:
        if name not in price_cols:
            db.execute(f"ALTER TABLE price_lists ADD COLUMN {name} {declaration}")
    request_cols = {r[1] for r in db.execute("PRAGMA table_info(requests)")}
    if "quote_deadline" not in request_cols:
        db.execute("ALTER TABLE requests ADD COLUMN quote_deadline INTEGER NOT NULL DEFAULT 0")
    # Legacy requests receive a fresh 24-hour response window on upgrade. The old
    # application had no quote deadline, so do not retroactively mark them missed.
    db.execute("UPDATE requests SET quote_deadline=? WHERE quote_deadline IS NULL OR quote_deadline=0",
               (now() + 24 * 60 * 60 * 1000,))
    rw_cols = {r[1] for r in db.execute("PRAGMA table_info(request_wholesalers)")}
    if "missed_at" not in rw_cols:
        db.execute("ALTER TABLE request_wholesalers ADD COLUMN missed_at INTEGER")
    if "missed_reason" not in rw_cols:
        db.execute("ALTER TABLE request_wholesalers ADD COLUMN missed_reason TEXT")
    if "outcome" not in rw_cols:
        db.execute("ALTER TABLE request_wholesalers ADD COLUMN outcome TEXT")
    if "missed_seen_at" not in rw_cols:
        db.execute("ALTER TABLE request_wholesalers ADD COLUMN missed_seen_at INTEGER")
    request_item_cols = {r[1] for r in db.execute("PRAGMA table_info(request_items)")}
    for name, declaration in (("purchase_unit", "TEXT NOT NULL DEFAULT 'pack'"),
                              ("units_per_pack", "INTEGER NOT NULL DEFAULT 1"),
                              ("unit_label", "TEXT NOT NULL DEFAULT 'units'")):
        if name not in request_item_cols:
            db.execute(f"ALTER TABLE request_items ADD COLUMN {name} {declaration}")
    # Finish schema/data migrations before changing SQLite journal mode.
    db.commit()
    db.execute("PRAGMA journal_mode=WAL")
    db.commit()


def sha(t):
    return hashlib.sha256(t.encode()).hexdigest()


def hash_pw(pw, salt):
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 200_000).hex()


def create_user(db, email, pw, role, org_id):
    salt = secrets.token_hex(16)
    db.execute("INSERT INTO users(email,pw_hash,salt,role,org_id) VALUES(?,?,?,?,?)",
               (email, hash_pw(pw, salt), salt, role, org_id))


def s(body, key, required=True, maxlen=300):
    v = body.get(key)
    if v is None or v == "":
        if required:
            raise ApiError(400, f"{key} is required")
        return ""
    if not isinstance(v, str) or len(v) > maxlen:
        raise ApiError(400, f"{key} is invalid")
    return v.strip()


def pos_int(v, key):
    if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
        raise ApiError(400, f"{key} must be a positive whole number")
    return v


def nonneg_int(v, key):
    """Validate whole-number durations where zero is a meaningful same-day value."""
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        raise ApiError(400, f"{key} must be a whole number equal to or greater than zero")
    return v


def iso_date(v, key):
    try:
        return datetime.date.fromisoformat(v).isoformat()
    except (TypeError, ValueError):
        raise ApiError(400, f"{key} must be a date like 2026-12-31")


def hist(db, rid, text):
    db.execute("INSERT INTO history(request_id,at,text) VALUES(?,?,?)", (rid, now(), text))


def org_name(db, oid):
    r = db.execute("SELECT name FROM orgs WHERE id=?", (oid,)).fetchone()
    return r["name"] if r else "?"


def need_verified(u):
    if not u["verified"]:
        raise ApiError(403, "your licence has not been verified yet")


def finalize_missed_requests(db, request_id=None):
    """Close unquoted wholesaler opportunities when the response window ends or an order is awarded.

    This is run on reads and writes, so missed outcomes are persisted even without a background worker.
    The frontend polls the request list to surface the resulting notification while a wholesaler is signed in.
    """
    current = now()
    where_id = " AND r.id=?" if request_id is not None else ""
    rows = db.execute(
        "SELECT rw.request_id, rw.wholesaler_id, r.quote_deadline, "
        "CASE WHEN r.quote_deadline<=? THEN 'deadline' ELSE 'order_awarded' END AS reason "
        "FROM request_wholesalers rw JOIN requests r ON r.id=rw.request_id "
        "WHERE rw.declined=0 AND rw.missed_at IS NULL AND r.cancelled=0" + where_id + " "
        "AND NOT EXISTS (SELECT 1 FROM quotes q WHERE q.request_id=rw.request_id AND q.wholesaler_id=rw.wholesaler_id) "
        "AND (r.quote_deadline<=? OR EXISTS (SELECT 1 FROM orders o WHERE o.request_id=rw.request_id))",
        # The first timestamp is used by CASE; the final one is used by the expiry predicate.
        ([current, int(request_id), current] if request_id is not None else [current, current])).fetchall()
    for row in rows:
        reason = row["reason"]
        cur = db.execute(
            "UPDATE request_wholesalers SET missed_at=?, missed_reason=?, outcome='missed' "
            "WHERE request_id=? AND wholesaler_id=? AND missed_at IS NULL",
            (current, reason, row["request_id"], row["wholesaler_id"]))
        if cur.rowcount:
            name = org_name(db, row["wholesaler_id"])
            message = (f"{name} missed the quotation deadline — recorded as a loss" if reason == "deadline"
                       else f"{name} missed the opportunity before the order was awarded — recorded as a loss")
            hist(db, row["request_id"], message)


# ---------- routing ----------
ROUTES = []


def route(method, pattern, roles=()):
    """roles=None: public. roles=(): any logged-in user. Otherwise: only those roles."""
    def deco(fn):
        ROUTES.append((method, re.compile(pattern), fn, roles))
        return fn
    return deco


def auth(db, headers):
    h = headers.get("Authorization", "")
    if not h.startswith("Bearer "):
        raise ApiError(401, "login required")
    row = db.execute(
        "SELECT u.id, u.email, u.role, u.org_id, o.name org_name, o.verified FROM sessions se "
        "JOIN users u ON u.id=se.user_id JOIN orgs o ON o.id=u.org_id WHERE se.token_hash=? AND se.expires_at>?",
        (sha(h[7:]), now())).fetchone()
    if not row:
        raise ApiError(401, "session expired, please log in again")
    return dict(row)


# ---------- accounts ----------
@route("POST", r"/api/register", None)
def register(db, _u, b, _q):
    role = b.get("role")
    if role not in ("pharmacy", "wholesaler"):
        raise ApiError(400, "role must be pharmacy or wholesaler")
    email, pw = s(b, "email").lower(), s(b, "password", maxlen=200)
    if "@" not in email:
        raise ApiError(400, "email is invalid")
    if len(pw) < 8:
        raise ApiError(400, "password must be at least 8 characters")
    if db.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
        raise ApiError(409, "email already registered")
    oid = db.execute("INSERT INTO orgs(kind,name,district,phone,licence) VALUES(?,?,?,?,?)",
                     (role, s(b, "name"), s(b, "district", False), s(b, "phone", False), s(b, "licence"))).lastrowid
    create_user(db, email, pw, role, oid)
    return {"message": "Registered. An admin must verify your licence before you can trade."}


@route("POST", r"/api/login", None)
def login(db, _u, b, _q):
    email, pw = s(b, "email").lower(), s(b, "password", maxlen=200)
    u = db.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    if not u or not hmac.compare_digest(u["pw_hash"], hash_pw(pw, u["salt"])):
        raise ApiError(401, "wrong email or password")
    token = secrets.token_urlsafe(32)
    db.execute("INSERT INTO sessions VALUES(?,?,?)", (sha(token), u["id"], now() + 7 * 86400 * 1000))
    return {"token": token, "role": u["role"]}


@route("POST", r"/api/logout")
def logout(db, u, _b, _q):
    db.execute("DELETE FROM sessions WHERE user_id=?", (u["id"],))
    return {"ok": True}


@route("GET", r"/api/me")
def me(_db, u, _b, _q):
    return {k: u[k] for k in ("id", "email", "role", "org_id", "org_name", "verified")}


@route("GET", r"/api/admin/orgs", ("admin",))
def admin_orgs(db, _u, _b, _q):
    return [dict(r) for r in db.execute("SELECT * FROM orgs WHERE kind!='admin' ORDER BY verified, id")]


@route("POST", r"/api/admin/verify/(\d+)", ("admin",))
def admin_verify(db, _u, _b, _q, oid):
    if not db.execute("UPDATE orgs SET verified=1 WHERE id=? AND kind!='admin'", (int(oid),)).rowcount:
        raise ApiError(404, "organisation not found")
    return {"ok": True}


# ---------- catalogue & price lists ----------
@route("GET", r"/api/products")
def products(db, _u, _b, q):
    term = q.get("q", [""])[0].strip().lower()
    rows = db.execute("SELECT * FROM products WHERE lower(name) LIKE ? ORDER BY name LIMIT 100", (f"%{term}%",))
    return [dict(r) for r in rows]


@route("GET", r"/api/wholesalers", ("pharmacy",))
def wholesalers(db, _u, _b, _q):
    rows = db.execute("SELECT id,name,district,phone FROM orgs WHERE kind='wholesaler' AND verified=1 ORDER BY name")
    return [dict(r) for r in rows]


@route("GET", r"/api/price-list", ("wholesaler",))
def get_price_list(db, u, _b, _q):
    rows = db.execute(
        "SELECT p.id product_id, p.name, p.strength, p.form, p.pack, p.units_per_pack, p.unit_label, "
        "pl.price, COALESCE(pl.in_stock,0) in_stock, COALESCE(pl.packs_on_hand,0) packs_on_hand, "
        "COALESCE(pl.loose_units,0) loose_units, COALESCE(pl.allow_loose_sales,0) allow_loose_sales, "
        "pl.unit_price, COALESCE(pl.reorder_level,0) reorder_level, pl.updated_at "
        "FROM products p LEFT JOIN price_lists pl ON pl.product_id=p.id AND pl.wholesaler_id=? ORDER BY p.name",
        (u["org_id"],))
    return [dict(r) for r in rows]


def non_negative_int(value, key):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ApiError(400, f"{key} must be a non-negative whole number")
    return value


@route("PUT", r"/api/price-list", ("wholesaler",))
def put_price_list(db, u, b, _q):
    items = b.get("items")
    if not isinstance(items, list) or len(items) > 500:
        raise ApiError(400, "items must be a list")
    seen = set()
    for it in items:
        if not isinstance(it, dict):
            raise ApiError(400, "each item must be an object")
        pid = it.get("product_id")
        product = db.execute("SELECT units_per_pack FROM products WHERE id=?", (pid,)).fetchone() if isinstance(pid, str) else None
        if not product:
            raise ApiError(400, f"unknown product {pid}")
        if pid in seen:
            raise ApiError(400, f"product {pid} appears more than once")
        seen.add(pid)
        price = it.get("price")
        if price is not None:
            pos_int(price, "price")
        packs = non_negative_int(it.get("packs_on_hand", 0), "packs_on_hand")
        loose = non_negative_int(it.get("loose_units", 0), "loose_units")
        reorder = non_negative_int(it.get("reorder_level", 0), "reorder_level")
        allow_loose = it.get("allow_loose_sales", False)
        in_stock = it.get("in_stock", False)
        if not isinstance(allow_loose, bool) or not isinstance(in_stock, bool):
            raise ApiError(400, "allow_loose_sales and in_stock must be true or false")
        if allow_loose and int(product["units_per_pack"] or 1) <= 1:
            raise ApiError(400, "this product is sold as a single-unit pack; loose sales are not applicable")
        unit_price = it.get("unit_price")
        if unit_price is not None:
            pos_int(unit_price, "unit_price")
        if packs == 0 and (loose == 0 or not allow_loose):
            in_stock = False
        db.execute(
            "INSERT INTO price_lists(wholesaler_id,product_id,price,in_stock,packs_on_hand,loose_units,allow_loose_sales,unit_price,reorder_level,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(wholesaler_id,product_id) DO UPDATE SET "
            "price=excluded.price,in_stock=excluded.in_stock,packs_on_hand=excluded.packs_on_hand,"
            "loose_units=excluded.loose_units,allow_loose_sales=excluded.allow_loose_sales,"
            "unit_price=excluded.unit_price,reorder_level=excluded.reorder_level,updated_at=excluded.updated_at",
            (u["org_id"], pid, price, 1 if in_stock else 0, packs, loose, 1 if allow_loose else 0,
             unit_price, reorder, now()))
    return {"updated": len(items)}


# ---------- requests (pharmacy asks, wholesalers quote) ----------
@route("POST", r"/api/requests", ("pharmacy",))
def create_request(db, u, b, _q):
    need_verified(u)
    items, wids = b.get("items"), b.get("wholesaler_ids")
    if not isinstance(items, list) or not 0 < len(items) <= 100:
        raise ApiError(400, "items must be a list of 1 to 100 items")
    if not isinstance(wids, list) or not wids:
        raise ApiError(400, "choose at least one wholesaler")
    wids = list(dict.fromkeys(wids))
    for w in wids:
        if not isinstance(w, int) or not db.execute(
                "SELECT 1 FROM orgs WHERE id=? AND kind='wholesaler' AND verified=1", (w,)).fetchone():
            raise ApiError(400, f"wholesaler {w} is not available")
    needed_by = iso_date(b.get("needed_by"), "needed_by") if b.get("needed_by") else ""
    quote_window_hours = b.get("quote_window_hours", 24)
    if isinstance(quote_window_hours, bool) or not isinstance(quote_window_hours, int) or quote_window_hours not in (6, 12, 24, 48):
        raise ApiError(400, "quote_window_hours must be 6, 12, 24 or 48")
    created = now()
    quote_deadline = created + quote_window_hours * 60 * 60 * 1000
    rid = db.execute("INSERT INTO requests(pharmacy_id,created_at,needed_by,quote_deadline,note) VALUES(?,?,?,?,?)",
                     (u["org_id"], created, needed_by, quote_deadline, s(b, "note", False, 1000))).lastrowid
    for it in items:
        if not isinstance(it, dict):
            raise ApiError(400, "each item must be an object")
        qty = pos_int(it.get("qty"), "qty")
        p = db.execute("SELECT * FROM products WHERE id=?", (it.get("product_id"),)).fetchone() if it.get("product_id") else None
        if p:
            name, detail = p["name"], " · ".join(x for x in (p["strength"], p["form"], p["pack"]) if x and x != "—")
            purchase_unit = it.get("purchase_unit", "pack")
            if purchase_unit not in ("pack", "unit"):
                raise ApiError(400, "purchase_unit must be pack or unit")
            units_per_pack = max(1, int(p["units_per_pack"] or 1))
            unit_label = p["unit_label"] or "units"
            if purchase_unit == "unit" and units_per_pack <= 1:
                raise ApiError(400, "this product is only available in its complete pack")
        else:
            name, detail = s(it, "name", maxlen=150), s(it, "detail", False, 150) or "Custom item"
            purchase_unit, units_per_pack, unit_label = "pack", 1, "units"
        db.execute("INSERT INTO request_items(request_id,product_id,name,detail,qty,purchase_unit,units_per_pack,unit_label) "
                   "VALUES(?,?,?,?,?,?,?,?)",
                   (rid, p["id"] if p else None, name, detail, qty, purchase_unit, units_per_pack, unit_label))
    for w in wids:
        db.execute("INSERT INTO request_wholesalers(request_id,wholesaler_id) VALUES(?,?)", (rid, w))
    hist(db, rid, f"Request sent to {len(wids)} wholesaler(s)")
    return {"id": rid}


def load_request(db, u, rid):
    r = db.execute("SELECT * FROM requests WHERE id=?", (rid,)).fetchone()
    ok = False
    if r and u["role"] == "pharmacy":
        ok = r["pharmacy_id"] == u["org_id"]
    elif r and u["role"] == "wholesaler":
        ok = bool(db.execute("SELECT 1 FROM request_wholesalers WHERE request_id=? AND wholesaler_id=?",
                             (rid, u["org_id"])).fetchone())
    if not ok:
        raise ApiError(404, "request not found")  # 404, not 403: do not reveal that it exists
    return r


@route("GET", r"/api/requests")
def list_requests(db, u, _b, _q):
    finalize_missed_requests(db)
    if u["role"] == "pharmacy":
        rows = db.execute(
            "SELECT r.id, r.created_at, r.needed_by, r.quote_deadline, r.cancelled, "
            "(SELECT COUNT(*) FROM request_items WHERE request_id=r.id) items, "
            "(SELECT COUNT(*) FROM request_wholesalers WHERE request_id=r.id) invited, "
            "(SELECT COUNT(*) FROM quotes WHERE request_id=r.id) quotes_received, "
            "(SELECT COUNT(*) FROM orders WHERE request_id=r.id) orders "
            "FROM requests r WHERE r.pharmacy_id=? ORDER BY r.id DESC", (u["org_id"],))
    elif u["role"] == "wholesaler":
        rows = db.execute(
            "SELECT r.id, r.created_at, r.needed_by, r.quote_deadline, r.cancelled, rw.declined, rw.missed_at, rw.missed_reason, rw.outcome, rw.missed_seen_at, "
            "(SELECT COUNT(*) FROM request_items WHERE request_id=r.id) items, "
            "(SELECT COUNT(*) FROM quotes WHERE request_id=r.id AND wholesaler_id=rw.wholesaler_id) quoted, "
            "(SELECT status FROM orders WHERE request_id=r.id AND wholesaler_id=rw.wholesaler_id) order_status "
            "FROM requests r JOIN request_wholesalers rw ON rw.request_id=r.id WHERE rw.wholesaler_id=? ORDER BY r.id DESC",
            (u["org_id"],))
    else:
        raise ApiError(403, "not allowed for your role")
    return [dict(r) for r in rows]


@route("GET", r"/api/requests/(\d+)")
def get_request(db, u, _b, _q, rid):
    rid = int(rid)
    r = load_request(db, u, rid)
    finalize_missed_requests(db, rid)
    r = db.execute("SELECT * FROM requests WHERE id=?", (rid,)).fetchone()
    mine = u["role"] == "wholesaler"
    out = {"id": rid, "created_at": r["created_at"], "needed_by": r["needed_by"],
           "quote_deadline": r["quote_deadline"], "note": r["note"], "cancelled": bool(r["cancelled"])}
    out["items"] = [dict(x) for x in db.execute("SELECT * FROM request_items WHERE request_id=?", (rid,))]
    # Privacy rule: a wholesaler sees ONLY its own quote/order and never who else was invited.
    who, args = (" AND wholesaler_id=?", (rid, u["org_id"])) if mine else ("", (rid,))
    out["wholesalers"] = [{"id": x["wholesaler_id"], "name": org_name(db, x["wholesaler_id"]),
                           "declined": bool(x["declined"]), "missed_at": x["missed_at"],
                           "missed_reason": x["missed_reason"], "outcome": x["outcome"],
                           "missed_seen_at": x["missed_seen_at"]}
                          for x in db.execute("SELECT * FROM request_wholesalers WHERE request_id=?" + who, args)]
    out["quotes"] = {}
    for qu in db.execute("SELECT * FROM quotes WHERE request_id=?" + who, args):
        lines = {x["item_id"]: {"available": bool(x["available"]), "price": x["price"], "expiry": x["expiry"]}
                 for x in db.execute("SELECT * FROM quote_lines WHERE quote_id=?", (qu["id"],))}
        out["quotes"][qu["wholesaler_id"]] = {"delivery_days": qu["delivery_days"], "valid_until": qu["valid_until"],
                                              "note": qu["note"], "created_at": qu["created_at"], "lines": lines}
    out["orders"] = []
    for o in db.execute("SELECT * FROM orders WHERE request_id=?" + who, args):
        d = dict(o)
        d["wholesaler_name"] = org_name(db, o["wholesaler_id"])
        d["lines"] = [dict(x) for x in db.execute("SELECT * FROM order_lines WHERE order_id=?", (o["id"],))]
        d["total"] = sum(x["qty"] * x["price"] for x in d["lines"])
        out["orders"].append(d)
    if mine:
        ph = db.execute("SELECT name, district FROM orgs WHERE id=?", (r["pharmacy_id"],)).fetchone()
        out["pharmacy"] = dict(ph)
    out["history"] = [dict(x) for x in db.execute("SELECT at,text FROM history WHERE request_id=? ORDER BY at,id", (rid,))]
    return out


@route("POST", r"/api/requests/(\d+)/acknowledge", ("wholesaler",))
def acknowledge_missed(db, u, _b, _q, rid):
    """Mark a persisted missed-opportunity notification as seen by this wholesaler."""
    rid = int(rid)
    load_request(db, u, rid)
    finalize_missed_requests(db, rid)
    row = db.execute(
        "SELECT missed_at, missed_seen_at FROM request_wholesalers WHERE request_id=? AND wholesaler_id=?",
        (rid, u["org_id"])).fetchone()
    if not row or not row["missed_at"]:
        raise ApiError(409, "There is no missed-opportunity notification to acknowledge.")
    if not row["missed_seen_at"]:
        db.execute("UPDATE request_wholesalers SET missed_seen_at=? WHERE request_id=? AND wholesaler_id=?",
                   (now(), rid, u["org_id"]))
    return {"ok": True, "seen": True}


@route("POST", r"/api/requests/(\d+)/quotes", ("wholesaler",))
def submit_quote(db, u, b, _q, rid):
    need_verified(u)
    rid = int(rid)
    r = load_request(db, u, rid)
    finalize_missed_requests(db, rid)
    r = db.execute("SELECT * FROM requests WHERE id=?", (rid,)).fetchone()
    if r["cancelled"] or db.execute("SELECT 1 FROM orders WHERE request_id=?", (rid,)).fetchone():
        raise ApiError(409, "This request is closed. The pharmacy has cancelled it or already awarded the order.")
    participation = db.execute("SELECT declined, missed_at FROM request_wholesalers WHERE request_id=? AND wholesaler_id=?",
                               (rid, u["org_id"])).fetchone()
    if participation["declined"]:
        raise ApiError(409, "You declined this request; a quotation cannot be submitted now.")
    if participation["missed_at"] or (r["quote_deadline"] and r["quote_deadline"] <= now()):
        raise ApiError(409, "You missed the quotation deadline. This opportunity has been recorded as a loss; late quotations are closed.")
    days = nonneg_int(b.get("delivery_days"), "delivery_days")
    valid = iso_date(b.get("valid_until"), "valid_until")
    item_ids = {x["id"] for x in db.execute("SELECT id FROM request_items WHERE request_id=?", (rid,))}
    lines = b.get("lines")
    if not isinstance(lines, list) or not lines:
        raise ApiError(400, "lines must be a list")
    clean, seen = [], set()
    for ln in lines:
        if not isinstance(ln, dict):
            raise ApiError(400, "each line must be an object")
        iid = ln.get("item_id")
        if iid not in item_ids or iid in seen:
            raise ApiError(400, f"item {iid} is not part of this request (or repeated)")
        seen.add(iid)
        if ln.get("available"):
            requested_price = pos_int(ln.get("price"), "price")
            item = db.execute("SELECT product_id, qty FROM request_items WHERE id=?", (iid,)).fetchone()
            if item and item["product_id"]:
                request_item = db.execute("SELECT purchase_unit, units_per_pack FROM request_items WHERE id=?", (iid,)).fetchone()
                stock = db.execute("SELECT in_stock, packs_on_hand, loose_units, allow_loose_sales FROM price_lists "
                                   "WHERE wholesaler_id=? AND product_id=?", (u["org_id"], item["product_id"])).fetchone()
                if request_item and request_item["purchase_unit"] == "unit":
                    total_units = ((stock["packs_on_hand"] * request_item["units_per_pack"] + stock["loose_units"])
                                   if stock else 0)
                    enough = bool(stock and stock["in_stock"] and stock["allow_loose_sales"] and total_units >= item["qty"])
                else:
                    enough = bool(stock and stock["in_stock"] and stock["packs_on_hand"] >= item["qty"])
                if not enough:
                    raise ApiError(409, "insufficient inventory for this item; update your Inventory before quoting")
            clean.append((iid, 1, requested_price, iso_date(ln["expiry"], "expiry") if ln["expiry"] else ""))
        else:
            clean.append((iid, 0, None, ""))
    if not any(c[1] for c in clean):
        raise ApiError(400, "quote at least one available item, or decline the request")
    old = db.execute("SELECT id FROM quotes WHERE request_id=? AND wholesaler_id=?", (rid, u["org_id"])).fetchone()
    if old:
        qid = old["id"]
        db.execute("DELETE FROM quote_lines WHERE quote_id=?", (qid,))
        db.execute("UPDATE quotes SET delivery_days=?, valid_until=?, note=? WHERE id=?", (days, valid, s(b, "note", False, 500), qid))
    else:
        qid = db.execute("INSERT INTO quotes(request_id,wholesaler_id,delivery_days,valid_until,note,created_at) VALUES(?,?,?,?,?,?)",
                         (rid, u["org_id"], days, valid, s(b, "note", False, 500), now())).lastrowid
    db.executemany("INSERT INTO quote_lines VALUES(?,?,?,?,?)", [(qid,) + c for c in clean])
    hist(db, rid, f"{u['org_name']} {'updated' if old else 'sent'} prices")
    return {"quote_id": qid}


@route("POST", r"/api/requests/(\d+)/decline", ("wholesaler",))
def decline(db, u, _b, _q, rid):
    rid = int(rid)
    load_request(db, u, rid)
    finalize_missed_requests(db, rid)
    part = db.execute("SELECT missed_at FROM request_wholesalers WHERE request_id=? AND wholesaler_id=?",
                      (rid, u["org_id"])).fetchone()
    if part and part["missed_at"]:
        raise ApiError(409, "The quotation deadline has passed; this request is already recorded as missed.")
    if db.execute("SELECT 1 FROM quotes WHERE request_id=? AND wholesaler_id=?", (rid, u["org_id"])).fetchone():
        raise ApiError(409, "you already sent a quote")
    db.execute("UPDATE request_wholesalers SET declined=1, outcome='declined' WHERE request_id=? AND wholesaler_id=?", (rid, u["org_id"]))
    hist(db, rid, f"{u['org_name']} declined")
    return {"ok": True}


@route("POST", r"/api/requests/(\d+)/cancel", ("pharmacy",))
def cancel(db, u, _b, _q, rid):
    rid = int(rid)
    r = load_request(db, u, rid)
    if r["cancelled"] or db.execute("SELECT 1 FROM orders WHERE request_id=?", (rid,)).fetchone():
        raise ApiError(409, "cannot cancel: already cancelled or ordered")
    db.execute("UPDATE requests SET cancelled=1 WHERE id=?", (rid,))
    hist(db, rid, "Request cancelled")
    return {"ok": True}


@route("POST", r"/api/requests/(\d+)/place", ("pharmacy",))
def place(db, u, b, _q, rid):
    """selection = {"<item_id>": <wholesaler_id>}: which wholesaler supplies each item. Creates one order per wholesaler."""
    need_verified(u)
    rid = int(rid)
    r = load_request(db, u, rid)
    if r["cancelled"] or db.execute("SELECT 1 FROM orders WHERE request_id=?", (rid,)).fetchone():
        raise ApiError(409, "this request is cancelled or already ordered")
    sel = b.get("selection")
    if not isinstance(sel, dict) or not sel:
        raise ApiError(400, "selection must say which wholesaler supplies which item")
    qty = {x["id"]: x["qty"] for x in db.execute("SELECT id, qty FROM request_items WHERE request_id=?", (rid,))}
    today, by_w = datetime.date.today().isoformat(), {}
    for k, w in sel.items():
        try:
            iid, w = int(k), int(w)
        except (TypeError, ValueError):
            raise ApiError(400, "selection must map item ids to wholesaler ids")
        if iid not in qty:
            raise ApiError(400, f"item {iid} is not part of this request")
        ql = db.execute("SELECT l.available, l.price, q.valid_until FROM quote_lines l JOIN quotes q ON q.id=l.quote_id "
                        "WHERE q.request_id=? AND q.wholesaler_id=? AND l.item_id=?", (rid, w, iid)).fetchone()
        if not ql or not ql["available"] or not ql["price"]:
            raise ApiError(400, f"item {iid}: that wholesaler has no price for it")
        if ql["valid_until"] < today:
            raise ApiError(409, f"item {iid}: the quote has expired")
        by_w.setdefault(w, []).append((iid, ql["price"]))
    ids, total = [], 0
    for w, lines in by_w.items():
        oid = db.execute("INSERT INTO orders(request_id,wholesaler_id,created_at) VALUES(?,?,?)", (rid, w, now())).lastrowid
        for iid, price in lines:  # price is copied now ("snapshot") so later price changes cannot alter this order
            db.execute("INSERT INTO order_lines VALUES(?,?,?,?)", (oid, iid, qty[iid], price))
            product = db.execute("SELECT product_id, purchase_unit, units_per_pack FROM request_items WHERE id=?", (iid,)).fetchone()
            if product and product["product_id"]:
                if product["purchase_unit"] == "unit":
                    stock = db.execute("SELECT packs_on_hand, loose_units, allow_loose_sales, in_stock FROM price_lists "
                                       "WHERE wholesaler_id=? AND product_id=?", (w, product["product_id"])).fetchone()
                    total_units = ((stock["packs_on_hand"] * product["units_per_pack"] + stock["loose_units"])
                                   if stock else 0)
                    if not stock or not stock["in_stock"] or not stock["allow_loose_sales"] or total_units < qty[iid]:
                        raise ApiError(409, "inventory changed before the order was placed; ask the wholesaler to refresh its stock")
                    remaining_units = total_units - qty[iid]
                    new_packs, new_loose = divmod(remaining_units, product["units_per_pack"])
                    db.execute("UPDATE price_lists SET packs_on_hand=?, loose_units=?, in_stock=?, updated_at=? "
                               "WHERE wholesaler_id=? AND product_id=?",
                               (new_packs, new_loose, 1 if remaining_units > 0 else 0, now(), w, product["product_id"]))
                else:
                    updated = db.execute(
                        "UPDATE price_lists SET packs_on_hand=packs_on_hand-?, updated_at=? "
                        "WHERE wholesaler_id=? AND product_id=? AND in_stock=1 AND packs_on_hand>=?",
                        (qty[iid], now(), w, product["product_id"], qty[iid]))
                    if updated.rowcount != 1:
                        raise ApiError(409, "inventory changed before the order was placed; ask the wholesaler to refresh its stock")
                    remaining = db.execute("SELECT packs_on_hand, loose_units, allow_loose_sales FROM price_lists WHERE wholesaler_id=? AND product_id=?",
                                           (w, product["product_id"])).fetchone()
                    if remaining["packs_on_hand"] == 0 and not (remaining["loose_units"] and remaining["allow_loose_sales"]):
                        db.execute("UPDATE price_lists SET in_stock=0 WHERE wholesaler_id=? AND product_id=?",
                                   (w, product["product_id"]))
            total += qty[iid] * price
        ids.append(oid)
    # Persist each supplier's outcome without exposing other suppliers' quote/order details.
    participants = db.execute("SELECT wholesaler_id FROM request_wholesalers WHERE request_id=?", (rid,)).fetchall()
    for participant in participants:
        wid = participant["wholesaler_id"]
        if wid in by_w:
            outcome = "won"
        elif db.execute("SELECT 1 FROM quotes WHERE request_id=? AND wholesaler_id=?", (rid, wid)).fetchone():
            outcome = "lost"
        else:
            continue  # finalize_missed_requests will mark this unquoted supplier as missed
        db.execute("UPDATE request_wholesalers SET outcome=? WHERE request_id=? AND wholesaler_id=?",
                   (outcome, rid, wid))
    hist(db, rid, f"Order placed with {len(ids)} wholesaler(s), total {total} RWF")
    # Any invited supplier who never submitted prices loses the opportunity as soon as the
    # pharmacy awards the order, even when the advertised quote deadline had not arrived yet.
    finalize_missed_requests(db, rid)
    return {"orders": ids, "total": total}


# ---------- orders ----------
def load_order(db, u, oid):
    o = db.execute("SELECT o.*, r.pharmacy_id FROM orders o JOIN requests r ON r.id=o.request_id WHERE o.id=?", (oid,)).fetchone()
    mine = o and ((u["role"] == "pharmacy" and o["pharmacy_id"] == u["org_id"]) or
                  (u["role"] == "wholesaler" and o["wholesaler_id"] == u["org_id"]))
    if not mine:
        raise ApiError(404, "order not found")
    return o


# action: (from_status, to_status, who may do it, timestamp column)
TRANSITIONS = {"confirm": ("sent", "confirmed", "wholesaler", "confirmed_at"),
               "dispatch": ("confirmed", "dispatched", "wholesaler", "dispatched_at"),
               "deliver": ("dispatched", "delivered", "wholesaler", "delivered_at"),
               "receive": ("dispatched", "delivered", "pharmacy", "delivered_at")}


@route("POST", r"/api/orders/(\d+)/status", ("pharmacy", "wholesaler"))
def order_status(db, u, b, _q, oid):
    o = load_order(db, u, int(oid))
    t = TRANSITIONS.get(b.get("action"))
    if not t:
        raise ApiError(400, "action must be confirm, dispatch, deliver or receive")
    frm, to, who, col = t
    if u["role"] != who:
        raise ApiError(403, f"only the {who} can do this")
    if o["status"] != frm:
        raise ApiError(409, f"order is '{o['status']}', it must be '{frm}' first")
    db.execute(f"UPDATE orders SET status=?, {col}=? WHERE id=?", (to, now(), o["id"]))  # col comes from the fixed table above
    hist(db, o["request_id"], f"{org_name(db, o['wholesaler_id'])}: order {to}")
    return {"status": to}


@route("POST", r"/api/orders/(\d+)/pay", ("pharmacy",))
def pay(db, u, b, _q, oid):
    o = load_order(db, u, int(oid))
    if b.get("method") not in PAY_METHODS:
        raise ApiError(400, "method must be one of: " + ", ".join(PAY_METHODS))
    if o["paid"] or o["status"] == "sent":
        raise ApiError(409, "already paid, or the wholesaler has not confirmed yet")
    db.execute("UPDATE orders SET paid=1, pay_method=?, paid_at=? WHERE id=?", (b["method"], now(), o["id"]))
    hist(db, o["request_id"], f"Paid {org_name(db, o['wholesaler_id'])} by {b['method']}")
    return {"paid": True}


# ---------- HTTP plumbing ----------
class Handler(BaseHTTPRequestHandler):
    def send(self, status, data, ctype="application/json"):
        body = json.dumps(data).encode() if ctype == "application/json" else data
        self.send_response(status)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype != "application/json" else ""))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def handle_any(self, method):
        u = urlparse(self.path)
        if not u.path.startswith("/api/"):
            if method == "GET" and u.path in ("/", "/index.html") and os.path.exists(FRONTEND):
                return self.send(200, open(FRONTEND, "rb").read(), "text/html")
            return self.send(404, {"error": "not found"})
        db = connect()
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 1_000_000:
                raise ApiError(413, "request too large")
            try:
                body = json.loads(self.rfile.read(n)) if n else {}
            except ValueError:
                raise ApiError(400, "invalid JSON")
            if not isinstance(body, dict):
                raise ApiError(400, "JSON body must be an object")
            for m, rx, fn, roles in ROUTES:
                mt = rx.fullmatch(u.path)
                if m != method or not mt:
                    continue
                user = None
                if roles is not None:
                    user = auth(db, self.headers)
                    if roles and user["role"] not in roles:
                        raise ApiError(403, "not allowed for your role")
                out = fn(db, user, body, parse_qs(u.query), *mt.groups())
                db.commit()
                return self.send(200, out)
            raise ApiError(404, "not found")
        except ApiError as e:
            db.rollback()
            self.send(e.status, {"error": e.msg})
        except Exception as e:  # never leak internals to the client
            db.rollback()
            print("ERROR", method, self.path, repr(e), file=sys.stderr)
            self.send(500, {"error": "server error"})
        finally:
            db.close()

    def do_GET(self): self.handle_any("GET")
    def do_POST(self): self.handle_any("POST")
    def do_PUT(self): self.handle_any("PUT")
    def log_message(self, *a): pass


if __name__ == "__main__":
    d = connect()
    init_db(d)
    d.close()
    port = int(os.environ.get("PORT", 8000))
    host = os.environ.get("HOST", "127.0.0.1")
    print(f"Medisoko running on http://{host}:{port}  (Ctrl+C to stop)")
    ThreadingHTTPServer((host, port), Handler).serve_forever()