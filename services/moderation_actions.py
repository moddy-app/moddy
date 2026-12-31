"""Moderation as actions: member sanctions, their lifting, case notes and proofs,
and the channel commands.

Called by the text-only commands of ``cogs/text_moderation.py`` (``!unban``,
``!note``…) through the slash adapter. The sanctions themselves go through
``services/sanction_service.py``, which the ``/ban``, ``/kick``, ``/mute`` and
``/warn`` modal uses too: same case, same audit log reason, same DM.

The ids match the Shades ones (``moderation.warn``, ``.timeout``, ``.kick``,
``.ban``, ``.unban``); Shades adds its own surface when it lands.
``moderation.untempban`` is what ``/untempban`` and ``!untempban`` run.

Hierarchy: ``kick`` / ``timeout`` / ``untimeout`` declare ``targets`` (the
Guard checks them). ``ban``, ``warn``, ``unban`` and ``unwarn`` also accept
someone who is not on the server, which ``targets`` refuses, and a warn needs
no rank for Moddy: they check :func:`hierarchy_refusal` in the handler.
"""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from typing import Literal, Optional

import discord
from pydantic import BaseModel, Field

from actions.registry import action
from actions.spec import ActionContext, ActionResult, NoParams, Risk
from services import sanction_service

logger = logging.getLogger("moddy.actions.moderation")

#: Longest timeout Discord accepts, in seconds (28 days).
TIMEOUT_MAX_SECONDS = 28 * 24 * 60 * 60
_HUMAN = ("human",)


# --------------------------------------------------------------------------- #
# Parameters
# --------------------------------------------------------------------------- #

class SanctionParams(BaseModel):
    model_config = {"extra": "forbid"}

    user_id: int = Field(..., description="The member's id")
    reason: str = Field(..., min_length=1, max_length=1000, description="Why")


class BanParams(SanctionParams):
    duration_s: Optional[int] = Field(
        None, ge=1, description="Temporary ban length in seconds; omit for a permanent ban")


class TimeoutParams(SanctionParams):
    duration_s: int = Field(..., ge=1, le=TIMEOUT_MAX_SECONDS,
                            description="Timeout length in seconds (28 days at most)")


class LiftParams(BaseModel):
    model_config = {"extra": "forbid"}

    user_id: int = Field(..., description="The member's id")
    reason: Optional[str] = Field(None, max_length=500, description="Why")


class UnwarnParams(LiftParams):
    reference: Optional[str] = Field(
        None, max_length=12, description="Case to take the warning from; omit for the latest one")


class SanctionEditParams(BaseModel):
    model_config = {"extra": "forbid"}

    action: Literal["ban", "kick", "mute", "warn"] = Field(..., description="The sanction")
    user_id: int = Field(..., description="The member's id")
    reference: Optional[str] = Field(
        None, max_length=12, description="Its case; omit for a kick, which has none")
    dm_id: Optional[int] = Field(None, description="The DM that announced it")
    reason: Optional[str] = Field(None, min_length=1, max_length=1000,
                                  description="The new reason; omit to keep it")
    duration_s: Optional[int] = Field(
        None, ge=1, description="New length from now in seconds; omit to keep it")
    permanent: bool = Field(False, description="Remove the end date")


class CaseNoteParams(BaseModel):
    model_config = {"extra": "forbid"}

    reference: str = Field(..., max_length=12, description="Case reference")
    text: str = Field(..., min_length=1, max_length=1500, description="The comment")


class CaseProofParams(BaseModel):
    model_config = {"extra": "forbid"}

    reference: str = Field(..., max_length=12, description="Case reference")
    url: Optional[str] = Field(None, max_length=500,
                               description="Link to the proof; omit when a file is attached")


class CaseRefParams(BaseModel):
    model_config = {"extra": "forbid"}

    reference: str = Field(..., max_length=12, description="Case reference")


# --------------------------------------------------------------------------- #
# Shared helpers
# --------------------------------------------------------------------------- #

def hierarchy_refusal(guild, moderator, target, *, needs_bot_rank: bool) -> Optional[str]:
    """The reason code when ``moderator`` may not sanction ``target``, else None.

    A user who is not on the server has no role: only the owner and self rules
    apply to them.
    """
    if target.id == guild.owner_id:
        return "target_owner"
    if target.id == moderator.id:
        return "target_self"
    me = getattr(guild, "me", None)
    if me is not None and target.id == me.id:
        return "target_bot"
    top_role = getattr(target, "top_role", None)
    if top_role is None:
        return None
    if moderator.id != guild.owner_id and moderator.top_role <= top_role:
        return "hierarchy_member"
    if needs_bot_rank and me is not None and me.top_role <= top_role:
        return "hierarchy_bot"
    return None


