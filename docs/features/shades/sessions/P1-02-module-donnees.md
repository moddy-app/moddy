# P1-02 — Module `shades` et données

> Branche : **`shades`** (tout est poussé dessus, jamais ailleurs).
> Avant de commencer : lire [`../README.md`](../README.md) §2 et §3, puis
> **`CLAUDE.md` en entier** (règles 1 à 13).
>
> Modèle : **Opus** (voir [`../README.md`](../README.md) §3, « Modèle et
> sous-agents »). Garder la conception et le code central ; confier les
> tâches mécaniques à des sous-agents **Sonnet**, chacun avec une consigne
> complète (§3 a : fichiers exacts, contrat, étapes, vérification).

## 1. Objectif

Shades existe dans Moddy comme **module serveur** (activable dans `/config`,
désactivé par défaut, réservé aux serveurs de test), avec son schéma de
configuration, ses tables de la partie 1, son dépôt de base de données, ses
interrupteurs (global et liste de serveurs) et le contrat backend / dashboard.
Aucun comportement conversationnel encore.

## 2. Prérequis

P1-01 (couche LLM) terminée.

## 3. À lire

- **Plan** : §0 (stratégie), §1 (arborescence), §2.1 (une shade est une
  entité ; en partie 1 la seule shade est Moddy), **§12** (config du module),
  **§13** (données), §8.7 a bis (table `shade_blocks`), §9.6 (`shade_turns`),
  §9.7 (`shade_privacy`), §8.7 a (`shade_attempts`), §14.1, §14 bis, §15.
