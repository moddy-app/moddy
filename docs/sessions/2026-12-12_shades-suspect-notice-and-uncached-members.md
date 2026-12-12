# 2026-12-12 — Shades: repeated injection notice, member "not found"

## What happened (on the test server, turn `4062b76115f9`)

1. Jules asked Moddy to assign a role. Kymra had sent prompt injections ~40 min
   earlier and nothing since, yet the "Message set aside" card was posted
   again (under one of Kymra's old messages) and Kymra was read-only for
   another 30 minutes.
2. "Attribue le à kymra alors": `roles.assign` was refused `target_unknown`
   ("Kymra est introuvable comme membre du serveur") although Kymra is a member.

## Causes

- **Notice.** Every turn re-reads the channel's ring buffer (50 messages, 6 h)
  and drops the flagged messages again, calling `suspicion.mark` for each.
  `mark` only skipped the message the mark was set on: a turn holding several
  flagged messages from the same author restarted the mark with a new
  `since` (so a new notice key) on every other one, and once the 30-min mark
  had ended, the old messages marked their author again.
- **Member.** `CHUNK_GUILDS_AT_STARTUP` is off: `guild.get_member()` only knows
  members Moddy has seen since its restart. The Guard (`_resolve`) and the
  handlers (`_member_role`…) read only that cache.

## What was done

- `shades/suspicion.py`: a flagged message counts once
  (`shades:suspect:msg:<guild>:<message>`, `SET NX`, 24 h > ring TTL). Already
  counted → nothing changes. A new attempt while marked extends the mark but
  keeps its `since` and returns `new: False`: one notice per mark.
- `actions/runner.py`: `warm_targets()` fetches every `targets` member missing
  from the cache (one REST call each, `NotFound` ignored) and adds it with
  `guild._add_member`, before the Guard in `_run`, `resume` and `decline`.
  Guard and handlers then see the same member.
- Tests: `tests/shades/test_suspicion.py` (message counted once, silent
  restart, no second notice end to end), `tests/actions/test_server_actions.py`
  (uncached member fetched, non-member still refused). The three new unit
  tests fail on the old code.
- Docs: `docs/features/SHADES.md`, `docs/guides/ACTIONS.md`.

## Notes / follow-ups

- The notice shows the end time of the first mark; when a new attempt extends
  the mark, the card is not updated (no re-post, on purpose).
- `/dev shades reset` does not clear the `shades:suspect:msg:*` keys on
  purpose: otherwise the old messages would mark their author again.
- `tests/shades/test_ram_budget.py` fails in this container (import 16.6 MiB
  > 16 MiB) with or without this change.
- The shade guessed "elle a peut-être quitté le serveur"; with the member
  fetched, that refusal now only happens for a real non-member.

## Part 2 (same day): "kymra" by name, a mention alone

Turn `fae5bdef02ca`: "Tu peux attribuer le rôle bonjour à kymra ?" → the shade
asked for an id (Kymra's messages were not in this conversation's context, and
no tool turns a name into a member id); "@Noddy" right after → `tools: []`,
"je n'ai pas l'outil pour ça".

- `shades/bare.py`: a lone mention is stripped to nothing, so it counted as a
  greeting and the turn lost every tool, `tools.search` included. New
  `is_call_only` / `is_nudge`: a call alone right after the requester's own
  (non-bare) request keeps the tools (`services/shades_service.py`).
- New READ action `members.find` (shade only, `services/server_actions*.py`,
  i18n in the 5 locales): turn authors → member cache → `guild.query_members`.
  The prompt line that cites `roles__find` now cites `members__find` too.
- `tests/actions/test_ai_tools_adapter.py`: the filtering test asked for 8
  tools with no message, so it depended on declaration order (adding one
  action pushed `server__info` out); it now asks for all of them.
- Open: the keyword-based tool pick (`registry.select_relevant`, 8 tools out
  of ~100) keeps guessing wrong; adding `members.find` alone pushed other
  tools out of the 8 in two tests. A redesign was proposed to Jules.
- Not explained: "kritix8567" (no mention, in the conversation) got no answer
  at all; its debug file was not available.

## Part 3: member hierarchy applied where Discord does not check it

"Voici son id" → `roles.assign` refused `hierarchy_bot`: Kymra is above
Moddy. The Guard ranked every target, members included, and refused the
owner and oneself for every HIGH action. Discord ranks only the **role** for
Add / Remove Member Role (docs/guides/DISCORD_PERMISSIONS.md §2), and Move
Members has no hierarchy.

- `ActionSpec.unranked_targets` (+ `action(..., unranked_targets=)`, checked
  ⊆ `targets` at registration): such a target must exist, nothing more.
- `roles.assign` / `roles.remove` (`member_id`), `voice.move` /
  `voice.disconnect` (`member_id`). Sanctions, nicknames, `channels.set_permissions`
  unchanged. Moddy still never gives itself a role (`target_bot`).
- Test: role given to the owner, to oneself, to a member above the bot;
  role above the bot still refused; nickname on the owner still refused.
- To confirm on a real server: giving the owner a role (expected to work).

## Part 4: Debug button "10062 Unknown interaction"

Click at 15:12:14 UTC, about a minute after `05d207d` was pushed to `shades`
(the test bot redeploys on every push): most likely a click during the
restart. The interaction guard (`utils/interaction_guard.py`) acknowledges
any click at ~2 s, so a 10062 at the feature's own `defer()` means the click
was already dead (late delivery or a stalled loop), not a slow handler.
Railway logs to confirm: `Interaction received late` / loop lag lines
(`utils/loop_monitor.py`).

Still: the button now defers before the team check (a database read), and a
non-team click gets its refusal as a private follow-up
(`utils/shades_debug_views.py`, `tests/shades/test_debug_button.py`).

## Part 5: tool catalogue + `tools.load` (keywords kept as a shortcut)

Jules: guessing tools from word lists keeps failing. Decision (the "mix"):

- `ai_tools.catalog(specs)`: one short line per tool this requester may use
  here (first sentence, 110 chars; a module's get_config / configure /
  set_state on one line). Appended to the first system message by the
  service, so it stays in the cached system part (same rights → same text).
  ~2 500 tokens for the 101 shade actions (full schemas: ~16 700).
- `tools.load(names)` replaces `tools.search` (removed with `ai_tools.search`):
  exact names (or dotted ids), same filters as the catalogue (available_for +
  the turn's filter), 6 per call / 10 per turn; unknown names reported.
- Loaded tools are kept for the conversation:
  `shades:tools:loaded:<channel>:<conversation>` (30 min), written once the
  reply is sent (a first turn has no conversation id before), read before
  the tools are built (`tools_kept` in the debug decision).
- The keywords (`select_relevant`, `_stable_pick`) still preload up to 8.
- A greeting (`bare.is_bare`, not a nudge) gets no tool and no catalogue.
- Prompt: CODE_RULES and the "Who is speaking" line point to the catalogue
  and `tools__load`; `CATALOG_HEADER` / `catalog_message` in `shades/prompt.py`.
- Tests: `tests/shades/test_tool_load.py` (catalogue completeness / size /
  rights, load filters, cap, next step, private turn, prompt) and a full turn
  in `tests/shades/test_brain_actions.py` (catalogue in the prompt, load,
  kept next turn, none on a greeting).
- Not measured: how often Haiku loads the right tool. The recorded eval
  cases still replay; live cases need an API key (not in this container):
  to watch on the test bot (`tools_found` / `tools_kept` in Debug files).
- `tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`
  fails with or without these changes.


## Part 6 — the judge refused "create a role and give it to kymra"

Debug turn `1661b4d01d26`: `roles.create` ok, `members.find` found Kymra,
then `roles.assign` → `judge_denied`: the judge only saw two ids, read "assigns
an existing role" and could not tie the id to "kymra".

- `actions/judge.py`: `resolved_names` → `action.parameter_names` (kind, name,
  username for a member, `created_by_the_bot_this_turn`); instructions say to
  compare those names with the requester's words and that a role created for
  the same message is asked for.
- `shades/native_actions.TurnState.created` + `services/shades_service._note_created`
  (roles / channels / threads `.create` only — an invite is not a created channel).
- `roles.create`, `channels.create`, `threads.create` put `name` in `done`
  (fallback when the new object is not in the cache yet).
- Test: `tests/actions/test_server_actions.py::test_the_judge_reads_the_names_and_what_this_turn_created`.
- Not measured: the real judge's answer with these names (no API key here);
  to check on the test bot with the same sentence.


## Part 7 — homonyms block, and every failure says its real cause

Jules: "it must block if two people have the same display name", and "whatever
the error, refusal or bug, the agent must know the exact reason and explain it
— it always blames Discord".

- `runner.ambiguous_target` (shade only, after the Guard, before the judge):
  another member with the same name and no mention / id / username / reply
  → `target_ambiguous` + `data.same_name`. `ActionContext.reply_author_id`
  (set by the shade service from `perceived.reply_to_author_id`).
  `members.find` notes when two results share the exact name.
- `runner._execute`: Discord errors carry `data.error` (HTTP status, Discord
  code, message); a crash carries its type and `file:line`, never the message.
- `ai_tools.result_payload`: `decided_by` on every non-ok result; a truncated
  result keeps the cause. A tool that exists but was not offered is
  `not_loaded` (was `unknown_action`, which read as "does not exist").
- i18n: `target_ambiguous`, `not_loaded`; `internal` now says "a bug in
  Moddy" (5 locales).
- Prompt: CODE_RULES give the cause exactly, never "a Discord error" unless
  `decided_by` is discord; `your_call` → fix or ask.
- Tests: `test_server_actions.py` (homonyms: cache, member search, search
  down, mention / username / reply / human surface pass; members.find note),
  `test_ai_tools_adapter.py::test_every_failure_tells_the_model_who_stopped_it_and_why`.
- Limits: Discord's member search matches the start of usernames and
  nicknames; whether it also matches global display names is not verified
  here, so a homonym known only by its global name and never seen in the
  cache could be missed. A follow-up answer alone ("kritix8567") after the
  shade asks is judged on that message only: the requester has to repeat the
  request with the mention or username (what the shade is told to ask).
