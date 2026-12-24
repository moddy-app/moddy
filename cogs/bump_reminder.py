"""
Bump Reminder — the Discord wiring.

Two halves, both of which have to live outside the module: a `modules/*.py` is
instantiated *per guild* and so cannot own a listener or a loop.

**The listener.** It is deliberately its own, and not a block inside
``cogs/module_events.py``: that cog drops bot-authored messages before any
module sees them (``if message.author.bot: return``), which is exactly the class
of message this feature reads. Relaxing that shared guard would change what four
other modules receive, so this cog watches on its own instead — the same
arrangement ``cogs/logs.py`` already uses.

The listener runs on **every message the bot can see**, so its first test is a
dict lookup over the seven known directories. Everything else — the guild's
module, the channel, the detection itself — sits behind that.

**The sweeper.** One query every thirty seconds, against a partial index, no
matter how many servers Moddy is in. Reminders live as rows, never as timers, so
the bot holds nothing in memory and a restart costs nothing: whatever came due
while it was down is simply due now, and goes out with a note saying it is late.

See docs/features/BUMP_REMINDER.md.
"""

import logging
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import discord
from discord.ext import commands, tasks

from core.activity.service import emit_later
from core.bumpreminder import bot_by_app_id, bot_by_key
from notifications.models import NotificationContent, NotificationSource
from utils.bot_permissions import can_act_in
from utils.bump_views import (
    LATE_AFTER,
    NO_MENTIONS,
    build_reminder_card,
    build_thanks_card,
    card_accent,
    reminder_mentions,
    unnotifiable_roles,
)
from utils.emojis import ROCKET_LAUNCH
from utils.i18n import t
from utils.members import get_or_fetch_member

logger = logging.getLogger('moddy.cogs.bump_reminder')

MODULE_ID = "bump_reminder"

# How many due reminders one pass may take. Well above what any realistic
# thirty-second window produces; it exists so a backlog after a long outage
# drains over several passes instead of one enormous burst of API calls.
SWEEP_BATCH = 50

# How long after its creation an edited directory message is still read. An
# interaction token lives fifteen minutes, so a deferred reply cannot be
# completed later than that; past it, an edit is never a bump just made.
EDIT_WINDOW = timedelta(minutes=15)

# Message ids already turned into a bump, oldest dropped first. Only has to
# outlive the few seconds between a reply and its follow-up edits.
HANDLED_MEMORY = 512


def _is_loading(message) -> bool:
    """Discord's "is thinking…" placeholder: nothing to read in it yet."""
    flags = getattr(message, "flags", None)
    return bool(getattr(flags, "loading", False))


def _thanks_content(spec, guild_name: str) -> NotificationContent:
    """Uniform payload behind a thank-you card.

    Placeholders stay unresolved: every server bumping the same directory shares
    one stored body, and each notification stays reproducible from its variables.
    """
    return NotificationContent(
        title=guild_name,
        body="{user} bumped {server} on {directory}. Next bump {timestamp}.",
        icon=ROCKET_LAUNCH,
        template_id=f"bump_reminder.thanks.{spec.key}",
    )


def _reminder_content(spec, guild_name: str) -> NotificationContent:
    return NotificationContent(
        title=guild_name,
        body="{server} can be bumped on {directory} again.",
        icon=ROCKET_LAUNCH,
        template_id=f"bump_reminder.reminder.{spec.key}",
    )


