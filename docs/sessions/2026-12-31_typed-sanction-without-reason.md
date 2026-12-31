# Typed sanctions without a reason

## Done

- `@Moddy kick @member` (and `ban`, `mute`, `warn`) applies at once with
  `No reason specified` instead of posting an *Open* button.
- An **Edit case** button under that confirmation changes the reason, the duration
  and the proofs; the timeout, the member's DM and the confirmation follow
  (`moderation.sanction_edit`, `utils/sanction_edit_views.py`).
- The slash commands are unchanged: no reason still opens the form.

## Decisions

- The default reason is in English on every server, asked by the owner.
- Whoever may apply the sanction may edit it, not only its author.
- The edited DM is recorded as a new notification, so a report shows what was read.

## Known limits

- Discord's audit log keeps the first reason. A kick has no case: only its reason is editable.
- The *Open* card shows the bot's global name, not its server nickname
  (`bot.py::guild_prefix`): left as is.
