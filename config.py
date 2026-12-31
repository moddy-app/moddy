"""
Configuration de Moddy pour Railway
Les variables sont récupérées directement depuis l'environnement Railway
"""

import logging
import os
import sys
from pathlib import Path
from typing import List, Optional

logger = logging.getLogger("moddy.config")

# =============================================================================
# CONFIGURATION DISCORD
# =============================================================================

# Token du bot (obligatoire) - Variable Railway: DISCORD_TOKEN
TOKEN: str = os.environ.get("DISCORD_TOKEN", "")

# Préfixe par défaut pour les commandes
DEFAULT_PREFIX: str = os.environ.get("DEFAULT_PREFIX", "!")

# Mode debug
DEBUG: bool = os.environ.get("DEBUG", "False").lower() in ("true", "1", "yes", "on")

# IDs des développeurs (optionnel, le bot récupère depuis l'API Discord)
dev_ids_str = os.environ.get("DEVELOPER_IDS", "")
DEVELOPER_IDS: List[int] = [int(id.strip()) for id in dev_ids_str.split(",") if id.strip()]

# Moddy team guild + the channel where automod sanction appeals routed to the
# Moddy team are reviewed by staff.
MODDY_TEAM_GUILD_ID: int = int(os.environ.get("MODDY_GUILD_ID", "1394001780148535387"))
MODDY_APPEAL_CHANNEL_ID: int = int(os.environ.get("MODDY_APPEAL_CHANNEL_ID", "1521246998127317114"))

# Centralized notifications (docs/guides/NOTIFICATIONS.md): where abuse reports filed
# from a DM's flag button are reviewed, and where every step of their handling
# is logged. Both live in the Moddy team guild.
MODDY_NOTIF_REPORT_CHANNEL_ID: int = int(
    os.environ.get("MODDY_NOTIF_REPORT_CHANNEL_ID", "1541231528754028594"))
MODDY_NOTIF_REPORT_LOG_CHANNEL_ID: int = int(
    os.environ.get("MODDY_NOTIF_REPORT_LOG_CHANNEL_ID", "1541233478522241034"))

# Announcement translation (docs/features/ANNOUNCEMENT_TRANSLATION.md): the Moddy team
# channels whose messages are translated into every language the bot speaks the
# moment they are posted. Deliberately a hardcoded list and not a module: this
# is a support-server tool, not a feature offered to servers.
ANNOUNCEMENT_TRANSLATION_CHANNEL_IDS: list[int] = [
    int(part.strip())
    for part in os.environ.get(
        "ANNOUNCEMENT_TRANSLATION_CHANNEL_IDS",
        "1398625728467173376,1444505508546478232",
    ).split(",")
    if part.strip().isdigit()
]

# Announcement verification (docs/features/ANNOUNCEMENT_VERIFICATION.md): the
# support-server announcement channels whose posts a Manager or Developer can
# authenticate. Servers following them get a confirmation under each relayed copy.
ANNOUNCEMENT_VERIFICATION_CHANNEL_IDS: list[int] = [
    int(part.strip())
    for part in os.environ.get(
        "ANNOUNCEMENT_VERIFICATION_CHANNEL_IDS", "1410338969107042515",
    ).split(",")
    if part.strip().isdigit()
]

# Support requests (docs/features/SUPPORT_REQUESTS.md): where /bug-report lands, and
# where a server owner asking the team to configure Moddy for them lands. Both
# live in the Moddy team guild and are answered from the card itself.
MODDY_BUG_REPORT_CHANNEL_ID: int = int(
    os.environ.get("MODDY_BUG_REPORT_CHANNEL_ID", "1542307806055759943"))
MODDY_CONFIG_HELP_CHANNEL_ID: int = int(
    os.environ.get("MODDY_CONFIG_HELP_CHANNEL_ID", "1542307892970131516"))

