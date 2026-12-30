"""The API every log listener uses.

A listener never touches the configuration, the webhooks or the queues. It
asks the service to *open* an entry for an event — which returns ``None``
immediately when the server does not log that event, when the channel is
muted or when the actor is on the ignore list — fills the entry in, and
submits it:

.. code-block:: python

    entry = await service.open(member.guild, "user_join", subject=member)
    if entry is None:
        return
    entry.line("account_created", fmt_time(member.created_at))
    entry.line("member_count", fmt_number(member.guild.member_count))
    await service.submit(member.guild, entry)

That early ``None`` is what keeps the module cheap: on a server that logs
nothing, every listener costs one dict lookup.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Dict, Iterable, List, Optional, Tuple

import discord

from core.managemigration.guard import is_importing
from core.serverlogs import registry
from core.serverlogs.audit import AuditCache, target_matcher
from core.serverlogs.dispatcher import LogDispatcher
from core.serverlogs.renderer import LogEntry

logger = logging.getLogger('moddy.serverlogs.service')

MODULE_ID = "logs"

#: How long a mergeable event waits for its siblings before being delivered.
#: The events of one act come from different sources (a Moddy case, a gateway
#: event, an audit entry) and arrive within milliseconds of each other, but in
#: no guaranteed order — so the first one to arrive waits for the others.
MERGE_WINDOW = 3.0

#: How long the gateway's own delete events stay muted for messages a Moddy
#: command is deleting (and logging itself). They arrive within seconds.
MUTE_SECONDS = 300.0

#: How long the per-member events of a mass action stay muted after its last
#: sign of life.
BULK_MUTE_SECONDS = 60.0


class LogService:
    """Configuration lookup + rendering context + delivery, in one object."""

    def __init__(self, bot):
        self.bot = bot
        self.dispatcher = LogDispatcher(bot)
        self.audit = AuditCache()
        # (guild_id, family, subject_id) -> entries waiting to be merged.
        self._merging: Dict[Tuple[int, str, int], List[LogEntry]] = {}
        self._merge_tasks: Dict[Tuple[int, str, int], asyncio.Task] = {}
        # message_id -> monotonic expiry, see :meth:`mute_deletions`.
        self._muted: Dict[int, float] = {}
        # (guild_id, kind, role_id) -> monotonic expiry, see :meth:`mute_bulk`.
        self._bulk: Dict[Tuple[int, str, Optional[int]], float] = {}

    # ------------------------------------------------------------------ #
    # Configuration
    # ------------------------------------------------------------------ #

    @property
    def surveillance(self):
        """``bot.surveillance`` (docs/features/SURVEILLANCE.md), or ``None``."""
        service = getattr(self.bot, "surveillance", None)
        return service if getattr(type(service), "IS_SURVEILLANCE", False) is True else None

    async def module(self, guild: Optional[discord.Guild]):
        """The guild's :class:`~modules.logs.LogsModule`, or ``None``."""
        if guild is None or not getattr(self.bot, "module_manager", None):
            return None
        try:
            module = await self.bot.module_manager.get_module_instance(guild.id, MODULE_ID)
        except Exception as e:
            logger.debug(f"[Logs] Could not load the logs module for {guild.id}: {e}")
            return None
        if module is None or not module.enabled:
            return None
        return module

    async def is_log_post(self, thread: discord.Thread) -> bool:
        """True for a forum post the logs themselves are written in.

        Its creation, archiving and reopening are Moddy's own housekeeping:
        logging them would reopen the "Threads" post each time Discord
        archives it, forever.
        """
        module = await self.module(thread.guild)
        return module is not None and module.is_log_post(thread)

    async def locale_for(self, guild: discord.Guild) -> str:
        """Language of the log messages: the server language.

        The logs used to carry their own ``locale`` setting; there is now one
        per server, set in ``/config`` -> Server settings. See
        ``utils/guild_language.py``.
        """
        from utils.guild_language import guild_locale
        return await guild_locale(self.bot, guild)

    # ------------------------------------------------------------------ #
    # Deletions a command logs itself
    # ------------------------------------------------------------------ #

    def mute_deletions(self, message_ids: Iterable[int]) -> None:
        """Ignore the delete events of these messages (``/clear`` writes one
        complete entry for them instead of one per gateway event)."""
        now = time.monotonic()
        self._muted = {i: end for i, end in self._muted.items() if end > now}
        self._muted.update((i, now + MUTE_SECONDS) for i in message_ids)

    def unmute_deletions(self, message_ids: Iterable[int]) -> None:
        for message_id in message_ids:
            self._muted.pop(message_id, None)

    def is_muted(self, message_id: int) -> bool:
        return self._muted.get(message_id, 0.0) > time.monotonic()

    def mute_bulk(self, guild_id: int, kind: str, role_id: Optional[int] = None) -> None:
        """A mass action is running (docs/features/MASS_ACTIONS.md): it writes one
        entry at the end, not one per member. Renewed by the action while it
        runs; expires by itself, late events included."""
        now = time.monotonic()
        self._bulk = {key: end for key, end in self._bulk.items() if end > now}
        self._bulk[(guild_id, kind, role_id)] = now + BULK_MUTE_SECONDS

    def is_bulk_muted(self, guild_id: int, kind: str, role_id: Optional[int] = None) -> bool:
        return self._bulk.get((guild_id, kind, role_id), 0.0) > time.monotonic()

    # ------------------------------------------------------------------ #
    # Entry lifecycle
    # ------------------------------------------------------------------ #

    async def open(self, guild: Optional[discord.Guild], event: str, *,
                   channel: Optional[discord.abc.GuildChannel] = None,
                   subject: Optional[discord.abc.User] = None,
                   actor: Optional[discord.abc.User] = None) -> Optional[LogEntry]:
        """Start a log entry, or ``None`` when this event must not be logged.

        ``channel`` and ``subject``/``actor`` are checked against the
        server-wide ignore lists here, so no listener has to remember to.
        """
        # What an import from Manage changes is not the server's activity.
        if guild is not None and is_importing(guild.id):
            return None
        module = await self.module(guild)
        logged = module is not None and module.is_event_logged(event) and not (
            (channel is not None and module.is_ignored_channel(channel))
            or any(u is not None and module.is_ignored_actor(u) for u in (subject, actor)))
        # A forum surveillance relays what the logs do not say, ignore lists
        # included (they are the logs' own setting).
        surveillance = self.surveillance
        watched = (guild is not None and surveillance is not None
                   and surveillance.wants(guild.id, event)
                   and not surveillance.is_surveillance_channel(guild.id, channel))
        if not logged and not watched:
            return None

        entry = LogEntry(event, await self.locale_for(guild))
        entry.logged = logged
        entry.involves(getattr(subject, "id", None), getattr(actor, "id", None))
        if subject is not None:
            entry.subject(subject)
        return entry

    async def submit(self, guild: discord.Guild, entry: Optional[LogEntry]) -> None:
        """Render and queue the entry for every channel bound to its event.

        An event that belongs to a *merge family* (a mute is a case, a
        timeout and a mirrored timeout — see ``registry.merge_family``) is
        held for :data:`MERGE_WINDOW` instead, so the act is delivered as one
        log rather than three. Everything else goes out immediately.
        """
        if entry is None or entry.is_empty:
            return
        module = await self.module(guild)
        if module is None and self.surveillance is None:
            return
        if entry.subject_id is not None:
            entry.involves(entry.subject_id)

        family = registry.merge_family(entry.event)
        # An unlogged entry only exists for a surveillance: its duplicates are
        # folded whatever the logs say.
        merge = (getattr(module, "merge_duplicates", False) if entry.logged else True)
        if merge and family is not None and entry.subject_id is not None:
            self._hold(guild, entry, family[0])
            return

        await self._deliver(guild, module, entry, self._destinations(module, entry))

    @staticmethod
    def _destinations(module, entry: LogEntry):
        if module is None or not entry.logged:
            return []
        return module.destinations_for(entry.event)

    async def _deliver(self, guild, module, entry: LogEntry, destinations) -> None:
        """Relay to the surveillance posts, then write the server log."""
        ping = None
        surveillance = self.surveillance
        if surveillance is not None:
            try:
                ping = await surveillance.deliver(self, guild, entry, destinations)
            except Exception as e:  # noqa: BLE001 - never costs the server its log
                logger.warning(f"[Logs] Surveillance delivery failed: {e}", exc_info=True)
        self._dispatch(module, entry, destinations, ping=ping)

    def _dispatch(self, module, entry: LogEntry, destinations, *,
                  ping: Optional[str] = None) -> None:
        """Render once and queue the result for each destination."""
        if not destinations:
            return
        # One counter per *entry*, not per destination: a server sending the
        # same event to three channels logged one thing (see docs/infra/STATS.md).
        stats = getattr(self.bot, "stats", None)
        if stats is not None:
            stats.incr("log.dispatched", guild_id=getattr(module, "guild_id", None),
                       dims={"category": entry.event.split(".", 1)[0]})
        if not module.attach_transcripts:
            entry.files.clear()

        embed = entry.to_embed()
        for index, destination in enumerate(destinations):
            # discord.File objects are single-use streams; re-read them for
            # every destination so a fan-out doesn't send empty attachments.
            files = entry.files if index == 0 else _clone_files(entry.files)
            if ping and index == 0:  # one ping per act, not one per channel
                self.dispatcher.enqueue(destination, embed, files, ping=ping)
            else:
                self.dispatcher.enqueue(destination, embed, files)

    # ------------------------------------------------------------------ #
    # Merging one act told several times
    # ------------------------------------------------------------------ #

    def _hold(self, guild: discord.Guild, entry: LogEntry, family: str) -> None:
        """Park an entry until its siblings have had their chance to arrive."""
        key = (guild.id, family, entry.subject_id)
        self._merging.setdefault(key, []).append(entry)
        if key not in self._merge_tasks:
            self._merge_tasks[key] = asyncio.create_task(
                self._flush_later(guild, key), name=f"moddy-logs-merge-{guild.id}")

    async def _flush_later(self, guild: discord.Guild, key) -> None:
        try:
            await asyncio.sleep(MERGE_WINDOW)
            await self.flush(guild, key)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"[Logs] Merge flush failed for {key}: {e}", exc_info=True)
            self._merging.pop(key, None)
        finally:
            self._merge_tasks.pop(key, None)

    async def flush(self, guild: discord.Guild, key) -> None:
        """Deliver a merged group: the richest entry, enriched by the others.

        Merging happens **per channel** (per post in a forum). The winner
        absorbs a sibling only where both would have landed in the same place;
        a sibling routed somewhere the winner does not go is still delivered there, on its
        own. A server that already splits its categories across channels
        therefore loses nothing by turning merging on.
        """
        entries = self._merging.pop(key, [])
        if not entries:
            return
        module = await self.module(guild)

        # Highest priority first; ties keep their arrival order, so the entry
        # that opened the group wins.
        entries.sort(key=lambda item: -_priority(item.event))
        winner, siblings = entries[0], entries[1:]
        winner_destinations = self._destinations(module, winner)

        for sibling in siblings:
            destinations = self._destinations(module, sibling)
            elsewhere = [d for d in destinations if d not in winner_destinations]
            if elsewhere:
                await self._deliver(guild, module, sibling, elsewhere)
            if not destinations or len(elsewhere) != len(destinations):
                # They share at least one destination: that is the duplicate the
                # reader complained about.
                winner.absorb(sibling)

        await self._deliver(guild, module, winner, winner_destinations)

    # ------------------------------------------------------------------ #
    # Audit log
    # ------------------------------------------------------------------ #

    async def executor(self, guild: discord.Guild, action: discord.AuditLogAction,
                       target_id: Optional[int] = None, *, wait: float = 2.0,
                       extra=None) -> Tuple[Optional[discord.abc.User], Optional[str]]:
        """``(who, reason)`` for an action, from the audit-log cache."""
        if guild is None:
            return None, None
        # Without View Audit Log no entry ever reaches the gateway: do not make
        # every event wait for one that cannot come. The log is simply written
        # without its "who".
        me = getattr(guild, "me", None)
        if me is not None and not me.guild_permissions.view_audit_log:
            return None, None
        entry = await self.audit.wait_for(
            guild.id, target_matcher(action, target_id, extra), timeout=wait)
        if entry is None:
            return None, None
        return entry.user, entry.reason

    async def close(self) -> None:
        for task in self._merge_tasks.values():
            task.cancel()
        self._merge_tasks.clear()
        self._merging.clear()
        await self.dispatcher.close()


def _priority(event: str) -> int:
    """How much context an event carries — the merge winner is the richest."""
    family = registry.merge_family(event)
    return family[1] if family else 0


def _clone_files(files):
    """Duplicate in-memory files so each destination gets its own stream."""
    import io

    clones = []
    for file in files:
        try:
            file.fp.seek(0)
            data = file.fp.read()
            file.fp.seek(0)
            clones.append(discord.File(io.BytesIO(data), filename=file.filename))
        except Exception:
            continue
    return clones
