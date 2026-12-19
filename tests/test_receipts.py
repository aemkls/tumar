import copy
import json
import os
import stat

import pytest

from tumar import billing, receipts
from tumar.db import connect
from tumar.wallet import MockWallet

RATE = 150_000.0
NOW = 1_800_000_000


@pytest.fixture
def env(tmp_path):
    receipts.set_key_path(tmp_path / "keys" / "receipt.key")
    conn = connect(str(tmp_path / "t.db"))
    receipts.ensure_schema(conn)
    receipts.register()
    wallet = MockWallet(str(tmp_path / "ledger.json"))
    plan = billing.create_plan(conn, "Pro", 3_000, 30)
    yield conn, wallet, plan, tmp_path
    receipts.set_key_path(None)


def paid(env):
    conn, wallet, plan, _ = env
    co = billing.subscribe(conn, plan, RATE, now=NOW)
    txid = wallet.simulate_payment(co.amount_zat, billing.memo_for(co.invoice_code))
    billing.reconcile(conn, wallet, now=NOW + 60)
    return co, txid


def test_key_created_with_private_perms(env):
    receipts.public_key_b64()
    p = receipts.key_path()
    assert p.exists() and len(p.read_bytes()) == 32
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600


def test_receipt_issued_and_valid(env):
    conn = env[0]
    co, _ = paid(env)
    r = receipts.get_receipt(conn, co.invoice_code)
    assert r is not None
    b = r["body"]
    assert b["invoice"] == co.invoice_code and b["plan"] == "Pro"
    assert b["amount_zec"] == "0.02" and b["price_kzt"] == 3000 and b["rate_kzt"] == RATE
    assert b["period_start"].endswith("Z") and b["pubkey"] == receipts.public_key_b64()
    assert receipts.verify(r)
    assert receipts.verify(r, receipts.public_key_b64())


def test_no_receipt_before_payment(env):
    conn, _, plan, _ = env
    co = billing.subscribe(conn, plan, RATE, now=NOW)
    assert receipts.get_receipt(conn, co.invoice_code) is None


def test_receipt_hides_txid_and_token(env):
    conn = env[0]
    co, txid = paid(env)
    r = receipts.get_receipt(conn, co.invoice_code)
    blob = json.dumps(r)
    assert txid not in blob and co.token not in blob
    assert r["body"]["txid_hash"] == receipts.txid_hash([txid])


def test_tampered_receipt_rejected(env):
    conn = env[0]
    co, _ = paid(env)
    r = receipts.get_receipt(conn, co.invoice_code)

    t = copy.deepcopy(r)
    t["body"]["amount_zec"] = "2"
    t.pop("body_raw")
    assert not receipts.verify(t)

    t = copy.deepcopy(r)
    t["body"]["period_end"] = "2099-01-01T00:00:00Z"  # body edited, body_raw left alone
    assert not receipts.verify(t)

    t = copy.deepcopy(r)
    t["signature"] = t["signature"][:-2] + ("AA" if not t["signature"].endswith("AA") else "BB")
    assert not receipts.verify(t)


def test_wrong_pubkey_rejected(env, tmp_path):
    conn = env[0]
    co, _ = paid(env)
    r = receipts.get_receipt(conn, co.invoice_code)
    real = receipts.public_key_b64()
    receipts.set_key_path(tmp_path / "other.key")
    other = receipts.public_key_b64()
    assert other != real
    assert not receipts.verify(r, other)

    # a forger re-signs the tampered body with their own key: valid alone, rejected when pinned
    forged = copy.deepcopy(r)
    forged["body"]["amount_zec"] = "5"
    forged["body"]["pubkey"] = other
    forged["body_raw"], forged["signature"] = receipts.sign_body(forged["body"])
    assert receipts.verify(forged)
    assert not receipts.verify(forged, real)


@pytest.mark.parametrize("junk", [None, 1, "x", [], {}, {"body": "x"}, {"body": {}, "signature": 5},
                                  {"body": {"pubkey": "!!"}, "signature": "zz"},
                                  {"body": {"pubkey": "AAAA"}, "signature": "AAAA"}])
def test_garbage_never_raises(junk):
    assert receipts.verify(junk) is False


def test_cli(env, capsys):
    conn, _, _, tmp = env
    co, _ = paid(env)
    r = receipts.get_receipt(conn, co.invoice_code)
    good = tmp / "r.json"
    good.write_text(json.dumps(r))
    pk = receipts.public_key_b64()
    assert receipts.main(["verify", str(good), "--pubkey", pk]) == 0
    assert "VALID" in capsys.readouterr().out

    r["body"]["plan"] = "Enterprise"
    bad = tmp / "bad.json"
    bad.write_text(json.dumps(r))
    assert receipts.main(["verify", str(bad), "--pubkey", pk]) == 1
    assert "INVALID" in capsys.readouterr().out

    (tmp / "junk.json").write_text("not json")
    assert receipts.main(["verify", str(tmp / "junk.json")]) == 1
    assert capsys.readouterr().out.startswith("INVALID")

    assert receipts.main(["verify", str(good), "--pubkey", "-starts-with-dash"]) == 1
    capsys.readouterr()

    assert receipts.main(["pubkey"]) == 0
    assert capsys.readouterr().out.strip() == pk


def test_cli_offline_subprocess(env):
    """The verifier needs only the JSON file and the key, not the database."""
    import subprocess
    import sys
    conn, _, _, tmp = env
    co, _ = paid(env)
    f = tmp / "r.json"
    f.write_text(json.dumps(receipts.get_receipt(conn, co.invoice_code)))
    envv = {**os.environ, "TUMAR_DB": str(tmp / "nope" / "missing.db"),
            "TUMAR_RECEIPT_KEY": str(tmp / "unused.key")}
    res = subprocess.run([sys.executable, "-m", "tumar.receipts", "verify", str(f),
                          "--pubkey", receipts.public_key_b64()],
                         capture_output=True, text=True, env=envv,
                         cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "VALID"


def test_api_routes(env):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from tumar.deps import get_conn
    conn = env[0]
    co, _ = paid(env)
    app = FastAPI()
    app.include_router(receipts.router)
    app.dependency_overrides[get_conn] = lambda: conn
    c = TestClient(app)
    assert c.get("/receipts/pubkey").json() == {"pubkey": receipts.public_key_b64()}
    r = c.get(f"/receipts/{co.invoice_code}")
    assert r.status_code == 200
    assert c.post("/receipts/verify", json=r.json()).json() == {"valid": True}
    tampered = r.json()
    tampered["body"]["amount_zec"] = "9"
    tampered.pop("body_raw")
    assert c.post("/receipts/verify", json=tampered).json() == {"valid": False}
    assert c.get("/receipts/TMR-NOPE2345").status_code == 404
