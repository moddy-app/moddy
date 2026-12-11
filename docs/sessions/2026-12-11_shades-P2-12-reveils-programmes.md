# 2026-12-11 — Shades P2-12 : réveils programmés

Branche `shades`. Brief : `docs/features/shades/sessions/P2-12-reveils-programmes.md`.
Modèle utilisé : **Opus 5.5 (session de nuit, sous-agent)** (le brief prévoyait Sonnet).

## Ce qui a été fait

- **Règles de répétition** `shades/recurrence.py` (pur, `zoneinfo`, aucune
  dépendance) : format `recurrence` (`freq` daily / weekly / monthly / yearly,
  `interval` compté depuis `start`, `days`, `month_day`, `month`, `time`,
  `until`, `count`), `normalize` (validation stricte, codes d'erreur),
  `next_after` (calcul en heure locale puis UTC), `to_utc` (heure qui
  n'existe pas → la minute suivante qui existe ; heure en double → la
  première), 31 → dernier jour du mois, 29 février → 28 les autres années,
  `describe`.
- **Cœur** `shades/wakeups.py` (importé à l'usage) : réglages `wakeups`
  (`settings_of` tolérant, `validate_settings` strict), paramètres des
  actions (`ScheduleParams`, `UpdateParams`, `IdParams`, `ListParams`,
  `RepeatParams`), limites (`plan_new` : délai ≥ 1 min, horizon 1 an, une
  seule forme d'heure), `plan_after_fire` (ponctuel en retard < 1 h →
  déclenché, sinon manqué ; répétitif > 10 min de retard → sauté, jamais
  rattrapé), `note_line` (le texte cité comme donnée, retard signalé,
  `[silence]` si c'est réglé), `WakeupTurn`, `summary`, `local_text`.
- **Table** `shade_wakeups` (`db/base.py`) + `db/repositories/shade_wakeups.py`
  (`bot.db.wakeups`) : index partiel `status = 'active'` sur `next_fire_at`,
  `claim_due` = `FOR UPDATE SKIP LOCKED` **et** nouvel état écrit dans la
  même transaction, avant le tour (au plus un déclenchement).
- **Branchement** `services/shades_wakeups.py` : handlers
  `schedule|update|cancel|list`, fuseau (`/preferences` → fuseau des heures
  calmes → UTC), modération du texte (`safety.check_output`, fail-closed,
  texte nettoyé = refusé), plafonds (serveur `max_pending`, salon 5),
  `sweep` (lot de 20), `fire` (tout revérifié : module, suspension, salon,
  demandeur présent / non bloqué / non désinscrit / *Gérer le serveur*),
  pauses automatiques + mot au salon staff, réveil « de la shade » =
  initiative (heures calmes + budget), tour sans demandeur via
  `shades_service._full_turn(..., initiative=WakeupTurn)`,
  `admin_set_status` (panneau).
- **Actions** `wakeup.schedule|update|cancel` (LOW) + `wakeup.list` (READ),
  surface `shade`, déclarées en boucle dans `shades/native_actions.py`
  (`LazyParams`).
- **Boucle** `cogs/shades.py::wakeup_loop` (30 s, itération protégée, rien
  si `SHADES_ENABLED` est faux).
- **Crochets minces** `services/shades_service._full_turn` : la note de code
  vient de `getattr(initiative, "note")` si présente, `shade_turns.kind` de
  `getattr(initiative, "turn_kind", "initiative")` (`"wakeup"`).
- **Config** : `modules/shades.py::validate_config` valide `wakeups` quand
  présent (`invalid_wakeups`).
- **Panneau** `modules/configs/shades_wakeups_config.py` (`/config` →
  Shades → *Déclencheurs* → *Réveils* : liste, mise en pause / reprise,
  suppression), persistant (`moddy:shades:wakecfg:*`), enregistré ; bouton
  `moddy:shades:trigcfg:wakeups` sur l'écran *Déclencheurs*.
- **i18n** : 4 descriptions d'actions, 27 raisons `wakeup_*`, avis staff +
  9 raisons de pause, `invalid_wakeups`, écran (16 clés) × 5 langues.
- **RAM** (voir plus bas) : `automod/__init__.py` exporte à la demande ;
  tuples / frozensets partagés entre specs dans `actions/registry.py`.

## Fichiers

Nouveaux : `shades/recurrence.py`, `shades/wakeups.py`,
`db/repositories/shade_wakeups.py`, `services/shades_wakeups.py`,
`modules/configs/shades_wakeups_config.py`, `tests/shades/test_wakeups.py`,
ce compte rendu.

Modifiés : `shades/native_actions.py`, `services/shades_service.py`,
`cogs/shades.py`, `db/base.py`, `modules/shades.py`,
`modules/configs/shades_triggers_config.py`, `utils/persistent_views.py`,
`actions/registry.py`, `automod/__init__.py`,
`locales/{fr,en-US,es-ES,pt-BR,de}.json`, `CLAUDE.md`,
`docs/features/shades/{PLAN,README}.md`, brief P2-13,
`docs/infra/DATABASE.md`, `docs/integration/SHADES_INTEGRATION.md`,
`docs/guides/ACTIONS.md`.

## Économies de RAM (comportement inchangé)

Avant : 16380 Kio. Les 4 déclarations portaient l'import à 16385 (> 16384).

1. `actions/registry.py::_shared` : les `tuple` / `frozenset` identiques des
   specs (surfaces, permissions, cibles, mots-clés) sont partagés au lieu
   d'être recopiés par spec : −2 Kio (16385 → 16383). (Essayé :
   `slots=True` sur `ActionSpec` — gain nul, la nouvelle classe coûte autant
   que les dictionnaires gagnés ; annulé.)
2. `automod/__init__.py` : les exports (`Decision`, `AutomodEngine`,
   `get_engine`, `constants`, sous-modules…) sont résolus au premier accès
   (PEP 562 `__getattr__`, mis en cache dans `globals()`). Avant, importer
   `automod.normalize` (Shades : `wake`, `conversations`, `context`)
   chargeait tout le moteur automod. `from automod import X`,
   `automod.constants`, `automod.engine` marchent comme avant (suite
   `tests/automod/` verte) : −572 Kio (16383 → 15811).

**RAM d'import : 15812 Kio / 16384** (après tout le code de la session).
`retained_per_guild_kib` 3.97 (≤ 32).

## Critères de « terminé » (§7)

- [x] « Tous les vendredis à 18 h, lance le sondage du week-end » crée un
  réveil qui se déclenche à 18 h heure locale, été comme hiver —
  `test_friday_poll_scenario_schedule_then_fire` (création par l'action, heure
  comprise « … (Europe/Paris) » renvoyée, déclenchement par le balayage, tour
  réel avec la note comme donnée, prochaine occurrence 7 jours plus tard à
  18 h locale) et `test_every_friday_18h_local_summer_and_winter` (hiver
  17:00 UTC, été 16:00 UTC, passage à l'heure d'été).
- [x] Au redémarrage du bot, pas de rafale de réveils rattrapés —
  `test_restart_no_burst` (bot arrêté 3 jours : le quotidien est sauté, le
  ponctuel de 5 h est manqué, celui de 20 min part une fois avec « minutes
  late », le balayage suivant ne fait rien), `test_recurring_never_catches_up`.
- [x] Tests verts — `tests/shades/test_wakeups.py` : 39 tests ; suite complète
  `1 failed, 5901 passed, 2 skipped` (le seul échec est
  `tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`,
  préexistant) ; `tests/test_persistent_views.py` vert.

Tests §6 : `recurrence.py` (heure d'été dans les deux sens, heure inexistante,
heure en double, 31, 29 février, un vendredi sur deux, fin par date / nombre,
refus) ; balayage concurrent (`test_concurrent_sweeps_fire_once`) ; retard
(`test_late_one_shot_fires_under_an_hour_then_missed`) ; pauses automatiques
(`test_auto_pause_shade_off_and_channel_gone`, reprise par le panneau) ;
droits revérifiés (`test_rights_rechecked_requester_left_pauses_and_tells_staff`,
`test_rights_rechecked_lost_manage_server`) ; heures calmes selon l'auteur
(`test_quiet_hours_depend_on_the_author`) ; texte modéré et traité comme
donnée (`test_text_is_moderated`, `test_note_is_data_in_the_code_note`,
note absente du message système) ; actions (`test_actions_declared`,
`test_member_without_rights_gets_an_own_one_shot_only`, `test_caps_and_disabled`,
`test_update_cancel_list_and_ownership`) ; Postgres en panne
(`test_database_down_costs_the_feature_only`) ; config et `/config`
(`test_validate_config_wakeups_key`, `test_panel_builds_in_every_locale`).
Pas de test SQL réel de `claim_due` (pas de Postgres sur ce Mac ; le faux
dépôt simule `SKIP LOCKED` par un verrou).

## Décisions (au plus restrictif, PLAN §19 question 33)

- « Quelqu'un qui en a le droit » = *Gérer le serveur*, revérifié à chaque
  déclenchement. Sans ce droit : ponctuel seulement, compté comme réveil de
  la shade (`created_by = 0`) → heures calmes + budget des initiatives
  (profil `discrete` si les initiatives sont coupées). Modifier / annuler :
  l'auteur ou *Gérer le serveur*.
- Le tour du réveil est un **tour sans demandeur** (chemin des initiatives
  P2-10) : lectures + `shades.block_user`, pas de mémoire, pas de réponse
  privée. Aucune action d'écriture au déclenchement (pas d'autorisation en
  conserve, au plus restrictif).
- Porte : palier 5 → rien ; pas d'appel au rôle `gate` (un réveil est un
  appel planifié, comme un appel fort) ; la note demande `[silence]` si la
  chose est réglée.
