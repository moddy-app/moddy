"""The "Quote as image" message menu.

The answer is the GIF alone, drawn by ``core/tools/quote_image.py``.
See docs/features/QUOTE_IMAGE.md.
"""

from __future__ import annotations

import asyncio
import io
import logging
from typing import Dict, List, Optional

import discord
from discord import app_commands
from discord.ext import commands

from core.tools import quote_image, quote_text
from utils.errors import InvalidInput
from utils.guild_language import guild_locale
from utils.i18n import i18n
from utils.incognito import resolve_default_incognito

logger = logging.getLogger("moddy.cogs.quote")

_MAX_EMOJIS = 40


class Quote(commands.Cog):

    def __init__(self, bot):
        self.bot = bot
        self.menu = app_commands.ContextMenu(
            name="Quote as image",
            callback=self.quote,
            allowed_installs=app_commands.AppInstallationType(guild=True, user=True),
            allowed_contexts=app_commands.AppCommandContext(
                guild=True, dm_channel=True, private_channel=True
            ),
        )
        self.bot.tree.add_command(self.menu)

    async def cog_unload(self):
        self.bot.tree.remove_command(self.menu.name, type=self.menu.type)

    @app_commands.checks.cooldown(5, 60.0, key=lambda interaction: interaction.user.id)
    async def quote(self, interaction: discord.Interaction, message: discord.Message):
        content = self._content(interaction, message)
        if not content:
            raise InvalidInput(key="quote_empty")

        # Public by default (a quote is made to be seen), unless the member asked
        # for private answers in /preferences.
        private = await resolve_default_incognito(self.bot, interaction.user.id, False)
        await interaction.response.defer(ephemeral=private, thinking=True)

        locale = i18n.get_user_locale(interaction)
        guild = interaction.guild if interaction.is_guild_integration() else None
        date_locale = await guild_locale(self.bot, guild) if guild else locale

        avatar, emojis = await asyncio.gather(
            self._avatar(message.author),
            self._emojis(quote_image.emoji_urls(content)),
        )
        quote = quote_image.Quote(
            content=content,
            display_name=message.author.display_name,
            username=message.author.name,
            date=message.created_at.strftime(
                "%m/%d/%Y" if date_locale == "en-US" else "%d/%m/%Y"),
            guild_name=getattr(guild, "name", None) or "",
            avatar=avatar,
            emojis=emojis,
        )
        try:
            gif = await asyncio.to_thread(
                lambda: quote_image.animate(quote_image.render(quote)))
        except quote_image.UnsupportedText:
            raise InvalidInput(key="quote_unsupported") from None

        await interaction.followup.send(
            file=discord.File(io.BytesIO(gif), "quote.gif",
                              spoiler=quote_text.has_spoiler(message.content)),
            ephemeral=private, allowed_mentions=discord.AllowedMentions.none())

    @staticmethod
    def _content(interaction: discord.Interaction, message: discord.Message) -> str:
        guild = interaction.guild

        def user(user_id: int) -> Optional[str]:
            found = next((u for u in message.mentions if u.id == user_id), None)
            if found is None and guild is not None:
                found = guild.get_member(user_id)
            return found.display_name if found else None

        def role(role_id: int) -> Optional[str]:
            found = guild.get_role(role_id) if guild is not None else None
            return found.name if found else None

        def channel(channel_id: int) -> Optional[str]:
            found = guild.get_channel_or_thread(channel_id) if guild is not None else None
            if found is None:
                return None
            try:
                # A channel hidden from who quotes keeps its name to itself.
                visible = found.permissions_for(interaction.user).view_channel
            except (discord.ClientException, AttributeError):
                return None
            return found.name if visible else None

        return quote_text.clean_content(message.content, user=user, role=role,
                                        channel=channel)

    async def _avatar(self, author) -> Optional[bytes]:
        try:
            return await author.display_avatar.replace(size=512, static_format="png").read()
        except discord.DiscordException:
            logger.debug("No avatar for a quote", exc_info=True)
            return None

    async def _emojis(self, urls: List[str]) -> Dict[str, bytes]:
        async def one(url: str):
            try:
                if url.startswith("https://cdn.discordapp.com/"):
                    return url, await self.bot.http.get_from_cdn(url)
                response = await self.bot.public_api.request(
                    "GET", url, timeout=5.0, max_bytes=200_000)
                return url, response.body
            except Exception:  # noqa: BLE001 - the quote is drawn without it
                logger.debug("Quote emoji not downloaded: %s", url, exc_info=True)
                return url, None

        found = await asyncio.gather(*(one(url) for url in urls[:_MAX_EMOJIS]))
        return {url: data for url, data in found if data}


async def setup(bot):
    await bot.add_cog(Quote(bot))
