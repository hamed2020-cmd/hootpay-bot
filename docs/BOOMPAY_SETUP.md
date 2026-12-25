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
- The admin's **Sync catalog** action refreshes the USD/EGP reference rate and the BoomPay catalog together. After a successful manual sync, the app creates or updates one stable QStash schedule (`hootpay-boompay-fx-catalog-6h`) using `0 */6 * * *`, so both FX and catalog prices refresh every six hours. The existing manual button remains available and runs both steps immediately.
- The scheduled request reuses the signed `/internal/boompay/qstash-worker` endpoint and the existing QStash signing keys. It is guarded by a Redis lock, verifies the new catalog snapshot in durable storage, and records the last successful refresh, FX rate/date, and product count for the admin panel. A failed scheduled run returns an error for QStash retry; it does not report success.
- The schedule is provisioned/updated the first time the administrator completes a manual catalog sync after this release. The regional QStash API base is taken from `QSTASH_API_URL` or the existing regional `QSTASH_URL` (for example `https://qstash-eu-central-1.upstash.io`); the callback destination remains `QSTASH_WORKER_URL`.
- BoomPay customer prices are rounded to the nearest Egyptian piastre (0.01 EGP) using decimal `ROUND_HALF_UP`; exact half-piastre values round upward. The pricing helper applies this by default.
- Credential entry is restricted to the administrator's private Telegram chat. The bot attempts to delete the incoming message immediately after reading it; do not paste the key into a group or shared chat.
- BoomPay API keys, customer input, delivery data, and seller account credentials/state are encrypted using the dedicated `BOOMPAY_ENCRYPTION_SECRET` (at least 32 characters). The current code does not use `WEBHOOK_SECRET` for BoomPay encryption. Rotating `BOOMPAY_ENCRYPTION_SECRET` makes previously encrypted BoomPay data and marketplace account credentials unreadable; do not rotate it unless you have a verified migration and recovery plan. `TELEGRAM_WEBHOOK_SECRET`, when configured, is a separate Telegram webhook-authentication secret and is not the BoomPay encryption key.
- Requests use explicit connect/read timeouts and sanitized error messages.
- Every newly reserved Telegram BoomPay order receives a deterministic provider `Idempotency-Key` derived from its immutable Hoot Pay order ID and persists it atomically with `provider_submission_state=not_submitted`. The administrator can switch the global mode between Automatic and Manual in the admin panel. Each new order stores the mode selected at reservation time: Automatic orders are submitted by the worker; Manual orders wait for explicit administrator approval. Switching modes affects new/unsubmitted work only; accepted provider orders continue to be polled for internal settlement.
- Order creation validates the documented `product_id` + positive integer `quantity` contract, and permits either supplier `input` or local/manual `customer_data` (not both). A caller-supplied stable `Idempotency-Key` is mandatory.
- Network timeouts and HTTP 5xx responses during `POST /v1/orders` raise a distinct `BoomPayUncertainResult`: the provider may have accepted the order, so callers must never generate a replacement key or create a second Hoot Pay order. The only safe retry uses the same persisted idempotency key; the supplied provider docs do not document lookup by idempotency key.
- The adapter recognizes documented provider conflict codes (including `IDEMPOTENCY_IN_PROGRESS`) without exposing provider response bodies or credentials.
- Order response normalization requires a public `code` and `status`; the documented states are classified as pending (`QUEUED`, `PAID_PENDING_DELIVERY`, `MANUAL_PENDING`, `AWAITING_ACTIVATION_INFO`), success (`COMPLETED`), and failure (`FAILED`, `CANCELLED`); `SUPPORT_REQUIRED` remains unresolved for support. Unknown future states remain unknown and must not be treated as success or failure.
- Product parsing accepts the catalog's `id` (or `product_id`) identifier and preserves `delivery_type`, `input_key`, `required_fields`, and nullable `stock`; it rejects unknown catalog shapes and does not assume availability.
- `extract_balance_usd` validates the reseller wallet balance as a non-negative USD amount. `build_order_payload` builds the documented supplier `input` or local/manual `customer_data` shape and rejects missing required customer fields before submission.
- EGP pricing uses `Decimal`; the approved default is nearest Egyptian piastre (0.01 EGP) with `ROUND_HALF_UP`. Telegram storefront margin is 5%; the 3% Hoot Pay API margin helper exists, but API customer checkout is not implemented yet.
- Offline unit tests cover missing credentials, sanitized provider errors, idempotency headers, both auth methods, catalog normalization, and pricing.

## Environment variables

Set these in the deployment platform, not in Git:

