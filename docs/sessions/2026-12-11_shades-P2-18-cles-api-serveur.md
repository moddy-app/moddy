# 2026-12-11 — Shades P2-18 : clés API des serveurs

Branche `shades`. Brief : `docs/features/shades/sessions/P2-18-cles-api-serveur.md`
(Précisions de P2-16 et P2-17 lues et suivies : garde-fous jamais sur la clé du serveur,
quotas des membres maintenus avec une clé). Modèle utilisé : **Opus 5.5 (session de
nuit, sous-agent)**, sans sous-agent.

## Ce qui a été fait

- **`gateway/llm/keys.py`** (nouveau, importé au premier usage) : chiffrement AES-GCM
  (même primitive que `db/repositories/token_secrets.py`), nonce 12 octets, données
  associées `guild_ai_keys:<guild>:<provider>` ; clé maîtresse `GUILD_AI_KEYS_MASTER_KEY`
  (base64 de 32 octets) — **absente = fonction désactivée** ; `normalize`, `last4`,
  `redact` (la clé et toute suite « en forme de clé »), `classify_failure` (`auth` /
  `credit` / transitoire), `GuildKeyGrant` (chiffré seulement, `reveal()` au moment de
  l'appel, `repr` sans le blob).
- **`gateway/spec.py`** : `CallSpec.secret` (hors `payload` / `metadata`, `repr=False`).
- **`gateway/executor.py`** : avec un `secret`, pas de réservation de la limite dure
  (Moddy ne paie pas) et disjoncteur propre `<operation>:own:<guild>`.
- **`gateway/adapters/openai_compat.py`** : en-tête `Authorization` par requête quand
  `spec.secret` est posé, textes d'erreur masqués, `429 insufficient_quota` → 402 ;
  nouvelle opération `llm_key_check` (`GET /models`, gratuite).
- **`gateway/clients/llm.py`** : `set_guild_key_provider`, `check_key`,
  `guild_key_paused`, `tier_state` = palier 1 (`degraded_reason="own_key"`) avec une clé
  utilisable ; `complete()` passe par `_complete_own` (palier 1, pas de repli, pas de
  budget ni de limites de débit Moddy, prix 0) puis, sur `auth` / `credit`,
  `report_failure` une fois et rejoue sur Moddy (`fallback`) ou lève
  `GuildKeyPausedError` (`pause`). Rôles de sécurité jamais sur la clé.
- **`gateway/errors.py`** : `GuildKeyPausedError`.
- **Table `guild_ai_keys`** (`db/base.py`) + `db/repositories/guild_ai_keys.py`
  (`bot.db.ai_keys`, paresseux) : `mark_invalid` atomique `valid → invalid`.
- **`shades/own_key.py`** (nouveau, paresseux ; importé au démarrage seulement si la
  clé maîtresse est posée) : réglage `own_key`, `GuildKeyStore` (seulement là où Shades
  est actif et `own_key.enabled`, cache mémoire 60 s du chiffré, jamais Redis),
  `save_key` (propriétaire, format, validation par le gateway, chiffrement, stockage,
  `own_key.enabled = true`), `remove_key`, `set_options`, `status`, DM au propriétaire
  par le système de notifications à chaque bascule.
- **`/config`** : `modules/configs/shades_own_key_config.py` (vue persistante
  `moddy:shades:ownkey:*`, ouverte depuis Quotas des membres) : mention « données
  envoyées au fournisseur du serveur », état (fournisseur + 4 derniers caractères,
  valide / désactivée et pourquoi, dernière vérification), saisie par Modal V2 (champ
  vide, jamais pré-rempli), retrait, activé / désactivé, `on_failure`.
- `modules/shades.py` : validation de `own_key` quand présente ;
  `services/shades_service.py::_turn` : silence (`own_key_paused`) quand la clé a échoué
  en mode pause ; `cogs/shades.py` : installe le store si la clé maîtresse existe.
- i18n 5 langues : `modules.shades.config.own_key.*`, `…quotas.own_key_button`,
  `modules.shades.errors.invalid_own_key`, `shades.own_key.failed.*`.

## Fichiers

Nouveaux : `gateway/llm/keys.py`, `shades/own_key.py`, `db/repositories/guild_ai_keys.py`,
`modules/configs/shades_own_key_config.py`, `tests/shades/test_own_key.py`, ce compte rendu.
Modifiés : `gateway/spec.py`, `gateway/errors.py`, `gateway/executor.py`,
`gateway/adapters/openai_compat.py`, `gateway/clients/llm.py`, `db/base.py`,
`modules/shades.py`, `modules/configs/shades_quotas_config.py`, `services/shades_service.py`,
`cogs/shades.py`, `utils/persistent_views.py`, `locales/{fr,en-US,es-ES,pt-BR,de}.json`,
`CLAUDE.md`, `docs/infra/API_GATEWAY.md`, `docs/infra/RAILWAY.md`, `docs/infra/DATABASE.md`,
`docs/integration/SHADES_INTEGRATION.md`, `docs/features/shades/PLAN.md` (§14.3, §19 q39),
`docs/features/shades/README.md`, `docs/features/shades/sessions/P2-19-paiement-consommation.md`.

## API exposée

- `gateway.llm.keys` : `MASTER_KEY_ENV = "GUILD_AI_KEYS_MASTER_KEY"`,
  `SUPPORTED_PROVIDERS = ("openai",)`, `ON_FAILURE_VALUES = ("fallback", "pause")`,
  `master_key() -> bytes | None`, `enabled() -> bool`,
  `encrypt_key(plain, *, guild_id, provider, master=None) -> bytes`,
  `decrypt_key(blob, *, guild_id, provider, master=None) -> str`,
  `normalize(text) -> str` (`KeyFormatError`), `last4(plain)`, `redact(text, *secrets)`,
  `classify_failure(exc) -> "auth" | "credit" | None`,
  `GuildKeyGrant(guild_id, provider, usable, on_failure, last4, blob)` (`reveal()`, `paused`).
- `bot.gateway.llm` : `set_guild_key_provider(obj | None)` (obj : `async lookup(guild_id)
  -> GuildKeyGrant | None`, `async report_failure(guild_id, provider, kind)`),
  `await check_key(provider, secret, *, guild_id, correlation_id=None) -> "ok" | "invalid" |
  "unavailable"`, `await guild_key_paused(guild_id) -> bool`, `tier_state()` → tier 1 /
  `degraded_reason="own_key"`.
- `CallSpec.secret: Optional[str]` ; `metadata["own_key"] = True` et prix 0 sur ces appels ;
  opération `llm_key_check` ; `GuildKeyPausedError(guild_id)`.
- `shades.own_key` : `settings_of(cfg) -> (enabled, on_failure)`, `validate_settings(raw)`
  (`OwnKeyError`), `is_owner(guild, user_id)`, `GuildKeyStore(bot)` (`lookup`,
  `report_failure`, `invalidate`), `install(bot)`, `store_of(bot)`,
  `save_key(bot, guild, user_id, text)` → `saved` | `owner_only` | `disabled` |
  `invalid_format` | `invalid` | `unavailable` | `save_first`, `remove_key(...)` →
  `removed` | `owner_only` | `unavailable`, `set_options(..., enabled=, on_failure=)` →
  `options_saved` | `owner_only` | `invalid_own_key` | `save_first`,
  `status(bot, guild_id)`, `notify_failure(bot, guild_id, kind)`.
- Table `guild_ai_keys(guild_id PK, provider, encrypted_key BYTEA, last4, status
  valid|invalid, failure_kind, last_validated_at, author_id, created_at, updated_at)` ;
  `bot.db.ai_keys` : `get`, `upsert`, `mark_invalid -> bool`, `delete`.
- Config `own_key = {"enabled": false, "on_failure": "fallback"}`.
- Aucune clé Redis nouvelle (volontaire : jamais la clé dans Redis, même chiffrée).
- Pièges : la clé n'est utilisée que si l'entrée **palier 1** du rôle est chez
  `openai` (catalogue actuel : oui) ; changer la clé maîtresse rend les clés stockées
  illisibles (le serveur repasse sur Moddy, journalisé, sans notification) ; une
  bascule n'est notifiée que si la base a pu être mise à jour.

## Critères de « terminé » (§7)

- [x] Un serveur saisit sa clé, ses tours l'utilisent, et la clé n'apparaît nulle part
  en clair — `test_save_key_owner_only_checked_and_encrypted`,
  `test_turn_uses_the_server_key_without_moddy_tier_or_budget`,
  `test_the_key_appears_in_no_log_trace_or_error` (logs DEBUG, lignes `api_calls`,
  télémétrie, erreurs, corps 401 / 5xx qui renvoient la clé).
- [x] Clé invalide → `fallback` (défaut) ou `pause` selon `own_key.on_failure`, et une
  notification aux admins — `test_revoked_key_falls_back_once_and_reports_once`,
  `test_credit_exhausted_with_pause`, `test_store_lookup_and_one_notification_per_switch`
  (un seul DM pour deux échecs), `test_transient_error_does_not_switch`.
- [x] Tests verts — `tests/shades/test_own_key.py` 22 tests ; suite complète
  `1 failed, 6117 passed, 2 skipped` (seul échec : `test_translate_button` connu).

Aussi couverts (§6) : garde-fous / juge / modération sur Moddy
(`test_safety_roles_never_use_the_server_key`), pas de palier avec une clé, disjoncteur
séparé, pas de limite dure, validation (`test_check_key_through_the_gateway`), vue de
saisie (`test_panel_shows_last4_only_and_shell_is_persistent` + `test_persistent_views`).

RAM : `import_kib` = **15894** (15891 avant ; plafond 16384).

## Décisions (au plus restrictif, détail en PLAN §19 question 39)

- Propriétaire seulement ; juge, modération et garde-fous toujours sur Moddy.
- OpenAI seul, une clé par serveur ; validation `GET /models` (gratuit, pas de jeton
  consommé chez le serveur).
- Notification = DM au propriétaire (pas un salon public), une par bascule.
- La vue n'affiche jamais la clé (4 derniers caractères) : elle est persistante comme les
  autres, aucune exclusion ajoutée à `PERSISTENT_VIEWS.md` ; le Modal est déjà exclu.
- Pause = silence complet (`own_key_paused`), pas de phrase d'erreur.
- Pas d'icône « clé » dans `utils/emojis.py` : l'écran reprend l'icône des sous-écrans
  Shades (`MODDY_SQUARE_MIN`) ; **icône manquante** : une clé (blanche + `_dark`).

## Écarts au plan

- Le brief cite les « limites de débit côté Moddy » : celles du compte fournisseur de
  Moddy ne s'appliquent pas à la clé du serveur (son compte) ; restent les quotas du
  gateway par serveur, les quotas des membres, verrous et cooldowns de Shades.
- Saisie depuis le dashboard : contrat écrit (SHADES_INTEGRATION §4 quater), pas de route
  du bot (l'API interne n'a aucune route Shades).

## Problèmes connus / suites

- **L'équipe doit poser `GUILD_AI_KEYS_MASTER_KEY`** (Railway) : sans elle, rien ne
  marche (écran « pas encore disponible »).
- Fournisseurs pris en charge pour les clés (passation §9) : **`openai` seulement**.
  Ajouter `bedrock` / un fournisseur compatible = accepter `spec.secret` dans l'adaptateur
  et l'ajouter à `SUPPORTED_PROVIDERS` (et un choix de fournisseur dans le Modal).
- Mention dans la politique de confidentialité à écrire (hors code).
- Un tableau de bord qui pousse `own_key` n'est pas contrôlé « propriétaire ».
