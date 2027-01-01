# AltGuard — anti multi-account verification

AltGuard holds every joining human behind a verification gate until an external
service (`verify.moddy.app`) decides whether their account looks like a second
account of someone already on the server.

> **Status: running on Moddy and on the AltGuard mini-bot.** It was
> force-paused on Moddy from 2026-12-15 to 2026-12-22. To pause it again, set
> `modules/module_manager.py::FORCED_PAUSE_BY_APP` to `{MODDY_APP: {"altguard"}}`:
> every Moddy instance then runs `enabled = False` (stored `state` untouched),
> `/config` shows a notice with every control disabled, and changes are refused.
> Details: [docs/sessions/2026-12-15_disable-altguard-module.md](../sessions/2026-12-15_disable-altguard-module.md).

The bot **never** sees a personal datum in that process — no fingerprint, no
email, no IP, no guild list. Everything crossing the boundary is Discord ids
(already public on the server), statuses, and category labels. That is the
central guarantee of the design, not an implementation detail: anything that
would move personal data into the bot is a compliance regression.

| | |
|---|---|
| Module id | `altguard` |
| Module | [modules/altguard.py](../../modules/altguard.py) |
| Config UI | [modules/configs/altguard_config.py](../../modules/configs/altguard_config.py) |
| Views | [utils/altguard_views.py](../../utils/altguard_views.py) |
| Service client | [services/altguard_client.py](../../services/altguard_client.py) |
| Cog (verdicts, events, `/altguard`) | [cogs/altguard.py](../../cogs/altguard.py) |
| Staff commands | [staff/commands/mod/altguard/](../../staff/commands/mod/altguard/) |
| Repository | [db/repositories/altguard.py](../../db/repositories/altguard.py) |
| Tests | [tests/test_altguard.py](../../tests/test_altguard.py), [tests/test_altguard_minibot.py](../../tests/test_altguard_minibot.py) |
| Own bot (mini-bot) | [minibots/bots/altguard.py](../../minibots/bots/altguard.py) — see [MINIBOTS.md §11](MINIBOTS.md) |

The gate also runs as its own Discord bot, **AltGuard** (app id
`altguard_bot`): the same module, under another name. A server runs it on one
of the two, never both (`guilds.data.modules.altguard.app`). Both processes
receive every verdict and each applies only the ones of the gates it runs. On
a server where the AltGuard bot runs the gate and Moddy runs Auto Role, Moddy
holds its roles back until the member passes, then hands them out when the
bot reports it (`altguard_gate_opened` on `minibots:moddy`).

---

## Member journey

1. **Join.** `cogs/module_events.py` dispatches `on_member_join` to AltGuard
   **before** Auto Role. The member gets the **unverified role** and a
   `pending` row in `altguard_members`. Bots are never gated — they cannot
   click a button.
2. **The panel.** One permanent message in the verification channel, with one
   button. Its wording ships with Moddy; a server picks only the language.
3. **Consent.** A member who already carries the verified role (or, absent that
   role, is verified in `altguard_members`) is told so and goes no further — no
   data collected for an answer the server already has. The **unverified role**
   outranks the database the other way: a member still wearing it is let
   through to consent even if `altguard_members` still says `verified` (e.g. a
   manual unverify or a reconciliation gap left a stale row) — the role is what
   the gate actually enforces, and the stale row is corrected to `pending` on
   the way out. Otherwise the button opens a Modal V2
   with a short notice naming what is collected (browser and device
   characteristics, technical cookie, Discord email, server list, linked
   accounts such as Steam/Xbox/GitHub, IP address, the account that invited the
   member), that it is encrypted or fingerprinted, kept for a limited time and
   erasable on request, and linking the full AltGuard notice
   (`https://verify.moddy.app/privacy`, every signal and retention period), the
   terms and the privacy policy. Consent version: **`2026-10-27`**. Two
   checkboxes must be ticked — a `CheckboxGroup` with `min_values=2` and
   `required=True`, since a bare `Checkbox` cannot be made mandatory
   ([docs/guides/MODALS_V2.md](../guides/MODALS_V2.md)). Closing the modal sends nothing
   anywhere.
