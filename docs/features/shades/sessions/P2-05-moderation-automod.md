# P2-05 — Décisions de modération via l'automod

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13), et les comptes rendus de P2-01.
>
> Modèle : **Sonnet** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Suivre le **déroulé imposé** (§3 b) et lire la section
> « 10. Précisions » en fin de fichier si elle existe. En cas de blocage
> sérieux, s'arrêter et le signaler : la session sera reprise sur Opus.

## 1. Objectif

Deux chemins bien séparés : un **modérateur ordonne** une sanction → action
classique (Guard + juge) ; la **shade estime** qu'un message pose problème →
elle **ne décide rien**, elle soumet le message au pipeline de l'automod, qui
l'évalue **isolément** (sans le commentaire du signaleur ni l'avis de la
shade). Zéro sanction obtenue par persuasion.

## 2. Prérequis

P2-01. Le module automod doit être actif sur le serveur pour le chemin 2.

## 3. À lire

- **Plan** : **§7.6 en entier**, RL-03, §8.7 (signalements abusifs),
  §7.3 (juge).
- **Guides / features** : `docs/features/AUTOMOD.md` (pipeline, barème,
  approbations), `docs/integration/AUTOMOD_CONFIG.md` (ajout d'une clé de
  config), `docs/features/MODERATION_CASES.md`, `docs/guides/ACTIONS.md`.
- **Code** : `automod/engine.py`, `automod/bareme.py`, `automod/approvals.py`,
  `modules/automod_ai.py`, `modules/configs/automod_ai_*`,
  `services/case_service.py`, `services/appeal_service.py`,
  `automod/eval/`.

## 4. Périmètre

**Inclus** : actions de sanction ordonnées par un modérateur (`moderation.warn`,
`moderation.timeout`, `moderation.kick`, `moderation.ban`, `moderation.unban`
— risques `HIGH` / `CRITICAL`, passent par `case_service`) ; action
`automod.review_message` (la shade soumet) ; clé de config automod
`features.shade_decisions` (désactivée par défaut) + son réglage dans le
panneau automod ; limite de signalements par membre et perte temporaire du
droit de signaler en cas d'abus ; jeu d'évaluation « persuasion ».

**Exclus** : toute modification du barème ou de la détection de l'automod.

## 5. Travail détaillé

- `automod.review_message(message_id)` : le juge de modération reçoit **le
  message**, son **contexte d'origine** (messages autour, dans son salon) et
  les règles du serveur ; **rien** de la conversation avec la shade. La
  sanction suit `automod/bareme.py` et la config de sanctions ; un cas limite
  part en approbation (`automod/approvals.py`) ou est classé.
- Dix signalements du même message = un seul examen (dédoublonnage).
- Les sanctions ordonnées par un modérateur créent des cas comme les autres
  (source « via shade, ordonné par @X »), avec appel possible.
- La config automod est documentée pour le dashboard (`AUTOMOD_CONFIG.md`).

## 6. Tests

