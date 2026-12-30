"""
Emoji command for Moddy
Displays information about a Discord emoji with Components V2
"""

import discord
from config import COLORS
from discord import app_commands, ui
from cogs.error_handler import BaseView
from utils.errors import NotFound, NotYours
from discord.ext import commands
from typing import Optional
import re
from datetime import datetime

from utils.incognito import add_incognito_option, get_incognito_setting
from utils.i18n import i18n
from utils.emojis import DONE, UNDONE, EMOJI as EMOJI_ICON

HELP_CATEGORY = "lookup"


class EmojiView(BaseView):
    """View to display emoji information using Components V2"""

    def __init__(self, emoji_data: dict, locale: str, bot=None):
        super().__init__()  # timeout=None — no interactive children, nothing to expire
        self.bot = bot
        self.emoji_data = emoji_data
        self.locale = locale

        # Build the view
        self.build_view()

    def build_view(self):
        """Builds the Components V2 view"""
        # Clear existing items
        self.clear_items()

        # Create main container
        container = ui.Container(accent_colour=COLORS["primary"])

        # Get emoji info
        emoji_id = self.emoji_data.get("id")
        emoji_name = self.emoji_data.get("name", "Unknown")
        is_animated = self.emoji_data.get("animated", False)
        created_at = self.emoji_data.get("created_at")

        # Build emoji URL with proper extension
        extension = "gif" if is_animated else "png"
        emoji_url = f"https://cdn.discordapp.com/emojis/{emoji_id}.{extension}"
        emoji_url_display = f"{emoji_url}?size=256"

        # Add title with emoji icon
        container.add_item(ui.TextDisplay(f"### {EMOJI_ICON} {i18n.get('commands.emoji.view.title', locale=self.locale, name=emoji_name)}"))

        # Add MediaGallery with emoji image (256px)
        container.add_item(
            ui.MediaGallery(
                discord.MediaGalleryItem(media=emoji_url_display)
            )
        )

        # Add emoji information
        name_label = i18n.get("commands.emoji.view.name", locale=self.locale)
        id_label = i18n.get("commands.emoji.view.id", locale=self.locale)
        created_label = i18n.get("commands.emoji.view.created", locale=self.locale)
        animated_label = i18n.get("commands.emoji.view.animated", locale=self.locale)

        # Format animated status with emojis
        animated_status = DONE if is_animated else UNDONE

        # Build info text
        info_text = f"**{name_label}:** `{emoji_name}`\n"
        info_text += f"**{id_label}:** `{emoji_id}`\n"
        info_text += f"**{created_label}:** <t:{created_at}:R>\n"
        info_text += f"**{animated_label}:** {animated_status}"

        container.add_item(ui.TextDisplay(info_text))

        # Add download links with different sizes
        container.add_item(
            ui.TextDisplay(f"**{i18n.get('commands.banner.view.download', locale=self.locale)}** [128]({emoji_url}?size=128) • [256]({emoji_url}?size=256) • [512]({emoji_url}?size=512) • [1024]({emoji_url}?size=1024)")
        )

        # Add container to view
        self.add_item(container)


