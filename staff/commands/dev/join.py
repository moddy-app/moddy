"""`/dev join` — make Moddy join a voice channel, as a test member.

Moddy enters the channel through the gateway only (a voice state update, no
audio connection, so no voice library is needed), muted and deafened. For the
temporary voice module Moddy's own account counts as a member: joining a
creator channel makes it create one, joining a waiting room makes it ask to be
let in. ``d.leave`` takes it out again.
"""

import discord

from staff.framework import StaffCommand, SlashOption, staff_command, design, CommandType
from staff.framework.parsing import parse_channel_ref
from utils.i18n import t


@staff_command
class JoinCommand(StaffCommand):
    command_type = CommandType.DEV
    name = "join"
    description = "Make Moddy join a voice channel, like a test member."
    options = [
        SlashOption("channel", "string", "Voice channel link, mention or id.", required=True),
    ]

    def parse_message(self, raw: str) -> dict:
        return {"channel": (raw or "").strip()}

    async def execute(self, ctx):
        ref = parse_channel_ref(ctx.opt("channel") or "")
        if ref is None:
            await ctx.send(view=design.error(
                t("staff.common.invalid_usage.title", locale=ctx.locale),
                t("staff.dev.join.usage", locale=ctx.locale)))
            return

        guild_id, channel_id = ref
        channel = ctx.bot.get_channel(channel_id)
        if (not isinstance(channel, (discord.VoiceChannel, discord.StageChannel))
                or (guild_id is not None and channel.guild.id != guild_id)):
            await ctx.send(view=design.error(
                t("staff.dev.join.title_error", locale=ctx.locale),
                t("staff.dev.join.not_voice", locale=ctx.locale)))
            return

        guild = channel.guild
        perms = channel.permissions_for(guild.me)
        if not (perms.view_channel and perms.connect):
            await ctx.send(view=design.error(
                t("staff.dev.join.title_error", locale=ctx.locale),
                t("staff.dev.join.no_permission", locale=ctx.locale, channel=channel.mention)))
            return

        await guild.change_voice_state(channel=channel, self_mute=True, self_deaf=True)
        await ctx.send(view=design.success(
            t("staff.dev.join.title", locale=ctx.locale),
            t("staff.dev.join.description", locale=ctx.locale, channel=channel.mention)))
