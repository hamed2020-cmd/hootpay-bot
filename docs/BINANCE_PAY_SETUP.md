# Binance Pay top-ups

## Production configuration

Set only the recipient ID and the existing encryption root secret in Vercel **Production**. Enter the Binance API Key and API Secret through the bot's private admin panel; do not add those two credentials to Vercel or source control. Never share secrets in groups or ordinary chat.

| Variable | Required | Purpose |
|---|---:|---|
| `BINANCE_API_KEY` | No Vercel variable needed | Enter it in the private admin panel: **Admin → Binance Pay Settings → Add / Change API Key**. Stored encrypted in Redis. |
| `BINANCE_API_SECRET` | No Vercel variable needed | Enter it separately in the private admin panel: **Admin → Binance Pay Settings → Add / Change API Secret**. Stored encrypted in Redis. |
| `BOOMPAY_ENCRYPTION_SECRET` | Yes | Existing encryption root secret (at least 32 characters); used with a Binance-specific derived key namespace. Do not rotate it without migrating encrypted records. |
| `BINANCE_PAY_RECIPIENT_ID` | Yes | Public Binance Pay recipient ID. It must match the store's `receiverInfo.accountId` or `receiverInfo.binanceId` in the received Pay history record. This is an account identifier, not an API secret. |

The deployment region is `fra1` in `vercel.json`. The existing catch-all Webhook rewrite to `/api/index` is preserved.

## Admin diagnostics

- `/netcheck`: private admin-only diagnostic. Reports Vercel environment/region/URL, the actual external egress IP, and country/city/ISP estimates from ipapi.co and ipwho.is. A rate-limited or unavailable geo source does not suppress the IP or prevent the other source from being tried.
- **Admin → Binance Pay Settings**: add/change the API Key and API Secret separately, test the connection, or delete both saved credentials. Each value is encrypted with Fernet before Redis storage; the bot attempts to delete the incoming Telegram message immediately after reading it. The credentials are never displayed again.
- `/binancecheck`: private admin-only, read-only call to `GET /sapi/v1/pay/transactions`, covering the last 24 hours and returning the record count. It never credits a wallet.
- Binance Pay history is a high-weight endpoint (UID weight 3000). Customer verification is manually initiated and rate-limited globally and per user; it is not polled automatically.

## Customer flow

1. The customer chooses Binance Pay from the existing top-up screen and enters an EGP wallet-credit amount.
2. The backend requires a confirmed Egyptian EGP wallet, durable Redis, both API credentials, and the configured recipient ID.
3. A fresh USD/EGP reference quote (maximum age five minutes) is captured in the payment request. The USDT amount is rounded up to the next USDT cent so the requested EGP credit is not underpaid. The bot displays the exact USDT amount to transfer and the configured Binance Pay recipient ID. The payment request expires after 24 hours; one open request per user is allowed.
4. The customer submits the Binance Pay `orderId`. The backend searches only the transaction history window covering that request and matches the literal `orderId` field. It never substitutes `transactionId`.
5. The matching record must have the exact expected USDT amount, the expected receiver ID, and a transaction time within the request window. If a record includes a per-transaction status field, it must be a success state. Binance's documented Pay history response identifies the transaction time and receiver information; the presence of the record in the successful history response is used when no separate status field is present.
6. A single Redis Lua script checks the still-open request, wallet eligibility, and a permanent used-order marker, then credits the stored EGP amount and writes the marker atomically. Replays, concurrent attempts, missing data, mismatches, API errors, and Redis errors fail closed.

The Pay history endpoint currently returns at most 100 records per request. If the request window returns 100 records, the bot refuses automatic credit because the result set may be truncated. It also refuses credit if the order ID is absent or ambiguous.

## Important operational notes

- The bot expects the real transaction record to expose `orderId`, as confirmed against the account's prior successful response. If the live response no longer contains that field, the payment is not credited.
- Binance Pay history documents `receiverInfo` (including `accountId` and/or `binanceId`), `transactionTime`, `amount`, `currency`, and `fundsDetail`. The validator requires the transaction's own `currency` to be USDT and matches its direct `amount`; a different asset is rejected even if `fundsDetail` mentions USDT.
- No transfer, withdrawal, trade, or test payment is initiated by this integration.
- The existing Vodafone Cash and Etisalat Cash manual top-up workflows remain unchanged.
- This integration does not change Telegram webhook routes or authentication.
- Unit tests use fabricated records only. Redis integration tests require `REDIS_TEST_URL` pointing to a disposable Redis instance; they do not call Binance or credit production wallets.
