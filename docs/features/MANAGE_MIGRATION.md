# Transfer from Manage

Moves a server from the Manage bot to Moddy. Off unless
`MANAGE_MIGRATION_ENABLED=true`: no route, screen, hook or loop.

## Pieces

| File | Role |
|---|---|
| `services/manage_migration_service.py` | `bot.manage_migration`: the orchestration |
| `services/manage_client.py` | HTTP client of Manage, backup export fallback |
| `core/managemigration/` | Pure converters, `guard.py` (importing flag, cancel deadline) |
| `services/manage_migration_appliers/` | Writers, one per group of modules |
| `db/repositories/manage_migration.py` | Table `manage_migrations` |
| `internal_api/routes/manage_migration.py` | Routes Manage calls |
| `cogs/manage_migration.py` | Loops |
| `modules/configs/manage_migration_config.py` | `/config` screen (`moddy:manage_migration:*`) |
| `services/manage_onboarding_service.py`, `cogs/manage_onboarding.py` | What follows a move (`bot.manage_onboarding`) |
| `core/managemigration/onboarding.py` | Its rules (pure): message variant, packs, limits |
| `utils/manage_onboarding_views.py`, `db/repositories/manage_onboarding.py` | Cards and tables |

## Joining

`on_guild_join`: when Manage knows the server, the transfer starts by itself and
its arrival message replaces the install welcome. The usual welcome is sent when
Manage does not know the server or does not answer (the transfer is retried
hourly, without a second message), and when the server was already welcomed
(Moddy removed then added again); `later` and `failed` modules are still moved.

Manage answers `404 not_open` while its own switch is off, or while its test mode
does not list the server (`migration/CONTRAT.md`): the join is an ordinary one,
and nothing is stored, so the server is seen as soon as Manage opens it. The flag
can therefore be on in production before the launch.

Manage's team can start, finish or cancel from its console (`"staff": true`):
Manage checks its own staff level, so Moddy does not ask for Manage Server.
`GET /manage-migration/<id>` also gives `details`, what did not move, in French.

## A transfer

Lock (one running transfer per server) → lookup → export → one Manage module at
a time, in `registry.ORDER`. A module that fails never blocks the others.

| Status | Meaning |
|---|---|
| `done` | Moddy runs it; only then does Manage stop it |
| `later` | No converter, writer or Moddy module here yet; retried at startup and hourly |
| `kept` | Already set up in Moddy; the admin chooses. Keeping Moddy counts as `done` for Manage |
| `failed` | Retried by *Finish the transfer* |
| `skipped` | Nothing set up on Manage |

Manage modules never moved are in `registry.NOT_TAKEN`. Those Moddy also has
(`SET_UP_AGAIN`: surveillance, sanction appeals) are announced as "to set up
yourself", the others as absent. Move a key to `SET_UP_AGAIN` when its module is
released (giveaways and counting are next).

Recruitment is imported with `pending_days: 0`: with Moddy's default of 90 days,
an old pending application would be closed and its candidate told by DM. Manage's
cooldown becomes a `cooldown` condition of each position. Temporary voice without
its creation channel is `skipped`: Moddy refuses such a configuration.

While importing, server logs and level announcements are muted for the server.

Each run and each cancellation is posted on the team's webhook `LOG_WEBHOOK_MANAGE_MIGRATION`
with a text file (`core/managemigration/record.py`): result per module, Manage settings, then
Moddy settings before and after. Members' data is counted in it, never copied.
A server that never chose a language is set to French. State changes are pushed
to Manage with a growing `updatedAt`; unacknowledged ones are sent again every
minute. A transfer cut by a restart is resumed, and fails after 3 resumes.

Who may start, finish, choose or cancel: Manage Server, re-checked by Moddy.

## Two rules that keep a server served

- **Moddy leaves**: Manage is told (`present: false`) and runs its modules again;
  they stop again when Moddy is back.
- **Tickets without a Discord category**: Manage allowed it, Moddy needs one. A
  private "Tickets" category is created; refused, the module is `failed` and
  stays on Manage. With no panel channel left, the module is imported paused.

## Cancel

Until 2027-01-15 23:59:59 Europe/Paris. Previous Moddy configs come back,
created ones are deleted, imported social subscriptions are removed and Manage
is told. **Kept**: copied levels, balances and sanctions, and tickets once open
tickets were taken over (configuration included).

## After the move (onboarding)

Silent with the flag off. With `MANAGE_MIGRATION_SILENT=true` transfers run but no
message is sent (arrival, recaps, proposals); the usual install welcome is kept.

- **Arrival message**: one per server, to whoever added Moddy, through
  `bot.notifications`. Variants `with` (modules moved), `without` (nothing was
  on), `partial` (nothing could move), `failed`; a `failed` one may be followed
  once by the success. Queued in the database, at most once, re-sent from the
  queue every 5 minutes if it was not taken.
  Its setup button is the usual "Configure it for me". A server named in a text
  links to it.
- **Founder badge**: the boolean user attribute `MANAGE_FOUNDER`, for a transfer
  successful by 2027-01-15 23:59:59 Europe/Paris, once per user.
- **Premium month**: eligibility is only recorded (a Manage module was on); the
  bot grants nothing (docs/guides/PREMIUM.md).
- **Quick setup** (reached from *See my modules* and the proposals): a pack per
  server type (community, gaming, creator, shop, protection), one module at a
  time, activated through `save_module_config`; social notifications, tickets and
  AltGuard send to their `/config` screen.
- **Recaps**: 7 and 30 days after the transfer, only when something was moved;
  dropped when more than 5 days late. Numbers come from the stats counters.
- **Proposals**: after an event (recent accounts joining, voice messages, two
  languages), for AltGuard, voice transcription, translate button or welcome.
  At most one per week, each module once; two refusals mean 30 days of silence.

Tables (see [docs/infra/DATABASE.md](../infra/DATABASE.md)):
`manage_onboarding_arrivals`, `_servers`, `_founders`.

## Fallback

When Manage does not answer, `<guild_id>.json` is read from
`MANAGE_EXPORT_FALLBACK` (a directory or URL; files made by Manage's
`scripts/migration-export.js`). The transfer is then marked `backup`.

## Variables

See [docs/infra/RAILWAY.md](../infra/RAILWAY.md), *Transfer from Manage*.
