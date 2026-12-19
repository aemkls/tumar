"""Subscription billing on top of shielded payments.

Flow:
  subscribe()   -> access token for the customer + open invoice + ZIP-321 URI
  reconcile()   -> reads incoming payments from the wallet, matches memo codes
                   to invoices, extends paid periods
  access()      -> what a SaaS backend calls to decide whether to unlock
  request_refund() / send_refund() -> pro-rated refund for unused days

Zcash has no pull payments, so renewals are new invoices that the customer pays
from their wallet. The app tracks periods and reminds; nothing is auto-charged.
"""
from __future__ import annotations

import hashlib
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass

from . import zip321
from .config import settings
from .db import tx
from .money import DEFAULT_FEE_ZAT, kzt_to_zat
from .wallet import Wallet

DAY = 86_400
CODE_RE = re.compile(r"ZNTH-[A-Z2-7]{8}")
_B32 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"


class BillingError(Exception):
    pass


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _new_code() -> str:
    return "ZNTH-" + "".join(secrets.choice(_B32) for _ in range(8))


def memo_for(code: str) -> str:
    return f"Zenith {code}"


# ---------- plans ----------

def create_plan(conn, name: str, price_kzt: float, period_days: int) -> int:
    if price_kzt <= 0 or period_days <= 0:
        raise BillingError("price and period must be positive")
    with tx(conn):
        cur = conn.execute(
            "INSERT INTO plans (name, price_kzt, period_days) VALUES (?, ?, ?)",
            (name, price_kzt, period_days))
    return cur.lastrowid


def list_plans(conn, only_active=True):
    q = "SELECT * FROM plans" + (" WHERE active = 1" if only_active else "") + " ORDER BY price_kzt"
    return conn.execute(q).fetchall()


# ---------- invoices ----------

@dataclass
class Checkout:
    token: str | None
    invoice_code: str
    amount_zat: int
    price_kzt: float
    rate_kzt: float
    uri: str
    expires_at: int


def _create_invoice(conn, sub_id: int, plan, rate: float, now: int) -> Checkout:
    amount = kzt_to_zat(plan["price_kzt"], rate)
    code = _new_code()
    expires = now + settings.invoice_ttl_min * 60
    conn.execute(
        """INSERT INTO invoices (code, subscription_id, amount_zat, price_kzt, rate_kzt,
           created_at, expires_at, status) VALUES (?, ?, ?, ?, ?, ?, ?, 'open')""",
        (code, sub_id, amount, plan["price_kzt"], rate, now, expires))
    uri = zip321.build_uri(zip321.Payment(
        address=settings.merchant_address, amount_zat=amount, memo=memo_for(code),
        label=settings.merchant_name, message=f"{plan['name']} subscription"))
    return Checkout(None, code, amount, plan["price_kzt"], rate, uri, expires)


def subscribe(conn, plan_id: int, rate: float, now: int | None = None) -> Checkout:
    now = now or int(time.time())
    plan = conn.execute("SELECT * FROM plans WHERE id = ? AND active = 1", (plan_id,)).fetchone()
    if not plan:
        raise BillingError("plan not found")
    token = secrets.token_urlsafe(18)
    with tx(conn):
        cur = conn.execute(
            "INSERT INTO subscriptions (plan_id, token_hash, created_at, status) VALUES (?, ?, ?, 'pending')",
            (plan_id, _hash(token), now))
        co = _create_invoice(conn, cur.lastrowid, plan, rate, now)
    co.token = token
    return co


def _sub_by_token(conn, token: str):
    sub = conn.execute("SELECT * FROM subscriptions WHERE token_hash = ?", (_hash(token),)).fetchone()
    if not sub:
        raise BillingError("unknown access token")
    return sub


def renew(conn, token: str, rate: float, now: int | None = None) -> Checkout:
    now = now or int(time.time())
    sub = _sub_by_token(conn, token)
    if sub["status"] == "cancelled":
        raise BillingError("subscription is cancelled")
    open_inv = conn.execute(
        "SELECT code FROM invoices WHERE subscription_id = ? AND status = 'open' AND expires_at > ?",
        (sub["id"], now)).fetchone()
    if open_inv:
        raise BillingError(f"there is already an open invoice {open_inv['code']}")
    plan = conn.execute("SELECT * FROM plans WHERE id = ?", (sub["plan_id"],)).fetchone()
    with tx(conn):
        co = _create_invoice(conn, sub["id"], plan, rate, now)
    return co


def invoice_by_code(conn, code: str):
    return conn.execute("SELECT * FROM invoices WHERE code = ?", (code,)).fetchone()


# ---------- reconciliation ----------

@dataclass
class SyncReport:
    new_payments: int = 0
    paid: int = 0
    underpaid: int = 0
    unmatched: int = 0
    waiting_confirmations: int = 0
    expired_invoices: int = 0
    expired_subscriptions: int = 0


def _mark_paid(conn, inv, received: int, now: int) -> None:
    sub = conn.execute("SELECT * FROM subscriptions WHERE id = ?", (inv["subscription_id"],)).fetchone()
    plan = conn.execute("SELECT * FROM plans WHERE id = ?", (sub["plan_id"],)).fetchone()
    start = max(now, sub["paid_until"] or 0)
    end = start + plan["period_days"] * DAY
    conn.execute(
        """UPDATE invoices SET status='paid', received_zat=?, paid_at=?, period_start=?, period_end=?
           WHERE id=?""", (received, now, start, end, inv["id"]))
    if sub["status"] != "cancelled":
        conn.execute("UPDATE subscriptions SET paid_until=?, status='active' WHERE id=?", (end, sub["id"]))


