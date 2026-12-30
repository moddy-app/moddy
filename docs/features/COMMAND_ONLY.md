# Command-only channels (`command_only`)

A message typed in a listed channel (or one of its threads) is deleted.

| Setting | Default | Meaning |
|---|---|---|
| `channel_ids` | `[]` | Up to 25 text, announcement or voice channels |
| `exempt_role_ids` | `[]` | Roles allowed to write (Manage Messages always is) |
| `warning` | `true` | 5 s notice, once per member and channel per window |
| `delete_bots` | `false` | Also delete other bots and webhooks, except slash answers |

- Without a channel the config is stored but the module does not run
  ("to complete" on the dashboard).
- `/config` opens a three-step wizard until a channel is set: channels, notice
  (default yes), other bots (default no). Each step is saved at once.
- Slash commands create no message. Moddy's own messages are never deleted.
- Typed Moddy commands run, and their answer stays (`ReplyTracker.keep`).
  Typed commands of **other** bots are deleted like any message.
- A removed message earns no XP or money and gets no automatic reply
  (transcription, translation, music links…). Automod still reads it.
- Needs View Channel and Manage Messages in each channel.
- Server logs record these deletions like any other.

Code: `core/commandonly/rules.py`, `modules/command_only.py`,
`modules/configs/command_only_config.py`.

**Backend / dashboard:** module id `command_only`, stored in
`guilds.data.modules.command_only`, ids above.