"""HTTP API a SaaS backend uses to sell subscriptions and check access.

Run: uvicorn api:app --reload
"""
from __future__ import annotations

import os
from dataclasses import asdict

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel

from zenith import billing, reports
from zenith.db import connect
from zenith.rates import zec_kzt_rate
from zenith.wallet import get_wallet

app = FastAPI(title="Zenith", version="0.1.0")
conn = connect()
ADMIN_KEY = os.getenv("ZENITH_ADMIN_KEY", "change-me")


def admin(x_admin_key: str = Header(default="")):
    if x_admin_key != ADMIN_KEY:
        raise HTTPException(401, "bad admin key")


def _err(e: billing.BillingError):
    return HTTPException(400, str(e))


class SubscribeIn(BaseModel):
    plan_id: int


class TokenIn(BaseModel):
    token: str


class RefundIn(BaseModel):
    token: str
    refund_address: str


@app.get("/plans")
def plans():
    return [dict(p) for p in billing.list_plans(conn)]


@app.post("/subscribe")
def subscribe(body: SubscribeIn):
    try:
        return asdict(billing.subscribe(conn, body.plan_id, zec_kzt_rate()))
    except billing.BillingError as e:
        raise _err(e)


@app.post("/renew")
def renew(body: TokenIn):
    try:
        return asdict(billing.renew(conn, body.token, zec_kzt_rate()))
    except billing.BillingError as e:
        raise _err(e)


@app.get("/invoices/{code}")
def invoice(code: str):
    inv = billing.invoice_by_code(conn, code)
    if not inv:
        raise HTTPException(404, "invoice not found")
    return {k: inv[k] for k in ("code", "status", "amount_zat", "received_zat", "expires_at")}


@app.post("/access")
def access(body: TokenIn):
    """The call a SaaS makes on login: is this token paid up?"""
    try:
        return billing.access(conn, body.token)
    except billing.BillingError as e:
        raise HTTPException(404, str(e))


@app.post("/refund/quote")
def refund_quote(body: TokenIn):
    try:
        _, amount = billing.refund_quote(conn, body.token)
        return {"refund_zat": amount}
    except billing.BillingError as e:
        raise _err(e)


@app.post("/refund")
def refund(body: RefundIn):
    try:
        return {"refund_id": billing.request_refund(conn, body.token, body.refund_address)}
    except billing.BillingError as e:
        raise _err(e)


@app.post("/admin/sync", dependencies=[Depends(admin)])
def sync():
    return asdict(billing.reconcile(conn, get_wallet()))


@app.post("/admin/refunds/{refund_id}/send", dependencies=[Depends(admin)])
def send_refund(refund_id: int):
    try:
        return {"txid": billing.send_refund(conn, get_wallet(), refund_id)}
    except billing.BillingError as e:
        raise _err(e)


@app.get("/admin/kpis", dependencies=[Depends(admin)])
def kpis():
    return reports.kpis(conn)


@app.get("/admin/income", dependencies=[Depends(admin)])
def income():
    return reports.income_by_month(conn).to_dict(orient="records")
