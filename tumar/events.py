"""Tiny in-process event bus.

billing.py emits events inside its DB transaction, so a handler that writes to
the same connection (a receipt, a queued webhook) commits or rolls back together
with the payment itself. Handlers must not do network I/O.

Events and payload keys:
  subscription.created  subscription_id, plan_id, invoice_code
  invoice.paid          invoice_id, code, subscription_id, plan_id, amount_zat,
                        received_zat, rate_kzt, price_kzt, period_start, period_end, txids, paid_at
  invoice.underpaid     invoice_id, code, subscription_id, amount_zat, received_zat
  subscription.grace    subscription_id, paid_until, grace_until
  subscription.expired  subscription_id, paid_until
  refund.requested      refund_id, invoice_id, code, subscription_id, amount_zat
  refund.sent           refund_id, invoice_id, code, amount_zat, txid
"""
from __future__ import annotations

from collections import defaultdict
from typing import Callable

Handler = Callable[[object, str, dict], None]  # (conn, event_name, payload)
_handlers: dict[str, list[Handler]] = defaultdict(list)


def on(event: str, fn: Handler) -> Handler:
    """Register fn for an event name, or "*" for all events. Idempotent."""
    if fn not in _handlers[event]:
        _handlers[event].append(fn)
    return fn


def emit(conn, event: str, payload: dict) -> None:
    for fn in list(_handlers.get(event, [])) + list(_handlers.get("*", [])):
        fn(conn, event, payload)


def reset() -> None:
    _handlers.clear()