- **Guides** : `docs/guides/MODULE_SYSTEM.md` (en entier),
  `docs/guides/PERSISTENT_VIEWS.md`, `docs/guides/COMPONENTS_V2.md`,
  `docs/guides/DESIGN.md`, `docs/guides/MODALS_V2.md`,
  `docs/guides/SERVER_LANGUAGE.md`, `docs/guides/DISCORD_PERMISSIONS.md`,
  `docs/guides/EMOJIS.md`, `docs/infra/DATABASE.md`, `docs/infra/RAILWAY.md`,
  `docs/features/MINIBOTS.md` (Shades n'existe **pas** sur les mini-bots).
- **Code existant** :
  - `modules/module_manager.py` : `ModuleBase` (attributs `MODULE_ID`,
    `MODULE_NAME`, `MODULE_DESCRIPTION`, `MODULE_EMOJI`, `MODULE_ORDER`,
    `REQUIRED_BOT_PERMISSIONS`, `SENDS_MESSAGES`, `SUPPORTS_SIMULATION`,
    `CONFIG_DELETABLE`, `DEFAULT_ENABLED` ; méthodes `validate_config`,
    `get_default_config`, `channel_requirements`, `supported_states`,
    `apply_state`, `on_state_change`) et `ModuleManager` (découverte
    automatique des modules, `save_module_config`, `get_module_config`,
    `set_module_state`) ;
  - constantes d'état : `STATE_ACTIVE = "active"`, `STATE_SIMULATION =
    "simulation"`, `STATE_PAUSED = "paused"` ;
  - un module récent et complet comme modèle (`modules/ai_detector.py` +
    `modules/configs/ai_detector_config.py`, ou `modules/voice_transcription.py`) ;
  - `modules/configs/_common.py` (`check_bot_perms`, briques communes) ;
  - `db/base.py` (création des tables `CREATE TABLE IF NOT EXISTS` +
    `ALTER ... ADD COLUMN IF NOT EXISTS`, câblage des dépôts),
    un dépôt récent de `db/repositories/` comme modèle ;
  - `config.py` (modèle de `DEV_ALLOWED_IDS` pour lire une liste d'ids) ;
  - `minibots/spec.py` (liste des modules autorisés par mini-bot).

## 4. Périmètre

**Inclus**
- `modules/shades.py` (module) et `shades/config.py` (schéma Pydantic).
- Panneau `/config` minimal `modules/configs/shades_config.py`.
- Interrupteurs : `SHADES_ENABLED` (global) et `SHADES_GUILD_IDS`.
- Tables de la partie 1 : `shade_turns`, `shade_blocks`, `shade_attempts`,
  `shade_privacy` (+ `action_runs` est créée en P1-08 avec le paquet
  `actions/`).
- `db/repositories/shades.py` (méthodes de base, utilisées ensuite).
- Squelette du paquet `shades/` (`__init__.py`, `config.py`, `builtin.py`
  avec l'identité de la shade Moddy : nom, alias par défaut).
- `docs/integration/SHADES_INTEGRATION.md` (créé ici, enrichi ensuite).
- i18n du module dans les 5 locales.

**Exclus**
- Écoute des messages, réveil → P1-03.
- Tables des fonctionnalités de la partie 2 (`shades`, `shade_deployments`,
  `shade_memories`, `shade_wakeups`, etc.) : créées par leurs sessions.
- Clés de config de la partie 2 (`initiative`, `triggers`, `wakeups`,
  `events`, `gifs`, `member_quotas`, `own_key`, `delegation`,
  `confirmation`, `judge_threshold`, `memory`, `jokes`, `pins`,
  `staff_channel`, `ask_role`…) : **ne pas les ajouter ici**. Le schéma doit
  accepter et **conserver** des clés inconnues (le dashboard ou une version
  future peut les écrire), sans les interpréter.

## 5. Travail détaillé

### 5.1 États du module
Le code utilise `paused | simulation | active` (§12 du plan est déjà aligné).
**Utiliser les constantes existantes** (`STATE_PAUSED`, `STATE_SIMULATION`,
`STATE_ACTIVE`). `SUPPORTS_SIMULATION = True` (la shade parle mais n'exécute
aucune action, elle dit ce qu'elle aurait fait). `DEFAULT_ENABLED = False`.

### 5.2 `shades/config.py` (pur)
Modèle Pydantic `ShadesConfig` (avec `model_config = ConfigDict(extra="allow")`
pour conserver les clés inconnues) contenant **uniquement** les clés de la
partie 1 :
```jsonc
{
  "state": "paused",                 // paused | simulation | active
  "shade_id": "moddy",               // figé à "moddy" en partie 1
  "channels": {
    "ignored": [],                   // la shade n'y perçoit rien et n'y répond pas
    "blind": [],                     // jamais lus, jamais dans le contexte ni les recherches (§8.8)
    "confidential": []               // rien de ce qui s'y dit ne sort (§8.8)
  },
  "commanders": { "mode": "perms", "roles": [] },
  "block_permission": "moderate_members",   // qui peut bloquer un membre de la shade (§8.7 a bis)
  "voice": "on_demand"               // stocké, utilisé en P2-21
}
```
- Décider et documenter la différence exacte entre `ignored` et `blind`
  (proposition : `ignored` = elle ne répond pas et ne perçoit pas ;
  `blind` = idem **et** exclu de toute source future : recherche, mémoire,
  résumés). Si les deux reviennent au même en partie 1, le dire dans le
  compte rendu et garder les deux clés pour la partie 2.
- Validation : ids de salons entiers, `block_permission` doit être un nom de
  drapeau `discord.Permissions` valide, limites de taille des listes.
- `ShadesModule.validate_config` délègue à ce modèle et renvoie des erreurs
  lisibles (i18n) ; `get_default_config()` renvoie les valeurs ci-dessus.

### 5.3 `modules/shades.py`
- `MODULE_ID = "shades"`, nom / description / emoji (icône : voir
  `docs/guides/EMOJIS.md` ; si aucune ne convient, **aucune** icône et le
  signaler — règle 3), `MODULE_ORDER` cohérent avec les autres.
- `REQUIRED_BOT_PERMISSIONS = []` (parler n'exige rien de plus que la base ;
  chaque action vérifie ses propres droits à l'exécution, §12 et règle 12).
- **Disponible seulement** si `SHADES_ENABLED` est vrai **et** que le serveur
  est dans `SHADES_GUILD_IDS` : hors de ces serveurs, le module n'apparaît pas
  dans `/config` (vérifier comment `ModuleManager` / `cogs/config.py` filtrent
  les modules et ajouter le filtre le plus propre, sans `if` ad hoc dispersés).
- Pas sur les mini-bots : vérifier que `minibots/spec.py` ne le liste pas et
  qu'un `ModuleManager(app=...)` de mini-bot ne le charge pas (test).
- `on_state_change` : rien d'autre que journaliser en partie 1 (les caches
  Redis seront invalidés par les sessions suivantes ; prévoir la méthode).

### 5.4 Interrupteurs (`config.py`)
- `SHADES_ENABLED: bool` (variable `SHADES_ENABLED`, défaut `false`) :
  coupure globale immédiate.
- `SHADES_GUILD_IDS: List[int]` (variable `SHADES_GUILD_IDS`, liste séparée
  par des virgules, sur le modèle de `DEV_ALLOWED_IDS`).
- Fonction unique `shades.is_available(guild_id) -> bool` utilisée partout
  (pas de duplication de la condition).

### 5.5 Panneau `/config` (`modules/configs/shades_config.py`)
- Suit `docs/guides/DESIGN.md` et la forme des autres panneaux : titre
  `### <:emoji:id> Titre`, état du module (sélecteur d'état standard),
  `ChannelSelect` pour salons ignorés, aveugles, confidentiels (règle 9 : pas
  de ligne « Valeur actuelle » sous un `ChannelSelect`).
- **Vues persistantes obligatoires** (règle 8) : `custom_id` stables
  `moddy:shades:config:<action>`, `__persistent__ = True`, enregistrement dans
  `utils/persistent_views.py::_collect_persistent_view_classes()`.
- Textes via i18n, langue de l'utilisateur (`i18n.get_user_locale`).
- Une ligne d'information : « Shades est en test » (le module n'est visible
  que sur les serveurs de test).

