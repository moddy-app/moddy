"""
Social Notifications module.

Posts a Discord notification whenever a followed social account publishes
something new (YouTube video, Twitch live, Bluesky post, RSS article, …).

Architecture
------------
Unlike most modules, the configuration is NOT stored in ``guilds.data.modules``
(JSONB). A single social target is shared by many guilds, and incoming events
must be dispatched by a fast reverse lookup (target -> guilds). That mapping
lives in the dedicated ``social_subscriptions`` table (see db/repositories/social.py).

This ``ModuleBase`` subclass therefore only exists so the module appears in the
``/config`` menu; the real logic lives in:
  - ``cogs/social_notifications.py``        (wiring, dispatch, service commands)
  - ``modules/configs/social_notifications_config.py`` (config UI)
  - ``services/feeds_client.py``            (Redis transport)

Polling intervals
-----------------
The external service clamps the requested ``poll_interval`` to each platform's
bounds. We deliberately request a FAST interval for premium guilds and a
slower-but-reasonable one for free guilds. These values MUST be mirrored in the
backend so both sides agree — see docs/features/SOCIAL_NOTIFICATIONS.md.
"""

import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import discord
from discord import ui

from core.social.message import (
    DEFAULT_DESCRIPTION_LENGTH, MAX_DESCRIPTION_LENGTH, MAX_MESSAGE_LENGTH, PLATFORM_VARIABLES,
    fill_template, format_duration, normalize_description_length,
)
from modules.module_manager import ModuleBase
from utils.emojis import (
    SOCIAL, get_platform_emoji,
    YOUTUBE, TWITCH, BLUESKY, RSS, INSTAGRAM,
)
from utils.i18n import t

logger = logging.getLogger('moddy.modules.social_notifications')


# --------------------------------------------------------------------------- #
# Platform catalogue
# --------------------------------------------------------------------------- #
# ``realtime`` platforms ignore poll_interval (the service pushes in real time).
# ``disabled`` platforms are not yet available on the service side.
# ``avatar`` / ``media`` describe which optional visuals a platform can provide:
#   - ``avatar``: the author profile picture (rendered as a Section thumbnail),
#   - ``media``:  a large preview/cover (rendered as a MediaGallery).
# These gate the two "display option" checkboxes in the config modal.
# ``color`` is the platform's brand colour, used as the notification accent
# (the coloured bar on the left of the Components V2 container) by default.
PLATFORMS: Dict[str, Dict[str, Any]] = {
    "youtube": {"realtime": False, "disabled": False, "color": 0xFF0000, "avatar": True, "media": True},
    "twitch": {"realtime": False, "disabled": False, "color": 0x9146FF, "avatar": True, "media": True},
    "bluesky": {"realtime": True, "disabled": False, "color": 0x1185FE, "avatar": True, "media": False},
    "rss": {"realtime": False, "disabled": False, "color": 0xEE802F, "avatar": False, "media": False},
    "instagram": {"realtime": False, "disabled": True, "color": 0xE1306C, "avatar": True, "media": True},
}

# Order shown in the platform picker.
SUPPORTED_PLATFORMS: List[str] = ["youtube", "twitch", "bluesky", "rss", "instagram"]

# Requested poll interval (seconds) per platform, by tier.
# premium = fastest the platform allows; free = slower but still reasonable.
# Realtime platforms (bluesky) are omitted — interval is ignored by the service.
# >>> KEEP IN SYNC WITH THE BACKEND <<<
POLL_INTERVALS: Dict[str, Dict[str, int]] = {
    "youtube": {"premium": 60, "free": 300},
    "twitch": {"premium": 30, "free": 120},
    "rss": {"premium": 60, "free": 60},
    "instagram": {"premium": 600, "free": 1800},
}

#: What each platform can publish. A subscription may keep only some of them
#: (``content_types``); platforms with a single kind offer no choice.
#: >>> KEEP IN SYNC WITH THE BACKEND <<<
CONTENT_TYPES: Dict[str, List[str]] = {
    "youtube": ["video", "short", "live"],
    "twitch": ["live"],
    "bluesky": ["post"],
    "rss": ["article"],
    "instagram": ["post"],
}


# Per-platform subscription quota: how many distinct accounts a guild may follow
# on a single platform. Premium guilds get a higher cap.
# >>> KEEP IN SYNC WITH THE BACKEND <<<
FREE_PER_PLATFORM_LIMIT = 1
PREMIUM_PER_PLATFORM_LIMIT = 5


