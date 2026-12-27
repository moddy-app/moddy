"""Delivery of rendered logs — webhooks, batching and back-pressure.

Logs are the one feature that fires hardest exactly when a server is in
trouble (a raid, a mass ban, a purge). Posting them with ``channel.send``
would burn the bot's own rate-limit buckets and slow every other command
down, so every log goes out through a **channel webhook** instead:

* webhooks have their own rate-limit bucket, separate from the bot user;
* one webhook call can carry **10 embeds**, so a burst collapses into a
  handful of requests;
* if the webhook is missing or unusable, delivery falls back to a plain
  ``channel.send`` so a misconfigured server still gets its logs.

A destination is a channel (or thread), or the post of a category in a forum
(:mod:`serverlogs.forum`), all posts of a forum sharing its webhook.

Each destination owns one worker task with a bounded queue. When the
queue is full (a genuine flood) the oldest pending entry is dropped and
counted rather than letting memory grow without bound.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Dict, List, Optional, Tuple

import discord

from core.serverlogs.forum import Destination, ForumPost, ForumPosts, is_forum

logger = logging.getLogger('moddy.serverlogs.dispatcher')

#: Name of the webhook Moddy creates in each log channel.
WEBHOOK_NAME = "Moddy Logs"
#: Discord's own limit for embeds in a single message.
MAX_EMBEDS_PER_MESSAGE = 10
#: How long a worker waits for more entries before flushing a batch.
BATCH_WINDOW = 0.75
#: Pending entries kept per channel before the oldest are dropped.
QUEUE_MAXSIZE = 500
#: How long "no usable webhook" is remembered before trying again. An admin who
#: grants Manage Webhooks (or frees a slot) must not have to restart the bot.
NEGATIVE_WEBHOOK_TTL = 300.0
#: Minimum delay between two warnings about the same unreachable channel.
WARN_INTERVAL = 600.0


def _label(destination: Destination) -> str:
    if isinstance(destination, discord.Thread):
        return f"thread {destination.id}"
    if isinstance(destination, ForumPost):
        return f"post {destination.category} of forum {destination.forum_id}"
    return f"channel {destination}"


class _ThreadGone(Exception):
    """The thread being written in was deleted."""


def _is_gone(channel, error: discord.NotFound) -> bool:
    return isinstance(channel, discord.Thread) and error.code == 10003  # Unknown Channel


class _Payload:
    """One queued log message: its embed and any attachments."""

    __slots__ = ("embed", "files", "ping")

    def __init__(self, embed: discord.Embed, files: List[discord.File],
                 ping: Optional[str] = None):
        self.embed = embed
        self.files = files
        self.ping = ping

    @property
    def batchable(self) -> bool:
        # Files are per-message, so an entry carrying a transcript is sent on
        # its own rather than merged into a batch.
        return not self.files and not self.ping


class LogDispatcher:
    """Owns the webhooks, the per-destination queues and their worker tasks."""

    def __init__(self, bot):
        self.bot = bot
        self.posts = ForumPosts(bot)
        self._queues: Dict[Destination, asyncio.Queue] = {}
        self._workers: Dict[Destination, asyncio.Task] = {}
        self._webhooks: Dict[int, Optional[discord.Webhook]] = {}
        self._webhook_locks: Dict[int, asyncio.Lock] = {}
        self._dropped: Dict[Destination, int] = {}
        # channel id -> monotonic time until which a missing webhook is trusted
        self._negative_until: Dict[int, float] = {}
        self._last_warning: Dict[int, float] = {}

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def enqueue(self, destination: Destination, embed: discord.Embed,
                files: Optional[List[discord.File]] = None, *,
                ping: Optional[str] = None) -> None:
        """Hand one rendered log to its destination's worker. Never blocks."""
        queue = self._queues.get(destination)
        if queue is None:
            queue = asyncio.Queue(maxsize=QUEUE_MAXSIZE)
            self._queues[destination] = queue

        payload = _Payload(embed, files or [], ping)
        try:
            queue.put_nowait(payload)
        except asyncio.QueueFull:
            # Under a flood, keep the most recent events: drop the oldest.
            try:
                queue.get_nowait()
                queue.task_done()
                queue.put_nowait(payload)
            except (asyncio.QueueEmpty, asyncio.QueueFull):
                pass
            self._dropped[destination] = self._dropped.get(destination, 0) + 1
            if self._dropped[destination] % 100 == 1:
                logger.warning(
                    f"[Logs] {_label(destination)} is flooding: "
                    f"{self._dropped[destination]} log entries dropped"
                )

        worker = self._workers.get(destination)
        if worker is None or worker.done():
            self._workers[destination] = asyncio.create_task(
                self._run_worker(destination), name=f"moddy-logs-{_label(destination)}")

    def invalidate_webhook(self, channel_id: int) -> None:
        """Forget a cached webhook (deleted in Discord, permissions changed…)."""
        self._webhooks.pop(channel_id, None)
        self._negative_until.pop(channel_id, None)

    def _warn(self, channel_id: int, message: str) -> None:
        """Warn about a channel at most once per :data:`WARN_INTERVAL`."""
        now = time.monotonic()
        if now - self._last_warning.get(channel_id, -WARN_INTERVAL) >= WARN_INTERVAL:
            self._last_warning[channel_id] = now
            logger.warning(message)
        else:
            logger.debug(message)

    async def close(self) -> None:
        """Cancel every worker — called when the cog is unloaded."""
        for task in self._workers.values():
            task.cancel()
        self._workers.clear()
        self._queues.clear()
        self._webhooks.clear()

    # ------------------------------------------------------------------ #
    # Worker
    # ------------------------------------------------------------------ #

    async def _run_worker(self, destination: Destination) -> None:
        queue = self._queues.get(destination)
        if queue is None:
            return
        try:
            while True:
                try:
                    first: _Payload = await asyncio.wait_for(queue.get(), timeout=30)
                except asyncio.TimeoutError:
                    # Idle channel: let the task die, `enqueue` restarts one.
                    return

                batch = [first]
                if first.batchable:
                    batch.extend(await self._drain(queue))

                try:
                    await self._deliver(destination, batch)
                except Exception as e:
                    logger.error(f"[Logs] Delivery failed for {_label(destination)}: {e}",
                                 exc_info=True)
                finally:
                    for _ in batch:
                        queue.task_done()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"[Logs] Worker crashed for {_label(destination)}: {e}",
                         exc_info=True)

    async def _drain(self, queue: asyncio.Queue) -> List[_Payload]:
        """Collect further batchable entries within the batching window."""
        collected: List[_Payload] = []
        deadline = asyncio.get_running_loop().time() + BATCH_WINDOW
        while len(collected) < MAX_EMBEDS_PER_MESSAGE - 1:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            try:
                payload: _Payload = await asyncio.wait_for(queue.get(), timeout=remaining)
            except asyncio.TimeoutError:
                break
            if not payload.batchable:
                # Not mergeable: put it back at the head by sending it next.
                collected.append(payload)
                break
            collected.append(payload)
        return collected

    async def _deliver(self, destination: Destination, batch: List[_Payload]) -> None:
        # Entries carrying files go out one by one; the rest are merged.
        mergeable = [p for p in batch if p.batchable]
        chunks = [mergeable[start:start + MAX_EMBEDS_PER_MESSAGE]
                  for start in range(0, len(mergeable), MAX_EMBEDS_PER_MESSAGE)]
        chunks += [[p] for p in batch if not p.batchable]

        # One bad chunk must not swallow the rest of the batch.
        for chunk in chunks:
            files = chunk[0].files  # only a standalone entry has any
            try:
                if chunk[0].ping:
                    await self._send_to(destination, [chunk[0].embed], files,
                                        ping=chunk[0].ping)
                else:
                    await self._send_to(destination, [p.embed for p in chunk], files)
            except Exception as e:  # noqa: BLE001
                logger.error(f"[Logs] Could not deliver in {_label(destination)}: {e}",
                             exc_info=True)

    async def _send_to(self, destination: Destination, embeds: List[discord.Embed],
                       files: List[discord.File], *,
                       ping: Optional[str] = None) -> None:
        """Send to a channel, or to the post of a category in a forum."""
        # A second round only happens for a post deleted since the last log.
        for _attempt in range(2):
            channel = await self._resolve(destination)
            if channel is None:
                return
            try:
                if ping:
                    # A role is pinged by the bot itself: what it may mention
                    # follows its own permissions, a webhook's would not.
                    await self._fallback_send(channel, embeds, files, ping=ping)
                else:
                    await self._send(channel, embeds, files)
                return
            except _ThreadGone:
                if not isinstance(destination, ForumPost):
                    logger.info(f"[Logs] Log thread {channel.id} no longer exists")
                    return
                self.posts.forget(destination, channel.id)
                for file in files:
                    file.fp.seek(0)  # already read by the failed request

    async def _resolve(self, destination: Destination):
        """The channel or thread behind a destination, ``None`` when unusable."""
        if isinstance(destination, discord.Thread):  # a surveillance post
            return destination
        if not isinstance(destination, ForumPost):
            return self.bot.get_channel(destination)
        forum = self.bot.get_channel(destination.forum_id)
        return await self.posts.get(forum, destination) if is_forum(forum) else None

    async def _send(self, channel, embeds: List[discord.Embed],
                    files: List[discord.File]) -> None:
        if not embeds:
            return

        # Up to two tries through the webhook: a webhook deleted by a member
        # (10015 Unknown Webhook) is recreated and the batch is retried at once
        # instead of being sent through the slower fallback.
        for attempt in range(2):
            webhook, thread = await self._get_webhook(channel)
            if webhook is None:
                break
            try:
                kwargs = {"embeds": embeds, "files": files} if files else {"embeds": embeds}
                if thread is not None:
                    kwargs["thread"] = thread
                await webhook.send(wait=False, **kwargs)
                return
            except discord.NotFound as e:
                if _is_gone(channel, e):
                    raise _ThreadGone from e
                # Webhook deleted behind our back — forget it and recreate.
                self._forget_webhook(channel)
                # Files are single-use streams: only retry when there are none.
                if files:
                    break
                continue
            except discord.HTTPException as e:
                if e.status == 400 and len(embeds) > 1:
                    # Typically the 6000-character total limit of one message:
                    # send the embeds one by one rather than losing them all.
                    for embed in embeds:
                        await self._send(channel, [embed], [])
                    return
                logger.warning(f"[Logs] Webhook send failed in {channel.id}: {e}")
                if e.status < 500 and e.status != 429:
                    self._forget_webhook(channel)
                break

        await self._fallback_send(channel, embeds, files)

    def _forget_webhook(self, channel) -> None:
        target = channel.parent if isinstance(channel, discord.Thread) and channel.parent \
            else channel
        self.invalidate_webhook(target.id)

    async def _fallback_send(self, channel, embeds: List[discord.Embed],
                             files: List[discord.File], *,
                             ping: Optional[str] = None) -> None:
        """Plain ``channel.send`` when no webhook is usable."""
        from utils.bot_permissions import channel_missing, is_obfuscated
        me = channel.guild.me if getattr(channel, "guild", None) else None
        if is_obfuscated(channel):
            self._warn(channel.id, f"[Logs] Log channel {channel.id} is hidden from "
                                   f"the bot: logs are not delivered")
            return
        # Unknown bot member (stale cache): just try, Discord decides.
        missing = channel_missing(channel, me, ["send_messages", "embed_links"]) \
            if me is not None else []
        if missing:
            self._warn(channel.id, f"[Logs] Cannot post logs in {channel.id}: "
                                   f"missing {', '.join(missing)}")
            return
        # A transcript is a bonus: without attach_files the log goes out bare.
        if files and me is not None and channel_missing(channel, me, ["attach_files"]):
            files = []
        try:
            options = {}
            if ping:
                options = {"content": ping, "allowed_mentions":
                           discord.AllowedMentions(everyone=False, users=False, roles=True)}
            await channel.send(embeds=embeds, files=files or discord.utils.MISSING, **options)
        except discord.NotFound as e:
            if _is_gone(channel, e):
                raise _ThreadGone from e
            logger.info(f"[Logs] Log channel {channel.id} no longer exists")
        except discord.Forbidden as e:
            self._warn(channel.id, f"[Logs] Fallback send refused in {channel.id}: "
                                   f"{e.code} {e.text}")
        except discord.HTTPException as e:
            logger.warning(f"[Logs] Fallback send failed in {channel.id}: {e}")

    # ------------------------------------------------------------------ #
    # Webhooks
    # ------------------------------------------------------------------ #

    async def _get_webhook(self, channel) -> Tuple[Optional[discord.Webhook], Optional[discord.abc.Snowflake]]:
        """Return ``(webhook, thread)`` for a destination channel.

        Threads have no webhook of their own: the parent's webhook is used
        with ``thread=``. ``None`` means "no usable webhook" — the caller
        falls back to ``channel.send``.
        """
        thread = None
        target = channel
        if isinstance(channel, discord.Thread):
            thread = channel
            target = channel.parent
            if target is None:
                return None, None

        cached = self._webhooks.get(target.id)
        if cached is not None:
            return cached, thread
        if time.monotonic() < self._negative_until.get(target.id, 0.0):
            return None, thread  # cached negative result, retried after the TTL

        lock = self._webhook_locks.setdefault(target.id, asyncio.Lock())
        async with lock:
            cached = self._webhooks.get(target.id)
            if cached is not None:
                return cached, thread
            if time.monotonic() < self._negative_until.get(target.id, 0.0):
                return None, thread

            try:
                webhook = await self._resolve_webhook(target)
            except Exception as e:  # noqa: BLE001 - fall back to channel.send
                logger.warning(f"[Logs] Webhook lookup failed in {target.id}: {e}")
                webhook = None
            if webhook is not None:
                self._webhooks[target.id] = webhook
                self._negative_until.pop(target.id, None)
            else:
                self._negative_until[target.id] = time.monotonic() + NEGATIVE_WEBHOOK_TTL
            return webhook, thread

    async def _resolve_webhook(self, channel) -> Optional[discord.Webhook]:
        from utils.bot_permissions import channel_missing
        me = channel.guild.me if channel.guild else None
        # Webhooks are managed IN the channel (docs: Create Webhook / Get Channel
        # Webhooks need MANAGE_WEBHOOKS there); a hidden channel reports
        # view_channel as missing and is skipped as well.
        if me is None or channel_missing(channel, me, ["manage_webhooks"]):
            return None

        try:
            existing = await channel.webhooks()
        except discord.HTTPException as e:
            logger.debug(f"[Logs] Could not list webhooks in {channel.id}: {e}")
            return None

        for webhook in existing:
            if webhook.token and webhook.name == WEBHOOK_NAME:
                return webhook

        avatar_bytes = None
        try:
            if self.bot.user and self.bot.user.display_avatar:
                avatar_bytes = await self.bot.user.display_avatar.read()
        except Exception:
            avatar_bytes = None

        try:
            return await channel.create_webhook(
                name=WEBHOOK_NAME,
                avatar=avatar_bytes,
                reason="Moddy server logs",
            )
        except discord.HTTPException as e:
            # 30007 = the channel already holds 15 webhooks; logs then use the
            # plain-message fallback, and the lookup is retried after the TTL.
            self._warn(channel.id, f"[Logs] Could not create a webhook in "
                                   f"{channel.id}: {e}")
            return None
