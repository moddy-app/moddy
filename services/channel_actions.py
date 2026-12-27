"""The channel commands as actions: clean, lock, unlock, slowmode.

The work stays in ``services/channel_clean_service.py``,
``channel_lock_service.py`` and ``channel_slowmode_service.py``, which the
slash commands use too. Permissions are checked in the channel concerned,
like ``cogs/channel_moderation.py`` does.

A refusal reuses the slash command's own text (``commands.lock.errors.*``,
``commands.clean.errors.*``).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Literal, Optional

import discord
from pydantic import BaseModel, Field

from actions.registry import action
from actions.spec import ActionContext, ActionResult, Risk
from core.channelmod import lock as lock_rules
from core.channelmod.clean import MAX_AMOUNT, MIN_AMOUNT, make_request
from core.channelmod.slowmode import MAX_SLOWMODE
from core.serverlogs.listeners import messages as messages_log
from services import channel_clean_service as clean_service
from services import channel_lock_service as lock_service
from services import channel_slowmode_service as slowmode_service
from utils.guild_language import guild_locale

_HUMAN = ("human",)


class CleanParams(BaseModel):
    model_config = {"extra": "forbid"}

    amount: int = Field(..., ge=MIN_AMOUNT, le=MAX_AMOUNT, description="How many messages")
    member_id: Optional[int] = Field(None, description="Only this member's messages")
    kind: Optional[Literal["clean_bots", "clean_links", "clean_attachments"]] = Field(
        None, description="Only bot messages, links or attachments")


class LockParams(BaseModel):
    model_config = {"extra": "forbid"}

    channel_id: int = Field(..., description="The text channel")
    duration_s: Optional[int] = Field(None, ge=1, description="Unlock after this many seconds")
    reason: Optional[str] = Field(None, max_length=300, description="Shown in the channel")


class UnlockParams(BaseModel):
    model_config = {"extra": "forbid"}

    channel_id: int = Field(..., description="The text channel")


class SlowmodeParams(BaseModel):
    model_config = {"extra": "forbid"}

    channel_id: int = Field(..., description="The channel")
    delay_s: int = Field(..., ge=0, le=MAX_SLOWMODE, description="Seconds between two messages")


def _audit_reason(ctx: ActionContext, detail: Optional[str] = None) -> str:
    name = getattr(ctx.actor.member, "name", None) or str(ctx.actor.id)
    return f"@{name} ({ctx.actor.id}) : {detail or '-'}"[:512]


def _lock_refusal(error) -> ActionResult:
    info = error.info or {}
    variables = {}
    if error.code == "already_locked":
        variables["moderator"] = f"<@{info['locked_by']}>" if info.get("locked_by") else "?"
    result = ActionResult("refused", reason=f"commands.lock.errors.{error.code}",
                          reason_vars=variables)
    result.native = error
    return result


def _clear_log(ctx: ActionContext, channel):
    """The server-logs hook of a purge, or ``None`` without the logs cog."""
    logs = ctx.bot.get_cog("ServerLogs")
    if logs is None:
        return None
    return lambda messages: messages_log.open_clear(
        logs.service, channel, messages, ctx.actor.member)


@action("moderation.clean", params=CleanParams, module=None, risk=Risk.HIGH,
        member_perms=("manage_messages",),
        bot_perms=("manage_messages", "read_message_history"), scope="channel",
        surfaces=_HUMAN, delegable=False, timeout_s=300.0)
async def clean(ctx: ActionContext, p: CleanParams) -> ActionResult:
    channel = ctx.channel
    if not clean_service.is_cleanable(channel):
        return ActionResult("refused", reason="commands.clean.errors.unsupported")
    if not clean_service.try_acquire(channel.id):
        return ActionResult("refused", reason="commands.clean.errors.busy")
    try:
        outcome = await clean_service.run(
            channel, make_request(p.amount, member_id=p.member_id, kind=p.kind),
            reason=_audit_reason(ctx), before=ctx.extras.get("before"),
            open_log=_clear_log(ctx, channel))
    finally:
        clean_service.release(channel.id)
    result = ActionResult("ok", done={"channel_id": channel.id, "deleted": outcome.deleted})
    result.native = outcome
    return result


@action("moderation.lock", params=LockParams, module=None, risk=Risk.HIGH,
        member_perms=("manage_channels",), bot_perms=("manage_roles",), scope="channel",
        channel_param="channel_id", surfaces=_HUMAN, delegable=False, timeout_s=30.0)
async def lock(ctx: ActionContext, p: LockParams) -> ActionResult:
    from utils.lock_views import build_lock_notice

    channel = ctx.guild.get_channel(p.channel_id)
    if not isinstance(channel, discord.TextChannel):
        return ActionResult("refused", reason="commands.lock.errors.unsupported")
    duration = timedelta(seconds=p.duration_s) if p.duration_s else None
    if duration and not lock_rules.MIN_DURATION <= duration <= lock_rules.MAX_DURATION:
        return ActionResult.refused("lock_duration")
    if not lock_service.try_acquire(channel.id):
        return _lock_refusal(lock_service.LockError("busy"))
    locale = await guild_locale(ctx.bot, ctx.guild)
    moderator = ctx.actor.member
    try:
        outcome = await lock_service.ChannelLockService(ctx.bot).lock(
            channel, moderator, reason=p.reason, duration=duration,
            audit_reason=_audit_reason(ctx, p.reason),
            notice_factory=lambda unlock_at: build_lock_notice(
                locale=locale, moderator_id=moderator.id, reason=p.reason,
                unlock_at=unlock_at))
    except lock_service.LockError as error:
        return _lock_refusal(error)
    finally:
        lock_service.release(channel.id)
    result = ActionResult("ok", done={"channel_id": channel.id})
    result.native = outcome
    return result


@action("moderation.unlock", params=UnlockParams, module=None, risk=Risk.HIGH,
        member_perms=("manage_channels",), bot_perms=("manage_roles",), scope="channel",
        channel_param="channel_id", surfaces=_HUMAN, delegable=False, timeout_s=30.0)
async def unlock(ctx: ActionContext, p: UnlockParams) -> ActionResult:
    from utils.lock_views import build_unlock_notice

    channel = ctx.guild.get_channel(p.channel_id)
    if not isinstance(channel, discord.TextChannel):
        return ActionResult("refused", reason="commands.lock.errors.unsupported")
    if not lock_service.try_acquire(channel.id):
        return _lock_refusal(lock_service.LockError("busy"))
    locale = await guild_locale(ctx.bot, ctx.guild)
    try:
        outcome = await lock_service.ChannelLockService(ctx.bot).unlock(
            channel, audit_reason=_audit_reason(ctx),
            notice_factory=lambda row: build_unlock_notice(
                locale=locale, moderator_id=ctx.actor.id))
    except lock_service.LockError as error:
        return _lock_refusal(error)
    finally:
        lock_service.release(channel.id)
    result = ActionResult("ok", done={"channel_id": channel.id})
    result.native = outcome
    return result


@action("moderation.slowmode", params=SlowmodeParams, module=None, risk=Risk.MEDIUM,
        member_perms=("manage_channels",), bot_perms=("manage_channels",), scope="channel",
        channel_param="channel_id", surfaces=_HUMAN, delegable=False, timeout_s=20.0)
async def slowmode(ctx: ActionContext, p: SlowmodeParams) -> ActionResult:
    channel = ctx.guild.get_channel(p.channel_id)
    if not isinstance(channel, (discord.TextChannel, discord.VoiceChannel)):
        return ActionResult("refused", reason="commands.slowmode.errors.unsupported")
    outcome = await slowmode_service.set_slowmode(
        ctx.bot, channel, p.delay_s, ctx.actor.id, audit_reason=_audit_reason(ctx))
    result = ActionResult("ok", done={"channel_id": channel.id, "delay_s": p.delay_s,
                                      "previous_s": outcome.previous})
    result.native = outcome
    return result
