"""SQLite storage (stdlib sqlite3 — no ORM dependency).

Every business-scoped table carries business_id so Phase 2 multi-tenancy
is a routing change, not a schema change.
"""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS businesses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'spa',          -- spa | salon
    phone_number_id TEXT DEFAULT '',           -- Meta phone_number_id for webhook routing
    greeting TEXT DEFAULT '',
    location TEXT DEFAULT '',
    open_time TEXT NOT NULL DEFAULT '10:00',
    close_time TEXT NOT NULL DEFAULT '20:00',
    closed_weekdays TEXT DEFAULT '',           -- csv of weekday numbers, Mon=0 .. Sun=6
    slot_minutes INTEGER NOT NULL DEFAULT 60,
    staff_json TEXT DEFAULT '[]',              -- JSON list of therapist/stylist names
    confirmation_template TEXT DEFAULT '',     -- custom booking confirmation, blank = default
    info_extra TEXT DEFAULT ''                 -- extra text appended to Location & Hours
);
CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id INTEGER NOT NULL REFERENCES businesses(id),
    name TEXT NOT NULL,
    sort INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS services (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id INTEGER NOT NULL REFERENCES businesses(id),
    category_id INTEGER REFERENCES categories(id),
    name TEXT NOT NULL,
    price_npr INTEGER NOT NULL,
    duration_min INTEGER NOT NULL DEFAULT 60,
    description TEXT DEFAULT '',
    photo_url TEXT DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS customers (
    business_id INTEGER NOT NULL,
    phone TEXT NOT NULL,
    name TEXT DEFAULT '',
    PRIMARY KEY (business_id, phone)
);
CREATE TABLE IF NOT EXISTS conversations (
    business_id INTEGER NOT NULL,
    phone TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'start',
    context_json TEXT DEFAULT '{}',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (business_id, phone)
);
CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id INTEGER NOT NULL,
    phone TEXT NOT NULL,
    customer_name TEXT DEFAULT '',
    service_id INTEGER,
    service_name TEXT NOT NULL,
    price_npr INTEGER NOT NULL,
    duration_min INTEGER NOT NULL DEFAULT 60,
    date TEXT NOT NULL,                        -- YYYY-MM-DD
    time TEXT NOT NULL,                        -- HH:MM
    staff TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'booked',     -- booked | done | cancelled
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id INTEGER NOT NULL,
    phone TEXT NOT NULL,
    customer_name TEXT DEFAULT '',
    viewed TEXT DEFAULT '',
    converted INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS twilio_pending (
    business_id INTEGER NOT NULL,
    phone TEXT NOT NULL,
    options_json TEXT NOT NULL DEFAULT '[]',  -- ordered flow reply ids for numeric replies
    updated_at TEXT NOT NULL,
    PRIMARY KEY (business_id, phone)
);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id INTEGER,
    to_phone TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'mock',         -- mock | sent | failed
    created_at TEXT NOT NULL
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def connect():
    conn = sqlite3.connect(config.DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


# Columns added after the first release; applied to existing DBs on startup.
_MIGRATIONS = {
    "businesses": {
        "confirmation_template": "TEXT DEFAULT ''",
        "info_extra": "TEXT DEFAULT ''",
    },
}


def init_db() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)
        for table, columns in _MIGRATIONS.items():
            existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            for column, ddl in columns.items():
                if column not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def row_to_dict(row):
    return dict(row) if row is not None else None


# --- businesses -------------------------------------------------------------

def get_business_by_slug(slug: str):
    with connect() as conn:
        return row_to_dict(conn.execute(
            "SELECT * FROM businesses WHERE slug = ?", (slug,)).fetchone())


def get_business_by_phone_number_id(phone_number_id: str):
    if not phone_number_id:
        return None
    with connect() as conn:
        return row_to_dict(conn.execute(
            "SELECT * FROM businesses WHERE phone_number_id = ?",
            (phone_number_id,)).fetchone())


def first_business():
    with connect() as conn:
        return row_to_dict(conn.execute(
            "SELECT * FROM businesses ORDER BY id LIMIT 1").fetchone())


def list_businesses():
    with connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM businesses ORDER BY id")]


def update_business(business_id: int, fields: dict) -> None:
    allowed = {"name", "greeting", "location", "open_time", "close_time",
               "closed_weekdays", "slot_minutes", "staff_json", "phone_number_id",
               "confirmation_template", "info_extra"}
    sets = {k: v for k, v in fields.items() if k in allowed}
    if not sets:
        return
    sql = "UPDATE businesses SET " + ", ".join(f"{k} = ?" for k in sets) + " WHERE id = ?"
    with connect() as conn:
        conn.execute(sql, (*sets.values(), business_id))


# --- catalogue --------------------------------------------------------------

def list_categories(business_id: int):
    with connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM categories WHERE business_id = ? ORDER BY sort, id",
            (business_id,))]


def get_category(category_id: int):
    with connect() as conn:
        return row_to_dict(conn.execute(
            "SELECT * FROM categories WHERE id = ?", (category_id,)).fetchone())


def list_services(business_id: int, category_id=None, active_only=True):
    sql = "SELECT * FROM services WHERE business_id = ?"
    params = [business_id]
    if category_id is not None:
        sql += " AND category_id = ?"
        params.append(category_id)
    if active_only:
        sql += " AND active = 1"
    sql += " ORDER BY id"
    with connect() as conn:
        return [dict(r) for r in conn.execute(sql, params)]


def get_service(service_id: int):
    with connect() as conn:
        return row_to_dict(conn.execute(
            "SELECT * FROM services WHERE id = ?", (service_id,)).fetchone())


