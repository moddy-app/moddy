"""Message vault: encrypted, erasable message history for the server logs.

The problem it solves: discord.py keeps 1000 messages in memory for every
server together, so a deleted or edited message is almost always gone from the
cache, and its log arrives without content. Keeping more in RAM is what Moddy
cannot afford. The vault keeps that history **outside the process**:

1. **Capture.** In servers that log message deletions or edits, each new
   message and each edit is turned into a :class:`MessageRecord` and buffered
   in memory for a few seconds.
2. **Flush.** Every ``MESSAGE_VAULT_FLUSH_SECONDS`` the buffer is encrypted
   (one key per record, see ``core/messagevault/crypto.py``) and posted as **one**
   attachment per (day, shard) through a webhook, in a private storage server.
3. **Lookup.** A deleted message's id carries its creation time; that time
   names the day (key + channel) and the packet, so one ``GET`` of a few
   channel messages finds it. No index anywhere.
4. **Erasure.** Keys live in PostgreSQL (``bot.db.vault``), wrapped by the
   master key. Deleting a server key, a user key or a (user, server) key makes
   the matching records unreadable at once; retention deletes one day key per
   day and its channel.

Every failure stays contained: no vault (env unset, Postgres or Discord down)
means a log without content, as before. See docs/features/MESSAGE_VAULT.md.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from core.messagevault import crypto
from core.messagevault import packet as packets
from core.messagevault.records import KIND_EDIT, MessageRecord, RecordFormatError
from core.messagevault.snowflake import ms_to_day, ms_to_snowflake, snowflake_ms

logger = logging.getLogger("moddy.message_vault")

PUBSUB_CHANNEL = "moddy:vault"
EDIT_INDEX_PREFIX = "mv:e:"

#: Buffered records awaiting a flush. Past this, new captures are dropped
#: (counted) rather than growing memory without bound.
MAX_PENDING = 20_000
#: A record that failed to upload this many times is dropped.
MAX_ATTEMPTS = 3
#: Packets scanned for one lookup, and how far past the record's time a
#: packet may have been posted (flush delays + retries).
SCAN_LIMIT = 25
SCAN_HORIZON_MS = 180_000
#: An edit chain longer than this is not walked.
MAX_CHAIN = 20
#: Downloaded packets kept for the next lookups (bulk deletions hit the same one).
PACKET_CACHE_ENTRIES = 6
PACKET_CACHE_BYTES = 24 * 1024 * 1024
#: Key cache sizes (entries hold 32-byte keys).
KEY_CACHE_ENTRIES = 5_000
#: scrypt runs in threads; never more than this many at once.
SCRYPT_CONCURRENCY = 4
#: Erasures remembered to filter a flush that was already under way.
ERASURE_MEMORY = 200
#: Discord allows 500 channels per server; keep room for anything else.
MAX_STORAGE_CHANNELS = 450


class VaultUnavailable(Exception):
    """The vault cannot store or read right now (expected, logged softly)."""


# --------------------------------------------------------------------------- #
# Small LRU
# --------------------------------------------------------------------------- #

class _LRU:
    def __init__(self, max_entries: int):
        self.max_entries = max_entries
        self._data: "OrderedDict[Any, Any]" = OrderedDict()

    def get(self, key):
        if key in self._data:
            self._data.move_to_end(key)
            return self._data[key]
        return None

    def put(self, key, value) -> None:
        self._data[key] = value
        self._data.move_to_end(key)
        while len(self._data) > self.max_entries:
            self._data.popitem(last=False)

    def clear(self) -> None:
        self._data.clear()

    def __len__(self) -> int:
        return len(self._data)


# --------------------------------------------------------------------------- #
# Keys
# --------------------------------------------------------------------------- #

class KeyRing:
    """Unwrapped keys, fetched from (or created in) ``bot.db.vault``.

    The caches hold only keys and are cleared whole on any erasure, so an
    erased key never survives in memory.
    """

    def __init__(self, repo, master: crypto.MasterKey):
        self.repo = repo
        self.master = master
        self._days = _LRU(64)
        self._guilds = _LRU(KEY_CACHE_ENTRIES)
        self._users = _LRU(KEY_CACHE_ENTRIES)
        self._pairs = _LRU(KEY_CACHE_ENTRIES)       # (guild_id, pseudo) -> (key_id, key)
        self._pairs_by_id = _LRU(KEY_CACHE_ENTRIES)  # key_id -> (guild_id, pseudo, key)

    def clear(self) -> None:
        for cache in (self._days, self._guilds, self._users, self._pairs, self._pairs_by_id):
            cache.clear()

    async def day_key(self, day: date, *, create: bool) -> Optional[bytes]:
        cached = self._days.get(day)
        if cached is not None:
            return cached
        label = crypto.label_day(day)
        wrapped = await self.repo.get_day_key(day)
        if wrapped is None:
            if not create:
                return None
            wrapped = await self.repo.create_day_key(day, self.master.wrap(crypto.random_key(), label))
        key = self.master.unwrap(wrapped, label)
        self._days.put(day, key)
        return key

    async def guild_key(self, guild_id: int, *, create: bool) -> Optional[bytes]:
        cached = self._guilds.get(guild_id)
        if cached is not None:
            return cached
        label = crypto.label_guild(guild_id)
        wrapped = await self.repo.get_guild_key(guild_id)
        if wrapped is None:
            if not create:
                return None
            wrapped = await self.repo.create_guild_key(
                guild_id, self.master.wrap(crypto.random_key(), label))
        key = self.master.unwrap(wrapped, label)
        self._guilds.put(guild_id, key)
        return key

    async def user_key(self, pseudo: bytes, *, create: bool) -> Optional[bytes]:
        cached = self._users.get(pseudo)
        if cached is not None:
            return cached
        label = crypto.label_user(pseudo)
        wrapped = await self.repo.get_user_key(pseudo)
        if wrapped is None:
            if not create:
                return None
            wrapped = await self.repo.create_user_key(
                pseudo, self.master.wrap(crypto.random_key(), label))
        key = self.master.unwrap(wrapped, label)
        self._users.put(pseudo, key)
        return key

    async def pair_key(self, guild_id: int, pseudo: bytes, *,
                       create: bool) -> Optional[Tuple[bytes, bytes]]:
        cached = self._pairs.get((guild_id, pseudo))
        if cached is not None:
            return cached
        row = await self.repo.get_pair_key(guild_id, pseudo)
        if row is None:
            if not create:
                return None
            key_id = crypto.random_key_id()
            row = await self.repo.create_pair_key(
                guild_id, pseudo, key_id,
                self.master.wrap(crypto.random_key(), crypto.label_pair(key_id)))
        key_id, wrapped = row
        key = self.master.unwrap(wrapped, crypto.label_pair(key_id))
        self._pairs.put((guild_id, pseudo), (key_id, key))
        self._pairs_by_id.put(key_id, (guild_id, pseudo, key))
        return key_id, key

    async def pair_by_key_id(self, key_id: bytes) -> Optional[Tuple[int, bytes, bytes]]:
        cached = self._pairs_by_id.get(key_id)
        if cached is not None:
            return cached
        row = await self.repo.get_pair_by_key_id(key_id)
        if row is None:
            return None
        guild_id, pseudo, wrapped = row
        key = self.master.unwrap(wrapped, crypto.label_pair(key_id))
        value = (guild_id, pseudo, key)
        self._pairs_by_id.put(key_id, value)
        self._pairs.put((guild_id, pseudo), (key_id, key))
        return value


# --------------------------------------------------------------------------- #
# Storage
# --------------------------------------------------------------------------- #

@dataclass
class StoredPacket:
    """A packet message seen in a storage channel (not downloaded yet)."""
    ref: int
    first_ms: int
    last_ms: int
    load: Callable[[], Awaitable[bytes]]


class DiscordPacketStore:
    """Packets as webhook messages in a private server, one channel per (day, shard).

    The bot creates the channels itself (``Manage Channels`` + ``Manage
    Webhooks`` in the storage server) and reads them back with its own token.
    The webhook token is stored wrapped by the master key.
    """

    CHANNEL_PREFIX = "vault-"

    def __init__(self, bot, repo, master: crypto.MasterKey, guild_id: int):
        self.bot = bot
        self.repo = repo
        self.master = master
        self.guild_id = guild_id
        self._webhooks: Dict[Tuple[date, int], Any] = {}
        self._channels: Dict[Tuple[date, int], int] = {}
        self._locks: Dict[Tuple[date, int], asyncio.Lock] = {}

    def _guild(self):
        guild = self.bot.get_guild(self.guild_id)
        if guild is None:
            raise VaultUnavailable(f"storage server {self.guild_id} not available")
        return guild

    @classmethod
    def channel_name(cls, day: date, shard: int) -> str:
        return f"{cls.CHANNEL_PREFIX}{day.isoformat()}-{shard}"

    @classmethod
    def parse_channel_name(cls, name: str) -> Optional[date]:
        if not name.startswith(cls.CHANNEL_PREFIX):
            return None
        try:
            return date.fromisoformat(name[len(cls.CHANNEL_PREFIX):len(cls.CHANNEL_PREFIX) + 10])
        except ValueError:
            return None

    async def _webhook(self, day: date, shard: int):
        import discord

        key = (day, shard)
        if key in self._webhooks:
            return self._webhooks[key]
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            if key in self._webhooks:
                return self._webhooks[key]
            row = await self.repo.get_vault_channel(day, shard)
            if row is not None:
                token = self.master.unwrap(row["webhook_token"], crypto.label_webhook(day, shard))
                webhook = discord.Webhook.partial(int(row["webhook_id"]), token.decode(),
                                                  client=self.bot)
                self._channels[key] = int(row["channel_id"])
            else:
                guild = self._guild()
                overwrites = {
                    guild.default_role: discord.PermissionOverwrite(view_channel=False),
                    guild.me: discord.PermissionOverwrite(
                        view_channel=True, send_messages=True, read_message_history=True,
                        attach_files=True, manage_webhooks=True),
                }
                channel = await guild.create_text_channel(
                    self.channel_name(day, shard), overwrites=overwrites,
                    topic="Moddy message vault: encrypted packets. Never post here.",
                    reason="Message vault storage channel")
                webhook = await channel.create_webhook(name="Moddy Vault",
                                                       reason="Message vault storage")
                await self.repo.save_vault_channel(
                    day, shard, channel.id, webhook.id,
                    self.master.wrap(webhook.token.encode(), crypto.label_webhook(day, shard)))
                self._channels[key] = channel.id
            self._webhooks[key] = webhook
            return webhook

    async def put(self, day: date, shard: int, content: str, data: bytes) -> None:
        import discord

        webhook = await self._webhook(day, shard)
        try:
            await webhook.send(content=content,
                               file=discord.File(io.BytesIO(data), filename=packets.FILENAME),
                               username="Moddy Vault", wait=True,
                               allowed_mentions=discord.AllowedMentions.none())
        except discord.NotFound:
            # The channel or webhook was deleted by hand: forget it, the next
            # flush creates a fresh one.
            self._webhooks.pop((day, shard), None)
            self._channels.pop((day, shard), None)
            await self.repo.delete_vault_channel(day, shard)
            raise

    async def scan(self, day: date, shard: int, after_ms: int, limit: int) -> List[StoredPacket]:
        import discord

        channel_id = self._channels.get((day, shard))
        if channel_id is None:
            row = await self.repo.get_vault_channel(day, shard)
            if row is None:
                return []
            channel_id = int(row["channel_id"])
            self._channels[(day, shard)] = channel_id
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except (discord.NotFound, discord.Forbidden):
                return []
        found: List[StoredPacket] = []
        async for message in channel.history(after=discord.Object(ms_to_snowflake(after_ms)),
                                             limit=limit, oldest_first=True):
            bounds = packets.parse_content(message.content)
            attachment = next((a for a in message.attachments
                               if a.filename == packets.FILENAME), None)
            if bounds is None or attachment is None:
                continue
            found.append(StoredPacket(message.id, bounds[0], bounds[1], attachment.read))
        return found

    async def drop_days_before(self, cutoff: date) -> int:
        """Delete every storage channel of a day before ``cutoff``."""
        import discord

        dropped = 0
        for row in await self.repo.list_vault_channels():
            day = row["day"]
            if day >= cutoff:
                continue
            channel = self.bot.get_channel(int(row["channel_id"]))
            if channel is not None:
                try:
                    await channel.delete(reason="Message vault retention")
                except discord.NotFound:
                    pass
            await self.repo.delete_vault_channel(day, int(row["shard"]))
            self._webhooks.pop((day, int(row["shard"])), None)
            self._channels.pop((day, int(row["shard"])), None)
            dropped += 1
        # Channels the table lost track of (a crash between create and save).
        guild = self.bot.get_guild(self.guild_id)
        for channel in list(getattr(guild, "text_channels", []) or []):
            day = self.parse_channel_name(channel.name)
            if day is not None and day < cutoff:
                try:
                    await channel.delete(reason="Message vault retention (orphan)")
                    dropped += 1
                except (discord.NotFound, discord.Forbidden):
                    pass
        return dropped


# --------------------------------------------------------------------------- #
# The service
# --------------------------------------------------------------------------- #

@dataclass
class _Pending:
    record: MessageRecord
    pseudo: bytes
    attempts: int = 0


class MessageVaultService:
    """``bot.message_vault``. ``enabled`` is False when not configured."""

    def __init__(self, bot, *, repo=None, store=None, master: Optional[crypto.MasterKey] = None,
                 retention_days: int = 30, shards: int = 1, flush_seconds: int = 5,
                 params: Optional[crypto.ScryptParams] = None,
                 redis_getter: Optional[Callable[[], Any]] = None,
                 today: Optional[Callable[[], date]] = None):
        self.bot = bot
        self.repo = repo
        self.store = store
        self.master = master
        self.enabled = bool(repo is not None and store is not None and master is not None)
        self.shards = max(1, int(shards))
        self.retention_days = max(1, min(int(retention_days), MAX_STORAGE_CHANNELS // self.shards))
        self.flush_seconds = max(1, int(flush_seconds))
        self.params = params or crypto.ScryptParams()
        self._redis_getter = redis_getter or (lambda: getattr(bot, "redis", None))
        self._today = today or (lambda: datetime.now(timezone.utc).date())
        self.keys = KeyRing(repo, master) if self.enabled else None

        self._pending: List[_Pending] = []
        self._inflight: List[_Pending] = []
        self._blocks: set = set()
        self._generation = 0
        self._erasures: List[Tuple[int, Optional[int], Optional[int]]] = []
        self._packet_cache: "OrderedDict[int, packets.Packet]" = OrderedDict()
        self._packet_cache_bytes: Dict[int, int] = {}
        self._slow_cache = _LRU(2_000)
        self._scrypt = asyncio.Semaphore(SCRYPT_CONCURRENCY)
        self._flush_lock = asyncio.Lock()
        self._tasks: List[asyncio.Task] = []
        self._origin = os.urandom(8).hex()
        self.counters: Dict[str, int] = {
            "captured": 0, "dropped": 0, "flushed": 0, "packets": 0,
            "recovered": 0, "missed": 0, "erasures": 0, "flush_errors": 0,
        }

    # ------------------------------------------------------------------ #
    # Construction from the environment
    # ------------------------------------------------------------------ #

    @classmethod
    def from_config(cls, bot) -> "MessageVaultService":
        import config

        if not config.MESSAGE_VAULT_MASTER_KEY or not config.MESSAGE_VAULT_GUILD_ID:
            logger.info("[Vault] Off: MESSAGE_VAULT_MASTER_KEY / MESSAGE_VAULT_GUILD_ID not set")
            return cls(bot)
        try:
            master = crypto.MasterKey.from_env_value(config.MESSAGE_VAULT_MASTER_KEY)
            params = crypto.ScryptParams(log_n=config.MESSAGE_VAULT_SCRYPT_LOG_N)
        except crypto.VaultCryptoError as e:
            logger.error(f"[Vault] Off: invalid configuration ({e})")
            return cls(bot)
        db = getattr(bot, "db", None)
        repo = getattr(db, "vault", None)
        if repo is None:
            logger.warning("[Vault] Off: no database")
            return cls(bot)
        store = DiscordPacketStore(bot, repo, master, config.MESSAGE_VAULT_GUILD_ID)
        return cls(bot, repo=repo, store=store, master=master,
                   retention_days=config.MESSAGE_VAULT_RETENTION_DAYS,
                   shards=config.MESSAGE_VAULT_SHARDS,
                   flush_seconds=config.MESSAGE_VAULT_FLUSH_SECONDS, params=params)

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #

    async def start(self) -> None:
        if not self.enabled:
            return
        await self.reload_blocks()
        from utils.background import spawn
        for coro, name in ((self._flush_loop(), "vault-flush"),
                           (self._retention_loop(), "vault-retention")):
            task = spawn(coro, name=name)
            if task is not None:
                self._tasks.append(task)
        logger.info(f"[Vault] On: retention {self.retention_days} d, {self.shards} shard(s), "
                    f"flush every {self.flush_seconds} s, scrypt 2^{self.params.log_n}")

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        self._tasks.clear()
        if self.enabled and self._pending:
            try:
                await asyncio.wait_for(self.flush(), timeout=10)
            except Exception as e:  # noqa: BLE001 - shutting down: best effort
                logger.warning(f"[Vault] Final flush failed: {e}")

    async def reload_blocks(self) -> None:
        try:
            self._blocks = set(await self.repo.list_vault_blocks())
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Vault] Could not load blocks: {e}")

    async def _flush_loop(self) -> None:
        while True:
            await asyncio.sleep(self.flush_seconds)
            try:
                await self.flush()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - one bad flush must not stop the loop
                logger.error(f"[Vault] Flush failed: {e}", exc_info=True)

    async def _retention_loop(self) -> None:
        await asyncio.sleep(60)
        while True:
            try:
                await self.purge_expired()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                logger.error(f"[Vault] Retention sweep failed: {e}", exc_info=True)
            await asyncio.sleep(3600)

    # ------------------------------------------------------------------ #
    # Capture
    # ------------------------------------------------------------------ #

    def is_blocked(self, guild_id: int, pseudo: bytes) -> bool:
        if not self._blocks:
            return False
        return ((guild_id, b"") in self._blocks or (0, pseudo) in self._blocks
                or (guild_id, pseudo) in self._blocks)

    def refuses(self, user_id: int) -> bool:
        """Whether this user objected to any collection, on every server."""
        return self.enabled and (0, self.master.pseudonym(user_id)) in self._blocks

    def capture(self, record: MessageRecord) -> bool:
        """Buffer one revision. Cheap and synchronous: safe on every message."""
        if not self.enabled:
            return False
        pseudo = self.master.pseudonym(record.author_id)
        if self.is_blocked(record.guild_id, pseudo):
            return False
        if len(self._pending) >= MAX_PENDING:
            self.counters["dropped"] += 1
            return False
        if not record.locator_ms:
            record.locator_ms = snowflake_ms(record.message_id)
        self._pending.append(_Pending(record, pseudo))
        self.counters["captured"] += 1
        return True

    async def capture_edit(self, record: MessageRecord) -> bool:
        """Buffer an edit, chained to the revision it replaces."""
        if not self.enabled:
            return False
        record.kind = KIND_EDIT
        latest = self._latest_buffered(record.message_id)
        if latest is not None:
            if latest.locator_ms >= record.locator_ms:
                return False  # already captured (a repeated update event)
            record.prev_ms = latest.locator_ms
        else:
            indexed = await self._edit_index_get(record.guild_id, record.message_id)
            if indexed is not None and indexed >= record.locator_ms:
                return False
            record.prev_ms = indexed or snowflake_ms(record.message_id)
        if not self.capture(record):
            return False
        await self._edit_index_set(record.guild_id, record.message_id, record.locator_ms)
        return True

    def _buffered(self, message_id: int) -> List[MessageRecord]:
        return [p.record for p in self._pending + self._inflight
                if p.record.message_id == message_id]

    def _latest_buffered(self, message_id: int) -> Optional[MessageRecord]:
        found = self._buffered(message_id)
        return max(found, key=lambda r: r.locator_ms) if found else None

    # ------------------------------------------------------------------ #
    # Edit index (Redis): message -> time of its latest revision
    # ------------------------------------------------------------------ #

    async def _edit_token(self, guild_id: int, message_id: int) -> Optional[bytes]:
        created = snowflake_ms(message_id)
        slow = await self._slow(guild_id, message_id, ms_to_day(created), self.params,
                                create=False)
        return slow.edit_token if slow else None

    async def _edit_index_get(self, guild_id: int, message_id: int) -> Optional[int]:
        redis = self._redis_getter()
        if redis is None:
            return None
        try:
            token = await self._edit_token(guild_id, message_id)
            if token is None:
                return None
            value = await redis.get(EDIT_INDEX_PREFIX + token.hex())
            return int(value) if value is not None else None
        except Exception as e:  # noqa: BLE001 - Redis down: the original is still found
            logger.debug(f"[Vault] Edit index read failed: {e}")
            return None

    async def _edit_index_set(self, guild_id: int, message_id: int, locator_ms: int) -> None:
        redis = self._redis_getter()
        if redis is None:
            return
        try:
            created = snowflake_ms(message_id)
            if ms_to_day(created) < self.cutoff():
                return  # the original is past retention: nothing to chain to
            # The index must be derivable at lookup time, so the creation
            # day's keys are created here if this is the first record.
            slow = await self._slow(guild_id, message_id, ms_to_day(created), self.params,
                                    create=True)
            await redis.set(EDIT_INDEX_PREFIX + slow.edit_token.hex(), str(int(locator_ms)),
                            ex=self.retention_days * 86400)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[Vault] Edit index write failed: {e}")

    # ------------------------------------------------------------------ #
    # Slow derivation
    # ------------------------------------------------------------------ #

    async def _slow(self, guild_id: int, message_id: int, day: date,
                    params: crypto.ScryptParams, *, create: bool) -> Optional[crypto.SlowKey]:
        day_key = await self.keys.day_key(day, create=create)
        guild_key = await self.keys.guild_key(guild_id, create=create)
        if day_key is None or guild_key is None:
            return None
        cache_key = (guild_id, message_id, day, params)
        cached = self._slow_cache.get(cache_key)
        if cached is not None:
            return cached
        salt = crypto.slow_salt(day_key, guild_key, guild_id, day)
        async with self._scrypt:
            slow = await asyncio.to_thread(crypto.derive_slow, message_id, salt, params)
        self._slow_cache.put(cache_key, slow)
        return slow

    # ------------------------------------------------------------------ #
    # Flush
    # ------------------------------------------------------------------ #

    async def flush(self) -> int:
        """Encrypt and post everything buffered. Returns the records stored."""
        if not self.enabled:
            return 0
        async with self._flush_lock:
            if not self._pending:
                return 0
            batch, self._pending = self._pending, []
            self._inflight = batch
            generation = self._generation
            try:
                return await self._flush_batch(batch, generation)
            finally:
                self._inflight = []

    async def _flush_batch(self, batch: List[_Pending], generation: int) -> int:
        groups: Dict[Tuple[date, int], List[_Pending]] = {}
        for item in batch:
            day = ms_to_day(item.record.locator_ms)
            groups.setdefault((day, item.record.guild_id % self.shards), []).append(item)

        stored = 0
        for (day, shard), items in groups.items():
            try:
                jobs = []
                for item in items:
                    record = item.record
                    slow_salt_value = crypto.slow_salt(
                        await self.keys.day_key(day, create=True),
                        await self.keys.guild_key(record.guild_id, create=True),
                        record.guild_id, day)
                    user_key = await self.keys.user_key(item.pseudo, create=True)
                    key_id, pair_key = await self.keys.pair_key(record.guild_id, item.pseudo,
                                                                create=True)
                    jobs.append((item, slow_salt_value, user_key, key_id, pair_key))
                # An erasure that happened while keys were being fetched: its
                # records must not be stored with keys created after it.
                jobs = [job for job in jobs if not self._erased_since(generation, job[0])]
                if not jobs:
                    continue
                # scrypt releases the GIL: spread the batch over a few threads.
                size = max(1, -(-len(jobs) // SCRYPT_CONCURRENCY))
                chunks = [jobs[i:i + size] for i in range(0, len(jobs), size)]
                parts = await asyncio.gather(*(asyncio.to_thread(self._seal_jobs, chunk, day)
                                               for chunk in chunks))
                sealed = [item for part in parts for item in part]
                first = min(job[0].record.locator_ms for job in jobs)
                last = max(job[0].record.locator_ms for job in jobs)
                for chunk in packets.split(sealed):
                    data = packets.encode(day, self.params, chunk)
                    await self.store.put(day, shard, packets.content_for(first, last), data)
                    self.counters["packets"] += 1
                stored += len(jobs)
                self.counters["flushed"] += len(jobs)
            except Exception as e:  # noqa: BLE001 - contained per (day, shard)
                self.counters["flush_errors"] += 1
                logger.warning(f"[Vault] Could not store {len(items)} record(s) for "
                               f"{day}/{shard}: {e}")
                self._requeue(items)
        return stored

    def _seal_jobs(self, jobs, day: date) -> List[packets.SealedRecord]:
        sealed = []
        for item, salt, user_key, key_id, pair_key in jobs:
            record = item.record
            slow = crypto.derive_slow(record.message_id, salt, self.params)
            key = crypto.record_key(slow, user_key, pair_key)
            sealed.append(packets.SealedRecord(
                tag=slow.tag,
                masked_key_id=crypto.mask_key_id(key_id, slow),
                sealed=crypto.seal(key, slow, key_id, day, record.to_payload())))
        return sealed

    def _requeue(self, items: List[_Pending]) -> None:
        for item in items:
            item.attempts += 1
            if item.attempts >= MAX_ATTEMPTS or len(self._pending) >= MAX_PENDING:
                self.counters["dropped"] += 1
                continue
            self._pending.append(item)

    def _erased_since(self, generation: int, item: _Pending) -> bool:
        for gen, guild_id, user_id in self._erasures:
            if gen <= generation:
                continue
            if _matches(item.record, guild_id, user_id):
                return True
        return False

    # ------------------------------------------------------------------ #
    # Lookup
    # ------------------------------------------------------------------ #

    async def recover(self, guild_id: int, message_id: int, *,
                      before_ms: Optional[int] = None) -> Optional[MessageRecord]:
        """Latest known revision of a message (strictly before ``before_ms``
        when given, for an edit's "before"). ``None`` when not found, erased,
        expired or when anything fails."""
        if not self.enabled:
            return None
        try:
            found = await self._recover(guild_id, message_id, before_ms)
        except Exception as e:  # noqa: BLE001 - a log without content, never a crash
            logger.warning(f"[Vault] Lookup failed for {guild_id}/{message_id}: {e}")
            found = None
        self.counters["recovered" if found else "missed"] += 1
        return found

    async def recover_many(self, guild_id: int, message_ids: List[int],
                           limit: int = 100) -> Dict[int, MessageRecord]:
        ids = list(message_ids)[:limit]
        results = await asyncio.gather(*(self.recover(guild_id, mid) for mid in ids))
        return {mid: rec for mid, rec in zip(ids, results) if rec is not None}

    async def _recover(self, guild_id: int, message_id: int,
                       before_ms: Optional[int]) -> Optional[MessageRecord]:
        buffered = [r for r in self._buffered(message_id) if r.guild_id == guild_id
                    and (before_ms is None or r.locator_ms < before_ms)]
        if buffered:
            return replace(max(buffered, key=lambda r: r.locator_ms))

        created = snowflake_ms(message_id)
        latest = await self._edit_index_get(guild_id, message_id)
        target: Optional[int] = latest if latest else created
        tried = set()
        for _ in range(MAX_CHAIN):
            if target is None or target in tried:
                return None
            tried.add(target)
            record = await self._fetch_revision(guild_id, message_id, target)
            if record is None:
                if target != created:
                    target = created  # the edit's packet is gone: fall back to the original
                    continue
                return None
            if before_ms is None or record.locator_ms < before_ms:
                return record
            target = record.prev_ms
        return None

    async def _fetch_revision(self, guild_id: int, message_id: int,
                              locator_ms: int) -> Optional[MessageRecord]:
        day = ms_to_day(locator_ms)
        if await self.keys.day_key(day, create=False) is None:
            return None  # expired
        if await self.keys.guild_key(guild_id, create=False) is None:
            return None  # erased (or never stored)
        shard = guild_id % self.shards
        candidates = await self.store.scan(day, shard, locator_ms - 2_000, SCAN_LIMIT)
        best: Optional[MessageRecord] = None
        for stored in candidates:
            if stored.first_ms > locator_ms + SCAN_HORIZON_MS:
                break
            if not (stored.first_ms <= locator_ms <= stored.last_ms):
                continue
            packet = await self._load_packet(stored)
            if packet is None:
                continue
            slow = await self._slow(guild_id, message_id, day, packet.params, create=False)
            if slow is None:
                return None
            for sealed in packet.by_tag().get(slow.tag, []):
                record = await self._open(sealed, slow, guild_id, message_id, day)
                if record is None:
                    continue
                if record.locator_ms == locator_ms:
                    return record
                if record.locator_ms < locator_ms and (best is None
                                                       or record.locator_ms > best.locator_ms):
                    best = record
        return best

    async def _open(self, sealed: packets.SealedRecord, slow: crypto.SlowKey,
                    guild_id: int, message_id: int, day: date) -> Optional[MessageRecord]:
        key_id = crypto.mask_key_id(sealed.masked_key_id, slow)
        pair = await self.keys.pair_by_key_id(key_id)
        if pair is None:
            return None  # this user (on this server) was erased
        pair_guild, pseudo, pair_key = pair
        if pair_guild != guild_id:
            return None
        user_key = await self.keys.user_key(pseudo, create=False)
        if user_key is None:
            return None
        try:
            payload = crypto.open_sealed(crypto.record_key(slow, user_key, pair_key),
                                         slow, key_id, day, sealed.sealed)
            return MessageRecord.from_payload(payload, message_id=message_id, guild_id=guild_id)
        except (crypto.VaultCryptoError, RecordFormatError):
            return None

    async def _load_packet(self, stored: StoredPacket) -> Optional[packets.Packet]:
        cached = self._packet_cache.get(stored.ref)
        if cached is not None:
            self._packet_cache.move_to_end(stored.ref)
            return cached
        try:
            data = await stored.load()
            packet = packets.decode(data)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[Vault] Packet {stored.ref} unreadable: {e}")
            return None
        self._packet_cache[stored.ref] = packet
        self._packet_cache_bytes[stored.ref] = len(data)
        while (len(self._packet_cache) > PACKET_CACHE_ENTRIES
               or sum(self._packet_cache_bytes.values()) > PACKET_CACHE_BYTES):
            ref, _ = self._packet_cache.popitem(last=False)
            self._packet_cache_bytes.pop(ref, None)
            if not self._packet_cache:
                break
        return packet

    # ------------------------------------------------------------------ #
    # Erasure
    # ------------------------------------------------------------------ #

    async def erase(self, *, guild_id: Optional[int] = None, user_id: Optional[int] = None,
                    source: str, requested_by: Optional[int] = None,
                    block: bool = False, broadcast: bool = True) -> Dict[str, int]:
        """Make a scope's history unreadable, now.

        ``guild_id`` alone: a whole server. ``user_id`` alone: one user in
        every server. Both: one user in one server. ``block=True`` also stops
        any future collection for that scope.
        """
        if not self.enabled:
            raise VaultUnavailable("the message vault is not configured")
        if guild_id is None and user_id is None:
            raise ValueError("an erasure needs a server, a user or both")
        pseudo = self.master.pseudonym(user_id) if user_id is not None else None

        # 1. Memory first: nothing captured before this instant may still be
        #    written, even by a flush already under way.
        self._generation += 1
        self._erasures.append((self._generation, guild_id, user_id))
        del self._erasures[:-ERASURE_MEMORY]
        dropped = self._drop_buffered(guild_id, user_id)
        self._clear_caches()
        self._purge_discord_cache(guild_id, user_id)

        # 2. The keys.
        counts = await self.repo.erase_keys(guild_id=guild_id, pseudonym=pseudo,
                                            source=source, requested_by=requested_by)
        self._clear_caches()
        if block:
            entry = (guild_id or 0, pseudo or b"")
            await self.repo.add_vault_block(*entry)
            self._blocks.add(entry)
        counts["buffered"] = dropped
        self.counters["erasures"] += 1
        logger.info(f"[Vault] Erased scope guild={guild_id} user={'set' if user_id else None} "
                    f"source={source}: {counts}")
        if broadcast:
            await self._publish({"type": "invalidate", "guild_id": guild_id,
                                 "user_id": user_id})
        return counts

    async def unblock(self, *, guild_id: Optional[int] = None,
                      user_id: Optional[int] = None) -> bool:
        if not self.enabled:
            raise VaultUnavailable("the message vault is not configured")
        pseudo = self.master.pseudonym(user_id) if user_id is not None else b""
        entry = (guild_id or 0, pseudo)
        removed = await self.repo.remove_vault_block(*entry)
        self._blocks.discard(entry)
        await self._publish({"type": "blocks"})
        return removed

    def _drop_buffered(self, guild_id: Optional[int], user_id: Optional[int]) -> int:
        before = len(self._pending)
        self._pending = [p for p in self._pending if not _matches(p.record, guild_id, user_id)]
        # In-flight records are filtered by the generation check in the flush.
        return before - len(self._pending)

    def _clear_caches(self) -> None:
        self.keys.clear()
        self._slow_cache.clear()
        self._packet_cache.clear()
        self._packet_cache_bytes.clear()

    def _purge_discord_cache(self, guild_id: Optional[int], user_id: Optional[int]) -> None:
        """Drop matching messages from discord.py's own message cache too."""
        state = getattr(self.bot, "_connection", None)
        cache = getattr(state, "_messages", None)
        if cache is None:
            return
        try:
            keep = [m for m in cache
                    if not _matches_message(m, guild_id, user_id)]
            if len(keep) != len(cache):
                cache.clear()
                cache.extend(keep)
        except Exception as e:  # noqa: BLE001 - a private attribute: best effort
            logger.debug(f"[Vault] Could not purge the message cache: {e}")

    # ------------------------------------------------------------------ #
    # Redis Pub/Sub (moddy:vault)
    # ------------------------------------------------------------------ #

    async def _publish(self, data: dict) -> None:
        redis = self._redis_getter()
        if redis is None:
            return
        try:
            payload = dict(data, origin=self._origin)
            await redis.publish(PUBSUB_CHANNEL, json.dumps(payload, default=str))
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[Vault] Publish failed: {e}")

    async def handle_event(self, data: dict) -> None:
        """A ``moddy:vault`` message: an erasure asked by the backend, or
        another process telling this one to forget its caches."""
        if not self.enabled or not isinstance(data, dict):
            return
        if data.get("origin") == self._origin:
            return
        kind = data.get("type")
        guild_id = _int_or_none(data.get("guild_id"))
        user_id = _int_or_none(data.get("user_id"))
        if kind == "erase":
            if guild_id is None and user_id is None:
                logger.warning("[Vault] Erase event without scope ignored")
                return
            await self.erase(guild_id=guild_id, user_id=user_id,
                             source=str(data.get("source") or "backend")[:40],
                             requested_by=_int_or_none(data.get("requested_by")),
                             block=bool(data.get("block")))
        elif kind == "invalidate":
            self._generation += 1
            self._erasures.append((self._generation, guild_id, user_id))
            self._drop_buffered(guild_id, user_id)
            self._clear_caches()
            self._purge_discord_cache(guild_id, user_id)
        elif kind == "blocks":
            await self.reload_blocks()

    # ------------------------------------------------------------------ #
    # Retention
    # ------------------------------------------------------------------ #

    def cutoff(self) -> date:
        """First day still kept."""
        return self._today() - timedelta(days=self.retention_days - 1)

    async def purge_expired(self) -> Dict[str, int]:
        if not self.enabled:
            return {"days": 0, "channels": 0}
        cutoff = self.cutoff()
        days = await self.repo.delete_day_keys_before(cutoff)
        if days:
            self._clear_caches()
        channels = await self.store.drop_days_before(cutoff)
        if days or channels:
            logger.info(f"[Vault] Retention: {len(days)} day key(s), {channels} channel(s) "
                        f"before {cutoff}")
        return {"days": len(days), "channels": channels}

    # ------------------------------------------------------------------ #
    # Status
    # ------------------------------------------------------------------ #

    def status(self) -> Dict[str, Any]:
        return {
            "enabled": self.enabled,
            "pending": len(self._pending),
            "retention_days": self.retention_days,
            "shards": self.shards,
            "flush_seconds": self.flush_seconds,
            "scrypt_log_n": self.params.log_n,
            "blocks": len(self._blocks),
            **self.counters,
        }


def _matches(record: MessageRecord, guild_id: Optional[int], user_id: Optional[int]) -> bool:
    if guild_id is not None and record.guild_id != guild_id:
        return False
    if user_id is not None and record.author_id != user_id:
        return False
    return True


def _matches_message(message, guild_id: Optional[int], user_id: Optional[int]) -> bool:
    if guild_id is not None and getattr(message.guild, "id", None) != guild_id:
        return False
    if user_id is not None and getattr(message.author, "id", None) != user_id:
        return False
    return True


def _int_or_none(value) -> Optional[int]:
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None
