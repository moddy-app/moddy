"""Handlers of the sanctions a moderator orders through a shade (P2-05).

Imported on the first call only (``services/moderation_actions.py``). Read
that module first. Order of every handler, as the automod does it
(``modules/automod_ai.py::_execute_incident``): the Discord action **first**,
then the case with only what really happened (rule 13: never confirm what
Discord refused), then the usual sanction DM with the case reference (the
member appeals from the case page, like after a ``/ban``).

The case reads "via <shade>, ordered by <@X>" (and "approved by <@Y>" when a
confirmation or an approval ran it in someone else's name); the issuer is
whoever the action runs for (``ctx.actor``: the moderator, or the approver).
The Discord audit reason is ``runner.audit_reason(ctx)`` + the reason.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

import discord
from pydantic import BaseModel, Field

from actions.spec import ActionContext, ActionResult
from services.moderation_actions import TIMEOUT_MAX_MINUTES

logger = logging.getLogger("moddy.actions.moderation")


# --------------------------------------------------------------------------- #
# Parameters
# --------------------------------------------------------------------------- #

class SanctionParams(BaseModel):
    model_config = {"extra": "forbid"}

    member_id: int = Field(..., description="The member's id (from their mention <@id>)")
    reason: str = Field(..., min_length=1, max_length=300,
                        description="Why, in the moderator's own words")


class TimeoutParams(SanctionParams):
    minutes: int = Field(..., ge=1, le=TIMEOUT_MAX_MINUTES,
                         description="Timeout length in minutes (max 28 days)")


class UnbanParams(BaseModel):
    model_config = {"extra": "forbid"}

    user_id: int = Field(..., description="The banned user's id")
    reason: str = Field(..., min_length=1, max_length=300, description="Why")


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def _audit(ctx: ActionContext, reason: str) -> str:
    from actions.runner import audit_reason

    return f"{audit_reason(ctx)}: {reason}"[:512]


def case_note(ctx: ActionContext) -> str:
    """Where the sanction came from, ids only (a name can be anything)."""
    shade = ctx.via_shade or "moddy"
    ordered = ctx.requested_by if ctx.requested_by is not None else ctx.actor.id
    note = f"via shade {shade}, ordered by <@{ordered}>"
    if ctx.requested_by is not None and ctx.requested_by != ctx.actor.id:
        note += f", approved by <@{ctx.actor.id}>"
    return note


async def _reason_text(ctx: ActionContext, reason: str):
    """The reason the member reads in their DM: a shade wrote it, so P1-06 output check."""
    from services.server_actions_impl import _moderated

    return await _moderated(ctx, reason)


def _mark_initiated(ctx: ActionContext, user_id: int, action: str) -> None:
    """Tell ``cogs/case_sync.py`` to skip the audit-log echo of our own sanction."""
    store = getattr(ctx.bot, "_moddy_initiated_sanctions", None)
    if store is None:
        store = {}
        try:
            ctx.bot._moddy_initiated_sanctions = store
        except AttributeError:
            return
    store[(ctx.guild.id, user_id, action)] = time.time()


async def _record(ctx: ActionContext, user_id: int, action: str, reason: str,
                  expires_at: Optional[datetime]) -> Optional[dict]:
    cases = getattr(ctx.bot, "cases", None)
    if cases is None:
        return None
    try:
        return await cases.record_sanction(
            "guild", subject_id=user_id, action=action, reason=reason,
            issuer_type="discord_user", issuer_id=ctx.actor.id, scope_id=ctx.guild.id,
            expires_at=expires_at, note=case_note(ctx))
    except Exception as exc:  # noqa: BLE001 - the sanction is done; say the case is missing
        logger.error("case not recorded for %s in %s: %s", user_id, ctx.guild.id, exc)
        return None


async def _dm(ctx: ActionContext, member, action: str, reason: str,
              expires_at: Optional[datetime], reference: str) -> None:
    """The same DM as ``/ban`` / ``/mute`` / ``/warn`` / ``/kick`` (notification system)."""
    try:
        from cogs.moderation_commands import _guild_locale, _send_sanction_dm

        locale = await _guild_locale(ctx.bot, ctx.guild)
        await _send_sanction_dm(ctx.bot, ctx.guild, ctx.actor.id, action, member, reason,
                                expires_at, reference, locale)
    except Exception as exc:  # noqa: BLE001 - a DM never undoes a sanction
        logger.info("sanction DM not sent to %s: %s", getattr(member, "id", None), exc)


def _member(ctx: ActionContext, member_id: int):
    getter = getattr(ctx.guild, "get_member", None)
    return getter(int(member_id)) if callable(getter) else None


def _result(action: str, user_id: int, case: Optional[dict], *,
            expires_at: Optional[datetime] = None) -> ActionResult:
    reference = (case or {}).get("reference")
    done = {"action": action, "member_id": user_id, "case": reference}
    data = {"done": action, "member": f"<@{user_id}>"}
    if expires_at is not None:
        done["expires_at"] = expires_at.isoformat()
        data["until"] = f"<t:{int(expires_at.timestamp())}:R>"
    if action != "kick":
        if reference:
            data["case"] = reference
        else:
            data["note"] = "The sanction is applied but its case could not be recorded."
    return ActionResult("ok", done=done, data=data)


# --------------------------------------------------------------------------- #
# Handlers
# --------------------------------------------------------------------------- #

async def warn(ctx: ActionContext, p: SanctionParams) -> ActionResult:
    member = _member(ctx, p.member_id)
    if member is None:
        return ActionResult.refused("target_unknown", param="member_id")
    reason, refusal = await _reason_text(ctx, p.reason)
    if refusal is not None:
        return refusal
    # A warning IS its case: no case, no warning.
    case = await _record(ctx, member.id, "warn", reason, None)
    if case is None:
        return ActionResult.failed("sanction_case_failed")
    await _dm(ctx, member, "warn", reason, None, case.get("reference") or "N/A")
    return _result("warn", member.id, case)


async def timeout(ctx: ActionContext, p: TimeoutParams) -> ActionResult:
    member = _member(ctx, p.member_id)
    if member is None:
        return ActionResult.refused("target_unknown", param="member_id")
    if getattr(getattr(member, "guild_permissions", None), "administrator", False):
        # Discord answers 403 to a timeout on an administrator (Modify Guild Member).
        return ActionResult.refused("sanction_admin")
    reason, refusal = await _reason_text(ctx, p.reason)
    if refusal is not None:
        return refusal
    until = datetime.now(timezone.utc) + timedelta(minutes=p.minutes)
    _mark_initiated(ctx, member.id, "mute")
    await member.timeout(until, reason=_audit(ctx, reason))
    case = await _record(ctx, member.id, "mute", reason, until)
    await _dm(ctx, member, "mute", reason, until, (case or {}).get("reference") or "N/A")
    return _result("mute", member.id, case, expires_at=until)


async def kick(ctx: ActionContext, p: SanctionParams) -> ActionResult:
    member = _member(ctx, p.member_id)
    if member is None:
        return ActionResult.refused("target_unknown", param="member_id")
    reason, refusal = await _reason_text(ctx, p.reason)
    if refusal is not None:
        return refusal
    # Like /kick: a plain Discord action, no case (the guild source has no kick).
    # DM first: once kicked, Moddy may share no server with the member any more.
    await _dm(ctx, member, "kick", reason, None, "N/A")
    _mark_initiated(ctx, member.id, "kick")
    await member.kick(reason=_audit(ctx, reason))
    return _result("kick", member.id, None)


async def ban(ctx: ActionContext, p: SanctionParams) -> ActionResult:
    member = _member(ctx, p.member_id)
    if member is None:
        return ActionResult.refused("target_unknown", param="member_id")
    reason, refusal = await _reason_text(ctx, p.reason)
    if refusal is not None:
        return refusal
    _mark_initiated(ctx, member.id, "ban")
    await ctx.guild.ban(member, reason=_audit(ctx, reason), delete_message_seconds=0)
    case = await _record(ctx, member.id, "ban", reason, None)
    await _dm(ctx, member, "ban", reason, None, (case or {}).get("reference") or "N/A")
    return _result("ban", member.id, case)


async def unban(ctx: ActionContext, p: UnbanParams) -> ActionResult:
    target = discord.Object(id=int(p.user_id))
    try:
        await ctx.guild.fetch_ban(target)
    except discord.NotFound:
        return ActionResult.refused("not_banned")
    reason, refusal = await _reason_text(ctx, p.reason)
    if refusal is not None:
        return refusal
    await ctx.guild.unban(target, reason=_audit(ctx, reason))
    revoked = 0
    cases = getattr(ctx.bot, "cases", None)
    if cases is not None:
        try:
            revoked = await cases.revoke_sanction(
                "guild", subject_id=int(p.user_id), action="ban", scope_id=ctx.guild.id,
                by_type="discord_user", by_id=ctx.actor.id)
        except Exception as exc:  # noqa: BLE001 - the unban is done
            logger.error("ban not revoked in cases for %s: %s", p.user_id, exc)
    return ActionResult("ok", done={"action": "unban", "user_id": int(p.user_id),
                                    "revoked": int(revoked or 0)},
                        data={"done": "unban", "user": f"<@{int(p.user_id)}>"})
