import sqlite3
import threading
from contextlib import contextmanager

from .config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS plans (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    price_kzt REAL NOT NULL,
    period_days INTEGER NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
);
-- No customer name, email or phone is stored. A subscription is known only
-- by the hash of a random access token that the customer keeps.
CREATE TABLE IF NOT EXISTS subscriptions (
    id INTEGER PRIMARY KEY,
    plan_id INTEGER NOT NULL REFERENCES plans(id),
    token_hash TEXT NOT NULL UNIQUE,
    created_at INTEGER NOT NULL,
    paid_until INTEGER,
    status TEXT NOT NULL  -- pending | active | expired | cancelled
);
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,          -- goes into the memo
    subscription_id INTEGER NOT NULL REFERENCES subscriptions(id),
    amount_zat INTEGER NOT NULL,
    price_kzt REAL NOT NULL,
    rate_kzt REAL NOT NULL,             -- rate locked when the invoice was made
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    status TEXT NOT NULL,               -- open | paid | underpaid | expired
    received_zat INTEGER NOT NULL DEFAULT 0,
    paid_at INTEGER,
    period_start INTEGER,
    period_end INTEGER
);
CREATE TABLE IF NOT EXISTS payments (
    txid TEXT NOT NULL,
    output_index INTEGER NOT NULL DEFAULT 0,
    invoice_id INTEGER REFERENCES invoices(id),
    amount_zat INTEGER NOT NULL,
    memo TEXT,
    height INTEGER,
    seen_at INTEGER NOT NULL,
    PRIMARY KEY (txid, output_index)
);
CREATE TABLE IF NOT EXISTS refunds (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    amount_zat INTEGER NOT NULL,
    -- refund address is kept only until the refund is sent, then wiped
    refund_address TEXT,
    status TEXT NOT NULL,               -- requested | sent | failed
    created_at INTEGER NOT NULL,
    sent_at INTEGER,
    txid TEXT,
    error TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS refunds_one_per_invoice ON refunds(invoice_id);
"""


def connect(path: str | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or settings.db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


# One connection is shared by FastAPI worker threads and Streamlit sessions. Without this lock
# one thread's commit or rollback would also commit or roll back another thread's half-done
# transaction (e.g. a refund rolled back by an unrelated failure).
_tx_lock = threading.RLock()


@contextmanager
def tx(conn: sqlite3.Connection):
    with _tx_lock:
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
