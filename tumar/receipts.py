"""Ed25519-signed payment receipts that the customer can verify offline.

A receipt proves "this subscription period was paid" and nothing more. It holds
the plan, the amount, the locked rate and the period, but no payer address, no
access token and no raw txid (a txid can be looked up on chain and linked to
other activity, so only a hash of the txids is kept as a commitment).

The merchant signs with a key kept on disk (TUMAR_RECEIPT_KEY). Anyone with the
receipt JSON and the merchant public key can check it, no server needed:

    python -m tumar.receipts verify receipt.json --pubkey <KEY>
    python -m tumar.receipts pubkey
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

log = logging.getLogger(__name__)

DEFAULT_KEY_PATH = "keys/receipt_ed25519.key"
VERSION = 1

_key_path: str | None = None  # explicit override (tests), else env, else default
_key_cache: dict[str, Ed25519PrivateKey] = {}


# ---------- encoding helpers ----------

def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def canonical(body: dict) -> str:
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _iso(ts: int | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def txid_hash(txids) -> str:
    return hashlib.sha256(",".join(sorted(txids)).encode()).hexdigest()


# ---------- key management ----------

def set_key_path(path: str | os.PathLike | None) -> None:
    """Point the module at another key file (used by tests). None restores env/default."""
    global _key_path
    _key_path = str(path) if path is not None else None


def key_path() -> Path:
    return Path(_key_path or os.getenv("TUMAR_RECEIPT_KEY", DEFAULT_KEY_PATH))


def _private_key() -> Ed25519PrivateKey:
    path = key_path()
    cached = _key_cache.get(str(path))
    if cached is not None:
        return cached
    if path.exists():
        seed = path.read_bytes()
        if len(seed) != 32:
            raise ValueError(f"receipt key at {path} must be a raw 32-byte Ed25519 seed")
        key = Ed25519PrivateKey.from_private_bytes(seed)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        key = Ed25519PrivateKey.generate()
        seed = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                 serialization.NoEncryption())
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(seed)
    _key_cache[str(path)] = key
    return key


def public_key_b64() -> str:
    raw = _private_key().public_key().public_bytes(serialization.Encoding.Raw,
                                                    serialization.PublicFormat.Raw)
    return _b64e(raw)


# ---------- storage ----------

def ensure_schema(conn) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS receipts (
        invoice_code TEXT PRIMARY KEY,
        body TEXT NOT NULL,
        signature TEXT NOT NULL,
        created_at INTEGER NOT NULL)""")


def build_body(conn, code: str) -> dict | None:
    """Receipt body for a paid invoice, read from the database."""
    from .config import settings
    from .money import zat_to_zec_str

    inv = conn.execute(
        """SELECT i.*, p.name AS plan_name FROM invoices i
           JOIN subscriptions s ON s.id = i.subscription_id
           JOIN plans p ON p.id = s.plan_id
           WHERE i.code = ?""", (code,)).fetchone()
    if not inv or inv["status"] != "paid":
        return None
    txids = [r[0] for r in conn.execute("SELECT txid FROM payments WHERE invoice_id = ?", (inv["id"],))]
    return {
        "v": VERSION,
        "issuer": settings.merchant_name,
        "invoice": inv["code"],
        "plan": inv["plan_name"],
        "amount_zec": zat_to_zec_str(inv["received_zat"]),
        "price_kzt": inv["price_kzt"],
        "rate_kzt": inv["rate_kzt"],
        "period_start": _iso(inv["period_start"]),
        "period_end": _iso(inv["period_end"]),
        "paid_at": _iso(inv["paid_at"]),
        "txid_hash": txid_hash(txids),
        "pubkey": public_key_b64(),
    }


def sign_body(body: dict) -> tuple[str, str]:
    raw = canonical(body)
    return raw, _b64e(_private_key().sign(raw.encode()))


def issue(conn, code: str, now: int | None = None) -> bool:
    """Sign and store a receipt for a paid invoice. No commit, the caller owns the transaction.

    Returns True if a receipt now exists for the code. Also usable to backfill
    receipts for invoices paid before this module was enabled.
    """
    import time
    body = build_body(conn, code)
    if body is None:
        return False
    raw, sig = sign_body(body)
    conn.execute("INSERT OR IGNORE INTO receipts (invoice_code, body, signature, created_at) "
                 "VALUES (?, ?, ?, ?)", (code, raw, sig, int(now or time.time())))
    return True