async def _member(ctx: ActionContext, user_id: int):
    from utils.members import get_or_fetch_member

    return await get_or_fetch_member(ctx.guild, user_id)


async def _user(ctx: ActionContext, user_id: int):
    """The member, else the Discord user (who may have left), else None."""
    member = await _member(ctx, user_id)
    if member is not None:
        return member
    found = ctx.bot.get_user(user_id)
    if found is not None:
        return found
    try:
        return await ctx.bot.fetch_user(user_id)
    except discord.NotFound:
        return None


def _audit_reason(ctx: ActionContext, reason: Optional[str]) -> str:
    name = getattr(ctx.actor.member, "name", None) or str(ctx.actor.id)
    return f"@{name} ({ctx.actor.id}) : {reason or '-'}"[:512]


def _sanction_result(action_name: str, outcome, user) -> ActionResult:
    if not outcome.discord_ok:
        result = ActionResult.failed("discord_forbidden")
        result.native = outcome
        return result
    done = {"action": action_name, "user_id": user.id, "case": outcome.reference}
    if outcome.expires_at is not None:
        done["expires_at"] = outcome.expires_at.isoformat()
    result = ActionResult("ok", done=done, data=dict(done))
    result.native = outcome
    return result


async def _sanction(ctx: ActionContext, action_name: str, user, reason: str,
                    duration_s: Optional[int] = None) -> ActionResult:
    outcome = await sanction_service.apply_sanction(
        ctx.bot, ctx.guild, ctx.actor.member, user, action_name,
        reason=reason,
        duration=timedelta(seconds=duration_s) if duration_s else None,
        attachments=ctx.extras.get("attachments") or (),
    )
    return _sanction_result(action_name, outcome, user)


# --------------------------------------------------------------------------- #
# Sanctions
# --------------------------------------------------------------------------- #

@action("moderation.warn", params=SanctionParams, module=None, risk=Risk.HIGH,
        member_perms=("moderate_members",), surfaces=_HUMAN, delegable=False)
async def warn(ctx: ActionContext, p: SanctionParams) -> ActionResult:
    user = await _user(ctx, p.user_id)
    if user is None:
        return ActionResult.refused("target_unknown", param="user_id")
    refusal = hierarchy_refusal(ctx.guild, ctx.actor.member, user, needs_bot_rank=False)
    if refusal:
        return ActionResult.refused(refusal, param="user_id")
    return await _sanction(ctx, "warn", user, p.reason)


@action("moderation.ban", params=BanParams, module=None, risk=Risk.CRITICAL,
        member_perms=("ban_members",), bot_perms=("ban_members",), surfaces=_HUMAN,
        delegable=False, timeout_s=30.0)
async def ban(ctx: ActionContext, p: BanParams) -> ActionResult:
    user = await _user(ctx, p.user_id)
    if user is None:
        return ActionResult.refused("target_unknown", param="user_id")
    refusal = hierarchy_refusal(ctx.guild, ctx.actor.member, user, needs_bot_rank=True)
    if refusal:
        return ActionResult.refused(refusal, param="user_id")
    return await _sanction(ctx, "ban", user, p.reason, p.duration_s)


@action("moderation.kick", params=SanctionParams, module=None, risk=Risk.HIGH,
        member_perms=("kick_members",), bot_perms=("kick_members",), targets=("user_id",),
        surfaces=_HUMAN, delegable=False, timeout_s=30.0)
async def kick(ctx: ActionContext, p: SanctionParams) -> ActionResult:
    member = await _member(ctx, p.user_id)
    if member is None:
        return ActionResult.refused("target_unknown", param="user_id")
    return await _sanction(ctx, "kick", member, p.reason)


@action("moderation.timeout", params=TimeoutParams, module=None, risk=Risk.HIGH,
        member_perms=("moderate_members",), bot_perms=("moderate_members",),
        targets=("user_id",), surfaces=_HUMAN, delegable=False, timeout_s=30.0)
