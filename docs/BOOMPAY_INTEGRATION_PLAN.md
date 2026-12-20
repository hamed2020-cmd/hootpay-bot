# BoomPay Integration — Technical Review and Implementation Plan

Status: BoomPay admin configuration, cached catalog, customer storefront, Manual-only order reservation, admin fulfillment/rejection, and exactly-once refund flow are implemented on `feature/boompay-catalog-fixes`. Automatic provider order submission remains disabled. Production has not been deployed.

## Approved business settings

- Telegram / ordinary Hoot Pay customer margin: **5%**.
- Hoot Pay API customer margin: **3%**.
- Currency policy: automatic USD → EGP rate lookup ("live" selection).
- Catalog: **BoomPay products only** for the customer storefront.
- Production branch `main` must remain untouched. Work is isolated on `feature/boompay-catalog-fixes`.

## Repository review

Repository: `hamed2020-cmd/hootpay-bot`

Relevant files on `main` at review time:

- `api/index.py`: 610-line Flask Telegram webhook app; Vercel rewrite sends requests to `/api/index`. This is the likely active application entry point for the Vercel deployment.
- `flask_app.py`: separate/older Flask implementation with in-memory `users` and hard-coded sample products. It does not share the Redis data model in `api/index.py`.
- `vercel.json`: rewrites all paths to `/api/index`; API routes must therefore be added to the Flask app in `api/index.py` and tested against this routing.
- `requirements.txt`: Flask, requests, pyTelegramBotAPI, upstash-redis.
- `Procfile` is a **directory** containing `flask_app.py` (`web: gunicorn flask_app:app`), not a root-level Procfile. Confirm the actual hosting target before changing deployment configuration.

Existing data model in `api/index.py`:

- Users are stored as `hootpay:user:{uid}` with `topup`, `earnings`, `held`, and `orders`.
- Products are stored in `hootpay:products`.
- Pending Telegram purchases are stored in `hootpay:pending_orders` and currently require manual admin confirmation.
- Redis access falls back to process-local `MEM` when Redis is missing or fails. This is unsafe for balances and orders because serverless instances do not share durable memory.
- Existing local products and the current manual-confirmation purchase flow are not suitable as the source of truth for supplier-backed BoomPay orders.

## Existing user-to-user account marketplace — separate subsystem

Hoot Pay already has a marketplace flow in which a user submits an account listing, an admin reviews and approves/rejects it, and an approved listing is published in the store. When another customer buys that listing and the admin confirms successful delivery, the seller's proceeds are credited to the seller's existing `earnings` balance, which is the balance used by the current withdrawal flow.

The marketplace commission is **configurable by an admin from the admin panel**, with an initial/default value of **10%**.

### Marketplace commission rules

- Store one global marketplace commission percentage, not a separate rate per listing.
- Default to **10%** when the setting has never been configured. Persist the setting in durable storage; only an authorized admin may change it. Record changes in an audit log with admin identity and timestamp.
- Validate the configured percentage (0% through 100%, with a clearly defined precision) and reject invalid values.
- The listing price is the buyer's total price; the commission is deducted from that price, not added on top.
- On confirmed successful sale only, calculate the commission from the sale price and credit the seller's net proceeds to the seller's **existing `earnings` / available-for-withdrawal balance**. Do not create a new seller balance or change the existing withdrawal workflow.
- Credit the platform commission to a separate Hoot Pay marketplace revenue ledger/accounting record.
- Example at the initial 10% rate: for a 100 EGP sale, credit 90 EGP to the seller's existing available-withdrawal balance and record 10 EGP as Hoot Pay marketplace commission.
- Snapshot the commission percentage, gross sale price, commission amount, and seller net amount on the order when the sale is finalized. Later admin rate changes must affect future sales only and must never recalculate an existing sale.
- Do not credit either seller proceeds or platform commission while an order is merely pending. If the order is rejected or fails, refund/release the buyer's reserved amount exactly once; the seller receives nothing and no commission is earned.
- Settlement must be atomic/idempotent (exactly once), with a durable ledger/audit trail preventing duplicate seller credits or duplicate commission entries. Use decimal-safe/minor-unit money arithmetic, not binary floats.
- This marketplace commission applies **only** to sales of user-listed accounts in the internal Hoot Pay marketplace. It must not affect BoomPay catalog purchases, BoomPay provider costs/margins, or Hoot Pay API customer pricing.
- The BoomPay global Manual/Automatic fulfillment switch must not alter marketplace listing review, sales, seller credits, or withdrawals.

