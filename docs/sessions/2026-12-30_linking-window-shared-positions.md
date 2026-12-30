# Linking window: roles may share a position

## Problem

`t.role` answered "No room under Moddy's role" on a server with 37 roles to place
below Moddy's role at position 35. The code wanted one position per role; Discord
allows several roles on the same one. The throwaway role was deleted before being lent.

## Done

- `bottom_positions` falls back to shared positions, in the same order.
- `is_contained` checks Discord's answer before the role is lent.
- The throwaway role is never among the roles set aside: with a cached member,
  the gateway could add it to `member.roles` first, and it was taken back at once.
- Tests of the whole window: lent, given back, refused when the order is not kept.
- Files: `services/team_link_session.py`, `tests/test_linked_roles.py`,
  `docs/features/LINKED_ROLES.md`.

## To check

Not run against the real Discord: that it keeps repeated positions when they are sent.
If it does not, the window closes with nothing lent, as before.
