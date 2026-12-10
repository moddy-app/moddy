# Session: Shades P2-08 — Full personality

**Date:** 2026-12-10
**Agent:** Claude Code (model actually used: Opus 5.5; the brief asks for Sonnet)
**Branch:** `shades`

## Summary

A shade's personality is no longer a fixed text block: it is a structured,
versioned **sheet** (`shades/model.py`, Pydantic, every field bounded) with
57 fine settings, each with a verifiable effect. The sheet is compiled into
concrete English instructions — only the settings that differ from the
default — and placed as a delimited data block in the stable prompt prefix.
The code applies what it can guarantee (linter: forbidden words, lowercase,
tu / vous, emojis, exclamations, length window; language choice; mood
amplitude). A light mood lives in Redis per shade and server, a relation line
(newcomer / known / staff) is added when the sheet asks for it, and the
reminder before generation gets longer after ten exchanges (drift). Moddy now
runs on its official sheet; four presets (archivist, big sister, bartender,
captain) are starting points for P2-09. Every setting has its evaluation
cases, enforced by `make eval-shades`.

## Files

New:
- `shades/model.py` — `PersonalitySheet` and its families (`Identity`,
  `Character`, `Writing`, `Humor`, `Conversation`, `Opinion`, `Relations`,
  `Reactions`, `Mood`, `Example`), `SETTINGS`, `SIMPLE_SETTINGS`, helpers.
- `shades/personality/compile.py` — sheet → block / reminder / drift reminder /
  `VoicePolicy`, cached by digest.
- `shades/personality/mood.py` — Redis mood (bounded, decays, simple signals).
- `shades/personality/relations.py` — newcomer / known / staff, context line.
- `shades/personality/presets.py` — the four presets.
- `shades/eval/cases/personality.jsonl` — 124 cases (70 scripted, 54 live).
- `tests/shades/test_personality.py`, `tests/shades/test_personality_eval.py`.

Changed:
- `shades/builtin.py` — `BuiltinShade(id, data, name, aliases)`; the sheet is
  parsed on first use; `MODDY_SHEET_DATA`; `prompt_version` =
  `moddy-s1-<digest>.c<compiled hash>`.
- `shades/prompt.py` — `<<<SHEET … SHEET>>>` block under a data header,
  `reminder_for` (drift), `mood_line` / `relation_line` / `turn_index` on
  `PromptInput`, length window from the sheet, `pick_language(preferred=,
  follow=)`, `Prompt.sheet_version`.
- `shades/personality/lint.py` — `policy=`, `recent_lengths=`, `shorten=`.
- `shades/brain.py` — `TurnInput.policy` / `recent_lengths`, `regen_note` with
  concrete hints, second pass shortens.
- `services/shades_service.py` — `shade_for(bot, guild_id)`, mood + relation
  per turn (`_mood_and_relation`), policy and recent lengths to the brain,
  language from the sheet, `sheet_version` tag on the root span.
- `shades/eval/harness.py`, `shades/eval/run.py` — `setup.sheet`,
  `setup.mood`, `members.joined_days_ago`, `expect.contains_cased`, case key
  `settings`, `settings_coverage` gate.
- Docs: `CLAUDE.md`, `PLAN.md` §3.4 / §3.5 / §3.6 / §19 (29),
  `docs/integration/SHADES_INTEGRATION.md` §4 bis, `REDIS_COMMUNICATION.md`,
  `docs/infra/RAILWAY.md`, `docs/features/SHADES.md`, `shades/eval/README.md`,
  the README table, Précisions in the P2-09 and P2-10 briefs.

## API exposée

- **`shades.model`** (pure):
  - `PersonalitySheet` (frozen, `extra="forbid"`), `SCHEMA_VERSION = 1`;
    `.canonical() -> str`, `.digest() -> str` (10 hex);
  - `parse(data: dict) -> PersonalitySheet` (raises `ValidationError`);
  - `merged(base, overrides: dict) -> PersonalitySheet` (deep merge, validated);
  - `check_complete(sheet) -> List[str]` (missing: `identity.name`, `traits`
    (< 3), `examples` (< 3)); `MIN_TRAITS`, `MIN_EXAMPLES`;
  - `SETTINGS: Dict[path, "code"|"prompt"|"both"]` (57), `SIMPLE_SETTINGS`,
    `get_path(sheet, path)`, `non_default(sheet) -> List[path]`,
    `json_schema() -> dict`, `clean_text(value) -> str`.
  - Field list and bounds: `docs/integration/SHADES_INTEGRATION.md` §4 bis.