def platform_subscription_limit(is_premium: bool) -> int:
    """Max accounts a guild may follow per platform (premium vs free)."""
    return PREMIUM_PER_PLATFORM_LIMIT if is_premium else FREE_PER_PLATFORM_LIMIT


# Default message templates (English). The title is part of the message itself
# (``##`` heading with the platform emoji) so the whole notification is fully
# customizable. ``str`` concatenation keeps the ``{placeholder}`` braces literal
# while still interpolating the emoji constants.
DEFAULT_MESSAGES: Dict[str, str] = {
    "youtube": (
        "## " + YOUTUBE + " New video!\n"
        "{author} just posted a new video on {platform}: « {title} »\n"
        "{url}\n"
        "-# <t:{timestamp}:R>"
    ),
    "twitch": (
        "## " + TWITCH + " Live now!\n"
        "{author} is now live on {platform}: « {title} »\n"
        "{url}\n"
        "-# <t:{timestamp}:R>"
    ),
    "bluesky": (
        "## " + BLUESKY + " New post!\n"
        "{author} just posted on {platform}.\n"
        "{url}\n"
        "-# <t:{timestamp}:R>"
    ),
    "rss": (
        "## " + RSS + " New article!\n"
        "A new article was published: « {title} »\n"
        "{url}\n"
        "-# <t:{timestamp}:R>"
    ),
    "instagram": (
        "## " + INSTAGRAM + " New post!\n"
        "{author} just shared a new post on {platform}.\n"
        "{url}\n"
        "-# <t:{timestamp}:R>"
    ),
}

# Same thing for the content types that would read wrong with the text above.
TYPE_MESSAGES: Dict[tuple, str] = {
    ("youtube", "short"): (
        "## " + YOUTUBE + " New short!\n"
        "{author} just posted a new short on {platform}: « {title} »\n"
        "{url}\n"
        "-# <t:{timestamp}:R>"
    ),
    ("youtube", "live"): (
        "## " + YOUTUBE + " Live now!\n"
        "{author} is now live on {platform}: « {title} »\n"
        "{url}\n"
        "-# <t:{timestamp}:R>"
    ),
}


def is_realtime(platform: str) -> bool:
    return PLATFORMS.get(platform, {}).get("realtime", False)


def is_platform_disabled(platform: str) -> bool:
    return PLATFORMS.get(platform, {}).get("disabled", False)


def platform_color(platform: str) -> int:
    """Brand colour used as the notification accent for a platform."""
    return PLATFORMS.get(platform, {}).get("color", 0x5865F2)


def supports_avatar(platform: str) -> bool:
    """Whether the platform exposes an author avatar (pp as a thumbnail)."""
    return PLATFORMS.get(platform, {}).get("avatar", False)


def supports_media(platform: str) -> bool:
    """Whether the platform exposes a large preview/cover (media gallery)."""
    return PLATFORMS.get(platform, {}).get("media", False)


def content_types(platform: str) -> List[str]:
    """Kinds of content a platform can publish."""
    return CONTENT_TYPES.get(platform, [])


def has_type_choice(platform: str) -> bool:
    return len(content_types(platform)) > 1


def normalize_content_types(platform: str, selected) -> List[str]:
    """Stored form of a selection. An empty list means "everything".

    Everything checked is stored empty too. Raises ``ValueError`` on a type the
    platform does not have.
    """
    selected = set(selected or [])
    known = content_types(platform)
    if selected - set(known):
        raise ValueError(f"unknown content type for {platform}")
    return [] if selected == set(known) else [kind for kind in known if kind in selected]


def accepts_event(subscription: Dict[str, Any], event: Dict[str, Any]) -> bool:
    """Whether the subscription wants this kind of content."""
    wanted = subscription.get("content_types") or []
    return not wanted or event.get("type") in wanted


def get_default_message(platform: str, kind: Optional[str] = None) -> str:
    """Message template used when a subscription has none."""
    return TYPE_MESSAGES.get((platform, kind)) \
        or DEFAULT_MESSAGES.get(platform, DEFAULT_MESSAGES["rss"])


