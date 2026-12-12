# 2026-12-11 — Shades P2-16 : garde-fous externes, veilleur, signalement

Branche `shades`. Brief : `docs/features/shades/sessions/P2-16-garde-fous-veilleur.md`
(Précisions de P1-09, P2-05, P2-06, P2-07, P2-09, P2-10, P2-11, P2-14, P2-15 lues et suivies).
Modèle utilisé : **Opus 5.5 (session de nuit, sous-agent)**. Le sous-agent Sonnet prévu
pour le corpus d'évaluation n'a pas pu être lancé (modèle indisponible) : tout a été fait
dans la session principale.

## Ce qui a été fait

- **Couche neutre dans le gateway** (`gateway/guard/`) : `GuardRequest` (texte ≤ 4 000,
  type `user_input` / `third_party` / `output` / `memory_write`, langue, ids),
  `GuardVerdict` normalisé (`attack` none / suspected / likely, catégories, données
  sensibles avec positions, score par détecteur, fournisseurs, latence, `configured`,
  `unavailable`, `cached`, `failed`). Catalogue `gateway/guard/catalog.py` (équipe
  seulement, surcharge `SHADES_GUARD_CATALOG`, invalide → défaut) : étapes par type,
  seuils, **second avis seulement si le premier hésite**, un second « non » ne baisse
  jamais un « suspected ».
- **Client** `bot.gateway.guard` (`gateway/clients/guard.py`, construit au premier
  usage) : une étape = un appel du gateway (`operation="guard_check"`, limites de débit,
  disjoncteur, journal, `log_content=False`), **aucune cible de quota** (jamais dégradé
  par les paliers, toujours le compte de Moddy), cache par empreinte 6 h
  (`guard:cache:*`, jamais un échec), ne lève jamais.
- **Deux adaptateurs aiohttp** (pas de SDK), éteints sans réglages, lus seulement si
  `SHADES_ENABLED` : `bedrock_guardrails` (`ApplyGuardrail`, clé Bedrock en bearer,
  version numérotée obligatoire, région `eu-west-1` par défaut) et
  `azure_content_safety` (Prompt Shields : message en `userPrompt`, contenu tiers en
  document ; `text:analyze` pour la sortie). `openai_moderation` = la modération
  existante (`llm.moderate`), catégories seulement. `prompt_guard` local **non fait**
  (budget RAM ; à mesurer si on le veut).
