"""The "Open" button of a typed command whose answer needs an interaction."""

from __future__ import annotations

import re

import discord
from discord import ui

from cogs.error_handler import BaseView, report_component_error
from utils.emojis import COMMANDS
from utils.errors import NotYours
from utils.i18n import i18n, t


class OpenCommandButton(ui.DynamicItem[ui.Button],
                        template=r"moddy:text:open:(?P<user>\d+):(?P<message>\d+)"):
    """Runs the author's line again, with the click as its interaction.

    The line is read again from the message: permissions, module state and
    arguments are all checked on the click, nothing is trusted from the button
    but who may use it and where the line is.
    """

    def __init__(self, user_id: int, message_id: int, *, locale: str = "en-US"):
        super().__init__(ui.Button(
            label=t("text_commands.open.button", locale=locale)[:80],
            style=discord.ButtonStyle.primary,
            custom_id=f"moddy:text:open:{user_id}:{message_id}",
        ))
        self.user_id, self.message_id = int(user_id), int(message_id)

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button,
                             match: re.Match):
        return cls(int(match["user"]), int(match["message"]),
                   locale=i18n.get_user_locale(interaction))

    async def callback(self, interaction: discord.Interaction):
        try:
            if interaction.user.id != self.user_id:
                raise NotYours()
            await interaction.client.text_commands.resume(interaction, self.message_id)
        except Exception as exc:  # noqa: BLE001 - no live view to route it
            await report_component_error(interaction, exc, type(self).__name__)


class OpenCommandView(BaseView):
    """Card posted when a form or a private answer waits for a click."""

    __persistent__ = True

    def __init__(self, name: str = "", user_id: int = 0, message_id: int = 0, *,
                 private: bool = False, locale: str = "en-US"):
        super().__init__(timeout=None)
        key = "private" if private else "form"
        container = ui.Container()
        container.add_item(ui.TextDisplay(
            f"### {COMMANDS} {name}\n{t(f'text_commands.open.{key}', locale=locale)}"))
        container.add_item(ui.ActionRow(OpenCommandButton(user_id, message_id, locale=locale)))
        self.add_item(container)

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(OpenCommandButton)
