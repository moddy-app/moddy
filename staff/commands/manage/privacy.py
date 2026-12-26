"""`/manage privacy`: download or delete a person's data at their request.

For someone who asked the team (support, email) instead of using `/privacy`.
The screens are in ``utils/privacy_staff_views.py``.
"""

import discord

from staff.framework import (
    CommandType, SlashOption, StaffCommand, design, parse_user_id, staff_command,
)
from utils.i18n import t
from utils.privacy_staff_views import STAFF_NODE, StaffPrivacyView


@staff_command
class PrivacyCommand(StaffCommand):
    command_type = CommandType.MANAGEMENT
    name = "privacy"
    aliases = ("rgpd", "gdpr")
    permission = STAFF_NODE
    defer = True
    description = "Download or delete a user's personal data at their request."
    options = [SlashOption("user", "user", "Target user.", required=True)]

    def parse_message(self, raw: str) -> dict:
        return {"user_id": (raw or "").strip()}

    async def execute(self, ctx):
        locale = ctx.locale
        target = ctx.opt("user")
        user_id = target.id if target else parse_user_id(ctx.opt("user_id") or "")
        if not user_id:
            await ctx.send(view=design.invalid_usage(locale, "m.privacy <@user|user_id>"))
            return
        try:
            target = target or await ctx.bot.fetch_user(user_id)
        except discord.NotFound:
            await ctx.send(view=design.error(
                t("staff.team.user_notfound_title", locale=locale),
                t("staff.team.user_notfound", locale=locale, id=f"`{user_id}`")))
            return
        if target.bot:
            await ctx.send(view=design.error(
                t("staff.common.error.title", locale=locale),
                t("staff.manage.privacy.is_bot", locale=locale)))
            return
        if not ctx.bot.db:
            await ctx.send(view=design.error(
                t("staff.common.error.title", locale=locale),
                t("staff.team.user.no_db", locale=locale)))
            return
        await ctx.send(view=StaffPrivacyView(user_id, locale))
