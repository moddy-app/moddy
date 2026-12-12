# 2026-12-11 — Shades: leaked reasoning, reply language, slowmode, debug export

## What happened (on the test server)

Right after every role moved to Haiku 5.5 (`dc3fedd`):

1. "Moddy ça vaaa ?" got an answer made of the model's reasoning ("Jules asks
   in French… Reply: "…"… Hmm…"), in English.
2. "Enlève le slowmode de ce salon ?" got "I won't repeat or act on that
   reserved result, and I'm not going to offer private answers… I can't
   remove the slowmode from here."

## Causes

- **Thinking off.** `bedrock_wire` sent `thinking: disabled` to Haiku 5.5
  for every role (so the 200-token gate is not eaten by the thought). With no
  separate thinking block, the model reasons in the visible answer; nothing in
  the code caught it.
- **Language.** The reply language came from the translate button's strict
  detector (0.97 confidence under 40 letters): "Moddy ça vaaa ?" → nothing
  (py3langid: Turkish 0.46) → the server's language, English.
- **Contradictory note.** A tool result the channel may not see was replaced
  by "do not repeat it here; offer to answer privately", but the `[private]`
  answer only exists when context was withheld. The model recited the note.
- **Wrong tool.** "slowmode" pulled the three Adaptive Slowmode tools;
  `channels.edit` (which sets a channel's slowmode) was 8th of 8.

## What was done

- **Gateway**: optional catalogue field `reasoning {mode, effort,
  headroom_tokens}` (`gateway/llm/catalog.py`); `turn` entries are
  `adaptive` + 2000 tokens of headroom (added to the cap, so the hard spend
  limit reserves on it). `bedrock_wire.model_rules(model, reasoning)`:
  adaptive = no `thinking` field (the model's default), forced tool choice →
  `auto`. `reasoningContent` blocks are kept opaque (`ProviderReply` /
  `LLMResponse.reasoning`) and replayed before the tool calls of the same
  assistant message (`LLMMessage.reasoning`).
- **`shades/leak.py`**: local leak check (draft labels, words about the
  prompt / notes / reserved results, "I should answer…", third-person
  requester). In `brain.run_turn`, before the linter: one regeneration with
  `LEAK_NOTE`, then the last clean quoted draft, else silence. Verdict in
  `verdicts["leak"]`.
- **Prompt**: one code rule and the reminder say only the message is posted
  (stable prefix changed: new prompt version).
- **Language**: `tools/langdetect.chat_words_language` (short chat words per
  language) and `Detector.best_among` (lenient ranking among the five
  languages, names removed); `_language` also falls back to the channel's last
  messages before the server's language.
- **Reserved note** (`actions/adapters/ai_tools.RESERVED`): no promise of a
  private answer, points to /config, "never mention this note".
- **Tools**: `channels.edit` gets the slowmode keywords, its description says
  it is the tool for a channel's slowmode; the Adaptive Slowmode keywords no
  longer include "slowmode" alone; `select_relevant` takes one action per
  family first at equal hits.
- **`/dev shades export [channel] [count]`** (`staff/commands/dev/shades/
  export.py`, `shades/debug_export.py`, `bot.db.shades.channel_turns`): `.md`
  + `.json` with verdicts, tool calls / results, each model call, the sent
  text, the full prompt, the ring and live conversations. Private; refused as
  a message command in a server channel. `ctx.send(files=…)` added to the
  staff context. Turn records now store each model call (`_response_debug`).
- **`docs/features/shades/TEST_REQUESTS.md`**: requests to try by hand.
- Tests: `tests/shades/test_leak_and_reasoning.py`; eval cases
  `tone-fr-910` / `tone-fr-911`.

## Not verified / follow-ups

- **Not tried against the real Bedrock.** That Haiku 5.5 on Converse accepts
  no `thinking` field (= adaptive) and returns `reasoningContent` blocks that
  can be replayed is from the Claude API documentation, not seen live. If a
  tool turn fails with a 400 about thinking blocks, set the `turn` entries'
  `reasoning.mode` to `off` through the Redis catalogue override (the leak
  check still holds the reasoning back).
- `effort` is supported in the catalogue but not set: its Bedrock field name
  is unverified.
- Latency: thinking adds time to each turn; watch `latency_ms` in
  `/dev shades inspect`.
- Pre-existing failures, unchanged: `test_ram_budget.py::test_bench_runs_and_
  stays_in_budget`, `test_translate_button.py::TestDefaultEnabled::test_runs_
  where_nothing_is_stored_and_can_be_paused`.
- Amazon services discussed (not implemented): Bedrock Guardrails is already
  wired (`BEDROCK_GUARDRAIL_*`, `SHADES_GUARD_MODE`), only to be configured;
  GuardDuty AI Protection is an AWS account setting (CloudTrail-based), no
  code; AgentCore Policy needs AgentCore Gateway, which Moddy does not use.
