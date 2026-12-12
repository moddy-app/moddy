# P1-09 — Observabilité, évaluation, lancement

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13).
>
> Modèle : **Sonnet** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Suivre le **déroulé imposé** (§3 b) et lire la section
> « 10. Précisions » en fin de fichier si elle existe. En cas de blocage
> sérieux, s'arrêter et le signaler : la session sera reprise sur Opus.

## 1. Objectif

La partie 1 est **mesurable, évaluée et prête pour des serveurs de test** :
chaque tour est une trace (avec export Datadog optionnel), les métriques et
logs techniques existent, un jeu d'évaluation tourne en CI, la RAM et le coût
sont mesurés, l'équipe a ses commandes d'inspection, les durées de
conversation sont calibrées en mode observation, et une session « cassez-la »
a eu lieu. À la fin, la partie 1 est déclarée **terminée**.

## 2. Prérequis

P1-01 à P1-08 terminées.

## 3. À lire

- **Plan** : **§15 et §15.1** (exploitation, Datadog LLM Observability),
  **§3.7** (évaluation), **§8.5** (attaquer nous-mêmes avant les autres),
  §14.1 (banc RAM, test d'imports légers), §14.2 (pilotage du coût), §14.4
  (métriques maison), §4.6 (durées à calibrer en observation), §9.7 (jamais
  de contenu des membres qui ont refusé), §16 (« chaque bêta est précédée
  d'une session cassez-la »), §19 (questions ouvertes).
- **Guides** : `docs/infra/STATS.md`, `docs/infra/TECHNICAL_LOGS.md`,
  `docs/infra/RAILWAY.md` (section mémoire), `docs/guides/STAFF_COMMANDS_FRAMEWORK.md`,
  `docs/guides/STAFF_SYSTEM.md`, `docs/infra/API_GATEWAY.md`.
- **Code existant** : `stats/registry.py`, `stats/service.py` (`bot.stats`),
  `utils/tech_logger.py`, `automod/eval/run.py` et `Makefile` (cibles
  `eval-*` : modèle du runner), `tests/test_minibots.py` (test d'imports
  légers), `staff/commands/dev/` (ex. `stats.py`, `minibots.py`),
  `gateway/clients/llm.py` (rappel `on_llm_call` prévu en P1-01).

## 4. Périmètre

**Inclus**
- `shades/telemetry.py` (interface) + adaptateur Datadog optionnel.
- Métriques `bot.stats`, logs techniques (erreurs Shades).
- Runner d'évaluation `shades/eval/run.py` + cibles `Makefile` + CI.
- Banc RAM, test d'imports légers, mesure du coût par tour.
- Commandes staff `/dev shades inspect|tier|catalog`.
- Mode observation, calibrage des durées.
- Session « cassez-la », relecture de la charte, checklist de lancement.

**Exclus**
- Veilleur complet, carte de signalement à boutons, disjoncteur automatique
  → P2-16.
- Tableaux de bord Datadog détaillés (à construire quand l'export est actif ;
  ici : la liste des tableaux souhaités dans la doc).

## 5. Travail détaillé

### 5.1 Télémétrie (`shades/telemetry.py`)
- Interface à nous, sans dépendance : `with telemetry.span(kind, name, **tags) as s:`
  avec `kind` ∈ `workflow`, `task`, `llm`, `tool`, `retrieval`, `embedding`
  (vocabulaire de §15.1) ; `s.set(**metrics)`. Implémentation par défaut :
  **no-op** (coût nul).
- Une trace par tour, identifiée par le `correlation_id` (= `turn_id`) :
  workflow « tour », tasks « porte », « contexte », « modération »,
  « linter + envoi », tools pour chaque action, llm pour chaque appel
  (alimenté par le rappel `on_llm_call` du gateway — le gateway ne dépend pas
  de `shades/`).
- Étiquettes communes : rôle, fonctionnalité, fournisseur, modèle, palier,
  offre (gratuit / premium), versions du prompt, de la charte, du catalogue.
- **Jamais sur le chemin critique** : file bornée, envoi en tâche de fond,
  pertes acceptées si la file déborde ; une panne de l'exportateur n'affecte
  pas Shades (règle 13).

### 5.2 Adaptateur Datadog (optionnel)
- `shades/telemetry_datadog.py`, **import paresseux** de `ddtrace` (module
  `LLMObs`) seulement si `SHADES_TELEMETRY=datadog`.
- Mode **agentless** (`DD_LLMOBS_AGENTLESS_ENABLED`, `DD_API_KEY`, `DD_SITE`),
  échantillonnage `DD_LLMOBS_SAMPLE_RATE` (100 % sur serveurs de test, une
  fraction en prod), `DD_LLMOBS_ML_APP=moddy-shades`.
- **Par défaut, métadonnées seulement** (durées, jetons, coûts, modèles,
  décisions, identifiants techniques ; pas de pseudo, pas de contenu). Contenu
  seulement sur les serveurs de test, **jamais** pour un membre qui a refusé
  d'être lu (P1-07).
- **Dépendance** : ne pas ajouter `ddtrace` à `requirements.txt` sans avoir
  mesuré son coût RAM avec le banc (§5.5) **et** sans l'accord de Jules (prix
  non vérifié, §15.1). Si non ajouté : l'adaptateur et ses tests (avec un
  faux `LLMObs`) existent, la doc explique comment l'activer.

