# Marketplace selling country scope

The marketplace seller-country restriction is controlled from the Telegram admin panel.

- The setting is stored in Redis at `hootpay:settings:marketplace_selling_scope`.
- Allowed values are `egypt_only` and `all`.
- Missing, invalid, or unreadable settings fail closed to `egypt_only`.
- The initial/default behavior is Egyptian accounts only.
- In `all` mode, any account with a confirmed country may submit a marketplace sale.
- Withdrawal eligibility remains restricted to country-confirmed Egyptian accounts until additional payout methods are implemented.
- Product purchases remain available to users in all confirmed countries and are not affected by this setting.

An administrator can change the mode using the country-scope button in the main admin panel. The change is persisted in Redis and does not require a deployment.