Important existing-code review finding: the current marketplace sale-confirmation path credits the seller with the **entire gross sale price**; no platform commission calculation was found. The implementation must replace that credit with the net amount while preserving the existing `earnings` balance and withdrawal behavior.

## BoomPay API contract received from the user

Base URL: `https://api.boompay.shop`

Authentication supported by the provider: Bearer token or `X-API-Key`.

Relevant endpoints:

- `GET /v1/products` — catalog, USD prices, availability, fulfillment, delivery type, required fields, stock.
- `GET /v1/balance` — reseller wallet balance in USD.
- `POST /v1/orders` — create order; requires an `Idempotency-Key` header. Supports product ID, quantity, supplier `input`, or `customer_data` for local/manual products.
- `GET /v1/orders` — list this API client's orders.
- `GET /v1/orders/{code}` — authenticated order status and delivery when completed.
- `POST /v1/points/redeem` — optional loyalty redemption; not required for the initial integration.

The provider wallet is separate from Hoot Pay customer wallets. The provider documentation does not expose a wallet top-up endpoint.

## Proposed architecture

### 1. Provider adapter

Create a small BoomPay client module rather than placing provider HTTP calls throughout Telegram handlers. It should:

- Read the provider credential only from `BOOMPAY_API_KEY` (environment variable).
- Set explicit request timeouts and validate HTTP status and JSON response shapes.
- Never log authorization headers, API keys, or delivered credentials.
- Normalize products and order states into Hoot Pay's internal format.
- Distinguish supplier-backed products from local/manual-data products.
- Treat 401, 402, 404, 409, timeouts, and 5xx responses as distinct outcomes.

### 2. Catalog

Since the approved storefront is BoomPay-only:

- Sync the provider catalog into a dedicated Redis key/namespace; do not mix provider IDs with the old locally-created product IDs.
- Preserve the provider product ID as an immutable external identifier.
- Display only products where `available=true`; apply stock checks when stock is provided.
- Keep provider USD price and currency as the source price; do not overwrite it with the customer sale price.
- Do not decrement a locally cached stock counter as if it were authoritative. Re-check provider availability at order creation.

### 3. FX conversion and customer prices

Proposed automatic rate source: Frankfurter v2, single-pair endpoint:

`GET https://api.frankfurter.dev/v2/rate/usd/egp`

It requires no API key and returns a rate plus its observation date. Its rates are published reference rates that update when contributing sources publish; they are **not tick-by-tick trading quotes**. This distinction must be visible in the admin configuration/status.

Calculation:

- Base EGP cost = provider USD price × latest USD/EGP rate.
- Ordinary customer sale price = base EGP cost × 1.05.
- Hoot Pay API customer sale price = base EGP cost × 1.03.
- Use decimal-safe arithmetic (integer piastres / Decimal), never binary float for money.
- Store the exact FX rate, rate date, provider price, applied margin, and final charged amount on every order for auditability.
- Cache the rate with a timestamp. If the FX service is unavailable, only use a cached rate within a strict configured maximum age; otherwise pause new purchases rather than inventing or silently using a stale rate.
- Final customer prices are rounded to the nearest Egyptian piastre (0.01 EGP) using decimal `ROUND_HALF_UP` (half a piastre rounds upward). This is the default in `calculate_customer_price`; no binary-float arithmetic is used.

### 4. Hoot Pay API for Hoot Pay customers

Provide a separate authenticated API surface for Hoot Pay clients, independent of BoomPay credentials. Each Hoot Pay API customer should have:

- A unique API key generated by Hoot Pay; show the raw key only at creation/rotation.
- A stored hash of the API key, never the raw key.
- Enable/disable and rotate/revoke controls.
- Per-customer margin override support later, while defaults remain 5% for Telegram customers and 3% for API customers.
- Per-customer order history and a durable wallet/ledger.
- Request throttling, input validation, ownership checks, and idempotency for order creation.

Do not forward BoomPay's reseller key or provider account balance to Hoot Pay customers.

### 5. Order lifecycle and accounting

Suggested lifecycle:

`created → provider_pending → completed`

or

`created → provider_pending → failed/cancelled`

- Reserve the customer's Hoot Pay amount before submitting the provider order.
- Use one stable idempotency key per logical order and persist it before making the provider request.
- On provider acceptance, store the BoomPay public order code and show the customer a pending state.
- Poll `GET /v1/orders/{code}` until a terminal state; only release delivery data to the order owner after successful completion.
- On confirmed failure, refund the reserved amount exactly once.
- Persist provider cost, customer charge, margin, FX snapshot, provider order code, status, and timestamps.
- Use atomic Redis operations / a durable ledger for reserve, settle, and refund. Never perform a financial transaction through the current `MEM` fallback.