4. **Token.** On submit, the bot calls `POST /altguard/token` with the Discord
   ids, `consent_version`, `consent_at` and — when known — `inviter_id` (see
   [Inviter attribution](#inviter-attribution)), and answers **ephemerally** with the
   personal authorization URL: single use, 20 minutes. The link card also tells
   the member that verification is impossible behind a VPN or proxy.
5. **Verification.** The member authorizes on Discord's own screen (scopes
   `identify email guilds connections` — AltGuard builds the URL, nothing to do
   bot-side), the service runs its checks in the browser. The bot has nothing to
   do here. **A VPN, proxy or hosting connection (iCloud Private Relay and
   Cloudflare WARP included) is refused by the page itself**: the member sees
   "VPN detected" and a *Retry* button working with the same link for its 20
   minutes. No verdict is published for such an attempt — it is not a
   verification — so the member simply stays `pending`. The absence of a
   verdict is never an error nor a refusal bot-side; an expired link is replaced
   by running the verification again from the panel (5 token calls / 10 min).
6. **Verdict.** The service publishes on `altguard:verdict`. The bot applies it:
   `passed` → verified role (+ Auto Role hand-off), `flagged` / `blocked` → the
   member stays behind the gate. Everything is written to the optional log
   channel.
7. **Answer to the member.** The member is DMed the outcome — passed, pending a
   human check, or refused — in the guild's panel language (a DM carries no
   interaction locale). They are the one person who cannot read the log channel,
   so without this a refusal reads as "the button did nothing". The DM never
   carries the score or the matched signals. A manual staff decision produces
   the same kind of DM.

Nothing is applied when the verdict is not `enforced` — see
[ALTGUARD_INTEGRATION.md §3](../integration/ALTGUARD_INTEGRATION.md). If a gate looks live but
no role ever moves, that field is the first thing to check.

### What the member never sees

`score`, `reasons` and `matches` (the accounts a verification matched with) are
audit data, never shown to anything the verified member receives. `score` and
`reasons` appear in the guild's log channel and are persisted, so they also
show up in `mod.altguard.refusal`; `matches` is not persisted — it appears on
the log card only, at the moment the verdict is applied. The service
deliberately withholds all three from the browser so a bypass attempt gets no
oracle; reproducing them bot-side would break the same guarantee.

### Signal labels (`reasons`)

`reasons` only lists the signals that actually scored, and `matches` only the
accounts that weigh in the decision (a certain link, or a score ≥ 30). Each
label is rendered on the log card and in `mod.altguard.refusal` as a localized
description followed by the raw code (`modules.altguard.reasons.<code>`,
`format_reason()` in `utils/altguard_views.py`). **An unknown label is shown
as-is**, never dropped nor treated as an error — the service may add more.
Since 2026-10-27: `connection_match` (same linked third-party account),
`invited_by` (invited by this account — reinforcement only, worth nothing on its
own; never sanction on it bot-side) and `vpn_detected` (VPN or proxy unmasked).
Since 2027-01-01: `fingerprint_tampered` (a browser extension rewrites the fingerprint APIs).

---

## Inviter attribution

`POST /altguard/token` accepts an optional `inviter_id`: an alt is often invited
through its main account's link, and the service uses it **only to reinforce**
an existing link (+15 points when the two accounts already share a device,
network or third-party account).

Discord never says which invite a member used, so
`services/altguard_invites.py` (`InviteTracker`, held by the AltGuard cog as
`bot.altguard_invites`) compares `uses` counters:

- **Baseline** — taken for every AltGuard-enabled guild after startup (1 s
  between guilds) and whenever the module config loads enabled
  (`/config` or dashboard save). `on_invite_create` / `on_invite_delete` keep it
  current; `on_guild_remove` drops it.
