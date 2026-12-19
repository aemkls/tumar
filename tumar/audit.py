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
from datetime import datetime, timedelta, timezone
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
# Error page copy: (headline, what happened, what to do).
_ERROR_PAGES = {
    "not found": ("We could not find this statement.",
                  "The link points to a statement that does not exist on this server.",
                  "Check that you opened the full link, or ask the merchant for a new link."),
    "bad key": ("This link is incomplete.",
                "The access key at the end of the link is missing or does not match.",
                "Open the link exactly as the merchant sent it, or ask the merchant for a new link."),
    "revoked": ("The merchant closed this link.",
                "This statement is no longer shared. The figures were not changed, only access was removed.",
                "Ask the merchant for a new link if you still need the statement."),
    "expired": ("This link has expired.",
                "Statement links stop working after the date the merchant chose when sharing.",
                "Ask the merchant for a new link."),
}

_MARK = ('<svg class="mark" viewBox="0 0 32 32" fill="none" aria-hidden="true" focusable="false">'
         '<path d="M16 3 L29 27 H3 Z" stroke="currentColor" stroke-width="2.2" stroke-linejoin="round"/>'
         '<path d="M16 11 L23 24 H9 Z" fill="currentColor"/>'
         '<path d="M16 3 V0.5" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/></svg>')

# Inter is optional: the font link is a progressive enhancement, the stack falls back to system UI faces.
_FONTS = ('<link rel="preconnect" href="https://fonts.googleapis.com">'
          '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
          '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:wght@300..600'
          '&amp;family=JetBrains+Mono:wght@400&amp;display=swap">')

