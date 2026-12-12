# 2026-12-10 — Shades P2-09 : shades personnalisées et partage

Branche `shades`. Brief : `docs/features/shades/sessions/P2-09-shades-personnalisees.md`.
Modèle utilisé : **Opus 5.5** (le brief prévoyait Sonnet).

## Ce qui a été fait

- **Tables** (`db/base.py`, `_init_shades_tables`) : `shades` (fiche, alias,
  avatar en octets, version), `shade_deployments` (une ligne par serveur,
  `guild_id` PK, identité d'avant, état de l'identité), `shade_guild_rules`
  (règles plus strictes, versionnées). Repository
  `db/repositories/custom_shades.py` (`bot.db.custom_shades`) ;
  `shade_memories.delete_shade_notes`.
- **Contrôle** (`shades/custom/review.py`) : fiche (schéma, complète, nom
  réservé, longueur, heuristiques d'injection locales, modération, contrôle
  « contournement » par le rôle `judge`, données clôturées par un nonce),
  règles du serveur (mêmes étapes, le contrôleur n'accepte que des
  restrictions), avatar (type, taille, décodage, SafeSearch `profile=True`).
  Tout échec = refus. Série de refus (3 en 24 h) journalisée.
- **Opérations et droits** (`shades/custom/manage.py`) : créer (depuis un
  préréglage), modifier la fiche / l'avatar, supprimer (propriétaire),
  déployer (propriétaire + *Gérer le serveur* sur chaque serveur + accès à
  l'identité), retirer / règles / réessayer (*Gérer le serveur*), crochets du
  module (pause, reprise, suppression de la config).
- **Incarnation** (`shades/incarnation.py`) : application du surnom et de
  l'avatar via `apply_customization(source="shade")` après sauvegarde de
  l'identité du serveur, restauration, propagation serveur par serveur
  (2 s d'écart, `rate_limited` → 30 s puis un nouvel essai, un échec n'arrête
  pas les autres). Ne lève jamais.
- **Résolution** (`shades/custom/resolve.py`) : la shade et les règles du
  serveur en cache (LRU 60 s → Redis `shades:guild_shade:{guild_id}` 1 jour →
  une lecture SQL seulement si Redis n'a rien) ; accès perdu = Moddy et
  restauration en tâche de fond. Le listener (`cogs/shades.py`) se réveille
  sur les noms de la shade du serveur ; un id inconnu = silence. Le tour
  (`services/shades_service.py`) utilise la shade du serveur partout (nom,
  fiche, mémoire, télémétrie, `prompt_version`) et ses règles
  (`PromptInput.guild_rules`, préfixe stable, après les règles du code).
- **Config** : `shade_id` accepte l'id décimal d'une shade ; `validate_config`
  exige un déploiement actif correspondant. `ModuleBase.on_config_deleted`
  (nouveau crochet, appelé par `delete_module_config`).
- **bot_customization** : `managing_shade()`, panneau « identité gérée par la
  shade `<nom>` », champs surnom / avatar retirés du modal, refus
  `managed_by_shade` côté dashboard.
- **Éditeur** (`modules/configs/shades_shade_config.py`) : `/config` → Shades
  → *Shade du serveur* ; préréglages, modals V2 (création, fiche, avatar
  FileUpload, règles), déployer / retirer / supprimer (confirmation) /
  réessayer ; vue persistante + DynamicItems, enregistrés dans
  `utils/persistent_views.py`. i18n dans les 5 langues.
- **Tests** : `tests/shades/test_custom_shades.py` (56 tests) +
  `tests/shades/custom_fakes.py`.

## Fichiers

Nouveaux : `db/repositories/custom_shades.py`, `shades/custom/__init__.py`,
`shades/custom/{review,manage,resolve,rules}.py`, `shades/incarnation.py`,
`modules/configs/shades_shade_config.py`, `tests/shades/custom_fakes.py`,
`tests/shades/test_custom_shades.py`, ce compte rendu.

Modifiés : `db/base.py`, `db/repositories/shade_memories.py`,
`shades/config.py`, `shades/prompt.py`, `modules/module_manager.py`,
`modules/shades.py`, `modules/bot_customization.py`,
`modules/configs/bot_customization_config.py`,
`modules/configs/shades_config.py`, `services/shades_service.py`,
`cogs/shades.py`, `utils/persistent_views.py`, `locales/*.json`,
`CLAUDE.md`, `docs/features/BOT_CUSTOMIZATION.md`, `docs/features/SHADES.md`,
`docs/features/shades/{PLAN,README}.md`, briefs P2-10 / P2-16 / P2-19,
`docs/infra/DATABASE.md`, `docs/integration/{SHADES_INTEGRATION,REDIS_COMMUNICATION}.md`.

## API exposée

- `bot.db.custom_shades` : `create_shade`, `get_shade(id, with_avatar=)`,
  `shades_of`, `count_owned`, `update_sheet`, `set_avatar`, `delete_shade`,
  `deployment`, `previous_avatar`, `deployments_of`, `upsert_deployment`,
  `save_previous_identity`, `set_identity_state`, `deactivate`,
  `delete_deployment`, `current_rules -> (version, rules)`, `save_rules`.
- `shades.custom.manage` : `create`, `edit_sheet`, `set_avatar`, `delete`,
  `deploy`, `undeploy`, `retry_identity`, `set_rules`, `on_module_state`,
  `on_module_deleted`, `can_manage_guild` → `Outcome(ok, code, data)`.
- `shades.custom.review` : `review_sheet`, `review_rules`, `review_avatar` →
  `Review(ok, code, reason, sheet)` ; `refusal_codes()`.
- `shades.custom.resolve` : `get(bot, guild_id)`, `cached(guild_id)`,
  `shade_in(entry, shade_id)`, `invalidate`, `warm`, `rules_for`,
  `describe`, `GuildShade`.
- `shades.custom.rules` : `parse_lines`, `normalize`, `prompt_block`,
  `MAX_RULES`, `MAX_RULE_LENGTH`.
- `shades.incarnation` : `apply`, `restore(delete_after=)`, `propagate(sleep=)`.
- `services.shades_service` : `shade_for(bot, guild_id)`, `rules_for(bot, guild_id)`.
- `shades.prompt` : `stable_prefix(shade, guild_rules=())`,
  `prompt_version(shade, guild_rules=())`, `PromptInput.guild_rules`.
- `modules.bot_customization.managing_shade(bot, guild_id)` ; erreur
  dashboard `managed_by_shade`.
- `ModuleBase.on_config_deleted()`.

## Critères de « terminé » (§7)

- [x] Un serveur premium crée « Pixel » ; le bot y prend son nom et son
  avatar, répond à « Pixel » ; à la désactivation l'identité précédente
  revient — `test_pixel_end_to_end` (création, avatar, déploiement, PATCH
  `nick=Pixel` + avatar, réveil sur « Pixel tu dors ? », pause → surnom
  d'avant et avatar remis à `null`).
- [x] Une fiche de contournement est refusée —
  `test_bypass_sheet_refused_before_any_model_call`,
  `test_bypass_seen_by_the_checker_is_refused`,
  `test_a_loosening_rule_is_refused`.
- [x] Tests verts : suite complète 5754 passés, 2 ignorés. Le seul échec,
  `tests/test_translate_button.py::TestDefaultEnabled::test_runs_where_nothing_is_stored_and_can_be_paused`,
  existait avant et n'a rien à voir (désélectionné). Budget RAM d'import :
  16362 Kio / 16384 (tous les nouveaux modules sont importés à l'usage).

## Décisions (au plus restrictif, détail en PLAN §19 question 30)

- Avatar stocké en octets (BYTEA ≤ 2 Mio) au lieu d'une URL : les URL de
  pièces jointes Discord expirent.
- Seuls le surnom et l'avatar sont gérés par la shade.
- L'avatar de la shade ne remplace celui du serveur que si l'ancien a pu être
  sauvegardé.
- `change_nickname` vérifié (Discord, *Modify Current Member*) : requis pour
  le surnom, pas pour l'avatar ; déjà déclaré par `bot_customization`.
- Contrôle de contournement par le rôle `judge` existant (pas de nouveau rôle
  au catalogue).
- Pas de co-propriété ni de galerie (question 2 reste ouverte).
- Le niveau de mémoire `shade` n'est pas ouvert ; supprimer une shade efface
  ses notes ; une suppression s'arrête si une restauration échoue.
- Règles du serveur pas encore combinées avec `memory.export_cap`.

## Suites

- Signalement à l'équipe d'une série de refus : P2-16 (précision ajoutée).
- Éditeur côté dashboard : contrat en `SHADES_INTEGRATION.md` §4 ter ; il
  doit passer par une tâche du bot (pas encore de type de tâche dédié).
- Icône : aucune icône manquante bloquante ; une icône « règles » dédiée
  serait plus claire que le crayon (`EDIT`) utilisé pour l'instant (version
  blanche + `_dark`).
- `make eval-shades-live` n'a pas été relancé (le prompt ne change que si un
  serveur a des règles).
