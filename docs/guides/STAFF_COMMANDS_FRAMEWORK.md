# Staff Commands Framework

The staff command system is built around a single, scalable engine that
exposes every staff command through **two transports** from **one definition**:

- **Message command** — `@Moddy t.user …`, `@Moddy d.eval …` — available everywhere
  Moddy is. Each bot answers its own mention only: on a test bot, write
  `@TestBot d.eval …`.
- **Slash command** — `/team user …`, `/dev eval …` — synced **only** to **OFFICIAL** Moddy
  servers (guilds carrying the `OFFICIAL` attribute).

Each command lives in its own file under `staff/commands/<type>/`. Adding a
command is: drop a file, decorate the class, implement `execute`. The engine
handles routing, permissions, audit logging, localization, the `incognito`
option, and error handling.

---

## Commands and actions

| Type | Slash | By message | Files |
|------|-------|-----------|-------|
| `STAFF` | `/team <name>` | `@Moddy <name>` | `staff/commands/{hub,team,com,mod}/` |
| `DEV` | `/dev <name>` | `@Moddy d.<name>` | `staff/commands/dev/` |
| `TEAM`, `MODERATOR`, `MANAGEMENT` | none | none | actions, run by a button of a card |

An **action** is a `StaffCommand` like any other (same permission check, same audit
log, same `execute`), reached through a button. A `/team` command opens a **card**
with `cards.attach(ctx, view, "<card>", target)`.

### Adding a button

1. Declare the command (`command_type`, `name`, `permission`, `options`).
2. Add an `Action` to the right card in `staff/framework/layout.py`: `option` receives
   what the card is about, `fixed` holds values known in advance, `ask` the options
   asked in a form first, `confirm` / `danger` / `here_only` as needed.
3. Add `staff.hub.actions.<key>.label` / `.hint` in the 5 locales.
4. `pytest tests/test_staff_hub.py`, then draw the card (CLAUDE.md rule 15).

Lines are filled automatically (`_rows`: 5 buttons at most, fewer when labels are long). A card with many actions folds them in sections; a
section with a single action runs it directly. A click never rewrites the
card: sections and actions answer in a private message (only the refresh button
reads the card again in place).

Slash names and descriptions are localized in `locales/commands/` (names stay in
English, so they match the docs). `/dev` descriptions are translated in French,
Spanish, Portuguese and German; the other languages show English.

Slash commands are **ephemeral by default**. Every staff slash command carries
an auto-injected `incognito` boolean option (default `true` = ephemeral). Pass
`incognito: false` to make the response public.

Language: a slash command or a button answers in the reader's Discord language. A
message carries none, so it uses the language forced in `/preferences`, else the
server's, else English (`resolve_message_locale`).

---

## Anatomy of a command

```python
# staff/commands/dev/reload.py
from staff.framework import StaffCommand, SlashOption, staff_command, design, CommandType

@staff_command
class ReloadCommand(StaffCommand):
    command_type = CommandType.DEV          # routes to /dev + d.
    name = "reload"                         # /dev reload  •  d.reload
    description = "Reload a bot extension." # shown in Discord's command list
    aliases = ("re",)                       # optional extra message aliases
    permission = "dev_reload"               # node checked before running
    sensitive = False                       # redact args in the audit log
    options = [
        SlashOption("extension", "string", "Extension to reload, or 'all'.",
                    required=False, default="all"),
    ]

    async def execute(self, ctx):           # runs identically for both transports
        ext = ctx.opt("extension")
        ...
        await ctx.send(view=design.success("Done", f"`{ext}` reloaded."))
```

### `StaffContext`

`ctx` abstracts the transport:

| Attribute / method | Description |
|--------------------|-------------|
| `ctx.opt(name, default)` | Option value (slash) or parsed message arg |
| `ctx.send(view=…, content=…)` | Reply/respond — returns the `Message` for later edits, or `None` if the staffer deleted their command meanwhile (always guard `if msg:` before editing) |
| `ctx.open_modal(factory, label=…)` | Slash opens the modal; message sends a button that opens it |
| `ctx.defer(thinking=True)` | Defer response for long operations |
| `ctx.locale` | Language of the answer (see above) |
| `ctx.author` | The invoking user |
| `ctx.guild`, `ctx.channel` | Guild and channel |
| `ctx.bot` | Bot instance |
| `ctx.is_slash` | `True` when invoked via slash |
| `ctx.incognito` | `True` when response should be ephemeral |

### Deleting a command deletes its answers