BoomPay's supplied OpenAPI does not document a provider webhook. Automatic delivery notifications therefore use protected polling dispatched by Upstash QStash to the Vercel serverless endpoint; no always-on worker host is required.

## Required environment variables

- `BOOMPAY_API_KEY` — BoomPay reseller API credential.
- `FX_RATE_API_BASE` — optional override for the FX provider base URL; default can be the Frankfurter v2 endpoint.
- `QSTASH_TOKEN`, `QSTASH_CURRENT_SIGNING_KEY`, `QSTASH_NEXT_SIGNING_KEY`, and `QSTASH_WORKER_URL` — publish delayed tasks and verify signed QStash deliveries. `CRON_SECRET` is retained only for legacy endpoints.
- Existing `UPSTASH_REDIS_REST_URL` and `UPSTASH_REDIS_REST_TOKEN` must be configured and healthy for financial operations.

Never put any of these secrets in source code, commits, issues, or chat messages. Add them through the deployment platform's environment-variable settings.

## Remaining gates before production activation

The core Manual Telegram storefront, durable reservation/refund path, provider adapter, customer-input encryption, and automated unit-test coverage are implemented on `feature/boompay-catalog-fixes`. The remaining gates are operational or provider-dependent:

1. Configure the reseller API credential securely in the private admin flow, confirm the provider's actual authentication scheme, and run the read-only connection test.
2. Verify the live catalog schema, availability/stock fields, reseller account, and exchange-rate service against the real account.
3. Run the complete Manual Telegram order, admin fulfillment, delivery retrieval, and rejection/refund lifecycle against the configured durable Redis account without using real customer funds.
4. The Vercel Preview deployment and a signed QStash delivery to `/internal/boompay/qstash-worker` were verified on 2026-12-20 (HTTP 200). The recurring five-minute QStash watchdog schedule remains to be created and verified externally. The initial per-order publish trigger is wired after successful reservation with a stable deduplication ID and is intentionally a no-op while the effective mode remains hard-locked to Manual.
5. Obtain a documented BoomPay test product/account and complete a safe provider sandbox lifecycle test before any automatic activation.
6. Obtain BoomPay's documented `AWAITING_ACTIVATION_INFO` follow-up endpoint and request schema; do not implement this state by guessing.
7. Verify the reseller wallet is funded before any future Automatic activation. Automatic remains hard-locked to Manual.

The 3% Hoot Pay API margin helper exists, but authenticated API customer checkout and its wallet/ledger integration are not implemented. Do not advertise the API-channel price as an available checkout path.

## Initial review conclusion

The BoomPay API is sufficient for catalog, balance, order creation, order status, and delivery retrieval. The key implementation risks are not missing provider endpoints; they are the existing non-atomic/in-memory fallback, the split legacy/current Flask apps, the USD-to-EGP rate freshness/rounding policy, and the absence of a provider webhook. The first code changes should establish durable accounting and provider isolation before enabling customer purchases.

## Global fulfillment mode — clarified operating model

This section supersedes any earlier wording that implied the initial manual mode should submit orders to BoomPay after an admin approval.

The fulfillment mode is **one global store setting**, controlled only from the Hoot Pay admin panel. It applies to every BoomPay product; there is no per-product mode in the initial implementation.

### Initial mode: Manual (default)

Hoot Pay starts in **Manual** mode because the operator does not initially maintain prepaid liquidity in the BoomPay reseller wallet.

1. A customer places an order in Hoot Pay.
2. Hoot Pay validates the product and customer balance, then reserves the customer's sale amount in the Hoot Pay ledger.
3. The order is recorded as awaiting operator fulfillment and appears in the admin panel.
4. The operator places the corresponding order with BoomPay manually, outside the automated Hoot Pay-to-BoomPay order-creation flow.
5. The operator records the outcome in Hoot Pay. On successful fulfillment, the operator marks the order completed and enters/attaches the delivery result where applicable. If the operator cannot fulfill it, the order is rejected/failed and the customer's reservation is released/refunded exactly once.

In Manual mode, Hoot Pay **must not call POST /v1/orders automatically**. Customer checkout and fulfillment data entry are restricted to private Telegram chats; delivery decryption failures must be surfaced to the order owner as an explicit support warning. The order must remain clearly distinguishable from a provider-submitted order; do not fabricate a BoomPay order code or provider status.

### Future mode: Automatic

Automatic is a future capability only; it is **not currently switchable from the admin panel or Redis**. The effective mode is hard-locked to Manual in this branch. Even after the wallet is funded, a separate reviewed activation change is required after all operational and provider lifecycle gates have been verified. Do not interpret the readiness screen or the presence of worker code as permission to enable provider purchases.

