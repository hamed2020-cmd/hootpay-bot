# Hoot Pay Wallet Currency Model

## Account currency

Hoot Pay uses two wallet currencies:
- Confirmed Egyptian accounts: EGP.
- Confirmed accounts in every other country: USD.

The detected country's native currency remains separate metadata. It does not change the Hoot Pay wallet currency.

The wallet_currency field is assigned when country confirmation is saved. Financial operations fail closed if the wallet currency is missing, conflicts with the confirmed country, or has a legacy-migration flag.

## Marketplace listings and purchases

- A user listing stores its original price and price_currency in the seller's wallet currency.
- Admin-created catalog products remain EGP-priced at source.
- Storefront prices are shown in the viewer's wallet currency when a fresh USD/EGP reference quote is available.
- At purchase, the Redis Lua reservation validates the buyer currency, seller currency, listing seller identity, and displayed listing price atomically.
- Cross-currency purchases use the cached USD/EGP reference quote. The order stores the buyer amount, seller gross amount, both currencies, FX rate, and FX observation date.
- The buyer's hold and any refund remain in the buyer currency.
- Seller earnings and the 10% marketplace commission are recorded in the seller currency. Commission totals and ledgers are separated by currency.

The FX reference is refreshed through the existing Frankfurter USD/EGP rate adapter and cached for up to six hours. Converted display values are indicative; the purchase reservation stores the exact quote used.

## User-listed account marketplace

- User-listed accounts appear in a separate **Accounts** entry, grouped by platform (Facebook, Gmail, TikTok, Instagram, and any additional seller listing categories).
- The regular store category browser excludes user-listed account listings so the two storefronts stay separate.
- Public account details are rendered through an explicit allow-list: platform/category, buyer-currency price, and seller-written description only.
- Login names, passwords, recovery email addresses, 2FA secrets, seller IDs, and internal account metadata are not included in buyer-facing account cards.
- Account purchases continue through the existing atomic marketplace reservation and settlement flow; the listing view does not disclose account access data.

## BoomPay catalog

BoomPay's customer catalog prices are calculated in EGP. EGP wallets are charged in EGP; USD wallets are charged the EGP customer price converted using a separately stored wallet FX snapshot. Provider cost FX metadata remains separate from the buyer wallet FX metadata. Settlement and refunds use the buyer's reserved wallet-currency amount.

## Payment rails and availability

- Vodafone Cash and Etisalat Cash top-ups are EGP-only and are not offered to USD wallets.
- The admin can independently set the withdrawal audience to `egypt_only` (default) or `all`; the user reply keyboard follows this setting and the server validates it again when a withdrawal is submitted.
- The current Vodafone Cash / Etisalat Cash withdrawal rails still require an EGP wallet. When the audience is `all`, non-Egyptian users see the withdrawal button, but USD withdrawals remain unavailable and no amount is deducted.
- International USD top-up and payout methods are not implemented yet. Non-Egyptian users can browse and purchase when they have an available USD balance, such as earnings from marketplace sales, until an international funding rail is added.

## Legacy balances

A non-zero wallet balance without an explicit wallet currency is never silently reinterpreted. Such an account is marked as requiring currency migration and financial operations fail closed until an explicit migration is performed. No production balances are migrated by this change.

## Selling eligibility

The existing admin setting remains in place:
- egypt_only: only confirmed Egyptian accounts can list items.
- all: confirmed accounts from any country can list items.

Changing selling eligibility does not change the buyer currency model, top-up rails, or withdrawal eligibility. Withdrawal audience is controlled separately by `hootpay:settings:withdrawal_scope`.

## Account listing privacy

- Public account cards render only the platform, stable account code, viewer-currency price, and seller-written description. Credential fields are not included in the public card allow-list.
- Seller-written descriptions are public. The bot warns sellers not to place usernames, passwords, or recovery details in the description; account credentials must remain in the private review/delivery workflow.

## Account delivery and 24-hour buyer protection

- Seller credentials are encrypted in the conversation state as each field is entered, encrypted again before a sale request is stored for admin review, and remain encrypted in approved listings. The bot attempts to delete the username/password/recovery messages from the seller's private Telegram chat. Admin review decrypts the credentials only for the administrator; public account cards continue to show description and price only.
- The encryption key is `BOOMPAY_ENCRYPTION_SECRET`; rotating it without a migration makes seller state, pending sale credentials, and approved account credentials unreadable.
- Account checkout is disabled unless credential decryption and the signed QStash escrow worker are configured. No buyer balance is reserved if either prerequisite is unavailable.
- On account purchase, the buyer amount is moved into the buyer's held balance atomically and the order receives a fixed 24-hour escrow deadline. The buyer can view the full account credentials only in their private **My Orders** conversation.
- A delayed, signed QStash job releases the seller's net earnings after the deadline, retaining the existing 10% marketplace commission. The settlement Lua script independently checks the deadline and escrow state to prevent early or duplicate release.
- The buyer can report an issue during the 24-hour window. Reporting atomically changes the escrow state to disputed, preventing automatic release. Admins can dismiss the dispute and resume the original timer, but cannot shorten the original 24-hour hold; alternatively, they can refund the buyer.
- If an account sale is refunded after credentials were disclosed, the account is not returned to inventory automatically; the seller must secure/rotate the exposed credentials before any future listing.
- The 24-hour account escrow is separate from BoomPay's Manual/Automatic fulfillment mode; it does not enable automatic BoomPay fulfillment.
