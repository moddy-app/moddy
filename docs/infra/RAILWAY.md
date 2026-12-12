# Variables d'environnement Railway — Service Moddy Bot

Ce document liste toutes les variables d'environnement à configurer dans Railway pour le service `moddy` (bot Discord).

## Variables critiques

### DISCORD_TOKEN
**Valeur :** `<token-du-bot-discord>`
**Description :** Token d'authentification du bot Discord
**Obtention :** Discord Developer Portal → Applications → Bot → Token

### EMOJI_MIRROR
**Valeur :** `1` (absent par défaut)
**Description :** À mettre **uniquement** quand ce code tourne avec le token d'un
**autre bot** que Moddy (bot de test sur la branche `shades`, par exemple). Les
icônes de Moddy sont des émojis d'application de l'app Moddy : avec `1`, elles
sont copiées dans l'application du bot au premier démarrage (quelques minutes,
puis un seul appel API aux démarrages suivants) et leurs ids sont remplacés à
l'envoi. Ne pas mettre sur le vrai Moddy. Détails : `docs/features/MINIBOTS.md`.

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

## Serveur HTTP interne

### PORT
**Valeur :** `3000` (par défaut)
**Description :** Port sur lequel le bot expose `/health` et `/status`
**Note :** Le backend appelle `GET <BOT_URL>/status` pour les métriques du bot

## Empreinte mémoire et coût Railway

Railway facture la RAM à la GB-minute, et c'est de loin le premier poste de
coût du projet (≈93 % de la facture, contre ≈4 % pour le CPU). Ces variables
existent uniquement pour piloter cette empreinte.

### Boîte à outils : onnxruntime et py3langid (chargés à la demande)
Rien n'est chargé au démarrage ; le coût n'apparaît qu'au premier usage.
- **Suppression de fond** (`/image`, `tools/bg_removal.py`) : onnxruntime + numpy
  ≈ +87 Mo à l'import, pic ≈ 176 Mo de RSS pendant une image de 12 Mpx, ≈ 124 Mo
  après le déchargement du modèle (10 min sans usage). La bibliothèque onnxruntime
  reste mappée (≈ +95 Mo au-dessus du repos) jusqu'au redémarrage. Le modèle
  u2netp (4,7 Mo) est téléchargé une fois par déploiement (`U2NETP_DIR`,
  `U2NETP_URL`, `U2NETP_SHA256` pour surcharger).
- **Bouton Traduire** (`tools/langdetect.py`) : py3langid ≈ +55 à +65 Mo résidents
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

### Shades — interrupteurs (module `shades`)
- `SHADES_ENABLED` (défaut `false`) : coupure globale. Faux = Shades n'existe
  nulle part (module absent de `/config`, jamais chargé), quel que soit le
  reste.
- `SHADES_GUILD_IDS` (défaut vide) : identifiants des serveurs de test,
  séparés par des virgules. Le module n'existe que là, et seulement si
  `SHADES_ENABLED` est vrai. Lu via `shades.is_available(guild_id)`.
- Changer l'une des deux demande un redémarrage (lues au démarrage). Aucune
  dépendance ajoutée.

### Shades — sécurité (P1-06)
- `LOG_WEBHOOK_SHADES_ALERTS` : webhook du salon d'alertes graves Shades
  (catégorie `shades_alerts` de [TECHNICAL_LOGS.md](TECHNICAL_LOGS.md)). Vide =
  repli sur `LOG_WEBHOOK_DEFAULT`, puis muet.
- `SHADES_ABUSE_<CHAMP>` (optionnelles, réglages **côté équipe**, voir
  `shades/abuse.py::AbuseSettings`) : par ex. `SHADES_ABUSE_INSISTENT_AFTER`
  (3 injections / h), `SHADES_ABUSE_SERIOUS_AFTER` (8), `SHADES_ABUSE_FIRST_BLOCK_S`
  (3600), `SHADES_ABUSE_SECOND_BLOCK_S` (86400), `SHADES_ABUSE_SEVERE_BLOCK_S`
  (86400), `SHADES_ABUSE_ALERTS_PER_GUILD_PER_DAY` (20). Aucune n'est requise.

### Shades — confidentialité et conservation (P1-07)
- `BLAGUES_API_TOKEN` (optionnelle, P2-14) : jeton Blagues API (blagues en
  français, obtenu en se connectant avec Discord sur blagues-api.fr, page de
  profil). Absent = l'adaptateur est désactivé et les blagues françaises
  viennent de JokeAPI ou de l'adaptation par LLM. **À fournir par l'équipe.**
  Plafonds : `BLAGUES_PER_MINUTE` (20), `BLAGUES_PER_DAY` (2000).
