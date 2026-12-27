# Staff team module (bot side)

- Done: `staff` module (hierarchy, ranks, absences), `/rank`, `/derank`, `/absence`,
  `/staff`, `/config` → Équipe, `team_*` tasks, two tables, i18n, tests
  (`tests/test_staff.py`). Details: `docs/features/STAFF_TEAM.md`.
- Decisions: demotions and removals are logged, never announced; the reason is asked in
  the modal opened by "Confirm"; absence requests mention the manager roles in the
  channel; the repository is `staff_team.py` (`staff.py` is Moddy's own staff).
- Open: recruitment tables still to classify in `core/privacy/registry.py`; the
  recruitment screen's Back button should use `open_parent_config`.

## Rank and absence icons

`military_tech` and `event_busy` uploaded by the owner and wired in (rank and absence screens).

## Simpler hierarchy in /config, with the chart

- `core/staff/chart.py` (new) draws the dashboard chart; `modules/configs/staff_config.py`: the
  "ladder" screen is gone, a grade is set with three questions. Editing rules moved to `core/staff/rules.py`.
- Several roles can be added at once; removing a grade leaves what it managed to its neighbour (as on the
  dashboard); an empty pole made on the dashboard is no longer deleted by a change made in Discord.
- Google Sans added to `assets/fonts`. Letters outside Latin / Greek / Cyrillic are not drawn on the chart.
- Tests: `tests/test_staff_chart.py`. Not tried on a real Discord server.

## 2026-12-27: free placement of the cards

The dashboard chart is now a mind map where cards are put anywhere. `rules.normalize_config` keeps
`ladders[].x` / `y`, `chart.py` draws them (`_free_layout`), and a card that grows from `/config`
pushes down the ones below it (`_make_room`). Not tried on a real Discord server.

- Cards never overlap: `chart._spread` pushes blocks down (replaces `_make_room`), same as the dashboard.
- Common roles: `staff_role_ids` (whole team) and `poles[].role_ids` (`rules.common_role_ids`). Given when
  a post is added, given to the current team when the config gains one (`StaffService.config_loaded`; a
  change made while the bot is down is only caught up at the next rank change), never removed by a config change.
- A grade on its own joining a department takes its place in the order of the Discord roles (`rules.join_pole`).
