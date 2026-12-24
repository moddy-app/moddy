"""
Welcome Channel module — welcome messages posted in public channels.

Rework (Components V2)
----------------------
The module used to configure a single channel and an optional ``discord.Embed``.
It now stores a **list** of welcome messages (max ``MAX_WELCOME_MESSAGES`` per
guild, all users combined), each one rendering as a Components V2 container:

  - a fully customizable message (placeholders such as ``{user}``, ``{server}``…),
  - an accent colour (the coloured bar on the left of the container),
  - its own target channel,
  - an individual enabled/paused switch.

Configuration lives in ``guilds.data.modules.welcome_channel`` (JSONB) — see
docs/features/WELCOME_MESSAGES.md for the full schema and the backend/dashboard contract.

Legacy (v1) configurations are migrated on read by :func:`normalize_config`, so
a guild that configured the old single-channel + embed version keeps its channel
and its message text.

Welcome image
-------------
Each message can carry an optional generated banner (member avatar, name, a line
of text, on a card lit by a colour or filled with an uploaded picture), stored in the
entry's ``image`` object. The banner is rendered by ``core/tools/welcome_image.py``,
attached to the message and shown inside the same container through a media
gallery. The image is **never** allowed to cost the welcome message: any failure
(missing background, broken avatar, timeout, no Attach Files permission) sends
the message without it and logs the reason.
"""

import asyncio
import io
import logging
import secrets
import time
from typing import Any, Callable, Dict, List, Literal, Optional, Tuple

import discord
from discord import ui
from pydantic import BaseModel, Field

from modules.config_schema import AUTO_ACTOR, AUTO_NOW, FREE_TEXT, READ_ONLY
from modules.module_manager import ModuleBase
from core.tools import welcome_image as wimg
from utils.bot_permissions import can_act_in, channel_map, channel_validation_error
from utils.emojis import WAVING_HAND
from utils.i18n import t

logger = logging.getLogger('moddy.modules.welcome_channel')


# --------------------------------------------------------------------------- #
# Limits & constants
# --------------------------------------------------------------------------- #
# Hard cap on welcome messages per guild — ALL users combined, not per user.
# >>> KEEP IN SYNC WITH THE BACKEND (dashboard enforces the same cap) <<<
MAX_WELCOME_MESSAGES = 5

# Max length of a single welcome message template.
MAX_MESSAGE_LENGTH = 1500

# Accent colour used when a message defines none (Discord blurple).
DEFAULT_ACCENT_COLOR = 0x5865F2

# Current config schema version stored in the DB.
CONFIG_VERSION = 2

# Placeholders understood inside a welcome message template. Substitution is
# done with plain ``str.replace`` (never ``str.format``) so a user typing a
# stray ``{`` in their message can never raise.
PLACEHOLDERS: Tuple[str, ...] = (
    "{server}",         # server name
    "{user}",           # user mention
    "{display_name}",   # user display name (nickname / global name)
    "{username}",       # user account name
    "{member_count}",   # member count after the join
    "{timestamp}",      # join time, unix seconds — use as <t:{timestamp}:R>
)

# Channel types a welcome message may target.
CHANNEL_TYPES = [discord.ChannelType.text, discord.ChannelType.news]

# --- Welcome image -------------------------------------------------------- #
# >>> KEEP IN SYNC WITH THE BACKEND (dashboard enforces the same limits) <<<
# Max length of the line of text written on the banner (after placeholders).
MAX_IMAGE_TEXT_LENGTH = 60

# Name of the attachment the container's media gallery points at.
IMAGE_FILENAME = "welcome.png"

# Background kinds, styles and presets (single source: core/tools/welcome_image.py).
IMAGE_BACKGROUND_TYPES = wimg.BACKGROUND_TYPES
IMAGE_STYLES = wimg.STYLES
IMAGE_PRESETS = tuple(wimg.BACKGROUND_PRESETS)
DEFAULT_IMAGE_PRESET = wimg.DEFAULT_PRESET

# Rendering budget: at most this many banners are drawn at once (a raid must
# not starve the event loop's thread pool) and none may take longer than this.
IMAGE_MAX_CONCURRENT = 2
IMAGE_RENDER_TIMEOUT = 15.0
AVATAR_DOWNLOAD_TIMEOUT = 5.0

