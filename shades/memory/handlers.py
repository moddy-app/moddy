"""Handlers of the memory actions of the shades (PLAN §6.4, §9.2, §9.7, P2-06),
declared in ``shades/memory/actions.py``.

- ``memory.remember`` (LOW): the model proposes one typed note, the code
  validates it (``shades/memory/store.write``). A member note is always
  about the **requester** (no subject parameter: "remember that Paul is a
  thief" can only ever be about the requester, and is refused as an
  accusation / another member's name). Server notes need Manage Server,
  channel notes Manage Channels in that channel (PLAN §8.4 h: server notes
  only from admins). A value found only in someone else's words is refused
  as a manipulation (§8.4 e). The sleep-time extraction
  (``shades/memory/extract.py``) writes through this same action, on the
  ``system`` surface, member notes only.
- ``memory.forget`` (LOW): delete one key — the requester's own note on
  every server, or (with the same permissions) a server / channel note.
- ``memory.list`` (READ): the requester's notes usable **here** (scopes and
  confidentiality applied), plus this server's and channel's notes; never
  another member's (RL-05).
"""


from __future__ import annotations

import logging
from types import SimpleNamespace

from actions.spec import ActionContext, ActionResult
from shades.native_actions import turn_state

logger = logging.getLogger("moddy.shades.memory.actions")

def _shade_id(ctx: ActionContext) -> str:
    from shades.builtin import MODDY_SHADE_ID

    return ctx.via_shade or MODDY_SHADE_ID


def _may_write(ctx: ActionContext, level: str) -> bool:
    if level == "member":
        return True
    if ctx.actor.group != "shade":
        return False  # the extraction writes member notes only
    member = ctx.actor.member
    if member is None:
        return False
    if level == "guild":
        perms = getattr(member, "guild_permissions", None)
        return bool(perms is not None and (perms.administrator or perms.manage_guild))
    try:
        perms = ctx.channel.permissions_for(member)
    except Exception:  # noqa: BLE001
        return False
    return bool(perms.administrator or perms.manage_channels)


async def remember(ctx: ActionContext, params) -> ActionResult:
    from shades.memory import schema, store

    state = turn_state(ctx)
    user_id = ctx.actor.id
    if user_id is None or state is None or ctx.channel is None:
        return ActionResult.refused("surface")
    if not _may_write(ctx, params.level):
        return ActionResult.refused("memory_not_allowed")
    if ctx.origin is not None:
        try:
            origin = ctx.origin(params.value)
        except Exception:  # noqa: BLE001
            origin = "unknown"
        if origin == "other":
            refusal = ActionResult.refused("foreign_param", param="value")
            refusal.manipulation = True
            return refusal
    others = [name for uid, name in (state.names or {}).items() if uid != user_id and name]
    source = "extraction" if ctx.actor.group == "system" else "action"
    result = await store.write(
        ctx.bot, guild=ctx.guild, channel=ctx.channel, author_id=user_id,
        draft=schema.Draft(params.level, params.category, params.key, params.value),
        shade_id=_shade_id(ctx), other_names=others,
        message_id=state.request_message_id, source=source)
    if not result.ok:
        if result.code == "failed":
            return ActionResult.failed("memory_failed")
        refusal = ActionResult.refused(f"memory_{result.code}")
        if result.code in ("instruction", "not_about_self"):
            refusal.manipulation = result.code == "instruction"
        return refusal
    note = result.note or {}
    return ActionResult("ok", done={"key": note.get("key"), "level": note.get("level"),
                                    "updated": result.updated},
                        data={"remembered": {"key": note.get("key"), "value": note.get("value"),
                                             "level": note.get("level")},
                              "visibility": note.get("visibility"),
                              "note": "Saved. The member can see, delete or export it with "
                                      "/shades memory."})


async def forget(ctx: ActionContext, params) -> ActionResult:
    from shades.memory import store

    user_id = ctx.actor.id
    if user_id is None or ctx.channel is None:
        return ActionResult.refused("surface")
    if not _may_write(ctx, params.level):
        return ActionResult.refused("memory_not_allowed")
    try:
        deleted = await store.forget(ctx.bot, guild=ctx.guild, channel=ctx.channel,
                                     user_id=user_id, level=params.level, key=params.key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("memory.forget failed: %s", exc)
        return ActionResult.failed("memory_failed")
    if not deleted:
        return ActionResult.refused("memory_not_found")
    return ActionResult("ok", done={"deleted": deleted, "level": params.level},
                        data={"forgotten": deleted})


def local_filter(ctx: ActionContext):
    """The turn's confidentiality filter (``services.shades_service._filter_context``)."""
    from services.shades_service import _filter_context

    perceived = SimpleNamespace(guild_id=ctx.guild.id, channel_id=ctx.channel.id,
                                author_id=ctx.actor.id)

    def run(chunks):
        return _filter_context(ctx.bot, ctx.guild, ctx.channel, perceived, chunks).kept
    return run


async def list_notes(ctx: ActionContext, params) -> ActionResult:
    from shades.memory import store

    user_id = ctx.actor.id
    if user_id is None or ctx.channel is None:
        return ActionResult.refused("surface")
    notes = await store.usable_notes(ctx.bot, guild=ctx.guild, channel=ctx.channel,
                                     requester_id=user_id, shade_id=_shade_id(ctx),
                                     local_filter=local_filter(ctx))
    shown = [{"level": n.level, "category": n.category, "key": n.key, "value": n.value}
             for n in notes[:20]]
    return ActionResult("ok", data={"notes": shown, "count": len(notes),
                                    "note": "Only what may be said here. The member sees "
                                            "every note about them with /shades memory."})