# Bump prospects (docs/features/BUMP_PROSPECTS.md): servers that use a bump
# directory (DISBOARD, DiscordL…) with no bump reminder at all — neither another
# reminder bot nor Moddy's own module. Each one gets a card here, in the Moddy
# team guild, for the team to reach out. 0 = feature off.
MODDY_BUMP_PROSPECT_CHANNEL_ID: int = int(
    os.environ.get("MODDY_BUMP_PROSPECT_CHANNEL_ID", "1564692382107041894") or 0)

# Automod labeling queue (docs/features/AUTOMOD.md §9): every automod sanction and
# every doubtful decision is copied here, in the Moddy team guild, for the team
# to label. 0 = queue disabled (nothing is copied) until the channel exists.
def _int_or_zero(value: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


MODDY_AUTOMOD_LABEL_CHANNEL_ID: int = _int_or_zero(
    os.environ.get("MODDY_AUTOMOD_LABEL_CHANNEL_ID", "0"))
# Safety net on the queue's volume: at most this many cards per hour.
MODDY_AUTOMOD_LABEL_HOURLY_CAP: int = _int_or_zero(
    os.environ.get("MODDY_AUTOMOD_LABEL_HOURLY_CAP", "300"))

# Public Moddy URLs, referenced from panels, notifications and welcome cards.
SUPPORT_URL: str = os.environ.get("MODDY_SUPPORT_URL", "https://moddy.app/support")
WEBSITE_URL: str = os.environ.get("MODDY_WEBSITE_URL", "https://moddy.app").rstrip("/")
DASHBOARD_URL: str = os.environ.get("MODDY_DASHBOARD_URL", "https://dashboard.moddy.app")
# The public website, which hosts the sanction appeal page.
WEBSITE_URL: str = os.environ.get("MODDY_WEBSITE_URL", "https://moddy.app").rstrip("/")
DOCS_URL: str = os.environ.get("MODDY_DOCS_URL", "https://docs.moddy.app")
# Where a mini-bot sends people who want more than its single feature (its
# /about, its /config, its welcome DM) — docs/features/MINIBOTS.md.
MODDY_INVITE_URL: str = os.environ.get(
    "MODDY_INVITE_URL", "https://discord.com/oauth2/authorize?client_id=1373916203814490194")

# How a command is written inside a message Moddy sends: bold + inline code,
# e.g. **`/config`**. Not a clickable </config:id> mention — that id changes if
# the command is ever re-registered, and a stale mention renders as raw text.
def command_label(name: str) -> str:
    """Format a command name the way every Moddy message writes one."""
    return f"**`/{name.lstrip('/')}`**"

# =============================================================================
# BASE DE DONNÉES
# =============================================================================

# URL de connexion PostgreSQL - Variable Railway: DATABASE_URL
DATABASE_URL: Optional[str] = os.environ.get("DATABASE_URL")

# Pool de connexions — utilisé par db/base.py::connect().
# Chaque connexion asyncpg garde un cache de requêtes préparées et ses buffers,
# côté bot comme côté Postgres (service Railway facturé séparément). À l'échelle
# actuelle le pool n'est jamais saturé, d'où des défauts volontairement bas.
DB_POOL_MIN_SIZE: int = int(os.environ.get("DB_POOL_MIN_SIZE", "1"))
DB_POOL_MAX_SIZE: int = int(os.environ.get("DB_POOL_MAX_SIZE", "8"))

# =============================================================================
# CACHE DISCORD
# =============================================================================

# Whether to request every guild's full member list at startup.
#
# discord.py defaults this to True as soon as the `members` intent is on, which
# materialises one resident Member object (~1-2 KB) for every member of every
# guild -- by far the largest single memory cost of the process, and Railway
# bills RAM by the GB-minute.
#
# Almost nothing here needs a complete member list: the three places that
# iterate `guild.members` chunk on demand instead (see
# `utils/members.py::fetch_all_members`), and lookups go through
# `utils/members.py::get_or_fetch_member`, which falls back to a REST fetch on a
# cache miss. Set CHUNK_GUILDS_AT_STARTUP=true to restore the old behaviour
# without a code change if a regression shows up in production.
CHUNK_GUILDS_AT_STARTUP: bool = os.environ.get(
    "CHUNK_GUILDS_AT_STARTUP", "False"
).lower() in ("true", "1", "yes", "on")

# =============================================================================
# REDIS
# =============================================================================

# URL de connexion Redis - Variable Railway: REDIS_URL
REDIS_URL: Optional[str] = os.environ.get("REDIS_URL", "redis://localhost:6379")

# Mot de passe Redis (optionnel)
REDIS_PASSWORD: Optional[str] = os.environ.get("REDIS_PASSWORD") or None

# Secret HMAC partagé backend ⇄ bot pour signer les entrées du stream
# `moddy:tasks` - Variable Railway: TASK_STREAM_SECRET
# Générer avec: python -c "import secrets; print(secrets.token_urlsafe(48))"
# NE JAMAIS réutiliser REDIS_PASSWORD : le modèle de menace est précisément
# celui d'un attaquant qui possède déjà l'accès Redis. Voir docs/integration/TASK_SIGNATURE.md
TASK_STREAM_SECRET: str = os.environ.get("TASK_STREAM_SECRET", "")

# =============================================================================
# BROCOLI — salon de conversation avec l'assistant IA
# =============================================================================

# Base publique de l'API backend qui héberge Brocoli.
BROCOLI_API_URL: str = os.environ.get("BROCOLI_API_URL", "https://api.moddy.app")

# Secret HMAC partagé backend ⇄ bot pour signer les attestations d'identité
# envoyées à /ai - Variable Railway: BOT_ASSERT_SECRET
# Générer avec: python -c "import secrets; print(secrets.token_urlsafe(48))"
# NE JAMAIS réutiliser TASK_STREAM_SECRET : celui-là protège Redis contre un
# attaquant qui y a déjà accès, celui-ci permet de parler au nom d'un compte
# Discord. Rayons d'explosion différents, rotations indépendantes.
# Voir docs/features/BROCOLI_CHANNEL.md
BOT_ASSERT_SECRET: str = os.environ.get("BOT_ASSERT_SECRET", "")

# Guildes où la commande de création du salon est enregistrée. Vide = aucune :
# la fonctionnalité s'ouvre serveur par serveur, elle ne s'active pas partout.
# Doit correspondre à BOT_ASSERT_ALLOWED_GUILDS côté backend, sinon la commande
# existe mais toute conversation repart en 403.
BROCOLI_GUILD_IDS: list[int] = [
    int(part.strip())
    for part in os.environ.get("BROCOLI_GUILD_IDS", "").split(",")
    if part.strip().isdigit()
]

# Salons déjà existants à traiter comme des salons Brocoli, sans passer par
# /brocoli. Sert au serveur de test, et à reprendre la main si l'entrée en base
# est perdue : la commande crée un salon et l'enregistre, cette liste permet
# d'en désigner un qui existe déjà.
BROCOLI_CHANNEL_IDS: list[int] = [
    int(part.strip())
    for part in os.environ.get("BROCOLI_CHANNEL_IDS", "").split(",")
    if part.strip().isdigit()
]

# « Configurer pour moi » ouvre une conversation avec Brocoli en MP, au lieu du
# formulaire adressé à l'équipe. Demande BOT_ASSERT_SECRET, et
# BOT_ASSERT_ALLOWED_GUILDS=* côté backend : le bouton arrive sur des serveurs
# qu'aucune liste ne peut nommer d'avance.
BROCOLI_DM_ENABLED: bool = os.environ.get(
    "BROCOLI_DM_ENABLED", "false"
).lower() in ("true", "1", "yes")

# Fenêtre de déploiement uniquement (docs/integration/TASK_SIGNATURE.md §6) : accepte les
# entrées non signées tant que le backend ne signe pas encore. À remettre à
# false dès que le backend est en production.
TASK_STREAM_ALLOW_UNSIGNED: bool = os.environ.get(
    "TASK_STREAM_ALLOW_UNSIGNED", "false"
).lower() in ("true", "1", "yes")

# =============================================================================
# API KEYS
# =============================================================================

# DeepL API pour les traductions - Variable Railway: DEEPL_API_KEY
DEEPL_API_KEY: str = os.environ.get("DEEPL_API_KEY", "")

# OpenAI API - Variable Railway: OPENAI_API_KEY
OPENAI_API_KEY: str = os.environ.get("OPENAI_API_KEY", "")

# Fernet key for token_detector in-memory cache encryption - Variable Railway: TOKEN_DETECTOR_KEY
# Generate with: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
TOKEN_DETECTOR_KEY: str = os.environ.get("TOKEN_DETECTOR_KEY", "")

# =============================================================================
# ALTGUARD (anti multi-account verification service)
# =============================================================================
# The bot never talks to AltGuard's database: it calls two HTTP endpoints and
# exchanges two Redis Pub/Sub channels with it (see docs/features/ALTGUARD.md).

# Base URL of the AltGuard service - Variable Railway: ALTGUARD_API_URL
ALTGUARD_API_URL: str = os.environ.get(
    "ALTGUARD_API_URL", "https://verify.moddy.app"
).rstrip("/")

# Shared secret sent as `Authorization: Bearer` - Variable Railway: ALTGUARD_BOT_TOKEN
ALTGUARD_BOT_TOKEN: str = os.environ.get("ALTGUARD_BOT_TOKEN", "")

# =============================================================================
# MODDY HEALTH MONITOR (dead man's switch — see docs/infra/HEALTH_MONITOR.md)
# =============================================================================
# The bot pushes a heartbeat every 20s; the monitor never polls it. Either
# variable missing disables the heartbeat with a warning, never a crash.

# Base URL of the health monitor, no trailing slash - Variable Railway: HM_URL
HM_URL: str = os.environ.get("HM_URL", "").rstrip("/")

# Shared secret sent as `X-Health-Token` - Variable Railway: HM_INGEST_TOKEN
HM_INGEST_TOKEN: str = os.environ.get("HM_INGEST_TOKEN", "")

# =============================================================================
# BETTER STACK HEARTBEAT MONITOR (cron/heartbeat monitor, see docs/infra/HEALTH_MONITOR.md)
# =============================================================================
# Separate from the Moddy Health Monitor above: a plain GET every 3 minutes to
# a secret Better Stack URL means "alive"; GET .../fail reports a failure
# explicitly. Missing this variable disables the ping with a warning.

# Full secret heartbeat URL from the Better Stack heartbeat detail page,
# e.g. https://uptime.betterstack.com/api/v1/heartbeat/<TOKEN>
# Variable Railway: BETTERSTACK_HEARTBEAT_URL
BETTERSTACK_HEARTBEAT_URL: str = os.environ.get("BETTERSTACK_HEARTBEAT_URL", "").rstrip("/")

# =============================================================================
# TECHNICAL LOGS (internal staff webhooks)
# =============================================================================
# Internal technical logs are NOT sent by the bot itself but through Discord
# webhooks, one channel per event type. Each category reads its own webhook URL
# from a Railway environment variable. Any category left unset silently falls
# back to LOG_WEBHOOK_DEFAULT (and if that is unset too, the category is muted).
# See docs/infra/TECHNICAL_LOGS.md for the full contract.

# category -> environment variable name
LOG_WEBHOOK_ENV = {
    "guild_join": "LOG_WEBHOOK_GUILD_JOIN",
    "guild_remove": "LOG_WEBHOOK_GUILD_REMOVE",
    "error": "LOG_WEBHOOK_ERROR",
    "lifecycle": "LOG_WEBHOOK_LIFECYCLE",      # startup / shutdown / health
    "staff_command": "LOG_WEBHOOK_STAFF_COMMAND",
    "staff_action": "LOG_WEBHOOK_STAFF_ACTION",
    "command": "LOG_WEBHOOK_COMMAND",          # non-staff command usage
    "database": "LOG_WEBHOOK_DATABASE",        # config changes / important writes
    "security": "LOG_WEBHOOK_SECURITY",        # blacklist blocks & sensitive events
    "api_call": "LOG_WEBHOOK_API_CALL",        # gateway: every outbound API call
    # bot identity changed on a server (nickname / avatar / bio / name style)
    "bot_customization": "LOG_WEBHOOK_BOT_CUSTOMIZATION",
    # server moved from Manage, with its settings before / after (else: database)
    "manage_migration": "LOG_WEBHOOK_MANAGE_MIGRATION",
}

# Resolved category -> webhook URL (only those actually configured)
LOG_WEBHOOKS = {
    category: os.environ.get(env_var, "").strip()
    for category, env_var in LOG_WEBHOOK_ENV.items()
    if os.environ.get(env_var, "").strip()
}

# Optional single fallback webhook for any category without a dedicated URL
LOG_WEBHOOK_DEFAULT: str = os.environ.get("LOG_WEBHOOK_DEFAULT", "").strip()

# =============================================================================
# PARAMÈTRES DU BOT
# =============================================================================

# Intervalle de mise à jour du statut (en minutes)
STATUS_UPDATE_INTERVAL: int = int(os.environ.get("STATUS_UPDATE_INTERVAL", "10"))

# Intervalle de vérification des rappels (en secondes)
REMINDER_CHECK_INTERVAL: int = int(os.environ.get("REMINDER_CHECK_INTERVAL", "60"))

# Taille maximale du cache de préfixes
PREFIX_CACHE_SIZE: int = int(os.environ.get("PREFIX_CACHE_SIZE", "1000"))

# Timeout des commandes (en secondes)
COMMAND_TIMEOUT: int = int(os.environ.get("COMMAND_TIMEOUT", "60"))

# =============================================================================
# LIMITES ET SÉCURITÉ
# =============================================================================

# Nombre max de rappels par utilisateur
MAX_REMINDERS_PER_USER: int = int(os.environ.get("MAX_REMINDERS_PER_USER", "10"))

# Longueur max d'un tag
MAX_TAG_LENGTH: int = int(os.environ.get("MAX_TAG_LENGTH", "2000"))

# Nombre max de tags par serveur
MAX_TAGS_PER_GUILD: int = int(os.environ.get("MAX_TAGS_PER_GUILD", "50"))

# =============================================================================
# CHEMINS DU PROJET
# =============================================================================

# Racine du projet
ROOT_DIR: Path = Path(__file__).parent

# Dossiers principaux
COGS_DIR: Path = ROOT_DIR / "cogs"
STAFF_DIR: Path = ROOT_DIR / "staff"

# Fichier de logs
LOG_FILE: Path = ROOT_DIR / "moddy.log"

# =============================================================================
# MESSAGE VAULT (encrypted message history for the server logs)
# =============================================================================
# docs/features/MESSAGE_VAULT.md. The vault stays OFF unless both the master
# key and the storage server are set: the logs then behave as before (a
# deleted message Discord no longer had in cache is logged without content).


def _env_int(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.environ.get(name, default))
    except (TypeError, ValueError):
        value = default
    return max(low, min(high, value))


# 32 random bytes, base64 or hex (`python -c "import secrets;print(secrets.token_urlsafe(32))"`).
# Wraps every stored key. Losing it makes the whole history unreadable;
# rotating it needs a re-wrap of the key tables (see the doc).
MESSAGE_VAULT_MASTER_KEY: str = os.environ.get("MESSAGE_VAULT_MASTER_KEY", "")
# The private server Moddy alone can read, where the encrypted packets are posted.
MESSAGE_VAULT_GUILD_ID: int = _env_int("MESSAGE_VAULT_GUILD_ID", 0, 0, 2 ** 63 - 1)
# How long a message stays recoverable (one day key + one channel per day).
MESSAGE_VAULT_RETENTION_DAYS: int = _env_int("MESSAGE_VAULT_RETENTION_DAYS", 30, 1, 400)
# Storage channels per day (one webhook each): raise only if one webhook
# cannot keep up. retention x shards must stay well under Discord's 500 channels.
MESSAGE_VAULT_SHARDS: int = _env_int("MESSAGE_VAULT_SHARDS", 1, 1, 8)
# How often the buffered messages are encrypted and posted.
MESSAGE_VAULT_FLUSH_SECONDS: int = _env_int("MESSAGE_VAULT_FLUSH_SECONDS", 5, 2, 60)
# scrypt cost on the message id (2**N x 128 x 8 bytes of memory per call).
MESSAGE_VAULT_SCRYPT_LOG_N: int = _env_int("MESSAGE_VAULT_SCRYPT_LOG_N", 10, 8, 16)

# =============================================================================
# COULEURS DU BOT
# =============================================================================

COLORS = {
    "primary": 0x5865F2,  # Bleu Discord
    "success": 0x57F287,  # Vert
    "warning": 0xFEE75C,  # Jaune
    "error": 0xED4245,  # Rouge
    "info": 0x5865F2,  # Bleu
    "neutral": 0x99AAB5,  # Gris
    "developer": 0x9B59B6 # Violet
}

# =============================================================================
# ENVIRONMENT MODE
# =============================================================================

# Environment mode: "production", "development", "maintenance"
ENV_MODE: str = os.environ.get("ENV_MODE", "production").lower()

# In development mode, only these user IDs can use the bot
# Comma-separated list in env var, or falls back to DEVELOPER_IDS
dev_allowed_str = os.environ.get("DEV_ALLOWED_IDS", "")
DEV_ALLOWED_IDS: List[int] = [int(id.strip()) for id in dev_allowed_str.split(",") if id.strip()] or DEVELOPER_IDS

# Convenience helpers
IS_DEV = ENV_MODE == "development"
IS_PROD = ENV_MODE == "production"
IS_MAINTENANCE = ENV_MODE == "maintenance"

# =============================================================================
# VALIDATION DE LA CONFIGURATION
# =============================================================================

def validate_config():
    """Vérifie que la configuration est valide"""
    errors = []

    # Validate environment mode
    valid_modes = ("production", "development", "maintenance")
    if ENV_MODE not in valid_modes:
        errors.append(f"ENV_MODE '{ENV_MODE}' is invalid. Must be one of: {', '.join(valid_modes)}")

    logger.info(f"Environment mode: {ENV_MODE.upper()}")

    # Token obligatoire — sauf pour le service des mini-bots, qui ne se
    # connecte jamais en tant que Moddy (chaque mini-bot a son propre token,
    # voir minibots/spec.py et docs/features/MINIBOTS.md).
    if not TOKEN and os.environ.get("MODDY_SERVICE", "bot") != "minibots":
        errors.append("DISCORD_TOKEN manquant dans les variables d'environnement Railway")

    # Vérifier que les dossiers existent
    if not COGS_DIR.exists():
        COGS_DIR.mkdir(exist_ok=True)
        logger.info(f"Directory created: {COGS_DIR}")

    if not STAFF_DIR.exists():
        STAFF_DIR.mkdir(exist_ok=True)
        logger.info(f"Directory created: {STAFF_DIR}")

    # Avertissements non bloquants
    if not DATABASE_URL:
        logger.warning("DATABASE_URL not configured - running without database")

    if not REDIS_URL:
        logger.warning("REDIS_URL not configured - Redis features disabled")

    if BROCOLI_GUILD_IDS and len(BOT_ASSERT_SECRET) < 32:
        logger.error(
            "BROCOLI_GUILD_IDS is set but BOT_ASSERT_SECRET is missing or "
            "too short (32 minimum) - every Brocoli channel message will be "
            "rejected with a 401. Generate one with `python -c \"import secrets; "
            "print(secrets.token_urlsafe(48))\"` and set the SAME value on the bot "
            "and the backend."
        )

    if BROCOLI_DM_ENABLED and len(BOT_ASSERT_SECRET) < 32:
        logger.error(
            "BROCOLI_DM_ENABLED is set but BOT_ASSERT_SECRET is missing or too "
            "short (32 minimum) - Brocoli stays off in DMs and the configuration "
            "help button keeps asking the team."
        )

    if not TASK_STREAM_SECRET:
        logger.error(
            "TASK_STREAM_SECRET not configured - every moddy:tasks entry "
            "will be rejected (bot customization, staff announcements, panel "
            "updates and dashboard sanctions are disabled). Generate one with "
            "`python -c \"import secrets; print(secrets.token_urlsafe(48))\"` and "
            "set the SAME value on the bot and the backend."
        )
    elif len(TASK_STREAM_SECRET) < 32:
        logger.error(
            f"TASK_STREAM_SECRET is too short ({len(TASK_STREAM_SECRET)} "
            "chars, 32 minimum) - the backend refuses to sign below that length, "
            "so no task will ever verify."
        )

    if TASK_STREAM_ALLOW_UNSIGNED:
        logger.warning(
            "TASK_STREAM_ALLOW_UNSIGNED is enabled - unsigned moddy:tasks "
            "entries are executed. Deployment window only, turn it off."
        )

    if not DEEPL_API_KEY:
        logger.warning("DEEPL_API_KEY not configured - translate command disabled")

    if not OPENAI_API_KEY:
        logger.warning("OPENAI_API_KEY not configured - OpenAI features disabled")

    if DEBUG:
        logger.info("Debug mode enabled")

    # Si erreurs critiques, arrêter
    if errors:
        for error in errors:
            logger.error(error)
        sys.exit(1)

    logger.info("Configuration validated")


# Valider au chargement du module
if __name__ != "__main__":
    validate_config()

# =============================================================================
# EXPORT POUR DEBUG
# =============================================================================

if __name__ == "__main__":
    # Pour tester la config : python config.py
    print("\nRailway Configuration:")
    print(f"  ENV_MODE: {ENV_MODE}")
    print(f"  DISCORD_TOKEN: {'configured' if TOKEN else 'MISSING'}")
    print(f"  DATABASE_URL: {'configured' if DATABASE_URL else 'not configured'}")
    print(f"  DEEPL_API_KEY: {'configured' if DEEPL_API_KEY else 'not configured'}")
    print(f"  DEBUG: {DEBUG}")
    print(f"  DEFAULT_PREFIX: {DEFAULT_PREFIX}")
    print(f"  DEVELOPER_IDS: {DEVELOPER_IDS or 'Auto-detection'}")
    print(f"\nPaths:")
    print(f"  ROOT_DIR: {ROOT_DIR}")
    print(f"  COGS_DIR: {COGS_DIR}")
    print(f"  STAFF_DIR: {STAFF_DIR}")
    print(f"  LOG_FILE: {LOG_FILE}")

    # Affiche toutes les variables d'environnement Railway (pour debug)
    if DEBUG:
        print(f"\nRailway environment variables detected:")
        railway_vars = [k for k in os.environ.keys() if
                        'RAILWAY' in k or 'DISCORD' in k or 'DATABASE' in k or 'DEEPL' in k]
        for var in sorted(railway_vars):
            value = os.environ.get(var)
            if any(word in var for word in ('TOKEN', 'KEY', 'PASSWORD', 'SECRET', 'URL')):
                value = '***' if value else 'Not set'
            print(f"  {var}: {value}")
