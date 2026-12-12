"""What the shade perceives of a message, and the per-channel ring buffer.

(PLAN §4.1 ter, §4.6 point 4, §8.4 a/b, §14.1.)

- :class:`PerceivedMessage` is a small frozen record built from a
  ``discord.Message``: **no Discord object is kept**, the content is lightly
  normalised and truncated, names are cleaned (invisible characters out,
  bounded length). The full security normalisation (homoglyphs, base64…) is
  P1-06's.
- The **ring buffer** ``shades:buf:<channel_id>`` keeps the last
  :data:`RING_SIZE` perceived messages of a channel (thread / forum post =
  its own channel), newest first, as compact JSON. Fixed size whatever the
  channel's traffic.
- The **rate counter** ``shades:rate:<channel_id>:<minute>`` counts messages
  per minute (P1-04's "busy channel" mode).

Redis unavailable or slow: every function here logs and returns; nothing is
raised to the listener. The wake-up path still gets the current message (the
buffer is simply missing) — what to do without context is P1-04 / P1-05's
choice (see the session log).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import unicodedata
from dataclasses import asdict, dataclass, field
from typing import Any, List, Optional, Tuple

logger = logging.getLogger("moddy.shades.perception")

RING_SIZE = 50
RING_TTL = 6 * 3600
RATE_TTL = 120
REDIS_TIMEOUT = 1.0

MAX_CONTENT = 1500
MAX_NAME = 32
MAX_MENTIONS = 20

FORMAT_VERSION = 1

# Channel kinds the shade perceives (PLAN §4.1 ter).
KIND_TEXT = "text"
KIND_NEWS = "news"
KIND_THREAD = "thread"
KIND_FORUM_POST = "forum_post"
KIND_VOICE = "voice"
KIND_STAGE = "stage"

_CHANNEL_KINDS = {
    "text": KIND_TEXT,
    "news": KIND_NEWS,
    "voice": KIND_VOICE,
    "stage_voice": KIND_STAGE,
}
_THREAD_TYPES = {"public_thread", "private_thread", "news_thread"}
_FORUM_TYPES = {"forum", "media"}

_ELLIPSIS = "…"


def buffer_key(channel_id: int) -> str:
    return f"shades:buf:{channel_id}"


def rate_key(channel_id: int, minute: int) -> str:
    return f"shades:rate:{channel_id}:{minute}"


def guild_rings_key(guild_id: int) -> str:
    """SET of the channel ids of a guild that have a ring (P1-07: opt-out, erasure)."""
    return f"shades:bufs:{guild_id}"


# --------------------------------------------------------------------------- #
# Cleaning (pure)
# --------------------------------------------------------------------------- #

def _is_invisible(char: str) -> bool:
    """Format characters (zero-width, bidi controls, Unicode tags) and controls."""
    if char in "\n\t":
        return False
    category = unicodedata.category(char)
    return category in ("Cf", "Cc", "Cs", "Co") or 0xE0000 <= ord(char) <= 0xE007F


def clean_text(text: Optional[str], limit: int = MAX_CONTENT) -> str:
    """NFKC, invisible characters removed, stripped, truncated to ``limit``."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    text = "".join(c for c in text if not _is_invisible(c)).strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + _ELLIPSIS
    return text


def clean_name(name: Optional[str], limit: int = MAX_NAME) -> str:
    """A display / channel / role name: one line, no invisible characters, bounded."""
    text = clean_text(name, limit=10 * limit)
    text = " ".join(text.split())  # newlines, tabs, runs of spaces -> one space
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + _ELLIPSIS
    return text or "?"


# --------------------------------------------------------------------------- #
# The record
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class PerceivedMessage:
    message_id: int
    channel_id: int
    guild_id: int
    author_id: int
    author_name: str
    content: str
    created_at: int  # epoch milliseconds (UTC)
    channel_kind: str
    thread_parent_id: Optional[int] = None
    reply_to_id: Optional[int] = None
    reply_to_author_id: Optional[int] = None
    mentions_bot: bool = False
    mentions_users: Tuple[int, ...] = field(default_factory=tuple)
    has_image: bool = False
    has_voice: bool = False
    has_attachment: bool = False

    def to_json(self) -> str:
        data = asdict(self)
        data["mentions_users"] = list(self.mentions_users)
        data["v"] = FORMAT_VERSION
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def from_json(cls, raw: str) -> "PerceivedMessage":
        data = json.loads(raw)
        data.pop("v", None)
        data["mentions_users"] = tuple(data.get("mentions_users") or ())
        return cls(**data)


