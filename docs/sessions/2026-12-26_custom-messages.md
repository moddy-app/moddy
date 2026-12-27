# Custom messages (MDY-231, MDY-232, MDY-233)

Branch `feature/custom-messages` in the bot, backend and dashboard repositories.

## What was done

- **Bot**: block format (`core/custommessages/`), send and edit as actions
  (`custom_messages.send` / `custom_messages.edit`), `/message send|edit`, dashboard
  tasks on `moddy:tasks`, two log events, three tables. See
  [docs/features/CUSTOM_MESSAGES.md](../features/CUSTOM_MESSAGES.md).
- **Backend**: `/guilds/{guild_id}/messages` (templates, history, send, edit),
  the same validation, the two log events in the catalogue.
- **Dashboard**: `/servers/:guildId/messages` page (compose, preview, sent
  messages, templates).

## Decisions (asked to the owner)

- Free blocks, like Manage's V2 mode.
- Manage Server is required; no `@everyone` or role ping unless the author may
  mention it.
- Only messages recorded in `custom_messages` can be edited.
- The action family is `custom_messages`: `messages` is reserved for Shades.

## Checks

- Bot: full suite green, except three tests that already fail on Windows.
- Backend: 1561 passed, 1 failure that predates this work
  (`test_post_tags_timezone_languages_title`, time zone).
- Dashboard: type check, lint of the new files, production build. The page was
  tried in a browser against a mock API.

## Known issues and follow-ups

- **Not tested end to end** with a running bot, backend and Discord server.
- Deploy the bot first (it creates the tables), then the backend, then the dashboard.
- The backend log catalogue already had three events fewer than the bot.

## Second pass: buttons and menus that answer

Asked after the first test: reply buttons and select menus, each with its own
container, and Messages listed with the modules on the dashboard. Manage has
nothing like it, so the design is new.

- A button is a link or has a `reply`; each menu option has a `reply`. Replies
  are ephemeral and one level deep.
- Clicks read the stored message, so they survive restarts and follow edits.
- `/message` keeps its simple editor: replies and menus are written on the
  dashboard, and can be tried in the `/message` preview.
- Dashboard: the preview is clickable; Messages moved into Modules (sidebar and
  overview), at the same address.
- Not tested on a real Discord click yet.

## Third pass: JSON, collapsible blocks and "…" menus

- Dashboard: view a message as JSON and load one (strict reader).
- "The new containers" = Discord's new components already used by Moddy:
  Collapsible and Overflow Menu, added as a block and as a kind of button, in
  the bot, the backend validation and the dashboard editor. The Color Picker was
  already in the `/message` modal.
- The menu is a button (`menu`), so it works in a row and as a section accessory
  without a new block type.
- Not tried with a real click on Discord.
