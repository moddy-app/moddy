# P2-12 — Réveils programmés

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13), et les comptes rendus de P2-01
> (et P2-10 pour les heures calmes).
>
> Modèle : **Sonnet** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Suivre le **déroulé imposé** (§3 b) et lire la section
> « 10. Précisions » en fin de fichier si elle existe. En cas de blocage
> sérieux, s'arrêter et le signaler : la session sera reprise sur Opus.

## 1. Objectif

La shade peut se programmer un **réveil ponctuel ou répétitif** (dans 20 min,
à une date et une heure, tous les matins à 9 h, tous les vendredis, chaque
année le 12 mars…) avec un **texte** qui lui dit pourquoi ; la date et l'heure
sont **stockées en base** (UTC + fuseau + règle de répétition), et une seule
boucle légère les déclenche.

## 2. Prérequis

P2-01 (droits revérifiés à chaque déclenchement, politique). P2-10 conseillée
(heures calmes, budget des initiatives).

## 3. À lire

- **Plan** : **§4.2 bis en entier** (outils, ponctuel / répétitif, texte,
  fuseau et heure d'été et cas limites, table `shade_wakeups`, format
  `recurrence`, balayage `FOR UPDATE SKIP LOCKED`, bot arrêté au moment prévu,
  au réveil, pas d'autorisation en conserve, budget et heures calmes, limites,
  pause automatique, visibilité, différence avec `/reminder`), §8.4 (le texte
  est une donnée), §12 (`wakeups`), §14 bis.
- **Guides / code** : `cogs/bump_reminder.py` (sweeper de 30 s : modèle de
  boucle), `docs/features/BUMP_REMINDER.md`, `cogs/preferences.py` (fuseau du
  membre), `docs/infra/DATABASE.md`.

## 4. Périmètre

**Inclus** : `shades/recurrence.py` (pur, `zoneinfo`, aucune nouvelle
dépendance) ; table `shade_wakeups` ; `shades/wakeups.py` (création,
balayage, déclenchement) ; actions `wakeup.schedule|update|cancel|list` ;
tour de réveil (porte normale, texte et contexte depuis) ; pauses
automatiques ; liste dans `/config` ; clé `wakeups` (`enabled`, `max_pending`).

**Exclus** : rappels personnels (`/reminder`, action de P2-02).

## 5. Travail détaillé

- Fuseau : celui du demandeur (`/preferences`) sinon celui du serveur ; la
  shade **répète l'heure comprise** en cas de doute.
- Cas limites (31 du mois, 29 février, heure inexistante au passage à l'heure
  d'été) tranchés comme dans le plan, testés.
- Balayage : une boucle (`@tasks.loop`, itérations protégées), index partiel
  `status = 'active'` sur `next_fire_at`, `FOR UPDATE SKIP LOCKED`.
- Retard : ponctuel rattrapé si < 1 h (la shade le sait), sinon manqué ;
  répétitif ne rattrape pas.
- Droits **revérifiés à chaque déclenchement** ; demandeur sans droits ou
  parti → réveil répétitif en pause, staff prévenu (salon staff si P2-10, sinon
  logs serveur).
- Réveil demandé par quelqu'un qui en a le droit : se déclenche même en heures
  calmes ; réveil posé par la shade d'elle-même : compte comme une initiative.
- Limites : délai minimum 1 min, au plus une fois par heure pour un
  répétitif, horizon 1 an pour un ponctuel, plafonds par serveur et par salon.

## 6. Tests

`recurrence.py` (tous les cas limites, heure d'été dans les deux sens, fin
par date / nombre) ; balayage concurrent (un seul déclenchement) ; retard ;
pauses automatiques ; droits revérifiés ; heures calmes selon l'auteur ;
texte modéré et traité comme donnée ; actions et `/config`.

## 7. Critères de « terminé »

- [ ] « Tous les vendredis à 18 h, lance le sondage du week-end » crée un
      réveil qui se déclenche à 18 h heure locale, été comme hiver.
- [ ] Au redémarrage du bot, pas de rafale de réveils rattrapés.
- [ ] Tests verts.

## 8. Documentation

`CLAUDE.md` ; `docs/infra/DATABASE.md` ; `docs/integration/SHADES_INTEGRATION.md`
(table et format `recurrence`, pour le dashboard) ; `PLAN.md` §4.2 bis ;
compte rendu + tableau.

## 9. Passation

Le mécanisme de « tour déclenché sans message » réutilisable par P2-13.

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
- **Action au déclenchement** : le juge lit `ctx.request_text`. Un réveil
  qui exécute une action `HIGH`+ doit garder **le message d'origine du
  demandeur** et le repasser en `request_text` au déclenchement, sinon le
  juge refuse (`no requester message`). Revérifier les droits = repasser par
  `actions.runner.run` avec `ctx.actor` = le demandeur (le Guard refait tout).
- Pas de carte possible au déclenchement si personne n'est là : laisser
  `ctx.on_pending = None` ; une action qui demanderait confirmation est alors
  refusée (`confirmation_unavailable`), jamais exécutée.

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
- **Ping dans un réveil** : utiliser `messages.announce(ping=…)` ; le droit
  est vérifié dans le handler **pour `ctx.actor`** sur le salon cible
  (`mention_everyone`, ou rôle mentionnable) : au déclenchement, construire
  le contexte avec le **créateur du réveil** comme acteur pour que le droit
  soit revérifié à chaque fois (PLAN §10.2 bis). La demande explicite passe
  par `ctx.origin` : au déclenchement il n'y a pas de texte du demandeur,
  `origin=None` (le paramètre a été posé par un humain à la création) —
  refaire ce choix explicitement et le tester. Plafond : 3 mentions de masse
  par salon et par jour pour une shade (`MASS_MENTIONS_PER_CHANNEL_DAY`).

## 12. Précisions (ajoutées par P2-10)

- Un tour **sans demandeur** se lance comme une initiative : `services/shades_initiative.py::_speak` montre comment appeler `services/shades_service._full_turn(..., initiative=Evaluation)` sous le verrou de tour (`conv.turn`). Avec `initiative=` : `Actor(surface="shade", user_id=None)` (`ctx.initiative`), outils limités aux `READ` + `shades.block_user` (`shades_service._initiative_tools` / `INITIATIVE_WRITES`), pas de mémoire, pas de réponse privée, ni phrase d'erreur ni refus, `shade_turns.kind = "initiative"`. La note de code passée au prompt vient de `shades.initiative.note_for(evaluation)` (`Evaluation(thought, score, kind, emoji)`) : écrire sa propre note si le réveil a son texte.
- Les **heures calmes** (`shades.initiative.in_quiet_hours(settings.quiet_hours, now)`, `initiative.from_config(cfg)`) ne concernent que les initiatives non planifiées ; à trancher ici si un réveil programmé les respecte (le plan dit : initiatives seulement).
- Le budget `QuotaTarget.guild(gid, "shades_initiative")` (clé `quota:guild:{gid}:shades_initiative:{jour}`) est celui des initiatives spontanées : ne pas le consommer pour un réveil demandé par un membre (il a son propre mécanisme).
- Salon staff : `shades.staff_channel.report(bot, guild, text=, topic=, source=, urgent=)` (jamais de mention hors `urgent`, 4 par heure, regroupement par `topic`).
