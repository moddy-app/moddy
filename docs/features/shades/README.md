# Shades : dossier d'implémentation

Ce dossier contient tout ce qu'il faut pour implémenter **Shades** (Moddy en
personnage IA qui discute, utilise les modules et agit sur le serveur) avec des
agents IA, session par session.

| Fichier | Rôle |
|---|---|
| [`PLAN.md`](PLAN.md) | Le plan général : stratégie, architecture, toutes les décisions. **La référence.** |
| `README.md` (ce fichier) | Règles communes à toutes les sessions + tableau d'avancement |
| [`sessions/`](sessions/) | Un fichier par session d'implémentation (`P1-xx` = socle, `P2-xx` = facultatif) |
| [`TEST_REQUESTS.md`](TEST_REQUESTS.md) | Requêtes à essayer à la main sur un serveur de test, avec le bon résultat attendu ; `/dev shades export` pour envoyer le debug d'un salon |

---

## 1. Règle de branche : tout sur `shades`

- **Tout le travail Shades est commité et poussé sur la branche `shades`.**
  Jamais sur `main`, jamais sur une autre branche, jamais de force-push.
- Avant de commencer : `git fetch origin shades && git checkout shades && git pull`.
- Une session = un ou plusieurs commits sur `shades`, poussés à la fin de la
  session (et en cours de route si la session est longue).
- Pas de pull request vers `main` tant que l'équipe ne l'a pas demandé.
- Si la branche a avancé pendant la session (un autre agent a poussé) :
  `git fetch origin shades && git merge origin/shades`, résoudre, relancer les
  tests, puis pousser.

## 2. À lire avant chaque session (obligatoire)

Dans cet ordre :

1. **[`CLAUDE.md`](../../../CLAUDE.md) en entier**, en particulier les
   **règles obligatoires 1 à 13** (Components V2, BaseView/BaseModal, emojis
   personnalisés, i18n, vues persistantes, notifications, jamais
   Administrator, résilience). Elles s'appliquent à Shades sans exception, sauf
   les deux exceptions décidées dans le plan (§10 : la shade écrit en **texte
   simple** et peut utiliser des emojis du serveur / Unicode dans ses
   messages de conversation ; tout le reste — panneaux `/config`, cartes,
   erreurs — suit les règles normales).
2. **Ce README** (règles communes ci-dessous).
3. **Le fichier de la session**, puis les sections de [`PLAN.md`](PLAN.md)
   qu'il cite.
4. **Les guides du dépôt cités par la session** (dans `docs/guides/`), au
   minimum ceux de la ligne « Guides à lire » du fichier de session.
5. **Les comptes rendus des sessions précédentes** (`docs/sessions/`, fichiers
   `*_shades-P*.md`) : ce qui a été fait, les écarts au plan, les notes de
   passation.
6. **Le code existant** que la session modifie ou réutilise (les chemins sont
   donnés dans chaque fichier de session) : on réutilise, on ne réécrit pas.

## 3. Règles communes à toutes les sessions

### Code
- **Langue** : code, commentaires, noms, commits **en anglais** (règle 10 de
  CLAUDE.md). **Toutes les consignes internes** destinées aux modèles (prompts
  système, charte, compétences communes, prompts de la porte, du juge, de la
  modération, de la compilation de fiche) sont **en anglais**, quelle que soit
  la langue dans laquelle la shade parle (PLAN §5.1). Les textes affichés aux
  utilisateurs passent par l'i18n (5 locales : `fr`, `en-US`, `es-ES`,
  `pt-BR`, `de`).
- **Scalable et propre** (PLAN §14 bis) : cœur pur testable (pas de Discord ni
  de base dans la logique), adaptateurs minces, registres plutôt que `if`,
  contrats typés (Pydantic / dataclasses), état partagé dans Redis, aucune
  requête SQL sur le chemin chaud d'un message, files bornées, isolation par
  serveur, délais sur tout appel externe.
