"""Advanced server logs — module (configuration + routing).

The module owns the *configuration*: which channel receives which category of
events, which events are excluded inside a category, and the server-wide
ignore lists. It deliberately owns no Discord listener — those live in
``cogs/logs.py`` (wiring) and :mod:`core.serverlogs.listeners` (one file per
category, where the log messages are built).

Stored configuration (``guilds.data.modules.logs``)::

    {
      "categories": {
        "server":   {"channel_ids": [123], "disabled_events": ["user_kick"]},
        "messages": {"channel_ids": [456], "disabled_events": []}
      },
      "ignored_channel_ids": [789],
      "ignored_role_ids": [],
      "ignore_bots": false,
      "attach_transcripts": true,
      "merge_duplicates": true
    }

The language of the log messages is the *server* language, configured once in
``/config`` -> Server settings (``utils/guild_language.py``) — the logs no
longer carry a locale of their own.

A ``channel_ids`` entry may be a **forum**: each category bound to it then
writes in a post of its own (:mod:`serverlogs.forum`), created as soon as the
forum is chosen (:meth:`LogsModule.open_forum_posts`). Nothing about it is
stored here, the channel type decides.

Only categories the admin actually bound to a channel are stored, so the
config stays small however many events the registry grows to.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Iterator, List, Optional, Sequence, Set, Tuple

import discord

from modules.module_manager import STATE_ACTIVE, ModuleBase
from utils.background import spawn
from utils.bot_permissions import WRITE_IN_POSTS, channel_map, channel_validation_error
from core.serverlogs import registry
from core.serverlogs.forum import Destination, ForumPost, is_forum
from utils.emojis import NEWSPAPER

logger = logging.getLogger('moddy.modules.logs')

MODULE_ID = "logs"

#: How many channels a single category may fan out to.
MAX_CHANNELS_PER_CATEGORY = 3
#: How many channels/roles the server-wide ignore lists accept.
MAX_IGNORED_CHANNELS = 25
MAX_IGNORED_ROLES = 25


def _int_list(values: Any, limit: int) -> List[int]:
    """Coerce a stored JSON list into de-duplicated ints (snowflakes may be str)."""
    if not isinstance(values, (list, tuple)):
        return []
    out: List[int] = []
    for value in values:
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        if number not in out:
            out.append(number)
    return out[:limit]


class CategoryConfig:
    """Configuration of one category: its channels and its excluded events."""

    __slots__ = ("category_id", "channel_ids", "disabled_events")

    def __init__(self, category_id: str, channel_ids: Sequence[int],
                 disabled_events: Sequence[str]):
        self.category_id = category_id
        self.channel_ids: List[int] = list(channel_ids)
        self.disabled_events: Set[str] = set(disabled_events)

    @classmethod
    def from_raw(cls, category_id: str, raw: Any) -> "CategoryConfig":
        raw = raw if isinstance(raw, dict) else {}
        known = set(registry.CATEGORIES[category_id].events)
        disabled = [
            event for event in (raw.get("disabled_events") or [])
            if isinstance(event, str) and event in known
        ]
        return cls(
            category_id,
            _int_list(raw.get("channel_ids"), MAX_CHANNELS_PER_CATEGORY),
            disabled,
        )

    def to_raw(self) -> Dict[str, Any]:
        return {
            "channel_ids": list(self.channel_ids),
            "disabled_events": sorted(self.disabled_events),
        }

    def is_event_enabled(self, event: str) -> bool:
        return event not in self.disabled_events

    @property
    def enabled_count(self) -> int:
        total = len(registry.CATEGORIES[self.category_id].events)
        return total - len(self.disabled_events)

    @property
    def is_bound(self) -> bool:
        return bool(self.channel_ids)


class LogsModule(ModuleBase):
    """Server logs configuration holder and event router."""

    MODULE_ID = MODULE_ID
    CONFIG_DELETABLE = True
    MODULE_NAME = "Logs"
    MODULE_DESCRIPTION = "Detailed audit logs for everything that happens on the server"
    MODULE_EMOJI = NEWSPAPER
    MODULE_ORDER = 25
    # Delivery goes through a webhook when Moddy can manage one IN the log
    # channel (manage_webhooks is channel-scoped: Discord checks it there, not
    # server-wide), and through a plain channel.send otherwise. Nothing is
    # needed server-wide: demanding manage_webhooks guild-wide refused servers
    # that only granted it on the log channel, and the log channel itself is
    # often a restricted one (hidden from @everyone).
    SENDS_MESSAGES = False
    REQUIRED_BOT_PERMISSIONS: List[str] = []
    CHANNEL_PERMISSIONS = ["view_channel", "send_messages", WRITE_IN_POSTS, "embed_links"]

    @classmethod
    def channel_requirements(cls, config):
        pairs = []
        for raw in (config.get("categories") or {}).values():
            if not isinstance(raw, dict):
                continue
            for channel_id in raw.get("channel_ids") or []:
                pairs.append((channel_id, cls.CHANNEL_PERMISSIONS))
        return channel_map(*pairs)

    def __init__(self, bot, guild_id: int):
        super().__init__(bot, guild_id)
        self.categories: Dict[str, CategoryConfig] = {}
        self.ignored_channel_ids: List[int] = []
        self.ignored_role_ids: List[int] = []
        self.ignore_bots: bool = False
        self.attach_transcripts: bool = True
        # Deliver one log per *act* rather than one per registry event — see
        # registry.merge_family() and serverlogs.service.LogService.flush().
        self.merge_duplicates: bool = True

    # ------------------------------------------------------------------ #
    # ModuleBase contract
    # ------------------------------------------------------------------ #

    def get_default_config(self) -> Dict[str, Any]:
        return {
            "categories": {},
            "ignored_channel_ids": [],
            "ignored_role_ids": [],
            "ignore_bots": False,
            "attach_transcripts": True,
            "merge_duplicates": True,
        }

    async def load_config(self, config_data: Dict[str, Any]) -> bool:
        try:
            self.config = config_data or {}
            raw_categories = self.config.get("categories")
            raw_categories = raw_categories if isinstance(raw_categories, dict) else {}

            self.categories = {
                category_id: CategoryConfig.from_raw(category_id, raw)
                for category_id, raw in raw_categories.items()
                if category_id in registry.CATEGORIES
            }
            self.ignored_channel_ids = _int_list(
                self.config.get("ignored_channel_ids"), MAX_IGNORED_CHANNELS)
            self.ignored_role_ids = _int_list(
                self.config.get("ignored_role_ids"), MAX_IGNORED_ROLES)
            self.ignore_bots = bool(self.config.get("ignore_bots", False))
            self.attach_transcripts = bool(self.config.get("attach_transcripts", True))
            self.merge_duplicates = bool(self.config.get("merge_duplicates", True))

            # A logs configuration is "on" as soon as one category has a
            # destination — there is no separate on/off switch to forget.
            self.enabled = any(cat.is_bound for cat in self.categories.values())
            return True
        except Exception as e:
            logger.error(f"Error loading logs config for guild {self.guild_id}: {e}",
                         exc_info=True)
            return False

    async def validate_config(self, config_data: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
        """Check every bound channel exists and is writable by the bot."""
        from utils.guild_language import guild_locale
        from utils.i18n import t

        guild = self.bot.get_guild(self.guild_id) if self.bot else None
        locale = await guild_locale(self.bot, self.guild_id)

        raw_categories = config_data.get("categories")
        if raw_categories is not None and not isinstance(raw_categories, dict):
            return False, t('modules.logs.config.errors.invalid_config', locale=locale)

        for category_id, raw in (raw_categories or {}).items():
            if category_id not in registry.CATEGORIES:
                return False, t('modules.logs.config.errors.unknown_category',
                                locale=locale, category=category_id)
            if not guild:
                continue
            for channel_id in _int_list((raw or {}).get("channel_ids"),
                                        MAX_CHANNELS_PER_CATEGORY):
                channel = guild.get_channel_or_thread(channel_id)
                if channel is None:
                    return False, t('modules.logs.config.errors.channel_not_found',
                                    locale=locale, channel_id=channel_id)
                if isinstance(channel, discord.ForumChannel) and not is_forum(channel):
                    return False, t('modules.logs.config.errors.media_channel',
                                    locale=locale, channel=f"<#{channel_id}>")
                error = channel_validation_error(
                    channel, guild, self.CHANNEL_PERMISSIONS, locale)
                if error:
                    return False, error
        return True, None

    # ------------------------------------------------------------------ #
    # Forum posts — opened up front, not one by one as logs come in
    # ------------------------------------------------------------------ #

    async def on_external_config_change(self, action: str) -> Dict[str, Any]:
        """The dashboard changed the config."""
        self.open_forum_posts()
        return {}

    async def on_state_change(self, old: str, new: str) -> None:
        if new == STATE_ACTIVE:
            self.open_forum_posts()

    def open_forum_posts(self) -> None:
        """Create, in the background, the missing post of every category bound to
        a forum. Discord rate-limits post creation: nobody waits for it."""
        if self.enabled and any(True for _ in self._forum_posts()):
            spawn(self._open_forum_posts(), name=f"moddy-logs-posts-{self.guild_id}")

    def _forum_posts(self) -> Iterator[Tuple[discord.ForumChannel, ForumPost]]:
        for category_id in registry.CATEGORIES:
            category = self.categories.get(category_id)
            for channel_id in (category.channel_ids if category else ()):
                channel = self.bot.get_channel(channel_id) if self.bot else None
                if is_forum(channel):
                    yield channel, ForumPost(channel_id, category_id)

    async def _open_forum_posts(self) -> None:
        cog = self.bot.get_cog("ServerLogs")
        if cog is None:
            return
        posts = cog.service.dispatcher.posts
        refused: Set[int] = set()
        for forum, post in list(self._forum_posts()):
            category = self.categories.get(post.category)
            # Another forum may have been chosen while these were being created.
            if not self.enabled or category is None or post.forum_id not in category.channel_ids:
                continue
            if post.forum_id in refused:
                continue
            try:
                opened = await posts.open(forum, post)
            except Exception as e:  # noqa: BLE001 - the first log creates it instead
                logger.warning(f"[Logs] Could not open the post of {post}: {e}")
                opened = False
            if not opened:
                # Same cause for the next ones: leave them to their first log.
                refused.add(post.forum_id)

    # ------------------------------------------------------------------ #
    # Routing — read by the dispatcher on every event
    # ------------------------------------------------------------------ #

    def channels_for(self, event: str) -> List[int]:
        """Channel ids that should receive one *bare* event name.

        The same occurrence can belong to several categories (a ban is both a
        ``server`` and a ``moderation`` event); each bound category that
        declares the event and has not excluded it contributes its channels.
        """
        channel_ids: List[int] = []
        for _category, channel_id in self._routes(event):
            if channel_id not in channel_ids:
                channel_ids.append(channel_id)
        return channel_ids

    def destinations_for(self, event: str) -> List[Destination]:
        """Where one *bare* event name is written.

        Like :meth:`channels_for`, except that a forum stands for the post of
        the category: a ban sent to one forum by ``server`` and by
        ``moderation`` lands in both posts, as it would in two channels.
        """
        destinations: List[Destination] = []
        for category, channel_id in self._routes(event):
            channel = self.bot.get_channel(channel_id) if self.bot else None
            destination = ForumPost(channel_id, category) if is_forum(channel) else channel_id
            if destination not in destinations:
                destinations.append(destination)
        return destinations

    def _routes(self, event: str) -> Iterator[Tuple[str, int]]:
        """``(category, channel id)`` of every binding that logs the event."""
        for key in registry.keys_for(event):
            spec = registry.EVENTS[key]
            category = self.categories.get(spec.category)
            if not category or not category.is_bound:
                continue
            if not category.is_event_enabled(spec.event):
                continue
            for channel_id in category.channel_ids:
                yield spec.category, channel_id

    def is_event_logged(self, event: str) -> bool:
        return bool(self.channels_for(event))

    def is_log_post(self, thread: discord.Thread) -> bool:
        """True for a post Moddy keeps its own logs in."""
        me = getattr(self.bot, "user", None)
        return (me is not None and thread.owner_id == me.id
                and is_forum(thread.parent)
                and any(thread.parent_id in category.channel_ids
                        for category in self.categories.values()))

    def is_ignored_channel(self, channel: Optional[discord.abc.GuildChannel]) -> bool:
        """True when a channel — or its parent category/thread parent — is muted."""
        if channel is None or not self.ignored_channel_ids:
            return False
        candidates = {getattr(channel, "id", None)}
        parent = getattr(channel, "parent", None)
        if parent is not None:
            candidates.add(parent.id)
            candidates.add(getattr(getattr(parent, "category", None), "id", None))
        elif isinstance(channel, discord.Thread):  # its channel was deleted with it
            candidates.add(channel.parent_id)
        else:
            candidates.add(getattr(getattr(channel, "category", None), "id", None))
        return any(cid in self.ignored_channel_ids for cid in candidates if cid)

    def is_ignored_actor(self, user: Optional[discord.abc.User]) -> bool:
        """True when the subject/author of an event should never be logged."""
        if user is None:
            return False
        if self.ignore_bots and getattr(user, "bot", False):
            return True
        if self.ignored_role_ids:
            role_ids = {role.id for role in getattr(user, "roles", [])}
            if role_ids & set(self.ignored_role_ids):
                return True
        return False

    # ------------------------------------------------------------------ #
    # Config edition helpers (used by the /config panel)
    # ------------------------------------------------------------------ #

    def to_config(self) -> Dict[str, Any]:
        """Serialise the in-memory state back to the stored schema."""
        return {
            "categories": {
                category_id: category.to_raw()
                for category_id, category in self.categories.items()
                # A category with no channel left carries no information.
                if category.is_bound or category.disabled_events
            },
            "ignored_channel_ids": list(self.ignored_channel_ids),
            "ignored_role_ids": list(self.ignored_role_ids),
            "ignore_bots": self.ignore_bots,
            "attach_transcripts": self.attach_transcripts,
            "merge_duplicates": self.merge_duplicates,
        }

    def category(self, category_id: str) -> CategoryConfig:
        """Category config, created empty on first access."""
        if category_id not in self.categories:
            self.categories[category_id] = CategoryConfig(category_id, [], [])
        return self.categories[category_id]

    @property
    def bound_categories(self) -> List[str]:
        return [cid for cid, cat in self.categories.items() if cat.is_bound]


def config_from_raw(bot, guild_id: int, raw: Optional[Dict[str, Any]]) -> LogsModule:
    """Build a detached :class:`LogsModule` from a stored config (no DB write).

    Used by the ``/config`` panel, which edits a module instance rather than a
    loose dict so validation and routing rules live in exactly one place.
    """
    module = LogsModule(bot, guild_id)
    raw = raw if isinstance(raw, dict) and raw else module.get_default_config()
    # load_config is intentionally not awaited here: the panel is sync-built.
    # Mirror it manually — same normalisation, no side effect.
    module.config = raw
    raw_categories = raw.get("categories")
    raw_categories = raw_categories if isinstance(raw_categories, dict) else {}
    module.categories = {
        category_id: CategoryConfig.from_raw(category_id, value)
        for category_id, value in raw_categories.items()
        if category_id in registry.CATEGORIES
    }
    module.ignored_channel_ids = _int_list(raw.get("ignored_channel_ids"),
                                           MAX_IGNORED_CHANNELS)
    module.ignored_role_ids = _int_list(raw.get("ignored_role_ids"), MAX_IGNORED_ROLES)
    module.ignore_bots = bool(raw.get("ignore_bots", False))
    module.attach_transcripts = bool(raw.get("attach_transcripts", True))
    module.merge_duplicates = bool(raw.get("merge_duplicates", True))
    module.enabled = any(cat.is_bound for cat in module.categories.values())
    return module
