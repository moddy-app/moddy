"""Add somebody to the team: one member, one role (from ``/team members``).

Changing or removing roles is the member's panel
(``staff/commands/manage/staff.py``), which this opens once the role is given.
"""

import logging
from staff.framework import StaffCommand, SlashOption, staff_command, design, CommandType
from staff.framework import badges, cards
from utils.i18n import t
from utils.staff_permissions import staff_permissions, StaffRole
from utils.staff_role_permissions import (
    ROLE_PERMISSIONS_MAP, default_permissions, get_role_display_name,
)
from staff.commands.manage.staff import ASSIGNABLE_ROLES, build_panel
from services.staff_events import notify_staff_change, EVENT_RANKED, EVENT_UPDATED
from utils.staff_welcome import welcome_staff_member

logger = logging.getLogger("moddy.staff.manage.rank")


@staff_command
class RankCommand(StaffCommand):
    command_type = CommandType.MANAGEMENT
    name = "rank"
    description = "Give a member a staff role."
    options = [
        SlashOption("user", "user", "Member to promote.", required=True),
        SlashOption("role", "string", "Role to assign.", required=True,
                    choices=[r.value for r in ASSIGNABLE_ROLES]),
    ]

    def parse_message(self, raw: str) -> dict:
        """``m.rank <@user|id> <role>``: the role is the rest, in any case."""
        user, _, role = (raw or "").strip().partition(" ")
        wanted = role.strip().lower().replace(" ", "_")
        return {"user": user, "role": next(
            (r.value for r in ASSIGNABLE_ROLES if r.value.lower() == wanted), None)}

    async def execute(self, ctx):
        bot = ctx.bot
        locale = ctx.locale
        if ctx.opt("role") is None:
            roles = "|".join(r.value for r in ASSIGNABLE_ROLES)
            await ctx.send(view=design.invalid_usage(locale, f"m.rank <@user> <{roles}>"))
            return
        user, role = ctx.opt("user"), StaffRole(ctx.opt("role"))
        uid = user.id

        if user.bot:
            await ctx.send(view=design.error(
                t("staff.manage.staff.bot_title", locale=locale),
                t("staff.manage.staff.bot", locale=locale),
            ))
            return

        user_data = await bot.db.get_user(uid)
        is_staff = bool(user_data["attributes"].get("TEAM"))

        # Same gate as the member's panel: an existing staff member (or a
        # developer of the app) may only be edited by someone above them.
        if (is_staff or bot.is_developer(uid)) and not await staff_permissions.can_modify_user(ctx.author.id, uid):
            await ctx.send(view=design.permission_denied(locale, t("staff.manage.hierarchy", locale=locale)))
            return

        if not await staff_permissions.can_assign_role(ctx.author.id, role):
            await ctx.send(view=design.permission_denied(
                locale,
                t("staff.manage.staff.cannot_assign", locale=locale,
                  roles=get_role_display_name(role.value, locale)),
            ))
            return

        perms = await bot.db.get_staff_permissions(uid)
        if role.value in perms["roles"]:
            await ctx.send(view=design.info(
                t("staff.manage.rank.already_title", locale=locale),
                t("staff.manage.rank.already", locale=locale, user=user.mention,
                  role=f"{badges.role_badge(role.value)} {get_role_display_name(role.value, locale)}"),
            ))
            return

        # Adds the role and sets the TEAM attribute (see
        # db/repositories/staff.py::set_staff_roles).
        await bot.db.add_staff_role(uid, role.value, ctx.author.id)
        if role.value in ROLE_PERMISSIONS_MAP:
            await bot.db.set_role_permissions(
                uid, role.value, default_permissions(role.value), ctx.author.id)
        logger.info("Staff %s granted role %s to %s", ctx.author.id, role.value, uid)

        role_values = (await bot.db.get_staff_permissions(uid))["roles"]
        # After the write, never before: the backend re-reads the table.
        await notify_staff_change(
            bot, uid,
            event=EVENT_UPDATED if is_staff else EVENT_RANKED,
            roles=role_values,
        )
        if not is_staff:
            await welcome_staff_member(bot, uid, role_values, ctx.author.id)

        await ctx.send(view=design.success(
            t("staff.manage.rank.done_title", locale=locale),
            t("staff.manage.rank.done", locale=locale, user=user.mention,
              role=f"{badges.role_badge(role.value)} {get_role_display_name(role.value, locale)}"),
        ))
        await ctx.send(view=cards.attach(
            ctx, await build_panel(bot, user, ctx.author.id, locale), "member", uid))