def channel_kind(channel: Any) -> Optional[str]:
    """Perceived kind of ``channel``, or None when the shade does not listen there."""
    type_name = getattr(getattr(channel, "type", None), "name", None)
    if type_name in _CHANNEL_KINDS:
        return _CHANNEL_KINDS[type_name]
    if type_name in _THREAD_TYPES:
        parent = getattr(channel, "parent", None)
        parent_type = getattr(getattr(parent, "type", None), "name", None)
        return KIND_FORUM_POST if parent_type in _FORUM_TYPES else KIND_THREAD
    return None


def _mentions_bot(message: Any, bot_user_id: int) -> bool:
    if any(getattr(u, "id", None) == bot_user_id for u in getattr(message, "mentions", ()) or ()):
        return True
    # "@Moddy" picked from the autocomplete is often the bot's managed role.
    for role in getattr(message, "role_mentions", ()) or ():
        tags = getattr(role, "tags", None)
        if tags is not None and getattr(tags, "bot_id", None) == bot_user_id:
            return True
    return False


def _reply_target(message: Any) -> Tuple[Optional[int], Optional[int]]:
    ref = getattr(message, "reference", None)
    if ref is None or getattr(ref, "message_id", None) is None:
        return None, None
    resolved = getattr(ref, "resolved", None)
    author = getattr(resolved, "author", None)
    return ref.message_id, getattr(author, "id", None)


def perceive(message: Any, bot_user_id: int, kind: Optional[str] = None) -> PerceivedMessage:
    """Build the record from a ``discord.Message`` (duck-typed)."""
    channel = message.channel
    attachments = list(getattr(message, "attachments", ()) or ())
    flags = getattr(message, "flags", None)
    has_voice = bool(getattr(flags, "voice", False))
    has_image = any((getattr(a, "content_type", None) or "").startswith("image/")
                    for a in attachments)
    reply_to_id, reply_to_author_id = _reply_target(message)
    mention_ids: List[int] = []
    for user in getattr(message, "mentions", ()) or ():
        uid = getattr(user, "id", None)
        if uid is not None and uid != bot_user_id and uid not in mention_ids:
            mention_ids.append(uid)
    created = getattr(message, "created_at", None)
    created_ms = int(created.timestamp() * 1000) if created else int(time.time() * 1000)
    author = message.author
    return PerceivedMessage(
        message_id=message.id,
        channel_id=channel.id,
        guild_id=message.guild.id,
        author_id=author.id,
        author_name=clean_name(getattr(author, "display_name", None)
                               or getattr(author, "name", None)),
        content=clean_text(getattr(message, "content", "")),
        created_at=created_ms,
        channel_kind=kind or channel_kind(channel) or KIND_TEXT,
        thread_parent_id=(getattr(channel, "parent_id", None)
                          if (kind or channel_kind(channel)) in (KIND_THREAD, KIND_FORUM_POST)
                          else None),
        reply_to_id=reply_to_id,
        reply_to_author_id=reply_to_author_id,
        mentions_bot=_mentions_bot(message, bot_user_id),
        mentions_users=tuple(mention_ids[:MAX_MENTIONS]),
        has_image=has_image,
        has_voice=has_voice,
        has_attachment=bool(attachments),
    )


# --------------------------------------------------------------------------- #
# Redis: ring buffer + rate counter
# --------------------------------------------------------------------------- #

async def _run(coro, what: str):
    try:
        return await asyncio.wait_for(coro, timeout=REDIS_TIMEOUT)
    except Exception as exc:  # noqa: BLE001 - Redis down never reaches the listener
        logger.debug("shades perception: %s failed: %s", what, exc)
        return None


