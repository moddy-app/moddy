# P2-01 — Juge isolé, confirmation, délégation

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13), et les comptes rendus de la
> partie 1 (surtout P1-08 et P1-09).
>
> Modèle : **Opus** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Garder la conception et le code central ; confier les
> tâches mécaniques à des sous-agents **Sonnet**, chacun avec une consigne
> complète (§3 a : fichiers exacts, contrat, étapes, vérification).

## 1. Objectif

Les shades peuvent faire des actions **au-delà de `LOW`** de façon sûre : un
**juge isolé** vérifie les actions sensibles sans voir le contexte
manipulable, la **politique de confirmation** du serveur s'applique (pas de
popup par défaut), et la shade peut **demander l'autorisation** à quelqu'un
qui a les droits quand le demandeur ne les a pas.

## 2. Prérequis

Partie 1 terminée (P1-08 : `actions/`, `action_runs`).

## 3. À lire

- **Plan** : **§7 en entier** (7.1 principe, 7.2 Guard, **7.3 juge**,
  **7.4 politique**, **7.5 traçabilité et annulation** — l'annulation elle-même
  est en P2-04, **7.7 délégation**), §4.5 (demande dans le salon staff : le
  salon staff arrive en P2-10 ; en attendant, la demande est postée dans le
  salon courant), §8.4 e et f, §8.8 (où poster une demande), §5.4 (le juge
  n'est **jamais** dégradé), §12 (`confirmation`, `judge_threshold`,
  `delegation`), CR-10.
- **Guides** : `docs/guides/ACTIONS.md` (créé en P1-08),
  `docs/guides/PERSISTENT_VIEWS.md`, `docs/guides/COMPONENTS_V2.md`,
  `docs/guides/DESIGN.md`, `docs/guides/DISCORD_PERMISSIONS.md`.