def custom_message(platform: str, message: Optional[str]) -> Optional[str]:
    """``message``, or None when it is one of the platform's default texts.

    The editor opens on the default text: saved untouched, it must stay the
    default, which follows the type of what was published.
    """
    text = (message or "").strip()
    defaults = {get_default_message(platform, kind) for kind in content_types(platform)}
    return None if not text or text in defaults else message


def platform_placeholders(platform: str) -> List[str]:
    """Placeholders advertised in the customization modal for a platform."""
    names = PLATFORM_VARIABLES.get(platform, ["title", "url", "platform", "timestamp"])
    return [f"{{{name}}}" for name in names]


def normalize_identifier(platform: str, raw: str) -> str:
    """Extract a clean handle/identifier from a pasted profile URL.

    The user can paste a full URL (e.g. ``https://www.youtube.com/@juthing_jm``)
    and we turn it into the canonical-ish handle (``@juthing_jm``) per platform.
    Bare handles are returned untouched. RSS feeds are kept **verbatim** (the
    identifier *is* the feed URL). Idempotent — safe to call more than once.
    """
    s = (raw or "").strip()
    if not s or platform == "rss":
        return s

    # Parse as a URL only when it looks like one.
    host, segments = "", []
    if s.startswith("http://") or s.startswith("https://") or "/" in s:
        candidate = s if s.startswith(("http://", "https://")) else "https://" + s
        try:
            parsed = urlparse(candidate)
            host = (parsed.netloc or "").lower()
            segments = [seg for seg in (parsed.path or "").split("/") if seg]
        except Exception:
            host, segments = "", []

    if platform == "youtube":
        if "youtu" in host and segments:
            first = segments[0]
            if first.startswith("@"):
                return first
            if first.lower() in ("channel", "c", "user") and len(segments) >= 2:
                return segments[1]
            return first
        return s

    if platform == "twitch":
        if "twitch.tv" in host and segments:
            return segments[0]
        return s.lstrip("@")

    if platform == "bluesky":
        if "bsky" in host and segments:
            if segments[0].lower() == "profile" and len(segments) >= 2:
                return segments[1]
            return segments[-1]
        return s.lstrip("@")

    if platform == "instagram":
        if "instagram.com" in host and segments:
            return segments[0]
        return s.lstrip("@")

    return s


def desired_poll_interval(platform: str, is_premium: bool) -> Optional[int]:
    """Poll interval the bot should request for a guild following ``platform``.

    Returns ``None`` for realtime/unknown platforms (interval omitted).
    """
    if is_realtime(platform):
        return None
    cfg = POLL_INTERVALS.get(platform)
    if not cfg:
        return None
    return cfg["premium"] if is_premium else cfg["free"]


#: Minimal stored config. Subscriptions live in a table, but a module can only
#: be paused when a config exists (``guilds.data.modules.social_notifications``),
#: and ``state`` is stored next to it.
CONFIG_MARKER = {"configured": True}


async def ensure_module_config(bot, guild_id: int) -> Optional[Dict[str, Any]]:
    """Make sure the guild has the minimal config; return the stored config."""
    manager = getattr(bot, "module_manager", None)
    if manager is None:
        return None
    saved = await manager.get_module_config(guild_id, "social_notifications")
    if saved:
        return saved
    ok, _ = await manager.save_module_config(
        guild_id, "social_notifications", dict(CONFIG_MARKER))
    return dict(CONFIG_MARKER) if ok else None


async def is_guild_paused(bot, guild_id: int) -> bool:
    """True when the guild paused the module (dispatch must skip it)."""
    manager = getattr(bot, "module_manager", None)
    if manager is None:
        return False
    return await manager.get_module_state(guild_id, "social_notifications") == "paused"


class SocialNotificationsModule(ModuleBase):
    """Registration shell so the module appears in ``/config`` (table-backed)."""

    MODULE_ID = "social_notifications"
    MODULE_NAME = "Social Notifications"
    MODULE_DESCRIPTION = "Get notified when social accounts post new content"
    MODULE_EMOJI = SOCIAL
    MODULE_ORDER = 80

    async def load_config(self, config_data: Dict[str, Any]) -> bool:
        # Configuration lives in the social_subscriptions table, not JSONB.
        return True

    async def validate_config(self, config_data: Dict[str, Any]) -> tuple[bool, Optional[str]]:
        return True, None

    def get_default_config(self) -> Dict[str, Any]:
        return {}


