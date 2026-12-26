# Text commands: merge of main into the MDY-190 branch

## Done
- Merged `main` twice. It had gained a second text-command system, limited to
  moderation (`cogs/text_moderation.py` with its own parser, surface `prefix`).
  Decision of the owner: the generic adapter replaces it.
- What only that system had is now declared in the generic one: `!unban`,
  `!unmute`, `!unwarn`, `!caselist`, `!note`, `!proof`, `!delproof` (text only),
  its aliases, files of a sanction kept as proofs, `!ban` / `!warn` on someone
  who left, `/cases user:`.
- Made what landed on `main` work in text: `/help` categories, modmail relay
  skipping commands, modmail staff server, `/backup` and `/mass`, `/ticket move`.

## Follow-ups
- `moderation.ban/kick/timeout/warn/clean/lock/unlock/slowmode` actions have no
  surface now (kept for Shades; `/ban` and friends: MDY-210).

## Text command setting

- `/config` → Server settings: mention (new default), custom prefix, or disabled.
- Stored in `guilds.data.settings.text_commands`; announced with `settings_updated`.
  Replaces `guilds.data.config.prefix`, which nothing could write from Discord.
- `!` is no longer a default, in servers and in DMs.
- Follow-up: backend and dashboard.
