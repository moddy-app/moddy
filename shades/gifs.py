"""GIF banks of the shades (PLAN §10.2, P2-14) — pure rules + Redis state.

- Two banks in ``shade_gifs``: ``moddy`` (rows with no guild, provided by the
  team) and ``guild`` (added by a server's admins in ``/config``, usable only
  once SafeSearch said ``approved``).
- Action ``gif.send(tag)``: the model names a **tag** (English vocabulary
  :data:`TAGS`); the code picks the GIF (:func:`pick`, never one of the last
  :data:`RECENT_KEEP` sent on the server when another exists). The model never
  sees the bank.
- Hosting: only HTTPS links on a stable host (:func:`check_url`): Discord's
  CDN links expire, so they are refused. Hosts: :data:`DEFAULT_HOSTS`, or the
  ``SHADES_GIF_HOSTS`` env var (comma-separated) — the object-storage choice
  is the team's (PLAN §19).
- Frequency (``gifs.frequency``): ``never`` | ``rare`` (default) |
  ``sometimes``; per-channel cooldown + per-server daily cap
  (:data:`FREQUENCY_LIMITS`). Never in a serious conversation (the channel's
  serious flag of ``shades/triggers.py``: distress, a sanction) nor in a turn
  that ran a moderation action.

Imported on first use (RAM budget).
"""

from __future__ import annotations

import os
import random
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

TAGS: Tuple[str, ...] = (
    "applause", "laugh", "facepalm", "confused", "shrug", "thumbs_up", "thumbs_down",
    "wave", "hello", "bye", "celebrate", "dance", "sad", "cry", "angry", "shocked",
    "surprised", "thinking", "eye_roll", "wink", "love", "hug", "high_five", "yes", "no",
    "ok", "sleepy", "bored", "excited", "nervous", "popcorn", "mind_blown", "sorry",
    "thank_you", "welcome", "good_job", "cringe", "waiting", "hype", "nope",
)
MAX_TAGS_PER_GIF = 8
MAX_DESCRIPTION = 200
MAX_URL = 500
MAX_GUILD_GIFS = 100
RECENT_KEEP = 10
RECENT_TTL_S = 7 * 24 * 3600
DEFAULT_HOSTS = ("media.tenor.com", "c.tenor.com", "media.giphy.com", "i.giphy.com",
                 "i.imgur.com")
_FORBIDDEN_HOSTS = ("cdn.discordapp.com", "media.discordapp.net", "images-ext-1.discordapp.net",
                    "images-ext-2.discordapp.net")
#: frequency → (per-channel cooldown in seconds, per-server cap per day).
FREQUENCY_LIMITS: Dict[str, Tuple[int, int]] = {"rare": (3 * 3600, 3),
                                                "sometimes": (3600, 10)}
STATES = ("pending", "approved", "rejected")
#: SafeSearch likelihoods that reject a server GIF.
REJECT_AT = ("LIKELY", "VERY_LIKELY")
REJECT_FIELDS = ("adult", "racy", "violence", "medical")


class GifError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def allowed_hosts() -> Tuple[str, ...]:
    raw = os.environ.get("SHADES_GIF_HOSTS", "")
    hosts = tuple(h.strip().lower() for h in raw.split(",") if h.strip())
    return hosts or DEFAULT_HOSTS


def check_url(url: str) -> str:
    """The cleaned URL, or :class:`GifError` (``gif_url``, ``gif_host``)."""
    url = (url or "").strip()
    if not url or len(url) > MAX_URL or any(c.isspace() for c in url):
        raise GifError("gif_url")
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host or parts.username or parts.password or parts.port:
        raise GifError("gif_url")
    if host in _FORBIDDEN_HOSTS or host.endswith(".discordapp.net") \
            or host.endswith(".discordapp.com"):
        raise GifError("gif_host")
    if host not in allowed_hosts():
        raise GifError("gif_host")
    return url


def normalize_tag(text: str) -> Optional[str]:
    tag = (text or "").strip().lower().replace("-", "_").replace(" ", "_")
    return tag if tag in TAGS else None


def parse_tags(text: str) -> List[str]:
    """Comma / space separated tags of the vocabulary (unknown ones dropped)."""
    out: List[str] = []
    for word in (text or "").replace(";", ",").split(","):
        tag = normalize_tag(word)
        if tag and tag not in out:
            out.append(tag)
    return out[:MAX_TAGS_PER_GIF]


