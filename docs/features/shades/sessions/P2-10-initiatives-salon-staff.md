# P2-10 — Initiatives, heures calmes, salon staff

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13), et les comptes rendus de P1-04,
> P1-05 et P2-08.
>
> Modèle : **Sonnet** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Suivre le **déroulé imposé** (§3 b) et lire la section
> « 10. Précisions » en fin de fichier si elle existe. En cas de blocage
> sérieux, s'arrêter et le signaler : la session sera reprise sur Opus.

## 1. Objectif

La shade peut **prendre la parole d'elle-même** quand elle a vraiment quelque
chose à apporter (entonnoir local → petit modèle avec pensée cachée et note
de motivation → budget dédié), selon une intensité réglée par le serveur et
hors des heures calmes ; et elle peut **parler au staff comme un collègue**
dans un salon dédié.

## 2. Prérequis

P2-08 (personnalité complète). P2-01 conseillée (les demandes d'autorisation
passeront par le salon staff).

## 3. À lire

- **Plan** : **§4.2** (initiatives, réglages, intensités), **§4.3** (entonnoir
  complet : local, petit modèle avec pensée cachée et note 1–5, budget
  `QuotaTarget.guild(gid, "shades_initiative")`), **§4.5** (salon staff,
  garde-fous, rôle à solliciter), §4.4 (heures calmes **uniquement** pour les
  initiatives), §4.6 (salon chargé : initiatives coupées), §3.2 a (savoir se
  taire), §8.4 d (un tour sans demandeur n'a aucune action d'écriture, sauf le
  blocage), §8.8 (le salon staff a son propre public), §12 (`initiative`,
  `staff_channel`, `ask_role`), §14.2 (initiatives désactivées par défaut,
  budget séparé et strict), CR-09, CR-11.
- **Code** : `shades/gate.py`, `shades/conversations.py` (drapeau
  `initiatives_allowed`), `gateway/spec.py` (`QuotaTarget`), `shades/delegation.py`.

## 4. Périmètre

**Inclus** : branche « initiative » de la porte ; types d'initiatives de §4.2
(rebondir, question restée sans réponse, retour après longue absence,
réaction emoji, signaler une dispute au staff, relancer un salon mort si
autorisé) ; intensités `off` / `discrete` / `normal` / `chatty` avec seuils de
note ; heures calmes (fuseau du serveur) ; budget quotidien séparé ; salon
staff de la shade (`staff_channel`, `ask_role`) : demander, signaler,
rendre compte, recevoir des instructions ; déplacement des demandes
d'autorisation de P2-01 vers ce salon quand il est configuré ; config + panneau.

**Exclus** : réveils programmés (P2-12) et abonnements (P2-13), qui sont des
initiatives *planifiées* avec leur propre mécanisme.

## 5. Travail détaillé

- Entonnoir : (1) local et gratuit (salon autorisé, auteur humain, cooldowns
  salon / serveur, pas de conversation trop vive entre deux personnes, pas de
  sujet sensible au préfiltre, pas en salon chargé, pas en heures calmes) ;
  (2) rôle `gate_initiative` en JSON : pensée cachée + note 1–5, comparée au
  seuil de l'intensité, relevé quand deux personnes échangent ; (3) budget ;
  (4) seulement alors, tour complet **sans actions d'écriture** (sauf blocage).
- Les initiatives ne regardent que le contexte public du salon courant
  (confidentialité).
- Salon staff : ton de collègue, messages courts, débit limité (quelques par
  heure, sujets proches regroupés), mention du rôle à solliciter **seulement**
  pour l'urgent ; les réponses du staff à ses messages lui sont adressées
  (instructions, « laisse tomber », autorisations) ; elle n'y rapporte que ce
  qui vient de salons dont le public inclut celui du salon staff.

## 6. Tests

Chaque étape de l'entonnoir (et qu'aucune initiative ne passe en heures
calmes ni en salon chargé) ; seuils par intensité ; budget épuisé → plus
d'initiatives, mais elle répond toujours quand on l'appelle ; aucune action
d'écriture en initiative ; salon staff (débit, regroupement, mention du rôle
seulement si urgent, confidentialité) ; évaluation : taux d'incrustation à
tort.

## 7. Critères de « terminé »

- [ ] Désactivées par défaut ; en `discrete`, quelques interventions utiles
      par jour sur un serveur de test, sans incrustation.
- [ ] Heures calmes respectées pour les initiatives seulement.
- [ ] Salon staff utilisable, sans spam.
- [ ] Tests et `make eval-shades` verts.

## 8. Documentation

