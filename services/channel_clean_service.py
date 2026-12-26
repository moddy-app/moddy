"""``/clear``: walk a channel's history, then bulk-delete what the request targets.

Discord-facing half of ``core/channelmod/clean.py``. Two steps, so the answer can
say precisely what happened:

1. :func:`collect` reads the history newest first and keeps the messages the
   filters match, until the requested amount is reached. A message older than
   14 days cannot be bulk-deleted: the walk stops there and only *counts* the
   matching old messages it would still have needed, so the answer can tell the
   moderator how many it could not reach.
2. :func:`delete` removes them 100 at a time. A refusal from Discord ends the
   run with what was already deleted (never a "done" that did not happen).

The server logs get one entry per command (moderator, full transcript) through
``open_log``, instead of the gateway's per-call events.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, List, Optional

import discord

from core.channelmod.clean import (
    SCAN_LIMIT, CleanRequest, CleanResult, bulk_cutoff, matches,
)

logger = logging.getLogger("moddy.channel_clean")

#: Discord's bulk-delete endpoint takes 2 to 100 messages per call.
CHUNK = 100

#: Channels the command works in: they all have ``history`` and ``delete_messages``.
CLEANABLE = (discord.TextChannel, discord.VoiceChannel, discord.StageChannel, discord.Thread)

#: Channels with a clean already running (two at once would count the same
#: messages twice). One bot process serves a guild, so memory is enough.
_RUNNING: set = set()


def is_cleanable(channel: Any) -> bool:
    return isinstance(channel, CLEANABLE)


def try_acquire(channel_id: int) -> bool:
    """Reserve the channel; ``False`` when a clean is already running there."""
    if channel_id in _RUNNING:
        return False
    _RUNNING.add(channel_id)
    return True


def release(channel_id: int) -> None:
    _RUNNING.discard(channel_id)


@dataclass
class Collected:
    to_delete: List[Any] = field(default_factory=list)
    skipped_old: int = 0
    kept_pinned: int = 0
    scanned: int = 0
    scan_limit_hit: bool = False


async def collect(channel, request: CleanRequest, *,
                  now: Optional[datetime] = None,
                  scan_limit: int = SCAN_LIMIT, before: Any = None) -> Collected:
    """Read the history (older than ``before``) and pick the messages to delete
    (nothing is deleted)."""
    now = now or datetime.now(timezone.utc)
    cutoff = bulk_cutoff(now)
    out = Collected()
    exhausted = True

    async for message in channel.history(limit=scan_limit, before=before, oldest_first=False):
        out.scanned += 1
        if not matches(message, request):
            continue
        if getattr(message, "pinned", False):
            out.kept_pinned += 1
            continue

        created = message.created_at
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)

        if created < cutoff:
            # Everything from here on is too old (newest first): count what we
            # would still have needed, then stop.
            out.skipped_old += 1
            if len(out.to_delete) + out.skipped_old >= request.amount:
                exhausted = False
                break
            continue

        out.to_delete.append(message)
        if len(out.to_delete) >= request.amount:
            exhausted = False
            break

    # The loop ended by itself: either the channel has no more messages (fine)
    # or the scan limit cut it short.
    if exhausted and out.scanned >= scan_limit:
        out.scan_limit_hit = True
    return out


async def delete(channel, messages: List[Any], *, reason: str,
                 gone: Optional[list] = None) -> tuple:
    """Delete ``messages`` in chunks. Returns ``(deleted_count, error or None)``
    and appends what was really deleted to ``gone``."""
    gone = [] if gone is None else gone
    deleted = 0
    for start in range(0, len(messages), CHUNK):
        chunk = messages[start:start + CHUNK]
        try:
            await channel.delete_messages(chunk, reason=reason[:512])
        except discord.Forbidden as exc:
            logger.info("Clean refused in channel %s: %s", getattr(channel, "id", "?"), exc)
            return deleted, exc
        except discord.NotFound:
            # Some messages vanished between the read and the delete: Discord
            # reports the whole chunk as unknown. Retry one by one, counting only
            # what really goes away.
            deleted += await _delete_one_by_one(channel, chunk, reason, gone)
            continue
        except discord.HTTPException as exc:
            logger.warning("Clean failed in channel %s: %s", getattr(channel, "id", "?"), exc)
            return deleted, exc
        deleted += len(chunk)
        gone.extend(chunk)
    return deleted, None


async def _delete_one_by_one(channel, chunk: List[Any], reason: str, gone: list) -> int:
    done = 0
    for message in chunk:
        try:
            await message.delete()
            done += 1
            gone.append(message)
        except discord.NotFound:
            continue
        except discord.HTTPException:
            break
    return done


async def run(channel, request: CleanRequest, *, reason: str,
              now: Optional[datetime] = None, before: Any = None, open_log=None) -> CleanResult:
    """The whole command: collect, delete, summarise. Never raises on Discord errors.

    ``open_log(messages)`` is awaited before anything is deleted and may return
    a coroutine function, awaited with the messages really deleted
    (``core.serverlogs.listeners.messages.open_clear``). A broken log never stops
    the command. ``before``: only messages older than this one (the line that
    typed the command).
    """
    result = CleanResult(request=request)
    collected = await collect(channel, request, now=now, before=before)
    result.skipped_old = collected.skipped_old
    result.kept_pinned = collected.kept_pinned
    result.scanned = collected.scanned
    result.scan_limit_hit = collected.scan_limit_hit

    if collected.to_delete:
        finish = None
        if open_log is not None:
            try:
                finish = await open_log(collected.to_delete)
            except Exception:  # noqa: BLE001
                logger.error("Could not prepare the /clear log", exc_info=True)
        gone: list = []
        deleted, error = await delete(channel, collected.to_delete, reason=reason, gone=gone)
        if finish is not None:
            try:
                await finish(gone)
            except Exception:  # noqa: BLE001
                logger.error("Could not write the /clear log", exc_info=True)
        result.deleted = deleted
        if error is not None:
            result.failed = True
            result.errors.append(error)
    return result
