import json
import os
import stat

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tumar import audit, billing, deps
from tumar.config import settings
from tumar.db import connect
from tumar.money import DEFAULT_FEE_ZAT
from tumar.wallet import MockWallet

RATE = 150_000.0
DAY = 86_400
DEC_20 = 1_797_724_800   # 2026-12-20, outside the audited period
JAN_01 = 1_798_761_600
JAN_10 = 1_799_539_200
FEB_05 = 1_801_785_600
FEB_15 = 1_802_649_600
MAR_01 = 1_803_859_200
REFUND_ADDR = "utest1customer_refund_address_for_tests_only"


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setenv("TUMAR_AUDIT_KEY", "test-audit-key")


def _pay(conn, wallet, plan, now):
    co = billing.subscribe(conn, plan, RATE, now=now)
    wallet.simulate_payment(co.amount_zat, billing.memo_for(co.invoice_code))
    assert billing.reconcile(conn, wallet, now=now).paid == 1
    return co


@pytest.fixture
def env(tmp_path):
    conn = connect(str(tmp_path / "t.db"))
    audit.ensure_schema(conn)
    wallet = MockWallet(str(tmp_path / "ledger.json"))
    pro = billing.create_plan(conn, "Pro", 3_000, 30)
    basic = billing.create_plan(conn, "Basic", 1_500, 30)
    out_of_range = _pay(conn, wallet, pro, DEC_20)
    jan = _pay(conn, wallet, pro, JAN_10)
    feb = _pay(conn, wallet, basic, FEB_05)
    refund_id = billing.request_refund(conn, feb.token, REFUND_ADDR, now=FEB_15)
    billing.send_refund(conn, wallet, refund_id, now=FEB_15)
    return conn, wallet, [out_of_range, jan, feb]


def test_snapshot_totals_in_zat_math(env):
    conn, _, (_, jan, feb) = env
    snap = audit.snapshot(conn, JAN_01, MAR_01, now=MAR_01)
    refund_zat = feb.amount_zat * 20 // 30 - DEFAULT_FEE_ZAT  # 20 unused days of 30
    assert jan.amount_zat == 2_000_000 and feb.amount_zat == 1_000_000

    months = {m["month"]: m for m in snap["months"]}
    assert list(months) == ["2027-01", "2027-02"]
    assert months["2027-01"] == {"month": "2027-01", "paid_invoices": 1, "income_zec": "0.02000000",
                                 "income_kzt": 3000, "refunds_zec": "0.00000000", "refunds_kzt": 0,
                                 "net_zec": "0.02000000", "net_kzt": 3000}
    feb_m = months["2027-02"]
    assert feb_m["paid_invoices"] == 1 and feb_m["income_kzt"] == 1500
    assert feb_m["refunds_zec"] == f"{refund_zat / 1e8:.8f}"
    assert feb_m["refunds_kzt"] == round(refund_zat * RATE / 1e8)
    assert feb_m["net_zec"] == f"{(1_000_000 - refund_zat) / 1e8:.8f}"

    t = snap["totals"]
    assert t["paid_invoices"] == 2
    assert t["income_zec"] == "0.03000000" and t["income_kzt"] == 4500
    assert t["net_kzt"] == 4500 - feb_m["refunds_kzt"]
    assert t["net_zec"] == f"{(3_000_000 - refund_zat) / 1e8:.8f}"

    plans = {p["plan"]: p for p in snap["by_plan"]}
    assert plans["Pro"] == {"plan": "Pro", "paid_invoices": 1, "income_zec": "0.02000000", "income_kzt": 3000}
    assert plans["Basic"]["paid_invoices"] == 1
    assert snap["issuer"] == settings.merchant_name
    assert snap["period"] == {"from": "2027-01-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"}


def test_out_of_range_excluded(env):
    conn, *_ = env
    dec = audit.snapshot(conn, DEC_20, JAN_01)
    assert dec["totals"]["paid_invoices"] == 1 and dec["totals"]["refunds_zec"] == "0.00000000"
    jan_only = audit.snapshot(conn, JAN_01, JAN_10)  # end is exclusive
    assert jan_only["totals"]["paid_invoices"] == 0


def test_no_private_values_leak(env):
    conn, wallet, checkouts = env
    snap = audit.snapshot(conn, DEC_20, MAR_01)
    dump = json.dumps(snap)
    secrets_ = [settings.merchant_address, REFUND_ADDR]
    for co in checkouts:
        secrets_ += [co.token, co.invoice_code, co.uri]
    for r in conn.execute("SELECT txid, memo FROM payments"):
        secrets_ += [r["txid"], r["memo"]]
    secrets_ += [r[0] for r in conn.execute("SELECT txid FROM refunds")]
    secrets_ += [r[0] for r in conn.execute("SELECT token_hash FROM subscriptions")]
    for s in filter(None, secrets_):
        assert s not in dump
    assert "TMR-" not in dump


