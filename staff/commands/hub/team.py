"""`/team members` — who is in the Moddy team, and what each of them may do.

Everybody in the team can read the list. Managers and Admins get a select to
open somebody's panel (``staff/commands/manage/staff.py``) and a button to add
somebody.
"""

import discord

from staff.framework import StaffCommand, staff_command, design, CommandType
from staff.framework import badges, cards
from utils import emojis
from utils.i18n import t
from utils.staff_badges import team_badge
from utils.staff_permissions import StaffRole
from utils.staff_role_permissions import (
    BADGE_ONLY_ROLES, get_role_display_name, get_role_summary,
)


def _developers(bot) -> list:
    """The Discord developer team, read live."""
    return sorted(set(getattr(bot, "_dev_team_ids", None) or ()))


@staff_command
class MembersCommand(StaffCommand):
    command_type = CommandType.STAFF
    name = "members"
    description = "The team: who does what, add or change somebody."

    async def execute(self, ctx):
        bot, locale = ctx.bot, ctx.locale
        await ctx.defer()
        developers = _developers(bot)
        members = [m for m in await bot.db.get_all_staff_members() if m["roles"]]
        by_role: dict = {}
        for member in members:
            for role in member["roles"]:
                by_role.setdefault(role, []).append(member["user_id"])
        # The developer team is Developer, stored or not.
        listed = by_role.setdefault(StaffRole.DEV.value, [])
        listed += [uid for uid in developers if uid not in listed]
        total = len(set(developers) | {m["user_id"] for m in members})

        fields = []
        for role in StaffRole:
            ids = by_role.get(role.value) or []
            if not ids and role.value in BADGE_ONLY_ROLES:
                continue
            people = " ".join(f"<@{uid}>" for uid in ids[:40]) or f"-# {t('staff.hub.team.nobody', locale=locale)}"
            fields.append({
                "name": f"{badges.role_badge(role.value)} {get_role_display_name(role.value, locale)}",
                "value": f"-# {get_role_summary(role.value, locale)}\n{people}",
            })
        view = design.panel(
            "info", t("staff.manage.list.title", locale=locale),
            t("staff.manage.list.total", locale=locale, count=total),
            fields=fields, emoji=team_badge(), accent="primary")

        panel = ctx.cog.actions.get("m.staff") if ctx.access else None
        if members and panel and not ctx.access.refusal(panel.command_type, panel.name):
            view.add_item(cards.pick_row(ctx, t("staff.hub.pick.member", locale=locale), [
                ("member", m["user_id"], await _name(bot, m["user_id"]),
                 ", ".join(get_role_display_name(r, locale) for r in m["roles"]),
                 badges.role_badge(m["roles"][0]) or None)
                for m in members[:25]]))
        await ctx.send(view=cards.attach(ctx, view, "team"))


async def _name(bot, user_id: int) -> str:
    user = bot.get_user(user_id)
    if user is None:
        try:
            user = await bot.fetch_user(user_id)
        except discord.HTTPException:
            return str(user_id)
    return user.display_name
