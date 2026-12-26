"""`/dev leave` — take Moddy out of the voice channel `d.join` put it in."""

from staff.framework import StaffCommand, staff_command, design, CommandType
from utils.i18n import t


@staff_command
class LeaveCommand(StaffCommand):
    command_type = CommandType.DEV
    name = "leave"
    description = "Disconnect Moddy from its voice channel on this server."

    async def execute(self, ctx):
        guild = ctx.guild
        voice = getattr(getattr(guild, "me", None), "voice", None) if guild else None
        channel = voice.channel if voice else None
        if channel is None:
            await ctx.send(view=design.error(
                t("staff.dev.leave.title_error", locale=ctx.locale),
                t("staff.dev.leave.not_connected", locale=ctx.locale)))
            return
        await guild.change_voice_state(channel=None)
        await ctx.send(view=design.success(
            t("staff.dev.leave.title", locale=ctx.locale),
            t("staff.dev.leave.description", locale=ctx.locale, channel=channel.mention)))
