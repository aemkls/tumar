"""Merchant accounting built only from what the watch-only wallet and the DB know."""
from __future__ import annotations

import time

import pandas as pd

from .money import ZAT_PER_ZEC

DAY = 86_400


def _df(conn, q, params=()):
    return pd.read_sql_query(q, conn, params=params)


def income_by_month(conn) -> pd.DataFrame:
    df = _df(conn, "SELECT paid_at, received_zat, rate_kzt FROM invoices WHERE status='paid'")
    refunds = _df(conn, "SELECT r.sent_at AS at, r.amount_zat, i.rate_kzt FROM refunds r "
                        "JOIN invoices i ON i.id=r.invoice_id WHERE r.status='sent'")
    cols = ["month", "income_zec", "income_kzt", "refunds_zec", "refunds_kzt", "net_zec", "net_kzt"]
    if df.empty and refunds.empty:
        return pd.DataFrame(columns=cols)
    df["month"] = pd.to_datetime(df["paid_at"], unit="s").dt.strftime("%Y-%m")
    df["zec"] = df["received_zat"] / ZAT_PER_ZEC
    df["kzt"] = df["zec"] * df["rate_kzt"]
    inc = df.groupby("month")[["zec", "kzt"]].sum().rename(columns={"zec": "income_zec", "kzt": "income_kzt"})
    if not refunds.empty:
        refunds["month"] = pd.to_datetime(refunds["at"], unit="s").dt.strftime("%Y-%m")
        refunds["zec"] = refunds["amount_zat"] / ZAT_PER_ZEC
        refunds["kzt"] = refunds["zec"] * refunds["rate_kzt"]
        ref = refunds.groupby("month")[["zec", "kzt"]].sum().rename(
            columns={"zec": "refunds_zec", "kzt": "refunds_kzt"})
        inc = inc.join(ref, how="outer")
    out = inc.fillna(0.0)
    for c in ("refunds_zec", "refunds_kzt"):
        if c not in out:
            out[c] = 0.0
    out["net_zec"] = out["income_zec"] - out["refunds_zec"]
    out["net_kzt"] = out["income_kzt"] - out["refunds_kzt"]
    return out.reset_index()[cols].round({"income_zec": 8, "refunds_zec": 8, "net_zec": 8,
                                          "income_kzt": 0, "refunds_kzt": 0, "net_kzt": 0})


def kpis(conn, now: int | None = None) -> dict:
    now = now or int(time.time())
    active = conn.execute(
        """SELECT COUNT(*) AS n, COALESCE(SUM(p.price_kzt * 30.0 / p.period_days), 0) AS mrr
           FROM subscriptions s JOIN plans p ON p.id = s.plan_id
           WHERE s.status='active' AND s.paid_until > ?""", (now,)).fetchone()
    churned = conn.execute(
        "SELECT COUNT(*) FROM subscriptions WHERE status IN ('expired','cancelled') "
        "AND COALESCE(paid_until, created_at) > ?", (now - 30 * DAY,)).fetchone()[0]
    expiring = conn.execute(
        "SELECT COUNT(*) FROM subscriptions WHERE status='active' AND paid_until BETWEEN ? AND ?",
        (now, now + 3 * DAY)).fetchone()[0]
    unmatched = conn.execute("SELECT COUNT(*) FROM payments WHERE invoice_id IS NULL").fetchone()[0]
    pending_refunds = conn.execute("SELECT COUNT(*) FROM refunds WHERE status='requested'").fetchone()[0]
    return {"active_subscriptions": active["n"], "mrr_kzt": round(active["mrr"]),
            "churned_30d": churned, "expiring_3d": expiring,
            "unmatched_payments": unmatched, "pending_refunds": pending_refunds}


def subscriptions_table(conn) -> pd.DataFrame:
    df = _df(conn, """SELECT s.id, p.name AS plan, s.status, s.created_at, s.paid_until
                      FROM subscriptions s JOIN plans p ON p.id=s.plan_id ORDER BY s.id DESC""")
    for c in ("created_at", "paid_until"):
        df[c] = pd.to_datetime(df[c], unit="s")
    return df


def invoices_table(conn) -> pd.DataFrame:
    df = _df(conn, """SELECT code, subscription_id AS sub, status, amount_zat, received_zat,
                      price_kzt, rate_kzt, created_at, paid_at FROM invoices ORDER BY id DESC""")
    df["amount_zec"] = df.pop("amount_zat") / ZAT_PER_ZEC
    df["received_zec"] = df.pop("received_zat") / ZAT_PER_ZEC
    for c in ("created_at", "paid_at"):
        df[c] = pd.to_datetime(df[c], unit="s")
    return df


def unmatched_payments(conn) -> pd.DataFrame:
    df = _df(conn, "SELECT txid, amount_zat, memo, seen_at FROM payments WHERE invoice_id IS NULL")
    df["amount_zec"] = df.pop("amount_zat") / ZAT_PER_ZEC
    return df


def refunds_table(conn) -> pd.DataFrame:
    df = _df(conn, """SELECT r.id, i.code AS invoice, r.amount_zat, r.status, r.created_at, r.txid, r.error
                      FROM refunds r JOIN invoices i ON i.id=r.invoice_id ORDER BY r.id DESC""")
    df["amount_zec"] = df.pop("amount_zat") / ZAT_PER_ZEC
    return df
