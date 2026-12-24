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

## Developer can be assigned by hand

Asked by the owner: the automatic role for the Discord developer team stays, and
`/manage` can also give `Dev`. It is the real role (`/dev jsk`, `sql`, developer
rights on the dashboard), so only the developer team (or the super admin) gives
or removes it. It cannot be removed from a developer team member.

## Old badges replaced

- The former `*_badge` staff emojis (and the `STAFF` alias) are gone from
  `utils/emojis.py`: staff card titles and `/user` now wear the new badges
  (`Team` = `badge_zephyr` for the team as a whole).
- Mini-bots do not load the badges: a technical log card they send has no icon
  in its title.

## Personal pages

Asked by the owner: a page per member, `moddy.app/team/<name>`, after a mock-up
(banner, avatar over its corner, big name, text), without a view counter. The
banner is the Discord profile one (asked after the first try with an upload).
`/team page` edits it; see `docs/features/TEAM_PAGE.md`. Badge tooltips name the
role in the language of the site.
