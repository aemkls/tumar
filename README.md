# Tumar

**Private subscriptions in shielded ZEC.** Built for Zcash Build Weekend 2026, track *Payments, Finance & Commerce*.

A *tumar* is a Kazakh amulet that protects whoever wears it. This one protects people who pay for online services.

A small online service in Kazakhstan that sells monthly plans through card processing ends up holding every customer's name, email, phone and card details, and keeps them for years. Tumar takes the other route. The customer picks a plan priced in tenge, pays from any shielded Zcash wallet by scanning a ZIP-321 QR code, and gets a random access token, and that token is the whole account. The merchant still has everything the business needs: income, active subscriptions, renewals, refunds and monthly books. It never learns who the customers are.

| Paywall on a merchant site | Checkout panel | Accountant statement |
| --- | --- | --- |
| ![Zan Digest demo](docs/screenshots/demo-desktop-locked.png) | ![Checkout](docs/screenshots/demo-desktop-checkout-panel.png) | ![Statement](docs/screenshots/audit-statement-desktop.png) |
| ![Merchant cabinet](docs/screenshots/app-merchant.png) | ![Customer](docs/screenshots/app-customer.png) | ![Accounting](docs/screenshots/app-accounting.png) |

## Features

| | What it does | Where |
| --- | --- | --- |
| Checkout | KZT price, ZEC amount at a locked rate, ZIP-321 URI with a random memo code (`Tumar TMR-XXXXXXXX`) | `tumar/billing.py`, `tumar/zip321.py` |
| Reconciliation | Matches incoming shielded payments to invoices by memo. Handles confirmations, underpayment and top-ups, duplicates, and payments with no known code | `billing.reconcile` |
| Watch-only detection | Payments are read by a zingo-cli wallet built from a unified full viewing key, so the server that sees money cannot move it | `tumar/wallet.py` |
| Subscription lifecycle | Periods stack on renewal, 3-day grace period, then expiry | `billing.reconcile`, `billing.access` |
| Renewals without pull payments | Before a period ends Tumar opens a renewal invoice and `/access` returns it as `renew_uri` for the SaaS to show | `billing._dunning` |
| Access API | One call a SaaS makes on login: `POST /access {token}` returns active, grace or expired, plus days left | `api.py` |
| Paywall widget | One `<script>` tag turns any page into a paid page. The live demo is "Zan Digest" at `/demo` | `static/widget.js`, `tumar/paywall.py` |
| Signed receipts | An Ed25519 receipt for every paid period, verifiable offline. It holds no txid, address or token | `tumar/receipts.py` |
| Pro-rated refunds | Unused days are returned minus the network fee. The refund address is deleted once the refund is sent | `billing.request_refund`, `billing.send_refund` |
| Accounting | Income, refunds and net by month in ZEC and KZT, MRR, churn, CSV export | `tumar/reports.py` |
| Accountant link | A read-only, expiring, HMAC-signed monthly summary for an accountant, with no customer data: a viewing key for your books | `tumar/audit.py` |
| Webhooks | HMAC-SHA256 signed events with replay protection and a retry queue with backoff | `tumar/webhooks.py` |

## Quick start (demo mode, no node needed)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env               # TUMAR_WALLET=mock by default
uvicorn api:app --port 8000        # API, paywall demo at http://localhost:8000/demo, docs at /docs
streamlit run app.py               # in a second terminal: customer view and merchant cabinet
```

Mock mode has a "simulate payment" button, so you can click through the whole flow without a node. It is labelled as a simulation everywhere it shows up.

## Running on Zcash testnet

1. Build `zingo-cli` from [zingolib](https://github.com/zingolabs/zingolib) and put it on your PATH, or set `ZINGO_CLI`.
2. Create the merchant spending wallet:
   `zingo-cli --chain testnet --server https://testnet.zec.rocks:443 --data-dir wallets/spend`
   From it, take a unified address (`addresses`) and the unified full viewing key, and write down the current block height to use as the birthday.
3. Create the watch-only wallet from that viewing key:
   `zingo-cli --chain testnet --server https://testnet.zec.rocks:443 --data-dir wallets/watch --viewkey <uview...> --birthday <height>`
4. In `.env` set `TUMAR_WALLET=zingo` and `TUMAR_MERCHANT_UA=<utest1...>`.
5. Run `python scripts/zingo_probe.py`. It prints the raw zingo-cli output next to what Tumar parsed from it. Command names and output format vary between zingo-cli versions, so check this first.
6. Get TAZ from https://fauzec.com/ or https://faucet.testnet.valargroup.dev, pay an invoice from another testnet wallet (Zingo, Zkool and others), and press "Sync wallet and reconcile".

## Integrating with a SaaS

