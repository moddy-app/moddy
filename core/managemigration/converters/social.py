"""Manage ``youtube`` + ``twitch`` -> Moddy ``social_notifications``.

The subscriptions live in a table and are created through the feeds service by
the applier, so there is no config here: only ``rows["subscriptions"]``.
"""

from __future__ import annotations

from modules.social_notifications import MAX_MESSAGE_LENGTH, platform_subscription_limit

from ..base import Conversion, Converter, snowflake, text, usable_channel, usable_role
from ._common import items, mapping, part

MODULE = "social_notifications"
CONTENT_TYPES = {"video", "short", "live"}


def _message(settings):
    """``(message or None, embed colour or None, show_avatar, show_media)``."""
    embed = mapping(settings.get("embed"))
    color, avatar, media = None, True, True
    if settings.get("messageType") == "embed":
        footer = text(embed.get("footer"), 500)
        title = text(embed.get("title"), 300)
        lines = [text(embed.get("content"), 1000), f"## {title}" if title else "",
                 text(embed.get("description"), 1000), f"-# {footer}" if footer else ""]
        message = "\n".join(line for line in lines if line)
        if message and "{url}" not in message:
            message += "\n{url}"
        raw = embed.get("color")
        if isinstance(raw, str):
            raw = int(raw.lstrip("#"), 16) if len(raw.lstrip("#")) == 6 and all(
                c in "0123456789abcdefABCDEF" for c in raw.lstrip("#")) else None
        color = raw if isinstance(raw, int) and 0 <= raw <= 0xFFFFFF else None
        avatar = embed.get("authorEnabled") is not False
        media = embed.get("imageEnabled") is not False
    else:
        message = text(mapping(settings.get("classic")).get("content"), 4000)
    message = message.replace("{channel}", "{author}")[:MAX_MESSAGE_LENGTH]
    return message or None, color, avatar, media


def _convert(platform):
    def convert(source, view, report) -> Conversion:
        data, paused = part(source)
        result = Conversion(report=report, paused=paused)
        default = mapping(data.get("defaultMessage"))
        limit = platform_subscription_limit(view.premium)
        subscriptions, spares = [], []
        for entry in items(data.get("channels")):
            login = text(entry.get("login"), 100)
            external = text(entry.get("channelId"), 100)
            name = text(entry.get("name"), 100, login or external)
            identifier = external if platform == "youtube" else login
            if not identifier:
                report.miss("social_unresolved", name=name or "?", platform=platform)
                continue
            channel = usable_channel(view, entry.get("notifChannelId"), report, "text", "news")
            if channel is None:
                if snowflake(entry.get("notifChannelId")) is None:
                    report.miss("social_no_channel", name=name, platform=platform)
                continue
            # Past the limit a channel is a spare: it takes the place of one that
            # no longer exists (services/manage_migration_appliers/social.py).
            over = len(subscriptions) >= limit
            roles = []
            pings = entry.get("pingRoleIds")
            for value in pings if isinstance(pings, list) else []:
                if value in ("@everyone", "@here") or snowflake(value) == view.guild_id:
                    report.miss("social_everyone_ping", name=name)
                elif (role := usable_role(view, value, report)) is not None:
                    roles.append(role)
            settings = entry if entry.get("useCustomMessage") else default
            message, color, avatar, media = _message(settings)
            # Manage announces videos only when nothing is chosen.
            kinds = [kind for kind in entry.get("contentTypes") or [] if kind in CONTENT_TYPES] \
                if platform == "youtube" else []
            if platform == "youtube" and not kinds:
                kinds = ["video"]
            (spares if over else subscriptions).append({
                "platform": platform, "identifier": identifier, "external_id": external,
                "name": name, "channel_id": channel, "role_ids": list(dict.fromkeys(roles)),
                "message": message, "embed_color": color, "show_avatar": avatar,
                "show_media": media, "content_types": kinds})
        for spare in spares:
            report.miss("social_over_limit", name=spare["name"], platform=platform)
        if subscriptions:
            result.rows["subscriptions"] = subscriptions
            if spares:
                result.rows["spare_subscriptions"] = spares
            report.count("subscriptions", len(subscriptions))
        return result

    return convert


CONVERTERS = (
    Converter("youtube", MODULE, _convert("youtube"), merges=("twitch",)),
    Converter("twitch", MODULE, _convert("twitch"), merges=("youtube",)),
)
