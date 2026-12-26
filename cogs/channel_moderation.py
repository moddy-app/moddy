"""
Channel moderation commands — ``/clear``, ``/lock``, ``/unlock``, ``/slowmode``.

Guild-only slash commands, gated by Discord permissions where Discord checks
them (the channel), answered with one Components V2 card. The rules live in
``core/channelmod/``, the Discord side in ``services/channel_clean_service.py`` and
``services/channel_lock_service.py`` / ``services/channel_slowmode_service.py``,
the cards in ``utils/clean_views.py``, ``utils/lock_views.py`` and
``utils/slowmode_views.py``. A lock with a duration is lifted by the sweeper below
(a row in ``channel_locks``, so a restart loses nothing).
See docs/features/CHANNEL_MODERATION.md.
"""

from __future__ import annotations

import logging
from typing import Optional, Union

import discord
from discord import app_commands
from discord.ext import commands, tasks

from core.channelmod.clean import (
    KIND_ATTACHMENTS, KIND_BOTS, KIND_LINKS, MAX_AMOUNT, MIN_AMOUNT, make_request,
)
from core.channelmod import lock as lock_rules
from core.channelmod import slowmode as slowmode_rules
from core.serverlogs.listeners import messages as messages_log
from services import channel_clean_service as clean_service
from services import channel_lock_service as lock_service
from services import channel_slowmode_service as slowmode_service
from services.channel_lock_service import ChannelLockService, LockError
from utils.bot_permissions import channel_missing
from utils.clean_views import NO_MENTIONS, build_result_card
from utils.errors import BotMissingPermissions, MissingPermissions, ModdyError
from utils.lock_views import (
    build_lock_notice, build_locked_answer, build_unlock_notice, build_unlocked_answer,
)
from utils.slowmode_views import build_slowmode_card
from utils.guild_language import guild_locale
from utils.i18n import get_locale, t
from moddy.app_commands import Duration, invocation_message, surfaces

HELP_CATEGORY = "moderation"

logger = logging.getLogger("moddy.channel_moderation")

#: What Moddy needs IN THE CHANNEL to lock / unlock it: Discord's "Edit Channel
#: Permissions" is MANAGE_ROLES (called "Manage Permissions" on a channel).
BOT_LOCK_PERMISSIONS = ("manage_roles",)

#: What Moddy needs IN THE CHANNEL to change its slowmode (Modify Channel).
BOT_SLOWMODE_PERMISSIONS = ("manage_channels",)

#: How often the sweeper looks for locks whose time is up.
LOCK_SWEEP_SECONDS = 30

#: What Moddy needs IN THE CHANNEL to clean it (Discord checks them there, so a
#: permission granted only on that channel is enough — DISCORD_PERMISSIONS.md).
BOT_CLEAN_PERMISSIONS = ("manage_messages", "read_message_history")


def bot_missing_for_clean(app_permissions: Optional[discord.Permissions]) -> list:
    """Permissions Moddy lacks in the channel (all at once).

    Without ``view_channel`` nothing else holds (implicit deny), so it is the
    only one reported then — granting it is what fixes the rest.
    """
    if app_permissions is None:
        return ["view_channel"]
    if not app_permissions.view_channel:
        return ["view_channel"]
    return [key for key in BOT_CLEAN_PERMISSIONS if not getattr(app_permissions, key, False)]


def lock_error_card(error: LockError, locale: str) -> ModdyError:
    """A refusal of the lock service as the standard expected-error card."""
    info = error.info or {}
    variables = {}
    if error.code == "already_locked":
        variables["moderator"] = f"<@{info['locked_by']}>" if info.get("locked_by") else "?"
    return ModdyError(
        title=t(f"commands.lock.errors.{error.code}_title", locale=locale),
        description=t(f"commands.lock.errors.{error.code}", locale=locale, **variables),
        severity="warning",
    )


