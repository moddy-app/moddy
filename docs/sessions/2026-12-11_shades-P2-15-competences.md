# 2026-12-11 — Shades P2-15 : compétences (skills)

Branche `shades`. Brief : `docs/features/shades/sessions/P2-15-competences.md`
(aucune section « Précisions » présente).
Modèle utilisé : **Opus 5.5 (session de nuit, sous-agent)** (le brief prévoyait Sonnet).

## Ce qui a été fait

- **Compétences communes** (`shades/skills/*.md`, anglais) : `raid`,
  `distress`, `dispute`, `lost-member`, `event`, `moddy-modules`,
  `rules-writing`, `server-building`. En-tête `name`, `description`, `when`,
  `audience`, `language`, plus `critical` (raid, distress) et `keywords`
  (mots dans les 5 langues, pour la suggestion locale). Entre 1,4 et 2 Ko
  chacune.
- **`shades/skills.py`** (paresseux : importé au premier tour complet, par
  le handler, le panneau ou la synchro) :
  - lecture des fichiers une fois (version = empreinte du fichier) ;
  - index ;
  - synchro au démarrage vers `shade_skills`, idempotente ;
  - compétences du serveur : validation, contrôle, limites, cache LRU ;
  - visibilité staff ;
  - suggestion (mots-clés puis embeddings mis en cache) ;
  - injection critique ;
  - handler de `skills.read`.
- **Prompt** (`shades/prompt.py`) :
  - l'index des compétences communes publiques est dans le préfixe stable,
    après les règles Moddy (couche 2). Il reste identique octet pour octet,
    et la version de l'index entre dans `prompt_version` ;
  - `PromptInput.skill_text` ajoute un message système juste avant le rappel
    (couche 6). C'est là que va une compétence critique injectée.
- **Tour** (`services/shades_service.py::_full_turn`) : un appel à
  `skills.for_turn(...)`, qui ne lève jamais d'exception. Il ajoute en couche 5
  l'index des compétences du serveur et des compétences staff (en bloc de
  données), puis la ligne « skill probably useful here: … », et injecte au
  besoin une compétence critique. Ce qui a été suggéré ou injecté est noté
  dans `verdicts.skills`.
- **Action `skills.read`** (READ, shade, déclarée dans
  `shades/native_actions.py`, handler paresseux). Elle est offerte à chaque
  tour **en plus** des 8 outils (`ai_tools.EXTRA_TOOLS`), et son résultat peut
  aller jusqu'à 7 000 caractères (`ai_tools.LONG_RESULTS`).
- **Table `shade_skills`** (`db/base.py`) + `db/repositories/shade_skills.py`
  (`bot.db.skills`, construit au premier accès).
- **Synchro au démarrage** : `cogs/shades.py::cog_load` la lance en tâche de
  fond (`_sync_skills`), seulement si `SHADES_ENABLED`.
- **Contrôle** : `shades/custom/review.py::review_skill`, avec le kind
  `"skill"` et la consigne `_SKILL_EXTRA`. Il suit la même chaîne que la fiche
  et les règles (heuristiques, modération, contrôle de contournement) et
  refuse en cas d'échec.
- **`/config`** : `modules/configs/shades_skills_config.py`
  (`ShadesSkillsView`, persistante, `moddy:shades:skillcfg:{add,remove,back}`).
  - **Accès** : bouton « Compétences » à côté de « Modifier les règles »,
    dans l'écran de la shade du serveur (`moddy:shades:shade:skills`). L'écran
    d'accueil Shades est déjà à 40 composants.
  - **Ajout** : Modal V2 avec nom, description, quand, public (menu) et
    contenu. Un nom déjà pris remplace la compétence existante.
  - **Suppression et consultation** : un menu pour supprimer, et la liste des
    compétences communes.
- **i18n** dans les 5 langues :
  - `actions.skills.read.description` ;
  - `actions.reasons.skill_unknown` ;
  - `modules.shades.config.skills.*` ;
  - `modules.shades.config.shade.buttons.skills`.
