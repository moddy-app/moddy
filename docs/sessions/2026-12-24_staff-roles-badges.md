# Staff roles and badges

## What was done

- New internal roles: `Admin`, `Tester`, `Docs`, `Compliance`, `Recruit`, `Team`,
  assignable with `/manage staff` and `/manage rank`.
- One badge per role (`assets/emojis/staff/`), uploaded by Moddy to its own
  application (`utils/staff_badges.py`); used in `/manage`, `/team help` and
  `/team user`.

## Decisions (asked to the owner)

- `Tester`, `Docs`, `Compliance`, `Recruit`, `Team` are badge only: no command,
  no dashboard access, no `TEAM` attribute.
- `Admin` is above `Manager`; only the Discord developer team gives or takes it.
- `Team` is given by hand, not automatically.

## Also changed

- Saving the roles select no longer removes `Dev` from a developer (it is not one
  of its options).
- `/manage unrank` accepts someone who holds badge roles only.

## Follow-ups

- The website backend must be deployed before a badge-only role is given: any row
  in `staff_permissions` used to open the staff dashboard.
- The badge pictures were cut out of a screenshot; replace them with the source
  files (same names) if available, after deleting the old application emojis.

## Old badges replaced

- The former `*_badge` staff emojis (and the `STAFF` alias) are gone from
  `utils/emojis.py`: staff card titles and `/user` now wear the new badges
  (`Team` = `badge_zephyr` for the team as a whole).
- Mini-bots do not load the badges: a technical log card they send has no icon
  in its title.
