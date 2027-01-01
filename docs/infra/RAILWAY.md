# Variables d'environnement Railway — Service Moddy Bot

Ce document liste toutes les variables d'environnement à configurer dans Railway pour le service `moddy` (bot Discord).

## Variables critiques

### DISCORD_TOKEN
**Valeur :** `<token-du-bot-discord>`
**Description :** Token d'authentification du bot Discord
**Obtention :** Discord Developer Portal → Applications → Bot → Token

### EMOJI_MIRROR
**Valeur :** absent par défaut (actif si `ENV_MODE=development`, inactif sinon) ; `1` / `0` pour forcer
**Description :** Utile quand ce code tourne avec le token d'un **autre bot** que
Moddy (bot de dev, bot de test). Les icônes de Moddy sont des émojis
d'application de l'app Moddy : elles sont copiées dans l'application du bot au
premier démarrage (quelques minutes, puis un seul appel API aux démarrages
suivants) et leurs ids sont remplacés à l'envoi. Ne pas mettre à `1` sur le vrai
Moddy. Détails : `docs/features/MINIBOTS.md`.

### DATABASE_URL
**Valeur :** `<fournie-par-railway>`
**Description :** URL de connexion PostgreSQL — **partagée avec le backend**, même base de données

### REDIS_URL
**Valeur :** `redis://<host>:<port>` ou fournie par Railway
**Description :** URL de connexion Redis — **partagée avec le backend** (Pub/Sub + Streams)

### REDIS_PASSWORD
**Valeur :** `<mot-de-passe-redis>` (optionnel si Redis sans auth)
**Description :** Mot de passe Redis, si requis

### TASK_STREAM_SECRET
**Valeur :** `<générer-avec-secrets.token_urlsafe(48)>` (32 caractères minimum)
**Description :** Secret HMAC partagé backend ⇄ bot signant chaque entrée du
stream `moddy:tasks`. **Même valeur des deux côtés.** Sans lui, le bot rejette
toutes les tâches (bot customization, annonces staff, `update_panel`, sanctions
dashboard) — voir [TASK_SIGNATURE.md](../integration/TASK_SIGNATURE.md)
**Génération :** `python -c "import secrets; print(secrets.token_urlsafe(48))"`
**Note :** ne **jamais** réutiliser `REDIS_PASSWORD` — le modèle de menace est
celui d'un attaquant qui a déjà l'accès Redis

### TASK_STREAM_ALLOW_UNSIGNED
**Valeur :** `false` (défaut)
**Description :** Fenêtre de déploiement uniquement : accepte les entrées
`moddy:tasks` **sans** signature tant que le backend ne signe pas encore. Une
signature erronée reste toujours rejetée. À repasser à `false` dès que le
backend est en production (voir [TASK_SIGNATURE.md](../integration/TASK_SIGNATURE.md) §6)

## Sécurité de l'API interne

