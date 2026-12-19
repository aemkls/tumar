import json

import pytest

from tumar import billing, webhooks
from tumar.db import connect
from tumar.wallet import MockWallet

RATE = 150_000.0
NOW = 1_800_000_000
DAY = 86_400


class FakeResp:
    def __init__(self, code):
        self.status_code = code


class Recorder:
    def __init__(self, code=200):
        self.code = code
        self.calls = []

    def __call__(self, url, data, headers):
        self.calls.append({"url": url, "body": data, "headers": headers})
        if isinstance(self.code, Exception):
            raise self.code
        return FakeResp(self.code)


@pytest.fixture
def env(tmp_path):
    conn = connect(str(tmp_path / "t.db"))
    webhooks.ensure_schema(conn)
    webhooks.register()
    wallet = MockWallet(str(tmp_path / "ledger.json"))
    plan = billing.create_plan(conn, "Pro", 3_000, 30)
    return conn, wallet, plan


def paid_flow(conn, wallet, plan, now=NOW):
    co = billing.subscribe(conn, plan, RATE, now=now)
    wallet.simulate_payment(co.amount_zat, billing.memo_for(co.invoice_code))
    billing.reconcile(conn, wallet, now=now + 60)
    return co


def deliveries(conn):
    return conn.execute("SELECT * FROM webhook_deliveries ORDER BY id").fetchall()


def test_add_endpoint_validates_url(env):
    conn, _, _ = env
    ep_id, secret = webhooks.add_endpoint(conn, "https://saas.example/hook")
    assert ep_id and len(secret) >= 40
    for bad in ("ftp://x.example", "javascript:alert(1)", "saas.example/hook", ""):
        with pytest.raises(webhooks.WebhookError):
            webhooks.add_endpoint(conn, bad)
    assert "secret" not in webhooks.list_endpoints(conn)[0]


def test_billing_flow_enqueues_and_delivers_signed(env):
    conn, wallet, plan = env
    _, secret = webhooks.add_endpoint(conn, "https://saas.example/hook")
    paid_flow(conn, wallet, plan)
    rows = deliveries(conn)
    assert [r["event"] for r in rows] == ["subscription.created", "invoice.paid"]
    assert all(r["status"] == "pending" for r in rows)

    post = Recorder(200)
    res = webhooks.deliver_pending(conn, now=NOW + 120, post=post)
    assert res["delivered"] == 2 and res["failed"] == 0
    assert all(r["status"] == "delivered" for r in deliveries(conn))

    call = post.calls[1]
    h = call["headers"]
    assert h["X-Tumar-Event"] == "invoice.paid"
    assert h["Content-Type"] == "application/json"
    assert h["X-Tumar-Signature"].startswith("v1=")
    body = json.loads(call["body"])
    assert body["type"] == "invoice.paid" and body["id"].startswith("evt_")
    assert body["data"]["subscription_id"] and body["data"]["period_end"] > body["data"]["period_start"]

    ts = h["X-Tumar-Timestamp"]
    assert webhooks.verify_signature(secret, ts, call["body"], h["X-Tumar-Signature"], now=NOW + 120)
    # tampered body
    tampered = call["body"].replace(b'"invoice.paid"', b'"invoice.fake"')
    assert not webhooks.verify_signature(secret, ts, tampered, h["X-Tumar-Signature"], now=NOW + 120)
    # wrong secret
    assert not webhooks.verify_signature("other", ts, call["body"], h["X-Tumar-Signature"], now=NOW + 120)
    # stale timestamp (replay)
    assert not webhooks.verify_signature(secret, ts, call["body"], h["X-Tumar-Signature"], now=NOW + 120 + 301)
    # garbage headers
    assert not webhooks.verify_signature(secret, "abc", call["body"], h["X-Tumar-Signature"], now=NOW + 120)
    assert not webhooks.verify_signature(secret, ts, call["body"], None, now=NOW + 120)

    # nothing left to send
    assert webhooks.deliver_pending(conn, now=NOW + 200, post=post)["attempted"] == 0


