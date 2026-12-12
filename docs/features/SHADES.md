# Shades — what it does today

Short version for a reader in a hurry. The full design is in
[shades/PLAN.md](shades/PLAN.md), the session list and status in
[shades/README.md](shades/README.md).

**Shades** makes Moddy a character that takes part in a server's conversations:
call it by name, mention it or reply to it, and it answers like a member would
(plain text, the server's language, short). Part 1 (the core) is built on the
`shades` branch and runs **only on test servers**.

## Switches

| Variable | Effect |
|---|---|
| `SHADES_ENABLED` | global switch (default off) |
| `SHADES_GUILD_IDS` | the test servers where the module exists at all |
| `LLM_HARD_LIMIT_USD_PER_DAY` | hard daily spend limit (default 20 USD): past it, no paid AI call leaves, whatever happens; Redis down = refused |
| `SHADES_OBSERVE_GUILD_IDS` | observation: perceives and decides, **never speaks**; decisions logged without content |
| `/config` → Shades | per server: paused / simulation / active, ignored / blind / confidential channels |
| `/mod shades suspend` | the Moddy team cuts every AI feature of a server |

## One turn

1. `cogs/shades.py` filters the message (no SQL): bots, staff commands,
   ignored channels, members who opted out, blocks.
2. `services/shades_service.py`: conversation (Redis), local input checks,
   the **gate** (should it speak at all), request moderation, bounded context
   with the confidentiality filter, the layered prompt, the **brain** (model,
   linter, output checks), the tools (`actions/`), the
   send, the `shade_turns` record. During the 1.5 s batch window (back-to-back
   messages answered once) the service already starts the request moderation
   and, for a clear call, the skills embedding on the message alone
   (`_prewarm`): the turn then awaits the same call instead of making it
   (`safety.prewarm_request`, `skills.prewarm`); a message batched in changes
   the text and the turn makes its own calls.
   A message for the shade that arrives once the window is over (the turn is
   already answering) is kept as the conversation's **ask**
   (`shades:asks:<key>`, latest one only, 5 min): right after the turn releases
   its lock, the ask gets its own turn, with the messages in between batched
   in. An ask whose turn died (restart, crash) is answered by the 30 s sweep
   once the dead lock expires (`shades_service.sweep_asks`). Context-only
   messages never make an ask.
3. Everything a model writes is checked by code before it is sent: forbidden
   content, links, personal data, mentions, impersonation. A refused or
   failed action is never reported as done.
4. A sensitive action (P2-01) goes through the **isolated judge** (it reads
   only the requester's words and the action; down = refused), then the
   server's confirmation policy (`/config` → Shades: never / critical only /
   selected / always). A member without the rights gets an **approval
   request** that someone with them approves with a button or a plain reply.
   Since P2-04 a shade can create / edit / delete channels and roles, change
   channel permissions, give roles, pin, and post an announcement that pings
   `@everyone` / `@here` / a role only when the requester wrote it and holds
   the right in that channel ([ACTIONS.md](../guides/ACTIONS.md) § Server
   actions).
   Since P2-22 it can also purge recent messages, lock / unlock a channel,
   pause the server's invites during a raid, change a nickname, move or
   disconnect a member in voice, create a thread or an invite, and keep a
   list of blocked words in Discord's AutoMod ([ACTIONS.md](../guides/ACTIONS.md)
   § More server actions). A message that asks nothing (a greeting, its name,
   thanks, emojis: `shades/bare.py`) gets **no tool**, except a call alone
   ("@Moddy", "Moddy ?") right after the requester's own request: that is a
   nudge, the turn keeps its tools (`bare.is_nudge`); a tool call the model
   wrote as text is never sent and is regenerated once with the tools
   (`shades/leak.py`, `brain._without_leak`).
5. A reversible action a shade did gets an **Undo** button under its server
   log (24 h, once, for whoever has the rights).