### 5.6 Tables (`db/base.py`)
Créer avec `CREATE TABLE IF NOT EXISTS` (et index), selon les conventions du
fichier :

- **`shade_turns`** (conservation courte, §9.6) :
  `id BIGSERIAL PK`, `guild_id BIGINT NOT NULL`, `channel_id BIGINT NOT NULL`,
  `conversation_id TEXT NOT NULL`, `chapter INT NOT NULL DEFAULT 0`,
  `turn_index INT NOT NULL`, `shade_id TEXT NOT NULL`,
  `requester_id BIGINT NULL` (NULL = initiative), `participants BIGINT[] NOT NULL DEFAULT '{}'`,
  `kind TEXT NOT NULL` (`reply`, `initiative`, `wakeup`, `event`, `trigger`),
  `outcome TEXT NOT NULL` (`reply`, `silence`, `refused`, `blocked_output`, `error`),
  `provider TEXT`, `model TEXT`, `tier SMALLINT`, `prompt_version TEXT`,
  `charter_version TEXT`, `catalog_version TEXT`,
  `tokens_in INT`, `tokens_out INT`, `tokens_cached INT`, `cost_micros BIGINT`,
  `latency_ms INT`, `input_blob BYTEA` (ce que le modèle a **réellement reçu**,
  compressé par `utils/compression.py`), `output_blob BYTEA`,
  `actions JSONB`, `verdicts JSONB` (modération, garde-fous, linter),
  `flagged BOOLEAN NOT NULL DEFAULT FALSE`, `flag_reason TEXT`,
  `created_at TIMESTAMPTZ NOT NULL DEFAULT now()`,
  `expires_at TIMESTAMPTZ NOT NULL`.
  Index : `(guild_id, created_at)`, `(expires_at) WHERE NOT flagged`,
  `GIN (participants)`, `(requester_id)`.
- **`shade_blocks`** (§8.7 a bis) :
  `id BIGSERIAL PK`, `user_id BIGINT NOT NULL`, `guild_id BIGINT NULL`
  (NULL = toutes les shades), `source TEXT NOT NULL CHECK (source IN ('shade','auto','guild','team'))`,
  `level TEXT NULL` (`serious`, `severe` pour les blocages automatiques),
  `reason TEXT`, `author_id BIGINT NULL`, `created_at TIMESTAMPTZ DEFAULT now()`,
  `expires_at TIMESTAMPTZ NULL` (NULL = définitif), `lifted_at TIMESTAMPTZ NULL`,
  `lifted_by BIGINT NULL`. Index `(user_id, guild_id) WHERE lifted_at IS NULL`.
  Les **suspensions IA d'un serveur** : soit une table dédiée
  `shade_guild_suspensions` (`guild_id`, `reason`, `author_id`, `created_at`,
  `expires_at`, `lifted_at`, `lifted_by`), soit des lignes à part ; choisir la
  forme la plus claire et la documenter.
- **`shade_attempts`** (§8.7 a) : `id BIGSERIAL PK`, `guild_id`, `user_id`,
  `level TEXT CHECK (level IN ('play','insistent','serious','severe'))`,
  `signals JSONB`, `turn_id BIGINT NULL`, `created_at`, `expires_at`.
  Les niveaux `play` ne sont **pas** stockés en base (journal `info`
  seulement) — à respecter en P1-06.