- Fuseau serveur = celui des heures calmes (le seul stocké), sinon UTC.
- `wakeups.enabled` vaut `true` par défaut (comme le plan §12), derrière le
  module et `SHADES_GUILD_IDS` ; `max_pending` 20 (≤ 50), 5 par salon.
- Un répétitif en retard de plus de 10 min est sauté (le balayage tourne
  toutes les 30 s).
- Demandeur sans droits / parti : répétitif en pause + salon staff ; sans
  salon staff, journal seulement (`logger.info`) — pas de log serveur dédié
  (aucun événement `shades.*` adapté n'existe).

## Écarts au plan / non fait

- Action au déclenchement (« dans une heure, ferme le ticket ») non
  branchée : il faudrait garder le message d'origine (`request_text`) pour le
  juge et un tour avec le demandeur comme acteur sans carte
  (`on_pending = None`). Le tour actuel ne peut que parler.
- `conversation_id` est une colonne, jamais remplie (pas de reprise de
  conversation au réveil).
- Suppression automatique après un délai des réveils en pause : non faite
  (ils restent visibles dans `/config`).
- Le bouton *Réveils* est sur l'écran *Déclencheurs* : le panneau principal
  Shades est à la limite des 40 composants de Discord.
- Pas de statistique `shades.*` dédiée ; pas de cas d'évaluation.

## Problèmes connus / suites

- Tester `claim_due` sur un vrai PostgreSQL (`SHADES_TEST_DATABASE_URL`).
- Icône : le bouton *Réveils* réutilise `MODDY_SQUARE_MIN` comme les autres
  sous-écrans ; une icône « réveil / horloge » serait plus claire (version
  blanche + `_dark`).

## API exposée

- `shades.recurrence` : `FREQS`, `DAYS`, `MAX_INTERVAL = 52`, `MAX_COUNT = 1000`,
  `RecurrenceError(code)`, `zone(name)`, `parse_time`, `normalize(raw, *, start: date) -> dict`,
  `to_utc(day, at, tz) -> datetime`, `next_after(rule, tz_name, after, *, fired=0) -> datetime | None`,
  `first(rule, tz_name, now)`, `describe(rule) -> str`.
- `shades.wakeups` : `MIN_DELAY_S = 60`, `MAX_HORIZON_S = 366 j`, `NOTE_MAX = 500`,
  `DEFAULT_MAX_PENDING = 20`, `MAX_PENDING_CAP = 50`, `MAX_PER_CHANNEL = 5`,
  `LATE_ONCE_S = 3600`, `RECURRING_GRACE_S = 600`, `SWEEP_BATCH = 20`, `SHADE_AUTHOR = 0` ;
  `WakeupError(code)`, `settings_of(cfg) -> (enabled, max_pending)`, `validate_settings(raw)`,
  `plan_new(*, in_minutes, at, repeat, tz_name, now=None) -> (kind, next_fire_at, recurrence)`,
  `local_text(when, tz_name)`, `FirePlan(fire, status, next_fire_at, fire_count, outcome, late_s)`,
  `plan_after_fire(row, now=None)`, `WakeupTurn(note, kind="wakeup", thought, score, emoji, turn_kind="wakeup")`,
  `note_line(row, *, late_s=0)`, `summary(row)` ; modèles `RepeatParams`, `ScheduleParams`,
  `UpdateParams`, `IdParams`, `ListParams`.
- `services.shades_wakeups` : handlers `schedule`, `update`, `cancel`, `list` ;
  `timezone_for(bot, guild_id, user_id, cfg=None) -> str`, `sweep(bot, *, now=None) -> list[dict]`,
  `fire(bot, row, fire_plan, *, now=None) -> dict` (outcome `wakeup_<turn outcome>`,
  `missed`, `skipped`, `paused_<raison>`, `quiet_hours`, `budget`, `no_redis`, `no_llm`,
  `tier_pause`, `turn_running`, `crashed`), `refusal_at_fire(bot, row, guild, channel, cfg)`,
  `admin_set_status(bot, guild_id, wakeup_id, status) -> bool`.
- `bot.db.wakeups` (`ShadeWakeupsRepository`) : `create(**)`, `get(id, guild_id)`,
  `list_guild(guild_id, statuses=("active","paused"), limit=50)`, `count_active(guild_id, channel_id=None)`,
  `update(id, guild_id, **fields)`, `claim_due(now, limit, plan) -> [(row, FirePlan)]`,
  `pause_guild(guild_id, reason)`.
- Table `shade_wakeups` (colonnes dans `docs/infra/DATABASE.md`, format
  `recurrence` dans `docs/integration/SHADES_INTEGRATION.md`).
- Config (défaut) : `wakeups = {enabled: true, max_pending: 20}` (clé « inconnue » de
  `ShadesConfig`, lue par `model_extra`).
- Actions : `wakeup.schedule|update|cancel` (LOW), `wakeup.list` (READ), surface `shade`.
- Redis : aucune nouvelle clé propre ; le verrou de tour passe par
  `conv.turn(redis, "wakeup:{channel_id}")` ; le budget des réveils « de la
  shade » est celui des initiatives (`quota:guild:{gid}:shades_initiative:{jour}`,
  cooldowns `shades:init:cd:*`).
- Crochets : `shades_service._full_turn(initiative=obj)` lit `obj.note` et
  `obj.turn_kind` ; `cogs/shades.py::wakeup_loop` (30 s).
- i18n : `actions.wakeup.*.description`, `actions.reasons.wakeup_*`,
  `shades.wakeups.paused_staff`, `shades.wakeups.reasons.*`,
  `modules.shades.config.wakeups.*`, `modules.shades.errors.invalid_wakeups`.
- Pièges : `automod` exporte désormais à la demande (un `import automod`
  seul ne charge plus le moteur) ; `ShadesConfigView` est plein (40
  composants) ; un réveil n'exécute aucune écriture.