def update_service(service_id: int, fields: dict) -> None:
    allowed = {"name", "price_npr", "duration_min", "description", "active",
               "photo_url"}
    sets = {k: v for k, v in fields.items() if k in allowed}
    if not sets:
        return
    sql = "UPDATE services SET " + ", ".join(f"{k} = ?" for k in sets) + " WHERE id = ?"
    with connect() as conn:
        conn.execute(sql, (*sets.values(), service_id))


def add_service(business_id: int, category_id, name: str, price_npr: int,
                duration_min: int, photo_url: str = "") -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO services (business_id, category_id, name, price_npr,"
            " duration_min, photo_url) VALUES (?, ?, ?, ?, ?, ?)",
            (business_id, category_id, name, price_npr, duration_min, photo_url))
        return cur.lastrowid


# --- customers / conversations ----------------------------------------------

def upsert_customer(business_id: int, phone: str, name: str = "") -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO customers (business_id, phone, name) VALUES (?, ?, ?)"
            " ON CONFLICT(business_id, phone) DO UPDATE SET"
            " name = CASE WHEN excluded.name != '' THEN excluded.name ELSE customers.name END",
            (business_id, phone, name))


def get_customer_name(business_id: int, phone: str) -> str:
    with connect() as conn:
        row = conn.execute(
            "SELECT name FROM customers WHERE business_id = ? AND phone = ?",
            (business_id, phone)).fetchone()
        return row["name"] if row else ""


def get_conversation(business_id: int, phone: str):
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM conversations WHERE business_id = ? AND phone = ?",
            (business_id, phone)).fetchone()
    if row is None:
        return {"state": "start", "context": {}}
    return {"state": row["state"], "context": json.loads(row["context_json"] or "{}")}


def save_conversation(business_id: int, phone: str, state: str, context: dict) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO conversations (business_id, phone, state, context_json, updated_at)"
            " VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT(business_id, phone) DO UPDATE SET state = excluded.state,"
            " context_json = excluded.context_json, updated_at = excluded.updated_at",
            (business_id, phone, state, json.dumps(context), now_iso()))


# --- bookings / leads --------------------------------------------------------

def active_bookings_on(business_id: int, date: str):
    with connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM bookings WHERE business_id = ? AND date = ? AND status = 'booked'",
            (business_id, date))]


def create_booking(business_id, phone, customer_name, service, date, time, staff) -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO bookings (business_id, phone, customer_name, service_id,"
            " service_name, price_npr, duration_min, date, time, staff, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (business_id, phone, customer_name, service["id"], service["name"],
             service["price_npr"], service["duration_min"], date, time, staff, now_iso()))
        return cur.lastrowid


def list_bookings(business_id: int, from_date: str):
    with connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM bookings WHERE business_id = ? AND date >= ?"
            " ORDER BY date, time", (business_id, from_date))]


def set_booking_status(booking_id: int, status: str) -> None:
    with connect() as conn:
        conn.execute("UPDATE bookings SET status = ? WHERE id = ?", (status, booking_id))


def record_lead(business_id: int, phone: str, name: str, viewed: str) -> None:
    """One open lead per customer per business; refresh what they viewed."""
    with connect() as conn:
        row = conn.execute(
            "SELECT id FROM leads WHERE business_id = ? AND phone = ? AND converted = 0",
            (business_id, phone)).fetchone()
        if row:
            conn.execute("UPDATE leads SET viewed = ?, customer_name = ? WHERE id = ?",
                         (viewed, name, row["id"]))
        else:
            conn.execute(
                "INSERT INTO leads (business_id, phone, customer_name, viewed, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (business_id, phone, name, viewed, now_iso()))


def mark_lead_converted(business_id: int, phone: str) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE leads SET converted = 1 WHERE business_id = ? AND phone = ?",
            (business_id, phone))


def list_leads(business_id: int):
    with connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM leads WHERE business_id = ? ORDER BY converted, id DESC",
            (business_id,))]


# --- outbox ------------------------------------------------------------------

def record_outbox(business_id, to_phone: str, payload: dict, mode: str) -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO outbox (business_id, to_phone, payload_json, mode, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (business_id, to_phone, json.dumps(payload), mode, now_iso()))
        return cur.lastrowid


def list_outbox(to_phone: str = None):
    sql = "SELECT * FROM outbox"
    params = []
    if to_phone:
        sql += " WHERE to_phone = ?"
        params.append(to_phone)
    sql += " ORDER BY id"
    with connect() as conn:
        rows = [dict(r) for r in conn.execute(sql, params)]
    for r in rows:
        r["payload"] = json.loads(r["payload_json"])
    return rows


# --- Twilio pending menu options ----------------------------------------------

def set_twilio_pending(business_id: int, phone: str, option_ids: list) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO twilio_pending (business_id, phone, options_json, updated_at)"
            " VALUES (?, ?, ?, ?)"
            " ON CONFLICT(business_id, phone) DO UPDATE SET"
            " options_json = excluded.options_json,"
            " updated_at = excluded.updated_at",
            (business_id, phone, json.dumps(option_ids), now_iso()))


def get_twilio_pending(business_id: int, phone: str) -> list:
    with connect() as conn:
        row = conn.execute(
            "SELECT options_json FROM twilio_pending"
            " WHERE business_id = ? AND phone = ?",
            (business_id, phone)).fetchone()
    return json.loads(row["options_json"]) if row else []


def clear_twilio_pending(business_id: int, phone: str) -> None:
    with connect() as conn:
        conn.execute(
            "DELETE FROM twilio_pending WHERE business_id = ? AND phone = ?",
            (business_id, phone))
