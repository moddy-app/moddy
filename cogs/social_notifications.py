"""
Social Notifications cog.

Wires the Social Notifications module together:
  - owns the :class:`FeedsClient` (Redis transport to ``moddy-feeds``),
  - dispatches incoming notification events to every guild that follows a target,
  - centralises the subscribe / unsubscribe business logic enforced by the
    integration contract (subscribe on first follow, unsubscribe only when the
    last guild drops a target, relaxed poll interval otherwise),
  - cleans up a guild's subscriptions when the bot is removed from it.

The configuration UI (``modules/configs/social_notifications_config.py``) calls
back into this cog so the contract logic lives in exactly one place.
"""

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

import discord
from discord.ext import commands

from services.feeds_client import FeedsClient
from modules.social_notifications import (
    accepts_event,
    build_notification_view,
    desired_poll_interval,
    custom_message,
    ensure_module_config,
    is_guild_paused,
    platform_subscription_limit,
    normalize_content_types,
    normalize_description_length,
    normalize_identifier,
    parse_event_time,
)
from utils.bot_permissions import can_act_in
from utils.guild_language import guild_locale

logger = logging.getLogger('moddy.cogs.social_notifications')

# For realtime platforms the poll interval is ignored by the service, but we
# still must send *some* value on a partial unsubscribe so the target is kept
# alive (an omitted interval means "remove the target").
REALTIME_KEEP_INTERVAL = 60


#: Messages posted at the same time, all events together. Enough for one slow
#: server not to delay the others, and well under Discord's 50 requests per
#: second, which the rest of the bot shares (discord.py waits on each limit).
MAX_PARALLEL_SENDS = 15


