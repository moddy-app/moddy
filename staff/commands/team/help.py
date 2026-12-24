"""`/staff help` — what I can do here.

One short card: your roles, the ``/staff`` commands you may run with a line
each, and the ``/dev`` ones when you have some. Nothing to click: the buttons
are on the cards themselves.
"""

from staff.framework import StaffCommand, staff_command, design, CommandType
from staff.framework import badges
from utils import emojis
from utils.i18n import t
from utils.staff_permissions import StaffRole
from utils.staff_role_permissions import get_role_display_name, get_role_summary

#: Order of the card: what is used most comes first.
HUB_ORDER = ("user", "server", "find", "send", "site", "automod", "team", "flex", "help")


def allowed_commands(ctx, command_type: CommandType) -> list:
    """The typed commands of this kind the author may run."""
    return [command for command in ctx.cog.actions.values()
            if command.command_type is command_type and not ctx.access.refusal(
                command.command_type, command.name, command.permission)]


@staff_command
class HelpCommand(StaffCommand):
    command_type = CommandType.STAFF
    name = "help"
    description = "What you can do here."

    async def execute(self, ctx):
        locale = ctx.locale
        roles = [role.value for role in StaffRole if role.value in ctx.access.roles]
        fields = [{
            "name": t("staff.team.help.roles", locale=locale),
            "value": "\n".join(
                f"{badges.role_badge(role)} **{get_role_display_name(role, locale)}** — "
                f"{get_role_summary(role, locale)}" for role in roles)
            or f"-# {t('staff.manage.staff.no_role', locale=locale)}",
        }]

        hub = sorted(allowed_commands(ctx, CommandType.STAFF),
                     key=lambda c: HUB_ORDER.index(c.name) if c.name in HUB_ORDER else 99)
        fields.append({
            "name": t("staff.team.help.commands", locale=locale),
            "value": "\n".join(f"`/staff {c.name}` — {t(f'staff.team.help.lines.{c.name}', locale=locale)}"
                               for c in hub),
        })
        dev = sorted(allowed_commands(ctx, CommandType.DEV), key=lambda c: c.name)
        if dev:
            fields.append({
                "name": t("staff.team.help.dev", locale=locale),
                # No-break space: a name is never cut in two at the end of a line.
                "value": " ".join(f"`/dev\u00a0{c.name}`" for c in dev),
            })
        await ctx.send(view=design.panel(
            "info", t("staff.team.help.title", locale=locale), fields=fields,
            emoji=emojis.COMMANDS, accent="primary",
            footer=t("staff.team.help.mention", locale=locale,
                     bot=f"@{getattr(ctx.bot.user, 'display_name', 'Moddy')}"),
        ))