# Tumar tokens (static/tokens.css, from docs/design/mercury.md) inlined so the page has no
# dependency on the app's static files. Light world, one indigo accent, no shadows.
_CSS = """
:root{--primary:#5266eb;--canvas:#fbfcfd;--surface:#fff;--tint:#fbfbff;--lavender:#edecfb;--night:#171721;
--ink:#28253b;--ink-2:#554e7b;--muted:#8a85a6;--on-dark:#ededf3;--fog:#c3c3cc;
--rule:rgba(112,115,147,.16);--rule-strong:rgba(40,37,59,.55);--wash:rgba(82,102,235,.07);
--font:"Inter",system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
--mono:"JetBrains Mono",ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--canvas);color:var(--ink);font-family:var(--font);font-weight:360;
font-size:15px;line-height:1.5;font-feature-settings:"cv11","ss01";-webkit-font-smoothing:antialiased}
.num,.tabular-nums,table,.stat-figure,time{font-variant-numeric:tabular-nums lining-nums}
.wrap{max-width:960px;margin:0 auto;padding:0 32px}
.bar{background:var(--night);color:var(--on-dark)}
.bar .wrap{display:flex;align-items:center;justify-content:space-between;height:56px}
.brand{display:flex;align-items:center;gap:10px;font-weight:480;font-size:16px;letter-spacing:.01em}
.mark{width:20px;height:20px;color:var(--on-dark)}
.ro{font-size:13px;font-weight:420;color:var(--on-dark);background:rgba(175,178,206,.2);border-radius:40px;
padding:6px 14px;letter-spacing:.01em}
main.wrap{padding-top:56px;padding-bottom:24px}
.head{display:flex;justify-content:space-between;align-items:flex-start;gap:24px}
h1{font-size:34px;line-height:1.15;font-weight:480;letter-spacing:.005em;margin:0;max-width:30ch;text-wrap:balance}
h1 .lead{color:var(--ink)}h1 .cont{color:var(--muted)}
.print{flex:none;font:inherit;font-size:14px;font-weight:420;color:var(--ink);background:rgba(82,102,235,.1);
border:0;border-radius:40px;height:36px;padding:0 16px;cursor:pointer;margin-top:4px}
.print:hover{background:rgba(82,102,235,.16)}
.print:focus-visible{outline:2px solid var(--primary);outline-offset:2px}
.meta{display:flex;flex-wrap:wrap;gap:16px 32px;margin:28px 0 0;padding:0}
.meta div{min-width:0}
.meta time{white-space:nowrap}
.meta dt{font-size:13px;color:var(--ink-2);font-weight:420;margin:0 0 2px}
.meta dd{margin:0;font-size:14px;font-weight:420}
.stats{display:grid;grid-template-columns:1.5fr 1fr 1fr .8fr;gap:12px;margin:40px 0 0}
.stat{border-radius:16px;background:var(--tint);padding:20px 22px 22px;box-shadow:inset 0 0 0 1px var(--rule)}
.stat.net{background:var(--lavender);box-shadow:none}
.stat-label{font-size:13px;font-weight:420;color:var(--ink-2);margin:0 0 14px}
.stat-figure{font-size:22px;font-weight:420;line-height:1.1;letter-spacing:-.005em;white-space:nowrap}
.stat.net .stat-figure{font-size:32px;font-weight:480}
.unit{font-size:.58em;color:var(--ink-2);font-weight:420;margin-left:4px;letter-spacing:.02em}
.stat-sub{margin-top:8px;font-size:14px;color:var(--ink-2);white-space:nowrap}
.tz{color:var(--muted);opacity:.7}
.zero{color:var(--muted)}
section{margin-top:56px}
h2{font-size:20px;line-height:1.3;font-weight:480;margin:0 0 4px;letter-spacing:.005em}
h2 .cont{color:var(--muted);font-weight:420}
.scroll{overflow-x:auto;-webkit-overflow-scrolling:touch;margin-top:16px}
table{width:100%;border-collapse:collapse;font-size:14px;table-layout:fixed}
th{font-size:13px;font-weight:420;color:var(--ink-2);text-align:right;padding:0 0 10px 16px;
border-bottom:1px solid var(--rule-strong);white-space:nowrap;vertical-align:bottom}
th small{display:block;font-size:12px;color:var(--muted);font-weight:360}
td{text-align:right;padding:12px 0 12px 16px;border-bottom:1px solid var(--rule);vertical-align:top;white-space:nowrap}
th:first-child,td:first-child{text-align:left;padding-left:0}
td .k{display:block;font-size:13px;color:var(--ink-2);margin-top:2px}
td.n{color:var(--ink-2)}
tbody tr:hover td{background:var(--wash)}
tfoot td{border-bottom:0;border-top:1px solid var(--rule-strong);font-weight:480;padding-top:14px}
tfoot td .k{font-weight:420}
.empty td{color:var(--ink-2);text-align:left}
.c-name{width:22%}.c-n{width:12%}.c-wide{width:44%}
.verify{margin-top:20px;background:var(--tint);border-radius:16px;padding:24px;box-shadow:inset 0 0 0 1px var(--rule)}
.verify p{margin:0;max-width:68ch;color:var(--ink-2)}
.verify p.absent{max-width:none}
.sig{display:grid;grid-template-columns:150px 1fr;gap:10px 16px;margin:20px 0}
.sig dt{font-size:13px;color:var(--ink-2);font-weight:420;padding-top:2px}
.sig dd{margin:0;font-family:var(--mono);font-size:13px;line-height:1.55;word-break:break-all;color:var(--ink)}
.absent{padding-top:16px;border-top:1px solid var(--rule)}
.absent strong{font-weight:480;color:var(--ink)}
footer{margin:56px 0 0;padding:20px 0 48px;border-top:1px solid var(--rule);font-size:13px;color:var(--ink-2)}
footer p{margin:0 0 4px;max-width:72ch}
/* error page */
.err{max-width:560px;padding:96px 0 120px}
.err h1{font-size:32px;max-width:none}
.err p{font-size:16px;margin:16px 0 0;color:var(--ink-2);max-width:52ch}
.err .todo{margin-top:28px;padding:16px 20px;background:var(--lavender);border-radius:12px;color:var(--ink)}
.err .code{margin-top:28px;font-size:13px;color:var(--muted)}
@media (max-width:760px){
.wrap{padding:0 20px}
main.wrap{padding-top:36px}
h1{font-size:26px}
.print{display:none}
.meta{display:block;margin-top:24px;border-top:1px solid var(--rule)}
.meta div{display:flex;justify-content:space-between;gap:16px;padding:9px 0;border-bottom:1px solid var(--rule)}
.meta dt{margin:0}
.meta dd{text-align:right}
.stats{grid-template-columns:1fr 1fr}
.stat.net{grid-column:1/-1}
.stat{padding:16px 18px 18px}
.stat-figure{font-size:17px}
.stat.net .stat-figure{font-size:28px}
.stat-label{margin-bottom:10px}
section{margin-top:44px}
.stat.count{grid-column:1/-1;display:flex;align-items:baseline;gap:12px}
.stat.count .stat-label{margin:0;flex:1}
.stat.count .stat-sub{margin:0}
.stat.count .stat-figure{font-size:20px}
}
@media (max-width:560px){
.ledger,.ledger tbody,.ledger tfoot,.ledger tr,.ledger td{display:block}
.ledger colgroup,.ledger thead{display:none}
.ledger tr{padding:14px 0;border-bottom:1px solid var(--rule)}
.ledger tfoot tr{border-bottom:0;border-top:1px solid var(--rule-strong)}
.ledger td,.ledger tfoot td{border:0;padding:3px 0;display:grid;grid-template-columns:1fr auto;column-gap:12px;
text-align:right}
.ledger td::before{content:attr(data-label);text-align:left;color:var(--ink-2);font-weight:360;grid-row:span 2}
.ledger td:first-child{display:block;text-align:left;font-weight:480;padding-bottom:6px}
.ledger td:first-child::before{content:none}
.ledger tbody tr:hover td{background:none}
.ledger .empty td{font-weight:360}
.scroll{overflow:visible}
.sig{grid-template-columns:1fr;gap:4px}
.sig dd{margin-bottom:10px}
.verify{padding:20px}
.err{padding:56px 0 80px}
.err h1{font-size:26px}
}
@media (prefers-reduced-motion:reduce){*{transition:none!important}}
@media print{
@page{margin:16mm 14mm}
body{background:#fff;font-size:11pt}
.wrap{max-width:none;padding:0}
.bar{background:#fff;color:var(--ink);border-bottom:1px solid var(--rule-strong)}
.bar .wrap{height:auto;padding:0 0 8px}
.mark{color:var(--ink)}
.ro{background:none;color:var(--ink-2);padding:0}
.print{display:none}
main{padding-top:20px}
h1{font-size:22pt;max-width:none}
.stats{gap:8px}
.stat,.stat.net,.verify{background:#fff;box-shadow:inset 0 0 0 1px var(--rule-strong)}
tbody tr:hover td{background:none}
section,table,.stats,.verify{break-inside:avoid;page-break-inside:avoid}
tr{break-inside:avoid}
.scroll{overflow:visible}
footer{padding-bottom:0}
}
"""


