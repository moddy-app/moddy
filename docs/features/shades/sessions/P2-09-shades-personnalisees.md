# P2-09 — Shades personnalisées et partage

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13), et les comptes rendus de P2-08
> (et P2-06 si faite).
>
> Modèle : **Sonnet** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Suivre le **déroulé imposé** (§3 b) et lire la section
> « 10. Précisions » en fin de fichier si elle existe. En cas de blocage
> sérieux, s'arrêter et le signaler : la session sera reprise sur Opus.

## 1. Objectif

Un serveur peut avoir **sa propre shade** (nom, avatar, fiche), qui **est** le
membre bot sur ce serveur grâce à `bot_customization`, avec restauration de
l'identité précédente ; une shade peut être déployée sur **plusieurs
serveurs** par son propriétaire ; le serveur peut ajouter des règles plus
strictes que la charte.

## 2. Prérequis

P2-08 (fiche et réglages).

## 3. À lire

- **Plan** : **§2 en entier** (2.1 entité, 2.2 ce qu'une shade emporte,
  **2.3 incarnation via `bot_customization`**), §3.3 / §3.4 (fiche), **§8.3**
  (la fiche est contrôlée : modération + vérification de contournement sur le
  modèle de `/automod/rules_check`, nom et avatar par SafeSearch), §7 bis
  (règles du serveur plus strictes, `shade_guild_rules`), §9.3 (mémoire entre
  serveurs), §13 (`shades`, `shade_deployments`, `shade_guild_rules`).
- **Guides / features** : `docs/features/BOT_CUSTOMIZATION.md`,
  `docs/guides/PREMIUM.md`, `docs/guides/MODALS_V2.md`, `docs/guides/DESIGN.md`,
  `docs/guides/PERSISTENT_VIEWS.md`, `docs/guides/DISCORD_PERMISSIONS.md`.
- **Code** : `modules/bot_customization.py` (`apply_customization`,
  `has_identity_access`, gestion `rate_limited`),
  `modules/configs/bot_customization_config.py`,
  `internal_api/routes/automod.py` + `automod/rules_check.py`,
  `services/automod_image_service.py` (SafeSearch), `shades/builtin.py`.

## 4. Périmètre

**Inclus** : tables `shades`, `shade_deployments` (un déploiement par
serveur), `shade_guild_rules` ; `shades/incarnation.py` (appliquer / retirer
l'identité via `apply_customization`, mémoriser et restaurer l'identité
précédente, propagation en tâche de fond serveur par serveur) ; éditeur de
fiche dans `/config` (Modals V2, modèles prédéfinis) ; contrôle de la fiche
(modération + contournement + SafeSearch) ; panneau `bot_customization` qui
affiche « identité gérée par la shade <nom> » ; règle premium (sans accès :
Moddy) ; déploiement multi-serveurs par le propriétaire (*Gérer le serveur*
requis sur chaque serveur) ; règles plus strictes du serveur (modérées,
versionnées) ; noms / alias de la shade utilisés par `wake.py`.

**Exclus** : galerie publique, co-propriétaires (à trancher, §2.1 / §19) ;
plusieurs shades par serveur (hors périmètre, §2.3).

## 5. Travail détaillé

- La config du module garde `shade_id` ; les réglages propres au serveur
  vont dans `shade_deployments`.
- Une fiche refusée **n'est pas enregistrée** ; refus en série → signal au
  veilleur (P2-16 si fait, sinon journal).
- Modifier la shade met à jour l'identité sur tous ses serveurs, en
  respectant les limites de débit ; un échec n'empêche pas les autres.
- Désactiver le module ou changer de shade **restaure** l'identité précédente.
- Vérifier au moment du dev si le surnom demande `change_nickname`
  (non vérifié dans le plan).
- Mémoire : une shade emporte ce que §2.2 / §9.3 autorisent, jamais le
  contenu d'un autre serveur.

## 6. Tests

Schéma et contraintes (un déploiement par serveur) ; contrôle de fiche
(refus de contournement) ; incarnation (application, restauration,
propagation avec échecs partiels, `rate_limited`) ; accès premium ; droits du
propriétaire ; règles du serveur (seulement plus strictes) ; `wake.py` avec
les noms de la shade ; vues persistantes.

## 7. Critères de « terminé »

- [ ] Un serveur premium crée « Pixel », le bot prend son nom et son avatar
      sur ce serveur, répond à « Pixel » ; à la désactivation, l'identité
      précédente revient.
- [ ] Une fiche de contournement est refusée.
- [ ] Tests verts.

## 8. Documentation

`docs/features/BOT_CUSTOMIZATION.md` (identité gérée par une shade) ;
`docs/infra/DATABASE.md` ; `docs/integration/SHADES_INTEGRATION.md` (tables,
éditeur pour le dashboard) ; `CLAUDE.md` ; `PLAN.md` §2 ; compte rendu + tableau.

## 9. Passation

Questions restées ouvertes (co-propriété, galerie) ajoutées à §19.

## 10. Précisions (ajoutées par P2-06)