- **On join** — once the gate role is applied, a background task re-reads
  `guild.invites()` under a per-guild lock. Exactly one invite whose counter
  went up → its creator. Zero (vanity URL, expired / single-use / deleted
  invite), two or more (simultaneous joins), a cold cache, or the member
  themselves → nothing. The comparison runs on every human join, verified or
  not, so the baseline never goes stale.
- **Storage** — `altguard_members.inviter_id`, overwritten on each join (NULL
  when unknown), read by the consent modal at submit time. It survives a
  restart between the join and the click.
- **Permission** — needs `Manage Server` to list invites. It is optional: it is
  not in `REQUIRED_BOT_PERMISSIONS`, and without it `inviter_id` is simply
  omitted. The field is never sent as `null` or empty.

---

## Configuration (`/config` → AltGuard)

Stored in `guilds.data.modules.altguard`:

| Key | Type | Required | Meaning |
|---|---|---|---|
| `channel_id` | int | ✅ | Verification channel — the only channel the unverified role may see |
| `unverified_role_id` | int | ✅ | Given on join, holds the member back |
| `verified_role_id` | int | ✅ | Given when the verification passes |
| `log_channel_id` | int | — | Verdicts and manual decisions |
| `message_id` | int | — | Bookkeeping: id of the posted panel |

The module is `enabled` only when the channel and **both** roles are set.

**The panel wording is not configurable.** Every server states the same thing
about the same data processing; only the language changes. The admin-facing
choice is where it lives, not what it says.

**The panel language is the server language**, set once in `/config` →
**Server settings** (`utils/guild_language.py`) — AltGuard carries no
`panel_locale` of its own any more. Changing it re-posts the panel, exactly
like a channel change does (`ModuleManager.apply_language_change`).

**The panel is re-posted on every save**: the old message is deleted and a fresh
one sent. That is what repairs a panel someone deleted, and the only way a
language or channel change reaches the message.

### Saving from the dashboard

The dashboard writes the same row and then notifies the bot over Redis. A write
alone is not a save: the panel, the channel overwrites and the service's view of
the guild's membership all live outside the database, and none of them would
move. The notification must carry `module_id: "altguard"` for the bot to
re-apply them — the recap comes back on `moddy:dashboard`, and it is the only
place a missing permission shows up. Exact payloads:
[ALTGUARD_INTEGRATION.md §5](../integration/ALTGUARD_INTEGRATION.md).

### Channel permissions are applied automatically

Saving the configuration runs `sync_channel_permissions()`: every channel gets
`view_channel=False` for the unverified role, and the verification channel gets
it back with `send_messages=False` — visible, readable, not writable. Setting
that by hand is how a server ends up with one forgotten channel wide open.

Only the channels that actually decide visibility are written to: categories,
channels outside a category, and channels desynchronised from their category. A
synchronised child inherits its category's denial, so re-writing it would just
burn rate limit. Channels created **later** are handled by
`on_guild_channel_create` (`cogs/altguard.py`) — otherwise the gate would
quietly develop holes over time.

Moddy needs **Manage Roles** (its own role above both gate roles) and **Manage
Channels**. The save reports how many channels were updated and how many
failed.

### Link with Auto Role

`modules/auto_role.py` asks AltGuard before handing out anything
(`_altguard_holds_back`): a human who has not passed the gate gets no auto role,
or the gate would be pointless. Bots are exempt. The roles are applied later by
`AltGuardModule._run_auto_role`, the moment the gate opens (verdict `passed` or
a manual verification). A lookup failure **fails closed** — the roles wait.

---

## Service contract

> Byte-level reference (headers, exact field types, error-code mapping,
> reproduction commands): **[ALTGUARD_INTEGRATION.md](../integration/ALTGUARD_INTEGRATION.md)**.

