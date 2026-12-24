"""Actions from a text (prefix) command (``!ban``).

The same runner as the slash adapter: Guard, validation, handler, audit. It
sends nothing: the caller draws the answer from the
:class:`~actions.spec.ActionResult`.
"""

from __future__ import annotations

from typing import Any, Optional

from actions import runner
from actions.spec import ActionContext, ActionResult, Actor


def context_from_message(bot, message, *, locale: Optional[str] = None) -> ActionContext:
    author = message.author
    return ActionContext(bot=bot, guild=message.guild, channel=message.channel,
                         actor=Actor(surface="prefix", member=author,
                                     user_id=getattr(author, "id", None)),
                         locale=locale)


async def run_message(bot, message, action_id: str, *, locale: Optional[str] = None,
                      extras: Optional[dict] = None, **params: Any) -> ActionResult:
    """Run ``action_id`` for the author of ``message``. ``None`` parameters are dropped."""
    ctx = context_from_message(bot, message, locale=locale)
    if extras:
        ctx.extras.update(extras)
    return await runner.run(action_id, ctx, {k: v for k, v in params.items() if v is not None})
