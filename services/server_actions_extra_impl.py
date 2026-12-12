"""Handlers of the P2-22 server actions (``services/server_actions_extra.py``).

Imported on the first call only. The helpers are the P2-04 ones
(``services/server_actions_impl.py``): same permission checks, same
moderation of the names a shade writes, same snapshots.
"""

from __future__ import annotations

import logging
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import discord

from actions.spec import ActionContext, ActionResult
from actions.undo import UndoParams, load_run, usable_snapshot
from services import server_actions_impl as base
from services.server_actions_extra import (
    BLOCKED_WORDS_MAX, BLOCKED_WORDS_RULE, LOCK_PERMISSIONS, PAUSE_MAX_HOURS,
    PURGE_MAX_AGE_DAYS, PURGE_SCAN,
)
from services.server_action_extra_params import (
    InviteParams, LockParams, NicknameParams, PauseInvitesParams, PurgeParams,
    ResumeInvitesParams, ThreadParams, VoiceDisconnectParams, VoiceMoveParams, WordsParams,
)

logger = logging.getLogger("moddy.actions.server_extra")

_TEXT_TYPES = ("text", "news", "voice", "stage_voice", "forum", "media")
_THREAD_PARENTS = ("text", "news")
_VOICE_TYPES = ("voice", "stage_voice")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _request_message_id(ctx: ActionContext) -> Optional[int]:
    """The message that asked (a shade turn): never deleted by a purge."""
    state = (ctx.extras or {}).get("shade_turn")
    return getattr(state, "request_message_id", None)


# --------------------------------------------------------------------------- #
# messages.purge
# --------------------------------------------------------------------------- #

async def purge(ctx: ActionContext, p: PurgeParams) -> ActionResult:
    channel = base._get_channel(ctx, p.channel_id)
    if channel is None or base._type(channel) == "category" or not hasattr(channel, "purge"):
        return ActionResult.refused("channel_unknown", param="channel_id")
    request_id = _request_message_id(ctx)
    needle = (p.contains or "").casefold()
    taken: List[int] = []

    def wanted(message) -> bool:
        if len(taken) >= p.count:
            return False
        if request_id and getattr(message, "id", None) == request_id:
            return False
        if getattr(message, "pinned", False) and not p.include_pinned:
            return False
        if p.author_id and getattr(getattr(message, "author", None), "id", None) != p.author_id:
            return False
        if needle and needle not in (getattr(message, "content", "") or "").casefold():
            return False
        taken.append(message.id)
        return True

    # Discord bulk delete: younger than 14 days only (an hour of margin).
    after = _now() - timedelta(days=PURGE_MAX_AGE_DAYS) + timedelta(hours=1)
    scan = p.count if not (p.author_id or needle or request_id) else PURGE_SCAN
    if request_id and not (p.author_id or needle):
        scan = p.count + 1
    deleted = await channel.purge(limit=scan, check=wanted, after=after, bulk=True,
                                  reason=base._reason(ctx))
    if not deleted:
        return ActionResult.refused("purge_nothing")
    authors = Counter(str(getattr(getattr(m, "author", None), "id", 0)) for m in deleted)
    result = ActionResult("ok", done={"channel_id": channel.id, "deleted": len(deleted)},
                          data={"channel": f"<#{channel.id}>", "deleted": len(deleted),
                                "older_kept": "messages older than 14 days are never purged"},
                          human_key="actions.messages.purge.human",
                          human_vars={"count": len(deleted), "channel": f"<#{channel.id}>"})
    # No content, ever: who lost how many messages.
    result.snapshot = base._snapshot("purge", channel_id=channel.id, count=len(deleted),
                                     authors=dict(authors.most_common(25)))
    return result


# --------------------------------------------------------------------------- #
# channels.lock / channels.unlock
# --------------------------------------------------------------------------- #

def _lockable(ctx: ActionContext, channel_id: int):
    channel = base._get_channel(ctx, channel_id)
    if channel is None or base._is_thread(channel) or base._type(channel) not in _TEXT_TYPES:
        return None
    return channel


def _still_writing(ctx: ActionContext, channel) -> List[str]:
    """Roles whose own overwrite still lets them write (staff, usually)."""
    out = []
    for target, overwrite in (getattr(channel, "overwrites", {}) or {}).items():
        if target is getattr(ctx.guild, "default_role", None) or not hasattr(target, "position"):
            continue
        allow, _ = overwrite.pair()
        if allow.send_messages:
            out.append(getattr(target, "mention", str(getattr(target, "id", ""))))
    return out[:10]