def _e(v) -> str:
    return html.escape(str(v))


def _dt(iso: str) -> datetime:
    return datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _day(d: datetime) -> str:
    return f"{d.day} {d:%b %Y}"


def _when(iso: str) -> str:
    d = _dt(iso)
    return f'<time datetime="{_e(iso)}">{_e(_day(d))}, {d:%H:%M} UTC</time>'


def _period_phrase(period: dict) -> str:
    """Human period for the headline. The stored end is exclusive, people read it inclusive."""
    start, end = _dt(period["from"]), _dt(period["to"])
    last = end - timedelta(seconds=1)
    whole_months = start.day == 1 and start.time() == datetime.min.time() \
        and end.day == 1 and end.time() == datetime.min.time()
    if whole_months:
        if (start.year, start.month) == (last.year, last.month):
            return f"{start:%B %Y}"
        if start.year == last.year:
            return f"{start:%B} to {last:%B %Y}"
        return f"{start:%B %Y} to {last:%B %Y}"
    if start.date() == last.date():
        return _day(start)
    if start.year == last.year:
        return f"{start.day} {start:%b} to {_day(last)}"
    return f"{_day(start)} to {_day(last)}"


def _period_short(period: dict) -> str:
    start, last = _dt(period["from"]), _dt(period["to"]) - timedelta(seconds=1)
    return (f'<time datetime="{_e(period["from"])}">{_e(_day(start))}</time> to '
            f'<time datetime="{_e(period["to"])}">{_e(_day(last))}</time>')


def _sign_prefix(s: str) -> tuple[str, str]:
    return ("\u2212", s[1:]) if s.startswith("-") else ("", s)


