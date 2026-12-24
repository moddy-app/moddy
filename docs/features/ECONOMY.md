# Economy

Members earn money by taking part and spend it in the server's shop.
Module id `economy`. Ticket: MDY-237. Separate from [Levels](LEVELS.md): XP
shows who is active, money is spent. Both listen to the same
[activity events](ACTIVITY.md).

## Two currencies

| | Oddies (default) | The server's own |
|---|---|---|
| Balance | One per member, valid in every server (`scope_id = 0`) | Stays in the server (`scope_id = guild id`) |
| Name, symbol | Fixed; coin uploaded from `assets/emojis/economy/oddie.png` | Chosen by the server |
| Gains | Fixed in `core/economy/money.py`, at most 200 a day from activity | Chosen by the server |
| Daily gift | 50 a day, once for all servers | Amount and growth chosen by the server |
| Level-up bonus, boosts, invitations, reactions, Starboard | Never: a server could hand them out | Yes |
| Staff can edit balances | No | Yes |

A server cannot create Oddies: whatever it stores in `sources` or
`daily_amount`, `EconomyModule.load_config` replaces it. The message cooldown is
also shared by every server. Oddies spent in a shop disappear; the server
receives nothing.

Switching currency keeps both balances and the prices' numbers.

## Shop (25 articles at most)

| Kind | What happens |
|---|---|
| `role` | Moddy gives the role at once, for good or for `days` days |
| `custom` | An order card with *Delivered* / *Refund* is posted in `orders_channel_id`; the buyer is told in DM |
| `secret` | A hidden text (the same for all, or one line per buyer), shown privately and sent in DM |

Each article can have a picture, a stock, a limit per member and a required role.

**A purchase happens whole or not at all.** `EconomyRepository.buy` checks the
stock, the limit and the balance and takes the money in one transaction (an
advisory lock per article, then the wallet row). Then
`services/economy_service.py::deliver` gives the article:

- Discord refuses: refunded at once, reported as failed;
- Moddy stops in between: `settle_interrupted` finishes or refunds it within minutes;
- `settle` only acts on a `pending` purchase: never refunded twice.

The Buy button carries the price that was displayed; if it changed, nothing is bought.
What Moddy could not deliver is refused before paying.

A temporary role is taken back by the loop of `cogs/economy.py`. When that is
impossible (permission lost, member gone), it is tried again 6 hours later.

## Commands

`/balance [member]`, `/daily`, `/shop`, `/leaderboard [ranking]` (shared with
Levels: `cogs/leaderboard.py`, `utils/leaderboard_views.py`),
`/economy-staff add | remove | set` (Manage Server, own currency only).

`/economy balance | daily | shop | leaderboard` are the same commands again: Discord
looks commands up by name, so typing "economy" brings them all out. The staff group is
apart because Discord can only hide a whole command, never one subcommand.

Actions (`services/economy_actions.py`): `economy.show`, `leaderboard`, `shop`,
`purchases`, `daily`, `buy`, `handle_order` (Manage Messages), `edit_balance`
(Manage Server), plus `get_config` / `configure` / `set_state`. `buy`, `daily`
and `purchases` are for people only, never a shade.

## Stored config (`guilds.data.modules.economy`)

Described by `EconomyConfig` in `modules/economy.py`. Absent keys = defaults.

| Key | Default | |
|---|---|---|
| `currency` | `"oddies"` | or `"server"` |
| `currency_name`, `currency_emoji` | `null` | Own currency |
| `sources` | see `DEFAULT_AMOUNTS` | Own currency; format in [ACTIVITY.md](ACTIVITY.md) |
| `daily_amount`, `daily_streak` | `100`, `true` | Own currency; +10 % per day in a row, up to double |
| `level_up_amount` | `50` | Own currency; per level gained |
| `items` | `[]` | `id`, `kind`, `name`, `description`, `price`, `role_id`, `days`, `question`, `stock`, `per_member`, `required_role_id` |
| `orders_channel_id` | `null` | Required by `custom` articles |
| `excluded_channel_ids`, `excluded_role_ids` | `[]` | No activity gains there |
| `card_background`, `card_shade`, `card_color` | `"avatar"`, `"medium"`, `null` | The picture is the one of the level card |

**Never in the config:** hidden contents (`economy_secrets`) and pictures
(`economy_item_images`). The dashboard must not display hidden contents that were
already sold.

`stock` counts everything ever sold except refunds: raise it to restock.

## Tables (`bot.db.economy`)

- `economy_wallets (scope_id, member_id)`: balance, daily gift, today's gains.
- `economy_members (guild_id, member_id)`: who is here, for the leaderboard.
- `economy_purchases`: `status` is `pending`, `done`, `refunded` or `expired`.
- `economy_secrets`: `purchase_id` is null while unsold.
- `economy_item_images (guild_id, item_id)`.

Days turn at midnight UTC.

## Known limits

- A bump handled by the Bump Reminder mini-bot earns nothing (see ACTIVITY.md).
- A hidden content sent in DM is also kept with the notification, like any DM.
- Deleting an article deletes its unsold contents. A text shared by every buyer
  then disappears from *My purchases* too; the DM remains.