async def lock_channel(ctx: ActionContext, p: LockParams) -> ActionResult:
    channel = _lockable(ctx, p.channel_id)
    if channel is None:
        return ActionResult.refused("channel_unknown", param="channel_id")
    everyone = ctx.guild.default_role
    if not channel.permissions_for(everyone).send_messages:
        return ActionResult.refused("already_locked")
    refusal = base._held_check(ctx, ("send_messages",), channel)
    if refusal is not None:
        return refusal
    before = base._overwrite_of(channel, everyone)
    overwrite = base._from_pair(before) or discord.PermissionOverwrite()
    for name in LOCK_PERMISSIONS:
        setattr(overwrite, name, False)
    await channel.set_permissions(everyone, overwrite=overwrite, reason=base._reason(ctx))
    still = _still_writing(ctx, channel)
    result = ActionResult("ok", done={"channel_id": channel.id},
                          data={"channel": f"<#{channel.id}>", "still_writing": still},
                          human_key="actions.channels.lock.human",
                          human_vars={"channel": f"<#{channel.id}>"})
    result.snapshot = base._snapshot("channel_lock", channel_id=channel.id, before=before,
                                     after=base._overwrite_of(channel, everyone))
    return result


async def unlock_channel(ctx: ActionContext, p: LockParams) -> ActionResult:
    channel = _lockable(ctx, p.channel_id)
    if channel is None:
        return ActionResult.refused("channel_unknown", param="channel_id")
    everyone = ctx.guild.default_role
    before = base._overwrite_of(channel, everyone)
    overwrite = base._from_pair(before)
    if overwrite is None or not any(getattr(overwrite, n) is False for n in LOCK_PERMISSIONS):
        return ActionResult.refused("not_locked")
    for name in LOCK_PERMISSIONS:
        if getattr(overwrite, name) is False:
            setattr(overwrite, name, None)
    await channel.set_permissions(everyone, overwrite=None if overwrite.is_empty() else overwrite,
                                  reason=base._reason(ctx))
    return ActionResult("ok", done={"channel_id": channel.id},
                        data={"channel": f"<#{channel.id}>"},
                        human_key="actions.channels.unlock.human",
                        human_vars={"channel": f"<#{channel.id}>"})


# --------------------------------------------------------------------------- #
# server.pause_invites / server.resume_invites (Discord incident actions)
# --------------------------------------------------------------------------- #

def _paused(guild, which: str) -> Optional[datetime]:
    until = getattr(guild, f"{which}_paused_until", None)
    return until if until is not None and until > _now() else None


async def pause_invites(ctx: ActionContext, p: PauseInvitesParams) -> ActionResult:
    guild = ctx.guild
    until = _now() + timedelta(hours=min(p.hours, PAUSE_MAX_HOURS))
    # Discord's endpoint is a PUT: both values are always sent, the one not
    # asked for keeps its current state.
    invites = until if p.invites else _paused(guild, "invites")
    dms = until if p.dms else _paused(guild, "dms")
    await guild.edit(invites_disabled_until=invites, dms_disabled_until=dms,
                     reason=base._reason(ctx))
    stamp = int(until.timestamp())
    paused = [k for k, on in (("invites", p.invites), ("dms", p.dms)) if on]
    return ActionResult("ok", done={"paused": paused, "until": until.isoformat()},
                        data={"paused": paused, "until": f"<t:{stamp}:f>"},
                        human_key="actions.server.pause_invites.human",
                        human_vars={"until": f"<t:{stamp}:f>"})


async def resume_invites(ctx: ActionContext, p: ResumeInvitesParams) -> ActionResult:
    guild = ctx.guild
    invites, dms = _paused(guild, "invites"), _paused(guild, "dms")
    if not ((p.invites and invites) or (p.dms and dms)):
        return ActionResult.refused("not_paused")
    await guild.edit(invites_disabled_until=None if p.invites else invites,
                     dms_disabled_until=None if p.dms else dms, reason=base._reason(ctx))
    resumed = [k for k, on in (("invites", p.invites and invites), ("dms", p.dms and dms)) if on]
    return ActionResult("ok", done={"resumed": resumed}, data={"resumed": resumed},
                        human_key="actions.server.resume_invites.human")


# --------------------------------------------------------------------------- #
# members.set_nickname / members.revert_nickname
# --------------------------------------------------------------------------- #

