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
from .events import emit
from .money import DEFAULT_FEE_ZAT, kzt_to_zat
from .wallet import Wallet

DAY = 86_400
CODE_RE = re.compile(r"TMR-[A-Z2-7]{8}")
_B32 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"


class BillingError(Exception):
    pass


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _new_code() -> str:
    return "TMR-" + "".join(secrets.choice(_B32) for _ in range(8))


def memo_for(code: str) -> str:
    return f"Tumar {code}"


# ---------- plans ----------

def create_plan(conn, name: str, price_kzt: float, period_days: int) -> int:
    if price_kzt <= 0 or period_days <= 0:
        raise BillingError("price and period must be positive")
    with tx(conn):
        cur = conn.execute(
            "INSERT INTO plans (name, price_kzt, period_days) VALUES (?, ?, ?)",
            (name, price_kzt, period_days))
    return cur.lastrowid


def seed_default_plans(conn) -> None:
    if not conn.execute("SELECT 1 FROM plans LIMIT 1").fetchone():
        create_plan(conn, "Starter", 2_000, 30)
        create_plan(conn, "Pro", 5_000, 30)
        create_plan(conn, "Team (week)", 3_000, 7)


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


def payment_uri(code: str, amount_zat: int, plan_name: str) -> str:
    return zip321.build_uri(zip321.Payment(
        address=settings.merchant_address, amount_zat=amount_zat, memo=memo_for(code),
        label=settings.merchant_name, message=f"{plan_name} subscription"))


def _create_invoice(conn, sub_id: int, plan, rate: float, now: int, ttl_min: int | None = None) -> Checkout:
    amount = kzt_to_zat(plan["price_kzt"], rate)
    code = _new_code()
    expires = now + (ttl_min or settings.invoice_ttl_min) * 60
    conn.execute(
        """INSERT INTO invoices (code, subscription_id, amount_zat, price_kzt, rate_kzt,
           created_at, expires_at, status) VALUES (?, ?, ?, ?, ?, ?, ?, 'open')""",
        (code, sub_id, amount, plan["price_kzt"], rate, now, expires))
    return Checkout(None, code, amount, plan["price_kzt"], rate,
                    payment_uri(code, amount, plan["name"]), expires)


def checkout_for_invoice(conn, inv) -> Checkout:
    plan = conn.execute("SELECT p.name FROM plans p JOIN subscriptions s ON s.plan_id = p.id "
                        "WHERE s.id = ?", (inv["subscription_id"],)).fetchone()
    return Checkout(None, inv["code"], inv["amount_zat"], inv["price_kzt"], inv["rate_kzt"],
                    payment_uri(inv["code"], inv["amount_zat"], plan["name"]), inv["expires_at"])


def open_invoice(conn, sub_id: int, now: int):
    return conn.execute(
        "SELECT * FROM invoices WHERE subscription_id = ? AND status IN ('open','underpaid') "
        "AND expires_at > ? ORDER BY id DESC LIMIT 1", (sub_id, now)).fetchone()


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
        emit(conn, "subscription.created", {"subscription_id": cur.lastrowid, "plan_id": plan_id,
                                            "invoice_code": co.invoice_code})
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
    existing = open_invoice(conn, sub["id"], now)
    if existing:
        return checkout_for_invoice(conn, existing)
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
    entered_grace: int = 0
    expired_subscriptions: int = 0
    renewal_invoices: int = 0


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
    txids = [r[0] for r in conn.execute("SELECT txid FROM payments WHERE invoice_id=?", (inv["id"],))]
    emit(conn, "invoice.paid", {
        "invoice_id": inv["id"], "code": inv["code"], "subscription_id": sub["id"], "plan_id": plan["id"],
        "amount_zat": inv["amount_zat"], "received_zat": received, "rate_kzt": inv["rate_kzt"],
        "price_kzt": inv["price_kzt"], "period_start": start, "period_end": end, "txids": txids,
        "paid_at": now})


