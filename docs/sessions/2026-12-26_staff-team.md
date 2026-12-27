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