- **Économe** (PLAN §14) : pas de nouveau service Railway, pas de SDK de
  fournisseur IA (adaptateurs `aiohttp` dans le gateway), caches bornés, rien de
  gros en mémoire Python. Toute nouvelle dépendance doit être justifiée dans le
  compte rendu (taille, RAM).
- **Tous les appels externes passent par le gateway** (`gateway/`, CLAUDE.md :
  « ALL external API calls go here »), avec quotas, disjoncteur et journal.
- **Résilience** (règle 13) : une panne (Redis, Postgres, fournisseur IA,
  Discord) coûte la fonctionnalité concernée, jamais le bot. Chaque boucle
  `@tasks.loop` protège chaque itération ; les tâches de fond passent par
  `bot.spawn()` / `utils.background.spawn()`.
- **Permissions** (règle 12, `docs/guides/DISCORD_PERMISSIONS.md`) : vérifier
  une permission là où Discord la vérifie (salon ou serveur), jamais plus
  strict ; jamais `Administrator` ; ne jamais afficher le nom d'un salon que
  Moddy ne voit pas (`<#id>`).
- **Messages privés** : uniquement via `bot.notifications` (règle 11).
- **Sécurité** : la sécurité ne repose jamais sur le modèle (PLAN §8). Toute
  barrière (droits, confidentialité, mentions, blocages) est **dans le code**.
- **Interrupteur** : tout est derrière le module `shades` et la liste des
  serveurs de test (`SHADES_GUILD_IDS`) tant que la partie 1 n'est pas
  validée. Hors de ces serveurs, le comportement de Moddy ne change pas.

### Tests
- Chaque session ajoute ses tests dans `tests/shades/` (et `tests/gateway/`
  pour la couche LLM), avec `pytest`. Les cœurs purs sont testés sans Discord
  ni réseau ; les adaptateurs ont des tests de contrat avec des réponses
  enregistrées.
- Avant de pousser : la suite complète doit passer
  (`python3 -m pytest -q`), plus `python3 -m pytest tests/test_persistent_views.py -q`
  si la session touche une vue.
- Ne jamais désactiver, sauter ou affaiblir un test existant pour faire passer
  le sien.

### Documentation (règle permanente de CLAUDE.md)
À la fin de **chaque** session :
1. **`CLAUDE.md`** : mettre à jour l'arborescence (nouveaux dossiers, fichiers,
   cogs, modules, dépôts, tests) et l'index de la documentation si un document
   est créé.
2. **`PLAN.md`** : si l'implémentation s'écarte du plan (choix technique,
   limite découverte), corriger le plan et l'expliquer — le plan doit décrire
   ce qui est réellement construit.
3. **Les documents transverses touchés** : `docs/infra/API_GATEWAY.md` (couche
   LLM, nouveaux adaptateurs), `docs/infra/DATABASE.md` (tables),
   `docs/integration/REDIS_COMMUNICATION.md` (clés Redis),
   `docs/infra/STATS.md` (métriques), `docs/infra/RAILWAY.md` (variables
   d'environnement, mémoire), `docs/infra/TECHNICAL_LOGS.md` (salons de logs),
   `docs/guides/MODULE_SYSTEM.md`, `docs/guides/STAFF_SYSTEM.md`,
   `docs/guides/EMOJIS.md`, etc. — selon ce que la session a touché.
4. **Contrat backend / dashboard** : `docs/integration/SHADES_INTEGRATION.md`
   (créé en P1-02) pour tout ce que le backend ou le dashboard doit lire ou
   écrire (config, tables, clés Redis).
5. **Compte rendu** dans `docs/sessions/` :
   `YYYY-MM-DD_shades-P1-01-<sujet>.md` (format de
   `docs/sessions/README.md`) : ce qui a été fait, fichiers modifiés, décisions
   et pourquoi, écarts au plan, problèmes connus, **notes de passation** pour
   la session suivante.
6. **Ce README** : mettre à jour le tableau d'avancement ci-dessous.

### Icônes
Règle 3 de CLAUDE.md : pas d'icône « à peu près ». S'il manque une icône pour
un panneau ou une carte, continuer sans, et lister dans le compte rendu
l'icône manquante (ce qu'elle doit représenter, version blanche + `_dark`).

