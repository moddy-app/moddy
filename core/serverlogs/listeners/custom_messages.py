"""Custom messages (``/message`` and the dashboard): posted, edited.

Written by Moddy itself (``services/custom_message_service.py``): a gateway
event would only say that the bot wrote, not who asked it to.
"""

from __future__ import annotations

import discord

from core.serverlogs.renderer import escape, fmt_channel, fmt_user, truncate


async def write(service, guild: discord.Guild, event: str, member, channel,
                message_id: int, content: str) -> None:
    entry = await service.open(guild, event, channel=channel, actor=member)
    if entry is None:
        return
    entry.line("channel", fmt_channel(channel))
    entry.line("message_id", f"`{message_id}`")
    entry.line("author", fmt_user(member))
    entry.line("message_link",
               f"https://discord.com/channels/{guild.id}/{channel.id}/{message_id}")
    entry.block("message", escape(truncate(content, 1500)))
    entry.actor(member)
    await service.submit(guild, entry)