_render_slots: Optional[asyncio.Semaphore] = None


def get_default_message(locale: str = 'en-US') -> str:
    """The pre-filled welcome message, translated.

    Fetched WITHOUT kwargs so the literal ``{placeholder}`` braces survive
    (``i18n.t`` only runs ``str.format`` when kwargs are passed).
    """
    return t('modules.welcome_channel.default_message', locale=locale)


def new_message_id() -> str:
    """Stable, collision-resistant id for a welcome message entry."""
    return f"wm_{secrets.token_hex(4)}"


# --------------------------------------------------------------------------- #
# Config normalization (v1 -> v2)
# --------------------------------------------------------------------------- #
def normalize_config(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Return the v2 config shape, migrating a legacy v1 config if needed.

    v1 stored a single ``channel_id`` + ``message_template`` (+ embed_* keys
    that the rework drops). It becomes a one-entry ``messages`` list so an
    existing guild never loses its welcome channel. Pure function: it does not
    write anything back — the migrated shape is persisted the next time the
    guild saves from ``/config``.
    """
    if not raw:
        return {'version': CONFIG_VERSION, 'messages': []}

    messages = raw.get('messages')
    if isinstance(messages, list):
        return {
            'version': CONFIG_VERSION,
            'messages': [_normalize_entry(e) for e in messages if isinstance(e, dict)],
        }

    # --- legacy v1 ---
    channel_id = raw.get('channel_id')
    if not channel_id:
        return {'version': CONFIG_VERSION, 'messages': []}

    return {
        'version': CONFIG_VERSION,
        'messages': [_normalize_entry({
            'id': new_message_id(),
            'channel_id': channel_id,
            'message': raw.get('message_template') or get_default_message(),
            'accent_color': raw.get('embed_color') or DEFAULT_ACCENT_COLOR,
            'enabled': True,
        })],
    }


def _normalize_entry(entry: Dict[str, Any]) -> Dict[str, Any]:
    """Fill in the defaults of a single welcome-message entry."""
    accent = entry.get('accent_color')
    if not isinstance(accent, int):
        accent = None
    return {
        'id': entry.get('id') or new_message_id(),
        'channel_id': entry.get('channel_id'),
        'message': entry.get('message') or '',
        'accent_color': accent,
        'enabled': bool(entry.get('enabled', True)),
        'image': normalize_image(entry.get('image')),
        'created_by': entry.get('created_by'),
        'created_at': entry.get('created_at'),
    }


def default_image_config() -> Dict[str, Any]:
    """The ``image`` object of an entry that never configured one (disabled)."""
    return {
        'enabled': False,
        'style': wimg.DEFAULT_STYLE,
        'background_type': wimg.BG_PRESET,
        'background_preset': DEFAULT_IMAGE_PRESET,
        'background_color': None,
        'background_image': None,
        'text': '',
    }


def normalize_image(raw: Any) -> Dict[str, Any]:
    """The v2 ``image`` object, with every default filled in.

    Lenient on shape (a missing or malformed object is the disabled default, an
    unknown style, type or preset falls back), strict on nothing: range and existence
    checks belong to :meth:`WelcomeChannelModule.validate_config`.
    """
    result = default_image_config()
    if not isinstance(raw, dict):
        return result

    result['enabled'] = bool(raw.get('enabled', False))
    if raw.get('style') in IMAGE_STYLES:
        result['style'] = raw['style']
    if raw.get('background_type') in IMAGE_BACKGROUND_TYPES:
        result['background_type'] = raw['background_type']
    if raw.get('background_preset') in wimg.BACKGROUND_PRESETS:
        result['background_preset'] = raw['background_preset']

    color = raw.get('background_color')
    result['background_color'] = color if isinstance(color, int) and not isinstance(color, bool) else None

    digest = raw.get('background_image')
    result['background_image'] = digest if isinstance(digest, str) and digest else None

    text = raw.get('text')
    result['text'] = text.strip() if isinstance(text, str) else ''
    return result


def image_color(image: Optional[Dict[str, Any]]) -> int:
    """The colour (``0xRRGGBB``) that lights the image, preset or custom."""
    image = normalize_image(image)
    if image['background_type'] != wimg.BG_PRESET and image['background_color'] is not None:
        return image['background_color']
    r, g, b = wimg.preset_rgb(image['background_preset'])
    return (r << 16) | (g << 8) | b


def entry_image_enabled(entry: Dict[str, Any]) -> bool:
    """True when the entry asks for a welcome image."""
    image = entry.get('image')
    return isinstance(image, dict) and bool(image.get('enabled'))


def entry_accent_color(entry: Dict[str, Any]) -> int:
    """Accent colour of an entry, falling back to the module default."""
    accent = entry.get('accent_color')
    return accent if isinstance(accent, int) else DEFAULT_ACCENT_COLOR


# --------------------------------------------------------------------------- #
# Rendering (Components V2)
# --------------------------------------------------------------------------- #
def format_message(template: str, member: discord.Member,
                   guild: discord.Guild) -> str:
    """Substitute the supported placeholders inside a message template."""
    joined_at = getattr(member, 'joined_at', None)
    timestamp = int(joined_at.timestamp()) if joined_at else int(time.time())

    replacements = {
        "{server}": guild.name,
        "{user}": member.mention,
        "{display_name}": member.display_name,
        "{username}": member.name,
        "{member_count}": str(guild.member_count or 0),
        "{timestamp}": str(timestamp),
    }
    for key, value in replacements.items():
        template = template.replace(key, str(value))
    return template


def format_image_text(template: str, member: discord.Member,
                      guild: discord.Guild) -> str:
    """Substitute the placeholders of the text written on the banner.

    Same plain ``str.replace`` as :func:`format_message`. A mention cannot be
    drawn, so ``{user}`` is the display name here; ``{timestamp}`` has no
    meaning on a picture and is left untouched like any unknown token.
    """
    replacements = {
        "{server}": guild.name,
        "{user}": member.display_name,
        "{display_name}": member.display_name,
        "{username}": member.name,
        "{member_count}": str(guild.member_count or 0),
    }
    for key, value in replacements.items():
        template = template.replace(key, str(value))
    return template


def build_welcome_view(entry: Dict[str, Any], member: discord.Member,
                       guild: discord.Guild, image_filename: Optional[str] = None,
                       image_description: Optional[str] = None,
                       ) -> Tuple[ui.LayoutView, discord.AllowedMentions]:
    """Build the Components V2 message for one welcome entry.

    The container holds the guild's own text — no bot-authored extras — inside
    an accent-coloured container, followed by the welcome image when
    ``image_filename`` names an attachment of the same message. Returns
    ``(view, allowed_mentions)``.
    """
    text = format_message(entry.get('message') or '', member, guild).strip()

    view = ui.LayoutView(timeout=None)
    container = ui.Container(accent_colour=discord.Colour(entry_accent_color(entry)))
    container.add_item(ui.TextDisplay(text or member.mention))
    if image_filename:
        container.add_item(ui.MediaGallery(discord.MediaGalleryItem(
            media=f"attachment://{image_filename}",
            description=image_description[:1000] if image_description else None,
        )))
    view.add_item(container)

    # Only the joining member may be pinged: never roles, never @everyone.
    allowed = discord.AllowedMentions(everyone=False, roles=False, users=[member])
    return view, allowed


# --------------------------------------------------------------------------- #
# Config schema (P2-03): the stored JSON, for the shades
# --------------------------------------------------------------------------- #
class WelcomeImageSettings(BaseModel):
    model_config = {"extra": "allow"}

    enabled: bool = Field(False, description="Attach the generated welcome image.")
    style: Literal[IMAGE_STYLES] = Field(  # type: ignore[valid-type]
        wimg.DEFAULT_STYLE,
        description="Look of the image. glow: dark card, lit ring; simple: plain colour; "
                    "centered: avatar above the text; portrait: large avatar on the left.")
    background_type: Literal["preset", "color", "image", "avatar"] = Field(
        "preset", description="Preset colour, custom colour, the picture uploaded in /config, or "
                              "avatar: a colour taken from each new member's avatar.")
    background_preset: Literal[IMAGE_PRESETS] = Field(  # type: ignore[valid-type]
        DEFAULT_IMAGE_PRESET, description="Used by the preset type.")
    background_color: Optional[int] = Field(
        None, ge=0, le=0xFFFFFF, description="Used by the color type, and by avatar when it has no "
                                      "colour. An integer (0xRRGGBB).")
    background_image: Optional[str] = Field(None, json_schema_extra=READ_ONLY)
    text: str = Field(
        "", max_length=MAX_IMAGE_TEXT_LENGTH, json_schema_extra=FREE_TEXT,
        description="Line under the member's name; empty = default. Same placeholders as "
                    "the message, except {timestamp}.")


class WelcomeMessageEntry(BaseModel):
    model_config = {"extra": "allow"}

    id: str = Field(json_schema_extra=READ_ONLY)
    channel_id: Optional[int] = Field(
        None, description="Text or announcement channel id where the message is posted.")
    message: str = Field(
        "", max_length=MAX_MESSAGE_LENGTH, json_schema_extra=FREE_TEXT,
        description="The message. Placeholders: " + ", ".join(PLACEHOLDERS)
                    + " (use <t:{timestamp}:R> for a relative time).")
    accent_color: Optional[int] = Field(
        None, ge=0, le=0xFFFFFF, description="Colour of the bar, as an integer (0xRRGGBB).")
    enabled: bool = Field(True, description="false pauses this message only.")
    image: WelcomeImageSettings = Field(
        default_factory=WelcomeImageSettings,
        description="Generated picture (avatar, name, one line of text) under the message.")
    created_by: Optional[int] = Field(None, json_schema_extra=AUTO_ACTOR)
    created_at: Optional[str] = Field(None, json_schema_extra=AUTO_NOW)


class WelcomeChannelConfig(BaseModel):
    """``guilds.data.modules.welcome_channel`` (see docs/features/WELCOME_MESSAGES.md)."""

    model_config = {"extra": "allow"}

    version: int = Field(CONFIG_VERSION, json_schema_extra=READ_ONLY)
    messages: List[WelcomeMessageEntry] = Field(
        default_factory=list, max_length=MAX_WELCOME_MESSAGES,
        description=f"Welcome messages posted when a member joins (at most "
                    f"{MAX_WELCOME_MESSAGES}).")


# --------------------------------------------------------------------------- #
# Welcome image (best effort: never costs the message)
# --------------------------------------------------------------------------- #
class WelcomeImageUnavailable(Exception):
    """The configured background cannot be used (missing row, stale hash)."""


def _slots() -> asyncio.Semaphore:
    """Process-wide limit on simultaneous renders (created on first use)."""
    global _render_slots
    if _render_slots is None:
        _render_slots = asyncio.Semaphore(IMAGE_MAX_CONCURRENT)
    return _render_slots


async def _read_avatar(member: discord.Member) -> Optional[bytes]:
    """The member's server avatar (else their account avatar) as PNG bytes."""
    try:
        asset = member.display_avatar.replace(size=512, static_format="png")
        return await asyncio.wait_for(asset.read(), AVATAR_DOWNLOAD_TIMEOUT)
    except Exception as exc:  # noqa: BLE001 - the banner draws a lettered disc instead
        logger.info(f"Welcome image: avatar of {member.id} unavailable ({exc!r})")
        return None


async def _load_background(bot, guild_id: int, entry: Dict[str, Any]) -> "wimg.Background":
    """Colour tuple or stored picture bytes for the entry's background."""
    image = entry.get('image') or {}
    kind = image.get('background_type')
    if kind == wimg.BG_IMAGE:
        digest = image.get('background_image')
        row = await bot.db.get_welcome_image(guild_id, entry['id']) if digest else None
        if not row or row.get('sha256') != digest:
            raise WelcomeImageUnavailable(
                f"background {digest!r} of message {entry['id']} is not stored")
        return row['data']
    return wimg.int_to_rgb(image_color(image))


async def render_entry_image(bot, entry: Dict[str, Any], member: discord.Member,
                             guild: discord.Guild) -> Optional[Tuple[discord.File, str]]:
    """Draw the welcome image of ``entry`` for ``member``.

    Returns ``(file, description)`` — the attachment and its alt text — or
    ``None`` when the entry has no image or anything went wrong (logged, never
    raised): the welcome message must go out either way.
    """
    if not entry_image_enabled(entry):
        return None
    try:
        return await asyncio.wait_for(
            _render_entry_image(bot, entry, member, guild), IMAGE_RENDER_TIMEOUT)
    except Exception as exc:  # noqa: BLE001 - includes TimeoutError and MediaError
        logger.warning(
            f"Welcome image skipped for {member.id} (guild {guild.id}, "
            f"message {entry.get('id')}): {exc!r}")
        return None


async def _render_entry_image(bot, entry: Dict[str, Any], member: discord.Member,
                              guild: discord.Guild) -> Tuple[discord.File, str]:
    from utils.guild_language import guild_locale

    image = entry['image']
    locale = await guild_locale(bot, guild)
    template = image.get('text') or t(
        'modules.welcome_channel.image.default_text', locale=locale)
    label = t('modules.welcome_channel.image.badge', locale=locale)
    text = format_image_text(template, member, guild)

    background = await _load_background(bot, guild.id, entry)
    avatar = await _read_avatar(member)
    async with _slots():
        png = await asyncio.to_thread(
            wimg.render_welcome_image,
            name=member.display_name, text=text, label=label, avatar=avatar,
            background=background, username=member.name,
            style=image.get('style') or wimg.DEFAULT_STYLE,
            avatar_color=image.get('background_type') == wimg.BG_AVATAR)
    description = wimg.clean_text(f"{member.display_name} — {text}", limit=200)
    return discord.File(io.BytesIO(png), filename=IMAGE_FILENAME), description


async def compose_message(bot, entry: Dict[str, Any], member: discord.Member,
                          guild: discord.Guild, channel: discord.abc.GuildChannel,
                          ) -> Tuple[ui.LayoutView, discord.AllowedMentions, Optional[discord.File]]:
    """The message of one entry for one newcomer: view, mentions, attachment.

    The attachment is ``None`` when the entry has no image, when Moddy cannot
    attach files in ``channel`` (Discord checks Attach Files per channel: the
    text still goes out) or when the render failed.
    """
    rendered = None
    if entry_image_enabled(entry):
        if guild.me is not None and not can_act_in(channel, guild.me, ["attach_files"]):
            logger.info(
                f"Welcome image skipped in {channel.id} (guild {guild.id}): "
                f"Attach Files is missing there")
        else:
            rendered = await render_entry_image(bot, entry, member, guild)
    file, description = rendered if rendered else (None, None)
    view, allowed = build_welcome_view(
        entry, member, guild,
        image_filename=file.filename if file else None, image_description=description)
    return view, allowed, file


async def post_entry(bot, channel: discord.TextChannel, entry: Dict[str, Any],
                     member: discord.Member, guild: discord.Guild, *,
                     decorate: Optional[Callable[[ui.LayoutView], None]] = None) -> None:
    """Send one welcome entry to ``channel``.

    ``decorate`` runs on the view before it is sent (the test marker). When
    Discord refuses the message *because of the attachment* (too large, bad
    upload…) it is sent again without the image; permission and missing-channel
    errors still propagate to the caller, which owns their wording.
    """
    view, allowed, file = await compose_message(bot, entry, member, guild, channel)
    if decorate:
        decorate(view)
    try:
        if file is not None:
            await channel.send(view=view, allowed_mentions=allowed, file=file)
        else:
            await channel.send(view=view, allowed_mentions=allowed)
    except (discord.Forbidden, discord.NotFound):
        raise
    except discord.HTTPException as exc:
        if file is None:
            raise
        logger.warning(
            f"Welcome image refused by Discord in {channel.id} (guild {guild.id}): "
            f"{exc}; sending the message without it")
        view, allowed = build_welcome_view(entry, member, guild)
        if decorate:
            decorate(view)
        await channel.send(view=view, allowed_mentions=allowed)


# --------------------------------------------------------------------------- #
# Module
# --------------------------------------------------------------------------- #
def _channel_keys(entry: Dict[str, Any]) -> List[str]:
    """Channel permissions an entry needs: Attach Files only when it has an image."""
    keys = ["view_channel", "send_messages"]
    if entry_image_enabled(entry):
        keys.append("attach_files")
    return keys


class WelcomeChannelModule(ModuleBase):
    """Posts one or more welcome messages when a member joins the guild."""

    MODULE_ID = "welcome_channel"
    MODULE_NAME = "Welcome"  # its /config entry also covers welcome_dm
    MODULE_DESCRIPTION = "Welcome messages posted in public channels"
    MODULE_EMOJI = WAVING_HAND
    MODULE_ORDER = 40
    CONFIG_SCHEMA = WelcomeChannelConfig

    @classmethod
    def channel_requirements(cls, config):
        return channel_map(*(
            (entry.get("channel_id"), _channel_keys(entry))
            for entry in (config.get("messages") or [])
            if isinstance(entry, dict)
        ))

    def __init__(self, bot, guild_id: int):
        super().__init__(bot, guild_id)
        self.messages: List[Dict[str, Any]] = []

    async def load_config(self, config_data: Dict[str, Any]) -> bool:
        try:
            normalized = normalize_config(config_data)
            self.config = normalized
            self.messages = normalized['messages']
            # Active as soon as at least one message is enabled and targets a channel.
            self.enabled = any(
                m.get('enabled', True) and m.get('channel_id') for m in self.messages
            )
            return True
        except Exception as e:
            logger.error(f"Error loading welcome_channel config: {e}", exc_info=True)
            return False

    async def validate_config(self, config_data: Dict[str, Any]) -> tuple[bool, Optional[str]]:
        """Validate the whole message list (channels, permissions, lengths)."""
        guild = self.bot.get_guild(self.guild_id)
        if not guild:
            return False, t('modules.welcome_channel.errors.guild_not_found',
                            locale=await self._locale())

        locale = await self._locale()
        messages = normalize_config(config_data)['messages']

        if len(messages) > MAX_WELCOME_MESSAGES:
            return False, t('modules.welcome_channel.errors.too_many',
                            locale=locale, max=MAX_WELCOME_MESSAGES)

        seen_ids = set()
        for entry in messages:
            if entry['id'] in seen_ids:
                return False, t('modules.welcome_channel.errors.duplicate_id', locale=locale)
            seen_ids.add(entry['id'])

            channel_id = entry.get('channel_id')
            if not channel_id:
                return False, t('modules.welcome_channel.errors.channel_required', locale=locale)

            channel = guild.get_channel(channel_id)
            if not channel:
                return False, t('modules.welcome_channel.errors.channel_not_found', locale=locale)
            # Announcement channels are TextChannel subclasses in discord.py,
            # so this covers both types offered by the channel picker.
            if not isinstance(channel, discord.TextChannel):
                return False, t('modules.welcome_channel.errors.channel_type', locale=locale)

            error = channel_validation_error(
                channel, guild, _channel_keys(entry), locale)
            if error:
                return False, error

            message = (entry.get('message') or '').strip()
            if not message:
                return False, t('modules.welcome_channel.errors.empty_message', locale=locale)
            if len(message) > MAX_MESSAGE_LENGTH:
                return False, t('modules.welcome_channel.errors.message_too_long',
                                locale=locale, max=MAX_MESSAGE_LENGTH)

            accent = entry.get('accent_color')
            if accent is not None and (not isinstance(accent, int) or not 0 <= accent <= 0xFFFFFF):
                return False, t('modules.welcome_channel.errors.invalid_color', locale=locale)

            image_error = await self._validate_image(entry, locale)
            if image_error:
                return False, image_error

        return True, None

    async def _validate_image(self, entry: Dict[str, Any], locale: str) -> Optional[str]:
        """Check the ``image`` object of one entry; a localized error or ``None``."""
        image = entry.get('image') or {}
        if len(image.get('text') or '') > MAX_IMAGE_TEXT_LENGTH:
            return t('modules.welcome_channel.errors.image_text_too_long',
                     locale=locale, max=MAX_IMAGE_TEXT_LENGTH)

        # A disabled image keeps its settings but is never drawn: only its
        # shape matters, not whether the colour / picture is still usable.
        if not image.get('enabled'):
            return None

        kind = image.get('background_type')
        color = image.get('background_color')
        if kind == wimg.BG_COLOR or (kind == wimg.BG_AVATAR and color is not None):
            if not isinstance(color, int) or not 0 <= color <= 0xFFFFFF:
                return t('modules.welcome_channel.errors.image_color_invalid', locale=locale)
        elif kind == wimg.BG_IMAGE:
            digest = image.get('background_image')
            db = getattr(self.bot, 'db', None)
            if not digest:
                return t('modules.welcome_channel.errors.image_background_missing', locale=locale)
            if db is not None:
                try:
                    row = await db.get_welcome_image_meta(self.guild_id, entry['id'])
                except Exception as e:  # noqa: BLE001 - never block a save on a DB hiccup
                    logger.error(f"Cannot check the welcome image of {entry['id']}: {e}")
                    return t('modules.welcome_channel.errors.image_background_missing', locale=locale)
                if not row or row.get('sha256') != digest:
                    return t('modules.welcome_channel.errors.image_background_missing',
                             locale=locale)
        return None

    def get_default_config(self) -> Dict[str, Any]:
        return {'version': CONFIG_VERSION, 'messages': []}

    @classmethod
    async def before_config_delete(cls, bot, guild_id: int) -> None:
        """The uploaded backgrounds go with the configuration."""
        try:
            await bot.db.prune_welcome_images(guild_id, [])
        except Exception as e:  # noqa: BLE001 - housekeeping never blocks a deletion
            logger.warning(f"Could not delete the welcome images of guild {guild_id}: {e}")

    def config_for_schema(self, stored: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        return normalize_config(stored)

    async def _locale(self) -> str:
        """Server language (/config -> Server settings), used for validation
        errors raised outside an interaction and for the messages themselves."""
        from utils.guild_language import guild_locale
        return await guild_locale(self.bot, self.guild_id)

    async def on_member_join(self, member: discord.Member):
        """Post every enabled welcome message for the joining member."""
        if not self.enabled:
            return

        guild = self.bot.get_guild(self.guild_id)
        if not guild:
            return

        for entry in self.messages:
            if not entry.get('enabled', True) or not entry.get('channel_id'):
                continue
            try:
                channel = guild.get_channel(entry['channel_id'])
                if not isinstance(channel, discord.TextChannel):
                    logger.warning(
                        f"Welcome channel {entry['channel_id']} not found or not a text "
                        f"channel (guild {self.guild_id})"
                    )
                    continue

                # Discord checks Send Messages IN the channel (deny overwrite,
                # hidden/obfuscated channel, bot timed out): skip quietly, the
                # other entries may well be fine.
                if guild.me is not None and not can_act_in(
                        channel, guild.me, ["view_channel", "send_messages"]):
                    logger.info(
                        f"Cannot post channel welcome in {entry['channel_id']} "
                        f"(guild {self.guild_id}): missing permissions there"
                    )
                    continue

                await post_entry(self.bot, channel, entry, member, guild)
                self.count("sent")
                logger.info(
                    f"Channel welcome sent for {member.id} in channel {entry['channel_id']} "
                    f"(guild {self.guild_id}, message {entry['id']})"
                )
            except discord.Forbidden:
                logger.warning(
                    f"Missing permissions to send channel welcome in guild {self.guild_id} "
                    f"(channel {entry.get('channel_id')})"
                )
            except discord.NotFound:
                # Channel deleted between the cache read and the send.
                logger.info(
                    f"Welcome channel {entry.get('channel_id')} vanished "
                    f"(guild {self.guild_id})"
                )
            except Exception as e:
                logger.error(f"Error sending channel welcome: {e}", exc_info=True)


# --------------------------------------------------------------------------- #
# Test send (/config "Send a test" button, modules/configs/_test_send.py)
# --------------------------------------------------------------------------- #
async def send_test(bot, guild: discord.Guild, member: discord.Member,
                    ref: str, locale: str):
    """Post one welcome message right now, with ``member`` as the newcomer.

    Same rendering and the same permission checks as a real join; only the
    tester can be pinged, and a line under the card says it is a test.
    """
    from modules.configs._test_send import TestResult, add_test_marker

    saved = await bot.module_manager.get_module_config(guild.id, WelcomeChannelModule.MODULE_ID)
    entry = next((m for m in normalize_config(saved)['messages'] if m['id'] == ref), None)
    if entry is None:
        return TestResult("not_found")

    channel = guild.get_channel(entry.get('channel_id') or 0)
    if not isinstance(channel, discord.TextChannel):
        return TestResult("channel_missing", entry.get('channel_id'))
    if guild.me is not None and not can_act_in(channel, guild.me, ["view_channel", "send_messages"]):
        return TestResult("no_permission", channel.id)

    try:
        await post_entry(bot, channel, entry, member, guild,
                         decorate=lambda view: add_test_marker(view, member, locale))
    except discord.Forbidden:
        return TestResult("no_permission", channel.id)
    except discord.NotFound:
        return TestResult("channel_missing", channel.id)
    return TestResult("sent_channel", channel.id)