### Modèle et sous-agents
Chaque session indique en tête de son fichier le modèle à utiliser (aussi dans
le tableau du §5). Le choisir avec `/model` au début de la session.

- **Opus** pour les sessions où une erreur coûte cher : le socle sur lequel
  tout repose et la sécurité (P1-01, P1-02, P1-05, P1-06, P1-08, P2-01,
  P2-16). La session garde la conception, le code central et les choix de
  sécurité, et confie les **tâches mécaniques** à des sous-agents lancés avec
  le modèle **Sonnet** : traductions dans `locales/*.json`, noms de commandes
  dans `locales/commands/`, tests d'un code déjà écrit, mise à jour de la doc
  et du compte rendu, recherches dans le code.
- **Sonnet** pour toutes les autres sessions, en suivant le **déroulé imposé**
  ci-dessous, sans sous-agents sauf besoin réel.
- Noter dans le compte rendu le modèle réellement utilisé (pour comparer les
  coûts réels d'une session à l'autre).

Sonnet travaille d'autant mieux que la consigne est **précise et complète** :
noms exacts, chemins exacts, étapes numérotées, résultat attendu vérifiable.
Une consigne vague (« améliore », « gère les cas », « si besoin ») produit un
travail approximatif. D'où les trois règles suivantes.

#### a) Consigne obligatoire pour chaque sous-agent Sonnet
La session Opus écrit à chaque sous-agent une consigne qui contient, dans cet
ordre :
1. **Objectif** en une phrase.
2. **Fichiers** : la liste exacte des chemins à créer ou modifier, et la
   mention « ne modifie aucun autre fichier ».
3. **À lire** : les chemins précis (et sections) utiles, rien d'autre ; pas de
   « explore le dépôt ».
4. **Contrat exact** : noms de fonctions et signatures, liste complète des
   clés i18n avec leur texte français, structure des données, un exemple
   d'entrée et de sortie quand c'est utile.
5. **Règles du dépôt qui s'appliquent**, citées (ex. « CLAUDE.md règle 4 :
   les 5 fichiers de langue ; règle 3 : pas d'emoji Unicode ; règle 6 :
   valeurs dynamiques entre backticks »).
6. **Étapes numérotées**.
7. **Vérification** : la commande exacte à lancer
   (`python3 -m pytest tests/shades/test_xxx.py -q`) et le résultat attendu.
8. **Interdits** : pas de commit ni de push (la session principale s'en
   charge), pas de modification hors de la liste, **pas d'invention** : s'il
   manque une information, s'arrêter et le dire dans le compte rendu.
9. **Compte rendu attendu** : fichiers modifiés, commande lancée et son
   résultat, ce qui n'a pas été fait, doutes.

Exemple (raccourci) : « Ajoute les clés i18n de l'écran d'opt-out Shades.
Fichiers : `locales/fr.json`, `locales/en-US.json`, `locales/es-ES.json`,
`locales/pt-BR.json`, `locales/de.json`, rien d'autre. Clés à créer sous
`shades.optout.` : `title` = "Ne plus être lu par les shades", `confirm` =
"…", `done` = "…" (liste complète). Garder `{placeholders}` à l'identique,
ne toucher à aucune clé existante, garder le tri du fichier. Vérification :
`python3 -m pytest tests/shades/test_i18n.py -q` doit passer. Compte rendu :
les clés ajoutées par fichier. »

