"""Streamlit admin section for signed webhooks."""
from __future__ import annotations

from datetime import datetime

import pandas as pd
import streamlit as st

from . import webhooks

EVENT_NAMES = ["subscription.created", "invoice.paid", "invoice.underpaid", "subscription.grace",
               "subscription.expired", "refund.requested", "refund.sent"]

VERIFY_SNIPPET = '''import hashlib, hmac, time

def verify_tumar(secret: str, timestamp: str, body: bytes, header: str, tolerance=300) -> bool:
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        return False
    if abs(time.time() - ts) > tolerance:      # old request: possible replay
        return False
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return any(p.strip().startswith("v1=") and hmac.compare_digest(p.strip()[3:], expected)
               for p in (header or "").split(","))

# FastAPI example
@app.post("/billing/webhook")
async def tumar_webhook(request: Request):
    body = await request.body()                  # raw bytes, before any JSON parsing
    if not verify_tumar(TUMAR_SECRET, request.headers.get("X-Tumar-Timestamp"),
                        body, request.headers.get("X-Tumar-Signature")):
        raise HTTPException(401)
    event = json.loads(body)                     # {"id", "type", "created", "data"}
    if event["type"] == "invoice.paid":
        unlock(event["data"]["subscription_id"], until=event["data"]["period_end"])
    return {"ok": True}                          # any 2xx marks the delivery as done
'''


def _ts(v):
    return datetime.fromtimestamp(v).strftime("%Y-%m-%d %H:%M:%S") if v else ""


def render(conn) -> None:
    webhooks.ensure_schema(conn)
    st.subheader("Webhooks")
    st.caption("Tumar signs every event with HMAC-SHA256 and POSTs it to your backend. "
               "Failed deliveries are retried with backoff (30 s, 1 min, 2 min ... up to 1 h, 6 attempts). "
               "Payloads never contain access tokens or refund addresses.")

    with st.form("wh_add", clear_on_submit=True):
        url = st.text_input("Endpoint URL", placeholder="https://your-saas.example/billing/webhook")
        picked = st.multiselect("Events (empty means all)", EVENT_NAMES)
        if st.form_submit_button("Add endpoint"):
            try:
                ep_id, secret = webhooks.add_endpoint(conn, url, ",".join(picked) or "*")
                st.session_state["wh_new_secret"] = (ep_id, secret)
            except webhooks.WebhookError as e:
                st.error(str(e))

    new = st.session_state.pop("wh_new_secret", None)
    if new:
        st.success(f"Endpoint #{new[0]} added. Signing secret:")
        st.code(new[1], language=None)
        st.warning("Copy this secret now. It is shown only once and is needed to verify signatures.")

    eps = webhooks.list_endpoints(conn)
    if eps:
        df = pd.DataFrame(eps)
        df["active"] = df["active"].map({1: "yes", 0: "no"})
        df["created_at"] = df["created_at"].map(_ts)
        st.dataframe(df, hide_index=True, use_container_width=True)
        active_ids = [e["id"] for e in eps if e["active"]]
        if active_ids:
            c1, c2 = st.columns([3, 1])
            dis = c1.selectbox("Disable endpoint", active_ids, format_func=lambda i: f"#{i}",
                               key="wh_disable_id")
            if c2.button("Disable", key="wh_disable_btn"):
                webhooks.disable_endpoint(conn, dis)
                st.rerun()
    else:
        st.info("No endpoints yet.")

    st.markdown("**Deliveries** (last 50)")
    if st.button("Deliver pending now", key="wh_deliver"):
        res = webhooks.deliver_pending(conn)
        st.success(f"Attempted {res['attempted']}: delivered {res['delivered']}, "
                   f"retrying {res['retrying']}, failed {res['failed']}.")
    rows = webhooks.list_deliveries(conn, 50)
    if rows:
        df = pd.DataFrame(rows)
        for col in ("next_attempt_at", "created_at", "delivered_at"):
            df[col] = df[col].map(_ts)
        st.dataframe(df, hide_index=True, use_container_width=True)
        failed = [r["id"] for r in rows if r["status"] == "failed"]
        if failed:
            c1, c2 = st.columns([3, 1])
            rid = c1.selectbox("Resend failed delivery", failed, format_func=lambda i: f"#{i}",
                               key="wh_retry_id")
            if c2.button("Resend", key="wh_retry_btn"):
                webhooks.retry_delivery(conn, rid)
                st.rerun()
    else:
        st.caption("Nothing sent yet. Events appear here after checkout, payment or refund.")

    with st.expander("How your backend verifies a Tumar webhook"):
        st.markdown("Headers: `X-Tumar-Event`, `X-Tumar-Timestamp`, `X-Tumar-Signature: v1=<hex>`. "
                    "The signature is HMAC-SHA256 of `\"{timestamp}.\" + raw body` with your endpoint secret.")
        st.code(VERIFY_SNIPPET, language="python")
