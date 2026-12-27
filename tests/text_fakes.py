"""A bot made of the real cogs, and messages typed to it (text commands)."""

from __future__ import annotations

import asyncio
import importlib
import itertools
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
from discord.ext import commands

from actions.adapters.text.dispatcher import TextCommands
from utils.prefix import CUSTOM, DISABLED, TextSetting
from moddy.app_commands import CommandTree

GUILD, OWNER, BOT = 700000000000000001, 700000000000000002, 700000000000000003
_ids = itertools.count(800000000000000000)

#: Every cog file that declares slash commands.
COGS = sorted(f"cogs.{p.stem}" for p in Path("cogs").glob("*.py")
              if "app_commands" in p.read_text() and p.stem not in (
                  "error_handler", "blacklist_check", "__init__"))


class FakeModules:
    def __init__(self, active=()):
        self.active = set(active)
        self.hosts = {}

    def command_hosts(self, module_id):
        return self.hosts.get(module_id, set())

    async def get_module_instance(self, guild_id, module_id):
        return SimpleNamespace(enabled=module_id in self.active)


class FakeBot(commands.Bot):
    """discord.py's bot with the real tree, never connected."""

    def __init__(self, *, active=(), prefix="!"):
        super().__init__(command_prefix=self.get_prefix, intents=discord.Intents.none(),
                         help_command=None, tree_cls=CommandTree)
        self._connection.user = SimpleNamespace(id=BOT, bot=True)
        self._connection.application_id = 42
        self.db, self.gateway = None, None
        self.module_slash_commands = {}
        self.staff_guild_commands = []
        self.module_manager = FakeModules(active)
        self.prefix = prefix
        self.disabled = False
        self.errors, self.events = [], []
        self.guild = None
        self.text_commands = TextCommands(self)
        self.text_commands.rules._fetch = AsyncMock(return_value={})
        self.tree.interaction_check = AsyncMock(return_value=True)

    async def get_prefix(self, message):
        return [self.prefix, f"<@{BOT}> ", f"<@!{BOT}> "]

    async def guild_prefix(self, guild_id):
        return self.prefix

    async def text_setting(self, guild_id):
        return TextSetting(DISABLED) if self.disabled else TextSetting(CUSTOM, self.prefix)

    async def on_app_command_error(self, interaction, error):
        from utils.errors import to_expected_error
        from utils.i18n import i18n
        self.errors.append(error)
        expected = to_expected_error(error)
        if expected is not None:
            await interaction.followup.send(view=expected.render(i18n.get_user_locale(interaction)), ephemeral=True)

    def register_module_commands(self, module_id, listed):
        for command in listed:
            self.tree.remove_command(command.name)
        self.module_slash_commands[module_id] = list(listed)

    def dispatch(self, event, *args, **kwargs):
        self.events.append((event, args))

    def get_guild(self, guild_id):
        return self.guild if self.guild and guild_id == GUILD else None



async def load(bot, *names):
    """Load the command declarations of cog files, without their background jobs."""
    for name in names:
        module = importlib.import_module(name)
        for value in list(vars(module).values()):
            if isinstance(value, type) and issubclass(value, commands.Cog) \
                    and value.__module__ == name and (
                        value.__cog_app_commands__ or value.__cog_is_app_commands_group__):
                cog = value.__new__(value)
                cog.bot = bot
                for command in cog.get_app_commands():
                    if cog.app_command is None:
                        bot.tree.add_command(command)
                bot._BotBase__cogs[value.__name__] = cog
    if "cogs.tickets" in names:
        from cogs.tickets import ticket_group
        bot.module_slash_commands["tickets"] = [ticket_group]
    if "cogs.levels" in names:
        from cogs import leaderboard, levels
        bot.module_slash_commands["levels"] = [
            levels.level_command, levels.levels_group, leaderboard.leaderboard_command]
    if "cogs.economy" in names:
        from cogs import economy, leaderboard
        bot.module_slash_commands["economy"] = [
            economy.balance_command, economy.daily_command, economy.shop_command,
            economy.economy_group, economy.staff_group, leaderboard.leaderboard_command]
    if "cogs.altguard" in names:
        altguard = bot.get_cog("AltGuard")
        command = next(c for c in altguard.get_app_commands() if c.name == "altguard")
        bot.register_module_commands("altguard", [command])
    return bot