```bash
curl -X POST localhost:8000/subscribe -H 'Content-Type: application/json' -d '{"plan_id": 1}'
# -> {"token": "...", "invoice_code": "TMR-...", "uri": "zcash:utest1...?amount=...&memo=...", ...}

curl -X POST localhost:8000/access -H 'Content-Type: application/json' -d '{"token": "..."}'
# -> {"active": true, "state": "active", "days_left": 29, "renew_soon": false, "renew_uri": null, ...}
```

Or embed the widget:

```html
<div id="tumar-paywall" data-locked-selector=".premium"></div>
<script src="https://billing.example.kz/widget.js" data-plan="1"></script>
```

The demo page only blurs content in the browser. A real service checks `/access` on its own server before sending paid content.

Webhook signatures: `X-Tumar-Signature: v1=<hex>` is HMAC-SHA256 of `"{X-Tumar-Timestamp}." + raw_body` under the endpoint secret. `tumar.webhooks.verify_signature` is the reference check and rejects timestamps older than 5 minutes.

Receipts: `python -m tumar.receipts verify receipt.json --pubkey=<merchant key>` prints VALID or INVALID with no network access.

## How it works

```
customer ── scans ZIP-321 QR ──▶ shielded tx, memo "Tumar TMR-…" ──▶ merchant unified address
                                                                          │
           watch-only wallet (UFVK) ◀── zingo-cli sync ◀──────────────────┘
                    │
     reconcile(): memo code → invoice → subscription period
          │                │                  │
   receipts (Ed25519)   webhooks (HMAC)   accounting + accountant link
                    │
SaaS backend ── POST /access {token} ──▶ active / grace / expired + renew_uri
```

## Design

Tumar's own surfaces (checkout panel, merchant cabinet, accountant statement) follow one design language: a quiet private-bank look with a night world for customers, a light world for merchants, a single indigo action colour and light type weights (`docs/design/mercury.md`, tokens in `static/tokens.css`). The accountant statement borrows ledger conventions from `docs/design/ramp.md`. The demo merchant, Zan Digest, is styled as a printed legal digest (`docs/design/svelte.md`) on purpose: the checkout is visibly a different brand embedded in someone else's site. Design references come from [awesome-design-md](https://github.com/VoltAgent/awesome-design-md).

## Tests

```bash
pytest
```

72 tests cover:

- ZIP-321 encoding, including the memo example from the spec, multi-payment URIs and rejection of a memo sent to a transparent address
- reconciliation edge cases, renewals, grace and expiry, and dunning
- refund maths (including stacked periods), retry of a failed refund, and that the refund address is wiped after sending
- that the access token is never stored in plain text
- receipt signing and tamper detection, plus the offline CLI
- webhook signatures, replay protection and retry backoff
- accountant link expiry, revocation and the signed digest
- the paywall endpoints and the API flow

## Limitations

- **No automatic recurring charges.** Zcash has no pull payments, so a renewal is a new invoice that the customer pays. Tumar tracks periods, opens renewal links and gives a grace period. Nothing is charged automatically.
- **Tenge is display only.** Settlement happens in ZEC, and converting to tenge needs an external provider. KZT figures use the rate locked at invoice time and are reference numbers, not a tax filing.
- **Testnet only.** The fund-handling code is unaudited.
- **The token is the account.** Lose it and access is gone, and anyone who holds it can use the subscription.
- **Refunds need an address.** Shielded payments do not reveal the sender, so the customer supplies a refund address. It is stored until the refund is sent and then deleted.
- **Memo dependence.** If a wallet drops or edits the memo, the payment appears as "unmatched" and the merchant resolves it by hand.
- The zingo-cli wrapper parses CLI text output and may need adjusting for other versions (see `scripts/zingo_probe.py`). The admin API uses one shared key.

See [SECURITY.md](SECURITY.md) for what is stored, what is deleted and the threat model.

## Attribution

- [ZIP-321](https://zips.z.cash/zip-0321) payment request spec
- [zingolib / zingo-cli](https://github.com/zingolabs/zingolib) for wallet sync and sending
- CoinGecko public API for the ZEC/KZT rate
- Design references: [awesome-design-md](https://github.com/VoltAgent/awesome-design-md) (Mercury, Ramp, Svelte)
- Python libraries: Streamlit, FastAPI, pandas, qrcode, requests, cryptography, pytest

## Disclosure

- Pre-event work: none beyond reading the rules and choosing the idea.
- AI assistance: code, tests and documentation were drafted with Claude (Anthropic), then reviewed, run and changed by the author.

## Author

Designed and built by **Yernazarov Gafur** ([@aemkls](https://github.com/aemkls)): product idea, backend, payment reconciliation, front end and documentation.
