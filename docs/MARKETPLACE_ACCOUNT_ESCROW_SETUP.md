# User account marketplace escrow setup

This checklist is for the 24-hour hold on user-listed account sales. It is separate from BoomPay's Manual/Automatic fulfillment setting. Account sales remain blocked unless the encryption and signed QStash worker configuration are valid.

## Required Vercel environment variables

Configure these on the Vercel project that serves the Telegram webhook. Use the Production environment for the production bot; use Preview only when testing against a separate preview deployment and isolated test data.

| Variable | Purpose | Requirement |
|---|---|---|
| `UPSTASH_REDIS_REST_URL` | Durable Redis database | URL for the bot's persistent Upstash Redis database |
| `UPSTASH_REDIS_REST_TOKEN` | Redis authentication | Matching token for that database |
| `BOOMPAY_ENCRYPTION_SECRET` | Encrypts seller credentials and BoomPay settings | Secret string at least 32 characters; preserve it across deployments |
| `QSTASH_TOKEN` | Publish delayed escrow jobs | Token from the Upstash QStash project |
| `QSTASH_CURRENT_SIGNING_KEY` | Verify QStash messages | Current signing key from QStash |
| `QSTASH_NEXT_SIGNING_KEY` | Verify key rotation | Next signing key from QStash |
| `QSTASH_WORKER_URL` | Exact signed-message destination | `https://YOUR-PRODUCTION-DOMAIN/internal/boompay/qstash-worker` |

The worker URL must be HTTPS, have no query string or fragment, and use exactly the `/internal/boompay/qstash-worker` path. Do not include a trailing path segment. The configured destination must match the URL QStash signs in its message.

The existing `BOT_TOKEN`, `ADMIN_ID`, and Telegram webhook configuration must also remain valid for normal bot operation.

## Important encryption-key warning

Do not rotate or replace `BOOMPAY_ENCRYPTION_SECRET` casually. Seller credentials are encrypted with a key derived from this value. Changing it without a planned migration makes credentials in seller states, pending reviews, and approved account listings unreadable. Keep a secure backup of the exact secret; never put it in source control, a ticket, or a chat message.

## Safe setup sequence

1. Create or open the Upstash Redis database already used by this bot. Confirm that its REST URL and token are the matching pair.
2. Open the Upstash QStash project. Copy its publish token and both signing keys into the matching Vercel environment variables. Never paste their values into GitHub or Telegram.
3. Set `QSTASH_WORKER_URL` to the canonical HTTPS domain of the deployment that receives the Telegram webhook, followed by `/internal/boompay/qstash-worker`.
4. Set `BOOMPAY_ENCRYPTION_SECRET` to the existing stable encryption secret. If this is a new installation, generate a strong random secret of at least 32 characters and back it up securely.
5. Redeploy the intended Vercel environment so the function receives the variables.
6. Verify the deployed worker endpoint and QStash signature configuration using a non-financial test message in a staging environment. Confirm a valid signed message is accepted and an invalid signature is rejected.
7. Perform an end-to-end test with isolated test wallets and a test account: verify that purchase holds the buyer amount, credentials appear only in the buyer's private My Orders view, no seller earnings are released before 24 hours, a dispute blocks release, admin refund returns the buyer amount without restocking exposed credentials, and an undisputed order releases seller net earnings after the original deadline.
8. Only after all checks pass should the administrator approve real account listings.

## Fail-closed behavior

- New account listings cannot be approved when the QStash configuration is missing or malformed.
- Account checkout cannot reserve a buyer balance unless the credentials decrypt and QStash is configured.
- A QStash timeout or uncertain publish result does not trigger an early seller payout. The order remains held for review/retry.
- The Redis settlement script independently checks the original escrow deadline and state; the worker alone cannot release funds early.
- A disputed order is not automatically paid. Admin resolution either resumes the original 24-hour deadline or refunds the buyer.
- If the worker cannot be reached or a delayed message is not accepted, the order must remain held; do not manually pay the seller until the order state and ledger are reconciled.

## Before enabling production sales

The repository tests validate the code paths, including Redis settlement and signed-message verification. They do not prove that Vercel has the correct secrets, that the production domain is reachable from QStash, or that the live Upstash project is configured correctly. Those checks must be completed against the actual deployment before the first real sale.
