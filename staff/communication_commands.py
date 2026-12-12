"""
Communication Commands (com. prefix)
Commands for communication staff (Manager, Supervisor_Com, Communication)
"""

import discord
from discord.ext import commands
from typing import Optional
import logging
from datetime import datetime, timezone

from utils.staff_permissions import staff_permissions, CommandType
from database import db
from config import COLORS
from utils.components_v2 import create_error_message, create_info_message
from utils.emojis import EMOJIS
from utils.staff_logger import staff_logger
from staff.base import StaffCommandsCog
from staff.framework.routing import Route, claims_message, staff_content

logger = logging.getLogger('moddy.communication_commands')


class CommunicationCommands(StaffCommandsCog):
    """Communication commands (com. prefix)"""

    # Read by staff.framework.routing.command_exists (Shades routing).
    LEGACY_COMMAND_TYPE = CommandType.COMMUNICATION
    LEGACY_COMMANDS = frozenset({"help"})

    def __init__(self, bot):
        super().__init__(bot)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        """Listen for communication commands with new syntax"""
        # Ignore bots
        if message.author.bot:
            return

        # Check if staff permissions system is ready
        if not staff_permissions or not db:
            return

        # Parse command
        parsed = staff_permissions.parse_staff_command(staff_content(self.bot, message))
        if not parsed:
            return

        command_type, command_name, args = parsed

        # Only handle communication commands in this cog
        if command_type != CommandType.COMMUNICATION:
            return

        # Shades routing (PLAN §4.1 bis): a non-staff author's message goes to
        # the shade when it listens here; otherwise nothing changes.
        if await claims_message(self.bot, message) is Route.SHADE:
            return

        # Tracked before anything is sent, so a command deleted mid-run takes
        # its replies — including the ones still to come — with it.
        self.begin_command(message)

        # Check permissions
        allowed, reason = await staff_permissions.check_command_permission(
            message.author.id, command_type, command_name
        )

        if not allowed:
            view = create_error_message("Permission Denied", reason)
            await self.reply_with_tracking(message, view)
            return

        # Route to appropriate command
        if command_name == "help":
            await self.handle_help_command(message, args)
        else:
            view = create_error_message(
                "Unknown Command",
                f"Communication command `{command_name}` not found.\n\nCommunication commands are in development."
            )
            await self.reply_with_tracking(message, view)

    async def handle_help_command(self, message: discord.Message, args: str):
        """
        Handle com.help command - Show available communication commands
        Usage: <@&1386452009678278818> com.help
        """
        # Log the command
        if staff_logger:
            await staff_logger.log_command("com", "help", message.author)

        view = create_info_message(
            "Communication Commands",
            "Communication command system is in development.\n\nAvailable commands will be added soon.",
            footer=f"Requested by {message.author}"
        )

        await self.reply_with_tracking(message, view)


async def setup(bot):
    await bot.add_cog(CommunicationCommands(bot))
