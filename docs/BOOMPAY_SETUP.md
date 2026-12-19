# BoomPay adapter setup and activation gates

## Implemented in this branch

- `boompay_client.py` isolates BoomPay HTTP calls from Telegram handlers.
- The adapter supports both documented authentication styles:
  - `BOOMPAY_AUTH_SCHEME=Bearer` (default)
  - `BOOMPAY_AUTH_SCHEME=X-API-Key`
- The BoomPay API key can be added, replaced, tested, or deleted from the Telegram admin panel. It is encrypted with Fernet before being stored in Redis; plaintext is never written to Git or process-local fallback memory.
- The API base URL and authentication scheme (`Bearer` or `X-API-Key`) can also be changed from the admin panel and are stored in Redis. Custom base URLs must use HTTPS and a public hostname; a trailing `/v1` is normalized away because the client appends `/v1/...` endpoints. The default is `https://api.boompay.shop`.
- Admins can run a read-only catalog preview to validate the live provider response. It does not import products into the customer storefront or create provider orders.
- BoomPay customer prices are rounded to the nearest Egyptian piastre (0.01 EGP) using decimal `ROUND_HALF_UP`; exact half-piastre values round upward. The pricing helper applies this by default.
- Credential entry is restricted to the administrator's private Telegram chat. The bot attempts to delete the incoming message immediately after reading it; do not paste the key into a group or shared chat.
- Encryption derives from `WEBHOOK_SECRET` (must be a strong random value of at least 32 characters). Rotating `WEBHOOK_SECRET` makes the previously encrypted key unreadable; re-enter the provider key after rotation.
- Requests use explicit connect/read timeouts and sanitized error messages.
- Order creation requires a caller-supplied stable `Idempotency-Key`.
- Product parsing rejects unknown catalog shapes and does not assume availability.
- EGP pricing uses `Decimal`; the approved default is nearest Egyptian piastre (0.01 EGP) with `ROUND_HALF_UP`.
- Offline unit tests cover missing credentials, sanitized provider errors, idempotency headers, both auth methods, catalog normalization, and pricing.

## Environment variables

Set these in the deployment platform, not in Git:

| Variable | Required | Purpose |
|---|---:|---|
| `WEBHOOK_SECRET` | Yes | Strong random secret, at least 32 characters; used for webhook validation and deriving the encryption key for the admin-managed BoomPay credential |
| `UPSTASH_REDIS_REST_URL` | Yes for financial operations | Durable shared storage |
| `UPSTASH_REDIS_REST_TOKEN` | Yes for financial operations | Upstash authentication |
| `CRON_SECRET` | Required before scheduled polling | Protects a future polling endpoint |

## Not activated yet

The adapter is intentionally not connected to customer checkout yet. The following gates remain:

1. The EGP rounding policy is confirmed: nearest piastre (0.01 EGP), `ROUND_HALF_UP`.
2. Add the BoomPay API key through the private Telegram admin panel, select the provider's actual authentication scheme, confirm the API base URL, and verify the connection. The defaults are Bearer and `https://api.boompay.shop`.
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
