# BoomPay adapter setup and activation gates

## Implemented in this branch

- `boompay_client.py` isolates BoomPay HTTP calls from Telegram handlers.
- The adapter supports both documented authentication styles:
  - `BOOMPAY_AUTH_SCHEME=Bearer` (default)
  - `BOOMPAY_AUTH_SCHEME=X-API-Key`
- The BoomPay API key can be added, replaced, tested, or deleted from the Telegram admin panel. It is encrypted with Fernet before being stored in Redis; plaintext is never written to Git or process-local fallback memory.
- The API base URL and authentication scheme (`Bearer` or `X-API-Key`) can also be changed from the admin panel and are stored in Redis. Custom base URLs must use HTTPS and a public hostname; a trailing `/v1` is normalized away because the client appends `/v1/...` endpoints. The default is `https://api.boompay.shop`.
- The admin connection test now validates and displays the reseller wallet balance in USD using the documented balance response. This is read-only and does not submit or charge a provider order.
- Admins can run a read-only catalog preview, or separately sync the catalog into a dedicated Redis snapshot for the Telegram storefront. The sync includes only products explicitly marked available, with positive stock when stock is supplied, and USD pricing; it refreshes the USD/EGP reference rate and applies the 5% Telegram margin. It does not create provider orders.
- BoomPay customer prices are rounded to the nearest Egyptian piastre (0.01 EGP) using decimal `ROUND_HALF_UP`; exact half-piastre values round upward. The pricing helper applies this by default.
- Credential entry is restricted to the administrator's private Telegram chat. The bot attempts to delete the incoming message immediately after reading it; do not paste the key into a group or shared chat.
- BoomPay credential and customer/delivery encryption derives from `BOOMPAY_ENCRYPTION_SECRET` (must be a strong random value of at least 32 characters). This is separate from `TELEGRAM_WEBHOOK_SECRET`. Rotating `BOOMPAY_ENCRYPTION_SECRET` makes the previously encrypted provider key, customer input, and stored BoomPay delivery data unreadable; re-enter the provider key after rotation. Existing encrypted customer-input and delivery records cannot be decrypted with the new secret.
- Requests use explicit connect/read timeouts and sanitized error messages.
- Every newly reserved Telegram BoomPay order now receives a deterministic provider `Idempotency-Key` derived from its immutable Hoot Pay order ID and persists it in the same atomic Redis reservation as `provider_submission_state=not_submitted`. The key is prepared before any future provider POST so retries can reuse it; the current storefront remains Manual and does not submit provider orders.
- Order creation validates the documented `product_id` + positive integer `quantity` contract, and permits either supplier `input` or local/manual `customer_data` (not both). A caller-supplied stable `Idempotency-Key` is mandatory.
- Network timeouts and HTTP 5xx responses during `POST /v1/orders` raise a distinct `BoomPayUncertainResult`: the provider may have accepted the order, so callers must never generate a replacement key or create a second Hoot Pay order. The only safe retry uses the same persisted idempotency key; the supplied provider docs do not document lookup by idempotency key.
- The adapter recognizes documented provider conflict codes (including `IDEMPOTENCY_IN_PROGRESS`) without exposing provider response bodies or credentials.
- Order response normalization requires a public `code` and `status`; the documented states are classified as pending (`QUEUED`, `PAID_PENDING_DELIVERY`, `MANUAL_PENDING`, `AWAITING_ACTIVATION_INFO`), success (`COMPLETED`), and failure (`FAILED`, `CANCELLED`). `SUPPORT_REQUIRED` remains unresolved/unknown and is not automatically refunded; it requires manual review. Unknown future states remain unknown and must not be treated as success or failure.
- Product parsing accepts the catalog's `id` (or `product_id`) identifier and preserves `delivery_type`, `input_key`, `required_fields`, and nullable `stock`; it rejects unknown catalog shapes and does not assume availability.
- `extract_balance_usd` validates the reseller wallet balance as a non-negative USD amount. `build_order_payload` builds the documented supplier `input` or local/manual `customer_data` shape and rejects missing required customer fields before submission.
- EGP pricing uses `Decimal`; the approved default is nearest Egyptian piastre (0.01 EGP) with `ROUND_HALF_UP`. Telegram storefront margin is 5%; the 3% Hoot Pay API margin helper exists, but API customer checkout is not implemented yet.
- Offline unit tests cover missing credentials, sanitized provider errors, idempotency headers, both auth methods, catalog normalization, and pricing.

## Environment variables

Set these in the deployment platform, not in Git:

| Variable | Required | Purpose |
|---|---:|---|
| `BOOMPAY_ENCRYPTION_SECRET` | Yes for BoomPay credential/customer-data encryption | Strong random secret, at least 32 characters; derives the Fernet key used for the encrypted provider credential, customer input, and delivery data |
| `UPSTASH_REDIS_REST_URL` | Yes for financial operations | Durable shared storage |
| `UPSTASH_REDIS_REST_TOKEN` | Yes for financial operations | Upstash authentication |
| `CRON_SECRET` | No for QStash | Legacy protection for the older worker and poll endpoints only |

## Not activated yet

The Telegram Manual storefront is implemented on this feature branch: admins sync the provider catalog, customers reserve the EGP price from their Hoot Pay balance, and admins manually fulfill or reject each order. Manual fulfillment does not call `POST /v1/orders`; completed delivery data is encrypted in Redis. When a product declares `required_fields` or a supplier `input_key`, Telegram checkout collects those values before reserving the customer's balance. Values are encrypted with Fernet before storage on the pending order and are decrypted only in the private admin fulfillment flow. If collection, encryption, catalog revalidation, or Redis reservation fails, no customer balance is reserved. This branch is not deployed to Production. The following gates remain:

1. Add the BoomPay API key through the private Telegram admin panel, select the provider's actual authentication scheme, confirm the API base URL, and verify the read-only connection. The defaults are Bearer and `https://api.boompay.shop`.
2. Verify the live provider catalog and exact response schema against the reseller account.
3. Verify the live reseller account, catalog response, exchange-rate service, and the complete Manual Telegram order/refund lifecycle with durable Redis.
4. Add the Hoot Pay customer API order endpoints and authentication/ledger integration before offering the 3% API-channel price to API customers; currently the 3% margin helper exists, but customer API checkout is not implemented.
5. Verify the provider wallet is funded before any future Automatic activation.
6. Complete end-to-end integration verification of automatic submission, idempotency recovery, status polling, delivery ownership, and exactly-once refunds. Automatic remains hard-locked to Manual; this is not an activation instruction.
7. Obtain BoomPay's documented `AWAITING_ACTIVATION_INFO` follow-up operation/schema before implementing it; the supplied docs do not identify an endpoint or request body for submitting activation details.
8. Verify the Vercel deployment target and live QStash delivery. Checkout now invokes the initial QStash trigger after a successful reservation; the trigger uses a stable per-order deduplication ID and is skipped while the effective fulfillment mode remains Manual. A live signed delivery still requires external verification.
9. Complete integration tests with a provider test product/account before production activation.

## Preview-only read-only BoomPay diagnostics

The authenticated `POST /internal/boompay/diagnostics` endpoint performs GET-only checks for the provider balance and product catalog. It does not create orders, settle customer balances, or read/write Redis. For an isolated Vercel Preview deployment, configure these variables in the Preview environment only:

- `CRON_SECRET`: a random secret of at least 32 characters, used as the endpoint's Bearer authorization.
- `BOOMPAY_DIAGNOSTICS_API_KEY`: a dedicated BoomPay API credential intended for diagnostics/testing; do not reuse a production credential unless the provider explicitly confirms it is safe for read-only use.
- `BOOMPAY_AUTH_SCHEME`: optional, `Bearer` (default) or `X-API-Key`, matching the provider credential type.
- `BOOMPAY_API_BASE_URL`: optional, defaults to the official API base URL.

The endpoint reads the diagnostics credential directly from its Preview environment and never falls back to the Redis-stored production key. Do not add these Preview-only variables to Production. The endpoint's read-only behavior does not itself guarantee that the provider credential is restricted to read-only permissions; use a provider-issued restricted/test credential where available.

## Admin readiness diagnostics

- The BoomPay admin panel includes a read-only readiness report for durable Redis storage, encryption configuration, the encrypted provider key, and `CRON_SECRET` length.
- The recurring QStash watchdog schedule, provider wallet funding, the live order/delivery/refund lifecycle, and the provider's activation-info follow-up schema remain incomplete or require external verification. The bot does not guess these states.
- The report never displays secrets and never changes the effective fulfillment mode. QStash configuration is checked from environment-variable presence and URL shape only; it does not prove live delivery. Automatic remains hard-locked to Manual regardless of the diagnostic results.
## Serverless worker with Upstash QStash (no always-on service)

The persistent worker container is no longer required. The supported serverless path uses QStash to deliver signed HTTP requests to the existing Vercel Flask app:

- Endpoint: `POST /internal/boompay/qstash-worker`.
- The endpoint can schedule delayed follow-up tasks while eligible automatic work remains. Checkout now calls `start_boompay_qstash_for_order(order)` only after an atomic reservation succeeds. That trigger publishes a stable, per-order initial QStash message only if the effective mode is Automatic; the effective mode remains hard-locked to Manual, so current customer reservations do not publish automatic work. Unit tests cover both the Manual no-publish guard and the stable initial deduplication ID. A signed QStash delivery to this route was verified on 2026-12-20 and returned HTTP 200; this verifies the configured delivery path, not a BoomPay provider-order lifecycle.
- Default follow-up delay is 10 seconds; configure `BOOMPAY_QSTASH_DELAY_SECONDS` from 5 to 300 seconds. The Redis per-order poll claim still enforces its five-second minimum and prevents overlapping polls.
- Each delivery is authenticated by verifying the QStash HS256 signature against both current and next signing keys, the exact configured destination URL, expiry/not-before claims, and SHA-256 of the raw request body.
- Configure one recurring QStash watchdog schedule to POST `{"task":"recovery"}` to the same worker URL every 5 minutes (`Upstash-Cron: */5 * * * *`, stable schedule ID such as `hootpay-boompay-recovery`, retries 3). This one-shot recovery tick scans durable pending orders and runs the normal worker once, but deliberately does not spawn another delayed chain. It recovers an initial publish that was missed or failed; the normal per-order QStash chain remains responsible for faster polling. The schedule is an external QStash resource and must be created and verified in the QStash Console; code deployment alone does not create it. In Manual mode, the worker remains a no-op.
- Successor messages use QStash deduplication IDs derived from the incoming message ID, so QStash retries do not create multiple follow-up chains.
- The chain stops automatically when no eligible `not_submitted`, `uncertain`, `submitting`, or accepted provider orders remain, or whenever the effective fulfillment mode is Manual. A stale `submitting` reservation is revisited after its 90-second claim lease expires, reusing the same persisted provider idempotency key.
- The existing global Automatic mode remains hard-locked to Manual. The QStash integration does not unlock it or enable provider purchases.

Add these environment variables to the Vercel project (never commit their values):

| Variable | Required | Purpose |
|---|---:|---|
| `QSTASH_TOKEN` | Yes | QStash publish API token |
| `QSTASH_CURRENT_SIGNING_KEY` | Yes | Current QStash request-verification key |
| `QSTASH_NEXT_SIGNING_KEY` | Yes | Next QStash request-verification key; supports key rotation |
| `QSTASH_WORKER_URL` | Yes | Exact public HTTPS URL ending in `/internal/boompay/qstash-worker` |
| `BOOMPAY_QSTASH_DELAY_SECONDS` | No | Follow-up delay, default 10; allowed range 5–300 seconds |

Get the token and both signing keys from the Upstash QStash Console. Set `QSTASH_WORKER_URL` to the deployed Vercel domain and exact route. The code readiness check reports QStash configured only when all four required values are present and the URL passes HTTPS/path validation.

QStash is pay-per-message. A 10-second active chain can create up to 8,640 scheduled deliveries per day for one continuously pending chain, before retries; choose a longer delay if the provider's service level allows it. No always-on worker, Docker host, or extra server is needed. The legacy `CRON_SECRET`-protected HTTP endpoints remain for compatibility, but the always-on runner script and Docker deployment files have been removed. They are not used by this QStash path.

## Operating safety

- Manual Telegram storefront is available in this feature branch only; it is not live until a deployment is explicitly approved.
- Manual fulfillment is the only implemented customer checkout mode and must not call `POST /v1/orders`.
- BoomPay checkout, customer-input collection, and admin fulfillment are restricted to private Telegram chats. Group messages are not accepted for these flows.
- If encrypted customer input or delivery data cannot be decrypted (for example, after an incorrect `BOOMPAY_ENCRYPTION_SECRET` rotation), the customer's order history displays a clear support warning instead of silently hiding the delivery or presenting it as an empty result.
- Automatic fulfillment must remain disabled until every activation gate above is verified.
- If Redis is unavailable, new financial orders must fail closed; process-local memory is not an acceptable balance ledger.
- A successful Vercel build is not evidence that real Telegram, Redis, or BoomPay financial flows have passed integration testing.

## Supplier input metadata validation

Supplier products must declare one valid `input_key`; if `required_fields` is present, it must identify exactly that same field. Missing or conflicting metadata is rejected before a customer's balance is reserved. Hoot Pay does not guess supplier input semantics.
## Global fulfillment mode guard