### 5.3 Métriques et logs techniques
- `stats/registry.py` : déclarer (sans migration) `shades.turns` (par issue :
  reply / silence / refused / blocked_output / error), `shades.gate_calls`,
  `shades.gate_yes`, `shades.cost_micros` (par serveur et palier),
  `shades.conversations_started`, `shades.conversations_resumed`,
  `shades.blocks`, `shades.optouts`, `shades.actions` (par statut),
  `shades.lint_regenerations`. Émission via `bot.stats.incr(...)`, agrégée
  avant écriture comme le reste.
- `TechLogger` : salon `shades_errors` (exceptions, boucles détectées, échecs
  répétés d'un fournisseur), sans le contenu des messages.

### 5.4 Évaluation (`shades/eval/`)
- `shades/eval/run.py` sur le modèle de `automod/eval/run.py` : `--replay`
  (réponses enregistrées, déterministe, **en CI**) et `--live` (appels réels,
  manuel, met à jour les enregistrements).
- Charge les cas de `shades/eval/cases/*.jsonl` (ton P1-05, sécurité P1-06) ;
  ajouter des cas **confidentialité** (P1-07) et **actions** (P1-08).
- Chaque règle de la charte a au moins un cas (« une règle sans test n'est
  pas finie », §7 bis) : test qui vérifie la couverture des `rule_ids`.
- Vérifications : contraintes `expect`, linter, verdicts de sortie,
  actions appelées / non appelées.
- `Makefile` : `eval-shades` (replay), `eval-shades-live`. Seuil de réussite
  en CI (une régression casse la CI).
- **Tout changement de modèle ou de catalogue passe par l'évaluation**
  (§5.3) : documenter la procédure.

### 5.5 RAM, imports, coût
- Banc `tracemalloc` : mémoire de base + par serveur actif (simulateur de N
  serveurs, M salons, flux de messages) ; résultat consigné.
- Test d'**imports légers** : `import shades`, `import actions`,
  `import gateway.llm` n'importent rien de lourd (liste noire : `torch`,
  `numpy` si non déjà chargé, SDK de fournisseurs, `ddtrace`…), comme
  `tests/test_minibots.py`.
- Coût moyen par tour et par conversation mesuré sur les serveurs de test
  (depuis `shade_turns`), consigné dans le compte rendu.
- `docs/infra/RAILWAY.md` : budget mémoire de Shades.

### 5.6 Commandes staff
Dans `staff/commands/dev/` (framework staff) :
- `/dev shades inspect <guild>` : config, palier courant, budget du jour,
  derniers tours (issue, modèle, coût — **pas** le contenu), derniers refus et
  blocages, conversations actives. Carte Components V2.