class ChannelModeration(commands.Cog):
    """Guild-only channel moderation slash commands: /clear, /lock, /unlock, /slowmode."""

    def __init__(self, bot):
        self.bot = bot
        self.locks = ChannelLockService(bot)

    async def cog_load(self):
        # Started here (not in __init__) so the cog can be built without a loop.
        self.sweep_channel_locks.start()

    async def cog_unload(self):
        self.sweep_channel_locks.cancel()

    @app_commands.command(
        name="clear",
        description="Delete the latest messages of this channel (1 to 1000).",
    )
    @surfaces(aliases=("purge", "clean", "effacer", "nettoyer"))
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_messages=True)
    @app_commands.describe(
        amount="How many messages to delete (1 to 1000)",
        member="Only delete the messages of this member",
        filter="Only delete bots' messages, messages with links or with attachments",
    )
    @app_commands.choices(filter=[
        app_commands.Choice(name="Bots", value=KIND_BOTS),
        app_commands.Choice(name="Links", value=KIND_LINKS),
        app_commands.Choice(name="Attachments", value=KIND_ATTACHMENTS),
    ])
    async def clear(
        self,
        interaction: discord.Interaction,
        amount: app_commands.Range[int, MIN_AMOUNT, MAX_AMOUNT],
        member: Optional[discord.User] = None,
        filter: Optional[app_commands.Choice[str]] = None,
    ):
        locale = get_locale(interaction)
        channel = interaction.channel

        if not clean_service.is_cleanable(channel):
            raise ModdyError(
                title=t("commands.clean.errors.unsupported_title", locale=locale),
                description=t("commands.clean.errors.unsupported", locale=locale),
                severity="warning",
            )

        # "Manage Messages" in THIS channel: Discord computes it for the
        # interaction (roles + overwrites), the command's default permission is
        # only a hint server admins can override.
        if not interaction.permissions.manage_messages:
            raise MissingPermissions(["manage_messages"])

        missing = bot_missing_for_clean(interaction.app_permissions)
        if missing:
            raise BotMissingPermissions(missing)

        if not clean_service.try_acquire(channel.id):
            raise ModdyError(
                title=t("commands.clean.errors.busy_title", locale=locale),
                description=t("commands.clean.errors.busy", locale=locale),
                severity="warning",
            )

        try:
            await interaction.response.defer(ephemeral=True, thinking=True)

            guild_lang = await guild_locale(self.bot, interaction.guild)
            reason = t(
                "commands.clean.audit_reason", locale=guild_lang,
                moderator=interaction.user.name, id=interaction.user.id,
            )
            request = make_request(
                amount,
                member_id=member.id if member else None,
                kind=filter.value if filter else None,
            )

            # `!clear 10` is 10 messages above it, and its own line goes too.
            typed = invocation_message(interaction)
            try:
                result = await clean_service.run(
                    channel, request, reason=reason, before=typed,
                    open_log=self._clear_log(channel, interaction.user))
            except discord.Forbidden:
                # The pre-check passed but Discord still said no (a race, or
                # history hidden by an overwrite changed meanwhile).
                raise BotMissingPermissions(list(BOT_CLEAN_PERMISSIONS))

            if typed is not None and not result.failed:
                try:
                    await typed.delete()
                except discord.HTTPException as exc:
                    logger.debug("Could not delete the /clear line: %s", exc)

            logger.info(
                "[clear] guild=%s channel=%s moderator=%s requested=%s deleted=%s "
                "old=%s pinned=%s scanned=%s failed=%s",
                interaction.guild_id, channel.id, interaction.user.id, request.amount,
                result.deleted, result.skipped_old, result.kept_pinned, result.scanned,
                result.failed,
            )
            await interaction.followup.send(
                view=build_result_card(result, channel_id=channel.id, locale=locale),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
        finally:
            clean_service.release(channel.id)

    def _clear_log(self, channel, moderator):
        """The server-logs hook of ``/clear``, or ``None`` without the logs cog."""
        logs = self.bot.get_cog("ServerLogs")
        if logs is None:
            return None
        return lambda messages: messages_log.open_clear(
            logs.service, channel, messages, moderator)

    # ── /lock ────────────────────────────────────────────────────────────────

    def _channel_target(self, interaction: discord.Interaction,
                        channel: Optional[discord.abc.GuildChannel], locale: str, *,
                        allowed: tuple, bot_keys: tuple, error_key: str) -> discord.abc.GuildChannel:
        """The channel to act on, with the member's and Moddy's permissions
        checked IN it (Discord's own rule), before anything is touched."""
        target = channel or interaction.channel
        if not isinstance(target, allowed):
            raise ModdyError(
                title=t(f"{error_key}_title", locale=locale),
                description=t(error_key, locale=locale),
                severity="warning",
            )
        perms = (interaction.permissions if target.id == interaction.channel_id
                 else target.permissions_for(interaction.user))
        if not perms.manage_channels:
            raise MissingPermissions(["manage_channels"])
        missing = channel_missing(target, interaction.guild.me, bot_keys)
        if missing:
            raise BotMissingPermissions(missing)
        return target

    def _lock_target(self, interaction: discord.Interaction,
                     channel: Optional[discord.abc.GuildChannel], locale: str) -> discord.TextChannel:
        """The channel to lock / unlock (text channels only)."""
        return self._channel_target(
            interaction, channel, locale, allowed=(discord.TextChannel,),
            bot_keys=BOT_LOCK_PERMISSIONS, error_key="commands.lock.errors.unsupported")

    @app_commands.command(
        name="lock",
        description="Stop members from writing in a channel, optionally for a set time.",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.describe(
        channel="The channel to lock (default: this one)",
        reason="Why the channel is locked (shown in the channel)",
        duration="Unlock automatically after this long: 30m, 2h, 1d, 1w…",
    )
    async def lock(
        self,
        interaction: discord.Interaction,
        channel: Optional[discord.TextChannel] = None,
        reason: Optional[app_commands.Range[str, 1, 300]] = None,
        duration: Optional[Duration] = None,
    ):
        locale = get_locale(interaction)
        target = self._lock_target(interaction, channel, locale)
        try:
            delta = lock_rules.parse_duration(duration)
        except ValueError:
            raise ModdyError(
                title=t("commands.lock.errors.bad_duration_title", locale=locale),
                description=t("commands.lock.errors.bad_duration", locale=locale, value=duration),
                severity="warning",
            )
        if not lock_service.try_acquire(target.id):
            raise lock_error_card(LockError("busy"), locale)

        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
            guild_lang = await guild_locale(self.bot, interaction.guild)
            moderator = interaction.user
            audit = t(
                "commands.lock.audit_lock_reason" if reason else "commands.lock.audit_lock",
                locale=guild_lang, moderator=moderator.name, id=moderator.id, reason=reason or "",
            )
            try:
                outcome = await self.locks.lock(
                    target, moderator, reason=reason, duration=delta, audit_reason=audit,
                    notice_factory=lambda unlock_at: build_lock_notice(
                        locale=guild_lang, moderator=moderator,
                        reason=reason, unlock_at=unlock_at),
                )
            except LockError as err:
                raise lock_error_card(err, locale)
            except (discord.Forbidden, discord.HTTPException):
                # Rolled back by the service: the channel is as it was.
                raise BotMissingPermissions(list(BOT_LOCK_PERMISSIONS))

            logger.info(
                "[lock] guild=%s channel=%s moderator=%s until=%s staff_roles=%s notice=%s",
                interaction.guild_id, target.id, moderator.id,
                outcome.unlock_at.isoformat() if outcome.unlock_at else "manual",
                outcome.staff_roles, outcome.notice_posted)
            await interaction.followup.send(
                embed=build_locked_answer(outcome, locale=locale),
                ephemeral=True, allowed_mentions=NO_MENTIONS)
        finally:
            lock_service.release(target.id)

    # ── /unlock ──────────────────────────────────────────────────────────────

    @app_commands.command(
        name="unlock",
        description="Let members write again in a channel locked with /lock.",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.describe(channel="The channel to unlock (default: this one)")
    async def unlock(
        self,
        interaction: discord.Interaction,
        channel: Optional[discord.TextChannel] = None,
    ):
        locale = get_locale(interaction)
        target = self._lock_target(interaction, channel, locale)
        if not lock_service.try_acquire(target.id):
            raise lock_error_card(LockError("busy"), locale)

        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
            guild_lang = await guild_locale(self.bot, interaction.guild)
            moderator = interaction.user
            audit = t("commands.lock.audit_unlock", locale=guild_lang,
                      moderator=moderator.name, id=moderator.id)
            try:
                outcome = await self.locks.unlock(
                    target, audit_reason=audit,
                    notice_factory=lambda row: build_unlock_notice(
                        locale=guild_lang, moderator=moderator))
            except LockError as err:
                raise lock_error_card(err, locale)
            except (discord.Forbidden, discord.HTTPException):
                # The row stays: the same command can be run again.
                raise BotMissingPermissions(list(BOT_LOCK_PERMISSIONS))

            logger.info("[unlock] guild=%s channel=%s moderator=%s restored=%s skipped=%s",
                        interaction.guild_id, target.id, moderator.id,
                        outcome.restored, outcome.skipped)
            await interaction.followup.send(
                embed=build_unlocked_answer(outcome, locale=locale),
                ephemeral=True, allowed_mentions=NO_MENTIONS)
        finally:
            lock_service.release(target.id)

    # ── /slowmode ────────────────────────────────────────────────────────────

    @app_commands.command(
        name="slowmode",
        description="Set the slowmode of a channel (0 removes it, 6 hours at most).",
    )
    @surfaces(aliases=("slow", "lent"))
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.describe(
        duration="Time between two messages: 10s, 5m, 1h30m, or 0 to remove (6h max)",
        channel="The channel (default: this one)",
    )
    async def slowmode(
        self,
        interaction: discord.Interaction,
        duration: Duration,
        channel: Optional[Union[discord.TextChannel, discord.VoiceChannel]] = None,
    ):
        locale = get_locale(interaction)
        target = self._channel_target(
            interaction, channel, locale, allowed=(discord.TextChannel, discord.VoiceChannel),
            bot_keys=BOT_SLOWMODE_PERMISSIONS, error_key="commands.slowmode.errors.unsupported")
        try:
            delay = slowmode_rules.parse_delay(duration)
        except slowmode_rules.SlowmodeError as err:
            raise ModdyError(
                title=t(f"commands.slowmode.errors.{err.code}_title", locale=locale),
                description=t(f"commands.slowmode.errors.{err.code}", locale=locale, value=duration),
                severity="warning",
            )

        await interaction.response.defer(ephemeral=True, thinking=True)
        guild_lang = await guild_locale(self.bot, interaction.guild)
        moderator = interaction.user
        audit = t("commands.slowmode.audit", locale=guild_lang, moderator=moderator.name,
                  id=moderator.id, delay=slowmode_rules.format_delay(delay))
        try:
            outcome = await slowmode_service.set_slowmode(
                self.bot, target, delay, moderator.id, audit_reason=audit)
        except (discord.Forbidden, discord.HTTPException):
            # Nothing was changed (the pause is rolled back too).
            raise BotMissingPermissions(list(BOT_SLOWMODE_PERMISSIONS))

        logger.info("[slowmode] guild=%s channel=%s moderator=%s %ss -> %ss adaptive=%s",
                    interaction.guild_id, target.id, moderator.id,
                    outcome.previous, outcome.delay, outcome.adaptive)
        await interaction.followup.send(
            view=build_slowmode_card(outcome, locale=locale),
            ephemeral=True, allowed_mentions=NO_MENTIONS)

    # ── automatic unlock ─────────────────────────────────────────────────────

    @tasks.loop(seconds=LOCK_SWEEP_SECONDS)
    async def sweep_channel_locks(self):
        """Lift the locks whose time is up. A restart loses nothing: a lock that
        expired while the bot was down is a row in the past, claimed on the
        first pass."""
        if not self.bot.db or not self.bot.db.pool:
            return
        try:
            due = await self.bot.db.claim_due_channel_locks()
        except Exception as exc:  # noqa: BLE001 - the loop must survive a DB hiccup
            logger.error("Error claiming due channel locks: %s", exc, exc_info=True)
            return
        for row in due:
            try:
                guild = self.bot.get_guild(row["guild_id"])
                lang = await guild_locale(self.bot, guild) if guild else "en-US"
                await self.locks.auto_unlock(
                    row,
                    audit_reason=t("commands.lock.audit_auto", locale=lang),
                    notice_factory=lambda _row, lang=lang: build_unlock_notice(
                        locale=lang, moderator=None))
            except Exception as exc:  # noqa: BLE001 - one channel must not stop the sweep
                logger.error("Error lifting the lock of channel %s: %s",
                             row.get("channel_id"), exc, exc_info=True)

    @sweep_channel_locks.before_loop
    async def before_sweep_channel_locks(self):
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel):
        """A deleted channel has nothing left to restore."""
        if not self.bot.db or not self.bot.db.pool:
            return
        try:
            await self.bot.db.delete_channel_lock(channel.id)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Could not drop the lock of deleted channel %s: %s", channel.id, exc)


async def setup(bot):
    await bot.add_cog(ChannelModeration(bot))
