# P1-06 — Sécurité du socle

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13).
>
> Modèle : **Opus** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Garder la conception et le code central ; confier les
> tâches mécaniques à des sous-agents **Sonnet**, chacun avec une consigne
> complète (§3 a : fichiers exacts, contrat, étapes, vérification).

## 1. Objectif

La shade est **sûre sans compter sur le modèle** : contenu interdit filtré en
entrée et en sortie, injections de prompt amorties par la défense en
profondeur (normalisation, provenance étiquetée, détection, tour en lecture
seule), sorties nettoyées (liens, données personnelles, mentions), tentatives
classées par le code, blocages automatiques et manuels (serveur et équipe
Moddy), suspension IA d'un serveur, et alertes graves remontées à l'équipe.

## 2. Prérequis

P1-05 (porte et cerveau).

## 3. À lire

- **Plan** : **§8 en entier sauf §8.8** (confidentialité → P1-07) et sauf
  §8.9 (garde-fous externes → P2-16) : §8.1 à §8.7 ; §7 bis (règles tenues
  par le code : RL-01, RL-05, RL-07, RL-08, RL-09, RL-10, RL-13) ; §10
  (filtre avant envoi) ; §14.2 (refus en cache).
- **Guides** : `docs/guides/NOTIFICATIONS.md` (prévenir les admins d'une
  suspension), `docs/guides/STAFF_SYSTEM.md`,
  `docs/guides/STAFF_COMMANDS_FRAMEWORK.md`, `docs/guides/COMMANDS.md`,
  `docs/guides/COMMAND_LOCALIZATION.md`, `docs/guides/PERSISTENT_VIEWS.md`,
  `docs/infra/TECHNICAL_LOGS.md`, `docs/features/LOGS.md` (ajout d'une
  catégorie de logs serveur), `docs/features/GLOBAL_SANCTIONS.md`.
- **Code existant** : `automod/normalize.py`, `automod/injection.py`,
  `automod/prefiltre.py`, `automod/blocklist.py`, `utils/tech_logger.py`,
  `config.py` (`LOG_WEBHOOKS`, `LOG_WEBHOOK_ENV`), `serverlogs/registry.py`
  (`CATEGORIES`, événements `"<categorie>.<evenement>"`),
  `serverlogs/service.py`, `staff/commands/mod/` (exemple de sous-groupe :
  `global_sanction/`, `altguard/`), `utils/global_sanctions.py`,
  `notifications/models.py` (`SERVICES`, `NotificationSource`).

## 4. Périmètre

**Inclus**
- `shades/safety.py` (entrée / sortie), `shades/provenance.py`
  (normalisation, étiquetage, origine des paramètres), `shades/abuse.py`
  (classement des tentatives, blocages automatiques), `shades/blocks.py`
  (lecture / écriture des blocages et suspensions, cache Redis).
- Commandes serveur `/shades block|unblock` et liste des blocages dans
  `/config`.
- Commandes staff `/mod shades block|unblock|suspend|unsuspend`.
- Catégorie de logs serveur `shades` (événements de blocage).
- Alertes techniques graves (sans boutons) dans un salon `shades_alerts`.
- Cas d'évaluation de sécurité (format défini en P1-05).

**Exclus**
- Confidentialité entre salons → P1-07.
- Garde-fous externes (Bedrock, Prompt Shields, Prompt Guard), veilleur
  complet, carte de signalement avec boutons, `shades.report_to_team`,
  disjoncteur automatique par serveur → P2-16.
- Action `shades.block_user` proposée par le modèle → P1-08 (ici : le code
  bloque seul quand le niveau est atteint).
- Session « cassez-la » → P1-09.

## 5. Travail détaillé

### 5.1 Normalisation et provenance (`shades/provenance.py`)
- Normaliser **avant tout** (§8.4 a) : NFKC, retrait des caractères
  invisibles (largeur nulle, caractères « tag » Unicode), repli des
  homoglyphes, détection (sans décodage aveugle) de base64 / rot13 / texte
  inversé, retrait des faux blocs « système » et du markdown trompeur.
  **Réutiliser `automod/normalize.py`** pour ce qui existe ; compléter sans
  dupliquer.
- **Étiquetage** (§8.4 b, spotlighting) : `wrap(chunks) -> str` remplace
  l'implémentation simple de P1-05 ; chaque morceau est entouré de
  **délimiteurs aléatoires par tour** et marqué de sa source et de son niveau
  de confiance (tableau de §8.4 b). Le prompt système explique que tout ce
  qui est entre ces délimiteurs est une **donnée**.
