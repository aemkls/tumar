"""HTTP API a SaaS backend uses to sell subscriptions and check access.

Run: uvicorn api:app --reload
"""
from __future__ import annotations

import os
from dataclasses import asdict

import importlib

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from tumar import billing, reports
from tumar.deps import get_conn, get_wallet
from tumar.rates import zec_kzt_rate

app = FastAPI(title="Tumar", version="0.2.0",
              description="Private subscription billing in shielded ZEC")
# the paywall widget is embedded on other sites, so the public endpoints allow any origin
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET", "POST"],
                   allow_headers=["Content-Type"])
conn = get_conn()
billing.seed_default_plans(conn)
ADMIN_KEY = os.getenv("TUMAR_ADMIN_KEY", "change-me")

for _name in ("tumar.paywall", "tumar.receipts", "tumar.webhooks", "tumar.audit"):
    try:
        _mod = importlib.import_module(_name)
    except ModuleNotFoundError as e:
        if e.name != _name:
            raise
        continue
    if hasattr(_mod, "router"):
        app.include_router(_mod.router)


def admin(x_admin_key: str = Header(default="")):
    import hmac
    from tumar.config import settings
    # the default key is public (it is in .env.example), so it only works with the mock wallet
    if ADMIN_KEY in ("", "change-me") and settings.wallet_backend != "mock":
        raise HTTPException(503, "set TUMAR_ADMIN_KEY to use the admin API")
    if not hmac.compare_digest(x_admin_key.encode(), ADMIN_KEY.encode()):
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
    rep = asdict(billing.reconcile(conn, get_wallet()))
    if "tumar.webhooks" in __import__("sys").modules:
        rep["webhooks"] = __import__("sys").modules["tumar.webhooks"].deliver_pending(conn)
    return rep


@app.post("/admin/refunds/{refund_id}/send", dependencies=[Depends(admin)])
def send_refund(refund_id: int):
    try:
        return {"txid": billing.send_refund(conn, get_wallet(), refund_id)}
    except billing.BillingError as e:
        raise _err(e)


@app.get("/admin/dunning", dependencies=[Depends(admin)])
def dunning():
    return billing.dunning_list(conn)


@app.get("/admin/kpis", dependencies=[Depends(admin)])
def kpis():
    return reports.kpis(conn)


@app.get("/admin/income", dependencies=[Depends(admin)])
def income():
    return reports.income_by_month(conn).to_dict(orient="records")