# --------------------------------------------------------------------------- #
# Notification rendering (Components V2)
# --------------------------------------------------------------------------- #
def parse_event_time(value: Any) -> Optional[float]:
    """Unix time of a date sent by the service (ISO 8601, or already a number)."""
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str) or not value:
        return None
    if value.isdigit():
        return float(value)
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).timestamp()


def _resolve_timestamp(event: Dict[str, Any]) -> int:
    """Unix timestamp (seconds) for ``{timestamp}``: publication, else now."""
    for key in ("timestamp", "published_at"):
        moment = parse_event_time(event.get(key))
        if moment is not None:
            return int(moment)
    return int(time.time())


#: Thousands separator per server language (narrow no-break space in French).
_THOUSANDS = {"fr": "\u202f", "de": ".", "es-ES": ".", "pt-BR": "."}


def _format_count(value: Any, locale: str) -> str:
    if not isinstance(value, int) or value <= 0:
        return ""
    return f"{value:,}".replace(",", _THOUSANDS.get(locale, ","))


def _event_description(event: Dict[str, Any]) -> str:
    """The post's own text, unable to change the layout of the message.

    It is written by someone outside the server: its markdown (headings, masked
    links, spoilers…) is shown as typed.
    """
    text = event.get("description") or ""
    if not text and event.get("platform") == "bluesky":
        text = event.get("content") or ""
    return re.sub(r"\n\s*\n\s*", "\n\n", text.strip())


def _event_values(event: Dict[str, Any], locale: str) -> Dict[str, str]:
    url = event.get("url") or ""
    return {
        "author": event.get("author_name") or "",
        "title": event.get("title") or "",
        "description": discord.utils.escape_markdown(_event_description(event)),
        "url": url,
        "link": url,
        "type": _type_label(event, locale),
        "duration": format_duration(event.get("duration")),
        "game": event.get("game") or "",
        "viewers": _format_count(event.get("viewers"), locale),
        "thumbnail": event.get("thumbnail") or "",
        "image": event.get("image") or "",
        "author_url": event.get("author_url") or "",
        "platform": (event.get("platform") or "").capitalize(),
        "timestamp": str(_resolve_timestamp(event)),
    }


def _type_label(event: Dict[str, Any], locale: str) -> str:
    kind = event.get("type")
    if kind not in content_types(event.get("platform") or ""):
        kind = "default"
    return t(f"modules.social_notifications.notify.type.{kind}", locale=locale)


def build_notification_view(
    event: Dict[str, Any],
    subscription: Dict[str, Any],
    locale: str,
) -> tuple[ui.LayoutView, discord.AllowedMentions]:
    """Build the Components V2 notification message for one guild.

    The container holds **only** the user's message (their custom template or
    the platform default) — no extra bot-authored text. Optional visuals:
      - the author avatar as a Section thumbnail (if enabled + available),
      - a large media preview as a MediaGallery (if enabled + available).

    Role mentions are placed **outside** the container, above it. The accent
    colour is the subscription's ``embed_color`` or the platform default.

    Returns ``(view, allowed_mentions)``.
    """
    platform = event.get("platform", "")

    url = event.get("url")
    media = event.get("thumbnail")
    avatar = event.get("author_avatar") or subscription.get("avatar_url")

    # Message: user's custom template, or the platform default. This is the
    # ONLY text rendered in the notification.
    kind = event.get("type")
    template = custom_message(platform, subscription.get("message")) \
        or get_default_message(platform, kind)
    text = fill_template(template, _event_values(event, locale),
                         subscription.get("description_length") or DEFAULT_DESCRIPTION_LENGTH)

    color_int = subscription.get("embed_color")
    if color_int is None:
        color_int = platform_color(platform)

    show_avatar = bool(
        subscription.get("show_avatar", True) and supports_avatar(platform) and avatar
    )
    show_media = bool(
        subscription.get("show_media", True) and supports_media(platform) and media
    )

    view = ui.LayoutView(timeout=None)

    # 1. Role mentions — OUTSIDE the container, above it.
    role_ids = subscription.get("mention_role_ids") or []
    if role_ids:
        mentions = " ".join(f"<@&{rid}>" for rid in role_ids)
        view.add_item(ui.TextDisplay(mentions))

    container = ui.Container(accent_colour=discord.Colour(color_int))

    # 2. The message. With the avatar as a Section thumbnail (top, beside the
    #    text — same integration pattern as /user) when enabled.
    if text:
        if show_avatar:
            container.add_item(
                ui.Section(ui.TextDisplay(text), accessory=ui.Thumbnail(media=avatar))
            )
        else:
            container.add_item(ui.TextDisplay(text))

    # 3. Large media preview (video/stream cover) at the bottom.
    if show_media:
        container.add_item(ui.MediaGallery(discord.MediaGalleryItem(media=media)))

    view.add_item(container)

    # 4. Link button under the container — always present when we have a URL,
    #    with a platform-adapted label (reuses the notify.open.* labels).
    if url:
        known = content_types(platform)
        open_type = kind if kind in known else (known[0] if known else "default")
        open_label = t(f"modules.social_notifications.notify.open.{open_type}", locale=locale)
        row = ui.ActionRow()
        row.add_item(ui.Button(label=open_label, style=discord.ButtonStyle.link, url=url))
        view.add_item(row)

    # Only the chosen roles: the text also carries words written by someone else.
    allowed = discord.AllowedMentions(
        everyone=False, users=False, roles=[discord.Object(rid) for rid in role_ids])
    return view, allowed