Two transports, four messages. `ALTGUARD_BOT_TOKEN` and `ALTGUARD_API_URL` live
in the environment ([docs/infra/RAILWAY.md](../infra/RAILWAY.md)); the Redis is the one the bot
already uses ([docs/integration/REDIS_COMMUNICATION.md](../integration/REDIS_COMMUNICATION.md)).

### `POST /altguard/token` (bot → service)

```json
{"discord_user_id": "987...", "guild_id": "123...",
 "consent_version": "2026-10-27", "consent_at": "2026-10-27T14:00:00Z",
 "inviter_id": "555...", "bot": "moddy"}
```

→ `{"authorization_url": "...", "expires_at": "..."}`.

`inviter_id` is optional and omitted when unknown.
`bot` names the app that asked for the verification — `"moddy"` (Moddy) or
`"minibot"` (the AltGuard mini-bot). It is a fixed constant per process
(`BOT_MODDY` / `BOT_MINIBOT` in `services/altguard_client.py`, passed as
`bot_name=` when the client is built), never inferred at runtime. The service
only uses it to show that app's logo on the verification page (missing or
unknown → Moddy's logo); it has no effect on the score or the verdict and is not
stored. Preview: `https://verify.moddy.app/demo?bot=minibot`.
`401` invalid token · `400` malformed call — the body names the faulty field (never retried automatically) ·
`429` quota (5 calls / 10 min / user, `Retry-After` honoured). The URL is never
reused: an expired link means a new consent screen and a new call.

`CONSENT_VERSION` in `services/altguard_client.py` must be bumped whenever the
consent wording in `locales/*.json → modules.altguard.consent` changes
materially — the service stores it as proof of what was agreed to.

### `POST /altguard/vpn-link` (bot → service)

`{"discord_user_id", "guild_id", "inviter_id"?, "bot"}` → `{"url", "expires_at"}`.
Staff only (`mod.altguard.link`). No consent is sent: the page behind `url`
collects it before Discord. Only the VPN refusal is lifted.

### `POST /altguard/membership/resync` (bot → service)

```json
{"guild_id": "123...", "active_discord_user_ids": ["987...", "654..."]}
```

The **complete** set of current members, not a diff. Sent hourly and two
minutes after startup. A guild whose member cache is incomplete is *skipped*
rather than reconciled against a lie: an under-filled list would mark real
members as `left`.

### `altguard:verdict` (service → bot)

```json
{"verification_id": "uuid", "guild_id": 123, "discord_user_id": 987,
 "verdict": "passed | flagged | blocked", "score": 62,
 "reasons": ["cookie_match"], "enforced": true,
 "matches": [{"discord_user_id": 456, "score": 62, "reasons": ["cookie_match"]}]}
```

Routed by `bot._handle_altguard_verdict` → `AltGuard.handle_verdict`.

- `parse_verdict` refuses a payload without a usable `verification_id`,
  `verdict` or ids, and **defaults `enforced` to `false`**: an ambiguous message
  logs, it never sanctions.
- `enforced=false` is the service's shadow mode — the verdict is logged and
  nothing is applied: no role change, no message, no state write.
