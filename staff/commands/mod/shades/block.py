"""`/mod shades block` — block a user from every shade (Moddy team)."""

from staff.framework import CommandType, SlashOption, StaffCommand, design, parse_user_id, staff_command
from staff.commands.mod.shades._shared import (
    GROUP, GROUP_DESCRIPTION, PERMISSION, duration_label, parse_duration_option,
)
from shades import blocks
from utils.i18n import t


@staff_command
class ShadesBlockCommand(StaffCommand):
    command_type = CommandType.MODERATOR
    group = GROUP
    group_description = GROUP_DESCRIPTION
    name = "block"
    permission = PERMISSION
    description = "Block a user from every shade (all servers)."
    options = [
        SlashOption("user", "string", "The user (mention or id).", required=True),
        SlashOption("duration", "string", "e.g. 24h, 7d (empty = permanent)."),
        SlashOption("reason", "string", "Why (kept with the block)."),
    ]

    async def execute(self, ctx):
        user_id = parse_user_id(str(ctx.opt("user") or ""))
        if not user_id:
            await ctx.send(view=design.error(t("staff.mod.shades.invalid_title", locale=ctx.locale),
                                             t("staff.mod.shades.invalid_user", locale=ctx.locale)))
            return
        seconds = parse_duration_option(ctx.opt("duration"))
        if seconds is False:
            await ctx.send(view=design.error(t("staff.mod.shades.invalid_title", locale=ctx.locale),
                                             t("staff.mod.shades.invalid_duration", locale=ctx.locale)))
            return
        reason = (ctx.opt("reason") or "").strip() or None
        result = await blocks.block(ctx.bot, user_id=user_id, guild_id=None, source="team",
                                    level="serious", reason=reason, author_id=ctx.author.id,
                                    duration_s=seconds)
        if not result.ok:
            await ctx.send(view=design.error(t("staff.mod.shades.failed_title", locale=ctx.locale),
                                             t("staff.mod.shades.failed", locale=ctx.locale)))
            return
        await ctx.send(view=design.success(
            t("staff.mod.shades.blocked_title", locale=ctx.locale),
            t("staff.mod.shades.blocked", locale=ctx.locale, user=f"<@{user_id}> (`{user_id}`)",
              duration=duration_label(seconds, ctx.locale))))
