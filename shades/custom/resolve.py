"""Which shade speaks in a server, and the server's stricter rules (P2-09).

Read on every perceived message (wake-up names) and every turn (sheet,
rules), so never a SQL query per message:

1. a bounded in-process LRU (:data:`MAX_LOCAL` servers), fresh for
   :data:`LOCAL_TTL_S`;
2. Redis ``shades:guild_shade:{guild_id}`` (JSON, :data:`REDIS_TTL_S`),
   refreshed in the background once older than :data:`REFRESH_AFTER_S`
   (premium lapses and edits made elsewhere show within that delay);
3. only when Redis has no entry at all (first message of the day for that
   server, or Redis flushed): one bounded fill from Postgres
   (:func:`warm`, :data:`WARM_TIMEOUT_S`), then cached.

Every change (sheet, avatar, deployment, rules) calls :func:`invalidate`,
which rebuilds the entry at once.

The entry holds ``shade`` = the deployed custom shade (``None`` = Moddy), its
version, and the rules. A server without premium access (``has_identity_access``)
gets ``shade=None``: it keeps Moddy (PLAN §2.3).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

from shades.builtin import MODDY_SHADE_ID, BuiltinShade

logger = logging.getLogger("moddy.shades.custom.resolve")

KEY = "shades:guild_shade:{guild_id}"
MAX_LOCAL = 512
LOCAL_TTL_S = 60.0
REDIS_TTL_S = 24 * 3600
REFRESH_AFTER_S = 3600.0
WARM_TIMEOUT_S = 3.0
SCHEMA = 1


@dataclass(frozen=True)
class GuildShade:
    """What a server runs: its custom shade (or None = Moddy) and its rules."""

    shade: Optional[BuiltinShade] = None
    shade_version: int = 0
    rules: Tuple[str, ...] = ()
    rules_version: int = 0
    at: float = 0.0

    def to_json(self) -> str:
        shade = None
        if self.shade is not None:
            shade = {"id": self.shade.id, "name": self.shade.name,
                     "aliases": list(self.shade.aliases), "data": self.shade.data,
                     "version": self.shade_version}
        return json.dumps({"v": SCHEMA, "at": self.at, "shade": shade,
                           "rules": list(self.rules), "rules_version": self.rules_version},
                          ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def from_json(cls, raw: Any) -> Optional["GuildShade"]:
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return None
        if not isinstance(data, dict) or data.get("v") != SCHEMA:
            return None
        shade = None
        sd = data.get("shade")
        if isinstance(sd, dict) and str(sd.get("id") or "").isdigit():
            shade = BuiltinShade(id=str(sd["id"]), data=dict(sd.get("data") or {}),
                                 name=str(sd.get("name") or ""),
                                 aliases=tuple(str(a) for a in sd.get("aliases") or ()))
        return cls(shade=shade, shade_version=int((sd or {}).get("version") or 0),
                   rules=tuple(str(r) for r in data.get("rules") or ()),
                   rules_version=int(data.get("rules_version") or 0),
                   at=float(data.get("at") or 0.0))


_local: "OrderedDict[int, Tuple[float, GuildShade]]" = OrderedDict()
_warming: set = set()


def _put(guild_id: int, entry: GuildShade, now: float) -> None:
    _local[guild_id] = (now, entry)
    _local.move_to_end(guild_id)
    while len(_local) > MAX_LOCAL:
        _local.popitem(last=False)


def cached(guild_id: Optional[int]) -> Optional[GuildShade]:
    """The last known entry (possibly stale), from memory only. Never I/O."""
    if guild_id is None:
        return None
    hit = _local.get(guild_id)
    return hit[1] if hit else None


def clear_local() -> None:
    """Tests and the dev command: forget the in-process entries."""
    _local.clear()
    _warming.clear()


def shade_in(entry: Optional[GuildShade], shade_id: str) -> Optional[BuiltinShade]:
    """The shade to speak with, given the module config's ``shade_id``.

    ``None`` means "not known yet": the shade stays silent for that message
    rather than speak with the wrong identity. Moddy is returned for
    ``moddy``, and for a custom id the server may not (or no longer) use.
    """
    from shades.builtin import MODDY

    if shade_id == MODDY_SHADE_ID:
        return MODDY
    if entry is None:
        return None
    if entry.shade is None:
        return MODDY  # deployment gone or no premium access: the server keeps Moddy
    return entry.shade if entry.shade.id == shade_id else None


async def get(bot, guild_id: int, *, now: Optional[float] = None) -> Optional[GuildShade]:
    """Memory → Redis → (Redis miss only) a bounded fill. Never raises."""
    now = time.time() if now is None else now
    hit = _local.get(guild_id)
    if hit and now - hit[0] < LOCAL_TTL_S:
        return hit[1]
    redis = getattr(bot, "redis", None)
    if redis is None:
        return hit[1] if hit else None
    try:
        raw = await redis.get(KEY.format(guild_id=guild_id))
    except Exception as exc:  # noqa: BLE001 - Redis down: last known entry
        logger.debug("guild shade read failed: %s", exc)
        return hit[1] if hit else None
    entry = GuildShade.from_json(raw) if raw is not None else None
    if entry is not None:
        _put(guild_id, entry, now)
        if now - entry.at > REFRESH_AFTER_S:
            _spawn_warm(bot, guild_id)
        return entry
    try:
        return await asyncio.wait_for(warm(bot, guild_id, now=now), timeout=WARM_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001
        logger.info("guild shade fill failed for %s: %s", guild_id, type(exc).__name__)
        return hit[1] if hit else None


def _spawn_warm(bot, guild_id: int) -> None:
    if guild_id in _warming:
        return
    _warming.add(guild_id)

    async def _run():
        try:
            await warm(bot, guild_id)
        finally:
            _warming.discard(guild_id)

    spawn = getattr(bot, "spawn", None)
    if spawn is not None:
        spawn(_run(), name=f"shades-guild-shade-{guild_id}")
    else:
        from utils import background

        background.spawn(_run(), name=f"shades-guild-shade-{guild_id}")


async def build(bot, guild_id: int, *, now: Optional[float] = None) -> Optional[GuildShade]:
    """The entry from Postgres (None when the database cannot be read)."""
    repo = getattr(getattr(bot, "db", None), "custom_shades", None)
    if repo is None:
        return None
    now = time.time() if now is None else now
    deployment = await repo.deployment(guild_id)
    rules_version, rules = await repo.current_rules(guild_id)
    shade, version = None, 0
    if deployment and deployment.get("active"):
        row = await repo.get_shade(int(deployment["shade_id"]))
        if row is not None and await _has_access(bot, guild_id):
            shade = BuiltinShade(id=str(row["id"]), data=dict(row.get("personality") or {}),
                                 name=str(row.get("name") or ""),
                                 aliases=tuple(str(a) for a in row.get("aliases") or ()))
            version = int(row.get("version") or 0)
        elif row is not None and deployment.get("identity_applied"):
            # Premium lapsed: the server keeps Moddy and gets its identity back.
            from shades import incarnation

            _spawn(bot, incarnation.restore(bot, guild_id), f"shades-restore-{guild_id}")
    return GuildShade(shade=shade, shade_version=version, rules=tuple(rules),
                      rules_version=rules_version, at=now)


async def _has_access(bot, guild_id: int) -> bool:
    try:
        from modules.bot_customization import has_identity_access

        return await has_identity_access(bot, guild_id)
    except Exception as exc:  # noqa: BLE001 - unknown = no access (restrictive)
        logger.info("identity access check failed for %s: %s", guild_id, exc)
        return False


def _spawn(bot, coro, name: str) -> None:
    spawn = getattr(bot, "spawn", None)
    if spawn is not None:
        spawn(coro, name=name)
    else:
        from utils import background

        background.spawn(coro, name=name)


async def warm(bot, guild_id: int, *, now: Optional[float] = None) -> Optional[GuildShade]:
    """Rebuild the entry from Postgres and store it (Redis + memory)."""
    try:
        entry = await build(bot, guild_id, now=now)
    except Exception as exc:  # noqa: BLE001
        logger.warning("guild shade build failed for %s: %s", guild_id, exc)
        return None
    if entry is None:
        return None
    _put(guild_id, entry, time.time() if now is None else now)
    redis = getattr(bot, "redis", None)
    if redis is not None:
        try:
            await redis.set(KEY.format(guild_id=guild_id), entry.to_json(), ex=REDIS_TTL_S)
        except Exception as exc:  # noqa: BLE001
            logger.debug("guild shade write failed: %s", exc)
    return entry


async def invalidate(bot, guild_id: int) -> Optional[GuildShade]:
    """A change was saved: forget the entry and rebuild it now."""
    _local.pop(guild_id, None)
    redis = getattr(bot, "redis", None)
    if redis is not None:
        try:
            await redis.delete(KEY.format(guild_id=guild_id))
        except Exception as exc:  # noqa: BLE001
            logger.debug("guild shade delete failed: %s", exc)
    return await warm(bot, guild_id)


def rules_for(guild_id: Optional[int]) -> Tuple[str, ...]:
    """The rules in force, from memory (the wake-up path just refreshed it)."""
    entry = cached(guild_id)
    return entry.rules if entry else ()


def describe(entry: Optional[GuildShade]) -> Dict[str, Any]:
    """Small dict for logs and the panel."""
    if entry is None:
        return {"known": False}
    return {"known": True, "shade": entry.shade.id if entry.shade else MODDY_SHADE_ID,
            "version": entry.shade_version, "rules": len(entry.rules),
            "rules_version": entry.rules_version}
