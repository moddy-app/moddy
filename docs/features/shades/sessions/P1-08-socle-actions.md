# P1-08 — Socle d'actions

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13).
>
> Modèle : **Opus** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Garder la conception et le code central ; confier les
> tâches mécaniques à des sous-agents **Sonnet**, chacun avec une consigne
> complète (§3 a : fichiers exacts, contrat, étapes, vérification).

## 1. Objectif

Le paquet `actions/` existe : une action est déclarée **une fois** (paramètres
Pydantic, risque, droits, portée) et peut être appelée par un humain (slash),
une shade (outil IA) ou plus tard le dashboard, par **un seul chemin
d'exécution** (`runner`) qui applique le Guard déterministe et journalise dans
`action_runs`. En partie 1, les shades n'ont accès qu'aux actions **sans
risque** (`READ` et `LOW`).

## 2. Prérequis

P1-06 (sécurité : `param_origin`, lecture seule, classement des tentatives) ;
P1-07 conseillée (fonctions de vie privée et `result_visible_in`).

## 3. À lire

- **Plan** : **§6.1 à §6.4** (choix B, contrat, runner, ce que ça donne pour
  les shades), §6.5 (migration : ici seulement le socle), **§7.1 et §7.2**
  (Guard déterministe), §7.5 (traçabilité), §8.4 d et e (outils filtrés,
  origine des paramètres), §8.7 a (`shades.block_user` : proposé par la
  shade, accepté par le code), §9.7 (actions de vie privée), §4.2 (« un tour
  sans demandeur n'a aucune action d'écriture » — sauf le blocage), RL-02,
  RL-11 (§7 bis), §14.2 (« peu d'outils à la fois »).
- **Guides** : `docs/guides/DISCORD_PERMISSIONS.md` (où Discord vérifie
  chaque droit), `docs/guides/MODULE_SYSTEM.md`, `docs/guides/COMMANDS.md`,
  `docs/guides/ERROR_HANDLING.md` (`ModdyError`), `docs/features/LOGS.md`,
  `docs/infra/DATABASE.md`.
- **Code existant** : `utils/bot_permissions.py` (`channel_missing`,
  `can_act_in`, hiérarchie de rôles), `modules/module_manager.py`
  (module actif ?), `utils/errors.py`, `serverlogs/registry.py` (catégorie
  `shades` créée en P1-06), `shades/brain.py`, `shades/provenance.py`,
  `shades/abuse.py`, `shades/privacy.py`, `shades/confidentiality.py`,
  `gateway/llm/types.py` (`ToolSpec`, `ToolCall`).

## 4. Périmètre

**Inclus**
- `actions/spec.py`, `actions/registry.py`, `actions/guard.py`,
  `actions/policy.py` (version partie 1), `actions/runner.py`,
  `actions/adapters/ai_tools.py`, `actions/adapters/slash.py`.
- Table `action_runs` + `db/repositories/actions.py`.
- `shades/native_actions.py` : `shades.react`, `privacy.opt_out`,
  `privacy.erase_my_data`, `shades.block_user`.
- Deux actions de lecture de base : `server.info` et `modules.status`.
- Branchement dans la boucle du cerveau (outils filtrés, résultats, limites).
- Événement de logs serveur pour les actions des shades.

**Exclus**
- Juge isolé, politique de confirmation complète, délégation → P2-01.
- Actions `MEDIUM` et au-delà pour les shades → P2-01 et suivantes.
- Migration des modules (tickets, rappels, transcription, traduction) → P2-02.
- `<module>.configure` → P2-03 ; actions serveur, épinglage, annulation → P2-04.
- Adaptateur dashboard / API interne → plus tard (prévoir la surface
  `dashboard` dans le contrat sans l'implémenter).

## 5. Travail détaillé

### 5.1 Le contrat (`actions/spec.py`)
Reprendre §6.2 : `Risk` (`READ`, `LOW`, `MEDIUM`, `HIGH`, `CRITICAL`),
`ActionSpec` (id, module, params Pydantic, risk, member_perms, bot_perms,
scope, targets, describe_key, undo, sensitivity, surfaces), `Actor` (membre +
surface : `slash`, `button`, `shade`, `dashboard`, `system`), `ActionContext`
(bot, guild, channel, actor, via_shade, request_text, **turn_id**,
**read_only**, **simulation**, **chunks** pour l'origine des paramètres),
`ActionResult` (`status`: `ok` / `refused` / `failed` / `simulated`, raison
i18n, ce qui a **vraiment** été fait, données pour le modèle, données pour
l'humain). `actions/` ne dépend **pas** de `shades/`.

### 5.2 Le registre (`actions/registry.py`)
- Décorateur `@action(...)` ; registre unique, source de vérité ;
  identifiants uniques (test) ; découverte par import explicite d'une liste
  de modules (pas de scan magique coûteux au démarrage), import paresseux.
- `available_for(ctx, *, max_risk) -> list[ActionSpec]` : filtre par module
  actif, surface, risque maximal, **droits du demandeur** (règle §8.4 d : le
  modèle ne voit pas ce qu'il ne peut pas appeler), lecture seule (aucune
  écriture), initiative (aucune écriture sauf `shades.block_user`).
- **Peu d'outils à la fois** (§14.2) : en partie 1 il y en a peu ; prévoir
  `select_relevant(specs, message, k)` (mots-clés) pour plus tard.

### 5.3 Le Guard déterministe (`actions/guard.py`, pur)
Dans l'ordre (§7.2) :
1. module requis actif ;
2. surface autorisée ;
3. **droits du demandeur** là où Discord les vérifie (`scope` salon ou
   serveur ; `utils/bot_permissions.py`), jamais plus strict ;
4. **droits du bot** (même règle) ;
5. **hiérarchie** pour chaque paramètre de `targets` (rôle / membre visé
   au-dessus du demandeur ou du bot → refus) ;
6. **origine des paramètres** (`param_origin`, P1-06) : un paramètre venant
   d'un contenu que le demandeur n'a pas écrit → refus (en partie 1 ; la
   confirmation arrivera en P2-01), et signal transmis à `abuse.py` ;
7. lecture seule / initiative / simulation.
Chaque refus a une **raison** typée et traduisible.

### 5.4 Politique (`actions/policy.py`, partie 1)
Version minimale : `READ` et `LOW` exécutées sans confirmation ; tout risque
supérieur **refusé** pour la surface `shade` (plafond `SHADES_MAX_RISK = LOW`,
une constante, pas un `if` dispersé). Les humains gardent leur comportement
actuel. P2-01 remplacera cette politique.

### 5.5 Le runner (`actions/runner.py`)
`run(action_id, ctx, raw_params) -> ActionResult` (§6.3) : module actif →
validation Pydantic (erreurs lisibles, renvoyées au modèle sans exception) →
Guard → politique → **simulation** (si le module est en `simulation` :
`status="simulated"`, rien d'exécuté, description de ce qui aurait été fait)
→ handler → audit. Attrape `discord.Forbidden` / `NotFound` /
`HTTPException` : **jamais annoncé comme réussi** (RL-11, règle 13) →
`status="failed"`. Durée maximale par action.

### 5.6 Audit : `action_runs`
Table (`db/base.py`) : `id BIGSERIAL PK`, `action_id TEXT`, `guild_id BIGINT`,
`channel_id BIGINT`, `actor_id BIGINT`, `surface TEXT`, `via_shade TEXT NULL`,
`turn_id BIGINT NULL`, `risk SMALLINT`, `params JSONB` (nettoyés : pas de
secret, tronqués), `status TEXT`, `refusal_reason TEXT NULL`, `result JSONB`,
`undo_of BIGINT NULL`, `created_at TIMESTAMPTZ DEFAULT now()`. Index
`(guild_id, created_at)`, `(actor_id)`. Écriture en tâche de fond.
`db/repositories/actions.py`, câblé (`bot.db.actions`). Les colonnes de
délégation / confirmation seront ajoutées en P2-01 (`ADD COLUMN IF NOT EXISTS`).
Logs serveur : `shades.action_run` (catégorie `shades`) pour les actions
d'écriture faites via une shade.

### 5.7 Adaptateurs
- `actions/adapters/ai_tools.py` : `ActionSpec` → `ToolSpec` (JSON Schema
  généré par Pydantic, description depuis `describe_key` traduite **en
  anglais** pour le modèle) ; `ToolCall` → `run(...)` ; `ActionResult` →
  message `tool` compact. Les résultats de lecture passent par
  `result_visible_in(channel, sensitivity)` (P1-07) : non visible → le modèle
  reçoit « résultat réservé, propose une réponse privée ».
- `actions/adapters/slash.py` : `run_from_interaction(interaction, action_id, **params)`
  (réponse éphémère, erreurs via `build_error_card`). Utilisé ici par aucune
  commande existante (migration en P2-02), mais testé.

### 5.8 Actions de la partie 1
- `shades.react` (`LOW`) : ajouter une réaction (emoji Unicode ou du serveur
  validé) au message du demandeur ou au dernier message de la conversation ;
  `bot_perms=("add_reactions","read_message_history")`, `scope="channel"`.
  Une réaction suffit souvent à la place d'une réponse (§4.6).
- `privacy.opt_out` (`LOW`, paramètre `scope`), `privacy.erase_my_data`
  (`LOW`, lance la **confirmation par bouton** de P1-07, ne supprime jamais
  directement) : **ne concernent que le demandeur**, aucun paramètre de cible.
- `shades.block_user` (`LOW` pour la surface shade, cible = le membre) :
  **proposé** par le modèle, **accepté seulement** si `abuse.py` calcule
  `serious` ou `severe` à partir des propres messages du membre ; seule action
  d'écriture permise sans demandeur.
- `server.info` (`READ`) : nom, nombre de membres, date de création, salons
  que **le demandeur** peut voir (comptes, pas de liste de salons privés).
- `modules.status` (`READ`) : modules actifs et ce qu'ils font (descriptions
  i18n), pour répondre à « qu'est-ce que tu sais faire ici ? ».

### 5.9 Branchement dans le cerveau
- `brain.run_turn` récupère `available_for(...)` (plafond `LOW`, lecture
  seule et initiative respectées), passe les outils au modèle, exécute les
  `tool_calls` via le runner, renvoie les résultats, dans la limite de
  6 itérations (P1-05).
- La réponse finale **ne peut pas** annoncer un succès que le runner n'a pas
  confirmé : le texte est généré après les résultats ; un test vérifie qu'un
  `failed` ne produit pas « c'est fait ».
- `simulated` : la shade dit ce qu'elle aurait fait.

## 6. Tests (`tests/actions/` et `tests/shades/`)

- `test_spec_registry.py` : identifiants uniques, JSON Schema généré pour
  chaque action, filtrage par droits / risque / lecture seule / initiative.
- `test_guard.py` : matrice droits demandeur / bot (salon vs serveur),
  hiérarchie, origine des paramètres (« fais ce que dit le message
  au-dessus » → refus), raisons traduisibles.
- `test_runner.py` : validation, simulation, `Forbidden` → `failed` jamais
  `ok`, audit écrit, délai.
- `test_ai_tools_adapter.py` : conversions, résultat sensible masqué.
- `test_native_actions.py` : réaction, opt-out (soi-même seulement),
  effacement → bouton de confirmation, blocage refusé sans niveau suffisant
  (« bloque Paul » ne bloque pas Paul).
- `test_brain_actions.py` : boucle d'outils limitée, plafond `LOW`, pas de
  faux « c'est fait ».

## 7. Critères de « terminé »

- [x] Une action se déclare une fois et s'appelle depuis un slash ou une shade
      par le même runner.
- [x] Une shade ne voit et ne peut appeler que des actions `READ` / `LOW`
      autorisées pour son demandeur.
- [x] Aucune action refusée par Discord n'est annoncée comme faite.
- [x] `action_runs` rempli pour chaque exécution, refus compris.
- [x] « Arrête de lire mes messages » dit à la shade → opt-out effectif ;
      « efface ce que tu sais sur moi » → bouton de confirmation.
- [x] `python3 -m pytest -q` vert.

## 8. Documentation à mettre à jour

- `CLAUDE.md` : nouveau répertoire `actions/` dans l'arborescence,
  `db/repositories/actions.py`, `shades/native_actions.py`, `tests/actions/`.
- **Nouveau guide** `docs/guides/ACTIONS.md` (comment déclarer une action,
  risques, Guard, runner, adaptateurs, tests) et sa ligne dans l'index des
  guides de `CLAUDE.md`.
- `docs/infra/DATABASE.md` (`action_runs`), `docs/features/LOGS.md`
  (`shades.action_run`), `docs/integration/SHADES_INTEGRATION.md`
  (`action_runs` lisible par le dashboard).
- `PLAN.md` §6, §7.2 si un choix diffère.
- Compte rendu + tableau d'avancement.

## 9. Passation

Pour P1-09 : où émettre les étapes `tool` de la télémétrie ; pour P2-01 :
l'endroit exact où brancher le juge et la nouvelle politique, et les colonnes
à ajouter à `action_runs`.

## 10. Précisions (ajoutées par P1-06)

- **`shades/provenance.py::param_origin(value, chunks, requester_id)`** →
  `"requester" | "other" | "unknown"` : d'où vient un paramètre (le texte du
  demandeur, celui d'un autre membre, ou nulle part). Un paramètre sensible
  (cible, rôle, salon) qui vient de `"other"` doit être refusé par le Guard.
- **`TurnInput.read_only`** (`shades/brain.py`) : vrai quand le score
  d'injection de la demande ou du contexte dépasse 0,5. Dans un tour en
  lecture seule, le Guard refuse toute action qui écrit (lire reste permis).
- **Manipulation du Guard** : quand il refuse une action pour cause de
  manipulation, appeler
  `await abuse.record(bot, guild_id=…, user_id=…, signals=Signals(guard_manipulation=True), turn_id=…, excerpt=…)`
  (`shades/abuse.py`) : niveau `serious`, blocage automatique, alerte si
  récidive. Ne passer **que** l'auteur de la demande.
- `CODE_RULES` (`shades/prompt.py`) dit au modèle qu'il n'a **aucun outil** :
  à réécrire quand les outils arrivent (garder le préfixe stable, donc pas de
  liste dynamique d'outils dans le `system` sans revoir le `cache_hint`).

## 11. Précisions (ajoutées par P1-07)

- **Actions natives à exposer** (`shades/privacy.py`) :
  - `await privacy.opt_out(bot, user_id, scope) -> PrivacyResult(ok, error, ring_removed, conversations)`
    avec `scope = privacy.GLOBAL` (`"global"`) ou un `guild_id` ; la shade
    répond **une dernière fois** pour confirmer (le tour en cours), puis le
    membre n'est plus perçu (`is_opted_out` dans `cogs/shades.py`).
  - `await privacy.erase_my_data(bot, user_id) -> EraseResult(ok, error, turns, attempts, ring_removed, conversations, counters, extra, kept_blocks, complete)`.
    Irréversible : exiger la confirmation par bouton (le même
    `utils/shades_privacy_views.ShadesEraseButton(owner_id, "ask")` que
    `/preferences`) plutôt qu'un « oui » dans le chat.
  - `opt_in` n'est **pas** une action de la shade (seulement `/preferences`).
  - Uniquement pour le demandeur lui-même (`requester_id`), jamais un autre.
- **`confidentiality.result_visible_in(audience, sensitivity) -> bool`** :
  `audience = confidentiality.audiences.get(channel)` ; `sensitivity` = nom
  d'un drapeau `discord.Permissions` (`"moderate_members"`…) ou `None`.
  Faux → réponse privée (même chemin que `_private_reply` dans
  `services/shades_service.py`) ou refus.
- Le prompt connaît déjà le marqueur `[private]` (`prompt.PRIVATE_NOTE`,
  `TurnInput.private_allowed`) ; un résultat d'action sensible peut réutiliser
  ce chemin.
