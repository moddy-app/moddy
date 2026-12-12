"""Handlers of the server actions declared in ``services/server_actions.py`` (P2-04).

Imported on the first call only (``_lazy`` there): the declarations stay
small in memory for the servers that never use them (Shades RAM budget,
docs/infra/RAILWAY.md). Read ``services/server_actions.py`` first: the
rules every handler here holds are listed in its docstring.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Dict, Iterable, List, Optional, Tuple

import discord

from actions.guard import _missing, _position
from actions.spec import ActionContext, ActionResult, Risk
from actions.undo import UndoParams, load_run, usable_snapshot
from services.server_actions import (
    DANGEROUS_PERMISSIONS, EVERYONE_WORDS, HERE_WORDS, MASS_MENTIONS_PER_CHANNEL_DAY,
    PINS_FULL_CODE, SNAPSHOT_MAX_MEMBERS, SNAPSHOT_MAX_OVERWRITES, SNAPSHOT_VERSION,
)
from services.server_action_params import (
    AnnounceParams, ChannelParams, CreateChannelParams, CreateRoleParams, EditChannelParams,
    FindMemberParams,
    FindRoleParams,
    EditRoleParams, MemberRoleParams, PinParams, RoleParams, SetPermissionsParams,
)

logger = logging.getLogger("moddy.actions.server")

REDIS_TIMEOUT_S = 1.0
DB_TIMEOUT_S = 5.0

_LINK = re.compile(r"(https?://|www\.|discord(?:app)?\.(?:gg|com/invite)/|discord\.gg/)",
                   re.IGNORECASE)
_MASS_TOKEN = re.compile(r"@(everyone|here)", re.IGNORECASE)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def _reason(ctx: ActionContext) -> str:
    from actions.runner import audit_reason

    return audit_reason(ctx)[:512]


def _get_channel(ctx: ActionContext, channel_id: Optional[int]):
    getter = getattr(ctx.guild, "get_channel", None)
    return getter(int(channel_id)) if channel_id and callable(getter) else None


def _type(channel) -> Optional[str]:
    kind = getattr(channel, "type", None)
    return getattr(kind, "name", None) or (str(kind) if kind is not None else None)


def _is_thread(channel) -> bool:
    return isinstance(channel, discord.Thread) or _type(channel) in (
        "public_thread", "private_thread", "news_thread")


def _is_owner(ctx: ActionContext, member) -> bool:
    return getattr(member, "id", None) == getattr(ctx.guild, "owner_id", None)


def _require(ctx: ActionContext, channel, keys: List[str]) -> Optional[ActionResult]:
    """The runner's check, for an inverse whose channel is only in the snapshot."""
    scope = "channel" if channel is not None else "guild"
    missing = _missing(scope, channel, ctx.guild, ctx.actor.member, keys)
    if missing:
        return ActionResult.refused("member_perms", permissions=missing)
    missing = _missing(scope, channel, ctx.guild, getattr(ctx.guild, "me", None), keys)
    if missing:
        return ActionResult.refused("bot_perms", permissions=missing)
    return None


def _above(ctx: ActionContext, target) -> Optional[ActionResult]:
    """The requester (owner excepted) and the bot are above ``target`` (§2)."""
    position = _position(target)
    member = ctx.actor.member
    if not _is_owner(ctx, member) and (member is None or _position(member) <= position):
        return ActionResult.refused("hierarchy_member", param="target")
    me = getattr(ctx.guild, "me", None)
    if me is None or _position(me) <= position:
        return ActionResult.refused("hierarchy_bot", param="target")
    return None


def _not_held(perms, names: Iterable[str]) -> List[str]:
    if getattr(perms, "administrator", False):
        return []
    return [n for n in names if not getattr(perms, n, False)]


def _held_check(ctx: ActionContext, names: Iterable[str], channel=None) -> Optional[ActionResult]:
    """RL-02: who asks (and the bot) must hold every permission they change."""
    names = list(dict.fromkeys(names))
    if not names:
        return None
    member = ctx.actor.member
    if not _is_owner(ctx, member):
        perms = (channel.permissions_for(member) if channel is not None
                 else getattr(member, "guild_permissions", None))
        missing = _not_held(perms, names)
        if missing:
            return ActionResult.refused("perms_not_held", permissions=missing)
    me = getattr(ctx.guild, "me", None)
    perms = (channel.permissions_for(me) if channel is not None
             else getattr(me, "guild_permissions", None))
    missing = _not_held(perms, names)
    if missing:
        return ActionResult.refused("bot_perms", permissions=missing)
    return None


def _flag_names(value: int) -> List[str]:
    perms = discord.Permissions(int(value))
    return [name for name, on in perms if on]


def _color(value: Optional[str]) -> Optional[int]:
    return None if value is None else int(value.lstrip("#"), 16)


def _snapshot(kind: str, **data: Any) -> Dict[str, Any]:
    return {"version": SNAPSHOT_VERSION, "kind": kind, **data}


async def _moderated(ctx: ActionContext, text: Optional[str]) -> Tuple[Optional[str], Optional[ActionResult]]:
    """A text a shade writes for members (name, topic, announcement): P1-06 output check.

    Fails closed. Returns the cleaned text. A human typed it themselves: kept.
    """
    if not text or not ctx.via_shade:
        return text, None
    from services.module_config_actions import _moderate

    verdict = await _moderate(ctx, text)
    if not verdict.allowed:
        refusal = ActionResult.refused("text_refused")
        refusal.data = {"check": verdict.reason}
        return None, refusal
    return verdict.text or text, None


def _day() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d")


def pins_key(guild_id: int, channel_id: int, day: Optional[str] = None) -> str:
    return f"shades:pins:own:{guild_id}:{channel_id}:{day or _day()}"


def mass_mentions_key(guild_id: int, channel_id: int, day: Optional[str] = None) -> str:
    return f"shades:mass_mentions:{guild_id}:{channel_id}:{day or _day()}"