async def timeout(ctx: ActionContext, p: TimeoutParams) -> ActionResult:
    member = await _member(ctx, p.user_id)
    if member is None:
        return ActionResult.refused("target_unknown", param="user_id")
    if member.guild_permissions.administrator:
        # Discord answers 403 to a timeout on an administrator.
        return ActionResult.refused("target_administrator", param="user_id")
    return await _sanction(ctx, "mute", member, p.reason, p.duration_s)


# --------------------------------------------------------------------------- #
# Lifting
# --------------------------------------------------------------------------- #

async def _revoke_cases(ctx: ActionContext, user_id: int, action_name: str) -> int:
    try:
        return await ctx.bot.cases.revoke_sanction(
            "guild", subject_id=user_id, action=action_name, scope_id=ctx.guild.id,
            by_type="discord_user", by_id=ctx.actor.id)
    except Exception as exc:  # noqa: BLE001 - the Discord side is done
        logger.error("Could not revoke the %s case of %s in %s: %s",
                     action_name, user_id, ctx.guild.id, exc)
        return 0


@action("moderation.unban", params=LiftParams, module=None, risk=Risk.HIGH,
        member_perms=("ban_members",), bot_perms=("ban_members",), surfaces=_HUMAN,
        delegable=False, timeout_s=30.0)
async def unban(ctx: ActionContext, p: LiftParams) -> ActionResult:
    target = discord.Object(id=p.user_id)
    try:
        ban_entry = await ctx.guild.fetch_ban(target)
    except discord.NotFound:
        return ActionResult.refused("not_banned")
    sanction_service.mark_initiated(ctx.bot, ctx.guild.id, p.user_id, "unban")
    await ctx.guild.unban(target, reason=_audit_reason(ctx, p.reason))
    revoked = await _revoke_cases(ctx, p.user_id, "ban")
    result = ActionResult("ok", done={"user_id": p.user_id, "revoked": revoked})
    result.native = ban_entry.user
    return result


@action("moderation.untempban", params=LiftParams, module=None, risk=Risk.HIGH,
        member_perms=("ban_members",), bot_perms=("ban_members",), surfaces=_HUMAN,
        delegable=False, timeout_s=30.0)
async def untempban(ctx: ActionContext, p: LiftParams) -> ActionResult:
    """Lift a temporary ban early, and send the member a way back in."""
    target = discord.Object(id=p.user_id)
    try:
        ban_entry = await ctx.guild.fetch_ban(target)
    except discord.NotFound:
        return ActionResult.refused("not_banned")
    bans = await ctx.bot.db.list_active_bans(ctx.guild.id, subject_id=p.user_id)
    if not bans:
        return ActionResult.refused("not_temp_banned")
    if bans[0]["expires_at"] is None:
        return ActionResult.refused("ban_permanent")

    sanction_service.mark_initiated(ctx.bot, ctx.guild.id, p.user_id, "unban")
    await ctx.guild.unban(target, reason=_audit_reason(ctx, p.reason))
    revoked = await _revoke_cases(ctx, p.user_id, "ban")
    reference = bans[0]["reference"]

    delivered = False
    try:
        delivered = await ctx.bot.expirations.notify_ban_lifted(
            ctx.guild, p.user_id, reference=reference, reason=p.reason,
            moderator_id=ctx.actor.id)
    except Exception as exc:  # noqa: BLE001 - the ban is lifted either way
        logger.warning("Could not tell %s their ban was lifted in %s: %s",
                       p.user_id, ctx.guild.id, exc)

    done = {"user_id": p.user_id, "revoked": revoked, "case": reference}
    result = ActionResult("ok", done=done, data=dict(done))
    result.native = {"user": ban_entry.user, "reference": reference, "delivered": delivered}
    return result


@action("moderation.untimeout", params=LiftParams, module=None, risk=Risk.HIGH,
        member_perms=("moderate_members",), bot_perms=("moderate_members",),
        targets=("user_id",), surfaces=_HUMAN, delegable=False, timeout_s=30.0)
async def untimeout(ctx: ActionContext, p: LiftParams) -> ActionResult:
    member = await _member(ctx, p.user_id)
    if member is None:
        return ActionResult.refused("target_unknown", param="user_id")
    if not member.is_timed_out():
        return ActionResult.refused("not_timed_out")
    sanction_service.mark_initiated(ctx.bot, ctx.guild.id, p.user_id, "unmute")
    await member.timeout(None, reason=_audit_reason(ctx, p.reason))
    revoked = await _revoke_cases(ctx, p.user_id, "mute")
    result = ActionResult("ok", done={"user_id": p.user_id, "revoked": revoked})
    result.native = member
    return result


