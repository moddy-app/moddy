"""
Core database class for Moddy.
ModdyDatabase inherits from all repository mixins.
"""

import asyncio
import asyncpg
import json
import copy
import logging
from typing import Optional, Dict, Any, List

from config import DB_POOL_MIN_SIZE, DB_POOL_MAX_SIZE
from db.repositories._utils import set_nested_value, fire_and_forget
from db.repositories.errors import ErrorRepository
from db.repositories.users import UserRepository
from db.repositories.guilds import GuildRepository
from db.repositories.attributes import AttributeRepository
from db.repositories.staff import StaffRepository
from db.repositories.staff_profiles import StaffProfileRepository
from db.repositories.reminders import ReminderRepository
from db.repositories.saved_messages import SavedMessageRepository
from db.repositories.interserver import InterserverRepository
from db.repositories.moderation import ModerationRepository
from db.repositories.appeals import AppealRepository
from db.repositories.enforcements import EnforcementRepository
from db.repositories.eval_candidates import EvalCandidateRepository
from db.repositories.precedents import PrecedentRepository
from db.repositories.automod_learning import AutomodLearningRepository
from db.repositories.automod_profiles import AutomodProfileRepository
from db.repositories.automod_approvals import AutomodApprovalRepository
from db.repositories.saved_roles import SavedRolesRepository
from db.repositories.token_alerts import TokenAlertRepository
from db.repositories.token_secrets import TokenSecretRepository
from db.repositories.subscription import SubscriptionRepository
from db.repositories.redirects import RedirectRepository
from db.repositories.banners import BannerRepository
from db.repositories.forms import FormsRepository
from db.repositories.social import SocialSubscriptionsRepository
from db.repositories.altguard import AltGuardRepository
from db.repositories.tickets import TicketsRepository
from db.repositories.temp_voice import TempVoiceRepository
from db.repositories.brocoli import BrocoliRepository
from db.repositories.modmail import ModmailRepository
from db.repositories.ticket_transcripts import TicketTranscriptRepository
from db.repositories.ticket_ratings import TicketRatingRepository
from db.repositories.legacy_transcripts import LegacyTranscriptRepository
from db.repositories.notifications import NotificationRepository
from db.repositories.support_requests import SupportRequestRepository
from db.repositories.bump import BumpReminderRepository
from db.repositories.channel_locks import ChannelLockRepository
from db.repositories.custom_messages import CustomMessageRepository
from db.repositories.mass_actions import MassActionRepository
from db.repositories.slowmode_holds import SlowmodeHoldRepository
from db.repositories.log_forum_posts import LogForumPostRepository
from db.repositories.surveillance import SurveillanceRepository
from db.repositories.bump_prospects import BumpProspectRepository
from db.repositories.member_applications import MemberApplicationRepository
from db.repositories.sanction_appeals import SanctionAppealRepository
from db.repositories.recruitment import RecruitmentRepository
from db.repositories.staff_team import StaffTeamRepository
from db.repositories.announcement_translations import AnnouncementTranslationRepository
from db.repositories.announcement_verifications import AnnouncementVerificationRepository
from db.repositories.stats import StatsRepository
from db.repositories.app_guilds import AppGuildsRepository
from db.repositories.actions import ActionsRepository
from db.repositories.levels import LevelsRepository
from db.repositories.activity import ActivityRepository
from db.repositories.economy import EconomyRepository
from db.repositories.backups import BackupsRepository
from db.repositories.manage_onboarding import ManageOnboardingRepository
from db.repositories.message_vault import MessageVaultRepository
from db.repositories.manage_migration import ManageMigrationRepository
from db.repositories.privacy import PrivacyRepository
from db.repositories.welcome_images import WelcomeImageRepository

logger = logging.getLogger('moddy.database')

# Connection pool configuration.
# Aliased from config.py so DB_POOL_MIN_SIZE / DB_POOL_MAX_SIZE are actually
# honoured — these used to be hardcoded here (5/20), which silently overrode the
# environment variables and left the config module's values dead.
POOL_MIN_SIZE = DB_POOL_MIN_SIZE
POOL_MAX_SIZE = DB_POOL_MAX_SIZE
COMMAND_TIMEOUT = 60

# Errors raised while ACQUIRING a connection that mean "Postgres is restarting /
# saturated right now" rather than "this query is wrong". Retried briefly so a
# database restart costs a short delay instead of a failed command.
_ACQUIRE_RETRY_DELAYS = (0.5, 1.5)


def _acquire_errors() -> tuple:
    return (
        OSError,  # ConnectionRefusedError, ConnectionResetError...
        asyncpg.CannotConnectNowError,
        asyncpg.TooManyConnectionsError,
        asyncpg.ConnectionDoesNotExistError,
        asyncpg.InterfaceError,
    )


class _ResilientAcquire:
    """Async context manager / awaitable around ``pool.acquire()`` that retries
    transient connection-establishment errors a couple of times."""

    def __init__(self, acquire, timeout):
        self._acquire = acquire
        self._timeout = timeout
        self._ctx = None

    async def _enter(self):
        errors = _acquire_errors()
        for delay in _ACQUIRE_RETRY_DELAYS + (None,):
            ctx = self._acquire(timeout=self._timeout)
            try:
                conn = await ctx.__aenter__()
                self._ctx = ctx
                return conn
            except errors as exc:
                if delay is None:
                    raise
                logger.warning("[DB] acquire failed (%s: %s), retrying in %.1fs",
                               type(exc).__name__, exc, delay)
                await asyncio.sleep(delay)

    async def __aenter__(self):
        return await self._enter()

    async def __aexit__(self, *exc):
        ctx, self._ctx = self._ctx, None
        if ctx is not None:
            return await ctx.__aexit__(*exc)

    def __await__(self):
        # ``conn = await pool.acquire()`` form (released with pool.release()).
        errors = _acquire_errors()

        async def _plain():
            for delay in _ACQUIRE_RETRY_DELAYS + (None,):
                try:
                    return await self._acquire(timeout=self._timeout)
                except errors:
                    if delay is None:
                        raise
                    await asyncio.sleep(delay)
        return _plain().__await__()


class _ResilientPool(asyncpg.pool.Pool):
    """asyncpg Pool whose ``acquire()`` retries transient connect errors.

    Same slots as Pool, so an existing instance can be re-classed in place.
    """

    __slots__ = ()

    def acquire(self, *, timeout=None):
        return _ResilientAcquire(super().acquire, timeout)


def _install_resilient_acquire(pool) -> None:
    """Make ``pool.acquire()`` retry transient connect errors (every
    ``pool.acquire()`` / ``pool.fetch()`` caller benefits)."""
    try:
        pool.__class__ = _ResilientPool
    except TypeError as exc:  # layout change in a future asyncpg: keep the stock pool
        logger.warning("[DB] resilient acquire not installed: %s", exc)


