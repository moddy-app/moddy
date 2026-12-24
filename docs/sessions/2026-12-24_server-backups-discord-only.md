# Server backups: Discord only (MDY-219)

## Done
- Built on the code of PR #462, merged into this branch.
- Removed what only served the dashboard: the `backup_*` tasks of `moddy:tasks`, the messages
  on `moddy:dashboard`, the `dashboard` surface of the `backups.*` actions, their test and contract.

## Decisions
- No dashboard page: `/backup` already does everything, and a second way to start a dangerous
  action is not worth its upkeep. The owner deleted MDY-220 (backend) and MDY-221 (dashboard).

## To check
- `/backup` has never run against the real Discord.
