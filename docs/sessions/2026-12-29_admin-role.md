# Admin given by hand, developer team = Developer

## Problem

The Admin badge kept disappearing. Since 25 December the bot read `Admin` as
"the Discord developer team" and treated a stored `Admin` as a former name of
`Manager`, while the dashboard and `moddy.app/team` still read the stored role:
the startup rename and the bot's writes replaced it with `Manager`, and
`/user`, which reads stored roles, showed no crown.

## Decision (owner)

The application's developer team gets the **Developer** role, not Admin. Admin
is given by hand. The developer team keeps every right.

## Done

- `Admin` is a stored role again: a Manager who also manages Managers, given by
  the developer team only, never renamed.
- Developer team: listed and stored as `Dev` (and still `Manager`, for the
  linked roles); may edit its own roles from the member panel.
- `is_admin` renamed `is_developer_team`; five locales; tests and docs.

Backend and dashboard unchanged: they already treat `Admin` as hand-given.

## Follow-ups

- A lost `Admin` is not restored automatically: give it again after deploying
  (`m.staff` on the member).
- Leaving the Discord developer team does not remove the stored `Dev` /
  `Manager` roles (unchanged for `Manager`).