class SocialNotifications(commands.Cog):
    """Owns the feeds client and dispatches social notifications."""

    def __init__(self, bot):
        self.bot = bot
        self.feeds = FeedsClient(bot)
        # Expose for the configuration views.
        bot.feeds_client = self.feeds
        # (guild_id, channel_id, reason) already reported in the logs.
        self._warned: set = set()
        self._sending = asyncio.Semaphore(MAX_PARALLEL_SENDS)

    async def cog_load(self):
        try:
            await self.feeds.start(self._dispatch_event)
        except Exception as e:
            logger.error(f"[Social] Failed to start feeds client: {e}", exc_info=True)

    async def cog_unload(self):
        await self.feeds.stop()

    # ------------------------------------------------------------------ #
    # Business logic (called by the config UI and guild events)
    # ------------------------------------------------------------------ #
    async def add_subscription(
        self,
        *,
        guild: discord.Guild,
        platform: str,
        identifier: str,
        channel_id: int,
        role_ids: Optional[list] = None,
        message: Optional[str] = None,
        embed_color: Optional[int] = None,
        show_avatar: bool = True,
        show_media: bool = True,
        content_types: Optional[list] = None,
        description_length: Optional[int] = None,
        created_by: Optional[int] = None,
    ) -> Tuple[bool, Dict[str, Any]]:
        """Resolve a target via the service then persist the subscription.

        Returns ``(ok, reply)`` where ``reply`` is the service response dict
        (on success it carries ``target_id``/``display_name``/``avatar_url``).
        """
        try:
            content_types = normalize_content_types(platform, content_types)
        except ValueError:
            return False, {"ok": False, "error": "invalid_content_types"}
        try:
            description_length = normalize_description_length(description_length)
        except ValueError:
            return False, {"ok": False, "error": "invalid_description_length"}

        # Normalize a pasted profile URL into a clean handle (idempotent).
        identifier = normalize_identifier(platform, identifier)

        is_premium = False
        try:
            is_premium = await self.bot.db.is_guild_premium(guild.id)
        except Exception:
            pass

        # Per-platform quota (free vs premium). Measured BEFORE resolving so we
        # can short-circuit; the "update an already-followed target" case is
        # allowed below even when at the cap.
        limit = platform_subscription_limit(is_premium)
        existing_count = await self.bot.db.count_platform_subscriptions(guild.id, platform)

        poll = desired_poll_interval(platform, is_premium)
        reply = await self.feeds.subscribe(platform, identifier, poll)

        if not reply.get("ok"):
            return False, reply

        target_id = reply.get("target_id")
        if not target_id:
            return False, {"ok": False, "error": "internal_error"}

        # Enforce the quota. Re-adding a target the guild already follows is an
        # update (always allowed); a *new* target over the cap is rejected — and
        # we reconcile so the just-issued service subscription isn't orphaned.
        if existing_count >= limit:
            already = await self.bot.db.get_social_subscription(guild.id, platform, target_id)
            if not already:
                await self._reconcile_target(platform, target_id)
                code = "limit_reached_premium" if is_premium else "limit_reached_free"
                return False, {"ok": False, "error": code, "limit": limit}

        await self.bot.db.add_social_subscription(
            guild_id=guild.id,
            platform=platform,
            target_id=target_id,
            channel_id=channel_id,
            identifier=identifier,
            display_name=reply.get("display_name"),
            avatar_url=reply.get("avatar_url"),
            message=custom_message(platform, message),
            embed_color=embed_color,
            show_avatar=show_avatar,
            show_media=show_media,
            mention_role_ids=role_ids or [],
            content_types=content_types,
            description_length=description_length,
            poll_interval=poll,
            created_by=created_by,
        )
        # Minimal stored config so the module can be paused from /config.
        try:
            await ensure_module_config(self.bot, guild.id)
        except Exception:
            logger.warning("[Social] Could not store the module config", exc_info=True)
        return True, reply

    async def remove_subscription(self, guild_id: int, platform: str, target_id: str) -> None:
        """Delete a guild's subscription and reconcile with the service."""
        await self.bot.db.remove_social_subscription(guild_id, platform, target_id)
        await self._reconcile_target(platform, target_id)

    async def _reconcile_target(self, platform: str, target_id: str) -> None:
        """Tell the service whether a target should be kept or removed.

        Must be called AFTER the guild's row has been deleted from the DB.
        """
        remaining = await self.bot.db.count_target_guilds(platform, target_id)
        if remaining == 0:
            # No guild left -> fully remove the target.
            await self.feeds.unsubscribe(platform, target_id)
            return

        # Other guilds still follow it: keep it alive with the most demanding
        # (smallest) remaining interval. We must ALWAYS pass a non-None interval
        # here — omitting it would tell the service to remove the target. For
        # realtime platforms (no stored interval) the value is just a sentinel
        # the service ignores.
        min_interval = await self.bot.db.get_target_min_poll_interval(platform, target_id)
        if min_interval is None:
            min_interval = REALTIME_KEEP_INTERVAL
        await self.feeds.unsubscribe(platform, target_id, poll_interval=min_interval)

    async def handle_backend_task(self, action: str, guild_id: int, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Execute a subscription action requested by the backend (moddy:tasks).

        Centralises the contract so the backend never has to duplicate the
        subscribe/DB logic — it just pushes a task. Returns a result dict that
        the bot relays on `moddy:dashboard` (correlated by ``request_id``).

        Supported actions / payload fields:
          - ``subscribe``:   platform, identifier, channel_id, role_ids?, message?,
                             content_types?, description_length?, created_by?
          - ``unsubscribe`` / ``remove``: platform, target_id
          - ``update``:      platform, target_id, + any of channel_id, message,
                             mention_role_ids, content_types,
                             description_length, enabled (DB-only)

        ``content_types`` is a list of the platform's types; empty = all of them.
        """
        platform = payload.get("platform")

        if action == "subscribe":
            guild = self.bot.get_guild(guild_id)
            if not guild:
                return {"ok": False, "error": "guild_not_found"}
            if not platform or not payload.get("identifier") or not payload.get("channel_id"):
                return {"ok": False, "error": "missing_fields"}
            ok, reply = await self.add_subscription(
                guild=guild,
                platform=platform,
                identifier=str(payload["identifier"]),
                channel_id=int(payload["channel_id"]),
                role_ids=[int(r) for r in payload.get("role_ids", [])],
                message=payload.get("message"),
                embed_color=payload.get("embed_color"),
                show_avatar=bool(payload.get("show_avatar", True)),
                show_media=bool(payload.get("show_media", True)),
                content_types=payload.get("content_types"),
                description_length=payload.get("description_length"),
                created_by=payload.get("created_by"),
            )
            return {
                "ok": ok,
                "platform": platform,
                "target_id": reply.get("target_id"),
                "display_name": reply.get("display_name"),
                "avatar_url": reply.get("avatar_url"),
                "error": reply.get("error"),
            }

        if action in ("unsubscribe", "remove"):
            target_id = payload.get("target_id")
            if not platform or not target_id:
                return {"ok": False, "error": "missing_fields"}
            await self.remove_subscription(guild_id, platform, str(target_id))
            return {"ok": True, "removed": True, "platform": platform, "target_id": target_id}

        if action == "update":
            target_id = payload.get("target_id")
            if not platform or not target_id:
                return {"ok": False, "error": "missing_fields"}
            fields: Dict[str, Any] = {}
            if "channel_id" in payload and payload["channel_id"] is not None:
                fields["channel_id"] = int(payload["channel_id"])
            if "message" in payload:
                fields["message"] = custom_message(platform, payload["message"])
            if "embed_color" in payload:
                fields["embed_color"] = payload["embed_color"]
            if "show_avatar" in payload:
                fields["show_avatar"] = bool(payload["show_avatar"])
            if "show_media" in payload:
                fields["show_media"] = bool(payload["show_media"])
            if "mention_role_ids" in payload:
                fields["mention_role_ids"] = [int(r) for r in payload["mention_role_ids"]]
            if "content_types" in payload:
                try:
                    fields["content_types"] = normalize_content_types(
                        platform, payload["content_types"])
                except ValueError:
                    return {"ok": False, "error": "invalid_content_types"}
            if "description_length" in payload:
                try:
                    fields["description_length"] = normalize_description_length(
                        payload["description_length"])
                except ValueError:
                    return {"ok": False, "error": "invalid_description_length"}
            if "enabled" in payload:
                fields["enabled"] = bool(payload["enabled"])
            if not fields:
                return {"ok": False, "error": "missing_fields"}
            ok = await self.bot.db.update_social_subscription(guild_id, platform, str(target_id), **fields)
            return {"ok": ok, "platform": platform, "target_id": target_id}

        return {"ok": False, "error": "unknown_action"}

    # ------------------------------------------------------------------ #
    # Dispatch
    # ------------------------------------------------------------------ #
    async def _dispatch_event(self, event: Dict[str, Any]) -> None:
        """Send a notification event to every guild that follows the target."""
        platform = event.get("platform")
        target_id = event.get("target_id")
        if not platform or not target_id:
            return

        followers = await self.bot.db.get_target_followers(platform, target_id)
        if not followers:
            return

        followers = [sub for sub in followers if accepts_event(sub, event)]
        results = await asyncio.gather(*(self._deliver(sub, event) for sub in followers))
        self._log_delivery(event, sum(results), len(followers))

    async def _deliver(self, sub: Dict[str, Any], event: Dict[str, Any]) -> bool:
        """Send one event to one follower. Never raises: one follower (deleted
        channel, broken row, a failing locale lookup...) costs that one only."""
        async with self._sending:
            try:
                return await self._dispatch_to(sub, event)
            except discord.Forbidden:
                self._warn_once(sub, "Missing permissions to post")
            except discord.NotFound:
                self._warn_once(sub, "Channel no longer exists")
            except Exception as e:
                logger.error(
                    f"[Social] Failed to dispatch event to guild {sub.get('guild_id')}: {e}",
                    exc_info=True,
                )
        return False

    @staticmethod
    def _log_delivery(event: Dict[str, Any], sent: int, followers: int) -> None:
        """One line per event with its three dates: published, detected, sent."""
        now = time.time()
        published = parse_event_time(event.get("published_at"))
        detected = parse_event_time(event.get("detected_at"))
        detection = round(detected - published, 1) if published and detected else None
        total = round(now - published, 1) if published else None
        logger.info(
            "[Social] delivered %s to %d/%d server(s): detected after %ss, sent after %ss",
            event.get("event_id"), sent, followers, detection, total,
            extra={
                "social_event": event.get("event_id"), "platform": event.get("platform"),
                "published_at": event.get("published_at"), "detected_at": event.get("detected_at"),
                "sent_at": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"),
                "detection_seconds": detection, "total_seconds": total,
                "via": event.get("via", "poll"),
            },
        )

    def _warn_once(self, sub: Dict[str, Any], reason: str) -> None:
        """Log an unusable destination once, not once per notification."""
        key = (sub.get("guild_id"), sub.get("channel_id"), reason)
        if key in self._warned:
            return
        if len(self._warned) > 2000:
            self._warned.clear()
        self._warned.add(key)
        logger.warning(
            f"[Social] {reason} in channel {sub.get('channel_id')} (guild {sub.get('guild_id')})")

    async def _dispatch_to(self, sub: Dict[str, Any], event: Dict[str, Any]) -> bool:
        """Post the notification. False when this server must not or cannot get it."""
        guild = self.bot.get_guild(sub["guild_id"])
        if not guild:
            return False
        try:
            if await is_guild_paused(self.bot, guild.id):
                return False
        except Exception:
            logger.warning("[Social] Could not read the state of guild %s", guild.id, exc_info=True)
        channel = guild.get_channel_or_thread(sub["channel_id"])
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            return False
        # Send Messages is checked IN the channel (Send Messages in Threads in
        # a thread). A channel that denies the bot, hides itself from it, or an
        # archived-and-locked thread is skipped without a 403.
        if guild.me is not None and not can_act_in(channel, guild.me, ["send_messages"]):
            self._warn_once(sub, "Missing permissions to post")
            return False

        locale = await guild_locale(self.bot, guild)
        view, allowed = build_notification_view(event, sub, locale)
        await channel.send(view=view, allowed_mentions=allowed)
        return True

    # ------------------------------------------------------------------ #
    # Guild cleanup
    # ------------------------------------------------------------------ #
    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild):
        """Drop a guild's subscriptions and reconcile each affected target."""
        try:
            pairs = await self.bot.db.delete_guild_social_subscriptions(guild.id)
            for platform, target_id in pairs:
                await self._reconcile_target(platform, target_id)
            if pairs:
                logger.info(f"[Social] Cleaned up {len(pairs)} subscriptions for guild {guild.id}")
        except Exception as e:
            logger.error(f"[Social] Error cleaning up guild {guild.id}: {e}", exc_info=True)


async def setup(bot):
    await bot.add_cog(SocialNotifications(bot))