Autres règles de délégation : une tâche déléguée est un morceau complet et
bien délimité (pas une petite retouche : chaque sous-agent relit tout le
contexte, c'est coûteux) ; jamais deux sous-agents en parallèle sur les mêmes
fichiers ; après chaque délégation, **relire le diff et relancer les tests
soi-même**, sans se fier au compte rendu du sous-agent.

#### b) Déroulé imposé d'une session Sonnet
1. Lire dans l'ordre du §2, plus le compte rendu de chaque session dont
   celle-ci dépend (leur section « API exposée ») et la section
   « 10. Précisions » du brief si elle existe.
2. **Avant d'écrire du code**, écrire la liste des tâches (outil de suivi des
   tâches) : une tâche par point du §5 du brief, dans l'ordre, puis une tâche
   par critère du §7.
3. Faire **une tâche à la fois** ; lancer les tests concernés après chaque
   tâche ; ne pas passer à la suivante tant qu'ils échouent.
4. **Rien hors périmètre** : ce que le brief ne demande pas n'est pas fait,
   même si ça paraît utile (le noter dans la passation à la place).
5. **Choix laissé ouvert** par le brief ou le plan : prendre l'option la plus
   simple et la plus restrictive compatible avec `PLAN.md`, et la noter dans
   le compte rendu et dans `PLAN.md` §19. **Exception** : si le choix touche
   la sécurité, la vie privée, ou un schéma de données / un contrat utilisé
   par d'autres sessions, s'arrêter et le signaler (la session sera reprise
   sur Opus).
6. **Blocage sérieux** (même échec après trois essais différents) : s'arrêter,
   le noter dans le compte rendu et le signaler.
7. À la fin, recopier chaque critère du §7 dans le compte rendu, coché, avec
   sa preuve (nom du test, fichier, commande).

#### c) Passations précises (toutes les sessions, Opus comme Sonnet)
Les briefs ont été écrits avant le code. Pour que les sessions suivantes, en
particulier sur Sonnet, aient des consignes exactes :
- chaque compte rendu contient une section **« API exposée »** : modules,
  classes et fonctions publiques avec leur signature exacte, tables et
  colonnes créées, clés Redis, réglages et leurs valeurs par défaut, points
  d'accroche (où brancher quoi), pièges rencontrés ;
- la session ajoute à la fin du brief de chaque session **Sonnet** qui dépend
  directement d'elle (colonne « Dépend de » du §5) une section
  **« 10. Précisions (ajoutées par Pxx-yy) »** : les noms exacts à utiliser,
  les fichiers où brancher le travail, ce qui a changé par rapport au brief,
  et les choix laissés ouverts qu'elle peut trancher. Des faits tirés du code
  écrit, pas des suppositions.

