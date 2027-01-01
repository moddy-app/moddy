# CLAUDE.md — Moddy Bot AI Agent Guide

> This file is the primary entry point for AI agents (Claude Code, Copilot, etc.) working on the Moddy project.
> It provides a complete overview of the project architecture, conventions, and pointers to detailed documentation.

--- 

## Project Overview 
 
**Moddy** is a production-grade **Discord bot** for community moderation and utilities, built in Python and hosted on **Railway**

| Key Info | Value |
|---|---|
| Language | Python 3.11+ |
| Framework | discord.py 2.6+ (with Components V2) |
| Database | PostgreSQL (asyncpg) |
| HTTP Server | FastAPI + Uvicorn (health checks + internal API) |
| Hosting | Railway (containerized) |
| i18n | JSON-based (French, English, Spanish, Portuguese, German) |
| Error Tracking | Centralized handler + database logging |
| License | CC BY-NC-SA 4.0 |

---

## Project Structure

```
moddy/
├── .github/workflows/tests.yml # CI: test suite + automod eval, on every pull request and on main
├── main.py                    # Entry point — launches bot + FastAPI server
├── bot.py                     # ModdyBot class — core bot logic and events
├── config.py                  # Configuration from Railway env vars
├── database.py                # Database backward-compat shim
├── moddy/                      # Internal discord.py-compatible framework (app_commands.py: surfaces, Duration)
│   └── next_components.py      #   Collapsible, "…" Overflow Menu, Color Picker (not in discord.py 2.7.1 yet;
│                               #   patches discord.py, exported by moddy.ui) — docs/guides/NEXT_COMPONENTS.md
│
├── cogs/                      # Discord slash commands and event handlers
│   ├── error_handler.py       #   Centralized error handler (38KB)
│   ├── config.py              #   /config command (module configuration; small modules grouped under
│   │                          #   one entry through ModuleBase.CONFIG_GROUP, e.g. Utilities; two modules
│   │                          #   sharing one screen through CONFIG_PARENT, e.g. Welcome)
│   ├── module_events.py       #   Event handlers for modules
│   ├── team_link_events.py    #   Gateway wiring + boot recovery for the linking window
│   ├── server_tag_events.py   #   Gateway hooks: server tag text + Auto Role tag roles sync
│   ├── help.py                #   /help, !help: every command, from the declarations
│   ├── invite.py              #   /invite command
│   ├── bug_report.py          #   /bug-report command (Modal V2 → team channel)
│   ├── brocoli_chat.py        #   Brocoli in a channel (dev-guild gated, SSE → Components V2)
│   ├── emoji.py               #   /emoji (one emoji, or several pasted from a message)
│   ├── privacy.py             #   /privacy (personal data: download, delete) + loop that finishes interrupted erasures
│   ├── reminder.py            #   /reminder-add, /reminders (through the reminders.* actions)
│   ├── bump_reminder.py       #   Bump Reminder listener + 30s sweeper loop + directory-join offer
│   ├── bump_prospects.py      #   Bump prospects: scan triggers + follow-up loop (internal, team-side)
│   ├── member_applications.py #   Discord join requests: gateway parser hook + reconciliation poll
│   ├── sanction_appeals.py    #   Sanction appeals: reminder loop (docs/features/SANCTION_APPEALS.md)
│   ├── stats_events.py        #   Statistics emitters (commands, members, guild joins)
│   ├── datadog_metrics.py     #   Bot health + activity → Datadog every 30 s (off without DD_API_KEY)
│   ├── saved_messages.py      #   Message bookmarking
│   ├── translate.py           #   /translate + Translate menu (DeepL, through the translate.* actions)
│   ├── announcement_translation.py #  Support-server announcements translated once → flag buttons
│   ├── announcement_verification.py # Manager/Dev authenticate announcements → check_circle reaction + Translate button under relayed copies
│   ├── text_tools.py          #   /fix, /rephrase, /summarize (OpenAI, Modal V2 + context menus)
│   ├── custom_messages.py     #   /message (link to the dashboard) + dashboard tasks (docs/features/CUSTOM_MESSAGES.md)
│   ├── voice_transcription.py #   "Transcribe" context menu (Groq Whisper; images → OCR)
│   ├── ocr.py                 #   /ocr (Google Vision document OCR)
│   ├── ai_detector.py         #   /ai-check (C2PA + generation metadata + OpenAI SynthID check, image or message link)
│   ├── tools_text.py          #   /define, /tldr, /regex, /diff, /textstats (docs/features/TOOLS_TEXT.md)
│   ├── tools_security.py      #   /pwned, /password, /uuid, /hash, /jwt, /color
│   ├── tools_web.py           #   /whois, /dns, /ssl, /subdomains, /link-check
│   ├── tools_lookup.py        #   /status, /company, /username
│   ├── tools_media.py         #   /image (resize, compress, convert, remove background), /convert
│   ├── tools_inspect.py       #   /sauce (SauceNAO + trace.moe; no menu: the 5 message menus are taken)
│   ├── activity.py            #   Activity events: messages, voice, reactions, invitations, boosts → bot.activity_rewards
│   ├── levels.py              #   /level, /levels add|remove|set + inactivity loop
│   ├── economy.py             #   /balance, /daily, /shop (also under /economy), /economy-staff add|remove|set + purchases loop
│   ├── leaderboard.py         #   /leaderboard (levels or money), published by either module
│   ├── music_links.py         #   /music (Spotify → Deezer / Apple Music / YouTube Music)
│   ├── webhook.py             #   Webhook management
│   ├── logs.py                #   Advanced server logs — Discord wiring only
│   ├── message_vault.py       #   Message vault: capture (messages + edits) for logged servers, erase on guild remove
│   ├── social_notifications.py #  Social notifications dispatch + feeds service wiring
│   ├── altguard.py            #   AltGuard verdicts, membership events, /altguard verify|unverify
│   ├── automod_profiles.py    #   Automod member profiles: periodic hold sweep (renew / lift timeouts)
│   ├── modmail.py             #   Modmail: DM + ticket-channel gateway events → bot.modmail
│   ├── tickets.py             #   /ticket group (module-gated) + channel cleanup + staff-thread guard
│   ├── staff_team.py          #   /rank, /derank, /absence, /staff + absence sweeper (docs/features/STAFF_TEAM.md)
│   ├── temp_voice.py          #   Temporary voice channels: voice/channel listeners + 15 s sweeper + boot recovery
│   ├── interserver_commands.py #  Inter-server commands
│   ├── ping.py, user.py, avatar.py, banner.py, roll.py, moddy.py
│   ├── someone.py             #   /someone (public mention of a random member who already talked, via Discord's message search)
│   ├── preferences.py         #   /preferences (timezone, Discord theme → icon colour, forced language)
│   ├── blacklist_check.py     #   Global suspension gate for prefix commands (cases system)
│   ├── cases_user.py          #   Personal cases browser (/mycases — all servers, filters, read-only)
│   ├── cases_server.py        #   Server cases browser (/cases — guild scope, mod actions, perms)
│   ├── case_sync.py           #   Auto-records guild sanctions as cases (audit log)
│   ├── text_moderation.py     #   Text-only moderation commands (!unban, !unmute, !unwarn, !caselist, !note, !proof, !delproof) through the moderation.* actions (docs/features/TEXT_COMMANDS.md)
│   ├── server_backups.py      #   /backup (sauvegarde), one command → one private message + loop for the runs a restart cut short + dashboard tasks
│   ├── surveillance.py        #   /surveillance + message/reaction relay + sweeper (docs/features/SURVEILLANCE.md)
│   ├── mass_actions.py        #   /mass add-role|remove-role|unban-all|ban|kick + the loop that continues them after a restart (docs/features/MASS_ACTIONS.md)
│   ├── channel_moderation.py  #   /clear, /lock (verrouiller), /unlock (déverrouiller), /slowmode + the auto-unlock sweeper (docs/features/CHANNEL_MODERATION.md)
│   ├── recruitment.py         #   /recruitment (module administrator roles) + retention purge (docs/features/RECRUITMENT.md)
│   ├── auto_restore_roles_commands.py
│   ├── cog_manager.py         #   Hot-reload / disable cogs
│   ├── console_logger.py      #   Copies the logs to a Discord channel
│   ├── command_logger.py      #   Non-staff command usage → technical webhook logs
│   ├── dev_logger.py          #   Dev logging
│   ├── dev_tools.py           #   Developer tools
│   └── subscription.py        #   /subscription command (user subscription status)
│
├── modules/                   # Server-level configurable features
│   ├── module_manager.py      #   ModuleManager + ModuleBase class (CONFIG_SCHEMA, config_for_schema,
│   │                          #   after_config_change, available_in / is_available)
│   ├── config_schema.py       #   Machine-readable module config: markers (READ_ONLY, FREE_TEXT, AUTO_*),
│   │                          #   patch model, merge by id / key, diff, snapshot
│   ├── welcome_channel.py     #   Welcome messages in channels (up to 5, Components V2, optional generated image)
│   ├── welcome_dm.py          #   Welcome DM to new members (one per server, Components V2)
│   ├── auto_role.py           #   Auto role assignment (join roles + server tag roles)
│   ├── auto_restore_roles.py  #   Role restoration on rejoin
│   ├── starboard.py           #   Reaction-based starboard
│   ├── levels.py              #   Levels: XP gains, reward roles, announcements, inactivity loss
│   ├── economy.py             #   Economy: Oddies or the server's currency, daily gift, shop articles
│   ├── adaptive_slowmode.py   #   Adaptive slowmode (EWMA + hysteresis)
│   ├── interserver.py         #   Inter-server message relay
│   ├── social_notifications.py #  Social notifications (via moddy-feeds service)
│   ├── bump_reminder.py       #   Bump reminders (Disboard, DiscordL, French.gg…)
│   ├── altguard.py            #   AltGuard anti multi-account verification gate
│   ├── member_applications.py #   Member Applications (review Discord "Apply to Join" in a channel)
│   ├── surveillance.py        #   Surveillance of one member (ping on logs, or a forum post)
│   ├── sanction_appeals.py    #   Sanction Appeals (appeal link in the sanction DM, form on the website, forum decision)
│   ├── recruitment.py         #   Staff recruitment (announcement, positions, forms, forums)
│   ├── tickets.py             #   Tickets (panels, categories, permissions, claim)
│   ├── temp_voice.py          #   Temporary voice channels ("join to create", panel in the channel chat, waiting room)
│   ├── automod_ai.py          #   Automod (applies decisions, cases+evidence, scalable features,
│   │                          #   member profiles: avatar / banner / names via apply_profile_decision)
│   ├── bot_customization.py   #   Bot identity per guild (nick/avatar/banner/bio + name style)
│   ├── voice_transcription.py #   Voice message transcription (button or automatic)
│   ├── ai_detector.py         #   AI Detector: replies under C2PA-attested images (DEFAULT_ENABLED)
│   ├── logs.py                #   Advanced server logs (config + routing, 172 events)
│   ├── music_links.py         #   Music links: alternatives under Spotify links (DEFAULT_ENABLED)
│   ├── translate_button.py    #   Translate button under foreign-language messages (opt-in)
│   └── configs/               #   Components V2 config UIs per module
│       ├── server_settings_config.py      # Server-wide settings (language)
│       ├── _test_send.py                  # Shared "Send a test" button (message modules) + TestResult/marker
│       ├── adaptive_slowmode_config.py
│       ├── altguard_config.py             # AltGuard gate (channel, roles, logs)
│       ├── member_applications_config.py  # Member Applications (channel, roles, preset reasons Modal V2)
│       ├── sanction_appeals_config.py     # Sanction appeals (forum, form steps, sanctions, roles)
│       ├── recruitment_config.py          # Recruitment (announcement, positions, questions, roles)
│       ├── social_notifications_config.py
│       ├── bump_reminder_config.py        # Bump reminders list + Modal V2
│       ├── automod_ai_config.py           # Automod: first-run wizard (+ Skip), home (instant save, generic state, delete)
│       ├── automod_ai_sanctions_config.py # Automod: sanctions list, one infraction (multi-actions, timeout Modal V2, approval), custom infractions
│       ├── automod_ai_advanced_config.py  # Automod: monitoring, exemptions, advanced (draft + Save/Cancel)
│       ├── automod_ai_common.py           # Automod panel: normalize, drafts (pending edits), effective wording, navigation
│       ├── automod_ai_precedents_view.py  # Learned-precedents browser (persistent dynamic items)
│       ├── welcome_config.py              # Welcome: one screen for welcome_channel + welcome_dm (CONFIG_PARENT),
│       │                                  # creation modal, image style menu + drawn preview
│       ├── tickets_config.py              # Tickets: panel list (root screen)
│       ├── tickets_panel_config.py        # Tickets: one panel (channel, style, categories)
│       ├── temp_voice_config.py           # Temporary voice: main screen + advanced screen (draft + Save/Cancel)
│       ├── tickets_category_config.py     # Tickets: one category + its per-role permissions
│       │                                  # (tickets_config.py also holds the module-wide
│       │                                  #  settings screen: transcripts, detection, ratings, logs)
│       ├── voice_transcription_config.py  # Voice transcription (status, mode, channels)
│       ├── ai_detector_config.py          # AI Detector (announced verdicts, ignored channels)
│       ├── bot_customization_config.py    # Bot customization (identity Modal V2 + name style)
│       ├── economy_config.py              # Economy (currency, shop, gains, card, exclusions)
│       ├── _rewards.py                    # Shared by Levels and Economy: amount / source / card modals
│       ├── levels_config.py               # Levels (gains, levels + roles, announcement, card, limits, decay)
│       ├── logs_config.py                 # Server logs (categories, events, options)
│
├── core/                      # Feature cores: the logic behind modules / commands, one package per feature.
│   │                          #   A new feature's core goes HERE, never at the repository root
│   ├── activity/                  # What members do, delivered to the modules that reward it — docs/features/ACTIVITY.md
│   │   ├── sources.py             #   Registry of the sources (amounts, guards), pure
│   │   └── service.py             #   bot.activity_rewards: emit, guards, emit_later
│   ├── aidetector/                # AI image detector core (pure; no Discord, no DB)
│   │   ├── formats.py             #   Magic-byte sniffing + cheap C2PA marker test
│   │   ├── png_text.py            #   Unsigned SD / ComfyUI parameters in PNG text chunks
│   │   ├── manifest.py            #   Trusted C2PA store -> verdict + privacy whitelist
│   │   ├── verify.py              #   c2pa-python read (trust list, EKUs, network off)
│   │   ├── provenance.py          #   OpenAI provenance check answer (SynthID / OpenAI C2PA) -> finding
│   │   └── analysis.py            #   One image -> Analysis (verdict or reason)
│   ├── automod/                   # Automod DETECTION pipeline (decides only; no side effects)
│   │   ├── infractions.py         #   Infraction catalogue (single source of truth) + per-server `sanctions` schema/validation
│   │   ├── custom_infractions.py  #   Server-defined infractions: schema, templates, keywords, routing refs
│   │   ├── image_hash.py          #   Pillow-only pHash/dHash, safe decode, known-hash index
│   │   ├── scam_anchors.py        #   OCR-noise-tolerant scam anchor scorer (routes to nano)
│   │   ├── image_policy.py        #   SafeSearch → verdict, monthly pacing, scam pre-rules
│   │   ├── engine.py              #   Shared per-bot orchestrator (funnel entry)
│   │   ├── presets.py             #   Wizard protection levels (Light/Balanced/Strict) -> full config
│   │   ├── prefiltre.py / triviaux.py / blocklist.py / embeddings.py / nano.py
│   │   ├── relations.py           #   Relationship graph + target-reaction signals (familiarity)
│   │   ├── routing.py             #   Difficulty router (nano→mini) + heavy-sanction confirm (S6)
│   │   ├── precedents.py          #   Server precedents matcher (jurisprudence RAG, pure) (S7)
│   │   ├── normalize.py / injection.py / rules_check.py / schemas.py / constants.py
│   │   ├── bareme.py              #   Deterministic sanction scale (cran ladder + recidivism, per-server overrides)
│   │   ├── actions.py             #   Multi-action vocabulary (delete/warn/timeout/kick/ban), exact timeouts parse/format, cran bridge
│   │   ├── approvals.py           #   Moderator-approval snapshots, permissions, expiry (pure)
│   │   ├── cache.py               #   LRU+TTL score cache (embedding de-duplication)
│   │   ├── eval/                  #   Regression harness (golden set, offline runner, shadow annotations)
│   │   │   ├── golden.jsonl / fixtures.json / golden_baseline.json
│   │   │   ├── run.py             #     Offline runner (--replay/--live, CI gate on faux_positif_reel)
│   │   │   └── import_candidates.py #   annotated candidates → golden JSONL (make eval-import)
│   │   └── data/references.json   #   Embedding reference phrases (FR + EN)
│   ├── bumpreminder/              # Bump detection core (pure; no Discord, no DB)
│   │   ├── registry.py            #   The 7 supported directories + their markers
│   │   ├── detect.py              #   Success/failure funnel, next-bump time, intervals
│   │   └── prospects.py           #   Bump prospects: directory present, no reminder bot
│   ├── channelmod/                # Channel moderation core (pure; no Discord, no DB) — docs/features/CHANNEL_MODERATION.md
│   │   └── clean.py               #   /clear: request, filters, 14-day bulk limit, result; lock.py: /lock duration, staff roles, permission snapshot; slowmode.py: /slowmode duration (6 h max)
│   ├── custommessages/            # Custom message core (pure): block format, limits, validation — docs/features/CUSTOM_MESSAGES.md
│   ├── economy/                   # Economy core: Oddies rules, Currency (no DB) — docs/features/ECONOMY.md
│   ├── levels/                    # Levels core (no DB) — docs/features/LEVELS.md
│   │   ├── scale.py               #   XP ↔ level, from the levels the admins create (only the XP is stored)
│   │   ├── card.py                #   The /level picture (Pillow)
│   │   └── reactions.py           #   Level-up reaction emojis, uploaded from assets/emojis/levels
│   ├── massactions/               # Mass actions core (pure): kinds, targets, pasted lists, shared pacer — docs/features/MASS_ACTIONS.md
│   ├── managemigration/           # Transfer from Manage: pure converters + guard — docs/features/MANAGE_MIGRATION.md
│   │                              #   (with cogs/, services/, db/repositories/, internal_api/routes/ manage_migration*, manage_onboarding*)
│   ├── messagevault/              # Message vault core (pure): key hierarchy + scrypt(message id), records,
│   │                              #   packet format, snowflake time — docs/features/MESSAGE_VAULT.md
│   ├── privacy/                   # Personal data core (pure): every table classified (export, fate, erasure SQL), ZIP — docs/features/PRIVACY.md
│   ├── recruitment/               # Recruitment rules: limits, config, answers, who may decide (pure) — docs/features/RECRUITMENT.md
│   ├── serverbackup/              # Server backups core (pure; no Discord, no DB) — docs/features/SERVER_BACKUPS.md
│   │                              #   elements, codes, snapshot, Discord template → snapshot, plan (what a restoration changes), id remap
│   ├── serverlogs/                # Advanced server logs (the log messages themselves)
│   │   ├── forum.py             #   Forum destinations: one post per category (created, reused, recreated)
│   │   ├── registry.py            #   Single catalogue of categories + events (source of truth)
│   │   ├── renderer.py            #   The only place deciding what a log looks like + formatters
│   │   ├── dispatcher.py          #   Per-channel webhooks, 10-embed batching, bounded queues
│   │   ├── audit.py               #   Gateway-fed audit-log cache ("who did this", no REST call)
│   │   ├── service.py             #   Listener API: open() / submit() / executor()
│   │   └── listeners/             #   One builder module per category + _diff.py (before/after)
│   │                              #   members, messages, channels, roles, guild, threads, voice,
│   │                              #   invites, assets, scheduled_events, stage, polls,
│   │                              #   integrations, automod, moderation
│   ├── social/                    # Social notifications core (pure): message variables, truncation — docs/features/SOCIAL_NOTIFICATIONS.md
│   ├── staff/                     # Staff team core (pure): rules.py (hierarchy, posts, editing), chart.py (the dashboard chart as a picture)
│   ├── surveillance/              # Actions that can be watched + stored config (pure) — docs/features/SURVEILLANCE.md
│   ├── tickets/                   # Automatic follow-up rules (pure): limits, bare greetings, prompt, verdict — docs/features/TICKETS.md
│   ├── textcmd/                   # Case references and links typed in the text moderation commands (pure)
│   ├── tempvoice/                 # Temporary voice core (pure; no Discord, no DB) — docs/features/TEMP_VOICE.md
│   │   ├── config.py              #   Stored config: defaults, normalize, config_problems
│   │   ├── template.py            #   Channel name from the template + sanitising
│   │   └── rules.py               #   Permission overwrites, limit parsing, who may manage / claim, deletion due
│   ├── teampage/                  # moddy.app/team personal pages: field rules, links (pure) — docs/features/TEAM_PAGE.md
│   └── tools/                     # Utility tools core (pure; no Discord, no DB) — docs/features/TOOLS.md
│       ├── wiktionary.py, regex_test.py, diffing.py, textstats.py, text_escape.py   # text
│       ├── hashing.py, generators.py, jwt_decode.py, color.py, data/                  # security & dev
│       ├── domain/ (rdap, doh, tls, crtsh, names), linkcheck.py                       # domains & links
│       ├── status_registry.py, company.py, whatsmyname.py                            # lookups
│       ├── image_ops.py, bg_removal.py (u2netp via onnxruntime), convert/, media_errors.py
│       ├── welcome_image.py                                                          # welcome banner (4 styles: glow, simple, centered, portrait) + background upload normaliser
│       ├── sauce.py                                                                  # inspection
│       └── music.py, langdetect.py (py3langid)                                       # modules
│
├── actions/                   # One declaration, every surface (slash, button, dashboard, shades) — docs/guides/ACTIONS.md
│   ├── spec.py                #   Risk, ActionSpec, LazyParams, Actor, ActionContext, ActionResult
│   ├── registry.py            #   @action, explicit ACTION_MODULES, available_for, select_relevant
│   ├── guard.py               #   Deterministic Guard: module, surface, member/bot perms where Discord checks,
│   │                          #   hierarchy of targets, origin, read-only / initiative
│   ├── policy.py              #   Shade-surface policy: confirmation modes, judge threshold, delegation,
│   │                          #   sensitive rate limit (the judge itself ships with Shades: absent = refused)
│   ├── runner.py              #   run(): the only execution path (Guard → validation → policy → simulation →
│   │                          #   handler → audit in action_runs); resume() / decline() of pending requests
│   ├── undo.py                #   actions.undo(run_id): 24 h, once, Redis lock, inverse through the runner
│   ├── builtin.py             #   server.info, modules.status (READ)
│   └── adapters/              #   slash.py: run_from_interaction (ephemeral answer) / run_interaction (command answers)
│       └── text/              #   Text commands (!ban) from the slash declarations: catalogue, parser, permissions,
│                              #   TextInteraction, dispatcher (bot.text_commands), Open button
│
├── minibots/                  # Mini-bots core: single-feature Discord apps sharing Moddy's code + DB
│   ├── ownership.py           #   Pure: who runs a module config (`app` key, absent = moddy), can_claim
│   ├── spec.py                #   MiniBotSpec + SPECS registry (Bump Reminder), app_display_name
│   ├── status.py              #   Redis contract (minibots:status / apps / control / ack)
│   ├── resources.py           #   Shared once: 1 small DB pool, Redis, i18n, TechLogger
│   ├── client.py              #   MiniBotClient(commands.Bot): lean cache (no members/messages), ModuleManager(app=…)
│   ├── builtin.py             #   Automatic per bot: /config (single module), /about, welcome DM, command sync
│   ├── staff.py               #   Staff commands on a mini-bot (@Bot d.eval …), allowlist
│   ├── queries.py             #   Info questions Moddy's staff commands ask the mini-bots (mutuals, servers…)
│   ├── emojis.py              #   Moddy's app emojis copied to each mini-bot app + send-time id swap
│   ├── branding.py            #   Under a mini-bot, translated texts name the bot instead of "Moddy"
│   ├── runtime.py             #   N clients in ONE process: supervision, heartbeat, control, periodic jobs
│   ├── main.py                #   `python -m minibots.main` (second Railway service)
│   ├── bots/bump_reminder.py  #   Bump Reminder mini-bot: zero setup, smart welcome, directory added later
│   └── bots/altguard.py       #   AltGuard mini-bot: joins/departures without member cache, own verdict
│                              #   subscription, Auto Role hand-off to Moddy (minibots:moddy)
│
├── stats/                     # Statistics (aggregate before writing)
│   ├── registry.py            #   Every metric declared once (no migration to add one)
│   ├── service.py             #   bot.stats — incr()/observe_unique(), 60s flush to PG
│   └── rollup.py              #   Daily snapshots, hourly→daily ageing, partition purge
│
├── notifications/             # Centralized notifications (EVERY DM goes through it)
│   ├── models.py              #   Uniform payload + source + service registry + hashing
│   ├── render.py              #   Payload → Components V2 + `sent by` attribution line
│   └── service.py             #   NotificationService (bot.notifications)
│
├── devtools/                  # Developer tools, never imported by the bot
│   ├── wash/                  #   `python -m devtools.wash MODULE`: random people torture a module of the real bot
│   │                          #   and every fault is reported — docs/guides/WASHING_MACHINE.md
│   ├── board/                 #   `python -m devtools.board MODULE`: every screen of a module on one page, linked by
│   │                          #   its buttons; one path per module in boards/ — docs/guides/WHITEBOARD.md
│   ├── fakediscord/           #   Fake Discord (REST, gateway, permissions, payload rules), jumping clock, throwaway PostgreSQL
│   ├── preview/               #   `python -m devtools.preview TARGET`: a message (Components V2, embed, modal) → PNG
│   │                          #   very close to the real Discord, dark + light, no token / DB — docs/guides/MESSAGE_PREVIEW.md
│   └── scripts/               #   Manual one-off scripts (webhooks, badges, SVG → PNG…), run by hand
│
├── staff/                     # Staff/dev command system (message + slash)
│   ├── base.py                #   StaffCommandsCog (auto-delete tracking)
│   ├── staff_commands.py      #   Entrypoint extension for the new framework
│   ├── framework/             #   Scalable dual message+slash engine (see docs)
│   │   ├── cog.py             #     Dispatcher: routing, perms, logging, incognito
│   │   ├── command.py         #     StaffCommand base + SlashOption + registry
│   │   ├── context.py         #     StaffContext (unifies message + slash)
│   │   ├── registry.py        #     Discovery + build of the two slash groups (/staff, /dev)
│   │   ├── layout.py          #     THE table: which buttons are on which /team card
│   │   ├── cards.py           #     Draws and runs those buttons (persistent, rights re-read per click)
│   │   ├── design.py          #     Standardized Components V2 panels (accents)
│   │   └── parsing.py         #     Arg helpers (user/guild id)
│   ├── commands/hub/          #   /team find, site, members
│   ├── commands/team/         #   /team user, server, flex, help + the actions of the server card
│   │                          #   (Moddy Team roles, access, staff ticket, /config: docs/features/LINKED_ROLES.md)
│   ├── commands/com/          #   /team send — notification to a user, a server, or a group
│   ├── commands/mod/          #   /team automod + case/, global_sanction/, altguard/, notification actions
│   ├── commands/manage/       #   Actions: team member panel, badges, privacy, stripe/, redirect/, banner/…
│   └── commands/dev/          #   /dev commands (one file each, one permission node each)
│
├── db/                        # Database layer (repository pattern)
│   ├── base.py                #   ModdyDatabase core class
│   └── repositories/          #   Specialized repos
│       ├── users.py, guilds.py, staff.py, errors.py
│       ├── reminders.py, saved_messages.py, saved_roles.py
│       ├── moderation.py, interserver.py, attributes.py
│       ├── altguard.py          #   AltGuard verifications + gate state (altguard_*)
│       ├── brocoli.py           #   The team's threads of Brocoli DMs (brocoli_threads)
│       ├── modmail.py           #   Copies of relayed modmail messages (modmail_messages)
│       ├── economy.py           #   Balances, purchases, hidden contents (economy_*)
│       ├── levels.py            #   Member XP, card backgrounds (member_levels, level_card_images)
│       ├── activity.py          #   One-time gains + invitations (activity_claims, activity_invites)
│       ├── tickets.py           #   Live ticket state incl. claim (tickets table)
│       ├── temp_voice.py        #   Temporary voice channels, access lists, log (temp_voice_* tables)
│       ├── ticket_transcripts.py #  Archived ticket conversations, compressed (ticket_transcripts)
│       ├── ticket_ratings.py    #   Ticket handling ratings + staff aggregates (ticket_ratings)
│       ├── welcome_images.py    #   Background pictures of welcome messages (welcome_images, BYTEA)
│       ├── appeals.py           #   Automod sanction appeals (case_appeals)
│       ├── enforcements.py      #   Global sanction appeal countdowns (case_enforcements)
│       ├── eval_candidates.py   #   Automod eval/annotation corpus (automod_eval_candidates)
│       ├── precedents.py        #   Automod server precedents (automod_precedents, RAG)
│       ├── automod_learning.py  #   Automod labeling queue + learned hashes/references/terms
│       ├── automod_profiles.py  #   Automod profile holds (automod_profile_holds)
│       ├── automod_approvals.py #   Automod pending moderator approvals (automod_pending_approvals)
│       ├── token_alerts.py, token_secrets.py
│       ├── subscription.py    #   Subscription read-only queries (incl. is_guild_premium)
│       ├── notifications.py   #   Notifications, deliveries, abuse reports
│       ├── support_requests.py #  Bug reports / config-help requests + their exchange
│       ├── social.py          #   Social notifications subscriptions
│       ├── bump.py            #   Pending bump reminders (bump_reminders)
│       ├── bump_prospects.py  #   Servers bumping without a reminder (bump_prospects)
│       ├── surveillance.py      #   Surveillances: draft → active / paused → ended (surveillances)
│       ├── mass_actions.py      #   Mass action running on a server: exact targets, progress, lease (mass_actions)
│       ├── channel_locks.py   #   Channels locked by /lock: permission snapshot + unlock_at (channel_locks)
│       ├── backups.py         #   Server backups, their pictures and restorations (guild_backups, guild_backup_assets, guild_backup_jobs)
│       ├── custom_messages.py    #   Messages posted for a server (custom_messages)
│       ├── staff_profiles.py  #   Pages of the team on moddy.app/team (staff_profiles), read by the backend
│       ├── slowmode_holds.py  #   Manual /slowmode on a channel Adaptive Slowmode watches: the module pauses (channel_slowmode_holds)
│       ├── log_forum_posts.py #   Server logs: the forum post of each category (log_forum_posts)
│       ├── member_applications.py # Review cards of Discord join requests (member_applications)
│       ├── sanction_appeals.py  #   Manual sanction appeals (sanction_appeals)
│       ├── recruitment.py       #   Applications + announcement message (recruitment_applications, recruitment_panels)
│       ├── announcement_translations.py # Stored announcement translations
│       ├── announcement_verifications.py # Authenticated announcements + their relayed copies
│       ├── app_guilds.py      #   Which app (Moddy / mini-bot) is in which guild + module ownership CAS
│       ├── actions.py         #   action_runs: every action run, refusals included — bot.db.actions
│       ├── privacy.py         #   Everything about one user: export + erasure by category — bot.db.privacy
│       ├── message_vault.py   #   Message vault keys (wrapped), blocks, storage channels, erasure audit — bot.db.vault
│       ├── stats.py           #   Statistics: counters, snapshots, guild lifecycle,
│       │                      #   acquisition (guild_installs), partitions
│       └── _utils.py
│
├── utils/                     # Utility modules
│   ├── bot_permissions.py     #   Bot permission checks: guild vs channel scope (where Discord checks), obfuscated channels, role hierarchy, all gaps at once
│   ├── prefix.py              #   How a server calls Moddy in text: mention (default), own prefix, disabled
│   ├── help_views.py          #   /help cards + category menu (persistent)
│   ├── background.py          #   spawn(): fire-and-forget tasks kept referenced + failures logged
│   ├── i18n.py                #   Internationalization system (honours the /preferences language override)
│   ├── loop_monitor.py        #   Event-loop lag monitor + watchdog stack dump + late-interaction logging (10062 diagnosis), notifies stalls > 2.5 s
│   ├── errors.py              #   Expected errors: ModdyError family + build_error_card (one look for every non-bug error)
│   ├── interaction_guard.py   #   Auto-acknowledges interactions unanswered after ~2 s (defer + response shims), see docs/guides/ERROR_HANDLING.md
│   ├── user_preferences.py    #   Per-user prefs cache (icon theme + language), loaded at startup
│   ├── icon_theme.py          #   Light-theme icon swap: rewrites outgoing payloads (white → *_dark twins)
│   ├── guild_language.py      #   Server language (one setting, every module)
│   ├── guild_tags.py          #   Server tags: does a server have one, is a member wearing it
│   ├── command_translator.py  #   Slash command name/description localization (32 locales)
│   ├── emojis.py              #   Emoji constants
│   ├── components_v2.py       #   V2 helper functions (create_error_message, etc.)
│   ├── staff_permissions.py   #   Permission system
│   ├── staff_badges.py        #   Badge of each staff role (app emojis from assets/emojis/staff)
│   ├── subscription.py        #   Subscription helper (is_subscribed, is_guild_premium…)
│   ├── staff_logger.py        #   Staff action logging (also feeds technical webhook logs)
│   ├── tech_logger.py         #   Technical staff logs via webhooks (Components V2, per-event channels)
│   ├── staff_role_permissions.py
│   ├── case_management_views.py #  Cases Views/Modals (create, sanction, comment…) — staff
│   ├── case_appeals.py        #   Appeals of a case (server + automod) on every case screen: section, list tag, timeline
│   ├── cases_views.py         #   /cases & /mycases browser (CasesBrowserView, persistent)
│   ├── altguard_views.py      #   AltGuard panel (persistent), consent Modal V2, link + log cards
│   ├── moddy_team_role.py     #   The two Moddy Team roles: kinds, find/create/remember, linked state
│   ├── team_access_views.py   #   t.access: permission picker + admin request card (persistent)
│   ├── staff_config_views.py  #   t.config: launcher card + staff key into /config (private panels only)
│   ├── staff_flex.py          #   Staff flex card (t.flex) + /user Flex button in DMs (persistent, public answer)
│   ├── automod_shadow_views.py #  Automod shadow-mode (dry_run) SIMULATION card + annotation buttons (persistent)
│   ├── automod_approval_views.py # Automod alert card (applied vs failed actions) + moderator Approve/Reject buttons (persistent)
│   ├── automod_label_views.py #   Automod team labeling card, labels/category/terms (persistent) + Modal V2
│   ├── ocr_views.py           #   /ocr cards (loading, result, error)
│   ├── ai_detector_views.py   #   AI detector verdict card, details panel, persistent button
│   ├── custom_message_views.py #  Custom message rendering, buttons that answer or act (persistent), /message card
│   ├── sanction_reversal.py   #   Undo the Discord side of a sanction (appeals + labeling queue)
│   ├── automod_render.py      #   Shared automod card helpers (barème breakdown, sanction name/accent)
│   ├── notification_views.py  #   Notification abuse-report review panels (staff side)
│   ├── support_request_views.py # Support requests: staff card, reply DM, modals, buttons
│   ├── install_welcome.py     #   DM sent to whoever adds Moddy to a server
│   ├── minibot_transfer.py    #   "Transfer to Moddy": DM offer on join, /config banner + screen, persistent button
│   ├── privacy_staff_views.py #   m.privacy: the same screens for someone who asked the team (persistent)
│   ├── privacy_views.py       #   /privacy screens (persistent): download, what to delete, confirmation, receipt DM
│   ├── levels_views.py        #   Level card message + what every member card needs
│   ├── economy_views.py       #   Balance card, shop, purchases, order cards (persistent)
│   ├── leaderboard_views.py   #   /leaderboard pages, levels or money (persistent)
│   ├── app_emojis.py          #   Emojis Moddy uploads to its own app from assets/emojis
│   ├── ticket_views.py        #   Ticket panel, ticket message, cards, claim, participants modal
│   ├── temp_voice_views.py    #   Temp voice panel, pickers, access list, delete confirm, waiting-room request card (persistent), log card
│   ├── modmail_views.py       #   Modmail: DM pickers and cards, contact message (persistent)
│   ├── ticket_rating_views.py #   Ticket rating Modal V2 + persistent DM "leave a review" button
│   ├── ticket_stats_views.py  #   /ticket stats cards (team leaderboard, one staffer)
│   ├── text_moderation_views.py # Cards of the moderation commands typed only: confirmations, refusals
│   ├── surveillance_views.py  #   Surveillance: setup card (persistent), post cards, list
│   ├── mass_action_views.py   #   Mass actions: preview, live checklist, result, list form (persistent)
│   ├── button_color_icons.py  #   Dots of the button colour choices, uploaded from assets/emojis/buttons
│   ├── staff_icons.py         #   Icons of Team and Recruitment (coloured statuses, question types), from assets/emojis/team
│   ├── step_icons.py          #   Checklist icons of a long task (docs/guides/STEP_CHECKLIST.md)
│   ├── clean_views.py         #   /clear answer card (deleted count, old messages, pins, refusals)
│   ├── lock_views.py          #   /lock + /unlock cards: in-channel notices (server language) and moderator answers
│   ├── backup_views.py        #   /backup screens: home, one backup, what applying it changes, checklist, discord.new link (persistent dynamic items)
│   ├── slowmode_views.py      #   /slowmode answer card (value, previous, adaptive paused / resumed)
│   ├── compression.py         #   zstd (fallback zlib) for stored blobs — one codec decision
│   ├── transcription_views.py #   Voice transcription cards + persistent Transcribe button
│   ├── bump_views.py          #   Bump thank-you + reminder cards, opt-in button
│   ├── bump_prospect_views.py #   Bump prospect team card (Invite/Claim/Close, persistent) + scan summary
│   ├── member_application_views.py # Application review card, Approve/Reject (persistent), reject Modal V2
│   ├── sanction_appeal_views.py # Sanction appeals: forum post, decision buttons, DMs with the appeal link (persistent)
│   ├── recruitment_views.py   #   Recruitment announcement, application post, decision DMs (persistent)
│   ├── appeal_views.py        #   Automod appeal UI (DM buttons + reviewer panels, persistent)
│   ├── expiration_views.py    #   Sanction-expiration DM (unban/unmute/unwarn + invite)
│   ├── invites.py             #   Shared guild invite creation (appeals, expirations)
│   ├── members.py             #   Member lookup without the startup chunk
│   │                          #   (get_or_fetch_member / fetch_all_members)
│   ├── connection_icons.py    #   Signal bars of /ping (good, fair, poor), uploaded from assets/emojis/connection
│   ├── sanction_edit_views.py #   "Edit case" button under a sanction typed without a reason (persistent)
│   ├── sanction_icons.py      #   The one icon of each sanction + the status icons (case, sanction), uploaded from assets/emojis/sanctions
│   ├── moderation_cases.py    #   Cases domain model + enums + reference gen
│   ├── global_sanctions.py    #   Global (Moddy-team) sanction levels: warn/limited/suspended
│   ├── global_sanction_views.py #  Global sanction UI (notice DMs, staff panels, Modals V2)
│   ├── console_logging.py     #   Console output of both services: JSON lines on Railway, text elsewhere
│   ├── announcement_setup.py
│   ├── task_signature.py      #   moddy:tasks HMAC verification (signature, freshness, anti-replay)
│   ├── brocoli_signature.py   #   HMAC identity assertions sent to the backend's /ai surface
│   ├── brocoli_views.py       #   Brocoli cards + persistent confirmation buttons
│   ├── brocoli_dm_views.py    #   Brocoli in DMs: opening card, Talk to the team / End (persistent)
│   ├── incognito.py
│   ├── tool_card.py           #   Shared tool card (ToolCard, source_line, loading/error/expired, save_state)
│   ├── tool_views_registry.py #   Feeds every tools_*_views PERSISTENT_VIEWS / DYNAMIC_ITEM_CASES
│   ├── tools_{text,security,web,lookup,media,inspect}_views.py # Tool cards + persistent items
│   ├── welcome_dm_views.py    #   Moddy HQ welcome DM extras: Translate (persistent) + Website / Docs links
│   └── music_links_views.py, translate_button_views.py         # Module replies + persistent items
│
├── gateway/                   # Centralized API gateway (ALL external API calls go here)
│   ├── __init__.py            #   Gateway class (bot.gateway) — public surface
│   ├── config.py              #   GatewayConfig (from env vars)
│   ├── errors.py              #   Typed error hierarchy
│   ├── spec.py                #   CallSpec, QuotaTarget, QuotaScope
│   ├── quota.py               #   QuotaManager (Redis daily counters + PG limits)
│   ├── ratelimit.py           #   RateLimiter (provider-account windows: rpm, audio sec/h…)
│   ├── budget.py              #   Hard monthly cap in dollars (Bedrock), reserved in PostgreSQL before each call
│   ├── resilience.py          #   CircuitBreaker + retry/backoff
│   ├── logger.py              #   Buffered PG logging + staff webhook per call
│   ├── executor.py            #   GatewayExecutor (single execution path)
│   ├── adapters/              #   Provider adapters
│   │   ├── openai.py          #     embed + chat + vision + content_provenance (C2PA/SynthID)
│   │   ├── bedrock.py         #     Claude models on Amazon Bedrock (Converse API): chat
│   │   ├── deepl.py           #     translate
│   │   ├── groq.py            #     transcribe (whisper-large-v3-turbo)
│   │   ├── google_vision.py   #     SafeSearch + document OCR (monthly free tier)
│   │   ├── saucenao.py, tracemoe.py #   /sauce
│   │   ├── virustotal.py, urlscan.py #  /link-check
│   │   └── cloudconvert.py    #     /convert (office documents, ebooks)
│   └── clients/               #   High-level clients
│       ├── ai.py              #     bot.gateway.ai
│       ├── translation.py     #     bot.gateway.translation
│       ├── transcription.py   #     bot.gateway.transcription
│       ├── vision.py          #     bot.gateway.vision
│       ├── image_search.py    #     bot.gateway.saucenao / tracemoe
│       ├── web_security.py    #     bot.gateway.virustotal / urlscan
│       ├── conversion.py      #     bot.gateway.cloudconvert
│       └── provenance.py      #     bot.gateway.provenance (OpenAI C2PA + SynthID check)
│
├── services/                  # External service clients
│   ├── moderation_actions.py  #   Actions moderation.ban/kick/timeout/warn, lifts, case comment + proofs
│   ├── channel_actions.py     #   Actions moderation.clean/lock/unlock/slowmode
│   ├── sanction_service.py    #   One way to apply a sanction (case, audit reason, Discord, DM): slash modal + "!"
│   ├── surveillance_service.py #  bot.surveillance: lifecycle, forum posts, delivery, purge (+ surveillance_actions.py)
│   ├── reminder_actions.py    #   Actions reminders.create/list/delete (/reminder-add, /reminders)
│   ├── custom_message_service.py # bot.custom_messages: post / edit a custom message, webhook for another name, allowed mentions, log
│   ├── custom_message_actions.py # Actions custom_messages.send / edit (dashboard) / press (a click)
│   ├── custom_message_effects.py # What a click does: roles, a message in a channel, a ticket + safety checks
│   ├── transcription_actions.py # Action transcription.transcribe (Transcribe menu, module button)
│   ├── translate_actions.py   #   Actions translate.text/message (/translate, Translate menu)
│   ├── privacy_actions.py     #   Actions privacy.export / erase (/privacy): every service, receipt DM, retries
│   ├── backend_privacy_client.py # Personal data held by the backend: export / erase (signed HTTP)
│   ├── altguard_reset.py      #   Back behind every AltGuard gate after an erasure (Moddy + mini-bot)
│   ├── economy_service.py     #   Delivering purchases, orders, refunds, temporary roles
│   ├── economy_actions.py     #   Actions economy.show/leaderboard/shop/buy/daily/purchases/handle_order/edit_balance
│   ├── levels_actions.py      #   Actions levels.show/leaderboard/edit_xp
│   ├── mass_action_service.py #   Mass actions (bot.mass_actions): plan (reads only), runner (pace, retries, stop, resume, one log)
│   ├── mass_actions.py        #   Actions mass.preview / add_role / remove_role / unban_all / ban / kick / stop
│   ├── ticket_actions.py      #   Actions tickets.open/close/add_participant/claim (panel, /ticket)
│   ├── sanction_appeal_actions.py # Actions sanction_appeals.submit/decide
│   ├── recruitment_service.py # Recruitment: announcement, application post, decision, website tasks, purge
│   ├── recruitment_actions.py # Actions recruitment.apply/decide
│   ├── module_config_actions.py # <module>.get_config/configure/set_state for the modules with a
│   │                          #   CONFIG_SCHEMA (CONFIGURABLE list, snapshot) + module_config.restore (undo)
│   ├── altguard_client.py     #   AltGuard service client (HTTP + altguard:* Pub/Sub)
│   ├── altguard_invites.py    #   Invite-use tracker → inviter_id sent with the AltGuard token call
│   ├── brocoli_client.py      #   Brocoli HTTP + SSE client (backend /ai surface)
│   ├── brocoli_turn.py        #   One Brocoli turn shown in Discord (channel + DM)
│   ├── brocoli_dm_service.py  #   bot.brocoli_dm: "Configure it for me" → Brocoli in the DM, before the modmail
│   ├── brocoli_threads.py     #   The team's side of those DMs: a thread relayed like a modmail, take over / hand back
│   ├── staff_events.py        #   Staff rank changes -> backend (moddy:staff, linked roles)
│   ├── backend_client.py      #   Backend HTTP client
│   ├── feeds_client.py        #   moddy-feeds Redis client (social notifications)
│   ├── case_service.py        #   Scalable sanction→case entry point (source registry)
│   ├── expiration_notifier.py #   Expired sanctions: lift the ban + DM the subject (invite); same DM for /untempban
│   ├── subscription_notifier.py # Subscription lifecycle DMs (started, renewed, payment issue…)
│   ├── invoice_notifier.py    #   Stripe invoices (notify_invoice): one DM per invoice, trials incl.
│   ├── global_sanction_service.py # Global sanctions: grouped cases, notice DM, 48h countdown, Redis
│   ├── appeal_service.py      #   Automod sanction appeals (server / Moddy team, binding)
│   ├── precedent_service.py   #   Automod server precedents (record + serve, RAG)
│   ├── automod_image_service.py # Automod images: downloads, hash index, caches, OCR/SafeSearch
│   ├── automod_profile_service.py # Automod member profiles: avatar/banner/name verdict caches, profile SafeSearch budget
│   ├── automod_label_service.py # Moddy team labeling queue (learn + revoke bot sanctions)
│   ├── ocr_service.py         #   Image → text for /ocr and the Transcribe menu
│   ├── ai_detector_service.py #   AI detector: C2PA trust list (Redis 24 h), downloads, to_thread
│   ├── modmail_service.py     #   Modmail relay DM ↔ ticket channel (bot.modmail)
│   ├── ticket_service.py      #   Ticket lifecycle (open/close/escalate/move/participants)
│   ├── temp_voice_service.py  #   Temporary voice: create/delete/recover, owner actions, waiting room, logs — bot.temp_voice
│   ├── member_application_service.py # Join request API calls + review card lifecycle
│   ├── sanction_appeal_service.py # Sanction appeals: the web page's requests, forum post, lift + revoke, reminders
│   ├── ticket_follow_up.py    #   Automatic follow-up (bot.ticket_follow_up): nudges, closure, staff ping on a real answer
│   ├── ticket_transcript_service.py # Archives a closing ticket's conversation (compressed JSON)
│   ├── ticket_closure_detector.py   # Spots a finished conversation, offers the closure (embeddings)
│   ├── support_request_service.py # Bug reports + config-help requests (team side)
│   ├── bump_prospect_service.py # Bump prospects: scan queue, one team card per server, follow-up
│   ├── message_vault_service.py # Message vault (bot.message_vault): buffer → encrypted packets via webhook in a
│   │                          #   private server, lookup by message id, crypto-shredding erasure, retention
│   ├── module_transfer.py     #   Mini-bot → Moddy handoff (lock, release, ownership CAS, adopt, logs)
│   ├── bump_suggestion_service.py # DMs a one-pick Bump Reminder activation when a directory joins
│   ├── channel_clean_service.py # /clear: history walk (newest first, stops at 14 days), 100-message bulk chunks, one run per channel
│   ├── server_backup_service.py # bot.backups: capture, plan, restoration (Restorer), Discord template (discord.new)
│   ├── backup_actions.py      #   Actions backups.create/show/list/delete/preview/restore/template*
│   ├── channel_slowmode_service.py # /slowmode: set the delay, pause / resume Adaptive Slowmode (hold before the edit, rollback)
│   ├── channel_lock_service.py # /lock + /unlock: snapshot → row → staff/Moddy allow → @everyone deny, exact restore, rollback, auto-unlock
│   ├── transcription_service.py #  Voice/audio speech-to-text (shared by cog + module)
│   ├── team_link_session.py   #   t.role: the window in which a staffer links the roles
│   ├── heartbeat.py           #   Moddy Health Monitor heartbeat (dead man's switch)
│   ├── betterstack_heartbeat.py #  Better Stack cron/heartbeat monitor ping (3 min)
│   ├── railway_diagnostic.py  #   Railway diagnostics
│   ├── public_api.py          #   bot.public_api: keyless public APIs (shared session, cache, public-only resolver)
│   ├── web_tools_service.py   #   /whois /dns /ssl /subdomains /link-check orchestration
│   ├── media_tools_service.py #   /image + /convert engines (local + CloudConvert)
│   ├── sauce_service.py       #   /sauce (SauceNAO + trace.moe)
│   ├── music_links_service.py #   Spotify page → Deezer / iTunes matching + cache
│   └── translate_button_service.py # Language gating, learned languages, DeepL click flow
│
├── internal_api/              # FastAPI internal API
│   ├── server.py              #   FastAPI app + /health, /ping, /status + router wiring
│   ├── listen.py              #   Listening sockets: PORT + the backend's 3000, IPv4 + IPv6
│   ├── routes/                #   API route handlers
│   │   ├── automod.py         #     POST /automod/rules_check (custom-infraction safety check)
│   │   ├── hotpatch.py        #     POST /hotpatch (signed code run in the live bot, docs/infra/HOTPATCH.md)
│   │   └── welcome.py         #     PUT/GET/DELETE /welcome/{guild}/{entry}/background (welcome image upload)
│   └── middleware/             #   Auth middleware
│
├── locales/                   # i18n translation files
│   ├── fr.json                #   French (primary)
│   ├── en-US.json             #   English
│   └── commands/              #   Slash command names + descriptions, one file per
│                              #   Discord locale (fr.json, de.json, ja.json… 32 total)
│
├── docs/                      # Documentation: guides/ features/ integration/ infra/ archive/ sessions/ public/ (see docs/README.md)
└── tests/                     # Test files
    ├── automod/               #   pytest suite for the pure-Python detection core
    │                          #   (`pip install -r requirements-dev.txt && pytest`)
    ├── actions/               #   Actions: registry, Guard matrix, runner, module actions (slash = same
    │                          #   result, migration check), module config actions (real ModuleManager +
    │                          #   module classes in config_fakes.py: schema round trip, patch, perms,
    │                          #   snapshot, undo), shade surface refused without judge / moderation
    ├── internal_api/          #   pytest suite for the internal API routes (rules_check, welcome upload)
    │                          #   and its listening sockets (two ports, IPv4 + IPv6)
    │                          #   (FastAPI TestClient, bot + gateway stubbed)
    ├── gateway/               #   Provider rate limits + executor reservation lifecycle
    ├── test_config_groups.py  #   /config groups (Utilities): menu, group screen, Back, breadcrumb, i18n
    ├── test_python_version.py #   No f-string that only Python 3.12+ can read (production runs 3.11: run the tests on 3.11)
    ├── test_guild_language.py #   Server language: auto rule, cache, invalidation
    ├── test_altguard.py       #   AltGuard verdicts, gate roles, auto_role hold-back, consent notice, reason labels
    ├── test_altguard_invites.py # AltGuard inviter attribution + token payload (inviter_id, consent version)
    ├── test_auto_role_tags.py #   Auto Role server tag roles: detection, sync, panel, gateway hook
    ├── test_global_sanctions.py   # Global sanction levels, cache TTL, user/guild context
    ├── test_global_sanction_flow.py # Groups, notices, countdown, Redis events, allowlists
    ├── test_bot_customization.py  # Bot customization validation (bio budget, styles)
    ├── test_expiration_notifications.py # Expired sanctions: unban, invite, DM card
    ├── test_console_logging.py #  Railway JSON lines, text format, uvicorn, Discord copy
    ├── test_subscription_notifications.py # Subscription DMs + join refusal through notifications
    ├── test_invoice_notifications.py # Stripe invoices: variant wording, amounts, dedup
    ├── test_task_signature.py #   moddy:tasks HMAC contract (canonicalization, replay, dedup)
    ├── test_brocoli.py        #   Brocoli: assertion signing vs backend algorithm, SSE parsing
    ├── test_brocoli_dm.py     #   Brocoli in DMs: opening, routing with the modmail, confirmations, buttons
    ├── test_brocoli_threads.py #  Brocoli threads: copy, relay, take over / hand back, modmail open, erasure
    ├── test_tickets.py        #   Tickets: schema, permissions, claim, overwrites, screens, i18n
    ├── test_temp_voice.py     #   Temporary voice: rules, config, service lifecycle with fakes (creation, sweep, recovery, waiting room), panel auth, views, i18n
    ├── test_modmail_staff_server.py # Modmail answered from another server: rights, routing, selectors, people
    ├── test_modmail.py        #   Modmail: relay, replies, edits, deletions, routing, transcript, opening
    ├── test_ticket_transcripts.py # Tickets: compression, export, closure detection,
    │                          #   settings, membership changes
    ├── test_ticket_follow_up.py # Tickets: automatic follow-up (rules, silence, greetings, answer, AI down, restart)
    ├── test_ticket_ratings.py #   Tickets: rating modal, DM button, stats cards
    ├── test_linked_roles.py   #   moddy:staff publication, t.access catalogue, staff tickets
    ├── test_staff_config.py   #   t.config: staff key into /config only on private panels, launcher card
    ├── test_staff_jsk.py      #   d.jsk: every way of pasting code in a message, attached file, failure log, modal
    ├── test_staff_flex.py     #   Flex card, /user Flex button (owner-only, public, DM-only)
    ├── test_user_card.py      #   /user: staff badges, team page button, flags, translated bot panel
    ├── test_transcription.py  #   Voice transcription helpers, guard rails, cards
    ├── test_notifications.py  #   Notifications: hashing, attribution, report rules, i18n
    ├── test_support_requests.py #  Support requests: cards, buttons, welcome DM
    ├── test_privacy.py        #   /privacy: every table classified, export, erasure, receipt, retries, AltGuard gates, screens, i18n
    ├── test_bump_reminder.py  #   Bump detection (real payloads + refusals), config, cards, i18n
    ├── test_text_moderation.py #  Text-only moderation commands and moderation.* actions: permission matrix, Forbidden, cases, i18n
    ├── test_mass_actions.py   #   Mass actions: lists, plans, rights, retries, stop, restart, lease, logs, messages, i18n
    ├── test_surveillance.py   #   Surveillance: rights, lifecycle, delivery, ping, purge, config
    ├── test_channel_clean.py  #   /clear: rules, history walk + chunked deletion with fakes, card, permission gates, i18n (5 locales + 32 command locales)
    ├── test_custom_messages.py # Custom messages: format, rendering, send/edit permissions, dashboard tasks, texts
    ├── test_server_backups.py #   /backup: codes, plan, restoration on a fake Discord, gates, template, dashboard, cards, i18n
    ├── test_channel_slowmode.py # /slowmode: duration + 6 h limit, adaptive hand-over (pause, resume, stale hold, restart), card, gates, i18n
    ├── test_channel_lock.py   #   /lock + /unlock: duration, staff roles, snapshot/restore, rollback, auto-unlock + restart, sweeper, cards, i18n
    ├── test_bump_prospects.py #   Bump prospects: detection, one card per server, follow-up, card, i18n
    ├── test_member_applications.py # Member applications: card, dedupe, decisions, poll, gateway, i18n
    ├── test_cases_browser.py  #   /cases, /mycases, staff case panels: list, Open buttons, limits, sanction + status icons
    ├── test_ping.py           #   /ping: level, unknown latency, timing, i18n
    ├── test_saved_messages.py #   /library: search, private answers, confirmed deletion, i18n
    ├── test_case_appeals.py   #   Appeals on the case screens: /cases, /mycases, staff view, filter, i18n
    ├── test_sanction_appeals.py # Sanction appeals: eligibility, form, decision, DM order, cards, i18n
    ├── test_recruitment.py    #   Recruitment: rules, config, announcement, submission, decision, permissions, screens, i18n
    ├── test_logs.py           #   Server logs: registry, routing, rendering, delivery
    ├── test_logs_forum.py     #   Server logs in a forum: posts lifecycle, routing, permissions, panel
    ├── test_logs_i18n.py      #   Server logs: i18n completeness on the 5 locales
    ├── test_message_vault.py  #   Message vault: crypto, packets, capture/flush/recover, erasures, blocks, retention
    ├── test_automod_ai_panel.py #  Automod /config panel: presets, state migration, drafts + Save, screens, persistence, i18n
    ├── test_stats.py          #   Statistics: registry guards, aggregation, flush, rollup
    ├── test_heartbeat.py      #   Health Monitor heartbeat: payload, lifecycle, status decisions
    ├── test_automod_images.py #   Automod image features, image service, labeling queue + card
    ├── test_automod_profiles.py # Automod member profiles: holds, rename+warn, caches, budget, events, i18n
    ├── test_ocr.py            #   /ocr service: errors, re-encoding, card
    ├── test_ai_detector.py    #   AI detector: signed C2PA fixtures, classification, cards,
    │                          #   privacy, module, default-enabled manager, service
    ├── test_ai_detector_openai.py # AI detector × OpenAI provenance check (SynthID): parser,
    │                          #   adapter, service, opt-in, cards, i18n
    ├── test_icon_theme.py     #   Icon theme: light→dark mapping, payload swap, discord.py patch guard
    ├── test_user_preferences.py # Preferences cache, language override, /preferences selects
    ├── test_staff_hub.py      #   Staff: roles matrix, /team cards layout + clicks, messages, member panel, find
    ├── test_staff_user_command.py # /team user: sections, personal-data gate, i18n (5 locales)
    ├── test_tools_{text,security,web,lookup,media,inspect}.py # Utility tools per theme
    ├── test_announcement_verification.py # Relay detection, Manager/Dev gate, copies answered once, edits
    ├── test_welcome_image.py  #   Welcome: image styles, background upload/storage, config, best-effort send, the merged /config screen, i18n
    ├── test_economy.py        #   Economy: money rules, validation, earnings, deliveries, screens, i18n
    ├── test_levels.py         #   Levels + activity events: curve, guards, roles, announcements, card, panel, i18n
    ├── test_social_notifications.py # Social notifications: variables, content types, parallel delivery, panels, i18n
    ├── test_someone.py        #   /someone: who can be picked, fallbacks, answer
    ├── test_music_links.py, test_translate_button.py          # Music links (default-enabled) + translate button (opt-in)
    ├── test_staff_badge_command.py # m.badge: selection = what the user has, /user shows each one
    ├── test_fake_discord.py   #   Fake Discord rules, washing machine counter-check, tickets board (needs PostgreSQL)
    ├── test_washing_machine_finds.py # Bugs found by the washing machine, kept fixed
    ├── test_message_preview.py # devtools/preview: markdown, every component, modals, embeds, themes, CLI
    ├── test_text_commands.py  #   Text commands (fakes in text_fakes.py): surfaces, parsing, permissions, Open button, !ban = /ban, /help, prefix
    ├── test_minibots.py       #   Mini-bots: ownership, manager, transfer, runtime, Redis contract, light imports
    ├── test_altguard_minibot.py # AltGuard mini-bot: spec/intents, departures, verdicts, standalone /config, Auto Role hand-off
    └── test_hardening_*.py    #   Chaos resilience + hostile permissions (Top.gg review setups):
                               #   core, config, modules1, modules2, commands
```

