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
from tumar.deps import get_conn, get_wallet, load_plugins
from tumar.money import kzt_to_zat, zat_to_zec_str
from tumar.rates import zec_kzt_rate
from tumar.wallet import MockWallet

st.set_page_config(page_title="Tumar", page_icon=":material/change_history:", layout="wide")

MARK = ('<svg viewBox="0 0 32 32" width="{s}" height="{s}" fill="none" aria-hidden="true">'
        '<path d="M16 3 L29 27 H3 Z" stroke="currentColor" stroke-width="2.2" stroke-linejoin="round"/>'
        '<path d="M16 11 L23 24 H9 Z" fill="currentColor"/>'
        '<path d="M16 3 V0.5" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/></svg>')

# Mercury light world (docs/design/mercury.md): one indigo action, light weights, soft cards, no shadows.
st.markdown("""
<style>
:root { --ink:#28253b; --ink2:#554e7b; --slate:#70707d; --fog:#c3c3cc; --night:#171721; --raised:#1e1e2a;
        --on-dark:#ededf3; --primary:#5266eb; --lav:#edecfb; --hair:rgba(112,115,147,.16); }
html, body, [class*="st-"] { font-feature-settings: "cv11", "ss01"; }
.block-container { padding-top: 2.2rem; max-width: 1180px; }
h1, h2, h3 { letter-spacing: .01em; color: var(--ink); }
p, li { font-weight: 360; }
[data-testid="stCaptionContainer"] { color: var(--slate); }
.stButton button, .stDownloadButton button, .stFormSubmitButton button {
  min-height: 40px; padding: 0 20px; font-weight: 420; box-shadow: none; }
.stButton button[kind="secondary"], .stDownloadButton button, .stFormSubmitButton button[kind="secondaryFormSubmit"] {
  background: rgba(82,102,235,.10); border: 0; color: var(--ink); }
.stButton button:active { transform: scale(.98); }
[data-testid="stMetric"] { background: #fff; border: 1px solid var(--hair); border-radius: 16px; padding: 16px 20px; }
[data-testid="stMetricLabel"] p { font-size: 13px; letter-spacing: .02em; color: var(--slate); font-weight: 420; }
[data-testid="stMetricValue"] { font-size: 30px; font-weight: 360; letter-spacing: .01em; font-variant-numeric: tabular-nums; }
[data-testid="stCode"] pre, code { border-radius: 12px; }
[data-testid="stSidebar"] .t-brand { display:flex; align-items:center; gap:10px; color: var(--on-dark);
  font-size: 20px; font-weight: 480; letter-spacing: .02em; margin: 4px 0 2px; }
[data-testid="stSidebar"] .t-sub { color: #9cb4e8; font-size: 13px; font-weight: 420; margin-bottom: 18px; }
[data-testid="stSidebar"] .t-kv { color: #c3c3cc; font-size: 13px; line-height: 1.9; font-variant-numeric: tabular-nums; }
[data-testid="stSidebar"] .t-kv b { color: var(--on-dark); font-weight: 420; }
.t-hero { background: var(--night); color: var(--on-dark); border-radius: 16px; padding: 40px 40px 36px; margin-bottom: 28px; }
.t-eyebrow { font-size: 13px; font-weight: 500; letter-spacing: .14em; text-transform: uppercase; color: #9cb4e8; }
.t-hero h1 { text-wrap: balance; color: var(--on-dark); font-size: 44px; font-weight: 480; line-height: 1.1; margin: 10px 0 12px; }
.t-hero p { color: #c3c3cc; font-size: 18px; font-weight: 360; max-width: 640px; margin: 0; }
.t-plan { background:#fff; border:1px solid var(--hair); border-radius:16px; padding:22px 22px 14px; margin-bottom:10px; }
.t-plan .n { font-size: 14px; font-weight: 500; letter-spacing:.08em; text-transform:uppercase; color: var(--ink2); }
.t-plan .p { font-size: 34px; font-weight: 360; color: var(--ink); margin: 8px 0 2px; font-variant-numeric: tabular-nums; }
.t-plan .d { font-size: 14px; color: var(--slate); }
.t-compare { display:grid; grid-template-columns: 1fr 1fr; gap: 16px; margin: 8px 0 8px; }
.t-col { border-radius: 16px; padding: 22px 24px; }
.t-col.card { background: #fff; border: 1px solid var(--hair); }
.t-col.tumar { background: var(--lav); }
.t-col h4 { margin: 0 0 12px; font-size: 15px; font-weight: 500; color: var(--ink); }
.t-col ul { margin: 0; padding-left: 18px; }
.t-col li { color: var(--ink2); font-size: 15px; line-height: 1.7; }
.t-col.card li { text-decoration: line-through; text-decoration-color: rgba(194,65,75,.55); }
.t-pay { padding-top: 6px; }
.t-amt { font-size: 48px; font-weight: 360; color: var(--ink); line-height: 1.1; margin: 8px 0 6px; font-variant-numeric: tabular-nums; }
.t-amt span { font-size: 20px; color: var(--slate); font-weight: 420; }
.t-kzt { color: var(--slate); font-size: 15px; font-variant-numeric: tabular-nums; }
.t-row { margin: 22px 0 18px; color: var(--ink2); font-size: 15px; display:flex; align-items:center; gap:10px; }
.t-row b { font-weight: 500; color: var(--ink); font-family: "JetBrains Mono", ui-monospace, monospace; font-size: 14px; }
.t-dot { width: 8px; height: 8px; border-radius: 50%; background: #b7791f; box-shadow: 0 0 0 4px rgba(183,121,31,.15); }
.t-wallet { display:inline-flex; align-items:center; height:40px; padding:0 22px; border-radius:32px; background:var(--primary);
  color:#fff !important; text-decoration:none !important; font-weight:420; margin-bottom: 12px; }
[data-testid="stImage"] img { border-radius: 16px; border: 1px solid var(--hair); background:#fff; padding: 8px; }
.t-head { margin: 0 0 22px; }
.t-h1 { font-size: 34px; font-weight: 480; line-height: 1.18; margin: 8px 0 0; color: var(--ink); text-wrap: balance; letter-spacing: .005em; }
.t-h1 span { color: #9a96b0; }
.t-section { font-size: 13px; font-weight: 500; letter-spacing: .14em; text-transform: uppercase; color: var(--slate); margin: 28px 0 10px; }
@media (max-width: 720px) { .t-compare { grid-template-columns: 1fr; } .t-hero { padding: 28px 22px; } .t-hero h1 { font-size: 32px; } }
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
# re-register event handlers on every run: Streamlit reloads edited modules, which empties the event bus
load_plugins(conn)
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


def header(eyebrow: str, title: str, rest: str = ""):
    st.markdown(f'<div class="t-head"><div class="t-eyebrow" style="color:#70707d">{html.escape(eyebrow)}</div>'
                f'<div class="t-h1">{html.escape(title)} <span>{html.escape(rest)}</span></div></div>', unsafe_allow_html=True)


def table(data):
    import pandas as pd
    df = data if isinstance(data, pd.DataFrame) else pd.DataFrame(data)
    df = df.rename(columns=lambda c: str(c).replace("_", " ").capitalize())
    if df.empty:
        st.caption("Nothing here yet.")
    else:
        st.dataframe(df, width="stretch", hide_index=True)


def fmt_ts(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else "-"


def show_checkout(co: billing.Checkout, where: str = "main"):
    left = max(0, co.expires_at - int(time.time()))
    c1, c2 = st.columns([1, 2], gap="large")
    c1.image(qr_png(co.uri), width="stretch")
    c1.caption("Scan with a Zcash wallet on testnet")
    c2.markdown(f"""<div class="t-pay">
      <div class="t-eyebrow" style="color:#70707d">Amount due</div>
      <div class="t-amt">{zat_to_zec_str(co.amount_zat)} <span>ZEC</span></div>
      <div class="t-kzt">≈ {co.price_kzt:,.0f} ₸ at {co.rate_kzt:,.0f} ₸/ZEC · rate held {left // 60} min</div>
      <div class="t-row"><span class="t-dot"></span>Waiting for payment · invoice <b>{html.escape(co.invoice_code)}</b></div>
      <a class="t-wallet" href="{html.escape(co.uri, quote=True)}">Open in wallet</a>
    </div>""", unsafe_allow_html=True)
    with c2.expander("Payment request (ZIP-321)"):
        st.code(co.uri, language=None)
        st.caption("Tenge is shown for reference only. The payment settles in ZEC.")
    if IS_MOCK and c2.button("Simulate payment (demo mode)", key=f"sim_{where}_{co.invoice_code}"):
        wallet.simulate_payment(co.amount_zat, billing.memo_for(co.invoice_code))
        sync()
        st.rerun()


st.sidebar.markdown(f'<div class="t-brand">{MARK.format(s=22)}<span>Tumar</span></div>'
                    '<div class="t-sub">Private subscriptions in shielded ZEC</div>', unsafe_allow_html=True)
page = st.sidebar.radio("View", ["Customer", "Merchant cabinet", "Accounting", "Developers"],
                        label_visibility="collapsed")
st.sidebar.divider()
st.sidebar.markdown(
    f'<div class="t-kv">Wallet <b>{html.escape(settings.wallet_backend)}</b><br>'
    f'Network <b>{html.escape(settings.zingo_chain)}</b><br>'
    f'Rate <b>{zec_kzt_rate():,.0f} ₸ / ZEC</b></div>', unsafe_allow_html=True)

ADMIN_KEY = os.getenv("TUMAR_ADMIN_KEY", "change-me")
if page != "Customer" and ADMIN_KEY not in ("", "change-me"):
    import hmac
    entered = st.sidebar.text_input("Merchant key", type="password", key="admin_key")
    if not hmac.compare_digest(entered.encode(), ADMIN_KEY.encode()):
        header("Merchant area", "Enter the merchant key", "in the sidebar to continue.")
        st.stop()

# ---------------- customer ----------------
if page == "Customer":
    st.markdown(f"""<div class="t-hero"><div class="t-eyebrow">{html.escape(settings.merchant_name)}</div>
    <h1>Subscribe without handing over who you are.</h1>
    <p>No email, no phone, no card. Pay from any shielded Zcash wallet and keep one access token.
    That token is your whole account.</p></div>""", unsafe_allow_html=True)
    rate = zec_kzt_rate()
    plans = billing.list_plans(conn)
    cols = st.columns(max(1, len(plans)))
    for col, p in zip(cols, plans):
        with col:
            st.markdown(f"""<div class="t-plan"><div class="n">{html.escape(p['name'])}</div>
            <div class="p">{p['price_kzt']:,.0f} ₸</div>
            <div class="d">every {p['period_days']} days · ≈ {zat_to_zec_str(kzt_to_zat(p['price_kzt'], rate))} ZEC</div></div>""",
                        unsafe_allow_html=True)
            if st.button("Subscribe", key=f"plan_{p['id']}", type="primary", width="stretch"):
                st.session_state.checkout = billing.subscribe(conn, p["id"], rate)

    if not st.session_state.get("checkout"):
        st.markdown('<div class="t-section">What the merchant learns about you</div>', unsafe_allow_html=True)
        st.markdown("""<div class="t-compare">
        <div class="t-col card"><h4>Paying by card</h4><ul>
          <li>Full name and card number</li><li>Email and phone</li><li>Bank and billing address</li>
          <li>Every charge, kept for years</li></ul></div>
        <div class="t-col tumar"><h4>Paying with Tumar</h4><ul>
          <li>A plan was paid, and when it ends</li><li>A random invoice code</li>
          <li>Nothing else. Your address and balance stay shielded.</li></ul></div></div>""",
                    unsafe_allow_html=True)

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
    st.markdown('<div class="t-section">Already subscribed</div>', unsafe_allow_html=True)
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
    header("Merchant cabinet", "Your subscribers, without their identities.", "Income, renewals and refunds in one place.")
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
        table(reports.subscriptions_table(conn))
    with tabs[1]:
        st.caption("Zcash has no pull payments. Subscriptions close to expiry or in the grace period get "
                   "a fresh ZIP-321 renewal link, which your SaaS shows to the customer through /access.")
        table(billing.dunning_list(conn))
    with tabs[2]:
        table(reports.invoices_table(conn))
    with tabs[3]:
        df = reports.refunds_table(conn)
        table(df)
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
        table(reports.unmatched_payments(conn))
    with tabs[5]:
        with st.form("plan"):
            name = st.text_input("Name")
            price = st.number_input("Price, ₸", min_value=1.0, value=2000.0)
            days = st.number_input("Period, days", min_value=1, value=30)
            if st.form_submit_button("Add plan") and name:
                billing.create_plan(conn, name, price, int(days))
                st.rerun()
        table([dict(p) for p in billing.list_plans(conn, only_active=False)])

# ---------------- accounting ----------------
elif page == "Accounting":
    header("Accounting", "Books from a watch-only wallet.", "The server can read income but never spend it.")
    st.caption("Tenge figures use the rate locked when each invoice was issued. Reference numbers, not a tax filing.")
    inc = reports.income_by_month(conn)
    if inc.empty:
        st.caption("No paid invoices yet.")
    else:
        tot = inc[["income_zec", "refunds_zec", "net_zec", "net_kzt"]].sum()
        m = st.columns(4)
        m[0].metric("Net, ZEC", f"{tot.net_zec:.8f}".rstrip("0").rstrip("."))
        m[1].metric("Net, ₸", f"{tot.net_kzt:,.0f}")
        m[2].metric("Income, ZEC", f"{tot.income_zec:.8f}".rstrip("0").rstrip("."))
        m[3].metric("Refunds, ZEC", f"{tot.refunds_zec:.8f}".rstrip("0").rstrip("."))
        st.markdown('<div class="t-section">By month</div>', unsafe_allow_html=True)
        st.dataframe(inc, width="stretch", hide_index=True, column_config={
            "month": "Month",
            "income_zec": st.column_config.NumberColumn("Income, ZEC", format="%.8f"),
            "income_kzt": st.column_config.NumberColumn("Income, ₸", format="localized"),
            "refunds_zec": st.column_config.NumberColumn("Refunds, ZEC", format="%.8f"),
            "refunds_kzt": st.column_config.NumberColumn("Refunds, ₸", format="localized"),
            "net_zec": st.column_config.NumberColumn("Net, ZEC", format="%.8f"),
            "net_kzt": st.column_config.NumberColumn("Net, ₸", format="localized")})
        if len(inc) > 1:
            st.bar_chart(inc.set_index("month")[["net_kzt"]], color="#5266eb", height=220,
                         x_label="", y_label="Net, ₸")
    st.download_button("Export CSV", inc.to_csv(index=False), f"tumar-income-{int(time.time())}.csv")
    if ui_audit:
        st.divider()
        ui_audit.render(conn, base_url=os.getenv("TUMAR_PUBLIC_URL", "http://localhost:8000"))

# ---------------- developers ----------------
else:
    header("Developers", "Two API calls and you sell subscriptions.", "Or one script tag.")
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