def test_open_link_checks(env):
    conn, *_ = env
    link_id, secret = audit.create_link(conn, JAN_01, MAR_01, ttl_hours=24, label="Accountant", now=MAR_01)
    row = conn.execute("SELECT secret_hash FROM audit_links WHERE id=?", (link_id,)).fetchone()
    assert secret not in row["secret_hash"]

    with pytest.raises(audit.AuditError, match="bad key"):
        audit.open_link(conn, link_id, secret + "x", now=MAR_01)
    with pytest.raises(audit.AuditError, match="not found"):
        audit.open_link(conn, "nope", secret, now=MAR_01)
    with pytest.raises(audit.AuditError, match="expired"):
        audit.open_link(conn, link_id, secret, now=MAR_01 + 24 * 3600)

    snap = audit.open_link(conn, link_id, secret, now=MAR_01 + 60)
    audit.open_link(conn, link_id, secret, now=MAR_01 + 120)
    assert snap["totals"]["paid_invoices"] == 2
    assert audit.list_links(conn, now=MAR_01)[0]["views"] == 2

    assert audit.revoke_link(conn, link_id)
    with pytest.raises(audit.AuditError, match="revoked"):
        audit.open_link(conn, link_id, secret, now=MAR_01 + 60)
    listed = audit.list_links(conn, now=MAR_01)[0]
    assert listed["state"] == "revoked" and "secret" not in json.dumps(listed)


def test_create_link_validation(env):
    conn, *_ = env
    with pytest.raises(ValueError):
        audit.create_link(conn, MAR_01, JAN_01)
    with pytest.raises(ValueError):
        audit.create_link(conn, JAN_01, MAR_01, ttl_hours=0)


def test_verify_snapshot(env):
    conn, *_ = env
    snap = audit.snapshot(conn, JAN_01, MAR_01)
    assert audit.verify_snapshot(snap)
    tampered = json.loads(json.dumps(snap))
    tampered["totals"]["income_kzt"] += 1
    assert not audit.verify_snapshot(tampered)
    forged = json.loads(json.dumps(tampered))
    forged["digest"] = audit.hashlib.sha256(audit._canonical(forged)).hexdigest()
    assert not audit.verify_snapshot(forged)  # recomputed digest without the server key


def test_key_file_fallback(tmp_path, monkeypatch):
    monkeypatch.delenv("TUMAR_AUDIT_KEY")
    monkeypatch.setattr(audit, "KEY_FILE", tmp_path / "keys" / "audit_hmac.key")
    monkeypatch.setattr(audit, "_key_cache", None)
    k1 = audit._server_key()
    assert stat.S_IMODE(os.stat(audit.KEY_FILE).st_mode) == 0o600
    monkeypatch.setattr(audit, "_key_cache", None)
    assert audit._server_key() == k1


def test_router(env, monkeypatch):
    conn, *_ = env
    monkeypatch.setattr(deps, "_conn", conn)
    monkeypatch.setattr(settings, "merchant_name", "Acme <b>SaaS</b>")
    app = FastAPI()
    app.include_router(audit.router)
    client = TestClient(app)
    link_id, secret = audit.create_link(conn, JAN_01, MAR_01, label="<script>x</script>")

    r = client.get(audit.link_path(link_id, secret))
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    assert "noindex" in r.headers["x-robots-tag"] and r.headers["referrer-policy"] == "no-referrer"
    assert "Read-only report shared by Acme &lt;b&gt;SaaS&lt;/b&gt;" in r.text
    assert "<script>x</script>" not in r.text and "2027-02" in r.text
    assert "\u2014" not in r.text

    j = client.get(audit.link_path(link_id, secret) + "&format=json")
    assert j.status_code == 200 and audit.verify_snapshot(j.json())

    assert client.get(f"/audit/{link_id}?k=wrong").status_code == 403
    assert client.get("/audit/missing?k=x").status_code == 404
    audit.revoke_link(conn, link_id)
    gone = client.get(audit.link_path(link_id, secret))
    assert gone.status_code == 410 and gone.headers["cache-control"] == "no-store"


def test_statement_page_layout(env, monkeypatch):
    conn, *_ = env
    monkeypatch.setattr(deps, "_conn", conn)
    app = FastAPI()
    app.include_router(audit.router)
    client = TestClient(app)
    link_id, secret = audit.create_link(conn, JAN_01, MAR_01)

    page = client.get(audit.link_path(link_id, secret)).text
    assert "statement for January to February 2027" in page
    assert 'class="tabular-nums ledger"' in page and "font-variant-numeric:tabular-nums" in page
    assert "@media print" in page and "Verification" in page
    assert "4\u202f500" in page  # KZT grouped for reading, JSON keeps plain integers

    audit.revoke_link(conn, link_id)
    gone = client.get(audit.link_path(link_id, secret))
    assert gone.status_code == 410 and gone.headers["content-type"].startswith("text/html")
    assert "Ask the merchant for a new link" in gone.text and "\u2014" not in gone.text
    bad = client.get(f"/audit/{link_id}?k=wrong&format=json")
    assert bad.status_code == 403 and bad.headers["content-type"].startswith("text/plain")


def test_number_formatting():
    assert audit._fmt_kzt(-1234567) == "<span>\u22121\u202f234\u202f567</span>"
    assert audit._fmt_zec("0.03000000") == '<span>0.03<span class="tz">000000</span></span>'
    assert audit._fmt_zec("0.19840030") == "<span>0.19840030</span>"
    assert audit._fmt_zec("-0.50000000").startswith("<span>\u22120.50")
