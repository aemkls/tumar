"""Tumar: Streamlit UI with the customer checkout and the merchant cabinet.

Run: streamlit run app.py
"""
from __future__ import annotations

import html
import importlib
import io
import os
import time
from datetime import datetime

import qrcode
import streamlit as st

from tumar import billing, reports
from tumar.config import settings
from tumar.deps import get_conn, get_wallet
from tumar.money import zat_to_zec_str
from tumar.rates import zec_kzt_rate
from tumar.wallet import MockWallet

st.set_page_config(page_title="Tumar", page_icon="🛡️", layout="wide")
st.markdown("""
<style>
.tumar-hero {padding: 1.2rem 1.4rem; border-radius: 14px;
  background: linear-gradient(135deg, #1b1a17 0%, #2a2418 100%); color: #f3e6c4; margin-bottom: 1rem;}
.tumar-hero h1 {margin: 0; font-size: 2rem; color: #e8c770;}
.tumar-hero p {margin: .3rem 0 0; opacity: .85;}
.tumar-plan {border: 1px solid rgba(232,199,112,.35); border-radius: 12px; padding: 1rem; margin-bottom: .5rem;}
</style>
""", unsafe_allow_html=True)


def _optional(name):
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as e:
        if e.name == name:
            return None
        raise


ui_receipts = _optional("tumar.ui_receipts")
ui_webhooks = _optional("tumar.ui_webhooks")
ui_audit = _optional("tumar.ui_audit")
webhooks = _optional("tumar.webhooks")


@st.cache_resource
def db():
    conn = get_conn()
    billing.seed_default_plans(conn)
    return conn


conn = db()
wallet = get_wallet()
IS_MOCK = isinstance(wallet, MockWallet)


def sync():
    rep = billing.reconcile(conn, wallet)
    if webhooks:
        try:
            webhooks.deliver_pending(conn)
        except Exception as e:  # webhook trouble must not break billing
            st.warning(f"Webhook delivery: {e}")
    return rep


def qr_png(data: str) -> bytes:
    buf = io.BytesIO()
    qrcode.make(data, box_size=6, border=2).save(buf, format="PNG")
    return buf.getvalue()