@action("moderation.unwarn", params=UnwarnParams, module=None, risk=Risk.MEDIUM,
        member_perms=("moderate_members",), surfaces=_HUMAN, delegable=False)
async def unwarn(ctx: ActionContext, p: UnwarnParams) -> ActionResult:
    user = await _user(ctx, p.user_id)
    if user is None:
        return ActionResult.refused("target_unknown", param="user_id")
    refusal = hierarchy_refusal(ctx.guild, ctx.actor.member, user, needs_bot_rank=False)
    if refusal:
        return ActionResult.refused(refusal, param="user_id")

    if p.reference:
        data = await _guild_case(ctx, p.reference)
        if data is None or str(data["case"]["subject_id"]) != str(p.user_id):
            return ActionResult.refused("case_unknown")
        candidates = [data]
    else:
        rows = await ctx.bot.db.search_cases(
            subject_type="discord_user", subject_id=p.user_id,
            scope_type="discord_guild", scope_id=ctx.guild.id,
            status="open", action="warn", limit=25)
        candidates = [await ctx.bot.db.get_case_by_id(row["id"]) for row in rows]

    warnings = [
        (sanction, data["case"]["reference"])
        for data in candidates if data
        for sanction in data["sanctions"]
        if sanction["action"] == "warn" and sanction["status"] == "active"
    ]
    if not warnings:
        return ActionResult.refused("no_warning")
    sanction, case_reference = max(warnings, key=lambda item: item[0]["created_at"])
    if not await ctx.bot.db.revoke_sanction(sanction["id"], "discord_user", ctx.actor.id):
        return ActionResult.refused("no_warning")
    result = ActionResult("ok", done={"user_id": p.user_id, "case": case_reference})
    result.native = user
    return result


# --------------------------------------------------------------------------- #
# Cases: comment and proof
# --------------------------------------------------------------------------- #

async def _guild_case(ctx: ActionContext, reference: str) -> Optional[dict]:
    """The case, only if it belongs to THIS server."""
    data = await ctx.bot.db.get_case_by_reference(reference)
    if not data:
        return None
    case = data["case"]
    if case["scope_type"] != "discord_guild" or str(case["scope_id"]) != str(ctx.guild.id):
        return None
    return data


def _case_id(data: dict) -> uuid.UUID:
    return uuid.UUID(str(data["case"]["id"]))


#: Who may edit a sanction: whoever may apply it.
SANCTION_PERMISSION = {"ban": "ban_members", "kick": "kick_members",
                       "mute": "moderate_members", "warn": "moderate_members"}


@action("moderation.sanction_edit", params=SanctionEditParams, module=None, risk=Risk.HIGH,
        surfaces=_HUMAN, delegable=False, timeout_s=30.0)