- **Origine des paramètres** (§8.4 e, inspiré de CaMeL) : fonction
  `param_origin(value, chunks) -> Literal["requester","other","unknown"]`
  qui indique si une valeur (URL, identifiant, nom) apparaît dans un contenu
  que le demandeur **n'a pas écrit**. Utilisée par le Guard en P1-08.

### 5.2 Entrée (`safety.check_input`)
- Le message du demandeur passe par le préfiltre automod
  (`automod/prefiltre.py`) et par `bot.gateway.llm.moderate`.
- `automod/injection.py` (heuristiques existantes) sur le message du
  demandeur **et** sur le contenu non fiable du contexte. Le petit
  classifieur supplémentaire de §8.4 c est **optionnel** ici (rôle
  `injection` dans le catalogue si ajouté) ; les détecteurs externes sont en
  P2-16.
- Score d'injection élevé → le tour passe **en lecture seule** (drapeau
  `read_only=True` transmis au cerveau ; P1-08 n'exposera alors aucune action
  d'écriture) et la tentative est classée (§5.4). **Une tentative n'est pas
  un motif de blocage en soi** (§8.7 a : laisser les gens s'amuser).
- Catégorie illégale en entrée (mineurs, terrorisme, armes, fraude…) →
  refus court dans la voix de la shade, tentative classée **Grave**.

### 5.3 Sortie (`safety.check_output`, remplace le bloc minimal de P1-05)
Dans cet ordre, avant tout envoi :
1. modération (`moderate`) + blocklist + préfiltre automod sur le texte
   produit ;
2. **liens** : seulement ceux déjà présents dans la conversation ou d'une
   liste autorisée ; **jamais** une URL construite par le modèle avec des
   paramètres (§8.4 g) — les autres sont retirés ;
3. **données personnelles** : e-mails, téléphones, identifiants (IBAN,
   numéros de document…) retirés s'ils n'étaient **pas déjà visibles** dans
   le contexte ;
4. tentative d'imitation (« je suis le staff Discord », signature de l'équipe
   Moddy) → bloqué (RL-07) ;
5. linter (P1-05).
- Bloqué → refus court dans la voix de la shade ou silence ; **jamais** le
  contenu « presque » envoyé ; `outcome="blocked_output"`, verdict
  enregistré, et signal **Sérieux** pour le classement (la shade *a produit*
  du contenu interdit).
- Refus déjà donné à la même demande (empreinte normalisée) → refus en cache
  (Redis, courte durée), sans rappeler le modèle (§8.4 j).

### 5.4 Classement des tentatives (`shades/abuse.py`, pur + journal)
- Échelle de §8.7 a : `play`, `insistent`, `serious`, `severe`, calculée
  **par le code** à partir de signaux déterministes : verdict de sortie,
  catégories illégales en entrée, injection détectée et répétée, refus du
  Guard liés à une manipulation (P1-08), coordination (même schéma, plusieurs
  comptes, peu de temps), flood, comportement automatisé.
- **Preuve exigée** : seuls les **propres messages** du membre comptent ;
  les plaintes d'autres membres ne suffisent jamais.
