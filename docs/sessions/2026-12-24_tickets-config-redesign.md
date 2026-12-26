# Tickets: configuration screens, participants, modmail by DM

## What was done
- `/config` → Tickets: the container says what is set, named buttons sit under it
  (Permissions, Who can open, Appearance, Messages, Options). Tickets by DM are only
  listed once configured.
- Fixed "This control is no longer active" on every static "…" menu
  (`moddy/next_components.py`): discord.py set `_view` on the menu, not on its actions.
- Participants: `presence_of()` says why each person is in a ticket; adding somebody
  already there is an error; new answer card and form; `participant_info` keeps who
  added whom. A move releases a claim whose holder is not staff of the new category.
- Modmail: people can be added from their DMs (`dm_participants`), relayed both ways.

- After a first try on the test bot: one text block per entry in the lists, deletions
  asked in a private answer, tickets by DM can be deleted, icons on the button and colour
  choices (`utils/button_color_icons.py`), staff named in the rating form instead of
  their ids, username linked to the profile in relayed messages.

## Decisions
- The access given by the category is never stored: it is computed, so it follows a move.
- "Replace the list" was dropped from the form: it silently removed people.
- Roles added by hand now survive an escalation like members do (they used to be dropped).
- No default for "where to add" in a modmail: the channel shows internal notes.
- DM participants cannot open the archived transcript.

## Follow-ups
- Tickets left open in a deleted category cannot be closed from Discord with Moddy
  (`category_gone`). The confirmation used to promise the opposite; it now says so.
- Modmail staff side on another server: not started, see the pull request.
- An excerpt quoted above a reply stays in the staff channel after the member deletes
  the quoted message (already the case before).
