# /cases, /mycases and /library redesign, sanction icons

**Asked by the owner**: screens that are very easy to use, no more gradient dots but
elegant status icons, the server-log sanction icons in white and full size, used
everywhere in the bot, and a warning icon drawn in the same style.

**Done**
- `/cases`, `/mycases` (and `!case`, `!cases`): one *Open* button per case, the member
  or server picked under the list, a case screen titled after its sanction, empty
  sections and useless buttons hidden.
- `/library`: one *Open* button per message, search, confirmation before a deletion,
  ids folded away.
- `/mod case view` and `list`: same look, no raw database value left.
- `utils/sanction_icons.py`: the only source of the sanction icons (cases, `/ban` answers,
  sanction / expiry / Automod DMs, Automod and Appeals config, global sanctions) and
  of the status icons. New `sanction_warn` (a member and a warning sign) and
  `sanction_kick`. `SANCTION_DM_EMOJIS` is gone.

**Bugs fixed on the way**
- `/library`: opening a message did nothing on a private answer (edited through the
  channel, the error was hidden).
- The Evidence button was active for a proof the panel could not show.
- A long case could go over 4,000 characters or 40 components: now cut.

**Decisions**
- Adding / revoking a sanction from `/cases` still only changes the case (as before);
  the modals now say it. Applying it on Discord would be a separate change.
- A `DynamicItem` in a view edited in place unregisters its template for the whole
  bot: the list holds a plain button (docs/guides/PERSISTENT_VIEWS.md).
- Server-log messages keep their own grey icons.

**Left**: the gradient dots `GREEN_STATUS` / `YELLOW_STATUS` / `RED_STATUS` are still in
`/company` and a few staff commands. The icons were only seen in the preview
tool: check them on the test bot after the first start uploads them.

## /ping

- The connection quality is the title, with signal bars instead of the gradient dot
  (`utils/connection_icons.py`); then the two delays, the rest in small text.
- The worse of the two delays decides the level (only Discord's did before), so a slow
  answer is never "excellent".
- `len(bot.users)` (the cache) is replaced by the servers' member counts: someone in two
  servers counts twice.
- Before the first heartbeat the latency is nan / inf: rounding it crashed the command.

## d.jsk

- A long code pasted in the message failed while the modal worked. The production logs
  show the message reached the command and created nothing; its exact text is not logged,
  so every way of pasting that failed in a test was fixed (`extract_code`), and a failure
  now leaves a trace.
- The modal acknowledges before running: a code of more than 2 seconds relied on the
  interaction guard.