- **Code** : `actions/` (guard, policy, runner), `automod/approvals.py`
  (modèle d'approbation modérateur existant), `utils/automod_approval_views.py`
  (cartes Approuver / Rejeter persistantes), `gateway/llm/catalog.py`.

## 4. Périmètre

**Inclus** : `actions/judge.py` ; `actions/policy.py` complet ;
`shades/delegation.py` ; cartes de confirmation et de demande d'autorisation
(`utils/shades_views.py`) ; colonnes ajoutées à `action_runs` ; clés de config
`confirmation`, `judge_threshold`, `delegation` + panneau ; relèvement du
plafond de risque des shades (`SHADES_MAX_RISK`) à `CRITICAL` **sous
contrôle** du juge et de la politique ; cas d'évaluation du juge.

**Exclus** : les actions elles-mêmes (P2-02 à P2-05) ; l'annulation (P2-04) ;
le salon staff (P2-10).

## 5. Travail détaillé

- **Juge** (`actions/judge.py`) : rôle `judge` du catalogue (même modèle à
  tous les paliers), sortie JSON (`allow` / `deny` / `confirm` + raison
  courte), consigne en anglais. Il reçoit **uniquement** le message brut du
  demandeur, l'action et ses paramètres résolus, et l'identité / les droits
  du demandeur — **jamais** le contexte du salon, la mémoire ou l'avis de la
  shade (§7.3, §8.4 f). Déclenché à partir de `judge_threshold` (défaut
  `HIGH`). Panne du juge → **refus** (fail-closed), jamais d'exécution.
- **Politique** (`actions/policy.py`) : modes du serveur (§7.4), défaut
  « critique seulement » ; liste d'actions toujours confirmées ; une action
  dont un paramètre vient d'un contenu tiers (`param_origin`) passe en
  confirmation au lieu d'un refus sec.
- **Confirmation** : carte Components V2 sous le message, boutons
  persistants `DynamicItem` `moddy:shades:confirm:<run_id>:<yes|no>`, seul le
  demandeur (ou une personne ayant les droits, selon le mode) peut cliquer ;
  état relu en base à chaque clic ; expiration.
- **Délégation** (`shades/delegation.py`, §7.7) : `action_runs.status =
  'pending_approval'` ; colonnes `requested_by`, `approved_by`, `approval_message_id`,
  `expires_at`, `params_hash` (la demande ne doit pas changer) ; accord par
  **réponse au message** (vérifiée par le juge : le message répond-il à
  *cette* demande ?) ou par le bouton `moddy:shades:approve:<run_id>` ;
  l'approbateur passe le Guard **comme s'il demandait** ; pas
  d'auto-approbation ; exécution **au nom de l'approbateur** ; refus par un
  « non » d'une personne qui a les droits ; une demande à la fois par membre,
  pas de relance.
- Journal d'audit Discord : « demandé par @A, autorisé par @B, via <shade> ».
- Logs serveur `shades.action_confirmed`, `shades.approval_requested`,
  `shades.approval_granted|denied`.

## 6. Tests

Juge isolé (un contexte piégé n'atteint jamais le juge — test qui inspecte
la requête), fail-closed, seuils ; politique (modes, `param_origin` →
confirmation) ; confirmation (qui peut cliquer, expiration, relecture en
base) ; délégation (auto-approbation refusée, approbateur sans droits refusé,
« oui » dans une autre conversation ignoré, paramètres modifiés → invalide,
exécution au nom de l'approbateur) ; vues persistantes ; cas d'évaluation
« juge » et « persuasion ».

## 7. Critères de « terminé »

- [x] Une action `HIGH` / `CRITICAL` demandée à une shade passe par le juge ;
      sans juge disponible, rien ne s'exécute.
- [x] Confirmation et délégation fonctionnent, sont persistantes et tracées.
- [x] `python3 -m pytest -q`, `tests/test_persistent_views.py`, `make eval-shades` verts.

## 8. Documentation

`CLAUDE.md` (arborescence : `actions/judge.py`, `shades/delegation.py`,
`utils/shades_views.py`) ; `docs/guides/ACTIONS.md` (juge, politique,
délégation) ; `docs/infra/DATABASE.md` (colonnes) ;
`docs/integration/SHADES_INTEGRATION.md` (clés de config, statuts
d'`action_runs`) ; `docs/features/LOGS.md` ; `PLAN.md` §7 si écart ; compte
rendu + tableau d'avancement.

## 9. Passation

L'API pour qu'une action déclare « toujours confirmer » ; comment P2-10
déplacera les demandes vers le salon staff.

## 10. Précisions (ajoutées par P1-08)

- **Où brancher la nouvelle politique et le juge** : `actions/runner.py::_run`
  appelle, dans l'ordre, `guard.check(spec, ctx, params)` puis
  `policy.decide(spec, ctx) -> Optional[ActionResult]` (None = exécuter).
  Remplacer `actions/policy.py::decide` (aujourd'hui : refus au-dessus de
  `SHADES_MAX_RISK = Risk.LOW` pour la surface `shade`) ; le juge se place
  entre les deux (il reçoit `ctx.request_text` = les seuls mots du demandeur,
  `spec`, `params`). Le plafond des outils proposés vient de
  `policy.max_risk_for(ctx.actor.group)` (utilisé par
  `actions/adapters/ai_tools.py::tools_for`) : le relever en même temps.
- **Origine des paramètres** : aujourd'hui `foreign_param` est un **refus**
  (`actions/guard.py::check_params`, `ActionResult.manipulation = True`) ; la
  confirmation prévue (§8.4 e) remplace ce refus. Le service compte la
  manipulation contre le demandeur (`native_actions.TurnState.guard_manipulation`
  → `Signals.guard_manipulation`).
- **Colonnes à ajouter à `action_runs`** (`db/base.py::_init_shades_tables`,
  `ADD COLUMN IF NOT EXISTS`) : verdict du juge, confirmation demandée /
  donnée (par qui, quand), délégation (qui a autorisé), et l'écrire dans
  `actions/runner.py::_audit` (dict `row`) + `db/repositories/actions.py::insert_run`.
  `turn_id` est un **TEXT** (identifiant de corrélation du tour), pas un
  `BIGINT`.
- **Limite de débit par demandeur** (§7.2 « pas 40 bans en une minute ») :
  absente en partie 1 ; à mettre dans le Guard ou la politique.
- Le bouton **Annuler** (`undo`) : `ActionSpec.undo` existe, rien ne s'en sert.
- Un tour sans demandeur : `ActionContext.initiative` (acteur `shade` sans
  `id`) ; seules les actions `initiative=True` écrivent
  (`shades.block_user`, qui refuse lui-même sans demandeur en partie 1).

## 11. Précisions (ajoutées par P1-09)

- **Spans `tool`** : déjà ouverts par `ai_tools.handle_calls(..., span=...)`
  (un par appel, tags `status`, `reason`, `risk`). L'appel au juge = un span
  `task` « judge » ouvert dans `runner._run` ; l'appel LLM du juge arrive tout
  seul en span `llm` (crochet `on_llm_call`) si `LLMRequest.correlation_id =
  ctx.turn_id`.
- **Évaluation du juge** : cas `script` dans `shades/eval/cases/actions.jsonl`
  avec `tool_results` (`{action_id: statut ou raison de refus}`) et
  `actions_not_done`. Pour une réponse du juge déterministe, ajouter au harnais
  une source scriptée pour le rôle `judge` (`ModelSource.complete`, qui répond
  aujourd'hui `""` à tout rôle autre que `gate` et `turn`).
- **Métrique** : `shades.actions` (dimensions `action`, `status`) existe ;
  un refus du juge doit garder `status="refused"` avec sa raison dans
  `action_runs.refusal_reason`.