def _on_paid(conn, event: str, payload: dict) -> None:
    # A receipt problem (missing key dir, bad key file) must not roll back a real payment.
    # The receipt can be issued later with issue(conn, code).
    try:
        ensure_schema(conn)
        issue(conn, payload["code"], payload.get("paid_at"))
    except Exception:
        log.exception("could not issue receipt for %s", payload.get("code"))


def register() -> None:
    from . import events
    events.on("invoice.paid", _on_paid)


def get_receipt(conn, code: str) -> dict | None:
    try:
        row = conn.execute("SELECT body, signature FROM receipts WHERE invoice_code = ?", (code,)).fetchone()
    except Exception:  # table not created yet
        return None
    if not row:
        return None
    return {"body": json.loads(row[0]), "body_raw": row[0], "signature": row[1]}


# ---------- verification (works offline) ----------

def verify(receipt, pubkey_b64: str | None = None) -> bool:
    """True only if the signature over the body is valid for the receipt's key.

    If pubkey_b64 is given, the receipt must also name that key, so a receipt
    signed by someone else's key is rejected. Never raises on bad input.
    """
    try:
        if not isinstance(receipt, dict):
            return False
        body = receipt.get("body")
        if not isinstance(body, dict):
            return False
        raw = canonical(body)
        # body_raw is optional; if present it must describe the same body
        if "body_raw" in receipt and receipt["body_raw"] != raw:
            if json.loads(receipt["body_raw"]) != body:
                return False
            raw = receipt["body_raw"]
        key_b64 = body.get("pubkey")
        if not isinstance(key_b64, str):
            return False
        if pubkey_b64 is not None and pubkey_b64.strip() != key_b64:
            return False
        sig = receipt.get("signature")
        if not isinstance(sig, str):
            return False
        Ed25519PublicKey.from_public_bytes(_b64d(key_b64)).verify(_b64d(sig), raw.encode())
        return True
    except (InvalidSignature, ValueError, TypeError, AttributeError, KeyError):
        return False
    except Exception:
        return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tumar.receipts",
                                 description="Tumar payment receipts")
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("verify", help="check a receipt JSON file offline")
    v.add_argument("file")
    v.add_argument("--pubkey", help="merchant public key to pin (recommended)")
    sub.add_parser("pubkey", help="print the merchant public key")
    argv = list(sys.argv[1:] if argv is None else argv)
    # base64url keys may start with "-", which argparse would read as a flag
    for i in range(len(argv) - 1):
        if argv[i] == "--pubkey":
            argv[i:i + 2] = [f"--pubkey={argv[i + 1]}"]
            break
    args = ap.parse_args(argv)

    if args.cmd == "pubkey":
        print(public_key_b64())
        return 0
    try:
        receipt = json.loads(Path(args.file).read_text(encoding="utf-8"))
    except OSError as e:
        print(f"INVALID (cannot read file: {e.strerror})")
        return 1
    except ValueError:
        print("INVALID (not a JSON file)")
        return 1
    ok = verify(receipt, args.pubkey)
    print("VALID" if ok else "INVALID")
    if ok and args.pubkey is None:
        print("note: signature checks out, but pass --pubkey to confirm it is the merchant's key",
              file=sys.stderr)
    return 0 if ok else 1


# ---------- HTTP API ----------

try:
    from fastapi import APIRouter, Body, Depends, HTTPException

    from .deps import get_conn

    router = APIRouter(tags=["receipts"])

    @router.get("/receipts/pubkey")
    def api_pubkey():
        return {"pubkey": public_key_b64()}

    @router.post("/receipts/verify")
    def api_verify(receipt: dict = Body(...), pubkey: str | None = None):
        """Check a receipt. Pass ?pubkey=... to also pin the merchant key."""
        return {"valid": verify(receipt, pubkey)}

    @router.get("/receipts/{code}")
    def api_receipt(code: str, conn=Depends(get_conn)):
        r = get_receipt(conn, code)
        if r is None:
            raise HTTPException(404, "no receipt for this invoice")
        return r
except ImportError:  # fastapi is optional for the offline verifier
    router = None


if __name__ == "__main__":
    sys.exit(main())
