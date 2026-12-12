"""`/mod shades unblock` — lift a team block (every shade)."""

from staff.framework import CommandType, SlashOption, StaffCommand, design, parse_guild_id, parse_user_id, staff_command
from staff.commands.mod.shades._shared import GROUP, GROUP_DESCRIPTION, PERMISSION
from shades import blocks
from utils.i18n import t


@staff_command
class ShadesUnblockCommand(StaffCommand):
    command_type = CommandType.MODERATOR
    group = GROUP
    group_description = GROUP_DESCRIPTION
    name = "unblock"
    permission = PERMISSION
    description = "Lift the team blocks of a user (and a server's ones if a server is given)."
    options = [
        SlashOption("user", "string", "The user (mention or id).", required=True),
        SlashOption("guild", "string", "Also lift every block on this server (id)."),
    ]

    async def execute(self, ctx):
        user_id = parse_user_id(str(ctx.opt("user") or ""))
        raw_guild = str(ctx.opt("guild") or "").strip()
        guild_id = parse_guild_id(raw_guild) if raw_guild else None
        if not user_id or (raw_guild and not guild_id):
            await ctx.send(view=design.error(t("staff.mod.shades.invalid_title", locale=ctx.locale),
                                             t("staff.mod.shades.invalid_user", locale=ctx.locale)))
            return
        result = await blocks.unblock(ctx.bot, user_id=user_id, guild_id=guild_id,
                                      lifted_by=ctx.author.id, as_team=True)
        if result.error:
            await ctx.send(view=design.error(t("staff.mod.shades.failed_title", locale=ctx.locale),
                                             t("staff.mod.shades.failed", locale=ctx.locale)))
            return
        if not result.lifted:
            await ctx.send(view=design.error(t("staff.mod.shades.not_blocked_title", locale=ctx.locale),
                                             t("staff.mod.shades.not_blocked", locale=ctx.locale,
                                               user=f"`{user_id}`")))
            return
        await ctx.send(view=design.success(
            t("staff.mod.shades.unblocked_title", locale=ctx.locale),
            t("staff.mod.shades.unblocked", locale=ctx.locale, user=f"<@{user_id}> (`{user_id}`)",
              count=result.lifted)))
