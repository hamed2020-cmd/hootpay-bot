# Hoot Pay AI Support setup

The AI support feature uses the existing Flask/Telegram webhook and existing Upstash Redis database. It does not require a new database or Groq SDK dependency; the project already uses requests.

## Required environment variable

- GROQ_API_KEY: create an API key in GroqCloud and add it to the Vercel project environment variables for Production (and Preview if testing previews). Never commit the key or send it in Telegram.

## Optional environment variables

- AI_SUPPORT_PROVIDER: defaults to groq. The provider adapter is isolated so another provider can be added later.
- GROQ_MODEL: defaults to openai/gpt-oss-20b. Set this to another model currently enabled for your Groq account if desired. The Groq call has a short bounded timeout so a slow provider does not hold the Telegram webhook open indefinitely. Groq's published free-plan base limits for this model are 10 requests/minute and 100 requests/day per organization; the bot's 10 replies/day limit is per Telegram user, so the provider limit is shared across all users.

## Privacy and read-only behavior

- Personal balance, order, top-up, and withdrawal facts are read from the current Telegram user's own Redis records and formatted locally by the bot. These private account facts are not sent to Groq.
- General questions are sent to Groq with public Hoot Pay help facts and public catalog data only. Obvious passwords, API keys, OTPs, email addresses, phone numbers, and payment-card numbers are redacted before sending.
- The model receives no database tools, SQL access, financial mutation functions, or other-user records.
- The assistant cannot create/cancel orders, change balances, issue refunds, approve transactions, or change account data.
- Conversation state and the last 16 messages are stored in Redis under hootpay:ai_support:* keys with a four-hour TTL. Private account-answer turns are retained for the session but filtered out before any later Groq request.
- Successful support replies are limited to 10 per Telegram user per UTC day. A failed Groq request or failed Telegram delivery rolls back the reserved usage count.
- New top-up and withdrawal submissions now create a bounded per-user financial history in the same Redis database; admin approve/reject actions update its status atomically with the existing financial review script. Existing completed transactions from before this feature cannot be reconstructed, so the assistant reports them as unavailable rather than guessing.

## Deployment checklist

1. Add GROQ_API_KEY to Vercel environment variables. Do not add it to source control.
2. Optionally set GROQ_MODEL and AI_SUPPORT_PROVIDER.
3. Deploy the reviewed branch/PR.
4. Test the support button in a private Telegram chat. Check balance/order queries, English and Arabic chat, the 10-reply limit, provider failure, and the End chat button.