async def push(redis: Any, msg: PerceivedMessage) -> bool:
    """Add ``msg`` to its channel ring and count it. False when Redis failed."""
    if redis is None:
        return False

    async def _do():
        minute = int(time.time() // 60)
        pipe = redis.pipeline(transaction=False)
        key = buffer_key(msg.channel_id)
        pipe.lpush(key, msg.to_json())
        pipe.ltrim(key, 0, RING_SIZE - 1)
        pipe.expire(key, RING_TTL)
        gkey = guild_rings_key(msg.guild_id)
        pipe.sadd(gkey, str(msg.channel_id))
        pipe.expire(gkey, RING_TTL)
        rkey = rate_key(msg.channel_id, minute)
        pipe.incr(rkey)
        pipe.expire(rkey, RATE_TTL)
        if "<" in msg.content and ":" in msg.content:   # server emoji counting (P2-14)
            from shades import server_emojis
            server_emojis.add_to_pipe(pipe, msg.guild_id, msg.content)
        await pipe.execute()
        return True

    return bool(await _run(_do(), "push"))


async def _find(redis: Any, channel_id: int, message_id: int) -> Optional[str]:
    entries = await redis.lrange(buffer_key(channel_id), 0, RING_SIZE - 1)
    for raw in entries or ():
        try:
            if json.loads(raw).get("message_id") == message_id:
                return raw
        except (TypeError, ValueError):
            continue
    return None


async def update(redis: Any, msg: PerceivedMessage) -> bool:
    """Replace an edited message's entry if it is still in the ring."""
    if redis is None:
        return False

    async def _do():
        key = buffer_key(msg.channel_id)
        entries = await redis.lrange(key, 0, RING_SIZE - 1)
        for index, raw in enumerate(entries or ()):
            try:
                if json.loads(raw).get("message_id") == msg.message_id:
                    await redis.lset(key, index, msg.to_json())
                    return True
            except (TypeError, ValueError):
                continue
        return False

    return bool(await _run(_do(), "update"))


async def remove(redis: Any, channel_id: int, message_id: int) -> bool:
    """Drop a deleted message's entry if it is still in the ring."""
    if redis is None:
        return False

    async def _do():
        raw = await _find(redis, channel_id, message_id)
        if raw is None:
            return False
        await redis.lrem(buffer_key(channel_id), 0, raw)
        return True

    return bool(await _run(_do(), "remove"))


async def ring_channels(redis: Any, guild_id: int) -> List[int]:
    """Channels of ``guild_id`` that may still have a ring (empty when Redis failed)."""
    if redis is None:
        return []
    raw = await _run(redis.smembers(guild_rings_key(guild_id)), "ring_channels")
    out = []
    for value in raw or ():
        try:
            out.append(int(value))
        except (TypeError, ValueError):
            continue
    return sorted(out)


async def remove_author(redis: Any, channel_id: int, author_id: int) -> int:
    """Drop every entry of ``author_id`` from a channel ring (opt-out, erasure).

    Only their own messages go: a reply to them is someone else's words and
    stays. Returns the count removed (0 when Redis failed).
    """
    if redis is None:
        return 0

    async def _do():
        key = buffer_key(channel_id)
        entries = await redis.lrange(key, 0, RING_SIZE - 1)
        removed = 0
        for raw in entries or ():
            try:
                if json.loads(raw).get("author_id") == author_id:
                    removed += int(await redis.lrem(key, 0, raw) or 0)
            except (TypeError, ValueError):
                continue
        return removed

    return int(await _run(_do(), "remove_author") or 0)


async def recent(redis: Any, channel_id: int, limit: int = RING_SIZE) -> List[PerceivedMessage]:
    """The ring's messages, newest first (empty when Redis failed)."""
    if redis is None:
        return []
    raw = await _run(redis.lrange(buffer_key(channel_id), 0, max(0, min(limit, RING_SIZE) - 1)),
                     "recent")
    out: List[PerceivedMessage] = []
    for entry in raw or ():
        try:
            out.append(PerceivedMessage.from_json(entry))
        except (TypeError, ValueError, KeyError):
            continue
    return out


async def rate(redis: Any, channel_id: int, minute: Optional[int] = None) -> int:
    """Messages counted in ``channel_id`` during ``minute`` (default: now)."""
    if redis is None:
        return 0
    minute = int(time.time() // 60) if minute is None else minute
    value = await _run(redis.get(rate_key(channel_id, minute)), "rate")
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0
