"""The server's own emojis in a shade's voice (PLAN §10.1, P2-14).

- Counting: every perceived message carrying a custom emoji tag adds to a
  bounded Redis ZSET per server (:func:`add_to_pipe`, called from
  ``shades/perception.py::push`` only when the text holds a tag). No AI, no
  SQL; at most :data:`MAX_TRACKED` emojis kept, the rarest dropped.
- :func:`shortlist`: favourites first, then the most used, only emojis the
  bot may really use here (``Emoji.is_usable``: available, not reserved to a
  role the bot lacks; animated ones are fine for a bot), excluded ones never.
  At most :data:`SHORTLIST` — never the 250 emojis of a server.
- :func:`note_line`: the short line the prompt carries (data, not a rule).
- :func:`fix_output`: before sending, ``:name:`` becomes the real tag of a
  usable emoji; a tag the bot cannot use here (another server's, excluded,
  role-locked) is removed instead of showing as broken text.
- :func:`resolve_name`: ``shades.react`` accepts ``:name:`` / ``name`` too.

The linter counts custom emoji tags in the same per-message budget as
Unicode emojis (``shades/personality/lint.py``). Imported on first use (RAM).
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence

logger = logging.getLogger("moddy.shades.server_emojis")

TAG = re.compile(r"<(a?):([A-Za-z0-9_]{2,32}):(\d{15,22})>")
SHORT = re.compile(r"(?<![<\w]):([A-Za-z0-9_]{2,32}):(?!\d)")
MAX_TRACKED = 50
SHORTLIST = 8
COUNT_TTL_S = 30 * 24 * 3600
#: One message counts each emoji at most this many times (spam of one emoji).
PER_MESSAGE_CAP = 3


def count_key(guild_id: int) -> str:
    return f"shades:emo:{guild_id}"


def counts_in(text: str) -> Dict[int, int]:
    """Custom emoji ids in ``text`` → occurrences (capped per message)."""
    out: Dict[int, int] = {}
    for match in TAG.finditer(text or ""):
        emoji_id = int(match.group(3))
        out[emoji_id] = min(PER_MESSAGE_CAP, out.get(emoji_id, 0) + 1)
    return out


def add_to_pipe(pipe, guild_id: int, text: str) -> None:
    """Queue the counting of ``text`` on a Redis pipeline (bounded, expiring)."""
    counts = counts_in(text)
    if not counts:
        return
    key = count_key(guild_id)
    for emoji_id, n in counts.items():
        pipe.zincrby(key, n, str(emoji_id))
    pipe.zremrangebyrank(key, 0, -(MAX_TRACKED + 1))
    pipe.expire(key, COUNT_TTL_S)


async def top_ids(redis, guild_id: int, limit: int = MAX_TRACKED) -> List[int]:
    """Most used first. Redis down → [] (never raises)."""
    if redis is None:
        return []
    try:
        raw = await redis.zrevrange(count_key(guild_id), 0, limit - 1)
    except Exception as exc:  # noqa: BLE001
        logger.debug("server emojis: read failed for %s: %s", guild_id, exc)
        return []
    out = []
    for item in raw or ():
        text = item.decode() if isinstance(item, bytes) else str(item)
        if text.isdigit():
            out.append(int(text))
    return out


def is_usable(emoji: Any) -> bool:
    """The bot may send / react with this emoji of its own server."""
    if not getattr(emoji, "available", True):
        return False
    check = getattr(emoji, "is_usable", None)
    if callable(check):
        try:
            return bool(check())
        except Exception:  # noqa: BLE001 - a half-built emoji: not usable
            return False
    return True


def usable_map(guild: Any, excluded: Iterable[int] = ()) -> Dict[int, Any]:
    """id → emoji for every emoji of ``guild`` the bot may use, minus ``excluded``."""
    skip = set(excluded)
    return {e.id: e for e in getattr(guild, "emojis", None) or ()
            if getattr(e, "id", None) not in skip and is_usable(e)}


def tag_of(emoji: Any) -> str:
    return f"<{'a' if getattr(emoji, 'animated', False) else ''}:{emoji.name}:{emoji.id}>"


def pick(usable: Dict[int, Any], favorites: Sequence[int], top: Sequence[int],
         k: int = SHORTLIST) -> List[Any]:
    """Favourites first, then the most used; only usable ones; at most ``k``."""
    out: List[Any] = []
    for emoji_id in list(favorites) + list(top):
        emoji = usable.get(emoji_id)
        if emoji is not None and emoji not in out:
            out.append(emoji)
        if len(out) >= k:
            break
    return out


async def shortlist(redis, guild: Any, settings) -> List[Any]:
    """The server emojis offered to the shade this turn (``settings``: EmojiSettings)."""
    usable = usable_map(guild, settings.excluded)
    if not usable:
        return []
    return pick(usable, settings.favorites, await top_ids(redis, guild.id))


def note_line(emojis: Sequence[Any]) -> Optional[str]:
    if not emojis:
        return None
    return ("Server emojis the members use most (you may use one now and then, in a "
            "message or as a reaction, only when it fits; copy the tag exactly): "
            + " ".join(tag_of(e) for e in emojis) + ".")


def fix_output(text: str, guild: Any, excluded: Iterable[int] = ()) -> str:
    """Real tags for usable ``:name:``; unusable custom tags removed."""
    if not text or (":" not in text):
        return text
    usable = usable_map(guild, excluded)
    by_name = {e.name.lower(): e for e in usable.values()}

    def _tag(match):
        return match.group(0) if int(match.group(3)) in usable else ""

    def _short(match):
        emoji = by_name.get(match.group(1).lower())
        return tag_of(emoji) if emoji is not None else match.group(0)

    text = TAG.sub(_tag, text)
    text = SHORT.sub(_short, text)
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def resolve_name(guild: Any, text: str, excluded: Iterable[int] = ()) -> Optional[Any]:
    """``:name:`` or ``name`` → a usable emoji of this server, or None."""
    name = (text or "").strip().strip(":").lower()
    if not re.fullmatch(r"[a-z0-9_]{2,32}", name):
        return None
    for emoji in usable_map(guild, excluded).values():
        if emoji.name.lower() == name:
            return emoji
    return None


async def note_for(bot, redis, guild: Any, policy=None) -> Optional[str]:
    """The prompt line of this turn, or None (no emoji, emojis off, any failure)."""
    try:
        if policy is not None and int(getattr(policy, "emoji_budget", 1)) <= 0:
            return None
        from modules.shades import get_settings
        from shades.expression import settings_of

        cfg = await get_settings(bot, guild.id)
        return note_line(await shortlist(redis, guild, settings_of(cfg).emojis))
    except Exception as exc:  # noqa: BLE001 - costs the line only
        logger.debug("server emojis note failed: %s", exc)
        return None


async def fixed(bot, guild: Any, text: str) -> str:
    """:func:`fix_output` with the server's excluded emojis. Never raises."""
    try:
        from modules.shades import get_settings
        from shades.expression import settings_of

        cfg = await get_settings(bot, guild.id)
        return fix_output(text, guild, settings_of(cfg).emojis.excluded) or text
    except Exception as exc:  # noqa: BLE001
        logger.debug("server emojis fix failed: %s", exc)
        return text
