# Session: Temporary voice channels (MDY-195, bot side MDY-222)

**Date:** 2026-12-20
**Agent:** Claude Code
**Branch:** `feature/temporary-voice` (from `origin/main`; nothing committed yet)

## Summary

"Join to create" voice channels, designed from the MDY-195 brief and the reference
bot supplied with it (an archive of a JS bot, read only for its feature set — none of
its code was run or copied). Bot side only; the backend (MDY-223) and the dashboard
(MDY-224) stay separate tasks. Details: [docs/features/TEMP_VOICE.md](../features/TEMP_VOICE.md).

## Changes Made

- `tempvoice/` — pure core: config normalization, name template, overwrites, rules.
- `db/repositories/temp_voice.py`, `db/base.py` — three tables (`temp_voice_channels`, `_access`, `_logs`).
- `services/temp_voice_service.py` — every Discord call: creation, deletion, sweeper, boot recovery, owner actions, waiting room, logs. `bot.temp_voice`.
- `cogs/temp_voice.py` — listeners + 15 s sweeper; `bot.py` wires the service.
- `modules/temp_voice.py`, `modules/configs/temp_voice_config.py`, `cogs/config.py` — module and its two `/config` screens.
- `utils/temp_voice_views.py`, `utils/persistent_views.py`, `tests/test_persistent_views.py` — all persistent.
- `notifications/models.py` — `temp_voice` service for the invitation DM.
- `utils/emojis.py`, locales (5 × ~221 keys), `tests/test_temp_voice.py` (160 tests), docs.

## Decisions & Rationale

- **The DB is the registry; `empty_since` + sweeper instead of timers**, so a restart loses no deletion and a channel emptied while the bot was down is still removed (`reconcile` at boot).
- **Panel in the voice channel's own chat**: the click's channel is the channel concerned, so custom_ids stay static and persistent; every click re-resolves record + rights (`resolve`).
- **Waiting room kept** (user's choice): second voice channel + request card with dynamic Accept/Deny items; temporary access ends on leave; block always beats invitation.
- **No "never delete" delay** and no ids in custom_ids.
- A starting limit above the maximum is clamped by `normalize_config` rather than reported as an error (the first draft's `limit_above_max` problem was unreachable and was removed).
- Bot permissions: `manage_channels`, `manage_roles`, `move_members` (guild) + per-channel checks; never administrator.

## Verification

- `tests/test_temp_voice.py` + `tests/test_persistent_views.py`: 739 passed.
- Full suite: 4837 passed, 3 failed, 1 skipped. The 3 failures (`test_tools_media::test_ffmpeg_command_is_locked_down`, `test_tools_web::test_link_check_updates_the_card_as_providers_answer`, `test_translate_button::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`) also fail on the untouched base commit.
- **Not run against real Discord**: the service is exercised with fakes only; a live check (creation, move, panel clicks, restart recovery, waiting room) is still to do.

## Known issues / follow-ups

- Panel verbs are not yet `@action`s (rule 14): no `action_runs` audit, not usable by Shades; `temp_voice` is not in `CONFIGURABLE`.
- Backend (MDY-223) and dashboard (MDY-224) not started; each needs its own confirmed branch name.
- Dashboard live actions (mute / deafen / move) are not implemented.

## Follow-up: design pass (same day)

- Every control now uses Moddy's own icons (main set + server-log set); no empty constant is left, and a test fails if one comes back.
- Panel header: the owner's avatar on the right (Section + Thumbnail).
- Waiting room request card redesigned: "`<@member>` asks to join this channel", the member's avatar, an owner hint (with the mention), Accept / Refuse under the frame. New i18n key `request.hint`; `request.title/body/accept/deny` reworded in the 5 locales.
- Waiting room join now logs each branch at INFO (a failed post at WARNING). Owners, Manage Server holders (administrators included), manager roles and invited members skip the request by design.
- Tests: 5 new (request card text/avatar/buttons outside the frame, no-avatar fallback, panel avatar, icons are real emojis).
- Panel: the 12 controls now sit **inside** the container in three themed rows (channel / people / the rest; "Take over" joins the last row), and the accent is always Moddy's primary blue (it used to turn yellow when locked).
- Panel rework with the new components from main (`moddy.ui`): the everyday controls (Invite, Lock/Unlock, Hide/Show, Rename) stay buttons, the 8 occasional actions moved to the "…" `OverflowMenu` (People / Channel groups, Delete in the danger style), and a collapsed *Details* `Collapsible` holds features, access counts and age. New i18n: `panel.details/created/on/off/group_*`, `menu.*`. Section V2 (type 29) and thumbnail sizes are announced by Discord but are not in main nor in discord.py 2.7.1, so they are not used.
- Panel: no button left. All 12 controls (+ "Take over") are in two "…" menus (Discord caps a menu at 8 actions), each the accessory of a labelled `Section` ("Channel" / "People") so the two identical "…" triggers are told apart. New i18n `menu.rename/invite/lock/unlock/hide/show/claim`, `panel.menu_*_hint`.
- Local dev DB only: user `1414337205287256084` set to tier `max` (no expiry) and Moddy HQ (`1394001780148535387`) + the Moddev test server (`1421493239579676682`) selected in `subscription_servers`.
- Panel container: no accent colour any more.
- New dev commands `d.join <voice channel link>` / `d.leave` (`staff/commands/dev/join.py`, `leave.py`, `parse_channel_ref` in `staff/framework/parsing.py`, i18n `staff.dev.join.*` / `staff.dev.leave.*`): Moddy joins a voice channel through a gateway voice-state update (muted + deafened, no voice library), and temp voice counts Moddy's own account as a member (`TempVoiceService.is_other_bot`) so staff can test creator channels and the waiting room alone. Local dev launcher only (outside the repo): `run_bot.py` redirects the dashboard's bot-customization upload URLs to the local backend.
- Bug found live: every action of the panel's menus did nothing after a restart ("View interaction referencing unknown view"). discord.py's `Section._update_view` sets the accessory's view by hand, so the actions of a menu used as a Section accessory had no view and the persistent dispatch discarded them. Fixed in `moddy/next_components.py` (`Section._update_view` patch) + regression test in `tests/test_overflow_menus.py`.
- `d.join` into a waiting room posted no request card: `_waiting_join` still ignored every bot, and Moddy's role (Administrator on the dev server) made `can_manage` true. Moddy's own account is now a plain member for both (`is_other_bot`, `can_manage` ignores its Manage Server), test added.