def reconcile(conn, wallet: Wallet, now: int | None = None) -> SyncReport:
    now = now or int(time.time())
    rep = SyncReport()
    wallet.sync()
    with tx(conn):
        for p in wallet.incoming():
            if conn.execute("SELECT 1 FROM payments WHERE txid=? AND output_index=?",
                            (p.txid, p.output_index)).fetchone():
                continue
            if p.confirmations < settings.min_confirmations:
                rep.waiting_confirmations += 1
                continue
            m = CODE_RE.search(p.memo or "")
            inv = invoice_by_code(conn, m.group(0)) if m else None
            conn.execute(
                "INSERT INTO payments (txid, output_index, invoice_id, amount_zat, memo, height, seen_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (p.txid, p.output_index, inv["id"] if inv else None, p.amount_zat, p.memo, p.height, now))
            rep.new_payments += 1
            if not inv:
                rep.unmatched += 1
                continue
            if inv["status"] == "paid":
                continue  # extra payment to a paid invoice stays visible in payments
            received = conn.execute("SELECT COALESCE(SUM(amount_zat),0) FROM payments WHERE invoice_id=?",
                                    (inv["id"],)).fetchone()[0]
            if received >= inv["amount_zat"]:
                _mark_paid(conn, inv, received, now)
                rep.paid += 1
            else:
                conn.execute("UPDATE invoices SET status='underpaid', received_zat=? WHERE id=?",
                             (received, inv["id"]))
                rep.underpaid += 1
        rep.expired_invoices = conn.execute(
            "UPDATE invoices SET status='expired' WHERE status='open' AND expires_at <= ?", (now,)).rowcount
        rep.expired_subscriptions = conn.execute(
            "UPDATE subscriptions SET status='expired' WHERE status='active' AND paid_until <= ?",
            (now,)).rowcount
    return rep


# ---------- access ----------

def access(conn, token: str, now: int | None = None) -> dict:
    now = now or int(time.time())
    sub = _sub_by_token(conn, token)
    plan = conn.execute("SELECT name FROM plans WHERE id = ?", (sub["plan_id"],)).fetchone()
    active = sub["status"] in ("active", "cancelled") and (sub["paid_until"] or 0) > now
    days_left = max(0, ((sub["paid_until"] or 0) - now) // DAY) if active else 0
    return {"active": bool(active), "status": sub["status"], "plan": plan["name"],
            "paid_until": sub["paid_until"], "days_left": int(days_left),
            "renew_soon": bool(active and days_left <= 3)}


# ---------- refunds ----------

def refund_quote(conn, token: str, now: int | None = None) -> tuple[int, int]:
    """Return (invoice_id, refund_zat) for unused days of the current period."""
    now = now or int(time.time())
    sub = _sub_by_token(conn, token)
    inv = conn.execute(
        """SELECT * FROM invoices WHERE subscription_id=? AND status='paid' AND period_end > ?
           ORDER BY period_end DESC LIMIT 1""", (sub["id"], now)).fetchone()
    if not inv:
        raise BillingError("nothing to refund")
    if conn.execute("SELECT 1 FROM refunds WHERE invoice_id=?", (inv["id"],)).fetchone():
        raise BillingError("refund already requested for this payment")
    total = inv["period_end"] - inv["period_start"]
    unused = inv["period_end"] - max(now, inv["period_start"])
    amount = inv["amount_zat"] * unused // total - DEFAULT_FEE_ZAT
    if amount <= 0:
        raise BillingError("refund would not cover the network fee")
    return inv["id"], int(amount)


def request_refund(conn, token: str, refund_address: str, now: int | None = None) -> int:
    now = now or int(time.time())
    if not refund_address or len(refund_address) < 20:
        raise BillingError("refund address looks invalid")
    inv_id, amount = refund_quote(conn, token, now)
    sub = _sub_by_token(conn, token)
    with tx(conn):
        cur = conn.execute(
            "INSERT INTO refunds (invoice_id, amount_zat, refund_address, status, created_at) "
            "VALUES (?, ?, ?, 'requested', ?)", (inv_id, amount, refund_address, now))
        conn.execute("UPDATE subscriptions SET status='cancelled', paid_until=? WHERE id=?",
                     (now, sub["id"]))
    return cur.lastrowid


def send_refund(conn, wallet: Wallet, refund_id: int, now: int | None = None) -> str:
    now = now or int(time.time())
    r = conn.execute("SELECT r.*, i.code FROM refunds r JOIN invoices i ON i.id = r.invoice_id "
                     "WHERE r.id=?", (refund_id,)).fetchone()
    if not r or r["status"] != "requested":
        raise BillingError("refund is not pending")
    try:
        txid = wallet.send(r["refund_address"], r["amount_zat"], f"Zenith refund {r['code']}")
    except Exception as e:
        with tx(conn):
            conn.execute("UPDATE refunds SET status='failed', error=? WHERE id=?", (str(e)[:500], refund_id))
        raise
    with tx(conn):
        # wipe the customer's address once it is no longer needed
        conn.execute("UPDATE refunds SET status='sent', sent_at=?, txid=?, refund_address=NULL WHERE id=?",
                     (now, txid, refund_id))
    return txid
