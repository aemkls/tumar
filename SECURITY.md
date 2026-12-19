# Security and privacy notes

Tumar is a hackathon project running on Zcash testnet. This file lists what it stores, what it deletes and what it does not protect against.

## What is stored

| Data | Where | Why |
| --- | --- | --- |
| Plans (name, price, period) | `plans` | product catalogue |
| SHA-256 of the customer's access token | `subscriptions.token_hash` | look up a subscription without keeping the token |
| Invoice code, amount, locked rate, status | `invoices` | billing and accounting |
| Incoming payment txid, amount, memo | `payments` | reconciliation and audit trail for the merchant |
| Refund address | `refunds.refund_address` | only until the refund is sent, then set to NULL |
| Receipts (signed JSON) | `receipts` | no txid, only a hash of txids |
| Webhook queue | `webhook_deliveries` | payloads never contain tokens or addresses |
| Audit links | `audit_links` | only a hash of the link secret |

No names, emails, phone numbers or IP addresses are stored.

## Keys

- The payment-detection server runs a **watch-only** zingo-cli wallet built from a unified full viewing key. If that server leaks, an attacker can read income but cannot move funds.
- The spending wallet is used only to send refunds and can live on a separate machine.
- `keys/` holds the receipt signing key and the audit HMAC key. It is git-ignored. Never commit `.env`, `keys/` or `wallets/`.

## Known limits

- The access token is a bearer secret. Whoever has it can use the subscription, and losing it means losing access.
- Memo codes are random and not linked to identity, but the merchant can still see that the same subscription paid several times.
- The admin API and the Streamlit merchant pages use a single shared key (`TUMAR_ADMIN_KEY`). With the public default `change-me` the admin API works only with the mock wallet and the Streamlit merchant pages stay open for local demos. Set a real key before deploying anywhere public.
- Exchange rates come from CoinGecko. No customer data is sent there.
- The code is not audited. Use testnet funds only.