### INTERNAL_API_SECRET
**Valeur :** `<générer-avec-secrets.token_urlsafe(32)>`
**Description :** Secret obligatoire pour protéger l'endpoint `/status` du bot
**Note :** Le backend doit envoyer `Authorization: Bearer <secret>` pour appeler `/status`. Le bot refuse maintenant l'accès si le secret est absent.
**Génération :**
```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

### TASK_STREAM_SECRET
**Valeur :** `<générer-un-secret-différent-avec-secrets.token_urlsafe(32)>`
**Description :** Secret HMAC partagé avec le backend pour signer les tâches sensibles du stream Redis `moddy:tasks`
**Note :** Utiliser exactement la même valeur côté bot et backend. Une valeur absente ou trop courte bloque la production et l'exécution des tâches.

## Brocoli — salon de conversation avec l'assistant IA

### BOT_ASSERT_SECRET
**Valeur :** `<générer-encore-un-autre-secret-avec-secrets.token_urlsafe(48)>`
**Description :** Secret HMAC signant les attestations d'identité envoyées à l'API `/ai` du backend (32 caractères minimum)
**Note :** Utiliser exactement la même valeur côté bot et backend. **Ne jamais réutiliser `TASK_STREAM_SECRET`** : celui-là protège Redis contre un attaquant qui y a déjà accès, celui-ci permet de parler au nom d'un compte Discord. Rayons d'explosion différents, rotations indépendantes. Voir `docs/features/BROCOLI_CHANNEL.md`.

### BROCOLI_GUILD_IDS
**Valeur :** ids de guildes séparés par des virgules, ex. `1421493239579676682`
**Description :** Serveurs où la commande `/brocoli` est enregistrée
**Note :** Vide = fonctionnalité entièrement désactivée (le cog ne se charge pas). Doit correspondre à `BOT_ASSERT_ALLOWED_GUILDS` côté backend, sinon la commande existe mais chaque message repart en `403`.

### BROCOLI_CHANNEL_IDS
**Valeur :** ids de salons séparés par des virgules, ex. `1544393707707437117`
**Description :** Salons déjà existants où Brocoli écoute, sans avoir à lancer `/brocoli`
**Note :** Le salon doit se trouver dans une guilde listée par `BROCOLI_GUILD_IDS`. Utile pour un salon de test, ou pour reprendre la main si l'entrée `guilds.data.brocoli` est perdue.

### BROCOLI_DM_ENABLED
**Valeur :** `true` ou `false` (défaut)
**Description :** « Configurer pour moi » ouvre une conversation avec Brocoli en MP au lieu du formulaire adressé à l'équipe
**Note :** Demande `BOT_ASSERT_SECRET`, et `BOT_ASSERT_ALLOWED_GUILDS=*` côté backend (à poser avant), sinon chaque message repart en `403`. Voir `docs/features/BROCOLI_CHANNEL.md` §11.

### BROCOLI_API_URL
**Valeur :** `https://api.moddy.app` (défaut)
**Description :** Base publique de l'API backend qui héberge Brocoli

## Discord

### DISCORD_CLIENT_ID
**Valeur :** ID de l'application Discord
**Description :** Client ID du bot Discord

### BOT_STATUS
**Valeur :** texte optionnel
**Description :** Statut personnalisé du bot

## Transfer from Manage

Voir [docs/features/MANAGE_MIGRATION.md](../features/MANAGE_MIGRATION.md).

### MANAGE_MIGRATION_ENABLED
`true` active le transfert. Absent ou autre : rien n'est visible.

### MANAGE_MIGRATION_SILENT
Facultatif. `true` : les transferts marchent, mais aucun MP n'en parle (arrivée, bilans,
propositions). Le message d'installation habituel reste. À retirer au lancement.

### MANAGE_MIGRATION_SECRET
Secret partagé avec Manage, dans les deux sens. Différent de `INTERNAL_API_SECRET`.

### MANAGE_INTERNAL_URL
URL de l'API interne de Manage : son port interne, ou son site suivi de `/passage-interne`
quand les deux bots ne partagent pas de réseau privé.

### MANAGE_EXPORT_FALLBACK
Facultatif. Dossier ou URL des exports `<guild_id>.json`, lus si Manage ne répond pas.

### MANAGE_MIGRATION_CANCEL_UNTIL
Facultatif. Date ISO limite pour annuler (défaut : `2027-01-15T23:59:59+01:00`).

## Serveur HTTP interne