def _fmt_zec(v) -> str:
    """ZEC with all 8 decimals kept, trailing zeros dimmed so the significant part reads first."""
    sign, s = _sign_prefix(str(v))
    if not s.replace(".", "", 1).isdigit():
        return _e(v)
    if "." in s:
        whole, frac = s.split(".", 1)
        sig = frac.rstrip("0")
        keep = max(len(sig), 2)
        if len(frac) - keep < 4:  # dimming one or two digits reads as a rendering glitch
            keep = len(frac)
        head, tail = f"{whole}.{frac[:keep]}", frac[keep:]
    else:
        head, tail = s, ""
    cls = ' class="zero"' if s.strip("0.") == "" else ""
    out = f"<span{cls}>{_e(sign + head)}"
    if tail:
        out += f'<span class="tz">{_e(tail)}</span>'
    return out + "</span>"


def _fmt_kzt(v) -> str:
    """Whole tenge grouped with a narrow no-break space, the Kazakh convention."""
    try:
        n = int(v)
    except (TypeError, ValueError):
        return _e(v)
    txt = f"{abs(n):,}".replace(",", "\u202f")
    txt = ("\u2212" if n < 0 else "") + txt
    cls = ' class="zero"' if n == 0 else ""
    return f"<span{cls}>{_e(txt)}</span>"


def _month_label(m: str) -> str:
    try:
        d = datetime.strptime(m, "%Y-%m")
    except ValueError:
        return _e(m)
    return f'<time datetime="{_e(m)}">{_e(d.strftime("%b %Y"))}</time>'


def _money_cell(zec, kzt, label: str = "") -> str:
    return f'<td data-label="{label}">{_fmt_zec(zec)}<span class="k">{_fmt_kzt(kzt)}</span></td>'