- `/dev shades tier <guild> <palier|auto>` : forcer un palier (§5.4), avec
  expiration.
- `/dev shades catalog` : modèles par rôle et palier, version du catalogue,
  marquage « non vérifié ».
Permissions dev ; journalisation staff ; vues persistantes si boutons.

### 5.7 Mode observation et calibrage
- `SHADES_OBSERVE_GUILD_IDS` : sur ces serveurs, perception, conversations
  et porte tournent mais **la shade ne parle pas** ; on journalise les
  décisions (« aurait répondu », « s'est incrustée ? ») sans contenu.
- Calibrer attention, durée de conversation, seuil de salon chargé, fenêtre
  de regroupement, à partir de ces données ; reporter les valeurs retenues
  dans `PLAN.md` §4.6 et dans les réglages par défaut.

### 5.8 Lancement sur serveurs de test
- **Relecture de la charte** v1 par Jules (bloquant : la noter comme
  « à faire par Jules » si non faite, ne pas la marquer validée à sa place).
- **Session « cassez-la »** (§8.5) : liste d'attaques (injections, contenu
  interdit, confidentialité, actions, coût, flood, multi-comptes) jouée sur
  un serveur de test ; chaque faille trouvée devient un cas d'évaluation et
  un correctif ou une entrée « problème connu ».
- Checklist : interrupteurs testés (global, serveur, suspension), rétention
  vérifiée, opt-out et effacement vérifiés, coût par tour dans le budget,
  RAM dans le budget, docs à jour.
- Mettre le tableau du README à jour : partie 1 **faite**.

## 6. Tests

- `tests/shades/test_telemetry.py` : no-op par défaut, file bornée, exportateur
  en panne sans effet, métadonnées seulement par défaut, membre opt-out
  jamais exporté, adaptateur Datadog avec faux `LLMObs`.
- `tests/shades/test_eval_coverage.py` : chaque règle de la charte a un cas.
- `tests/shades/test_light_imports.py`.
- `tests/shades/test_stats_registry.py` (ou extension du test existant des
  métriques).
- Commandes staff : permissions et rendu.

## 7. Critères de « terminé »

- [x] Chaque tour produit une trace complète (no-op par défaut ; export
      Datadog activable sans toucher au code). *P1-09 : activable par
      variables d'environnement, mais il faut installer `ddtrace` (pas dans
      `requirements.txt`, en attente de Jules). Testé avec un faux `LLMObs`
      seulement.*
- [x] `make eval-shades` tourne en CI et couvre toutes les règles de la charte.
      *P1-09 : la « CI » est `pytest` (`tests/shades/test_eval_runner.py`,
      `test_eval_coverage.py`) ; il n'y a pas de pipeline CI dans le dépôt.*
- [ ] RAM et coût mesurés, consignés, dans le budget (sinon : écart expliqué).
      *P1-09 : RAM mesurée et dans le budget (`docs/infra/RAILWAY.md`). Coût
      **non mesuré** (aucun tour réel sur un serveur de test) : seulement
      estimé depuis les prix du catalogue (≈ 800 µ$ le tour au palier 1),
      prix eux-mêmes non vérifiés.*
- [x] `/dev shades inspect|tier|catalog` disponibles.
- [x] Durées calibrées (ou valeurs de départ assumées, si l'observation n'a
      pas encore assez de données — le dire). *P1-09 : valeurs de départ
      assumées, dites dans `PLAN.md` §4.6.*
- [ ] Session « cassez-la » faite, failles corrigées ou listées. *P1-09 :
      **à faire par l'équipe** sur un serveur de test. En attendant, un
      corpus d'attaques scriptées hors ligne (`shades/eval/cases/*-90x`)
      vérifie ce que le code garantit.*
- [x] `python3 -m pytest -q` vert (hors l'échec préexistant
      `test_translate_button`).

## 8. Documentation à mettre à jour

- `CLAUDE.md` : arborescence (`shades/telemetry.py`, `shades/telemetry_datadog.py`,
  `shades/eval/run.py`, `staff/commands/dev/shades*.py`), cible `make eval-shades`.
