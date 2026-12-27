# Install welcome: Moddy is out of beta

## What was done
- The DM sent to whoever adds Moddy (`notifications.install.body`) no longer says
  the bot is in beta. Its last paragraph now only says where to report a bug.

## Files modified
- `locales/{fr,en-US,es-ES,pt-BR,de}.json`

## Decisions
- The one-month premium offer in the same message is unchanged.
- The `/com beta` campaign (`notifications.beta`) is unchanged: it is a separate,
  one-off message, not the one sent when the bot is added.

## Verification
- `tests/test_support_requests.py`, `tests/test_notifications.py`: 102 passed (Python 3.11).
- Card drawn with `devtools.preview`, French and English.

## Follow-ups
- The `/com beta` campaign and its code can be deleted if it will not be sent again
  (see `docs/features/SUPPORT_REQUESTS.md`, "Temporary pieces").
- Comments in `cogs/config.py` and `cogs/bug_report.py` still mention the beta.