def fmt_ts(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else "-"


def show_checkout(co: billing.Checkout, where: str = "main"):
    c1, c2 = st.columns([1, 2])
    c1.image(qr_png(co.uri), caption="Scan with a Zcash wallet (testnet)")
    c2.metric("To pay", f"{zat_to_zec_str(co.amount_zat)} ZEC", f"≈ {co.price_kzt:,.0f} ₸", delta_color="off")
    left = max(0, co.expires_at - int(time.time()))
    c2.caption(f"Rate locked at {co.rate_kzt:,.0f} ₸/ZEC for {left // 60} more minutes. "
               "The price is shown in tenge, the payment settles in ZEC only.")
    c2.code(co.uri, language=None)
    c2.markdown(f"Invoice **{co.invoice_code}** · [Open in wallet]({co.uri})")
    if IS_MOCK and c2.button("Demo: simulate payment", key=f"sim_{where}_{co.invoice_code}"):
        wallet.simulate_payment(co.amount_zat, billing.memo_for(co.invoice_code))
        sync()
        st.rerun()


st.sidebar.markdown("## 🛡️ Tumar")
st.sidebar.caption("Private subscriptions in shielded ZEC")
page = st.sidebar.radio("View", ["Customer", "Merchant cabinet", "Accounting", "Developers"])
st.sidebar.divider()
st.sidebar.write(f"Wallet: `{settings.wallet_backend}` · chain: `{settings.zingo_chain}`")
st.sidebar.write(f"Rate: {zec_kzt_rate():,.0f} ₸/ZEC")

# Merchant pages can send refunds and add webhooks. If a real admin key is set (any value other
# than the public default), ask for it before showing them; local demos keep working without it.
_ADMIN_KEY = os.getenv("TUMAR_ADMIN_KEY", "change-me")
if page != "Customer" and _ADMIN_KEY not in ("", "change-me"):
    import hmac
    entered = st.sidebar.text_input("Admin key", type="password", key="admin_key")
    if not hmac.compare_digest(entered.encode(), _ADMIN_KEY.encode()):
        st.info("Enter the admin key in the sidebar to open the merchant pages.")
        st.stop()

# ---------------- customer ----------------
if page == "Customer":
    st.markdown(f"""<div class="tumar-hero"><h1>{html.escape(settings.merchant_name)}</h1>
    <p>No email, no phone, no card. Pay from any shielded Zcash wallet and keep your access token.</p></div>""",
                unsafe_allow_html=True)
    rate = zec_kzt_rate()
    plans = billing.list_plans(conn)
    cols = st.columns(max(1, len(plans)))
    for col, p in zip(cols, plans):
        with col:
            st.markdown(f"""<div class="tumar-plan"><h3>{html.escape(p['name'])}</h3>
            <p><b>{p['price_kzt']:,.0f} ₸</b> / {p['period_days']} days</p></div>""", unsafe_allow_html=True)
            if st.button("Subscribe", key=f"plan_{p['id']}", width="stretch"):
                st.session_state.checkout = billing.subscribe(conn, p["id"], rate)

    co = st.session_state.get("checkout")
    if co:
        st.divider()
        if co.token:
            st.warning("Save this access token. It is the only key to your subscription and we do not keep it.")
            st.code(co.token, language=None)
        inv = billing.invoice_by_code(conn, co.invoice_code)
        if inv["status"] == "paid":
            st.success("Payment received, subscription is active.")
            if ui_receipts:
                ui_receipts.render_customer(conn, co.invoice_code)
        else:
            show_checkout(co)
            st.caption(f"Status: {inv['status']}"
                       + (f", received {zat_to_zec_str(inv['received_zat'])} ZEC" if inv["received_zat"] else ""))
            if st.button("Check payment"):
                sync()
                st.rerun()

    st.divider()
    st.subheader("My subscription")
    token = st.text_input("Access token", type="password")
    if token:
        try:
            a = billing.access(conn, token)
            if a["state"] == "active":
                st.success(f"{a['plan']}: active, {a['days_left']} days left (until {fmt_ts(a['paid_until'])})")
            elif a["state"] == "grace":
                st.warning(f"{a['plan']}: payment overdue. Access stays on until {fmt_ts(a['grace_until'])}.")
            elif a["state"] == "pending":
                st.info(f"{a['plan']}: waiting for the first payment.")
            else:
                st.error(f"{a['plan']}: {a['state']}")
            shown = st.session_state.get("checkout")
            if a["renew_uri"] and not (shown and shown.invoice_code == a["renew_invoice"]):
                inv = billing.invoice_by_code(conn, a["renew_invoice"])
                st.info("Payment link for the first period." if a["state"] == "pending"
                        else "A payment link for the next period is ready.")
                show_checkout(billing.checkout_for_invoice(conn, inv), where="my")
            c1, c2 = st.columns(2)
            if not a["renew_uri"] and a["state"] != "cancelled" and c1.button("Pay for the next period"):
                st.session_state.checkout = billing.renew(conn, token, zec_kzt_rate())
                st.rerun()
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
    if st.button("Sync wallet and reconcile", type="primary"):
        with st.spinner("Syncing the watch-only wallet..."):
            rep = sync()
        st.success(", ".join(f"{k.replace('_', ' ')}: {v}" for k, v in vars(rep).items() if v) or "Nothing new")
    k = reports.kpis(conn)
    c = st.columns(6)
    c[0].metric("Active", k["active_subscriptions"])
    c[1].metric("MRR", f"{k['mrr_kzt']:,} ₸")
    c[2].metric("Churn 30d", k["churned_30d"])
    c[3].metric("Expiring 3d", k["expiring_3d"])
    c[4].metric("Unmatched", k["unmatched_payments"])
    c[5].metric("Refunds due", k["pending_refunds"])

    tabs = st.tabs(["Subscriptions", "Renewals", "Invoices", "Refunds", "Unmatched payments", "Plans"])
    with tabs[0]:
        st.dataframe(reports.subscriptions_table(conn), width="stretch")
    with tabs[1]:
        st.caption("Zcash has no pull payments. Subscriptions close to expiry or in the grace period get "
                   "a fresh ZIP-321 renewal link, which your SaaS shows to the customer through /access.")
        st.dataframe(billing.dunning_list(conn), width="stretch")
    with tabs[2]:
        st.dataframe(reports.invoices_table(conn), width="stretch")
    with tabs[3]:
        df = reports.refunds_table(conn)
        st.dataframe(df, width="stretch")
        for rid, rst in df[df.status.isin(["requested", "failed"])][["id", "status"]].itertuples(index=False):
            if st.button(("Retry" if rst == "failed" else "Send") + f" refund #{rid}", key=f"rf_{rid}"):
                try:
                    st.success(f"Sent: {billing.send_refund(conn, wallet, int(rid))}")
                    if webhooks:
                        webhooks.deliver_pending(conn)
                except Exception as e:
                    st.error(str(e))
    with tabs[4]:
        st.caption("Payments that reached the merchant address without a known invoice code.")
        st.dataframe(reports.unmatched_payments(conn), width="stretch")
    with tabs[5]:
        with st.form("plan"):
            name = st.text_input("Name")
            price = st.number_input("Price, ₸", min_value=1.0, value=2000.0)
            days = st.number_input("Period, days", min_value=1, value=30)
            if st.form_submit_button("Add plan") and name:
                billing.create_plan(conn, name, price, int(days))
                st.rerun()
        st.dataframe([dict(p) for p in billing.list_plans(conn, only_active=False)], width="stretch")

# ---------------- accounting ----------------
elif page == "Accounting":
    st.header("Accounting")
    st.caption("Built from a watch-only wallet: the reporting server can see income but cannot spend it. "
               "Tenge figures use the rate locked at invoice time and are for reference, not tax filing.")
    inc = reports.income_by_month(conn)
    st.dataframe(inc, width="stretch")
    if not inc.empty:
        st.bar_chart(inc.set_index("month")[["net_kzt"]])
    st.download_button("Export CSV", inc.to_csv(index=False), f"tumar-income-{int(time.time())}.csv")
    if ui_audit:
        st.divider()
        st.subheader("Share with an accountant")
        ui_audit.render(conn, base_url=os.getenv("TUMAR_PUBLIC_URL", "http://localhost:8000"))

# ---------------- developers ----------------
else:
    st.header("Developers")
    st.markdown("""
Your SaaS backend needs two calls:

```bash
# sell a plan: returns an access token for the customer and a ZIP-321 payment URI
curl -X POST localhost:8000/subscribe -H 'Content-Type: application/json' -d '{"plan_id": 1}'

# on every login: is this token paid up?
curl -X POST localhost:8000/access -H 'Content-Type: application/json' -d '{"token": "..."}'
```

Or drop the paywall widget into any page:

```html
<div id="tumar-paywall" data-locked-selector=".premium"></div>
<script src="http://localhost:8000/widget.js" data-tumar-api="http://localhost:8000" data-plan="1"></script>
```

Live demo: run `uvicorn api:app` and open http://localhost:8000/demo. Full API docs are at /docs.
""")
    if ui_webhooks:
        st.divider()
        st.subheader("Webhooks")
        demo_secret = os.getenv("TUMAR_DEMO_WEBHOOK_SECRET")
        if demo_secret and st.button("Connect the built-in demo receiver"):
            with conn:
                conn.execute("INSERT INTO webhook_endpoints (url, secret, events, active, created_at) "
                             "VALUES (?, ?, '*', 1, ?)",
                             ("http://127.0.0.1:8000/webhooks/test-receiver", demo_secret, int(time.time())))
            st.success("Demo endpoint added. Events will show up at /webhooks/test-receiver/log.")
        ui_webhooks.render(conn)
    if ui_receipts:
        st.divider()
        st.subheader("Verify a receipt")
        ui_receipts.render_verify(conn)