6. Moderation (P2-05): a **moderator** can order a warn / timeout / kick /
   ban / unban through a shade (judged, a case like `/ban`); a member who
   is not one sanctions nobody, not even by approval request. When a shade
   thinks a message is a problem it can only **submit** it to the automod
   (switch *Reports by the shades* in the automod panel, off by default),
   which judges the message alone by the server's rules ([ACTIONS.md](../guides/ACTIONS.md) § Moderation).
7. Memory (P2-06): short typed notes about a member (their own words
   only), the server (admins) or a channel (14 days), recalled within a
   fixed share of the context, never another member's, never out of a
   private channel's server. Written when asked (`memory.remember`) and when
   a conversation falls asleep (one grouped extraction call). PLAN §9.
8. Message search (P2-07): when it does not know ("tu te souviens du
   tournoi ?"), the shade searches the server's messages through Discord's
   *Search Guild Messages* (`server.search_messages`). A result is kept only
   from a channel the requester reads **and** whose audience includes the
   channel it answers in (never blind / confidential, never an opted-out
   member; on an initiative, `@everyone` channels only). A few short
   excerpts, untrusted, and the rest of the turn becomes read-only. 50
   Discord searches per server per day. [ACTIONS.md](../guides/ACTIONS.md) § Message search, PLAN §9.5.
9. Personality (P2-08): a shade is a structured, versioned **sheet**
   (`shades/model.py`: identity, character sliders, writing, humour,
   relations, reactions, mood, examples / counter-examples), compiled into
   concrete English instructions (only non-default settings,
   `shades/personality/compile.py`), plus a light mood in Redis and a
   relation line (newcomer / known / staff) when the sheet asks for it. The
   linter applies the sheet's code side (forbidden words, lowercase, tu /
   vous, emojis, exclamations, length window). Moddy runs on its official
   sheet; presets (archivist, big sister, bartender, captain) are starting
   points for custom shades (P2-09). PLAN §3, schema in
   [SHADES_INTEGRATION.md](../integration/SHADES_INTEGRATION.md) §4 bis.
10. Custom shades (P2-09): on a premium server, a member with *Manage
   Server* creates a shade from a preset (`/config` → Shades → *Server
   shade*), edits its sheet and avatar, and deploys it on any server where
   they have *Manage Server*. The bot then **is** that shade there: its name
   and avatar (through `bot_customization`), its sheet, its names for the
   wake-up. The server's own identity is stored and restored when the
   module is paused or the shade removed. Every sheet, avatar and server
   rule is checked (local heuristics, moderation, a bypass check,
   SafeSearch), fail-closed; a refused one is never stored. Admins may add
   stricter rules (only restrictions). PLAN §2, contract in
   [SHADES_INTEGRATION.md](../integration/SHADES_INTEGRATION.md) §4 ter.

## What a member can do

- "Moddy, stop reading my messages" / `/preferences` → opt-out (here or
  everywhere).
- "Moddy, erase what you know about me" / `/preferences` → an owner-only
  confirmation button, then erasure of their Shades data.
- "Moddy, crée un salon #annonces-jeux dans la catégorie Jeux", "épingle ça",
  "annonce le tournoi et ping everyone" → done if they (and Moddy) hold the
  Discord right in that channel; a deletion or an `@everyone` permission
  change is always confirmed first.
- "Moddy, retiens que je joue à Valorant" → a note about them;
  `/shades memory` → see, delete, wipe or export (JSON) their notes;
  `/preferences` → Shades → where their notes may be used (this server,
  the same shade, every shade).
- Admins: `/config` → Shades → Memory (server / channel notes on or off,
  the widest scope of notes born here, purges).
- Admins: `/config` → Shades → *Server shade* (create, edit, deploy or
  remove a custom shade, stricter rules, retry the identity).

## Operating it (P1-09)

