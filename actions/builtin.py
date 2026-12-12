"""Base read actions, available on every surface (P1-08, PLAN §6.4).

- ``server.info``: name, member count, creation date, and how many channels
  **the requester** can see, by type (counts only: never a list of private
  channels).
- ``modules.status``: the active modules and what they do, in English for
  the model (``modules.<id>.name`` / ``.description``), to answer "what can
  you do here?".
"""

from __future__ import annotations

from collections import Counter

import discord

from actions.registry import action
from actions.spec import ActionContext, ActionResult, NoParams, Risk
from utils.i18n import t

MODEL_LOCALE = "en-US"


def _can_view(channel, member, default_role) -> bool:
    try:
        perms = channel.permissions_for(member if member is not None else default_role)
        return bool(perms.view_channel)
    except Exception:  # noqa: BLE001 - unknown means "cannot see"
        return False


def _kind(channel) -> str:
    if isinstance(channel, discord.CategoryChannel):
        return "category"
    if isinstance(channel, discord.StageChannel):
        return "stage"
    if isinstance(channel, discord.VoiceChannel):
        return "voice"
    if isinstance(channel, discord.ForumChannel):
        return "forum"
    return "text"


@action("server.info", module=None, params=NoParams, risk=Risk.READ,
        keywords=("server", "serveur", "members", "membres", "created", "channels", "salons"))
async def server_info(ctx: ActionContext, params: NoParams) -> ActionResult:
    guild = ctx.guild
    member = ctx.actor.member
    default_role = getattr(guild, "default_role", None)
    visible = Counter(_kind(c) for c in (getattr(guild, "channels", None) or [])
                      if _can_view(c, member, default_role))
    created = getattr(guild, "created_at", None)
    data = {
        "name": getattr(guild, "name", ""),
        "member_count": getattr(guild, "member_count", None),
        "created": created.date().isoformat() if created is not None else None,
        "channels_you_can_see": dict(sorted(visible.items())),
    }
    return ActionResult("ok", data=data, human_key="actions.server.info.human",
                        human_vars={"name": data["name"], "members": data["member_count"] or 0})


@action("modules.status", module=None, params=NoParams, risk=Risk.READ,
        keywords=("module", "modules", "feature", "fonction", "can you", "sais faire"))
async def modules_status(ctx: ActionContext, params: NoParams) -> ActionResult:
    manager = getattr(ctx.bot, "module_manager", None)
    active = (getattr(manager, "active_modules", None) or {}).get(getattr(ctx.guild, "id", None)) or {}
    modules = []
    for module_id, instance in sorted(active.items()):
        if not getattr(instance, "enabled", False):
            continue
        state = "simulation" if getattr(instance, "is_simulation", False) else "active"
        modules.append({"id": module_id, "state": state,
                        "name": t(f"modules.{module_id}.name", locale=MODEL_LOCALE),
                        "does": t(f"modules.{module_id}.description", locale=MODEL_LOCALE)})
    return ActionResult("ok", data={"modules": modules}, human_key="actions.modules.status.human",
                        human_vars={"count": len(modules)})
