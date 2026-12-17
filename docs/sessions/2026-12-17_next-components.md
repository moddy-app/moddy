# 2026-12-17 — New Discord components: Collapsible, "…" menu, Color Picker

## What was done
- **Compat layer** `moddy/next_components.py`: Collapsible (type 24), Overflow
  Menu (25) + Menu Action Item (26), Color Picker (28), not in discord.py 2.7.1.
  Same class names as the open upstream PRs (#10563, #10574, #10582) so the
  move to discord.py 2.8 is a delete + import swap. Installs once on import and
  patches the component factory, item conversion, walk/count helpers of
  ActionRow / Section, and `Section._swap_item` (DynamicItem dispatch).
  Exported by `moddy.ui`. 20 tests (`tests/test_next_components.py`).
- **Module Manage → "…" menu**: `module_manage_button(module_id, locale, state=)`
  returns an Overflow Menu (state group Active / Simulation / Paused, current
  one disabled; Delete configuration in red → confirmation). Persistent
  `ModuleManageMenuAction` (`moddy:config:managemenu:<module>:<action>`).
  All 19 module homes pass their state. The old Manage button id stays registered.
- **Other "…" menus**: tickets panel editor, tickets category editor, `/cases`
  detail (server mode), `/library` detail, `/reminders` card. Every action is a
  persistent DynamicItem (or static id on a persistent shell) that reuses the
  existing button callback; old ids still answer.
- **Color Picker** replaces all six hex `TextInput`s: welcome DM, welcome
  channel, social notifications, tickets panel appearance, bot customization
  name style (2 pickers), staff banner modal. Stored formats unchanged
  (int / `#RRGGBB` for banners).
- **Collapsible**: logs `/config` category overview, welcome channel list,
  welcome DM list, social notifications list (grouped by platform), `/moddy`.
- Docs: new `docs/guides/NEXT_COMPONENTS.md`; pointers in CLAUDE.md, COMPONENTS_V2,
  MODALS_V2, PERSISTENT_VIEWS, DESIGN, MODULE_SYSTEM, MODDY_FRAMEWORK and the
  feature docs touched.

## Decisions
- Patch discord.py rather than fork/vendor it: small, tested surface
  (`test_patch_points_installed`, `test_discord_py_still_lacks_the_types`
  fails as soon as discord.py ships them, signalling the migration).
- Menus only for secondary actions; primary actions stay buttons.
- Implementation split across three sub-agents (colour, collapsible, menus),
  reviewed and integrated here.

## Known issues / follow-ups
- The components are documented on an **unmerged** branch of discord-api-docs:
  the API may reject them (50035) until Discord ships them publicly. Not tested
  live on Discord, only through payload / dispatch simulations.
- Pre-existing, unrelated failure:
  `tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`.
- Remove `moddy/next_components.py` when discord.py 2.8 is released (steps in
  NEXT_COMPONENTS.md).
