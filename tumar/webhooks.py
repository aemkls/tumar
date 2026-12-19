"""Signed webhooks: tell a SaaS backend about billing events.

How it works:
  1. billing.py emits an event inside its DB transaction.
  2. enqueue() (registered on "*") writes one pending delivery per subscribed
     endpoint into the same transaction. No network I/O happens here, so a slow
     or dead receiver can never block or roll back a payment.
  3. deliver_pending() runs later (after reconcile, from a button or a cron) and
     POSTs each delivery with an HMAC-SHA256 signature. Failures are retried
     with exponential backoff and marked failed after MAX_ATTEMPTS.

Signature scheme (same idea as Stripe):
  X-Tumar-Timestamp: <unix seconds>
  X-Tumar-Signature: v1=<hex hmac_sha256(secret, f"{timestamp}." + raw_body)>
The receiver recomputes the HMAC over the raw body and rejects old timestamps,
see verify_signature().
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import sqlite3
import time
import uuid
from collections import deque
from typing import Callable
from urllib.parse import urlparse

from . import events

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 6
BASE_BACKOFF = 30          # seconds
MAX_BACKOFF = 3600         # 1 hour cap
DEFAULT_TOLERANCE = 300    # seconds a signature stays valid
SENSITIVE_KEYS = {"token", "refund_address", "address", "token_hash"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS webhook_endpoints (
    id INTEGER PRIMARY KEY,
    url TEXT NOT NULL,
    secret TEXT NOT NULL,
    events TEXT NOT NULL DEFAULT '*',   -- '*' or comma list, e.g. 'invoice.paid,refund.sent'
    active INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS webhook_deliveries (
    id INTEGER PRIMARY KEY,
    endpoint_id INTEGER NOT NULL REFERENCES webhook_endpoints(id),
    event TEXT NOT NULL,
    payload TEXT NOT NULL,              -- exact JSON body that gets signed and sent
    status TEXT NOT NULL DEFAULT 'pending',  -- pending | delivered | failed
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at INTEGER NOT NULL,
    last_error TEXT,
    created_at INTEGER NOT NULL,
    delivered_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_webhook_deliveries_due
    ON webhook_deliveries(status, next_attempt_at);
"""


class WebhookError(ValueError):
    pass


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


# ---------- endpoints ----------

def _normalize_events(events_spec: str | None) -> str:
    if not events_spec or events_spec.strip() in ("", "*"):
        return "*"
    names = [e.strip() for e in events_spec.split(",") if e.strip()]
    if "*" in names:
        return "*"
    return ",".join(dict.fromkeys(names))


