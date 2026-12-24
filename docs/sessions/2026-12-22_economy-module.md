# Economy module (bot side)

MDY-237 / MDY-249. Same branch as Levels.

## Done

- `modules/economy.py`, `economy/`, `db/repositories/economy.py` (5 tables),
  `services/economy_{service,actions}.py`, `cogs/economy.py`,
  `utils/economy_views.py`, `modules/configs/economy_config.py`.
- `/leaderboard` is now shared by Levels and Economy (`cogs/leaderboard.py`,
  `utils/leaderboard_views.py`); `bot.py` accepts a command owned by two modules.
- Shared pieces taken out of Levels: `modules/configs/_rewards.py` (modals, source
  lines), `utils/app_emojis.py`, `activity.service.is_excluded`.
- `levels/card.py` can show a picture at the foot of the ring.
- Icons of both modules (10 uploaded, 2 reused: see `docs/guides/EMOJIS.md`).
- Module icons then changed at the owner's request: `leaderboard` (Levels) and
  `savings` (Economy) replace `trending_up` and `account_balance_wallet`.
- `gift` and `receipt` then replaced `redeem` and `receipt_long`, whose "fill" version
  is still mostly outlined.
- Texts in 5 languages, commands in 32, docs, tests.

## Decisions

- Oddies are shared by every server, so no server can create any (fixed gains, daily
  limit, no staff edit, no source a server controls).
- Money first, delivery next, refund if it fails.
- Hidden contents live in their own table, never in the config JSON.
- No theft, gambling, transfer between members or XP boost.
- No import from other bots or from Manage.

- The picture cards (`/balance`, `/level`, level-up with card) are sent without a
  container: the picture already is a card.

- Member commands also exist under `/economy` so that typing it finds them; the staff ones
  moved to `/economy-staff`, hidden from members.

## Verified

- Test suites, and the repository against a local PostgreSQL 16 (concurrent
  purchases, refunds and daily gifts included).
- Screens drawn in French and English, dark and light.
- Not tried on a real Discord server.

## Left

- Backend and dashboard.