- **Telemetry**: one trace per turn through `shades/telemetry.py` (no-op by
  default). `SHADES_TELEMETRY=datadog` exports to Datadog LLM Observability
  (`ddtrace` 4.17.2, imported only then, ≈ 24 MB of RSS; set
  `DD_API_KEY`, `DD_SITE=us5.datadoghq.com`, `DD_APM_TRACING_ENABLED=false`). The
  team dashboard is at https://datadog.moddy.app (Discord login). Metadata only, except on the servers listed in
  `SHADES_TELEMETRY_CONTENT_GUILD_IDS`, and never for a member who opted out.
  The same exporter also derives `moddy.shades.*` **metrics** from every trace
  (`shades/telemetry_metrics.py`: turns by outcome, LLM calls / tokens / cost by
  role and model, errors, actions, judge verdicts, step latencies; sampling
  does not thin them; `SHADES_TELEMETRY_METRICS=0` turns them off). The team
  dashboard is built on them (`docs/infra/datadog/shades-dashboard.json`),
  because a shared Datadog dashboard does not show LLM Observability spans.
- **Counters**: `shades.*` in `bot.stats` ([STATS.md](../infra/STATS.md)).
- **Technical errors**: the `shades_errors` webhook channel
  (`LOG_WEBHOOK_SHADES_ERRORS`, else `LOG_WEBHOOK_DEFAULT`;
  [TECHNICAL_LOGS.md](../infra/TECHNICAL_LOGS.md)); safety alerts go to
  `shades_alerts` (`LOG_WEBHOOK_SHADES_ALERTS`).
- **A failed model call** is classified (`shades/errors.py::classify`):
  *transient* (timeout, 429, 5xx, a malformed request) → one in-voice phrase
  per conversation, then silence, team card after repeated failures;
  *configuration* (401 / 403 / 404: a refused key, a missing permission, a
  model not enabled; an open circuit right after one) → a Components V2 error
  card in the channel (`shades.provider_refused.*`, once per channel per
  10 min, no provider detail), a `shades_errors` card at the first failure
  with the HTTP status and the provider's answer, and no typing indicator for
  60 s (the next call fails too). The Railway log line carries the same detail.
- **A message that looks like a prompt injection costs only its author**
  (`shades/suspicion.py`): in someone else's turn it is left out of the
  context (`safety.split_context_injection`) and that turn keeps its tools;
  its author is marked for 30 min (`shades:suspect:<guild>:<user>`, Redis):
  their requests are read-only and the shade is told why and until when, so it
  explains it. A Components V2 notice (`shades.suspect_notice.*`, server
  language) answers the flagged message once per mark. A flagged message
  counts once (`shades:suspect:msg:<guild>:<message>`, 24 h): the ring buffer
  keeps it for hours and later turns re-read it, without re-marking its author
  or re-posting the notice; a new attempt while marked extends the mark
  silently. Before this, one such
  message anywhere in the last 50 made every turn of the channel read-only,
  silently. The rights line of the prompt also says the tools are what counts,
  not the shade's earlier refusals.
- **Tools per turn**: the model sees a **catalogue** of every tool this
  requester may use here (`ai_tools.catalog`: one short line each, a module's
  three config tools on one line, ~2 500 tokens for 100 tools), appended to the
  stable system prefix (still cached; the same for the same rights). Up to 8
  tools are *preloaded* from the conversation's words
  (`actions.registry.select_relevant`, a shortcut only), plus `skills.read` and
  `tools.load`. When none does what was asked, the shade loads catalogue tools
  by exact name with `tools.load` (only what this requester could have been
  offered: same Guard, same filters; 6 per call, 10 per turn); they are offered
  from its next step and **kept for the conversation**
  (`shades:tools:loaded:<channel>:<conversation>`, 30 min, saved once the reply
  is sent). A greeting (`shades/bare.py`) gets neither tools nor catalogue.
  One request may chain tools (`roles.find` then `roles.assign`); another tool
  may replace the obvious one only when it does exactly the same thing
  (slowmode through `channels.edit`), never another module's feature.
