# Team page: everyone edits their own only

## What was done
`/team page` no longer takes a user: nobody can edit another member's page,
Managers included (asked by Lyven).

## Files
`staff/commands/team/page.py`, `locales/` (5), `tests/test_team_page.py`,
`docs/features/TEAM_PAGE.md`.

## Follow-ups
- Badge-only members (no staff command) can no longer get a text or links on
  their page. Opening `/team page` to them would fix it.