- `matches` — the accounts the verification matched with, most-linked first,
  up to five, always `[]` on a `passed` — is read defensively with
  `verdict.get('matches', [])` and rendered on the log card only (§ "What the
  member never sees"). Read with `.get(...)` rather than `[...]` so a bot
  deployed ahead of the service degrades to no matches shown instead of
  raising.
- **Idempotency** is the `verification_id` primary key of
  `altguard_verifications`: a replayed message (Redis reconnect, service retry)
  inserts nothing, and processing stops there.

> Since the AltGuard `005` migration, unconfigured guilds send `enforced:
> true` by default (it used to be `false`), so a verdict starts applying for
> real, immediately, on every already-configured guild the moment the service
> deploys. Set `shadow_mode = true` in `altguard.guild_config` to observe a
> guild before letting it sanction — see
> [ALTGUARD_INTEGRATION.md](../integration/ALTGUARD_INTEGRATION.md).

### `altguard:membership` (bot → service)

```json
{"event": "membership", "guild_id": 123, "discord_user_id": 987,
 "state": "active | left | kicked | banned", "occurred_at": "..."}
```

`active` on join (including a return), `banned` on `on_member_ban`, and on
`on_member_remove` the audit log tells a kick from a voluntary leave — a
departure already reported as a ban is skipped rather than sent twice. Events
about accounts AltGuard has never verified are ignored on its side, so nothing
is filtered here. A ban is only undone by an explicit later `active` (the
account rejoining) — a resync never resurrects a banned account.

---

## Database

`altguard_verifications` — one row per verdict (audit + idempotency key + the
"refusal id" staff look up):

| Column | Notes |
|---|---|
| `id` (PK) | the service's `verification_id` |
| `guild_id`, `user_id` | Discord ids |
| `verdict` | `passed` / `flagged` / `blocked` |
| `score`, `reasons` | audit only — never shown to the member |
| `enforced` | false = shadow mode |
| *(not persisted)* `matches` | carried on the verdict payload only, rendered straight to the log card — not stored in this table |
| `created_at` | |

`altguard_members` — the gate state the bot acts on:

| Column | Notes |
|---|---|
| `guild_id`, `user_id` (PK) | |
| `status` | `pending` / `verified` / `flagged` / `blocked` |
| `source` | `service` / `server_staff` / `moddy_staff` |
| `verification_id`, `decided_by` | what/who decided |
| `inviter_id` | who created the invite of the current join (public id, NULL when unknown) — sent with the token call |
| `created_at`, `updated_at` | |

---

## Commands

### Server side — `/altguard` (requires **Kick Members** — the same Discord
permission that covers approving/rejecting membership applications)

| Command | Effect |
|---|---|
| `/altguard verify <member>` | Let a member through manually (`source=server_staff`), then hand them to Auto Role |
| `/altguard unverify <member>` | Send them back behind the gate |
| `/privacy` (the person themselves) | Erases their AltGuard data and sends them back behind every gate the service had opened; flagged, blocked and staff-verified members do not move ([PRIVACY.md](PRIVACY.md)) |

### Moddy staff — `mod.altguard` (permission node `altguard_manage`)

*Validate / cancel AltGuard* on the `/team user` and `/team server` cards →
**Moderation**; a refusal opens from its id with `/team find`.

| Command | Effect |
|---|---|
| `mod.altguard.verify <user> <guild>` | Same, from outside the server (`source=moddy_staff`) |
| `mod.altguard.unverify <user> <guild>` | Idem |
| `mod.altguard.link <user> <guild>` | A verification link that accepts a VPN, for someone whose network blocks the site. Everything else is checked. Works for that account only, until a verdict or 24 h. Gate run by the AltGuard mini-bot: `@AltGuard mod.altguard.link …` |
| `mod.altguard.refusal <verification_id>` | The only place a decision is explained: verdict, score, signals, enforcement, current state |

---

## Views

| View | Persistent | Auth |
|---|---|---|
| `AltGuardPanelView` | ✅ | public — the clicker is the subject of the verification |
| `AltGuardConfigView` | ✅ | guild permissions, re-checked on every interaction |
| `AltGuardConsentModal` | modal | documented exclusion ([docs/guides/PERSISTENT_VIEWS.md](../guides/PERSISTENT_VIEWS.md)) |

The ephemeral link card and the log cards are plain `LayoutView`s with no
interactive children beyond a link button — nothing to restore.

---

## Tests

```bash
pytest tests/test_altguard.py tests/test_altguard_invites.py tests/test_persistent_views.py -q
```

Covers verdict parsing (including the shadow-mode default), the membership
payload, gate-role idempotency, the join gate, shadow mode changing nothing,
the Auto Role hold-back (and its fail-closed path), and the fact that the
member-facing link card carries no score.