async def _take_daily(ctx: ActionContext, key: str, limit: int,
                      over: str) -> Optional[ActionResult]:
    """Count one in a per-day Redis counter. Redis down = refused (fail-closed)."""
    redis = getattr(ctx.bot, "redis", None)
    if redis is None:
        return ActionResult.refused("limit_unavailable")
    try:
        count = await asyncio.wait_for(redis.incr(key), timeout=REDIS_TIMEOUT_S)
        if int(count) == 1:
            await asyncio.wait_for(redis.expire(key, 2 * 24 * 3600), timeout=REDIS_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001
        logger.warning("daily limit %s unavailable: %s", key, exc)
        return ActionResult.refused("limit_unavailable")
    if int(count) > limit:
        return ActionResult.refused(over, max=limit)
    return None


def _overwrite_pair(overwrite) -> Optional[List[int]]:
    if overwrite is None:
        return None
    allow, deny = overwrite.pair()
    if not allow.value and not deny.value:
        return None
    return [int(allow.value), int(deny.value)]


def _overwrite_of(channel, target) -> Optional[List[int]]:
    overwrites = getattr(channel, "overwrites", None) or {}
    for key, value in overwrites.items():
        if getattr(key, "id", None) == getattr(target, "id", None):
            return _overwrite_pair(value)
    return None


def _from_pair(pair: Optional[List[int]]):
    if not pair:
        return None
    return discord.PermissionOverwrite.from_pair(discord.Permissions(int(pair[0])),
                                                 discord.Permissions(int(pair[1])))


def _changed_bits(before: Optional[List[int]], after: Optional[List[int]]) -> List[str]:
    a = before or [0, 0]
    b = after or [0, 0]
    return _flag_names((a[0] ^ b[0]) | (a[1] ^ b[1]))


# --------------------------------------------------------------------------- #
# Channels
# --------------------------------------------------------------------------- #



async def create_channel(ctx: ActionContext, p: CreateChannelParams) -> ActionResult:
    category = _get_channel(ctx, p.category_id)
    if p.category_id is not None and _type(category) != "category":
        return ActionResult.refused("not_a_category")
    if p.kind == "category" and category is not None:
        return ActionResult.refused("not_a_category")
    name, refusal = await _moderated(ctx, p.name)
    if refusal is not None:
        return refusal
    topic, refusal = await _moderated(ctx, p.topic)
    if refusal is not None:
        return refusal
    guild = ctx.guild
    options: Dict[str, Any] = {"reason": _reason(ctx)}
    if category is not None:
        options["category"] = category
        # A channel created in a private category stays private: it takes the
        # category's overwrites, like "synced" in the Discord client.
        overwrites = getattr(category, "overwrites", None)
        if overwrites:
            options["overwrites"] = overwrites
    if p.kind == "text":
        if topic:
            options["topic"] = topic
        channel = await guild.create_text_channel(name, **options)
    elif p.kind == "voice":
        channel = await guild.create_voice_channel(name, **options)
    else:
        options.pop("category", None)
        channel = await guild.create_category(name, **options)
    result = ActionResult("ok", done={"channel_id": channel.id, "kind": p.kind, "name": channel.name},
                          data={"channel": f"<#{channel.id}>", "kind": p.kind})
    result.snapshot = _snapshot("channel_create", channel_id=channel.id)
    return result


async def undo_create_channel(ctx: ActionContext, p: UndoParams) -> ActionResult:
    row, refusal = await load_run(ctx, p.run_id, ("channels.create",))
    if refusal is not None:
        return refusal
    channel = _get_channel(ctx, usable_snapshot(row).get("channel_id"))
    if channel is None:
        return ActionResult.refused("undo_nothing")
    refusal = _require(ctx, channel, ["manage_channels"])
    if refusal is not None:
        return refusal
    # Never lose anything: a channel someone already wrote in (or a category
    # that holds channels now) is not deleted by an undo.
    if getattr(channel, "last_message_id", None) or list(getattr(channel, "channels", []) or []):
        return ActionResult.refused("undo_channel_used")
    await channel.delete(reason=_reason(ctx))
    return ActionResult("ok", done={"deleted_channel_id": channel.id})


def _channel_fields(channel) -> Dict[str, Any]:
    return {"name": getattr(channel, "name", None), "topic": getattr(channel, "topic", None),
            "slowmode_seconds": getattr(channel, "slowmode_delay", None),
            "nsfw": getattr(channel, "nsfw", None),
            "category_id": getattr(channel, "category_id", None)}


_EDIT_KWARGS = {"name": "name", "topic": "topic", "slowmode_seconds": "slowmode_delay",
                "nsfw": "nsfw"}


async def edit_channel(ctx: ActionContext, p: EditChannelParams) -> ActionResult:
    channel = _get_channel(ctx, p.channel_id)
    if channel is None or _is_thread(channel):
        return ActionResult.refused("channel_unknown", param="channel_id")
    current = _channel_fields(channel)
    wanted = {k: getattr(p, k) for k in ("name", "topic", "slowmode_seconds", "nsfw", "category_id")
              if getattr(p, k) is not None}
    for key in ("name", "topic"):
        if key in wanted:
            text, refusal = await _moderated(ctx, wanted[key])
            if refusal is not None:
                return refusal
            wanted[key] = text
    changes = {k: v for k, v in wanted.items() if current.get(k) != v}
    if not changes:
        return ActionResult.refused("no_change")
    kwargs: Dict[str, Any] = {_EDIT_KWARGS[k]: v for k, v in changes.items() if k in _EDIT_KWARGS}
    if "category_id" in changes:
        destination = _get_channel(ctx, changes["category_id"])
        if _type(destination) != "category":
            return ActionResult.refused("not_a_category")
        # Discord: Manage Channels on the channel AND on the destination.
        refusal = _require(ctx, destination, ["manage_channels"])
        if refusal is not None:
            return refusal
        kwargs["category"] = destination
    await channel.edit(reason=_reason(ctx), **kwargs)
    before = {k: current.get(k) for k in changes}
    result = ActionResult("ok", done={"channel_id": channel.id, "changed": sorted(changes)},
                          data={"channel": f"<#{channel.id}>", "changed": sorted(changes)})
    result.snapshot = _snapshot("channel_edit", channel_id=channel.id, before=before,
                                after=dict(changes))
    return result


async def revert_channel_edit(ctx: ActionContext, p: UndoParams) -> ActionResult:
    row, refusal = await load_run(ctx, p.run_id, ("channels.edit",))
    if refusal is not None:
        return refusal
    snap = usable_snapshot(row)
    channel = _get_channel(ctx, snap.get("channel_id"))
    if channel is None:
        return ActionResult.refused("undo_nothing")
    refusal = _require(ctx, channel, ["manage_channels"])
    if refusal is not None:
        return refusal
    current = _channel_fields(channel)
    after, before = snap.get("after") or {}, snap.get("before") or {}
    if any(current.get(k) != v for k, v in after.items()):
        return ActionResult.refused("undo_changed_since")
    kwargs: Dict[str, Any] = {_EDIT_KWARGS[k]: v for k, v in before.items() if k in _EDIT_KWARGS}
    if "category_id" in before:
        destination = _get_channel(ctx, before["category_id"]) if before["category_id"] else None
        if before["category_id"] and destination is None:
            return ActionResult.refused("undo_nothing")
        if destination is not None:
            refusal = _require(ctx, destination, ["manage_channels"])
            if refusal is not None:
                return refusal
        kwargs["category"] = destination
    await channel.edit(reason=_reason(ctx), **kwargs)
    return ActionResult("ok", done={"channel_id": channel.id, "restored": sorted(before)})


_RESTORABLE_TYPES = ("text", "news", "voice", "category")


def channel_snapshot(channel) -> Dict[str, Any]:
    """What ``channels.restore`` needs to recreate ``channel`` (never its messages)."""
    overwrites = []
    for target, value in list((getattr(channel, "overwrites", None) or {}).items())[
            :SNAPSHOT_MAX_OVERWRITES]:
        pair = _overwrite_pair(value) or [0, 0]
        overwrites.append({"id": getattr(target, "id", None),
                           "type": "member" if isinstance(target, (discord.Member, discord.User))
                           or getattr(target, "top_role", None) is not None else "role",
                           "allow": pair[0], "deny": pair[1]})
    kind = _type(channel)
    return _snapshot(
        "channel_delete", channel_id=channel.id, type=kind,
        restorable=kind in _RESTORABLE_TYPES, name=getattr(channel, "name", None),
        position=getattr(channel, "position", None),
        category_id=getattr(channel, "category_id", None),
        topic=getattr(channel, "topic", None), nsfw=getattr(channel, "nsfw", None),
        slowmode_seconds=getattr(channel, "slowmode_delay", None),
        bitrate=getattr(channel, "bitrate", None), user_limit=getattr(channel, "user_limit", None),
        overwrites=overwrites)


async def delete_channel(ctx: ActionContext, p: ChannelParams) -> ActionResult:
    channel = _get_channel(ctx, p.channel_id)
    if channel is None or _is_thread(channel):
        return ActionResult.refused("channel_unknown", param="channel_id")
    snap = channel_snapshot(channel)
    await channel.delete(reason=_reason(ctx))
    note = ("Deleted. It can be recreated with its settings and permissions, but its "
            "messages are gone for good." if snap["restorable"] else
            "Deleted. This kind of channel cannot be recreated by an undo.")
    result = ActionResult("ok", done={"channel_id": channel.id, "type": snap["type"]},
                          data={"channel": f"#{snap['name']}", "note": note})
    result.snapshot = snap
    return result


def _rebuild_overwrites(ctx: ActionContext, items: List[Dict[str, Any]]) -> Tuple[dict, int]:
    out, skipped = {}, 0
    for item in items or []:
        target_id = item.get("id")
        target = (ctx.guild.get_role(target_id) if item.get("type") == "role"
                  else ctx.guild.get_member(target_id)) if target_id else None
        if target is None:
            skipped += 1
            continue
        out[target] = _from_pair([item.get("allow") or 0, item.get("deny") or 0])
    return out, skipped


async def restore_channel(ctx: ActionContext, p: UndoParams) -> ActionResult:
    row, refusal = await load_run(ctx, p.run_id, ("channels.delete",))
    if refusal is not None:
        return refusal
    snap = usable_snapshot(row)
    if not snap.get("restorable"):
        return ActionResult.refused("undo_not_supported")
    category = _get_channel(ctx, snap.get("category_id")) if snap.get("type") != "category" else None
    refusal = _require(ctx, category, ["manage_channels"])
    if refusal is not None:
        return refusal
    overwrites, skipped = _rebuild_overwrites(ctx, snap.get("overwrites") or [])
    if overwrites:
        # Putting overwrites back is a permission change: Manage Roles, and
        # only the permissions both the requester and the bot hold (RL-02).
        refusal = _require(ctx, None, ["manage_roles"])
        if refusal is not None:
            return refusal
        bits = 0
        for item in snap.get("overwrites") or []:
            bits |= int(item.get("allow") or 0) | int(item.get("deny") or 0)
        refusal = _held_check(ctx, _flag_names(bits))
        if refusal is not None:
            return refusal
    options: Dict[str, Any] = {"reason": _reason(ctx), "overwrites": overwrites}
    if snap.get("position") is not None:
        options["position"] = snap["position"]
    kind, name = snap.get("type"), snap.get("name") or "restored"
    if kind == "category":
        channel = await ctx.guild.create_category(name, **options)
    else:
        if category is not None:
            options["category"] = category
        if kind == "voice":
            for key in ("bitrate", "user_limit"):
                if snap.get(key):
                    options[key] = snap[key]
            channel = await ctx.guild.create_voice_channel(name, **options)
        else:
            for key, arg in (("topic", "topic"), ("nsfw", "nsfw"),
                             ("slowmode_seconds", "slowmode_delay")):
                if snap.get(key):
                    options[arg] = snap[key]
            if kind == "news":
                options["news"] = True
            channel = await ctx.guild.create_text_channel(name, **options)
    note = "Recreated with its settings and permissions; its old messages are gone."
    if skipped:
        note += f" {skipped} permission overwrite(s) skipped: their role or member is gone."
    return ActionResult("ok", done={"channel_id": channel.id, "skipped_overwrites": skipped},
                        data={"channel": f"<#{channel.id}>", "note": note,
                              "note_key": "actions.undo_notes.messages_lost"})


# --------------------------------------------------------------------------- #
# Channel permission overwrites
# --------------------------------------------------------------------------- #

async def _set_overwrite(ctx: ActionContext, channel, target, p: SetPermissionsParams,
                         kind: str) -> ActionResult:
    refusal = _held_check(ctx, list(p.allow) + list(p.deny) + list(p.reset), channel)
    if refusal is not None:
        return refusal
    before = _overwrite_of(channel, target)
    overwrite = _from_pair(before) or discord.PermissionOverwrite()
    for name in p.allow:
        setattr(overwrite, name, True)
    for name in p.deny:
        setattr(overwrite, name, False)
    for name in p.reset:
        setattr(overwrite, name, None)
    after = _overwrite_pair(overwrite)
    if after == before:
        return ActionResult.refused("no_change")
    await channel.set_permissions(target, overwrite=_from_pair(after), reason=_reason(ctx))
    mention = "@everyone" if kind == "everyone" else getattr(target, "mention", str(target.id))
    result = ActionResult("ok", done={"channel_id": channel.id, "target_id": target.id,
                                      "allow": list(p.allow), "deny": list(p.deny),
                                      "reset": list(p.reset)},
                          data={"channel": f"<#{channel.id}>", "target": mention})
    result.snapshot = _snapshot("channel_overwrite", channel_id=channel.id, target_id=target.id,
                                target_type="role" if kind != "member" else "member",
                                before=before, after=after)
    return result


def _everyone_risk(ctx: ActionContext, p: SetPermissionsParams) -> Risk:
    """An overwrite for @everyone opens or closes the channel to the whole server."""
    if p.target_id == getattr(ctx.guild, "id", None):
        return Risk.CRITICAL
    return Risk.HIGH


async def set_channel_permissions(ctx: ActionContext, p: SetPermissionsParams) -> ActionResult:
    channel = _get_channel(ctx, p.channel_id)
    if channel is None:
        return ActionResult.refused("channel_unknown", param="channel_id")
    if p.target_id == getattr(ctx.guild, "id", None):
        return await _set_overwrite(ctx, channel, ctx.guild.default_role, p, "everyone")
    target = ctx.guild.get_role(p.target_id)
    kind = "role"
    if target is None:
        target, kind = ctx.guild.get_member(p.target_id), "member"
    if target is None:
        return ActionResult.refused("target_unknown", param="target_id")
    return await _set_overwrite(ctx, channel, target, p, kind)


async def revert_channel_permissions(ctx: ActionContext, p: UndoParams) -> ActionResult:
    row, refusal = await load_run(ctx, p.run_id, ("channels.set_permissions",))
    if refusal is not None:
        return refusal
    snap = usable_snapshot(row)
    channel = _get_channel(ctx, snap.get("channel_id"))
    target_id = snap.get("target_id")
    target = (ctx.guild.get_role(target_id) if snap.get("target_type") == "role"
              else ctx.guild.get_member(target_id)) if target_id else None
    if channel is None or target is None:
        return ActionResult.refused("undo_nothing")
    refusal = _require(ctx, channel, ["manage_roles"])
    if refusal is None and target_id != getattr(ctx.guild, "id", None):
        refusal = _above(ctx, target)
    if refusal is None:
        refusal = _held_check(ctx, _changed_bits(snap.get("before"), snap.get("after")), channel)
    if refusal is not None:
        return refusal
    if _overwrite_of(channel, target) != snap.get("after"):
        return ActionResult.refused("undo_changed_since")
    await channel.set_permissions(target, overwrite=_from_pair(snap.get("before")),
                                  reason=_reason(ctx))
    return ActionResult("ok", done={"channel_id": channel.id, "target_id": target_id})


# --------------------------------------------------------------------------- #
# Roles
# --------------------------------------------------------------------------- #



def _role(ctx: ActionContext, role_id: Optional[int]):
    getter = getattr(ctx.guild, "get_role", None)
    return getter(int(role_id)) if role_id and callable(getter) else None


def _role_refusal(ctx: ActionContext, role) -> Optional[ActionResult]:
    if role is None:
        return ActionResult.refused("target_unknown", param="role_id")
    if role.id == getattr(ctx.guild, "id", None):
        return ActionResult.refused("role_everyone")
    if getattr(role, "managed", False):
        return ActionResult.refused("role_managed")
    return None


def _role_fields(role) -> Dict[str, Any]:
    colour = getattr(role, "colour", None) or getattr(role, "color", None)
    return {"name": getattr(role, "name", None),
            "color": int(getattr(colour, "value", colour or 0) or 0),
            "hoist": bool(getattr(role, "hoist", False)),
            "mentionable": bool(getattr(role, "mentionable", False)),
            "permissions": int(getattr(getattr(role, "permissions", None), "value", 0) or 0)}


def _role_edit_kwargs(fields: Dict[str, Any]) -> Dict[str, Any]:
    kwargs: Dict[str, Any] = {}
    for key, value in fields.items():
        if key == "color":
            kwargs["colour"] = discord.Colour(int(value))
        elif key == "permissions":
            kwargs["permissions"] = discord.Permissions(int(value))
        else:
            kwargs[key] = value
    return kwargs


def _dangerous_role(ctx: ActionContext, p) -> Risk:
    role = _role(ctx, getattr(p, "role_id", None)) if ctx is not None else None
    perms = getattr(role, "permissions", None)
    if perms is not None and any(getattr(perms, n, False) for n in DANGEROUS_PERMISSIONS):
        return Risk.CRITICAL
    return Risk.HIGH


def _dangerous_grant(ctx: ActionContext, p) -> Risk:
    return Risk.CRITICAL if set(p.permissions_add) & DANGEROUS_PERMISSIONS else Risk.HIGH


#: Roles listed by roles.find (exact matches first).
FIND_ROLES_MAX = 10


async def find_roles(ctx: ActionContext, p: FindRoleParams) -> ActionResult:
    """Roles whose name contains ``p.name``: id, name, members, whether it is
    managed (bot / boost / integration: cannot be given) or dangerous."""
    needle = p.name.strip().lstrip("@").casefold()
    guild_id = getattr(ctx.guild, "id", None)
    found = []
    for role in getattr(ctx.guild, "roles", None) or []:
        if role.id == guild_id:
            continue   # @everyone
        name = str(getattr(role, "name", ""))
        if needle and needle in name.casefold():
            found.append(role)
    found.sort(key=lambda r: (str(r.name).casefold() != needle, -int(getattr(r, "position", 0))))
    perms = lambda r: getattr(r, "permissions", None)  # noqa: E731
    roles = [{"id": r.id, "name": r.name, "members": len(getattr(r, "members", []) or []),
              "managed": bool(getattr(r, "managed", False)),
              "dangerous": any(getattr(perms(r), n, False) for n in DANGEROUS_PERMISSIONS)}
             for r in found[:FIND_ROLES_MAX]]
    return ActionResult("ok", data={"roles": roles, "more": max(0, len(found) - FIND_ROLES_MAX)},
                        human_key="actions.roles.find.human",
                        human_vars={"count": len(found)})


#: Members listed by members.find (exact matches first).
FIND_MEMBERS_MAX = 10
#: The gateway member search (Request Guild Members) must not hold the turn.
FIND_MEMBERS_TIMEOUT_S = 5.0


def _member_names(member) -> List[str]:
    return [str(n) for n in (getattr(member, "display_name", None), getattr(member, "nick", None),
                             getattr(member, "global_name", None), getattr(member, "name", None))
            if n]


async def find_members(ctx: ActionContext, p: FindMemberParams) -> ActionResult:
    """Members whose display name, nickname or username contains ``p.name``.

    Moddy does not keep every member in its cache (no startup chunk), so it
    looks in three places: the authors of this turn's context (a shade turn
    hands their names in ``ctx.extras["shade_turn"].names``), the member
    cache, then Discord's member search (username / nickname prefix, through
    the gateway; the members found are cached for the action that follows).
    """
    needle = p.name.strip().lstrip("@").casefold()
    guild = ctx.guild
    found: Dict[int, Any] = {}
    names: Dict[int, str] = {}

    def keep(member) -> None:
        if member is not None and len(found) < FIND_MEMBERS_MAX * 3:
            found.setdefault(member.id, member)

    turn = (ctx.extras or {}).get("shade_turn")
    for user_id, name in (getattr(turn, "names", None) or {}).items():
        if needle and needle in str(name or "").casefold():
            names[user_id] = str(name)
            keep(guild.get_member(user_id) or SimpleNamespace(id=user_id, display_name=str(name),
                                                              name=None, bot=False))
    for member in getattr(guild, "members", None) or []:
        if needle and any(needle in n.casefold() for n in _member_names(member)):
            keep(member)
    query = getattr(guild, "query_members", None)
    if needle and len(found) < FIND_MEMBERS_MAX and callable(query):
        try:
            fetched = await asyncio.wait_for(
                query(query=needle, limit=FIND_MEMBERS_MAX, cache=True),
                timeout=FIND_MEMBERS_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 - the local matches are still an answer
            logger.info("members.find: member search failed in %s: %s",
                        getattr(guild, "id", "?"), exc)
            fetched = []
        for member in fetched or []:
            # A cached member replaces the bare name taken from the context.
            if isinstance(found.get(member.id), SimpleNamespace):
                found.pop(member.id)
            keep(member)

    def rank(member):
        all_names = [n.casefold() for n in _member_names(member)] + (
            [names[member.id].casefold()] if member.id in names else [])
        return (needle not in all_names, not any(n.startswith(needle) for n in all_names))

    ordered = sorted(found.values(), key=rank)
    members = [{"id": m.id,
                "display_name": str(getattr(m, "display_name", None) or names.get(m.id) or ""),
                "username": getattr(m, "name", None),
                "bot": bool(getattr(m, "bot", False))}
               for m in ordered[:FIND_MEMBERS_MAX]]
    data = {"members": members, "more": max(0, len(ordered) - FIND_MEMBERS_MAX)}
    exact = [m for m in members if needle in (str(m["display_name"]).casefold(),
                                              str(m["username"] or "").casefold())]
    if len(exact) > 1:
        # Several members answer to that very name: acting on one of them is
        # refused (runner.ambiguous_target) until the requester points at one.
        data["note"] = ("several members have this exact name: ask the requester which one "
                        "(mention or username) before acting")
    return ActionResult("ok", data=data,
                        human_key="actions.members.find.human",
                        human_vars={"count": len(ordered)})


async def create_role(ctx: ActionContext, p: CreateRoleParams) -> ActionResult:
    name, refusal = await _moderated(ctx, p.name)
    if refusal is not None:
        return refusal
    options: Dict[str, Any] = {"name": name, "hoist": p.hoist, "mentionable": p.mentionable,
                               # A new role grants nothing: permissions go through
                               # roles.edit (HIGH, judged, RL-02).
                               "permissions": discord.Permissions.none(),
                               "reason": _reason(ctx)}
    if p.color is not None:
        options["colour"] = discord.Colour(_color(p.color))
    role = await ctx.guild.create_role(**options)
    result = ActionResult("ok", done={"role_id": role.id, "name": role.name},
                          data={"role": f"<@&{role.id}>", "permissions": "none"})
    result.snapshot = _snapshot("role_create", role_id=role.id)
    return result


async def undo_create_role(ctx: ActionContext, p: UndoParams) -> ActionResult:
    row, refusal = await load_run(ctx, p.run_id, ("roles.create",))
    if refusal is not None:
        return refusal
    role = _role(ctx, usable_snapshot(row).get("role_id"))
    if role is None:
        return ActionResult.refused("undo_nothing")
    refusal = _require(ctx, None, ["manage_roles"]) or _above(ctx, role)
    if refusal is not None:
        return refusal
    if list(getattr(role, "members", []) or []):
        return ActionResult.refused("undo_role_used")
    await role.delete(reason=_reason(ctx))
    return ActionResult("ok", done={"deleted_role_id": role.id})


async def edit_role(ctx: ActionContext, p: EditRoleParams) -> ActionResult:
    role = _role(ctx, p.role_id)
    refusal = _role_refusal(ctx, role)
    if refusal is not None:
        return refusal
    refusal = _held_check(ctx, list(p.permissions_add) + list(p.permissions_remove))
    if refusal is not None:
        return refusal
    current = _role_fields(role)
    wanted: Dict[str, Any] = {}
    if p.name is not None:
        name, refusal = await _moderated(ctx, p.name)
        if refusal is not None:
            return refusal
        wanted["name"] = name
    if p.color is not None:
        wanted["color"] = _color(p.color)
    for key in ("hoist", "mentionable"):
        if getattr(p, key) is not None:
            wanted[key] = getattr(p, key)
    if p.permissions_add or p.permissions_remove:
        perms = discord.Permissions(current["permissions"])
        for name in p.permissions_add:
            setattr(perms, name, True)
        for name in p.permissions_remove:
            setattr(perms, name, False)
        wanted["permissions"] = int(perms.value)
    changes = {k: v for k, v in wanted.items() if current.get(k) != v}
    if not changes:
        return ActionResult.refused("no_change")
    await role.edit(reason=_reason(ctx), **_role_edit_kwargs(changes))
    result = ActionResult("ok", done={"role_id": role.id, "changed": sorted(changes),
                                      "permissions_add": list(p.permissions_add),
                                      "permissions_remove": list(p.permissions_remove)},
                          data={"role": f"<@&{role.id}>", "changed": sorted(changes)})
    result.snapshot = _snapshot("role_edit", role_id=role.id,
                                before={k: current[k] for k in changes}, after=changes)
    return result


async def revert_role_edit(ctx: ActionContext, p: UndoParams) -> ActionResult:
    row, refusal = await load_run(ctx, p.run_id, ("roles.edit",))
    if refusal is not None:
        return refusal
    snap = usable_snapshot(row)
    role = _role(ctx, snap.get("role_id"))
    if role is None:
        return ActionResult.refused("undo_nothing")
    before, after = snap.get("before") or {}, snap.get("after") or {}
    refusal = _require(ctx, None, ["manage_roles"]) or _above(ctx, role)
    if refusal is None and "permissions" in before:
        refusal = _held_check(ctx, _flag_names(int(before["permissions"])
                                               ^ int(after.get("permissions", 0))))
    if refusal is not None:
        return refusal
    current = _role_fields(role)
    if any(current.get(k) != v for k, v in after.items()):
        return ActionResult.refused("undo_changed_since")
    await role.edit(reason=_reason(ctx), **_role_edit_kwargs(before))
    return ActionResult("ok", done={"role_id": role.id, "restored": sorted(before)})


def role_snapshot(guild, role) -> Dict[str, Any]:
    members = list(getattr(role, "members", []) or [])
    overwrites = []
    for channel in getattr(guild, "channels", []) or []:
        pair = _overwrite_of(channel, role)
        if pair is not None:
            overwrites.append({"channel_id": channel.id, "allow": pair[0], "deny": pair[1]})
        if len(overwrites) >= SNAPSHOT_MAX_OVERWRITES:
            break
    return _snapshot("role_delete", role_id=role.id, position=getattr(role, "position", None),
                     **_role_fields(role),
                     members=[m.id for m in members[:SNAPSHOT_MAX_MEMBERS]],
                     member_count=len(members), overwrites=overwrites)


async def delete_role(ctx: ActionContext, p: RoleParams) -> ActionResult:
    role = _role(ctx, p.role_id)
    refusal = _role_refusal(ctx, role)
    if refusal is not None:
        return refusal
    snap = role_snapshot(ctx.guild, role)
    await role.delete(reason=_reason(ctx))
    note = ("Deleted. An undo recreates it with its permissions, colour, members "
            f"(up to {SNAPSHOT_MAX_MEMBERS}) and channel overwrites, but with a new id: "
            "settings that pointed at the old role must be set again.")
    result = ActionResult("ok", done={"role_id": role.id, "members": snap["member_count"]},
                          data={"role": f"@{snap['name']}", "note": note})
    result.snapshot = snap
    return result


async def restore_role(ctx: ActionContext, p: UndoParams) -> ActionResult:
    row, refusal = await load_run(ctx, p.run_id, ("roles.delete",))
    if refusal is not None:
        return refusal
    snap = usable_snapshot(row)
    refusal = _require(ctx, None, ["manage_roles"])
    if refusal is None:
        refusal = _held_check(ctx, _flag_names(int(snap.get("permissions") or 0)))
    if refusal is not None:
        return refusal
    role = await ctx.guild.create_role(
        name=snap.get("name") or "restored", colour=discord.Colour(int(snap.get("color") or 0)),
        hoist=bool(snap.get("hoist")), mentionable=bool(snap.get("mentionable")),
        permissions=discord.Permissions(int(snap.get("permissions") or 0)), reason=_reason(ctx))
    reason = _reason(ctx)
    # Back where it was, but never above the requester or the bot (§2).
    ceiling = _position(ctx.guild.me) - 1
    if not _is_owner(ctx, ctx.actor.member):
        ceiling = min(ceiling, _position(ctx.actor.member) - 1)
    position = min(int(snap.get("position") or 1), ceiling)
    if position > 1:
        try:
            await role.edit(position=position, reason=reason)
        except discord.HTTPException:
            logger.debug("could not move the restored role %s", role.id)
    restored = missing = failed = 0
    for member_id in snap.get("members") or []:
        member = ctx.guild.get_member(int(member_id))
        if member is None:
            missing += 1
            continue
        try:
            await member.add_roles(role, reason=reason)
            restored += 1
        except discord.HTTPException:
            failed += 1
    overwrites = 0
    for item in snap.get("overwrites") or []:
        channel = _get_channel(ctx, item.get("channel_id"))
        if channel is None:
            continue
        try:
            await channel.set_permissions(role, overwrite=_from_pair(
                [item.get("allow") or 0, item.get("deny") or 0]), reason=reason)
            overwrites += 1
        except discord.HTTPException:
            failed += 1
    beyond = max(0, int(snap.get("member_count") or 0) - len(snap.get("members") or []))
    note = (f"Recreated with a new id; {restored} member(s) got it back, {missing} left the "
            f"server, {failed} change(s) failed, {beyond} member(s) were not kept "
            "in the snapshot.")
    return ActionResult("ok", done={"role_id": role.id, "members_restored": restored,
                                    "overwrites_restored": overwrites, "failed": failed},
                        data={"role": f"<@&{role.id}>", "note": note,
                              "note_key": "actions.undo_notes.role_new_id"})


async def _member_role(ctx: ActionContext, p: MemberRoleParams, add: bool) -> ActionResult:
    from utils.bot_permissions import role_assignment_problem

    role = _role(ctx, p.role_id)
    refusal = _role_refusal(ctx, role)
    if refusal is not None:
        return refusal
    problem = role_assignment_problem(ctx.guild, role)
    if problem:
        return ActionResult.refused("role_unassignable", problem=problem)
    member = ctx.guild.get_member(p.member_id)
    if member is None:
        return ActionResult.refused("target_unknown", param="member_id")
    has = any(getattr(r, "id", None) == role.id for r in getattr(member, "roles", []) or [])
    if has == add:
        return ActionResult.refused("no_change")
    if add:
        await member.add_roles(role, reason=_reason(ctx))
    else:
        await member.remove_roles(role, reason=_reason(ctx))
    return ActionResult("ok", done={"member_id": member.id, "role_id": role.id},
                        data={"member": f"<@{member.id}>", "role": f"<@&{role.id}>"})


async def assign_role(ctx: ActionContext, p: MemberRoleParams) -> ActionResult:
    return await _member_role(ctx, p, add=True)


async def remove_role(ctx: ActionContext, p: MemberRoleParams) -> ActionResult:
    return await _member_role(ctx, p, add=False)


# --------------------------------------------------------------------------- #
# Pins (PLAN §6.4 bis)
# --------------------------------------------------------------------------- #

def _is_staff(ctx: ActionContext, member, channel) -> bool:
    """Staff in this channel: the owner, or Manage Messages there."""
    if member is None:
        return False
    if _is_owner(ctx, member):
        return True
    try:
        return bool(channel.permissions_for(member).manage_messages)
    except Exception:  # noqa: BLE001
        return False


def _restricted(ctx: ActionContext, channel, settings) -> bool:
    """A staff / confidential / private channel (PLAN §8.8): pins by staff only."""
    from shades.confidentiality import looks_like_staff

    channel_id = getattr(channel, "id", None)
    parent_id = getattr(channel, "parent_id", None)
    confidential = getattr(getattr(settings, "channels", None), "confidential", None) or []
    if channel_id in confidential or (parent_id and parent_id in confidential):
        return True
    if looks_like_staff(getattr(channel, "name", None)):
        return True
    default = getattr(ctx.guild, "default_role", None)
    try:
        return default is not None and not channel.permissions_for(default).view_channel
    except Exception:  # noqa: BLE001 - unknown = restricted
        return True


async def _settings(ctx: ActionContext):
    try:
        from modules.shades import get_settings

        return await get_settings(ctx.bot, getattr(ctx.guild, "id", None))
    except Exception:  # noqa: BLE001
        return None


def _pin_channel(ctx: ActionContext, p: PinParams):
    return _get_channel(ctx, p.channel_id) if p.channel_id else ctx.channel




async def pin_message(ctx: ActionContext, p: PinParams) -> ActionResult:
    channel = _pin_channel(ctx, p)
    if channel is None:
        return ActionResult.refused("channel_unknown", param="channel_id")
    message = await channel.fetch_message(p.message_id)
    if getattr(message, "pinned", False):
        return ActionResult.refused("no_change")
    settings = await _settings(ctx)
    requester = None if ctx.initiative else ctx.actor.member
    if _restricted(ctx, channel, settings) and not _is_staff(ctx, requester, channel):
        return ActionResult.refused("pin_restricted_channel")
    content = getattr(message, "content", "") or ""
    if _LINK.search(content) and not _is_staff(ctx, getattr(message, "author", None), channel):
        # "Pin my link": visibility for a scam. Only staff links are pinned.
        return ActionResult.refused("pin_link")
    if ctx.via_shade and content.strip():
        _, refusal = await _moderated(ctx, content)
        if refusal is not None:
            refusal.reason = "actions.reasons.pin_moderation"
            return refusal
    if ctx.initiative:
        pins = getattr(settings, "pins", None)
        if settings is None or pins is None or not pins.on_own:
            return ActionResult.refused("pin_own_disabled")
        refusal = await _take_daily(ctx, pins_key(ctx.guild.id, channel.id),
                                    int(pins.max_per_channel_day), "pin_own_limit")
        if refusal is not None:
            return refusal
    try:
        await message.pin(reason=_reason(ctx))
    except discord.HTTPException as exc:
        if getattr(exc, "code", None) == PINS_FULL_CODE:
            # Never make room by unpinning: the staff sorts the pins.
            result = ActionResult.failed("pins_full")
            result.data = {"note": "The channel has as many pins as Discord allows. Offer the "
                                   "staff to sort them; never unpin anything to make room."}
            return result
        raise
    return ActionResult("ok", done={"message_id": message.id, "channel_id": channel.id},
                        data={"pinned": message.id, "channel": f"<#{channel.id}>"})


async def unpin_message(ctx: ActionContext, p: PinParams) -> ActionResult:
    channel = _pin_channel(ctx, p)
    if channel is None:
        return ActionResult.refused("channel_unknown", param="channel_id")
    message = await channel.fetch_message(p.message_id)
    if not getattr(message, "pinned", False):
        return ActionResult.refused("no_change")
    if ctx.initiative:
        # On its own, only what a shade pinned itself (never a staff pin).
        repo = getattr(getattr(ctx.bot, "db", None), "actions", None)
        try:
            own = bool(repo) and await asyncio.wait_for(
                repo.shade_pinned(ctx.guild.id, message.id), timeout=DB_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 - unsure = not hers
            logger.warning("could not check who pinned %s: %s", message.id, exc)
            own = False
        if not own:
            return ActionResult.refused("unpin_not_own")
    await message.unpin(reason=_reason(ctx))
    return ActionResult("ok", done={"message_id": message.id, "channel_id": channel.id},
                        data={"unpinned": message.id, "channel": f"<#{channel.id}>"})


# --------------------------------------------------------------------------- #
# Announcements and mass mentions (PLAN §10.2 bis)
# --------------------------------------------------------------------------- #



def _mass_risk(ctx: ActionContext, p: AnnounceParams) -> Risk:
    return Risk.HIGH if p.ping != "none" else Risk.MEDIUM


def explicit_ping(ctx: ActionContext, p: AnnounceParams, role=None) -> Optional[ActionResult]:
    """The requester wrote the ping themselves (never a deduction, never a third party)."""
    if p.ping == "none" or ctx.origin is None:
        return None   # human surface: they set the parameter themselves
    if p.ping == "role":
        words = [f"<@&{p.role_id}>", str(p.role_id)]
        if role is not None and getattr(role, "name", None):
            words.append(role.name)
    else:
        words = list(EVERYONE_WORDS if p.ping == "everyone" else HERE_WORDS)
    origins = []
    for word in words:
        try:
            origins.append(ctx.origin(word))
        except Exception:  # noqa: BLE001
            origins.append("unknown")
    if "requester" in origins:
        return None
    if "other" in origins:
        refusal = ActionResult.refused("foreign_param", param="ping")
        refusal.manipulation = True
        return refusal
    return ActionResult.refused("mention_not_explicit")


def _neutralize(text: str) -> str:
    """No ping hidden in the text: only the one the code adds (``@\\u200beveryone``)."""
    text = _MASS_TOKEN.sub(lambda m: "@\u200b" + m.group(1), text)
    return re.sub(r"<@&(\d+)>", "@role", text)


async def announce(ctx: ActionContext, p: AnnounceParams) -> ActionResult:
    channel = _get_channel(ctx, p.channel_id) if p.channel_id else ctx.channel
    if channel is None:
        return ActionResult.refused("channel_unknown", param="channel_id")
    role = _role(ctx, p.role_id) if p.ping == "role" else None
    if p.ping == "role":
        if role is None:
            return ActionResult.refused("target_unknown", param="role_id")
        if role.id == getattr(ctx.guild, "id", None):
            return ActionResult.refused("role_everyone")
    refusal = explicit_ping(ctx, p, role)
    if refusal is not None:
        return refusal
    needs_everyone = p.ping in ("everyone", "here") or (
        p.ping == "role" and not getattr(role, "mentionable", False))
    if needs_everyone:
        # Checked IN the target channel, like Discord (§10.2 bis), for whoever
        # runs it: the requester, or the approver of a delegated request
        # ("la délégation fonctionne si celui qui valide a le droit"). A
        # member without the right asking a shade gets a refusal, never an
        # approval request: this check is not a member_perms of the spec.
        missing = _missing("channel", channel, ctx.guild, ctx.actor.member, ["mention_everyone"])
        if missing:
            return ActionResult.refused("mention_member_perms", permissions=missing)
        missing = _missing("channel", channel, ctx.guild, getattr(ctx.guild, "me", None),
                           ["mention_everyone"])
        if missing:
            return ActionResult.refused("mention_bot_perms", permissions=missing)
    text, refusal = await _moderated(ctx, p.text)
    if refusal is not None:
        return refusal
    text = _neutralize(text or "")
    if p.ping != "none" and ctx.via_shade:
        refusal = await _take_daily(ctx, mass_mentions_key(ctx.guild.id, channel.id),
                                    MASS_MENTIONS_PER_CHANNEL_DAY, "mention_limit")
        if refusal is not None:
            return refusal
    prefix = {"everyone": "@everyone", "here": "@here", "none": ""}.get(p.ping)
    if p.ping == "role":
        prefix = f"<@&{role.id}>"
    content = f"{prefix}\n{text}" if prefix else text
    # Opened for THIS message only; every other send stays AllowedMentions.none().
    mentions = discord.AllowedMentions(everyone=p.ping in ("everyone", "here"),
                                       roles=[role] if role is not None else False,
                                       users=False, replied_user=False)
    message = await channel.send(content=content[:2000], allowed_mentions=mentions,
                                 suppress_embeds=True)
    return ActionResult("ok", done={"message_id": message.id, "channel_id": channel.id,
                                    "ping": p.ping, "role_id": p.role_id},
                        data={"sent": True, "channel": f"<#{channel.id}>", "ping": p.ping})
