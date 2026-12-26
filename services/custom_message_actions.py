"""Custom messages as actions: ``/message``, its buttons and the dashboard.

People only. The action happens in ``ctx.channel`` (the channel the message is
posted in, not the one the command was typed in): Manage Server, and being able
to write there, are checked on it, threads included. See docs/guides/ACTIONS.md
and docs/features/CUSTOM_MESSAGES.md.
"""

from __future__ import annotations

import functools
from typing import Any, Dict

from pydantic import BaseModel, Field

from actions.registry import action
from actions.spec import ActionContext, ActionResult, Risk
from services.custom_message_service import MessageError

PEOPLE = frozenset({"human", "dashboard"})
#: Manage Server, and able to write where the message goes.
AUTHOR = ("manage_guild", "view_channel", "send_messages")
KEYWORDS = ("message", "announce", "annonce", "post", "embed", "edit", "modifier",
            "anuncio", "mensaje", "mensagem", "nachricht", "ankündigung")

MESSAGE_FIELD = (
    "The message: {accent_color, spoiler, blocks: [{type: 'text', content}, "
    "{type: 'separator', line, large}, {type: 'gallery', images: [{url}]}, "
    "{type: 'section', texts: [...], thumbnail: {url} or button: {label, url}}, "
    "{type: 'buttons', buttons: [{label, url} or {label, style, reply}]}, "
    "{type: 'select', placeholder, options: [{label, description, reply}]}]}. "
    "A reply is {accent_color, blocks} without reply buttons or menus. "
    "A button may be a '…' menu {menu: [{label, description, emoji, danger, url | reply}]}; "
    "{type: 'collapsible', items: [{label, description, expanded, blocks}]} folds blocks away.")


class SendParams(BaseModel):
    model_config = {"extra": "forbid"}

    message: Dict[str, Any] = Field(..., description=MESSAGE_FIELD)


class EditParams(SendParams):
    message_id: int = Field(..., description="The message Moddy posted, to rewrite.")


def _refusals(handler):
    @functools.wraps(handler)
    async def run(ctx, params):
        if getattr(ctx.bot, "custom_messages", None) is None:
            return ActionResult.refused("custom_message_unavailable")
        if ctx.channel is None:
            return ActionResult.refused("channel_unknown", param="channel")
        try:
            return await handler(ctx, params)
        except MessageError as error:
            return ActionResult.refused(f"custom_message_{error.code}", **error.info)
    return run


def _done(ctx: ActionContext, message_id: int) -> ActionResult:
    data = {"message_id": str(message_id), "channel_id": str(ctx.channel.id),
            "url": f"https://discord.com/channels/{ctx.guild.id}/{ctx.channel.id}/{message_id}"}
    return ActionResult("ok", done=dict(data), data=dict(data))


@action("custom_messages.send", module=None, params=SendParams, risk=Risk.MEDIUM, scope="channel",
        member_perms=AUTHOR, bot_perms=("view_channel", "send_messages"), surfaces=PEOPLE,
        keywords=KEYWORDS, timeout_s=20, private_content=True, delegable=False)
@_refusals
async def send(ctx: ActionContext, p: SendParams) -> ActionResult:
    source = "dashboard" if ctx.actor.surface == "dashboard" else "command"
    sent = await ctx.bot.custom_messages.send(
        ctx.guild, ctx.actor.member, ctx.channel, p.message, source=source)
    return _done(ctx, sent.id)


@action("custom_messages.edit", module=None, params=EditParams, risk=Risk.MEDIUM, scope="channel",
        member_perms=AUTHOR, bot_perms=("view_channel", "read_message_history"), surfaces=PEOPLE,
        keywords=KEYWORDS, timeout_s=20, private_content=True, delegable=False)
@_refusals
async def edit(ctx: ActionContext, p: EditParams) -> ActionResult:
    await ctx.bot.custom_messages.edit(
        ctx.guild, ctx.actor.member, ctx.channel, p.message_id, p.message)
    return _done(ctx, p.message_id)
