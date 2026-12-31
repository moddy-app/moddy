# Text commands — one declaration, `/ban` and `!ban`

A command is declared once, as a normal `app_commands` command. It then exists
as a slash command **and** as a text command, behind a mention of the
bot (`@Moddy ban @user 7d spam`) or the server's own prefix (`!ban …`). `/help` reads
the same declarations. (MDY-190)

Code: `actions/adapters/text/` (next to `adapters/slash.py`),
`moddy/app_commands.py` (`surfaces`, `Duration`), `utils/prefix.py`,
`cogs/help.py` + `utils/help_views.py`. Tests: `tests/test_text_commands.py`,
fakes in `tests/text_fakes.py`.

## Writing a command

Nothing to add. Its parameters, permissions, checks and callback are read from
the declaration. Options, all in one line:

```python
from moddy.app_commands import Duration, surfaces

HELP_CATEGORY = "moderation"          # once per cog file: its place in /help

@app_commands.command(name="clear", description="…")
@surfaces(aliases=("purge",))         # more names in text
@surfaces("slash")                    # slash only
@surfaces("text")                     # text only
@surfaces(private=True)               # the answer is for the author alone
@surfaces(category="web")             # another category than its file's
```

- Categories: `CATEGORY_ORDER` in `utils/help_views.py`, or `module:<id>`. A
  command published by a module is filed under it automatically. A test fails
  for a command without a category.
- **Translated names are aliases** (`!bannir`, `!aide`), from
  `locales/commands/{fr,es-ES,pt-BR,de}.json`. A real name always beats a
  translation; two equal translations are settled by the server language.
- A duration parameter is annotated `Duration`: the callback receives a
  normalized string (`7j` → `7d`, `perm` → `permanent`).
- A `user: str` parameter that needs a slash autocomplete is annotated
  `UserRef`: in text it is one word, so the words after it are not swallowed.
- A group is one surface: put `@surfaces` on the whole group. A text-only
  sub-command in a published group raises `TypeError` at startup.

### What the callback receives

`TextInteraction` (`interaction.py`) offers what callbacks use of
`discord.Interaction`: `response`, `followup`, `original_response`, `user`,
`guild`, `channel`, `permissions`, `namespace`, `extras`… It is not a subclass.
To tell them apart: `interaction.extras.get("surface") == "text"`, or
`invocation_message(interaction)` for the typed message.

| The callback does | In text |
|---|---|
| public answer | reply to the message, pinging nobody |
| `ephemeral=True`, nothing to click | public reply (errors, confirmations) |
| `ephemeral=True` with buttons or menus | an **Open** button |
| `send_modal` | an **Open** button |
| `incognito` option | hidden; `False`, or `True` when `private=True` |

**The Open button** runs the command again, from the start, with the click's
real interaction. Only the author may use it. The message, the permissions and
the module are read again, and it survives a restart.

> **Rule:** a command must not change anything *before* a modal or a private
> answer with buttons, or the click does it twice. Put the check first, or stop
> with `if await answer_on_click(interaction): return`.

## Around the command

- **Listeners that read ordinary talk** must skip typed commands:
  `await bot.text_commands.is_command(message)`. The modmail relay does, else
  `!ticket close` would be sent to the member.
- **Slow command with a private answer**: call `answer_on_click()` before the
  work (`/backup`, `/mass`), or it runs twice and posts a loading card publicly.
- **A module's commands on another server** (`command_hosts`, the modmail staff
  server) work in text there too.
- **Autocomplete does not exist in text**: a callback with such an option must
  accept what a person types (`/ticket move` takes the category's name).

## How a line is read

1. Users, roles, channels, numbers, booleans, choices and durations take one
   word each, in any order (`!ban 7d @user spam` works).
2. The first free text takes the rest of the line.
3. Any option can be named: `reason:spam`, `duration:"2 days"`. An option
   declared after a *required* free text can **only** be named, otherwise its
   words would be taken out of the text.
4. Files come from the message, else from the message it replies to.

Ranges, lengths, choices and channel types are enforced as Discord does. A
channel the author cannot see is "not found". A mistake answers with the
reason and the expected syntax.

## Permissions: the same as the slash command

Discord checks these before a slash command reaches the bot, so
`permissions.py` does it for text:

- `default_permissions` (on the group for a sub-command), in the channel;
- the overrides of *Server settings → Integrations*, cached and dropped by the
  gateway event. A command-level rule replaces the default permissions; an
  app-level rule can only restrict;
- `guild_only`, contexts, then the tree's own `interaction_check` (suspension,
  dev mode) and the command's checks.

Then the callback runs: its Guard, hierarchy checks and audit are untouched
(`action_runs.surface` = `text`; statistics and logs say `prefix`).

Moddy stays silent when: the command does not exist here or its module is off
(another bot may share the prefix), Moddy cannot write, or the member lacks
*Use Application Commands* in the channel. Six commands per 10 seconds per
member; one notice, then silence.

## Prefix

``guilds.data.settings.text_commands``, set in `/config` → *Server settings*
(and the dashboard):

```json
{ "mode": "mention", "prefix": null }
```

| `mode` | Text commands answer |
|---|---|
| `mention` (default, also when absent) | a mention of Moddy only |
| `custom` | `prefix`, and the mention |
| `disabled` | nothing (staff commands are not concerned) |

A valid prefix: 1 to 10 printable characters, no space, not starting with `/`
or `<@` (`utils/prefix.py`). An invalid one falls back to `mention`. DMs always
use `mention`.

**Backend contract**: validate, write the object, then publish on `moddy:bot`:

```json
{ "type": "settings_updated", "guild_id": "123456789012345678" }
```

The bot drops its cached value at once. Without the event the change applies
within 10 minutes.

## Why not `commands.hybrid_command`

discord.py's native answer to "one command, two surfaces" was compared:

| | `hybrid_command` | this adapter |
|---|---|---|
| Callback | takes a `Context`: all ~90 commands rewritten | unchanged |
| `actions/` (Guard, audit, shades) | built on an interaction; `ctx.interaction` is `None` in text | same path, surface `text` |
| Discord-side permissions | `default_permissions` and Integrations overrides ignored in text | applied |
| Modules on some servers only | text command exists everywhere | follows the module |
| Modals, private answers | impossible in text, handled by hand in each command | Open button |
| Arguments | strict order, English converter errors | any order, durations, translated usage |
| Aliases, translated names | one list, by hand | from the localization files |

Cost of our choice: we own the parser and `TextInteraction`. A discord.py
upgrade must keep `Command._do_call`, `_check_can_run` and `_params`; the test
suite uses all three.

## Not text commands

Context menus, staff commands (`@Moddy t.help`, their own framework),
`/webhook` (its option is a secret URL) and `/testerror`.

## Deleting a typed command

Deleting the typed message deletes what Moddy answered to it: replies,
follow-ups, errors and the "Open" card (`actions/adapters/text/replies.py`).
Bulk deletions count. The ids are kept in memory and in Redis
(`moddy:text:replies:<message id>`) for 7 days. A command only has to answer
through its interaction: a message it posts with `channel.send` (a `/lock`
notice, a panel) stays, and so does an answer published after the "Open" click.