### PORT
**Valeur :** fournie par Railway (`8080` en production), `3000` en local
**Description :** Port public sur lequel le bot expose `/health` et `/status`
**Port du backend :** l'API écoute aussi sur `INTERNAL_PORT` (`3000` par défaut), celui que le
backend appelle (`BOT_INTERNAL_URL`). Sans ce second port, un `PORT` différent de `3000` coupe
le backend du bot (`ConnectError`).
**Note :** Le backend appelle `GET <BOT_URL>/status` pour les métriques du bot
**IPv4 et IPv6 :** l'API écoute sur les deux (`internal_api/listen.py`). Le réseau privé
(`*.railway.internal`) des environnements créés avant le 16 octobre 2025 est en IPv6 seul ;
en IPv4 seul, le backend ne joint pas le bot (`ConnectError` : « Le bot est injoignable »,
envoi d'image de bienvenue refusé).

## Empreinte mémoire et coût Railway

Railway facture la RAM à la GB-minute, et c'est de loin le premier poste de
coût du projet (≈93 % de la facture, contre ≈4 % pour le CPU). Ces variables
existent uniquement pour piloter cette empreinte.

### Boîte à outils : onnxruntime et py3langid (chargés à la demande)
Rien n'est chargé au démarrage ; le coût n'apparaît qu'au premier usage.
- **Suppression de fond** (`/image`, `core/tools/bg_removal.py`) : onnxruntime + numpy
  ≈ +87 Mo à l'import, pic ≈ 176 Mo de RSS pendant une image de 12 Mpx, ≈ 124 Mo
  après le déchargement du modèle (10 min sans usage). La bibliothèque onnxruntime
  reste mappée (≈ +95 Mo au-dessus du repos) jusqu'au redémarrage. Le modèle
  u2netp (4,7 Mo) est téléchargé une fois par déploiement (`U2NETP_DIR`,
  `U2NETP_URL`, `U2NETP_SHA256` pour surcharger).
- **Bouton Traduire** (`core/tools/langdetect.py`) : py3langid ≈ +55 à +65 Mo résidents
  après le premier message éligible, pic transitoire ≈ 134 Mo pendant le chargement.
- **ffmpeg** (`imageio-ffmpeg`, `/convert` audio/vidéo) : ≈ 80 Mo de disque, 0 Mo
  de RAM au repos (processus externe, une conversion à la fois).

### MALLOC_ARENA_MAX
**Valeur recommandée :** `2`
**Description :** glibc alloue une arène mémoire (jusqu'à 64 Mo) **par thread**
et ne la rend jamais à l'OS. Le process fait tourner uvicorn, le bot et
plusieurs threads de bibliothèques, ce qui fait stagner le RSS bien au-dessus
de la mémoire réellement vivante. La brider à 2 arènes réduit typiquement le
RSS de 20 à 40 % sans aucun changement de code. À définir sur **tous** les
services Python du projet, pas seulement sur le bot.

### CHUNK_GUILDS_AT_STARTUP
**Valeur :** `False` (défaut) / `True` pour restaurer l'ancien comportement
**Description :** quand elle vaut `True`, discord.py télécharge la liste
complète des membres de **tous** les serveurs au démarrage et garde un objet
`Member` résident (~1 à 2 Ko) pour chacun — le plus gros poste mémoire du
process.

Avec la valeur par défaut (`False`), le cache ne contient que les membres que
Moddy a réellement vus (`MemberCacheFlags(joined=True)` : arrivées, messages,
interactions). Les recherches passent par `utils/members.py` :

- `get_or_fetch_member(guild, user_id)` — cache, puis un fetch REST sur défaut
  de cache. À utiliser partout où un `None` casserait une fonctionnalité
  (permissions de ticket, application d'une sanction, gate AltGuard…).
- `fetch_all_members(guild, cache=False)` — la liste complète à la demande, sans
  la laisser résidente. Réservée aux rares endroits qui en ont vraiment besoin
  (resync AltGuard, statistiques staff).

**Régression connue et assumée :** tout ce qui balaie *tous* les serveurs pour
savoir où un utilisateur est membre (`/mutualserver`, le compte de serveurs
partagés de `/team user`, le fan-out `on_user_update` des logs serveur) ne voit
plus que les serveurs où la personne est en cache. Y appliquer un fetch coûterait
une requête REST **par serveur**, ce qui est pire que la sous-estimation. Passer
`CHUNK_GUILDS_AT_STARTUP=true` restaure l'exactitude, au prix de la mémoire.

### SENTRY_TRACES_SAMPLE_RATE / SENTRY_PROFILES_SAMPLE_RATE
**Valeurs par défaut :** `0.01` / `0.0`
**Description :** le suivi d'erreurs (le seul usage réel de Sentry ici) n'est pas
concerné. Le tracing garde un tampon de spans par transaction et le profileur
lance un thread d'échantillonnage dédié (donc une arène malloc de plus). Les
remonter n'a d'intérêt que pour une investigation ponctuelle.

### Journalisation
Le logger racine suit `DEBUG` : `INFO` en production, `DEBUG` uniquement si
`DEBUG=True`. Le laisser en `DEBUG` fait formater et allouer par toutes les
bibliothèques des enregistrements que personne ne lit.

Sur Railway (détecté via `RAILWAY_ENVIRONMENT`), **aucun fichier de log n'est
écrit** : stdout est déjà collecté et le disque du conteneur est éphémère.
Ailleurs, un `RotatingFileHandler` plafonne `logs/moddy.log` à 5 Mo × 3.

Tout passe par `utils/console_logging.py` (Moddy et les mini-bots). Sur Railway,
chaque enregistrement est **une ligne de JSON sur stdout**, le
[format structuré](https://docs.railway.com/observability/logs#structured-logs) que
l'explorateur sait lire :

- `level` (`debug`, `info`, `warn`, `error`) donne la couleur et le filtre. Rien n'est
  écrit sur stderr : Railway l'afficherait en erreur, même pour un avertissement ;
- `message` garde ses retours à la ligne : un traceback = une seule entrée ;
- les autres clés se cherchent avec `@` : `logger`, `error_type`, et tout ce qui est
  passé dans `extra={...}` (`error_code`, `command`, `guild_id`, `user_id`…). Les
  identifiants Discord sont envoyés en texte, sinon l'explorateur les arrondirait.

Recherches utiles, dans l'onglet *Observability* :

| But | Filtre |
|---|---|
| Toutes les erreurs | `logs{level=error}` |
| Le code d'erreur donné par un membre | `logs{@error_code=1A2B3C4D}` |
| Les erreurs d'un serveur | `logs{level=error @guild_id=123456789012345678}` |
| Un module | `logs{@logger=moddy.modules.levels}` |
| Les refus de permission de Discord | `logs{@error_type=Forbidden}` |
| Erreurs par service dans le temps | `logs{level=error} rollup count by service` |

Les vérifications de santé réussies (`/health`, `/ping`) ne sont pas journalisées.

### Stockage des transcriptions de tickets

Les transcriptions de tickets (voir [TICKETS.md](../features/TICKETS.md)) sont la seule
fonctionnalité qui fait croître la base de données proportionnellement à
l'activité des serveurs. Trois choix la maintiennent négligeable :

- le corps est du JSON à clés courtes dont **tout champ vide est omis** ;
- les auteurs sont stockés **une fois** dans `ticket_transcript_authors`, pas à
  chaque message ;
- le tout est compressé en `zstd` niveau 19 (`utils/compression.py`).

En pratique un ticket de support de 30 messages occupe environ **300 octets**.
Les pièces jointes ne sont **jamais** téléchargées : seule leur URL CDN est
conservée, sinon l'archiveur deviendrait un service de stockage de fichiers.

Un serveur qui veut borner son empreinte règle `transcript_retention_days`
depuis `/config` → Tickets → Paramètres (`0` = pour toujours, valeur par défaut).

**Dépendance :** `zstandard>=0.22.0` est dans `requirements.txt`. Elle est
installée comme roue précompilée, sans compilation, et n'ajoute rien à la
mémoire résidente. Si elle venait à manquer, `utils/compression.py` retombe sur
`zlib` de la bibliothèque standard et enregistre le codec utilisé ligne par
ligne — les deux coexistent sans migration, donc son absence ne casse rien.

### Coffre de messages (contenu des logs hors de la RAM)

Le coffre ([MESSAGE_VAULT.md](../features/MESSAGE_VAULT.md)) garde le contenu
des messages des serveurs qui journalisent les suppressions/modifications,
**chiffré, dans un serveur Discord privé**, au lieu d'agrandir le cache mémoire
de discord.py (`max_messages=1000`). Désactivé tant que les deux premières
variables manquent.

| Variable | Défaut | Rôle |
|---|---|---|
| `MESSAGE_VAULT_MASTER_KEY` | — | 32 octets en base64 ou hex (`python -c "import secrets; print(secrets.token_urlsafe(32))"`). Chiffre toutes les clés stockées. **La perdre = perdre tout l'historique.** |
| `MESSAGE_VAULT_GUILD_ID` | — | Serveur privé de stockage. Moddy y a besoin de *Gérer les salons* et *Gérer les webhooks*. |
| `MESSAGE_VAULT_RETENTION_DAYS` | `30` | Durée pendant laquelle un message reste récupérable. |
| `MESSAGE_VAULT_SHARDS` | `1` | Salons de stockage par jour. |
| `MESSAGE_VAULT_FLUSH_SECONDS` | `5` | Intervalle d'envoi des paquets. |
| `MESSAGE_VAULT_SCRYPT_LOG_N` | `10` | Coût scrypt (≈ 1,5 ms et 1 Mo par message). |

Coût : RAM quasi nulle (quelques secondes de messages en tampon, ≤ 24 Mo de
paquets en cache), ~1,5 ms de CPU par message capturé réparti sur 4 threads.

## Service des mini-bots

Un **second service Railway**, depuis le même dépôt, fait tourner tous les
mini-bots dans un seul process (voir [MINIBOTS.md](../features/MINIBOTS.md)).

- Commande de démarrage : `python -m minibots.main`
- Mêmes `DATABASE_URL`, `REDIS_URL`, `REDIS_PASSWORD` que Moddy.
- **Pas de `DISCORD_TOKEN`** : le point d'entrée pose `MODDY_SERVICE=minibots`,
  ce qui lève cette vérification de `config.py`.
- `MINIBOT_<X>_TOKEN` : un token par mini-bot (nom déclaré dans `minibots/spec.py`) :
  `MINIBOT_BUMP_REMINDER_TOKEN`, `MINIBOT_ALTGUARD_TOKEN`.
- Pour le bot **AltGuard** : le même `ALTGUARD_BOT_TOKEN` que Moddy (et
  `ALTGUARD_API_URL` s'il diffère de la valeur par défaut). Sans lui, la
  vérification répond « indisponible ».
- `MINIBOTS_ENABLED` (optionnel) : ids séparés par des virgules ; vide = tous.
- `MINIBOTS_DB_POOL_MAX` (optionnel, défaut `3`) : le pool PostgreSQL de
  **tous** les mini-bots réunis.
- Les mêmes `LOG_WEBHOOK_*` que Moddy : chaque carte indique de quel bot elle vient.
- `MODDY_INVITE_URL` (optionnel) : le lien « Obtenir Moddy » des mini-bots.
- `MALLOC_ARENA_MAX=2` : comme pour Moddy.

Coût fixe mesuré : ~57-59 Mo au chargement (dont ~45 Mo pour discord.py), payés
une seule fois quel que soit le nombre de mini-bots. Ordre de déploiement :
Moddy d'abord (il crée `app_guilds`), puis les mini-bots.

## Variables optionnelles

### DEBUG
**Valeur :** `False` (production) / `True` (développement)

### ENV_MODE
**Valeur :** `production` | `development` | `maintenance`

### DEEPL_API_KEY
**Valeur :** Clé API DeepL (optionnel — désactive `/translate` si absent)

### GROQ_API_KEY
**Valeur :** Clé API Groq (optionnel — désactive la transcription vocale si absent)
**Note :** Les limites du compte Groq (requêtes/minute, secondes d'audio/heure…)
sont configurées dans `gateway/config.py` et surchargeables via
`GROQ_WHISPER_RPM`, `GROQ_WHISPER_RPD`, `GROQ_WHISPER_AUDIO_SECONDS_PER_HOUR`,
`GROQ_WHISPER_AUDIO_SECONDS_PER_DAY` — voir
[VOICE_TRANSCRIPTION.md](../features/VOICE_TRANSCRIPTION.md)

### BEDROCK_API_KEY
**Valeur :** Clé API Amazon Bedrock (optionnel : sans elle, la relance automatique
des tickets reconnaît seulement les salutations, tout autre message compte comme
une réponse). `BEDROCK_REGION` (défaut `us-east-1`) et `BEDROCK_HAIKU_RPM` (défaut
`120`) la complètent.

`BEDROCK_MONTHLY_USD` (défaut `8.5`) : plafond dur du mois, hors taxe, soit environ 10 € TTC.
Au-delà, toute réponse non vide à une relance compte comme une vraie réponse. Brocoli a le
sien, du même montant, sur le service Backend.

### GOOGLE_VISION_API_KEY
**Valeur :** Clé API Google Cloud (Vision API activée ; un compte de facturation
est exigé par Google même dans la tranche gratuite). Optionnelle : sans elle,
la détection d'images NSFW de l'automod, la modération des avatars/bannières
des membres et `/ocr` sont désactivées.
**Note :** la tranche gratuite (1000 unités / mois / fonctionnalité) est
protégée par des règles mensuelles *fail-closed* : `GOOGLE_VISION_SAFESEARCH_MONTHLY`
(images des messages), `GOOGLE_VISION_SAFESEARCH_PROFILE_MONTHLY` (avatars et
bannières des membres, budget **séparé**, défaut `1000`) et `GOOGLE_VISION_OCR_MONTHLY`
(défaut `1000`) — voir [API_GATEWAY.md](API_GATEWAY.md). Attention : Google
facture après 1000 unités / mois **par compte**, donc les deux budgets SafeSearch
cumulés (1000 + 1000 par défaut) peuvent dépasser la tranche gratuite ; baissez
l'une des deux variables si besoin.

### OPENAI_PROVENANCE_RPM / _RPD, OPENAI_PROVENANCE_AUTO_RPM / _RPD
**Valeur :** limites locales de la vérification de provenance OpenAI (détecteur
d'IA : C2PA + filigrane SynthID), avec la même `OPENAI_API_KEY`. OpenAI ne publie
pas de chiffre (« limites strictes », relèvement sur demande ; gratuit pour
l'instant) : recopier la page *Limits* de l'organisation, ou le log
`OpenAI provenance check limit: …` écrit au premier appel. Défauts : 10/min et 500/jour à la demande, 10/min et
1000/jour pour le module. Une organisation sans accès reçoit `404` : la
vérification est alors simplement absente. Voir [AI_DETECTOR.md](../features/AI_DETECTOR.md) §9.

### SAUCENAO_API_KEY / TRACEMOE_API_KEY
**Valeur :** clés gratuites SauceNAO et trace.moe. `/sauce` et le menu « Trouver
la source ». Sans SauceNAO, seule la recherche anime ; sans trace.moe la limite
est de 100 recherches par mois pour l'IP du bot.

### VIRUSTOTAL_API_KEY / URLSCAN_API_KEY
**Valeur :** clés VirusTotal et urlscan.io, optionnelles. `/link-check` et le menu
« Vérifier les liens » ; sans elles, seules les vérifications locales.
**Attention :** l'offre gratuite de VirusTotal **interdit l'usage commercial**
(Moddy a un Premium) : laisser vide ou prendre une licence commerciale.

### CLOUDCONVERT_API_KEY
**Valeur :** clé CloudConvert, optionnelle. `/convert` pour la bureautique avec
mise en page (DOCX/ODT/PPTX ↔ PDF) et les ebooks ; sans elle ces formats sont
masqués. 25 conversions gratuites par jour (`CLOUDCONVERT_PER_DAY`, fail-closed).
Limites et délais : voir [API_GATEWAY.md](API_GATEWAY.md).

### MODDY_AUTOMOD_LABEL_CHANNEL_ID
**Valeur :** ID du salon (serveur de l'équipe Moddy) où arrive la file
d'étiquetage de l'automod — chaque sanction et chaque doute. `0` (défaut) =
file désactivée. `MODDY_AUTOMOD_LABEL_HOURLY_CAP` (défaut `300`) plafonne le
nombre de cartes par heure. Voir [AUTOMOD.md §9](../features/AUTOMOD.md).

### ALTGUARD_API_URL
**Valeur :** URL de base du service AltGuard (défaut : `https://verify.moddy.app`)

### ALTGUARD_BOT_TOKEN
**Valeur :** Secret partagé envoyé en `Authorization: Bearer` sur
`/altguard/token` et `/altguard/membership/resync` (obligatoire pour le module
AltGuard — sans lui, le bouton de vérification répond « service indisponible »).
Les canaux Redis `altguard:verdict` / `altguard:membership` passent par le Redis
déjà configuré (`REDIS_URL`), rien à ajouter — voir [ALTGUARD.md](../features/ALTGUARD.md)

### HM_URL
**Valeur :** URL de base du Moddy Health Monitor, sans slash final (optionnel —
sans elle, le heartbeat se désactive proprement avec un warning)

### HM_INGEST_TOKEN
**Valeur :** Secret partagé envoyé en `X-Health-Token` sur
`POST /ingest/heartbeat` — identique sur tous les services surveillés
(optionnel, même comportement que `HM_URL` si absent) — voir
[HEALTH_MONITOR.md](HEALTH_MONITOR.md)

### BETTERSTACK_HEARTBEAT_URL
**Valeur :** URL secrète complète de la page « Heartbeat » Better Stack
(ex. `https://uptime.betterstack.com/api/v1/heartbeat/<TOKEN>`) — un simple
GET dessus toutes les 3 minutes signale que le bot va bien, `.../fail` un
échec explicite. Optionnel — sans elle, ce ping se désactive proprement
avec un warning (indépendant de `HM_URL`/`HM_INGEST_TOKEN` ci-dessus) — voir
[HEALTH_MONITOR.md](HEALTH_MONITOR.md)

## Notifications centralisées

Les deux salons vivent dans le serveur de l'équipe Moddy. Défauts dans
`config.py` — voir [NOTIFICATIONS.md](../guides/NOTIFICATIONS.md).

### MODDY_NOTIF_REPORT_CHANNEL_ID
**Valeur :** id de salon (défaut : `1541231528754028594`)
**Description :** Salon où sont postés les signalements d'abus déposés depuis le
bouton drapeau d'une notification, avec le panneau de revue (Claim / Voir le
message / Accepter / Refuser)

### MODDY_NOTIF_REPORT_LOG_CHANNEL_ID
**Valeur :** id de salon (défaut : `1541233478522241034`)
**Description :** Salon où chaque étape du traitement d'un signalement (créé,
pris en charge, accepté, refusé) est journalisée

## Demandes de support

Les deux salons vivent dans le serveur de l'équipe Moddy. Défauts dans
`config.py` — voir [SUPPORT_REQUESTS.md](../features/SUPPORT_REQUESTS.md).

### MODDY_BUG_REPORT_CHANNEL_ID
**Valeur :** id de salon (défaut : `1542307806055759943`)
**Description :** Salon où atterrissent les signalements `/bug-report`, avec la
carte staff (Prendre / Répondre / Fermer)

### MODDY_CONFIG_HELP_CHANNEL_ID
**Valeur :** id de salon (défaut : `1542307892970131516`)
**Description :** Salon où atterrissent les demandes « configurez-le pour moi »
envoyées depuis le bouton sous les annonces de Moddy

## Prospects bump

### MODDY_BUMP_PROSPECT_CHANNEL_ID
**Valeur :** id de salon (défaut : `1564692382107041894`, `0` = désactivé)
**Description :** Salon équipe où arrive une carte (Invitation / Prendre en charge /
Fermer) pour chaque serveur qui bumpe sur un annuaire sans aucun rappel — voir
[BUMP_PROSPECTS.md](../features/BUMP_PROSPECTS.md)

### MODDY_SUPPORT_URL / MODDY_DASHBOARD_URL / MODDY_DOCS_URL
**Valeurs :** `https://moddy.app/support`, `https://dashboard.moddy.app`,
`https://docs.moddy.app`
**Description :** Liens publics affichés sous `/config`, les cartes de support
et les notifications

### MODDY_WEBSITE_URL
**Valeur :** URL du site public (défaut : `https://moddy.app`)
**Description :** Base du lien « Faire appel » envoyé avec une sanction
(`/appels/<serveur>/<membre>`) — voir [SANCTION_APPEALS.md](../features/SANCTION_APPEALS.md)

## Métriques Datadog

`DD_API_KEY` (secret, organisation **US5**) active les métriques du bot ;
`DD_SITE`, `DD_ENV`, `DD_SERVICE`, `MODDY_DATADOG_METRICS` : voir
[DATADOG.md](DATADOG.md).

## Checklist Railway

- [ ] `DISCORD_TOKEN`
- [ ] `DATABASE_URL` (partagée avec le backend)
- [ ] `REDIS_URL` (partagée avec le backend)
- [ ] `REDIS_PASSWORD` (si Redis avec auth)
- [ ] `INTERNAL_API_SECRET` (obligatoire, protège `/status`)
- [ ] `TASK_STREAM_SECRET` (obligatoire, identique côté backend — sinon `moddy:tasks` est inopérant)
- [ ] `BOT_ASSERT_SECRET` (si salon Brocoli, identique côté backend, ≠ `TASK_STREAM_SECRET`)
- [ ] `BROCOLI_GUILD_IDS` (si salon Brocoli, identique à `BOT_ASSERT_ALLOWED_GUILDS`)
- [ ] `BROCOLI_CHANNEL_IDS` (facultatif — salon existant, sinon `/brocoli` en crée un)
- [ ] `BROCOLI_DM_ENABLED` (si Brocoli en MP, avec `BOT_ASSERT_ALLOWED_GUILDS=*` côté backend)
- [ ] `PORT` → `3000`
- [ ] `ENV_MODE` → `production`
- [ ] `DEBUG` → `False`
- [ ] `BOT_STATUS` (optionnel)
- [ ] `ALTGUARD_BOT_TOKEN` (optionnel, requis pour le module AltGuard)
- [ ] `ALTGUARD_API_URL` (optionnel, défaut `https://verify.moddy.app`)
- [ ] `MODDY_NOTIF_REPORT_CHANNEL_ID` (optionnel, défaut en dur dans `config.py`)
- [ ] `MODDY_NOTIF_REPORT_LOG_CHANNEL_ID` (optionnel, défaut en dur dans `config.py`)
- [ ] `MODDY_BUG_REPORT_CHANNEL_ID` (optionnel, défaut en dur dans `config.py`)
- [ ] `MODDY_CONFIG_HELP_CHANNEL_ID` (optionnel, défaut en dur dans `config.py`)
- [ ] `HM_URL` (optionnel, désactive le heartbeat si absent)
- [ ] `HM_INGEST_TOKEN` (optionnel, désactive le heartbeat si absent, identique sur tous les services)
- [ ] `BETTERSTACK_HEARTBEAT_URL` (optionnel, désactive le ping Better Stack si absent)
- [ ] `MALLOC_ARENA_MAX` → `2` (fortement recommandé — voir « Empreinte mémoire »)
- [ ] `CHUNK_GUILDS_AT_STARTUP` (optionnel, défaut `False` — `True` restaure l'ancien cache complet)
- [ ] `SENTRY_TRACES_SAMPLE_RATE` / `SENTRY_PROFILES_SAMPLE_RATE` (optionnels, défauts `0.01` / `0.0`)

## Dépannage

### Le bot ne démarre pas
- Vérifier que `DISCORD_TOKEN` est valide
- Vérifier que `DATABASE_URL` est accessible

### Redis non connecté
- Vérifier `REDIS_URL` et `REDIS_PASSWORD`
- Le bot démarre sans Redis mais les features Pub/Sub et Stream sont désactivées

### `/status` renvoie 401
- Vérifier que `INTERNAL_API_SECRET` est le même côté backend et bot

## Documentation connexe

- [BACKEND-INTEGRATION.md](../integration/BACKEND-INTEGRATION.md) — Architecture complète bot ↔ backend
- [NOTIFICATIONS.md](../guides/NOTIFICATIONS.md) — Système de notifications centralisées
