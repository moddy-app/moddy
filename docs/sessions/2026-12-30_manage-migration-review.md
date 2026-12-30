# Transfer from Manage: brought up to date with `main`

**Done**
- Merged with `main` (4 conflicts, both sides kept).
- Recruitment converter rewritten for the released module: 10 steps of 10
  questions, question types (date, time, scale, link, number), help, minimum
  length, cooldown as a condition, `pending_days: 0`.
- Surveillance and sanction appeals are no longer said to be missing on Moddy.
- Open ModMail conversations are really taken over: their category was looked up
  among the panels, every one of them stayed on Manage (`ticket_left`).
- Temporary voice without a creation channel is skipped instead of failing.

**Files**: `core/managemigration/` (recruitment, voice, registry, onboarding),
`services/manage_migration_appliers/tickets.py`,
`modules/configs/manage_migration_config.py`, `utils/manage_onboarding_views.py`,
the 5 locales, `tests/manage_migration/`.

**Decisions**
- Settings of surveillance and appeals are not copied: Manage does not export them.
- A cooldown above 365 days is shortened and reported.

**Follow-ups**
- Add `giveaways` and `counting` to `SET_UP_AGAIN` when they are released.
- AutoMod and anti-raid stay `later` until their module is released.
- Nothing displays `legacy_transcripts` yet (backend and dashboard).
- Tested on PostgreSQL with the real modules and a fake Discord. Not tried on a
  real Discord server: open ModMail and live voice channels first.
