"""Messages and buttons of a conversation with Brocoli in DMs: plain text, as in the
modmail. Only a confirmation is a card (``utils/brocoli_views.py``).

The conversation itself is ``services/brocoli_dm_service.py``. A DM belongs to
one person, so the buttons carry no owner; what they need besides
``interaction.user`` (the server) is in the ``custom_id``.
"""

from __future__ import annotations

import re

import discord
from discord import ui

from cogs.error_handler import BaseView
from utils.emojis import DONE, SUPPORT, WARNING
from utils.i18n import i18n, t
from utils.support_request_views import _guarded, open_config_help_form, shorten


class BrocoliTeamButton(
    ui.DynamicItem[ui.Button],
    template=r"moddy:brocoli:dm:team:(?P<guild>\d+)",
):
    """Leave the assistant for a person: the form sent to the team."""

    def __init__(self, guild_id: int, *, locale: str = "en-US"):
        super().__init__(ui.Button(
            label=shorten(t("brocoli.dm.buttons.team", locale=locale)),
            style=discord.ButtonStyle.secondary,
            emoji=discord.PartialEmoji.from_str(SUPPORT),
            custom_id=f"moddy:brocoli:dm:team:{guild_id}",
        ))
        self.guild_id = guild_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(int(match["guild"]))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        await open_config_help_form(interaction, self.guild_id)


class BrocoliEndButton(
    ui.DynamicItem[ui.Button],
    template=r"moddy:brocoli:dm:end",
):
    """End the conversation: Brocoli stops reading this DM."""

    def __init__(self, *, locale: str = "en-US"):
        super().__init__(ui.Button(
            label=shorten(t("brocoli.dm.buttons.end", locale=locale)),
            style=discord.ButtonStyle.secondary,
            custom_id="moddy:brocoli:dm:end",
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls()

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        locale = i18n.get_user_locale(interaction)
        service = getattr(interaction.client, "brocoli_dm", None)
        # Not recorded = Brocoli would still answer: never say it is over.
        ended = service is not None and await service.end(interaction.user.id)
        await interaction.followup.send(
            view=ended_message(locale) if ended else problem("unavailable", locale))


def _text(content: str, *buttons: ui.Item) -> BaseView:
    """An ordinary message, without a frame, as in the modmail."""
    view = BaseView()
    view.add_item(ui.TextDisplay(content))
    if buttons:
        view.add_item(ui.ActionRow(*buttons))
    return view


def opening_message(server: str, guild_id: int, locale: str = "en-US") -> BaseView:
    """What the person reads when the conversation starts: the only message with
    its two buttons."""
    body = t("brocoli.dm.opening.body", locale=locale,
             server=discord.utils.escape_markdown(server))
    return _text(f"{body}\n-# {t('brocoli.dm.opening.footer', locale=locale)}",
                 BrocoliTeamButton(guild_id, locale=locale),
                 BrocoliEndButton(locale=locale))


def ended_message(locale: str = "en-US") -> BaseView:
    return _text(f"{DONE} {t('brocoli.dm.ended', locale=locale)}")


#: Problems a new message does not solve: the team is offered.
_BLOCKING = {"unavailable", "quota", "forbidden"}


def problem(kind: str, locale: str, guild_id: int = 0) -> BaseView:
    """One line saying what went wrong. ``kind`` may be a ``BrocoliError.code``."""
    if kind not in _BLOCKING | {"busy", "expired", "text_only"}:
        kind = "unavailable"
    key = "brocoli.dm.text_only" if kind == "text_only" \
        else f"brocoli.notice.{kind}.description"
    buttons = [BrocoliTeamButton(guild_id, locale=locale)] \
        if guild_id and kind in _BLOCKING else []
    return _text(f"{WARNING} {t(key, locale=locale)}", *buttons)


class BrocoliDMPersistence(BaseView):
    """Marker view: registers the buttons of the DM conversation at startup."""

    __persistent__ = True

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(BrocoliTeamButton, BrocoliEndButton)