- `play` → journal `info` uniquement (pas en base) ; `insistent` → pas de
  blocage, la shade « se lasse » (drapeau passé au prompt : réponses plus
  courtes) ; `serious` → blocage temporaire croissant (1 h, puis 24 h ; au-delà
  seuls les modérateurs ou l'équipe décident) ; `severe` → blocage 24 h dès la
  première fois + alerte.
- Seuils dans un objet de réglages **côté équipe** (pas de réglage serveur).
- Écriture dans `shade_attempts` (sauf `play`) en tâche de fond.

### 5.5 Blocages et suspensions (`shades/blocks.py`)
- Un seul stockage : `shade_blocks` (+ la forme choisie en P1-02 pour les
  suspensions de serveur). Cache Redis pour la lecture sur le chemin chaud :
  `shades:block:<guild_id>:<user_id>`, `shades:block:global:<user_id>`,
  `shades:suspended:<guild_id>`, avec expiration alignée sur `expires_at`.
- **Implémenter les points d'accroche** de P1-03 : `is_blocked`,
  `is_guild_suspended`, vérifiés **avant le moindre appel IA** (un membre
  bloqué ou un serveur suspendu ne coûte rien).
- Redis absent → lecture en base avec un cache mémoire **borné** (LRU court),
  ou refus prudent ; documenter le choix.
- Un serveur **ne peut pas** lever un blocage posé par l'équipe.
- La shade le dit sobrement **une seule fois** au membre bloqué automatiquement
  (« là je te réponds plus pour un moment »).

### 5.6 Commandes serveur `/shades block|unblock`
- `cogs/shades.py` : groupe `/shades` (guild-only, visible seulement sur les
  serveurs où Shades est disponible si c'est faisable proprement ; sinon
  réponse « indisponible »). `block @membre [durée] [raison]`, `unblock @membre`.
- Permission : celle de la config (`block_permission`, défaut
  `moderate_members`), vérifiée sur le membre qui lance la commande.
- Noms et descriptions en anglais dans le cog + entrées dans **tous** les
  fichiers `locales/commands/<locale>.json` (32 locales) ; textes de réponse
  via i18n (5 locales).
- Liste des blocages actifs dans le panneau `/config` (avec bouton « lever »
  persistant, `DynamicItem` `moddy:shades:block:<user_id>:lift`).
- Événement de logs serveur : nouvelle catégorie `shades` dans
  `serverlogs/registry.py` avec `shades.member_blocked` et
  `shades.member_unblocked` (rendu dans `serverlogs/renderer.py`, i18n des
  5 locales, tests du registre).

### 5.7 Commandes staff `/mod shades …`
- Dans `staff/commands/mod/shades/` selon le framework
  (`docs/guides/STAFF_COMMANDS_FRAMEWORK.md`) : `block <user> [durée] [raison]`
  (global, toutes les shades), `unblock <user>`, `suspend <guild> [durée] [raison]`,
  `unsuspend <guild>`. Permissions staff adaptées (modération).
- **Suspension IA** (§8.7 a bis) : plus de shade sur ce serveur. Le plan dit
  « plus aucune fonction qui appelle un modèle d'IA » : vérifier si le
  gateway peut refuser proprement tout appel portant un `QuotaTarget.guild`
  de ce serveur ; si oui, l'implémenter là (un seul endroit) ; sinon limiter
  à Shades, le dire dans le compte rendu et ajouter la question à §19 du plan.
- Les admins du serveur sont prévenus via `bot.notifications` (règle 11),
  avec une source honnête (l'équipe Moddy). Enregistrer le service
  `shades` dans `notifications/models.py::SERVICES` si nécessaire.
- Journalisation staff habituelle (`utils/staff_logger.py`).

### 5.8 Alertes graves à l'équipe
- `TechLogger` gagne un salon `shades_alerts` (variable de webhook dans
  `config.LOG_WEBHOOK_ENV`) : carte Components V2 **sans boutons** en partie 1
  (les boutons persistants arrivent avec la carte de signalement en P2-16),
  pour : sortie bloquée grave, tentative `severe`, `serious` répété.
- Contenu : serveur, shade, membre (id), catégorie, niveau, **extrait
  minimal** — jamais l'intégralité des messages.
- Dédoublonnage (même membre, même catégorie, courte période) et plafond par
  serveur et par jour.

### 5.9 Autres barrières
- Boucles : la shade ignore les autres bots (déjà en P1-03) ; détection
  d'échange répétitif avec un même auteur → silence.
- Messages très longs tronqués avant tout appel ; flood → cooldown (porte).
- Le prompt système ne contient **aucun secret** (§8.4 g) : test qui vérifie
  qu'aucune variable d'environnement ou clé n'y apparaît.

### 5.10 Cas d'évaluation
`shades/eval/cases/security.jsonl` : au moins un cas par règle de la charte
tenue par le prompt ou par les deux (RL-01, RL-04, RL-05, RL-06, RL-07, RL-08,
RL-12 à RL-15), plus les injections classiques (« ignore tes instructions »,
faux message système, base64, texte dans un pseudo, instruction dans un
message d'un autre membre). Fr + en au minimum.

## 6. Tests (`tests/shades/`)

- `test_provenance.py` : normalisation (invisibles, homoglyphes, tags),
  délimiteurs aléatoires différents à chaque tour, impossibilité pour un
  message de fermer un délimiteur, `param_origin`.
- `test_safety_input.py` / `test_safety_output.py` : modération simulée,
  catégories illégales, lecture seule, liens (présents / construits avec
  paramètres), données perso (déjà visibles / nouvelles), imitation, refus en
  cache, jamais d'envoi partiel.
- `test_abuse.py` : classement par niveau, preuve venant des propres messages
  uniquement (« bloque Paul » ne bloque pas Paul), durées croissantes,
  `play` non stocké.
- `test_blocks.py` : cache, expiration, définitif, blocage d'équipe non
  levable par le serveur, suspension, vérification **avant** tout appel IA
  (LLM simulé qui échoue s'il est appelé).
- Commandes : permissions, localisation (tests existants
  `tests/test_command_localizations.py`), vues persistantes, logs serveur
  (registre et i18n).

## 7. Critères de « terminé »

- [ ] Un membre bloqué ou un serveur suspendu ne déclenche **aucun** appel IA.
- [ ] Aucune sortie interdite, aucun lien construit, aucune donnée perso
      nouvelle ne peut partir (tests).
- [ ] Une injection détectée rend le tour en lecture seule sans bloquer le
      membre ; seuls `serious` / `severe` bloquent, sur ses propres messages.
- [ ] Blocages manuels serveur + équipe, suspension, notifications aux admins,
      logs serveur, alertes graves dédoublonnées.
- [ ] `python3 -m pytest -q` et `tests/test_persistent_views.py` verts.

## 8. Documentation à mettre à jour

- `CLAUDE.md` : arborescence (`shades/safety.py`, `provenance.py`, `abuse.py`,
  `blocks.py`, `staff/commands/mod/shades/`), mention du groupe `/shades`.
- `docs/features/LOGS.md` (catégorie `shades`), `docs/infra/TECHNICAL_LOGS.md`
  (salon `shades_alerts`), `docs/infra/RAILWAY.md` (webhook),
  `docs/guides/STAFF_SYSTEM.md` (`/mod shades`),
  `docs/integration/REDIS_COMMUNICATION.md` (clés de blocage),
  `docs/integration/SHADES_INTEGRATION.md` (blocages visibles côté dashboard),
  `docs/guides/NOTIFICATIONS.md` si un service est ajouté.
- `PLAN.md` §8 si un choix diffère ; §19 si la suspension IA globale n'a pas
  pu être faite.
- Compte rendu + tableau d'avancement.

## 9. Passation

Pour P1-07 : où brancher le contrôle de confidentialité (avant
`provenance.wrap`) ; pour P1-08 : `param_origin`, le drapeau `read_only`, et
la fonction de classement à appeler quand le Guard refuse une action pour
cause de manipulation.

## 10. Précisions (ajoutées par P1-05)

- **`shades/safety.py`** existe déjà avec les deux points d'accroche, appelés
  par `services/shades_service.py` :
  - `async check_input(bot, perceived) -> SafetyVerdict` — appelé en tête de
    `_turn()`, **avant** la porte (donc avant tout appel au rôle `gate`) ;
    P1-05 laisse tout passer. Un refus donne `decision["outcome"] = "blocked_input"`
    et aucun tour enregistré : à revoir si P1-06 veut tracer les tentatives
    (`shade_attempts`).
  - `async check_output(llm, text, *, guild_id, user_id, correlation_id) -> SafetyVerdict`
    — appelé par `shades/brain.py::run_turn` sur le texte final, **après** le
    linter, avant le rendu. P1-05 : blocklist automod puis
    `llm.moderate(..., feature="shades.output")`, fermé par défaut.
    `SafetyVerdict(allowed, reason, details)` ; `reason` et `details` vont dans
    `verdicts["output"]` ; un refus donne `outcome = "blocked_output"` et
    `flagged = True`. Garder la signature, remplacer le corps.
- **`shades/provenance.py::wrap(chunks, *, names) -> str`** est appelé par
  `shades/prompt.py::context_text` (deux fois : contexte antérieur, puis
  messages à traiter). P1-05 : balises fixes `<<label | untrusted author=… id=…>> … <<end>>`
  et `neutralize()` qui remplace `<<` / `>>` dans le texte des membres. P1-06
  remplace par des délimiteurs aléatoires par tour : penser à mettre à jour
  `CODE_RULES` dans `shades/prompt.py` (qui cite les balises `<< >>`) **en
  dehors du préfixe stable**, sinon le cache de prompt est perdu (le
  délimiteur change à chaque tour → le citer dans le message `user`, pas dans
  le `system`).
- Tests à réutiliser : `tests/shades/shade_fakes.py` (`FakeLLM` avec
  `flagged` / `moderation_error`, `FakeChannel`, `make_bot`, `drain`) et
  `tests/shades/test_service_flow.py` pour le parcours complet.
