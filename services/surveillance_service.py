"""The surveillance lifecycle and what it delivers (``bot.surveillance``).

Running surveillances are kept in memory (the bot is the only writer of the
table), so a server that watches nobody costs one dictionary lookup per log.
See docs/features/SURVEILLANCE.md.
"""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from typing import Any, Dict, Iterable, List, Optional, Set

import discord

from core.surveillance import config as core
from core.surveillance import events

logger = logging.getLogger("moddy.services.surveillance")

MODULE_ID = "surveillance"
#: Role entries said by ``user_roles_update`` already: not repeated in a post.
_DUPLICATE_EVENTS = frozenset({"user_roles_add", "user_roles_remove"})
#: Message authors remembered to attribute the deletion of an uncached message.
AUTHORS_KEPT = 5000
AUTO_ARCHIVE_MINUTES = 10080
STATUS_TAGS = ("active", "paused", "ended")


class SurveillanceError(Exception):
    """A refusal: ``code`` is a key under ``modules.surveillance.errors``."""

    def __init__(self, code: str, **values):
        super().__init__(code)
        self.code, self.values = code, values


class SurveillanceService:

    #: What the logs check before asking (a test double is not a service).
    IS_SURVEILLANCE = True

    def __init__(self, bot):
        self.bot = bot
        #: guild id -> target id -> running row
        self._running: Dict[int, Dict[int, Dict[str, Any]]] = {}
        self._loaded = False
        self._lock = asyncio.Lock()
        self._authors: "OrderedDict[int, int]" = OrderedDict()

    # ------------------------------------------------------------------ #
    # State
    # ------------------------------------------------------------------ #

    async def load(self) -> None:
        """Read every running surveillance (startup, and after a failed start)."""
        rows = await self.bot.db.list_all_running_surveillances()
        running: Dict[int, Dict[int, Dict[str, Any]]] = {}
        for row in rows:
            running.setdefault(row["guild_id"], {})[row["target_id"]] = row
        self._running = running
        self._loaded = True

    async def ensure_loaded(self) -> None:
        if self._loaded or getattr(self.bot, "db", None) is None:
            return
        async with self._lock:
            if not self._loaded:
                await self.load()

    def _cache(self, row: Dict[str, Any]) -> None:
        guild = self._running.setdefault(row["guild_id"], {})
        if row["status"] in ("active", "paused"):
            guild[row["target_id"]] = row
        else:
            guild.pop(row["target_id"], None)
        if not guild:
            self._running.pop(row["guild_id"], None)

    def watched(self, guild_id: int, user_id: int) -> Optional[Dict[str, Any]]:
        """The active (not paused) surveillance of a member, or ``None``."""
        row = self._running.get(guild_id, {}).get(user_id)
        return row if row and row["status"] == "active" else None

    def running(self, guild_id: int, user_id: int) -> Optional[Dict[str, Any]]:
        """The running (active or paused) surveillance of a member, or ``None``."""
        return self._running.get(guild_id, {}).get(user_id)

    def wants(self, guild_id: int, event: str) -> bool:
        """True when a forum surveillance of this server relays this event —
        the logs then build it even if the server does not log it."""
        action = events.action_of(event)
        return action is not None and any(
            row["status"] == "active" and row["mode"] == core.MODE_FORUM
            and action in row["actions"]
            for row in self._running.get(guild_id, {}).values())

    async def module(self, guild_id: int):
        manager = getattr(self.bot, "module_manager", None)
        if manager is None:
            return None
        module = await manager.get_module_instance(guild_id, MODULE_ID)
        return module if module is not None and module.enabled else None

    def is_surveillance_channel(self, guild_id: int, channel: Any) -> bool:
        """True inside a surveillance forum: what happens there is never relayed."""
        parent = getattr(channel, "parent_id", None) or getattr(channel, "id", None)
        return any(row.get("forum_id") == parent
                   for row in self._running.get(guild_id, {}).values())

    def remember_author(self, message_id: int, author_id: int) -> None:
        self._authors[message_id] = author_id
        while len(self._authors) > AUTHORS_KEPT:
            self._authors.popitem(last=False)

    def author_of(self, message_id: int) -> Optional[int]:
        return self._authors.get(message_id)

    # ------------------------------------------------------------------ #
    # Delivery
    # ------------------------------------------------------------------ #

    def matching(self, guild_id: int, involved: Iterable[int],
                 names: Iterable[str]) -> List[Dict[str, Any]]:
        """Active surveillances an entry concerns."""
        actions = {events.action_of(name) for name in names} - {None}
        rows = []
        for user_id in set(involved):
            row = self.watched(guild_id, user_id)
            if row and actions & set(row["actions"]):
                rows.append(row)
        return rows

    @staticmethod
    def ping_roles(guild, settings) -> List[Any]:
        """The configured roles that still exist."""
        return [role for role in map(guild.get_role, settings["ping_role_ids"]) if role]

    async def deliver(self, service, guild: discord.Guild, entry, destinations) -> Optional[str]:
        """Relay an entry to the forum posts it concerns, and return the ping
        to put on the server log (ping mode), ``None`` for no ping.

        ``service`` is the log service (its dispatcher sends), ``destinations``
        where the server logs write this entry (empty: nowhere).
        """
        if not self._running.get(guild.id):
            return None
        names = entry.events
        rows = self.matching(guild.id, entry.involved, names)
        if not rows:
            return None
        module = await self.module(guild.id)
        if module is None:
            return None
        mention = " ".join(r.mention for r in self.ping_roles(guild, module.settings)) or None

        ping = None
        for row in rows:
            if row["mode"] == core.MODE_PING:
                if destinations and mention:
                    ping = f"{mention} <@{row['target_id']}>"
                continue
            if names <= _DUPLICATE_EVENTS:
                continue
            try:
                thread = await self.post_of(guild, row, module)
                if thread is None:
                    continue
                files = [] if "message_bulk_delete" in names else entry.files_copy()
                service.dispatcher.enqueue(
                    thread, entry.to_embed(), files,
                    ping=mention if row["ping"] else None)
            except Exception as e:  # noqa: BLE001 - one post never costs the others
                logger.warning(f"[Surveillance] Could not relay to #{row['id']}: {e}")
        return ping

    async def post_of(self, guild: discord.Guild, row: Dict[str, Any], module
                      ) -> Optional[discord.Thread]:
        """The forum post of a surveillance, recreated when someone deleted it."""
        forum = guild.get_channel(row["forum_id"] or 0)
        if not isinstance(forum, discord.ForumChannel):
            return None
        thread_id = row.get("thread_id")
        if thread_id:
            thread = guild.get_thread(thread_id)
            if thread is not None:
                return thread
            try:
                return await guild.fetch_channel(thread_id)
            except discord.NotFound:
                pass
            except discord.HTTPException:
                return None
        thread = await self._create_post(guild, forum, row)
        if thread is not None:
            row["thread_id"] = thread.id
            await self.bot.db.set_surveillance_thread(row["id"], thread.id)
        return thread

    # ------------------------------------------------------------------ #
    # Forum post
    # ------------------------------------------------------------------ #

    async def _create_post(self, guild, forum, row) -> Optional[discord.Thread]:
        from utils.guild_language import guild_locale
        from utils.surveillance_views import opening_card

        locale = await guild_locale(self.bot, guild)
        member = guild.get_member(row["target_id"])
        name = f"{member.display_name if member else row['target_id']} · {row['target_id']}"
        options = {}
        tag = await self._tag(forum, "active", locale)
        if tag is not None:
            options["applied_tags"] = [tag]
        elif forum.flags.require_tag and forum.available_tags:
            options["applied_tags"] = forum.available_tags[:1]
        try:
            created = await forum.create_thread(
                name=name[:100], view=opening_card(row, member, locale),
                auto_archive_duration=AUTO_ARCHIVE_MINUTES,
                allowed_mentions=discord.AllowedMentions.none(),
                reason="Moddy surveillance", **options)
        except discord.HTTPException as e:
            logger.info(f"[Surveillance] Could not create a post in {forum.id}: {e}")
            return None
        return created.thread

    async def _tag(self, forum, status: str, locale: str):
        """The status tag of the forum, created when Moddy may (best effort)."""
        from utils.i18n import t

        name = t(f"modules.surveillance.tags.{status}", locale=locale)[:20]
        for tag in forum.available_tags:
            if tag.name.casefold() == name.casefold():
                return tag
        me = forum.guild.me
        if len(forum.available_tags) >= 20 or me is None \
                or not forum.permissions_for(me).manage_channels:
            return None
        try:
            return await forum.create_tag(name=name, reason="Moddy surveillance")
        except discord.HTTPException as e:
            logger.info(f"[Surveillance] Could not create a tag in {forum.id}: {e}")
            return None

    async def _announce(self, guild, row, status: str, actor_id: Optional[int]) -> None:
        """Say the new status in the post and move its tag. Never raises."""
        if row["mode"] != core.MODE_FORUM or not row.get("thread_id"):
            return
        from utils.guild_language import guild_locale
        from utils.surveillance_views import status_card

        try:
            thread = (guild.get_thread(row["thread_id"])
                      or await guild.fetch_channel(row["thread_id"]))
            locale = await guild_locale(self.bot, guild)
            await thread.send(view=status_card(status, actor_id, locale),
                              allowed_mentions=discord.AllowedMentions.none())
            tag_status = "active" if status == "resumed" else status
            forum = thread.parent
            tag = await self._tag(forum, tag_status, locale) if forum else None
            if tag is not None:
                ours = {t_.casefold() for t_ in await self._tag_names(locale)}
                keep = [t_ for t_ in thread.applied_tags if t_.name.casefold() not in ours]
                await thread.edit(applied_tags=(keep + [tag])[:5])
        except discord.HTTPException as e:
            logger.info(f"[Surveillance] Could not update the post of #{row['id']}: {e}")

    async def _tag_names(self, locale: str) -> List[str]:
        from utils.i18n import t
        return [t(f"modules.surveillance.tags.{s}", locale=locale)[:20] for s in STATUS_TAGS]

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #

    def logs_that_ping(self, logs_module, actions: Iterable[str]) -> bool:
        """Whether the server logs write at least one event of these actions."""
        if logs_module is None or not logs_module.enabled:
            return False
        wanted = set(actions)
        from core.serverlogs import registry
        return any(
            events.action_of(spec.event) in wanted and logs_module.is_event_logged(spec.event)
            for spec in registry.EVENTS.values())

    async def logs_module(self, guild_id: int):
        module = await self.bot.module_manager.get_module_instance(guild_id, "logs")
        return module if module is not None and module.enabled else None

    async def start(self, guild: discord.Guild, row: Dict[str, Any], *, mode: str,
                    ping: bool, actions: List[str], actor) -> Dict[str, Any]:
        """Turn a draft into a running surveillance. Raises :class:`SurveillanceError`."""
        await self.ensure_loaded()
        module = await self.module(guild.id)
        if module is None:
            raise SurveillanceError("module_off")
        settings = module.settings
        target_id = row["target_id"]
        if target_id in self._running.get(guild.id, {}):
            raise SurveillanceError("already_watched")
        if len(self._running.get(guild.id, {})) >= core.MAX_ACTIVE:
            raise SurveillanceError("too_many", max=core.MAX_ACTIVE)
        actions = events.clean_actions(actions, mode)
        if not actions:
            raise SurveillanceError("no_action")
        if (mode == core.MODE_PING or ping) and not self.ping_roles(guild, settings):
            raise SurveillanceError("no_ping_role")
        forum = None
        if mode == core.MODE_PING:
            if not self.logs_that_ping(await self.logs_module(guild.id), actions):
                raise SurveillanceError("logs_needed")
            ping = True
        else:
            forum = guild.get_channel(settings["forum_channel_id"] or 0)
            if not isinstance(forum, discord.ForumChannel):
                raise SurveillanceError("no_forum")

        try:
            started = await self.bot.db.start_surveillance(
                row["id"], mode=mode, ping=ping, actions=actions,
                forum_id=forum.id if forum else None, thread_id=None)
        except Exception as e:
            if type(e).__name__ == "UniqueViolationError":
                raise SurveillanceError("already_watched") from e
            raise
        if started is None:
            raise SurveillanceError("expired")
        if forum is not None:
            thread = await self._create_post(guild, forum, started)
            if thread is None:
                await self.bot.db.delete_surveillance(started["id"])
                raise SurveillanceError("post_failed", channel=forum.id)
            started["thread_id"] = thread.id
            await self.bot.db.set_surveillance_thread(started["id"], thread.id)
        self._cache(started)
        await self._log(guild, "surveillance_open", started, actor)
        return started

    async def set_paused(self, guild: discord.Guild, target_id: int, paused: bool,
                         actor) -> Dict[str, Any]:
        await self.ensure_loaded()
        row = self._running.get(guild.id, {}).get(target_id)
        if row is None:
            raise SurveillanceError("not_watched")
        updated = await self.bot.db.set_surveillance_paused(row["id"], paused)
        if updated is None:
            raise SurveillanceError("already_paused" if paused else "not_paused")
        self._cache(updated)
        await self._announce(guild, updated, "paused" if paused else "resumed", actor.id)
        await self._log(guild, "surveillance_pause" if paused else "surveillance_resume",
                        updated, actor)
        return updated

    async def end(self, guild: discord.Guild, target_id: int, actor=None) -> Dict[str, Any]:
        """End a surveillance (``actor`` None: it reached its end by itself)."""
        await self.ensure_loaded()
        row = self._running.get(guild.id, {}).get(target_id)
        if row is None:
            raise SurveillanceError("not_watched")
        return await self._end_row(guild, row, actor)

    async def _end_row(self, guild, row, actor) -> Dict[str, Any]:
        module = None
        try:
            module = await self.bot.module_manager.get_module_instance(row["guild_id"], MODULE_ID)
        except Exception:  # noqa: BLE001 - the default retention then applies
            logger.debug("surveillance config unreadable", exc_info=True)
        retention = (module.settings if module else core.default_config())["retention_days"]
        ended = await self.bot.db.end_surveillance(
            row["id"], ended_by=getattr(actor, "id", None), retention_days=retention)
        if ended is None:
            raise SurveillanceError("not_watched")
        self._cache(ended)
        if guild is not None:
            await self._announce(guild, ended, "ended", getattr(actor, "id", None))
            await self._log(guild, "surveillance_end", ended, actor)
        return ended

    async def end_all(self, guild_id: int) -> None:
        await self.ensure_loaded()
        guild = self.bot.get_guild(guild_id)
        for row in list(self._running.get(guild_id, {}).values()):
            try:
                await self._end_row(guild, row, None)
            except SurveillanceError:
                pass

    async def sweep(self) -> None:
        """End the expired surveillances and purge the ones past their retention."""
        await self.ensure_loaded()
        for row in await self.bot.db.list_expired_surveillances():
            try:
                await self._end_row(self.bot.get_guild(row["guild_id"]), row, None)
            except Exception as e:  # noqa: BLE001 - the next row still runs
                logger.warning(f"[Surveillance] Could not end #{row['id']}: {e}")
        for row in await self.bot.db.list_purgeable_surveillances():
            try:
                await self._purge(row)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[Surveillance] Could not purge #{row['id']}: {e}")
        await self.bot.db.delete_stale_surveillance_drafts()

    async def _purge(self, row: Dict[str, Any]) -> None:
        """Delete the forum post, then the row. The row stays while the post
        cannot be deleted, so the purge is tried again."""
        guild = self.bot.get_guild(row["guild_id"])
        if guild is not None and row.get("thread_id"):
            try:
                thread = (guild.get_thread(row["thread_id"])
                          or await guild.fetch_channel(row["thread_id"]))
                await thread.delete(reason="Moddy surveillance: retention passed")
            except discord.NotFound:
                pass
            except discord.Forbidden:
                logger.info(f"[Surveillance] Missing Manage Threads to purge #{row['id']}")
                return
        await self.bot.db.delete_surveillance(row["id"])

    async def _log(self, guild, event: str, row, actor) -> None:
        """Opening, pause and end appear in the server logs."""
        cog = self.bot.get_cog("ServerLogs")
        if cog is None:
            return
        try:
            from core.serverlogs.renderer import escape, fmt_time

            entry = await cog.service.open(guild, event, actor=actor)
            if entry is None:
                return
            entry.line("user", f"<@{row['target_id']}>")
            entry.line("id", f"`{row['target_id']}`")
            if event == "surveillance_open":
                entry.line("reason", escape(row["reason"]))
                entry.line("end_time", fmt_time(row["ends_at"]))
            if actor is not None:
                entry.line("moderator", f"<@{actor.id}>")
                entry.actor(actor)
            await cog.service.submit(guild, entry)
        except Exception as e:  # noqa: BLE001 - a log never breaks the action
            logger.debug(f"[Surveillance] Could not log {event}: {e}")
