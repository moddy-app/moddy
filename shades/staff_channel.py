"""The shade's staff channel: talking to the staff like a colleague (PLAN §4.5, §8.8, P2-10).

Configured by ``staff_channel`` (a channel id, default none: the shade then
does none of this) and ``ask_role`` (the role mentioned for what is
**urgent** only). Imported on first use only.

What goes there:

- **approval requests** (P2-01): ``shades/delegation.py::_destination`` asks
  :func:`destination` — the staff channel when it exists and every one of
  its readers can already read the channel the request came from;
- **reports** (:func:`report`): a dispute spotted by an initiative, what the
  ``shades.tell_staff`` action says (ask, flag a problem, report an action).

Guards, all in code:

- short messages (``MAX_CHARS``), plain text, no mention except the
  configured role on an urgent report, never ``@everyone`` / ``@here``;
- rate limit: ``MAX_PER_HOUR`` messages per server per hour; the role at
  most once per ``URGENT_MENTION_COOLDOWN_S``;
- grouping: the same topic within ``GROUP_WINDOW_S`` is folded into the
  first message (counted, not posted again);
- confidentiality (§8.8): nothing from a channel whose audience does not
  include the staff channel's audience (``confidentiality.is_included``).

Staff replies to her messages reach her as replies to the bot (a strong
wake, ``shades/wake.py``); a reply to an approval card is handled by
``delegation.on_reply`` wherever the card is. Her message ids are remembered
(``shades:staff:msg:<id>``) so a turn can tell a staff instruction apart.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from dataclasses import dataclass
from typing import Any, Optional

logger = logging.getLogger("moddy.shades.staff_channel")

MAX_CHARS = 400
MAX_PER_HOUR = 4
GROUP_WINDOW_S = 1800
URGENT_MENTION_COOLDOWN_S = 6 * 3600
MESSAGE_TTL_S = 7 * 86400
REDIS_TIMEOUT_S = 1.0

#: Report kinds (i18n ``shades.staff.<kind>`` for the code-written ones).
KINDS = ("dispute", "ask", "problem", "report")


@dataclass(frozen=True)
class Posted:
    ok: bool
    #: sent | grouped | rate_limited | no_channel | confidential | cannot_send | failed
    status: str
    message_id: Optional[int] = None
    mentioned: bool = False


def rate_key(guild_id: int, hour: int) -> str:
    return f"shades:staff:rate:{guild_id}:{hour}"


def topic_key(guild_id: int, topic: str) -> str:
    digest = hashlib.sha256(topic.encode("utf-8")).hexdigest()[:16]
    return f"shades:staff:topic:{guild_id}:{digest}"


def mention_key(guild_id: int) -> str:
    return f"shades:staff:mention:{guild_id}"


def message_key(message_id: int) -> str:
    return f"shades:staff:msg:{message_id}"


async def _r(coro):
    return await asyncio.wait_for(coro, timeout=REDIS_TIMEOUT_S)


def settings_of(bot, guild_id: int):
    """``shades.initiative.Settings`` of the server (staff channel / ask role), or None."""
    try:
        from modules.shades import cached_settings
        cfg = cached_settings(bot, guild_id)
    except Exception:  # noqa: BLE001
        return None
    if cfg is None:
        return None
    from shades import initiative
    return initiative.from_config(cfg)


def staff_channel(guild: Any, channel_id: Optional[int]) -> Any:
    """The configured channel if the bot can see and write there, else None."""
    if guild is None or not channel_id:
        return None
    getter = getattr(guild, "get_channel_or_thread", None) or getattr(guild, "get_channel", None)
    channel = getter(int(channel_id)) if callable(getter) else None
    if channel is None:
        return None
    from utils.bot_permissions import channel_missing
    try:
        if channel_missing(channel, getattr(guild, "me", None), ["view_channel", "send_messages"]):
            return None
    except Exception:  # noqa: BLE001
        return None
    return channel


def may_carry(staff: Any, source: Any) -> bool:
    """Every reader of the staff channel can read ``source`` (§8.8). Unknown = no."""
    if staff is None or source is None:
        return False
    from shades import confidentiality
    try:
        return confidentiality.is_included(confidentiality.audiences.get(staff),
                                           confidentiality.audiences.get(source))
    except Exception:  # noqa: BLE001
        return False


def destination(bot, ctx) -> Any:
    """Where an approval request goes: the staff channel when allowed, else ``ctx.channel``."""
    source = getattr(ctx, "channel", None)
    guild = getattr(ctx, "guild", None)
    settings = settings_of(bot, getattr(guild, "id", 0) or 0)
    if settings is None or not settings.staff_channel_id:
        return source
    staff = staff_channel(guild, settings.staff_channel_id)
    if staff is None or staff is source or not may_carry(staff, source):
        return source
    return staff


def clip(text: str) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= MAX_CHARS else text[:MAX_CHARS - 1].rstrip() + "…"


async def report(bot, guild: Any, *, text: str, topic: str, source: Any = None,
                 urgent: bool = False, now: Optional[float] = None) -> Posted:
    """Post one short message in the staff channel. Never raises.

    ``source``: the channel the report is about (None = nothing from a
    channel, e.g. a missing permission). ``topic``: what groups similar
    reports (e.g. ``dispute:<channel id>``).
    """
    import discord

    now = time.time() if now is None else now
    guild_id = getattr(guild, "id", None)
    settings = settings_of(bot, guild_id) if guild_id else None
    staff = staff_channel(guild, settings.staff_channel_id if settings else None)
    if staff is None:
        return Posted(False, "no_channel")
    if source is not None and not may_carry(staff, source):
        return Posted(False, "confidential")
    redis = getattr(bot, "redis", None)
    if redis is None:
        return Posted(False, "rate_limited")   # no counter: stay quiet (no spam)
    try:
        if not await _r(redis.set(topic_key(guild_id, topic), "1", ex=GROUP_WINDOW_S, nx=True)):
            await _r(redis.incr(topic_key(guild_id, topic) + ":n"))
            await _r(redis.expire(topic_key(guild_id, topic) + ":n", GROUP_WINDOW_S))
            return Posted(False, "grouped")
        key = rate_key(guild_id, int(now // 3600))
        count = await _r(redis.incr(key))
        if count == 1:
            await _r(redis.expire(key, 7200))
        if count > MAX_PER_HOUR:
            return Posted(False, "rate_limited")
        mention = None
        if urgent and settings.ask_role_id and await _r(redis.set(
                mention_key(guild_id), "1", ex=URGENT_MENTION_COOLDOWN_S, nx=True)):
            get_role = getattr(guild, "get_role", None)
            role = get_role(settings.ask_role_id) if callable(get_role) else None
            if role is not None and not getattr(role, "is_default", lambda: False)():
                mention = role
    except Exception as exc:  # noqa: BLE001 - no counter = no message
        logger.debug("staff channel counters failed: %s", exc)
        return Posted(False, "rate_limited")

    body = clip(text)
    if mention is not None:
        body = f"<@&{mention.id}> {body}"
        allowed = discord.AllowedMentions(everyone=False, users=False, roles=[mention],
                                          replied_user=False)
    else:
        allowed = discord.AllowedMentions.none()
    try:
        message = await staff.send(content=body, allowed_mentions=allowed, suppress_embeds=True)
    except discord.Forbidden:
        return Posted(False, "cannot_send")
    except discord.HTTPException as exc:
        logger.info("staff channel message failed: %s", exc)
        return Posted(False, "failed")
    message_id = getattr(message, "id", None)
    if message_id:
        try:
            await _r(redis.set(message_key(message_id), topic, ex=MESSAGE_TTL_S))
        except Exception:  # noqa: BLE001
            pass
    return Posted(True, "sent", message_id, mention is not None)


async def is_staff_message(redis, message_id: Optional[int]) -> bool:
    """A message the shade posted in its staff channel (one Redis GET)."""
    if redis is None or not message_id:
        return False
    try:
        return bool(await _r(redis.exists(message_key(message_id))))
    except Exception:  # noqa: BLE001
        return False


# --------------------------------------------------------------------------- #
# shades.tell_staff parameters (LazyParams: imported on the first call)
# --------------------------------------------------------------------------- #

from typing import Literal  # noqa: E402

from pydantic import BaseModel, Field  # noqa: E402


class TellStaffParams(BaseModel):
    model_config = {"extra": "forbid"}

    kind: Literal["ask", "problem", "report"] = Field(
        ..., description="'ask' = a question or a doubt for the staff; 'problem' = something "
                         "wrong (missing permission, misconfigured module, someone in distress); "
                         "'report' = an important action you did")
    message: str = Field(..., min_length=1, max_length=MAX_CHARS,
                         description="One or two short sentences, colleague tone, no report")
    topic: str = Field("", max_length=60,
                       description="A few words naming the subject (similar messages are grouped)")
    urgent: bool = Field(False, description="True only for what cannot wait: the staff role is "
                                            "then mentioned")