- **Staff**: `/dev shades inspect <guild>` (no content), `/dev shades tier`
  (force a tier, always expires), `/dev shades catalog`, `/dev shades reset
  [guild]` (testing: lifts the server's Shades blocks, clears read-only marks,
  abuse / guardrail / watcher counters, cached refusals and every channel's
  ring and conversations; never the config, memory, turn records, quotas or
  credits)
  ([STAFF_SYSTEM.md](../guides/STAFF_SYSTEM.md)).
- **Debugging a conversation**: `/dev shades export [channel] [count]` (dev
  only, private answer; refused as a message command in a server channel)
  sends a readable `.md` and a complete `.json` of the channel's last turns:
  verdicts (gate, language, lint, leak, output check, guardrails), tool calls
  and results, each model call's answer, what was sent, the full prompt, the
  recent channel messages and live conversations, the switches in force
  (`shades/debug_export.py`, `bot.db.shades.channel_turns`). It holds members'
  messages: Moddy team only. Hand-test list:
  [shades/TEST_REQUESTS.md](shades/TEST_REQUESTS.md).
- **Debug button (temporary)**: every message a shade sends carries a
  **Debug** button; a call that ends with nothing sent (gate, cooldown,
  breaker, crash, listener filter: ignored channel, blocked or opted-out
  member…) gets a small "{name} did not answer · `outcome`" card with the
  same button. Everyone sees it, only the Moddy team can click (any staff
  role or a developer); the click answers privately with a `.md` + `.json`:
  why (the outcome explained), the decision as the turn ended (wake, gate,
  input checks, tier, quota, timings), the live switches at the click
  (breaker, pauses, blocks, opt-out, suspension, bot permissions in the
  channel, tier, own key), the recorded turn (prompt, model calls, verdicts,
  tool calls), the channel messages and conversations. Decision kept 3 days in
  Redis (`shades:debug:<trace id>`, the turn's trace id; `…:turn` = the
  `shade_turns` row). Not for observation mode or a name said in passing that
  the gate judged was not for the shade; one filtered-call card per channel
  every 20 s. **`SHADES_DEBUG_BUTTON=0`** turns it all off
  (`shades/debug_button.py`, `utils/shades_debug_views.py`,
  `services/shades_debug.py`).
- **Leaked reasoning** (`shades/leak.py`): a model writing its reasoning or
  its instructions into the answer ("X asks…", `Reply: "…"`, "reserved
  result") is caught locally before the linter: one regeneration with a
  correction note, then the last clean quoted draft, else silence. Never sent.
  The `turn` role thinks in a separate block (catalogue `reasoning`, see
  [API_GATEWAY.md](../infra/API_GATEWAY.md)); the prompt and the reminder say
  only the message is posted.
- **Reply language**: the strict translate-button verdict, then the message's
  short chat words (`tools/langdetect.chat_words_language`), then a lenient
  ranking among the five languages (names removed), then the channel's last
  messages, then the sheet's / server's language. "Moddy ça vaaa ?" is French.
- **Evaluation**: `make eval-shades` (CI, also run by `pytest`) and
  `make eval-shades-live` (real models, manual). Every model, catalogue or
  prompt change goes through it ([shades/eval/README.md](../../shades/eval/README.md)).
- **RAM**: about 7 MB to import, about 0.2 KB kept per extra active server
  (state is in Redis) — [RAILWAY.md](../infra/RAILWAY.md).

## Not done yet (part 1 launch)

- The charter review by Jules.
- The "break it" session on a real test server (the offline scripted attack
  cases stand in for it until then).
- A live evaluation run (no `recordings.json` yet) and the LLM judge.
- Calibration of conversation durations from observation data.
- Cost per turn: **measured** on the test bot (75 replies, 24 h to 2026-12-12,
  Claude Haiku 5.5 on Bedrock, catalogue prices): mean $0.00079, median
  $0.00067 per reply; 10 200 input tokens on average, 4 900 of them read from
  the prompt cache; 2.5 s of model time. Measured before the tool-list fixes of
  that day (one list per channel, no spare tools), which aim at ~7 000 input
  tokens and ~$0.0004 per reply once the cache holds — to re-measure.