def test_backoff_then_failed(env):
    conn, wallet, plan = env
    webhooks.add_endpoint(conn, "https://saas.example/hook", events="invoice.paid")
    paid_flow(conn, wallet, plan)
    assert len(deliveries(conn)) == 1

    post = Recorder(500)
    now = NOW + 120
    expected_waits = [60, 120, 240, 480, 960]
    for attempt, wait in enumerate(expected_waits, start=1):
        res = webhooks.deliver_pending(conn, now=now, post=post)
        assert res["retrying"] == 1
        d = deliveries(conn)[0]
        assert d["attempts"] == attempt and d["status"] == "pending"
        assert d["next_attempt_at"] == now + wait
        assert d["last_error"] == "HTTP 500"
        # not due yet
        assert webhooks.deliver_pending(conn, now=now + wait - 1, post=post)["attempted"] == 0
        now += wait

    res = webhooks.deliver_pending(conn, now=now, post=post)
    assert res["failed"] == 1
    d = deliveries(conn)[0]
    assert d["status"] == "failed" and d["attempts"] == webhooks.MAX_ATTEMPTS
    assert len(post.calls) == webhooks.MAX_ATTEMPTS

    webhooks.retry_delivery(conn, d["id"], now=now)
    assert webhooks.deliver_pending(conn, now=now, post=Recorder(204))["delivered"] == 1


def test_backoff_cap():
    assert webhooks.backoff_seconds(1) == 60
    assert webhooks.backoff_seconds(10) == 3600


def test_network_error_is_retried(env):
    conn, wallet, plan = env
    webhooks.add_endpoint(conn, "https://saas.example/hook")
    billing.subscribe(conn, plan, RATE, now=NOW)
    res = webhooks.deliver_pending(conn, now=NOW + 1, post=Recorder(ConnectionError("refused")))
    assert res["retrying"] == 1
    assert "ConnectionError" in deliveries(conn)[0]["last_error"]


def test_event_filter_and_disabled(env):
    conn, wallet, plan = env
    only_paid, _ = webhooks.add_endpoint(conn, "https://a.example/hook", events="invoice.paid")
    all_ev, _ = webhooks.add_endpoint(conn, "https://b.example/hook", events="*")
    off, _ = webhooks.add_endpoint(conn, "https://c.example/hook")
    webhooks.disable_endpoint(conn, off)
    paid_flow(conn, wallet, plan)
    by_ep = {}
    for r in deliveries(conn):
        by_ep.setdefault(r["endpoint_id"], []).append(r["event"])
    assert by_ep[only_paid] == ["invoice.paid"]
    assert by_ep[all_ev] == ["subscription.created", "invoice.paid"]
    assert off not in by_ep


def test_no_endpoints_no_deliveries(env):
    conn, wallet, plan = env
    paid_flow(conn, wallet, plan)
    assert deliveries(conn) == []


def test_missing_schema_does_not_break_billing(tmp_path):
    conn = connect(str(tmp_path / "bare.db"))  # webhook tables never created
    webhooks.register()
    plan = billing.create_plan(conn, "Pro", 3_000, 30)
    co = billing.subscribe(conn, plan, RATE, now=NOW)
    assert co.token


def test_payloads_never_leak_token_or_address(env):
    conn, wallet, plan = env
    webhooks.add_endpoint(conn, "https://saas.example/hook")
    co = paid_flow(conn, wallet, plan)
    address = "utest1" + "x" * 40
    rid = billing.request_refund(conn, co.token, address, now=NOW + 5 * DAY)
    billing.send_refund(conn, wallet, rid, now=NOW + 5 * DAY)
    rows = deliveries(conn)
    events = [r["event"] for r in rows]
    assert "refund.requested" in events and "refund.sent" in events
    for r in rows:
        assert co.token not in r["payload"]
        assert address not in r["payload"]
        data = json.loads(r["payload"])["data"]
        assert not {"token", "refund_address", "address"} & set(data)


def test_strip_sensitive_is_recursive():
    env = webhooks.build_envelope("x", {"a": 1, "token": "t", "nested": {"address": "z", "b": [{"refund_address": "q", "c": 2}]}})
    assert env["data"] == {"a": 1, "nested": {"b": [{"c": 2}]}}


def test_demo_receiver(env, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(webhooks.router)
    client = TestClient(app)

    monkeypatch.delenv("TUMAR_DEMO_WEBHOOK_SECRET", raising=False)
    assert client.post("/webhooks/test-receiver", content=b"{}").status_code == 404

    secret = "demo-secret"
    monkeypatch.setenv("TUMAR_DEMO_WEBHOOK_SECRET", secret)
    body = json.dumps(webhooks.build_envelope("invoice.paid", {"invoice_id": 1})).encode()
    headers = webhooks.signed_headers(secret, "invoice.paid", body)
    r = client.post("/webhooks/test-receiver", content=body, headers=headers)
    assert r.status_code == 200 and r.json() == {"ok": True}

    bad = dict(headers, **{"X-Tumar-Signature": "v1=" + "0" * 64})
    r = client.post("/webhooks/test-receiver", content=body, headers=bad)
    assert r.status_code == 401 and r.json() == {"ok": False}

    log = client.get("/webhooks/test-receiver/log").json()
    assert log[0]["ok"] is False and log[1]["ok"] is True and log[1]["event"] == "invoice.paid"
