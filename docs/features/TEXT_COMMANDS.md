# Moderation in text (`!ban`, `!unban`, `!note`…)

How every command works in text (prefix, parsing, permissions, *Open* button)
is in [docs/guides/TEXT_COMMANDS.md](../guides/TEXT_COMMANDS.md). This page only
lists what moderation adds to it.

## Slash commands, typed

`!ban`, `!kick`, `!mute`, `!warn`, `!cases`, `!clear`, `!lock`, `!unlock` and
`!slowmode` and `!untempban` run the slash command itself.

| Command | Extra aliases |
|---|---|
| `!ban <user> [duration] [reason]` | `bannir`, `tempban` |
| `!kick <member> [reason]` | `expulser` |
| `!mute <member> [duration] [reason]` | `timeout`, `to`, `exclure` |
| `!warn <user> [reason]` | `avertir` |
| `!untempban <user> [reason]` | `detempban` |
| `!cases [case] [user]` | `case`, `dossier`, `dossiers`, `history`, `historique`, `sanctions` |
| `!clear <amount>` | `purge`, `clean`, `effacer`, `nettoyer` |
| `!slowmode <duration>` | `slow`, `lent` |

- Without a reason, a sanction applies at once with `No reason specified` (always in
  English) and its confirmation gets an **Edit case** button: reason, duration (ban,
  mute; counted from now) and proofs. An empty field changes nothing. It is for
  whoever may apply that sanction and survives a restart. The case, the Discord
  timeout, the member's DM and the confirmation follow (action
  `moderation.sanction_edit`); Discord's audit log cannot be edited. A kick has no
  case: its button only edits the reason.
- `!untempban` / `/untempban` only lift a **temporary** ban known to a case (a
  permanent one is refused); the case is revoked and the member is DMed an invite
  with the reason. `!unban` lifts any ban and sends nothing.
- `!ban` and `!warn` also reach someone who left the server.
- Files attached to a typed sanction are recorded as proofs
  on the case and sent with the DM.

## Text only

`cogs/text_moderation.py`. No slash twin; each one runs a `moderation.*` action
(`services/moderation_actions.py`), so permissions, hierarchy and the
`action_runs` audit are shared. Answers are public and in the server language,
except the case browser, which is private.

| Command | Aliases | Permission |
|---|---|---|
| `!unban <user> [reason]` | `debannir`, `débannir`, `deban` | `ban_members` |
| `!unmute <user> [reason]` | `untimeout`, `demute`, `démute` | `moderate_members` |
| `!unwarn <user> [#case] [reason]` | | `moderate_members` |
| `!caselist [moderator]` | | `manage_messages` |
| `!note <case> <text>` | `comment`, `commenter` | `manage_messages` |
| `!proof <case> [link]` (or attached files) | `setproof`, `preuve` | `manage_messages` |
| `!delproof <case>` | | `manage_messages` |

## Audit log sync

`cogs/case_sync.py` mirrors sanctions done by hand into cases. It skips what
Moddy itself just did (`sanction_service.mark_initiated`), including an unban
and the removal of a timeout, so a lift is not recorded twice.

## Not done

`/ban`, `/kick`, `/mute`, `/warn` call `services/sanction_service.py` directly,
so they write no `action_runs` row (MDY-210).

Tests: `tests/test_text_moderation.py`.
