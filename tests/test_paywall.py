import pytest
from fastapi.testclient import TestClient

from tumar import billing, db, deps
from tumar.config import settings


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "db_path", str(tmp_path / "t.db"))
    monkeypatch.setattr(settings, "mock_ledger", str(tmp_path / "ledger.json"))
    monkeypatch.setattr(settings, "wallet_backend", "mock")
    import api

    conn = db.connect(str(tmp_path / "t.db"))
    monkeypatch.setattr(deps, "_conn", conn)
    monkeypatch.setattr(api, "conn", conn)
    plan = billing.create_plan(conn, "Pro", 3_000, 30)
    return TestClient(api.app), plan


def test_demo_page_and_widget(client):
    c, _ = client
    r = c.get("/demo")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert "tumar-paywall" in r.text and "/widget.js" in r.text
    r = c.get("/widget.js")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/javascript")
    assert "tumar_token" in r.text


def test_mark_and_favicon(client):
    c, _ = client
    r = c.get("/tumar-mark.svg")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
    assert r.text.lstrip().startswith("<svg")
    r = c.get("/favicon.ico", follow_redirects=False)
    assert r.status_code in (301, 302, 307, 308) and r.headers["location"] == "/tumar-mark.svg"
    r = c.get("/favicon.ico")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")


def test_qr(client):
    c, _ = client
    r = c.get("/qr", params={"data": "zcash:utest1abc?amount=0.02"})
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert c.get("/qr", params={"data": "https://evil.example"}).status_code == 400
    assert c.get("/qr", params={"data": "zcash:" + "a" * 1000}).status_code == 422


def test_checkout_simulate_unlock(client):
    c, plan = client
    co = c.post("/subscribe", json={"plan_id": plan}).json()
    a = c.post("/access", json={"token": co["token"]}).json()
    assert not a["active"] and a["state"] == "pending" and a["renew_invoice"] == co["invoice_code"]

    r = c.post("/demo/simulate", json={"invoice_code": co["invoice_code"]})
    assert r.status_code == 200 and r.json()["status"] == "paid"
    assert c.get(f"/invoices/{co['invoice_code']}").json()["status"] == "paid"
    a = c.post("/access", json={"token": co["token"]}).json()
    assert a["active"] and a["state"] == "active" and a["days_left"] == 30

    again = c.post("/demo/simulate", json={"invoice_code": co["invoice_code"]})
    assert again.json()["status"] == "paid" and again.json()["sync"]["paid"] == 0


def test_simulate_unknown_invoice_and_real_wallet(client, monkeypatch):
    c, _ = client
    assert c.post("/demo/simulate", json={"invoice_code": "TMR-AAAAAAAA"}).status_code == 404
    monkeypatch.setattr(settings, "wallet_backend", "zingo")
    assert c.post("/demo/simulate", json={"invoice_code": "TMR-AAAAAAAA"}).status_code == 404


def test_default_admin_key_refused_with_real_wallet(client, monkeypatch):
    import api
    c, _ = client
    monkeypatch.setattr(api, "ADMIN_KEY", "change-me")
    assert c.get("/admin/kpis", headers={"X-Admin-Key": "change-me"}).status_code == 200
    monkeypatch.setattr(settings, "wallet_backend", "zingo")
    assert c.get("/admin/kpis", headers={"X-Admin-Key": "change-me"}).status_code == 503
    monkeypatch.setattr(api, "ADMIN_KEY", "s3cret-key")
    assert c.get("/admin/kpis", headers={"X-Admin-Key": "s3cret-key"}).status_code == 200
    assert c.get("/admin/kpis", headers={"X-Admin-Key": "wrong"}).status_code == 401


def test_streamlit_merchant_pages_need_admin_key(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest
    monkeypatch.setenv("TUMAR_ADMIN_KEY", "s3cret-key")
    monkeypatch.setattr(settings, "db_path", str(tmp_path / "st.db"))
    monkeypatch.setattr(settings, "mock_ledger", str(tmp_path / "ledger.json"))
    monkeypatch.setattr(deps, "_conn", db.connect(str(tmp_path / "st.db")))
    at = AppTest.from_file("../app.py", default_timeout=60).run()
    at.sidebar.radio[0].set_value("Merchant cabinet").run()
    page = lambda: " ".join(m.value for m in at.markdown)
    assert not at.exception and "Your subscribers" not in page() and "Enter the merchant key" in page()
    at.sidebar.text_input(key="admin_key").set_value("s3cret-key").run()
    assert not at.exception and "Your subscribers" in page()