---

## Startup Flow

1. `main.py` → `asyncio.run(main())`
2. Sets up logging, starts `ServiceManager`
3. Creates `ModdyBot()` instance
4. Launches **FastAPI server** and **Discord bot** concurrently via `asyncio.gather()`
5. `bot.setup_hook()` → connects DB, loads cogs, syncs global commands, loads modules
6. `bot.on_ready()` → syncs guild-only commands per server, starts scheduled tasks

---

## Mandatory Rules for Writing Code

### 1. Components V2 Only
- **ALWAYS** use `ui.Container()` + `ui.TextDisplay()` — **NEVER** use `discord.Embed()`
  (exceptions: the server log messages, and the `/lock` / `/unlock` cards, asked by the owner)
- Use `ui.LayoutView` or `BaseView` (which extends it)
- See → [docs/guides/COMPONENTS_V2.md](docs/guides/COMPONENTS_V2.md)
- **New components** come from `moddy.ui` (`Collapsible`, `OverflowMenu`, `ColorPicker`):
  a colour asked in a modal is a `ColorPicker`, never a hex `TextInput`; secondary
  actions go in a "…" menu (each action persistent, like a button); long read-only
  summaries fold in a `Collapsible`. **Never put a `ui.Separator` right above or
  below a `Collapsible`**: Discord draws its own line there, ours doubles it. See → [docs/guides/NEXT_COMPONENTS.md](docs/guides/NEXT_COMPONENTS.md)