def _page(title: str, body: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="robots" content="noindex,nofollow">
<meta name="referrer" content="no-referrer">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>{_FONTS}<style>{_CSS}</style></head><body>
<header class="bar"><div class="wrap"><div class="brand">{_MARK}<span>Tumar</span></div>
<span class="ro">Read-only statement</span></div></header>
{body}
</body></html>"""


def _render_html(snap: dict, meta: dict) -> str:
    e = _e
    t = snap["totals"]
    issuer = e(snap["issuer"])

    month_rows = "".join(
        f'<tr><td>{_month_label(m["month"])}</td><td class="n" data-label="Paid invoices">{e(m["paid_invoices"])}</td>'
        f'{_money_cell(m["income_zec"], m["income_kzt"], "Income")}'
        f'{_money_cell(m["refunds_zec"], m["refunds_kzt"], "Refunds")}'
        f'{_money_cell(m["net_zec"], m["net_kzt"], "Net")}</tr>' for m in snap["months"])

    def share(zec) -> str:
        try:
            whole = Decimal(str(t["income_zec"]))
            pct = (Decimal(str(zec)) * 100 / whole) if whole else Decimal(0)
        except ArithmeticError:
            return ""
        return f"{pct.quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)}%"

    plan_rows = "".join(
        f'<tr><td>{e(p["plan"])}</td><td class="n" data-label="Paid invoices">{e(p["paid_invoices"])}</td>'
        f'{_money_cell(p["income_zec"], p["income_kzt"], "Income")}'
        f'<td class="n" data-label="Share of income">{e(share(p["income_zec"]))}</td></tr>'
        for p in snap["by_plan"]) or \
        '<tr class="empty"><td colspan="4">No paid invoices in this period.</td></tr>'

    label = meta.get("label") or ""
    meta_items = [("Period", _period_short(snap["period"])),
                  ("Generated", _when(snap["generated_at"])),
                  ("Link expires", _when(meta["expires_at"])),
                  ("Views", f'<span class="num">{e(meta.get("views", 0))}</span>')]
    if label:
        meta_items.insert(0, ("Shared with", e(label)))
    meta_html = "".join(f"<div><dt>{k}</dt><dd>{v}</dd></div>" for k, v in meta_items)

    def stat(cls, name, zec, kzt):
        return (f'<div class="stat{cls}"><p class="stat-label">{name}</p>'
                f'<div class="stat-figure">{_fmt_zec(zec)}<span class="unit">ZEC</span></div>'
                f'<div class="stat-sub tabular-nums">{_fmt_kzt(kzt)} KZT</div></div>')

    months_n = len(snap["months"])
    body = f"""<main class="wrap">
<div class="head">
<h1><span class="lead">{issuer}</span> <span class="cont">statement for {e(_period_phrase(snap["period"]))}</span></h1>
<button class="print" type="button" onclick="window.print()">Print or save PDF</button>
</div>
<dl class="meta">{meta_html}</dl>

<div class="stats" role="group" aria-label="Totals for the period">
{stat(" net", "Net received", t["net_zec"], t["net_kzt"])}
{stat("", "Income", t["income_zec"], t["income_kzt"])}
{stat("", "Refunds sent", t["refunds_zec"], t["refunds_kzt"])}
<div class="stat count"><p class="stat-label">Paid invoices</p>
<div class="stat-figure">{e(t["paid_invoices"])}</div>
<div class="stat-sub">across {months_n} month{"s" if months_n != 1 else ""}</div></div>
</div>

<section aria-labelledby="by-month">
<h2 id="by-month">By month <span class="cont">ZEC settled, KZT reference below</span></h2>
<div class="scroll"><table class="tabular-nums ledger">
<colgroup><col class="c-name"><col class="c-n"><col><col><col></colgroup>
<thead><tr><th scope="col">Month</th><th scope="col">Invoices</th><th scope="col">Income</th>
<th scope="col">Refunds</th><th scope="col">Net</th></tr></thead>
<tbody>{month_rows}</tbody>
<tfoot><tr><td>Total</td><td data-label="Paid invoices">{e(t["paid_invoices"])}</td>
{_money_cell(t["income_zec"], t["income_kzt"], "Income")}{_money_cell(t["refunds_zec"], t["refunds_kzt"], "Refunds")}
{_money_cell(t["net_zec"], t["net_kzt"], "Net")}</tr></tfoot>
</table></div>
</section>

<section aria-labelledby="by-plan">
<h2 id="by-plan">By plan <span class="cont">income before refunds</span></h2>
<div class="scroll"><table class="tabular-nums ledger">
<colgroup><col class="c-name"><col class="c-n"><col><col class="c-wide"></colgroup>
<thead><tr><th scope="col">Plan</th><th scope="col">Invoices</th><th scope="col">Income</th>
<th scope="col">Share of income</th></tr></thead>
<tbody>{plan_rows}</tbody>
</table></div>
</section>

<section aria-labelledby="verification">
<h2 id="verification">Verification <span class="cont">these figures are signed by Tumar</span></h2>
<div class="verify">
<p>The digest is a SHA-256 hash of the exact figures on this page. The signature is made with a key
only the merchant's Tumar server holds, so the merchant can prove later that nothing was edited after it was shared.</p>
<dl class="sig">
<dt>Digest, SHA-256</dt><dd>{e(snap["digest"])}</dd>
<dt>Signature, HMAC</dt><dd>{e(snap["signature"])}</dd>
</dl>
<p class="absent"><strong>Left out on purpose.</strong> Customer identities, wallet addresses, transaction ids
and payment memos never reach this page. It holds aggregated totals only.</p>
</div>
</section>

<footer>
<p>{e(snap["note"])}</p>
<p>Shared by {issuer} through Tumar, private subscriptions paid in shielded ZEC.</p>
</footer>
</main>"""
    return _page(f"Read-only report shared by {issuer}", body)


def _render_error(reason: str) -> str:
    head, what, todo = _ERROR_PAGES.get(reason, ("This statement is not available.",
                                                 "The link could not be opened.",
                                                 "Ask the merchant for a new link."))
    code = _STATUS.get(reason, 404)
    body = f"""<main class="wrap"><div class="err">
<h1>{_e(head)}</h1>
<p>{_e(what)}</p>
<p class="todo">{_e(todo)}</p>
<p class="code">Error {code}. No figures are shown without a valid link.</p>
</div></main>"""
    return _page(_e(head), body)


@router.get("/audit/{link_id}", include_in_schema=False)
def audit_page(link_id: str, k: str = "", format: str = "html", conn=Depends(get_conn)):
    try:
        snap = open_link(conn, link_id, k)
    except AuditError as err:
        reason = str(err)
        status = _STATUS.get(reason, 404)
        if format == "json":
            return PlainTextResponse(_MESSAGES.get(reason, "Not available."), status_code=status, headers=_HEADERS)
        return HTMLResponse(_render_error(reason), status_code=status, headers=_HEADERS)
    if format == "json":
        return JSONResponse(snap, headers=_HEADERS)
    return HTMLResponse(_render_html(snap, link_meta(conn, link_id)), headers=_HEADERS)
