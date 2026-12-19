"""Streamlit UI: customer checkout and merchant cabinet.

Run: streamlit run app.py
"""
from __future__ import annotations

import io
import time
from datetime import datetime

import qrcode
import streamlit as st

from zenith import billing, reports
from zenith.config import settings
from zenith.db import connect
from zenith.money import zat_to_zec_str
from zenith.rates import zec_kzt_rate
from zenith.wallet import MockWallet, get_wallet

st.set_page_config(page_title="Zenith", page_icon="⚡", layout="wide")


@st.cache_resource
def db():
    conn = connect()
    if not billing.list_plans(conn, only_active=False):
        billing.create_plan(conn, "Starter", 2_000, 30)
        billing.create_plan(conn, "Pro", 5_000, 30)
        billing.create_plan(conn, "Team (week)", 3_000, 7)
    return conn


conn = db()
wallet = get_wallet()


def qr_png(data: str) -> bytes:
    buf = io.BytesIO()
    qrcode.make(data, box_size=6, border=2).save(buf, format="PNG")
    return buf.getvalue()


def fmt_ts(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else "-"


def show_checkout(co: billing.Checkout):
    c1, c2 = st.columns([1, 2])
    c1.image(qr_png(co.uri), caption="Scan with a Zcash wallet (testnet)")
    c2.metric("To pay", f"{zat_to_zec_str(co.amount_zat)} ZEC", f"≈ {co.price_kzt:,.0f} ₸")
    c2.caption(f"Rate locked at {co.rate_kzt:,.0f} ₸/ZEC. Price shown in tenge, payment settles in ZEC only.")
    c2.code(co.uri, language=None)
    c2.write(f"Invoice **{co.invoice_code}**, valid until {fmt_ts(co.expires_at)}")
    if isinstance(wallet, MockWallet) and c2.button("Demo: simulate payment", key=f"sim_{co.invoice_code}"):
        wallet.simulate_payment(co.amount_zat, billing.memo_for(co.invoice_code))
        billing.reconcile(conn, wallet)
        st.rerun()


st.sidebar.title("Zenith")
st.sidebar.caption("Private subscriptions in shielded ZEC")
st.sidebar.write(f"Wallet: `{settings.wallet_backend}`, chain: `{settings.zingo_chain}`")
page = st.sidebar.radio("View", ["Customer", "Merchant cabinet", "Reports"])

# ---------------- customer ----------------
if page == "Customer":
    st.header(settings.merchant_name)
    st.write("No email, no phone, no card. Pay from any shielded Zcash wallet and keep your access token.")
    rate = zec_kzt_rate()
    plans = billing.list_plans(conn)
    cols = st.columns(len(plans))
    for col, p in zip(cols, plans):
        with col:
            st.subheader(p["name"])
            st.write(f"{p['price_kzt']:,.0f} ₸ / {p['period_days']} days")
            if st.button("Subscribe", key=f"plan_{p['id']}"):
                st.session_state.checkout = billing.subscribe(conn, p["id"], rate)

    co = st.session_state.get("checkout")
    if co:
        st.divider()
        if co.token:
            st.warning("Save this access token. It is the only key to your subscription, we do not store it.")
            st.code(co.token, language=None)
        inv = billing.invoice_by_code(conn, co.invoice_code)
        if inv["status"] == "paid":
            st.success("Payment received, subscription is active.")
        else:
            show_checkout(co)
            st.caption(f"Status: {inv['status']}")
            if st.button("Check payment"):
                billing.reconcile(conn, wallet)
                st.rerun()

    st.divider()
    st.subheader("My subscription")
    token = st.text_input("Access token", type="password")
    if token:
        try:
            a = billing.access(conn, token)
            if a["active"]:
                st.success(f"{a['plan']}: active, {a['days_left']} days left (until {fmt_ts(a['paid_until'])})")
            else:
                st.error(f"{a['plan']}: {a['status']}")
            c1, c2 = st.columns(2)
            if c1.button("Renew / pay next period"):
                try:
                    st.session_state.checkout = billing.renew(conn, token, rate)
                    st.rerun()
                except billing.BillingError as e:
                    st.error(str(e))
            with c2.expander("Cancel and refund unused days"):
                try:
                    _, amt = billing.refund_quote(conn, token)
                    st.write(f"Refund: **{zat_to_zec_str(amt)} ZEC** (network fee deducted)")
                    addr = st.text_input("Your shielded address for the refund")
                    st.caption("We keep this address only until the refund is sent, then delete it.")
                    if st.button("Request refund"):
                        billing.request_refund(conn, token, addr)
                        st.success("Refund requested. Access ends now.")
                except billing.BillingError as e:
                    st.info(str(e))
        except billing.BillingError as e:
            st.error(str(e))

# ---------------- merchant ----------------
elif page == "Merchant cabinet":
    st.header("Merchant cabinet")
    if st.button("Sync wallet and reconcile"):
        with st.spinner("Syncing..."):
            rep = billing.reconcile(conn, wallet)
        st.write(rep)
    k = reports.kpis(conn)
    c = st.columns(6)
    c[0].metric("Active", k["active_subscriptions"])
    c[1].metric("MRR", f"{k['mrr_kzt']:,} ₸")
    c[2].metric("Churn 30d", k["churned_30d"])
    c[3].metric("Expiring 3d", k["expiring_3d"])
    c[4].metric("Unmatched", k["unmatched_payments"])
    c[5].metric("Refunds due", k["pending_refunds"])

    t1, t2, t3, t4, t5 = st.tabs(["Subscriptions", "Invoices", "Refunds", "Unmatched payments", "Plans"])
    with t1:
        st.dataframe(reports.subscriptions_table(conn), width="stretch")
    with t2:
        st.dataframe(reports.invoices_table(conn), width="stretch")
    with t3:
        df = reports.refunds_table(conn)
        st.dataframe(df, width="stretch")
        for rid in df[df.status == "requested"]["id"]:
            if st.button(f"Send refund #{rid}", key=f"rf_{rid}"):
                try:
                    st.success(f"Sent: {billing.send_refund(conn, wallet, int(rid))}")
                except Exception as e:
                    st.error(str(e))
    with t4:
        st.caption("Payments that reached the merchant address without a known invoice code.")
        st.dataframe(reports.unmatched_payments(conn), width="stretch")
    with t5:
        with st.form("plan"):
            name = st.text_input("Name")
            price = st.number_input("Price, ₸", min_value=1.0, value=2000.0)
            days = st.number_input("Period, days", min_value=1, value=30)
            if st.form_submit_button("Add plan") and name:
                billing.create_plan(conn, name, price, int(days))
                st.rerun()
        st.dataframe([dict(p) for p in billing.list_plans(conn, only_active=False)])

# ---------------- reports ----------------
else:
    st.header("Accounting")
    st.caption("Built from a watch-only wallet: the reporting server can see income but cannot spend it. "
               "Tenge figures use the rate locked at invoice time and are for reference, not tax filing.")
    inc = reports.income_by_month(conn)
    st.dataframe(inc, width="stretch")
    if not inc.empty:
        st.bar_chart(inc.set_index("month")[["net_kzt"]])
    st.download_button("Export CSV", inc.to_csv(index=False), f"zenith-income-{int(time.time())}.csv")