class EmojiNavigationView(BaseView):
    """View to display multiple emojis with navigation using Components V2"""

    def __init__(self, emoji_list: list, locale: str, bot, author: discord.User):
        super().__init__(timeout=180)
        self.bot = bot
        self.emoji_list = emoji_list
        self.locale = locale
        self.author = author
        self.current_index = 0

        # Build the view
        self.build_view()

    def build_view(self):
        """Builds the Components V2 view with navigation"""
        # Clear existing items
        self.clear_items()

        # Get current emoji data
        emoji_data = self.emoji_list[self.current_index]

        # Create main container
        container = ui.Container(accent_colour=COLORS["primary"])

        # Get emoji info
        emoji_id = emoji_data.get("id")
        emoji_name = emoji_data.get("name", "Unknown")
        is_animated = emoji_data.get("animated", False)
        created_at = emoji_data.get("created_at")

        # Build emoji URL with proper extension
        extension = "gif" if is_animated else "png"
        emoji_url = f"https://cdn.discordapp.com/emojis/{emoji_id}.{extension}"
        emoji_url_display = f"{emoji_url}?size=256"

        # Add title with emoji icon
        title_text = i18n.get('commands.emoji.view.title', locale=self.locale, name=emoji_name)
        if len(self.emoji_list) > 1:
            # Add navigation info to title
            title_text = f"### {EMOJI_ICON} {title_text}\n-# {i18n.get('commands.emoji.context_menu.navigation', locale=self.locale, current=self.current_index + 1, total=len(self.emoji_list))}"
        else:
            title_text = f"### {EMOJI_ICON} {title_text}"

        container.add_item(ui.TextDisplay(title_text))

        # Add MediaGallery with emoji image (256px)
        container.add_item(
            ui.MediaGallery(
                discord.MediaGalleryItem(media=emoji_url_display)
            )
        )

        # Add emoji information
        name_label = i18n.get("commands.emoji.view.name", locale=self.locale)
        id_label = i18n.get("commands.emoji.view.id", locale=self.locale)
        created_label = i18n.get("commands.emoji.view.created", locale=self.locale)
        animated_label = i18n.get("commands.emoji.view.animated", locale=self.locale)

        # Format animated status with emojis
        animated_status = DONE if is_animated else UNDONE

        # Build info text
        info_text = f"**{name_label}:** `{emoji_name}`\n"
        info_text += f"**{id_label}:** `{emoji_id}`\n"
        info_text += f"**{created_label}:** <t:{created_at}:R>\n"
        info_text += f"**{animated_label}:** {animated_status}"

        container.add_item(ui.TextDisplay(info_text))

        # Add download links with different sizes
        container.add_item(
            ui.TextDisplay(f"**{i18n.get('commands.banner.view.download', locale=self.locale)}** [128]({emoji_url}?size=128) • [256]({emoji_url}?size=256) • [512]({emoji_url}?size=512) • [1024]({emoji_url}?size=1024)")
        )

        # Add navigation buttons if there are multiple emojis
        if len(self.emoji_list) > 1:
            nav_row = ui.ActionRow()

            # Previous button
            prev_btn = ui.Button(
                emoji=discord.PartialEmoji.from_str("<:back:1519795556665397431>"),
                style=discord.ButtonStyle.secondary,
                disabled=(self.current_index == 0),
                custom_id="prev_emoji_btn"
            )
            prev_btn.callback = self.prev_callback
            nav_row.add_item(prev_btn)

            # Page indicator button (disabled, just for display)
            page_btn = ui.Button(
                label=f"{self.current_index + 1}/{len(self.emoji_list)}",
                style=discord.ButtonStyle.secondary,
                disabled=True,
                custom_id="page_info"
            )
            nav_row.add_item(page_btn)

            # Next button
            next_btn = ui.Button(
                emoji=discord.PartialEmoji.from_str("<:next:1519791619526754354>"),
                style=discord.ButtonStyle.secondary,
                disabled=(self.current_index == len(self.emoji_list) - 1),
                custom_id="next_emoji_btn"
            )
            next_btn.callback = self.next_callback
            nav_row.add_item(next_btn)

            container.add_item(nav_row)

        # Add container to view
        self.add_item(container)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """Ensures only the author can use the navigation"""
        if interaction.user != self.author:
            raise NotYours()
        return True

    async def prev_callback(self, interaction: discord.Interaction):
        """Navigate to previous emoji"""
        if self.current_index > 0:
            self.current_index -= 1
            self.build_view()
            await interaction.response.edit_message(view=self)

    async def next_callback(self, interaction: discord.Interaction):
        """Navigate to next emoji"""
        if self.current_index < len(self.emoji_list) - 1:
            self.current_index += 1
            self.build_view()
            await interaction.response.edit_message(view=self)


