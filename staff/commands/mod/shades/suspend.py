"""`/mod shades suspend` — suspend a server from AI features (PLAN §8.7 a bis).

No shade there, and the gateway refuses every AI call carrying that server's
quota target (``gateway.set_ai_suspension_check``). The server's admins are
told through the notification system, signed by the Moddy team.
"""

from staff.framework import CommandType, SlashOption, StaffCommand, design, parse_guild_id, staff_command
from staff.commands.mod.shades._shared import (
    GROUP, GROUP_DESCRIPTION, PERMISSION, duration_label, notify_admins, parse_duration_option,
)
from shades import blocks
from utils.i18n import t


@staff_command
class ShadesSuspendCommand(StaffCommand):
    command_type = CommandType.MODERATOR
    group = GROUP
    group_description = GROUP_DESCRIPTION
    name = "suspend"
    permission = PERMISSION
    description = "Suspend a server from every AI feature (shades included)."
    options = [
        SlashOption("guild", "string", "The server id.", required=True),
        SlashOption("duration", "string", "e.g. 24h, 7d (empty = until lifted)."),
        SlashOption("reason", "string", "Why (kept with the suspension)."),
    ]

    async def execute(self, ctx):
        guild_id = parse_guild_id(str(ctx.opt("guild") or ""))
        if not guild_id:
            await ctx.send(view=design.error(t("staff.mod.shades.invalid_title", locale=ctx.locale),
                                             t("staff.mod.shades.invalid_guild", locale=ctx.locale)))
            return
        seconds = parse_duration_option(ctx.opt("duration"))
        if seconds is False:
            await ctx.send(view=design.error(t("staff.mod.shades.invalid_title", locale=ctx.locale),
                                             t("staff.mod.shades.invalid_duration", locale=ctx.locale)))
            return
        reason = (ctx.opt("reason") or "").strip() or None
        result = await blocks.suspend(ctx.bot, guild_id=guild_id, author_id=ctx.author.id,
                                      reason=reason, duration_s=seconds)
        if not result.ok:
            await ctx.send(view=design.error(t("staff.mod.shades.failed_title", locale=ctx.locale),
                                             t("staff.mod.shades.failed", locale=ctx.locale)))
            return
        guild = ctx.bot.get_guild(guild_id)
        notified = await notify_admins(ctx.bot, guild, suspended=True, actor_id=ctx.author.id,
                                       duration_s=seconds)
        label = f"{guild.name} (`{guild_id}`)" if guild else f"`{guild_id}`"
        await ctx.send(view=design.success(
            t("staff.mod.shades.suspended_title", locale=ctx.locale),
            t("staff.mod.shades.suspended", locale=ctx.locale, guild=label,
              duration=duration_label(seconds, ctx.locale), notified=notified)))
