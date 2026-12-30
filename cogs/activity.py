"""Watches what members do and hands it to ``bot.activity_rewards`` (docs/features/ACTIVITY.md).

The Discord half of the activity rewards: messages, reactions, voice time,
invitations and server boosts. Bumps and starboard messages are emitted by the
features that detect them. Nothing here knows about XP: each event goes to
whichever modules reward activity on that server.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Mapping, Optional, Set, Tuple

import discord
from discord.ext import commands, tasks

from modules import command_only
from core.activity.service import REACTION_WINDOW_S, ActivityEvent, ActivityService
from utils.members import get_or_fetch_member

logger = logging.getLogger("moddy.cogs.activity")

#: Voice minutes are handed over in groups (and when the member stops
#: talking): one database write per member every five minutes, not every one.
VOICE_BATCH_MINUTES = 5
#: Between two invite listings when catching up on many servers.
INVITE_WARM_PAUSE = 0.5

_TALK_TYPES = (discord.MessageType.default, discord.MessageType.reply)
_BOOST_TYPES = (
    discord.MessageType.premium_guild_subscription,
    discord.MessageType.premium_guild_tier_1,
    discord.MessageType.premium_guild_tier_2,
    discord.MessageType.premium_guild_tier_3,
)


def earning_voice_members(states: Mapping[int, discord.VoiceState],
                          bots: Set[int]) -> List[int]:
    """Members of a voice channel whose minute counts: able to speak, with at
    least one other person (never a bot) listening."""
    people = {uid: s for uid, s in states.items() if uid not in bots}
    listening = {uid for uid, s in people.items() if not (s.deaf or s.self_deaf)}
    if len(listening) < 2:
        return []
    return [uid for uid in listening
            if not (people[uid].mute or people[uid].self_mute or people[uid].suppress)]


class Activity(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.activity = bot.activity_rewards = ActivityService(bot)
        # (guild id, user id) -> minutes not handed over yet, and where.
        self._minutes: Dict[Tuple[int, int], int] = {}
        self._voice_channel: Dict[Tuple[int, int], int] = {}
        # Is this user a bot? The member cache may not hold people in voice.
        self._known: Dict[int, bool] = {}

    async def cog_load(self):
        self.voice_loop.start()
        self.invite_loop.start()

    async def cog_unload(self):
        self.voice_loop.cancel()
        self.invite_loop.cancel()

    # ----------------------------------------------------------------- #
    # Messages, reactions, boosts
    # ----------------------------------------------------------------- #

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is None or message.author.bot or message.webhook_id is not None:
            return
        if not isinstance(message.author, discord.Member):
            return
        if message.type in _TALK_TYPES:
            # No XP nor money for a message a command-only channel deletes.
            if await command_only.removes(self.bot, message):
                return
            await self.activity.emit(ActivityEvent("message", message.guild, message.author,
                                                   channel=message.channel, message=message))
        elif message.type in _BOOST_TYPES:
            await self._boosted(message.author)

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        # Also covers servers whose boost messages are off. Both can arrive for
        # the same boost: the claim lets one through.
        if before.premium_since is None and after.premium_since is not None:
            await self._boosted(after)

    async def _boosted(self, member: discord.Member) -> None:
        await self.activity.emit(ActivityEvent("boost", member.guild, member, ref=str(member.id)))

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        member = payload.member
        if payload.guild_id is None or member is None or member.bot:
            return
        # One's own message, or a message whose author Discord does not tell.
        if payload.message_author_id in (None, member.id):
            return
        age = datetime.now(timezone.utc) - discord.utils.snowflake_time(payload.message_id)
        if age.total_seconds() > REACTION_WINDOW_S:
            return
        await self.activity.emit(ActivityEvent(
            "reaction", member.guild, member, ref=str(payload.message_id),
            channel=member.guild.get_channel_or_thread(payload.channel_id)))

    # ----------------------------------------------------------------- #
    # Voice
    # ----------------------------------------------------------------- #

    @tasks.loop(minutes=1)
    async def voice_loop(self):
        manager = self.bot.module_manager
        if manager is None:
            return
        talking: Set[Tuple[int, int]] = set()
        for guild_id in list(manager.active_modules):
            try:
                guild = self.bot.get_guild(guild_id)
                if guild is not None and await self.activity.rewarding(guild_id, "voice"):
                    talking |= await self._count_minute(guild)
            except Exception:  # noqa: BLE001 - one server never stops the loop
                logger.warning("Voice minute failed in %s", guild_id, exc_info=True)
        await self._hand_over(talking)

    @voice_loop.before_loop
    async def _before_voice(self):
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before, after):
        if len(self._known) > 50_000:
            self._known.clear()
        self._known[member.id] = member.bot

    async def _bots_among(self, guild: discord.Guild, user_ids) -> Set[int]:
        for user_id in user_ids:
            if user_id not in self._known:  # already in voice when Moddy started
                member = await get_or_fetch_member(guild, user_id)
                if member is None:
                    continue
                self._known[user_id] = member.bot
        # Someone Discord would not tell about counts for nobody this minute.
        return {uid for uid in user_ids if self._known.get(uid, True)}

    async def _count_minute(self, guild: discord.Guild) -> Set[Tuple[int, int]]:
        """Count one minute for everyone talking; returns their keys."""
        talking: Set[Tuple[int, int]] = set()
        for channel in [*guild.voice_channels, *guild.stage_channels]:
            states = channel.voice_states
            if len(states) < 2 or channel == guild.afk_channel:
                continue
            for user_id in earning_voice_members(states, await self._bots_among(guild, states)):
                key = (guild.id, user_id)
                self._minutes[key] = self._minutes.get(key, 0) + 1
                self._voice_channel[key] = channel.id
                talking.add(key)
        return talking

    async def _hand_over(self, talking: Set[Tuple[int, int]]) -> None:
        """Emit the full batches, and whatever is left of members who stopped."""
        for key, minutes in list(self._minutes.items()):
            if minutes < VOICE_BATCH_MINUTES and key in talking:
                continue
            guild = self.bot.get_guild(key[0])
            self._minutes.pop(key, None)
            channel_id = self._voice_channel.pop(key, None)
            if guild is None:
                continue
            try:
                member = await get_or_fetch_member(guild, key[1])
                await self.activity.emit(ActivityEvent(
                    "voice", guild, member, units=minutes,
                    channel=guild.get_channel(channel_id) if channel_id else None))
            except Exception:  # noqa: BLE001
                logger.warning("Voice time of %s lost in %s", key[1], key[0], exc_info=True)

    # ----------------------------------------------------------------- #
    # Invitations
    # ----------------------------------------------------------------- #

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.bot or member.flags.did_rejoin:
            return
        try:
            if not await self.activity.rewarding(member.guild.id, "invite"):
                return
            # The tracker is shared with AltGuard, which owns its upkeep.
            tracker = getattr(self.bot, "altguard_invites", None)
            inviter = await tracker.resolve_inviter(member) if tracker is not None else None
            if inviter:
                await self.bot.db.activity.add_invite(member.guild.id, member.id, inviter)
        except Exception:  # noqa: BLE001
            logger.warning("Invitation not recorded in %s", member.guild.id, exc_info=True)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        try:
            if await self.activity.rewarding(member.guild.id, "invite"):
                await self.bot.db.activity.invite_left(member.guild.id, member.id)
        except Exception:  # noqa: BLE001
            logger.warning("Departure not recorded in %s", member.guild.id, exc_info=True)

    @tasks.loop(hours=1)
    async def invite_loop(self):
        manager = self.bot.module_manager
        if manager is None:
            return
        for guild_id in list(manager.active_modules):
            try:
                guild = self.bot.get_guild(guild_id)
                modules = await self.activity.rewarding(guild_id, "invite") if guild else []
                if not modules:
                    continue
                tracker = getattr(self.bot, "altguard_invites", None)
                if tracker is not None and not tracker.is_warm(guild_id):
                    await tracker.warm(guild)
                    await asyncio.sleep(INVITE_WARM_PAUSE)
                for module in modules:
                    await self._reward_invites(guild, module)
            except Exception:  # noqa: BLE001
                logger.warning("Invitations not rewarded in %s", guild_id, exc_info=True)

    @invite_loop.before_loop
    async def _before_invites(self):
        await self.bot.wait_until_ready()

    async def _reward_invites(self, guild: discord.Guild, module) -> None:
        """Each module has its own delay, so each one is served separately."""
        settings = module.config["sources"]["invite"]
        now = datetime.now(timezone.utc)
        for row in await self.bot.db.activity.due_invites(
                guild.id, module.MODULE_ID, now - timedelta(days=settings["stay_days"])):
            invited = await self._still_there(guild, row["member_id"])
            if invited is None:
                continue
            created = discord.utils.snowflake_time(row["member_id"])
            old_enough = row["joined_at"] - created >= timedelta(days=settings["account_days"])
            inviter = await get_or_fetch_member(guild, row["inviter_id"]) if old_enough else None
            if inviter is None or inviter.bot:
                # Nobody to reward, for good: settle it so it is not looked at again.
                await self.bot.db.activity.claim(guild.id, module.MODULE_ID, "invite",
                                                 str(row["member_id"]))
                continue
            await module.on_activity(ActivityEvent("invite", guild, inviter,
                                                   ref=str(row["member_id"])))

    async def _still_there(self, guild: discord.Guild, member_id: int
                           ) -> Optional[discord.Member]:
        """The invited member, None when gone (recorded) or when Discord did
        not answer (tried again next time)."""
        member = guild.get_member(member_id)
        if member is not None:
            return member
        try:
            return await guild.fetch_member(member_id)
        except discord.NotFound:
            await self.bot.db.activity.invite_left(guild.id, member_id)
        except discord.HTTPException as exc:
            logger.debug("Could not check invited member %s: %s", member_id, exc)
        return None


async def setup(bot):
    await bot.add_cog(Activity(bot))
