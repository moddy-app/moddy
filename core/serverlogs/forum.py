"""Forum destinations: one post per log category.

A category bound to a text channel writes in that channel. Bound to a forum,
it writes in a **post of its own** ("Messages", "Moderation"…), so one forum
holds every log of the server and still reads category by category.

:class:`ForumPosts` turns a :class:`ForumPost` (forum + category) into the
thread to write in:

* created as soon as the forum is chosen (``LogsModule.open_forum_posts``), in
  the server language, or by the next log when that failed;
* reused afterwards, across restarts (``log_forum_posts`` table);
* archived by Discord after a week of silence: the next log reopens it;
* deleted by someone: the next log creates a new one.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Dict, List, NamedTuple, Optional, Union

import discord

from core.serverlogs import registry

logger = logging.getLogger('moddy.serverlogs.forum')

#: Seven days, the longest Discord offers: a quiet category stays in the list.
AUTO_ARCHIVE_MINUTES = 10080
#: How long a refused creation (missing permission, thread limit…) is trusted.
RETRY_AFTER = 300.0
GONE = 0


class ForumPost(NamedTuple):
    """The post of one category in one forum channel."""

    forum_id: int
    category: str


#: Where a log goes: a channel / thread id, or the post of a category.
Destination = Union[int, ForumPost]


def is_forum(channel) -> bool:
    """True for a forum channel (a media channel is not one: its posts need a file)."""
    return isinstance(channel, discord.ForumChannel) and not channel.is_media()


def opening_message(category_id: str, locale: str) -> str:
    """First message of a post: what lands here.

    Plain text, not a container: Discord shows the text of this message under
    the title of the post in the forum list. With an embed or components the
    list only says "Click to see message".
    """
    from utils.i18n import t

    spec = registry.CATEGORIES[category_id]
    return (
        f"### {spec.emoji} {t(spec.name_key, locale=locale)}\n"
        f"{t(spec.description_key, locale=locale)}\n"
        f"-# {t('modules.logs.forum.opening', locale=locale)}"
    )


def _required_tags(forum: discord.ForumChannel, name: str) -> List[discord.ForumTag]:
    """The tag to put on a post when the forum makes one mandatory.

    The tag named like the category when there is one, else the first tag
    anybody may use (a moderated tag needs Manage Threads).
    """
    if not forum.flags.require_tag:
        return []
    tags = list(forum.available_tags)
    named = [tag for tag in tags if tag.name.casefold() == name.casefold()]
    usable = [tag for tag in named + tags if not tag.moderated]
    return (usable or named or tags)[:1]


class ForumPosts:
    """Finds, creates and remembers the posts the logs are written in."""

    def __init__(self, bot):
        self.bot = bot
        # post -> thread id; GONE once a known post turned out unusable, so the
        # stored id is not tried again before its replacement exists
        self._ids: Dict[ForumPost, int] = {}
        self._locks: Dict[ForumPost, asyncio.Lock] = {}
        # post -> monotonic time before which its creation is not retried
        self._refused_until: Dict[ForumPost, float] = {}

    async def get(self, forum: discord.ForumChannel, post: ForumPost
                  ) -> Optional[discord.Thread]:
        """The thread to write in, created when needed.

        ``None`` when there is none for now: Discord refused the creation, or
        could not be asked whether the known post still exists (creating
        another one on a mere outage would leave duplicates behind).
        """
        lock = self._locks.setdefault(post, asyncio.Lock())
        async with lock:
            thread_id = (self._ids[post] if post in self._ids
                         else await self._stored(post))
            if thread_id:
                try:
                    # An archived post is not in the cache any more: ask Discord.
                    thread = (forum.guild.get_thread(thread_id)
                              or await forum.guild.fetch_channel(thread_id))
                except discord.NotFound:
                    thread = None
                except discord.HTTPException as e:
                    logger.warning(f"[Logs] Could not fetch the post {thread_id} "
                                   f"({post.category}) of forum {forum.id}: {e}")
                    return None
                if thread is not None and await self._usable(forum, thread):
                    self._ids[post] = thread_id
                    return thread
                self._ids[post] = GONE
            return await self._create(forum, post)

    async def open(self, forum: discord.ForumChannel, post: ForumPost) -> bool:
        """Make sure a post exists before any log (an admin just chose the forum).

        A creation refused earlier is tried again at once: the admin may have
        come back precisely after fixing the permission.
        """
        self._refused_until.pop(post, None)
        return await self.get(forum, post) is not None

    def forget(self, post: ForumPost, thread_id: int) -> None:
        """A post turned out to be deleted (``thread_id`` guards against
        forgetting the one that already replaced it)."""
        if self._ids.get(post) == thread_id:
            self._ids[post] = GONE

    async def forget_forum(self, forum_id: int) -> None:
        """The forum itself was deleted."""
        for table in (self._ids, self._locks, self._refused_until):
            for post in [p for p in table if p.forum_id == forum_id]:
                table.pop(post, None)
        try:
            await self.bot.db.delete_log_posts(forum_id)
        except Exception as e:  # noqa: BLE001 - leftover rows are harmless
            logger.warning(f"[Logs] Could not forget the posts of forum {forum_id}: {e}")

    # ------------------------------------------------------------------ #

    async def _stored(self, post: ForumPost) -> Optional[int]:
        try:
            return await self.bot.db.get_log_post(post.forum_id, post.category)
        except Exception as e:  # noqa: BLE001 - a duplicate post beats lost logs
            logger.warning(f"[Logs] Could not read the post of {post}: {e}")
            return None

    async def _usable(self, forum: discord.ForumChannel, thread) -> bool:
        """Whether a log can still be written in a known post.

        Writing reopens an archived post, except a locked one: that takes
        Manage Threads. Without it the post is over and a new one replaces it.
        """
        if not isinstance(thread, discord.Thread) or thread.parent_id != forum.id:
            return False
        if not (thread.archived and thread.locked):
            return True
        try:
            await thread.edit(archived=False, reason="Moddy server logs")
            return True
        except discord.Forbidden:
            return False
        except discord.HTTPException as e:
            logger.warning(f"[Logs] Could not reopen the post {thread.id}: {e}")
            return True

    async def _create(self, forum: discord.ForumChannel, post: ForumPost
                      ) -> Optional[discord.Thread]:
        from utils.bot_permissions import channel_missing
        from utils.guild_language import guild_locale
        from utils.i18n import t

        if time.monotonic() < self._refused_until.get(post, 0.0):
            return None
        self._refused_until.pop(post, None)

        me = forum.guild.me
        # Creating a post only takes Send Messages (docs/guides/DISCORD_PERMISSIONS.md).
        missing = channel_missing(forum, me, ["send_messages"]) if me is not None else []
        if missing:
            self._refuse(post, f"missing {', '.join(missing)}")
            return None

        locale = await guild_locale(self.bot, forum.guild)
        name = t(registry.CATEGORIES[post.category].name_key, locale=locale)[:100]
        options = {}
        tags = _required_tags(forum, name)
        if tags:
            options["applied_tags"] = tags
        try:
            created = await forum.create_thread(
                name=name,
                content=opening_message(post.category, locale),
                auto_archive_duration=AUTO_ARCHIVE_MINUTES,
                silent=True,
                reason="Moddy server logs",
                **options,
            )
        except discord.HTTPException as e:
            self._refuse(post, str(e))
            return None

        thread = created.thread
        self._ids[post] = thread.id
        try:
            await self.bot.db.set_log_post(post.forum_id, post.category,
                                           guild_id=forum.guild.id, thread_id=thread.id)
        except Exception as e:  # noqa: BLE001 - remembered in memory until the restart
            logger.warning(f"[Logs] Could not store the post of {post}: {e}")
        return thread

    def _refuse(self, post: ForumPost, why: str) -> None:
        self._refused_until[post] = time.monotonic() + RETRY_AFTER
        logger.warning(f"[Logs] Could not create the {post.category} post in forum "
                       f"{post.forum_id}: {why}")
