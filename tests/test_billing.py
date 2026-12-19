import pytest

from tumar import billing, reports
from tumar.db import connect
from tumar.money import DEFAULT_FEE_ZAT
from tumar.wallet import MockWallet

RATE = 150_000.0
NOW = 1_800_000_000
DAY = 86_400


@pytest.fixture
def env(tmp_path):
    conn = connect(str(tmp_path / "t.db"))
    wallet = MockWallet(str(tmp_path / "ledger.json"))
    plan = billing.create_plan(conn, "Pro", 3_000, 30)
    return conn, wallet, plan


def pay(wallet, co, amount=None, conf=1):
    wallet.simulate_payment(amount if amount is not None else co.amount_zat, billing.memo_for(co.invoice_code), conf)


def test_subscribe_and_pay(env):
    conn, wallet, plan = env
    co = billing.subscribe(conn, plan, RATE, now=NOW)
    assert co.amount_zat == 2_000_000  # 3000 / 150000 ZEC
    assert not billing.access(conn, co.token, NOW)["active"]
    pay(wallet, co)
    rep = billing.reconcile(conn, wallet, now=NOW + 60)
    assert rep.paid == 1
    a = billing.access(conn, co.token, NOW + 60)
    assert a["active"] and a["days_left"] == 30


def test_reconcile_is_idempotent(env):
    conn, wallet, plan = env
    co = billing.subscribe(conn, plan, RATE, now=NOW)
    pay(wallet, co)
    billing.reconcile(conn, wallet, now=NOW)
    rep = billing.reconcile(conn, wallet, now=NOW)
    assert rep.new_payments == 0


def test_unconfirmed_waits(env):
    conn, wallet, plan = env
    co = billing.subscribe(conn, plan, RATE, now=NOW)
    pay(wallet, co, conf=0)
    rep = billing.reconcile(conn, wallet, now=NOW)
    assert rep.waiting_confirmations == 1 and rep.paid == 0


