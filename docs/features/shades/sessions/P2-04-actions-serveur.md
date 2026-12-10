# P2-04 — Actions serveur, épinglage, mentions de masse, annulation

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13), et les comptes rendus de P2-01
> et P2-03.
>
> Modèle : **Sonnet** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Suivre le **déroulé imposé** (§3 b) et lire la section
> « 10. Précisions » en fin de fichier si elle existe. En cas de blocage
> sérieux, s'arrêter et le signaler : la session sera reprise sur Opus.

## 1. Objectif

Une shade peut agir sur le serveur comme un membre du staff (salons, rôles,
permissions, épinglage) avec le Guard, le juge et la politique, mentionner
`@everyone` / `@here` / un rôle **seulement sur demande expresse** de
quelqu'un qui en a le droit, et **toute action réversible peut être annulée**.

## 2. Prérequis

P2-01 (et P2-03 pour les instantanés de config).

## 3. À lire

- **Plan** : §6.2 (risques), **§6.4 bis** (épingler), **§7.5** (traçabilité
  et annulation), **§10.2 bis** (mentions), RL-02, RL-09, RL-11, §8.8
  (pas d'épinglage dans un salon staff à la demande d'un non-staff), §12
  (`pins`).
- **Guides** : `docs/guides/DISCORD_PERMISSIONS.md` (**en entier** : où
  chaque droit est vérifié, `pin_messages` séparé de `manage_messages`,
  hiérarchie, 2FA, salons obfusqués), `docs/guides/ACTIONS.md`,
  `docs/features/LOGS.md`.
- **Code** : `utils/bot_permissions.py`, `actions/`, `shades/render.py`
  (mentions fixées par le code), `serverlogs/audit.py`.

## 4. Périmètre

**Inclus**
- Actions Discord : `channels.create|edit|delete` , `roles.create|edit|delete`,
  `roles.assign|remove`, `channels.set_permissions` (overwrites),
  `messages.pin|unpin` (`LOW`), avec risques conformes à §6.2 (`@everyone` et
  suppressions en masse = `CRITICAL`).
- Épinglage d'elle-même (`pins.on_own`, plafond par salon et par jour) et
  garde-fous de §6.4 bis (pas de lien / invitation sauf staff, automod
  passé, salon plein → elle propose au staff de trier).
- **Mentions de masse sur demande expresse** (§10.2 bis) : un paramètre
  explicite dans l'action d'envoi d'annonce, jamais dans une réponse
  ordinaire ; vérification **dans le salon cible** (permissions du demandeur
  calculées sur ce salon, comme Discord) : `@everyone` / `@here` exigent
  `mention_everyone` ; un rôle exige `mention_everyone`, sauf si le rôle est
  `mentionable` ; refus clair sinon ; `allowed_mentions`
  ouvert **pour ce seul message**.
- **Annulation** : champ `undo` des actions, `actions.undo(run_id)`, bouton
  « annuler » persistant dans les logs serveur
  (`moddy:shades:undo:<run_id>`), instantanés (rôle supprimé → recréé avec ses
  permissions ; config → restaurée).
- Raison dans le **journal d'audit Discord** pour chaque action.
- Clé de config `pins` + panneau.

**Exclus** : sanctions et modération (P2-05).

## 5. Travail détaillé

Chaque action déclare `member_perms`, `bot_perms`, `scope` exacts (relire
`DISCORD_PERMISSIONS.md` pour chacune), `targets` pour la hiérarchie, `undo`.
Le runner vérifie la hiérarchie du bot **et** du demandeur. Les suppressions
gardent un instantané suffisant pour recréer (nom, position, overwrites,
permissions) ; ce qui n'est pas recréable (messages d'un salon supprimé) est
dit clairement et classe l'action en `CRITICAL`. Désépingler d'elle-même :
seulement ce qu'elle a épinglé (tracé dans `action_runs`). La limite
d'épinglages par salon n'est **pas vérifiée** dans le plan (50 historiquement)
: lire l'erreur Discord plutôt que coder un chiffre.

## 6. Tests

Matrice droits / hiérarchie pour chaque action ; 2FA ; `Forbidden` après
pré-vérification ; épinglage (garde-fous, plafond, désépinglage limité) ;
mentions (refus sans droit, ouvert pour un seul message, jamais dans une
réponse ordinaire) ; annulation (rôle, salon, overwrites, config) et cas non
annulables ; vues persistantes.

## 7. Critères de « terminé »

- [ ] « Crée un salon #annonces-jeux dans la catégorie Jeux » fonctionne avec
      les bons contrôles ; « supprime tous les salons » passe par le juge et
      la confirmation.
- [ ] Aucune mention de masse possible sans demande expresse d'une personne
      qui en a le droit.
- [ ] Les actions réversibles s'annulent d'un clic.
- [ ] Tests verts.

## 8. Documentation

`docs/guides/ACTIONS.md` (annulation), `docs/features/LOGS.md`,
`docs/integration/SHADES_INTEGRATION.md`, `CLAUDE.md`, `PLAN.md` §6.4 bis,
§7.5, §10.2 bis si écart ; compte rendu + tableau.

## 9. Passation

Actions restantes à couvrir ; retours sur les risques réels observés.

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
- **Suppressions** : `CRITICAL` → confirmées par défaut (mode `critical`) ;
  ajouter `always_confirm=True` à ce qui n'est pas recréable. L'annulation
  (`undo`) reste à faire ici : `action_runs` a désormais `resolved_at`,
  `approved_by`, `confirmed_by` pour savoir qui a fait quoi.
- **Mentions de masse** : une mention `@everyone` demandée par un tiers est
  exactement le cas « cible venue d'un autre » : déclarer le paramètre dans
  `targets` pour qu'il passe par `guard.foreign_targets` (confirmation).

## 11. Précisions (ajoutées par P2-03)

- **Instantanés de config** : chaque `<module>.configure` / `set_state`
  réussi remplit `ActionResult.snapshot`, que le runner écrit dans
  `action_runs.snapshot` (JSONB ; vidé sur tout statut autre que `ok`, aussi
  après une reprise). Format (`modules/config_schema.snapshot`) :
  `{"version": 1, "kind": "module_config" | "module_state", "module": "<id>",
  "before": …, "after": …}` ; au-delà de 64 Ko, `{"too_large": true, ...}`
  sans contenu (pas d'annulation possible : le dire).
- **Restaurer** : `module_config` → `before` est la config **stockée** brute
  (avec `state`) ; `before: null` = module jamais configuré → supprimer la
  config (ou la remettre aux défauts). Passer par
  `ModuleManager.save_module_config` (recharge le module, `validate_config`
  décide) — jamais une écriture SQL directe. `module_state` → `before` /
  `after` sont des états (`active`…) : `set_module_state(before)`.
- **Vérifier avant d'annuler** : comparer la config actuelle à `after` ; si
  quelqu'un l'a modifiée depuis (`/config`, dashboard), refuser ou demander
  confirmation plutôt qu'écraser.
- **`ActionSpec.undo` est vide** sur les actions de config : c'est à P2-04 de
  le brancher (ou d'écrire un `undo` générique qui lit le snapshot).
- **Log** : `serverlogs.listeners.shades.log_module_configured(bot, guild, *,
  module_id, shade, requester_id, channel_id=None, changes=None)` — réutiliser
  pour tracer une annulation (lignes « champ: avant -> après »).
- **Choix restrictifs** déjà pris : PLAN §19 q24 (droits = `/config`,
  `auto_role` HIGH + toujours confirmé, textes modérés).