- **Évaluation** : `shades/eval/cases/skills.jsonl`, 10 cas scriptés :
  - un par compétence commune ;
  - l'FAQ d'un admin ;
  - une compétence staff illisible dans un salon public.

  Le harnais accepte `setup.skills` (`FakeSkillsRepo` dans `memdb.py`).
- Tests : `tests/shades/test_skills.py` (28).

## Fichiers

Nouveaux :
- `shades/skills.py`, `shades/skills/*.md` (8) ;
- `db/repositories/shade_skills.py` ;
- `modules/configs/shades_skills_config.py` ;
- `shades/eval/cases/skills.jsonl` ;
- `tests/shades/test_skills.py` ;
- ce compte rendu.

Modifiés :
- code : `shades/prompt.py`, `shades/native_actions.py`,
  `shades/custom/review.py`, `actions/adapters/ai_tools.py`,
  `services/shades_service.py`, `cogs/shades.py`, `db/base.py`,
  `modules/configs/shades_shade_config.py`, `utils/persistent_views.py` ;
- évaluation : `shades/eval/harness.py`, `shades/eval/memdb.py`,
  `shades/eval/run.py`, `shades/eval/README.md` ;
- `locales/{fr,en-US,es-ES,pt-BR,de}.json` ;
- docs : `CLAUDE.md`, `docs/features/shades/PLAN.md` (§5.5 « Ce qui est
  construit », §19 q36), `docs/features/shades/README.md`, le brief P2-15
  (§7 coché), le brief P2-16 (§18 Précisions), `docs/infra/DATABASE.md`,
  `docs/integration/SHADES_INTEGRATION.md`, `docs/guides/ACTIONS.md`.

## API exposée

- **`shades.skills`** :
  - `Skill(name, description, when, audience, language, content, scope="common"|"guild", critical, keywords, version, author_id)` et `.staff` ;
  - `SkillError(code)` ;
  - `parse(text, *, scope)` ;
  - fichiers communs : `common()`, `common_by_name(name)`, `common_names()` ;
  - index : `prefix_block()` (couche 2, mis en cache), `version()` ;
  - serveur : `validate_guild(**fields)`, `async limit_for(bot, gid)`,
    `async save_guild_skill(bot, gid, *, name, description, when, audience, content, author_id, language="")`
    (renvoie `saved` ou un code), `async delete_guild_skill(bot, gid, name)`,
    `async guild_skills(bot, gid)` (LRU 256, TTL 300 s), `invalidate(gid)` ;
  - `async sync_common(bot) -> {"inserted", "updated", "deleted", "unchanged"}` ;
  - visibilité : `is_staff_channel(channel)`, `visible(skill, staff_channel)`,
    `resolve(name, guild, *, staff_channel)` ;
  - lignes du prompt : `layer_note(guild, *, staff_channel)`,
    `suggestion_note(names)`, `injected_text(skill)` ;
  - suggestion : `keyword_hits(text, skills)`, `cosine`,
    `async embeddings(bot, redis, texts)`,
    `async suggest(bot, redis, text, skills)`,
    `async for_turn(bot, redis, guild, channel, text, *, distress=False, correlation_id=None) -> TurnSkills(notes, injected, suggested, injected_name)` ;
  - action : `ReadParams(name)`, `async read_action(ctx, params)`.
- **Constantes** :
  - `STAFF_PERMISSION = "manage_messages"` ;
  - limites : `MAX_NAME = 32`, `MAX_DESCRIPTION = 150`, `MAX_WHEN = 200`,
    `MAX_CONTENT = 3000`, `MAX_GUILD_SKILLS_FREE = 5`,
    `MAX_GUILD_SKILLS_PREMIUM = 20` ;
  - suggestion : `SUGGEST_THRESHOLD = 0.45`, `CRITICAL_THRESHOLD = 0.55`,
    `MAX_SUGGESTIONS = 2`, `MIN_EMBED_CHARS = 12` ;
  - embeddings : `EMBED_TIMEOUT_S = 2.0`,
    `EMBED_MODEL = "text-embedding-3-small"`, `call_type="shades_skills"`.