def reconcile(conn, wallet: Wallet, now: int | None = None) -> SyncReport:
    now = now or int(time.time())
    rep = SyncReport()
    wallet.sync()
    incoming = wallet.incoming()
    # fetch the rate before taking the DB lock, the API call can be slow
    from .rates import zec_kzt_rate
    rate = zec_kzt_rate()
    with tx(conn):
        for p in incoming:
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
                emit(conn, "invoice.underpaid", {"invoice_id": inv["id"], "code": inv["code"],
                                                 "subscription_id": inv["subscription_id"],
                                                 "amount_zat": inv["amount_zat"], "received_zat": received})
                rep.underpaid += 1
        rep.expired_invoices = conn.execute(
            "UPDATE invoices SET status='expired' WHERE status='open' AND expires_at <= ?", (now,)).rowcount
        grace = settings.grace_days * DAY
        for sub in conn.execute("SELECT id, paid_until FROM subscriptions WHERE status='active' "
                                "AND paid_until <= ? AND paid_until + ? > ?", (now, grace, now)).fetchall():
            conn.execute("UPDATE subscriptions SET status='grace' WHERE id=?", (sub["id"],))
            emit(conn, "subscription.grace", {"subscription_id": sub["id"], "paid_until": sub["paid_until"],
                                              "grace_until": sub["paid_until"] + grace})
            rep.entered_grace += 1
        for sub in conn.execute("SELECT id, paid_until FROM subscriptions WHERE status IN ('active','grace') "
                                "AND paid_until + ? <= ?", (grace, now)).fetchall():
            conn.execute("UPDATE subscriptions SET status='expired' WHERE id=?", (sub["id"],))
            emit(conn, "subscription.expired", {"subscription_id": sub["id"], "paid_until": sub["paid_until"]})
            rep.expired_subscriptions += 1
        rep.renewal_invoices = _dunning(conn, now, rate)
    return rep


def _dunning(conn, now: int, rate: float | None = None) -> int:
    """Open a renewal invoice for every subscription that is close to expiry or in grace.

    Zcash has no pull payments, so this is how renewals work: a fresh ZIP-321 link
    that the SaaS shows to the customer (it is returned by access() as renew_uri).
    """
    from .rates import zec_kzt_rate
    window = settings.renew_window_days * DAY
    subs = conn.execute("SELECT * FROM subscriptions WHERE status IN ('active','grace') AND paid_until <= ?",
                        (now + window,)).fetchall()
    made = 0
    for sub in subs:
        if open_invoice(conn, sub["id"], now):
            continue
        rate = rate or zec_kzt_rate()
        plan = conn.execute("SELECT * FROM plans WHERE id=?", (sub["plan_id"],)).fetchone()
        # renewal links stay valid for the whole renewal window plus grace
        ttl = (settings.renew_window_days + settings.grace_days) * 24 * 60
        _create_invoice(conn, sub["id"], plan, rate, now, ttl_min=ttl)
        made += 1
    return made


def dunning_list(conn, now: int | None = None) -> list[dict]:
    now = now or int(time.time())
    window = settings.renew_window_days * DAY
    rows = conn.execute(
        """SELECT s.id, s.status, s.paid_until, p.name AS plan FROM subscriptions s
           JOIN plans p ON p.id = s.plan_id
           WHERE s.status IN ('active','grace') AND s.paid_until <= ? ORDER BY s.paid_until""",
        (now + window,)).fetchall()
    out = []
    for r in rows:
        inv = open_invoice(conn, r["id"], now)
        out.append({"subscription_id": r["id"], "plan": r["plan"], "status": r["status"],
                    "paid_until": r["paid_until"], "renewal_invoice": inv["code"] if inv else None,
                    "renew_uri": checkout_for_invoice(conn, inv).uri if inv else None})
    return out


# ---------- access ----------

