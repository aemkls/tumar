"""Build and parse ZIP-321 payment request URIs.

Spec: https://zips.z.cash/zip-0321
- amounts are decimal ZEC, at most 8 fractional digits
- memo is base64url of the raw memo bytes, without padding, max 512 bytes
- memos are not allowed for transparent addresses
- several payments use indexed params: address.1, amount.1, memo.1 ...
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
from urllib.parse import quote, unquote

from .money import zat_to_zec_str, zec_to_zat

MAX_MEMO_BYTES = 512
_QCHAR_SAFE = "-._~!$'()*+,;:@/?"


@dataclass
class Payment:
    address: str
    amount_zat: int | None = None
    memo: str | None = None
    label: str | None = None
    message: str | None = None


def is_transparent(address: str) -> bool:
    return address.startswith(("t1", "t3", "tm", "t2"))


def encode_memo(text: str) -> str:
    raw = text.encode("utf-8")
    if len(raw) > MAX_MEMO_BYTES:
        raise ValueError(f"memo is {len(raw)} bytes, max {MAX_MEMO_BYTES}")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_memo(b64: str) -> str:
    pad = "=" * (-len(b64) % 4)
    return base64.urlsafe_b64decode(b64 + pad).decode("utf-8")


def _params(p: Payment, idx: int) -> list[str]:
    sfx = "" if idx == 0 else f".{idx}"
    out = []
    if idx != 0:
        out.append(f"address{sfx}={p.address}")
    if p.amount_zat is not None:
        out.append(f"amount{sfx}={zat_to_zec_str(p.amount_zat)}")
    if p.memo is not None:
        if is_transparent(p.address):
            raise ValueError("memo cannot be sent to a transparent address")
        out.append(f"memo{sfx}={encode_memo(p.memo)}")
    if p.label:
        out.append(f"label{sfx}={quote(p.label, safe=_QCHAR_SAFE)}")
    if p.message:
        out.append(f"message{sfx}={quote(p.message, safe=_QCHAR_SAFE)}")
    return out


def build_uri(payments: list[Payment] | Payment) -> str:
    if isinstance(payments, Payment):
        payments = [payments]
    if not payments:
        raise ValueError("at least one payment required")
    first, rest = payments[0], payments[1:]
    params = _params(first, 0)
    for i, p in enumerate(rest, start=1):
        params += _params(p, i)
    uri = f"zcash:{first.address}"
    if params:
        uri += "?" + "&".join(params)
    return uri


def parse_uri(uri: str) -> list[Payment]:
    if not uri.startswith("zcash:"):
        raise ValueError("not a zcash: URI")
    body = uri[len("zcash:"):]
    path, _, query = body.partition("?")
    by_idx: dict[int, dict[str, str]] = {}
    if path:
        by_idx.setdefault(0, {})["address"] = path
    for part in filter(None, query.split("&")):
        key, _, val = part.partition("=")
        name, _, idx = key.partition(".")
        i = int(idx) if idx else 0
        if name in by_idx.get(i, {}):
            raise ValueError(f"duplicate parameter {key}")
        by_idx.setdefault(i, {})[name] = val
    result = []
    for i in sorted(by_idx):
        f = by_idx[i]
        if "address" not in f:
            raise ValueError(f"payment {i} has no address")
        result.append(Payment(
            address=f["address"],
            amount_zat=zec_to_zat(f["amount"]) if "amount" in f else None,
            memo=decode_memo(f["memo"]) if "memo" in f else None,
            label=unquote(f["label"]) if "label" in f else None,
            message=unquote(f["message"]) if "message" in f else None,
        ))
    return result