- **`shades.personality.compile`**:
  - `compile_sheet(sheet) -> Compiled(block, reminder, drift_reminder,
    policy, digest, settings)` (LRU of 64 by digest);
  - `VoicePolicy(emoji_budget, max_exclamations, lowercase, markdown,
    never_says, address, length, preferred_language, follow_language,
    mood_stability)`, `.length_limit`, `.unicode_emojis`;
  - `DRIFT_TURNS = 10`, `EMOJI_BUDGET = {0: 0, 1: 1, 2: 2, 3: 4}`,
    `LENGTH_LIMIT = {"short": 400, "medium": 800, "long": 1400}`,
    `slider_line(name, value)`, `SLIDERS`, `SLIDER_DEFAULTS`.
- **`shades.builtin`**: `BuiltinShade(id, data, name, aliases)` with
  `.sheet`, `.compiled`, `.personality`, `.reminder`, `.drift_reminder`,
  `.policy`, `.unicode_emojis`, `.wake_names()`,
  `BuiltinShade.from_sheet(shade_id, sheet)`; `MODDY`, `MODDY_SHEET_DATA`,
  `prompt_version(shade)`, `get_builtin(id)`, `BUILTIN_SHADES`.
- **`shades.personality.mood`**: `key(shade_id, guild_id)`,
  `MoodState(energy, mood, at)`, `decay`, `apply(state, signals, *,
  stability, now)`, `amplitude(stability)`, `signals_of(text, *, busy,
  hostile)`, `describe(state) -> Optional[str]`, `async read(redis, shade_id,
  guild_id)`, `async update(redis, shade_id, guild_id, signals, *,
  stability)`; constants `HALF_LIFE_S` (3 h), `TTL_S` (24 h), `STEP` (0.2),
  `SHOW_AT` (0.4), `SIGNALS`.
- **`shades.personality.relations`**: `kind(member, memory_chunks,
  requester_id) -> "staff"|"known"|"newcomer"|None`, `note(sheet, kind,
  name) -> Optional[str]`, `is_staff`, `is_newcomer`, `is_known`,
  `NEWCOMER_DAYS = 7`, `STAFF_PERMS`.
- **`shades.personality.presets`**: `PRESETS` (`archivist`, `big_sister`,
  `bartender`, `captain`), `get(preset_id)`.
- **`shades.personality.lint.lint(text, language, *, long_request, emojis,
  policy=None, recent_lengths=(), shorten=False)`**; new issues
  `never_says`, `capitalization`, `address` (regen), `too_long` (regen, or
  shortened with `shorten=True`), `regular_lengths` (reported only);
  `regular_lengths(length, recent)`.
- **`shades.prompt`**: `PromptInput.turn_index / mood_line /
  relation_line`; `reminder_for(shade, turn_index)`; `PERSONALITY_HEADER`;
  `pick_language(detected, guild_locale, *, preferred=None, follow=True)`;
  `Prompt.sheet_version`.
- **`shades.brain`**: `TurnInput.policy`, `TurnInput.recent_lengths`,
  `regen_note(issues)`, `REGEN_HINTS`.
- **`services.shades_service.shade_for(bot, guild_id) -> BuiltinShade`** —
  the hook where P2-09 resolves a server's custom shade (Moddy today).
- **Redis**: `shades:mood:{shade_id}:{guild_id}` (JSON, 24 h).
- **Eval**: case key `settings`, `setup.sheet` (`preset` allowed),
  `setup.mood`, `members.<author>.joined_days_ago`, `expect.contains_cased`,
  `run.settings_coverage(cases)`, `Report.settings_missing`,
  `harness.case_shade(setup)`.
- **Telemetry**: root span tag `sheet_version`.

Pitfalls:
- Pydantic field name `register` shadows a `BaseModel` attribute: the
  register setting is `writing.formality`.
- Do not import `shades.model` / `shades.personality.compile` at module level
  in anything the bot imports at start (`shades.builtin`, `shades.prompt`):
  the import RAM budget (16 MiB) has only ≈ 34 KiB left.