def test_underpaid_then_topped_up(env):
    conn, wallet, plan = env
    co = billing.subscribe(conn, plan, RATE, now=NOW)
    pay(wallet, co, amount=co.amount_zat // 2)
    assert billing.reconcile(conn, wallet, now=NOW).underpaid == 1
    pay(wallet, co, amount=co.amount_zat - co.amount_zat // 2)
    assert billing.reconcile(conn, wallet, now=NOW).paid == 1


def test_unmatched_payment(env):
    conn, wallet, plan = env
    wallet.simulate_payment(5_000, "random tip")
    assert billing.reconcile(conn, wallet, now=NOW).unmatched == 1
    assert reports.kpis(conn, NOW)["unmatched_payments"] == 1


def test_renewal_extends_from_paid_until(env):
    conn, wallet, plan = env
    co = billing.subscribe(conn, plan, RATE, now=NOW)
    pay(wallet, co)
    billing.reconcile(conn, wallet, now=NOW)
    co2 = billing.renew(conn, co.token, RATE, now=NOW + 25 * DAY)
    pay(wallet, co2)
    billing.reconcile(conn, wallet, now=NOW + 25 * DAY)
    a = billing.access(conn, co.token, NOW + 25 * DAY)
    assert a["paid_until"] == NOW + 60 * DAY


def test_grace_then_expiry(env):
    conn, wallet, plan = env
    co = billing.subscribe(conn, plan, RATE, now=NOW)
    pay(wallet, co)
    billing.reconcile(conn, wallet, now=NOW)
    rep = billing.reconcile(conn, wallet, now=NOW + 31 * DAY)
    assert rep.entered_grace == 1
    a = billing.access(conn, co.token, NOW + 31 * DAY)
    assert a["active"] and a["state"] == "grace" and a["renew_uri"].startswith("zcash:")
    rep = billing.reconcile(conn, wallet, now=NOW + 34 * DAY)
    assert rep.expired_subscriptions == 1
    assert not billing.access(conn, co.token, NOW + 34 * DAY)["active"]


def test_dunning_creates_one_renewal_link(env):
    conn, wallet, plan = env
    co = billing.subscribe(conn, plan, RATE, now=NOW)
    pay(wallet, co)
    billing.reconcile(conn, wallet, now=NOW)
    assert billing.reconcile(conn, wallet, now=NOW + 10 * DAY).renewal_invoices == 0
    assert billing.reconcile(conn, wallet, now=NOW + 28 * DAY).renewal_invoices == 1
    assert billing.reconcile(conn, wallet, now=NOW + 29 * DAY).renewal_invoices == 0
    a = billing.access(conn, co.token, NOW + 28 * DAY)
    assert a["renew_soon"] and a["renew_invoice"]
    lst = billing.dunning_list(conn, NOW + 28 * DAY)
    assert lst[0]["renewal_invoice"] == a["renew_invoice"]
    # paying the renewal link extends from the old paid_until
    inv = billing.invoice_by_code(conn, a["renew_invoice"])
    wallet.simulate_payment(inv["amount_zat"], billing.memo_for(inv["code"]))
    billing.reconcile(conn, wallet, now=NOW + 28 * DAY)
    assert billing.access(conn, co.token, NOW + 28 * DAY)["paid_until"] == NOW + 60 * DAY


def test_renew_returns_existing_open_invoice(env):
    conn, wallet, plan = env
    co = billing.subscribe(conn, plan, RATE, now=NOW)
    again = billing.renew(conn, co.token, RATE, now=NOW + 5)
    assert again.invoice_code == co.invoice_code


def test_events_emitted(env):
    from tumar import events
    seen = []
    events.on("*", lambda c, name, p: seen.append(name))
    conn, wallet, plan = env
    co = billing.subscribe(conn, plan, RATE, now=NOW)
    pay(wallet, co)
    billing.reconcile(conn, wallet, now=NOW)
    rid = billing.request_refund(conn, co.token, "utest1" + "x" * 40, now=NOW + DAY)
    billing.send_refund(conn, wallet, rid, now=NOW + DAY)
    assert seen == ["subscription.created", "invoice.paid", "refund.requested", "refund.sent"]


def test_prorated_refund_wipes_address(env):
    conn, wallet, plan = env
    co = billing.subscribe(conn, plan, RATE, now=NOW)
    pay(wallet, co)
    billing.reconcile(conn, wallet, now=NOW)
    _, amount = billing.refund_quote(conn, co.token, now=NOW + 15 * DAY)
    assert amount == co.amount_zat // 2 - DEFAULT_FEE_ZAT
    rid = billing.request_refund(conn, co.token, "utest1" + "x" * 40, now=NOW + 15 * DAY)
    assert not billing.access(conn, co.token, NOW + 15 * DAY)["active"]
    billing.send_refund(conn, wallet, rid, now=NOW + 15 * DAY)
    row = conn.execute("SELECT * FROM refunds WHERE id=?", (rid,)).fetchone()
    assert row["status"] == "sent" and row["refund_address"] is None
    with pytest.raises(billing.BillingError):
        billing.request_refund(conn, co.token, "utest1" + "x" * 40, now=NOW + 16 * DAY)


def test_token_not_stored_in_plain(env):
    conn, wallet, plan = env
    co = billing.subscribe(conn, plan, RATE, now=NOW)
    dump = "\n".join(conn.iterdump())
    assert co.token not in dump


def test_income_report(env):
    conn, wallet, plan = env
    co = billing.subscribe(conn, plan, RATE, now=NOW)
    pay(wallet, co)
    billing.reconcile(conn, wallet, now=NOW)
    inc = reports.income_by_month(conn)
    assert round(inc.iloc[0]["income_kzt"]) == 3000


def test_refund_covers_stacked_periods(env):
    # paying the next period early stacks it; cancelling must refund both, not just the last one
    conn, wallet, plan = env
    co = billing.subscribe(conn, plan, RATE, now=NOW)
    pay(wallet, co)
    billing.reconcile(conn, wallet, now=NOW)
    co2 = billing.renew(conn, co.token, RATE, now=NOW + DAY)
    pay(wallet, co2)
    billing.reconcile(conn, wallet, now=NOW + DAY)
    _, amount = billing.refund_quote(conn, co.token, now=NOW + 15 * DAY)
    assert amount == co.amount_zat // 2 + co2.amount_zat - DEFAULT_FEE_ZAT


def test_failed_refund_can_be_retried(env):
    conn, wallet, plan = env
    co = billing.subscribe(conn, plan, RATE, now=NOW)
    pay(wallet, co)
    billing.reconcile(conn, wallet, now=NOW)
    rid = billing.request_refund(conn, co.token, "utest1" + "x" * 40, now=NOW + DAY)

    class Down:
        def send(self, *a):
            raise RuntimeError("node down")

    with pytest.raises(RuntimeError):
        billing.send_refund(conn, Down(), rid, now=NOW + DAY)
    assert conn.execute("SELECT status FROM refunds WHERE id=?", (rid,)).fetchone()[0] == "failed"
    billing.send_refund(conn, wallet, rid, now=NOW + DAY)
    row = conn.execute("SELECT * FROM refunds WHERE id=?", (rid,)).fetchone()
    assert row["status"] == "sent" and row["refund_address"] is None and row["error"] is None
    with pytest.raises(billing.BillingError):
        billing.send_refund(conn, wallet, rid, now=NOW + DAY)


def test_refund_to_transparent_address_has_no_memo(env):
    conn, wallet, plan = env
    co = billing.subscribe(conn, plan, RATE, now=NOW)
    pay(wallet, co)
    billing.reconcile(conn, wallet, now=NOW)
    rid = billing.request_refund(conn, co.token, "tm" + "x" * 33, now=NOW + DAY)
    billing.send_refund(conn, wallet, rid, now=NOW + DAY)
    assert wallet._load()["sent"][-1]["memo"] is None
