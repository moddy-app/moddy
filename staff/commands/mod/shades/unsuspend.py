"""`/mod shades unsuspend` — give a server its AI features back."""

from staff.framework import CommandType, SlashOption, StaffCommand, design, parse_guild_id, staff_command
from staff.commands.mod.shades._shared import GROUP, GROUP_DESCRIPTION, PERMISSION, notify_admins
from shades import blocks
from utils.i18n import t


@staff_command
class ShadesUnsuspendCommand(StaffCommand):
    command_type = CommandType.MODERATOR
    group = GROUP
    group_description = GROUP_DESCRIPTION
    name = "unsuspend"
    permission = PERMISSION
    description = "Lift a server's AI suspension."
    options = [
        SlashOption("guild", "string", "The server id.", required=True),
    ]

    async def execute(self, ctx):
        guild_id = parse_guild_id(str(ctx.opt("guild") or ""))
        if not guild_id:
            await ctx.send(view=design.error(t("staff.mod.shades.invalid_title", locale=ctx.locale),
                                             t("staff.mod.shades.invalid_guild", locale=ctx.locale)))
            return
        result = await blocks.unsuspend(ctx.bot, guild_id=guild_id, lifted_by=ctx.author.id)
        if result.error:
            await ctx.send(view=design.error(t("staff.mod.shades.failed_title", locale=ctx.locale),
                                             t("staff.mod.shades.failed", locale=ctx.locale)))
            return
        if not result.lifted:
            await ctx.send(view=design.error(t("staff.mod.shades.not_suspended_title", locale=ctx.locale),
                                             t("staff.mod.shades.not_suspended", locale=ctx.locale,
                                               guild=f"`{guild_id}`")))
            return
        guild = ctx.bot.get_guild(guild_id)
        notified = await notify_admins(ctx.bot, guild, suspended=False, actor_id=ctx.author.id)
        label = f"{guild.name} (`{guild_id}`)" if guild else f"`{guild_id}`"
        await ctx.send(view=design.success(
            t("staff.mod.shades.unsuspended_title", locale=ctx.locale),
            t("staff.mod.shades.unsuspended", locale=ctx.locale, guild=label, notified=notified)))