### Si quelque chose bloque
Ne pas inventer : noter le blocage dans le compte rendu (et dans `PLAN.md` §19
« Questions ouvertes » si c'est une décision produit), faire le reste de la
session, et le signaler.

---

## 4. Le découpage

**Partie 1 — le socle (service minimum, mais sûr).** À la fin de la partie 1 :
Moddy répond quand on l'appelle, avec sa personnalité, de façon sûre, économe
et conforme au RGPD, sur des serveurs de test, avec une architecture d'actions
en place (actions sans risque uniquement).

**Partie 2 — le facultatif.** Tout ce qui n'est pas indispensable au
fonctionnement : juge et actions sensibles, mémoire, personnalisation,
initiatives, déclencheurs, réveils, abonnements, garde-fous externes, quotas
du serveur, clés API, paiement à la consommation, archivage…

Décisions de découpage (validées) :
- le socle d'actions (P1-08) est dans la partie 1, limité aux actions sans
  risque ; le juge et les actions sensibles arrivent en P2-01 ;
- en partie 1, les conversations sont **supprimées** après quelques jours ;
  l'archivage dans un serveur Discord arrive en P2-20 ;
- les garde-fous externes (Bedrock, Prompt Shields…) arrivent en P2-16 ; la
  partie 1 a la modération en entrée et en sortie et les défenses dans le code.

## 5. Tableau d'avancement

Statuts : `à faire` · `en cours` · `faite` · `bloquée`. Mettre à jour à chaque
session (avec le lien vers le compte rendu).

### Partie 1 — socle

| Session | Sujet | Modèle | Dépend de | Statut | Compte rendu |
|---|---|---|---|---|---|
| [P1-01](sessions/P1-01-gateway-llm.md) | Couche LLM du gateway | **Opus** | — | faite | [2026-12-08](../../sessions/2026-12-08_shades-P1-01-gateway-llm.md) |
| [P1-02](sessions/P1-02-module-donnees.md) | Module `shades` et données | **Opus** | P1-01 | faite | [2026-12-08](../../sessions/2026-12-08_shades-P1-02-module-donnees.md) |
| [P1-03](sessions/P1-03-perception-aiguillage.md) | Perception et aiguillage | Sonnet | P1-02 | faite | [2026-12-08](../../sessions/2026-12-08_shades-P1-03-perception-aiguillage.md) |
| [P1-04](sessions/P1-04-conversations-contexte.md) | Conversations et contexte borné | Sonnet | P1-03 | faite | [2026-12-09](../../sessions/2026-12-09_shades-P1-04-conversations-contexte.md) |
| [P1-05](sessions/P1-05-porte-cerveau.md) | Porte et cerveau | **Opus** | P1-01, P1-04 | faite | [2026-12-09](../../sessions/2026-12-09_shades-P1-05-porte-cerveau.md) |
| [P1-06](sessions/P1-06-securite-socle.md) | Sécurité du socle | **Opus** | P1-05 | faite | [2026-12-09](../../sessions/2026-12-09_shades-P1-06-securite-socle.md) |
| [P1-07](sessions/P1-07-confidentialite-vie-privee.md) | Confidentialité et vie privée | Sonnet | P1-06 | faite | [2026-12-10](../../sessions/2026-12-10_shades-P1-07-confidentialite-vie-privee.md) |
| [P1-08](sessions/P1-08-socle-actions.md) | Socle d'actions | **Opus** | P1-06 | faite | [2026-12-10](../../sessions/2026-12-10_shades-P1-08-socle-actions.md) |
| [P1-09](sessions/P1-09-observabilite-eval-lancement.md) | Observabilité, évaluation, lancement | Sonnet | P1-01 à P1-08 | faite (code) — **lancement à faire par l'équipe** : relecture de la charte, session « cassez-la », éval `--live`, coût réel | [2026-12-10](../../sessions/2026-12-10_shades-P1-09-observabilite-eval-lancement.md) |

### Partie 2 — facultatif

| Session | Sujet | Modèle | Dépend de | Statut | Compte rendu |
|---|---|---|---|---|---|
| [P2-01](sessions/P2-01-juge-confirmation-delegation.md) | Juge isolé, confirmation, délégation | **Opus** | P1 | faite | [2026-12-10](../../sessions/2026-12-10_shades-P2-01-juge-confirmation-delegation.md) |
| [P2-02](sessions/P2-02-modules-en-actions.md) | Modules en actions (1re vague) | Sonnet | P2-01 | faite | [2026-12-10](../../sessions/2026-12-10_shades-P2-02-modules-en-actions.md) |
| [P2-03](sessions/P2-03-configuration-modules.md) | Configuration des modules par la shade | Sonnet | P2-02 | faite | [2026-12-10](../../sessions/2026-12-10_shades-P2-03-configuration-modules.md) |
| [P2-04](sessions/P2-04-actions-serveur.md) | Actions serveur, épinglage, mentions de masse, annulation | Sonnet | P2-01 | faite | [2026-12-10](../../sessions/2026-12-10_shades-P2-04-actions-serveur.md) |
| [P2-05](sessions/P2-05-moderation-automod.md) | Décisions de modération via l'automod | Sonnet | P2-01 | faite | [2026-12-10](../../sessions/2026-12-10_shades-P2-05-moderation-automod.md) |
| [P2-06](sessions/P2-06-memoire.md) | Mémoire structurée | Sonnet | P1 | faite | [2026-12-10](../../sessions/2026-12-10_shades-P2-06-memoire-structuree.md) |
| [P2-07](sessions/P2-07-recherche-messages.md) | Recherche dans les messages du serveur | Sonnet | P1 | faite | [2026-12-10](../../sessions/2026-12-10_shades-P2-07-recherche-messages.md) |
| [P2-08](sessions/P2-08-personnalite-complete.md) | Personnalité complète | Sonnet | P1 | faite (code) — **`--live` à faire par l'équipe** | [2026-12-10](../../sessions/2026-12-10_shades-P2-08-personnalite-complete.md) |
| [P2-09](sessions/P2-09-shades-personnalisees.md) | Shades personnalisées et partage | Sonnet | P2-08 | faite | [2026-12-10](../../sessions/2026-12-10_shades-P2-09-shades-personnalisees.md) |
| [P2-10](sessions/P2-10-initiatives-salon-staff.md) | Initiatives, heures calmes, salon staff | Sonnet | P2-08 | faite (code) — **l'équipe doit mesurer sur un serveur de test** (quelques interventions utiles par jour en `discrete`, coût réel, seuils) | [2026-12-11](../../sessions/2026-12-11_shades-P2-10-initiatives-salon-staff.md) |
| [P2-11](sessions/P2-11-declencheurs.md) | Déclencheurs (réveil, réplique) | Sonnet | P1 | faite (code) — **l'équipe doit régler sur un serveur de test** (seuils du test de fréquence, délais, chances par défaut) | [2026-12-11](../../sessions/2026-12-11_shades-P2-11-declencheurs.md) |
| [P2-12](sessions/P2-12-reveils-programmes.md) | Réveils programmés | Sonnet | P2-01 | faite (code) — **l'équipe doit valider les choix de la question 33** (droit = Gérer le serveur, tour sans écriture) et tester sur un serveur de test | [2026-12-11](../../sessions/2026-12-11_shades-P2-12-reveils-programmes.md) |
| [P2-13](sessions/P2-13-abonnements-evenements.md) | Abonnements aux événements Discord | Sonnet | P2-12 | faite (code) — **l'équipe doit valider les choix de la question 34** (liste blanche, pas de délégation) et tester sur un serveur de test | [2026-12-11](../../sessions/2026-12-11_shades-P2-13-abonnements-evenements.md) |
| [P2-14](sessions/P2-14-emojis-gifs-blagues.md) | Emojis du serveur, GIFs, blagues | Sonnet | P1 | faite (code) — **l'équipe doit fournir `BLAGUES_API_TOKEN`, remplir la banque de GIFs Moddy et valider l'hébergement des GIFs (question 35)** | [2026-12-11](../../sessions/2026-12-11_shades-P2-14-emojis-gifs-blagues.md) |
| [P2-15](sessions/P2-15-competences.md) | Compétences (skills) | Sonnet | P1 | faite (code) — **l'équipe doit valider les choix de la question 36** (public staff = `manage_messages`, limites 5 / 20, pas d'écriture dashboard sans route de contrôle) et enregistrer les cas d'évaluation en `--live` | [2026-12-11](../../sessions/2026-12-11_shades-P2-15-competences.md) |
| [P2-16](sessions/P2-16-garde-fous-veilleur.md) | Garde-fous externes, veilleur, signalement | **Opus** | P1 | faite (code) — **l'équipe doit choisir et ouvrir les comptes fournisseurs** (Bedrock Guardrails et/ou Azure Content Safety : prix, région UE, contrat de traitement, validation juridique), poser les clés, créer le salon `shades_reports` (`MODDY_SHADES_REPORTS_CHANNEL_ID`) et le rôle d'astreinte, mesurer les faux positifs en `--live` puis décider `SHADES_GUARD_MODE=active` (question 37) | [2026-12-11](../../sessions/2026-12-11_shades-P2-16-garde-fous-veilleur.md) |
| [P2-17](sessions/P2-17-quotas-serveur.md) | Quotas par membre et par rôle | Sonnet | P1 | faite | [2026-12-11](../../sessions/2026-12-11_shades-P2-17-quotas-serveur.md) |
| [P2-18](sessions/P2-18-cles-api-serveur.md) | Clés API des serveurs | Sonnet | P1 | faite (code) — **l'équipe doit poser `GUILD_AI_KEYS_MASTER_KEY`** (base64 de 32 octets) sur Railway, sinon la fonction reste désactivée ; route du bot pour la saisie depuis le dashboard à faire (question 39) | [2026-12-11](../../sessions/2026-12-11_shades-P2-18-cles-api-serveur.md) |
| [P2-19](sessions/P2-19-paiement-consommation.md) | Paiement à la consommation | Sonnet | P2-17 (+ backend) | bloquée (partie bot faite, interrupteur coupé) — **le backend doit valider le contrat `docs/integration/SHADES_CREDITS.md` et faire le paiement (Stripe, recharges, tableau de bord) ; l'équipe doit prendre les décisions de la question 40** (tarif = `SHADES_CREDITS_RATE` et marge, minimum, expiration, remboursement, TVA, shades personnalisées), puis poser `SHADES_CREDITS_RATE` et `SHADES_CREDITS_ENABLED` | [2026-12-11](../../sessions/2026-12-11_shades-P2-19-paiement-consommation.md) |
| [P2-20](sessions/P2-20-archivage-discord.md) | Archivage Discord des conversations | Sonnet | P1 | faite (code) — l'équipe doit créer les salons d'archives et mettre `SHADES_ARCHIVE_WEBHOOK_*` (coupé sans) | [compte rendu](../../sessions/2026-12-11_shades-P2-20-archivage-discord.md) |
| [P2-21](sessions/P2-21-vocaux-images.md) | Vocaux à la demande, puis images | Sonnet | P1 | faite (code, étape 1 vocaux) — **étape 2 images reportée : accord de Jules sur un budget image à donner** (question 42) | [2026-12-11](../../sessions/2026-12-11_shades-P2-21-vocaux.md) |
| [P2-22](sessions/P2-22-outils-discord-moteur.md) | Outils Discord manquants (purge, verrouillage, pause des invitations, pseudo, vocal, fils, invitations, mots bloqués) et réglages du moteur (salut sans outils, appel d'outil écrit en texte) | **Opus** | P2-01, P2-04 | faite | [2026-12-12](../../sessions/2026-12-12_shades-P2-22-outils-discord-moteur.md) |

L'ordre de la partie 2 est indicatif : une session peut commencer dès que ses
dépendances sont faites.

## 6. Modèle d'un fichier de session

Chaque fichier de `sessions/` commence par la branche, les lectures
obligatoires et le **modèle** à utiliser (§3), puis suit ce plan :

1. **Objectif** — ce qui marche à la fin, en une phrase.
2. **Prérequis** — sessions terminées.
3. **À lire** — sections du plan, guides du dépôt, code existant.
4. **Périmètre** — inclus / **explicitement exclus** (pour ne pas déborder
   sur une autre session).
5. **Travail détaillé** — fichiers à créer / modifier, contrats, comportements.
6. **Tests** — ce qui doit être couvert.
7. **Critères de « terminé »** — vérifiables.
8. **Documentation à mettre à jour**.
9. **Passation** — ce que la session suivante doit savoir (et, une fois la
   session faite : « API exposée » dans le compte rendu, « 10. Précisions »
   dans les briefs Sonnet qui en dépendent, voir §3 c).
