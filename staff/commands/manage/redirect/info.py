"""One redirect link, with its buttons (from ``/staff site``)."""

from staff.framework import StaffCommand, SlashOption, staff_command, design, CommandType
from staff.framework import cards
from utils import emojis
from utils.i18n import t


@staff_command
class RedirectInfoCommand(StaffCommand):
    command_type = CommandType.MANAGEMENT
    group = "redirect"
    group_description = "Manage redirect links"
    name = "info"
    permission = "redirect_manage"
    description = "Show a redirect link."
    options = [SlashOption("id", "integer", "Redirect id.", required=True)]

    async def execute(self, ctx):
        locale = ctx.locale
        rid = ctx.opt("id")
        row = await ctx.bot.db.get_redirect(int(rid))
        if not row:
            await ctx.send(view=design.error(
                t("staff.manage.redirect.notfound_title", locale=locale),
                t("staff.manage.redirect.notfound", locale=locale, id=f"`{rid}`")))
            return
        view = design.panel(
            "info", t("staff.manage.redirect.info_title", locale=locale, id=row["id"]),
            f"`{row['domain']}{row['path']}`\n→ {row['target']}"
            + (f"\n-# {row['description']}" if row["description"] else ""),
            emoji=emojis.LINK, accent="primary")
        await ctx.send(view=cards.attach(ctx, view, "redirect", row["id"]))
