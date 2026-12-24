# Server backups (MDY-194, bot side: MDY-219)

## Done
- `/backup` create, load, info, list, delete, template; restoration engine; 3 tables;
  3 log events; `backup_*` dashboard tasks. See `docs/features/SERVER_BACKUPS.md`.
- Discord templates: read, applied to an existing server, created or updated with each
  full backup, renamed and described.
- Cards simplified on request: one-line summaries, details folded.

## Decisions
- 3 backups per server, 15 with Premium; no expiry; Moddy Manage backups not imported.
- Two modes: add (default, deletes nothing) and replace.
- No restoration without the automatic backup.

## Not done / to check
- Never run against the real Discord: the tests use an in-memory one.
- The order of roles inside a template is assumed lowest first.
- Backend (MDY-220) and dashboard (MDY-221) are separate repositories.
- The loading icon has no `_dark` twin: invisible on the light theme.