async def sanction_edit(ctx: ActionContext, p: SanctionEditParams) -> ActionResult:
    """Change a sanction already applied: reason, duration, proofs (``attachments``).

    The case, the Discord timeout and the member's DM follow. The permission
    depends on the sanction, so it is checked here. Discord's audit log cannot
    be edited. ``native``: the new expiry (``None`` when permanent).
    """
    from utils.guild_language import guild_locale
    from utils.i18n import t

    needed = SANCTION_PERMISSION[p.action]
    if not getattr(ctx.actor.member.guild_permissions, needed, False):
        return ActionResult.refused("member_perms", permissions=[needed])

    case_id = None
    if p.reference:
        data = await _guild_case(ctx, p.reference)
        if data is None or str(data["case"]["subject_id"]) != str(p.user_id):
            return ActionResult.refused("case_unknown")
        case_id = _case_id(data)

    expiry = expires_at = None
    if p.action in ("ban", "mute") and (p.duration_s or p.permanent):
        sanction = next((s for s in data["sanctions"] if s["action"] == p.action
                         and s["status"] == "active"), None) if case_id else None
        if sanction is None:
            return ActionResult.refused("sanction_over")
        user = await _member(ctx, p.user_id) or discord.Object(id=p.user_id)
        refusal = hierarchy_refusal(ctx.guild, ctx.actor.member, user, needs_bot_rank=True)
        if refusal:
            return ActionResult.refused(refusal, param="user_id")
        seconds = None if p.permanent else p.duration_s
        if p.action == "mute":
            if not isinstance(user, discord.Member):
                return ActionResult.refused("target_unknown", param="user_id")
            seconds = seconds and min(seconds, TIMEOUT_MAX_SECONDS)
            sanction_service.mark_initiated(ctx.bot, ctx.guild.id, p.user_id, "mute")
            # Discord first: refused, the case keeps its date.
            await user.timeout(timedelta(seconds=seconds or TIMEOUT_MAX_SECONDS),
                               reason=_audit_reason(ctx, p.reason))
        if seconds:
            expires_at = discord.utils.utcnow() + timedelta(seconds=seconds)
        if not await ctx.bot.db.set_sanction_expiry(sanction["id"], expires_at):
            return ActionResult.refused("sanction_over")
        expiry = (f"<t:{int(expires_at.timestamp())}:R>" if expires_at else
                  t("commands.moderation.dm.permanent",
                    locale=await guild_locale(ctx.bot, ctx.guild)))

    proofs = 0
    if case_id:
        if p.reason:
            await ctx.bot.db.update_case_reason(case_id, p.reason)
        files = ctx.extras.get("attachments") or ()
        if files:
            proofs = await sanction_service.attach_evidence(
                ctx.bot, case_id, ctx.actor.id, files)

    dm_updated = bool(p.dm_id and (p.reason or expiry)) and await sanction_service.update_dm(
        ctx.bot, ctx.guild, ctx.actor.id, p.action, p.user_id, p.dm_id,
        reason=p.reason, expiry=expiry)
    result = ActionResult("ok", done={"user_id": p.user_id, "case": p.reference,
                                      "proofs": proofs, "dm_updated": dm_updated})
    result.native = expires_at
    return result


@action("moderation.cases_view", params=NoParams, module=None, risk=Risk.READ,
        member_perms=("manage_messages",), surfaces=_HUMAN)
async def cases_view(ctx: ActionContext, p: NoParams) -> ActionResult:
    """Permission to browse the server's cases (the surface draws the browser)."""
    return ActionResult("ok")


@action("moderation.case_comment", params=CaseNoteParams, module=None, risk=Risk.LOW,
        member_perms=("manage_messages",), surfaces=_HUMAN, private_content=True)
async def case_comment(ctx: ActionContext, p: CaseNoteParams) -> ActionResult:
    data = await _guild_case(ctx, p.reference)
    if data is None:
        return ActionResult.refused("case_unknown")
    await ctx.bot.db.add_event(_case_id(data), "comment", author_type="discord_user",
                               author_id=ctx.actor.id, content=p.text)
    return ActionResult("ok", done={"case": data["case"]["reference"]})


@action("moderation.case_proof_add", params=CaseProofParams, module=None, risk=Risk.LOW,
        member_perms=("manage_messages",), surfaces=_HUMAN)
async def case_proof_add(ctx: ActionContext, p: CaseProofParams) -> ActionResult:
    data = await _guild_case(ctx, p.reference)
    if data is None:
        return ActionResult.refused("case_unknown")
    case_id = _case_id(data)
    saved = await sanction_service.attach_evidence(
        ctx.bot, case_id, ctx.actor.id, ctx.extras.get("attachments") or ())
    if p.url:
        await ctx.bot.db.add_event(case_id, "evidence", author_type="discord_user",
                                   author_id=ctx.actor.id,
                                   payload={"url": p.url, "kind": "evidence"})
        saved += 1
    if not saved:
        return ActionResult.refused("no_proof")
    result = ActionResult("ok", done={"case": data["case"]["reference"], "added": saved})
    result.native = saved
    return result


@action("moderation.case_proof_remove", params=CaseRefParams, module=None, risk=Risk.MEDIUM,
        member_perms=("manage_messages",), surfaces=_HUMAN)
async def case_proof_remove(ctx: ActionContext, p: CaseRefParams) -> ActionResult:
    data = await _guild_case(ctx, p.reference)
    if data is None:
        return ActionResult.refused("case_unknown")
    removed = await ctx.bot.db.remove_case_evidence(
        _case_id(data), "discord_user", ctx.actor.id)
    if not removed:
        return ActionResult.refused("no_proof")
    result = ActionResult("ok", done={"case": data["case"]["reference"], "removed": removed})
    result.native = removed
    return result
