"""Auditor share links: selective disclosure for bookkeeping.

A Zcash viewing key lets someone see payments without being able to spend.
This module applies the same idea to accounting: the merchant hands an
accountant a time-limited, read-only link that shows monthly totals for a
chosen period and nothing else. No access tokens, addresses, memos, txids,
invoice codes or per-customer rows ever leave this module.

Each snapshot carries a SHA-256 digest of its canonical JSON and an HMAC over
that digest made with a server key, so the merchant can later prove that a
figure the accountant quotes came from Tumar unchanged.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import json
import os
import secrets
import time
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse

from .config import settings
from .db import tx
from .deps import get_conn
from .money import ZAT_PER_ZEC

HOUR = 3_600
MAX_TTL_HOURS = 24 * 90
MAX_PERIOD_DAYS = 366 * 5
NOTE = "KZT at the rate locked when each invoice was issued. Reference figures, not a tax filing."
KEY_FILE = Path(os.getenv("TUMAR_AUDIT_KEY_FILE", "keys/audit_hmac.key"))
_SIGNED_OUT = ("digest", "signature")

SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_links (
    id TEXT PRIMARY KEY,
    secret_hash TEXT NOT NULL,          -- sha256 of the URL secret, the secret itself is never stored
    label TEXT NOT NULL DEFAULT '',
    period_from INTEGER NOT NULL,
    period_to INTEGER NOT NULL,         -- exclusive
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0,
    views INTEGER NOT NULL DEFAULT 0
);
"""


class AuditError(Exception):
    """Raised by open_link. The message is one of: not found, bad key, revoked, expired."""


def ensure_schema(conn) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


# ---------- signing key ----------

_key_cache: bytes | None = None


def _server_key() -> bytes:
    global _key_cache
    env = os.getenv("TUMAR_AUDIT_KEY")
    if env:
        return env.encode()
    if _key_cache is not None:
        return _key_cache
    if KEY_FILE.exists():
        _key_cache = bytes.fromhex(KEY_FILE.read_text().strip())
        return _key_cache
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key.hex())
    _key_cache = key
    return key


def _canonical(snap: dict) -> bytes:
    body = {k: v for k, v in snap.items() if k not in _SIGNED_OUT}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _sign(snap: dict) -> dict:
    digest = hashlib.sha256(_canonical(snap)).hexdigest()
    snap["digest"] = digest
    snap["signature"] = hmac.new(_server_key(), digest.encode(), hashlib.sha256).hexdigest()
    return snap


def verify_snapshot(snap: dict) -> bool:
    """True if the snapshot is exactly what this server produced and signed."""
    digest = hashlib.sha256(_canonical(snap)).hexdigest()
    if not hmac.compare_digest(digest, str(snap.get("digest", ""))):
        return False
    expected = hmac.new(_server_key(), digest.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, str(snap.get("signature", "")))


# ---------- figures ----------