def access(conn, token: str, now: int | None = None) -> dict:
    now = now or int(time.time())
    sub = _sub_by_token(conn, token)
    plan = conn.execute("SELECT name FROM plans WHERE id = ?", (sub["plan_id"],)).fetchone()
    paid_until = sub["paid_until"] or 0
    grace_until = paid_until + settings.grace_days * DAY if paid_until else 0
    if sub["status"] == "cancelled":
        state = "active" if paid_until > now else "cancelled"
    elif paid_until > now:
        state = "active"
    elif sub["status"] in ("active", "grace") and grace_until > now:
        state = "grace"
    elif sub["status"] == "pending":
        state = "pending"
    else:
        state = "expired"
    days_left = max(0, (paid_until - now) // DAY) if state == "active" else 0
    inv = open_invoice(conn, sub["id"], now) if state in ("active", "grace", "expired", "pending") else None
    return {"active": state in ("active", "grace"), "state": state, "status": sub["status"],
            "plan": plan["name"], "paid_until": sub["paid_until"],
            "grace_until": grace_until if state == "grace" else None, "days_left": int(days_left),
            "renew_soon": state == "grace" or (state == "active" and paid_until - now <= settings.renew_window_days * DAY),
            "renew_uri": checkout_for_invoice(conn, inv).uri if inv else None,
            "renew_invoice": inv["code"] if inv else None}


# ---------- refunds ----------

def refund_quote(conn, token: str, now: int | None = None) -> tuple[int, int]:
    """Return (invoice_id, refund_zat) for unused days of the current period."""
    now = now or int(time.time())
    sub = _sub_by_token(conn, token)
    # every paid period that is not used up yet: renewing early stacks periods, and
    # cancelling ends all of them, so all of them are refunded pro rata in one go
    invs = conn.execute(
        """SELECT * FROM invoices WHERE subscription_id=? AND status='paid' AND period_end > ?
           ORDER BY period_end DESC""", (sub["id"], now)).fetchall()
    if not invs:
        raise BillingError("nothing to refund")
    inv = invs[0]
    for i in invs:
        if conn.execute("SELECT 1 FROM refunds WHERE invoice_id=?", (i["id"],)).fetchone():
            raise BillingError("refund already requested for this payment")
    amount = -DEFAULT_FEE_ZAT
    for i in invs:
        total = i["period_end"] - i["period_start"]
        unused = i["period_end"] - max(now, i["period_start"])
        amount += i["amount_zat"] * unused // total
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
        conn.execute("UPDATE invoices SET status='expired' WHERE subscription_id=? AND status='open'",
                     (sub["id"],))
        code = conn.execute("SELECT code FROM invoices WHERE id=?", (inv_id,)).fetchone()[0]
        emit(conn, "refund.requested", {"refund_id": cur.lastrowid, "invoice_id": inv_id, "code": code,
                                        "subscription_id": sub["id"], "amount_zat": amount})
    return cur.lastrowid


def send_refund(conn, wallet: Wallet, refund_id: int, now: int | None = None) -> str:
    now = now or int(time.time())
    r = conn.execute("SELECT r.*, i.code FROM refunds r JOIN invoices i ON i.id = r.invoice_id "
                     "WHERE r.id=?", (refund_id,)).fetchone()
    # a failed send (node down, bad address) can be retried, otherwise the customer is stuck
    if not r or r["status"] not in ("requested", "failed") or not r["refund_address"]:
        raise BillingError("refund is not pending")
    # ZIP-321 / protocol: transparent addresses cannot receive a memo
    memo = None if zip321.is_transparent(r["refund_address"]) else f"Tumar refund {r['code']}"
    try:
        txid = wallet.send(r["refund_address"], r["amount_zat"], memo)
    except Exception as e:
        with tx(conn):
            conn.execute("UPDATE refunds SET status='failed', error=? WHERE id=?", (str(e)[:500], refund_id))
        raise
    with tx(conn):
        # wipe the customer's address once it is no longer needed
        conn.execute("UPDATE refunds SET status='sent', sent_at=?, txid=?, refund_address=NULL, error=NULL "
                     "WHERE id=?",
                     (now, txid, refund_id))
        emit(conn, "refund.sent", {"refund_id": refund_id, "invoice_id": r["invoice_id"], "code": r["code"],
                                   "amount_zat": r["amount_zat"], "txid": txid})
    return txid