- The admin settings screen explicitly displays the global effective mode as **Manual** and explains that Automatic is locked.
- The effective mode fails closed to Manual if Redis is unavailable, the setting is missing/invalid, or a legacy/stale value says Automatic.
- The admin callback does not change the setting; it explains why Automatic is unavailable. This is deliberate: a UI toggle must never activate a provider POST path before durable submission claims, timeout recovery, polling, delivery ownership, and exactly-once refunds are implemented and tested.
- The mode helper accepts only a persisted Manual value. A future Automatic activation must be a separate, audited change after all safety gates pass; it must not be enabled by manually editing Redis or setting an environment flag.
## Durable provider-submission state (guarded, not activated)

- Each reserved order already stores a deterministic provider Idempotency-Key before any possible provider POST.
- A Redis Lua transition now atomically claims an order for submission, increments its attempt count, and records its start time. A concurrent claim is rejected; a stale submitting lease can be reclaimed only after 90 seconds and must reuse the exact persisted key.
- Ambiguous outcomes can be marked uncertain; a validated provider response can be recorded as accepted with its provider order code and status. Repeating the same accepted result is idempotent; a conflicting provider code is rejected.
- The claim helper is deliberately gated by the effective global mode. Since Automatic remains locked to Manual in this branch, the claim cannot currently authorize a provider POST. These helpers do not themselves send requests, poll, or settle/refund customer orders.
- Do not infer a provider order code from a timeout. The supplied API documentation does not define lookup by idempotency key, so an uncertain order must retain its original key and be reconciled only through a documented provider operation.
## Provider status polling endpoint

- A protected POST endpoint is available at /internal/boompay/poll. It requires CRON_SECRET to be set to a random secret of at least 32 characters and the exact Authorization: Bearer header. It is disabled with HTTP 503 when the secret is absent/too short and rejects invalid credentials with HTTP 403.
- Polling considers only orders whose durable submission state is accepted and which have a provider order code. It uses GET /v1/orders/{code}; it never submits a provider order.
- A per-order Redis Lua claim enforces a minimum five-second interval and prevents overlapping poll workers from checking the same order simultaneously.
- Pending and unknown provider states remain pending. COMPLETED is settled only when delivery data is present; missing delivery is left unresolved for support instead of falsely completing. FAILED and CANCELLED use the existing atomic rejection/refund operation, which is idempotent. SUPPORT_REQUIRED remains unresolved for manual review and is never automatically refunded. Because accepted provider orders may be settled only against provider-confirmed COMPLETED/FAILED/CANCELLED states, the admin rejection button cannot refund a SUPPORT_REQUIRED order; resolve it with BoomPay first and wait for a documented terminal status.
- An external scheduler/worker must call the endpoint at the provider's recommended cadence. Do not rely on a once-per-minute Vercel Cron schedule for a five-second polling requirement. No scheduler is configured by this code change.
- AWAITING_ACTIVATION_INFO remains pending because the supplied provider documentation does not define the follow-up endpoint or request schema.
## Guarded automatic submission dispatcher

- A provider submission dispatcher now builds the documented supplier input or local customer_data payload from the encrypted customer fields, then submits with the exact persisted provider Idempotency-Key.
- Customer-data decryption or payload validation failures mark the attempt blocked before any provider request. Missing provider credentials also block before submission.
- Network ambiguity, provider conflicts, malformed accepted responses, and other provider errors retain the same key and move the attempt to uncertain. The dispatcher never generates a replacement key.
- The dispatcher is not currently reachable from a customer checkout or worker route, and the global effective mode remains hard-locked to Manual. Therefore this code cannot currently issue POST /v1/orders. A future activation still requires a reviewed worker trigger, durable recovery behavior, and integration testing.
- Unknown provider statuses are preserved with the provider code; polling classifies them as unknown and never treats them as success or failure.
## Protected automatic worker trigger

- A second protected POST endpoint, /internal/boompay/worker, accepts the same CRON_SECRET bearer authentication and runs the automatic submission dispatcher plus status polling.
- The worker is an explicit no-op while the effective global mode is Manual: it does not submit orders and does not poll provider orders in that mode.
- When an automatic mode is eventually approved and implemented, the worker considers not_submitted, uncertain, and submitting orders. Submission claims are atomic; an in-flight claim has a 90-second lease, and stale submitting reservations are revisited after that lease expires. Uncertain retries wait at least 30 seconds and reuse the persisted idempotency key.
- No scheduler is configured. A worker capable of the required few-second cadence must be configured separately after testing. This code change does not enable Automatic or Production.