def verdict_of(likelihoods: Optional[Dict[str, Any]]) -> str:
    """SafeSearch likelihoods → ``approved`` | ``rejected`` (None → ``pending``)."""
    if not likelihoods:
        return "pending"
    if any(str(likelihoods.get(k, "UNKNOWN")) in REJECT_AT for k in REJECT_FIELDS):
        return "rejected"
    return "approved"


def usable_rows(rows: Sequence[Dict[str, Any]], *, guild_id: int, tag: str,
                banks: Sequence[str]) -> List[Dict[str, Any]]:
    """Approved rows with ``tag`` from the enabled banks (a server row: this server only)."""
    out = []
    for row in rows:
        if row.get("state") != "approved" or tag not in (row.get("tags") or ()):
            continue
        bank = row.get("bank")
        if bank not in banks:
            continue
        if bank == "guild" and row.get("guild_id") != guild_id:
            continue
        out.append(row)
    return out


def pick(rows: Sequence[Dict[str, Any]], recent: Sequence[int],
         rng: Callable[[Sequence[Any]], Any] = random.choice) -> Optional[Dict[str, Any]]:
    """A row not sent recently; all recent → the one sent longest ago."""
    if not rows:
        return None
    fresh = [r for r in rows if r["id"] not in recent]
    if fresh:
        return rng(fresh)
    order = {gif_id: i for i, gif_id in enumerate(recent)}   # 0 = most recent
    return max(rows, key=lambda r: order.get(r["id"], len(order)))


# --------------------------------------------------------------------------- #
# Redis (never raise)
# --------------------------------------------------------------------------- #

def recent_key(guild_id: int) -> str:
    return f"shades:gif:recent:{guild_id}"


def cooldown_key(channel_id: int) -> str:
    return f"shades:gif:cd:{channel_id}"


def day_key(guild_id: int, now: float) -> str:
    return f"shades:gif:day:{guild_id}:{int(now // 86400)}"


async def recent(redis, guild_id: int) -> List[int]:
    try:
        raw = await redis.lrange(recent_key(guild_id), 0, RECENT_KEEP - 1)
    except Exception:  # noqa: BLE001
        return []
    return [int(x) for x in raw or () if str(x).isdigit()]


async def blocked(redis, *, frequency: str, guild_id: int, channel_id: int,
                  now: Optional[float] = None) -> Optional[str]:
    """Why a GIF may not be sent now (``gif_off`` / ``gif_serious`` / ``gif_too_soon``
    / ``gif_redis``), or None."""
    limits = FREQUENCY_LIMITS.get(frequency)
    if limits is None:
        return "gif_off"
    if redis is None:
        return "gif_redis"
    now = time.time() if now is None else now
    from shades.triggers import serious_key

    try:
        if await redis.exists(serious_key(channel_id)):
            return "gif_serious"
        if await redis.exists(cooldown_key(channel_id)):
            return "gif_too_soon"
        used = await redis.get(day_key(guild_id, now))
        if used is not None and int(used) >= limits[1]:
            return "gif_too_soon"
    except Exception:  # noqa: BLE001
        return "gif_redis"
    return None


async def record_sent(redis, *, frequency: str, guild_id: int, channel_id: int, gif_id: int,
                      now: Optional[float] = None) -> None:
    now = time.time() if now is None else now
    cooldown = FREQUENCY_LIMITS.get(frequency, (3600, 0))[0]
    try:
        pipe = redis.pipeline(transaction=False)
        pipe.lpush(recent_key(guild_id), str(gif_id))
        pipe.ltrim(recent_key(guild_id), 0, RECENT_KEEP - 1)
        pipe.expire(recent_key(guild_id), RECENT_TTL_S)
        pipe.set(cooldown_key(channel_id), "1", ex=cooldown)
        pipe.incr(day_key(guild_id, now))
        pipe.expire(day_key(guild_id, now), 2 * 86400)
        await pipe.execute()
    except Exception:  # noqa: BLE001
        pass


class SendParams(BaseModel):
    """``gif.send``: the model names a tag, the code picks the GIF."""

    model_config = ConfigDict(extra="forbid")

    tag: str = Field(..., min_length=2, max_length=32,
                     description="What the GIF expresses, one of: " + ", ".join(TAGS))

    @field_validator("tag")
    @classmethod
    def _tag(cls, value: str) -> str:
        tag = normalize_tag(value)
        if tag is None:
            raise ValueError("unknown tag")
        return tag
