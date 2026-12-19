# BoomPay adapter setup and activation gates

## Implemented in this branch

- `boompay_client.py` isolates BoomPay HTTP calls from Telegram handlers.
- The adapter supports both documented authentication styles:
  - `BOOMPAY_AUTH_SCHEME=Bearer` (default)
  - `BOOMPAY_AUTH_SCHEME=X-API-Key`
- The API key is read only from `BOOMPAY_API_KEY`; it must never be committed or sent in chat.
- Requests use explicit connect/read timeouts and sanitized error messages.
- Order creation requires a caller-supplied stable `Idempotency-Key`.
- Product parsing rejects unknown catalog shapes and does not assume availability.
- EGP pricing uses `Decimal`; a rounding increment must be supplied explicitly to avoid silently choosing a business rounding policy.
- Offline unit tests cover missing credentials, sanitized provider errors, idempotency headers, both auth methods, catalog normalization, and pricing.

## Environment variables

Set these in the deployment platform, not in Git:

| Variable | Required | Purpose |
|---|---:|---|
| `BOOMPAY_API_KEY` | Yes for provider access | Reseller API credential |
| `BOOMPAY_AUTH_SCHEME` | No | `Bearer` or `X-API-Key`; defaults to `Bearer` |
| `BOOMPAY_API_BASE_URL` | No | Defaults to `https://api.boompay.shop` |
| `UPSTASH_REDIS_REST_URL` | Yes for financial operations | Durable shared storage |
| `UPSTASH_REDIS_REST_TOKEN` | Yes for financial operations | Upstash authentication |
| `CRON_SECRET` | Required before scheduled polling | Protects a future polling endpoint |

## Not activated yet

The adapter is intentionally not connected to customer checkout yet. The following gates remain:

1. Confirm the EGP rounding policy (whole EGP, piastres, or another increment).
2. Configure and verify the BoomPay API key securely.
3. Verify the live provider catalog and exact response schema against the reseller account.
4. Verify the provider wallet is funded before enabling automatic submission.
5. Implement and test catalog sync, durable FX-rate caching/freshness, order reservation, provider submission, status polling, delivery ownership, and exactly-once refunds.
6. Confirm the Vercel deployment target and a reliable scheduler for polling.
7. Complete integration tests with a provider test product/account before production activation.

## Operating safety

- Manual fulfillment remains the only safe initial operating mode.
- Manual orders must not call `POST /v1/orders`.
- Automatic fulfillment must remain disabled until every activation gate above is verified.
- If Redis is unavailable, new financial orders must fail closed; process-local memory is not an acceptable balance ledger.
- A successful Vercel build is not evidence that real Telegram, Redis, or BoomPay financial flows have passed integration testing.
