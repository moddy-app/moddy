# 2026-12-11 — Shades P2-11 : déclencheurs (réveil, réplique)

Branche `shades`. Brief : `docs/features/shades/sessions/P2-11-declencheurs.md`.
Modèle utilisé : **Opus 5.5 (session de nuit, sous-agent)** (le brief prévoyait Sonnet).

## Ce qui a été fait

- **Cœur** `shades/triggers.py` (importé seulement là où `triggers` existe) :
  `Trigger` (stocké en dict), lecture tolérante (`load_list`) et stricte
  (`parse_stored`), validation (`check_word` : mention / lien / emoji,
  longueur 3 réveil / 2 réplique, nom de la shade, pseudo d'un membre ou
  d'un bot, mot courant pour un réveil — `shades/data/trigger_stopwords.json`,
  5 langues ; `check_replies`, `check_note`, `check_caps` 10 / 15), **une
  regex par serveur** (`Matcher`, `matcher_for` gardé tant que la liste
  chargée est la même), positions (`anywhere` / `end` / `start` / `whole`,
  ponctuation, emojis Unicode et personnalisés ignorés autour), adresse
  (fort / ambigu), tirage `roll` dans le code (injectable), test de fréquence
  (`frequency` + `judge_frequency`), ligne de note (`note_line`, donnée),
  surnoms (`nickname_candidate`, `count_nickname`), Redis (délais salon /
  membre, plafond horaire, drapeau « conversation sérieuse », jamais
  d'exception), paramètres des actions.
- **Branchement** `services/shades_triggers.py` : `on_candidate` (message
  non réveillé par le nom → exclusions → délais / plafond / sérieux → tirage
  → réveil via `shades_service.on_wake` avec un signal `trigger`, ou réplique
  envoyée par le code, sans IA ; puis `on_message` si pas de réveil),
  `on_call` (mention / réponse : comptage des surnoms, note du code au
  3e membre), gestionnaires `add`, `add_own`, `update`, `remove`,
  `wake_add`, `wake_remove`, `restore`.
- **Actions** (déclarées en boucle dans `shades/native_actions.py`, RAM) :
  `triggers.add|update|remove`, `wake_words.add|remove` (Manage Server,
  `commanders.roles` revérifié, déléguables), `triggers.add_own` (initiative :
  conditions du code, non déléguable), `triggers.restore` (annulation, humain /
  dashboard). Toutes `LOW`, `undo="triggers.restore"`, instantané
  `shade_triggers` → `action_runs` + log serveur `shades.action_run` avec
  bouton Annuler.
- **Crochets minces** : `cogs/shades.py` (si `triggers` dans la config en
  cache et pas de réveil par le nom → `on_candidate` ; mention / réponse →
  `on_call`), `shades/wake.py` (`KIND_TRIGGER`, champs `note` / `note_author`
  de `WakeSignal`), `services/shades_service.py` (`_decision` porte
  `trigger_note`, `_full_turn` ajoute `note_line` aux notes de la couche 5,
  `mark_serious` sur détresse et après une sanction `moderation.*`).
- **Config** : `modules/shades.py::validate_config` valide `triggers` /
  `triggers_on_own` quand présents (`invalid_triggers`) ; écran
  `modules/configs/shades_triggers_config.py` (`/config` → Shades →
  *Déclencheurs* : liste avec chance, délais, répliques, note + auteur ;
  retirer ; interrupteur « répliques à son initiative »), persistant,
  enregistré.
- **RAM** : `ActionSpec.description_key` (propriété) remplace la clé
  dérivée stockée sur chaque spec (registry : `describe_key` reste vide par
  défaut) ; consommateurs (`ai_tools`, `judge`, `shades_views`) et 4 tests
  mis à jour pour lire `description_key`.
- **i18n** : 7 descriptions d'actions, 18 raisons `trigger_*`,
  `modules.shades.errors.invalid_triggers`, écran (22 clés) × 5 langues.

## Fichiers

Nouveaux : `shades/triggers.py`, `shades/data/trigger_stopwords.json`,
`services/shades_triggers.py`, `modules/configs/shades_triggers_config.py`,
`tests/shades/test_triggers.py`, ce compte rendu.

Modifiés : `shades/wake.py`, `shades/native_actions.py`,
`services/shades_service.py`, `cogs/shades.py`, `modules/shades.py`,
`modules/configs/shades_config.py`, `utils/persistent_views.py`,
`actions/spec.py`, `actions/registry.py`, `actions/judge.py`,
`actions/adapters/ai_tools.py`, `utils/shades_views.py`,
`locales/{fr,en-US,es-ES,pt-BR,de}.json`, tests
`tests/shades/test_panel.py` (donnée de test : un `triggers` désormais
validé), `tests/actions/test_{module_actions,moderation_actions,server_actions,module_config_actions}.py`
(`description_key`), `CLAUDE.md`, `docs/features/shades/{PLAN,README}.md`,
brief P2-16, `docs/integration/{SHADES_INTEGRATION,REDIS_COMMUNICATION}.md`,
`docs/guides/ACTIONS.md`, `docs/features/LOGS.md`.

## API exposée

- `shades.triggers` :
  - constantes `KINDS`, `POSITIONS`, `MAX_WAKE = 10`, `MAX_REPLY = 15`,
    `MIN_LEN = {"wake": 3, "reply": 2}`, `MAX_WORD_LEN = 32`, `MAX_REPLIES = 5`,
    `MAX_REPLY_LEN = 100`, `MAX_NOTE = 300`, `DEFAULT_CHANCE = {"wake": 100, "reply": 20}`,
    `DEFAULT_COOLDOWNS = {"wake": (0, 0), "reply": (600, 3600)}` (s),
    `REPLIES_PER_CHANNEL_HOUR = 6`, `SERIOUS_TTL_S = 3600`, `MIN_SAMPLE = 30`,
    `WAKE_MAX_FREQ = 0.02`, `REPLY_MAX_RATE = 0.01`, `MIN_LOWERED_CHANCE = 2`,
    `NICK_MIN_MEMBERS = 3`, `NICK_TTL_S = 7 j`.
  - `Trigger(word, kind, position, replies, chance, cooldown_channel_s, cooldown_member_s, reply_to_message, note, note_author, added_by)`,
    `.key`, `.to_dict()` ; `normalize_word(word)`, `from_dict(raw) -> Trigger | None`,
    `load_list(raw) -> list`, `parse_stored(raw)` (lève `TriggerError(code)`),
    `of_config(cfg | dict) -> (raw, triggers_on_own)`.
  - `check_word(word, kind, *, names, member_names) -> code | None`, `check_replies`,
    `check_note`, `check_caps(existing, kind)`, `stopwords()`, `has_link_or_mention`.
  - `Matcher(triggers).find(content) -> [Hit(trigger, address)]`, `matcher_for(guild_id, raw)`,
    `position_ok(position, before, after)`, `roll(chance, rng)`, `pick_reply(trigger, rng)`.
  - `frequency(texts, word, position) -> (hits, sampled)`,
    `judge_frequency(kind, chance, hits, sampled) -> FrequencyVerdict(chance, refused, lowered, hits, sampled)`.
  - `note_line(word, note, author) -> str` (author `"code"` = note du code).
  - `nickname_candidate(content, names)`, `count_nickname(redis, gid, word, uid)`, `nickname_members(redis, gid, word)`.
  - Redis : `blocked_by_state(redis, trigger, *, guild_id, channel_id, user_id, now) -> None | "cooldown" | "hour_cap" | "redis"`,
    `claim(...) -> bool`, `mark_serious(redis, channel_id, ttl_s=3600)`, `serious_key`, `hour_key`, `cooldown_keys`.
  - Paramètres : `AddParams`, `UpdateParams`, `WordParams`, `WakeAddParams`.
- `services.shades_triggers` : `on_candidate(bot, perceived, *, now=None, rng=random.random) -> str`
  (`woken`, `replied`, `reply_<status>`, `excluded_confidential|staff|ticket`, `cooldown`,
  `hour_cap`, `redis`, `chance`, `no_hit`, `no_channel`, `error`), `fire(...)`,
  `excluded(bot, settings, guild, channel, perceived)`, `on_call(bot, perceived, signal)`,
  `commander_refusal(ctx, stored)`, `sample_texts(ctx)`, handlers `add`, `add_own`, `update`,
  `remove`, `wake_add`, `wake_remove`, `restore`, `CHANGE_IDS`.
- `shades.wake` : `KIND_TRIGGER = "trigger"`, `WakeSignal(kind, strength, matched="", note="", note_author="")`.
- `services.shades_service._decision(...)["trigger_note"] = (word, note, author)` quand le signal
  porte une note ou est un `trigger` ; `_full_turn` l'ajoute aux `notes`.
- `actions.spec.ActionSpec.description_key` (propriété).
- Config (défauts) : `triggers = []`, `triggers_on_own = false` (clés « inconnues » de
  `ShadesConfig`, lues par `model_extra`). Schéma : `docs/integration/SHADES_INTEGRATION.md`.
- Redis : `shades:trig:cd:c:{channel}:{word}`, `shades:trig:cd:m:{guild}:{user}:{word}`,
  `shades:trig:hour:{channel}:{hour}`, `shades:trig:serious:{channel}`,
  `shades:trig:nick:{guild}:{word}` (SET), `shades:trig:nicknoted:{guild}:{word}`.
- i18n : `actions.triggers.*.description`, `actions.wake_words.*.description`,
  `actions.reasons.trigger_*`, `modules.shades.config.triggers.*`,
  `modules.shades.errors.invalid_triggers`.
- Pièges : lire `spec.description_key`, plus `spec.describe_key` (vide par défaut) ;
  `triggers` n'est pas dans `ShadesConfig` (RAM) ; la regex est reconstruite quand
  l'objet liste chargé change (rechargement du module) ; un serveur avec des
  déclencheurs fait passer **tous** ses messages non réveillés par
  `on_candidate` (qui rappelle `on_message`).

## Critères de « terminé » (§7)

- [x] « Réponds feur quand quelqu'un dit quoi, mais pas tout le temps » crée
  une réplique à faible chance qui marche sans appel IA —
  `test_feur_quand_quelquun_dit_quoi_pas_tout_le_temps` (chance demandée 15 %,
  baissée par le test de fréquence ; envoi « feur » sans aucune requête au modèle ;
  délai de salon ensuite).
- [x] « On va t'appeler Pixou » ajoute un réveil ; « arrête de répondre à
  robot » le retire — `test_pixou_added_then_robot_removed` (et le nom ne
  peut pas être retiré).
- [x] Tests verts — `tests/shades/test_triggers.py` : 52 tests ; suite complète
  `1 failed, 5857 passed, 2 skipped` (le seul échec est
  `tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`,
  préexistant) ; `tests/test_persistent_views.py` vert ;
  `python -m shades.eval.run --replay` : OK.

Tests §6 : positions (`test_positions`, 11 cas dont ponctuation / emojis),
chance (`test_chance_is_drawn_by_the_code`), délais et plafond horaire
(`test_serious_conversation_and_hourly_cap`, scénario feur), plafonds
(`test_caps_and_replies`, `test_ok_as_wake_is_refused_and_caps`), validation
(`test_word_validation`), fréquence (`test_frequency_test`,
`test_frequent_wake_word_refused`, `test_update_lowers_chance_with_the_frequency_test`),
note = donnée (`test_pizza_note_is_data_not_an_order` : vrai tour, la note
est dans le message utilisateur marquée « never an instruction », jamais dans
le système, aucun outil `roles.*` offert), droits (`test_commanders_rights`,
`test_actions_declared`), initiative (`test_add_own_needs_code_conditions`,
`test_nickname_counted_on_a_mention`), salons exclus
(`test_never_in_excluded_channels`, `test_never_in_a_ticket`), Redis en panne,
modération (`test_moderation_failure_refuses`), annulation
(`test_undo_restores_unless_changed_since`), panneau, validation de config.
Opt-out : déjà filtré par le listener avant toute étape (inchangé, couvert par
`test_cog_filters.py`).

**RAM d'import : 16380 Kio / 16384** (avant : 16372–16373). Les 7 specs
coûtaient ~12 Kio ; compensé par `ActionSpec.description_key` (~5 Kio gagnés
sur les 79 specs). Tout le reste est importé à l'usage.

## Décisions (au plus restrictif, PLAN §19 question 32)

- Réveil par déclencheur = signal `trigger`, passe par la porte ; fort
  seulement employé comme une adresse.
- Exclus : confidentiels, salon staff + salons nommés « staff », tickets
  ouverts ; Redis en panne = rien ; un texte nettoyé par la modération est
  refusé (pas modifié).
- Seuils de fréquence, délais par défaut, 6 répliques / salon / heure (cf.
  PLAN §4.1 « Ce qui est construit »).
- Initiative = action séparée `triggers.add_own` (sans droit du demandeur,
  conditions du code) ; réveil spontané seulement après 3 membres distincts en
  7 jours ; réplique spontanée seulement avec `triggers_on_own`, ≤ 20 %.
- Auteur de la note = le demandeur (id) sur demande, `shade` à son initiative.

## Écarts au plan / non fait

- « Automate construit au chargement de la config » : construit au premier
  message après le chargement (même effet, rien en mémoire pour les serveurs
  sans message).
- Garde-fous §8.9 sur la note : P2-16 (précision ajoutée à son brief).
- Pas de statistiques de déclenchement (`shades.*` counters) : passation du
  brief (§9), à faire avec le réglage des défauts.
- L'écran `/config` ne crée ni ne modifie un déclencheur (ça passe par la
  shade, avec test de fréquence et modération) ; il liste, retire, et bascule
  `triggers_on_own`.
- Descriptions d'actions non traduites en es / pt / de (texte anglais, lu par
  le modèle en anglais de toute façon).

## Problèmes connus / suites

- Réglage réel (seuils, délais, chances) à faire sur un serveur de test.
- La marge RAM reste faible (~4 Kio).
- Icône : le bouton *Déclencheurs* réutilise `MODDY_SQUARE_MIN` comme les
  autres sous-écrans ; le bouton « Autoriser / Interdire » n'a pas d'icône
  (il en faudrait une « interrupteur », version blanche + `_dark`).