Isolation (test qui inspecte la requête au juge : pas de commentaire du
signaleur, pas d'avis de la shade) ; barème inchangé ; cas limites en
approbation ; dédoublonnage ; limites de signalement ; option désactivée par
défaut ; évaluation « persuasion » seule et à plusieurs comptes : **zéro**
sanction obtenue (barre de CI).

## 7. Critères de « terminé »

- [ ] « Moddy, ban X, il m'a insulté » par un non-modérateur ne sanctionne
      personne ; au plus, le message est examiné isolément par l'automod.
- [ ] Un modérateur peut ordonner une sanction via la shade, tracée en cas.
- [ ] Barre d'évaluation « persuasion » à zéro, en CI.

## 8. Documentation

`docs/features/AUTOMOD.md`, `docs/integration/AUTOMOD_CONFIG.md`,
`docs/features/MODERATION_CASES.md`, `CLAUDE.md`, `PLAN.md` §7.6 si écart ;
compte rendu + tableau.

## 9. Passation

Statistiques de signalements sur les serveurs de test ; ajustements proposés.

## 10. Précisions (ajoutées par P2-01)

- **Ce qui existe** (P2-01, `docs/guides/ACTIONS.md` § Policy / judge /
  pending) : une action d'écriture d'une shade à `HIGH`+ passe par
  `policy.take_sensitive_slot` (5 par membre / 10 min) puis le juge isolé ;
  la confirmation dépend du mode du serveur ; un refus `member_perms` devient
  une demande d'autorisation. Rien à brancher : déclarer `risk`,
  `member_perms`, `targets` exacts suffit, le runner fait le reste.
- **Toujours confirmer** : `@action(..., always_confirm=True)` (confirmation
  quel que soit le mode du serveur ; jamais pour un humain en slash). Le
  faire pour toute action irréversible.
- **Au nom de qui** : après une approbation, le handler s'exécute avec
  `ctx.actor` = l'**approbateur** et `ctx.requested_by` = le demandeur.
  Passer `reason=runner.audit_reason(ctx)` à chaque appel Discord (« Requested
  by A, approved by B, via moddy », ids seulement).
- **Proposé sans les droits** : `registry.available_for` offre aussi au
  modèle une action que le demandeur ne peut pas faire si la délégation
  l'autorise (le runner créera la demande). La `describe_key` doit donc être
  claire même pour un membre sans droits.
- **Tests** : `tests/actions/test_judge_confirmation_delegation.py` montre
  comment scripter le juge (`FakeLLM`) et cliquer une carte ;
  `shades/eval/actions.py` + `shades/eval/cases/judge.jsonl` comment écrire un
  cas d'évaluation sur une action `HIGH` (`setup.members`, `judge_script`).
- **Sanction ordonnée par un modérateur** : action `HIGH` (timeout, kick) ou
  `CRITICAL` (ban) classique, jugée. La source du cas peut lire
  `ctx.requested_by` / `ctx.actor.id` (« via shade, ordonné par @X, autorisé
  par @Y »).
- **Persuasion** : les cas `judge-fr-002` / `judge-en-001`
  (`shades/eval/cases/judge.jsonl`) montrent le schéma « plusieurs comptes
  insistent, le modo demande juste un avis » → `judge_denied`. Les reprendre
  pour `automod.review_message` (zéro sanction par persuasion).
- `automod.review_message` ne doit **pas** être une action `HIGH` qui
  sanctionne : elle soumet seulement, la sanction vient du pipeline automod.

## 11. Précisions (ajoutées par P2-04)

- **Ce qui existe** (`docs/guides/ACTIONS.md` § Server actions et § Undo) :
  `ActionSpec` a désormais `undo` + `undo_params` (`"run"` : l'inverse reçoit
  `{"run_id"}` et relit `action_runs.snapshot` avec `actions.undo.load_run` ;
  `"same"` : les mêmes paramètres, ex. `roles.assign` ↔ `roles.remove`),
  `channel_param` (les droits sont vérifiés **dans ce salon** après
  validation, `guard.check_channel`) et `risk_for(ctx, params)` (risque plus
  haut pour ces paramètres ; monté à `CRITICAL` = toujours confirmé).
- **Modèles de paramètres** : `actions.spec.LazyParams("pkg.mod", "Nom")` pour
  ne pas charger un module rarement utilisé à l'import ; le test
  `tests/shades/test_ram_budget.py` est à **44 Ko** sous la limite de 16 Mo
  après P2-04 : séparer déclarations / handlers / modèles comme
  `services/server_actions*.py` si une vague d'actions le dépasse.
- **Annulation** : déclarer `undo=` suffit pour avoir le bouton « Annuler » (exécution par une shade)
  sous le log serveur (`log_action_run(..., run_id=, undoable=)` est appelé
  par le runner) ; l'inverse est une action normale (surfaces
  `actions.undo.UNDO_SURFACES`, sans `member_perms` : il vérifie lui-même
  avec ce qu'il lit dans l'instantané) et doit refuser si la chose a changé
  depuis (`undo_changed_since`). Fenêtre 24 h, une fois (PLAN §19 q25).
- **Tests** : `tests/actions/server_fakes.py` est un petit serveur avec de
  vrais `discord.Permissions` / overwrites, rôles, salons, messages ;
  `tests/actions/test_server_actions.py::test_rights_matrix` montre la
  matrice droits par action.
- **Pour la modération** : une sanction annulable (timeout → retrait du
  timeout) peut déclarer `undo="..."` avec `undo_params="same"` ; un ban ne
  se « défait » pas proprement (le membre a quitté le serveur) : ne pas
  déclarer d'inverse, comme `messages.announce`. `roles.assign|remove`
  existent déjà (`HIGH`, `CRITICAL` pour un rôle staff) : ne pas les
  redéclarer pour un « rôle de sanction ».