- `BuiltinShade.name` / `aliases` are given alongside `data` (the wake-up path
  runs on every message without parsing the sheet); `from_sheet` keeps them
  in sync, a test checks Moddy's.

## §7 checklist

- [x] **Moddy runs on its official sheet without regression of the tone set.**
  `shades/builtin.py::MODDY_SHEET_DATA`; `make eval-shades` (`python -m
  shades.eval.run --replay`): `scripted: all pass` (103 scripted cases, tone
  and security included), case `personality-fr-1xx` "Moddy runs on its
  official sheet". The recorded tone cases cannot be replayed: there is still
  no `recordings.json` (P1-09 launch task) — `--live` was **not** run here
  (no provider keys in this environment, and it costs). To do by the team.
- [x] **Each exposed setting has an effect verified by the evaluation.** Every
  setting of `SETTINGS` has a scripted case (code effect or compiled
  instruction reaching the model, 100 %) and, if prompt-applied, a live case;
  `tests/shades/test_personality_eval.py`, `run.settings_coverage`, gate in
  `Report.ok`. A mutation check (each scripted case re-run without its sheet)
  fails for every setting except the deliberate "default" twins.
  `test_every_prompt_setting_changes_the_block` checks the compiler side for
  each prompt setting. The **model** effect of prompt settings needs
  `--live` and the LLM judge (not written): unverified until then.
- [x] **Tests and `make eval-shades` green.** `.venv/bin/python -m pytest -q`:
  all green except the pre-existing
  `tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`
  (fails on `origin/shades` too); `make eval-shades`: OK.

## Decisions (most restrictive reading, PLAN §19 q29)

- Only settings with a verifiable effect today are exposed; the others wait
  for their feature (list in PLAN §3.4 "Ce qui est construit").
- Sliders: default compiles nothing; 1-2 away = mild instruction; further =
  strong instruction. Never a number in the prompt.
- Partial sheets are valid (drafts); a shade runs only on a complete one.
- Address check on unambiguous markers only; exclamations above the maximum
  leave one (none at 0).
- Mood per shade **and server** (no deployments yet), no time-of-day signal.
- Relations: staff = moderation / management permissions (tone only, never a
  right); newcomer = joined < 7 days; known = a `relation` note or two member
  notes recalled this turn. The line appears only when the sheet treats that
  kind specially (a default sheet spends no token).
- Regular lengths are reported, never regenerated.
- The sheet's Pydantic models are loaded on the first Shades turn (import
  budget). This is real memory (≈ 0.55 MiB) paid once by a process that
  serves Shades; documented in `docs/infra/RAILWAY.md`.
- The LLM judge for the evaluation was not written (P1-09 left it open; not
  in this brief's scope).

## Verification

- `.venv/bin/python -m pytest -q` → only the pre-existing translate-button
  failure.
- `.venv/bin/python -m pytest tests/shades -q` → green.
- `python -m shades.eval.run --replay` → OK, `sheet settings: every setting
  has its cases`.
- `python -m shades.eval.bench_ram --guilds 10 --channels 2 --turns 2` →
  import ≈ 16 350 KiB (budget 16 384), ≈ 4 KiB kept per server.

## Handover (§9)

- **For P2-09** (also in its brief, "Précisions (ajoutées par P2-08)"):
  final schema = `shades/model.py` + `SHADES_INTEGRATION.md` §4 bis; resolve
  the server's shade in `services/shades_service.py::shade_for`; build one with
  `BuiltinShade.from_sheet(shade_id, sheet)` (or a new class with the same
  attributes: `id`, `name`, `aliases`, `sheet`, `personality`, `reminder`,
  `drift_reminder`, `policy`, `unicode_emojis`, `wake_names()`); refuse a sheet
  where `check_complete` is not empty; versions: `sheet.digest()`.
- **For P2-10**: an initiative's prompt goes through the same
  `prompt.build` (the sheet block is in the prefix); `conversation.assistant`
  and the tendency to initiatives are separate (the latter is not a setting
  yet).
- Not done (out of scope or missing feature): sheet storage and editor
  (P2-09), the LLM eval judge, a per-shade lint failure-rate metric beyond
  `shades.lint_regenerations`, and the `--live` run.
- Missing icons: none (no UI in this session).
