# /privacy: personal data rights

## What was done
- New `/privacy` command: download, delete, refuse the message history, write to the team.
- Every table of the database classified (`core/privacy/registry.py`), guarded by a test.
- `privacy` kind of support request, with its legal deadline on the staff card.

## Files
New: `core/privacy/`, `db/repositories/privacy.py`, `services/privacy_actions.py`,
`utils/privacy_views.py`, `cogs/privacy.py`, `tests/test_privacy.py`, `docs/features/PRIVACY.md`.
Changed: support requests (repository, service, views), `db/base.py` (CHECK widened),
`utils/global_sanctions.py`, `utils/user_preferences.py`, `services/message_vault_service.py`,
`config.py`, locales.

## Decisions
- Sanctions, AltGuard, tickets, saved roles and billing are not self-service: the team decides.
- AltGuard score and moderators' identity are withheld from the export, and the file says so.
- Levels and economy: one erasure per 24 h (daily gift farming).
- No icon on the panel title nor on Refuse / Allow: none fits (rule 3).

## Checks
- Every export query and erasure statement run on a real PostgreSQL 16, with a second user to
  check isolation, and the CHECK migration from the old schema.
- Not tried on a live Discord bot.

## Follow-ups
- Icons, a dedicated channel, backup retention, the public policy (mention `/privacy`).
- `test_voice_transcription_does_not_reply_without_history` fails when run after other files; it
  passes alone and already failed before this work.