| Variable | Required | Purpose |
|---|---:|---|
| `BOOMPAY_ENCRYPTION_SECRET` | Yes | Dedicated strong random secret, at least 32 characters; derives separate Fernet keys for BoomPay credentials/customer input/delivery data and Hoot Pay marketplace account credentials |
| `UPSTASH_REDIS_REST_URL` | Yes for financial operations | Durable shared storage |
| `UPSTASH_REDIS_REST_TOKEN` | Yes for financial operations | Upstash authentication |
| `CRON_SECRET` | No for QStash | Legacy protection for the older worker and poll endpoints only |

## Not activated yet

The Telegram storefront reserves the customer's wallet amount. In Manual mode, each order waits in the administrator approval queue; after **Approve and submit**, Hoot Pay checks the provider's USD wallet balance against the saved provider cost, then submits one provider order using the persisted idempotency key only when the balance is sufficient. In Automatic mode, the worker submits newly reserved Automatic-mode orders using the existing automatic dispatcher. The provider is responsible for sending its own delivery/progress updates directly to the customer; Hoot Pay does not send provider-stage updates. Hoot Pay polls accepted orders only for internal ledger settlement/refunds and does not forward provider statuses to the customer. When a product declares `required_fields` or a supplier `input_key`, Telegram checkout collects and encrypts those values before reserving the customer's balance. If collection, encryption, catalog revalidation, Redis reservation, or QStash readiness fails, no provider purchase is submitted. Automatic and Manual are selectable modes; the selected mode is persisted per order so switching later does not convert old Manual orders into Automatic orders or vice versa. The following gates remain:

1. The EGP rounding policy is confirmed: nearest piastre (0.01 EGP), `ROUND_HALF_UP`.
2. Add the BoomPay API key through the private Telegram admin panel, select the provider's actual authentication scheme, confirm the API base URL, and verify the connection. The defaults are Bearer and `https://api.boompay.shop`.
3. Verify the live provider catalog and exact response schema against the reseller account.
4. Verify the live reseller account, catalog response, exchange-rate service, and the administrator-approval order/refund lifecycle with Redis.
5. Add the Hoot Pay customer API order endpoints and authentication/ledger integration before offering the 3% API-channel price to API customers; currently the 3% margin helper exists, but customer API checkout is not implemented.
6. Verify the provider wallet is funded before enabling Automatic fulfillment.
7. Complete end-to-end integration verification of the admin-approved provider submission path, QStash polling, provider delivery ownership, and exactly-once refunds. Uncertain POST outcomes are never blindly retried; they require reconciliation before any further action. Automatic is selectable, but unresolved provider activation/support states remain held for human review and are not automatically refunded.
8. Obtain the documented `AWAITING_ACTIVATION_INFO` follow-up operation/schema from BoomPay before implementing it; the supplied docs do not identify an endpoint or request body for submitting activation details.
9. Confirm the Vercel deployment target and a reliable scheduler for polling.
10. Complete integration tests with a provider test product/account before production activation.

## Admin readiness diagnostics

- The BoomPay admin panel includes a read-only readiness report for durable Redis storage, encryption configuration, the encrypted provider key, and `CRON_SECRET` length.
- External scheduler configuration, provider wallet funding, the live order/delivery/refund lifecycle, and the provider's activation-info follow-up schema are reported as incomplete or requiring external verification. The bot does not guess these states.
- The report never displays secrets and never changes the effective fulfillment mode. QStash configuration is checked from environment-variable presence and URL shape only; it does not prove live delivery. The readiness report is informational and does not change the selected mode. The admin toggle checks that the provider API key and QStash configuration are present before enabling Automatic.
## Serverless worker with Upstash QStash (no always-on service)

The persistent worker container is no longer required. The supported serverless path uses QStash to deliver signed HTTP requests to the existing Vercel Flask app:

- Endpoint: `POST /internal/boompay/qstash-worker`.
- QStash delivers the first task when an automatic order is reserved, then the endpoint schedules the next delayed task only while eligible automatic work remains.
- Default follow-up delay is 10 seconds; configure `BOOMPAY_QSTASH_DELAY_SECONDS` from 5 to 300 seconds. The Redis per-order poll claim still enforces its five-second minimum and prevents overlapping polls.
- Each delivery is authenticated by verifying the QStash HS256 signature against both current and next signing keys, the exact configured destination URL, expiry/not-before claims, and SHA-256 of the raw request body.
- Successor messages use QStash deduplication IDs derived from the incoming message ID, so QStash retries do not create multiple follow-up chains.
- The chain stops automatically when no eligible `not_submitted`, `uncertain`, or accepted provider orders remain, or whenever the effective fulfillment mode is Manual.
- Accepted orders last reported as `AWAITING_ACTIVATION_INFO`, `SUPPORT_REQUIRED`, `FAILED`, or `CANCELLED` are excluded from further automatic polling and stop keeping the QStash chain alive. The supplied API contract does not define the activation follow-up operation, and support-required orders need human review; `AWAITING_ACTIVATION_INFO` and `SUPPORT_REQUIRED` remain reserved/unsettled and must not be auto-refunded. `FAILED` and `CANCELLED` are terminal provider outcomes; if the automatic refund cannot be completed safely, the admin list exposes a manual refund action only while the last stored provider status remains one of those two values. There is no automated resume/recheck workflow for `AWAITING_ACTIVATION_INFO` or `SUPPORT_REQUIRED`; these states remain held for human review. Verify the provider's activation workflow before relying on Automatic for products that may return these states.
- The global mode can be switched between Automatic and Manual. QStash is required for both automatic submission and polling after manual approval.