def add_endpoint(conn, url: str, events: str = "*", now: int | None = None) -> tuple[int, str]:
    """Register a receiver URL. Returns (endpoint_id, secret). Show the secret once."""
    url = (url or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise WebhookError("webhook URL must start with http:// or https://")
    secret = secrets.token_urlsafe(32)
    cur = conn.execute(
        "INSERT INTO webhook_endpoints (url, secret, events, active, created_at) VALUES (?, ?, ?, 1, ?)",
        (url, secret, _normalize_events(events), now or int(time.time())))
    conn.commit()
    return cur.lastrowid, secret


def list_endpoints(conn, include_inactive: bool = True) -> list[dict]:
    q = "SELECT id, url, events, active, created_at FROM webhook_endpoints"
    if not include_inactive:
        q += " WHERE active = 1"
    return [dict(r) for r in conn.execute(q + " ORDER BY id").fetchall()]


def disable_endpoint(conn, endpoint_id: int) -> None:
    conn.execute("UPDATE webhook_endpoints SET active = 0 WHERE id = ?", (endpoint_id,))
    # nothing left to send for a disabled endpoint
    conn.execute("UPDATE webhook_deliveries SET status='failed', last_error='endpoint disabled' "
                 "WHERE endpoint_id = ? AND status = 'pending'", (endpoint_id,))
    conn.commit()


def list_deliveries(conn, limit: int = 50) -> list[dict]:
    rows = conn.execute(
        """SELECT d.id, d.endpoint_id, e.url, d.event, d.status, d.attempts, d.next_attempt_at,
                  d.last_error, d.created_at, d.delivered_at
           FROM webhook_deliveries d JOIN webhook_endpoints e ON e.id = d.endpoint_id
           ORDER BY d.id DESC LIMIT ?""", (limit,)).fetchall()
    return [dict(r) for r in rows]


# ---------- enqueue (runs inside billing transactions) ----------

def _strip_sensitive(value):
    if isinstance(value, dict):
        return {k: _strip_sensitive(v) for k, v in value.items() if k not in SENSITIVE_KEYS}
    if isinstance(value, (list, tuple)):
        return [_strip_sensitive(v) for v in value]
    return value


def _subscribed(spec: str, name: str) -> bool:
    spec = spec or "*"
    if spec.strip() == "*":
        return True
    return name in {e.strip() for e in spec.split(",")}


def build_envelope(name: str, payload: dict, now: int | None = None) -> dict:
    return {"id": "evt_" + uuid.uuid4().hex, "type": name, "created": now or int(time.time()),
            "data": _strip_sensitive(dict(payload or {}))}


def enqueue(conn, name: str, payload: dict) -> int:
    """Queue one delivery per active subscribed endpoint. No network, no commit."""
    try:
        endpoints = conn.execute("SELECT id, events FROM webhook_endpoints WHERE active = 1").fetchall()
    except sqlite3.OperationalError as e:
        # schema not created on this database: never break a payment over webhooks
        if "no such table" in str(e):
            return 0
        raise
    targets = [ep["id"] for ep in endpoints if _subscribed(ep["events"], name)]
    if not targets:
        return 0
    now = int(time.time())
    for ep_id in targets:
        # each endpoint gets its own event id so receivers can dedupe per delivery
        body = json.dumps(build_envelope(name, payload, now), separators=(",", ":"), sort_keys=True)
        conn.execute(
            "INSERT INTO webhook_deliveries (endpoint_id, event, payload, status, attempts, "
            "next_attempt_at, created_at) VALUES (?, ?, ?, 'pending', 0, ?, ?)",
            (ep_id, name, body, now, now))
    return len(targets)


def register() -> None:
    events.on("*", enqueue)


# ---------- signing ----------

def sign(secret: str, timestamp: int | str, body: bytes) -> str:
    msg = f"{timestamp}.".encode() + body
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


def signed_headers(secret: str, event: str, body: bytes, timestamp: int | None = None) -> dict:
    ts = int(timestamp if timestamp is not None else time.time())
    return {
        "Content-Type": "application/json",
        "User-Agent": "Tumar-Webhooks/1.0",
        "X-Tumar-Event": event,
        "X-Tumar-Timestamp": str(ts),
        "X-Tumar-Signature": "v1=" + sign(secret, ts, body),
    }


def verify_signature(secret: str, timestamp, body: bytes, header: str | None,
                     tolerance: int = DEFAULT_TOLERANCE, now: int | None = None) -> bool:
    """Check X-Tumar-Signature. Copy this function into your backend.

    Rejects missing or malformed headers, bad signatures and timestamps older
    (or newer) than `tolerance` seconds, which stops replayed requests.
    """
    if not secret or not header or timestamp is None:
        return False
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        return False
    now = int(now if now is not None else time.time())
    if abs(now - ts) > tolerance:
        return False
    if isinstance(body, str):
        body = body.encode()
    expected = sign(secret, ts, body)
    # header may carry several signatures during secret rotation: "v1=a,v1=b"
    for part in header.split(","):
        scheme, _, value = part.strip().partition("=")
        if scheme == "v1" and hmac.compare_digest(value, expected):
            return True
    return False


# ---------- delivery ----------

def backoff_seconds(attempts: int) -> int:
    return min(BASE_BACKOFF * (2 ** attempts), MAX_BACKOFF)


def _default_post(url: str, data: bytes, headers: dict):
    import requests
    return requests.post(url, data=data, headers=headers, timeout=5)


def deliver_pending(conn, now: int | None = None, post: Callable | None = None,
                    max_batch: int = 50) -> dict:
    """Send due deliveries. Returns counts: attempted, delivered, retrying, failed."""
    now = int(now if now is not None else time.time())
    post = post or _default_post
    counts = {"attempted": 0, "delivered": 0, "retrying": 0, "failed": 0}
    due = conn.execute(
        """SELECT d.id, d.event, d.payload, d.attempts, e.url, e.secret, e.active
           FROM webhook_deliveries d JOIN webhook_endpoints e ON e.id = d.endpoint_id
           WHERE d.status = 'pending' AND d.next_attempt_at <= ?
           ORDER BY d.next_attempt_at, d.id LIMIT ?""", (now, max_batch)).fetchall()
    for d in due:
        counts["attempted"] += 1
        if not d["active"]:
            conn.execute("UPDATE webhook_deliveries SET status='failed', last_error='endpoint disabled' "
                         "WHERE id=?", (d["id"],))
            conn.commit()
            counts["failed"] += 1
            continue
        body = d["payload"].encode()
        headers = signed_headers(d["secret"], d["event"], body, now)
        error = None
        try:
            resp = post(d["url"], body, headers)
            code = getattr(resp, "status_code", None)
            if code is None or not 200 <= int(code) < 300:
                error = f"HTTP {code}"
        except Exception as e:  # network errors, timeouts, bad DNS
            error = f"{type(e).__name__}: {e}"[:500]
        if error is None:
            conn.execute("UPDATE webhook_deliveries SET status='delivered', attempts=attempts+1, "
                         "delivered_at=?, last_error=NULL WHERE id=?", (now, d["id"]))
            counts["delivered"] += 1
        else:
            attempts = d["attempts"] + 1
            if attempts >= MAX_ATTEMPTS:
                conn.execute("UPDATE webhook_deliveries SET status='failed', attempts=?, last_error=? "
                             "WHERE id=?", (attempts, error, d["id"]))
                counts["failed"] += 1
            else:
                conn.execute("UPDATE webhook_deliveries SET attempts=?, last_error=?, next_attempt_at=? "
                             "WHERE id=?", (attempts, error, now + backoff_seconds(attempts), d["id"]))
                counts["retrying"] += 1
        conn.commit()
    return counts


def retry_delivery(conn, delivery_id: int, now: int | None = None) -> None:
    """Put a failed delivery back in the queue (manual 'resend' from the admin UI)."""
    conn.execute("UPDATE webhook_deliveries SET status='pending', attempts=0, next_attempt_at=? "
                 "WHERE id=?", (int(now if now is not None else time.time()), delivery_id))
    conn.commit()


# ---------- demo receiver (FastAPI) ----------

_received: deque = deque(maxlen=50)

try:
    from fastapi import APIRouter, HTTPException, Request
    from fastapi.responses import JSONResponse

    router = APIRouter(tags=["webhooks"])

    @router.post("/webhooks/test-receiver")
    async def test_receiver(request: Request):
        """Demo receiver: verifies the signature like a real SaaS backend would."""
        secret = os.getenv("TUMAR_DEMO_WEBHOOK_SECRET")
        if not secret:
            raise HTTPException(status_code=404, detail="demo receiver is off")
        body = await request.body()
        ok = verify_signature(secret, request.headers.get("X-Tumar-Timestamp"), body,
                              request.headers.get("X-Tumar-Signature"))
        try:
            parsed = json.loads(body) if ok else None
        except ValueError:
            parsed, ok = None, False
        _received.append({"received_at": int(time.time()), "ok": ok,
                          "event": request.headers.get("X-Tumar-Event"),
                          "id": parsed.get("id") if isinstance(parsed, dict) else None,
                          "data": parsed.get("data") if isinstance(parsed, dict) else None})
        log.info("demo webhook %s ok=%s", request.headers.get("X-Tumar-Event"), ok)
        if not ok:
            # non-2xx so the sender counts it as failed and retries
            return JSONResponse({"ok": False}, status_code=401)
        return {"ok": True}

    @router.get("/webhooks/test-receiver/log")
    def test_receiver_log():
        if not os.getenv("TUMAR_DEMO_WEBHOOK_SECRET"):
            raise HTTPException(status_code=404, detail="demo receiver is off")
        return list(reversed(_received))
except ImportError:  # FastAPI is optional for the Streamlit-only deployment
    router = None