def _iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _month(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m")


def _months_between(period_from: int, period_to: int) -> list[str]:
    """Calendar months (UTC) that overlap [period_from, period_to)."""
    start = datetime.fromtimestamp(period_from, tz=timezone.utc)
    end = datetime.fromtimestamp(period_to - 1, tz=timezone.utc)
    y, m = start.year, start.month
    out = []
    while (y, m) <= (end.year, end.month):
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _zec(zat: int) -> str:
    sign = "-" if zat < 0 else ""
    return sign + format((Decimal(abs(zat)) / ZAT_PER_ZEC).quantize(Decimal("0.00000001")), "f")


def _kzt(zat: int, rate) -> int:
    return int((Decimal(zat) * Decimal(str(rate)) / ZAT_PER_ZEC).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def snapshot(conn, period_from: int, period_to: int, now: int | None = None) -> dict:
    """Aggregated, signed figures for [period_from, period_to). No per-customer data."""
    if period_to <= period_from:
        raise ValueError("period_to must be after period_from")
    now = now or int(time.time())
    months = {m: {"month": m, "paid_invoices": 0, "income_zat": 0, "income_kzt": 0,
                  "refunds_zat": 0, "refunds_kzt": 0} for m in _months_between(period_from, period_to)}
    plans: dict[str, dict] = {}

    paid = conn.execute(
        """SELECT i.paid_at, i.received_zat, i.rate_kzt, p.name AS plan
           FROM invoices i JOIN subscriptions s ON s.id = i.subscription_id
           JOIN plans p ON p.id = s.plan_id
           WHERE i.status = 'paid' AND i.paid_at >= ? AND i.paid_at < ?""",
        (period_from, period_to)).fetchall()
    for r in paid:
        kzt = _kzt(r["received_zat"], r["rate_kzt"])
        row = months[_month(r["paid_at"])]
        row["paid_invoices"] += 1
        row["income_zat"] += r["received_zat"]
        row["income_kzt"] += kzt
        pl = plans.setdefault(r["plan"], {"plan": r["plan"], "paid_invoices": 0, "income_zat": 0, "income_kzt": 0})
        pl["paid_invoices"] += 1
        pl["income_zat"] += r["received_zat"]
        pl["income_kzt"] += kzt

    refunds = conn.execute(
        """SELECT r.sent_at, r.amount_zat, i.rate_kzt FROM refunds r
           JOIN invoices i ON i.id = r.invoice_id
           WHERE r.status = 'sent' AND r.sent_at >= ? AND r.sent_at < ?""",
        (period_from, period_to)).fetchall()
    for r in refunds:
        row = months[_month(r["sent_at"])]
        row["refunds_zat"] += r["amount_zat"]
        row["refunds_kzt"] += _kzt(r["amount_zat"], r["rate_kzt"])

    def money_row(row: dict) -> dict:
        return {"month": row["month"], "paid_invoices": row["paid_invoices"],
                "income_zec": _zec(row["income_zat"]), "income_kzt": row["income_kzt"],
                "refunds_zec": _zec(row["refunds_zat"]), "refunds_kzt": row["refunds_kzt"],
                "net_zec": _zec(row["income_zat"] - row["refunds_zat"]),
                "net_kzt": row["income_kzt"] - row["refunds_kzt"]}

    total = {"month": None, "paid_invoices": 0, "income_zat": 0, "income_kzt": 0,
             "refunds_zat": 0, "refunds_kzt": 0}
    for row in months.values():
        for k in ("paid_invoices", "income_zat", "income_kzt", "refunds_zat", "refunds_kzt"):
            total[k] += row[k]
    totals = money_row(total)
    totals.pop("month")

    snap = {
        "period": {"from": _iso(period_from), "to": _iso(period_to)},
        "currency": {"settlement": "ZEC", "reference": "KZT"},
        "months": [money_row(months[m]) for m in sorted(months)],
        "by_plan": [{"plan": p["plan"], "paid_invoices": p["paid_invoices"],
                     "income_zec": _zec(p["income_zat"]), "income_kzt": p["income_kzt"]}
                    for p in sorted(plans.values(), key=lambda x: x["plan"])],
        "totals": totals,
        "generated_at": _iso(now),
        "issuer": settings.merchant_name,
        "note": NOTE,
    }
    return _sign(snap)


# ---------- links ----------

def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def create_link(conn, period_from: int, period_to: int, ttl_hours: int = 72, label: str = "",
                now: int | None = None) -> tuple[str, str]:
    """Create a share link. Returns (link_id, secret); the URL is /audit/{link_id}?k={secret}.

    The secret is shown to the merchant once and only its hash is stored.
    """
    now = now or int(time.time())
    if period_to <= period_from:
        raise ValueError("period end must be after period start")
    if period_to - period_from > MAX_PERIOD_DAYS * 24 * HOUR:
        raise ValueError("period is too long")
    if not 1 <= ttl_hours <= MAX_TTL_HOURS:
        raise ValueError(f"ttl must be between 1 and {MAX_TTL_HOURS} hours")
    link_id = secrets.token_urlsafe(16)
    secret = secrets.token_urlsafe(24)
    with tx(conn):
        conn.execute(
            """INSERT INTO audit_links (id, secret_hash, label, period_from, period_to, created_at, expires_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (link_id, _hash(secret), (label or "")[:120], period_from, period_to, now, now + ttl_hours * HOUR))
    return link_id, secret


def link_path(link_id: str, secret: str) -> str:
    return f"/audit/{link_id}?k={secret}"


def _row(conn, link_id: str):
    return conn.execute("SELECT * FROM audit_links WHERE id = ?", (link_id,)).fetchone()


def open_link(conn, link_id: str, secret: str, now: int | None = None) -> dict:
    """Check the link and return its signed snapshot. Counts a view on success."""
    now = now or int(time.time())
    link = _row(conn, link_id)
    # compare against a dummy hash for unknown ids so both paths do the same work
    stored = link["secret_hash"] if link else "0" * 64
    ok = hmac.compare_digest(_hash(secret or ""), stored)
    if not link:
        raise AuditError("not found")
    if not ok:
        raise AuditError("bad key")
    if link["revoked"]:
        raise AuditError("revoked")
    if link["expires_at"] <= now:
        raise AuditError("expired")
    with tx(conn):
        conn.execute("UPDATE audit_links SET views = views + 1 WHERE id = ?", (link_id,))
    snap = snapshot(conn, link["period_from"], link["period_to"], now=now)
    return snap


def link_meta(conn, link_id: str) -> dict | None:
    link = _row(conn, link_id)
    if not link:
        return None
    return {"label": link["label"], "expires_at": _iso(link["expires_at"]), "views": link["views"]}


def revoke_link(conn, link_id: str) -> bool:
    with tx(conn):
        cur = conn.execute("UPDATE audit_links SET revoked = 1 WHERE id = ?", (link_id,))
    return cur.rowcount > 0


def list_links(conn, now: int | None = None) -> list[dict]:
    """All links without secrets, newest first."""
    now = now or int(time.time())
    out = []
    for r in conn.execute("SELECT * FROM audit_links ORDER BY created_at DESC, rowid DESC"):
        state = "revoked" if r["revoked"] else ("expired" if r["expires_at"] <= now else "active")
        out.append({"id": r["id"], "label": r["label"], "period_from": r["period_from"],
                    "period_to": r["period_to"], "created_at": r["created_at"],
                    "expires_at": r["expires_at"], "views": r["views"], "state": state})
    return out


# ---------- HTTP ----------

router = APIRouter()
_HEADERS = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "no-referrer"}
_STATUS = {"not found": 404, "bad key": 403, "revoked": 410, "expired": 410}
_MESSAGES = {"not found": "This report link does not exist.",
             "bad key": "This report link is incomplete or wrong.",
             "revoked": "The merchant has revoked this report link.",
             "expired": "This report link has expired. Ask the merchant for a new one."}

_CSS = """
body{font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#1d1d1f;max-width:900px;
margin:32px auto;padding:0 20px;line-height:1.45}
h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:28px 0 8px}
.meta{color:#555;font-size:14px}.badge{display:inline-block;background:#f4b728;color:#1d1d1f;border-radius:4px;
padding:1px 8px;font-size:12px;font-weight:600;margin-left:6px;vertical-align:middle}
.cards{display:flex;gap:12px;flex-wrap:wrap;margin-top:16px}.card{border:1px solid #ddd;border-radius:8px;
padding:10px 14px;min-width:150px}.card b{display:block;font-size:18px}.card span{font-size:12px;color:#666}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{border-bottom:1px solid #e5e5e5;padding:6px 8px;
text-align:right}th:first-child,td:first-child{text-align:left}th{background:#fafafa}
tfoot td{font-weight:600}code{font-size:12px;word-break:break-all}.note{color:#666;font-size:13px}
@media print{.badge{border:1px solid #999}body{margin:0}}
"""


def _render_html(snap: dict, meta: dict) -> str:
    e = lambda v: html.escape(str(v))  # noqa: E731
    t = snap["totals"]
    month_rows = "".join(
        f"<tr><td>{e(m['month'])}</td><td>{e(m['paid_invoices'])}</td><td>{e(m['income_zec'])}</td>"
        f"<td>{e(m['income_kzt'])}</td><td>{e(m['refunds_zec'])}</td><td>{e(m['refunds_kzt'])}</td>"
        f"<td>{e(m['net_zec'])}</td><td>{e(m['net_kzt'])}</td></tr>" for m in snap["months"])
    plan_rows = "".join(
        f"<tr><td>{e(p['plan'])}</td><td>{e(p['paid_invoices'])}</td><td>{e(p['income_zec'])}</td>"
        f"<td>{e(p['income_kzt'])}</td></tr>" for p in snap["by_plan"]) or \
        '<tr><td colspan="4">No paid invoices in this period.</td></tr>'
    label = f" &middot; {e(meta['label'])}" if meta.get("label") else ""
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="robots" content="noindex,nofollow">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Report by {e(snap['issuer'])}</title><style>{_CSS}</style></head><body>
<h1>Read-only report shared by {e(snap['issuer'])}<span class="badge">read-only</span></h1>
<div class="meta">Period {e(snap['period']['from'])} to {e(snap['period']['to'])} (end exclusive){label}<br>
Link expires {e(meta['expires_at'])} &middot; generated {e(snap['generated_at'])}</div>
<div class="cards">
<div class="card"><span>Income</span><b>{e(t['income_zec'])} ZEC</b><span>{e(t['income_kzt'])} KZT</span></div>
<div class="card"><span>Refunds</span><b>{e(t['refunds_zec'])} ZEC</b><span>{e(t['refunds_kzt'])} KZT</span></div>
<div class="card"><span>Net</span><b>{e(t['net_zec'])} ZEC</b><span>{e(t['net_kzt'])} KZT</span></div>
<div class="card"><span>Paid invoices</span><b>{e(t['paid_invoices'])}</b></div>
</div>
<h2>By month</h2>
<table><thead><tr><th>Month</th><th>Paid invoices</th><th>Income ZEC</th><th>Income KZT</th>
<th>Refunds ZEC</th><th>Refunds KZT</th><th>Net ZEC</th><th>Net KZT</th></tr></thead>
<tbody>{month_rows}</tbody>
<tfoot><tr><td>Total</td><td>{e(t['paid_invoices'])}</td><td>{e(t['income_zec'])}</td><td>{e(t['income_kzt'])}</td>
<td>{e(t['refunds_zec'])}</td><td>{e(t['refunds_kzt'])}</td><td>{e(t['net_zec'])}</td><td>{e(t['net_kzt'])}</td>
</tr></tfoot></table>
<h2>By plan</h2>
<table><thead><tr><th>Plan</th><th>Paid invoices</th><th>Income ZEC</th><th>Income KZT</th></tr></thead>
<tbody>{plan_rows}</tbody></table>
<h2>Integrity</h2>
<p class="note">SHA-256 of the report data: <code>{e(snap['digest'])}</code><br>
Server signature (HMAC-SHA256): <code>{e(snap['signature'])}</code><br>
The merchant can prove these figures were not edited by checking this digest against Tumar.</p>
<p class="note">{e(snap['note'])} This page contains aggregated totals only: no customer data,
addresses, memos or transaction ids.</p>
</body></html>"""


@router.get("/audit/{link_id}", include_in_schema=False)
def audit_page(link_id: str, k: str = "", format: str = "html", conn=Depends(get_conn)):
    try:
        snap = open_link(conn, link_id, k)
    except AuditError as err:
        reason = str(err)
        return PlainTextResponse(_MESSAGES.get(reason, "Not available."), status_code=_STATUS.get(reason, 404),
                                 headers=_HEADERS)
    if format == "json":
        return JSONResponse(snap, headers=_HEADERS)
    return HTMLResponse(_render_html(snap, link_meta(conn, link_id)), headers=_HEADERS)
