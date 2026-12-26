# Session: Temporary voice, review changes (PR 456)

**Date:** 2026-12-23
**Agent:** Claude Code
**Branch:** `claude/determined-edison-9tc162` (from `feature/temporary-voice`)

## What was done

- **Icons**: no server-log (grey) icon left on the module's screens. Lock / unlock, show / hide, accept / refuse use the white main set. Module, invite, remove, transfer and limit got new Material icons, uploaded with their `_dark` twins: `volume_up`, `person_add`, `person_remove`, `crown`, `reduce_capacity`.
- **Moderator roles**: the former "managing roles" moved from the advanced to the main `/config` screen (same key `manager_role_ids`, so no migration). They now also get a View + Connect overwrite on every temporary channel, cannot be blocked by an owner, and live channels follow a change of roles.
- **Panel**: separator next to the Collapsible removed, status moved beside the avatar, icons follow the state, "Take over" is a visible blue button when the owner is away.
- **/config**: *Advanced* is blue and sits before the "…" menu.
- **Rules**: CLAUDE.md, DESIGN.md and NEXT_COMPONENTS.md forbid log icons outside logs and a separator next to a Collapsible.

## Decisions

- The activity log cards of the module keep the server-log icons: they are log messages.
- Controls stay in the two "…" menus, as decided in the previous session.
- `@everyone` can never be a moderator role: it would open every private channel.

## Follow-ups

- Not run against real Discord (fakes and preview only).

## Added afterwards

- `/config`: every panel action in the select shows its panel icon (`ACTION_ICONS`, one table for both); the settings action is labelled like the panel, with the detail as description.