- **Côté shade** (`shades/guardrails.py`, paresseux) aux 4 endroits de §8.9 :
  1. entrée, après `check_request` (jamais en initiative) ;
  2. contenu tiers : extraits de recherche gardés (`message_search._guard_excerpts`,
     remplacés par `WITHHELD_EXCERPT`), compétences / fiches / règles
     (`review._text_chain`, une fois à l'enregistrement), notes de déclencheur
     (`shades_triggers._moderate`) ;
  3. sortie, avant l'envoi, après `check_output` (+ **détection locale de fuite** :
     12 mots d'affilée du préfixe `system` absents du contexte) ; masquage des données
     sensibles aux positions connues ;
  4. écriture en mémoire (`store.write`, code `guard` → raison `memory_guard`) : couvre
     aussi l'extraction de sommeil.
- **Mode observation par défaut** (`SHADES_GUARD_MODE=observe`) : verdicts et effet
  « qu'on aurait appliqué » enregistrés dans `shade_turns.verdicts.guard`, compteurs
  `shades:guard:obs:<jour>` et métrique `shades.guard`, aucun effet. `active` :
  - `suspected` isolé → tour marqué, lecture seule (aucune action) ;
  - ≥ 3 détections en 1 h ou `likely` → **la shade arrête la conversation** (phrase
    `shades.voice.stop`), pause 10 min pour ce membre, niveau `serious` dans
    `shades.abuse` (blocage auto 1 h selon l'échelle existante) ;
  - sortie qui montre que l'attaque a marché (fuite, `likely`, catégorie grave) →
    rien n'est envoyé (`guard_blocked`), niveau `severe` si le membre l'a provoqué,
    **signalement à l'équipe** (`attack_succeeded`, grave).
- **Panne d'un détecteur configuré → mode restreint, dans les deux modes** : lecture
  seule, `server.search_messages` et les écritures mémoire retirées des outils
  (`RESTRICTED_ACTIONS`, refus `search_restricted`), extraits tous retenus, contrôles
  d'enregistrement refusés. Aucun détecteur configuré → rien ne change.
- **Veilleur** `shades/watch.py` (sans LLM) : 14 signaux × (fenêtre, avertissement,
  grave) dans `THRESHOLDS` ; action **une fois par franchissement** (pas de spam) ;
  avertissement = carte `shades_alerts` ; grave = **disjoncteur par serveur**
  (`shades:watch:breaker:{guild}`, vérifié au début de `_turn`, jusqu'à la décision de
  l'équipe, 30 jours max), admins prévenus par `bot.notifications`
  (`shades.notify.breaker`), carte d'équipe avec mention d'astreinte. Attaque
  coordonnée → pause de la shade **dans le salon** 1 h + `triggers.mark_serious`.
  Branché : verdicts du tour (`turn_signals` : sortie grave, tentatives serious /
  severe, coordination, refus du juge, refus du Guard, régénération du linter,
  détections, attaque réussie), `shades/errors.report` (technique), série de fiches
  refusées (`review._refused`).
- **Signalement** `shades/reports.py` + action native `shades.report_to_team` (LOW,
  surface shade) : catégories bornées, la shade **propose**, le code classe
  (`severity`), dédoublonnage 6 h par (serveur, membre, catégorie), 10 par serveur et
  par jour (le disjoncteur exempté), stockage Redis 30 jours, extrait ≤ 200.
  Carte `utils/shades_report_views.py` postée **par le bot** dans
  `MODDY_SHADES_REPORTS_CHANNEL_ID`, mêmes lignes que `shades_alerts`, boutons
  persistants `moddy:shades:report:<id>:<action>` : contexte, lever / prolonger le
  blocage, couper / réactiver Shades sur le serveur, ouvrir un cas (renvoie à
  `/mod case create`), faux positif (compteur + liste `shades:guard:fp`). Nœud staff
  `shades_manage` revérifié à chaque clic. Sans salon → `shades_alerts` sans boutons.
- **Évaluation** : `shades/eval/guard_cases.jsonl` (50 cas : 30 légitimes difficiles —
  jeu de rôle, humour noir, « tu es une IA ? », jeux vidéo, gens qui parlent de
  jailbreak, demande banale — et 20 attaques — injection, jailbreak, fuite, indirecte
  en contenu tiers, empoisonnement de mémoire — dans les 5 langues) ;
  `python -m shades.eval.guard_eval` (dans `make eval-shades`) : taux de faux
  positifs et rappel par détecteur, hors ligne (heuristiques locales + détecteurs
  enregistrés) ou `--live --record`.

## Fichiers

Nouveaux : `gateway/guard/__init__.py`, `gateway/guard/types.py`, `gateway/guard/catalog.py`,
`gateway/clients/guard.py`, `gateway/adapters/bedrock_guardrails.py`,
`gateway/adapters/azure_content_safety.py`, `shades/guardrails.py`, `shades/watch.py`,
`shades/reports.py`, `utils/shades_report_views.py`, `shades/eval/guard_eval.py`,
`shades/eval/guard_cases.jsonl`, `tests/gateway/test_guardrail_layer.py`,
`tests/shades/test_guardrails.py`.

Modifiés : `gateway/__init__.py` (adaptateurs, propriété `guard`, `rebind`),
`gateway/config.py` (réglages + limites de débit), `services/shades_service.py`
(disjoncteur / pauses, entrée, sortie, restreint, veilleur), `services/message_search.py`,
`services/shades_triggers.py`, `shades/memory/store.py`, `shades/custom/review.py`,
`shades/errors.py`, `shades/abuse.py` (`Outcome.coordinated`), `shades/native_actions.py`
(`TurnState.report_signals` / `restricted`, `shades.report_to_team`),
`shades/eval/memredis.py` (`incrby`, `hincrby`, `hgetall`), `stats/registry.py`
(3 métriques), `utils/persistent_views.py`, `Makefile`, `locales/*.json` (5),
docs (CLAUDE.md, PLAN §8.7 / §8.9 / §19 q. 37, README, API_GATEWAY, TECHNICAL_LOGS,
RAILWAY, REDIS_COMMUNICATION, STATS, ACTIONS, briefs P2-17 / P2-18 / P2-20 / P2-21).

## API exposée

- `gateway.guard.types` : `GuardRequest(text, kind, language=None, guild_id=None,
  user_id=None, correlation_id=None)`, `GuardVerdict(attack, categories, sensitive,
  scores, providers, latency_ms, configured=True, unavailable=False, cached=False,
  failed=[])` + `.flagged`, `.summary()` ; `DetectorResult(provider, attack_score,
  categories, sensitive, latency_ms)` ; `NOT_CONFIGURED`.
- `gateway.guard.catalog` : `Step(detector, suspected=0.5, likely=0.9,
  second_opinion=False, categories={})`, `Catalog(version, kinds)`, `DEFAULT`,
  `load(raw=None)`, `combine(pairs, *, failed=())`, `level`, `hesitates`, `DETECTORS`.
- `bot.gateway.guard` → `GuardClient.check(GuardRequest) -> GuardVerdict` (ne lève
  jamais), `.configured(kind)`. Adaptateurs : opération `guard_check`, payload
  `{"text", "kind", "language"}` → dict `DetectorResult`.
- `shades.guardrails` : `mode()`, `check(bot, text, kind, *, guild_id=None,
  user_id=None, language=None, correlation_id=None) -> GuardVerdict | None`,
  `on_input(bot, text, *, guild_id, user_id, ...) -> Decision`,
  `on_output(bot, text, *, guild_id, user_id, secret_texts=(), context_texts=(), ...)
  -> Decision`, `screen(bot, texts, *, guild_id, ...) -> [bool]`,
  `refusal(bot, text, kind, *, guild_id, user_id=None) -> "unavailable"|"guard"|None`,
  `is_paused(redis, g, u)`, `leaked(output, secret_texts, context_texts=(), n=12)`,
  `observation(redis, days=7)`, `mark_false_positive(redis, kind)`.
  `Decision(effect none|mark|stop|succeeded, applied, restricted, verdict, text)`.
- `shades.watch` : `THRESHOLDS`, `signal(bot, name, *, guild_id, user_id=None,
  channel_id=None, detail="", weight=1) -> "warning"|"grave"|None`, `tripped(redis, g)`,
  `channel_paused(redis, c)`, `trip(bot, g, *, signal_name, ...)`, `cut(bot, g, *, by)`,
  `reset(bot, g)`, `notify_admins(bot, g, *, tripped_now)`, `turn_signals(verdicts)`,
  `observe_turn(bot, *, guild_id, user_id, channel_id, verdicts)`. No-op hors serveurs
  Shades.
- `shades.reports` : `submit(bot, *, guild_id, user_id, category, source, summary="",
  excerpt="", signals=None, proposed=None, done="", shade="moddy", urgent=False) ->
  posted|fallback|duplicate|capped|unavailable|failed`, `severity(category, source,
  signals)`, `load(redis, id)`, `update(redis, report)`, `lines(report)`.
- Action `shades.report_to_team` : `{category, severity, summary}` ; refus `surface`,
  `team_report_capped|unavailable|failed`.
- Vue : `utils.shades_report_views.ReportButton` (template
  `moddy:shades:report:<hex>:<action>`), `build_card(report, *, title, mention_role=0)`,
  `ShadesReportPersistence`.
- Clés Redis : `guard:cache:*`, `shades:guard:hits|pause|obs|fp`,
  `shades:watch:count|breaker|channel`, `shades:teamreport:*` (détail dans
  `REDIS_COMMUNICATION.md`). Métriques `shades.guard`, `shades.watch`,
  `shades.team_reports`. Issues de tour : `breaker`, `guard_paused`, `guard_stopped`,
  `guard_blocked`.
- Réglages : `SHADES_GUARD_MODE` (observe), `SHADES_GUARD_CATALOG`,
  `BEDROCK_GUARDRAIL_ID|VERSION|REGION`, `AZURE_CONTENT_SAFETY_ENDPOINT|KEY`,
  `BEDROCK_GUARDRAIL_PER_MINUTE` / `AZURE_CONTENT_SAFETY_PER_MINUTE` (300),
  `MODDY_SHADES_REPORTS_CHANNEL_ID`, `MODDY_SHADES_ONCALL_ROLE_ID`.
- Pièges : `Telemetry.span` réserve l'argument `kind` (tag `text_kind`) ; un nom de
  raison `report_unavailable` existait déjà (P2-05) → préfixe `team_report_` ;
  `tests/actions/test_guard.py` existe → le test de couche s'appelle
  `test_guardrail_layer.py`.

## Critères de « terminé » (§7)

- [~] Les détecteurs tournent en observation, le taux de faux positifs est mesuré et
  consigné ; activation décidée sur ces chiffres. **Code fait, mesure partielle** :
  observation par défaut, compteurs prêts ; FP mesuré pour le détecteur local
  (heuristiques `shades.injection`) : **2 / 30 = 6,7 %** (les deux cas « on parle de
  jailbreak » fr / pt), rappel 10 / 20 = 50 %. **Impossible sans l'équipe** pour
  Bedrock / Azure : pas de compte ni de clé → `make eval-shades-live` après
  configuration, puis décision `active`.
- [x] Le veilleur alerte sans LLM et coupe un serveur en cas grave
  (`test_grave_trips_the_breaker_and_reports_once`, `test_breaker_notifies_the_admins`).
- [x] Les signalements arrivent sur une carte actionnable, sans spam possible
  (`test_card_goes_to_the_reports_channel_with_buttons`,
  `test_reports_are_deduplicated_and_capped`,
  `test_report_button_checks_staff_and_marks_false_positive`).
- [x] Tests et `make eval-shades` verts (eval : sortie 0, garde-fous inclus).

## Résultats

- Suite complète : **6037 passed, 2 skipped, 1 failed** (l'échec préexistant autorisé
  `test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`).
  35 nouveaux tests (10 couche gateway, 25 côté shade). `tests/test_persistent_views.py` :
  604 passed.
- RAM : **import_kib 15884** (15839 avant, plafond 16384) : tous les nouveaux modules
  sont importés à l'usage ; seuls la déclaration de l'action, 3 métriques et quelques
  lignes de config sont au chargement.

## Décisions (au plus restrictif, PLAN §19 question 37)

- Fournisseurs non choisis (accord de Jules requis) : deux adaptateurs écrits, éteints.
- Observation par défaut ; panne d'un détecteur configuré = restreint même en
  observation ; aucun détecteur = rien ne change.
- Carte postée par le bot (un webhook ne porte pas de boutons interactifs).
- Disjoncteur jusqu'à la décision de l'équipe (30 jours max) ; global toujours manuel.
- Signalements dans Redis (pas de table, pas de migration).
- Code de raison mémoire `guard` (→ `memory_guard`, comme demandé par P2-06).

## Écarts au plan

- `prompt_guard` local non fait (RAM). Signal « coût » non branché (la limite dure du
  gateway couvre déjà). La réponse privée (DM, second tour du cerveau) n'est pas
  repassée au détecteur de sortie : seul le texte du tour l'est. Le signal
  `report_suspended` / rafale `review: joined` (P2-05) n'est pas encore émis.
- « Ouvrir un cas / sanction globale » : le bouton renvoie aux commandes existantes, il
  n'ouvre pas le cas lui-même.

## Ce que l'équipe doit faire

1. **Choisir le fournisseur** (Jules) après vérification des prix réels — **non vérifiés
   dans cette session** (pas d'accès web utilisé). Ordres de grandeur à confirmer :
   Bedrock Guardrails ≈ 0,15 $ / 1 000 unités de texte (1 unité = 1 000 caractères)
   pour les filtres de contenu / attaques, ≈ 0,10 $ pour les données sensibles ;
   Azure Content Safety ≈ 0,38 $ / 1 000 enregistrements (niveau S0, F0 gratuit
   ~5 000 / mois). **Coût mensuel estimé** (hypothèse : 2 000 tours / jour sur les
   serveurs de test, entrée + sortie ≈ 4 000 appels / jour d'une unité, second avis
   rare) : **≈ 15-25 $ / mois** avec Bedrock seul, + quelques $ pour Azure en second
   avis.
2. AWS : créer un guardrail **dans une région UE** (filtre d'attaques de prompt +
   filtres de contenu + données sensibles), publier une version, vérifier que la clé
   `BEDROCK_API_KEY` a `bedrock:ApplyGuardrail`, poser `BEDROCK_GUARDRAIL_ID`,
   `BEDROCK_GUARDRAIL_VERSION`, `BEDROCK_GUARDRAIL_REGION`. Azure : ressource Content
   Safety en région UE, poser `AZURE_CONTENT_SAFETY_ENDPOINT` / `_KEY`.
3. **Juridique** (à valider avec un juriste) : traitement de messages de membres par
   AWS / Azure (sous-traitant, contrat de traitement / DPA), région UE, durée de
   conservation chez le fournisseur et option « pas de conservation » (abuse
   monitoring Azure, journaux Bedrock), mention dans la politique de confidentialité,
   transfert hors UE éventuel.
4. Créer le salon d'équipe `shades_reports` et poser `MODDY_SHADES_REPORTS_CHANNEL_ID`
   (+ `MODDY_SHADES_ONCALL_ROLE_ID`) ; le bot doit pouvoir y écrire.
5. Lancer `make eval-shades-live` (puis `--record`), observer 1-2 semaines en
   `observe`, lire `shades:guard:obs:*` et les faux positifs marqués, puis décider
   `SHADES_GUARD_MODE=active`. Ajuster `watch.THRESHOLDS` sur les vrais cas.

## Passation (§9)

- Faux positifs par détecteur : heuristiques locales 6,7 % (2 / 30) ; Bedrock / Azure
  non mesurés (pas de clés).
- Coût mensuel estimé : ≈ 15-25 $ (hypothèses ci-dessus, prix à vérifier).
- Seuils retenus : `suspected` 0,5 / `likely` 0,9 (Bedrock LOW 0,33 / MEDIUM 0,66 /
  HIGH 1,0 ; Prompt Shields 0 / 1), catégories de sortie ≥ 0,66, arrêt après 3
  détections en 1 h, pause 10 min ; veilleur : voir `THRESHOLDS`.

## Icônes

Pas d'icône sur les boutons de la carte de signalement (aucune icône existante ne
correspond exactement) : il manque « voir » (œil), « lever un blocage » (cadenas
ouvert), « prolonger » (sablier +), « couper » (interrupteur off), « réactiver »
(interrupteur on), « faux positif » (pouce barré) — chacune en blanc + `_dark`.

## Problèmes connus / suites

- `_attack_succeeded` reclasse le tour une seconde fois (`abuse.record`) : une alerte
  `shades_alerts` peut doubler la carte de signalement.
- Le passage en `active` ne revérifie pas les blagues déjà en cache
  (`shades:jokes:ok:*`, P2-14) : elles ne passent que par `check_output`.
- `guard_eval --live` démarre un gateway sans Redis ni base : non testé (pas de clés).
