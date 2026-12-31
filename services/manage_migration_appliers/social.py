"""Subscriptions go through the feeds service, which only reports what is
published after the subscription: nothing old is sent again."""

from __future__ import annotations

from core.managemigration.base import ConversionError
from modules.social_notifications import ensure_module_config

#: The service did not answer: the whole module is retried later.
TRANSIENT = ("service_unavailable", "timeout")


async def apply(bot, guild, conversion) -> None:
    rows = conversion.rows.get("subscriptions")
    if not rows:
        return
    cog = bot.get_cog("SocialNotifications")
    if cog is None:
        raise ConversionError("social_service_unavailable")
    existing = await bot.db.list_social_subscriptions(guild.id)
    done = 0
    queue, spares = list(rows), list(conversion.rows.get("spare_subscriptions") or [])
    while queue:
        row = queue.pop(0)
        platform = row["platform"]
        ok, reply = await cog.add_subscription(
            guild=guild, platform=platform, identifier=row["identifier"],
            channel_id=row["channel_id"], role_ids=row["role_ids"], message=row["message"],
            embed_color=row["embed_color"], show_avatar=row["show_avatar"],
            show_media=row["show_media"], content_types=row.get("content_types"),
            created_by=None)
        if not ok:
            error = str(reply.get("error") or "")
            if error in TRANSIENT:
                raise ConversionError("social_service_unavailable")
            code = "social_over_limit" if error.startswith("limit_reached") \
                else "social_unresolved"
            conversion.report.miss(code, name=row["name"], platform=platform)
            if code == "social_unresolved" and spares:
                # A closed channel leaves its place to the next one.
                spare = spares.pop(0)
                line = {"code": "social_over_limit",
                        "params": {"name": spare["name"], "platform": spare["platform"]}}
                if line in conversion.report.missing:
                    conversion.report.missing.remove(line)
                queue.append(spare)
            continue
        done += 1
        if conversion.paused:
            # Both platforms share one module: what was off is paused one by one.
            await bot.db.update_social_subscription(
                guild.id, platform, reply["target_id"], enabled=False)
    conversion.report.moved.pop("subscriptions", None)
    if not done:
        # Never "done": Manage would stop announcing while nothing replaces it.
        raise ConversionError("social_none_moved")
    conversion.report.count("subscriptions", done)
    if not existing:
        await ensure_module_config(bot, guild.id)


APPLIERS = {"youtube": apply, "twitch": apply}
