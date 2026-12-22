# Levels created by the admins

Asked by Jules: the admins create the levels, with the XP to reach and the role(s) of each.

## Done
- `levels/curve.py` (fixed formula) replaced by `levels/scale.py`.
- Config: `levels` (`{xp, role_ids}`) replaces `rewards` and `max_level`.
- `/config` → Levels → *Levels and roles*: list (10 per page, arrows), create, edit, delete, example.
- Optional name per level: card, leaderboard, level-up message (`{level_name}`), `/config`.
- Cards: the ring is cut around the badge, no black outline; the figures all have the same size. Numbers of both modules are plain text, not code.
- Level-up reactions follow the place of the level among the server's.
- Roles of a new level reach members already past it at their next XP gain.
- `/levels set … levels` is refused above the last level, or when there is none.

## Decisions
- No level by default: the admins decide. One button writes 10 editable levels.
- Old `rewards` / `max_level` are ignored, not converted: the module was never released.
- Changing the levels never takes a role away nor announces anything.

## Follow-ups
- Backend and dashboard must use the new config keys.
- Not tested on a real server.