A message command is tracked from dispatch (`begin_command`) to the last thing
it sends. Deleting the command message deletes **every** message the bot sent
for it — not just the last one — and a reply that lands *after* the deletion
(the report at the end of a `t.role` window, a long `/dev sync`) is sent and
removed again, because Discord offers no way to un-send something already in
flight.

Two consequences for command authors:

- `ctx.send` returns `None` in that case. Guard before editing.
- Anything sent outside `ctx.send` — a card posted with `channel.send` — is
  **not** tracked. Call `cog.track_response(ctx.message.id, msg)` when it should
  disappear with the command, and leave it alone when it should not
  (the public proof of `/team flex`, the `t.access` card an administrator answers).

See [`staff/base.py`](../../staff/base.py) and
[`tests/test_staff_response_tracking.py`](../../tests/test_staff_response_tracking.py).

### SlashOption types

`SlashOption(name, type, description, required=False, default=None, choices=None)`

| `type` value | Python annotation |
|---|---|
| `string` | `str` |
| `integer` | `int` |
| `boolean` | `bool` |
| `number` | `float` |
| `user` | `discord.User` |
| `member` | `discord.Member` |
| `channel` | `discord.abc.GuildChannel` |
| `role` | `discord.Role` |
| `attachment` | `discord.Attachment` |

`choices=[...]` turns the option into a fixed-choice list (Literal type).

For commands with multiple arguments, override `parse_message(self, raw)` to
map the raw string to the options dict.

### Groups of actions

`group = "case"` only gives the action its identity (`mod.case.create`): it is what the
layout, the audit log and `denied_commands` refer to.

### Slash-only commands

If a command makes no sense on the message transport (e.g. requires an
attachment option), check `ctx.is_slash` at the top of `execute` and return
early with a plain message. The message router will still route it but will
receive the early-exit response.

---

## Design helpers (`staff.framework.design`)

Standardized Components V2 panels with coloured accent bars and
`### <emoji> Title` headers.

| Helper | Accent |
|--------|--------|
| `design.success(title, description)` | Green |
| `design.error(title, description)` | Red |
| `design.warning(title, description)` | Yellow |
| `design.info(title, description)` | Blue |
| `design.loading(title, description)` | Grey |
| `design.panel(kind, title, description, fields=[], footer=None)` | Any kind |
| `design.permission_denied(locale, reason)` | Red |
| `design.invalid_usage(locale, usage)` | Red |
| `design.make_container(accent)` | Returns a bare `ui.Container` |

All helpers return a `BaseView`. Pass `fields=[{"name": "…", "value": "…"}]`
for additional sections. Use `make_container` + action rows for custom
interactive layouts.

---

## OFFICIAL-only slash sync

The framework cog publishes its slash groups on `bot.staff_slash_groups`.
They are **never** added to the global command tree. During per-guild sync
(`bot.sync_guild_commands`) the groups are added only to guilds whose id is
returned by `bot.get_official_guild_ids()` (the `OFFICIAL` guild attribute).

Mark a server as official: `/dev official <guild_id> add`.

---

## Permissions

Centralized in the dispatcher: `StaffAccess.refusal(type, name, permission)`
(`utils/staff_permissions.py`), one database snapshot per command or click.

- `STAFF` commands: any staff member, plus the node when `permission` is set.
- `DEV` commands: Admins, or a Developer holding `dev_<name>`.
- Actions: the holder of `permission` (Managers hold every non-dev node).

Persistent components re-derive the authorization on every click with
`has_staff_node(bot, user_id, node)`. Roles and nodes:
[STAFF_SYSTEM.md](STAFF_SYSTEM.md#roles).

---

## Audit logging

Every invocation is logged automatically by the dispatcher via
`utils/staff_logger.py`. Set `sensitive = True` on a command to redact its
arguments (used by `sql` and `eval`). **Commands must not log themselves.**

---

## Inventory

`/team` commands and every button: [STAFF_SYSTEM.md](STAFF_SYSTEM.md#the-cards).
`/dev` commands: one file each in `staff/commands/dev/`, listed with their node in
[STAFF_SYSTEM.md](STAFF_SYSTEM.md#what-each-role-opens). `cogs`, `minibots` and `emoji`
each do everything about their subject, through an `action` option (or an image).

## `d.jsk`: how the code of a message is read

`staff/commands/dev/jsk.py::message_code` accepts the code bare, in backticks, in a code
block (any language tag, text after the block ignored), with the whole command pasted
again in front of it, or in an attached `.txt` / `.py` file (Discord turns a message that
is too long into `message.txt`). A failure is logged by its kind only, never with the code.