Add these environment variables to the Vercel project (never commit their values):

| Variable | Required | Purpose |
|---|---:|---|
| `QSTASH_TOKEN` | Yes | QStash publish API token |
| `QSTASH_CURRENT_SIGNING_KEY` | Yes | Current QStash request-verification key |
| `QSTASH_NEXT_SIGNING_KEY` | Yes | Next QStash request-verification key; supports key rotation |
| `QSTASH_WORKER_URL` (or existing `QSTASH_URL`) | Yes | Exact public HTTPS URL ending in `/internal/boompay/qstash-worker`; `QSTASH_WORKER_URL` takes precedence if both are set |
| `BOOMPAY_QSTASH_DELAY_SECONDS` | No | Follow-up delay, default 10; allowed range 5–300 seconds |

Get the token and both signing keys from the Upstash QStash Console. Set `QSTASH_WORKER_URL` to the deployed Vercel domain and exact route. The code readiness check reports QStash configured only when all four required values are present and the URL passes HTTPS/path validation.

QStash is pay-per-message. A 10-second active chain can create up to 8,640 scheduled deliveries per day for one continuously pending chain, before retries; choose a longer delay if the provider's service level allows it. No always-on worker, Docker host, or extra server is needed. The legacy `CRON_SECRET`-protected HTTP endpoints remain for compatibility, but the always-on runner script and Docker deployment files have been removed. They are not used by this QStash path.

## Operating safety

- The Telegram storefront uses admin approval before `POST /v1/orders`; no provider order is submitted before the administrator approves it.
- The existing global Automatic mode is not changed by the admin-approval workflow.
- BoomPay checkout, customer-input collection, and admin fulfillment are restricted to private Telegram chats. Group messages are not accepted for these flows.
- If an encrypted customer delivery cannot be decrypted (for example, after an incorrect `BOOMPAY_ENCRYPTION_SECRET` rotation), the customer's order history displays a clear support warning instead of silently hiding the delivery or presenting it as an empty result.
- Automatic fulfillment must remain disabled until every activation gate above is verified.
- If Redis is unavailable, new financial orders must fail closed; process-local memory is not an acceptable balance ledger.
- A successful Vercel build is not evidence that real Telegram, Redis, or BoomPay financial flows have passed integration testing.

## Admin recovery rules for provider-accepted orders

- An order with submission state `submitting` or `uncertain` must never be manually fulfilled or refunded. A timeout does not prove that BoomPay rejected the POST.
- An accepted order can be manually marked delivered only after its stored provider status is `COMPLETED`. The admin must enter the exact provider order code already stored on that Hoot Pay order; Redis checks the code and status atomically before settlement.
- An accepted order can be manually refunded only after its stored provider status is `FAILED` or `CANCELLED`. The same status restriction is enforced inside the atomic Redis settlement script, not only in the admin UI.
- `AWAITING_ACTIVATION_INFO` and `SUPPORT_REQUIRED` remain reserved and unresolved. Do not refund, fulfill, or submit a second order while the provider outcome needs human action.
- If the held-balance consistency check fails, settlement remains blocked without changing the customer balance, pending order, or settlement marker. Resolve the accounting discrepancy before retrying.

## Supplier input metadata validation

Supplier products must declare one valid `input_key`; if `required_fields` is present, it must identify exactly that same field. Missing or conflicting metadata is rejected before a customer's balance is reserved. Hoot Pay does not guess supplier input semantics.
## Global fulfillment mode guard