- **Ce qui existe** (`shades/memory/`, PLAN §9 « Implémenté en P2-06 »,
  compte rendu `docs/sessions/2026-12-10_shades-P2-06-memoire-structuree.md`) :
  table `shade_memories` (colonnes de §9.2), `shade_memory_scopes`, actions
  `memory.remember` / `forget` (LOW) et `memory.list` (READ), rappel borné
  dans la part `memory_tokens` du contexte (`store.recall`), effacement branché
  sur `privacy.erase_my_data` (`register_eraser("memory")`).
- **Niveau `shade`** : prévu dans le schéma (`LEVELS`, `SUBJECT_TYPE`,
  `MAX_PER_SUBJECT["shade"] = 100`, catégories fact / event / relation) mais
  **refusé à l'écriture** (`WRITABLE_LEVELS`) et jamais rappelé
  (`scopes.usable_here` → False). L'ouvrir : l'ajouter à `WRITABLE_LEVELS`
  et à `params.Level`, définir le sujet (`subject_type="shade"`,
  `subject_id` = id numérique de la shade ?) et la règle de rappel.
- **`shade_id`** : chaque note porte `shade_id` (aujourd'hui toujours
  `moddy`, `ctx.via_shade`). La portée `same_shade` compare ce champ : une
  shade personnalisée doit avoir un id stable, jamais réutilisé.
- **Supprimer par shade** (`/shades memory`) n'existe pas encore (une seule
  shade) : ajouter un bouton `moddy:shades:mem:<owner>:wipe_shade:<…>` et
  `repo.delete_user_notes(..., shade_id=)` ; la suppression d'une shade doit
  supprimer ses notes (PLAN §9.4).
- Plafond serveur `memory.export_cap` déjà en config ; les règles plus
  strictes (`shade_guild_rules`) devront s'y combiner par le plus étroit
  (`schema.narrowest`).

## 11. Précisions (ajoutées par P2-08)

- **Schéma final de la fiche** : `shades/model.py::PersonalitySheet`
  (version `SCHEMA_VERSION = 1`, `extra="forbid"`), décrit champ par champ
  dans `docs/integration/SHADES_INTEGRATION.md` §4 bis ; schéma JSON pour le
  formulaire du dashboard : `shades.model.json_schema()`. Valider une fiche
  reçue avec `shades.model.parse(data)` (lève `pydantic.ValidationError`).
  Ne pas recopier les bornes ailleurs.
- **Fiche utilisable** : `shades.model.check_complete(sheet) == []` (nom,
  3 traits, 3 exemples). Un brouillon peut être partiel ; une shade ne doit
  pas être déployée sur une fiche incomplète.
- **Mode simple** : `shades.model.SIMPLE_SETTINGS` (9 chemins). Liste
  complète et lieu d'application : `shades.model.SETTINGS`.
- **Modèles de départ** : `shades/personality/presets.py::PRESETS`
  (`archivist`, `big_sister`, `bartender`, `captain`), des
  `PersonalitySheet` complètes ; copier puis `shades.model.merged(preset,
  changes)`.
- **Où brancher la shade d'un serveur** :
  `services/shades_service.py::shade_for(bot, guild_id)` (renvoie `MODDY`
  aujourd'hui). Construire la shade avec
  `shades.builtin.BuiltinShade.from_sheet(shade_id, sheet)` (ou une classe
  avec les mêmes attributs : `id`, `name`, `aliases`, `sheet`,
  `personality`, `reminder`, `drift_reminder`, `policy`, `unicode_emojis`,
  `wake_names()`). Le réveil (`cogs/shades.py`, `shades_service` lignes
  `MODDY.wake_names()`) et `_recall_memory(shade_id=MODDY.id)` utilisent
  encore Moddy : à faire passer par la shade du serveur. Ce chemin est
  appelé à chaque message : **pas de requête SQL**, mettre la fiche du
  serveur en cache (Redis ou mémoire bornée).
- **Versions** : `sheet.digest()` change quand, et seulement quand, la fiche
  change ; `shades.builtin.prompt_version(shade)` ajoute un hachage du texte
  compilé. Le compilé est en cache par empreinte (64 fiches).
- **Bac à sable** : `shades.prompt.build` + `shades.brain.run_turn` avec une
  `BuiltinShade.from_sheet(...)` ; l'éval montre comment
  (`shades/eval/harness.py::case_shade`, `setup.sheet`).
- **Nouveau réglage** : l'ajouter à `SETTINGS`, à la compilation
  (`shades/personality/compile.py`), et lui écrire un cas `script` + un cas
  sans `script` dans `shades/eval/cases/personality.jsonl` (clé
  `settings`) ; sinon `make eval-shades` échoue.
- **Budget RAM** : ≈ 34 Ko de marge à l'import. Ne pas importer
  `shades.model` au niveau module dans ce que le bot charge au démarrage ;
  importer au premier usage (comme `BuiltinShade.sheet`).
- **Jugements** : la fiche compilée dit déjà de ne jamais retenir ni dire de
  jugement sur un membre ; une fiche personnalisée ne peut pas l'enlever.