async def set_nickname(ctx: ActionContext, p: NicknameParams) -> ActionResult:
    member = ctx.guild.get_member(p.member_id)
    if member is None:
        return ActionResult.refused("target_unknown", param="member_id")
    nickname, refusal = await base._moderated(ctx, p.nickname)
    if refusal is not None:
        return refusal
    before = getattr(member, "nick", None)
    if (before or None) == (nickname or None):
        return ActionResult.refused("no_change")
    await member.edit(nick=nickname, reason=base._reason(ctx))
    result = ActionResult("ok", done={"member_id": member.id, "nickname": nickname},
                          data={"member": f"<@{member.id}>", "nickname": nickname},
                          human_key="actions.members.set_nickname.human",
                          human_vars={"member": f"<@{member.id}>"})
    result.snapshot = base._snapshot("nickname", member_id=member.id, before=before,
                                     after=nickname)
    return result


async def revert_nickname(ctx: ActionContext, p: UndoParams) -> ActionResult:
    row, refusal = await load_run(ctx, p.run_id, ("members.set_nickname",))
    if refusal is not None:
        return refusal
    snap = usable_snapshot(row) or {}
    member = ctx.guild.get_member(snap.get("member_id") or 0)
    if member is None:
        return ActionResult.refused("undo_nothing")
    refusal = base._require(ctx, None, ["manage_nicknames"]) or base._above(ctx, member)
    if refusal is not None:
        return refusal
    if (getattr(member, "nick", None) or None) != (snap.get("after") or None):
        return ActionResult.refused("undo_changed_since")
    await member.edit(nick=snap.get("before"), reason=base._reason(ctx))
    return ActionResult("ok", done={"member_id": member.id})


# --------------------------------------------------------------------------- #
# voice.move / voice.disconnect
# --------------------------------------------------------------------------- #

def _voice_of(member):
    voice = getattr(member, "voice", None)
    return getattr(voice, "channel", None) if voice is not None else None


async def voice_move(ctx: ActionContext, p: VoiceMoveParams) -> ActionResult:
    destination = base._get_channel(ctx, p.channel_id)
    if destination is None or base._type(destination) not in _VOICE_TYPES:
        return ActionResult.refused("not_a_voice_channel", param="channel_id")
    member = ctx.guild.get_member(p.member_id)
    if member is None:
        return ActionResult.refused("target_unknown", param="member_id")
    source = _voice_of(member)
    if source is None:
        return ActionResult.refused("not_in_voice")
    if getattr(source, "id", None) == destination.id:
        return ActionResult.refused("no_change")
    # Discord checks Move Members where the member is now, too.
    refusal = base._require(ctx, source, ["move_members"])
    if refusal is not None:
        return refusal
    # Never into a channel the member could not join themself.
    seen = destination.permissions_for(member)
    if not (seen.view_channel and seen.connect):
        return ActionResult.refused("voice_no_access")
    await member.move_to(destination, reason=base._reason(ctx))
    return ActionResult("ok", done={"member_id": member.id, "channel_id": destination.id},
                        data={"member": f"<@{member.id}>", "channel": f"<#{destination.id}>"},
                        human_key="actions.voice.move.human",
                        human_vars={"member": f"<@{member.id}>",
                                    "channel": f"<#{destination.id}>"})


async def voice_disconnect(ctx: ActionContext, p: VoiceDisconnectParams) -> ActionResult:
    member = ctx.guild.get_member(p.member_id)
    if member is None:
        return ActionResult.refused("target_unknown", param="member_id")
    source = _voice_of(member)
    if source is None:
        return ActionResult.refused("not_in_voice")
    refusal = base._require(ctx, source, ["move_members"])
    if refusal is not None:
        return refusal
    await member.move_to(None, reason=base._reason(ctx))
    return ActionResult("ok", done={"member_id": member.id, "channel_id": source.id},
                        data={"member": f"<@{member.id}>", "channel": f"<#{source.id}>"},
                        human_key="actions.voice.disconnect.human",
                        human_vars={"member": f"<@{member.id}>"})


# --------------------------------------------------------------------------- #
# threads.create
# --------------------------------------------------------------------------- #

async def create_thread(ctx: ActionContext, p: ThreadParams) -> ActionResult:
    channel = base._get_channel(ctx, p.channel_id)
    if channel is None or base._type(channel) not in _THREAD_PARENTS:
        return ActionResult.refused("thread_channel_type", param="channel_id")
    if p.private:
        if p.message_id:
            return ActionResult.refused("thread_private_from_message")
        refusal = base._require(ctx, channel, ["create_private_threads"])
        if refusal is not None:
            return refusal
    name, refusal = await base._moderated(ctx, p.name)
    if refusal is not None:
        return refusal
    if p.message_id:
        try:
            message = await channel.fetch_message(p.message_id)
        except discord.NotFound:
            return ActionResult.refused("message_missing", param="message_id")
        thread = await message.create_thread(name=name, reason=base._reason(ctx))
    else:
        kind = discord.ChannelType.private_thread if p.private else discord.ChannelType.public_thread
        thread = await channel.create_thread(name=name, type=kind, reason=base._reason(ctx))
    return ActionResult("ok", done={"thread_id": thread.id, "channel_id": channel.id,
                              "name": thread.name},
                        data={"thread": f"<#{thread.id}>"},
                        human_key="actions.threads.create.human",
                        human_vars={"thread": f"<#{thread.id}>"})


