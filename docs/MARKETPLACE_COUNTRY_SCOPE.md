# Marketplace selling country scope

The marketplace seller-country restriction is controlled from the Telegram admin panel.

- The setting is stored in Redis at `hootpay:settings:marketplace_selling_scope`.
- Allowed values are `egypt_only` and `all`.
- Missing, invalid, or unreadable settings fail closed to `egypt_only`.
- The initial/default behavior is Egyptian accounts only.
- In `all` mode, any account with a confirmed country may submit a marketplace sale.
- Withdrawal button visibility has its own independent `hootpay:settings:withdrawal_scope` setting (`egypt_only` or `all`), defaulting to Egyptians only.
- The current Vodafone Cash / Etisalat Cash payout rail remains EGP-only; a non-Egyptian USD wallet cannot submit a withdrawal or lose balance even when the button is visible in `all` mode.
- Product purchases remain available to users in all confirmed countries and are not affected by this setting.

An administrator can change the mode using the country-scope button in the main admin panel. The change is persisted in Redis and does not require a deployment.

## Country confirmation security

- The country code used for eligibility and wallet-currency assignment is taken from Vercel's edge-provided `x-vercel-ip-country` request header.
- The country code supplied by the browser is not trusted. If the edge country header is missing or invalid, confirmation fails closed.
- The legacy Telegram `web_app_data` confirmation path is disabled because it cannot reliably establish the end user's IP country.