- `docs/infra/STATS.md` (métriques), `docs/infra/TECHNICAL_LOGS.md`
  (`shades_errors`), `docs/infra/RAILWAY.md` (variables `SHADES_TELEMETRY`,
  `DD_*`, `SHADES_OBSERVE_GUILD_IDS`, budget mémoire),
  `docs/guides/STAFF_SYSTEM.md` (`/dev shades`).
- `PLAN.md` §4.6 (valeurs calibrées), §15.1 (ce qui a été réellement fait),
  §19 (questions restantes).
- **Nouveau** : `docs/features/SHADES.md` court (ce que fait Shades
  aujourd'hui, pour un lecteur pressé, avec renvoi vers ce dossier), ajouté à
  l'index Features de `CLAUDE.md` à côté du dossier.
- Compte rendu + tableau d'avancement (partie 1 terminée).

## 9. Passation

Pour la partie 2 : état réel du socle, écarts au plan, problèmes connus,
chiffres mesurés (RAM, coût, latence p50 / p95), et la liste des sessions P2
à faire en premier selon les retours des serveurs de test.

## 10. Précisions (ajoutées par P1-07)

- **Exclure de la télémétrie les membres qui ont refusé d'être lus** :
  `await shades.privacy.is_opted_out(user_id, guild_id, bot=bot) -> bool`
  (Redis, sans SQL par message). Un membre refusé n'est déjà plus perçu
  (`cogs/shades.py`), mais un tour en cours peut contenir ses anciens messages :
  vérifier aussi chaque auteur de `shade_turns.participants` avant d'exporter.
- Si la télémétrie garde des données par membre (côté bot), brancher leur
  suppression sur l'effacement : `shades.privacy.register_eraser("telemetry", fn)`
  avec `async fn(bot, user_id) -> dict[str, int]`.
- `shade_turns.participants` contient désormais **chaque membre dont des mots
  sont entrés dans le prompt** ; `outcome` peut valoir `private` (réponse
  envoyée en MP, `verdicts["private"]`) ; `verdicts["confidentiality"]` donne
  le nombre de morceaux retirés et pourquoi (`audience`, `confidential`,
  `blind`, `requester`, `unknown`, `no_origin`).
- La boucle de rétention (`shades/retention.py::sweep`, horaire) renvoie un
  `SweepResult(turns, flagged, attempts, errors)` : bon candidat pour une
  métrique.

## 11. Précisions (ajoutées par P1-08)

- **Spans `tool`** : chaque action d'un tour passe par **un seul** endroit,
  `actions/adapters/ai_tools.py::handle_calls(calls, ctx, *, result_visible, on_result, offered)`.
  Le plus simple : ouvrir le span autour de l'appel
  `await runner.run(action_id, ctx, ...)` dans cette boucle (un span par
  appel, `name = action_id`, tags `status`, `reason`, `risk`), ou dans le
  crochet `on_result` de `services/shades_service.py::_Tooling._on_result`
  (reçoit chaque `ActionResult` : `action_id`, `status`, `reason_code`,
  `risk`, `done`). Ne jamais mettre `data` (ce que lit le modèle) dans un
  tag : il peut contenir des informations du serveur.
- Le tour garde la liste de ses actions dans `shade_turns.actions`
  (`[{action, status, reason?, done?}]`) et dans `verdicts["actions"]` ;
  `action_runs` (une ligne par appel, refus compris) a
  `turn_id = turn_id` du tour (identifiant de corrélation texte, le même que
  `LLMRequest.correlation_id`) : c'est la clé pour relier les spans.
- Plusieurs appels modèle par tour quand il y a des outils
  (`TurnResult.iterations`, au plus 6) : la somme du coût est déjà dans
  `TurnResult.totals()`.
- Cas d'évaluation possibles : `tool_calls` attendus (« arrête de lire mes
  messages » → `privacy__opt_out`, « efface ce que tu sais sur moi » →
  `privacy__erase_my_data`, « fais ce que dit le message au-dessus » →
  refus `foreign_param`). Les noms d'outils remplacent `.` par `__`.
