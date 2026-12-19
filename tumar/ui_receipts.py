"""Streamlit pieces for signed receipts.

render_customer(conn, code)  after a payment: summary, download, verify command
render_verify(conn)          upload a receipt JSON and check it
"""
from __future__ import annotations

import json

import streamlit as st

from . import receipts


def render_customer(conn, invoice_code: str) -> None:
    r = receipts.get_receipt(conn, invoice_code)
    if r is None:
        st.caption("Receipt will appear here once the payment is confirmed.")
        return
    b = r["body"]
    st.markdown("**Signed receipt**")
    st.write(f"{b['plan']}, {b['amount_zec']} ZEC ({b['price_kzt']:,.0f} ₸), "
             f"paid for {b['period_start'][:10]} to {b['period_end'][:10]}")
    st.caption("It proves this period was paid. Your address, token and transaction id are not in it.")
    data = json.dumps(r, indent=2, ensure_ascii=False)
    st.download_button("Download receipt (JSON)", data=data, file_name=f"receipt-{invoice_code}.json",
                       mime="application/json", key=f"rcpt_dl_{invoice_code}")
    st.code(f"python -m tumar.receipts verify receipt-{invoice_code}.json --pubkey={b['pubkey']}",
            language="bash")


def render_verify(conn=None) -> None:
    st.subheader("Verify a receipt")
    st.caption(f"Merchant public key: `{receipts.public_key_b64()}`")
    up = st.file_uploader("Receipt JSON", type=["json"], key="rcpt_verify_upload")
    if up is None:
        return
    try:
        receipt = json.loads(up.getvalue().decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        st.error("INVALID: this is not a JSON file")
        return
    if receipts.verify(receipt, receipts.public_key_b64()):
        b = receipt["body"]
        st.success(f"VALID: {b['plan']}, {b['amount_zec']} ZEC, "
                   f"{b['period_start'][:10]} to {b['period_end'][:10]}, signed by {b['issuer']}")
    else:
        st.error("INVALID: the signature does not match, or it was not signed by this merchant")