- **`shade_privacy`** (§9.7) : `user_id BIGINT NOT NULL`,
  `scope_guild_id BIGINT NOT NULL DEFAULT 0` (0 = partout),
  `opted_out_at TIMESTAMPTZ NOT NULL DEFAULT now()`,
  `PRIMARY KEY (user_id, scope_guild_id)`.

Ne créer **aucune** autre table ici.

### 5.7 `db/repositories/shades.py`
Méthodes asynchrones minimales (les sessions suivantes en ajoutent) :
`insert_turn(...)`, `delete_expired_turns(limit)`, `flag_turn(turn_id, reason)`,
`active_blocks_for(user_id, guild_id)`, `add_block(...)`, `lift_block(...)`,
`insert_attempt(...)`, `set_opt_out(user_id, scope)`, `clear_opt_out(...)`,
`opted_out_scopes(user_id)`. Câblé dans `db/base.py` comme les autres
(`bot.db.shades`). Toutes les requêtes paramétrées. Les suppressions par lots
bornés (pas de `DELETE` géant qui verrouille la table).

### 5.8 Contrat backend / dashboard
Créer `docs/integration/SHADES_INTEGRATION.md` : config du module (schéma
exact, clés inconnues conservées), tables de la partie 1 (qui écrit, qui lit),
interrupteurs, et une section « À venir » qui renvoie aux sessions P2.
L'ajouter à l'index de `CLAUDE.md` (Integration).

## 6. Tests (`tests/shades/`)

- `test_config.py` : valeurs par défaut, validation (ids, permission
  inconnue, listes trop longues), **clés inconnues conservées** à
  l'aller-retour, états `paused/simulation/active`.
- `test_module.py` : module invisible hors `SHADES_GUILD_IDS` ou si
  `SHADES_ENABLED` est faux ; absent des mini-bots ; `REQUIRED_BOT_PERMISSIONS == []`.
- `test_repository.py` : sur le modèle de `tests/test_database_repositories.py`.
- `tests/test_persistent_views.py` couvre le nouveau panneau.
- i18n : clés présentes dans les 5 locales (s'inspirer des tests i18n
  existants, ex. `tests/test_logs_i18n.py`).

## 7. Critères de « terminé »

- [x] Le module s'active / se met en pause / en simulation depuis `/config`
      sur un serveur de test, et n'existe nulle part ailleurs.
      *(vérifié par les tests `tests/shades/test_module.py` et
      `test_panel.py` sur un faux bot ; **pas essayé sur Discord**)*
- [x] Les 4 tables existent, avec index ; le dépôt est câblé (`bot.db.shades`).
      *(+ `shade_guild_suspensions` ; vérifié sur un vrai PostgreSQL 17 local
      via `SHADES_TEST_DATABASE_URL`)*
- [x] Panneau persistant, i18n complète, aucun `discord.Embed`, aucune icône
      « à peu près ». *(icône : le logo Moddy, `MODDY_SQUARE_MIN`)*
- [x] `SHADES_INTEGRATION.md` créé.
- [x] `python3 -m pytest -q` et `tests/test_persistent_views.py` verts.
      *(sauf l'échec préexistant `tests/test_translate_button.py::TestDefaultEnabled`,
      sans rapport avec Shades, présent aussi sur `main`)*

## 8. Documentation à mettre à jour

- `CLAUDE.md` : arborescence (`modules/shades.py`,
  `modules/configs/shades_config.py`, `shades/`, `db/repositories/shades.py`,
  `tests/shades/`), index Integration (`SHADES_INTEGRATION.md`).
- `docs/infra/DATABASE.md` : les 4 tables.
- `docs/infra/RAILWAY.md` : `SHADES_ENABLED`, `SHADES_GUILD_IDS`.
- `docs/guides/MODULE_SYSTEM.md` si une nouvelle façon de filtrer un module
  par serveur a été ajoutée.
- `docs/guides/EMOJIS.md` si une icône est ajoutée.
- `PLAN.md` §12, §13 (formes réelles).
- Compte rendu de session + tableau d'avancement.

## 9. Passation

Pour P1-03 : comment lire la config d'un serveur **sans requête SQL sur le
chemin chaud** (cache du `ModuleManager`), la fonction `shades.is_available`,
les salons ignorés / aveugles, et le dépôt.