# --------------------------------------------------------------------------- #
# Test send (/config "Send a test" button, modules/configs/_test_send.py)
# --------------------------------------------------------------------------- #
def _profile_url(subscription: Dict[str, Any]) -> Optional[str]:
    """Best public link to the followed account, for the test's link button."""
    platform = subscription.get("platform")
    target = subscription.get("target_id") or ""
    handle = (subscription.get("identifier") or target).lstrip("@")
    if platform == "youtube":
        return f"https://www.youtube.com/channel/{target}" if target.startswith("UC") \
            else f"https://www.youtube.com/@{handle}"
    if platform == "twitch":
        return f"https://www.twitch.tv/{handle}"
    if platform == "bluesky":
        return f"https://bsky.app/profile/{target or handle}"
    if platform == "instagram":
        return f"https://www.instagram.com/{handle}"
    if platform == "rss":
        url = subscription.get("identifier") or ""
        return url if url.startswith(("http://", "https://")) else None
    return None


def sample_event(subscription: Dict[str, Any], locale: str) -> Dict[str, Any]:
    """A made-up post from the followed account, for a test notification.

    Every variable has a value, so a message under test shows all its lines.
    """
    platform = subscription.get("platform", "")
    kinds = subscription.get("content_types") or content_types(platform)
    return {
        "platform": platform,
        "type": kinds[0] if kinds else None,
        "description": t("modules.social_notifications.test.sample_description", locale=locale),
        "duration": 754,
        "game": "Just Chatting",
        "viewers": 1234,
        "author_url": _profile_url(subscription),
        "target_id": subscription.get("target_id"),
        "author_name": subscription.get("display_name") or subscription.get("identifier") or "",
        "author_avatar": subscription.get("avatar_url"),
        "title": t("modules.social_notifications.test.sample_title", locale=locale),
        "url": _profile_url(subscription),
        "timestamp": int(time.time()),
    }


async def send_test(bot, guild: discord.Guild, member: discord.Member,
                    ref: str, locale: str):
    """Post one notification right now with a sample post from the account.

    ``ref`` is the subscription row id. Rendered exactly like a real post; the
    roles it would mention are shown but not notified.
    """
    from modules.configs._test_send import TestResult, add_test_marker
    from utils.bot_permissions import can_act_in

    subscriptions = await bot.db.list_social_subscriptions(guild.id)
    sub = next((s for s in subscriptions if str(s.get("id")) == str(ref)), None)
    if sub is None:
        return TestResult("not_found")

    channel = guild.get_channel_or_thread(sub.get("channel_id") or 0)
    if not isinstance(channel, (discord.TextChannel, discord.Thread)):
        return TestResult("channel_missing", sub.get("channel_id"))
    if guild.me is not None and not can_act_in(channel, guild.me, ["send_messages"]):
        return TestResult("no_permission", channel.id)

    view, _ = build_notification_view(sample_event(sub, locale), sub, locale)
    add_test_marker(view, member, locale)
    try:
        await channel.send(view=view, allowed_mentions=discord.AllowedMentions.none())
    except discord.Forbidden:
        return TestResult("no_permission", channel.id)
    except discord.NotFound:
        return TestResult("channel_missing", channel.id)
    return TestResult("sent_channel", channel.id)
