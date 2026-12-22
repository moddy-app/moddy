# Unfold the logs and social notifications config homes

## Summary
The `Collapsible` was removed from the `/config` home of the server logs and of
the social notifications: what is configured is always visible.

## Changes Made
- `modules/configs/logs_config.py`: the category overview is a plain text again.
- `modules/configs/social_notifications_config.py`: one quoted entry per account
  (up to 20, then "… and N more"), no more grouping by platform.
- Unused i18n keys removed from the 5 locales; tests and docs updated.

## Decisions & Rationale
- Requested by the product owner. Same rendering as before the Collapsible.
- Welcome messages, welcome DMs and `/moddy` keep theirs: not requested.

## Known Issues
- With every log category configured, the panel is tall (18 entries).