- The admin settings screen displays two buttons (Automatic and Manual) and highlights the currently selected mode.
- The effective mode fails closed to Manual if Redis is unavailable, the setting is missing/invalid, or a legacy/stale value says Automatic.
- The admin callback does not change the setting; it explains why Automatic is unavailable. This is deliberate: a UI toggle must never activate a provider POST path before durable submission claims, timeout recovery, polling, delivery ownership, and exactly-once refunds are implemented and tested.
- The mode helper accepts only a persisted Manual value. A future Automatic activation must be a separate, audited change after all safety gates pass; it must not be enabled by manually editing Redis or setting an environment flag.
## Durable provider-submission state (guarded, not activated)

- Each reserved order already stores a deterministic provider Idempotency-Key before any possible provider POST.
- A Redis Lua transition now atomically claims an order for submission, increments its attempt count, and records its start time. A concurrent claim is rejected; a stale submitting lease can be reclaimed only after 90 seconds and must reuse the exact persisted key.
- Ambiguous outcomes can be marked uncertain; a validated provider response can be recorded as accepted with its provider order code and status. Repeating the same accepted result is idempotent; a conflicting provider code is rejected.
- The claim helper is deliberately gated by the effective global mode. The claim authorizes a provider POST only when the selected mode is Automatic or an administrator explicitly approved the order in Manual mode. These helpers do not themselves send requests, poll, or settle/refund customer orders.
- Do not infer a provider order code from a timeout. The supplied API documentation does not define lookup by idempotency key, so an uncertain order must retain its original key and be reconciled only through a documented provider operation.
## Provider status polling endpoint

- A protected POST endpoint is available at /internal/boompay/poll. It requires CRON_SECRET to be set to a random secret of at least 32 characters and the exact Authorization: Bearer header. It is disabled with HTTP 503 when the secret is absent/too short and rejects invalid credentials with HTTP 403.
- Polling considers only orders whose durable submission state is accepted and which have a provider order code. It uses GET /v1/orders/{code}; it never submits a provider order. The returned provider order code must exactly match the requested code; a mismatched response is ignored and cannot update status or settle the Hoot Pay reservation.
- A per-order Redis Lua claim enforces a minimum five-second interval and prevents overlapping poll workers from checking the same order simultaneously. A provider status must be durably written to Redis before any terminal settlement is attempted.
- The atomic system-settlement Lua guard rechecks that the reservation is still accepted, the provider code still matches, and the stored provider status is the corresponding terminal status (COMPLETED, FAILED, or CANCELLED). This closes the gap between the external status response and the financial ledger mutation. The only pre-submission system refund exception is a definite initial QStash scheduling rejection; uncertain scheduling outcomes are not refunded.
- Pending and unknown provider states remain pending. COMPLETED is settled only when delivery data is present; missing delivery is left unresolved for support instead of falsely completing. FAILED and CANCELLED use the existing atomic rejection/refund operation, which is idempotent. SUPPORT_REQUIRED remains unresolved for support and is not automatically refunded.
- An external scheduler/worker must call the endpoint at the provider's recommended cadence. Do not rely on a once-per-minute Vercel Cron schedule for a five-second polling requirement. No scheduler is configured by this code change.
- AWAITING_ACTIVATION_INFO remains pending because the supplied provider documentation does not define the follow-up endpoint or request schema.
## Guarded automatic submission dispatcher

- A provider submission dispatcher now builds the documented supplier input or local customer_data payload from the encrypted customer fields, then submits with the exact persisted provider Idempotency-Key.
- Customer-data decryption or payload validation failures mark the attempt blocked before any provider request. Missing provider credentials also block before submission.
- Network ambiguity, provider conflicts, malformed accepted responses, and other provider errors retain the same key and move the attempt to uncertain. The dispatcher never generates a replacement key.
- The protected worker route is wired to call the dispatcher, but `run_boompay_worker()` submits only orders whose saved mode is Automatic when Automatic is selected. In Manual mode it submits no new orders, but continues polling orders already accepted by the provider so ledger settlement/refunds can finish. Before relying on Automatic for live traffic, verify provider-wallet funding and the external lifecycle, especially uncertain submissions and activation-info/support states.
- Unknown provider statuses are preserved with the provider code; polling classifies them as unknown and never treats them as success or failure.
## Protected automatic worker trigger

- A second protected POST endpoint, /internal/boompay/worker, accepts the same CRON_SECRET bearer authentication and runs the automatic submission dispatcher plus status polling.
- While the global mode is Manual, the worker does not submit unapproved orders. It polls only provider orders that were explicitly submitted after administrator approval.
- When an automatic mode is eventually approved and implemented, the worker considers only not_submitted and uncertain orders. Submission claims are atomic; an in-flight claim has a 90-second lease, and uncertain retries wait at least 30 seconds and reuse the persisted idempotency key.
- No scheduler is configured. A worker capable of the required few-second cadence must be configured separately after testing. This code change does not enable Automatic or Production.