### 2. BaseView / BaseModal Required, Error Handling
- **ALL** Views must inherit from `BaseView`
- **ALL** Modals must inherit from `BaseModal`
- These ensure errors are caught and routed to the centralized error handler
- See → [docs/guides/ERROR_HANDLING.md](docs/guides/ERROR_HANDLING.md)
- For "unexpected" errors in cogs/modules: let the global error handler manage them
- For expected errors: `raise` a `utils.errors.ModdyError` subclass (`NotFound`, `InvalidInput`, `MissingPermissions`, `Cooldown`...) and let it propagate, or build the card with `build_error_card()` / `create_error_message()`. See docs/guides/ERROR_HANDLING.md → Expected errors
- Logs: `logger` with `exc_info=True` and searchable `extra={...}`, never `print()` ([docs/infra/RAILWAY.md](docs/infra/RAILWAY.md), Journalisation)

### 3. Custom Emojis Only
- **NEVER** use default Unicode emojis (except country flags)
- Use custom emojis from `/utils/emojis.py`
- Full list → [docs/guides/EMOJIS.md](docs/guides/EMOJIS.md)
- **Never use the server-log icons (`LOG_EMOJIS` / `log_emoji()`) outside the log
  messages and the logs `/config` panel**: they are grey and smaller, and clash
  with the white set (module icon, panel, menu, button, title…). Copying the id
  of one into a constant is the same mistake. Do not ask for one of them
  redrawn in white either: take the **Material Symbols** icon (*Outlined*, filled,
  weight 400) that means the same thing, ask for its upload in **white**
  (`#FFFFFF`, 128 × 128 px, glyph 98–112 px on its longest side, centred) plus
  its `_dark` twin (`#28282D`, not pure black), and leave the icon empty until
  then. A glyph that fills the frame, or a bolder weight, looks oversized next
  to the others. A
  recoloured log icon is the last resort, when Material has nothing that fits.
  The actions of the `/surveillance` setup card show the log icons, asked by the
  owner (`core/surveillance/events.py::ACTION_ICONS`).
  Other existing exception: the sanctions, redrawn in white from that set at the
  owner's request. **Any message that shows a ban, a kick, a timeout, a warning or
  the status of a case takes its icon from `utils/sanction_icons.py`**, nowhere else.
