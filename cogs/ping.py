"""/ping: is Moddy up, and how fast does it answer."""

import math
import time
from typing import Optional

import discord

from cogs.error_handler import BaseView
from config import COLORS
from moddy import Cog, app_commands
from moddy.ui import ActionRow, Button, Container, Separator, TextDisplay
from utils import connection_icons
from utils.background import spawn
from utils.i18n import i18n, t
from utils.incognito import resolve_default_incognito

_P = "commands.ping"
SUPPORT_URL = "https://moddy.app/support"
STATUS_URL = "https://moddy.app/status"

#: Up to these delays (ms), the connection is "good", then "fair"; slower is "poor".
GATEWAY_LIMITS = (150, 300)
RESPONSE_LIMITS = (500, 1500)   # a whole request to Discord and back: always longer


def _rank(delay: Optional[int], limits: tuple) -> int:
    return 0 if delay is None else sum(delay > limit for limit in limits)


def connection_level(gateway: Optional[int], response: Optional[int]) -> str:
    """``good``, ``fair`` or ``poor``: the worse of the two delays decides."""
    return ("good", "fair", "poor")[max(_rank(gateway, GATEWAY_LIMITS), _rank(response, RESPONSE_LIMITS))]


def gateway_delay(bot) -> Optional[int]:
    """Milliseconds, or ``None`` before the first heartbeat (discord.py then says nan or inf)."""
    return round(bot.latency * 1000) if math.isfinite(bot.latency) else None


def build_ping_view(bot, locale: str, *, gateway: Optional[int], response: Optional[int] = None,
                    shard_id: int = 0) -> BaseView:
    """The answer; ``response`` is ``None`` while it is being measured."""
    def delay(value: Optional[int], unknown: str) -> str:
        return t(f"{_P}.{unknown}", locale=locale) if value is None else f"`{value} ms`"

    level = connection_level(gateway, response)
    container = Container(accent_colour=COLORS["primary"])
    container.add_item(TextDisplay(
        f"### {connection_icons.icon(level)} {t(f'{_P}.level.{level}', locale=locale)}\n"
        + t(f"{_P}.delays", locale=locale,
            response=delay(response, "measuring"), gateway=delay(gateway, "unknown"))))
    container.add_item(Separator())
    container.add_item(TextDisplay(t(
        f"{_P}.details", locale=locale,
        started=f"<t:{int(bot.launch_time.timestamp())}:R>",
        servers=len(bot.guilds), members=sum(guild.member_count or 0 for guild in bot.guilds),
        shard=f"{shard_id + 1}/{bot.shard_count or 1}", version=bot.version or "?")))

    links = ActionRow()
    for key, url in (("status", STATUS_URL), ("support", SUPPORT_URL)):
        links.add_item(Button(label=t(f"{_P}.buttons.{key}", locale=locale),
                              style=discord.ButtonStyle.link, url=url))
    view = BaseView()
    view.add_item(container)
    view.add_item(links)
    return view

HELP_CATEGORY = "general"


class PublicPing(Cog):
    """/ping, for everyone."""

    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        spawn(connection_icons.load(self.bot), name="connection-icons")

    @app_commands.global_command(
        name="ping",
        description="Check the bot's latency and status"
    )
    @app_commands.describe(
        incognito="Make response visible only to you"
    )
    async def ping_slash(self, interaction: discord.Interaction, incognito: Optional[bool] = None):
        if incognito is None:
            incognito = await resolve_default_incognito(self.bot, interaction.user.id)
        shown = dict(locale=i18n.get_user_locale(interaction), gateway=gateway_delay(self.bot),
                     shard_id=interaction.guild.shard_id if interaction.guild else 0)

        # The answer itself is what gets timed, then it is completed with the result.
        start = time.perf_counter()
        await interaction.response.send_message(view=build_ping_view(self.bot, **shown), ephemeral=incognito)
        response = round((time.perf_counter() - start) * 1000)
        await interaction.edit_original_response(view=build_ping_view(self.bot, response=response, **shown))


async def setup(bot):
    await bot.add_cog(PublicPing(bot))
