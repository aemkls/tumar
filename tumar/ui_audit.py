"""Streamlit panel for auditor share links. Call render(conn) from the merchant view."""
from __future__ import annotations

from datetime import date, datetime, time as dtime, timedelta, timezone

import pandas as pd
import streamlit as st

from . import audit

TTL_CHOICES = {"24 hours": 24, "3 days": 72, "7 days": 168, "30 days": 720}


def _utc_ts(d: date) -> int:
    return int(datetime.combine(d, dtime.min, tzinfo=timezone.utc).timestamp())


def _fmt(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def render(conn, base_url: str = "http://localhost:8000") -> None:
    audit.ensure_schema(conn)
    st.subheader("Share with your accountant")
    st.caption("A read-only link with monthly totals for the period you pick. The accountant sees income, "
               "refunds and net in ZEC and KZT, but no tokens, addresses, memos or transaction ids. "
               "Same idea as a Zcash viewing key, applied to bookkeeping.")

    today = date.today()
    first_of_month = today.replace(day=1)
    default_from = (first_of_month - timedelta(days=1)).replace(day=1)
    with st.form("audit_link_form"):
        picked = st.date_input("Period", value=(default_from, today), max_value=today + timedelta(days=1))
        c1, c2 = st.columns(2)
        ttl_label = c1.selectbox("Link valid for", list(TTL_CHOICES), index=1)
        label = c2.text_input("Label (optional)", placeholder="Accountant, Q4 2026", max_chars=120)
        submitted = st.form_submit_button("Create link", type="primary")

    if isinstance(picked, (tuple, list)) and len(picked) == 2:
        d_from, d_to = picked
    else:
        d_from = d_to = picked[0] if isinstance(picked, (tuple, list)) else picked
    period_from = _utc_ts(d_from)
    period_to = _utc_ts(d_to + timedelta(days=1))  # include the whole last day

    if submitted:
        try:
            link_id, secret = audit.create_link(conn, period_from, period_to,
                                                ttl_hours=TTL_CHOICES[ttl_label], label=label)
        except ValueError as e:
            st.error(str(e))
        else:
            st.success("Link created. Copy it now: the key is not stored and will not be shown again.")
            st.code(base_url.rstrip("/") + audit.link_path(link_id, secret), language=None)

    with st.expander("Preview what the accountant will see"):
        snap = audit.snapshot(conn, period_from, period_to)
        st.json({"period": snap["period"], "totals": snap["totals"], "by_plan": snap["by_plan"]})
        st.caption(f"Digest {snap['digest'][:16]}...")

    links = audit.list_links(conn)
    st.markdown("**Shared links**")
    if not links:
        st.info("No links yet.")
        return
    df = pd.DataFrame([{"label": l["label"] or "-", "period": f"{_fmt(l['period_from'])[:10]} to "
                        f"{_fmt(l['period_to'] - 1)[:10]}", "expires": _fmt(l["expires_at"]),
                        "views": l["views"], "state": l["state"]} for l in links])
    st.dataframe(df, hide_index=True, width="stretch")
    for l in links:
        if l["state"] != "active":
            continue
        cols = st.columns([4, 1])
        cols[0].write(f"{l['label'] or 'Untitled'} · expires {_fmt(l['expires_at'])} · {l['views']} views")
        if cols[1].button("Revoke", key=f"revoke_{l['id']}"):
            audit.revoke_link(conn, l["id"])
            st.rerun()
