# Text moderation commands (`!ban`, `!mute`, `!clear`…)

Moderation typed in a channel, with the server's prefix (`!` by default,
`guilds.data.config.prefix` when set) or a mention of Moddy. Modelled on the
commands of the "Manage" bot, drawn with Moddy's design.

| Layer | Where |
|---|---|
| Reading what was typed | `cogs/text_moderation.py`, `core/textcmd/parsing.py` (pure) |
| What runs | `services/moderation_actions.py`, `services/channel_actions.py` (actions) |
| Surface | `actions/adapters/prefix.py` (`Actor(surface="prefix")`, counts as human) |
| Sanctions | `services/sanction_service.py`, shared with `/ban` `/kick` `/mute` `/warn` |
| Cards | the slash commands' own cards (below) |

The cog never calls Discord for a sanction itself: it parses, then
`run_message()` goes through the Guard, the validation, the handler and the
`action_runs` audit like any other action.

## Commands

| Command | Aliases | Member permission | Moddy permission |
|---|---|---|---|
| `!ban <member> [duration] <reason>` | `bannir`, `tempban` | `ban_members` | `ban_members` |
| `!unban <member> [reason]` | `debannir`, `débannir`, `deban` | `ban_members` | `ban_members` |
| `!untempban <member> [reason]` (also `/untempban`) | `detempban` | `ban_members` | `ban_members` |
| `!kick <member> <reason>` | `expulser` | `kick_members` | `kick_members` |
| `!mute <member> <duration> <reason>` | `timeout`, `to`, `exclure` | `moderate_members` | `moderate_members` |
| `!unmute <member> [reason]` | `untimeout`, `demute`, `démute` | `moderate_members` | `moderate_members` |
| `!warn <member> <reason>` | `avertir` | `moderate_members` | — |
| `!unwarn <member> [#case] [reason]` | — | `moderate_members` | — |
| `!case <case>` | `dossier` | `manage_messages` | — |
| `!cases [member]` | `historique`, `history`, `sanctions`, `dossiers` | `manage_messages` | — |
| `!caselist [moderator]` | — | `manage_messages` | — |
| `!note <case> <text>` | `comment`, `commenter` | `manage_messages` | — |
| `!proof <case> <link or file>` | `setproof`, `preuve` | `manage_messages` | — |
| `!delproof <case>` | — | `manage_messages` | — |
| `!clear <amount> [member] [bots\|links\|attachments]` | `clean`, `purge`, `nettoyer` | `manage_messages` (channel) | `manage_messages`, `read_message_history` (channel) |
| `!lock [#channel] [duration] [reason]` | `verrouiller` | `manage_channels` (channel) | `manage_roles` (channel) |
| `!unlock [#channel]` | `deverrouiller`, `déverrouiller` | `manage_channels` (channel) | `manage_roles` (channel) |
| `!slowmode <duration\|0> [#channel]` | `slow`, `lent` | `manage_channels` (channel) | `manage_channels` (channel) |
| `!help` | `aide`, `modhelp` | any of the above | — |

`<member>` is a mention or an ID. Someone who left the server can still be
banned, warned, unbanned and unwarned.

`!unban` lifts any ban and sends nothing. `!untempban` and `/untempban` run
`moderation.untempban`: only a **temporary** ban known to a case (a permanent
one is refused), the case is revoked and the member is DMed an invite with the
reason. `/untempban` offers the server's temporary bans as autocomplete.

## Rules

- **Always on**, no `/config` switch: the Discord permission is the gate. A
  command typed without it is answered with the refusal; `!help` stays silent
  for someone who can use none of the commands.
- **Guild only.** DMs are ignored.
- **Hierarchy**: never the owner, never yourself, never Moddy; your highest
  role must be above the target's. Moddy's role must be above too, except for
  a warning (Moddy does nothing on Discord). An administrator cannot be timed
  out (Discord refuses it).
- **Durations** need a unit: `30m`, `2h`, `7d` / `7j`, `1w`, `2mo`, `1y`,
  combined `1d12h`. So a reason starting with a number is never eaten.
  `perm` is accepted on `!ban`. A timeout is 28 days at most.
- **Proofs**: files attached to `!ban` / `!mute` / `!warn` are recorded on the
  case (up to 10) and sent with the DM.
- **Sanctions** give the same case, audit log reason and DM as the slash
  commands. A kick records no case. Lifting a sanction sends no DM, except
  `untempban` (above).
- **Answers** are public, in the **server** language, and mention nobody.
  Permission names use Discord's own wording (`permission_name`).
## Cards: the slash commands' own

| Answer | Same card as | Code |
|---|---|---|
| Sanction applied | `/ban` `/kick` `/mute` `/warn` confirmation (green) | `utils/sanction_cards.py`, used by both |
| Lift, comment, proof | the same confirmation card | `done_card` |
| Hierarchy, permission of Moddy, Discord refusal | `/ban` error cards and texts | `refusal_card` |
| Missing member permission | `MissingPermissions`, or `/cases` refusal | `refusal_card` |
| `!clear` `!lock` `!unlock` `!slowmode` | the slash cards and error texts | `utils/clean_views.py`… |
| `!case` `!cases` `!caselist` | `/cases` | `utils/cases_views.py` |
| `!help` | `/moddy` layout: collapsible section per family | `help_card` |
  `!clear` deletes the command message and its answer disappears after 15 s.
  `!lock` / `!unlock` typed in the channel concerned only react: the notice
  posted in the channel already says it.
- **`!cases` / `!case` / `!caselist`** open the case browser of `/cases`
  (buttons for the author only). After a restart it checks `manage_messages`
  again. The moderator filter of `!caselist` does not survive a restart: the
  browser then shows the server's cases.
- A global suspension blocks them like every prefix command
  (`cogs/blacklist_check.py`).

## Audit log sync

`cogs/case_sync.py` mirrors sanctions done by hand into cases. It skips what
Moddy itself just did (`sanction_service.mark_initiated`), including `unban`
and the removal of a timeout, so a lift is not recorded twice.

## Not done

- `/ban`, `/kick`, `/mute`, `/warn` still run their modal directly (same
  service, but no `action_runs` row). Full "declare once" is MDY-210.
- Changing the prefix from `/config` or the dashboard (MDY-211, MDY-212).
- A general `/help` (MDY-264).

## Tests

`tests/test_text_moderation.py`: parsing, the permission matrix of every
command, sanctions and lifts run for real against Discord stand-ins,
`Forbidden` never confirmed, cases of another server, channel commands, texts
in the 5 locales. Typed messages also go through discord.py itself
(`test_a_typed_message_reaches_the_command`): the command callbacks are built
by a decorator, and calling them directly would hide a parsing mistake.
