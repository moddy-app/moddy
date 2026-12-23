# Server backups: one command, one message (MDY-219)

## Done
- `/backup` replaces the six subcommands: home → a backup → what will change → confirmation →
  checklist, always in the same private message, with *Back* everywhere.
- Buttons under the container; no text repeated between screens.
- "Restore" became "apply" in every text (a backup often comes from another server).
- Checklist and icons taken from Brocoli while a backup is applied (`steps_of`, `utils/step_icons.py`).
- *Go back to before* and *Try again* (same options) on the result.
- *Stop* under the checklist (action `backups.stop`, status `stopped`, task `backup_stop`), then *Resume*
  or *Go back to before*.
- Fixed: the server log of an applied backup was never sent (import of a renamed function).

## Decisions
- MDY-219 lists subcommands; dropped on the owner's request for a simpler path. The choice of
  elements (saving and applying) and the modal with the server name stay.
- No icon on *Apply here*, *Use a code* and *Stop*: none clearly fits (the `Stop` of the logs is grey).
- Existing action ids, tables and dashboard messages are unchanged; `backup_stop` and the
  `stopped` status are new, for the backend and the dashboard to support.

## To check
- Never run against the real Discord.
