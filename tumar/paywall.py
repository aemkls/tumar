"""Demo SaaS paywall page, the embeddable widget script and its helpers."""
from __future__ import annotations

import io
from dataclasses import asdict
from pathlib import Path

import qrcode
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel

from . import billing
from .config import settings
from .deps import get_conn, get_wallet

STATIC = Path(__file__).resolve().parent.parent / "static"
MAX_QR_DATA = 1000

router = APIRouter(tags=["paywall"])


def _static(name: str) -> str:
    path = STATIC / name
    if not path.exists():
        raise HTTPException(404, f"{name} not found")
    return path.read_text(encoding="utf-8")


@router.get("/demo", response_class=HTMLResponse, include_in_schema=False)
def demo_page():
    return HTMLResponse(_static("demo.html"))


@router.get("/widget.js", include_in_schema=False)
def widget_js():
    return Response(_static("widget.js"), media_type="application/javascript",
                    headers={"Cache-Control": "no-cache"})


@router.get("/tumar-mark.svg", include_in_schema=False)
def tumar_mark():
    return Response(_static("tumar-mark.svg"), media_type="image/svg+xml",
                    headers={"Cache-Control": "public, max-age=86400"})


@router.get("/favicon.ico", include_in_schema=False)
def favicon():
    return RedirectResponse("/tumar-mark.svg", status_code=308)


@router.get("/qr")
def qr(data: str = Query(..., max_length=MAX_QR_DATA)):
    if not data.startswith("zcash:"):
        raise HTTPException(400, "only zcash: URIs are allowed")
    img = qrcode.make(data, box_size=8, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return Response(buf.getvalue(), media_type="image/png",
                    headers={"Cache-Control": "public, max-age=3600"})


class SimulateIn(BaseModel):
    invoice_code: str


@router.post("/demo/simulate")
def simulate(body: SimulateIn):
    if settings.wallet_backend != "mock":
        raise HTTPException(404, "not found")
    conn = get_conn()
    inv = billing.invoice_by_code(conn, body.invoice_code)
    if not inv:
        raise HTTPException(404, "invoice not found")
    if inv["status"] in ("open", "underpaid"):
        wallet = get_wallet()
        wallet.simulate_payment(inv["amount_zat"] - (inv["received_zat"] or 0),
                                billing.memo_for(inv["code"]))
        rep = billing.reconcile(conn, wallet)
    else:
        rep = billing.SyncReport()
    inv = billing.invoice_by_code(conn, body.invoice_code)
    return {"status": inv["status"], "sync": asdict(rep)}
