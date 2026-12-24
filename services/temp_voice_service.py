"""Temporary voice channels — the Discord side.

A member joins a *creator* channel; the bot creates a voice channel named after
them, moves them in, and posts a control panel in the channel's own text chat.
The channel is deleted once it has been empty long enough. Everything that
touches Discord lives here; the rules (names, overwrites, who may do what, when
a channel is due) are the pure functions in ``core/tempvoice/``, and the database
half is ``db/repositories/temp_voice.py``.

Three properties the rest of the code relies on:

**The database is the registry.** A channel is "temporary" because it has a row,
nothing else. ``_active`` mirrors the ids in memory only so that the voice
event hot path (every join and leave of every server) answers without a query.

**Nothing waits in memory.** An empty channel is a row with ``empty_since``; a
sweeper reads it. So a restart loses no deletion, and ``reconcile()`` at boot
only has to look at what Discord says now.

**Every refusal is a :class:`TempVoiceError`** carrying an i18n key. The views
turn it into a card in the clicker's language; nothing here ever words a
message for a person, except the invitation DM and the panel, which are written
in the server's language.

See docs/features/TEMP_VOICE.md.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Deque, Dict, Iterable, List, Optional, Set, Tuple

import discord

from core.tempvoice import rules, template
from core.tempvoice.config import MODULE_ID, action_enabled
from utils.background import spawn
from utils.members import get_or_fetch_member

logger = logging.getLogger("moddy.temp_voice")

#: Two creations by one member within this many seconds count as one.
CREATION_COOLDOWN = 3.0
#: Panel refreshes caused by people coming and going are merged over this window.
REFRESH_DEBOUNCE = 3.0
#: Discord allows two renames per channel per ten minutes; a third would block
#: the bot's request queue for minutes, so it is refused up front instead.
RENAME_WINDOW = 600.0
RENAME_BUDGET = 2
#: A member the owner turned away cannot ask again for this long.
REFUSAL_COOLDOWN = 30.0
LOG_RETENTION_DAYS = 30
#: How often the sweeper looks for empty channels that are due.
SWEEP_SECONDS = 15

#: Which log switch each action belongs to (``log_<group>`` in the config).
LOG_GROUP = {
    "created": "lifecycle", "deleted": "lifecycle", "emptied": "lifecycle",
    "renamed": "settings", "limit": "settings", "locked": "settings",
    "unlocked": "settings", "hidden": "settings", "shown": "settings",
    "feature": "settings", "waiting_open": "settings", "waiting_close": "settings",
    "invited": "members", "access_removed": "members", "kicked": "members",
    "blocked": "members", "unblocked": "members", "transferred": "members",
    "claimed": "members", "waiting_accepted": "members", "waiting_denied": "members",
}


class TempVoiceError(Exception):
    """A refusal a person should read. ``key`` is an i18n key under
    ``modules.temp_voice.errors``; ``vars`` fills its placeholders."""

    def __init__(self, key: str, **vars: Any):
        super().__init__(key)
        self.key = key
        self.vars = vars


def _overwrite(spec: rules.Overwrite) -> discord.PermissionOverwrite:
    kwargs = {name: True for name in spec.allow}
    kwargs.update({name: False for name in spec.deny})
    return discord.PermissionOverwrite(**kwargs)


def _now() -> float:
    return time.time()


class TempVoiceService:
    """Lifecycle of every temporary voice channel (``bot.temp_voice``)."""

    def __init__(self, bot):
        self.bot = bot
        #: ids of live temporary channels / of their waiting rooms (-> main id)
        self._active: Set[int] = set()
        self._waiting: Dict[int, int] = {}
        #: creator channel id -> guild id, kept by the module on every (re)load
        self._creators: Dict[int, int] = {}
        #: guild id -> its moderator roles, to spot a change of configuration
        self._moderators: Dict[int, Tuple[int, ...]] = {}
        self._locks: Dict[int, asyncio.Lock] = {}
        self._creating: Set[Tuple[int, int]] = set()
        self._last_creation: Dict[Tuple[int, int], float] = {}
        self._refreshing: Dict[int, asyncio.Task] = {}
        self._renames: Dict[int, Deque[float]] = {}
        #: (main channel, member) -> id of the request card in the channel chat
        self._requests: Dict[Tuple[int, int], int] = {}
        self._refused_until: Dict[Tuple[int, int], float] = {}
        self._resolving: Set[Tuple[int, int]] = set()
        self._warned_missing: Dict[int, float] = {}
        self._last_prune = 0.0

    # ------------------------------------------------------------------ #
    # Registry (in memory mirror of the database)
    # ------------------------------------------------------------------ #

    @property
    def db(self):
        return self.bot.db

    def is_temp(self, channel_id: Optional[int]) -> bool:
        return channel_id in self._active

    def is_waiting(self, channel_id: Optional[int]) -> bool:
        return channel_id in self._waiting

    def set_creators(self, guild_id: int, channel_ids: Iterable[int]) -> None:
        """Replace the creator channels of one guild (called by the module)."""
        self._creators = {c: g for c, g in self._creators.items() if g != guild_id}
        for cid in channel_ids:
            self._creators[int(cid)] = guild_id

    def set_moderators(self, guild_id: int, role_ids: Iterable[int]) -> None:
        """Remember one guild's moderator roles (called by the module). When they
        changed, the channels that already exist follow in the background."""
        new = tuple(int(r) for r in role_ids)
        old = self._moderators.get(guild_id)
        self._moderators[guild_id] = new
        if old is not None and set(old) != set(new):
            spawn(self.sync_moderators(guild_id, removed=set(old) - set(new)),
                  name=f"temp-voice-moderators-{guild_id}")

    async def sync_moderators(self, guild_id: int, *, removed: Iterable[int] = ()) -> None:
        """Give the moderator roles access to the guild's live channels, and take
        it back from the ``removed`` ones. One refusal never stops the others."""
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            return
        specs = rules.moderator_overwrites(
            self._moderators.get(guild_id, ()), everyone_id=guild.default_role.id)
        wanted = {spec.target_id: _overwrite(spec) for spec in specs}
        for rid in removed:
            if rid not in wanted and rid != guild.default_role.id:
                wanted[rid] = None
        for record in await self.db.tv_list_channels(guild_id):
            async with self.lock_for(record["channel_id"]):
                channel = await self._channel(guild, record["channel_id"])
                if channel is None:
                    continue
                for role_id, overwrite in wanted.items():
                    role = guild.get_role(role_id)
                    if role is None:
                        continue
                    try:
                        await channel.set_permissions(
                            role, overwrite=overwrite,
                            reason="Temporary voice: moderator roles changed")
                    except discord.HTTPException:
                        logger.info("Could not update moderator role %s on temporary channel %s",
                                    role_id, channel.id, exc_info=True)

    def lock_for(self, channel_id: int) -> asyncio.Lock:
        return self._locks.setdefault(channel_id, asyncio.Lock())

    async def hydrate(self) -> None:
        """Load the live channel ids once, so voice events cost no query."""
        for record in await self.db.tv_list_channels():
            self._active.add(record["channel_id"])
            if record["waiting_channel_id"]:
                self._waiting[record["waiting_channel_id"]] = record["channel_id"]

    def forget_guild(self, guild_id: int) -> None:
        """Moddy left a guild: nothing of it stays in memory."""
        self._creators = {c: g for c, g in self._creators.items() if g != guild_id}
        self._moderators.pop(guild_id, None)
        gone = {cid for cid in self._active
                if (ch := self.bot.get_channel(cid)) is None or ch.guild.id == guild_id}
        for cid in gone:
            self._active.discard(cid)
        self._waiting = {w: m for w, m in self._waiting.items() if m not in gone}

    async def settings(self, guild_id: int) -> Optional[Dict[str, Any]]:
        """The guild's normalized configuration, or ``None`` when the module is
        not running there (never configured, paused, or removed)."""
        manager = getattr(self.bot, "module_manager", None)
        if manager is None:
            return None
        module = await manager.get_module_instance(guild_id, MODULE_ID)
        if module is None or not module.enabled:
            return None
        return module.settings

    async def locale(self, guild) -> str:
        from utils.guild_language import guild_locale
        return await guild_locale(self.bot, guild)

    def _count(self, guild_id: int, action: str) -> None:
        stats = getattr(self.bot, "stats", None)
        if stats is None:
            return
        try:
            stats.incr("module.action", guild_id=guild_id,
                       dims={"module": MODULE_ID, "action": action})
        except Exception:  # noqa: BLE001 - a statistic never breaks a feature
            pass

    # ------------------------------------------------------------------ #
    # Discord helpers
    # ------------------------------------------------------------------ #

    @staticmethod
    def is_other_bot(member) -> bool:
        """A bot that is not Moddy itself.

        Other bots never count as people. Moddy's own account does: it only
        ever enters a voice channel through the staff ``d.join`` command, which
        makes it a test member (creates a channel, asks to join a waiting room…).
        """
        if not getattr(member, "bot", False):
            return False
        me = getattr(getattr(member, "guild", None), "me", None)
        return me is None or member.id != me.id

    @staticmethod
    def humans(channel) -> List[int]:
        """Who is in the channel, other bots left out. A member the cache does
        not know is counted: wrongly deleting a busy channel costs more than
        keeping an empty one a little longer."""
        guild = channel.guild
        out = []
        for uid in list(getattr(channel, "voice_states", {}) or {}):
            member = guild.get_member(uid)
            if member is not None and TempVoiceService.is_other_bot(member):
                continue
            out.append(uid)
        return out

    async def _channel(self, guild, channel_id: Optional[int]):
        if not channel_id:
            return None
        channel = guild.get_channel(channel_id)
        if channel is not None:
            return channel
        try:
            return await guild.fetch_channel(channel_id)
        except (discord.NotFound, discord.Forbidden):
            return None
        except discord.HTTPException:
            return None

    async def _voice(self, guild, record) -> discord.VoiceChannel:
        channel = await self._channel(guild, record["channel_id"])
        if channel is None:
            await self._forget(record)
            raise TempVoiceError("channel_gone")
        return channel

    async def _member(self, guild, user_id: int):
        return guild.get_member(user_id) or await get_or_fetch_member(guild, user_id)

    async def _call(self, coro, *, gone: str = "channel_gone"):
        """Await a Discord call, turning its failures into :class:`TempVoiceError`."""
        try:
            return await coro
        except discord.Forbidden:
            raise TempVoiceError("bot_forbidden")
        except discord.NotFound:
            raise TempVoiceError(gone)
        except discord.HTTPException as exc:
            logger.warning("Discord refused a temp voice call: %s", exc)
            raise TempVoiceError("discord_error")

    async def _forget(self, record) -> None:
        """The Discord channel is gone: drop its row and its waiting room."""
        cid = record["channel_id"]
        self._active.discard(cid)
        waiting_id = record.get("waiting_channel_id")
        if waiting_id:
            self._waiting.pop(waiting_id, None)
        task = self._refreshing.pop(cid, None)
        if task:
            task.cancel()
        for key in [k for k in self._requests if k[0] == cid]:
            self._requests.pop(key, None)
        self._locks.pop(cid, None)
        self._renames.pop(cid, None)
        try:
            await self.db.tv_delete_channel(cid)
        except Exception:  # noqa: BLE001
            logger.exception("Could not delete temp voice row %s", cid)

    # ------------------------------------------------------------------ #
    # Authorisation (used by every panel click)
    # ------------------------------------------------------------------ #

    async def resolve(self, interaction) -> Tuple[Dict[str, Any], Dict[str, Any], discord.Member]:
        """``(record, settings, member)`` for a click inside a channel's chat.

        Raises :class:`TempVoiceError` when the channel is not a temporary
        channel any more, the module is off, or the clicker may not manage it.
        """
        record = await self.db.tv_get_channel(interaction.channel_id) \
            if interaction.channel_id else None
        if record is None:
            raise TempVoiceError("not_temp_channel")
        settings = await self.settings(record["guild_id"])
        if settings is None:
            raise TempVoiceError("module_off")
        member = interaction.user
        if not hasattr(member, "guild_permissions"):   # a User: the click came from a DM
            raise TempVoiceError("not_temp_channel")
        if not self.can_manage(member, record, settings):
            raise TempVoiceError("not_owner")
        return record, settings, member

    @staticmethod
    def is_moderator(member: discord.Member, settings) -> bool:
        """Whether ``member`` holds one of the server's moderator roles."""
        roles = {r.id for r in member.roles} - {member.guild.id}   # never @everyone
        return bool(roles & set((settings or {}).get("manager_role_ids", [])))

    @staticmethod
    def can_manage(member: discord.Member, record, settings) -> bool:
        # Moddy's own account (the staff `d.join` test member) is a plain member
        # here: its server permissions (often Administrator) must not make it a manager.
        me = getattr(getattr(member, "guild", None), "me", None)
        is_moddy = me is not None and member.id == me.id
        return rules.can_manage(
            user_id=member.id, owner_id=record["owner_id"],
            role_ids=[r.id for r in member.roles if r.id != member.guild.id],   # never @everyone
            manager_role_ids=settings.get("manager_role_ids", []),
            manage_guild=False if is_moddy else member.guild_permissions.manage_guild)

    @staticmethod
    def require_action(settings, action: str) -> None:
        if not action_enabled(settings, action):
            raise TempVoiceError("action_disabled")

    # ------------------------------------------------------------------ #
    # Voice events
    # ------------------------------------------------------------------ #

    async def on_voice_state(self, member: discord.Member, before, after) -> None:
        """One member moved between voice channels (or joined / left voice)."""
        before_id = before.channel.id if before and before.channel else None
        after_id = after.channel.id if after and after.channel else None
        if before_id == after_id:
            return
        if before_id and (before_id in self._active or before_id in self._waiting):
            await self._left(member, before.channel)
        if after_id:
            if after_id in self._active:
                await self._joined(member, after.channel)
            elif after_id in self._waiting:
                await self._waiting_join(member, after.channel)
            elif after_id in self._creators and not self.is_other_bot(member):
                await self._on_creator_joined(member, after.channel)

    async def _left(self, member, channel) -> None:
        guild = channel.guild
        if channel.id in self._waiting:
            await self._waiting_leave(member, channel)
            return
        record = await self.db.tv_get_channel(channel.id)
        if record is None:
            self._active.discard(channel.id)
            return
        await self._revoke_temporary(guild, record, member.id)

        if not self.humans(channel):
            await self.db.tv_mark_empty(channel.id)
            settings = await self.settings(guild.id)
            if settings is None or settings["empty_delay"] == 0:
                await self.delete_if_empty(guild, record, reason="emptied")
            return

        if member.id == record["owner_id"]:
            settings = await self.settings(guild.id)
            if settings and settings["owner_left"] == "transfer":
                target = rules.next_owner(self.humans(channel), exclude=[member.id])
                if target:
                    try:
                        await self.transfer(guild, record, target, actor_id=None, automatic=True)
                    except TempVoiceError as exc:
                        logger.info("Automatic transfer of %s refused: %s", channel.id, exc.key)
                    return
        self.schedule_refresh(guild, channel.id)

    async def _joined(self, member, channel) -> None:
        guild = channel.guild
        record = await self.db.tv_get_channel(channel.id)
        if record is None:
            self._active.discard(channel.id)
            return
        await self.db.tv_mark_occupied(channel.id)
        # A block is an overwrite, which an administrator walks through: refuse
        # them here too, unless they are the one who may manage the channel.
        if await self.db.tv_has_access(channel.id, member.id, "deny"):
            settings = await self.settings(guild.id) or {}
            if not self.can_manage(member, record, settings):
                try:
                    await member.move_to(None, reason="Temporary voice: blocked")
                except discord.HTTPException:
                    pass
                return
        self.schedule_refresh(guild, channel.id)

    async def on_channel_delete(self, channel) -> None:
        """Someone deleted a channel by hand."""
        if channel.id in self._waiting:
            main_id = self._waiting.pop(channel.id)
            await self.db.tv_update_channel(main_id, waiting_channel_id=None)
            self._drop_requests(main_id)
            self.schedule_refresh(channel.guild, main_id)
            return
        if channel.id in self._active:
            record = await self.db.tv_get_channel(channel.id)
            if record is not None:
                waiting_id = record["waiting_channel_id"]
                await self._forget(record)
                if waiting_id:
                    waiting = await self._channel(channel.guild, waiting_id)
                    if waiting is not None:
                        await self._safe_delete(waiting, "Temporary voice channel removed")
                settings = await self.settings(channel.guild.id)
                await self.log(channel.guild, settings, "deleted", record=record,
                               details={"how": "manual"})

    # ------------------------------------------------------------------ #
    # Creation
    # ------------------------------------------------------------------ #

    async def _on_creator_joined(self, member, creator) -> None:
        guild = member.guild
        settings = await self.settings(guild.id)
        if settings is None or creator.id not in settings["creator_channel_ids"]:
            return
        key = (guild.id, member.id)
        if key in self._creating:
            return
        if _now() - self._last_creation.get(key, 0.0) < CREATION_COOLDOWN:
            return
        self._creating.add(key)
        try:
            await self.create_for(member, creator, settings)
        except TempVoiceError as exc:
            logger.info("Temp voice creation refused in %s: %s", guild.id, exc.key)
        except Exception:  # noqa: BLE001 - one member's join never breaks the listener
            logger.exception("Temp voice creation failed in guild %s", guild.id)
        finally:
            self._creating.discard(key)
            self._last_creation[key] = _now()

    def _missing_for_creation(self, guild, creator, category) -> List[str]:
        from utils.bot_permissions import channel_missing
        me = guild.me
        missing = []
        if not me.guild_permissions.manage_roles:
            missing.append("manage_roles")
        target = category or creator
        missing += [p for p in channel_missing(target, me, ["view_channel", "manage_channels"])
                    if p not in missing]
        missing += [p for p in channel_missing(creator, me, ["view_channel", "move_members"])
                    if p not in missing]
        return missing

    async def create_for(self, member, creator, settings) -> Optional[discord.VoiceChannel]:
        """Create the member's channel and move them into it.

        A member already owning as many channels as allowed is taken to their
        newest one instead of getting another.
        """
        guild = member.guild
        owned = await self.db.tv_list_owned(guild.id, member.id)
        live = []
        for record in owned:
            channel = await self._channel(guild, record["channel_id"])
            if channel is None:
                await self._forget(record)
            else:
                live.append(channel)
        if len(live) >= settings["max_per_user"]:
            await self._move(member, live[-1])
            return live[-1]

        category = None
        if settings["category_id"]:
            found = guild.get_channel(settings["category_id"])
            category = found if isinstance(found, discord.CategoryChannel) else None
        if category is None:
            category = creator.category

        missing = self._missing_for_creation(guild, creator, category)
        if missing:
            if _now() - self._warned_missing.get(guild.id, 0.0) > 600:
                self._warned_missing[guild.id] = _now()
                logger.warning("Temp voice in guild %s cannot create channels: missing %s",
                               guild.id, ", ".join(missing))
            return None

        count = await self.db.tv_count_channels(guild.id) + 1
        name = template.resolve_name(
            settings["name_template"], display_name=member.display_name,
            username=member.name, count=count, fallback=creator.name)
        limit = settings["default_limit"]
        locked = settings["default_locked"]
        waiting_auto = settings["waiting_room"] == "auto"

        specs = rules.channel_overwrites(
            everyone_id=guild.default_role.id, bot_id=guild.me.id, owner_id=member.id,
            locked=locked, hidden=False, moderator_role_ids=settings["manager_role_ids"])
        overwrites = {}
        for spec in specs:
            if spec.target_id == guild.default_role.id:
                target = guild.default_role
            elif spec.kind == "role":
                target = guild.get_role(spec.target_id)   # None once deleted
            elif spec.target_id == guild.me.id:
                target = guild.me
            else:
                target = member if spec.target_id == member.id else None
            if target is not None:
                overwrites[target] = _overwrite(spec)

        kwargs: Dict[str, Any] = {}
        try:
            kwargs["bitrate"] = min(creator.bitrate, guild.bitrate_limit)
        except Exception:  # noqa: BLE001
            pass
        channel = await self._call(guild.create_voice_channel(
            name, category=category, user_limit=limit, overwrites=overwrites,
            reason=f"Temporary voice channel for {member} ({member.id})", **kwargs))

        record = await self.db.tv_create_channel(
            channel_id=channel.id, guild_id=guild.id, owner_id=member.id, name=name,
            user_limit=limit, locked=locked, creator_channel_id=creator.id)
        if record is None:
            await self._safe_delete(channel, "Temporary voice: could not be registered")
            raise TempVoiceError("discord_error")
        self._active.add(channel.id)

        moved = await self._move(member, channel)
        if not moved:
            # The member left before we could move them: nobody will ever be in
            # this channel, so it is due like any other empty one.
            await self.db.tv_mark_empty(channel.id)
        try:
            await self.post_panel(guild, record, channel, settings)
        except Exception:  # noqa: BLE001 - a missing panel must not undo the channel
            logger.exception("Could not post the temp voice panel in %s", channel.id)
        if waiting_auto:
            try:
                await self.open_waiting_room(guild, record, actor_id=None, settings=settings)
            except TempVoiceError as exc:
                logger.info("Automatic waiting room refused: %s", exc.key)

        await self.log(guild, settings, "created", record=record, actor_id=member.id)
        self._count(guild.id, "created")
        return channel

    async def _move(self, member, channel) -> bool:
        try:
            await member.move_to(channel, reason="Temporary voice channel")
            return True
        except (discord.HTTPException, discord.ClientException) as exc:
            logger.info("Could not move %s into %s: %s", member.id, channel.id, exc)
            return False

    async def _safe_delete(self, channel, reason: str) -> None:
        try:
            await channel.delete(reason=reason)
        except (discord.NotFound, discord.Forbidden):
            pass
        except discord.HTTPException as exc:
            logger.warning("Could not delete channel %s: %s", channel.id, exc)

    # ------------------------------------------------------------------ #
    # Deletion
    # ------------------------------------------------------------------ #

    async def delete_if_empty(self, guild, record, *, reason: str = "emptied") -> bool:
        """Delete the channel when nobody human is in it. Returns whether it did."""
        async with self.lock_for(record["channel_id"]):
            channel = await self._channel(guild, record["channel_id"])
            if channel is None:
                await self._forget(record)
                return True
            if self.humans(channel):
                await self.db.tv_mark_occupied(record["channel_id"])
                return False
            await self._delete(guild, record, channel, actor_id=None, how=reason)
            return True

    async def delete_channel(self, guild, record, *, actor_id: Optional[int]) -> None:
        """Delete a channel on its owner's request (people inside are
        disconnected, as Discord does)."""
        async with self.lock_for(record["channel_id"]):
            channel = await self._voice(guild, record)
            await self._delete(guild, record, channel, actor_id=actor_id, how="manual")

    async def _delete(self, guild, record, channel, *, actor_id, how: str) -> None:
        waiting_id = record.get("waiting_channel_id")
        self._drop_requests(record["channel_id"])
        await self._forget(record)
        if waiting_id:
            waiting = await self._channel(guild, waiting_id)
            if waiting is not None:
                await self._safe_delete(waiting, "Temporary voice channel removed")
        await self._safe_delete(channel, f"Temporary voice channel removed ({how})")
        settings = await self.settings(guild.id)
        await self.log(guild, settings, "deleted" if how == "manual" else "emptied",
                       record=record, actor_id=actor_id, details={"how": how})
        self._count(guild.id, "deleted")

    # ------------------------------------------------------------------ #
    # Sweeper and boot recovery
    # ------------------------------------------------------------------ #

    async def sweep(self) -> int:
        """Delete every empty channel whose delay is over. Returns how many."""
        deleted = 0
        now = _now()
        for record in await self.db.tv_list_empty():
            try:
                guild = self.bot.get_guild(record["guild_id"])
                if guild is None:
                    continue
                settings = await self.settings(guild.id)
                delay = settings["empty_delay"] if settings else 0
                since = record["empty_since"]
                since = since.timestamp() if isinstance(since, datetime) else None
                if rules.deletion_due(since, delay, now):
                    if await self.delete_if_empty(guild, record):
                        deleted += 1
            except Exception:  # noqa: BLE001 - one channel never stops the pass
                logger.exception("Temp voice sweep failed for %s", record.get("channel_id"))
        if now - self._last_prune > 86400:
            self._last_prune = now
            try:
                await self.db.tv_prune_logs(LOG_RETENTION_DAYS)
            except Exception:  # noqa: BLE001
                logger.exception("Could not prune temp voice logs")
        return deleted

    async def reconcile(self) -> Dict[str, int]:
        """After a restart: compare every row with what Discord says now.

        A channel that disappeared loses its row; one that is empty is marked
        (the sweeper takes it from there); one that is busy is cleared; a
        waiting room that disappeared is forgotten; an owner who left the
        server is replaced according to the server's choice.
        """
        report = {"gone": 0, "empty": 0, "busy": 0, "owner_left": 0}
        for record in await self.db.tv_list_channels():
            try:
                guild = self.bot.get_guild(record["guild_id"])
                if guild is None:
                    continue   # a guild we cannot see is not proof its channel is gone
                channel = await self._channel(guild, record["channel_id"])
                if channel is None:
                    waiting = await self._channel(guild, record["waiting_channel_id"])
                    if waiting is not None:
                        await self._safe_delete(waiting, "Temporary voice channel gone")
                    await self._forget(record)
                    report["gone"] += 1
                    continue
                self._active.add(record["channel_id"])
                waiting_id = record["waiting_channel_id"]
                if waiting_id:
                    if await self._channel(guild, waiting_id) is None:
                        await self.db.tv_update_channel(record["channel_id"],
                                                        waiting_channel_id=None)
                    else:
                        self._waiting[waiting_id] = record["channel_id"]
                await self._drop_stale_temporary(guild, record, channel)
                if self.humans(channel):
                    await self.db.tv_mark_occupied(record["channel_id"])
                    report["busy"] += 1
                    await self._owner_check(guild, record, channel, report)
                else:
                    await self.db.tv_mark_empty(record["channel_id"])
                    report["empty"] += 1
            except Exception:  # noqa: BLE001 - one channel never stops the recovery
                logger.exception("Temp voice recovery failed for %s", record.get("channel_id"))
        logger.info("Temp voice recovery: %s", report)
        return report

    async def _owner_check(self, guild, record, channel, report) -> None:
        if await self._member(guild, record["owner_id"]) is not None:
            return
        settings = await self.settings(guild.id)
        report["owner_left"] += 1
        if settings and settings["owner_left"] == "transfer":
            target = rules.next_owner(self.humans(channel), exclude=[record["owner_id"]])
            if target:
                await self.transfer(guild, record, target, actor_id=None, automatic=True)

    async def _drop_stale_temporary(self, guild, record, channel) -> None:
        """Waiting-room accesses outlive nobody: whoever is not in the channel
        any more loses theirs."""
        present = set(self.humans(channel))
        for access in await self.db.tv_list_access(record["channel_id"], "temp"):
            if access["user_id"] not in present:
                await self._revoke_temporary(guild, record, access["user_id"])

    # ------------------------------------------------------------------ #
    # The panel
    # ------------------------------------------------------------------ #

    @staticmethod
    def _avatar_of(guild, user_id: int) -> str:
        """The member's avatar from the cache ("" when Moddy does not know them)."""
        member = guild.get_member(user_id)
        return getattr(getattr(member, "display_avatar", None), "url", "") or ""

    async def panel_state(self, guild, record, channel):
        """Everything the panel shows, read from Discord and the database."""
        from utils.temp_voice_views import PanelState
        humans = self.humans(channel)
        everyone = channel.overwrites_for(guild.default_role)
        access = await self.db.tv_list_access(record["channel_id"])
        return PanelState(
            channel_id=channel.id, name=channel.name, owner_id=record["owner_id"],
            owner_avatar=self._avatar_of(guild, record["owner_id"]),
            owner_present=record["owner_id"] in humans, members=len(humans),
            limit=channel.user_limit or 0, locked=everyone.connect is False,
            hidden=everyone.view_channel is False,
            features={name: getattr(everyone, perm) is not False
                      for name, perm in rules.FEATURES.items()},
            waiting_channel_id=record["waiting_channel_id"],
            allowed=sum(1 for a in access if a["kind"] == "allow"),
            blocked=sum(1 for a in access if a["kind"] == "deny"),
            created_at=record["created_at"])

    async def post_panel(self, guild, record, channel, settings):
        from utils.temp_voice_views import build_panel
        locale = await self.locale(guild)
        state = await self.panel_state(guild, record, channel)
        message = await self._call(channel.send(
            view=build_panel(state, settings, locale),
            allowed_mentions=discord.AllowedMentions.none()))
        await self.db.tv_update_channel(record["channel_id"], panel_message_id=message.id)
        return message

    async def refresh_panel(self, guild, channel_id: int) -> None:
        """Redraw the panel. Best effort: the change it reports already
        happened, so a Discord hiccup here is logged, never raised."""
        try:
            from utils.temp_voice_views import build_panel
            record = await self.db.tv_get_channel(channel_id)
            settings = await self.settings(guild.id)
            channel = await self._channel(guild, channel_id)
            if record is None or settings is None or channel is None:
                return
            if channel.name != record["name"]:
                await self.db.tv_update_channel(channel_id, name=channel.name)
                record = {**record, "name": channel.name}
            locale = await self.locale(guild)
            view = build_panel(await self.panel_state(guild, record, channel), settings, locale)
            mentions = discord.AllowedMentions.none()
            message_id = record["panel_message_id"]
            if message_id:
                try:
                    await channel.get_partial_message(message_id).edit(
                        view=view, allowed_mentions=mentions)
                    return
                except discord.NotFound:
                    pass
            message = await channel.send(view=view, allowed_mentions=mentions)
            await self.db.tv_update_channel(channel_id, panel_message_id=message.id)
        except Exception:  # noqa: BLE001
            logger.warning("Could not refresh the temp voice panel of %s", channel_id,
                           exc_info=True)

    def schedule_refresh(self, guild, channel_id: int) -> None:
        """Redraw the panel soon, merging the bursts a busy channel produces."""
        if channel_id in self._refreshing:
            return

        async def run():
            try:
                await asyncio.sleep(REFRESH_DEBOUNCE)
                self._refreshing.pop(channel_id, None)
                await self.refresh_panel(guild, channel_id)
            finally:
                self._refreshing.pop(channel_id, None)

        task = spawn(run(), name=f"temp-voice-refresh-{channel_id}")
        if task is not None:
            self._refreshing[channel_id] = task

    # ------------------------------------------------------------------ #
    # Channel settings (every method: check, apply, store, log, redraw)
    # ------------------------------------------------------------------ #

    async def _done(self, guild, settings, action, record, *, actor_id, target_id=None,
                    details=None, refresh=True) -> None:
        await self.log(guild, settings, action, record=record, actor_id=actor_id,
                       target_id=target_id, details=details)
        self._count(guild.id, action)
        if refresh:
            await self.refresh_panel(guild, record["channel_id"])

    async def rename(self, guild, record, new_name: str, *, actor_id: int, settings=None):
        name = template.clean_name(new_name, template.MAX_CHANNEL_NAME)
        if not name:
            raise TempVoiceError("name_empty")
        settings = settings or await self.settings(guild.id)
        async with self.lock_for(record["channel_id"]):
            channel = await self._voice(guild, record)
            if name == channel.name:
                return channel
            history = self._renames.setdefault(channel.id, deque())
            now = time.monotonic()
            while history and now - history[0] > RENAME_WINDOW:
                history.popleft()
            if len(history) >= RENAME_BUDGET:
                wait = max(1, int((RENAME_WINDOW - (now - history[0])) // 60) + 1)
                raise TempVoiceError("rename_limited", minutes=wait)
            old = channel.name
            await self._call(channel.edit(name=name, reason=f"Renamed by {actor_id}"))
            history.append(now)
            await self.db.tv_update_channel(channel.id, name=name)
            record = {**record, "name": name}
            await self._sync_waiting_name(guild, record)
        await self._done(guild, settings, "renamed", record, actor_id=actor_id,
                         details={"from": old, "to": name})
        return channel

    async def set_limit(self, guild, record, limit: int, *, actor_id: int, settings=None):
        settings = settings or await self.settings(guild.id)
        async with self.lock_for(record["channel_id"]):
            channel = await self._voice(guild, record)
            old = channel.user_limit or 0
            await self._call(channel.edit(user_limit=limit, reason=f"Limit set by {actor_id}"))
            await self.db.tv_update_channel(channel.id, user_limit=limit)
        await self._done(guild, settings, "limit", record, actor_id=actor_id,
                         details={"from": old, "to": limit})

    async def set_locked(self, guild, record, locked: bool, *, actor_id: int, settings=None):
        settings = settings or await self.settings(guild.id)
        async with self.lock_for(record["channel_id"]):
            channel = await self._voice(guild, record)
            overwrite = channel.overwrites_for(guild.default_role)
            overwrite.connect = False if locked else None
            await self._call(channel.set_permissions(
                guild.default_role, overwrite=overwrite, reason=f"Lock changed by {actor_id}"))
            await self.db.tv_update_channel(channel.id, locked=locked)
        await self._done(guild, settings, "locked" if locked else "unlocked", record,
                         actor_id=actor_id)

    async def set_hidden(self, guild, record, hidden: bool, *, actor_id: int, settings=None):
        settings = settings or await self.settings(guild.id)
        async with self.lock_for(record["channel_id"]):
            channel = await self._voice(guild, record)
            if hidden:
                # Hiding takes the channel off everyone's list, which would
                # also drop the people already in it. They keep their seat until
                # they leave.
                for uid in self.humans(channel):
                    if uid in (record["owner_id"], guild.me.id):
                        continue
                    member = await self._member(guild, uid)
                    if member is None:
                        continue
                    await self.db.tv_set_access(channel.id, uid, "temp", actor_id)
                    await self._member_overwrite(channel, member, "allow")
            overwrite = channel.overwrites_for(guild.default_role)
            overwrite.view_channel = False if hidden else None
            await self._call(channel.set_permissions(
                guild.default_role, overwrite=overwrite,
                reason=f"Visibility changed by {actor_id}"))
            await self.db.tv_update_channel(channel.id, hidden=hidden)
        await self._done(guild, settings, "hidden" if hidden else "shown", record,
                         actor_id=actor_id)

    async def set_feature(self, guild, record, feature: str, enabled: bool, *,
                          actor_id: int, settings=None):
        permission = rules.FEATURES.get(feature)
        if permission is None:
            raise TempVoiceError("unknown_setting")
        settings = settings or await self.settings(guild.id)
        async with self.lock_for(record["channel_id"]):
            channel = await self._voice(guild, record)
            overwrite = channel.overwrites_for(guild.default_role)
            setattr(overwrite, permission, None if enabled else False)
            await self._call(channel.set_permissions(
                guild.default_role, overwrite=overwrite,
                reason=f"{feature} changed by {actor_id}"))
        await self._done(guild, settings, "feature", record, actor_id=actor_id,
                         details={"feature": feature, "enabled": enabled})

    # ------------------------------------------------------------------ #
    # Members
    # ------------------------------------------------------------------ #

    async def _member_overwrite(self, channel, member, mode: str) -> None:
        """``allow`` / ``deny`` / ``clear`` the member's own overwrite."""
        if mode == "clear":
            await self._call(channel.set_permissions(member, overwrite=None))
        else:
            value = mode == "allow"
            await self._call(channel.set_permissions(
                member, overwrite=discord.PermissionOverwrite(view_channel=value, connect=value)))

    async def _target(self, guild, record, user_id: int, *, allow_owner: bool = False):
        member = await self._member(guild, user_id)
        if member is None:
            raise TempVoiceError("not_a_member")
        if member.bot:
            raise TempVoiceError("target_is_bot")
        if user_id == record["owner_id"] and not allow_owner:
            raise TempVoiceError("target_is_owner")
        return member

    async def invite(self, guild, record, user_id: int, *, actor_id: int, settings=None) -> str:
        """Let ``user_id`` in (even when locked or hidden) and tell them.

        Returns how they were told: ``dm``, ``channel`` (their DMs are closed,
        so they were mentioned in the channel's chat) or ``none``.
        """
        settings = settings or await self.settings(guild.id)
        member = await self._target(guild, record, user_id)
        async with self.lock_for(record["channel_id"]):
            channel = await self._voice(guild, record)
            await self.db.tv_set_access(channel.id, user_id, "allow", actor_id)
            await self._member_overwrite(channel, member, "allow")
            await self._mirror_on_waiting_room(guild, record, member, "clear")
        notified = await self._notify_invite(guild, record, channel, member, actor_id)
        await self._done(guild, settings, "invited", record, actor_id=actor_id,
                         target_id=user_id, details={"notified": notified})
        return notified

    async def remove_access(self, guild, record, user_id: int, kind: str, *,
                            actor_id: int, settings=None) -> None:
        """Take back an invitation (``allow``) or lift a block (``deny``)."""
        if kind not in ("allow", "deny"):
            raise TempVoiceError("unknown_setting")
        settings = settings or await self.settings(guild.id)
        async with self.lock_for(record["channel_id"]):
            channel = await self._voice(guild, record)
            await self.db.tv_remove_access(channel.id, user_id, kind)
            member = await self._member(guild, user_id)
            if member is not None:
                await self._member_overwrite(channel, member, "clear")
                await self._mirror_on_waiting_room(guild, record, member, "clear")
        await self._done(guild, settings, "access_removed" if kind == "allow" else "unblocked",
                         record, actor_id=actor_id, target_id=user_id)

    async def kick(self, guild, record, user_id: int, *, actor_id: int, settings=None) -> None:
        settings = settings or await self.settings(guild.id)
        member = await self._target(guild, record, user_id)
        channel = await self._voice(guild, record)
        if user_id not in self.humans(channel):
            raise TempVoiceError("not_in_channel")
        await self._call(member.move_to(None, reason=f"Removed by {actor_id}"))
        await self._done(guild, settings, "kicked", record, actor_id=actor_id,
                         target_id=user_id, refresh=False)
        self.schedule_refresh(guild, record["channel_id"])

    async def block(self, guild, record, user_id: int, *, actor_id: int, settings=None) -> None:
        """Keep ``user_id`` out for good: they cannot see or join the channel."""
        settings = settings or await self.settings(guild.id)
        member = await self._target(guild, record, user_id)
        if self.is_moderator(member, settings):
            # A member overwrite beats a role's: it would shut the moderator out.
            raise TempVoiceError("target_is_moderator")
        async with self.lock_for(record["channel_id"]):
            channel = await self._voice(guild, record)
            await self.db.tv_set_access(channel.id, user_id, "deny", actor_id)
            await self._member_overwrite(channel, member, "deny")
            await self._mirror_on_waiting_room(guild, record, member, "deny")
            if user_id in self.humans(channel):
                await self._call(member.move_to(None, reason=f"Blocked by {actor_id}"))
        await self._done(guild, settings, "blocked", record, actor_id=actor_id, target_id=user_id)

    async def transfer(self, guild, record, new_owner_id: int, *, actor_id: Optional[int],
                       settings=None, automatic: bool = False) -> None:
        settings = settings or await self.settings(guild.id)
        member = await self._target(guild, record, new_owner_id, allow_owner=False)
        async with self.lock_for(record["channel_id"]):
            channel = await self._voice(guild, record)
            if new_owner_id not in self.humans(channel) and not automatic:
                raise TempVoiceError("not_in_channel")
            if await self.db.tv_has_access(channel.id, new_owner_id, "deny"):
                raise TempVoiceError("target_blocked")
            old_owner = record["owner_id"]
            await self._member_overwrite(channel, member, "allow")
            previous = await self._member(guild, old_owner)
            if previous is not None:
                keeps = await self.db.tv_has_access(channel.id, old_owner, "allow")
                await self._member_overwrite(channel, previous, "allow" if keeps else "clear")
            await self.db.tv_update_channel(channel.id, owner_id=new_owner_id)
            record = {**record, "owner_id": new_owner_id}
        await self._done(guild, settings, "transferred", record, actor_id=actor_id,
                         target_id=new_owner_id,
                         details={"from": old_owner, "automatic": automatic})

    async def claim(self, guild, record, member, *, settings=None) -> None:
        """Take over a channel whose owner is not in it."""
        settings = settings or await self.settings(guild.id)
        if settings is None:
            raise TempVoiceError("module_off")
        channel = await self._voice(guild, record)
        if settings["owner_left"] != "claim":
            raise TempVoiceError("claim_disabled")
        present = self.humans(channel)
        if record["owner_id"] in present:
            raise TempVoiceError("owner_present")
        if not rules.can_claim(owner_id=record["owner_id"], claimer_id=member.id,
                               present_ids=present, owner_left=settings["owner_left"]):
            raise TempVoiceError("claim_not_in_channel")
        await self.transfer(guild, record, member.id, actor_id=member.id, settings=settings)
        # The transfer logged "transferred"; a claim deserves its own entry.
        await self.log(guild, settings, "claimed", record={**record, "owner_id": member.id},
                       actor_id=member.id)

    async def _notify_invite(self, guild, record, channel, target, actor_id) -> str:
        from notifications.models import (
            ContentAuthor, NotificationContent, NotificationSource)
        from utils.emojis import VOICE_CHAT
        from utils.i18n import t
        locale = await self.locale(guild)
        inviter = await self._member(guild, actor_id)
        content = NotificationContent(
            title="{server}",
            body=t("modules.temp_voice.invite.body_template", locale=locale),
            icon=VOICE_CHAT,
            links=[{"label": t("modules.temp_voice.invite.join", locale=locale),
                    "url": f"https://discord.com/channels/{guild.id}/{channel.id}"}],
            template_id="temp_voice.invite")
        variables = {"inviter": inviter.display_name if inviter else "?",
                     "channel": channel.name, "server": guild.name}
        notifications = getattr(self.bot, "notifications", None)
        if notifications is not None:
            try:
                result = await notifications.send_dm(
                    target, content=content,
                    source=NotificationSource.service_guild(
                        "temp_voice", guild.id, author=ContentAuthor.MODDY, actor_id=actor_id),
                    variables=variables, locale=locale)
                if getattr(result, "delivered", False):
                    return "dm"
            except Exception:  # noqa: BLE001 - a failed DM falls back to the channel
                logger.info("Invitation DM to %s failed", target.id, exc_info=True)
        # DMs closed: the invited member can now see the channel, so a mention
        # in its own chat reaches them without involving any other channel.
        try:
            await channel.send(
                t("modules.temp_voice.invite.mention", locale=locale,
                  user=target.mention, inviter=inviter.mention if inviter else "?"),
                allowed_mentions=discord.AllowedMentions(users=[target]))
            return "channel"
        except discord.HTTPException:
            return "none"

    # ------------------------------------------------------------------ #
    # Waiting room
    # ------------------------------------------------------------------ #

    async def _waiting_name(self, guild, name: str) -> str:
        from utils.i18n import t
        locale = await self.locale(guild)
        prefix = t("modules.temp_voice.waiting.channel_prefix", locale=locale)
        return template.fit_name(prefix, name, template.MAX_CHANNEL_NAME)

    async def _sync_waiting_name(self, guild, record) -> None:
        waiting = await self._channel(guild, record.get("waiting_channel_id"))
        if waiting is None:
            return
        try:
            await waiting.edit(name=await self._waiting_name(guild, record["name"]))
        except discord.HTTPException:
            pass

    async def open_waiting_room(self, guild, record, *, actor_id: Optional[int],
                                settings=None) -> discord.VoiceChannel:
        settings = settings or await self.settings(guild.id)
        if settings is None or settings["waiting_room"] == "off":
            raise TempVoiceError("waiting_room_off")
        async with self.lock_for(record["channel_id"]):
            fresh = await self.db.tv_get_channel(record["channel_id"]) or record
            main = await self._voice(guild, fresh)
            existing = await self._channel(guild, fresh["waiting_channel_id"])
            if existing is not None:
                return existing
            blocked = [a["user_id"] for a in await self.db.tv_list_access(main.id, "deny")]
            specs = rules.waiting_room_overwrites(
                everyone_id=guild.default_role.id, bot_id=guild.me.id, blocked=blocked)
            overwrites = {}
            for spec in specs:
                if spec.kind == "role":
                    target = guild.default_role
                elif spec.target_id == guild.me.id:
                    target = guild.me
                else:
                    target = guild.get_member(spec.target_id)
                if target is not None:
                    overwrites[target] = _overwrite(spec)
            waiting = await self._call(guild.create_voice_channel(
                await self._waiting_name(guild, main.name), category=main.category,
                overwrites=overwrites, reason=f"Waiting room of {main.name}"))
            await self.db.tv_update_channel(main.id, waiting_channel_id=waiting.id)
            self._waiting[waiting.id] = main.id
            record = {**fresh, "waiting_channel_id": waiting.id}
        await self._done(guild, settings, "waiting_open", record, actor_id=actor_id)
        return waiting

    async def close_waiting_room(self, guild, record, *, actor_id: Optional[int], settings=None):
        settings = settings or await self.settings(guild.id)
        async with self.lock_for(record["channel_id"]):
            fresh = await self.db.tv_get_channel(record["channel_id"]) or record
            waiting_id = fresh["waiting_channel_id"]
            if not waiting_id:
                return
            self._waiting.pop(waiting_id, None)
            self._drop_requests(fresh["channel_id"], guild)
            await self.db.tv_update_channel(fresh["channel_id"], waiting_channel_id=None)
            waiting = await self._channel(guild, waiting_id)
            if waiting is not None:
                await self._safe_delete(waiting, "Waiting room closed")
        await self._done(guild, settings, "waiting_close", fresh, actor_id=actor_id)

    async def _mirror_on_waiting_room(self, guild, record, member, mode: str) -> None:
        """Whatever keeps someone out of the channel keeps them out of its
        waiting room too (and lifting it lifts both)."""
        fresh = await self.db.tv_get_channel(record["channel_id"])
        waiting = await self._channel(guild, fresh["waiting_channel_id"]) if fresh else None
        if waiting is None:
            return
        try:
            if mode == "deny":
                await waiting.set_permissions(member, overwrite=discord.PermissionOverwrite(
                    view_channel=False, connect=False))
                if member.voice and member.voice.channel and member.voice.channel.id == waiting.id:
                    await member.move_to(None)
            else:
                await waiting.set_permissions(member, overwrite=None)
        except discord.HTTPException:
            pass

    async def _waiting_join(self, member, waiting_channel) -> None:
        if self.is_other_bot(member):
            return
        guild = waiting_channel.guild
        main_id = self._waiting.get(waiting_channel.id)
        record = await self.db.tv_get_channel(main_id) if main_id else None
        if record is None:
            logger.info("Waiting room %s: no record for its channel %s", waiting_channel.id, main_id)
            return
        settings = await self.settings(guild.id)
        main = await self._channel(guild, main_id)
        if settings is None or main is None:
            logger.info("Waiting room %s: module off or channel %s gone", waiting_channel.id, main_id)
            return

        async def turn_away():
            try:
                await member.move_to(None, reason="Waiting room: access refused")
            except discord.HTTPException:
                pass

        if await self.db.tv_has_access(main_id, member.id, "deny"):
            await turn_away()
            return
        if self.can_manage(member, record, settings) or \
                await self.db.tv_has_access(main_id, member.id, "allow"):
            # The owner, a manager (Manage Server / manager role) or someone
            # already invited needs no approval: straight in.
            logger.info("Waiting room %s: %s may enter without a request", waiting_channel.id, member.id)
            await self._move(member, main)
            return
        key = (main_id, member.id)
        if self._refused_until.get(key, 0.0) > _now():
            await turn_away()
            return
        if key in self._requests:
            return
        from utils.temp_voice_views import build_request_card
        locale = await self.locale(guild)
        try:
            message = await main.send(
                view=build_request_card(member, record["owner_id"], locale),
                allowed_mentions=discord.AllowedMentions(
                    users=[discord.Object(record["owner_id"])]))
        except discord.HTTPException:
            logger.warning("Could not post the waiting room request in %s", main_id, exc_info=True)
            return
        logger.info("Waiting room %s: request card posted for %s in %s", waiting_channel.id, member.id, main_id)
        self._requests[key] = message.id

    async def _waiting_leave(self, member, waiting_channel) -> None:
        main_id = self._waiting.get(waiting_channel.id)
        if main_id is None:
            return
        message_id = self._requests.pop((main_id, member.id), None)
        if message_id:
            main = await self._channel(waiting_channel.guild, main_id)
            if main is not None:
                try:
                    await main.get_partial_message(message_id).delete()
                except discord.HTTPException:
                    pass

    def _drop_requests(self, main_id: int, guild=None) -> None:
        keys = [k for k in self._requests if k[0] == main_id]
        ids = [self._requests.pop(k) for k in keys]
        if guild is not None and ids:
            async def delete_cards():
                main = await self._channel(guild, main_id)
                if main is None:
                    return
                for mid in ids:
                    try:
                        await main.get_partial_message(mid).delete()
                    except discord.HTTPException:
                        pass
            spawn(delete_cards(), name=f"temp-voice-cards-{main_id}")

    async def decide_request(self, guild, record, target_id: int, accept: bool, *,
                             actor_id: int, settings=None) -> None:
        """The owner answers a waiting room request."""
        settings = settings or await self.settings(guild.id)
        key = (record["channel_id"], target_id)
        if key in self._resolving:
            raise TempVoiceError("busy")
        self._resolving.add(key)
        try:
            self._requests.pop(key, None)
            fresh = await self.db.tv_get_channel(record["channel_id"])
            if fresh is None:
                raise TempVoiceError("channel_gone")
            member = await self._member(guild, target_id)
            waiting_id = fresh["waiting_channel_id"]
            in_waiting = bool(member and member.voice and member.voice.channel
                              and waiting_id and member.voice.channel.id == waiting_id)
            if not in_waiting:
                raise TempVoiceError("requester_left")
            main = await self._voice(guild, fresh)
            if accept:
                await self.db.tv_set_access(main.id, target_id, "temp", actor_id)
                try:
                    await self._member_overwrite(main, member, "allow")
                    await self._call(member.move_to(main, reason="Waiting room: accepted"))
                except TempVoiceError:
                    await self._revoke_temporary(guild, fresh, target_id)
                    raise TempVoiceError("move_failed")
                await self._done(guild, settings, "waiting_accepted", fresh,
                                 actor_id=actor_id, target_id=target_id, refresh=False)
            else:
                self._refused_until[key] = _now() + REFUSAL_COOLDOWN
                try:
                    await member.move_to(None, reason="Waiting room: refused")
                except discord.HTTPException:
                    pass
                await self._done(guild, settings, "waiting_denied", fresh,
                                 actor_id=actor_id, target_id=target_id, refresh=False)
        finally:
            self._resolving.discard(key)

    async def _revoke_temporary(self, guild, record, user_id: int) -> None:
        """A one-time access ends when the person leaves the channel."""
        if not await self.db.tv_remove_access(record["channel_id"], user_id, "temp"):
            return
        keeps = (await self.db.tv_has_access(record["channel_id"], user_id, "allow")
                 or user_id == record["owner_id"])
        if keeps:
            return
        channel = await self._channel(guild, record["channel_id"])
        member = await self._member(guild, user_id)
        if channel is not None and member is not None:
            try:
                await channel.set_permissions(member, overwrite=None)
            except discord.HTTPException:
                pass

    # ------------------------------------------------------------------ #
    # Activity log
    # ------------------------------------------------------------------ #

    async def log(self, guild, settings, action: str, *, record=None,
                  actor_id: Optional[int] = None, target_id: Optional[int] = None,
                  details: Optional[Dict[str, Any]] = None) -> None:
        """Store the event and, when the server set a logs channel, post it.

        Never raises: a log is the last thing allowed to break an action.
        """
        details = dict(details or {})
        if record is not None:
            details.setdefault("name", record.get("name"))
        channel_id = record["channel_id"] if record else None
        try:
            await self.db.tv_add_log(
                guild.id, action, channel_id=channel_id,
                actor_id=actor_id, target_id=target_id, details=details)
        except Exception:  # noqa: BLE001
            logger.warning("Could not store a temp voice log", exc_info=True)
        if not settings:
            return
        group = LOG_GROUP.get(action)
        logs_channel_id = settings.get("logs_channel_id")
        if not logs_channel_id or not group or not settings.get(f"log_{group}", True):
            return
        try:
            logs_channel = guild.get_channel(logs_channel_id)
            if logs_channel is None:
                return
            from utils.bot_permissions import can_act_in
            if not can_act_in(logs_channel, guild.me, ["view_channel", "send_messages"]):
                return
            from utils.temp_voice_views import build_log_card
            locale = await self.locale(guild)
            await logs_channel.send(
                view=build_log_card(guild, action, channel_id=channel_id,
                                    actor_id=actor_id, target_id=target_id,
                                    details=details, locale=locale),
                allowed_mentions=discord.AllowedMentions.none())
        except Exception:  # noqa: BLE001
            logger.info("Could not post a temp voice log in %s", logs_channel_id,
                        exc_info=True)