class ModdyDatabase(
    ErrorRepository,
    SurveillanceRepository,
    UserRepository,
    GuildRepository,
    AttributeRepository,
    StaffRepository,
    StaffProfileRepository,
    ReminderRepository,
    SavedMessageRepository,
    InterserverRepository,
    ModerationRepository,
    AppealRepository,
    EnforcementRepository,
    EvalCandidateRepository,
    PrecedentRepository,
    AutomodLearningRepository,
    AutomodProfileRepository,
    AutomodApprovalRepository,
    SavedRolesRepository,
    TokenAlertRepository,
    TokenSecretRepository,
    SubscriptionRepository,
    RedirectRepository,
    BannerRepository,
    FormsRepository,
    SocialSubscriptionsRepository,
    AltGuardRepository,
    TicketsRepository,
    TempVoiceRepository,
    BrocoliRepository,
    ModmailRepository,
    TicketTranscriptRepository,
    TicketRatingRepository,
    LegacyTranscriptRepository,
    NotificationRepository,
    SupportRequestRepository,
    BumpReminderRepository,
    ChannelLockRepository,
    CustomMessageRepository,
    MassActionRepository,
    SlowmodeHoldRepository,
    LogForumPostRepository,
    BumpProspectRepository,
    SanctionAppealRepository,
    RecruitmentRepository,
    StaffTeamRepository,
    MemberApplicationRepository,
    AnnouncementTranslationRepository,
    AnnouncementVerificationRepository,
    StatsRepository,
    AppGuildsRepository,
    WelcomeImageRepository,
):
    """Gestionnaire principal de la base de données"""

    def __init__(self, database_url: str = None, *, application_name: str = "Moddy Bot",
                 min_size: Optional[int] = None, max_size: Optional[int] = None):
        self.pool: Optional[asyncpg.Pool] = None
        self.database_url = database_url or "postgresql://moddy:password@localhost/moddy"
        # Shown in pg_stat_activity, so Moddy and the mini-bots process (same
        # database) can be told apart.
        self.application_name = application_name
        self.pool_min_size = POOL_MIN_SIZE if min_size is None else min_size
        self.pool_max_size = POOL_MAX_SIZE if max_size is None else max_size
        # Optional async hooks for technical logging of important writes.
        # Set by the bot once the tech logger is ready (see bot.setup_hook).
        # Signature: on_attribute_change(entity_type, entity_id, attribute,
        #                                old_value, new_value, changed_by, reason)
        #            on_data_change(table, entity_id, path, value)
        self.on_attribute_change = None
        self.on_data_change = None
        # action_runs (actions/runner.py): a namespace, not a mixin. Uses
        # self.pool lazily (set by connect()).
        self.actions = ActionsRepository(self)
        # XP per member, and what the activity rewards must remember.
        self.levels = LevelsRepository(self)
        self.activity = ActivityRepository(self)
        self.economy = EconomyRepository(self)
        # Message vault key tables (services/message_vault_service.py): a
        # namespace too, so its method names never collide with a mixin's.
        self.vault = MessageVaultRepository(self)
        # Transfers from Manage (services/manage_migration_service.py).
        self.manage_migrations = ManageMigrationRepository(self)
        # Server backups and their restorations.
        self.backups = BackupsRepository(self)
        # What follows a move from Manage: arrival message, recaps, proposals.
        self.manage_onboarding = ManageOnboardingRepository(self)
        # Everything held about one user: export and erasure (/privacy).
        self.privacy = PrivacyRepository(self)

    def _parse_jsonb(self, value: Any) -> dict:
        """Parse JSONB value that can be either a dict or a JSON string"""
        if not value:
            return {}
        if isinstance(value, dict):
            return value
        if isinstance(value, str):
            try:
                return json.loads(value)
            except (json.JSONDecodeError, TypeError):
                return {}
        return {}

    def _parse_jsonb_list(self, value: Any) -> list:
        """Parse JSONB value that should be a list"""
        if not value:
            return []
        if isinstance(value, list):
            return value
        if isinstance(value, str):
            try:
                result = json.loads(value)
                return result if isinstance(result, list) else []
            except (json.JSONDecodeError, TypeError):
                return []
        return []

    async def connect(self):
        """Establishes the database connection"""
        try:
            self.pool = await asyncpg.create_pool(
                self.database_url,
                min_size=self.pool_min_size,
                max_size=self.pool_max_size,
                command_timeout=COMMAND_TIMEOUT,
                server_settings={
                    'application_name': self.application_name,
                    'jit': 'off'
                }
            )
            _install_resilient_acquire(self.pool)
            logger.info("[OK] PostgreSQL database connected")

            # Initialize tables
            await self._init_tables()
            await self.migrate_staff_roles()

        except BaseException as e:
            # Never leave a half-initialised pool behind: the caller retries with
            # a fresh ModdyDatabase, and each leaked pool would hold connections.
            # (BaseException: a timeout from the caller cancels us mid-init.)
            if self.pool is not None:
                try:
                    self.pool.terminate()
                except Exception:
                    pass
                self.pool = None
            if isinstance(e, Exception):
                logger.error(f"[ERROR] PostgreSQL connection error: {e}")
            raise

    async def ping(self, timeout: float = 2.0) -> bool:
        """Cheap liveness probe (``SELECT 1``); never raises."""
        pool = self.pool
        if pool is None:
            return False
        try:
            async def _probe():
                async with pool.acquire() as conn:
                    return await conn.fetchval("SELECT 1")
            return (await asyncio.wait_for(_probe(), timeout=timeout)) == 1
        except Exception:
            return False

    async def close(self):
        """Closes the connection"""
        if self.pool:
            await self.pool.close()

    async def _update_entity_data(self, table: str, id_column: str, entity_id: int, path: str, value: Any):
        """Update a specific part of an entity's data (shared by update_user_data and update_guild_data)"""
        if (table, id_column) not in {
            ("users", "user_id"),
            ("guilds", "guild_id"),
        }:
            raise ValueError("Unsupported entity table")
        async with self.pool.acquire() as conn, conn.transaction():
            # First, ensure the entity exists
            await conn.execute(f"""
                INSERT INTO {table} ({id_column}, data, attributes, created_at, updated_at)
                VALUES ($1, '{{}}'::jsonb, '{{}}'::jsonb, NOW(), NOW())
                ON CONFLICT ({id_column}) DO NOTHING
            """, entity_id)

            # Get current data. FOR UPDATE: this is a read-modify-write of the
            # whole JSON document, and two processes (Moddy and the mini-bots)
            # write the same guild rows — without the row lock, two concurrent
            # writes to different paths would silently drop one of them.
            row = await conn.fetchrow(
                f"SELECT data FROM {table} WHERE {id_column} = $1 FOR UPDATE", entity_id)

            # Handle both dict and string JSON responses from PostgreSQL
            if row and row['data']:
                if isinstance(row['data'], str):
                    current_data = json.loads(row['data'])
                elif isinstance(row['data'], dict):
                    current_data = row['data']
                else:
                    current_data = {}
            else:
                current_data = {}

            logger.debug(f"[DB] Before update for {id_column} {entity_id}: {current_data}")
            logger.debug(f"[DB] Updating path '{path}' with value {json.dumps(value)}")

            # Build the nested structure in Python
            path_parts = path.split('.')

            # Update the data structure (use deepcopy to avoid modifying original)
            updated_data = set_nested_value(copy.deepcopy(current_data), path_parts, value)

            # Save the complete updated structure
            result = await conn.execute(f"""
                UPDATE {table}
                SET data = $1::jsonb,
                    updated_at = NOW()
                WHERE {id_column} = $2
            """,
                json.dumps(updated_data),
                entity_id
            )

            # Verify the data was saved
            after = await conn.fetchrow(f"SELECT data FROM {table} WHERE {id_column} = $1", entity_id)
            logger.debug(f"[DB] After update for {id_column} {entity_id}: {after['data'] if after else 'None'}")
            logger.debug(f"[DB] Update result: {result}")

            # Verify the path exists - handle both dict and string JSON
            if after and after['data']:
                # Convert to dict if it's a string
                if isinstance(after['data'], str):
                    saved_data = json.loads(after['data'])
                else:
                    saved_data = after['data']

                current = saved_data
                for part in path_parts:
                    if isinstance(current, dict) and part in current:
                        current = current[part]
                    else:
                        logger.error(f"[DB] [ERROR] Verification failed! Path {path} not found in saved data")
                        raise Exception(f"Data verification failed: path {path} not found after update")

                logger.debug(f"[DB] [OK] Verification successful: data correctly saved at path {path}")
            else:
                logger.error(f"[DB] [ERROR] Verification failed! No data found for {id_column} {entity_id}")
                raise Exception("Data verification failed: no data in database")

        # Technical-log hook (best-effort, never blocks the write)
        if self.on_data_change:
            try:
                fire_and_forget(self.on_data_change(table, entity_id, path, value), name="on_data_change")
            except Exception as exc:
                logger.debug(f"[DB] on_data_change hook failed: {exc}")

    async def _init_tables(self):
        """Creates tables if they do not exist"""
        async with self.pool.acquire() as conn:
            # Errors table
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS errors (
                    error_code VARCHAR(8) PRIMARY KEY,
                    error_type VARCHAR(100),
                    message TEXT,
                    file_source VARCHAR(255),
                    line_number INTEGER,
                    traceback TEXT,
                    user_id BIGINT,
                    guild_id BIGINT,
                    command VARCHAR(100),
                    timestamp TIMESTAMPTZ DEFAULT NOW(),
                    context JSONB DEFAULT '{}'::jsonb,
                    sentry_event_id VARCHAR(32),
                    sentry_issue_id VARCHAR(20)
                )
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_errors_timestamp ON errors(timestamp)
            """)

            # Add Sentry columns if they don't exist (migration)
            await conn.execute("""
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name='errors' AND column_name='sentry_event_id'
                    ) THEN
                        ALTER TABLE errors ADD COLUMN sentry_event_id VARCHAR(32);
                    END IF;

                    IF NOT EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name='errors' AND column_name='sentry_issue_id'
                    ) THEN
                        ALTER TABLE errors ADD COLUMN sentry_issue_id VARCHAR(20);
                    END IF;
                END $$;
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_errors_user ON errors(user_id)
            """)

            # Table des utilisateurs
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    user_id BIGINT PRIMARY KEY,
                    attributes JSONB DEFAULT '{}'::jsonb,
                    data JSONB DEFAULT '{}'::jsonb,
                    stripe_customer_id VARCHAR(50),
                    email VARCHAR(255),
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    updated_at TIMESTAMPTZ DEFAULT NOW()
                )
            """)

            # Migration: Add stripe_customer_id and email columns if they don't exist
            await conn.execute("""
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name = 'users'
                        AND column_name = 'stripe_customer_id'
                    ) THEN
                        ALTER TABLE users ADD COLUMN stripe_customer_id VARCHAR(50);
                    END IF;

                    IF NOT EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name = 'users'
                        AND column_name = 'email'
                    ) THEN
                        ALTER TABLE users ADD COLUMN email VARCHAR(255);
                    END IF;
                END $$;
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_users_attributes ON users USING GIN (attributes)
            """)

            # Table des serveurs
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS guilds (
                    guild_id BIGINT PRIMARY KEY,
                    attributes JSONB DEFAULT '{}'::jsonb,
                    data JSONB DEFAULT '{}'::jsonb,
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    updated_at TIMESTAMPTZ DEFAULT NOW()
                )
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_guilds_attributes ON guilds USING GIN (attributes)
            """)

            # Table d'audit des attributs
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS attribute_changes (
                    id SERIAL PRIMARY KEY,
                    entity_type VARCHAR(10) CHECK (entity_type IN ('user', 'guild')),
                    entity_id BIGINT NOT NULL,
                    attribute_name VARCHAR(50),
                    old_value TEXT,
                    new_value TEXT,
                    changed_by BIGINT,
                    changed_at TIMESTAMPTZ DEFAULT NOW(),
                    reason TEXT
                )
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_attribute_changes_entity
                ON attribute_changes(entity_type, entity_id)
            """)

            # Table des permissions staff
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS staff_permissions (
                    user_id BIGINT PRIMARY KEY,
                    roles JSONB DEFAULT '[]'::jsonb,
                    denied_commands JSONB DEFAULT '[]'::jsonb,
                    role_permissions JSONB DEFAULT '{}'::jsonb,
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    updated_at TIMESTAMPTZ DEFAULT NOW(),
                    created_by BIGINT,
                    updated_by BIGINT
                )
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_staff_permissions_roles
                ON staff_permissions USING GIN (roles)
            """)

            # Table des rappels
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS reminders (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    guild_id BIGINT,
                    channel_id BIGINT,
                    message TEXT NOT NULL,
                    remind_at TIMESTAMPTZ NOT NULL,
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    sent BOOLEAN DEFAULT FALSE,
                    sent_at TIMESTAMPTZ,
                    failed BOOLEAN DEFAULT FALSE,
                    send_in_channel BOOLEAN DEFAULT FALSE
                )
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_reminders_user_id ON reminders(user_id)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_reminders_remind_at ON reminders(remind_at)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_reminders_sent ON reminders(sent)
            """)

            # Table des messages sauvegardés
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS saved_messages (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    message_id BIGINT NOT NULL,
                    channel_id BIGINT NOT NULL,
                    guild_id BIGINT,
                    author_id BIGINT NOT NULL,
                    author_username TEXT,
                    content TEXT,
                    attachments JSONB DEFAULT '[]'::jsonb,
                    embeds JSONB DEFAULT '[]'::jsonb,
                    created_at TIMESTAMPTZ NOT NULL,
                    saved_at TIMESTAMPTZ DEFAULT NOW(),
                    message_url TEXT,
                    note TEXT,
                    raw_message_data JSONB DEFAULT '{}'::jsonb
                )
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_saved_messages_user_id ON saved_messages(user_id)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_saved_messages_saved_at ON saved_messages(saved_at)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_saved_messages_author_id ON saved_messages(author_id)
            """)

            # Table des messages inter-serveur
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS interserver_messages (
                    moddy_id VARCHAR(8) PRIMARY KEY,
                    original_message_id BIGINT NOT NULL,
                    original_guild_id BIGINT NOT NULL,
                    original_channel_id BIGINT NOT NULL,
                    author_id BIGINT NOT NULL,
                    author_username TEXT,
                    content TEXT,
                    timestamp TIMESTAMPTZ DEFAULT NOW(),
                    status VARCHAR(20) DEFAULT 'active',
                    is_moddy_team BOOLEAN DEFAULT FALSE,
                    relayed_messages JSONB DEFAULT '[]'::jsonb,
                    created_at TIMESTAMPTZ DEFAULT NOW()
                )
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_interserver_original_message ON interserver_messages(original_message_id)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_interserver_author ON interserver_messages(author_id)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_interserver_status ON interserver_messages(status)
            """)

            # Migration: Add role_permissions column if it doesn't exist
            await conn.execute("""
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name = 'staff_permissions'
                        AND column_name = 'role_permissions'
                    ) THEN
                        ALTER TABLE staff_permissions
                        ADD COLUMN role_permissions JSONB DEFAULT '{}'::jsonb;
                    END IF;
                END $$;
            """)

            # Migration: Add author_username and raw_message_data to saved_messages if they don't exist
            await conn.execute("""
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name = 'saved_messages'
                        AND column_name = 'author_username'
                    ) THEN
                        ALTER TABLE saved_messages
                        ADD COLUMN author_username TEXT;
                    END IF;

                    IF NOT EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name = 'saved_messages'
                        AND column_name = 'raw_message_data'
                    ) THEN
                        ALTER TABLE saved_messages
                        ADD COLUMN raw_message_data JSONB DEFAULT '{}'::jsonb;
                    END IF;
                END $$;
            """)

            # ----------------------------------------------------------------
            # Moderation cases (case / sanction / event model).
            # See docs/features/MODERATION_CASES.md. A case is a moderation folder
            # decoupled from the Discord context: subject / issuer / scope are
            # each a (*_type, *_id) couple so new kinds can be added without a
            # structural migration.
            # ----------------------------------------------------------------

            # ENUM types (idempotent — Postgres has no CREATE TYPE IF NOT EXISTS).
            await conn.execute("""
                DO $$ BEGIN
                    CREATE TYPE case_type AS ENUM ('global', 'network', 'guild', 'external');
                EXCEPTION WHEN duplicate_object THEN null; END $$;
            """)
            await conn.execute("""
                DO $$ BEGIN
                    CREATE TYPE subject_type AS ENUM ('discord_user', 'discord_guild', 'moddy_user', 'external');
                EXCEPTION WHEN duplicate_object THEN null; END $$;
            """)
            await conn.execute("""
                DO $$ BEGIN
                    CREATE TYPE issuer_type AS ENUM ('discord_user', 'moddy_staff', 'automod', 'system', 'external');
                EXCEPTION WHEN duplicate_object THEN null; END $$;
            """)
            await conn.execute("""
                DO $$ BEGIN
                    CREATE TYPE scope_type AS ENUM ('discord_guild', 'network', 'platform', 'external_service');
                EXCEPTION WHEN duplicate_object THEN null; END $$;
            """)
            await conn.execute("""
                DO $$ BEGIN
                    CREATE TYPE case_status AS ENUM ('open', 'closed');
                EXCEPTION WHEN duplicate_object THEN null; END $$;
            """)
            await conn.execute("""
                DO $$ BEGIN
                    CREATE TYPE sanction_action AS ENUM ('warn', 'mute', 'ban', 'restrict', 'revoke_access');
                EXCEPTION WHEN duplicate_object THEN null; END $$;
            """)
            await conn.execute("""
                DO $$ BEGIN
                    CREATE TYPE sanction_status AS ENUM ('active', 'expired', 'revoked');
                EXCEPTION WHEN duplicate_object THEN null; END $$;
            """)
            await conn.execute("""
                DO $$ BEGIN
                    CREATE TYPE event_type AS ENUM (
                        'comment', 'evidence', 'note',
                        'sanction_added', 'sanction_revoked', 'sanction_expired',
                        'status_change'
                    );
                EXCEPTION WHEN duplicate_object THEN null; END $$;
            """)
            await conn.execute("""
                DO $$ BEGIN
                    CREATE TYPE author_type AS ENUM ('discord_user', 'moddy_staff', 'system');
                EXCEPTION WHEN duplicate_object THEN null; END $$;
            """)

            # Drop the legacy single-table cases system (replaced by the model
            # below). Old moderation data is not migrated — the schemas are
            # incompatible and the legacy table was already truncate-on-migrate.
            await conn.execute("DROP TABLE IF EXISTS moderation_cases CASCADE")

            # cases — the folder
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS cases (
                    id            UUID PRIMARY KEY,
                    reference     TEXT NOT NULL UNIQUE,
                    type          case_type NOT NULL,
                    subject_type  subject_type NOT NULL,
                    subject_id    TEXT NOT NULL,
                    issuer_type   issuer_type NOT NULL,
                    issuer_id     TEXT,
                    scope_type    scope_type NOT NULL,
                    scope_id      TEXT,
                    reason        TEXT NOT NULL,
                    status        case_status NOT NULL DEFAULT 'open',
                    status_locked BOOLEAN NOT NULL DEFAULT FALSE,
                    group_id      UUID,
                    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)

            # case_sanctions — the sanctions (one case may carry several)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS case_sanctions (
                    id              UUID PRIMARY KEY,
                    case_id         UUID NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
                    action          sanction_action NOT NULL,
                    expires_at      TIMESTAMPTZ,
                    status          sanction_status NOT NULL DEFAULT 'active',
                    issued_by_type  issuer_type NOT NULL,
                    issued_by_id    TEXT,
                    note            TEXT,
                    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
                    revoked_at      TIMESTAMPTZ,
                    revoked_by_type issuer_type,
                    revoked_by_id   TEXT
                )
            """)

            # case_events — the chronological timeline
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS case_events (
                    id           UUID PRIMARY KEY,
                    case_id      UUID NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
                    type         event_type NOT NULL,
                    author_type  author_type,
                    author_id    TEXT,
                    content      TEXT,
                    payload      JSONB,
                    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)

            # Indexes (lookups, subject/scope history, group, expiry, timeline).
            await conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_cases_reference ON cases (reference)")
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_cases_subject ON cases (subject_type, subject_id)")
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_cases_scope ON cases (scope_type, scope_id)")
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_cases_group ON cases (group_id) WHERE group_id IS NOT NULL")
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_sanctions_case ON case_sanctions (case_id)")
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_sanctions_expiry ON case_sanctions (expires_at)
                WHERE status = 'active' AND expires_at IS NOT NULL
            """)
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_events_case_time ON case_events (case_id, created_at)")

            # case_appeals — a sanctioned user's appeal of an automod sanction.
            # route: 'server' (guild mods) | 'team' (Moddy team).
            # status: pending | accepted | refused | transformed | cancelled.
            # Status is a plain TEXT+CHECK (not a PG enum) to stay migration-free.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS case_appeals (
                    id              UUID PRIMARY KEY,
                    case_id         UUID NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
                    sanction_id     UUID,
                    subject_id      TEXT NOT NULL,
                    guild_id        TEXT NOT NULL,
                    action          TEXT,
                    route           TEXT NOT NULL,
                    status          TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending','accepted','refused','transformed','cancelled')),
                    reason          TEXT,
                    decided_by_type TEXT,
                    decided_by_id   TEXT,
                    decision_note   TEXT,
                    new_action      TEXT,
                    claimed_by_id   TEXT,
                    claimed_at      TIMESTAMPTZ,
                    dm_channel_id   TEXT,
                    dm_message_id   TEXT,
                    review_channel_id TEXT,
                    review_message_id TEXT,
                    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
                    decided_at      TIMESTAMPTZ
                )
            """)
            # Migration: add the claim columns to pre-existing tables.
            await conn.execute("""
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name='case_appeals' AND column_name='claimed_by_id'
                    ) THEN
                        ALTER TABLE case_appeals ADD COLUMN claimed_by_id TEXT;
                        ALTER TABLE case_appeals ADD COLUMN claimed_at TIMESTAMPTZ;
                    END IF;
                END $$;
            """)
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_appeals_case ON case_appeals (case_id)")
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_appeals_subject ON case_appeals (subject_id)")
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_appeals_status ON case_appeals (status)")
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_appeals_sanction ON case_appeals (sanction_id)")

            # sanction_appeals — appeals of manual server sanctions (the
            # `sanction_appeals` module): a form filled in DM, posted in the
            # server's forum, accepted or refused by its moderators. One open
            # appeal per case. See docs/features/SANCTION_APPEALS.md.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS sanction_appeals (
                    id              UUID        PRIMARY KEY,
                    case_id         UUID        NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
                    sanction_id     UUID,
                    guild_id        BIGINT      NOT NULL,
                    user_id         BIGINT      NOT NULL,
                    status          TEXT        NOT NULL DEFAULT 'draft'
                        CHECK (status IN ('draft','pending','accepted','refused')),
                    form            JSONB       NOT NULL DEFAULT '{}'::jsonb,
                    thread_id       BIGINT,
                    message_id      BIGINT,
                    decided_by      BIGINT,
                    decision_reason TEXT,
                    decided_at      TIMESTAMPTZ,
                    next_appeal_at  TIMESTAMPTZ,
                    reminder_sent   BOOLEAN     NOT NULL DEFAULT FALSE,
                    submitted_at    TIMESTAMPTZ,
                    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            await conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_sanction_appeals_open "
                "ON sanction_appeals (case_id) WHERE status IN ('draft','pending')")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_sanction_appeals_case "
                "ON sanction_appeals (case_id, created_at)")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_sanction_appeals_guild "
                "ON sanction_appeals (guild_id, status)")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_sanction_appeals_reminder "
                "ON sanction_appeals (next_appeal_at) "
                "WHERE status = 'refused' AND reminder_sent = FALSE")

            # recruitment_applications — staff applications (the `recruitment`
            # module): a form filled on the website, posted in the position's
            # forum. One open application per member and position, so no two
            # posts for the same one. See docs/features/RECRUITMENT.md.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS recruitment_applications (
                    id              UUID        PRIMARY KEY,
                    guild_id        BIGINT      NOT NULL,
                    user_id         BIGINT      NOT NULL,
                    position_id     TEXT        NOT NULL,
                    status          TEXT        NOT NULL DEFAULT 'draft',
                    form            JSONB       NOT NULL DEFAULT '{}'::jsonb,
                    thread_id       BIGINT,
                    message_id      BIGINT,
                    decided_by      BIGINT,
                    decision_reason TEXT,
                    decided_at      TIMESTAMPTZ,
                    submitted_at    TIMESTAMPTZ,
                    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            # The status list grew (expired, withdrawn): replace the constraint.
            await conn.execute(
                "ALTER TABLE recruitment_applications "
                "DROP CONSTRAINT IF EXISTS recruitment_applications_status_check")
            await conn.execute(
                "ALTER TABLE recruitment_applications "
                "ADD CONSTRAINT recruitment_applications_status_check CHECK (status IN "
                "('draft','pending','accepted','refused','expired','withdrawn'))")
            await conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_recruitment_open "
                "ON recruitment_applications (guild_id, user_id, position_id) "
                "WHERE status IN ('draft','pending')")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_recruitment_guild "
                "ON recruitment_applications (guild_id, status, created_at)")
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS recruitment_panels (
                    guild_id   BIGINT PRIMARY KEY,
                    channel_id BIGINT NOT NULL,
                    message_id BIGINT NOT NULL
                )
            """)

            # staff_events / staff_absences — the `staff` module (staff team): the
            # history of rank changes and the declared absences. The backend
            # reads them. No CHECK on `kind`: warnings or reviews may be added.
            # See docs/features/STAFF_TEAM.md.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS staff_events (
                    id             UUID        PRIMARY KEY,
                    guild_id       BIGINT      NOT NULL,
                    user_id        BIGINT      NOT NULL,
                    actor_id       BIGINT,
                    kind           TEXT        NOT NULL,
                    ladder_id      TEXT,
                    pole_name      TEXT,
                    from_grade_id  TEXT,
                    to_grade_id    TEXT,
                    from_name      TEXT,
                    to_name        TEXT,
                    reason         TEXT,
                    source         TEXT        NOT NULL DEFAULT 'command',
                    data           JSONB       NOT NULL DEFAULT '{}'::jsonb,
                    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_staff_events "
                "ON staff_events (guild_id, user_id, created_at DESC)")
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS staff_absences (
                    id              UUID        PRIMARY KEY,
                    guild_id        BIGINT      NOT NULL,
                    user_id         BIGINT      NOT NULL,
                    starts_at       TIMESTAMPTZ NOT NULL,
                    ends_at         TIMESTAMPTZ NOT NULL,
                    reason          TEXT,
                    status          TEXT        NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending','approved','refused','cancelled','ended')),
                    decided_by      BIGINT,
                    decision_reason TEXT,
                    decided_at      TIMESTAMPTZ,
                    channel_id      BIGINT,
                    message_id      BIGINT,
                    role_given      BOOLEAN     NOT NULL DEFAULT FALSE,
                    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_staff_absences "
                "ON staff_absences (guild_id, status, ends_at)")

            # case_enforcements — the appeal countdown of a global sanction
            # *group*. When the Moddy team sanctions someone, the consequences
            # that are not immediate (subscription cancellation, leaving the
            # sanctioned servers, deleting their data) are deferred by a grace
            # period so the subject can appeal. One row per case group.
            # status: pending | halted (an appeal was filed) | executed | cancelled.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS case_enforcements (
                    group_id      UUID PRIMARY KEY,
                    subject_type  subject_type NOT NULL,
                    subject_id    TEXT NOT NULL,
                    level         TEXT NOT NULL,
                    deadline      TIMESTAMPTZ NOT NULL,
                    status        TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending','halted','executed','cancelled')),
                    premium       BOOLEAN NOT NULL DEFAULT FALSE,
                    notified      BOOLEAN NOT NULL DEFAULT FALSE,
                    halted_by     TEXT,
                    halted_reason TEXT,
                    halted_at     TIMESTAMPTZ,
                    executed_at   TIMESTAMPTZ,
                    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_enforcements_due "
                "ON case_enforcements (deadline) WHERE status = 'pending'")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_enforcements_subject "
                "ON case_enforcements (subject_type, subject_id)")

            # bump_reminders — one row per (guild, directory), never more.
            # The module's *config* lives in guilds.data.modules.bump_reminder;
            # this is the live half: what is pending right now. A second bump
            # before the reminder fires upserts the same row, which is how the
            # countdown restarts without ever stacking two reminders. The
            # partial index is the sweeper's query, verbatim.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS bump_reminders (
                    guild_id          BIGINT      NOT NULL,
                    bot_key           TEXT        NOT NULL,
                    channel_id        BIGINT      NOT NULL,
                    due_at            TIMESTAMPTZ NOT NULL,
                    sent              BOOLEAN     NOT NULL DEFAULT FALSE,
                    bumper_id         BIGINT,
                    opt_in            BOOLEAN     NOT NULL DEFAULT FALSE,
                    thanks_channel_id BIGINT,
                    thanks_message_id BIGINT,
                    bumped_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (guild_id, bot_key)
                )
            """)
            # Which application owns the pending row (Moddy or a mini-bot):
            # each one's sweeper only claims its own, so a reminder armed by
            # the Bump Reminder mini-bot is never swallowed by Moddy's sweeper
            # (claimed, marked sent, then dropped because Moddy does not run the
            # module there). Moved with the module on a transfer.
            await conn.execute("""
                ALTER TABLE bump_reminders
                ADD COLUMN IF NOT EXISTS app TEXT NOT NULL DEFAULT 'moddy'
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_bump_reminders_app_due
                ON bump_reminders (app, due_at) WHERE sent = FALSE
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_bump_reminders_due "
                "ON bump_reminders (due_at) WHERE sent = FALSE")

            # member_levels — XP per (server, member), see docs/features/LEVELS.md.
            # The level is computed from the XP, never stored. `present` keeps
            # members who left out of the leaderboard without losing their XP.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS member_levels (
                    guild_id         BIGINT      NOT NULL,
                    member_id        BIGINT      NOT NULL,
                    xp               BIGINT      NOT NULL DEFAULT 0 CHECK (xp >= 0),
                    present          BOOLEAN     NOT NULL DEFAULT TRUE,
                    last_activity_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    decayed_at       TIMESTAMPTZ,
                    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (guild_id, member_id)
                )
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_member_levels_rank "
                "ON member_levels (guild_id, xp DESC) WHERE present")

            # level_card_images — the background a server chose for /level,
            # cropped and re-encoded (~100 KB): a Discord link would expire.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS level_card_images (
                    guild_id   BIGINT      PRIMARY KEY,
                    image      BYTEA       NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)

            # activity_claims / activity_invites — what the activity rewards
            # must remember across restarts, see docs/features/ACTIVITY.md.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS activity_claims (
                    guild_id   BIGINT      NOT NULL,
                    module_id  TEXT        NOT NULL,
                    source     TEXT        NOT NULL,
                    ref        TEXT        NOT NULL,
                    claimed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (guild_id, module_id, source, ref)
                )
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS activity_invites (
                    guild_id   BIGINT      NOT NULL,
                    member_id  BIGINT      NOT NULL,
                    inviter_id BIGINT      NOT NULL,
                    joined_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                    left_at    TIMESTAMPTZ,
                    PRIMARY KEY (guild_id, member_id)
                )
            """)

            # economy_* — balances (scope 0 = Oddies, shared by every server;
            # otherwise the server's own currency) and purchases, see
            # docs/features/ECONOMY.md.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS economy_wallets (
                    scope_id     BIGINT      NOT NULL,
                    member_id    BIGINT      NOT NULL,
                    balance      BIGINT      NOT NULL DEFAULT 0 CHECK (balance >= 0),
                    earned_day   DATE,
                    earned_today BIGINT      NOT NULL DEFAULT 0,
                    daily_day    DATE,
                    daily_streak INTEGER     NOT NULL DEFAULT 0,
                    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (scope_id, member_id)
                )
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS economy_members (
                    guild_id  BIGINT  NOT NULL,
                    member_id BIGINT  NOT NULL,
                    present   BOOLEAN NOT NULL DEFAULT TRUE,
                    PRIMARY KEY (guild_id, member_id)
                )
            """)
            # status: pending (paid, still owed), done, refunded, expired (role
            # taken back). expires_at: end of a temporary role.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS economy_purchases (
                    id               BIGSERIAL   PRIMARY KEY,
                    guild_id         BIGINT      NOT NULL,
                    scope_id         BIGINT      NOT NULL,
                    member_id        BIGINT      NOT NULL,
                    item_id          TEXT        NOT NULL,
                    item_name        TEXT        NOT NULL,
                    kind             TEXT        NOT NULL,
                    price            BIGINT      NOT NULL,
                    note             TEXT,
                    role_id          BIGINT,
                    status           TEXT        NOT NULL,
                    expires_at       TIMESTAMPTZ,
                    order_channel_id BIGINT,
                    order_message_id BIGINT,
                    handled_by       BIGINT,
                    handled_at       TIMESTAMPTZ,
                    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            for statement in (
                    "idx_economy_purchases_item ON economy_purchases (guild_id, item_id)",
                    "idx_economy_purchases_member ON economy_purchases (guild_id, member_id)",
                    "idx_economy_purchases_expiry ON economy_purchases (expires_at) "
                    "WHERE status = 'done' AND expires_at IS NOT NULL",
                    "idx_economy_purchases_owed ON economy_purchases (created_at) "
                    "WHERE status = 'pending' AND order_message_id IS NULL"):
                await conn.execute(f"CREATE INDEX IF NOT EXISTS {statement}")
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS economy_secrets (
                    id          BIGSERIAL PRIMARY KEY,
                    guild_id    BIGINT    NOT NULL,
                    item_id     TEXT      NOT NULL,
                    content     TEXT      NOT NULL,
                    shared      BOOLEAN   NOT NULL DEFAULT FALSE,
                    purchase_id BIGINT
                )
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_economy_secrets_item "
                "ON economy_secrets (guild_id, item_id, id) WHERE purchase_id IS NULL")
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS economy_item_images (
                    guild_id BIGINT NOT NULL,
                    item_id  TEXT   NOT NULL,
                    image    BYTEA  NOT NULL,
                    PRIMARY KEY (guild_id, item_id)
                )
            """)

            # guild_backups — saved server structures (/backup), their pictures
            # and their restorations. A code reads a backup from any server. See
            # docs/features/SERVER_BACKUPS.md.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS guild_backups (
                    id         UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
                    code       TEXT        NOT NULL UNIQUE,
                    guild_id   BIGINT      NOT NULL,
                    guild_name TEXT        NOT NULL,
                    name       TEXT        NOT NULL,
                    author_id  BIGINT      NOT NULL,
                    kind       TEXT        NOT NULL DEFAULT 'manual',
                    elements   TEXT[]      NOT NULL,
                    version    INTEGER     NOT NULL,
                    snapshot   JSONB       NOT NULL,
                    counts     JSONB       NOT NULL DEFAULT '{}'::jsonb,
                    size_bytes BIGINT      NOT NULL DEFAULT 0,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_guild_backups_guild "
                "ON guild_backups (guild_id, created_at DESC)")
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS guild_backup_assets (
                    backup_id UUID  NOT NULL REFERENCES guild_backups(id) ON DELETE CASCADE,
                    key       TEXT  NOT NULL,
                    data      BYTEA NOT NULL,
                    PRIMARY KEY (backup_id, key)
                )
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS guild_backup_jobs (
                    id          UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
                    guild_id    BIGINT      NOT NULL,
                    actor_id    BIGINT      NOT NULL,
                    source_ref  TEXT        NOT NULL,
                    safety_id   UUID        REFERENCES guild_backups(id) ON DELETE SET NULL,
                    status      TEXT        NOT NULL DEFAULT 'running',
                    step        TEXT        NOT NULL DEFAULT 'safety',
                    done        INTEGER     NOT NULL DEFAULT 0,
                    total       INTEGER     NOT NULL DEFAULT 0,
                    report      JSONB       NOT NULL DEFAULT '{}'::jsonb,
                    locale      TEXT,
                    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                    finished_at TIMESTAMPTZ
                )
            """)
            # One restoration at a time per server.
            await conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_guild_backup_jobs_running "
                "ON guild_backup_jobs (guild_id) WHERE status = 'running'")

            # custom messages, written on the dashboard: what was sent (and can
            # therefore be edited) and the server's templates (written by the
            # backend). docs/features/CUSTOM_MESSAGES.md
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS custom_messages (
                    message_id  BIGINT      PRIMARY KEY,
                    guild_id    BIGINT      NOT NULL,
                    channel_id  BIGINT      NOT NULL,
                    payload     JSONB       NOT NULL,
                    author_id   BIGINT      NOT NULL,
                    source      TEXT        NOT NULL DEFAULT 'command',
                    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_by  BIGINT,
                    updated_at  TIMESTAMPTZ,
                    deleted_at  TIMESTAMPTZ
                )
            """)
            # Set when the message was posted under another name: only that
            # webhook can edit it.
            await conn.execute(
                "ALTER TABLE custom_messages ADD COLUMN IF NOT EXISTS webhook_id BIGINT")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_custom_messages_guild "
                "ON custom_messages (guild_id, created_at DESC)")
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS custom_message_templates (
                    id          UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
                    guild_id    BIGINT      NOT NULL,
                    name        TEXT        NOT NULL,
                    payload     JSONB       NOT NULL,
                    created_by  BIGINT      NOT NULL,
                    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                    UNIQUE (guild_id, name)
                )
            """)

            # channel_locks — one row per channel Moddy has locked (/lock). The
            # snapshot holds what every touched permission overwrite said
            # before, so /unlock restores exactly that; unlock_at schedules the
            # automatic unlock. Nothing is kept in memory: a restart loses
            # nothing. See docs/features/CHANNEL_MODERATION.md.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS channel_locks (
                    channel_id        BIGINT      PRIMARY KEY,
                    guild_id          BIGINT      NOT NULL,
                    locked_by         BIGINT      NOT NULL,
                    reason            TEXT,
                    locked_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
                    unlock_at         TIMESTAMPTZ,
                    snapshot          JSONB       NOT NULL DEFAULT '{}'::jsonb,
                    notice_message_id BIGINT,
                    attempts          INTEGER     NOT NULL DEFAULT 0,
                    retry_after       TIMESTAMPTZ
                )
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_channel_locks_due "
                "ON channel_locks (unlock_at) WHERE unlock_at IS NOT NULL")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_channel_locks_guild "
                "ON channel_locks (guild_id)")

            # channel_slowmode_holds — a slowmode set by hand with /slowmode on a
            # channel the Adaptive Slowmode module watches: the module leaves
            # the channel alone while the row exists. See
            # docs/features/CHANNEL_MODERATION.md.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS channel_slowmode_holds (
                    channel_id BIGINT      PRIMARY KEY,
                    guild_id   BIGINT      NOT NULL,
                    delay      INTEGER     NOT NULL,
                    set_by     BIGINT      NOT NULL,
                    set_at     TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_channel_slowmode_holds_guild "
                "ON channel_slowmode_holds (guild_id)")

            # manage_onboarding_* — what follows a move from Manage: the one arrival
            # message of a server, its recaps and proposals, the founder badge
            # (services/manage_onboarding_service.py).
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS manage_onboarding_arrivals (
                    guild_id    BIGINT      PRIMARY KEY,
                    user_id     BIGINT      NOT NULL,
                    transfer_id TEXT,
                    variant     TEXT        NOT NULL,
                    status      TEXT        NOT NULL DEFAULT 'queued',
                    payload     JSONB       NOT NULL DEFAULT '{}'::jsonb,
                    queued_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
                    sent_at     TIMESTAMPTZ
                )
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS manage_onboarding_servers (
                    guild_id         BIGINT      PRIMARY KEY,
                    transferred_at   TIMESTAMPTZ NOT NULL,
                    moved            INTEGER     NOT NULL DEFAULT 0,
                    premium_eligible BOOLEAN     NOT NULL DEFAULT FALSE,
                    recap_7_at       TIMESTAMPTZ,
                    recap_30_at      TIMESTAMPTZ,
                    last_proposal_at TIMESTAMPTZ,
                    proposed         TEXT[]      NOT NULL DEFAULT '{}',
                    refused          TEXT[]      NOT NULL DEFAULT '{}',
                    refusals         INTEGER     NOT NULL DEFAULT 0,
                    silenced_until   TIMESTAMPTZ
                )
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS manage_onboarding_founders (
                    user_id    BIGINT      PRIMARY KEY,
                    guild_id   BIGINT      NOT NULL,
                    granted_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)

            # log_forum_posts — the forum post each log category writes in, when
            # its destination is a forum channel. See docs/features/LOGS.md.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS log_forum_posts (
                    forum_id   BIGINT      NOT NULL,
                    category   TEXT        NOT NULL,
                    guild_id   BIGINT      NOT NULL,
                    thread_id  BIGINT      NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (forum_id, category)
                )
            """)

            # surveillances — members under watch (docs/features/SURVEILLANCE.md).
            # 'draft' rows are setup cards; ended rows are purged, with their
            # forum post, once purge_after passes.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS surveillances (
                    id            BIGSERIAL   PRIMARY KEY,
                    guild_id      BIGINT      NOT NULL,
                    target_id     BIGINT      NOT NULL,
                    opened_by     BIGINT      NOT NULL,
                    reason        TEXT        NOT NULL,
                    duration_days INTEGER     NOT NULL,
                    status        TEXT        NOT NULL DEFAULT 'draft',
                    mode          TEXT        NOT NULL DEFAULT 'forum',
                    ping          BOOLEAN     NOT NULL DEFAULT false,
                    actions       TEXT[]      NOT NULL DEFAULT '{}',
                    forum_id      BIGINT,
                    thread_id     BIGINT,
                    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
                    started_at    TIMESTAMPTZ,
                    ends_at       TIMESTAMPTZ,
                    ended_at      TIMESTAMPTZ,
                    ended_by      BIGINT,
                    purge_after   TIMESTAMPTZ
                )
            """)
            await conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_surveillances_running "
                "ON surveillances (guild_id, target_id) "
                "WHERE status IN ('active', 'paused')")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_surveillances_guild "
                "ON surveillances (guild_id, status)")

            # mass_actions — the mass action running on a server (roles, unban,
            # ban, kick): exact targets, progress, and the lease that lets a
            # restart continue it. Deleted when it ends. See
            # docs/features/MASS_ACTIONS.md.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS mass_actions (
                    id             BIGSERIAL   PRIMARY KEY,
                    guild_id       BIGINT      NOT NULL UNIQUE,
                    kind           TEXT        NOT NULL,
                    role_id        BIGINT,
                    actor_id       BIGINT      NOT NULL,
                    target         TEXT,
                    filter_role_id BIGINT,
                    reason         TEXT,
                    channel_id     BIGINT,
                    message_id     BIGINT,
                    status         TEXT        NOT NULL DEFAULT 'starting',
                    targets        BIGINT[]    NOT NULL,
                    total          INTEGER     NOT NULL,
                    position       INTEGER     NOT NULL DEFAULT 0,
                    done           INTEGER     NOT NULL DEFAULT 0,
                    skipped        INTEGER     NOT NULL DEFAULT 0,
                    failed         INTEGER     NOT NULL DEFAULT 0,
                    failed_ids     BIGINT[]    NOT NULL DEFAULT '{}',
                    cancelled_by   BIGINT,
                    runner         TEXT        NOT NULL,
                    heartbeat_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
                    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)

            # manage_migrations — a server moved from Manage to Moddy: status per
            # Manage module, what moved and what did not, the configs as they
            # were before (to cancel) and what Manage still has to be told.
            # One running transfer per server. See docs/features/MANAGE_MIGRATION.md.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS manage_migrations (
                    id            UUID        PRIMARY KEY,
                    guild_id      BIGINT      NOT NULL,
                    state         TEXT        NOT NULL DEFAULT 'pending',
                    step          TEXT,
                    origin        TEXT        NOT NULL,
                    actor_id      BIGINT,
                    modules       JSONB       NOT NULL DEFAULT '{}',
                    report        JSONB       NOT NULL DEFAULT '{}',
                    previous      JSONB       NOT NULL DEFAULT '{}',
                    choices       JSONB       NOT NULL DEFAULT '{}',
                    export_origin TEXT,
                    error         TEXT,
                    attempts      INTEGER     NOT NULL DEFAULT 0,
                    runner        TEXT,
                    heartbeat_at  TIMESTAMPTZ,
                    push_stamp    BIGINT      NOT NULL DEFAULT 0,
                    synced        BOOLEAN     NOT NULL DEFAULT TRUE,
                    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
                    finished_at   TIMESTAMPTZ
                )
            """)
            await conn.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS idx_manage_migrations_running
                ON manage_migrations(guild_id)
                WHERE state IN ('pending', 'exporting', 'importing')
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_manage_migrations_guild
                ON manage_migrations(guild_id, created_at DESC)
            """)

            # bump_prospects — one row per server that ever looked like a
            # prospect (a bump directory, no reminder at all), never more: the
            # primary key is what guarantees the team gets one card per server
            # however many scans see it. See docs/features/BUMP_PROSPECTS.md.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS bump_prospects (
                    guild_id    BIGINT PRIMARY KEY,
                    guild_name  TEXT,
                    directories TEXT[] NOT NULL DEFAULT '{}',
                    status      TEXT NOT NULL DEFAULT 'open'
                        CHECK (status IN ('open','claimed','closed','converted','left')),
                    claimed_by  BIGINT,
                    claimed_at  TIMESTAMPTZ,
                    closed_by   BIGINT,
                    closed_at   TIMESTAMPTZ,
                    channel_id  BIGINT,
                    message_id  BIGINT,
                    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_bump_prospects_active "
                "ON bump_prospects (status) WHERE status IN ('open','claimed')")

            # welcome_images — the background picture of one welcome_channel
            # message, already normalised by core/tools/welcome_image.py (cover
            # crop, small JPEG, no metadata). Stored here, not as a Discord
            # URL, because those expire. The guild config only keeps the
            # sha256. See docs/features/WELCOME_MESSAGES.md.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS welcome_images (
                    guild_id   BIGINT      NOT NULL,
                    entry_id   TEXT        NOT NULL,
                    sha256     TEXT        NOT NULL,
                    mime       TEXT        NOT NULL DEFAULT 'image/jpeg',
                    width      INTEGER     NOT NULL,
                    height     INTEGER     NOT NULL,
                    size_bytes INTEGER     NOT NULL,
                    data       BYTEA       NOT NULL,
                    created_by BIGINT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (guild_id, entry_id)
                )
            """)

            # staff_profiles — a staff member's page on moddy.app/team, written
            # with /team page and read by the backend. `slug` is NULL when the
            # page keeps the Discord username as its address.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS staff_profiles (
                    user_id       BIGINT      PRIMARY KEY,
                    slug          TEXT        UNIQUE,
                    display_name  TEXT,
                    bio           TEXT,
                    links         JSONB       NOT NULL DEFAULT '[]'::jsonb,
                    updated_by    BIGINT,
                    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)

            # member_applications — one row per Discord join request Moddy put
            # in front of a server's staff ("Apply to Join"). Discord keeps the
            # application; this row keeps the review card (where it was posted)
            # and how it ended. `request` is the join request as Discord sent
            # it: bots cannot fetch a single request by id, so every re-render
            # of the card reads it from here. Purged after 180 days, Discord's
            # own retention. See docs/features/MEMBER_APPLICATIONS.md.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS member_applications (
                    request_id       BIGINT      PRIMARY KEY,
                    guild_id         BIGINT      NOT NULL,
                    user_id          BIGINT      NOT NULL,
                    status           TEXT        NOT NULL DEFAULT 'SUBMITTED'
                        CHECK (status IN ('SUBMITTED','APPROVED','REJECTED','WITHDRAWN')),
                    request          JSONB       NOT NULL DEFAULT '{}'::jsonb,
                    channel_id       BIGINT,
                    message_id       BIGINT,
                    reviewed_by      BIGINT,
                    reviewed_at      TIMESTAMPTZ,
                    rejection_reason TEXT,
                    decided_in       TEXT,
                    submitted_at     TIMESTAMPTZ,
                    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_member_applications_pending "
                "ON member_applications (guild_id) WHERE status = 'SUBMITTED'")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_member_applications_user "
                "ON member_applications (guild_id, user_id)")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_member_applications_created "
                "ON member_applications (created_at)")

            # announcement_translations — one row per announcement posted in a
            # support-server announcement channel, holding the message already
            # translated into every language the bot speaks. Written once at
            # post time (one DeepL call per language), read on every button
            # click. The translation buttons carry the message id, so this row
            # is the only thing they need to survive a restart.
            # See docs/features/ANNOUNCEMENT_TRANSLATION.md.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS announcement_translations (
                    message_id   BIGINT      PRIMARY KEY,
                    guild_id     BIGINT      NOT NULL,
                    channel_id   BIGINT      NOT NULL,
                    source_lang  TEXT,
                    translations JSONB       NOT NULL DEFAULT '{}'::jsonb,
                    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)

            # announcement_verifications — the support-server announcements a
            # Manager or Developer authenticated; announcement_crossposts — every
            # copy Discord relayed into a following server, so a copy that
            # arrived before the authentication is answered once it happens,
            # and none is answered twice.
            # See docs/features/ANNOUNCEMENT_VERIFICATION.md.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS announcement_verifications (
                    message_id   BIGINT      PRIMARY KEY,
                    guild_id     BIGINT      NOT NULL,
                    channel_id   BIGINT      NOT NULL,
                    content_hash TEXT        NOT NULL,
                    verified_by  BIGINT      NOT NULL,
                    verified_at  TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS announcement_crossposts (
                    message_id        BIGINT      PRIMARY KEY,
                    source_message_id BIGINT      NOT NULL,
                    guild_id          BIGINT      NOT NULL,
                    channel_id        BIGINT      NOT NULL,
                    answered_at       TIMESTAMPTZ,
                    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_announcement_crossposts_pending
                ON announcement_crossposts (source_message_id)
                WHERE answered_at IS NULL
            """)

            # automod_eval_candidates — the annotation corpus that feeds the
            # offline golden set (core/automod/eval). A row is created for every
            # shadow-mode (dry_run) card and every human correction (accepted
            # appeal, "false positive" button). `verdict_humain` is filled when a
            # moderator annotates the card; `imported` flips once the candidate
            # has been folded into golden.jsonl (`make eval-import`). See
            # docs/features/AUTOMOD.md (Évaluation) and docs/archive/AUTOMOD_V2_PLAN.md (Session 3).
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS automod_eval_candidates (
                    id             UUID PRIMARY KEY,
                    guild_id       BIGINT NOT NULL,
                    channel_id     BIGINT,
                    message_id     BIGINT,
                    author_id      BIGINT,
                    contenu        TEXT,
                    contexte       JSONB,
                    verdict        JSONB,
                    cran           INTEGER,
                    bareme         JSONB,
                    source         TEXT NOT NULL,
                    verdict_humain TEXT
                        CHECK (verdict_humain IN ('correct','faux_positif','disproportionne')),
                    annotated_by   BIGINT,
                    imported       BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
                    annotated_at   TIMESTAMPTZ
                )
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_eval_candidates_guild "
                "ON automod_eval_candidates (guild_id, created_at)")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_eval_candidates_pending "
                "ON automod_eval_candidates (imported) WHERE imported = FALSE")

            # automod_precedents — per-server jurisprudence (session 7). Every
            # human ruling (accepted/refused appeal, shadow "faux positif" /
            # "correct" click) is stored here with the message embedding ALREADY
            # computed by the funnel, so the automod learns the server's local
            # culture with no fine-tuning. Matched (cosine) against a new message
            # before the decision call. `embedding` is a float32-packed BYTEA of
            # the normalised vector (pgvector-free; cosine is a dot product in
            # Python). Capped at PRECEDENT_MAX_PER_GUILD, oldest evicted. See
            # docs/features/AUTOMOD.md §2quinquies and docs/archive/AUTOMOD_V2_PLAN.md (Session 7).
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS automod_precedents (
                    id             BIGSERIAL PRIMARY KEY,
                    guild_id       BIGINT NOT NULL,
                    contenu_norm   TEXT NOT NULL,
                    embedding      BYTEA NOT NULL,
                    verdict_humain TEXT NOT NULL
                        CHECK (verdict_humain IN ('non_sanctionnable','sanctionnable')),
                    categorie      TEXT,
                    gravite        TEXT,
                    source         TEXT NOT NULL,
                    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_automod_precedents_guild "
                "ON automod_precedents (guild_id, created_at)")

            # Automod images + the Moddy team labeling queue (docs/features/AUTOMOD.md
            # §4.2/§4.3/§9). Global tables — scam images and scam wording are
            # the same on every server, so what the team teaches the bot on one
            # server protects all of them.
            #
            # automod_label_items — one row per decision copied to the team
            # (every sanction + every doubt). The team's label never applies a
            # sanction; "non_sanctionnable" on a bot sanction revokes it.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS automod_label_items (
                    id              UUID PRIMARY KEY,
                    kind            TEXT NOT NULL
                        CHECK (kind IN ('texte','image_scam','image_nsfw','image_gore',
                                        'profil_avatar_nsfw','profil_avatar_choquant',
                                        'profil_pseudo')),
                    motif           TEXT NOT NULL
                        CHECK (motif IN ('sanction','doute','simulation')),
                    guild_id        BIGINT NOT NULL,
                    channel_id      BIGINT,
                    message_id      BIGINT,
                    author_id       BIGINT,
                    contenu         TEXT,
                    phash           BIGINT,
                    dhash           BIGINT,
                    dedup_key       TEXT,
                    details         JSONB,
                    case_id         UUID,
                    occurrences     INTEGER NOT NULL DEFAULT 1,
                    card_channel_id BIGINT,
                    card_message_id BIGINT,
                    verdict         TEXT
                        CHECK (verdict IN ('sanctionnable','non_sanctionnable','ignore')),
                    categorie_humaine TEXT,
                    labeled_by      BIGINT,
                    labeled_at      TIMESTAMPTZ,
                    revoked         BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_label_items_pending "
                "ON automod_label_items (created_at) WHERE verdict IS NULL")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_label_items_dedup "
                "ON automod_label_items (dedup_key, created_at)")

            # automod_image_hashes — team-validated perceptual hashes. `block`
            # = sanction on sight (no OCR, no SafeSearch); `allow` = never flag
            # this image again. Hashes are 64-bit, stored signed in BIGINT.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS automod_image_hashes (
                    id            BIGSERIAL PRIMARY KEY,
                    phash         BIGINT NOT NULL,
                    dhash         BIGINT NOT NULL,
                    kind          TEXT NOT NULL CHECK (kind IN ('scam','nsfw','gore')),
                    verdict       TEXT NOT NULL CHECK (verdict IN ('block','allow')),
                    label_item_id UUID,
                    added_by      BIGINT,
                    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)

            # 2026-09-27: the `image_gore` labeling lane. Same one-off widening.
            await conn.execute("""
                DO $$
                BEGIN
                    IF EXISTS (
                        SELECT 1 FROM pg_constraint
                        WHERE conname = 'automod_label_items_kind_check'
                          AND pg_get_constraintdef(oid) NOT LIKE '%image_gore%'
                    ) THEN
                        ALTER TABLE automod_label_items
                            DROP CONSTRAINT automod_label_items_kind_check;
                        ALTER TABLE automod_label_items
                            ADD CONSTRAINT automod_label_items_kind_check
                            CHECK (kind IN ('texte','image_scam','image_nsfw','image_gore'));
                    END IF;
                END $$;
            """)

            # 2026-10-10: the member-profile labeling lanes (avatar / banner
            # SafeSearch verdicts and display-name verdicts). Widen once.
            await conn.execute("""
                DO $$
                BEGIN
                    IF EXISTS (
                        SELECT 1 FROM pg_constraint
                        WHERE conname = 'automod_label_items_kind_check'
                          AND pg_get_constraintdef(oid) NOT LIKE '%profil_pseudo%'
                    ) THEN
                        ALTER TABLE automod_label_items
                            DROP CONSTRAINT automod_label_items_kind_check;
                        ALTER TABLE automod_label_items
                            ADD CONSTRAINT automod_label_items_kind_check
                            CHECK (kind IN ('texte','image_scam','image_nsfw','image_gore',
                                            'profil_avatar_nsfw','profil_avatar_choquant',
                                            'profil_pseudo'));
                    END IF;
                END $$;
            """)

            # automod_pending_approvals — sanctions waiting for a moderator's
            # "go" (infraction option `require_approval`). One row per card
            # posted in the alert channel; `payload` holds the decision snapshot
            # needed to apply it later (the offending message is already gone).
            # Resolved by a guarded UPDATE so two clicks cannot both win.
            # See docs/features/AUTOMOD.md ("Moderator approval").
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS automod_pending_approvals (
                    id              BIGSERIAL   PRIMARY KEY,
                    guild_id        BIGINT      NOT NULL,
                    user_id         BIGINT      NOT NULL,
                    channel_id      BIGINT,
                    card_message_id BIGINT,
                    status          TEXT        NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending','approved','rejected','expired')),
                    payload         JSONB       NOT NULL,
                    result          JSONB,
                    resolved_by     BIGINT,
                    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
                    expires_at      TIMESTAMPTZ NOT NULL,
                    resolved_at     TIMESTAMPTZ
                )
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_automod_approvals_pending "
                "ON automod_pending_approvals (expires_at) WHERE status = 'pending'")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_automod_approvals_guild "
                "ON automod_pending_approvals (guild_id, created_at)")

            # automod_profile_holds — a member timed out until they fix their
            # avatar / banner (Automod AI, profile feature, action "hold").
            # One row per (guild, member, kind). `timeout_until` is when the
            # Discord timeout currently in force ends; the profile sweep renews
            # it while the profile is still flagged. `sanction_id` / `case_id`
            # point at the MUTE sanction the hold opened (revoked when fixed).
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS automod_profile_holds (
                    guild_id      BIGINT NOT NULL,
                    user_id       BIGINT NOT NULL,
                    kind          TEXT NOT NULL CHECK (kind IN ('avatar','banner')),
                    categorie     TEXT,
                    asset_key     TEXT,
                    case_id       UUID,
                    sanction_id   UUID,
                    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
                    timeout_until TIMESTAMPTZ,
                    PRIMARY KEY (guild_id, user_id, kind)
                )
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_profile_holds_timeout "
                "ON automod_profile_holds (timeout_until)")
            # 2026-10-10: when the sweep last re-screened the hold (banner removals
            # raise no gateway event, so every hold is re-checked on a cadence).
            await conn.execute(
                "ALTER TABLE automod_profile_holds "
                "ADD COLUMN IF NOT EXISTS last_checked TIMESTAMPTZ")

            # 2026-09-27: `gore` hashes (graphic-violence images). Tables created
            # before that carry the two-value CHECK: widen it once, idempotently.
            await conn.execute("""
                DO $$
                BEGIN
                    IF EXISTS (
                        SELECT 1 FROM pg_constraint
                        WHERE conname = 'automod_image_hashes_kind_check'
                          AND pg_get_constraintdef(oid) NOT LIKE '%gore%'
                    ) THEN
                        ALTER TABLE automod_image_hashes
                            DROP CONSTRAINT automod_image_hashes_kind_check;
                        ALTER TABLE automod_image_hashes
                            ADD CONSTRAINT automod_image_hashes_kind_check
                            CHECK (kind IN ('scam','nsfw','gore'));
                    END IF;
                END $$;
            """)

            # automod_learned_references — embedding references taught by the
            # team (a sanctionable text / OCR text), scored like the static
            # ones in core/automod/data/references.json. float32-packed BYTEA.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS automod_learned_references (
                    id            BIGSERIAL PRIMARY KEY,
                    categorie     TEXT NOT NULL,
                    texte         TEXT NOT NULL,
                    embedding     BYTEA NOT NULL,
                    label_item_id UUID,
                    added_by      BIGINT,
                    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)

            # automod_learned_terms — blocklist terms typed by the team from a
            # label card ("words" = word-boundary match, "compact" = substring
            # of the separator-free form).
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS automod_learned_terms (
                    id            BIGSERIAL PRIMARY KEY,
                    terme         TEXT NOT NULL,
                    categorie     TEXT NOT NULL,
                    mode          TEXT NOT NULL CHECK (mode IN ('words','compact')),
                    label_item_id UUID,
                    added_by      BIGINT,
                    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
                    UNIQUE (terme, mode)
                )
            """)

            # altguard_verifications — one row per verdict published by the
            # AltGuard service on ``altguard:verdict`` (docs/features/ALTGUARD.md).
            # `id` is the service's ``verification_id``: it doubles as the
            # idempotency key (a replayed Pub/Sub message must not re-apply an
            # action) and as the public "refusal id" a Moddy staffer looks up
            # with ``mod.altguard.refusal``. `score` and `reasons` are audit
            # data — they are NEVER shown to the verified user, so the service
            # keeps no bypass oracle. No personal data beyond the Discord ids,
            # which are already public on the server.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS altguard_verifications (
                    id          TEXT PRIMARY KEY,
                    guild_id    BIGINT NOT NULL,
                    user_id     BIGINT NOT NULL,
                    verdict     TEXT NOT NULL
                        CHECK (verdict IN ('passed','flagged','blocked')),
                    score       INTEGER,
                    reasons     JSONB NOT NULL DEFAULT '[]'::jsonb,
                    enforced    BOOLEAN NOT NULL DEFAULT TRUE,
                    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_altguard_verifications_member "
                "ON altguard_verifications (guild_id, user_id, created_at DESC)")

            # altguard_members — the per-guild verification state the bot acts
            # on: who may keep the verified role, who is still gated. Manual
            # staff decisions (server mods or the Moddy team) live here too,
            # with `source` recording who decided.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS altguard_members (
                    guild_id        BIGINT NOT NULL,
                    user_id         BIGINT NOT NULL,
                    status          TEXT NOT NULL
                        CHECK (status IN ('pending','verified','flagged','blocked')),
                    source          TEXT NOT NULL DEFAULT 'service'
                        CHECK (source IN ('service','server_staff','moddy_staff')),
                    verification_id TEXT,
                    decided_by      BIGINT,
                    inviter_id      BIGINT,
                    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (guild_id, user_id)
                )
            """)
            # Who created the invite used by the CURRENT join (public Discord
            # id), kept until the consent step sends it with the token call.
            await conn.execute(
                "ALTER TABLE altguard_members ADD COLUMN IF NOT EXISTS inviter_id BIGINT")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_altguard_members_status "
                "ON altguard_members (guild_id, status)")

            # Temporary voice channels (docs/features/TEMP_VOICE.md) — one row per
            # channel that exists in Discord right now. The module's
            # configuration lives in guilds.data.modules.temp_voice; this is the
            # runtime half. channel_id is the key every panel click resolves
            # from (the click happens inside the channel's own chat). A
            # deleted channel is a deleted row, so the table never holds
            # history; empty_since is the whole cleanup mechanism, read by a
            # sweeper, which is why a restart loses no deletion.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS temp_voice_channels (
                    channel_id         BIGINT PRIMARY KEY,
                    guild_id           BIGINT NOT NULL,
                    owner_id           BIGINT NOT NULL,
                    creator_channel_id BIGINT,
                    name               TEXT NOT NULL,
                    user_limit         INTEGER NOT NULL DEFAULT 0,
                    locked             BOOLEAN NOT NULL DEFAULT FALSE,
                    hidden             BOOLEAN NOT NULL DEFAULT FALSE,
                    waiting_channel_id BIGINT,
                    panel_message_id   BIGINT,
                    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
                    empty_since        TIMESTAMPTZ
                )
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_temp_voice_channels_guild "
                "ON temp_voice_channels (guild_id)")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_temp_voice_channels_owner "
                "ON temp_voice_channels (guild_id, owner_id)")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_temp_voice_channels_waiting "
                "ON temp_voice_channels (waiting_channel_id) "
                "WHERE waiting_channel_id IS NOT NULL")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_temp_voice_channels_empty "
                "ON temp_voice_channels (empty_since) WHERE empty_since IS NOT NULL")
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS temp_voice_access (
                    channel_id BIGINT NOT NULL
                        REFERENCES temp_voice_channels(channel_id) ON DELETE CASCADE,
                    user_id    BIGINT NOT NULL,
                    kind       TEXT NOT NULL CHECK (kind IN ('allow','deny','temp')),
                    added_by   BIGINT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (channel_id, user_id, kind)
                )
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS temp_voice_logs (
                    id         BIGSERIAL PRIMARY KEY,
                    guild_id   BIGINT NOT NULL,
                    channel_id BIGINT,
                    actor_id   BIGINT,
                    target_id  BIGINT,
                    action     TEXT NOT NULL,
                    details    JSONB NOT NULL DEFAULT '{}'::jsonb,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_temp_voice_logs_guild "
                "ON temp_voice_logs (guild_id, created_at DESC)")

            # tickets — one row per ticket channel that exists in Discord.
            # The module's *configuration* (panels, categories, permissions)
            # lives in guilds.data.modules.tickets like every other module;
            # this table is the runtime state every ticket action resolves
            # from. channel_id is UNIQUE because a ticket action always
            # happens inside its own channel. `number` is a per-guild counter
            # used in channel names and references ("ticket 42").
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS tickets (
                    id                   BIGSERIAL PRIMARY KEY,
                    guild_id             BIGINT NOT NULL,
                    channel_id           BIGINT NOT NULL UNIQUE,
                    panel_id             TEXT NOT NULL,
                    category_id          TEXT NOT NULL,
                    number               INTEGER NOT NULL,
                    owner_id             BIGINT NOT NULL,
                    status               TEXT NOT NULL DEFAULT 'open'
                        CHECK (status IN ('open','closed')),
                    escalated            BOOLEAN NOT NULL DEFAULT FALSE,
                    staff_thread_id      BIGINT,
                    participants         BIGINT[] NOT NULL DEFAULT '{}',
                    participant_roles    BIGINT[] NOT NULL DEFAULT '{}',
                    close_requested_by   BIGINT,
                    close_request_reason TEXT,
                    close_request_to_staff BOOLEAN,
                    claimed_by           BIGINT,
                    claimed_at           TIMESTAMPTZ,
                    pre_escalation_claim BIGINT,
                    escalation_mute      BOOLEAN NOT NULL DEFAULT FALSE,
                    opened_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
                    closed_at            TIMESTAMPTZ,
                    closed_by            BIGINT,
                    close_reason         TEXT,
                    source               TEXT NOT NULL DEFAULT 'panel',
                    channel_guild_id     BIGINT,
                    CONSTRAINT tickets_guild_number UNIQUE (guild_id, number)
                )
            """)
            # Idempotent migration: tables created before the claim system —
            # or before close requests learned which way they point — gain the
            # columns here rather than needing a manual deploy step.
            await conn.execute("""
                ALTER TABLE tickets
                    ADD COLUMN IF NOT EXISTS claimed_by BIGINT,
                    ADD COLUMN IF NOT EXISTS claimed_at TIMESTAMPTZ,
                    ADD COLUMN IF NOT EXISTS pre_escalation_claim BIGINT,
                    ADD COLUMN IF NOT EXISTS escalation_mute BOOLEAN NOT NULL
                        DEFAULT FALSE,
                    ADD COLUMN IF NOT EXISTS close_request_to_staff BOOLEAN,
                    ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'panel',
                    -- modmail: people who follow the conversation from their DMs
                    ADD COLUMN IF NOT EXISTS dm_participants BIGINT[] NOT NULL
                        DEFAULT '{}',
                    -- {"<id>": {"by": <id>, "at": <unix>}} for everyone added by hand
                    ADD COLUMN IF NOT EXISTS participant_info JSONB NOT NULL
                        DEFAULT '{}'::jsonb,
                    -- modmail answered from another server: where its channel is.
                    -- NULL = in guild_id, like every other ticket
                    ADD COLUMN IF NOT EXISTS channel_guild_id BIGINT,
                    -- automatic follow-up: when the current wait for the member
                    -- began (NULL = none) and how many ended without an answer
                    ADD COLUMN IF NOT EXISTS follow_up_since TIMESTAMPTZ,
                    ADD COLUMN IF NOT EXISTS follow_up_count INTEGER NOT NULL DEFAULT 0,
                    -- the opener left the server: start of the countdown that
                    -- closes the ticket (NULL = none)
                    ADD COLUMN IF NOT EXISTS owner_left_at TIMESTAMPTZ
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_tickets_follow_up "
                "ON tickets (follow_up_since) WHERE follow_up_since IS NOT NULL")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_tickets_owner_left "
                "ON tickets (owner_left_at) WHERE owner_left_at IS NOT NULL")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_tickets_guild_status "
                "ON tickets (guild_id, status, number DESC)")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_tickets_owner "
                "ON tickets (guild_id, owner_id, status)")
            # The open modmails of whoever just sent Moddy a DM. Not UNIQUE on
            # purpose: an import may bring several for one member.
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_tickets_modmail_owner "
                "ON tickets (owner_id) WHERE source = 'modmail' AND status = 'open'")

            # modmail_messages — which DM message is the copy of which channel
            # message, so that an edit, a deletion or a reply on one side
            # reaches the other (docs/features/TICKETS.md, Modmail). Ids only,
            # never a word of content; the rows go with the ticket. Several
            # rows may share an id: a long message is relayed in parts.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS modmail_messages (
                    channel_id         BIGINT NOT NULL
                        REFERENCES tickets (channel_id) ON DELETE CASCADE,
                    channel_message_id BIGINT NOT NULL,
                    dm_message_id      BIGINT NOT NULL,
                    from_member        BOOLEAN NOT NULL,
                    PRIMARY KEY (channel_message_id, dm_message_id)
                )
            """)
            # brocoli_threads — the team's thread of a conversation with Brocoli in
            # DMs (docs/features/BROCOLI_CHANNEL.md §11), relayed like a modmail:
            # a link belongs to a ticket or to a thread.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS brocoli_threads (
                    thread_id  BIGINT PRIMARY KEY,
                    user_id    BIGINT NOT NULL,
                    guild_id   BIGINT NOT NULL,
                    own        BOOLEAN NOT NULL,
                    team       BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    UNIQUE (user_id, guild_id)
                )
            """)
            await conn.execute("ALTER TABLE modmail_messages ALTER COLUMN channel_id DROP NOT NULL")
            await conn.execute(
                "ALTER TABLE modmail_messages ADD COLUMN IF NOT EXISTS thread_id BIGINT "
                "REFERENCES brocoli_threads (thread_id) ON DELETE CASCADE")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_modmail_messages_thread "
                "ON modmail_messages (thread_id) WHERE thread_id IS NOT NULL")
            # Whose DM holds `dm_message_id`; NULL on old rows: the ticket's opener.
            await conn.execute(
                "ALTER TABLE modmail_messages ADD COLUMN IF NOT EXISTS user_id BIGINT")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_modmail_messages_channel "
                "ON modmail_messages (channel_id)")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_modmail_messages_dm "
                "ON modmail_messages (dm_message_id)")

            # ---------------------------------------------------------------
            # Ticket transcripts (docs/features/TICKETS.md, docs/integration/TICKETS_INTEGRATION.md)
            # One row per *closure*: the archived conversation of a ticket.
            #
            # Deliberately NOT a foreign key on `tickets`: that row is DELETEd
            # the moment the Discord channel disappears (cogs/tickets.py
            # on_guild_channel_delete -> forget_channel), and a transcript has
            # to outlive it. Everything the dashboard needs to render the
            # archive without `tickets` is therefore snapshotted here on
            # purpose — do not "factor this out" later.
            #
            # `key` is the public handle used in the dashboard URL: a UUID so
            # the id space cannot be walked. `payload` is the compressed JSON
            # body (see docs/integration/TICKETS_INTEGRATION.md for its schema and for the
            # decompression algorithm implied by `codec`).
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS ticket_transcripts (
                    id             BIGSERIAL PRIMARY KEY,
                    key            UUID NOT NULL UNIQUE,
                    guild_id       BIGINT NOT NULL,
                    channel_id     BIGINT NOT NULL,
                    ticket_number  INTEGER NOT NULL,
                    panel_id       TEXT NOT NULL,
                    category_id    TEXT NOT NULL,
                    category_name  TEXT NOT NULL,
                    owner_id       BIGINT NOT NULL,
                    participants   BIGINT[] NOT NULL DEFAULT '{}',
                    claimed_by     BIGINT,
                    closed_by      BIGINT NOT NULL,
                    close_reason   TEXT,
                    opened_at      TIMESTAMPTZ NOT NULL,
                    closed_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
                    message_count  INTEGER NOT NULL DEFAULT 0,
                    truncated      BOOLEAN NOT NULL DEFAULT FALSE,
                    codec          TEXT NOT NULL
                        CHECK (codec IN ('zstd','zlib')),
                    payload        BYTEA NOT NULL,
                    payload_size   INTEGER NOT NULL,
                    log_channel_id BIGINT,
                    log_message_id BIGINT
                )
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ticket_transcripts_guild "
                "ON ticket_transcripts (guild_id, closed_at DESC)")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ticket_transcripts_channel "
                "ON ticket_transcripts (channel_id, closed_at DESC)")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ticket_transcripts_owner "
                "ON ticket_transcripts (guild_id, owner_id)")

            # Authors are lifted out of the compressed payload so the dashboard
            # can answer "who spoke in this ticket" over a list of transcripts
            # without decompressing a single byte.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS ticket_transcript_authors (
                    transcript_id BIGINT NOT NULL
                        REFERENCES ticket_transcripts(id) ON DELETE CASCADE,
                    author_id     BIGINT NOT NULL,
                    username      TEXT NOT NULL,
                    display_name  TEXT NOT NULL,
                    avatar_url    TEXT,
                    is_bot        BOOLEAN NOT NULL DEFAULT FALSE,
                    PRIMARY KEY (transcript_id, author_id)
                )
            """)

            # Transcripts of the tickets closed on Manage, taken over by the
            # migration: compressed HTML (utils/compression.py).
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS legacy_transcripts (
                    id             BIGSERIAL PRIMARY KEY,
                    guild_id       BIGINT NOT NULL,
                    kind           TEXT NOT NULL CHECK (kind IN ('ticket','modmail')),
                    manage_id      BIGINT NOT NULL,
                    number         INTEGER,
                    channel_id     BIGINT,
                    channel_name   TEXT,
                    user_id        BIGINT,
                    category_label TEXT,
                    claimed_by     BIGINT,
                    closed_by      BIGINT,
                    opened_at      TIMESTAMPTZ,
                    closed_at      TIMESTAMPTZ,
                    codec          TEXT NOT NULL CHECK (codec IN ('zstd','zlib')),
                    payload        BYTEA NOT NULL,
                    payload_size   INTEGER NOT NULL,
                    imported_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
                    CONSTRAINT legacy_transcripts_once UNIQUE (guild_id, kind, manage_id)
                )
            """)

            # Ticket ratings — how the opener rated the way they were handled.
            # One rating per *closure* (UNIQUE on transcript_id), so a ticket
            # reopened and closed again can legitimately be rated again.
            # rated_staff_id is NULL when the member picked "nobody in
            # particular"; it defaults to claimed_by, else closed_by.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS ticket_ratings (
                    id             BIGSERIAL PRIMARY KEY,
                    guild_id       BIGINT NOT NULL,
                    channel_id     BIGINT NOT NULL,
                    transcript_id  BIGINT
                        REFERENCES ticket_transcripts(id) ON DELETE SET NULL,
                    ticket_number  INTEGER NOT NULL,
                    category_id    TEXT NOT NULL,
                    rated_staff_id BIGINT,
                    rated_by       BIGINT NOT NULL,
                    score          SMALLINT NOT NULL
                        CHECK (score BETWEEN 1 AND 5),
                    comment        TEXT,
                    trigger        TEXT NOT NULL
                        CHECK (trigger IN ('close_request','self_close','dm_button')),
                    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
                    CONSTRAINT ticket_ratings_once UNIQUE (transcript_id)
                )
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ticket_ratings_staff "
                "ON ticket_ratings (guild_id, rated_staff_id, created_at DESC)")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ticket_ratings_channel "
                "ON ticket_ratings (guild_id, channel_id)")

            # ---------------------------------------------------------------
            # Centralized notifications (docs/guides/NOTIFICATIONS.md)
            # Every message Moddy sends to a human is one row in
            # `notifications`. The wording itself lives once in
            # `notification_contents`, keyed by the hash of its TEMPLATE
            # (placeholders unresolved), so ten thousand identical welcome DMs
            # store one body and ten thousand small rows pointing at it; the
            # `variables` column carries what each one substituted, which is
            # what makes an exact preview reproducible months later.
            # ---------------------------------------------------------------
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS notification_contents (
                    hash          TEXT PRIMARY KEY,
                    payload       JSONB NOT NULL,
                    uses          BIGINT NOT NULL DEFAULT 0,
                    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    last_seen_at  TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS notifications (
                    id              UUID PRIMARY KEY,
                    batch_id        UUID,
                    kind            TEXT NOT NULL
                        CHECK (kind IN ('official','service','guild','service_guild')),
                    author          TEXT NOT NULL DEFAULT 'moddy'
                        CHECK (author IN ('moddy','guild','staff')),
                    source_service  TEXT,
                    source_guild_id BIGINT,
                    actor_id        BIGINT,
                    recipient_type  TEXT NOT NULL,
                    recipient_id    BIGINT,
                    recipient_ref   TEXT,
                    content_hash    TEXT NOT NULL REFERENCES notification_contents(hash),
                    variables       JSONB NOT NULL DEFAULT '{}'::jsonb,
                    platforms       TEXT[] NOT NULL DEFAULT ARRAY['discord'],
                    reportable      BOOLEAN NOT NULL DEFAULT FALSE,
                    locale          TEXT,
                    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_notifications_recipient "
                "ON notifications (recipient_id, created_at DESC)")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_notifications_guild "
                "ON notifications (source_guild_id, created_at DESC)")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_notifications_batch "
                "ON notifications (batch_id)")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_notifications_content "
                "ON notifications (content_hash)")

            # One row per (notification, platform): Discord may be sent while
            # the mail failed. Primary-keyed on the pair so a retry updates.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS notification_deliveries (
                    notification_id UUID NOT NULL
                        REFERENCES notifications(id) ON DELETE CASCADE,
                    platform        TEXT NOT NULL
                        CHECK (platform IN ('discord','email','dashboard')),
                    status          TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending','sent','failed','skipped')),
                    channel_id      BIGINT,
                    message_id      BIGINT,
                    error           TEXT,
                    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (notification_id, platform)
                )
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_notification_deliveries_status "
                "ON notification_deliveries (platform, status)")

            # Abuse reports filed by a recipient. UNIQUE(notification, reporter)
            # because a recipient reports a given DM once — a second click must
            # show them the status of their report, not open a new one.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS notification_reports (
                    id                UUID PRIMARY KEY,
                    notification_id   UUID NOT NULL
                        REFERENCES notifications(id) ON DELETE CASCADE,
                    reporter_id       BIGINT NOT NULL,
                    reason            TEXT NOT NULL,
                    status            TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending','claimed','accepted','refused')),
                    claimed_by        BIGINT,
                    claimed_at        TIMESTAMPTZ,
                    decided_by        BIGINT,
                    decided_at        TIMESTAMPTZ,
                    decision_note     TEXT,
                    review_channel_id BIGINT,
                    review_message_id BIGINT,
                    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
                    CONSTRAINT notification_reports_unique UNIQUE (notification_id, reporter_id)
                )
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_notification_reports_status "
                "ON notification_reports (status, created_at DESC)")

            # ---------------------------------------------------------------
            # Support requests (docs/features/SUPPORT_REQUESTS.md)
            # What users send *to the Moddy team*: a bug report
            # (/bug-report) or a configuration-help request (the button under
            # Moddy's own announcements). One table for both, because the
            # object is the same — a user wrote about one server, the team
            # answers, the exchange is kept — and one staff card renders both.
            # ---------------------------------------------------------------
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS support_requests (
                    id          UUID PRIMARY KEY,
                    kind        TEXT NOT NULL
                        CHECK (kind IN ('bug','config_help')),
                    user_id     BIGINT NOT NULL,
                    guild_id    BIGINT,
                    guild_name  TEXT,
                    locale      TEXT,
                    subject     TEXT,
                    body        TEXT NOT NULL DEFAULT '',
                    details     JSONB NOT NULL DEFAULT '{}'::jsonb,
                    status      TEXT NOT NULL DEFAULT 'open'
                        CHECK (status IN ('open','claimed','resolved')),
                    claimed_by  BIGINT,
                    claimed_at  TIMESTAMPTZ,
                    resolved_by BIGINT,
                    resolved_at TIMESTAMPTZ,
                    channel_id  BIGINT,
                    message_id  BIGINT,
                    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            # privacy_erasures — what is left to erase for someone who asked for it
            # with /privacy (docs/features/PRIVACY.md). Written before anything
            # is erased, deleted once every service is done: a service that is
            # down or a restart can never lose a request.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS privacy_erasures (
                    user_id      BIGINT PRIMARY KEY,
                    reference    UUID NOT NULL,
                    parts        TEXT[] NOT NULL,
                    locale       TEXT,
                    attempts     INTEGER NOT NULL DEFAULT 0,
                    requested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            # Staff member who handled the request (/manage privacy); NULL = the person.
            await conn.execute(
                "ALTER TABLE privacy_erasures ADD COLUMN IF NOT EXISTS staff_id BIGINT")
            # What is already erased, and its only copy, until the person gets both in
            # one message at the end. Gone with the row.
            await conn.execute(
                "ALTER TABLE privacy_erasures "
                "ADD COLUMN IF NOT EXISTS done TEXT[] NOT NULL DEFAULT '{}', "
                "ADD COLUMN IF NOT EXISTS copy BYTEA")

            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_support_requests_status "
                "ON support_requests (kind, status, created_at DESC)")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_support_requests_user "
                "ON support_requests (user_id, created_at DESC)")

            # The exchange itself: staff replies and the reporter's follow-ups,
            # in order. Each staff reply keeps the uuid of the notification it
            # was delivered as, so "what exactly did we send them" is one join.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS support_request_messages (
                    id              BIGSERIAL PRIMARY KEY,
                    request_id      UUID NOT NULL
                        REFERENCES support_requests(id) ON DELETE CASCADE,
                    author          TEXT NOT NULL CHECK (author IN ('staff','user')),
                    author_id       BIGINT NOT NULL,
                    body            TEXT NOT NULL,
                    notification_id UUID,
                    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_support_request_messages_request "
                "ON support_request_messages (request_id, created_at)")

            # Table des rôles sauvegardés (Auto Restore Roles module)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS saved_roles (
                    id SERIAL PRIMARY KEY,
                    guild_id BIGINT NOT NULL,
                    user_id BIGINT NOT NULL,
                    roles BIGINT[] NOT NULL,
                    username TEXT,
                    saved_at TIMESTAMPTZ DEFAULT NOW(),
                    UNIQUE(guild_id, user_id)
                )
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_saved_roles_guild_id
                ON saved_roles(guild_id)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_saved_roles_user_id
                ON saved_roles(user_id)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_saved_roles_saved_at
                ON saved_roles(saved_at)
            """)

            # Token alerts — metadata only, token itself is never stored
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS token_alerts (
                    ck VARCHAR(10) PRIMARY KEY,
                    masked_content TEXT,
                    msg_id BIGINT,
                    channel_id BIGINT,
                    channel_name TEXT,
                    guild_id BIGINT,
                    guild_name TEXT,
                    author_id BIGINT,
                    author_name TEXT,
                    alert_timestamp BIGINT,
                    bot_id BIGINT,
                    bot_name TEXT,
                    state JSONB DEFAULT '{"deleted": false, "invalidated": false}'::jsonb,
                    dm_message_id BIGINT,
                    dm_channel_id BIGINT,
                    created_at TIMESTAMPTZ DEFAULT NOW()
                )
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_token_alerts_created_at
                ON token_alerts(created_at)
            """)

            # Token secrets — encrypted token storage for cross-restart Invalidate button
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS token_secrets (
                    ck VARCHAR(10) PRIMARY KEY,
                    encrypted_token BYTEA NOT NULL,
                    user_id_hmac BYTEA NOT NULL,
                    week_number INTEGER NOT NULL,
                    created_at TIMESTAMPTZ DEFAULT NOW()
                )
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_token_secrets_created_at
                ON token_secrets(created_at)
            """)

            # Migration: Add subscription columns to users if they don't exist
            await conn.execute("""
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name = 'users'
                        AND column_name = 'subscription_tier'
                    ) THEN
                        ALTER TABLE users ADD COLUMN subscription_tier TEXT;
                    END IF;

                    IF NOT EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name = 'users'
                        AND column_name = 'subscription_expires_at'
                    ) THEN
                        ALTER TABLE users ADD COLUMN subscription_expires_at TIMESTAMPTZ;
                    END IF;
                END $$;
            """)

            # Subscription plans catalogue
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS subscription_plans (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    is_active BOOLEAN DEFAULT TRUE
                )
            """)

            await conn.execute("""
                INSERT INTO subscription_plans (id, name) VALUES ('max', 'Moddy Max')
                ON CONFLICT (id) DO NOTHING
            """)

            # Servers linked to a user's subscription
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS subscription_servers (
                    user_id TEXT NOT NULL,
                    server_id TEXT NOT NULL,
                    added_at TIMESTAMPTZ DEFAULT NOW(),
                    PRIMARY KEY (user_id, server_id)
                )
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_subscription_servers_user_id
                ON subscription_servers(user_id)
            """)

            # Redirect links table
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS redirect_links (
                    id SERIAL PRIMARY KEY,
                    domain TEXT NOT NULL,
                    path TEXT NOT NULL,
                    target TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL,
                    added_by BIGINT NOT NULL,
                    added_at TIMESTAMPTZ DEFAULT NOW(),
                    UNIQUE (domain, path)
                )
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_redirect_links_domain ON redirect_links(domain)
            """)

            await conn.execute("""
                DO $$ BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name = 'redirect_links' AND column_name = 'target'
                    ) THEN
                        ALTER TABLE redirect_links ADD COLUMN target TEXT NOT NULL DEFAULT '';
                    END IF;
                END $$;
            """)

            # Banners table
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS banners (
                    id SERIAL PRIMARY KEY,
                    message TEXT NOT NULL,
                    type TEXT CHECK (type IN ('announcement', 'incident', 'maintenance', 'information', 'warning', 'resolved')),
                    icon_svg TEXT,
                    color VARCHAR(7),
                    show_dashboard BOOLEAN NOT NULL DEFAULT TRUE,
                    show_website BOOLEAN NOT NULL DEFAULT TRUE,
                    is_active BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    updated_at TIMESTAMPTZ DEFAULT NOW(),
                    CONSTRAINT banners_type_or_custom CHECK (
                        (type IS NOT NULL AND icon_svg IS NULL AND color IS NULL)
                        OR (type IS NULL AND icon_svg IS NOT NULL AND color IS NOT NULL)
                    )
                )
            """)

            await conn.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS idx_banners_single_active
                ON banners (is_active) WHERE is_active = TRUE
            """)

            # Migration: add subscription_interval column to users if missing
            await conn.execute("""
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_name = 'users' AND column_name = 'subscription_interval'
                    ) THEN
                        ALTER TABLE users ADD COLUMN subscription_interval TEXT;
                    END IF;
                END $$;
            """)

            # --- Tally forms ---
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS forms (
                    form_id        TEXT        PRIMARY KEY,
                    title          TEXT        NOT NULL,
                    signing_secret TEXT        NOT NULL,
                    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS submissions (
                    submission_id  TEXT        PRIMARY KEY,
                    form_id        TEXT        NOT NULL REFERENCES forms(form_id) ON DELETE CASCADE,
                    discord_id     BIGINT      NOT NULL,
                    status         TEXT        NOT NULL DEFAULT 'pending'
                                               CHECK (status IN ('pending', 'done', 'rejected')),
                    note           TEXT,
                    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_submissions_form_id
                ON submissions(form_id)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_submissions_discord_id
                ON submissions(discord_id)
            """)

            await conn.execute("""
                CREATE TABLE IF NOT EXISTS answers (
                    id             SERIAL      PRIMARY KEY,
                    submission_id  TEXT        NOT NULL REFERENCES submissions(submission_id) ON DELETE CASCADE,
                    form_id        TEXT        NOT NULL,
                    key            TEXT        NOT NULL,
                    type           TEXT        NOT NULL,
                    label          TEXT        NOT NULL,
                    value          TEXT
                )
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_answers_submission_id
                ON answers(submission_id)
            """)

            # --- Social notifications (Social Notifications module) ---
            # One row per (guild, platform, target). target_id is the CANONICAL
            # id resolved by the moddy-feeds service. A target may be followed by
            # many guilds; the (platform, target_id) index powers event dispatch.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS social_subscriptions (
                    id BIGSERIAL PRIMARY KEY,
                    guild_id BIGINT NOT NULL,
                    platform TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    identifier TEXT,
                    display_name TEXT,
                    avatar_url TEXT,
                    channel_id BIGINT NOT NULL,
                    message TEXT,
                    embed_color INTEGER,
                    show_avatar BOOLEAN NOT NULL DEFAULT TRUE,
                    show_media BOOLEAN NOT NULL DEFAULT TRUE,
                    mention_role_ids BIGINT[] NOT NULL DEFAULT '{}',
                    content_types TEXT[] NOT NULL DEFAULT '{}',
                    description_length INTEGER NOT NULL DEFAULT 500,
                    poll_interval INTEGER,
                    enabled BOOLEAN NOT NULL DEFAULT TRUE,
                    created_by BIGINT,
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    updated_at TIMESTAMPTZ DEFAULT NOW(),
                    UNIQUE (guild_id, platform, target_id)
                )
            """)

            # Idempotent migrations so pre-existing tables gain the newer columns.
            # An empty content_types means every type: nothing changes for them.
            await conn.execute("""
                ALTER TABLE social_subscriptions
                    ADD COLUMN IF NOT EXISTS embed_color INTEGER,
                    ADD COLUMN IF NOT EXISTS show_avatar BOOLEAN NOT NULL DEFAULT TRUE,
                    ADD COLUMN IF NOT EXISTS show_media BOOLEAN NOT NULL DEFAULT TRUE,
                    ADD COLUMN IF NOT EXISTS content_types TEXT[] NOT NULL DEFAULT '{}',
                    ADD COLUMN IF NOT EXISTS description_length INTEGER NOT NULL DEFAULT 500
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_social_subscriptions_target
                ON social_subscriptions(platform, target_id)
            """)

            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_social_subscriptions_guild
                ON social_subscriptions(guild_id)
            """)

            # --- API Gateway tables ---
            # Spent this month on paid AI, per scope: "moddy" here, "brocoli" in the backend
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS ai_spending (
                    scope TEXT NOT NULL,
                    month TEXT NOT NULL,
                    usd   DOUBLE PRECISION NOT NULL DEFAULT 0,
                    PRIMARY KEY (scope, month)
                )
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS api_calls (
                    id                BIGSERIAL   PRIMARY KEY,
                    correlation_id    TEXT        NOT NULL,
                    call_type         TEXT        NOT NULL,
                    provider          TEXT        NOT NULL,
                    operation         TEXT        NOT NULL,
                    model             TEXT,
                    guild_id          BIGINT,
                    user_id           BIGINT,
                    quota_targets     JSONB,
                    tokens_prompt     INTEGER     NOT NULL DEFAULT 0,
                    tokens_completion INTEGER     NOT NULL DEFAULT 0,
                    tokens_total      INTEGER     NOT NULL DEFAULT 0,
                    latency_ms        INTEGER     NOT NULL DEFAULT 0,
                    attempts          INTEGER     NOT NULL DEFAULT 1,
                    success           BOOLEAN     NOT NULL,
                    error_type        TEXT,
                    estimated_cost    NUMERIC(12,8),
                    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_api_calls_correlation
                ON api_calls(correlation_id)
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_api_calls_guild
                ON api_calls(guild_id, created_at)
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_api_calls_type
                ON api_calls(call_type, created_at)
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS quota_limits (
                    scope        TEXT    NOT NULL,
                    type         TEXT    NOT NULL,
                    tier         TEXT    NOT NULL DEFAULT 'default',
                    daily_limit  INTEGER NOT NULL DEFAULT -1,
                    PRIMARY KEY (scope, type, tier)
                )
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS quota_overrides (
                    scope        TEXT    NOT NULL,
                    key          TEXT    NOT NULL,
                    type         TEXT    NOT NULL,
                    daily_limit  INTEGER NOT NULL,
                    PRIMARY KEY (scope, key, type)
                )
            """)
            # Seed default limits (all unlimited — tighten via quota_overrides per guild/user)
            for scope, qtype, tier, limit in [
                ("guild",  "ban_reason",  "default", -1),
                ("guild",  "chatbot",     "default", -1),
                ("user",   "translation", "default", -1),
                ("global", "ban_reason",  "default", -1),
                ("global", "translation", "default", -1),
                # Automod (AI message moderation) — unlimited by default,
                # tighten per-guild via quota_overrides.
                ("guild",  "automod_decision",       "default", -1),
                ("global", "automod_decision",       "default", -1),
                # Session 6 — difficulty routing (mini) + heavy-sanction confirm.
                ("guild",  "automod_decision_mini",  "default", -1),
                ("global", "automod_decision_mini",  "default", -1),
                ("guild",  "automod_confirm",        "default", -1),
                ("global", "automod_confirm",        "default", -1),
                ("guild",  "automod_rules_check",    "default", -1),
                # AI text tools (/fix, /rephrase, /summarize) — per-user and
                # per-guild buckets, unlimited by default.
                ("user",   "text_fix",        "default", -1),
                ("guild",  "text_fix",        "default", -1),
                ("global", "text_fix",        "default", -1),
                ("user",   "text_rephrase",   "default", -1),
                ("guild",  "text_rephrase",   "default", -1),
                ("global", "text_rephrase",   "default", -1),
                ("user",   "text_summarize",  "default", -1),
                ("guild",  "text_summarize",  "default", -1),
                ("global", "text_summarize",  "default", -1),
                # Voice transcription (Groq Whisper). Unlimited per guild/user
                # for now — the binding cap is the provider-account rate limit
                # in gateway/config.py. Tighten a specific server or user with a
                # quota_overrides row, no code change needed.
                ("user",   "voice_transcription", "default", -1),
                ("guild",  "voice_transcription", "default", -1),
                ("global", "voice_transcription", "default", -1),
                # Automod images. The binding cap on SafeSearch is the
                # monthly Google Vision allowance (fail-closed rule in
                # gateway/config.py) plus the automod's own pacing; the OCR of
                # crypto images runs on gpt-5.6-luna vision, capped per guild.
                ("guild",  "automod_safesearch",  "default", -1),
                ("global", "automod_safesearch",  "default", -1),
                # Member-profile SafeSearch (avatars / banners): its own monthly
                # Google budget ("safe_search_profile" rule), same unlimited
                # per-guild quota — the automod applies a daily per-guild share.
                ("guild",  "automod_profile_safesearch", "default", -1),
                ("global", "automod_profile_safesearch", "default", -1),
                ("guild",  "automod_image_ocr",   "default", 300),
                ("global", "automod_image_ocr",   "default", -1),
                # /ocr (Google Vision DOCUMENT_TEXT_DETECTION). The monthly
                # allowance is shared by every user, so each one gets a small
                # daily bucket.
                ("user",   "ocr_command", "default", 10),
                ("guild",  "ocr_command", "default", 100),
                ("global", "ocr_command", "default", -1),
                # /sauce reverse image search (SauceNAO + trace.moe). One search
                # counts once, whatever number of providers it queries; the
                # providers' own account limits are the gateway rate rules.
                ("user",   "sauce", "default", 15),
                ("guild",  "sauce", "default", 150),
                ("global", "sauce", "default", -1),
                # Automatic follow-up of tickets (Bedrock). Past it, a message
                # counts as an answer: the staff are rung, nothing is closed.
                ("guild",  "ticket_follow_up", "default", 300),
                ("global", "ticket_follow_up", "default", -1),
                # /tldr channel summary (OpenAI gpt-4.1-mini): 10 a day per member.
                ("user",   "tldr", "default", 10),
                ("guild",  "tldr", "default", 100),
                ("global", "tldr", "default", -1),
                # /link-check (VirusTotal + urlscan.io). One check counts once;
                # the providers' account limits are the gateway rate rules.
                ("user",   "link_check", "default", 10),
                ("guild",  "link_check", "default", 100),
                ("global", "link_check", "default", -1),
                # /convert, CloudConvert path only (office documents, ebooks).
                # Local conversions are not metered. 5 a day per member keeps
                # the provider's 25 free conversions a day from vanishing.
                ("user",   "convert_cloud", "default", 5),
                ("guild",  "convert_cloud", "default", 30),
                ("global", "convert_cloud", "default", -1),
            ]:
                await conn.execute(
                    """
                    INSERT INTO quota_limits (scope, type, tier, daily_limit)
                    VALUES ($1, $2, $3, $4)
                    ON CONFLICT (scope, type, tier) DO NOTHING
                    """,
                    scope, qtype, tier, limit,
                )

            # ----------------------------------------------------------- #
            # Statistics (see docs/infra/STATS.md)
            #
            # Frequent events never write a row: they are counted in Redis
            # and upserted here in aggregate, so a server that runs ten
            # thousand commands in a day costs one row, not ten thousand.
            # ----------------------------------------------------------- #

            # Pre-aggregated counters. `dims` holds whatever the metric
            # declared in stats/registry.py, so a new statistic never needs a
            # new column; `dims_hash` keeps the primary key short and
            # fixed-width whatever those dimensions are.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS stats_counters (
                    metric      TEXT        NOT NULL,
                    scope       TEXT        NOT NULL,
                    scope_id    BIGINT      NOT NULL DEFAULT 0,
                    bucket      TIMESTAMPTZ NOT NULL,
                    dims        JSONB       NOT NULL DEFAULT '{}'::jsonb,
                    dims_hash   BYTEA       NOT NULL,
                    value       BIGINT      NOT NULL DEFAULT 0,
                    PRIMARY KEY (metric, scope, scope_id, bucket, dims_hash)
                ) PARTITION BY RANGE (bucket)
            """)
            # Purging a month is then a DROP, never a DELETE that blocks the
            # writers and leaves bloat behind.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS stats_counters_default
                PARTITION OF stats_counters DEFAULT
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_stats_counters_scope
                ON stats_counters (scope, scope_id, bucket DESC)
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_stats_counters_metric
                ON stats_counters (metric, bucket DESC)
            """)

            # Gauges: "how many are there", photographed once a day. A few
            # dozen rows a day, kept forever — this is the curve of the bot.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS stats_snapshots (
                    metric    TEXT    NOT NULL,
                    scope     TEXT    NOT NULL,
                    scope_id  BIGINT  NOT NULL DEFAULT 0,
                    day       DATE    NOT NULL,
                    dims      JSONB   NOT NULL DEFAULT '{}'::jsonb,
                    value     NUMERIC NOT NULL,
                    PRIMARY KEY (metric, scope, scope_id, day, dims)
                )
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_stats_snapshots_metric
                ON stats_snapshots (metric, day DESC)
            """)

            # Every arrival and departure of Moddy, one row each, forever.
            # Retention is *computed* from this table (cohorts by join month),
            # never stored — and at a few thousand rows a month it costs
            # nothing to keep the detail.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS guild_events (
                    id           BIGSERIAL   PRIMARY KEY,
                    guild_id     BIGINT      NOT NULL,
                    event        TEXT        NOT NULL,
                    member_count INTEGER,
                    owner_id     BIGINT,
                    guild_age    INTERVAL,
                    lifetime     INTERVAL,
                    source       TEXT,
                    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_guild_events_guild
                ON guild_events (guild_id, created_at DESC)
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_guild_events_type
                ON guild_events (event, created_at DESC)
            """)

            # Which Discord application (Moddy, or a mini-bot) is in which
            # server. Written by every app on join/leave and reconciled at
            # boot; read to know who may run a module (minibots/ownership.py)
            # and to offer a transfer to Moddy. Separate from guild_events,
            # which stays Moddy's own retention history.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS app_guilds (
                    app          TEXT        NOT NULL,
                    guild_id     BIGINT      NOT NULL,
                    present      BOOLEAN     NOT NULL DEFAULT TRUE,
                    joined_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
                    left_at      TIMESTAMPTZ,
                    member_count INTEGER,
                    PRIMARY KEY (app, guild_id)
                )
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_app_guilds_present
                ON app_guilds (guild_id) WHERE present
            """)

            # Where an installation came from. The backend writes the row at
            # the OAuth2 callback (it is the only side that sees the UTM in
            # the `state`); the bot stamps `confirmed_at` when the guild
            # actually shows up, which is what makes a conversion rate per
            # source computable. See docs/infra/STATS.md.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS guild_installs (
                    guild_id      BIGINT      PRIMARY KEY,
                    installer_id  BIGINT,
                    source        TEXT,
                    utm           JSONB       NOT NULL DEFAULT '{}'::jsonb,
                    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    confirmed_at  TIMESTAMPTZ
                )
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_guild_installs_source
                ON guild_installs (source, first_seen_at DESC)
            """)

            # The raw window: one row per occurrence, for the handful of
            # metrics marked raw=True, dropped a fortnight later by the
            # partition. The insurance against questions nobody anticipated.
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS stats_events (
                    id         BIGSERIAL,
                    event      TEXT        NOT NULL,
                    guild_id   BIGINT,
                    user_id    BIGINT,
                    payload    JSONB       NOT NULL DEFAULT '{}'::jsonb,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (id, created_at)
                ) PARTITION BY RANGE (created_at)
            """)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS stats_events_default
                PARTITION OF stats_events DEFAULT
            """)
            await conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_stats_events_event
                ON stats_events (event, created_at DESC)
            """)

            # Reading surface for the dashboard: daily numbers, no
            # partitioning detail, no dims_hash.
            await conn.execute("""
                CREATE OR REPLACE VIEW stats_guild_daily_v AS
                SELECT metric,
                       scope_id AS guild_id,
                       (bucket AT TIME ZONE 'UTC')::date AS day,
                       dims,
                       SUM(value)::bigint AS value
                FROM stats_counters
                WHERE scope = 'guild'
                GROUP BY metric, scope_id, day, dims
            """)
            await conn.execute("""
                CREATE OR REPLACE VIEW stats_global_daily_v AS
                SELECT metric,
                       (bucket AT TIME ZONE 'UTC')::date AS day,
                       dims,
                       SUM(value)::bigint AS value
                FROM stats_counters
                WHERE scope = 'global'
                GROUP BY metric, day, dims
            """)

            await self._init_action_tables(conn)
            await self._init_message_vault_tables(conn)

            logger.info("[OK] Tables initialisées")

    async def _init_message_vault_tables(self, conn) -> None:
        """Message vault: keys only, each wrapped by the master key.

        The message contents live encrypted on Discord (packets in the storage
        server); these tables hold the keys that make them readable, so an
        erasure is a DELETE here (crypto-shredding). Users appear as an HMAC
        pseudonym, never as an id. See docs/features/MESSAGE_VAULT.md.
        """
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS message_vault_day_keys (
                day        DATE        PRIMARY KEY,
                wrapped    BYTEA       NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS message_vault_guild_keys (
                guild_id   BIGINT      PRIMARY KEY,
                wrapped    BYTEA       NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS message_vault_user_keys (
                user_pseudo BYTEA       PRIMARY KEY,
                wrapped     BYTEA       NOT NULL,
                created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS message_vault_pair_keys (
                key_id      BYTEA       PRIMARY KEY,
                guild_id    BIGINT      NOT NULL,
                user_pseudo BYTEA       NOT NULL,
                wrapped     BYTEA       NOT NULL,
                created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                UNIQUE (guild_id, user_pseudo)
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_message_vault_pair_user
            ON message_vault_pair_keys (user_pseudo)
        """)
        # guild_id 0 = every server; empty user_pseudo = every user of the server.
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS message_vault_blocks (
                guild_id    BIGINT      NOT NULL,
                user_pseudo BYTEA       NOT NULL,
                created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY (guild_id, user_pseudo)
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS message_vault_channels (
                day           DATE     NOT NULL,
                shard         SMALLINT NOT NULL,
                channel_id    BIGINT   NOT NULL,
                webhook_id    BIGINT   NOT NULL,
                webhook_token BYTEA    NOT NULL,
                PRIMARY KEY (day, shard)
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS message_vault_erasures (
                id           BIGSERIAL   PRIMARY KEY,
                scope        TEXT        NOT NULL,
                guild_id     BIGINT,
                user_pseudo  BYTEA,
                source       TEXT        NOT NULL,
                requested_by BIGINT,
                created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """)

    async def _init_action_tables(self, conn) -> None:
        """``action_runs``: the audit of the actions package (``bot.db.actions``).

        One row per action run, refusals included (docs/guides/ACTIONS.md):
        who asked, through which surface, what, and what really happened.
        ``via_shade`` / ``turn_id`` / ``judge_*`` stay empty until a shade
        runs actions. Every statement is idempotent (``IF NOT EXISTS``): the
        columns added after the first version use ``ADD COLUMN IF NOT EXISTS``
        so an existing table catches up. See docs/infra/DATABASE.md.
        """
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS action_runs (
                id             BIGSERIAL PRIMARY KEY,
                action_id      TEXT        NOT NULL,
                guild_id       BIGINT,
                channel_id     BIGINT,
                actor_id       BIGINT,
                surface        TEXT        NOT NULL,
                via_shade      TEXT,
                turn_id        TEXT,
                risk           SMALLINT,
                params         JSONB       NOT NULL DEFAULT '{}'::jsonb,
                status         TEXT        NOT NULL,
                refusal_reason TEXT,
                result         JSONB,
                undo_of        BIGINT,
                created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_action_runs_guild
            ON action_runs (guild_id, created_at)
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_action_runs_actor ON action_runs (actor_id)
        """)
        # Confirmation / delegation (pending requests), the judge's verdict and
        # the before / after snapshot an undo restores.
        for column, kind in (("requested_by", "BIGINT"), ("approved_by", "BIGINT"),
                             ("confirmed_by", "BIGINT"), ("approval_message_id", "BIGINT"),
                             ("expires_at", "TIMESTAMPTZ"), ("params_hash", "TEXT"),
                             ("judge_verdict", "TEXT"), ("judge_reason", "TEXT"),
                             ("confirmation", "TEXT"), ("resolved_at", "TIMESTAMPTZ"),
                             ("snapshot", "JSONB")):
            await conn.execute(
                f"ALTER TABLE action_runs ADD COLUMN IF NOT EXISTS {column} {kind}")
        # "Was this run undone?" (actions/undo.py).
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_action_runs_undo_of
            ON action_runs (undo_of) WHERE undo_of IS NOT NULL
        """)
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_action_runs_open
            ON action_runs (guild_id, requested_by)
            WHERE status IN ('pending_confirmation', 'pending_approval')
        """)

    async def cleanup_old_errors(self, days: int = 30):
        """Nettoie les erreurs de plus de X jours"""
        async with self.pool.acquire() as conn:
            deleted = await conn.execute("""
                DELETE FROM errors
                WHERE timestamp < NOW() - make_interval(days => $1)
            """, days)
            return deleted

    async def get_stats(self) -> Dict[str, int]:
        """Récupère des statistiques sur la base de données"""
        async with self.pool.acquire() as conn:
            stats = {}

            # Compte les enregistrements (sans guilds_cache)
            for table in ['errors', 'users', 'guilds']:
                count = await conn.fetchval(f"SELECT COUNT(*) FROM {table}")
                stats[table] = count

            # Statistiques spécifiques avec le nouveau système
            # Compte les utilisateurs ayant l'attribut BETA
            stats['beta_users'] = await conn.fetchval("""
                SELECT COUNT(*) FROM users
                WHERE attributes ? 'BETA'
            """)

            # Compte les utilisateurs ayant l'attribut PREMIUM
            stats['premium_users'] = await conn.fetchval("""
                SELECT COUNT(*) FROM users
                WHERE attributes ? 'PREMIUM'
            """)

            # Compte les utilisateurs suspendus globalement (cases, plus d'attribut)
            stats['blacklisted_users'] = await conn.fetchval("""
                SELECT COUNT(DISTINCT c.subject_id)
                FROM cases c
                JOIN case_sanctions s ON s.case_id = c.id
                WHERE c.type = 'global'::case_type
                  AND c.subject_type = 'discord_user'::subject_type
                  AND s.action = 'ban'::sanction_action
                  AND s.status = 'active'::sanction_status
                  AND (s.expires_at IS NULL OR s.expires_at > now())
            """)

            return stats
