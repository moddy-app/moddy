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
- `"Dev"` - Développeur (niveau max, hors hiérarchie)
- `"Manager"` - Manager (niveau 100)
- `"Supervisor_Mod"` - Superviseur Modération (niveau 50)
- `"Supervisor_Com"` - Superviseur Communication (niveau 50)
- `"Supervisor_Sup"` - Superviseur Support (niveau 50)
- `"Moderator"` - Modérateur (niveau 10)
- `"Communication"` - Communication (niveau 10)
- `"Support"` - Support (niveau 10)

**Structure de `roles`:**
```json
["Manager", "Dev"]
```

**Structure de `denied_commands`:**
```json
["d.sql", "mod.ban"]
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
- `panel_id` / `category_id` (TEXT) — les ids stockés dans la config du module
- `number` (INTEGER) — compteur par serveur, `UNIQUE (guild_id, number)`
- `owner_id` (BIGINT) — qui a ouvert le ticket
- `status` (TEXT) — `open` | `closed`
- `escalated` (BOOLEAN) — le ticket est réservé aux responsables
- `staff_thread_id` (BIGINT) — le thread privé du staff, s'il existe
- `participants` / `participant_roles` (BIGINT[]) — ajoutés à la main
- `close_requested_by` / `close_request_reason` — demande de fermeture en attente
- `close_request_to_staff` (BOOLEAN) — le sens de la demande : `TRUE` un membre
  demande au staff de fermer, `FALSE` le staff propose la fermeture au membre
- `opened_at` / `closed_at` / `closed_by` / `close_reason`

**Index:**
- `idx_tickets_guild_status` sur `(guild_id, status, number DESC)`
- `idx_tickets_owner` sur `(guild_id, owner_id, status)` — la limite de tickets
  ouverts par membre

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
reference: what a staff member looks up with `/mod notif`, and what an abuse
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
- `id` (UUID, PRIMARY KEY) — the report reference, accepted by `/mod notif`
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
  de `bumpreminder.registry.BUMP_BOTS` (`disboard`, `dl`, `dtop`…)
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

### 21. Tables Shades (partie 1)

Créées par `ModdyDatabase._init_shades_tables()` (`db/base.py`), lues et
écrites par `bot.db.shades` (`db/repositories/shades.py`, un **espace de
noms**, pas un mixin : ses noms ne peuvent masquer aucun autre dépôt). Contrat
backend / dashboard → [SHADES_INTEGRATION.md](../integration/SHADES_INTEGRATION.md).
`action_runs` (paquet `actions/`, P1-08) est créée au même endroit mais lue et
écrite par `bot.db.actions` (`db/repositories/actions.py`) ; les tables de la
partie 2 arrivent avec leurs sessions.

**`shade_turns`** — tours récents d'une conversation (PLAN §9.6), conservés
quelques jours (`expires_at`), plus longtemps s'ils sont signalés.

- `guild_id`, `channel_id`, `conversation_id`, `chapter`, `turn_index`, `shade_id`
- `requester_id` (NULL = initiative), `participants BIGINT[]` : depuis P1-07,
  **chaque membre dont des mots sont entrés dans le prompt** (participants de
  la conversation, demandeur, auteurs du contexte), pour que l'effacement
  retrouve le tour
- `kind` (`reply`, `initiative`, `wakeup`, `event`, `trigger`),
  `outcome` (`reply`, `silence`, `refused`, `blocked_output`, `error`,
  `private` — réponse envoyée en privé, P1-07) —
  vérifiés par le dépôt (pas de `CHECK`, pour ajouter des valeurs sans migration)
- `provider`, `model`, `tier`, `prompt_version`, `charter_version`, `catalog_version`
- `tokens_in`, `tokens_out`, `tokens_cached`, `cost_micros`, `latency_ms`
- `input_blob` (ce que le modèle a **réellement reçu**), `output_blob` : BYTEA
  compressés par `utils/compression.py` ; **`blob_codec`** (`zstd` / `zlib`)
  nomme le codec des deux (indispensable pour les relire sur un autre build)
- `actions`, `verdicts` (JSONB), `flagged`, `flag_reason`, `created_at`, `expires_at`
- Index : `(guild_id, created_at)`, `(expires_at) WHERE NOT flagged`,
  `GIN (participants)`, `(requester_id)`
- Purge (boucle horaire `shades/retention.py`, P1-07) : `delete_expired_turns(limit)`,
  par lots bornés (≤ 5000), jamais les tours signalés ;
  `delete_stale_flagged_turns(max_age_days, limit)` (signalés de plus de
  `SHADES_FLAGGED_RETENTION_DAYS`, 30 j) ; effacement d'un membre :
  `delete_user_turns(user_id, limit)` (tours entiers, jamais réécrits)
- `flagged` : sortie bloquée, ou tentative `serious` / `severe` sur ce tour

**`shade_blocks`** — membres bloqués des shades (PLAN §8.7 a / a bis).

- `user_id`, `guild_id` (NULL = toutes les shades, équipe Moddy seulement)
- `source` `CHECK IN ('shade','auto','guild','team')`, `level` (`serious`, `severe`)
- `reason`, `author_id`, `created_at`, `expires_at` (NULL = définitif),
  `lifted_at`, `lifted_by`
- Index : `(user_id, guild_id) WHERE lifted_at IS NULL`,
  `(guild_id, created_at DESC) WHERE lifted_at IS NULL` (liste du serveur)
- Un serveur ne lève jamais un blocage `team` (`lift_block(..., guild_id=)`)

**`shade_guild_suspensions`** — serveur suspendu des fonctions IA par l'équipe
(PLAN §8.7 a bis). Table à part plutôt que des lignes spéciales de
`shade_blocks` : une suspension n'a pas de membre, et « ce serveur est-il
suspendu ? » reste une lecture sur un index.

- `guild_id`, `reason`, `author_id`, `created_at`, `expires_at`, `lifted_at`, `lifted_by`
- Index : `(guild_id) WHERE lifted_at IS NULL`

**`shade_attempts`** — tentatives de manipulation classées (PLAN §8.7 a).

- `guild_id`, `user_id`, `level` `CHECK IN ('play','insistent','serious','severe')`,
  `signals` (JSONB), `turn_id`, `created_at`, `expires_at`
- Le niveau `play` n'est **jamais** écrit (journal `info` seulement) : le dépôt le refuse
- Index : `(user_id, created_at DESC)`, `(expires_at)`
- Purge : `delete_expired_attempts(limit)` ; effacement d'un membre :
  `delete_user_attempts(user_id, keep_levels=("severe",))` (les `severe` restent
  leur durée de conservation, motif de sécurité)

**`shade_privacy`** — membres qui ont refusé d'être lus (PLAN §9.7).

- `user_id`, `scope_guild_id` (`0` = partout, sinon ce serveur), `opted_out_at`
- Clé primaire `(user_id, scope_guild_id)`
- Écrit par `shades/privacy.py` (`opt_out` / `opt_in`), relu en entier par
  `all_opt_outs()` pour reconstruire le cache Redis `shades:optout:*`

**`shade_archive_index`** — quel membre apparaît dans quel message d'archive
Discord (PLAN §9.6, P2-20).

- `id`, `user_id` (`0` = ligne repère, une par conversation et par message,
  pour la rétention des archives), `message_id`, `channel_id` (salon d'archives
  de l'équipe), `kind` (type de conversation = webhook), `conversation_id`,
  `guild_id`, `archived_at` (conservé lors d'une réécriture)
- Index : `user_id`, `message_id`, `archived_at` (lignes repères)
- Une ligne par (membre, conversation, message). Écrit par `shades/archive.py`
  **avant** la suppression des tours ; réécrit en bloc (transaction) quand
  l'effacement republie un fichier (`replace_archive_message`)
- Méthodes : `archivable_turns`, `delete_turns` (renvoie les ids supprimés),
  `delete_overdue_turns` (plafond 72 h), `add_archive_index`,
  `archive_messages_for_user`, `archive_index_for_message`,
  `replace_archive_message`, `expired_archive_messages`

**Repository:** `db/repositories/shades.py` — `ShadesRepository` (`bot.db.shades`)

**`action_runs`** — chaque exécution d'une action, refus compris (PLAN §7.5,
P1-08 ; guide [ACTIONS.md](../guides/ACTIONS.md)).

- `action_id`, `guild_id`, `channel_id`, `actor_id` (celui qui **demande**),
  `surface` (`slash` / `button` / `shade` / `dashboard` / `system`),
  `via_shade` (shade qui exécute), `risk` (0 `READ` … 4 `CRITICAL`)
- `turn_id TEXT` : l'identifiant de corrélation du tour de shade (le même que
  celui des appels LLM), **pas** un `shade_turns.id` : l'action s'exécute
  avant l'écriture du tour (le tour garde la liste dans `shade_turns.actions`)
- `params JSONB` : paramètres validés, nettoyés (clés contenant `token`,
  `secret`, `password`, `api_key` → `[redacted]`, textes tronqués à 300).
  **P2-02** : pour une action déclarée `private_content` (rappels,
  traductions, transcription), chaque texte de `params` et de `result` est
  remplacé par sa longueur (`"[14 chars]"`) ; `guild_id` est NULL pour une
  action lancée en message privé
- `status` (`ok` / `refused` / `failed` / `simulated`, et depuis P2-01
  `pending_confirmation` / `pending_approval` / `running` / `cancelled` /
  `denied` / `expired`), `refusal_reason` (code
  de `actions.reasons.*`), `result JSONB` (`done` = ce qui a vraiment été
  fait, `data` = ce que le modèle a lu), `undo_of` (P2-04), `created_at`
- **P2-01** (ajoutées par `ADD COLUMN IF NOT EXISTS`) : `requested_by`
  (le membre qui a demandé), `approved_by` (délégation : qui a autorisé),
  `confirmed_by` (qui a confirmé), `approval_message_id` (la carte de
  demande), `expires_at` (fin de validité d'une demande en attente),
  `params_hash` (empreinte des paramètres : la demande ne doit pas changer),
  `judge_verdict` (`allow` / `deny` / `confirm` / `error`), `judge_reason`,
  `confirmation` (raisons de la confirmation demandée, JSONB), `resolved_at`
- **P2-03** : `snapshot JSONB` — l'avant / après de ce que l'exécution a
  changé, gardé **entier** (pas de troncature, jamais montré au modèle), pour
  l'annulation (P2-04). Écrit seulement pour une exécution `ok` : configuration
  d'un module `{"version": 1, "kind": "module_config", "module": "<id>",
  "before": <config stockée ou null>, "after": <config stockée>}` ou état
  `{"kind": "module_state", "before": "active", "after": "paused", …}` ;
  au-delà de 64 Ko : `{"too_large": true}` (pas d'annulation possible)
- **P2-04** : `undo_of BIGINT` est rempli par l'exécution **inverse** lancée
  par `actions.undo` (bouton « Annuler ») : l'id de l'exécution annulée. Une
  exécution est annulée quand une ligne `ok` a `undo_of = son id` (une seule
  fois, au plus 24 h après). Nouveaux `snapshot.kind` des actions serveur :
  `channel_create`, `channel_edit`, `channel_delete` (nom, type, position,
  catégorie, sujet, overwrites ≤ 100), `channel_overwrite` (`before` /
  `after` = `[allow, deny]` ou null), `role_create`, `role_edit`,
  `role_delete` (permissions, couleur, position, membres ≤ 250, overwrites ≤ 100)
- Index : `(guild_id, created_at)`, `(actor_id)`, l'index partiel
  `idx_action_runs_open (guild_id, requested_by) WHERE status IN
  ('pending_confirmation', 'pending_approval')` (une demande ouverte par membre)
  et, depuis P2-04, `idx_action_runs_undo_of (undo_of) WHERE undo_of IS NOT NULL`
- Une exécution normale est écrite en tâche de fond par `actions/runner.py` ;
  une demande en attente est écrite **tout de suite** (la carte porte son id),
  puis `claim_run` la passe à `running` de façon atomique et `finish_run` la
  ferme. Aucune purge pour l'instant (à décider, voir le compte rendu P1-08).

**Repository:** `db/repositories/actions.py` — `ActionsRepository` (`bot.db.actions`) :
`insert_run(...)`, `recent_runs(guild_id, limit)`, `runs_of_turn(turn_id)`,
`get_run(run_id)`, `claim_run(run_id, from_status)`, `finish_run(run_id, *, status, ...)`,
`open_request_of(guild_id, user_id)`, `set_approval_message(run_id, message_id)`,
et depuis P2-04 `undone_by(run_id)` (l'exécution `ok` qui l'a annulée, ou None)
et `shade_pinned(guild_id, message_id)` (une shade a épinglé ce message : ce
qu'elle peut désépingler d'elle-même)

**`shade_memories`** — la mémoire structurée des shades (PLAN §9.2, P2-06) :
une note typée par ligne, jamais du texte libre.

- `id TEXT` (`mem_` + 24 hex), `level` (`member` / `guild` / `channel` /
  `shade` ; `shade` pas écrit avant P2-09), `subject_type` (`user` / `guild` /
  `channel` / `shade`) + `subject_id BIGINT` (pour une note de salon, le salon
  parent d'un fil), `category` (`preference` / `fact` / `relation` / `event` /
  `rule` / `style`, CHECK), `key` (normalisée, ≤ 48), `value` (≤ 200),
  `confidence REAL`
- Origine : `guild_id` (NOT NULL), `channel_id`, `shade_id`, `message_id`,
  `public_channel` (le salon était visible par `@everyone` à l'écriture)
- `visibility` (`origin_guild` / `same_shade` / `all_shades`, calculée à
  l'écriture, **recalculée à l'usage**), `author_id` (qui l'a demandée ; mis
  à NULL quand cette personne fait effacer ses données), `source` (`action` /
  `extraction`), `embedding BYTEA` (float32, `text-embedding-3-small`, NULL
  tant que pas calculé), `created_at`, `updated_at`, `expires_at` (membre :
  180 jours après la dernière mise à jour, 30 jours après un départ ; salon :
  14 jours ; serveur : jamais)
- Unicité `(level, subject_type, subject_id, guild_id, key)` : réécrire la
  même clé met la note à jour (et vide l'embedding)
- Index : `(subject_type, subject_id, updated_at DESC)`, `(guild_id, level)`,
  `(expires_at) WHERE expires_at IS NOT NULL`, `(author_id) WHERE author_id
  IS NOT NULL`

**`shade_memory_scopes`** — la portée choisie par un membre (`/preferences`,
PLAN §9.3) : `user_id` PK, `scope` (`origin_guild` / `same_shade` /
`all_shades`, CHECK), `updated_at`. Pas de ligne = `same_shade`.

**Repository:** `db/repositories/shade_memories.py` —
`ShadeMemoriesRepository` (`bot.db.memories`) : écriture `upsert(**)`
(renvoie la ligne + `inserted`), `set_embedding`, `count_subject`, `has_key` ;
rappel `candidates(user_id, guild_id, channel_ids, limit)` (les notes du
membre partout + celles du serveur et du salon, non expirées, avec sa portée
jointe) ; côté membre `for_user`, `count_for_user`, `delete_user_note`,
`delete_user_notes`, `delete_key`, `forget_author` ; portée `get_scope`,
`set_scope`, `delete_scope` ; côté serveur `guild_notes`, `count_guild`,
`delete_guild_note`, `purge_guild` ; expiration et nuit `set_departed`,
`set_returned`, `delete_expired`, `missing_embeddings`, `trim_over_cap`.
Toutes les suppressions sont bornées (5000 lignes par appel).
`delete_shade_notes(shade_id)` (P2-09) efface les notes d'une shade supprimée.

**Shades personnalisées (P2-09)** — `db/repositories/custom_shades.py`
(`CustomShadesRepository`, `bot.db.custom_shades`) :

- **`shades`** : `id BIGSERIAL` PK (jamais réutilisé ; c'est le `shade_id`
  de la config, en texte décimal), `owner_user_id`, `name`, `aliases JSONB`,
  `personality JSONB` (la fiche P2-08 validée), `sheet_digest`, `avatar
  BYTEA` (≤ 2 Mio) + `avatar_type`, `version` (+1 à chaque modification),
  `created_at`, `updated_at`. Index `(owner_user_id)`.
- **`shade_deployments`** : `guild_id` **PK** (une shade par serveur),
  `shade_id` → `shades(id) ON DELETE CASCADE`, `deployed_by`, `active`,
  `settings JSONB`, l'identité d'avant (`previous_identity JSONB` : surnom,
  hash et source de l'avatar, `avatar_saved` ; `previous_avatar BYTEA` +
  type), `identity_applied`, `identity_status` (CHECK `pending` / `ok` /
  `failed` / `rate_limited` / `no_access` / `missing_permissions`),
  `identity_error`, `applied_version`, `created_at`, `updated_at`. Index
  `(shade_id)`.
- **`shade_guild_rules`** : `(guild_id, version)` PK, `rules JSONB` (liste
  de phrases), `created_by`, `created_at` ; 20 versions gardées par serveur.

Méthodes : `create_shade`, `get_shade(with_avatar)`, `shades_of`,
`count_owned`, `update_sheet` / `set_avatar` / `delete_shade` (propriétaire
dans le `WHERE`), `deployment`, `previous_avatar`, `deployments_of`,
`upsert_deployment` (`ON CONFLICT (guild_id)`, garde l'identité d'avant),
`save_previous_identity`, `set_identity_state`, `deactivate`,
`delete_deployment`, `current_rules`, `save_rules`.

**`shade_wakeups`** — réveils programmés des shades (PLAN §4.2 bis, P2-12),
`db/repositories/shade_wakeups.py` (`ShadeWakeupsRepository`,
`bot.db.wakeups`) : `id BIGSERIAL` PK, `guild_id`, `channel_id`, `shade_id`,
`created_by` (membre, ou `0` = la shade d'elle-même), `requested_by`, `note`
(≤ 500, modérée), `kind` (CHECK `once` / `recurring`), `next_fire_at
TIMESTAMPTZ` (UTC), `timezone` (IANA), `recurrence JSONB` (nul si ponctuel,
format dans `SHADES_INTEGRATION.md`), `last_fired_at`, `fire_count`, `status`
(CHECK `active` / `paused` / `done` / `cancelled`), `paused_reason`,
`last_outcome` (`fired` / `missed` / `skipped` / raison de pause),
`conversation_id`, `created_at`, `updated_at`. Index partiel
`idx_shade_wakeups_due (next_fire_at) WHERE status = 'active'`, index
`(guild_id, status)`. Méthodes : `create`, `get`, `list_guild`,
`count_active`, `update`, `claim_due(now, limit, plan)` (`FOR UPDATE SKIP
LOCKED`, nouvel état écrit dans la même transaction), `pause_guild`.

**`shade_event_subscriptions`** — abonnements des shades aux événements
Discord (PLAN §4.2 ter, P2-13), `db/repositories/shade_event_subscriptions.py`
(`ShadeEventSubscriptionsRepository`, `bot.db.event_subscriptions`, construit
au premier accès) : `id BIGSERIAL` PK, `guild_id`, `shade_id`, `event` (clé
du registre des logs sur la liste blanche de `shades/events.py`), `filters
JSONB` (`channel_ids`, `role_ids`, `bots`), `channel_id` (où elle parle),
`note` (≤ 500, modérée), `chance` (CHECK 1-100), `cooldown` (secondes),
`aggregate`, `created_by` (membre, ou `0` = la shade d'elle-même),
`requested_by`, `status` (CHECK `active` / `paused` / `cancelled`),
`paused_reason`, `last_fired_at`, `fire_count`, `last_outcome`, `created_at`,
`updated_at`. Index `(guild_id, status)`. Jamais lue par événement : un index
en mémoire (`services/shades_events.py`) est construit au démarrage
(`list_active`) et rafraîchi par serveur à chaque changement. Méthodes :
`create`, `get`, `list_guild`, `list_active(guild_ids)`, `count_active`,
`update`, `mark_fired` (une écriture par réveil).

**`shade_gifs`** — banques de GIFs des shades (PLAN §10.2, P2-14),
`db/repositories/shade_gifs.py` (`ShadeGifsRepository`, `bot.db.gifs`) :
`id BIGSERIAL` PK, `bank` (CHECK `moddy` / `guild`), `guild_id` (NULL pour la
banque Moddy, obligatoire pour `guild` — CHECK), `url` (https, hébergeur
stable, jamais le CDN Discord), `tags TEXT[]` (vocabulaire anglais de
`shades/gifs.py::TAGS`), `description` (≤ 200), `state` (CHECK `pending` /
`approved` / `rejected`), `moderation JSONB` (vraisemblances SafeSearch),
`added_by`, `created_at`. Index unique `(COALESCE(guild_id, 0), url)`, index
`(guild_id, state)`. Seules les lignes `approved` sont utilisées ; une ligne
`guild` ne sert que sur son serveur. Lue seulement quand la shade appelle
`gif.send` (jamais par message). Méthodes : `add_guild`, `set_state`,
`list_guild`, `count_guild`, `delete_guild`, `candidates(guild_id, tag, banks)`.
La banque Moddy est remplie par l'équipe (INSERT `bank = 'moddy'`,
`state = 'approved'`).

**`guild_credit_accounts`** et **`shade_usage_ledger`** — crédits à la
consommation (PLAN §14.5, P2-19, interrupteur `SHADES_CREDITS_ENABLED` coupé
par défaut), `db/repositories/shade_credits.py` (`ShadeCreditsRepository`,
`bot.db.credits`, construit au premier accès). Compte : `guild_id` PK,
`payer_user_id`, `status` (`active` / `suspended`), `quality` (`economy` /
`balanced` / `maximum`), `daily_cap_micros`, `monthly_cap_micros`,
`low_balance_micros` (NULL = aucun), `auto_recharge` JSONB, `balance_micros` +
`verified_at` (seules colonnes écrites par le bot). Journal **en ajout seul**
(déclencheur `shade_usage_ledger_no_change` qui refuse UPDATE / DELETE, source
de vérité du solde = `SUM(credits_micros)`) : `id` BIGSERIAL, `guild_id`,
`kind` (`topup` / `refund` / `adjustment` par le backend, `debit` par le bot),
`credits_micros` signé, `provider_cost_micros`, `turn_id`, `model`,
`tokens_in`, `tokens_out`, `usage` JSONB (crédits par usage), `external_id`
UNIQUE (id de paiement, idempotence), `payer_user_id`, `created_at` ; index
`(guild_id, created_at)`. Méthodes : `get_account`, `active_guilds`,
`set_reference_balance`, `append_debit`, `append_topup` (ON CONFLICT DO
NOTHING), `totals` (solde, débits du jour / mois UTC), `per_day`, `per_usage`,
`average_debit`. Contrat : `docs/integration/SHADES_CREDITS.md`.

**`guild_ai_keys`** — clés API des serveurs (PLAN §14.3, P2-18),
`db/repositories/guild_ai_keys.py` (`GuildAIKeysRepository`, `bot.db.ai_keys`,
construit au premier accès) : `guild_id` PK (une clé par serveur),
`provider`, `encrypted_key BYTEA` (nonce 12 octets + chiffré AES-GCM,
`gateway/llm/keys.py`, clé maîtresse `GUILD_AI_KEYS_MASTER_KEY`), `last4`
(seule partie en clair, pour l'affichage), `status` (CHECK `valid` /
`invalid`), `failure_kind` (`auth` / `credit`), `last_validated_at`,
`author_id`, `created_at`, `updated_at`. Méthodes : `get`, `upsert` (clé
validée → `valid`), `mark_invalid` (UPDATE atomique `valid → invalid`, vrai
seulement pour l'appel qui bascule : une notification par bascule), `delete`.
Lue au plus une fois par minute et par serveur (cache mémoire du processus, le
chiffré seulement), jamais pour un serveur sans Shades ni `own_key.enabled`.

**`shade_skills`** — compétences des shades (PLAN §5.5, P2-15),
`db/repositories/shade_skills.py` (`ShadeSkillsRepository`, `bot.db.skills`,
construit au premier accès) : `id BIGSERIAL` PK, `guild_id` (NULL = compétence
commune, copie de `shades/skills/*.md` synchronisée au démarrage), `name`,
`description` (≤ 150), `when_text` (≤ 200), `audience` (CHECK `public` /
`staff`), `language`, `content` (≤ 3 000 pour un serveur), `version`
(empreinte), `author_id` (NULL pour une commune), `created_at`, `updated_at`.
Index unique `((COALESCE(guild_id, 0)), name)`. Lue par serveur au plus une fois
toutes les 5 min (cache), jamais par message. Méthodes : `list_common`,
`upsert_common`, `delete_common`, `list_guild`, `upsert_guild`, `delete_guild`,
`get`.

---

---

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
