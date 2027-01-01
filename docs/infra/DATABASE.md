# Documentation de la Base de Données Moddy

Cette documentation explique la structure de la base de données PostgreSQL de Moddy et comment y accéder depuis un bot externe (par exemple, un bot de support).

## Table des matières

1. [Connexion à la base de données](#connexion-à-la-base-de-données)
2. [Structure des tables](#structure-des-tables)
3. [Système d'attributs et de données](#système-dattributs-et-de-données)
4. [Syntaxe PostgreSQL et JSONB](#syntaxe-postgresql-et-jsonb)
5. [Exemples de requêtes utiles](#exemples-de-requêtes-utiles)

### 11. Table `token_secrets`

Encrypted token storage for the Token Detector cog. Enables the "Invalidate Token" button to work across bot restarts.

**Security design:** Double-lock scheme — the row is only decryptable if you have both the `ck` (embedded in the button `custom_id`) AND the `TOKEN_DETECTOR_KEY` env var. Neither alone is sufficient.

**Columns:**
- `ck` (VARCHAR(10), PRIMARY KEY) — cache key, matches `token_alerts.ck`
- `encrypted_token` (BYTEA) — AES-256-GCM encrypted token (`nonce[12] + ciphertext+tag`)
- `user_id_hmac` (BYTEA) — HMAC-SHA256(master_key, `{ck}_userid`) — not used for decryption, reserved for audit
- `week_number` (INTEGER) — Unix week number at alert creation time (used to re-derive the alert key)
- `created_at` (TIMESTAMPTZ) — creation timestamp

**Key derivation:**
```python
alert_key = HMAC-SHA256(TOKEN_DETECTOR_KEY, f"{ck}_{week_number}")  # 32-byte AES key
```
If `TOKEN_DETECTOR_KEY` is rotated after a week boundary, old secrets become unreadable (progressive inaccessibility). This is intentional.

**Retention:** Rows are deleted on successful token invalidation (`delete_token_secret`) or by the 7-day cleanup task (`cleanup_old_secrets`) that runs on each `cog_load`.

**Repository:** `db/repositories/token_secrets.py` — `TokenSecretRepository`

---

## Connexion à la base de données

Moddy utilise PostgreSQL avec la bibliothèque `asyncpg`. L'URL de connexion se trouve dans la variable d'environnement `DATABASE_URL`.

### Format de l'URL
```
postgresql://utilisateur:motdepasse@hote/nom_base
```

### Connexion avec asyncpg

```python
import asyncpg

# Créer une connexion
conn = await asyncpg.connect('postgresql://moddy:password@localhost/moddy')

# Ou utiliser un pool de connexions (recommandé pour production)
pool = await asyncpg.create_pool(
    'postgresql://moddy:password@localhost/moddy',
    min_size=5,
    max_size=20
)

# Exécuter une requête
async with pool.acquire() as connection:
    result = await connection.fetch('SELECT * FROM users WHERE user_id = $1', user_id)
```

### Pool de connexions du bot

Le pool du bot est créé dans `db/base.py::connect()` et **dimensionné depuis
`config.py`**, donc pilotable par variables d'environnement Railway :

| Variable | Défaut | Rôle |
|---|---|---|
| `DB_POOL_MIN_SIZE` | `1` | Connexions maintenues ouvertes en permanence |
| `DB_POOL_MAX_SIZE` | `8` | Plafond de connexions simultanées |

Les défauts sont volontairement bas : chaque connexion asyncpg porte un cache de
requêtes préparées et ses buffers, côté bot **comme côté Postgres** (service
Railway facturé séparément), et à l'échelle actuelle le pool n'est jamais saturé.
Augmente `DB_POOL_MAX_SIZE` si tu observes de l'attente sur `pool.acquire()`.

> Historique : ces valeurs étaient hardcodées à `5`/`20` dans `db/base.py`, ce qui
> écrasait silencieusement les variables d'environnement. Elles sont maintenant
> aliasées depuis `config.py` — ne les redéfinis pas en dur ici.

---

## Structure des tables

### 1. Table `errors`

Stocke tous les codes d'erreur générés par le bot.

**Colonnes:**
- `error_code` (VARCHAR(8), PRIMARY KEY) - Code unique de l'erreur (ex: "A1B2C3D4")
- `error_type` (VARCHAR(100)) - Type d'erreur Python (ex: "ValueError", "HTTPException")
- `message` (TEXT) - Message d'erreur
- `file_source` (VARCHAR(255)) - Fichier source où l'erreur s'est produite
- `line_number` (INTEGER) - Numéro de ligne
- `traceback` (TEXT) - Traceback complet
- `user_id` (BIGINT) - ID de l'utilisateur concerné
- `guild_id` (BIGINT) - ID du serveur concerné
- `command` (VARCHAR(100)) - Commande qui a causé l'erreur
- `timestamp` (TIMESTAMPTZ) - Date et heure de l'erreur
- `context` (JSONB) - Contexte additionnel (JSON)

**Index:**
- `idx_errors_timestamp` sur `timestamp`
- `idx_errors_user` sur `user_id`

**Exemple de requête:**
```sql
-- Récupérer une erreur par son code
SELECT * FROM errors WHERE error_code = 'A1B2C3D4';

-- Récupérer toutes les erreurs des dernières 24h
SELECT * FROM errors
WHERE timestamp > NOW() - INTERVAL '24 hours'
ORDER BY timestamp DESC;
```

---

### 2. Table `users`

Stocke les données des utilisateurs Discord.

**Colonnes:**
- `user_id` (BIGINT, PRIMARY KEY) - ID Discord de l'utilisateur
- `attributes` (JSONB) - Attributs/flags de l'utilisateur
- `data` (JSONB) - Données supplémentaires (préférences, etc.)
- `stripe_customer_id` (VARCHAR(50)) - ID client Stripe (ex: `cus_UAf6a2WKTw6yCI`)
- `email` (VARCHAR(255)) - Adresse email de l'utilisateur
- `created_at` (TIMESTAMPTZ) - Date de création
- `updated_at` (TIMESTAMPTZ) - Dernière mise à jour

**Index:**
- `idx_users_attributes` (GIN) sur `attributes` - Permet des recherches rapides dans le JSON

**Attributs courants:**
- `TEAM` (bool) - Membre du staff
- `PREMIUM` (bool) - Utilisateur premium
- `BETA` (bool) - Testeur beta
- `LANG` (string) - Langue préférée (ex: "FR", "EN")

> **Sanctions globales** — il n'y a **plus** d'attribut `BLACKLISTED`. Les
> sanctions de l'équipe Moddy (avertissement / limitation / suspension) vivent
> dans le système de cases (`cases` de type `global`). Voir
> [GLOBAL_SANCTIONS.md](../features/GLOBAL_SANCTIONS.md).

**Exemple de requête:**
```sql
-- Récupérer un utilisateur
SELECT * FROM users WHERE user_id = 123456789;

-- Vérifier si un utilisateur est suspendu globalement (voir GLOBAL_SANCTIONS.md)
SELECT EXISTS(
    SELECT 1 FROM cases c
    JOIN case_sanctions s ON s.case_id = c.id
    WHERE c.type = 'global' AND c.subject_type = 'discord_user'
      AND c.subject_id = '123456789'
      AND s.action = 'ban' AND s.status = 'active'
      AND (s.expires_at IS NULL OR s.expires_at > now())
);

-- Récupérer tous les utilisateurs premium
SELECT user_id FROM users WHERE attributes ? 'PREMIUM';

-- Récupérer tous les utilisateurs avec langue FR
SELECT user_id FROM users WHERE attributes @> '{"LANG": "FR"}';
```

---

### 3. Table `guilds`

Stocke les données des serveurs Discord.

**Colonnes:**
- `guild_id` (BIGINT, PRIMARY KEY) - ID Discord du serveur
- `attributes` (JSONB) - Attributs/flags du serveur
- `data` (JSONB) - Configurations des modules
- `created_at` (TIMESTAMPTZ) - Date de création
- `updated_at` (TIMESTAMPTZ) - Dernière mise à jour

**Index:**
- `idx_guilds_attributes` (GIN) sur `attributes`

**Attributs courants:**
- `PREMIUM` (bool) - Serveur premium
- `BETA` (bool) - Serveur testeur beta

> Comme pour les utilisateurs, un serveur sanctionné par l'équipe Moddy n'a plus
> d'attribut `BLACKLISTED` : la sanction est une case `global` de sujet
> `discord_guild`. Voir [GLOBAL_SANCTIONS.md](../features/GLOBAL_SANCTIONS.md).

**Structure de `data`:**
Le champ `data` contient les configurations des modules activés. Exemple:
```json
{
  "modules": {
    "starboard": {
      "enabled": true,
      "channel_id": 123456789,
      "threshold": 3,
      "emoji": "⭐"
    },
    "welcome": {
      "enabled": true,
      "channel_id": 987654321,
      "message": "Bienvenue {user}"
    }
  }
}
```

**Exemple de requête:**
```sql
-- Récupérer un serveur
SELECT * FROM guilds WHERE guild_id = 123456789;

-- Vérifier si un module est activé
SELECT data->'modules'->'starboard'->>'enabled'
FROM guilds WHERE guild_id = 123456789;

-- Récupérer tous les serveurs suspendus globalement
SELECT DISTINCT c.subject_id FROM cases c
JOIN case_sanctions s ON s.case_id = c.id
WHERE c.type = 'global' AND c.subject_type = 'discord_guild'
  AND s.action = 'ban' AND s.status = 'active'
  AND (s.expires_at IS NULL OR s.expires_at > now());
```

---

### 4. Table `staff_permissions`

Stocke les permissions des membres du staff.

**Colonnes:**
- `user_id` (BIGINT, PRIMARY KEY) - ID Discord du membre du staff
- `roles` (JSONB) - Liste des rôles du staff (array)
- `denied_commands` (JSONB) - Liste des commandes interdites (array)
- `role_permissions` (JSONB) - Permissions spécifiques par rôle (object)
- `created_at` (TIMESTAMPTZ) - Date de création
- `updated_at` (TIMESTAMPTZ) - Dernière mise à jour
- `created_by` (BIGINT) - ID du créateur
- `updated_by` (BIGINT) - ID du dernier modificateur

**Index:**
- `idx_staff_permissions_roles` (GIN) sur `roles`

**Rôles disponibles:**
- `"Dev"` - Développeur : les permissions `dev_*` cochées dans `role_permissions.Dev`
- `"Manager"` - Manager (niveau 100)
- `"Team_Manager"` - Team Manager : modération et support (niveau 50)
- `"Community_Manager"` - Community Manager : communication (niveau 50)
- `"Product_Manager"` - Product Manager (badge seul)
- `"Moderator"` - Modérateur (niveau 10)
- `"Communication"` - Communication (niveau 10)
- `"Support"` - Support (niveau 10)

Les Admins (équipe de développement Discord) ne sont pas stockés ici. Les anciennes
valeurs `Dev` et `Supervisor_*` sont converties à la lecture
(`utils/staff_permissions.py::normalize_roles`).

**Structure de `roles`:**
```json
["Moderator", "Developer"]
```

**Structure de `denied_commands`:**
```json
["mod.global.apply"]
```

**Exemple de requête:**
```sql
-- Récupérer les permissions d'un staff
SELECT * FROM staff_permissions WHERE user_id = 123456789;

-- Récupérer tous les managers
SELECT user_id FROM staff_permissions
WHERE roles @> '["Manager"]'::jsonb;

-- Vérifier si un staff a un rôle spécifique
SELECT EXISTS(
  SELECT 1 FROM staff_permissions
  WHERE user_id = 123456789 AND roles @> '["Dev"]'::jsonb
);

-- Récupérer tous les membres du staff
SELECT user_id, roles FROM staff_permissions
ORDER BY created_at;
```

---

### 5. Table `moderation_cases`

Stocke les cases de modération (sanctions).

**Colonnes:**
- `case_id` (VARCHAR(8), PRIMARY KEY) - ID unique de la case (hex)
- `case_type` (VARCHAR(20)) - Type de case ("interserver", "global")
- `sanction_type` (VARCHAR(50)) - Type de sanction (voir ci-dessous)
- `entity_type` (VARCHAR(10)) - Type d'entité ("user", "guild")
- `entity_id` (BIGINT) - ID de l'entité sanctionnée
- `status` (VARCHAR(20)) - Statut ("open", "closed")
- `reason` (TEXT) - Raison de la sanction
- `evidence` (TEXT) - Preuves (liens, screenshots, etc.)
- `duration` (INTEGER) - Durée en secondes (pour timeout)
- `staff_notes` (JSONB) - Notes du staff (array d'objets)
- `created_by` (BIGINT) - ID du créateur
- `created_at` (TIMESTAMPTZ) - Date de création
- `updated_by` (BIGINT) - ID du dernier modificateur
- `updated_at` (TIMESTAMPTZ) - Dernière mise à jour
- `closed_by` (BIGINT) - ID du staff qui a fermé la case
- `closed_at` (TIMESTAMPTZ) - Date de fermeture
- `close_reason` (TEXT) - Raison de fermeture

**Index:**
- `idx_moderation_cases_entity` sur `(entity_type, entity_id)`
- `idx_moderation_cases_status` sur `status`
- `idx_moderation_cases_type` sur `(case_type, sanction_type)`
- `idx_moderation_cases_created_at` sur `created_at DESC`

**Types de sanctions:**
- `"interserver_blacklist"` - Blacklist inter-serveur
- `"interserver_timeout"` - Timeout inter-serveur
- `"global_blacklist"` - Blacklist globale
- `"guild_blacklist"` - Blacklist d'un serveur

**Structure de `staff_notes`:**
```json
[
  {
    "staff_id": 123456789,
    "note": "Utilisateur avertis, récidive possible",
    "timestamp": "2025-12-10T10:30:00Z"
  }
]
```

**Exemple de requête:**
```sql
-- Récupérer une case
SELECT * FROM moderation_cases WHERE case_id = 'A1B2C3D4';

-- Récupérer toutes les cases d'un utilisateur
SELECT * FROM moderation_cases
WHERE entity_type = 'user' AND entity_id = 123456789
ORDER BY created_at DESC;

-- Récupérer toutes les cases ouvertes
SELECT * FROM moderation_cases
WHERE status = 'open'
ORDER BY created_at DESC;

-- Vérifier si un utilisateur a une sanction active
SELECT EXISTS(
  SELECT 1 FROM moderation_cases
  WHERE entity_type = 'user'
    AND entity_id = 123456789
    AND status = 'open'
    AND sanction_type = 'global_blacklist'
);

-- Compter les cases par type
SELECT case_type, sanction_type, COUNT(*)
FROM moderation_cases
GROUP BY case_type, sanction_type;
```

---

### 6. Table `attribute_changes`

Audit des changements d'attributs.

**Colonnes:**
- `id` (SERIAL, PRIMARY KEY)
- `entity_type` (VARCHAR(10)) - "user" ou "guild"
- `entity_id` (BIGINT) - ID de l'entité
- `attribute_name` (VARCHAR(50)) - Nom de l'attribut modifié
- `old_value` (TEXT) - Ancienne valeur
- `new_value` (TEXT) - Nouvelle valeur
- `changed_by` (BIGINT) - ID du modificateur
- `changed_at` (TIMESTAMPTZ) - Date du changement
- `reason` (TEXT) - Raison du changement

**Index:**
- `idx_attribute_changes_entity` sur `(entity_type, entity_id)`

**Exemple de requête:**
```sql
-- Historique des changements d'un utilisateur
SELECT * FROM attribute_changes
WHERE entity_type = 'user' AND entity_id = 123456789
ORDER BY changed_at DESC;

-- Voir qui a modifié l'attribut PREMIUM
SELECT * FROM attribute_changes
WHERE attribute_name = 'PREMIUM'
ORDER BY changed_at DESC;
```

---

### 7. Table `reminders`

Stocke les rappels des utilisateurs.

**Colonnes:**
- `id` (SERIAL, PRIMARY KEY)
- `user_id` (BIGINT) - ID de l'utilisateur
- `guild_id` (BIGINT) - ID du serveur
- `channel_id` (BIGINT) - ID du canal
- `message` (TEXT) - Message du rappel
- `remind_at` (TIMESTAMPTZ) - Quand envoyer le rappel
- `created_at` (TIMESTAMPTZ) - Date de création
- `sent` (BOOLEAN) - Rappel envoyé ou non
- `sent_at` (TIMESTAMPTZ) - Date d'envoi
- `failed` (BOOLEAN) - Échec d'envoi
- `send_in_channel` (BOOLEAN) - Envoyer dans le canal ou en DM

**Index:**
- `idx_reminders_user_id` sur `user_id`
- `idx_reminders_remind_at` sur `remind_at`
- `idx_reminders_sent` sur `sent`

---

### 8. Table `saved_messages`

Messages sauvegardés par les utilisateurs.

**Colonnes:**
- `id` (SERIAL, PRIMARY KEY)
- `user_id` (BIGINT) - ID de l'utilisateur qui a sauvegardé
- `message_id` (BIGINT) - ID du message Discord
- `channel_id` (BIGINT) - ID du canal
- `guild_id` (BIGINT) - ID du serveur
- `author_id` (BIGINT) - ID de l'auteur du message
- `author_username` (TEXT) - Nom de l'auteur
- `content` (TEXT) - Contenu du message
- `attachments` (JSONB) - Pièces jointes
- `embeds` (JSONB) - Embeds
- `created_at` (TIMESTAMPTZ) - Date du message original
- `saved_at` (TIMESTAMPTZ) - Date de sauvegarde
- `message_url` (TEXT) - URL du message
- `note` (TEXT) - Note personnelle
- `raw_message_data` (JSONB) - Données brutes du message

**Index:**
- `idx_saved_messages_user_id` sur `user_id`
- `idx_saved_messages_saved_at` sur `saved_at`
- `idx_saved_messages_author_id` sur `author_id`

`get_saved_messages(..., query=)` et `count_saved_messages(..., query=)` cherchent dans le
texte, la note et le pseudo de l'auteur (`ILIKE`, `%` et `_` échappés).

---

### 9. Table `interserver_messages`

Messages du système inter-serveur.

**Colonnes:**
- `moddy_id` (VARCHAR(8), PRIMARY KEY) - ID Moddy unique
- `original_message_id` (BIGINT) - ID du message original
- `original_guild_id` (BIGINT) - ID du serveur original
- `original_channel_id` (BIGINT) - ID du canal original
- `author_id` (BIGINT) - ID de l'auteur
- `author_username` (TEXT) - Nom de l'auteur
- `content` (TEXT) - Contenu du message
- `timestamp` (TIMESTAMPTZ) - Date du message
- `status` (VARCHAR(20)) - Statut ("active", "deleted")
- `is_moddy_team` (BOOLEAN) - Message de l'équipe Moddy
- `relayed_messages` (JSONB) - Messages relayés (array)
- `created_at` (TIMESTAMPTZ) - Date de création

**Index:**
- `idx_interserver_original_message` sur `original_message_id`
- `idx_interserver_author` sur `author_id`
- `idx_interserver_status` sur `status`

**Structure de `relayed_messages`:**
```json
[
  {
    "guild_id": 123456789,
    "channel_id": 987654321,
    "message_id": 111222333
  }
]
```

---

### 10. Table `case_enforcements`

Le **compte à rebours d'appel** d'un *groupe* de sanctions globales. Une
infraction produit souvent plusieurs cases (l'utilisateur *et* son serveur) :
les conséquences irréversibles — résiliation de l'abonnement sans remboursement,
départ de Moddy du serveur, suppression des données — sont différées de 48h pour
laisser le temps de faire appel. Une ligne par groupe, jamais par case.

**Colonnes:**
- `group_id` (UUID, PRIMARY KEY) - Le `cases.group_id` concerné
- `subject_type` / `subject_id` - Qui a été notifié (l'utilisateur, ou le serveur
  si la sanction ne visait que des serveurs)
- `level` (TEXT) - `warn` / `limited` / `suspended`
- `deadline` (TIMESTAMPTZ) - Échéance annoncée dans le MP
- `status` (TEXT) - `pending` | `halted` (appel déposé) | `executed` | `cancelled`
- `premium` (BOOLEAN) - Le sujet payait au moment de la sanction
- `notified` (BOOLEAN) - Le MP groupé est bien parti
- `halted_by` / `halted_reason` / `halted_at` - Qui a arrêté le compte à rebours
- `executed_at` (TIMESTAMPTZ) - Date d'exécution
- `created_at` / `updated_at`

**Index:**
- `idx_enforcements_due` sur `deadline` (partiel, `status = 'pending'`)
- `idx_enforcements_subject` sur `(subject_type, subject_id)`

Voir → [GLOBAL_SANCTIONS.md](../features/GLOBAL_SANCTIONS.md).

---

### 12. Table `tickets`

L'**état vivant** de chaque salon de ticket existant dans Discord. La
*configuration* du module Tickets (panneaux, catégories, permissions) vit dans
`guilds.data.modules.tickets` comme tout autre module ; cette table est l'autre
moitié : ce que chaque action de ticket doit résoudre.

`channel_id` est **UNIQUE** et c'est la seule clé de lecture utilisée à
l'exécution : une action de ticket se passe toujours *dans* son propre salon,
donc l'id du salon **est** l'identité du ticket. C'est aussi pour ça que les
boutons de la barre de contrôle peuvent utiliser des `custom_id` statiques.

**Colonnes:**
- `id` (BIGSERIAL, PRIMARY KEY)
- `guild_id` / `channel_id` (BIGINT) — `channel_id` UNIQUE
- `channel_guild_id` (BIGINT) — le serveur du salon quand le staff répond à un modmail
  depuis un autre serveur ; `NULL` = `guild_id`
- `panel_id` / `category_id` (TEXT) — les ids stockés dans la config du module
- `number` (INTEGER) — compteur par serveur, `UNIQUE (guild_id, number)`
- `source` (TEXT, défaut `'panel'`) — `'panel'` ou `'modmail'` (ticket tenu en MP)
- `owner_id` (BIGINT) — qui a ouvert le ticket
- `status` (TEXT) — `open` | `closed`
- `escalated` (BOOLEAN) — le ticket est réservé aux responsables
- `staff_thread_id` (BIGINT) — le thread privé du staff, s'il existe
- `participants` / `participant_roles` (BIGINT[]) — ajoutés à la main
- `dm_participants` (BIGINT[]) — ajoutés à un modmail depuis leurs MP
- `participant_info` (JSONB) — `{"<id>": {"by", "at"}}` : qui les a ajoutés et quand
- `close_requested_by` / `close_request_reason` — demande de fermeture en attente
- `close_request_to_staff` (BOOLEAN) — le sens de la demande : `TRUE` un membre
  demande au staff de fermer, `FALSE` le staff propose la fermeture au membre
- `opened_at` / `closed_at` / `closed_by` / `close_reason`
- `follow_up_since` (TIMESTAMPTZ) — début du minuteur de la relance automatique, `NULL` = aucune
- `owner_left_at` (TIMESTAMPTZ) — l'auteur a quitté le serveur : début du compte à rebours avant fermeture, `NULL` = aucun
- `follow_up_count` (INTEGER, défaut 0) — occurrences déjà comptées

**Index:**
- `idx_tickets_follow_up` (partiel) — les tickets en cours de relance
- `idx_tickets_guild_status` sur `(guild_id, status, number DESC)`
- `idx_tickets_modmail_owner` (partiel) — les modmails ouverts d'un membre, tous serveurs
- `idx_tickets_owner` sur `(guild_id, owner_id, status)` — la limite de tickets
  ouverts par membre

**Table liée `modmail_messages`** (`db/repositories/modmail.py`) : les deux copies
d'un message de modmail — `channel_id` (FK `tickets`, `ON DELETE CASCADE`),
`channel_message_id`, `dm_message_id`, `from_member`, `user_id` (à qui est le MP,
`NULL` sur les anciennes lignes : l'auteur du ticket). Des ids seulement, jamais
le texte.

**Table `ai_spending`** : dollars dépensés par mois (`scope`, `month`, `usd`), `moddy` pour le
bot (`gateway/budget.py`), `brocoli` pour le backend, qui crée la même table.

**Table `brocoli_threads`** (`db/repositories/brocoli.py`) : le fil de l'équipe d'une
conversation avec Brocoli en MP. `thread_id` (clé), `user_id`, `guild_id` (un fil par
couple), `own` (message de départ posté par Moddy), `team` (l'équipe a la main). Ses liens
sont dans `modmail_messages` avec `thread_id` au lieu de `channel_id`.

**Repository:** `db/repositories/tickets.py` — `TicketsRepository`

Voir → [TICKETS.md](../features/TICKETS.md).

---

### 13. Table `notification_contents`

The **template bodies** of everything Moddy sends to a human, stored once each.

A notification's wording is hashed **as a template**, with its `{placeholders}`
left unresolved (`NotificationContent.template_hash()` — SHA-256 of the
canonical JSON payload). Ten thousand members receiving the same welcome DM of
the same server therefore share **one** row here: the body is written once, and
each `notifications` row only points at its hash. The values that were
substituted for that particular recipient live in `notifications.variables`, so
the exact wording of any single notification stays reproducible months later
(`content.render(variables)`) — that is what the staff preview and the abuse
report show as evidence.

**Columns:**
- `hash` (TEXT, PRIMARY KEY) — SHA-256 of the canonical template payload
- `payload` (JSONB) — the `NotificationContent` template: `title`, `body`,
  `icon`, `accent_color`, `sections`, `links`, `footer`, `template_id`
- `uses` (BIGINT) — how many notifications have used this exact wording,
  incremented on conflict at insert time
- `first_seen_at` / `last_seen_at` (TIMESTAMPTZ)

**Repository:** `db/repositories/notifications.py` — `NotificationRepository`

See → [NOTIFICATIONS.md](../guides/NOTIFICATIONS.md).

---

### 14. Table `notifications`

One row per **(message, recipient)**. The `id` is the notification's public
reference: what a staff member looks up with `/team find`, and what an abuse
report points at. It is not surfaced to the recipient in Discord (the DM only
carries a `sent by` line), but it is safe to display — see NOTIFICATIONS.md.

A broadcast is exploded into one row per recipient, all sharing the same
`batch_id`, so "who did this campaign reach, and how did it go" is a single
query. `recipient_type` values `all_users` / `all_guilds` / `segment` describe
the *audience* a batch was aimed at, not a delivered row.

**Columns:**
- `id` (UUID, PRIMARY KEY) — the public reference of the notification
- `batch_id` (UUID) — groups the rows of one broadcast
- `kind` (TEXT) — `official` | `service` | `guild` | `service_guild`
- `author` (TEXT) — who wrote the words: `moddy` | `guild` | `staff`
- `source_service` (TEXT) — service id (`reminder`, `tickets`…), if any
- `source_guild_id` (BIGINT) — the server on whose behalf it was sent, if any
- `actor_id` (BIGINT) — the human who triggered the send, if any
- `recipient_type` (TEXT) — `discord_user` | `discord_guild` | `all_users` |
  `all_guilds` | `segment` | `email`
- `recipient_id` (BIGINT) / `recipient_ref` (TEXT) — the Discord id, or a
  non-Discord reference (email address, segment name)
- `content_hash` (TEXT) — FK → `notification_contents(hash)`
- `variables` (JSONB) — the values substituted into the template for *this* row
- `platforms` (TEXT[]) — what the notification targets (default `{discord}`)
- `reportable` (BOOLEAN) — frozen at send time; the row can only make a
  notification *less* reportable later, never more
- `locale` (TEXT) — the locale the message was rendered in
- `created_at` (TIMESTAMPTZ)

**Index:**
- `idx_notifications_recipient` on `(recipient_id, created_at DESC)`
- `idx_notifications_guild` on `(source_guild_id, created_at DESC)`
- `idx_notifications_batch` on `(batch_id)`
- `idx_notifications_content` on `(content_hash)`

**Repository:** `db/repositories/notifications.py` — `NotificationRepository`

See → [NOTIFICATIONS.md](../guides/NOTIFICATIONS.md).

---

### 15. Table `notification_deliveries`

One row per **(notification, platform)**: `notifications.platforms` is what a
notification *targets*, this table is what actually happened on each one —
Discord may have been accepted while the mail failed. The pair is the
**PRIMARY KEY `(notification_id, platform)`**, so a retry updates the row
instead of duplicating it.

The bot delivers Discord; the `email` and `dashboard` rows stay `pending` for
the backend to pick up and mark.

**Columns:**
- `notification_id` (UUID) — FK → `notifications(id)`, `ON DELETE CASCADE`
- `platform` (TEXT) — `discord` | `email` | `dashboard`
- `status` (TEXT) — `pending` | `sent` | `failed` | `skipped`
- `channel_id` / `message_id` (BIGINT) — where it landed, for Discord
- `error` (TEXT) — why it failed (closed DMs, HTTP error…)
- `updated_at` (TIMESTAMPTZ)
- PRIMARY KEY `(notification_id, platform)`

**Index:**
- `idx_notification_deliveries_status` on `(platform, status)`

**Repository:** `db/repositories/notifications.py` — `NotificationRepository`

See → [NOTIFICATIONS.md](../guides/NOTIFICATIONS.md).

---

### 16. Table `notification_reports`

The **abuse reports** filed by recipients against a notification whose wording
came from a server, plus the staff review that followed.

`UNIQUE (notification_id, reporter_id)` (`notification_reports_unique`): a
recipient reports a given message **once**. A second click on the flag shows
them the status of their existing report instead of opening a new one.

**Columns:**
- `id` (UUID, PRIMARY KEY) — the report reference, accepted by `/team find`
- `notification_id` (UUID) — FK → `notifications(id)`, `ON DELETE CASCADE`
- `reporter_id` (BIGINT) — the recipient who filed it
- `reason` (TEXT) — the text typed in the report modal
- `status` (TEXT) — `pending` | `claimed` | `accepted` | `refused`
- `claimed_by` / `claimed_at` — the reviewer who took it
- `decided_by` / `decided_at` / `decision_note` — the outcome
- `review_channel_id` / `review_message_id` (BIGINT) — the review panel it was
  posted to
- `created_at` (TIMESTAMPTZ)
- `CONSTRAINT notification_reports_unique UNIQUE (notification_id, reporter_id)`

**Index:**
- `idx_notification_reports_status` on `(status, created_at DESC)`

**Repository:** `db/repositories/notifications.py` — `NotificationRepository`

See → [NOTIFICATIONS.md](../guides/NOTIFICATIONS.md).

---

### Table `privacy_erasures`

Suppressions demandées avec `/privacy` et pas encore terminées. `user_id` (clé
primaire), `reference` (UUID de l'attestation), `parts` (catégories restantes),
`locale`, `staff_id` (membre de l'équipe avec `/manage privacy`, sinon NULL),
`done` et `copy` (ce qui est déjà effacé et sa copie, jusqu'à l'envoi du message),
`attempts`, `requested_at`, `updated_at`. La ligne est écrite avant
d'effacer et supprimée une fois tout effacé et envoyé.

Toute nouvelle table doit être classée dans `core/privacy/registry.py`
([PRIVACY.md](../features/PRIVACY.md)).

### 17. Table `support_requests`

Ce que les utilisateurs envoient **à l'équipe Moddy** : un signalement de bug
(`/bug-report`) ou une demande d'aide à la configuration (le bouton sous les
annonces de Moddy). Une seule table pour les deux : c'est le même objet vu sous
deux angles, seul `kind` change.

**Columns:**
- `id` (UUID, PRIMARY KEY) — la référence affichée sur la carte staff, dans le
  DM, et portée par le `custom_id` de chaque bouton
- `kind` (TEXT) — `bug` | `config_help`
- `user_id` (BIGINT) — qui a ouvert la demande
- `guild_id` (BIGINT) / `guild_name` (TEXT) — le serveur concerné ; le nom est
  du texte libre quand la demande vient d'un DM
- `locale` (TEXT) — la langue Discord du demandeur, pour que la réponse la parle
- `subject` (TEXT) — le résumé en une ligne (signalements de bug)
- `body` (TEXT) — la description
- `details` (JSONB) — extras par type : `steps`, `context` (bug),
  `availability` (aide à la configuration)
- `status` (TEXT) — `open` | `claimed` | `resolved`
- `claimed_by` / `claimed_at`, `resolved_by` / `resolved_at`
- `channel_id` / `message_id` (BIGINT) — la carte staff, pour la rafraîchir
- `created_at` / `updated_at` (TIMESTAMPTZ)

**Index:**
- `idx_support_requests_status` on `(kind, status, created_at DESC)`
- `idx_support_requests_user` on `(user_id, created_at DESC)`

### 18. Table `support_request_messages`

L'échange lui-même : une ligne par tour (réponse du staff, relance du
demandeur), dans l'ordre.

**Columns:**
- `id` (BIGSERIAL, PRIMARY KEY)
- `request_id` (UUID) — FK → `support_requests(id)`, `ON DELETE CASCADE`
- `author` (TEXT) — `staff` | `user`
- `author_id` (BIGINT)
- `body` (TEXT)
- `notification_id` (UUID) — la notification par laquelle une réponse staff a
  été remise ; « qu'a-t-on envoyé exactement » est une jointure
- `created_at` (TIMESTAMPTZ)

**Index:**
- `idx_support_request_messages_request` on `(request_id, created_at)`

**Repository:** `db/repositories/support_requests.py` — `SupportRequestRepository`

See → [SUPPORT_REQUESTS.md](../features/SUPPORT_REQUESTS.md).

### 18 bis. Tables `member_levels`, `level_card_images`, `activity_claims`, `activity_invites`

L'XP des membres (seule l'XP est stockée, le niveau se calcule), le fond de carte
choisi par un serveur, les gains accordés une seule fois et les invitations en
attente. **Repositories:** `db/repositories/levels.py`, `db/repositories/activity.py`.

See → [LEVELS.md](../features/LEVELS.md), [ACTIVITY.md](../features/ACTIVITY.md).

### 18 ter. Tables `economy_*`

`economy_wallets` (soldes, `scope_id` 0 = Oddies partagés, sinon l'id du serveur),
`economy_members`, `economy_purchases`, `economy_secrets` (contenus cachés des
articles), `economy_item_images`. **Repository:** `db/repositories/economy.py`.

See → [ECONOMY.md](../features/ECONOMY.md).

### 19. Table `bump_reminders`

L'état vivant du module Bump Reminder : ce qui est en attente **maintenant**. La
*configuration* du module, elle, vit dans `guilds.data.modules.bump_reminder`
comme celle de tous les autres modules.

La clé est `(guild_id, bot_key)` et non l'entrée de configuration, parce qu'un
cooldown appartient au **serveur** : bumper DISBOARD une fois verrouille tout le
serveur pendant deux heures, quel que soit le salon d'où la commande est partie.
Un serveur premium qui pointe trois salons vers DISBOARD ne possède donc qu'une
ligne, que le balayeur diffuse ensuite vers ses trois salons. Un serveur détient
au plus 7 lignes, à vie : rien ne s'accumule, aucun job de nettoyage à écrire.

Un second bump avant l'échéance est un `ON CONFLICT DO UPDATE` qui repousse
`due_at`, remet `sent` à FALSE et enregistre le nouveau bumpeur — c'est tout le
comportement « on redémarre le compte à rebours », obtenu du schéma plutôt que
codé.

**Columns:**
- `guild_id` (BIGINT) + `bot_key` (TEXT) — PRIMARY KEY ; `bot_key` est une clé
  de `core.bumpreminder.registry.BUMP_BOTS` (`disboard`, `dl`, `dtop`…)
- `channel_id` (BIGINT) — le salon surveillé au moment du bump
- `due_at` (TIMESTAMPTZ) — quand la commande redevient disponible
- `sent` (BOOLEAN) — le rappel est parti (ou a été réclamé par le balayeur)
- `bumper_id` (BIGINT) — qui a lancé la commande, si Discord l'a dit
- `opt_in` (BOOLEAN) — cette personne a demandé à être mentionnée (bouton
  « Me rappeler » du message de remerciement)
- `thanks_channel_id` / `thanks_message_id` (BIGINT) — la carte de remerciement
- `bumped_at` (TIMESTAMPTZ)

**Index:**
- `idx_bump_reminders_due` on `(due_at) WHERE sent = FALSE` — c'est la requête
  du balayeur, mot pour mot

**Repository:** `db/repositories/bump.py` — `BumpReminderRepository`

`claim_due_bumps` bascule les lignes à `sent` **dans l'instruction qui les
renvoie** (`FOR UPDATE SKIP LOCKED`) : ni double envoi, ni perte sur un
redémarrage en plein balayage.

See → [BUMP_REMINDER.md](../features/BUMP_REMINDER.md).

### 19 bis. Table `member_applications`

Les candidatures Discord (« Postuler pour rejoindre ») que Moddy a mises sous
les yeux du staff d'un serveur. Une ligne par **id de join request** ; Discord
garde la candidature elle-même, cette ligne garde la carte d'examen et l'issue.

`request` est la join request telle que Discord l'a envoyée (réponses,
candidat) : un bot ne peut pas relire une join request par son id, donc chaque
nouveau rendu de la carte part d'ici.

**Columns:**
- `request_id` (BIGINT) — PRIMARY KEY, id Discord de la join request
- `guild_id`, `user_id` (BIGINT)
- `status` (TEXT) — `SUBMITTED` / `APPROVED` / `REJECTED` / `WITHDRAWN` (CHECK)
- `request` (JSONB) — l'instantané Discord
- `channel_id`, `message_id` (BIGINT) — la carte ; `NULL` si l'envoi a échoué
  (retenté au passage suivant)
- `reviewed_by` (BIGINT), `reviewed_at` (TIMESTAMPTZ), `rejection_reason` (TEXT)
- `decided_in` (TEXT) — `moddy` (bouton de la carte) ou `discord`
- `submitted_at`, `created_at`, `updated_at` (TIMESTAMPTZ)

**Index:**
- `idx_member_applications_pending` on `(guild_id) WHERE status = 'SUBMITTED'`
- `idx_member_applications_user` on `(guild_id, user_id)` — l'historique affiché
  sur la carte
- `idx_member_applications_created` on `(created_at)` — la purge

**Repository:** `db/repositories/member_applications.py` — `MemberApplicationRepository`

L'insert (`ON CONFLICT DO NOTHING`) est la déduplication : gateway et poll
peuvent voir la même candidature, une seule carte part. La résolution ne fait
sortir une ligne que de `SUBMITTED` : la première décision gagne. Purge à 180
jours, la rétention de Discord.

See → [MEMBER_APPLICATIONS.md](../features/MEMBER_APPLICATIONS.md).

### 19 ter. Tables de l'Automod AI

Le module `automod_ai` stocke sa configuration dans `guilds.data.modules.automod_ai`
(JSONB, voir [AUTOMOD_CONFIG.md](../integration/AUTOMOD_CONFIG.md)) et possède ses propres
tables, toutes écrites par le bot : `automod_eval_candidates`, `automod_precedents`,
`automod_label_items`, `automod_image_hashes`, `automod_learned_references`,
`automod_learned_terms`, `case_appeals` et — depuis 2026-10-10 —
**`automod_profile_holds`**.

**`automod_pending_approvals`** — sanctions en attente du « feu vert » d'un modérateur
(option `require_approval` d'une infraction). Une ligne par carte postée dans le salon
d'alertes : `id` (BIGSERIAL), `guild_id`, `user_id`, `channel_id` / `card_message_id`
(la carte), `status` (`pending` · `approved` · `rejected` · `expired`), `payload` JSONB
(instantané de la décision : décision, barème, message supprimé, locale),
`result` JSONB (actions appliquées / échouées, dossier), `resolved_by`, `created_at`,
`expires_at` (48 h), `resolved_at`. La résolution est un `UPDATE … WHERE status =
'pending'` (un seul clic gagne). Dépôt : `db/repositories/automod_approvals.py`.
Voir [AUTOMOD.md](../features/AUTOMOD.md) « Moderator approval ».

**`automod_profile_holds`** — un membre mis en sourdine (timeout Discord) tant qu'il
n'a pas corrigé son avatar ou sa bannière (action `hold` de la modération des
profils). Une ligne par `(guild_id, user_id, kind)` (clé primaire), `kind` =
`avatar` | `banner`.

- `categorie` (TEXT) — `profil_avatar_nsfw` | `profil_avatar_choquant`
- `asset_key` (TEXT) — clé de l'asset Discord signalé
- `case_id` (UUID) / `sanction_id` (UUID) — le dossier et la sanction MUTE ouverts par le hold
- `created_at` (TIMESTAMPTZ)
- `timeout_until` (TIMESTAMPTZ) — fin du timeout en vigueur ; index `idx_profile_holds_timeout`,
  utilisé par le balayage de 6 h qui le renouvelle tant que le profil reste signalé

Supprimée quand le profil est corrigé, que la sanction est révoquée (appel, label
équipe) ou que la fonctionnalité est désactivée.

**`automod_label_items.kind`** accepte en plus `profil_avatar_nsfw`,
`profil_avatar_choquant` et `profil_pseudo` (migration idempotente dans `db/base.py`).

**Repository:** `db/repositories/automod_profiles.py` — `AutomodProfileRepository`
(le reste : `automod_learning.py`, `precedents.py`, `eval_candidates.py`, `appeals.py`).
Schémas complets → [AUTOMOD_CONFIG.md §8](../integration/AUTOMOD_CONFIG.md).

---

### 19b. Table `bump_prospects`

Serveurs qui bumpent sur un annuaire sans aucun rappel — une carte par serveur
dans le salon équipe. Clé primaire `guild_id` : c'est elle qui garantit une seule
carte par serveur, quel que soit le nombre d'analyses.

- `guild_id` (BIGINT, PK), `guild_name` (TEXT), `directories` (TEXT[])
- `status` (TEXT) — `open` / `claimed` / `closed` / `converted` / `left`
- `claimed_by`, `claimed_at`, `closed_by`, `closed_at`
- `channel_id`, `message_id` — la carte, pour la rafraîchir
- `created_at`, `updated_at`

**Index :** `idx_bump_prospects_active` sur `status` (partiel, `open`/`claimed`)

**Repository:** `db/repositories/bump_prospects.py` — `BumpProspectRepository`

See → [BUMP_PROSPECTS.md](../features/BUMP_PROSPECTS.md).

---

### 19 ter. Table `channel_locks`

Les salons que Moddy a verrouillés avec `/lock`. Une ligne par salon verrouillé,
supprimée au déverrouillage : rien ne s'accumule.

Le verrouillage modifie les permissions du salon ; la ligne est ce qui le rend
**réversible**. Elle garde un `snapshot` de ce que disait chaque permission
touchée *avant* le verrou (vrai / faux / non défini, par rôle ou membre), pour
que `/unlock` remette exactement cela. Elle est aussi la réponse à « ce salon
a-t-il été verrouillé par Moddy ? » : `/unlock` refuse de toucher à des
permissions que Moddy n'a pas posées.

Aucun minuteur en mémoire : le déverrouillage automatique est la colonne
`unlock_at`. Le balayeur (30 s) réclame les lignes échues ; un verrou qui a
expiré pendant que le bot était arrêté est levé au premier passage.

**Columns:**
- `channel_id` (BIGINT) — PRIMARY KEY
- `guild_id` (BIGINT)
- `locked_by` (BIGINT) — le modérateur
- `reason` (TEXT, nullable)
- `locked_at` (TIMESTAMPTZ)
- `unlock_at` (TIMESTAMPTZ, nullable) — NULL = verrou manuel
- `snapshot` (JSONB) — `{"version": 1, "targets": [{"type": "role|member", "id", "values": {permission: true|false|null}}]}`
- `notice_message_id` (BIGINT, nullable) — le message « salon verrouillé », retiré au déverrouillage
- `attempts` (INTEGER) / `retry_after` (TIMESTAMPTZ) — échecs du déverrouillage automatique : réessai 5 min plus tard, abandon après 5 essais

**Index:**
- `idx_channel_locks_due` on `(unlock_at) WHERE unlock_at IS NOT NULL` — la requête du balayeur
- `idx_channel_locks_guild` on `(guild_id)`

**Repository:** `db/repositories/channel_locks.py` — `ChannelLockRepository`

`create_channel_lock` est écrit **avant** de modifier les permissions
(`ON CONFLICT DO NOTHING`) : un plantage au milieu laisse de quoi restaurer.
`claim_due_channel_locks` incrémente `attempts` et repousse `retry_after` dans
l'instruction qui renvoie les lignes (`FOR UPDATE SKIP LOCKED`) ; la ligne n'est
supprimée que quand les permissions sont réellement revenues.

See → [CHANNEL_MODERATION.md](../features/CHANNEL_MODERATION.md).

### 19 ter bis. Table `mass_actions`

L'action de masse en cours d'un serveur (une seule à la fois : `guild_id` unique).
Supprimée à la fin. Voir [MASS_ACTIONS.md](../features/MASS_ACTIONS.md).

| Colonne | Rôle |
|---|---|
| `kind`, `role_id`, `target`, `filter_role_id`, `reason`, `actor_id` | ce qui a été confirmé |
| `targets` (`BIGINT[]`), `total` | les cibles exactes confirmées |
| `position`, `done`, `skipped`, `failed`, `failed_ids` | l'avancement (10 échecs nommés au plus) |
| `channel_id`, `message_id` | le message de suivi |
| `status` | `starting` (réservée) ou `running` |
| `cancelled_by` | qui a demandé l'arrêt |
| `runner`, `heartbeat_at` | le bail : sans nouvelles depuis 60 s, un autre processus reprend |

**Repository:** `db/repositories/mass_actions.py` — `MassActionRepository`

### 19 quater. Table `channel_slowmode_holds`

Les slowmodes réglés à la main avec `/slowmode` sur un salon que le module
Adaptive Slowmode surveille. Tant que la ligne existe, le module laisse le salon
tranquille (sinon il écraserait la valeur au prochain changement d'activité).
Une ligne par salon ; supprimée par `/slowmode 0` ou quand quelqu'un change la
valeur à la main ensuite. Stockée (pas seulement en mémoire) pour que la pause
survive à un redémarrage.

**Columns:** `channel_id` (BIGINT, PK), `guild_id` (BIGINT), `delay` (INTEGER,
secondes), `set_by` (BIGINT), `set_at` (TIMESTAMPTZ)

**Index:** `idx_channel_slowmode_holds_guild` on `(guild_id)` — lu au chargement
du module d'un serveur.

**Repository:** `db/repositories/slowmode_holds.py` — `SlowmodeHoldRepository`

See → [CHANNEL_MODERATION.md](../features/CHANNEL_MODERATION.md).

### 19 quinquies. Tables des sauvegardes de serveur

- `guild_backups` — une structure de serveur (`snapshot` JSONB). `code` (UNIQUE)
  l'ouvre depuis n'importe quel serveur. `kind` : `manual`, ou `auto` (faite avant
  une restauration ; une seule gardée par serveur, hors limite).
- `guild_backup_assets` — les images (icône, emojis, stickers…), en BYTEA,
  supprimées avec la sauvegarde (`ON DELETE CASCADE`).
- `guild_backup_jobs` — les restaurations. Index unique partiel sur `guild_id`
  `WHERE status = 'running'` : une seule à la fois. `updated_at` est le battement ;
  au-delà de 90 s, la boucle la déclare `interrupted`.

**Repository:** `db/repositories/backups.py` — `bot.db.backups`

See → [SERVER_BACKUPS.md](../features/SERVER_BACKUPS.md).

### 19 sexies. Table `log_forum_posts`

Le post dans lequel chaque catégorie de logs écrit quand sa destination est un
salon forum. Créé dès que le forum est choisi, réutilisé ensuite. Stocké hors de la config du
module : `/config` et le dashboard réécrivent cet objet en entier.

**Columns:** `forum_id` (BIGINT), `category` (TEXT), `guild_id` (BIGINT),
`thread_id` (BIGINT), `created_at` (TIMESTAMPTZ)

**Primary key:** `(forum_id, category)`. Les lignes d'un forum sont effacées
quand le forum est supprimé.

**Repository:** `db/repositories/log_forum_posts.py` — `LogForumPostRepository`

See → [LOGS.md](../features/LOGS.md#forum-destinations).

### 20. Tables de statistiques

Cinq tables, un seul principe : **agréger avant d'écrire**. Un événement
fréquent (une commande, un appel IA, un log) n'écrit jamais de ligne — il est
compté en mémoire par `bot.stats` et un flush périodique en enregistre le
total. Dix mille commandes dans une journée sur un serveur coûtent une ligne,
pas dix mille. Voir → [STATS.md](STATS.md).

**`stats_counters`** — les compteurs pré-agrégés, partitionnée par mois.

- `metric` (TEXT) — la clé déclarée dans `stats/registry.py`
- `scope` (TEXT) / `scope_id` (BIGINT) — `global` (0), `guild` ou `user`
- `bucket` (TIMESTAMPTZ) — début d'heure ou de jour, UTC
- `dims` (JSONB) — les dimensions déclarées par la métrique. C'est ce qui rend
  le système extensible **sans colonne** : ajouter une statistique ne demande
  aucune migration
- `dims_hash` (BYTEA) — SHA-1 du JSON canonique, pour que la clé primaire reste
  courte et de taille fixe quelles que soient les dimensions
- `value` (BIGINT) — l'argent est stocké en millionièmes de dollar (`ai.cost`)
- PRIMARY KEY `(metric, scope, scope_id, bucket, dims_hash)`

L'écriture est une **addition** (`ON CONFLICT DO UPDATE SET value = value +
EXCLUDED.value`) : un flush rejoué après un commit raté ne double rien, et deux
process ajoutent simplement leurs totaux à la même ligne. Le partitionnement
rend la purge gratuite — un `DROP TABLE` au lieu d'un `DELETE` qui bloque les
écrivains et laisse du bloat.

**`stats_snapshots`** — les jauges (« combien y en a-t-il »), une photo par
jour : nombre de serveurs, de membres, adoption de chaque module, utilisateurs
distincts. Quelques dizaines de lignes par jour, gardées à vie : c'est la
courbe d'évolution du bot. PRIMARY KEY `(metric, scope, scope_id, day, dims)`,
écriture par remplacement — relancer le rollup ne double rien.

**`guild_events`** — chaque arrivée et chaque départ de Moddy (`event` =
`join` | `leave`), avec `member_count`, `owner_id`, `guild_age`, `lifetime` et
`source`. La **rétention se calcule** depuis cette table (cohortes par mois
d'ajout), elle ne se stocke pas.

**`guild_installs`** — d'où vient une installation. La **seule table de stats
que le bot ne remplit pas seul** : le backend écrit la ligne au callback OAuth2
(lui seul voit les UTM du `state`), le bot pose `confirmed_at` à
`on_guild_join`. `guild_id` (PK), `installer_id`, `source`, `utm` (JSONB),
`first_seen_at`, `confirmed_at`. Contrat exact → [STATS.md](STATS.md) §6.

**`bump_reminders.app`** — l'application (Moddy ou un mini-bot) qui a armé
le rappel ; chaque balayeur ne prend que les siens, et un transfert vers Moddy
réassigne les lignes (`reassign_bump_reminders`).

**`app_guilds`** — quelle application Discord (Moddy = `moddy`, ou un
mini-bot) est présente sur quel serveur : `(app, guild_id)` PK, `present`,
`joined_at`, `left_at`, `member_count`. Écrite par chaque application à
l'arrivée/au départ et réconciliée au démarrage. Distincte de `guild_events`
(qui reste l'historique de Moddy seul). La propriété d'une config de module,
elle, vit dans `guilds.data.modules.<id>.app` (absent = Moddy) et ne change
que par `set_module_app` (compare-and-swap). Voir
[MINIBOTS.md](../features/MINIBOTS.md).

**Écritures JSON des serveurs/utilisateurs** — `update_guild_data` /
`update_user_data` tournent dans une transaction avec `SELECT … FOR UPDATE` :
Moddy et le service des mini-bots écrivent les mêmes lignes `guilds`, et sans
ce verrou deux écritures concurrentes sur des chemins différents perdaient
l'une d'elles.

**`stats_events`** — la fenêtre brute : une ligne par occurrence pour les rares
métriques marquées `raw=True`, partitionnée par jour et supprimée à 14 jours.
L'assurance contre les questions non anticipées.

**Vues de lecture** (dashboard) : `stats_guild_daily_v` et
`stats_global_daily_v` exposent des chiffres journaliers sans le
partitionnement ni le `dims_hash`.

**Repository:** `db/repositories/stats.py` — `StatsRepository`

---

### 21. Table `action_runs`

Chaque exécution d'une action, refus compris (guide
[ACTIONS.md](../guides/ACTIONS.md)). Créée par `ModdyDatabase._init_action_tables`
(`CREATE TABLE IF NOT EXISTS` + `ADD COLUMN IF NOT EXISTS` : idempotent, rien
n'est supprimé ni réécrit sur une base existante).

- `action_id`, `guild_id` (NULL pour une action lancée en message privé),
  `channel_id`, `actor_id` (celui qui **demande**), `surface` (`slash` /
  `button` / `shade` / `dashboard` / `system`), `risk` (0 `READ` … 4 `CRITICAL`)
- `via_shade`, `turn_id`, `judge_verdict`, `judge_reason` : vides tant que
  Shades n'exécute pas d'actions
- `params JSONB` : paramètres validés, nettoyés (clés contenant `token`,
  `secret`, `password`, `api_key` → `[redacted]`, textes tronqués à 300).
  Pour une action `private_content` (rappels, traductions, transcription),
  chaque texte de `params` et de `result` est remplacé par sa longueur
  (`"[14 chars]"`)
- `status` (`ok` / `refused` / `failed` / `simulated` / `pending_confirmation`
  / `pending_approval` / `running` / `cancelled` / `denied` / `expired`),
  `refusal_reason` (code de `actions.reasons.*`), `result JSONB` (`done` = ce
  qui a vraiment été fait, `data` = le résultat lisible), `created_at`
- demandes en attente (confirmation, délégation) : `requested_by`,
  `approved_by`, `confirmed_by`, `approval_message_id`, `expires_at`,
  `params_hash` (la demande ne doit pas changer), `confirmation`, `resolved_at`
- `snapshot JSONB` : l'avant / après de ce que l'exécution a changé, gardé
  **entier**, pour l'annulation. Configuration d'un module
  `{"version": 1, "kind": "module_config", "module": "<id>", "before": <config
  stockée ou null>, "after": <config stockée>}` ou état
  `{"kind": "module_state", "before": "active", "after": "paused", …}` ;
  au-delà de 64 Ko : `{"too_large": true}` (pas d'annulation possible)
- `undo_of BIGINT` : rempli par l'exécution **inverse** lancée par
  `actions.undo` (l'id de l'exécution annulée ; une seule fois, au plus 24 h après)
- Index : `(guild_id, created_at)`, `(actor_id)`,
  `idx_action_runs_open (guild_id, requested_by) WHERE status IN
  ('pending_confirmation', 'pending_approval')`,
  `idx_action_runs_undo_of (undo_of) WHERE undo_of IS NOT NULL`
- Une exécution normale est écrite en tâche de fond par `actions/runner.py` ;
  une demande en attente est écrite **tout de suite**, puis `claim_run` la passe
  à `running` de façon atomique et `finish_run` la ferme. **Aucune purge pour
  l'instant** : chaque `/translate`, rappel, transcription ou ouverture de
  ticket ajoute une ligne (rétention à décider).

**Repository:** `db/repositories/actions.py` — `ActionsRepository` (`bot.db.actions`)

### 22. Tables `temp_voice_channels`, `temp_voice_access`, `temp_voice_logs`

Salons vocaux temporaires (module `temp_voice`). La *configuration* vit dans
`guilds.data.modules.temp_voice` ; ces tables sont l'état vivant. **La base est
le registre** : un salon est temporaire parce qu'il a une ligne, ce qui permet de
le retrouver et de le supprimer après un redémarrage.

`temp_voice_channels` : `channel_id` (BIGINT PK), `guild_id`, `owner_id`,
`creator_channel_id`, `name`, `user_limit`, `locked`, `hidden`,
`waiting_channel_id` (salle d'attente liée), `panel_message_id`, `created_at`,
`empty_since` (TIMESTAMPTZ : depuis quand le salon est vide ; `NULL` = occupé).
Index sur `guild_id`, `(guild_id, owner_id)`, `waiting_channel_id` et `empty_since`.

`temp_voice_access` : `(channel_id, user_id, kind)` PK, `kind` ∈ `allow` (invité),
`deny` (bloqué), `temp` (accès accordé le temps de la présence : salle d'attente
acceptée, salon masqué). `ON DELETE CASCADE` depuis le salon. `allow` et `deny`
s'excluent mutuellement.

`temp_voice_logs` : `id` BIGSERIAL, `guild_id`, `channel_id`, `actor_id`,
`target_id`, `action`, `details` JSONB, `created_at` ; purgé après 30 jours.

**Repository:** `db/repositories/temp_voice.py` — `TempVoiceRepository` (`tv_*`).

Voir → [TEMP_VOICE.md](../features/TEMP_VOICE.md).

---

---

### 22. Tables du coffre de messages (`message_vault_*`)

Le coffre de messages ([MESSAGE_VAULT.md](../features/MESSAGE_VAULT.md)) garde
le contenu des messages **chiffré sur Discord** ; ces tables ne contiennent que
les **clés**, chacune chiffrée par la clé maîtresse (`MESSAGE_VAULT_MASTER_KEY`,
hors base). Créées par `ModdyDatabase._init_message_vault_tables`, accédées par
`bot.db.vault` (`db/repositories/message_vault.py`). Les utilisateurs n'y
apparaissent jamais en clair : seulement un pseudonyme `HMAC(pepper, user_id)`.

| Table | Contenu | Supprimée par |
|---|---|---|
| `message_vault_day_keys` | `day` PK, `wrapped` | la rétention (une clé par jour) |
| `message_vault_guild_keys` | `guild_id` PK, `wrapped` | l'effacement d'un serveur |
| `message_vault_user_keys` | `user_pseudo` PK, `wrapped` | l'effacement d'un utilisateur |
| `message_vault_pair_keys` | `key_id` PK, `guild_id`, `user_pseudo`, `wrapped`, UNIQUE (`guild_id`, `user_pseudo`) | les trois effacements |
| `message_vault_blocks` | (`guild_id`, `user_pseudo`) PK — `0` = tous les serveurs, pseudonyme vide = tous les utilisateurs | `unblock` |
| `message_vault_channels` | (`day`, `shard`) PK, `channel_id`, `webhook_id`, `webhook_token` (chiffré) | la rétention |
| `message_vault_erasures` | audit : `scope`, `guild_id`, `user_pseudo`, `source`, `requested_by`, `created_at` | jamais |

Effacer = `DELETE` d'une clé : tout ce qui en dépend devient illisible
immédiatement (crypto-shredding). **Attention aux sauvegardes** : une
sauvegarde antérieure à l'effacement contient encore les clés (voir
MESSAGE_VAULT.md §8).

### 23. Table `welcome_images`

Image de fond d'un message de bienvenue (`welcome_channel`). Une ligne par
message ; l'image est déjà normalisée par `core/tools/welcome_image.py` (recadrage
`1200 × 420`, JPEG léger, sans métadonnées). Elle est stockée ici plutôt que
comme URL Discord, qui expire. La config du serveur
(`guilds.data.modules.welcome_channel.messages[].image.background_image`) ne
garde que le **sha256** : un rendu relit la ligne et la refuse si le hash a
changé. Voir → [WELCOME_MESSAGES.md](../features/WELCOME_MESSAGES.md) §7.

**Colonnes :**
- `guild_id` (BIGINT) + `entry_id` (TEXT) — clé primaire ; `entry_id` est
  `messages[].id` (`wm_` + 8 hex)
- `sha256` (TEXT) — empreinte hexadécimale de `data`
- `mime` (TEXT, défaut `image/jpeg`), `width` / `height` / `size_bytes` (INTEGER)
- `data` (BYTEA) — l'image
- `created_by` (BIGINT) — l'administrateur qui l'a envoyée
- `created_at` (TIMESTAMPTZ)

Les lignes des messages supprimés sont purgées à chaque sauvegarde depuis
`/config` (`prune_welcome_images`).

---

### 24. Tables du recrutement (`recruitment_applications`, `recruitment_panels`)

`recruitment_applications` : une ligne par candidature (`status` : `draft`,
`pending`, `accepted`, `refused`). `form` garde une copie du poste, des
questions, des réponses et du candidat, pour rester lisible si le poste change
ou disparaît. L'index unique partiel `(guild_id, user_id, position_id)` sur
`draft`/`pending` empêche deux candidatures ouvertes pour le même poste.

`recruitment_panels` : salon et message de l'annonce de chaque serveur.

La purge supprime les candidatures **traitées** plus anciennes que la durée de
conservation du serveur. Voir [RECRUITMENT](../features/RECRUITMENT.md).

---

### 25. Tables du transfert depuis Manage

Voir [docs/features/MANAGE_MIGRATION.md](../features/MANAGE_MIGRATION.md). Classées dans `core/privacy/registry.py`.

| Table | Contenu |
|---|---|
| `manage_migrations` | Un transfert par serveur : `state`, `modules` (statut par module Manage), `report`, `previous` (configs d'avant, pour annuler), `choices`, `push_stamp` / `synced`, `runner` / `heartbeat_at`. Un seul transfert en cours par serveur (index unique partiel) |
| `manage_onboarding_arrivals` | Le message d'arrivée d'un serveur (un seul) : destinataire, variante (`with`, `without`, `partial`, `failed`, `classic`), état d'envoi |
| `manage_onboarding_servers` | Serveurs transférés : modules repris, éligibilité Premium, bilans à J+7 et J+30, propositions et refus |
| `manage_onboarding_founders` | Utilisateurs ayant reçu le badge fondateur (attribut `MANAGE_FOUNDER`) |

## Système d'attributs et de données

Moddy utilise deux types de champs JSONB pour stocker les informations:

### Attributs (`attributes`)

Les **attributs** sont des flags/booléens ou des valeurs courtes qui définissent l'état d'une entité.

**Stockage:**
- Attributs booléens TRUE: stockés comme `{"ATTRIBUT": true}`
- Attributs booléens FALSE: l'attribut n'existe pas dans le JSON
- Attributs avec valeur: stockés comme `{"ATTRIBUT": "valeur"}`

**Exemples:**
```json
{
  "TEAM": true,
  "PREMIUM": true,
  "LANG": "FR",
  "BLACKLISTED": true
}
```

### Données (`data`)

Les **données** contiennent des informations structurées plus complexes, comme les configurations de modules.

**Structure imbriquée:**
```json
{
  "modules": {
    "starboard": {
      "enabled": true,
      "channel_id": 123456789,
      "threshold": 3
    }
  },
  "preferences": {
    "timezone": "Europe/Paris",
    "notifications": true
  }
}
```

> User-level display preferences live in `users.data.preferences`
> (`{"icon_theme": "dark"|"light", "language": "<locale>"}`, absent key =
> default). Always go through `utils/user_preferences.py` (in-memory cache,
> loaded at startup by `load_all`) rather than reading the column directly.
> `language` only affects what that person reads privately
> (`i18n.get_user_locale`); see [SERVER_LANGUAGE.md](../guides/SERVER_LANGUAGE.md).

---

## Syntaxe PostgreSQL et JSONB

### Opérateurs JSONB

| Opérateur | Description | Exemple |
|-----------|-------------|---------|
| `->` | Accès à une clé (retourne JSON) | `data->'modules'` |
| `->>` | Accès à une clé (retourne TEXT) | `data->>'lang'` |
| `?` | Vérifie l'existence d'une clé | `attributes ? 'PREMIUM'` |
| `@>` | Contient (inclusion) | `attributes @> '{"LANG": "FR"}'` |
| `<@` | Est contenu dans | `'{"a": 1}' <@ data` |
| `?|` | Contient une des clés | `attributes ?| array['PREMIUM', 'BETA']` |
| `?&` | Contient toutes les clés | `attributes ?& array['TEAM', 'PREMIUM']` |

### Exemples pratiques

```sql
-- Vérifier si un attribut existe
SELECT user_id FROM users WHERE attributes ? 'PREMIUM';

-- Récupérer la valeur d'un attribut
SELECT attributes->>'LANG' as lang FROM users WHERE user_id = 123;

-- Vérifier une valeur spécifique
SELECT * FROM users WHERE attributes @> '{"LANG": "FR"}';

-- Navigation dans des JSON imbriqués
SELECT data->'modules'->'starboard'->>'channel_id'
FROM guilds WHERE guild_id = 123;

-- Mettre à jour un champ JSONB (remplace tout)
UPDATE users
SET attributes = '{"PREMIUM": true, "LANG": "FR"}'::jsonb
WHERE user_id = 123;

-- Mettre à jour un champ JSONB (fusion)
UPDATE users
SET attributes = attributes || '{"NEW_ATTR": true}'::jsonb
WHERE user_id = 123;

-- Supprimer une clé
UPDATE users
SET attributes = attributes - 'BLACKLISTED'
WHERE user_id = 123;

-- Vérifier plusieurs attributs
SELECT user_id FROM users
WHERE attributes ?& array['TEAM', 'PREMIUM'];
```

---

## Exemples de requêtes utiles

### Dashboard du Support Bot

#### 1. Statistiques générales
```sql
-- Nombre total d'utilisateurs
SELECT COUNT(*) FROM users;

-- Nombre d'utilisateurs premium
SELECT COUNT(*) FROM users WHERE attributes ? 'PREMIUM';

-- Nombre d'utilisateurs blacklistés
SELECT COUNT(*) FROM users WHERE attributes ? 'BLACKLISTED';

-- Nombre de serveurs
SELECT COUNT(*) FROM guilds;

-- Nombre de serveurs premium
SELECT COUNT(*) FROM guilds WHERE attributes ? 'PREMIUM';

-- Nombre d'erreurs dans les dernières 24h
SELECT COUNT(*) FROM errors
WHERE timestamp > NOW() - INTERVAL '24 hours';

-- Nombre de cases de modération ouvertes
SELECT COUNT(*) FROM moderation_cases WHERE status = 'open';
```

#### 2. Informations sur les staffs
```sql
-- Liste de tous les staffs avec leurs rôles
SELECT
  user_id,
  roles,
  denied_commands,
  created_at,
  updated_at
FROM staff_permissions
ORDER BY created_at;

-- Compter les staffs par rôle
SELECT
  jsonb_array_elements_text(roles) as role,
  COUNT(*) as count
FROM staff_permissions
GROUP BY role;

-- Trouver tous les managers
SELECT user_id, roles
FROM staff_permissions
WHERE roles @> '["Manager"]'::jsonb;

-- Vérifier les permissions d'un staff spécifique
SELECT * FROM staff_permissions WHERE user_id = 123456789;
```

#### 3. Cases de modération
```sql
-- Toutes les cases ouvertes
SELECT
  case_id,
  case_type,
  sanction_type,
  entity_type,
  entity_id,
  reason,
  created_by,
  created_at
FROM moderation_cases
WHERE status = 'open'
ORDER BY created_at DESC;

-- Cases d'un utilisateur spécifique
SELECT * FROM moderation_cases
WHERE entity_type = 'user' AND entity_id = 123456789
ORDER BY created_at DESC;

-- Statistiques des sanctions
SELECT
  sanction_type,
  status,
  COUNT(*) as count
FROM moderation_cases
GROUP BY sanction_type, status;

-- Cases créées par un staff
SELECT * FROM moderation_cases
WHERE created_by = 123456789
ORDER BY created_at DESC;
```

#### 4. Erreurs récentes
```sql
-- 50 dernières erreurs
SELECT
  error_code,
  error_type,
  message,
  file_source,
  user_id,
  guild_id,
  timestamp
FROM errors
ORDER BY timestamp DESC
LIMIT 50;

-- Erreurs par type
SELECT
  error_type,
  COUNT(*) as count
FROM errors
WHERE timestamp > NOW() - INTERVAL '7 days'
GROUP BY error_type
ORDER BY count DESC;

-- Erreurs d'un utilisateur
SELECT * FROM errors
WHERE user_id = 123456789
ORDER BY timestamp DESC;
```

#### 5. Configurations des serveurs
```sql
-- Serveurs avec le module starboard activé
SELECT
  guild_id,
  data->'modules'->'starboard' as starboard_config
FROM guilds
WHERE data->'modules'->'starboard'->>'enabled' = 'true';

-- Serveurs avec interserveur activé
SELECT
  guild_id,
  data->'modules'->'interserver' as interserver_config
FROM guilds
WHERE data->'modules'->'interserver'->>'enabled' = 'true';

-- Récupérer toutes les configurations d'un serveur
SELECT
  guild_id,
  attributes,
  data,
  created_at,
  updated_at
FROM guilds
WHERE guild_id = 123456789;
```

#### 6. Audit et historique
```sql
-- Historique des changements d'attributs récents
SELECT
  entity_type,
  entity_id,
  attribute_name,
  old_value,
  new_value,
  changed_by,
  changed_at,
  reason
FROM attribute_changes
ORDER BY changed_at DESC
LIMIT 100;

-- Voir qui a blacklisté un utilisateur
SELECT * FROM attribute_changes
WHERE entity_type = 'user'
  AND entity_id = 123456789
  AND attribute_name = 'BLACKLISTED'
ORDER BY changed_at DESC;

-- Modifications faites par un staff
SELECT * FROM attribute_changes
WHERE changed_by = 123456789
ORDER BY changed_at DESC;
```

---

## Connexion depuis un bot externe

Voici un exemple complet de comment se connecter et requêter la base de données depuis un autre bot Discord:

```python
import discord
from discord.ext import commands
import asyncpg
import json

class SupportBot(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix='!', intents=discord.Intents.all())
        self.db_pool = None

    async def setup_hook(self):
        # Connexion à la base de données
        self.db_pool = await asyncpg.create_pool(
            'postgresql://moddy:password@localhost/moddy',
            min_size=5,
            max_size=20
        )
        print("✅ Connected to Moddy database")

    async def close(self):
        if self.db_pool:
            await self.db_pool.close()
        await super().close()

bot = SupportBot()

@bot.command()
async def staff_info(ctx, user_id: int):
    """Affiche les informations d'un staff"""
    async with bot.db_pool.acquire() as conn:
        # Récupérer les permissions
        perms = await conn.fetchrow(
            "SELECT * FROM staff_permissions WHERE user_id = $1",
            user_id
        )

        if not perms:
            await ctx.send("❌ Cet utilisateur n'est pas un membre du staff")
            return

        # Parser les données JSON
        roles = json.loads(perms['roles'])
        denied = json.loads(perms['denied_commands'])

        # Créer l'embed
        embed = discord.Embed(
            title=f"📋 Informations Staff",
            color=0x5865F2
        )
        embed.add_field(name="User ID", value=user_id, inline=False)
        embed.add_field(name="Rôles", value=", ".join(roles), inline=False)
        embed.add_field(
            name="Commandes interdites",
            value=", ".join(denied) if denied else "Aucune",
            inline=False
        )
        embed.add_field(
            name="Créé le",
            value=f"<t:{int(perms['created_at'].timestamp())}:F>",
            inline=True
        )

        await ctx.send(embed=embed)

@bot.command()
async def open_cases(ctx):
    """Affiche toutes les cases ouvertes"""
    async with bot.db_pool.acquire() as conn:
        cases = await conn.fetch("""
            SELECT
                case_id,
                case_type,
                sanction_type,
                entity_type,
                entity_id,
                reason,
                created_at
            FROM moderation_cases
            WHERE status = 'open'
            ORDER BY created_at DESC
            LIMIT 10
        """)

        if not cases:
            await ctx.send("✅ Aucune case ouverte")
            return

        embed = discord.Embed(
            title="📋 Cases ouvertes",
            description=f"{len(cases)} case(s) ouverte(s)",
            color=0xED4245
        )

        for case in cases:
            embed.add_field(
                name=f"Case {case['case_id']}",
                value=(
                    f"**Type:** {case['sanction_type']}\n"
                    f"**Entité:** {case['entity_type']} {case['entity_id']}\n"
                    f"**Raison:** {case['reason'][:100]}\n"
                    f"**Créée:** <t:{int(case['created_at'].timestamp())}:R>"
                ),
                inline=False
            )

        await ctx.send(embed=embed)

@bot.command()
async def error_info(ctx, error_code: str):
    """Affiche les détails d'un code erreur"""
    async with bot.db_pool.acquire() as conn:
        error = await conn.fetchrow(
            "SELECT * FROM errors WHERE error_code = $1",
            error_code.upper()
        )

        if not error:
            await ctx.send("❌ Code erreur introuvable")
            return

        embed = discord.Embed(
            title=f"🔴 Erreur {error['error_code']}",
            color=0xED4245
        )
        embed.add_field(name="Type", value=error['error_type'], inline=True)
        embed.add_field(
            name="Timestamp",
            value=f"<t:{int(error['timestamp'].timestamp())}:F>",
            inline=True
        )
        embed.add_field(name="Message", value=error['message'][:1024], inline=False)
        embed.add_field(
            name="Source",
            value=f"{error['file_source']}:{error['line_number']}",
            inline=False
        )

        if error['user_id']:
            embed.add_field(name="User ID", value=error['user_id'], inline=True)
        if error['guild_id']:
            embed.add_field(name="Guild ID", value=error['guild_id'], inline=True)
        if error['command']:
            embed.add_field(name="Commande", value=error['command'], inline=True)

        await ctx.send(embed=embed)

@bot.command()
async def guild_config(ctx, guild_id: int):
    """Affiche la configuration d'un serveur"""
    async with bot.db_pool.acquire() as conn:
        guild = await conn.fetchrow(
            "SELECT * FROM guilds WHERE guild_id = $1",
            guild_id
        )

        if not guild:
            await ctx.send("❌ Serveur non trouvé dans la base de données")
            return

        # Parser les JSONB
        attributes = guild['attributes'] if isinstance(guild['attributes'], dict) else {}
        data = guild['data'] if isinstance(guild['data'], dict) else {}

        embed = discord.Embed(
            title=f"⚙️ Configuration du serveur {guild_id}",
            color=0x5865F2
        )

        # Attributs
        attr_list = []
        if attributes.get('PREMIUM'):
            attr_list.append("⭐ Premium")
        if attributes.get('BLACKLISTED'):
            attr_list.append("🚫 Blacklisté")
        if attributes.get('BETA'):
            attr_list.append("🧪 Beta")

        embed.add_field(
            name="Attributs",
            value=", ".join(attr_list) if attr_list else "Aucun",
            inline=False
        )

        # Modules
        modules = data.get('modules', {})
        if modules:
            modules_text = []
            for module_name, module_config in modules.items():
                enabled = "✅" if module_config.get('enabled') else "❌"
                modules_text.append(f"{enabled} {module_name}")

            embed.add_field(
                name="Modules",
                value="\n".join(modules_text),
                inline=False
            )

        await ctx.send(embed=embed)

bot.run('TOKEN')
```

---

## Bonnes pratiques

1. **Utilisez toujours des requêtes paramétrées** pour éviter les injections SQL:
   ```python
   # ✅ Bon
   await conn.fetchrow("SELECT * FROM users WHERE user_id = $1", user_id)

   # ❌ Mauvais
   await conn.fetchrow(f"SELECT * FROM users WHERE user_id = {user_id}")
   ```

2. **Utilisez un pool de connexions** pour de meilleures performances

3. **Gérez les erreurs de connexion** proprement:
   ```python
   try:
       async with pool.acquire() as conn:
           result = await conn.fetchrow(...)
   except asyncpg.PostgresError as e:
       logger.error(f"Database error: {e}")
   ```

4. **Vérifiez toujours si les résultats existent** avant de les utiliser:
   ```python
   row = await conn.fetchrow(...)
   if not row:
       # Gérer le cas où l'entité n'existe pas
   ```

5. **Utilisez les index GIN** pour les recherches JSONB efficaces

---

## Support

Pour toute question sur la base de données, contactez l'équipe de développement de Moddy.

**Version de la documentation:** 1.0
**Date:** 2025-12-10
**Auteur:** juthing (avec l'aide de Claude)