- `JOKEAPI_ENABLED` (défaut `true`) : JokeAPI (sans clé) ; `JOKEAPI_PER_MINUTE`
  (60, l'API en permet 120).
  Les deux sources ne démarrent que si `SHADES_ENABLED` est vrai.
- `SHADES_GIF_HOSTS` (optionnelle, P2-14) : hébergeurs de GIFs acceptés,
  séparés par des virgules (défaut `media.tenor.com, c.tenor.com,
  media.giphy.com, i.giphy.com, i.imgur.com`). Les liens du CDN Discord sont
  toujours refusés.
- `SHADES_TURN_RETENTION_DAYS` (défaut `5`, borné entre 1 et 30) : durée de
  conservation des tours (`shade_turns`).
- `SHADES_FLAGGED_RETENTION_DAYS` (défaut `30`) : plafond de conservation des
  tours signalés (sortie bloquée, tentative sérieuse ou grave).
- `SHADES_ARCHIVE_WEBHOOK_REPLY`, `_INITIATIVE`, `_WAKEUP`, `_EVENT`,
  `_TRIGGER` (P2-20, optionnelles, **secrets**) : URL du webhook du salon
  d'archives de l'équipe pour ce type de conversation ;
  `SHADES_ARCHIVE_WEBHOOK_DEFAULT` sert aux types sans URL propre. **Aucune
  définie = archivage coupé** (les tours expirés sont supprimés sans archive,
  comme en partie 1). Voir [TECHNICAL_LOGS.md](TECHNICAL_LOGS.md).
- `SHADES_ARCHIVE_RETENTION_DAYS` (défaut `180`, `0` = garder) : durée de vie
  d'un message d'archive sur Discord (P2-20).

### Shades — couche LLM neutre (`bot.gateway.llm`)
Toutes optionnelles ; détails dans [API_GATEWAY.md](API_GATEWAY.md) → *Neutral LLM layer*.
- `SHADES_BUDGET_FREE_MICROS` (défaut `20000` = 0,02 $/jour/serveur),
  `SHADES_BUDGET_PREMIUM_MICROS` (défaut `200000` = 0,20 $), budget IA quotidien
  d'un serveur en micro-dollars. **Valeurs prudentes provisoires** : l'offre
  n'est pas décidée (PLAN §14.4, §19).
- `SHADES_BUDGET_GLOBAL_MICROS` (défaut `20000000` = 20 $/jour, `0` = désactivé)
  et `SHADES_BUDGET_GLOBAL_SOFT_PCT` (défaut `80`) : dépense totale du jour
  au-delà de laquelle les serveurs gratuits, puis tous, descendent d'un palier.
- `SHADES_BUDGET_HARD_CAP_PCT` (défaut `150`) : palier 5 « pause » ;
  `SHADES_BUDGET_HYSTERESIS_PCT` (défaut `5`).
- `GATEWAY_LLM_TIMEOUT_GATE` / `_TURN` / `_SUMMARY` / `_MODERATION` / `_JUDGE`
  (défauts 8 / 45 / 30 / 8 / 20 s) : délai max d'un appel par rôle.
- `LLM_COMPAT_NAME`, `LLM_COMPAT_BASE_URL`, `LLM_COMPAT_API_KEY` : second
  fournisseur compatible OpenAI (OpenRouter, vLLM…), désigné par son nom dans
  `gateway/llm/catalog.json`.
- `LLM_HARD_LIMIT_USD_PER_DAY` (défaut `20`) : limite **dure** de dépense IA
  par jour UTC, tous processus confondus. Au-delà, plus aucun appel payant ne
  part. `0` ou une valeur invalide = tout est refusé (pas de valeur « off »).
  Redis indisponible = tout est refusé. Voir [API_GATEWAY.md](API_GATEWAY.md)
  § Hard spend limit.
- `BEDROCK_API_KEY` (ou `AWS_BEARER_TOKEN_BEDROCK`), `BEDROCK_REGION` (défaut
  `us-east-1`), `BEDROCK_PROMPT_CACHE` (défaut `true`), `BEDROCK_TAIL_CACHE`
  (défaut `true`, second point de cache en fin de requête quand il y a des
  outils ; `0` le coupe seul) : fournisseur Amazon
  Bedrock (API Converse), désigné `bedrock` dans le catalogue. La modération
  reste chez OpenAI. Voir [API_GATEWAY.md](API_GATEWAY.md) § Amazon Bedrock.
- `GUILD_AI_KEYS_MASTER_KEY` (Shades P2-18, **à fournir par l'équipe**) : clé
  maîtresse du chiffrement des clés API des serveurs (AES-GCM), base64 de
  32 octets (`python -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"`).
  Absente ou invalide = la fonction « clé API du serveur » est **désactivée**.
  À ne jamais changer sans migration : les clés déjà enregistrées ne se
  déchiffreraient plus (les serveurs repassent alors sur Moddy et doivent
  ressaisir leur clé). Voir [API_GATEWAY.md](API_GATEWAY.md) § Server API keys.
- `SHADES_CREDITS_ENABLED` (Shades P2-19, **désactivé par défaut**) et
  `SHADES_CREDITS_RATE` (crédits par micro-dollar fournisseur, décimal positif :
  le tarif public, **décision produit en attente**). Sans les deux, aucun
  crédit n'est débité. Voir [SHADES_CREDITS.md](../integration/SHADES_CREDITS.md).
- `OPENAI_MODERATION_RPM` / `OPENAI_MODERATION_RPD` (défauts `100` / `20000`) :
  limites locales du modèle de modération ; gratuité et limites réelles **non
  vérifiées**.
- Mémoire : aucune dépendance ajoutée (Pydantic et aiohttp déjà présents, pas
  de SDK de fournisseur) ; le catalogue validé tient en quelques Ko.

### Shades — observabilité, observation (P1-09)
- `SHADES_TELEMETRY` (défaut vide = `none`) : `datadog` active l'export des
  traces vers Datadog LLM Observability (`shades/telemetry_datadog.py`).
  `ddtrace==4.17.2` est dans `requirements.txt` (ajouté le 2026-12-10) mais
  **n'est importé qu'avec `SHADES_TELEMETRY=datadog`** : sans la variable, il
  ne coûte rien en RAM.
- `DD_API_KEY` (clé d'API Datadog, **secret**), `DD_SITE=us5.datadoghq.com`,
  `DD_LLMOBS_AGENTLESS_ENABLED` (défaut `1` : pas d'agent Datadog sur
  Railway), `DD_LLMOBS_ML_APP` (défaut `moddy-shades`, le nom que le tableau de
  bord filtre), `DD_SERVICE` (défaut `moddy`), `DD_ENV` (défaut
  `production`) : lus par `LLMObs.enable`.
- `DD_APM_TRACING_ENABLED=false` : **obligatoire** avec `datadog`. Seul LLM
  Observability est utilisé ; sans cette variable, `ddtrace` essaie aussi
  d'envoyer des traces APM (refusées, bruit dans les logs). Aucune intégration
  automatique n'est activée (`integrations_enabled=False`).
- Organisation Datadog de Moddy : **US5** (`us5.datadoghq.com`). Une clé
  d'une autre région est refusée (HTTP 403).
- Tableau de bord : « Moddy — Shades (LLM Observability) », `3p2-tm9-iu8`
  dans l'organisation US5 (définition versionnée dans
  `docs/infra/datadog/shades-dashboard.json`, à réimporter si besoin :
  *Dashboards → New → Import dashboard JSON*). Ouvert à l'équipe sur `https://datadog.moddy.app`
  (Cloudflare Access, connexion Discord). Le Worker `moddy-datadog-gate`
  affiche le tableau en **embed sécurisé** Datadog : à chaque chargement il
  signe une URL (HMAC-SHA256 de `nonce|ts` avec le secret
  `DATADOG_EMBED_CREDENTIAL`, base `DATADOG_EMBED_URL`), valable 30 min et
  une seule fois, renouvelée toutes les 25 min par `/embed-url`. Le lien
  Datadog seul ne s'ouvre pas et une URL copiée ne sert plus. Le tableau vit
  dans le compte Datadog **étudiant** (US5), pas dans l'organisation brunel.
  Sans ces deux variables, le Worker retombe sur l'ancienne redirection
  `DATADOG_DASHBOARD_URL` (lien public, à supprimer une fois l'embed en
  place).
- `SHADES_TELEMETRY_METRICS` (défaut `1`) : avec `SHADES_TELEMETRY=datadog` et
  `DD_API_KEY`, le bot envoie aussi les métriques `moddy.shades.*` tirées de
  chaque trace (`shades/telemetry_metrics.py`, un POST par lot, hors du chemin
  critique) ; c'est sur elles que repose le tableau partagé. `0` les coupe.
- `SHADES_TELEMETRY_SAMPLE_RATE` (0..1, défaut `1`) : part des tours exportés ;
  une fraction en production.
- `SHADES_TELEMETRY_CONTENT_GUILD_IDS` (identifiants séparés par des virgules) :
  seuls serveurs dont le **contenu** (demande, réponse) peut partir, toujours
  exportés (100 %). Jamais pour un membre qui a refusé d'être lu. Ailleurs :
  métadonnées seulement (durées, jetons, coûts, modèles, décisions).
- `SHADES_OBSERVE_GUILD_IDS` (identifiants séparés par des virgules) : mode
  observation. Perception, conversations et porte tournent, la shade **ne parle
  jamais** ; seules les décisions sont journalisées (`shades observe …`, sans
  contenu) et comptées (`shades.observed`).
- **Garde-fous Shades (P2-16)**, lus seulement si `SHADES_ENABLED` est actif,
  éteints quand absents :
  - `SHADES_GUARD_MODE` : `observe` (défaut : verdicts enregistrés, sans
    effet), `active` (effets appliqués, décision de l'équipe sur les faux
    positifs), `off`.
  - `BEDROCK_GUARDRAIL_ID`, `BEDROCK_GUARDRAIL_VERSION` (numérotée, jamais
    `DRAFT`), `BEDROCK_GUARDRAIL_REGION` (défaut `eu-west-1`) : un guardrail
    créé dans la console AWS (filtre d'attaques de prompt + filtres de
    contenu + données sensibles) ; la clé est `BEDROCK_API_KEY` (sa politique
    doit permettre `bedrock:ApplyGuardrail`).
  - `AZURE_CONTENT_SAFETY_ENDPOINT` (ressource dans une région européenne),
    `AZURE_CONTENT_SAFETY_KEY`.
  - `SHADES_GUARD_CATALOG` : catalogue JSON (équipe seulement), défaut dans
    `gateway/guard/catalog.py`.
  - `BEDROCK_GUARDRAIL_PER_MINUTE`, `AZURE_CONTENT_SAFETY_PER_MINUTE` (300).
  - `MODDY_SHADES_REPORTS_CHANNEL_ID` : salon de l'équipe pour les
    signalements (cartes à boutons postées par le bot) ;
    `MODDY_SHADES_ONCALL_ROLE_ID` : rôle d'astreinte mentionné sur les cas
    graves. Sans salon, les signalements vont dans `shades_alerts`.
- `LOG_WEBHOOK_SHADES_ERRORS` : salon technique `shades_errors` (tour planté,
  boucle détectée, échecs répétés d'un fournisseur ; sans contenu).

### Shades — budget mémoire (P1-09)
Mesuré avec `python -m shades.eval.bench_ram` (`tracemalloc`, allocations
Python seulement, Python 3.11, 2026-12-10) :

| Mesure | Résultat |
|---|---|
| Import de Shades + `actions` + couche LLM (en plus de discord.py, pydantic, config, i18n) | ≈ 7,4 Mo |
| Mémoire **gardée** par le processus après 10 serveurs × 3 salons × 4 tours | 47 Ko au total |
| Idem après 100 serveurs | 67 Ko au total, soit ≈ 0,2 Ko par serveur de plus |
| Pic transitoire pendant les tours (avant ramasse-miettes) | 2,4 à 8 Mo |
| Côté Redis, par serveur simulé (anneau, conversations, compteurs) | ≈ 45 Ko |

L'état par serveur vit dans Redis, par conception : la RAM du bot ne grandit
presque pas avec le nombre de serveurs actifs. Ces chiffres sont un **plancher**
(pas de cache discord.py, pas de tampons du client Redis réel, pas la RSS du
processus). **Budget retenu** : import ≤ 16 Mo, mémoire gardée ≤ 32 Ko par
serveur actif ; vérifié à chaque `pytest` (`tests/shades/test_ram_budget.py`).
**Après P2-04** (même mesure, `--guilds 10 --channels 2 --turns 2`) : import
≈ **16 340 Ko**, soit 44 Ko sous le budget (les vagues P2-02 / P2-03 avaient
déjà monté l'import à ≈ 16,3 Mo). Les actions serveur ne chargent à l'import
que leurs déclarations ; handlers et modèles Pydantic sont importés au premier
appel (`services/server_actions_impl.py`, `services/server_action_params.py`,
`actions.spec.LazyParams`). Une prochaine vague d'actions devra faire de même.
**Après P2-08** (fiche de personnalité) : import ≈ **16 350 Ko** (34 Ko sous
le budget). Les modèles Pydantic de la fiche (`shades/model.py`) et le
compilateur coûtent ≈ **0,55 Mo** : ils ne sont chargés qu'au **premier tour
Shades** (`BuiltinShade.sheet` valide la fiche à la première lecture), donc
rien sur un bot dont aucun serveur n'utilise Shades ; un processus qui sert
Shades les paie une fois. Le bloc compilé est en cache (64 fiches au plus).
Avec `SHADES_TELEMETRY=datadog`, la file d'export garde au plus 500 traces
(quelques centaines de Ko), et `ddtrace` ajoute **≈ 24 Mo de RSS**
(`import ddtrace.llmobs` + `LLMObs.enable`, mesuré le 2026-12-10 sous macOS,
Python 3.11 ; à revérifier sur l'image Railway).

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