class BumpReminder(commands.Cog):
    """Watches for successful bumps and posts the reminders they earn."""

    def __init__(self, bot):
        self.bot = bot
        from services.bump_suggestion_service import BumpSuggestionService
        self.suggestions = BumpSuggestionService(bot)
        self._handled: "OrderedDict[int, None]" = OrderedDict()
        self.sweep_bump_reminders.start()

    def cog_unload(self):
        self.sweep_bump_reminders.cancel()

    # --------------------------------------------------------------- listener
    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        # The hot path. Everything below the first two lines runs only for a
        # message posted by one of the seven directories.
        author = message.author
        if not author.bot or message.guild is None:
            return

        spec = bot_by_app_id(author.id)
        if spec is None or _is_loading(message):
            return

        await self._handle_directory_message(message, spec)

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent):
        """A directory that *defers* its reply only says what happened in an edit.

        DiscordL answers ``/bump`` with Discord's "is thinking…" placeholder —
        an empty message flagged ``LOADING`` — and writes the result into it a
        second or two later (its footer stamp postdates the message itself,
        which is how this showed up). ``on_message`` only ever sees the empty
        placeholder, so without this listener such a bump is never read.

        Raw rather than ``on_message_edit``: the latter needs the message in
        the cache, which a mini-bot does not keep at all. Since API v10 a
        MESSAGE_UPDATE carries the whole message, so ``payload.message`` is
        complete. Only fresh messages are read — an edit to an old message is
        never a bump that just happened — and a message already turned into a
        reminder is skipped in :meth:`_on_bump` (Discord also sends an update
        when it finishes unfurling the banner image).
        """
        message = getattr(payload, "message", None)
        if message is None or payload.guild_id is None or message.guild is None:
            return
        author = message.author
        if author is None or not author.bot:
            return

        spec = bot_by_app_id(author.id)
        if spec is None or _is_loading(message):
            return
        if datetime.now(timezone.utc) - discord.utils.snowflake_time(message.id) > EDIT_WINDOW:
            return

        await self._handle_directory_message(message, spec)

    async def _handle_directory_message(self, message: discord.Message, spec) -> None:
        """A directory posted (or finished) a message in a server: was it a bump?"""
        if not self.bot.module_manager:
            return
        try:
            module = await self.bot.module_manager.get_module_instance(
                message.guild.id, MODULE_ID)
            if not module or not module.enabled:
                return

            found = await module.on_message(message, spec)
            if found is None:
                return

            await self._on_bump(message, module, found['hit'], found['entry'])
        except Exception as e:
            logger.error(
                f"Error handling bump message in guild {message.guild.id}: {e}",
                exc_info=True)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        # A directory joining a server Moddy is already in: offer the module
        # to whoever added it (services/bump_suggestion_service.py). Humans and
        # every other bot return on the first two checks.
        if not member.bot or bot_by_app_id(member.id) is None:
            return
        await self.suggestions.on_member_join(member)

    def _claim_message(self, message_id: int) -> bool:
        """``True`` the first time a message is turned into a bump, then ``False``."""
        handled = getattr(self, "_handled", None)
        if handled is None:  # a cog built without __init__ (tests)
            handled = self._handled = OrderedDict()
        if message_id in handled:
            return False
        handled[message_id] = None
        while len(handled) > HANDLED_MEMORY:
            handled.popitem(last=False)
        return True

    @property
    def app(self) -> str:
        """The application this cog runs for: Moddy, or a mini-bot reusing it."""
        return getattr(self.bot, "app_id", None) or "moddy"

    async def _on_bump(self, message: discord.Message, module,
                       hit, entry: Dict[str, Any], *, note: Optional[str] = None) -> None:
        """Thank the bumper and arm the reminder.

        ``note``: an extra discreet line on the thank-you card (the mini-bot
        uses it the first time it sets itself up from a bump)."""
        # One message, one reminder. A deferred reply reaches us as an edit,
        # and Discord sends further edits (image unfurl) after that: claimed
        # synchronously, before any await, so two events cannot both pass.
        if not self._claim_message(message.id):
            return
        guild = message.guild
        from utils.guild_language import guild_locale
        locale = await guild_locale(self.bot, guild)

        view = build_thanks_card(
            hit.bot, hit.bumper_id, hit.due_at,
            locale=locale, ping_mode=entry['ping_mode'], guild_name=guild.name,
            note=note, accent=card_accent(self.bot),
        )

        # The thank-you is a courtesy; the reminder is the promise. So a failed
        # card is logged and stepped over — the row still gets armed below.
        result = await self.bot.notifications.send_channel(
            message.channel,
            content=_thanks_content(hit.bot, guild.name),
            source=NotificationSource.service_guild(MODULE_ID, guild.id),
            guild_id=guild.id,
            variables={
                "user": f"<@{hit.bumper_id}>" if hit.bumper_id else "—",
                "server": guild.name,
                "directory": hit.bot.name,
                "timestamp": f"<t:{int(hit.due_at.timestamp())}:R>",
            },
            view=view,
            allowed_mentions=NO_MENTIONS,
            locale=locale,
            attribution=False,
        )
        if not result.delivered:
            logger.warning(
                f"Bump thanks not posted in guild {guild.id} channel "
                f"{message.channel.id}: {result.error}")

        sent = result.message
        await self.bot.db.record_bump(
            guild.id, hit.bot.key,
            channel_id=entry['channel_id'],
            due_at=hit.due_at,
            bumper_id=hit.bumper_id,
            thanks_channel_id=message.channel.id,
            thanks_message_id=getattr(sent, "id", None),
            app=self.app,
        )
        logger.info(
            f"Bump recorded: guild {guild.id}, {hit.bot.key}, "
            f"by {hit.bumper_id}, due {hit.due_at.isoformat()}"
            f"{' (stated by the directory)' if hit.stated_by_bot else ''}"
        )
        emit_later(self.bot, "bump", guild, hit.bumper_id, channel=message.channel)

    # ---------------------------------------------------------------- sweeper
    @tasks.loop(seconds=30)
    async def sweep_bump_reminders(self):
        if not self.bot.db or not self.bot.db.pool:
            return
        try:
            for state in await self.bot.db.claim_due_bumps(SWEEP_BATCH, app=self.app):
                try:
                    await self._fire(state)
                except Exception as e:
                    logger.error(
                        f"Error firing bump reminder for guild {state['guild_id']}: {e}",
                        exc_info=True)
        except Exception as e:
            logger.error(f"Error sweeping bump reminders: {e}", exc_info=True)

    @sweep_bump_reminders.before_loop
    async def before_sweep(self):
        # Nothing to replay by hand: a reminder missed while the bot was down is
        # simply a row whose due_at is in the past, which the first pass claims.
        await self.bot.wait_until_ready()

    async def _fire(self, state: Dict[str, Any]) -> None:
        """Post one directory's reminder into every channel that asked for it."""
        guild = self.bot.get_guild(state['guild_id'])
        spec = bot_by_key(state['bot_key'])
        if guild is None or spec is None:
            return

        module = await self.bot.module_manager.get_module_instance(guild.id, MODULE_ID)
        if not module or not module.enabled:
            return

        # Re-read the config rather than trust the row: the reminder may have
        # been deleted, paused or re-pointed during the hours it was pending.
        entries = module.entries_for_bot(spec.key)
        if not entries:
            return

        from utils.guild_language import guild_locale
        locale = await guild_locale(self.bot, guild)

        now = datetime.now(timezone.utc)
        late_by = int((now - state['due_at']).total_seconds())
        bumped_at = state.get('bumped_at')

        bumper = None
        if state.get('bumper_id'):
            # A cache-only lookup misses whenever the bumper hasn't been seen
            # since the bot last restarted (CHUNK_GUILDS_AT_STARTUP is off) —
            # which would silently turn off their "ping me" opt-in below.
            bumper = await get_or_fetch_member(guild, state['bumper_id'])

        for entry in entries:
            # One broken channel (deleted, locked, hidden) must not cost the
            # server's other channels their reminder.
            try:
                await self._post(guild, spec, entry, state, locale,
                                 bumper=bumper, bumped_at=bumped_at, late_by=late_by)
            except Exception as e:  # noqa: BLE001
                logger.error(
                    f"Bump reminder failed for guild {guild.id} channel "
                    f"{entry.get('channel_id')}: {e}", exc_info=True)
                continue
            stats = getattr(self.bot, "stats", None)
            if stats is not None:
                stats.incr("bump.reminded", guild_id=guild.id,
                           dims={"bot": state['bot_key']})

    async def _post(self, guild: discord.Guild, spec, entry: Dict[str, Any],
                    state: Dict[str, Any], locale: str, *,
                    bumper: Optional[discord.Member],
                    bumped_at: Optional[datetime], late_by: int) -> None:
        channel = guild.get_channel(entry['channel_id'])
        if not isinstance(channel, discord.TextChannel):
            logger.warning(
                f"Bump reminder channel {entry['channel_id']} gone (guild {guild.id})")
            return

        me = guild.me
        if me is None or not can_act_in(channel, me, ["view_channel", "send_messages"]):
            # Checked in the channel itself: deny overwrite, hidden/obfuscated
            # channel, or Moddy timed out.
            logger.warning(
                f"Cannot post bump reminder in guild {guild.id} channel {channel.id} "
                "— missing permissions")
            return
        perms = channel.permissions_for(me)

        # Three ways the last bumper gets mentioned, and only these three.
        ping_mode = entry['ping_mode']
        mention_bumper = bool(bumper) and (
            ping_mode == "auto" or (ping_mode == "button" and state.get('opt_in'))
        )

        roles, allowed = reminder_mentions(
            guild, entry['role_ids'], bumper, mention_bumper)

        # A reminder nobody is notified about is the one failure this feature
        # cannot see: Discord drops the ping and still renders the tag, so the
        # channel looks right. Name the reason before sending.
        muted = unnotifiable_roles(roles, perms.mention_everyone)
        if muted:
            logger.warning(
                f"Bump reminder in guild {guild.id} channel {channel.id} will not "
                f"notify {', '.join(f'{r.name} ({r.id})' for r in muted)}: the role "
                "is not mentionable and Moddy lacks Mention All Roles here"
            )

        view = build_reminder_card(
            spec, locale=locale,
            role_ids=[role.id for role in roles],
            bumper_id=state.get('bumper_id'),
            mention_bumper=mention_bumper,
            bumped_at=bumped_at,
            guild_name=guild.name,
            late_by=late_by,
            accent=card_accent(self.bot),
        )

        result = await self.bot.notifications.send_channel(
            channel,
            content=_reminder_content(spec, guild.name),
            source=NotificationSource.service_guild(MODULE_ID, guild.id),
            guild_id=guild.id,
            variables={"server": guild.name, "directory": spec.name},
            view=view,
            allowed_mentions=allowed,
            locale=locale,
            attribution=False,
        )
        if result.delivered:
            # `raw_role_mentions` is Discord's own answer: the roles it accepted
            # to notify. Comparing it to what was asked turns "the ping did not
            # arrive" from a guess into a fact readable in the logs.
            pinged = set(getattr(result.message, "raw_role_mentions", []) or [])
            dropped = [role for role in roles if role.id not in pinged]
            if dropped:
                logger.warning(
                    f"Discord dropped {len(dropped)} role ping(s) from the bump "
                    f"reminder in guild {guild.id} channel {channel.id}: "
                    f"{', '.join(f'{r.name} ({r.id})' for r in dropped)}"
                )
            logger.info(
                f"Bump reminder sent: guild {guild.id}, {spec.key}, channel {channel.id}"
                f"{f' (late by {late_by}s)' if late_by >= LATE_AFTER else ''}"
            )
        else:
            logger.warning(
                f"Bump reminder not posted in guild {guild.id} channel "
                f"{channel.id}: {result.error}")


async def setup(bot):
    await bot.add_cog(BumpReminder(bot))