- **No "close enough" icons — MANDATORY.** Before using an icon, ask: *seen alone,
  does it mean exactly this?* If not, or if it already means something else in
  Moddy, you **MUST**:
  1. **not use it** — no vaguely related icon "for now", not even in a title;
     carry on with the task and leave that place without an icon;
  2. **propose a better one to the user, by name**: one recommended Material
     Symbols icon (*Rounded*, filled) with its link
     (`https://fonts.google.com/icons?icon.query=<name>`) and why it fits, plus
     one or two alternatives. Describing the need without naming an icon is not
     enough. Check that the name exists;
  3. **ask for both uploads**: `<name>` in white and `<name>_dark` in black, and
     their IDs. Then add them to `utils/emojis.py` (constant, `EMOJIS`,
     `DARK_VARIANTS`) and `docs/guides/EMOJIS.md`, wire them in, draw again.

  This also applies to an icon that is **already there** and does not fit, when
  you touch that message. **Your final answer must contain the proposal**; never
  wait for the user to notice. The preview tool lists the icons of what it
  draws: go through that list every time (rule 15).
- **Light-theme twins**: most icons are white, invisible on Discord's light theme.
  A user who picks *Light* in `/preferences` gets every icon that has a
  `<name>_dark` twin swapped automatically at send time (`utils/icon_theme.py`
  patches discord.py's payload builders). **Never** pick the `_dark` variant by
  hand in code. A new white icon needs its `<name>_dark` uploaded and added to
  `DARK_VARIANTS` in `utils/emojis.py`. Public messages the bot sends on its
  own (logs, welcome, panels) stay white. See → [docs/guides/ICON_THEME.md](docs/guides/ICON_THEME.md)

### 4. Internationalization (i18n)
- **ALL** user-facing text must use the i18n system
- `from utils.i18n import t` → `t('key.path', locale=locale)`
- Translation files: `/locales/fr.json`, `/locales/en-US.json`, `/locales/es-ES.json`,
  `/locales/pt-BR.json`, `/locales/de.json`
- **Command names and descriptions** are localized separately (Discord shows them
  in the user's own language): declare the command in English in the cog, then add
  its key to every `/locales/commands/<locale>.json`
- **Server-facing text uses the SERVER language, never `guild.preferred_locale`
  and never a per-module language setting.** Anything a whole server reads
  (welcome message, panel, log, sanction DM) takes its locale from
  `await guild_locale(bot, guild)` (`utils/guild_language.py`), which resolves
  the single setting stored in `guilds.data.settings.language` (`/config` →
  *Server settings*). Anything one person reads privately (ephemeral reply,
  `/config` screen, error) keeps `i18n.get_user_locale(interaction)`.
  That call also honours the language a user forced in `/preferences`
  (`utils/user_preferences.py`) — always go through it, never read
  `interaction.locale` directly.
  **Adding a language dropdown to a module's config is a bug.**
- See → [docs/guides/COMMAND_LOCALIZATION.md](docs/guides/COMMAND_LOCALIZATION.md),
  [docs/guides/SERVER_LANGUAGE.md](docs/guides/SERVER_LANGUAGE.md)

### 5. Title Format
- Titles in Components V2 must use: `### <:emoji:id> Title Text`
- No icon clearly fits: `### Title Text`, and propose one (rule 3). A title without an
  icon is correct; a title with the wrong icon is not.
- Example: `### <:settings:1519800032499339354> Configuration`

### 6. Dynamic Values in Backticks
- Wrap all dynamic/user-specific data in backticks: `` f"**User:** `{user.id}`" ``
- **Except numbers in the Levels and Economy modules** (XP, levels, amounts, ranks, days,
  limits): plain text there, asked by the owner. Backticks stay for what is typed (`{user}`, `/config`)

### 7. Verification Badge on Usernames
- **Whenever a command displays a username or display name (outside of mentions), it must show the verification badge** using `get_user_verification_badge()` from `utils/emojis.py`.
- Three tiers (priority order):
  1. `VERIFIED_ORG` attribute → `<:verified_org:...>` badge
  2. Discord staff flag / `TEAM` attribute / `VERIFIED_ORG_MEMBER` attribute → `<:verified:...>` badge + `-# affiliation notice`
  3. `VERIFIED` attribute → `<:verified:...>` badge
- Always pass the badge through `format_verification_badge(badge)` from `utils/emojis.py`. It normally links the badge to `https://docs.moddy.app/articles/verified-badges`; the link is **temporarily off** (`LINK_VERIFICATION_BADGES = False`) because Discord shows an emoji inside a masked link as raw text.
- The formatted badge is appended **after the bold name** — no space between name and badge: `**{name}**{badge}`.
- Pass `name=` and `badge=` as **separate** i18n parameters (not combined into one).
- Use `global_name` (display name) instead of `username` wherever possible.
- Fetch `moddy_attributes` from `bot.db.get_user()` before building the view.
- Do **not** show any badge if the user has none — empty string.
- `get_user_verification_badge()` now returns a 3-tuple `(badge_emoji, org_names, tier)`. Unpack all three.
- See `utils/emojis.py::get_user_verification_badge()` and `format_verification_badge()` for the implementation.

### 8. Persistent Views — **MANDATORY, NO EXCEPTIONS**
- **You MUST use persistent views for EVERY interactive Discord component,
  in every cog, module, and staff command — always, without exception.**
  Every button, select, and `DynamicItem` MUST have a stable, namespaced
  `custom_id` and live on a `timeout=None` view so it never dies — neither
  after a timeout nor after a bot restart. This is not a per-feature
  judgment call: **writing a new interactive view that is not persistent is
  a bug**, exactly like using `discord.Embed()` instead of Components V2 or
  hardcoding a user-facing string instead of using i18n. Shipping a view
  whose buttons stop working after a restart (or after a few minutes of
  inactivity) is **not acceptable** and will be rejected in review.
- The **only** acceptable exceptions are the ones explicitly listed and
  justified in [docs/guides/PERSISTENT_VIEWS.md → "Deliberate exclusions"](docs/guides/PERSISTENT_VIEWS.md)
  (modals, error-recovery views, secret-displaying views, in-memory-callback
  confirm dialogs, and similar). If you believe a new view needs to be
  excluded, add it to that section with the same level of concrete
  justification as the existing entries — do not silently skip persistence.
- `BaseView` defaults to `timeout=None` — views never expire in memory.
- To make a view survive a **bot restart**:
  1. Set `__persistent__ = True` on the class
  2. Give every interactive child a stable, namespaced `custom_id` (`moddy:<cog>:<view>:<action>`)
  3. Make `__init__` safely accept `bot=None` / default args so a "shell" can be instantiated
  4. For owner-scoped, guild-mismatched, or entity-scoped state (a `user_id`,
     a `case_id`, a page number, …), use a `DynamicItem` subclass with a
     `template=` regex — a static custom_id alone is only enough when
     `interaction.guild_id`/`interaction.user.id` already provide the auth
     context (typical guild config panels)
  5. Implement `register_persistent(cls, bot)` (`bot.add_view(cls())` for a
     regular view, `bot.add_dynamic_items(ItemClass)` for a `DynamicItem`)
  6. Add the class to `utils/persistent_views.py::_collect_persistent_view_classes()`
- Callbacks on persistent views must re-derive state from `interaction` (not
  `self`) — after a restart, `self` is the shell, and a `DynamicItem`
  reconstructs from scratch on **every single click**, not just after a
  restart.
- Before opening a PR that adds or touches a view, run
  `python3 -m pytest tests/test_persistent_views.py -q` — it asserts every
  registered view is actually persistent and that no two views collide on a
  `custom_id`. A view is not done until this suite covers it.
- See → [docs/guides/PERSISTENT_VIEWS.md](docs/guides/PERSISTENT_VIEWS.md) for the full
  contract, the custom_id convention, auth models, and worked examples.

### 9. "Current value" only when nothing else shows it
- Do **not** print a `Valeur actuelle : …` / `Current value: …` line under a
  setting whose control already displays its own state. A `ChannelSelect`,
  `RoleSelect`, `UserSelect`, `MentionableSelect` or a `Select` with
  `default=True` on the chosen option all render the current selection
  themselves — repeating it as text is duplicated, and the two can drift.
- **Do** show the current value when the setting is edited through something
  that displays nothing: a Modal (custom message, colour, thresholds…), a
  toggle button, or a value stored but not represented by any component on
  the panel.
- Rule of thumb: if the user can read the answer off the control, the text
  line is noise; if the control is a button that opens a Modal, the text line
  is the only way to know what is stored.

### 10. Language
- Code comments, commits, PRs: **English only**
- User-facing strings: via i18n (French + English)

### 11. Every message to a human goes through the notification system
- **NEVER call `user.send(...)` / `member.send(...)` directly.** Every DM — and
  every server-wide notice Moddy posts on its own behalf — goes through
  `bot.notifications` so that it is stored, attributable, and reportable when
  someone other than Moddy wrote it.
- Pass a uniform `NotificationContent` **and** a `NotificationSource` that tells
  the truth about who wrote the words. A feature that already has its own card
  passes it as `view=` — the uniform content is still required, because it is
  what the dashboard, the mail pipeline and the staff preview render.
- Keep `{placeholders}` in the content and pass their values as `variables`:
  that is what lets thousands of identical DMs share one stored body while each
  one stays reproducible to the character.
- The only exception is a sender with a genuinely exotic delivery path (the
  token detector opens the DM channel with the user's own token). It still calls
  `record()` and then `mark_delivered()` / `mark_failed()`.
- See → [docs/guides/NOTIFICATIONS.md](docs/guides/NOTIFICATIONS.md)

### 12. Never require Administrator — declare per-module bot permissions instead
- **Moddy must never require the `Administrator` permission**, neither as the
  bot's default invite scope nor as a runtime gate (this matters for listing
  Moddy on bot directories like top.gg, which frown on `Administrator`-only
  bots). The bot only ever needs the specific Discord permissions each
  feature actually uses.
- Every module (`modules/*.py`, `ModuleBase` subclass) **must** declare
  `REQUIRED_BOT_PERMISSIONS: List[str]` — the exact `discord.Permissions`
  flag names (e.g. `manage_roles`, `manage_channels`, `manage_webhooks`,
  `ban_members`, `kick_members`, `moderate_members`, `manage_messages`) the
  bot itself needs to perform that module's Discord-side actions. Leave it
  as `[]` when the module needs nothing beyond the baseline (view/send in
  the channels it already has access to).
- `/config` checks the bot's permissions **per module**, not globally: when
  a server selects a module to configure, the panel checks
  `guild.me.guild_permissions` against that module's
  `REQUIRED_BOT_PERMISSIONS` and shows a "missing permissions" message
  (naming exactly what is missing, with a re-invite link scoped to that
  need) instead of opening the config screen — see
  `modules/configs/_common.py::check_bot_perms` and `cogs/config.py`.
- Adding a new module means auditing every Discord API call it (or the
  service it delegates to) makes and setting `REQUIRED_BOT_PERMISSIONS`
  accordingly — do not guess, and do not default to `administrator` as a
  shortcut.
- `REQUIRED_BOT_PERMISSIONS` lists only the module-specific permissions; the
  baseline (view_channel, send_messages, read_message_history,
  use_external_emojis) is merged by `ModuleBase.required_permissions()` unless
  `SENDS_MESSAGES = False`. Channel-level needs go in
  `channel_requirements(config)`. /config reports ALL gaps in one message
  (`utils/bot_permissions.py`); `validate_config` must use
  `channel_validation_error`, never a first-failure `if not perms.x` chain.
- **Check a permission where Discord checks it**, never stricter: channel-scoped
  permissions (send, webhooks, reactions, threads, pins = `pin_messages`,
  manage messages/channels) go in `channel_requirements`; guild-scoped ones
  (roles, kick, ban, timeout, nicknames, audit log) in
  `REQUIRED_BOT_PERMISSIONS`. Replies need `read_message_history`; threads need
  `send_messages_in_threads`. Use `channel_missing()` / `can_act_in()` from
  `utils/bot_permissions.py`. Never display `channel.name` of a channel Moddy
  cannot see (Discord obfuscates them from 2026-11-16) — use `<#id>`.
  The rules, quoted from Discord's docs → [docs/guides/DISCORD_PERMISSIONS.md](docs/guides/DISCORD_PERMISSIONS.md)

### 13. Contain every failure (chaos resilience)
- A broken piece (Postgres, Redis, backend, an external API, a cog, one guild,
  one channel) costs that piece only. Catch at the right boundary (per
  iteration, per guild, per destination), log with context, keep going.
- Every `@tasks.loop` body guards each iteration (a raised exception stops a
  loop forever). Fire-and-forget coroutines go through `bot.spawn()` or
  `utils.background.spawn()`, never a bare `asyncio.create_task`.
- Automatic features degrade silently when Moddy lacks a permission
  (pre-check + catch `Forbidden`/`NotFound`, log at debug/info); always catch
  `Forbidden` even after a passing pre-check (2FA servers, races).
- Never confirm an action Discord refused.
- See → [docs/guides/COMMANDS.md](docs/guides/COMMANDS.md), [docs/guides/MODULE_SYSTEM.md](docs/guides/MODULE_SYSTEM.md)

### 14. Modules are built on actions and a config schema (module foundation)
Every new module — and every module you substantially touch — follows the
module foundation, so the dashboard, the prefix commands (MDY-190) and Shades
can use it without rewriting it:
- **What a member can do is an action.** Declare it once with `@action` in
  `services/<module>_actions.py` (Pydantic params with `extra="forbid"`, an
  honest `risk`, `member_perms` / `bot_perms` with the right `scope` /
  `channel_param` — rule 12 applies, `targets` for members / roles, `module=`
  when it needs the module active), add the file to
  `actions/registry.py::ACTION_MODULES`, and add
  `actions.<module>.<verb>.description` (English for the model) +
  `.human` in the 5 locales. The slash command / button calls it through
  `actions.adapters.slash.run_interaction` (keeps its own card) or
  `run_from_interaction`, **never the service directly**: one path for
  permissions, hierarchy, module state, simulation and the `action_runs` audit.
  Handlers return `ActionResult`, refuse with `ActionResult.refused("<code>")`
  (a key under `actions.reasons` or the module's own i18n key) and let
  `discord.Forbidden` / `NotFound` / `HTTPException` propagate (the runner
  makes them `failed`, never done). Someone's own words (a text, a reminder) →
  `private_content=True`.
- **The stored config is described by `CONFIG_SCHEMA`** (a Pydantic model of
  the existing JSON, `extra="allow"`, English `description` on every field,
  the module's own limits; `READ_ONLY` / `FREE_TEXT` / `AUTO_ACTOR` /
  `AUTO_NOW` markers from `modules/config_schema.py`). Override
  `config_for_schema()` when the module has a `normalize_config`, and
  `after_config_change(previous)` when its config is visible in Discord
  (panels). List the module in `services/module_config_actions.py::CONFIGURABLE`
  to get `<module>.get_config` / `configure` / `set_state` for free.
  `validate_config` stays the final authority.
- **A module restricted to some servers** overrides `available_in()`; never
  test availability anywhere else than `ModuleManager.is_available()`.
- Tests: a permission matrix through `guard.check` and a `Forbidden` → `failed`
  path per action; the module in `test_the_schema_describes_the_stored_config`.
- `actions/` never imports `shades/`; nothing Shades-only (judge, LLM, output
  moderation) is needed for a module to work.
- See → [docs/guides/ACTIONS.md](docs/guides/ACTIONS.md),
  [docs/guides/MODULE_SYSTEM.md](docs/guides/MODULE_SYSTEM.md) (§ 3 septies → 3 nonies)

### 15. Look at every message you create or change, and show it
- **Any change to what a user sees in Discord** (new or modified view, card,
  embed, modal, text, icon, button…) **is drawn with the preview tool before
  the work is called done**:
  `python -m devtools.preview "module.path:EXPRESSION"` — no token, no
  database, one PNG per theme in `previews/` (git-ignored).
- **Open the PNGs and look at them** (dark **and** light), compare them with
  [docs/guides/DESIGN.md](docs/guides/DESIGN.md), fix what is wrong, draw again.
  Draw every state that changed (empty, filled, error, paused, long texts), in
  French and in English (`-l fr`): the French text is often the longest.
- **Check every icon the tool lists** against rule 3. One does not clearly fit, or
  a place has none: name the Material icon you propose in your final answer.
- **Give the pictures to the person who asked**, in your final answer and on
  the pull request / ticket when there is one. Say which states you did not draw.
- If the tool cannot draw something, say so and fix the tool: never replace
  the picture with a description, and never claim a design was checked without
  having looked at it.
- See → [docs/guides/MESSAGE_PREVIEW.md](docs/guides/MESSAGE_PREVIEW.md)

### 16. Keep the repository root clean
- **A feature never adds a folder or a file at the root.** Its logic (rules, parsing,
  detection, rendering) goes in `core/<feature>/`; the Discord wiring in `cogs/`, the server
  configuration in `modules/`, the orchestration in `services/`, the views in `utils/`.
- Only cross-cutting infrastructure lives at the root (`actions/`, `db/`, `gateway/`,
  `internal_api/`, `minibots/`, `moddy/`, `notifications/`, `staff/`, `stats/`).
- `core/__init__.py` imports nothing: loading one core must not load the others.
- `tests/` only holds automated tests; a script run by hand goes in `devtools/scripts/`.
  Never commit a wheel, an archive or a build output.

### 17. Every command also works typed — **MANDATORY**
Each slash command is also a text command (`@Moddy ban …`, or the server's
prefix). Nothing to declare, but every new or changed command must:
- live in a cog file that sets `HELP_CATEGORY`;
- change nothing before a modal or a private answer with buttons (the click runs
  the command again); call `answer_on_click()` before slow work in that case;
- use `Duration` for durations, and accept a typed value wherever the slash
  command offers autocomplete (text has none);
- have its names and descriptions in **all 32** `locales/commands/*.json`;
- never write `!` or any prefix in a text: the default is the mention, and
  `await bot.guild_prefix(guild_id)` gives what to show.
- A message listener that reads members' talk skips typed commands with
  `await bot.text_commands.is_command(message)`.
- answer through the interaction: deleting the typed line deletes those answers
  (a message posted with `channel.send` stays);
- Never write a prefix command or a parser for a feature (the staff commands are
  the exception). Run `tests/test_text_commands.py` on Python 3.11.
- See → [docs/guides/TEXT_COMMANDS.md](docs/guides/TEXT_COMMANDS.md)

---

## Documentation Index

All documentation is in [docs/](docs/) (structure and conventions: [docs/README.md](docs/README.md)). Read the relevant file **before** working on a feature.

### Guides — cross-cutting rules (read first when relevant)
`docs/guides/` — Rules and how-tos that apply to any feature: UI, i18n, errors, persistence, commands, modules, notifications, staff.
| Document | When to Read |
|---|---|
| [docs/guides/ACTIONS.md](docs/guides/ACTIONS.md) | **Actions** — declaring a feature once (`@action`), the Guard, the runner, the slash adapter, module config actions (`CONFIG_SCHEMA`), undo, the `action_runs` audit. Read before writing ANY module feature |
| [docs/guides/AGENTS.md](docs/guides/AGENTS.md) | Agent system documentation |
| [docs/guides/COMMANDS.md](docs/guides/COMMANDS.md) | Creating or modifying slash commands |
| [docs/guides/TEXT_COMMANDS.md](docs/guides/TEXT_COMMANDS.md) | **Text commands** — `!ban` from the `/ban` declaration: `@surfaces`, `HELP_CATEGORY`, parsing, Open button, prefix contract, comparison with `hybrid_command`. Read before writing any command |
| [docs/guides/COMMAND_LOCALIZATION.md](docs/guides/COMMAND_LOCALIZATION.md) | Translating slash command names/descriptions (32 Discord locales) |
| [docs/guides/COMPONENTS_V2.md](docs/guides/COMPONENTS_V2.md) | Any code that creates Discord UI elements |
| [docs/guides/DESIGN.md](docs/guides/DESIGN.md) | Any UI/UX work, configuration panels, interactive components |
| [docs/guides/EMOJIS.md](docs/guides/EMOJIS.md) | When you need to use an emoji/icon |
| [docs/guides/ERROR_HANDLING.md](docs/guides/ERROR_HANDLING.md) | Any code with Views, Modals, or error handling |
| [docs/guides/ICON_THEME.md](docs/guides/ICON_THEME.md) | **Icon theme** — light-theme users get the black `_dark` icons; how the send-time swap works, adding an icon, discord.py upgrade guard |
| [docs/guides/MESSAGE_PREVIEW.md](docs/guides/MESSAGE_PREVIEW.md) | **Message preview** — drawing a view / embed / modal as a PNG very close to the real Discord, without launching the bot. Mandatory whenever a message is created or changed (rule 15) |
| [docs/guides/WASHING_MACHINE.md](docs/guides/WASHING_MACHINE.md) | **Washing machine** — random people torture a module of the real bot on a fake Discord: what it reports, replaying a fault, its limits. Run it on a module that is new or substantially changed |
| [docs/guides/WHITEBOARD.md](docs/guides/WHITEBOARD.md) | **Whiteboard** — every screen of a module on one page, linked by its buttons, from the real bot; before / after, proposals not coded yet |
| [docs/guides/MODALS_V2.md](docs/guides/MODALS_V2.md) | Any code that builds a Modal (Label / TextDisplay / Select in modals) |
| [docs/guides/NEXT_COMPONENTS.md](docs/guides/NEXT_COMPONENTS.md) | **New components** — Collapsible, "…" Overflow Menu (module Manage menu), Color Picker in modals: usage, limits, persistence, the discord.py patch layer and its removal with 2.8 |
| [docs/guides/MODDY_FRAMEWORK.md](docs/guides/MODDY_FRAMEWORK.md) | Internal framework public API and migration |
| [docs/guides/MODULE_SYSTEM.md](docs/guides/MODULE_SYSTEM.md) | Creating or modifying server modules (incl. `available_in`, `CONFIG_SCHEMA`, features as actions) |
| [docs/guides/NOTIFICATIONS.md](docs/guides/NOTIFICATIONS.md) | **Centralized notifications** — every DM/mail/dashboard message, attribution buttons, abuse reports, `/team send`, `/team find` |
| [docs/guides/PERSISTENT_VIEWS.md](docs/guides/PERSISTENT_VIEWS.md) | Any view that should survive a bot restart (most views) |
| [docs/guides/DISCORD_PERMISSIONS.md](docs/guides/DISCORD_PERMISSIONS.md) | **Discord permission rules, quoted from the official docs** — computation, implicit denies, threads, timeouts, 2FA, per-endpoint "where is it checked", channel obfuscation (2026-11-16). Read before writing ANY permission check |
| [docs/guides/PREMIUM.md](docs/guides/PREMIUM.md) | **Premium gating** — how to check whether a server (or a user) is premium |
| [docs/guides/SERVER_LANGUAGE.md](docs/guides/SERVER_LANGUAGE.md) | **Server language** — the single setting every module reads; what follows the server vs. the user |
| [docs/guides/STEP_CHECKLIST.md](docs/guides/STEP_CHECKLIST.md) | **Loading checklist** — the live list of steps of any task lasting several seconds, its icons, Stop button |
| [docs/guides/STAFF_COMMANDS_FRAMEWORK.md](docs/guides/STAFF_COMMANDS_FRAMEWORK.md) | Staff command engine internals (message + slash from one definition) |
| [docs/guides/STAFF_SYSTEM.md](docs/guides/STAFF_SYSTEM.md) | Staff/dev commands, permissions, roles |

### Features — one doc per feature or module
`docs/features/` — How a feature works on the bot side.
| Document | When to Read |
|---|---|
| [docs/features/AI_DETECTOR.md](docs/features/AI_DETECTOR.md) | **AI Detector** — C2PA Content Credentials (official trust list, EKUs), verdict templates, privacy whitelist, details button, `/ai-check`, default-enabled module, **OpenAI provenance check (SynthID)** |
| [docs/features/ALTGUARD.md](docs/features/ALTGUARD.md) | **AltGuard** — anti multi-account verification gate, consent, service contract, staff commands |
| [docs/features/ANNOUNCEMENT_TRANSLATION.md](docs/features/ANNOUNCEMENT_TRANSLATION.md) | **Announcement translation** — support-server announcements translated once into every language, one flag button per language |
| [docs/features/ANNOUNCEMENT_VERIFICATION.md](docs/features/ANNOUNCEMENT_VERIFICATION.md) | **Announcement verification** — Managers/Devs authenticate support-server announcements; every relayed copy in a following server gets a check_circle reaction + Translate button |
| [docs/features/AUTOMOD.md](docs/features/AUTOMOD.md) | Automod — detection pipeline (+ `/config` panel, §0), nano decider, scalable features, **images (NSFW + scam screenshots)**, **Moddy team labeling queue**, rules + custom-infraction safety check, **infraction catalogue & per-type sanctions**, **custom infractions**, **member profiles** |
| [docs/features/AUTO_ROLE.md](docs/features/AUTO_ROLE.md) | **Auto Role** — join roles for members/bots + roles mirrored on the server tag (gateway hook, tag detection) |
| [docs/features/BOT_CUSTOMIZATION.md](docs/features/BOT_CUSTOMIZATION.md) | Bot Customization — per-guild nickname/avatar/banner/bio + name styles, Redis dashboard contract |
| [docs/features/BROCOLI_CHANNEL.md](docs/features/BROCOLI_CHANNEL.md) | **Brocoli in a channel and in DMs** ("Configure it for me") — the AI assistant in Discord, signed identity assertions, confirmation cards, dev-guild gating |
| [docs/features/BUMP_PROSPECTS.md](docs/features/BUMP_PROSPECTS.md) | **Bump prospects** (internal) — servers bumping on a directory with no reminder → team card (Invite / Claim / Close), `/dev bumpscan` |
| [docs/features/BUMP_REMINDER.md](docs/features/BUMP_REMINDER.md) | **Bump Reminder** — detecting a *successful* bump on 7 directories, the reminder, ping modes, quotas |
| [docs/features/GLOBAL_SANCTIONS.md](docs/features/GLOBAL_SANCTIONS.md) | **Global sanctions** — Moddy-team warn / limited / suspended, on users *and* servers |
| [docs/features/ACTIVITY.md](docs/features/ACTIVITY.md) | **Activity events** — messages, voice, reactions, invitations, boosts, bumps, starboard delivered to the reward modules; adding a source, anti-farming guards |
| [docs/features/CUSTOM_MESSAGES.md](docs/features/CUSTOM_MESSAGES.md) | **Custom messages** — messages written on the dashboard: block format and limits, buttons that give roles / write / open tickets and their safety rules, another name and picture (webhook), pings, tables, task contract with the backend |
| [docs/features/ECONOMY.md](docs/features/ECONOMY.md) | **Economy** — Oddies and server currencies, daily gift, shop (roles, delivered articles, hidden contents), purchases and refunds, stored config |
| [docs/features/LEVELS.md](docs/features/LEVELS.md) | **Levels** — XP, levels created by the admins (XP + roles), announcements (message / DM / reaction), customizable card, inactivity loss, stored config |
| [docs/features/LINKED_ROLES.md](docs/features/LINKED_ROLES.md) | **Linked roles** — the `moddy:staff` publication the backend needs, the two Moddy Team roles (`team` / `manager`), and `t.role` / `t.access` / `t.ticket` |
| [docs/features/LOGS.md](docs/features/LOGS.md) | **Advanced server logs** — 172 events, registry, rendering, webhook delivery, **forum destinations (one post per category)**, stored config & dashboard contract |
| [docs/features/MESSAGE_VAULT.md](docs/features/MESSAGE_VAULT.md) | **Message vault** — encrypted, erasable message history for the logs (deleted/edited messages no longer in cache): key hierarchy (day / server / user / pair + scrypt of the message id), packets posted by webhook in a private server, lookup by snowflake time, erasure by scope + blocks, retention, backups caveat, `moddy:vault` |
| [docs/features/MEMBER_APPLICATIONS.md](docs/features/MEMBER_APPLICATIONS.md) | **Member Applications** — Discord "Apply to Join" reviewed from a channel: what the API allows bots, gateway hook + poll, the card, Approve/Reject, the `member_applications` table |
| [docs/features/MINIBOTS.md](docs/features/MINIBOTS.md) | **Mini-bots** (Bump Reminder, AltGuard) — single-feature apps sharing Moddy's code + DB: `app` ownership key, one-process runtime (RAM budget), `app_guilds`, Redis contract, manual transfer to Moddy (panel re-posted), staff commands, logs, no dashboard |
| [docs/features/CHANNEL_MODERATION.md](docs/features/CHANNEL_MODERATION.md) | **Channel moderation** — `/clear`: amount, member / bots / links / attachments filters, the 14-day bulk-delete limit, pins, permissions, logs; `/lock` / `/unlock` (verrouiller / déverrouiller): exact permission restore, staff keep writing, auto-unlock that survives a restart; `/slowmode`: 0–6 h, pauses Adaptive Slowmode on the channel |
| [docs/features/MANAGE_MIGRATION.md](docs/features/MANAGE_MIGRATION.md) | **Transfer from Manage** — off by default: orchestration, module statuses, cancel until 2027-01-15, fallback export, routes, `/config` screen; then the onboarding: arrival message, `MANAGE_FOUNDER` badge, quick setup, recaps, weekly proposals |
| [docs/features/MASS_ACTIONS.md](docs/features/MASS_ACTIONS.md) | **Mass actions** — `/mass add-role`, `remove-role`, `unban-all`, `ban`, `kick`: who may run each (roles: Manage Roles; the rest: server owner), preview, rate limits, restart, Stop, cases, logs |
| [docs/features/MODERATION_CASES.md](docs/features/MODERATION_CASES.md) | Moderation cases/sanctions, the case service & sources, auto-sync |
| [docs/features/SANCTION_APPEALS.md](docs/features/SANCTION_APPEALS.md) | **Sanction appeals** — the Appeal link of the sanction DM, the form on the website (backend ↔ bot tasks), e-mail of the decision, the forum decision, ban/kick DMs sent before the action |
| [docs/features/RECRUITMENT.md](docs/features/RECRUITMENT.md) | **Recruitment** — announcement and positions, per-position forms and roles, `moddy.app/job/…`, forum post, accept/refuse, dashboard access, website tasks, retention |
| [docs/features/OCR.md](docs/features/OCR.md) | **OCR** — `/ocr` and the Transcribe menu on images (Google Vision, monthly free tier) |
| [docs/features/shades/](docs/features/shades/README.md) | **Shades** (plan, not implemented; implementation by AI-agent sessions on the **`shades`** branch — start with [README.md](docs/features/shades/README.md): branch rule, mandatory reading, P1 core / P2 optional session list and status; full plan in [PLAN.md](docs/features/shades/PLAN.md), one brief per session in `sessions/`) — Moddy as an AI character: one shade per server, embodied via `bot_customization` (Moddy by default), shareable across servers, personality system, wake by name + initiatives, normalized `actions/` layer (human / AI / dashboard), Action Guard + isolated judge (no confirmation popups by default), common charter (red lines + conduct rules, English), security (forbidden content, prompt-injection defence in depth, provider-agnostic guardrail detectors that stop conversations / alert the team), staff-command routing, opt-out + Shades-only erasure, retention then Discord archive, AI observability via Datadog LLM Observability (optional exporter), pay-as-you-go credits, one-shot/recurring wake-ups + Discord event subscriptions, wake/reply triggers with chance, conversation boundaries with bounded context, pinning, server quotas per member/role, mentions on explicit request, no hard length cap, server emojis + GIF bank, scalability rules, server message search, provider-agnostic LLM layer in the gateway with usage tiers, own API keys, delegation, skills, RAM/API frugality, structured member/guild/channel memory with scopes, per-language joke sources (Blagues API, JokeAPI) + LLM adaptation, phases |
| [docs/features/PRIVACY.md](docs/features/PRIVACY.md) | **Personal data rights** — `/privacy`: download and delete across the bot, AltGuard and the backend, choice of categories, legal receipt + copy by DM, automatic retries, AltGuard re-verification; **classify every new table** in `core/privacy/registry.py` |
| [docs/features/SERVER_BACKUPS.md](docs/features/SERVER_BACKUPS.md) | **Server backups** — `/backup` (sauvegarde): the path through the screens, what is saved, codes, applying a backup (add / replace), owner-only gates, automatic backup, `discord.new` template (what Discord allows), tables, dashboard contract |
| [docs/features/SOCIAL_NOTIFICATIONS.md](docs/features/SOCIAL_NOTIFICATIONS.md) | Social Notifications module + `moddy-feeds` Redis contract (what the backend must mirror) |
| [docs/features/SUPPORT_REQUESTS.md](docs/features/SUPPORT_REQUESTS.md) | **Support requests** — `/bug-report`, the "configure it for me" button, the staff card and its reply flow |
| [docs/features/TEXT_COMMANDS.md](docs/features/TEXT_COMMANDS.md) | **Moderation in text** — `!unban`, `!unmute`, `!unwarn`, `!caselist`, `!note`, `!proof`, and the aliases of `!ban`, `!clear`… |
| [docs/features/SURVEILLANCE.md](docs/features/SURVEILLANCE.md) | **Surveillance** — watching one member: ping on the server logs or a forum post, who may, retention, limits |
| [docs/features/TEAM_PAGE.md](docs/features/TEAM_PAGE.md) | **Team pages** — `t.page`, `moddy.app/team/<name>`, the `staff_profiles` table and the public routes |
| [docs/features/TEXT_TOOLS.md](docs/features/TEXT_TOOLS.md) | AI text tools — `/fix`, `/rephrase`, `/summarize` (models, presets, mention stripping) |
| [docs/features/TOOLS.md](docs/features/TOOLS.md) | **Utility tools** — shared design contract (card anatomy, source phrase, Modals V2, secrets, persistence, network); per theme: [TOOLS_TEXT](docs/features/TOOLS_TEXT.md), [TOOLS_SECURITY](docs/features/TOOLS_SECURITY.md), [TOOLS_WEB](docs/features/TOOLS_WEB.md), [TOOLS_LOOKUP](docs/features/TOOLS_LOOKUP.md), [TOOLS_MEDIA](docs/features/TOOLS_MEDIA.md), [TOOLS_INSPECT](docs/features/TOOLS_INSPECT.md) |
| [docs/features/MUSIC_LINKS.md](docs/features/MUSIC_LINKS.md) | **Music links** — module + `/music`: Spotify page → Deezer / Apple Music / YouTube Music |
| [docs/features/TRANSLATE_BUTTON.md](docs/features/TRANSLATE_BUTTON.md) | **Translate button** — local language detection, server's usual languages, DeepL on click |
| [docs/features/STAFF_TEAM.md](docs/features/STAFF_TEAM.md) | **Staff team** — hierarchy, ranks (`/rank`, `/derank`), absences, `/team`, rights, dashboard tasks |
| [docs/features/TEMP_VOICE.md](docs/features/TEMP_VOICE.md) | **Temporary voice channels** — "join to create" module: creator channels, panel in the channel's own chat, waiting room, sweeper + boot recovery, config schema, logs |
| [docs/features/TICKETS.md](docs/features/TICKETS.md) | **Tickets** — panels, categories, per-role permissions, the claim system, escalation, transcripts, closure detection, ratings, **modmail** (tickets by DM), module-gated `/ticket` commands |
| [docs/features/VOICE_TRANSCRIPTION.md](docs/features/VOICE_TRANSCRIPTION.md) | Voice transcription — context menu, module, Groq Whisper, cost control |
| [docs/features/WELCOME_DM.md](docs/features/WELCOME_DM.md) | Welcome DM module (`welcome_dm`) — config schema, placeholders, backend/dashboard contract |
| [docs/features/WELCOME_MESSAGES.md](docs/features/WELCOME_MESSAGES.md) | Welcome messages module (`welcome_channel`) — config schema, placeholders, backend/dashboard contract |

### Integration — contracts with the backend / dashboard
`docs/integration/` — Schemas, wire formats and Redis/DB contracts the other services depend on.
| Document | When to Read |
|---|---|
| [docs/integration/ALTGUARD_INTEGRATION.md](docs/integration/ALTGUARD_INTEGRATION.md) | AltGuard ↔ bot exact wire contract — payload types, error codes, debugging |
| [docs/integration/AUTOMOD_CONFIG.md](docs/integration/AUTOMOD_CONFIG.md) | Automod configuration schema in DB (generic `state` replaces `enabled`/`dry_run`) (backend / dashboard integration): `sanctions`, `infractions_perso`, `features.profile`, validation errors, `rules_check` route, tables, Redis keys, deployment order |
| [docs/integration/BACKEND-INTEGRATION.md](docs/integration/BACKEND-INTEGRATION.md) | Bot ↔ Backend integration (Redis, Pub/Sub, Streams, `/status`) |
| [docs/integration/NOTIFICATIONS_INTEGRATION.md](docs/integration/NOTIFICATIONS_INTEGRATION.md) | Notifications ↔ backend contract — tables the backend reads/owns, exact payload rendering + placeholder algorithm, mail/dashboard delivery loop |
| [docs/integration/REDIS_COMMUNICATION.md](docs/integration/REDIS_COMMUNICATION.md) | **Redis inter-service communication** — Pub/Sub vs Streams vs plain keys, current channel/stream inventory, checklist for wiring up a new Redis-based service |
| [docs/integration/SUBSCRIPTION_SCHEMA.md](docs/integration/SUBSCRIPTION_SCHEMA.md) | Subscription DB schema, Redis cache contract, Pub/Sub events (incl. `notify_invoice` — Stripe invoice DMs) |
| [docs/integration/TASK_SIGNATURE.md](docs/integration/TASK_SIGNATURE.md) | **`moddy:tasks` HMAC signature** — canonicalization, anti-replay, `TASK_STREAM_SECRET`, deployment order |
| [docs/integration/TICKETS_INTEGRATION.md](docs/integration/TICKETS_INTEGRATION.md) | Tickets ↔ backend contract — the transcript/rating tables, the compressed body schema, `/transcripts/<key>` and its authorisation, the rating aggregates |

### Infrastructure — hosting, gateway, data, monitoring
`docs/infra/` — Railway, API gateway, database, stats, health and technical logs.
| Document | When to Read |
|---|---|
| [docs/infra/API_GATEWAY.md](docs/infra/API_GATEWAY.md) | API Gateway — all external API calls (OpenAI, DeepL, Groq, Google Vision), quotas, provider rate limits (incl. calendar-month fail-closed), resilience, logging |
| [docs/infra/DATABASE.md](docs/infra/DATABASE.md) | Database schema, queries, repository pattern (a new table must also be classified in `core/privacy/registry.py`) |
| [docs/infra/DATADOG.md](docs/infra/DATADOG.md) | **Datadog** — `moddy.bot.*` health and activity metrics, variables, dashboard behind `datadog.moddy.app` |
| [docs/infra/HEALTH_MONITOR.md](docs/infra/HEALTH_MONITOR.md) | **Health Monitor heartbeats** — dead man's switch push to `moddy-health-monitor` (`HM_URL`/`HM_INGEST_TOKEN`) and the Better Stack cron ping (`BETTERSTACK_HEARTBEAT_URL`) |
| [docs/infra/HOTPATCH.md](docs/infra/HOTPATCH.md) | **Hot patch** — signed code run in the live bot without a restart: key, limits, how to turn it off |
| [docs/infra/RAILWAY.md](docs/infra/RAILWAY.md) | Environment variables, deployment, troubleshooting, **memory footprint & Railway cost** |
| [docs/infra/STATS.md](docs/infra/STATS.md) | **Statistics** — recording anything (`bot.stats`), the metric registry, what is stored and for how long, the growth/retention/acquisition queries, the backend UTM contract |
| [docs/infra/TECHNICAL_LOGS.md](docs/infra/TECHNICAL_LOGS.md) | Internal technical staff logs (webhook-based, per-event channels) |

### Archive
Point-in-time documents kept for reference but superseded or closed —
audits, dated change specs, one-off schema notes for another service, a
finished implementation plan. Not part of the day-to-day reading list; check
here before writing a new one-off doc so it doesn't end up back at the top
level.

| Document | What it is |
|---|---|
| [docs/archive/SECURITY_AUDIT.md](docs/archive/SECURITY_AUDIT.md) | Security audit report (2026-08-20) — findings fixed and residual risks at that date |
| [docs/archive/SOCIAL_NOTIFICATIONS_CHANGES_2026-06-14.md](docs/archive/SOCIAL_NOTIFICATIONS_CHANGES_2026-06-14.md) | Backend/dashboard change spec (2026-06-14), now folded into [docs/features/SOCIAL_NOTIFICATIONS.md](docs/features/SOCIAL_NOTIFICATIONS.md) |
| [docs/archive/PRIVACY_POLICY_CHANGES_2026-12-25.md](docs/archive/PRIVACY_POLICY_CHANGES_2026-12-25.md) | What the public privacy policy still lacks (the vault and `/privacy` parts are written in `moddy-app/mintlify-docs`) |
| [docs/archive/REDIRECTS_BANNERS_SCHEMA.md](docs/archive/REDIRECTS_BANNERS_SCHEMA.md) | `redirect_links`/banners DB schema note written for the backend team |
| [docs/archive/UTILITY_TOOLS_PLAN.md](docs/archive/UTILITY_TOOLS_PLAN.md) | Utility tools plan (validated) + the agent brief [UTILITY_TOOLS_AGENT_BRIEF.md](docs/archive/UTILITY_TOOLS_AGENT_BRIEF.md) |
| [docs/archive/AUTOMOD_V2_PLAN.md](docs/archive/AUTOMOD_V2_PLAN.md) | Automod v2 implementation plan/progress log — all sessions closed; design rationale still cited from `core/automod/` code comments |

### Session Logs
| Directory | Purpose |
|---|---|
| [docs/sessions/](docs/sessions/) | AI agent session summaries — after each work session, write a summary here |

---

## Key Design Patterns

### Repository Pattern (Database)
Database access goes through specialized repositories in `db/repositories/`:
```python
# Access via bot.db.<repository>.<method>()
await bot.db.users.get_user(user_id)
await bot.db.guilds.get_guild(guild_id)
await bot.db.staff.get_permissions(user_id)
```

### Module System
Server features are implemented as modules in `modules/`:
- Each module extends `ModuleBase`
- Config is stored as JSONB in `guilds.data.modules.<module_id>`
- Opt-in by default; `DEFAULT_ENABLED = True` makes a module run everywhere with
  its defaults until a server pauses it (absent / `{}` config = defaults, active)
- Config UI lives in `modules/configs/`
- See → [docs/guides/MODULE_SYSTEM.md](docs/guides/MODULE_SYSTEM.md)

### Staff Command System
- Two slash groups, on official servers only: `/team` (9 commands opening cards with
  buttons) and `/dev` (precise developer commands). **A new staff feature is a button**
  (an `Action` in `staff/framework/layout.py`), not a new command.
- By message, mention the bot: `@Moddy t.user @someone`, `@Moddy d.reload cog_name`. Each
  bot answers its own mention: `@TestBot t.help` on a test bot.
- Admin = the bot's Discord developer team, always everything. Assignable roles: Manager,
  Developer (its `/dev` commands picked one by one), Moderator, Support, Communication.
- See → [docs/guides/STAFF_SYSTEM.md](docs/guides/STAFF_SYSTEM.md)

### Command Sync (Global vs Guild-Only)
- **Global commands** (e.g., `/ping`, `/user`): available everywhere including DMs
  - Must have `@allowed_installs(guilds=True, users=True)` and `@allowed_contexts(guilds=True, dms=True, private_channels=True)`
- **Guild-only commands** (e.g., `/config`): only in servers where Moddy is installed
  - Must have `@app_commands.guild_only()`
- Sync happens in 2 phases: `setup_hook()` (global) → `on_ready()` (per-guild)
- **Message context menus: Discord allows 5 per app, and all 5 are taken**
  (`Save Message`, `Get Emojis`, `Translate`, `AI text tools`, `Transcribe`). A sixth
  makes the extension that registers it fail at startup (`CommandLimitReached`).
  A new tool gets a slash command, or is merged into an existing menu.
  `tests/test_context_menu_limit.py` guards it.

### Colors
```python
from config import COLORS
# COLORS["primary"]   = 0x5865F2 (Discord Blue)
# COLORS["success"]   = 0x57F287 (Green)
# COLORS["warning"]   = 0xFEE75C (Yellow)
# COLORS["error"]     = 0xED4245 (Red)
# COLORS["info"]      = 0x5865F2 (Blue)
# COLORS["neutral"]   = 0x99AAB5 (Gray)
# COLORS["developer"] = 0x9B59B6 (Purple)
```

### Environment Modes
```python
from config import IS_DEV, IS_PROD, IS_MAINTENANCE, ENV_MODE
# "production" — normal operation
# "development" — restricted to DEV_ALLOWED_IDS
# "maintenance" — bot in maintenance mode
```

---

## Quick Reference: Creating a New Feature

### New Slash Command
1. Read [docs/guides/COMMANDS.md](docs/guides/COMMANDS.md)
2. Create cog in `cogs/`
3. Use `BaseView` for any UI
4. Use i18n for all text
5. Use custom emojis only; no icon clearly fits → none, and propose one by name (rule 3)
6. Add the command name/description to `/locales/commands/*.json`
   (see [docs/guides/COMMAND_LOCALIZATION.md](docs/guides/COMMAND_LOCALIZATION.md))
7. Set `HELP_CATEGORY` in the cog file; the command also exists in text: change
   nothing before a modal or a private answer with buttons
   (see [docs/guides/TEXT_COMMANDS.md](docs/guides/TEXT_COMMANDS.md))
8. Draw its messages with `python -m devtools.preview` and provide the PNGs (rule 15)

### New Server Module
1. Read [docs/guides/MODULE_SYSTEM.md](docs/guides/MODULE_SYSTEM.md) and [docs/guides/ACTIONS.md](docs/guides/ACTIONS.md)
2. Create module in `modules/` extending `ModuleBase`, with a `CONFIG_SCHEMA` (rule 14)
3. Declare what members can do as actions in `services/<module>_actions.py` (rule 14)
4. Create config UI in `modules/configs/`; commands / buttons call the actions
5. Add i18n keys in `locales/` (incl. `actions.<module>.<verb>.*`)
6. Register in module manager, `ACTION_MODULES` and `CONFIGURABLE`
7. Draw every config screen and message with `python -m devtools.preview` and provide the PNGs (rule 15)
8. Once the tests pass, `python -m devtools.wash <module>`: zero fault ([docs/guides/WASHING_MACHINE.md](docs/guides/WASHING_MACHINE.md))

### New Staff Command
1. Read [docs/guides/STAFF_SYSTEM.md](docs/guides/STAFF_SYSTEM.md)
2. Declare it in `staff/commands/` with its `permission` node
3. Add its button in `staff/framework/layout.py` and its texts under `staff.hub.actions` (5 locales)
4. Draw its panels with `python -m devtools.preview` and provide the PNGs (rule 15)

---

## Keeping Documentation Up to Date

**This is a standing rule — do it proactively, without being asked.**

Whenever you make changes to the codebase, check whether the documentation needs updating:

- **This file (`CLAUDE.md`)**: If you add/remove/rename cogs, modules, directories, or change architecture, update the project structure and relevant sections here.
- **Feature docs** (`docs/*.md`): If you modify a feature covered by a doc (e.g., adding a new module, changing the command sync system, adding a DB table), update the corresponding doc.
- **Emojis** (`docs/guides/EMOJIS.md` and `utils/emojis.py`): If new custom emojis are added, update the list.
- **Session logs** (`docs/sessions/`): After each work session, create a summary (see below).

If you create a new system or feature that doesn't fit any existing doc, create a new doc file in `docs/` and add it to the Documentation Index above.

**Do not wait for the user to ask.** Outdated documentation is worse than no documentation.

---

## Session Logs :

After each work session, create a summary in `docs/sessions/` with the format:
```
docs/sessions/YYYY-MM-DD_short-description.md
```

Include:
- What was done
- Files modified
- Decisions made and why
- Any known issues or follow-ups

See → [docs/sessions/README.md](docs/sessions/README.md)
