"""``bot.activity_rewards``: delivers what members do to the modules that reward it.

Emitters (``cogs/activity.py``, the bump listener, the starboard) describe what
happened with an :class:`ActivityEvent`; every enabled module of the server
that has an ``on_activity(event)`` method receives it and applies its own
amounts. No module ever calls another one. A level gained is an event too
(:class:`LevelUp`, ``on_level_up(event)``).

The guards against farming live here so that every reward module applies the
same ones: :meth:`ActivityService.accept`.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Tuple

from core.activity.sources import SOURCES, is_on

logger = logging.getLogger("moddy.activity")

#: A message can be reacted to for a reward during this long. It is also how
#: long Moddy remembers who reacted to what, so nothing is rewarded twice.
REACTION_WINDOW_S = 7 * 86_400
#: Cooldowns kept in memory before the expired ones are dropped.
PRUNE_AT = 50_000


@dataclass(frozen=True)
class ActivityEvent:
    source: str                    # a key of activity.sources.SOURCES
    guild: Any                     # discord.Guild
    member: Any                    # who earns
    channel: Any = None            # where it happened, if anywhere
    message: Any = None            # the message that earned it, if any
    units: int = 1                 # minutes of voice
    ref: Optional[str] = None      # what a claimed / once-only gain is about


@dataclass(frozen=True)
class LevelUp:
    guild: Any
    member: Any
    old_level: int
    new_level: int


class ActivityService:
    def __init__(self, bot):
        self.bot = bot
        self._until: Dict[Tuple, float] = {}

    # ----------------------------------------------------------------- #
    # Who listens
    # ----------------------------------------------------------------- #

    async def rewarders(self, guild_id: int, method: str = "on_activity") -> List[Any]:
        """The enabled modules of this server that handle ``method``."""
        manager = getattr(self.bot, "module_manager", None)
        if manager is None:
            return []
        if guild_id not in manager.active_modules:
            await manager.load_guild_modules(guild_id)
        return [m for m in list(manager.active_modules.get(guild_id, {}).values())
                if m.enabled and hasattr(m, method)]

    async def rewarding(self, guild_id: int, source: str) -> List[Any]:
        """The enabled modules of this server that want events of ``source``."""
        return [m for m in await self.rewarders(guild_id) if m.wants_activity(source)]

    async def available_sources(self, guild_id: int) -> List[str]:
        """Sources this server can use now: one that comes from a Moddy module
        is only there while that module is active."""
        manager = getattr(self.bot, "module_manager", None)
        result = []
        for key, source in SOURCES.items():
            if source.module is not None:
                instance = (await manager.get_module_instance(guild_id, source.module)
                            if manager is not None else None)
                if instance is None or not instance.enabled:
                    continue
            result.append(key)
        return result

    # ----------------------------------------------------------------- #
    # Delivery
    # ----------------------------------------------------------------- #

    async def emit(self, event: ActivityEvent) -> None:
        """Give ``event`` to every module that rewards activity. Never raises."""
        if event.member is None or getattr(event.member, "bot", False):
            return
        await self._deliver(event.guild.id, "on_activity", event)

    async def level_up(self, event: LevelUp) -> None:
        await self._deliver(event.guild.id, "on_level_up", event)

    async def _deliver(self, guild_id: int, method: str, event: Any) -> None:
        try:
            modules = await self.rewarders(guild_id, method)
        except Exception:  # noqa: BLE001 - a reward never breaks what triggered it
            logger.warning("Could not list the reward modules of %s", guild_id, exc_info=True)
            return
        for module in modules:
            try:
                await getattr(module, method)(event)
            except Exception:  # noqa: BLE001 - one module never stops the others
                logger.warning("%s.%s failed in %s", module.MODULE_ID, method, guild_id,
                               exc_info=True)

    async def emit_for(self, source: str, guild: Any, user_id: Optional[int], *,
                       channel: Any = None, ref: Optional[str] = None) -> None:
        """:meth:`emit` for an emitter that only knows the member's id."""
        if guild is None or not user_id:
            return
        try:
            if not await self.rewarding(guild.id, source):
                return
            from utils.members import get_or_fetch_member
            member = await get_or_fetch_member(guild, user_id)
        except Exception:  # noqa: BLE001
            logger.warning("Could not reward %s in %s", source, guild.id, exc_info=True)
            return
        await self.emit(ActivityEvent(source, guild, member, channel=channel, ref=ref))

    # ----------------------------------------------------------------- #
    # Guards
    # ----------------------------------------------------------------- #

    async def accept(self, module_id: str, event: ActivityEvent,
                     settings: Mapping[str, int]) -> bool:
        """Whether ``module_id`` may reward ``event`` now. Saying yes uses the
        turn up: the cooldown starts, the one-time gain is taken."""
        source = SOURCES[event.source]
        if not is_on(event.source, settings):
            return False
        guild_id, member_id = event.guild.id, event.member.id
        if settings.get("cooldown") and not self.cooldown(
                (module_id, event.source, guild_id, member_id), settings["cooldown"]):
            return False
        if event.source == "reaction" and not await self._first_time(
                f"activity:{module_id}:reaction:{event.ref}:{member_id}"):
            return False
        if source.claimed:
            return await self.bot.db.activity.claim(
                guild_id, module_id, event.source, event.ref or str(member_id),
                renew_days=settings.get("renew_days"))
        return True

    def cooldown(self, key: Tuple, seconds: float) -> bool:
        """True (and the wait starts) when ``key`` is not already waiting."""
        now = time.monotonic()
        if self._until.get(key, 0) > now:
            return False
        if len(self._until) >= PRUNE_AT:
            self._until = {k: v for k, v in self._until.items() if v > now}
        self._until[key] = now + seconds
        return True

    async def _first_time(self, key: str) -> bool:
        """True once per ``key`` during the reaction window. Kept in Redis so a
        restart does not make old reactions count again; memory without it."""
        redis = getattr(self.bot, "redis", None)
        if redis is not None:
            try:
                return bool(await redis.set(key, "1", nx=True, ex=REACTION_WINDOW_S))
            except Exception as exc:  # noqa: BLE001
                logger.debug("Redis unavailable for %s: %s", key, exc)
        return self.cooldown((key,), REACTION_WINDOW_S)


def is_excluded(config: Mapping[str, Any], member: Any, channel: Any) -> bool:
    """Whether a module's ``excluded_channel_ids`` / ``excluded_role_ids``
    leave this gain out. A category excludes its channels, a channel its threads."""
    excluded = config["excluded_channel_ids"]
    if channel is not None and excluded:
        parent = getattr(channel, "parent", None)
        ids = {channel.id, getattr(channel, "category_id", None),
               getattr(channel, "parent_id", None), getattr(parent, "category_id", None)}
        if ids & set(excluded):
            return True
    roles = config["excluded_role_ids"]
    return bool(roles) and any(role.id in roles for role in member.roles)


def emit_later(bot, source: str, guild, user_id: Optional[int], *, channel=None,
               ref: Optional[str] = None) -> None:
    """Fire-and-forget emission for the features that detect a source (bump,
    starboard). Nothing happens in a process without the activity service."""
    from utils.background import spawn

    activity = getattr(bot, "activity_rewards", None)
    if activity is not None:
        spawn(activity.emit_for(source, guild, user_id, channel=channel, ref=ref),
              name=f"activity-{source}")
