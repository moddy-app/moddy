# Shades pay-as-you-go credits — bot ↔ backend contract

Status: **bot side built, switched off** (Shades P2-19, PLAN §14.5). This
contract is written by the bot team and **has not been validated by the
backend yet**. Nothing payment-related (Stripe, checkout, invoices, auto
recharge, refunds) exists on the bot: that is the backend's job, exactly like
subscriptions (`SUBSCRIPTION_SCHEMA.md`).

## 1. Switches (bot, Railway variables)

| Variable | Default | Meaning |
|---|---|---|
| `SHADES_CREDITS_ENABLED` | off | Master switch. Off = no import, no Redis key, no SQL, no event handled. |
| `SHADES_CREDITS_RATE` | *(none)* | Credits (micro-units) per provider micro-dollar, positive decimal: the **public price**. Unset / invalid = off even with the switch on. Product decision still open (PLAN §19 q. 40). |

Credits only work on Shades servers (module on + `SHADES_GUILD_IDS`).

## 2. Units

- `*_micros` on credits = **credit micro-units** (1 credit = 1,000,000).
- `provider_cost_micros` = micro-dollars paid to the AI provider (the
  gateway's own measure, catalogue prices).
- `credits debited = ceil(provider_cost_micros × SHADES_CREDITS_RATE)`.

## 3. Tables

### `guild_credit_accounts` — one row per server (created by the bot at startup, `CREATE TABLE IF NOT EXISTS`)

| Column | Type | Written by | Meaning |
|---|---|---|---|
| `guild_id` | BIGINT PK | backend | The server the credits belong to (non transferable) |
| `payer_user_id` | BIGINT | backend | Who bought them; receives the alerts |
| `status` | `active` \| `suspended` | backend | Suspended = free behaviour |
| `quality` | `economy` \| `balanced` \| `maximum` | backend (payer, dashboard) | Paid tier 3 / 2 / 1 |
| `daily_cap_micros` | BIGINT NULL | backend (payer) | NULL = no cap; UTC day |
| `monthly_cap_micros` | BIGINT NULL | backend (payer) | NULL = no cap; UTC month |
| `low_balance_micros` | BIGINT NULL | backend (payer) | Low-balance alert threshold |
| `auto_recharge` | JSONB | backend | Opaque to the bot |
| `balance_micros` | BIGINT | **bot** | Reference balance (ledger sum) at the last verification — informative |
| `verified_at` | TIMESTAMPTZ | **bot** | Last verification |
| `created_at`, `updated_at` | TIMESTAMPTZ | backend | |

### `shade_usage_ledger` — append-only, **the source of truth**

UPDATE and DELETE are refused by a trigger (`shade_usage_ledger_no_change`).
A correction is a new `adjustment` row.

| Column | Meaning |
|---|---|
| `id` BIGSERIAL | |
| `guild_id` | |
| `kind` | `topup` (backend, > 0, `external_id` required) · `refund` (backend, ≤ 0, `external_id` required) · `adjustment` (backend / team, signed) · `debit` (**bot only**, ≤ 0) |
| `credits_micros` | Signed amount; the balance is `SUM(credits_micros)` |
| `provider_cost_micros` | Debits: real provider cost of the turn |
| `turn_id`, `model`, `tokens_in`, `tokens_out` | Debits: the turn (`shade_turns.turn_id`), last model, summed tokens |
| `usage` JSONB | Debits: credits per usage `{conversation, memory, summary, jokes}` |
| `external_id` UNIQUE | Payment id (Stripe PaymentIntent / refund id): idempotency |
| `payer_user_id` | Top-ups |
| `created_at` | |

One debit row per paid turn.

## 4. Events (backend → bot)

Channel `moddy:subscription:updates` (same as subscriptions), JSON:

```json
{"type": "shades_credits_topup", "user_id": "<payer>", "guild_id": "<guild>",
 "external_id": "pi_...", "credits_micros": 5000000}
```

The backend **inserts the `topup` row itself first** (it is the truth), then
publishes. The bot inserts the row if it is missing (`ON CONFLICT
(external_id) DO NOTHING` — safe to replay), rebuilds the server's cache and
re-arms the low-balance alert. A lost event is not an incident: the hourly
verification reads the ledger.

```json
{"type": "shades_credits_account", "user_id": "<payer>", "guild_id": "<guild>"}
```

Publish after any change to `guild_credit_accounts` (caps, quality, status,
payer): the bot rebuilds the cached snapshot. Without it, the change is picked
up within an hour.

## 5. How the bot spends (for the backend's understanding)

1. A turn on a Shades server whose **free / premium usage tier is worse** than
   the tier of its quality level, with an active account, may be paid.
2. Before the turn: the worst case (8 calls × the `turn` entry's prices) is
   **reserved** atomically (Lua) against the balance, the day cap and the
   month cap. Refused → the turn runs on the free behaviour (degraded tier or
   pause), never a hard stop.
3. After the turn: the reservation is replaced by the real cost (never more
   than reserved), a `debit` row is appended, alerts are checked.
4. Never billed: moderation, judge, guardrails, the gate, initiatives,
   scheduled wake-ups, trigger replies, local filters, a server's own API key.
5. Fails closed: Redis down, no cached account, a failed ledger write (10-min
   hold), no rate → no paid turn.

## 6. Redis keys (bot-owned cache, never written by the backend)

`shades:credits:{guild}:balance` (3 h TTL, refreshed hourly), `:reserved`
(10 min), `:account` (JSON snapshot, 3 h), `:hold` (10 min),
`:spent:d:{YYYYMMDD}` (48 h), `:spent:m:{YYYYMM}` (33 days),
`:alert:{day|month}:{period}:{50|80|100}`, `:alert:low`, `:rebuild` (60 s
throttle). See `REDIS_COMMUNICATION.md`.

## 7. Alerts

DM to the payer through `bot.notifications` (source `service_guild("shades")`),
once per threshold and period: 50 / 80 / 100 % of the day cap and of the month
cap, and the low balance (re-armed by each top-up). Templates
`shades.credits.cap_day|cap_month|low`.

## 8. What the backend / team must still provide

- Validate this contract (columns, who writes what, events).
- The product decisions of PLAN §19 question 40: price (`SHADES_CREDITS_RATE`)
  and margin, minimum top-up, expiry, refunds, VAT / EU prepaid rules, custom
  shades with credits only (currently: no, premium only).
- Stripe checkout, top-ups, auto recharge, receipts, refunds; the dashboard
  screens (caps, quality, payer, history).
- Then: set `SHADES_CREDITS_RATE` and `SHADES_CREDITS_ENABLED` on Railway.