def make_member(guild, user_id=None, *, position=1, permissions=None, name="alice"):
    member = MagicMock(spec=discord.Member)
    member.id = user_id or next(_ids)
    member.guild, member.name, member.bot = guild, name, False
    member.display_name = member.global_name = name
    member.mention = f"<@{member.id}>"
    member.top_role = position
    member.roles = []
    member.guild_permissions = permissions or discord.Permissions(
        send_messages=True, view_channel=True, use_application_commands=True)
    member.timeout, member.kick = AsyncMock(), AsyncMock()
    guild.members[member.id] = member
    return member


def make_guild(bot):
    guild = MagicMock(spec=discord.Guild)
    guild.id, guild.owner_id, guild.name = GUILD, OWNER, "Test"
    guild.members, guild.channels = {}, {}
    guild.filesize_limit = 10_000_000
    guild.get_member = guild.members.get
    guild.fetch_member = AsyncMock(side_effect=discord.NotFound(
        MagicMock(status=404, reason="x"), "unknown"))
    guild.get_channel_or_thread = guild.channels.get
    guild.get_role = {}.get
    guild.ban = AsyncMock()
    guild.me = make_member(guild, BOT, position=50, permissions=discord.Permissions.all())
    bot.guild = guild
    return guild


def make_channel(guild, *, visible=True, denied=()):
    channel = MagicMock(spec=discord.TextChannel)
    channel.id, channel.guild = next(_ids), guild
    channel.type = discord.ChannelType.text
    channel.mention = f"<#{channel.id}>"

    def permissions_for(member):
        value = discord.Permissions(member.guild_permissions.value)
        if value.administrator:
            return discord.Permissions.all()
        value.update(view_channel=visible, **{name: False for name in denied})
        return value

    channel.permissions_for = permissions_for
    channel.typing = AsyncMock()
    channel.sent = []
    channel.messages = {}

    async def send(**kwargs):
        sent = MagicMock(spec=discord.Message, id=next(_ids), kwargs=kwargs)
        sent.edit = AsyncMock(return_value=sent)
        channel.sent.append(sent)
        return sent

    async def fetch_message(message_id):
        if message_id not in channel.messages:
            raise discord.NotFound(MagicMock(status=404, reason="x"), "unknown")
        return channel.messages[message_id]

    channel.send, channel.fetch_message = send, fetch_message
    guild.channels[channel.id] = channel
    return channel


def make_message(author, channel, content, *, attachments=(), replied=None):
    message = MagicMock(spec=discord.Message)
    message.id, message.content = next(_ids), content
    message.author, message.channel = author, channel
    message.guild = channel.guild
    message.type, message.webhook_id = discord.MessageType.default, None
    message.created_at = datetime.now(timezone.utc)
    message.attachments = list(attachments)
    message.reference = (SimpleNamespace(message_id=replied.id, resolved=replied, cached_message=None,
                                         channel_id=channel.id) if replied else None)
    message.to_reference = lambda **kw: ("reference", message.id)
    message.delete = AsyncMock()
    channel.messages[message.id] = message
    return message


def make_click(bot, member, channel):
    """The click on an "Open" button."""
    click = MagicMock(spec=discord.Interaction)
    click.client, click.user, click.channel = bot, member, channel
    click.guild, click.guild_id, click.channel_id = channel.guild, channel.guild.id, channel.id
    click.type = discord.InteractionType.component
    click.message, click.extras, click.locale = MagicMock(), {}, "en-US"
    click.data = {}
    click.permissions = channel.permissions_for(member)
    click.app_permissions = channel.permissions_for(channel.guild.me)
    done = []
    click.response.is_done = lambda: bool(done)
    for name in ("send_message", "send_modal", "defer"):
        setattr(click.response, name, AsyncMock(side_effect=lambda *a, **k: done.append(1)))
    click.followup.send = AsyncMock()
    click.edit_original_response = AsyncMock()
    return click


def texts(view) -> str:
    """Every text of a Components V2 view."""
    return "\n".join(c.content for c in view.walk_children()
                     if isinstance(c, discord.ui.TextDisplay))


def run(coroutine):
    return asyncio.run(coroutine)