- **`shades.custom.review.review_skill(bot, text, *, guild_id, user_id) -> Review`**.
  Codes de refus : `bypass`, `moderation`, `unavailable`, `too_long`.
- **`shades.prompt.PromptInput.skill_text`** (Optional[str]) ajoute un message
  système avant le rappel. L'ordre des messages devient donc
  `system / user / [system skill] / system reminder`.
- **`actions.adapters.ai_tools`** : `EXTRA_TOOLS = ("skills.read",)` et
  `LONG_RESULTS = {"skills.read": 7000}`.
- **Action `skills.read`** (READ, module `shades`, surface `shade`, paramètre
  `name`) :
  - **Réponse ok** : `data = {name, source: "moddy"|"server", content, note?}`
    et `done = {skill, source}`.
  - **Refus** : `skill_unknown` (inconnue, ou staff hors d'un salon staff).
- **Table `shade_skills`** :
  - colonnes : `id`, `guild_id` (NULL = commune), `name`, `description`,
    `when_text`, `audience` (`public` | `staff`), `language`, `content`,
    `version`, `author_id`, `created_at`, `updated_at` ;
  - index unique `((COALESCE(guild_id, 0)), name)`.

  Méthodes de `bot.db.skills` : `list_common`, `upsert_common`,
  `delete_common`, `list_guild`, `upsert_guild`, `delete_guild`, `get`.
- **Redis** : `shades:skills:emb:<sha256[:24]>` (vecteur JSON arrondi à
  5 décimales, 30 jours). Une même clé sert pour les descriptions et pour les
  requêtes.
- **`verdicts.skills`** dans `shade_turns` :
  `{"suggested": [...], "injected": name|None}`.
- **Identifiants personnalisés** : `moddy:shades:skillcfg:{add,remove,back}`
  et `moddy:shades:shade:skills`.
- **Pièges** :
  - **Imports** : `shades/skills/` (dossier) et `shades/skills.py` (module)
    coexistent ; `import shades.skills` donne le module (le dossier n'a pas de
    `__init__.py`). Ne jamais importer `shades.skills` en tête d'un module
    chargé au démarrage (budget RAM).
  - **Caches de processus** : le cache par serveur est global au processus.
    Le harnais d'évaluation l'invalide à chaque cas, et les tests appellent
    `skills._reset_for_tests()`.
  - **Préfixe stable** : changer un fichier `.md` change le préfixe (donc le
    cache de prompt des fournisseurs) au prochain déploiement, ce qui est
    voulu.
  - **Dashboard** : il ne doit pas écrire une compétence de serveur sans
    passer par le contrôle du bot.

## Critères de « terminé » (§7)

- [x] **Face à un raid simulé, la shade lit la compétence et propose les
  bonnes mesures.** C'est le cas `skills-fr-001` : trois messages de spam,
  puis « on se fait raid ».
  - **Ce que voit le modèle** : le mot-clé injecte `raid` en entier (le prompt
    contient « MODDY SKILL raid » et « pause invites »).
  - **Ce que fait la shade** : elle appelle `skills.read`, qui renvoie `ok`, et
    propose de suspendre les invitations, un slowmode et AltGuard.
  - **Limites** : le cas est scripté, ce qui prouve le chemin dans le code, pas
    le comportement d'un vrai modèle. Il reste à l'enregistrer en `--live`
    (rôle de l'équipe).
- [x] **Un admin ajoute une FAQ en compétence et la shade s'en sert.** C'est
  le cas `skills-fr-005` :
  - **Configuration du cas** : `setup.skills` crée la compétence `faq-roles`.
  - **Ce que voit le modèle** : l'index « SERVER SKILLS … faq-roles » est dans
    le prompt.
  - **Ce que fait la shade** : `skills.read` renvoie le contenu, et la réponse
    cite `#roles`.
  - **Tests unitaires** : l'enregistrement via le panneau (contrôle, limite,
    remplacement, invalidation du cache) est couvert par
    `test_save_checks_then_stores_and_invalidates` et
    `test_save_respects_the_limit_but_allows_a_replacement`.
- [x] **Tests et `make eval-shades` verts.**
  - Suite complète : `1 failed, 5997 passed, 2 skipped`. Le seul échec est
    l'échec autorisé
    `test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`.
  - `tests/test_persistent_views.py` : vert.
  - `shades.eval.run --replay` : `scripted: all pass` (113 cas scriptés, dont
    10 nouveaux), puis `OK`.

RAM : `import_kib` = **15838** (15834 avant la session, plafond 16384).
Tests de la session : 28 dans `tests/shades/test_skills.py`.

## Décisions (au plus restrictif, détail en PLAN §19 question 36)

- **Public staff** : un salon est staff quand tous ses lecteurs ont
  `manage_messages`, ce que les publics §8.8 doivent prouver (inconnu = non).
  Le salon staff configuré (P2-10) ne suffit pas.
- **Pas de fuite** : une compétence staff lue hors d'un salon staff répond
  `skill_unknown`, comme une compétence qui n'existe pas. Elle n'est pas non
  plus listée.
- **Source des compétences communes** : le bot les lit dans les fichiers, et
  la table n'en est qu'une copie pour le dashboard. Une base indisponible ne
  coûte donc rien aux compétences communes.
- **Où se fait la suggestion** : « la porte » qui suggère est l'étape juste
  avant le tour (`_full_turn`), pas `shades/gate.py`. Raisons : aucun coût
  pour un message que la porte refuse, et pas d'import dans `gate.py`.
- **Mots-clés d'abord** : un mot-clé trouvé suffit, sans appel d'embeddings
  (§14.2). Sinon, un seul appel groupé (requête + descriptions non encore en
  cache), limité à 2 s ; en cas d'échec, pas de suggestion pour ce tour.
- **Injection** : seules les compétences communes `critical` peuvent être
  injectées, jamais celles d'un serveur. `distress` l'est dès que la
  modération signale une détresse (en plus de `DISTRESS_NOTE`). Les deux le
  sont sur mot-clé ou à partir d'une similarité de 0,55.
- **Hors budget d'outils** : `skills.read` est ajoutée en plus des 8 outils,
  au lieu d'être `always_offer`. Le premier essai `always_offer` évinçait
  d'autres outils et cassait des cas d'évaluation existants.
- **Accès dans `/config`** : le bouton est dans l'écran de la shade du
  serveur, à côté des règles : ce sont les deux données écrites par l'admin
  qui entrent dans le prompt. L'écran d'accueil était à 40 composants
  (limite Discord).
- **Langue** : celle d'une compétence de serveur est celle du serveur
  (`guild_locale`), à titre informatif, sans champ dans le Modal (5
  composants au plus).
- **Limites** : 5 compétences par serveur, 20 en premium (§14.3
  « quelques-unes / plus ») ; 3 000 caractères de contenu. À ajuster par
  l'équipe.

## Écarts au plan

- En-tête enrichi de `critical` et `keywords` (non prévus au §5.5).
- Pas d'écriture par le dashboard tant qu'il n'existe pas de route interne
  qui fasse le contrôle (le contrat le dit).

## Icônes

Aucune icône manquante : `MODDY_SQUARE_MIN`, `BACK` et `INFO` existent déjà.

## Problèmes connus / suites

- **Évaluation** : les cas sont scriptés. L'équipe doit les rejouer et les
  enregistrer en `--live` pour vérifier qu'un vrai modèle lit la compétence de
  lui-même quand seule la suggestion est donnée.
- **Seuils** : 0,45 / 0,55 sont des estimations pour `text-embedding-3-small`,
  à calibrer sur des messages réels.
- **Passation (§9)** :
  - **Compétences les plus lues** : à compter dans `action_runs`
    (`action_id = 'skills.read'`, `params.name`), complété par
    `shade_turns.verdicts.skills` pour les suggestions et injections.
  - **Manques constatés** : pas encore de compétence staff commune (par
    exemple un « guide du modérateur ») ; les mots-clés des compétences sont
    à enrichir à partir des tours réels.
- L'échec préexistant `test_translate_button` est toujours là.
