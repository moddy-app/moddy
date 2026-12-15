"""Reminders as actions (P2-02, PLAN §6.5): one declaration, every surface.

``/reminder-add``, ``/reminders``, the manage card's *Add* form and *Delete*
menu, and a shade ("remind me tomorrow at 9 to call Paul") all run these
through :func:`actions.runner.run`. The rules are the command's, unchanged:
the requester's timezone (``/preferences`` or their Discord language), the
same time formats, at most :data:`MAX_REMINDERS` pending, 1000 characters.

Reminders are personal: every action works on the **requester's** reminders
only, in a server or in DMs (``guild_only=False``), and their text never
reaches ``action_runs`` (``private_content``). The refusal reasons are the
command's own i18n keys (``commands.reminder.errors.*``).
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

from actions.registry import action
from actions.spec import ActionContext, ActionResult, NoParams, Risk

#: Pending reminders a member may have (the command's limit).
MAX_REMINDERS = 50
MESSAGE_MAX = 1000
#: Reminders listed to a shade (the full rows go to the slash card).
LIST_MAX = 25
LIST_TEXT_MAX = 200

KEYWORDS = ("remind", "reminder", "rappel", "rappelle", "recuerd", "record", "lembr",
            "erinner")


def refused(code: str, **reason_vars) -> ActionResult:
    """A refusal carrying the command's own message (``commands.reminder.errors.<code>``)."""
    return ActionResult("refused", reason=f"commands.reminder.errors.{code}",
                        reason_vars=reason_vars)


def _iso(value) -> Optional[str]:
    return value.isoformat() if hasattr(value, "isoformat") else None


class CreateReminderParams(BaseModel):
    model_config = {"extra": "forbid"}

    message: str = Field(..., min_length=1, max_length=MESSAGE_MAX,
                         description="What to remind the requester of, in their words "
                                     "(e.g. 'call Paul').")
    time: str = Field(..., min_length=1, max_length=50,
                      description="When, in one of these formats only: a delay ('45m', '2h', "
                                  "'1h30m', '3d'), a time today or tomorrow ('15:30', '9h', "
                                  "'3pm'), 'tomorrow 9:00', or a date and time ('25/12 9:00', "
                                  "'25/12/2027 9:00', day first). Read in the requester's "
                                  "own timezone.")
    send_here: bool = Field(False, description="Post the reminder in this channel instead "
                                               "of a private message. Only if they ask.")


@action("reminders.create", module=None, params=CreateReminderParams, risk=Risk.LOW,
        guild_only=False, private_content=True, keywords=KEYWORDS)
async def create_reminder(ctx: ActionContext, p: CreateReminderParams) -> ActionResult:
    from cogs.reminder import get_user_timezone, parse_time_string

    bot, user_id = ctx.bot, ctx.actor.id
    user_tz = await get_user_timezone(bot, user_id, ctx.locale)
    remind_at = parse_time_string(p.time, user_tz)
    if not remind_at:
        return refused("invalid_time")
    if remind_at <= datetime.now(ZoneInfo("UTC")):
        return refused("past_time")
    existing = await bot.db.get_user_reminders(user_id)
    if len(existing) >= MAX_REMINDERS:
        return refused("max_reminders")

    channel_id = getattr(ctx.channel, "id", None) if p.send_here else None
    guild_id = getattr(ctx.guild, "id", None) if p.send_here else None
    reminder_id = await bot.db.create_reminder(
        user_id=user_id, message=p.message, remind_at=remind_at, guild_id=guild_id,
        channel_id=channel_id, send_in_channel=bool(p.send_here and channel_id))
    return ActionResult(
        "ok", done={"reminder_id": reminder_id},
        data={"reminder_id": reminder_id, "remind_at": _iso(remind_at),
              "timezone": str(user_tz), "delivery": "this channel" if p.send_here else "DM"},
        human_key="commands.reminder.success.created", human_vars={"id": reminder_id})


@action("reminders.list", module=None, params=NoParams, risk=Risk.READ,
        guild_only=False, private_content=True, keywords=KEYWORDS)
async def list_reminders(ctx: ActionContext, p: NoParams) -> ActionResult:
    rows = await ctx.bot.db.get_user_reminders(ctx.actor.id)
    items = [{"id": row["id"],
              "message": (row.get("message") or "")[:LIST_TEXT_MAX],
              "remind_at": _iso(row.get("remind_at")),
              "delivery": "channel" if row.get("send_in_channel") else "DM"}
             for row in rows[:LIST_MAX]]
    result = ActionResult("ok", data={"count": len(rows), "reminders": items})
    result.native = rows
    return result


class DeleteReminderParams(BaseModel):
    model_config = {"extra": "forbid"}

    reminder_id: int = Field(..., ge=1, description="Id of one of the requester's own pending "
                                                     "reminders (see reminders.list).")


@action("reminders.delete", module=None, params=DeleteReminderParams, risk=Risk.LOW,
        guild_only=False, private_content=True, keywords=KEYWORDS)
async def delete_reminder(ctx: ActionContext, p: DeleteReminderParams) -> ActionResult:
    # The repository deletes only a reminder of this user (WHERE user_id).
    deleted = await ctx.bot.db.delete_reminder(p.reminder_id, ctx.actor.id)
    if not deleted:
        return refused("not_found")
    return ActionResult("ok", done={"reminder_id": p.reminder_id},
                        data={"deleted": p.reminder_id},
                        human_key="commands.reminder.success.deleted",
                        human_vars={"id": p.reminder_id})
