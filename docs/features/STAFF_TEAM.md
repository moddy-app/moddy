# Staff team

One on-screen module, **Équipe**: hierarchy, ranks, absences, recruitment. Each
function is switched on by itself; recruitment works without a hierarchy. Not
covered: staff warnings, activity quotas, reviews (the history can host them).

## Code

| Where | What |
|---|---|
| `core/staff/rules.py` | Pure rules: config, posts, who may manage whom, rank changes, absence dates |
| `modules/staff.py` | `CONFIG_SCHEMA`, validation, `staff_role_above_you` |
| `core/staff/chart.py` | The hierarchy as a picture, same chart as the dashboard (port of its `hierarchy-layout.ts` and dark theme: change both together). `ladders[].x` / `y` (optional integers, set on the dashboard) place a card by hand; without them the layout is automatic |
| `modules/configs/staff_config.py` | `/config` → Équipe (recruitment has `CONFIG_PARENT = "staff"`) |
| `services/staff_service.py` | Role changes, absences, sweep, dashboard tasks |
| `services/staff_actions.py` | `staff.rank`, `staff.absence`, `staff.absence_decide`, `staff.absence_cancel` |
| `utils/staff_views.py`, `cogs/staff_team.py` | `/rank`, `/derank`, `/absence`, `/staff` and their cards |
| `db/repositories/staff_team.py` | `staff_events`, `staff_absences` |

## Config (`guilds.data.modules.staff`)

`poles` (≤ 10), `ladders` (≤ 30, grades highest first, one role per grade, 50 grades
in total, `manager_grade_id`, depth ≤ 8, no loop), `staff_role_ids` and `poles[].role_ids` (common roles, 5 each: given with the first post of the team / of the department, taken back with the last; a role added later is given to the people already there, `give_common_roles`), `ranks`,
`absences`. The module is active with at least one ladder. Roles are numbers in the
database, strings in the API.

## Rights

- Posts are read from Discord roles; in one ladder the highest grade counts.
- Full manager: owner, Administrator, or Manage Server + Manage Roles above the role.
  Otherwise, hold an **ancestor** grade of the ladder (never one's own ladder).
- Never on oneself, the owner or a bot. The new role is given before the old one is
  removed; nothing Discord refused is confirmed.
- `staff_role_above_you`: for every new or modified ladder (grades, order, roles,
  manager) and those below it, and for every added role, the person saving must be
  the owner, or have Manage Roles and a role strictly above. Same rule in the backend.

## Recruitment API

`services.staff_service.get_service(bot)`: `grade(guild_id, grade_id)`,
`can_manage_grade(guild, member, grade_id)`, `hire(guild, member, grade_id, *,
actor_id, reason=None)` (returns a refusal code or None).

## Absences

`pending → approved | refused`, `cancelled`, `ended`; no overlap. A one-minute loop
(`cogs/staff_team.py`) gives and removes the absent role from the database, so it
survives restarts.

## Dashboard tasks (`moddy:tasks`)

`team_access`, `team_members`, `team_rank`, `team_absence_decide`,
`team_absence_cancel`; replies `<type>_result` on `moddy:dashboard`,
`{ok: true, …}` or `{ok: false, error}`.

## Hierarchy in `/config`

Two screens, both with the chart of the dashboard drawn on top (redrawn after each
change, member counts from Discord, cached 60 s): the whole hierarchy (pick a grade,
add one or several roles at once, ordered as on the server) and one grade (outlined
on the chart): next promotion, managed by, pole. The top grade of a card brings its
whole card along; any other grade moves alone. No offered choice can make a loop.
If the picture cannot be drawn, the menus still work without it.

## Rank by role, shared roles, messages (2026-12-27)

- `/rank` and `/derank` show one role select (or take the `role` option);
  `core/staff/rules.py::deduce` turns it into a promotion, a demotion, a new post or a removal.
- `/config` → Team → *Shared roles*: the roles of the whole team, then of each pole.
- Messages are labelled lines (`utils/staff_views.py::field`), buttons sit outside the container,
  the server is only named by the attribution line. Icons: `utils/staff_icons.py`.