1. New customer orders are validated and their Hoot Pay amount is reserved.
2. Hoot Pay submits the order to BoomPay using the provider adapter and a persisted, stable idempotency key.
3. Hoot Pay stores the returned provider order code and tracks the provider lifecycle through status polling.
4. Delivery is released to the correct customer only after confirmed completion. Confirmed provider failure triggers an exactly-once refund.

Automatic means automatic submission and tracking; it does not guarantee instant fulfillment. Supplier-backed BoomPay orders may remain pending with the provider.

### Mode persistence and safe switching

- Persist the global mode in Redis/durable storage; never rely on process memory.
- Default to Manual if the setting is absent, unreadable, or storage is unhealthy.
- Only an authorized admin can change the setting. Record the admin identity and timestamp in an audit log.
- Store a mode snapshot on each order at creation. Switching the global mode affects **new orders only**; it must not silently change the fulfillment path of existing orders.
- Do not allow a switch to Automatic until provider credentials, provider wallet funding, FX availability, durable storage, idempotency, polling, delivery, and refund tests have been verified.
- If durable storage is unavailable, disable new financial orders rather than falling back to process-local memory.
## Polling and settlement stage

- The feature branch includes a QStash-signature-protected POST /internal/boompay/qstash-worker endpoint; QStash schedules delayed follow-up calls while automatic provider orders remain active.
- It polls only accepted provider orders with a stored provider order code, uses a per-order Redis claim with a minimum five-second interval, and never creates provider orders.
- COMPLETED requires delivery data before settlement; FAILED/CANCELLED use the existing atomic refund path. SUPPORT_REQUIRED and unknown/pending states do not settle automatically and require manual review.
- Checkout invokes the initial QStash trigger after a successful reservation, and the QStash endpoint invokes the existing guarded worker, verifies the signed raw body and exact destination, and deduplicates successor messages. The initial trigger has a stable per-order deduplication ID and is skipped in Manual mode. A signed delivery to the deployed Preview route returned HTTP 200 on 2026-12-20. The recurring watchdog schedule has not yet been created or verified. Automatic remains locked to Manual.
- AWAITING_ACTIVATION_INFO remains blocked until BoomPay supplies its follow-up endpoint and schema.
## Automatic submission dispatcher stage

- The guarded dispatcher now prepares provider payloads from encrypted customer data and uses the order's persisted Idempotency-Key for POST /v1/orders.
- Preflight/decryption/metadata failures are marked blocked before network I/O. Ambiguous network/provider results are marked uncertain and retain the original key.
- Unknown provider statuses are persisted without being treated as success/failure.
- The dispatcher remains disconnected from customer checkout and external workers; the global effective mode is hard-locked to Manual, so no live provider POST is currently possible. A worker trigger and full integration tests remain before activation.
## Serverless scheduling with Upstash QStash

- Replaced the always-on runner/container approach with QStash delayed HTTP messages delivered directly to Vercel.
- QStash request verification checks the HS256 signature against current and next signing keys, issuer, exact destination URL, expiration/not-before, and the raw request-body digest.
- The worker schedules a deduplicated follow-up only while eligible automatic orders remain. The default delay is 10 seconds (configurable from 5 to 300 seconds); the chain stops when no eligible work remains or effective mode is Manual. Stale `submitting` reservations are revisited after the 90-second claim lease expires, reusing the same persisted provider idempotency key.
- Removed the persistent worker script, Docker deployment files, and their CI tests/build step. CI now compiles the app and runs unit tests only.
- Admin readiness checks the presence and shape of QStash environment configuration but cannot prove that the recurring watchdog schedule exists. A signed delivery to the Preview route was verified on 2026-12-20; the recurring schedule remains an external pending task. Automatic remains hard-locked to Manual.

## Protected worker trigger

- Added POST /internal/boompay/qstash-worker, protected by QStash request signatures, to coordinate automatic submissions and provider polling.
- The worker is an explicit no-op in Manual mode. When the global Automatic gate is open, it considers not_submitted, uncertain, stale submitting, and accepted orders; stale submitting reservations are eligible again after the 90-second claim lease expires.
- In-flight submissions use atomic claims and a 90-second lease; uncertain retries are delayed at least 30 seconds and reuse the exact persisted idempotency key.
- QStash credentials and the exact worker URL are configured, and a signed delivery to the Preview route returned HTTP 200 on 2026-12-20. The recurring watchdog schedule is not yet configured. Automatic remains locked until the separate provider lifecycle and financial-safety gates are reviewed.
