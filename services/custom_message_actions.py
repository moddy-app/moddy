"""Custom messages as actions: posted and edited from the dashboard, clicked in Discord.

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
from core.custommessages import model
from services.custom_message_effects import EffectRefused
from services.custom_message_service import MessageError

PEOPLE = frozenset({"human", "dashboard"})
#: Manage Server, and able to write where the message goes.
AUTHOR = ("manage_guild", "view_channel", "send_messages")
KEYWORDS = ("message", "announce", "annonce", "post", "embed", "edit", "modifier",
            "anuncio", "mensaje", "mensagem", "nachricht", "ankündigung")

MESSAGE_FIELD = (
    "The message: {sender: {name, avatar_url} or null, framed, accent_color, spoiler, blocks: [{type: 'text', content}, "
    "{type: 'separator', line, large}, {type: 'gallery', images: [{url}]}, "
    "{type: 'section', texts: [...], thumbnail: {url} or button: {label, url}}, "
    "{type: 'buttons', buttons: [{label, url} or {label, style, reply}]}, "
    "{type: 'select', placeholder, options: [{label, description, reply}]}]}. "
    "A reply is {accent_color, blocks} without reply buttons or menus. "
    "A button may be a '…' menu {menu: [{label, description, emoji, danger, url | reply}]}; "
    "{type: 'collapsible', items: [{label, description, expanded, blocks}]} folds blocks away. "
    "With framed: false, {type: 'container', accent_color, spoiler, blocks} draws a frame. "
    "A button, an option or a menu action may act through effects: "
    "[{type: 'role', mode: 'toggle' | 'add' | 'remove', role_ids}, "
    "{type: 'message', channel_id, content}, {type: 'ticket', category}].")


class SendParams(BaseModel):
    model_config = {"extra": "forbid"}

    message: Dict[str, Any] = Field(..., description=MESSAGE_FIELD)


class PressParams(BaseModel):
    model_config = {"extra": "forbid"}

    message_id: int = Field(..., description="The custom message that was clicked.")
    key: str = Field(..., max_length=20, description="What was clicked in it, by its address.")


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


@action("custom_messages.press", module=None, params=PressParams, risk=Risk.MEDIUM,
        surfaces=frozenset({"human"}), keywords=("button", "bouton"), timeout_s=60,
        delegable=False)
@_refusals
async def press(ctx: ActionContext, p: PressParams) -> ActionResult:
    """What a click does. Nobody needs a permission: whoever wrote the message
    had the ones that count (``services/custom_message_effects.py``)."""
    row = await ctx.bot.db.get_custom_message(ctx.guild.id, p.message_id)
    try:
        part = model.answers(model.parse(row["payload"])).get(p.key) if row else None
    except model.InvalidMessage:
        part = None
    if part is None or getattr(part, "disabled", False):
        return ActionResult.refused("custom_message_press_gone")
    try:
        pressed = await ctx.bot.custom_messages.presser.press(ctx, row, p.key, part)
    except EffectRefused as error:
        return ActionResult.refused(f"custom_message_{error.code}", **error.info)
    problem = pressed.problem
    if problem is not None and not pressed.done:
        return problem
    result = ActionResult("ok", done={"message_id": p.message_id, "key": p.key,
                                      "did": [kind for kind, _ in pressed.done]})
    result.native = (part, pressed)
    return result
