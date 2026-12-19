# Zenith

Subscription billing for SaaS in shielded ZEC. Built for Zcash Build Weekend 2026, track **Payments, Finance & Commerce**.

A small online service wants to sell monthly plans. With cards it gets the customer's name, email and card data, and keeps them forever. Zenith flips that: the customer picks a plan, pays from any shielded Zcash wallet by scanning a ZIP-321 QR code, and receives a random access token. That token is the whole account. The merchant sees income, active subscriptions and refunds, but no personal data.

What is inside:

- **Checkout.** Plans are priced in tenge, the invoice locks the ZEC/KZT rate and becomes a ZIP-321 URI with amount and a memo code (`Zenith ZNTH-XXXXXXXX`).
- **Reconciliation.** Incoming shielded payments are matched to invoices by memo code. Underpayments, top-ups, duplicates, unconfirmed payments and payments without a known code (shown to the merchant as "unmatched") are all handled.
- **Subscription periods.** Paying an invoice opens or extends the paid period. Renewals stack on top of the current period. Expired subscriptions are closed on the next sync.
- **Access API.** A SaaS backend calls `POST /access` with the customer's token and gets back `active`, `days_left` and `renew_soon`.
- **Pro-rated refunds.** A customer cancels and gets the unused days back, minus the network fee. The refund address is kept only until the refund is sent, then deleted from the database.
- **Accounting.** Monthly income, refunds and net in ZEC and KZT, MRR, churn and CSV export. Payment detection runs on a watch-only wallet made from a unified full viewing key, so the server that reads payments cannot spend them.

## Quick start (demo mode, no node needed)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # ZENITH_WALLET=mock by default
streamlit run app.py
```

In mock mode the checkout has a "Demo: simulate payment" button that writes a fake incoming transaction, so you can click through the whole flow. The API:

```bash
uvicorn api:app --reload      # docs at http://127.0.0.1:8000/docs
```

## Tests

```bash
pytest
```

Tests cover ZIP-321 encoding (including the memo example from the spec), KZT conversion, payment matching, idempotent sync, confirmations, underpayment, renewals, expiry, refund maths, wiping the refund address, the token never being stored in plain text, and the income report.

## Running on Zcash testnet

1. Build `zingo-cli` from [zingolib](https://github.com/zingolabs/zingolib) and put it on your PATH (or set `ZINGO_CLI`).
2. Create the merchant spending wallet:
   `zingo-cli --chain testnet --server https://testnet.zec.rocks:443 --data-dir wallets/spend`
   Inside it, get a unified address (`addresses`) and the unified full viewing key. Note the current block height for the birthday.
3. Create the watch-only wallet from the viewing key:
   `zingo-cli --chain testnet --server https://testnet.zec.rocks:443 --data-dir wallets/watch --viewkey <uview...> --birthday <height>`
4. In `.env` set `ZENITH_WALLET=zingo` and `ZENITH_MERCHANT_UA=<utest1...>`.
5. Run `python scripts/zingo_probe.py`. It prints the raw zingo-cli output and what Zenith parsed from it. Command names and output format differ between zingo-cli versions, so check this before demoing.
6. Get testnet TAZ from https://fauzec.com/ or https://faucet.testnet.valargroup.dev, pay an invoice from another testnet wallet (Zingo, Zkool and others), then press "Sync wallet and reconcile".

## How it works

```
customer ──scan ZIP-321 QR──▶ shielded tx with memo "Zenith ZNTH-…" ──▶ merchant UA
                                                                     │
         watch-only wallet (UFVK) ◀── zingo-cli sync ◀───────────────┘
                 │
        reconcile(): memo code → invoice → subscription period
                 │
   SaaS backend ──POST /access {token}──▶ active / days_left
```

Code map: `zenith/zip321.py` URIs, `zenith/billing.py` invoices, reconciliation, access and refunds, `zenith/wallet.py` mock and zingo-cli backends, `zenith/reports.py` accounting, `api.py` HTTP API, `app.py` Streamlit UI.

## Limitations

- **No automatic recurring charges.** Zcash has no pull payments, so a renewal is a new invoice that the customer pays. Zenith tracks periods and flags subscriptions that expire within 3 days, nothing is charged automatically.
- **Tenge is display only.** Prices are shown in KZT, but settlement is in ZEC. Converting to tenge needs an external provider. KZT figures in reports use the rate locked at invoice time and are not tax documents.
- **Testnet only.** The fund-handling code is not audited. Do not point it at mainnet funds.
- **Token = account.** Lose the token and you lose access, there is no recovery by design. Anyone who has the token can use the subscription.
- **Refunds need an address.** Shielded payments do not reveal the sender, so the customer has to give a refund address. It is stored until the refund is sent and then deleted.
- **Memo dependence.** A wallet that strips or edits the memo produces an "unmatched" payment that the merchant resolves by hand.
- The zingo-cli wrapper parses CLI output and may need adjustment for other versions (see `scripts/zingo_probe.py`). The admin API uses one shared key, fine for a demo but not for production.
- The access token protects the subscription, but the subscription is still linkable across logins to the same service, like any account.

## Attribution

- [ZIP-321](https://zips.z.cash/zip-0321) payment request spec.
- [zingolib / zingo-cli](https://github.com/zingolabs/zingolib) for wallet sync and sending.
- CoinGecko public API for the ZEC/KZT rate.
- Python libraries: Streamlit, FastAPI, pandas, qrcode, requests, pytest.

## Disclosure

- Pre-event work: none beyond reading the rules and choosing the idea.
- AI assistance: the code skeleton and documentation were drafted with Claude (Anthropic) and reviewed, tested and changed by the team.

## Team

<!-- names and roles -->
