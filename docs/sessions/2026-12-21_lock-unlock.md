# 2026-12-21 — `/lock` and `/unlock` (MDY-240)

Same branch as `/clean`: `feature/clean-command`. Linear: MDY-240, child of
MDY-182 (Modération — commandes de gestion des salons).

## What was done

- `/lock [channel] [reason] [duration]` (French `/verrouiller`): denies message
  sending (and thread creation) to @everyone, keeps it for Moddy and for the
  staff roles, posts a notice in the channel.
- `/unlock [channel]` (French `/déverrouiller`): restores the remembered
  permissions exactly, cancels a scheduled unlock, takes the notice down. A
  channel not locked by Moddy gets a clear error and nothing is modified.
- Automatic unlock after `duration` (1 minute to 30 days) by a 30 s sweeper.
- Cards in Moddy's blue; in-channel notices in the server language.
- Commands localized in the 32 Discord locales; texts in the 5 locale files.

## Files

- New: `channelmod/lock.py`, `services/channel_lock_service.py`,
  `db/repositories/channel_locks.py`, `utils/lock_views.py`,
  `tests/test_channel_lock.py`, this log.
- Edited: `cogs/channel_moderation.py` (commands, sweeper, channel-delete
  cleanup), `db/base.py` (table `channel_locks`, repository mixin),
  `utils/emojis.py` (`CHANNEL_UNLOCK`), `locales/*.json` (5 + 32),
  `docs/features/CHANNEL_MODERATION.md`, `docs/infra/DATABASE.md`,
  `docs/guides/EMOJIS.md`, `CLAUDE.md`.

## Decisions and why

- **The schedule is a database row, not a timer** (`unlock_at`): the QA asks for
  the auto-unlock to work after a restart. The sweeper is the same pattern as
  Bump Reminder.
- **Snapshot stored before the first change**, per overwrite and per permission,
  so `/unlock` restores exactly what was there and leaves unrelated edits alone;
  a crash half way still leaves something to restore from.
- **Only permissions Moddy holds are locked**: Discord refuses (50013) to deny a
  permission the bot lacks. No `send_messages` → clear error, nothing touched.
- **Staff = roles with a moderation permission, no Administrator** (admins
  bypass overwrites), capped at 25 roles; the answer reports the cap.
- **@everyone written last**, so nobody who must keep writing loses access.
- **Rollback on a Discord refusal**: a failed lock leaves the channel untouched.
- **Logs**: no new event. The audit-log reason names the moderator (server
  language) and the Server logs' `channel_permissions_update` shows it.
- Moddy needs *Manage Permissions* in the channel only (never Administrator).
- Not an `@action` (moderation command, like `/clean`).

## Known issues / follow-ups

- Only text channels (not voice, forum, announcement threads) can be locked.
- A member-specific overwrite that allows writing still wins over the lock
  (Discord order: member overwrites beat role overwrites); the lock targets
  roles, as the issue asks.
- `/slowmode` (MDY-182) is the remaining sibling.
