# Typed sanctions without a reason

## Done

- `@Moddy kick @member` (and `ban`, `mute`, `warn`) applies at once with
  `No reason specified` instead of posting an *Open* button.
- An **Edit reason** button under that confirmation changes the case, the member's
  DM and the confirmation (`moderation.sanction_reason`, `utils/sanction_reason_views.py`).
- The slash commands are unchanged: no reason still opens the form.

## Decisions

- The default reason is in English on every server, asked by the owner.
- Whoever may apply the sanction may edit its reason, not only its author.
- The edited DM is recorded as a new notification, so a report shows what was read.

## Known limits

- Discord's audit log keeps the first reason. A kick has no case.
- The *Open* card shows the bot's global name, not its server nickname
  (`bot.py::guild_prefix`): left as is.