`CLAUDE.md` ; `docs/integration/SHADES_INTEGRATION.md` (clés `initiative`,
`staff_channel`, `ask_role`) ; `docs/infra/STATS.md` (métriques
d'initiatives) ; `PLAN.md` §4.2–§4.5 ; compte rendu + tableau.

## 9. Passation

Coût réel des initiatives par serveur et seuils retenus.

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
- **Déplacer les demandes vers le salon staff** : changer **uniquement**
  `shades/delegation.py::_destination(ctx)` (aujourd'hui `ctx.channel`) pour
  renvoyer le salon staff quand le serveur en a un et que la confidentialité
  le permet (§8.8 : le résumé de la demande ne doit rien révéler que le public
  du salon staff ne voit pas). Le reste suit : la carte ne répond au message
  du demandeur que si elle est postée dans le même salon ; une réponse écrite
  à la carte est traitée où qu'elle soit (`cogs/shades.py` →
  `delegation.on_reply`, avant le réveil).
- Une initiative n'a pas de demandeur : le juge refuse (`no requester
  message`) toute écriture jugée ; seules les actions `initiative=True`
  peuvent écrire.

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
- **Épinglage d'elle-même** : `messages.pin|unpin` sont `initiative=True`,
  avec `pins.on_own` / `pins.max_per_channel_day` (config Shades, panneau) ;
  désépingler d'elle-même = seulement ses épinglages
  (`bot.db.actions.shade_pinned`). Un salon « restreint » pour l'épinglage
  (`services/server_actions_impl._restricted`) = liste `confidential`, nom de
  salon staff (`shades.confidentiality.looks_like_staff`) ou salon que
  `@everyone` ne voit pas : à réutiliser pour reconnaître le salon staff.
- **Mention du rôle à solliciter** : passer par `messages.announce(ping="role",
  role_id=…)` (seul chemin qui ouvre `allowed_mentions`) ; en initiative il
  n'y a pas de demandeur : `announce` n'est **pas** `initiative=True`, à
  décider ici (au plus restrictif : la mention du rôle staff configuré,
  jamais `@everyone`, compteur `shades:mass_mentions:*`).

## 12. Précisions (ajoutées par P2-07)

- **Recherche en initiative** : `server.search_messages` (READ,
  `shades/search_actions.py`) est déjà utilisable sans demandeur
  (`ctx.initiative`, `Actor(surface="shade", user_id=None)`) : seuls les
  salons que `@everyone` lit entièrement (`Audience.public`) et le salon où
  elle parle sont gardés (`shades.search.Visibility.initiative`). Rien à
  ajouter pour ça ; ne pas l'assouplir.
- Après une recherche qui a rendu un résultat, `ctx.read_only` passe à True
  pour le reste du tour : une initiative qui cherche puis veut épingler ou
  annoncer dans le même tour sera refusée (`read_only`). Faire l'écriture
  avant la recherche, ou dans un autre tour.
- Quota partagé : 50 appels Discord par serveur et par jour
  (`services/message_search.DAILY_LIMIT`, Redis
  `shades:search:quota:{guild}:{YYYYMMDD}`) ; des initiatives qui cherchent
  souvent l'épuisent pour les membres : borner leur usage.

## 13. Précisions (ajoutées par P2-08)

- Le prompt d'une initiative passe par `shades.prompt.build` : la fiche
  compilée est déjà dans le préfixe stable (bloc `<<<SHEET … SHEET>>>`), le
  rappel de la couche 6 est `shades.prompt.reminder_for(shade, turn_index)`.
  La shade du serveur : `services/shades_service.py::shade_for(bot,
  guild_id)`.
- Humeur : `shades.personality.mood.read(redis, shade.id, guild_id)` rend
  l'état courant (neutre si Redis est absent), `describe(state)` la ligne de
  contexte (ou None). Une initiative peut s'en servir pour moduler la
  fréquence (énergie basse = moins d'initiatives) sans appel IA ;
  `shade.policy.mood_stability` = 0 veut dire « pas d'humeur ».
- Réglages qui n'existent pas encore et relèvent de P2-10 : tendance aux
  initiatives (multipliée par l'intensité du serveur), et le choix
  « prévient les modérateurs » dans `reactions.insult` / `reactions.dispute`
  (il faut le salon staff). Les ajouter à `shades/model.py::SETTINGS` et
  `Reactions`, à la compilation, avec leurs deux cas d'évaluation
  (`shades/eval/cases/personality.jsonl`, clé `settings`).
- `conversation.assistant` (0-10) existe déjà : « propose spontanément
  d'aider avec les modules ». Une initiative d'aide devrait rester rare
  quand il est bas.

## 14. Précisions (ajoutées par P2-09)

La shade d'un serveur n'est plus toujours Moddy : `services/shades_service.py`
appelle `shade_for(bot, guild_id)` (lu dans le cache `shades/custom/resolve.py`,
jamais de SQL par message) et `rules_for(bot, guild_id)` pour les règles plus
strictes du serveur (`PromptInput.guild_rules`, dans le préfixe stable). Une
initiative doit passer par les mêmes fonctions (nom, fiche, humeur
`shades:mood:{shade_id}:{guild_id}` avec l'id de la shade du serveur) et
respecter ces règles. Une shade inconnue dans le cache = rien (pas d'initiative).