# --------------------------------------------------------------------------- #
# invites.create
# --------------------------------------------------------------------------- #

async def create_invite(ctx: ActionContext, p: InviteParams) -> ActionResult:
    channel = base._get_channel(ctx, p.channel_id)
    if channel is None or base._is_thread(channel) or base._type(channel) == "category":
        return ActionResult.refused("channel_unknown", param="channel_id")
    invite = await channel.create_invite(max_age=p.max_age_hours * 3600, max_uses=p.max_uses,
                                         unique=True, reason=base._reason(ctx))
    url = getattr(invite, "url", None) or f"https://discord.gg/{invite.code}"
    # ``links``: made by Moddy for this turn, the shade may post it (safety).
    return ActionResult("ok", done={"channel_id": channel.id, "code": invite.code},
                        data={"url": url, "valid_hours": p.max_age_hours,
                              "max_uses": p.max_uses or None, "links": [url]},
                        human_key="actions.invites.create.human", human_vars={"url": url})


# --------------------------------------------------------------------------- #
# blocked_words.* (one Discord AutoMod keyword rule kept by Moddy)
# --------------------------------------------------------------------------- #

async def _rule(ctx: ActionContext):
    me_id = getattr(getattr(ctx.guild, "me", None), "id", None)
    for rule in await ctx.guild.fetch_automod_rules():
        if getattr(rule, "name", None) == BLOCKED_WORDS_RULE and getattr(rule, "creator_id", None) == me_id:
            return rule
    return None


def _words_of(rule) -> List[str]:
    trigger = getattr(rule, "trigger", None)
    return list(getattr(trigger, "keyword_filter", None) or [])


def _trigger(rule, words: List[str]):
    allow = list(getattr(getattr(rule, "trigger", None), "allow_list", None) or [])
    return discord.AutoModTrigger(type=discord.AutoModRuleTriggerType.keyword,
                                  keyword_filter=words, allow_list=allow)


async def add_blocked_words(ctx: ActionContext, p: WordsParams) -> ActionResult:
    rule = await _rule(ctx)
    current = _words_of(rule) if rule is not None else []
    new = [w for w in p.words if w not in current]
    if not new:
        return ActionResult.refused("no_change")
    words = current + new
    if len(words) > BLOCKED_WORDS_MAX:
        return ActionResult.refused("blocked_words_full")
    if rule is None:
        await ctx.guild.create_automod_rule(
            name=BLOCKED_WORDS_RULE, event_type=discord.AutoModRuleEventType.message_send,
            trigger=_trigger(None, words),
            actions=[discord.AutoModRuleAction(type=discord.AutoModRuleActionType.block_message)],
            enabled=True, reason=base._reason(ctx))
    else:
        await rule.edit(trigger=_trigger(rule, words), reason=base._reason(ctx))
    return ActionResult("ok", done={"added": len(new), "total": len(words)},
                        data={"added": len(new), "total": len(words)},
                        human_key="actions.blocked_words.add.human",
                        human_vars={"count": len(new)})


async def remove_blocked_words(ctx: ActionContext, p: WordsParams) -> ActionResult:
    rule = await _rule(ctx)
    current = _words_of(rule) if rule is not None else []
    words = [w for w in current if w not in p.words]
    if rule is None or len(words) == len(current):
        return ActionResult.refused("no_change")
    await rule.edit(trigger=_trigger(rule, words), reason=base._reason(ctx))
    removed = len(current) - len(words)
    return ActionResult("ok", done={"removed": removed, "total": len(words)},
                        data={"removed": removed, "total": len(words)},
                        human_key="actions.blocked_words.remove.human",
                        human_vars={"count": removed})


async def list_blocked_words(ctx: ActionContext, p) -> ActionResult:
    rule = await _rule(ctx)
    words = _words_of(rule) if rule is not None else []
    # The words are for the staff: never repeat them in a public channel.
    return ActionResult("ok", done={"total": len(words)},
                        data={"total": len(words), "words": words[:200],
                              "note": "staff only: never quote these words in a public message"},
                        human_key="actions.blocked_words.list.human",
                        human_vars={"count": len(words)})
