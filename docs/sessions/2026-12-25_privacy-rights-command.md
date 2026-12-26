# 2026-12-25: `/privacy`, personal data rights

## What was done
- `/privacy`: download or delete one's data on Moddy, AltGuard and the backend;
  everything else goes to the support. A first version (status screen, vault opt-out,
  request form with deadlines) was judged too complex and removed.
- Deletion by category or all at once, retried automatically when a service is
  down, with a certificate and a copy of the deleted data sent by DM.
- Erasing AltGuard data sends the person back behind every gate, mini-bot included.
- `/manage privacy`: the same for someone who wrote to the team.
- Public policy (EN, FR, ES) updated in `moddy-app/mintlify-docs`: vault, `/privacy`,
  email, retention. Checked in production: vault on, 30 days, no database backup.
- AltGuard and website-backend got `privacy/export` and `privacy/erase` routes
  (separate repositories, same branch name).

## Main files
`core/privacy/`, `db/repositories/privacy.py`, `services/privacy_actions.py`,
`services/altguard_reset.py`, `services/backend_privacy_client.py`,
`utils/privacy_views.py`, `cogs/privacy.py`, `tests/test_privacy.py`.

## Decisions
- Proof = difference between two readings, not the list of queries run.
- Back to verification, not kicked: a kick would punish the use of a right.
- The ZIP opens on a readable page (`core/privacy/report.py`), `data.json` stays next to it.
- One message once everything is erased, not one per attempt: the copy waits in the
  pending request, and leaves with it.
- Cases stay: otherwise anyone could erase their sanctions.
- Levels and money once per 24 h: the daily gift could be farmed otherwise.

## Deployment
AltGuard and the backend **before** the bot (until then those parts stay pending
and are retried). The mini-bots service with the bot. No new variable.

## Follow-ups
- Publish the policy with the bot, then what is left:
  `docs/archive/PRIVACY_POLICY_CHANGES_2026-12-25.md`.
- Icon `privacy_tip` (+ `_dark`) for the title.
- Retention for cases.
- Not tried on live Discord nor between the deployed services.