class Emoji(commands.Cog):
    """Emoji command system"""

    def __init__(self, bot):
        self.bot = bot

        # Create and add context menu command
        self.emoji_context_menu = app_commands.ContextMenu(
            name="Get Emojis",
            callback=self.emoji_context_menu_callback
        )
        self.bot.tree.add_command(self.emoji_context_menu)

    @staticmethod
    def extract_emoji_info(emoji_str: str) -> Optional[tuple[str, str, bool]]:
        """
        Extracts emoji ID, name, and whether it's animated from emoji string

        Returns:
            tuple[emoji_id, emoji_name, is_animated_format] or None if invalid
        """
        # Match custom Discord emoji format: <:name:id> or <a:name:id>
        pattern = r'<(a)?:([^:]+):(\d+)>'
        match = re.match(pattern, emoji_str)

        if match:
            is_animated_format = bool(match.group(1))  # 'a' prefix for animated
            emoji_name = match.group(2)
            emoji_id = match.group(3)
            return emoji_id, emoji_name, is_animated_format

        return None

    @staticmethod
    def extract_all_emojis(text: str) -> list[tuple[str, str, bool]]:
        """
        Extracts all custom Discord emojis from a text string

        Returns:
            list of tuples (emoji_id, emoji_name, is_animated_format)
        """
        # Match all custom Discord emoji formats: <:name:id> or <a:name:id>
        pattern = r'<(a)?:([^:]+):(\d+)>'
        matches = re.finditer(pattern, text)

        emojis = []
        for match in matches:
            is_animated_format = bool(match.group(1))  # 'a' prefix for animated
            emoji_name = match.group(2)
            emoji_id = match.group(3)
            emojis.append((emoji_id, emoji_name, is_animated_format))

        return emojis

    @staticmethod
    def snowflake_to_timestamp(snowflake_id: str) -> int:
        """
        Converts a Discord snowflake ID to Unix timestamp

        Returns:
            Unix timestamp in seconds
        """
        # Discord epoch (first second of 2015)
        DISCORD_EPOCH = 1420070400000

        # Extract timestamp from snowflake
        timestamp_ms = (int(snowflake_id) >> 22) + DISCORD_EPOCH

        # Convert to seconds
        return int(timestamp_ms / 1000)

    async def emoji_context_menu_callback(self, interaction: discord.Interaction, message: discord.Message):
        """Context menu command callback to extract and display emojis from a message"""
        # Get the user's locale
        locale = i18n.get_user_locale(interaction)

        # Extract all emojis from the message
        emoji_list = self.extract_all_emojis(message.content)

        # Check if any emojis were found
        if not emoji_list:
            raise NotFound(description=i18n.get("commands.emoji.context_menu.no_emojis", locale=locale))

        # Send loading message
        loading_msg = i18n.get("commands.emoji.context_menu.loading", locale=locale, count=len(emoji_list))
        await interaction.response.send_message(loading_msg, ephemeral=True)

        # Process all emojis
        emoji_data_list = []
        for emoji_id, emoji_name, is_animated_format in emoji_list:
            # Get creation timestamp from snowflake
            created_timestamp = self.snowflake_to_timestamp(emoji_id)

            # Build emoji data — the "a:" prefix in the emoji's raw format
            # already reflects its real animation state (Discord encodes it
            # correctly when the message was written), so trust it directly
            # instead of probing the CDN.
            emoji_data = {
                "id": emoji_id,
                "name": emoji_name,
                "animated": is_animated_format,
                "created_at": created_timestamp
            }
            emoji_data_list.append(emoji_data)

        # Create the navigation view with all emojis
        view = EmojiNavigationView(emoji_data_list, locale, self.bot, interaction.user)

        # Send response with Components V2
        await interaction.edit_original_response(
            content=None,
            view=view
        )

    @app_commands.command(
        name="emoji",
        description="Display information about a Discord emoji"
    )
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.describe(
        emoji="The emoji to lookup",
        incognito="Make response visible only to you"
    )
    @add_incognito_option()
    async def emoji_command(
        self,
        interaction: discord.Interaction,
        emoji: str,
        incognito: Optional[bool] = None
    ):
        """Display information about a Discord emoji"""
        # Get the ephemeral mode
        ephemeral = get_incognito_setting(interaction)

        # Get the user's locale
        locale = i18n.get_user_locale(interaction)

        # Send loading message
        loading_msg = i18n.get("commands.emoji.loading", locale=locale)
        await interaction.response.send_message(loading_msg, ephemeral=ephemeral)

        # Try to extract emoji info
        emoji_info = self.extract_emoji_info(emoji)

        if not emoji_info:
            # Check if it's a default Unicode emoji (no custom format)
            # Unicode emojis don't have the <:name:id> format
            error_msg = i18n.get("commands.emoji.errors.default_emoji", locale=locale, emoji=emoji[:100])
            await interaction.edit_original_response(content=error_msg)
            return

        emoji_id, emoji_name, is_animated_format = emoji_info

        # Get creation timestamp from snowflake
        created_timestamp = self.snowflake_to_timestamp(emoji_id)

        # Build emoji data — trust the "a:" prefix from the raw emoji format,
        # which already reflects the emoji's real animation state.
        emoji_data = {
            "id": emoji_id,
            "name": emoji_name,
            "animated": is_animated_format,
            "created_at": created_timestamp
        }

        # Create the view with emoji data
        view = EmojiView(emoji_data, locale, self.bot)

        # Send response with Components V2
        await interaction.edit_original_response(
            content=None,
            view=view
        )

    async def cog_unload(self):
        """Remove context menu when cog is unloaded"""
        self.bot.tree.remove_command(self.emoji_context_menu.name, type=self.emoji_context_menu.type)


async def setup(bot):
    await bot.add_cog(Emoji(bot))
