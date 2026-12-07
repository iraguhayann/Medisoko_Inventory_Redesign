"""Medisoko backend: pharmacies request prices, wholesalers quote, pharmacies order.

Zero dependencies: only Python 3.9+ (http.server + sqlite3).
Run:  python seed.py   (catalogue only)   then   python server.py
Use python seed.py --demo-data only for a local demo showcase.
"""
import datetime
import base64
import binascii
import csv
import io
import unicodedata
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import sys
import time
import zipfile
from collections import Counter
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("MEDISOKO_DB", os.path.join(HERE, "medisoko.db"))
FRONTEND = next((p for p in (os.path.join(HERE, "index.html"),
                              os.path.join(HERE, "..", "frontend", "index.html"))
                 if os.path.exists(p)), None)
PAY_METHODS = ("Mobile Money", "Bank transfer", "Cash", "Credit (30 days)")

SCHEMA = """
CREATE TABLE IF NOT EXISTS orgs(id INTEGER PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN('pharmacy','wholesaler','admin')),
  name TEXT NOT NULL, district TEXT, phone TEXT, licence TEXT, verified INTEGER NOT NULL DEFAULT 0,
  working_days TEXT NOT NULL DEFAULT '[]', contact_name TEXT NOT NULL DEFAULT '',
  address TEXT NOT NULL DEFAULT '', tin TEXT NOT NULL DEFAULT '', pharmacist TEXT NOT NULL DEFAULT '', licence_expiry TEXT NOT NULL DEFAULT '');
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
CREATE TABLE IF NOT EXISTS import_batches(
  id INTEGER PRIMARY KEY, org_id INTEGER NOT NULL, user_id INTEGER NOT NULL, purpose TEXT NOT NULL
    CHECK(purpose IN ('procurement','inventory')), filename TEXT NOT NULL, file_type TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'review', created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
  column_map TEXT NOT NULL DEFAULT '{}', headers TEXT NOT NULL DEFAULT '[]', header_row INTEGER NOT NULL DEFAULT 1, summary TEXT NOT NULL DEFAULT '{}', workbook_data TEXT NOT NULL DEFAULT '{}', sheet_name TEXT NOT NULL DEFAULT '', data_start_row INTEGER NOT NULL DEFAULT 1, data_end_row INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS import_rows(
  id INTEGER PRIMARY KEY, batch_id INTEGER NOT NULL REFERENCES import_batches(id) ON DELETE CASCADE,
  row_number INTEGER NOT NULL, original_data TEXT NOT NULL, normalized_data TEXT NOT NULL DEFAULT '{}',
  state TEXT NOT NULL DEFAULT 'unmatched' CHECK(state IN ('matched','review','unmatched','excluded','invalid','imported')),
  matched_product_id TEXT, match_method TEXT, errors TEXT NOT NULL DEFAULT '[]', warnings TEXT NOT NULL DEFAULT '[]',
  UNIQUE(batch_id,row_number));
CREATE TABLE IF NOT EXISTS import_events(
  id INTEGER PRIMARY KEY, batch_id INTEGER NOT NULL REFERENCES import_batches(id),
  user_id INTEGER NOT NULL, at INTEGER NOT NULL, action TEXT NOT NULL, details TEXT NOT NULL DEFAULT '{}');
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
    org_cols = {r[1] for r in db.execute("PRAGMA table_info(orgs)")}
    if "working_days" not in org_cols:
        db.execute("ALTER TABLE orgs ADD COLUMN working_days TEXT NOT NULL DEFAULT '[]'")
    for col in ("contact_name", "address", "tin", "pharmacist", "licence_expiry"):
        if col not in org_cols:
            db.execute(f"ALTER TABLE orgs ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
    # Give the named local demo suppliers a usable example schedule; real accounts
    # remain unset until their owners choose working days in the profile.
    db.execute("UPDATE orgs SET working_days='[1,2,3,4,5]' WHERE kind='wholesaler' AND working_days='[]' "
               "AND id IN (SELECT org_id FROM users WHERE email LIKE 'wholesaler%@demo.rw')")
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
    # Smart Import staging tables are created by SCHEMA above; upgrade earlier staging tables safely.
    import_cols = {r[1] for r in db.execute("PRAGMA table_info(import_batches)")}
    if "headers" not in import_cols:
        db.execute("ALTER TABLE import_batches ADD COLUMN headers TEXT NOT NULL DEFAULT '[]'")
    if "header_row" not in import_cols:
        db.execute("ALTER TABLE import_batches ADD COLUMN header_row INTEGER NOT NULL DEFAULT 1")
    for col, declaration in (("workbook_data", "TEXT NOT NULL DEFAULT '{}'"),
                             ("sheet_name", "TEXT NOT NULL DEFAULT ''"),
                             ("data_start_row", "INTEGER NOT NULL DEFAULT 1"),
                             ("data_end_row", "INTEGER NOT NULL DEFAULT 1")):
        if col not in import_cols:
            db.execute(f"ALTER TABLE import_batches ADD COLUMN {col} {declaration}")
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
    name = s(b, "name")
    district = s(b, "district")
    phone = s(b, "phone")
    licence = s(b, "licence")
    contact = s(b, "contact_name", role == "pharmacy")
    address = s(b, "address", role == "pharmacy")
    pharmacist = s(b, "pharmacist", role == "pharmacy")
    tin = s(b, "tin", False)
    licence_expiry = s(b, "licence_expiry", False)
    if not name or not licence or (role == "pharmacy" and (not contact or not address or not pharmacist)):
        raise ApiError(400, "complete the pharmacy and operator details before creating the account")
    if db.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
        raise ApiError(409, "email already registered")
    days = b.get("working_days", [])
    if not isinstance(days, list) or any(isinstance(d, bool) or not isinstance(d, int) or d < 0 or d > 6 for d in days):
        raise ApiError(400, "working_days must be a list of weekdays from 0 to 6")
    days = sorted(set(days)) if role == "wholesaler" else []
    oid = db.execute("INSERT INTO orgs(kind,name,district,phone,licence,working_days,contact_name,address,tin,pharmacist,licence_expiry) "
                     "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                     (role, name, district, phone, licence, json.dumps(days), contact, address, tin, pharmacist, licence_expiry)).lastrowid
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
def me(db, u, _b, _q):
    org = db.execute("SELECT district,phone,licence,working_days,contact_name,address,tin,pharmacist,licence_expiry FROM orgs WHERE id=?", (u["org_id"],)).fetchone()
    return {**{k: u[k] for k in ("id", "email", "role", "org_id", "org_name", "verified")},
            "district": org["district"] or "", "phone": org["phone"] or "", "licence": org["licence"] or "",
            "contact_name": org["contact_name"] or "", "address": org["address"] or "",
            "tin": org["tin"] or "", "pharmacist": org["pharmacist"] or "", "licence_expiry": org["licence_expiry"] or "",
            "working_days": json.loads(org["working_days"] or "[]")}


@route("PUT", r"/api/profile", ("pharmacy",))
def update_pharmacy_profile(db, u, b, _q):
    fields = {"name": s(b, "name"), "contact_name": s(b, "contact_name"),
              "district": s(b, "district", False), "address": s(b, "address"),
              "phone": s(b, "phone", False), "licence": s(b, "licence"),
              "tin": s(b, "tin", False), "pharmacist": s(b, "pharmacist"),
              "licence_expiry": s(b, "licence_expiry", False)}
    if not all(fields[k] for k in ("name", "contact_name", "address", "licence", "pharmacist")):
        raise ApiError(400, "pharmacy name, operator, address, licence and responsible pharmacist are required")
    db.execute("UPDATE orgs SET name=?,contact_name=?,district=?,address=?,phone=?,licence=?,tin=?,pharmacist=?,licence_expiry=? WHERE id=?",
               (*fields.values(), u["org_id"]))
    return {"ok": True}


@route("PUT", r"/api/profile/workdays", ("wholesaler",))
def put_workdays(db, u, b, _q):
    days = b.get("working_days")
    if not isinstance(days, list) or any(isinstance(d, bool) or not isinstance(d, int) or d < 0 or d > 6 for d in days):
        raise ApiError(400, "working_days must be a list of weekdays from 0 to 6")
    days = sorted(set(days))
    db.execute("UPDATE orgs SET working_days=? WHERE id=?", (json.dumps(days), u["org_id"]))
    return {"working_days": days}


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
    rows = db.execute("SELECT id,name,district,phone,working_days FROM orgs WHERE kind='wholesaler' AND verified=1 ORDER BY name")
    return [{**dict(r), "working_days": json.loads(r["working_days"] or "[]")} for r in rows]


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



# ---------- Smart Import: spreadsheet staging, mapping and review ----------
# Header words per field, strongest first. Detection is only a SUGGESTION: the user always confirms or changes it.
IMPORT_FIELDS = {
    "medicine": ("medicine", "medicine name", "drug", "drug name", "product", "product name", "item", "item name",
                 "item description", "medication", "generic name", "description", "name"),
    "strength": ("strength", "dosage", "dose", "concentration", "potency"),
    "form": ("dosage form", "form", "formulation", "presentation", "type"),
    "pack": ("pack size", "pack", "package", "packaging", "size"),
    "quantity": ("quantity", "qty", "qty needed", "quantity needed", "qty required", "quantity required", "required qty",
                 "order qty", "order quantity", "qty to order", "quantity to order", "needed", "required", "amount"),
    "unit": ("unit", "purchase unit", "uom", "unit of measure", "measure"),
    "price": ("unit price", "price", "buying price", "selling price", "cost"),
    "batch": ("batch number", "batch", "batch no", "lot number", "lot", "lot no"),
    "expiry": ("expiry date", "expiry", "expiration date", "expiration", "expires", "exp date", "exp"),
    "brand": ("brand", "brand name", "trade name"),
    "manufacturer": ("manufacturer", "maker"),
    "notes": ("notes", "comment", "comments", "remarks"),
}
# A wholesaler's stock sheet counts what it HAS. In a pharmacy sheet the same words mean what it already holds,
# which is NOT the quantity to order, so they are only recognised for inventory imports.
INVENTORY_ONLY_ALIASES = {"quantity": ("quantity in stock", "stock on hand", "stock", "on hand", "in stock", "current stock",
                                       "balance", "available")}
NOT_AN_ORDER_QUANTITY = ("stock", "on hand", "balance", "available", "current", "opening", "closing", "sold", "sales",
                         "reorder", "min", "max")
WEAK_ALIASES = {"name", "type", "size", "amount", "item", "description", "required", "needed", "unit", "pack", "cost",
                "price", "exp"}      # too general to trust inside a longer heading such as "Pack price"
MAX_QTY = 1_000_000

def _norm_header(value):
    value = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", value).strip()

def _alias_table(purpose):
    table = {}
    for field, names in IMPORT_FIELDS.items():
        names = tuple(names) + (INVENTORY_ONLY_ALIASES.get(field, ()) if purpose == "inventory" else ())
        for rank, alias in enumerate(names):
            table.setdefault(_norm_header(alias), (field, rank))
    return table

def _detect_columns(headers, purpose="procurement"):
    """Guess what each column means from its heading. Exact headings beat partial matches, and the best heading
    for a field wins even if a weaker one appears further left."""
    table, best = _alias_table(purpose), {}
    def offer(field, rank, idx):
        if field not in best or rank < best[field][0]:
            best[field] = (rank, idx)
    for idx, header in enumerate(headers):
        key = _norm_header(header)
        if not key:
            continue
        hit = table.get(key)
        if hit:
            offer(hit[0], hit[1], idx)
            continue
        padded = f" {key} "
        found = [(len(alias), alias, v) for alias, v in table.items() if alias not in WEAK_ALIASES and f" {alias} " in padded]
        if not found:
            continue
        _, _alias, (field, rank) = max(found)
        if field == "quantity" and purpose == "procurement" and any(f" {w} " in padded for w in NOT_AN_ORDER_QUANTITY):
            continue
        offer(field, 100 + rank, idx)
    return {str(idx): field for field, (_, idx) in best.items()}

def _suggest_structure(grid, purpose):
    """Look for the heading row anywhere in the first 80 rows. Returns a suggestion or None."""
    best = None
    for i, row in enumerate(grid[:80]):
        mapping = _detect_columns(row, purpose)
        fields = set(mapping.values())
        if "medicine" not in fields or len(fields) < 2 or i + 1 >= len(grid):
            continue
        score = len(fields) + (2 if "quantity" in fields else 0)
        if best is None or score > best[0]:
            best = (score, i + 1, mapping)
    if not best:
        return None
    _, header_row, mapping = best
    filled = [i + 1 for i, r in enumerate(grid) if any(str(v).strip() for v in r)]
    start = next((n for n in filled if n > header_row), header_row + 1)
    return {"header_row": header_row, "data_start_row": start, "data_end_row": max(filled[-1], start), "column_map": mapping}

def _best_suggestion(workbook, purpose):
    best = None
    for name, grid in workbook.items():
        found = _suggest_structure(grid, purpose)
        if found and (best is None or len(found["column_map"]) > best[0]):
            best = (len(found["column_map"]), dict(found, sheet_name=name))
    return best[1] if best else None

def _cell_text(v):
    if v is None:
        return ""
    if isinstance(v, datetime.datetime):
        return v.date().isoformat() if not (v.hour or v.minute or v.second) else v.isoformat(sep=" ")
    if isinstance(v, datetime.date):
        return v.isoformat()
    if isinstance(v, float) and v.is_integer() and abs(v) < 1e15:
        return str(int(v))               # 12.0 -> "12", 500.0 -> "500"
    return str(v).strip()

def _decode_csv(raw):
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")   # what Excel's plain "CSV" saves on Windows

def _csv_delimiter(text):
    """Excel in French/regional settings writes ';' instead of ','. Pick the separator that gives the widest, steadiest table."""
    lines = [l for l in text.splitlines()[:30] if l.strip()]
    best, best_width = ",", 1
    for d in (",", ";", "\t", "|"):
        try:
            widths = [len(r) for r in csv.reader(lines, delimiter=d)]
        except csv.Error:
            continue
        common = Counter(widths).most_common(1)[0][0] if widths else 1
        if common > best_width:
            best, best_width = d, common
    return best

def _trim_grid(grid):
    """Drop empty rows at the bottom and empty columns at the right (formatting often makes sheets look huge)."""
    last_row = max((i for i, r in enumerate(grid) if any(str(v).strip() for v in r)), default=-1)
    grid = grid[:last_row + 1]
    last_col = max((j for r in grid for j, v in enumerate(r) if str(v).strip()), default=-1)
    return [list(r[:last_col + 1]) + [""] * (last_col + 1 - len(r[:last_col + 1])) for r in grid] or [[""]]

def _read_import_file(filename, file_type, encoded):
    # Import the workbook as a grid first. Do not assume a header row, a table
    # starting at A1, or that the active worksheet is the relevant worksheet.
    if not isinstance(encoded, str) or len(encoded) > 35_000_000:
        raise ApiError(413, "file exceeds the 25 MB upload limit")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise ApiError(400, "invalid file encoding")
    if not raw or len(raw) > 25 * 1024 * 1024:
        raise ApiError(413, "file is empty or exceeds the 25 MB limit")
    ext = os.path.splitext(filename.lower())[1]
    if ext == ".csv" or file_type == "csv":
        try:
            text = _decode_csv(raw)
            sheets = {"CSV": list(csv.reader(io.StringIO(text), delimiter=_csv_delimiter(text)))}
        except csv.Error:
            raise ApiError(400, "this CSV file could not be read; save it again from Excel as CSV")
    elif ext == ".xlsx" or file_type == "xlsx":
        if raw[:2] != b"PK":
            raise ApiError(400, "this does not look like a valid .xlsx workbook")
        try:
            # Reject suspicious ZIP expansion before asking openpyxl to parse the workbook.
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                expanded = sum(info.file_size for info in archive.infolist())
                if expanded > 120 * 1024 * 1024:
                    raise ApiError(400, "workbook expands beyond the 120 MB safety limit")
                if any(info.file_size > 50 * 1024 * 1024 for info in archive.infolist()):
                    raise ApiError(400, "workbook contains an oversized embedded component")
            from openpyxl import load_workbook
            wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
            sheets = {}
            if len(wb.worksheets) > 20:
                wb.close()
                raise ApiError(400, "maximum 20 worksheets per workbook")
            for ws in wb.worksheets:
                try:
                    ws.reset_dimensions()    # some programs write a wrong or missing sheet size; read what is really there
                except Exception:
                    pass
                grid = []
                for row in ws.iter_rows(values_only=True):
                    grid.append([_cell_text(v) for v in row])
                    if len(grid) > 100_000:
                        wb.close()
                        raise ApiError(400, f"worksheet '{ws.title}' is too large")
                sheets[ws.title] = grid
            wb.close()
        except ApiError:
            raise
        except ImportError:
            raise ApiError(501, "Excel support is not installed; install requirements.txt")
        except Exception:
            raise ApiError(400, "could not read this .xlsx workbook; check that it is not damaged or password-protected")
    else:
        raise ApiError(400, "supported formats are .xlsx and .csv; legacy .xls is not supported yet")
    cleaned, total_cells = {}, 0
    for name, grid in sheets.items():
        grid = _trim_grid(grid)
        width = max((len(r) for r in grid), default=0)
        if width > 100 or len(grid) > 20000:
            raise ApiError(400, f"worksheet '{name}' exceeds 20,000 rows or 100 columns of content")
        total_cells += len(grid) * width
        cleaned[name] = grid
    if total_cells > 500_000:
        raise ApiError(400, "workbook exceeds 500,000 cells; split it into smaller files")
    if not any(str(v).strip() for grid in cleaned.values() for row in grid for v in row):
        raise ApiError(400, "the spreadsheet is empty")
    return cleaned

# ----- medicine text understanding (used for matching, suggestions and search) -----
FORM_WORDS = {"tab": "tablet", "tabs": "tablet", "tablets": "tablet", "cap": "capsule", "caps": "capsule", "capsules": "capsule",
              "inj": "injection", "injections": "injection", "syr": "syrup", "susp": "suspension", "supp": "suppository",
              "amp": "ampoule", "vials": "vial"}
FORM_TOKENS = {"tablet", "capsule", "syrup", "suspension", "injection", "cream", "ointment", "inhaler", "drops", "gel",
               "sachet", "vial", "ampoule", "suppository", "solution", "powder"}
ABBREVIATIONS = {"pcm": "paracetamol", "para": "paracetamol", "amox": "amoxicillin", "amoxycillin": "amoxicillin",
                 "cipro": "ciprofloxacin", "metro": "metronidazole", "cotrim": "cotrimoxazole", "hctz": "hydrochlorothiazide"}

def _med_tokens(text, expand=False):
    out = []
    for w in re.findall(r"[a-z]+|\d+", _norm_header(text)):
        w = FORM_WORDS.get(w, w)
        out.append(ABBREVIATIONS.get(w, w) if expand else w)
    return out

def _nums(tokens):
    return {t for t in tokens if t.isdigit()}

def _strength_pairs(text):
    return set(re.findall(r"(\d+(?:\.\d+)?)\s*(mg|mcg|g|ml|iu)\b", _norm_header(text)))

def _identity_conflicts(data, p):
    """Attributes the spreadsheet states that disagree with catalogue product p."""
    bad = []
    st = set(_med_tokens(data.get("strength", "")))
    if st and not st <= set(_med_tokens(p["strength"])):
        bad.append("strength")
    ft = set(_med_tokens(data.get("form", "")))
    if ft and not ft <= set(_med_tokens(p["form"])):
        bad.append("form")
    pn = _nums(_med_tokens(data.get("pack", "")))
    if pn and not pn <= _nums(_med_tokens(p["pack"])):
        bad.append("pack")
    return bad

def _text_strength_conflict(data, p):
    """e.g. the cell says 'Paracetamol 500mg' but the chosen product is 1 g."""
    wanted, have = _strength_pairs(data.get("medicine", "")), _strength_pairs(p["strength"])
    if wanted and have and not wanted <= have:
        n, u = sorted(wanted - have)[0]
        return f"the spreadsheet text says {n} {u} but the selected medicine is {p['strength']}"
    return ""

def _catalogue_match(db, data, catalogue=None):
    """Automatic match only when the identity is unmistakable. Anything else is left for the user (never guess)."""
    text = data.get("medicine")
    if not _norm_header(text):
        return None, "unmatched"
    catalogue = catalogue if catalogue is not None else db.execute("SELECT * FROM products").fetchall()
    name = _norm_header(text)
    exact = [p for p in catalogue if _norm_header(p["name"]) == name and not _identity_conflicts(data, p)]
    if len(exact) == 1:
        return exact[0], "exact_name_identity"
    # The cell holds name + strength (+ form), e.g. "Paracetamol 500mg tablets": the drug name AND the strength must both
    # be present, every number must belong to the product, and exactly one product may fit.
    tokens = set(_med_tokens(" ".join(filter(None, (text, data.get("strength", ""), data.get("form", ""))))))
    found = []
    for p in catalogue:
        name_t, strength_t, form_t = set(_med_tokens(p["name"])), set(_med_tokens(p["strength"])), set(_med_tokens(p["form"]))
        if not name_t <= tokens or (strength_t and not strength_t <= tokens):
            continue
        if not _nums(tokens) <= _nums(name_t | strength_t | set(_med_tokens(p["pack"]))):
            continue
        if (tokens & FORM_TOKENS) - form_t or _identity_conflicts(data, p):
            continue
        found.append(p)
    if len(found) == 1:
        return found[0], "name_strength_tokens"
    return None, "unmatched"

def _suggest_products(catalogue, data, limit=4):
    """Ranked candidates for the user to choose from. NEVER applied automatically."""
    tset = set(_med_tokens(" ".join(filter(None, (data.get("medicine", ""), data.get("strength", ""), data.get("form", "")))), expand=True))
    nums, scored = _nums(tset), []
    for p in catalogue:
        name_t = set(_med_tokens(p["name"]))
        hit = {t for t in name_t if t in tset or any(x.isalpha() and len(x) >= 3 and t.startswith(x) for x in tset)}
        if not name_t or not hit:
            continue
        score = len(hit) / len(name_t) * 10
        pn = _nums(set(_med_tokens(p["strength"])))
        score += 5 if pn and pn <= nums else (2 if pn & nums else 0)
        score += 1 if set(_med_tokens(p["form"])) & tset else 0
        scored.append((-score, p["name"], p))
    scored.sort(key=lambda x: (x[0], x[1]))
    return [{"id": p["id"], "name": p["name"], "strength": p["strength"], "form": p["form"], "pack": p["pack"]}
            for s, _, p in scored[:limit] if -s >= 3]

def _search_catalogue(catalogue, term, limit=30):
    """Word-by-word search over name, strength, form and pack, so 'para 500 tab' finds Paracetamol 500 mg Tablet."""
    want = _med_tokens(term, expand=True)
    plain = lambda p: {"id": p["id"], "name": p["name"], "strength": p["strength"], "form": p["form"], "pack": p["pack"]}
    if not want:
        return [plain(p) for p in sorted(catalogue, key=lambda p: p["name"])[:limit]]
    scored = []
    for p in catalogue:
        ptoks = set(_med_tokens(" ".join((p["name"], p["strength"] or "", p["form"] or "", p["pack"] or ""))))
        hit = [t for t in want if t in ptoks or (t.isalpha() and any(x.isalpha() and x.startswith(t) for x in ptoks))]
        scored.append((len(hit), len(hit) == len(want), p))
    full = [x for x in scored if x[1]]
    pool = full or [x for x in scored if x[0] and any(t.isalpha() for t in want)]   # nothing fits every word: show the drug-name matches
    pool.sort(key=lambda x: (-x[0], x[2]["name"]))
    return [plain(x[2]) for x in pool[:limit]]

# ----- quantity and unit -----
_QTY_RE = re.compile(r"^(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?\s*([A-Za-z][A-Za-z. ]*)?$")
PACK_WORDS = {"pack", "packs", "pk", "pkt", "pkts", "packet", "packets", "box", "boxes", "carton", "cartons", "bottle", "bottles",
              "vial", "vials", "tube", "tubes", "sachet", "sachets"}
UNIT_WORDS = {"unit", "units", "tablet", "tablets", "tab", "tabs", "capsule", "capsules", "cap", "caps", "piece", "pieces",
              "pc", "pcs", "loose"}

def _parse_quantity(text):
    """'12', '12.0', '1,000', '10 boxes' -> (quantity, unit text). ValueError if it is not a sensible whole number."""
    m = _QTY_RE.match(str(text or "").strip())
    if not m:
        raise ValueError("not a number")
    value = Decimal(m.group(1).replace(",", "") + (m.group(2) or ""))
    if value != value.to_integral_value() or not (0 < value <= MAX_QTY):
        raise ValueError("not a whole number in range")
    return int(value), (m.group(3) or "").strip()

def _quantity_and_unit(data):
    qty, inline = _parse_quantity(data.get("quantity"))
    return qty, (data.get("unit") or inline or "")

def _unit_kind(word):
    """'pack' / 'unit' / '' (nothing written) / None (written but not understood)."""
    w = _norm_header(word)
    if not w:
        return ""
    return "pack" if w in PACK_WORDS else ("unit" if w in UNIT_WORDS else None)

def _row_payload(original, mapping):
    out = {}
    for idx, field in mapping.items():
        try: value = original[int(idx)]
        except (ValueError, IndexError): continue
        if value not in (None, ""):
            out[field] = str(value).strip()
    return out

def _validate_import_row(data, purpose):
    errors, warnings = [], []
    if not data.get("medicine"):
        errors.append("Medicine name is missing")
    try:
        _qty, unit_word = _quantity_and_unit(data)
    except ValueError:
        errors.append("Quantity must be a positive whole number (up to 1,000,000)")
    else:
        if purpose == "procurement":
            kind = _unit_kind(unit_word)
            if kind is None:
                errors.append(f"Unrecognised unit '{unit_word}': use pack/box or tablets/units")   # blank unit = full packs (shown once on screen)
    if purpose == "inventory":
        if not data.get("batch"): errors.append("Batch/lot number is required for stock import")
        expiry = data.get("expiry", "").strip()
        if not expiry:
            errors.append("Expiry date is required for stock import")
        else:
            parsed = None
            for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
                try:
                    parsed = datetime.datetime.strptime(expiry[:10], fmt).date()
                    break
                except ValueError:
                    pass
            if parsed is None:
                errors.append("Expiry date must use YYYY-MM-DD or DD/MM/YYYY")
            elif parsed < datetime.date.today():
                errors.append("Batch is already expired")
    return errors, warnings

def _state_for(errors, product):
    return "invalid" if errors else ("matched" if product else "unmatched")

def _int_arg(b, key, default):
    v = b.get(key, default)
    if v in (None, ""):
        v = default
    if isinstance(v, bool) or (isinstance(v, float) and not v.is_integer()):
        raise ApiError(400, f"{key} must be a whole number")
    try:
        return int(v)
    except (TypeError, ValueError):
        raise ApiError(400, f"{key} must be a whole number")

def _clean_mapping(mapping, width):
    if not isinstance(mapping, dict):
        raise ApiError(400, "column_map must be an object")
    clean = {}
    for idx, field in mapping.items():
        if not str(idx).isdigit() or int(idx) >= width or field not in IMPORT_FIELDS:
            raise ApiError(400, "invalid column mapping")
        if field in clean.values():
            raise ApiError(400, f"map only one column to {field}")
        clean[str(idx)] = field
    return clean

def _build_import_rows(db, bid, purpose, grid, header_row, start_row, end_row, mapping):
    # Row numbers are one-based worksheet positions. header_row=0 means no header.
    width = max((len(r) for r in grid), default=0)
    if not (1 <= start_row <= len(grid)) or not (start_row <= end_row <= len(grid)):
        raise ApiError(400, "select a valid data row range")
    if header_row and (header_row < 1 or header_row > len(grid)):
        raise ApiError(400, "header row is outside the worksheet")
    clean = _clean_mapping(mapping, width)
    catalogue = db.execute("SELECT * FROM products").fetchall()
    db.execute("DELETE FROM import_rows WHERE batch_id=?", (bid,))
    added = 0
    for rownum in range(start_row, end_row + 1):
        if rownum == header_row:
            continue
        original = grid[rownum - 1]
        if not any(str(v).strip() for v in original):
            continue
        data = _row_payload(original, clean)
        errors, warnings = _validate_import_row(data, purpose)
        product, method = _catalogue_match(db, data, catalogue)
        db.execute("INSERT INTO import_rows(batch_id,row_number,original_data,normalized_data,state,matched_product_id,match_method,errors,warnings) VALUES(?,?,?,?,?,?,?,?,?)",
                   (bid, rownum, json.dumps(original, ensure_ascii=False), json.dumps(data, ensure_ascii=False),
                    _state_for(errors, product), product["id"] if product else None, method, json.dumps(errors), json.dumps(warnings)))
        added += 1
        if added > 20000:
            raise ApiError(400, "maximum 20,000 data rows per import")
    return added

@route("POST", r"/api/imports", ("pharmacy", "wholesaler"))
def create_import(db, u, b, _q):
    need_verified(u)
    purpose = b.get("purpose")
    if purpose not in ("procurement", "inventory"):
        raise ApiError(400, "purpose must be procurement or inventory")
    if (purpose == "procurement" and u["role"] != "pharmacy") or (purpose == "inventory" and u["role"] != "wholesaler"):
        raise ApiError(403, "this import type is not available for your role")
    filename = os.path.basename(s(b, "filename", maxlen=180))
    if not filename or os.path.splitext(filename.lower())[1] not in (".xlsx", ".csv"):
        raise ApiError(400, "choose an .xlsx or .csv file")
    ext = os.path.splitext(filename.lower())[1][1:]
    sheets = _read_import_file(filename, ext, b.get("content_base64"))
    suggestion = _best_suggestion(sheets, purpose)
    first_sheet = suggestion["sheet_name"] if suggestion else next(iter(sheets))
    grid = sheets[first_sheet]
    width = max((len(r) for r in grid), default=0)
    bid = db.execute("INSERT INTO import_batches(org_id,user_id,purpose,filename,file_type,created_at,updated_at,column_map,headers,header_row,workbook_data,sheet_name,data_start_row,data_end_row) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (u["org_id"],u["id"],purpose,filename,ext,now(),now(),"{}","[]",0,
         json.dumps(sheets,ensure_ascii=False),first_sheet,1,max(1,len(grid)))).lastrowid
    # Nothing is staged until the user confirms the sheet, header row, data range and columns.
    db.execute("INSERT INTO import_events(batch_id,user_id,at,action,details) VALUES(?,?,?,?,?)",
               (bid,u["id"],now(),"uploaded",json.dumps({"worksheets":list(sheets),"cells":sum(len(g)*max((len(r) for r in g),default=0) for g in sheets.values())})))
    return {"id":bid,"filename":filename,"worksheets":[{"name":n,"rows":len(g),"columns":max((len(r) for r in g),default=0)} for n,g in sheets.items()],
            "sheet_name":first_sheet,"preview":grid[:30],"rows":len(grid),"columns":width,"suggestion":suggestion}

@route("POST", r"/api/imports/(\d+)/configure", ("pharmacy", "wholesaler"))
def configure_import(db, u, b, _q, bid):
    batch = _load_import(db,u,int(bid))
    workbook = json.loads(batch["workbook_data"] or "{}")
    sheet = b.get("sheet_name") or batch["sheet_name"]
    if sheet not in workbook: raise ApiError(400,"selected worksheet does not exist")
    grid = workbook[sheet]
    header_row = _int_arg(b, "header_row", 0)
    start_row = _int_arg(b, "data_start_row", 1)
    end_row = _int_arg(b, "data_end_row", len(grid))
    mapping = b.get("column_map") or {}
    count = _build_import_rows(db,int(bid),batch["purpose"],grid,header_row,start_row,end_row,mapping)
    mapping = _clean_mapping(mapping, max((len(r) for r in grid), default=0))
    headers = grid[header_row-1] if header_row else [f"Column {i+1}" for i in range(max((len(r) for r in grid),default=0))]
    db.execute("UPDATE import_batches SET sheet_name=?,header_row=?,data_start_row=?,data_end_row=?,headers=?,column_map=?,updated_at=? WHERE id=?",
               (sheet,header_row,start_row,end_row,json.dumps(headers,ensure_ascii=False),json.dumps(mapping),now(),bid))
    db.execute("INSERT INTO import_events(batch_id,user_id,at,action,details) VALUES(?,?,?,?,?)",
               (bid,u["id"],now(),"worksheet_configured",json.dumps({"sheet":sheet,"header_row":header_row,"start":start_row,"end":end_row,"mapping":mapping,"rows":count})))
    return {"configured":True,"rows":count,"summary":_import_summary(db,bid)}

def _load_import(db, u, bid):
    batch = db.execute("SELECT * FROM import_batches WHERE id=? AND org_id=?", (bid, u["org_id"])).fetchone()
    if not batch: raise ApiError(404, "import not found")
    if batch["status"] == "imported": raise ApiError(409, "this import has already been committed")
    return batch

def _import_summary(db, bid):
    rows = db.execute("SELECT state,COUNT(*) n FROM import_rows WHERE batch_id=? GROUP BY state", (bid,)).fetchall()
    return {r["state"]: r["n"] for r in rows}

def _duplicate_notes(rows):
    """{row id: 'Same medicine also on sheet row N'} for matched rows that would become two lines of one request."""
    groups = {}
    for r in rows:
        if r["state"] != "matched":
            continue
        try: kind = _unit_kind(_quantity_and_unit(json.loads(r["normalized_data"]))[1]) or "pack"
        except ValueError: continue
        groups.setdefault((r["matched_product_id"], kind), []).append(r)
    notes = {}
    for members in groups.values():
        for r in members:
            others = [str(x["row_number"]) for x in members if x["id"] != r["id"]]
            if others:
                notes[r["id"]] = "Same medicine also on sheet row " + ", ".join(others) + ": exclude or correct one before creating the requisition"
    return notes

@route("GET", r"/api/imports/(\d+)", ("pharmacy", "wholesaler"))
def get_import(db, u, _b, q, bid):
    batch = _load_import(db, u, int(bid))
    rows = db.execute("SELECT * FROM import_rows WHERE batch_id=? ORDER BY row_number", (bid,)).fetchall()
    workbook = json.loads(batch["workbook_data"] or "{}")
    configured = bool(rows)
    explicit = (q.get("sheet") or [None])[0]
    requested_sheet = explicit if explicit in workbook else batch["sheet_name"]
    suggestion = _suggest_structure(workbook.get(requested_sheet, []), batch["purpose"])
    if suggestion:
        suggestion["sheet_name"] = requested_sheet
    elif not configured and explicit not in workbook:
        suggestion = _best_suggestion(workbook, batch["purpose"])
        if suggestion:
            requested_sheet = suggestion["sheet_name"]
    selected_grid = workbook.get(requested_sheet, [])
    explicit_start = (q.get("start") or [None])[0]
    try: preview_start = max(1, int(explicit_start)) if explicit_start else (suggestion["header_row"] - 2 if suggestion and not configured and suggestion["header_row"] > 30 else 1)   # jump only when the headings are below the first screen
    except (TypeError, ValueError): preview_start = 1
    preview_start = min(preview_start, max(1,len(selected_grid)))
    catalogue = db.execute("SELECT * FROM products").fetchall()
    by_id = {p["id"]: p for p in catalogue}
    dup = _duplicate_notes(rows)
    out_rows = []
    for i, r in enumerate(rows):
        data = json.loads(r["normalized_data"])
        warnings = json.loads(r["warnings"]) + ([dup[r["id"]]] if r["id"] in dup else [])
        p = by_id.get(r["matched_product_id"])
        needs_help = r["state"] in ("unmatched", "invalid") and data.get("medicine") and i < 500
        out_rows.append({"id": r["id"], "row_number": r["row_number"], "original": json.loads(r["original_data"]), "data": data,
                         "state": r["state"], "product_id": r["matched_product_id"], "match_method": r["match_method"],
                         "match": {"id": p["id"], "name": p["name"], "strength": p["strength"], "form": p["form"], "pack": p["pack"]} if p else None,
                         "suggestions": _suggest_products(catalogue, data) if needs_help else [],
                         "errors": json.loads(r["errors"]), "warnings": warnings})
    return {"id": batch["id"], "purpose": batch["purpose"], "filename": batch["filename"],
            "status": batch["status"], "headers": json.loads(batch["headers"]),
            "header_row": batch["header_row"], "column_map": json.loads(batch["column_map"]),
            "worksheets": [{"name": name, "rows": len(grid), "columns": max((len(r) for r in grid),default=0)}
                           for name,grid in workbook.items()],
            "sheet_name": requested_sheet, "data_start_row": batch["data_start_row"] if requested_sheet == batch["sheet_name"] else 1,
            "data_end_row": batch["data_end_row"] if requested_sheet == batch["sheet_name"] else max(1,len(selected_grid)),
            "preview_start_row": preview_start, "preview": selected_grid[preview_start-1:preview_start+39],
            "configured": configured, "suggestion": suggestion,
            "summary": _import_summary(db, bid), "rows": out_rows}

@route("POST", r"/api/imports/(\d+)/detect", ("pharmacy", "wholesaler"))
def detect_import_columns(db, u, b, _q, bid):
    """Guess the meaning of each column from a chosen heading row (the user can still change every choice)."""
    batch = _load_import(db, u, int(bid))
    workbook = json.loads(batch["workbook_data"] or "{}")
    sheet = b.get("sheet_name") or batch["sheet_name"]
    if sheet not in workbook: raise ApiError(400, "selected worksheet does not exist")
    header_row = _int_arg(b, "header_row", 0)
    if not 1 <= header_row <= len(workbook[sheet]): raise ApiError(400, "header row is outside the worksheet")
    return {"column_map": _detect_columns(workbook[sheet][header_row - 1], batch["purpose"])}

@route("PUT", r"/api/imports/(\d+)/mapping", ("pharmacy", "wholesaler"))
def map_import_columns(db, u, b, _q, bid):
    batch = _load_import(db, u, int(bid))
    mapping = b.get("column_map")
    if not isinstance(mapping, dict) or len(mapping) > 60:
        raise ApiError(400, "column_map must be an object")
    clean = _clean_mapping(mapping, 60)
    db.execute("UPDATE import_batches SET column_map=?,updated_at=? WHERE id=?",
               (json.dumps(clean), now(), bid))
    catalogue = db.execute("SELECT * FROM products").fetchall()
    for r in db.execute("SELECT * FROM import_rows WHERE batch_id=?", (bid,)).fetchall():
        data = _row_payload(json.loads(r["original_data"]), clean)
        errors, warnings = _validate_import_row(data, batch["purpose"])
        product, method = _catalogue_match(db, data, catalogue)
        db.execute("UPDATE import_rows SET normalized_data=?,state=?,matched_product_id=?,match_method=?,errors=?,warnings=? WHERE id=?",
                   (json.dumps(data), _state_for(errors, product), product["id"] if product else None, method,
                    json.dumps(errors), json.dumps(warnings), r["id"]))
    db.execute("INSERT INTO import_events(batch_id,user_id,at,action,details) VALUES(?,?,?,?,?)",
               (bid, u["id"], now(), "columns_mapped", json.dumps(clean)))
    return {"column_map": clean, "summary": _import_summary(db, bid)}

@route("PUT", r"/api/imports/(\d+)/rows/(\d+)", ("pharmacy", "wholesaler"))
def update_import_row(db, u, b, _q, bid, rowid):
    batch = _load_import(db, u, int(bid))
    row = db.execute("SELECT * FROM import_rows WHERE id=? AND batch_id=?", (rowid, bid)).fetchone()
    if not row: raise ApiError(404, "import row not found")
    action = b.get("action")
    if action == "exclude":
        db.execute("UPDATE import_rows SET state='excluded' WHERE id=?", (rowid,))
    elif action in ("include", "edit"):
        if action == "edit":
            data = b.get("data")
            if not isinstance(data, dict): raise ApiError(400, "data must be an object")
            data = {k: str(v).strip()[:300] for k,v in data.items() if k in IMPORT_FIELDS and v is not None and str(v).strip()}
        else:
            data = json.loads(row["normalized_data"])
        errors, warnings = _validate_import_row(data, batch["purpose"])
        product, method = _catalogue_match(db, data)
        db.execute("UPDATE import_rows SET normalized_data=?,state=?,matched_product_id=?,match_method=?,errors=?,warnings=? WHERE id=?",
                   (json.dumps(data), _state_for(errors, product), product["id"] if product else None, method,
                    json.dumps(errors), json.dumps(warnings), rowid))
    elif action == "match":
        product = db.execute("SELECT * FROM products WHERE id=?", (b.get("product_id"),)).fetchone()
        if not product: raise ApiError(400, "selected catalogue medicine does not exist")
        data = json.loads(row["normalized_data"])
        # A manual match is the user's decision, but it must not contradict what the spreadsheet itself says,
        # unless the user explicitly confirms the override.
        problems = [f"the selected medicine has a different {c}" for c in _identity_conflicts(data, product)]
        note = _text_strength_conflict(data, product)
        if note: problems.append(note)
        if problems and not b.get("override"):
            raise ApiError(409, "; ".join(problems) + ". Choose another medicine, correct the row, or confirm the override")
        errors, warnings = _validate_import_row(data, batch["purpose"])
        if errors: raise ApiError(400, "; ".join(errors))
        db.execute("UPDATE import_rows SET state='matched',matched_product_id=?,match_method=?,errors='[]',warnings=? WHERE id=?",
                   (product["id"], "manual_override" if problems else "manual", json.dumps(warnings), rowid))
    else:
        raise ApiError(400, "action must be exclude, include, match or edit")
    db.execute("UPDATE import_batches SET updated_at=? WHERE id=?", (now(), bid))
    db.execute("INSERT INTO import_events(batch_id,user_id,at,action,details) VALUES(?,?,?,?,?)",
               (bid, u["id"], now(), "row_"+action, json.dumps({"row_id": int(rowid), "override": bool(b.get("override"))})))
    return {"summary": _import_summary(db, bid)}

@route("GET", r"/api/imports/(\d+)/catalogue", ("pharmacy", "wholesaler"))
def import_catalogue(db, u, _b, q, bid):
    _load_import(db, u, int(bid))
    term = (q.get("q") or [""])[0].strip()[:100]
    return {"products": _search_catalogue(db.execute("SELECT * FROM products").fetchall(), term)}


@route("POST", r"/api/imports/(\d+)/rows/(\d+)/catalogue-product", ("pharmacy", "wholesaler"))
def add_import_catalogue_product(db, u, b, _q, bid, rowid):
    batch = _load_import(db, u, int(bid))
    row = db.execute("SELECT * FROM import_rows WHERE id=? AND batch_id=?", (rowid, bid)).fetchone()
    if not row:
        raise ApiError(404, "import row not found")
    data = json.loads(row["normalized_data"])
    name = s(b, "name", maxlen=120)
    strength = s(b, "strength", False, 120) or "Not specified"
    form = s(b, "form", False, 80) or "Not specified"
    pack = s(b, "pack", False, 80) or "Unspecified pack"
    identity = "|".join(x.strip().lower() for x in (name, strength, form, pack))
    existing = db.execute(
        "SELECT * FROM products WHERE lower(name)=lower(?) AND lower(strength)=lower(?) "
        "AND lower(form)=lower(?) AND lower(pack)=lower(?) LIMIT 1", (name, strength, form, pack)).fetchone()
    if existing:
        product = existing
    else:
        product_id = "custom-" + sha(identity)[:24]
        product_cols = {r[1] for r in db.execute("PRAGMA table_info(products)")}
        has_units = "units_per_pack" in product_cols and "unit_label" in product_cols
        units_match = re.search(r"\b(?:box|pack|strip)\s+of\s+(\d+)\b", pack, re.I)
        units = int(units_match.group(1)) if units_match else 1
        f = form.lower()
        label = ("tablets" if "tablet" in f else "capsules" if "capsule" in f else
                 "vials" if "vial" in f else "sachets" if "sachet" in f else
                 "bottles" if "bottle" in f or "suspension" in f else "units")
        if has_units:
            db.execute("INSERT OR IGNORE INTO products(id,name,strength,form,pack,base_price,units_per_pack,unit_label) "
                       "VALUES(?,?,?,?,?,NULL,?,?)", (product_id, name, strength, form, pack, units, label))
        else:
            db.execute("INSERT OR IGNORE INTO products(id,name,strength,form,pack,base_price) VALUES(?,?,?,?,?,NULL)",
                       (product_id, name, strength, form, pack))
        product = db.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone()
        if not product:
            raise ApiError(409, "could not add that product to the catalogue")
    problems = [f"the product has a different {c}" for c in _identity_conflicts(data, product)]
    strength_note = _text_strength_conflict(data, product)
    if strength_note:
        problems.append(strength_note)
    if problems:
        raise ApiError(409, "; ".join(problems) + ". Correct the product details to match the spreadsheet row")
    errors, warnings = _validate_import_row(data, batch["purpose"])
    state = _state_for(errors, product)
    db.execute("UPDATE import_rows SET state=?,matched_product_id=?,match_method='catalogue_added',errors=?,warnings=? WHERE id=?",
               (state, product["id"], json.dumps(errors), json.dumps(warnings), rowid))
    db.execute("UPDATE import_batches SET updated_at=? WHERE id=?", (now(), bid))
    db.execute("INSERT INTO import_events(batch_id,user_id,at,action,details) VALUES(?,?,?,?,?)",
               (bid, u["id"], now(), "catalogue_product_added", json.dumps({"row_id": int(rowid), "product_id": product["id"]})))
    return {"product": {"id": product["id"], "name": product["name"], "strength": product["strength"],
                         "form": product["form"], "pack": product["pack"]},
            "summary": _import_summary(db, bid)}

@route("POST", r"/api/imports/(\d+)/commit", ("pharmacy",))
def commit_procurement_import(db, u, b, _q, bid):
    batch = _load_import(db, u, int(bid))
    if batch["purpose"] != "procurement": raise ApiError(403, "this is not a procurement import")
    need_verified(u)
    wids = b.get("wholesaler_ids")
    if not isinstance(wids, list) or not wids: raise ApiError(400, "choose at least one wholesaler")
    wids = list(dict.fromkeys(wids))
    for wid in wids:
        if not isinstance(wid, int) or not db.execute("SELECT 1 FROM orgs WHERE id=? AND kind='wholesaler' AND verified=1",(wid,)).fetchone():
            raise ApiError(400, f"wholesaler {wid} is not available")
    rows = db.execute("SELECT * FROM import_rows WHERE batch_id=? AND state='matched' ORDER BY row_number",(bid,)).fetchall()
    if not rows: raise ApiError(409, "there are no valid matched rows to import")
    lines, seen = [], {}
    for row in rows:
        data = json.loads(row["normalized_data"])
        product = db.execute("SELECT * FROM products WHERE id=?",(row["matched_product_id"],)).fetchone()
        try: qty, unit_word = _quantity_and_unit(data)
        except ValueError: raise ApiError(409, f"sheet row {row['row_number']}: the quantity is not valid; correct or exclude the row")
        kind = _unit_kind(unit_word)
        if kind is None: raise ApiError(409, f"sheet row {row['row_number']}: unrecognised unit '{unit_word}'; correct or exclude the row")
        kind = kind or "pack"
        if (product["id"], kind) in seen:
            raise ApiError(409, f"{product['name']} appears on sheet rows {seen[(product['id'], kind)]} and {row['row_number']}; exclude or correct one of them")
        seen[(product["id"], kind)] = row["row_number"]
        units_per_pack = max(1,int(product["units_per_pack"] or 1))
        if kind == "unit" and units_per_pack <= 1:
            raise ApiError(409, f"sheet row {row['row_number']}: {product['name']} cannot be bought by single units; use packs or exclude the row")
        lines.append((row, product, qty, kind, units_per_pack))
    created=now(); rid=db.execute("INSERT INTO requests(pharmacy_id,created_at,needed_by,quote_deadline,note) VALUES(?,?,?,?,?)",
                                  (u["org_id"],created,"",created+24*60*60*1000,f"Created from MEDISOKO Smart Import · {batch['filename']}")).lastrowid
    for row, product, qty, kind, units_per_pack in lines:
        db.execute("INSERT INTO request_items(request_id,product_id,name,detail,qty,purchase_unit,units_per_pack,unit_label) VALUES(?,?,?,?,?,?,?,?)",
                   (rid,product["id"],product["name"]," · ".join(x for x in (product["strength"],product["form"],product["pack"]) if x and x!="—"),
                    qty,kind,units_per_pack,product["unit_label"] or "units"))
        db.execute("UPDATE import_rows SET state='imported' WHERE id=?",(row["id"],))
    for wid in wids: db.execute("INSERT INTO request_wholesalers(request_id,wholesaler_id) VALUES(?,?)",(rid,wid))
    hist(db,rid,f"Request created from Smart Import ({len(lines)} matched rows)")
    db.execute("UPDATE import_batches SET status='imported',updated_at=? WHERE id=?",(now(),bid))
    db.execute("INSERT INTO import_events(batch_id,user_id,at,action,details) VALUES(?,?,?,?,?)",
               (bid,u["id"],now(),"committed",json.dumps({"request_id":rid,"rows":len(lines)})))
    return {"request_id":rid,"imported_rows":len(lines),"excluded_or_unmatched":_import_summary(db,bid)}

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
            if method == "GET" and u.path.startswith("/Images/"):
                image_root = os.path.realpath(os.path.join(HERE, "Images"))
                image_path = os.path.realpath(os.path.join(HERE, unquote(u.path).lstrip("/\\")))
                allowed = (".jpg", ".jpeg", ".png", ".webp")
                try:
                    inside_images = os.path.commonpath((image_root, image_path)) == image_root
                except ValueError:
                    inside_images = False
                if inside_images and image_path.lower().endswith(allowed) and os.path.isfile(image_path):
                    import mimetypes
                    return self.send(200, open(image_path, "rb").read(), mimetypes.guess_type(image_path)[0] or "application/octet-stream")
            return self.send(404, {"error": "not found"})
        db = connect()
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 37_000_000:
                raise ApiError(413, "request too large (maximum 37 MB, including upload encoding)")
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
