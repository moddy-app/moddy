# Brocoli in DMs, from "Configure it for me"

## What was done
- The **Configure it for me** button (install message, Manage arrival message) opens a
  conversation with Brocoli in the DM. The form sent to the team stays one button away,
  and is still shown directly when Brocoli cannot help (off, not an administrator…).
- `cogs/modmail.py` gives each DM to Brocoli or to the modmail, never both.
- Rendering of a turn moved from `cogs/brocoli_chat.py` to `services/brocoli_turn.py`.
- Backend: `BOT_ASSERT_ALLOWED_GUILDS=*` (see its own session log).

## Bugs fixed on the way
- The confirmation buttons had a 104-character `custom_id`: Discord refuses the card past
  100, so no change could be confirmed from Discord. The uuids are now written without dashes.
- A confirmation turned to "Applied" before the backend had accepted it.

## Decisions
- Plain messages in DMs, as in the modmail (asked by the owner): no frame, no buttons under
  the answers. Only the confirmations keep their card.
- Off by default (`BROCOLI_DM_ENABLED`): the backend must be deployed and opened first.
- The session is read from the database at every DM, with no memory copy: ending it or
  erasing one's data applies at once.
- Opening or choosing a ticket in DMs ends the conversation with Brocoli, so what is
  written next never reaches the assistant instead of a team.
- The welcome texts say "we" instead of "someone from the team", true in both cases.

## Follow-ups
- Not tried against the real Discord and the real model.
- Administrators only, like the channel; the dashboard also accepts Manage Server.
