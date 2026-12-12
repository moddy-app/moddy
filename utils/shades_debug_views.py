"""Temporary team **Debug** button under the shade's messages
(``shades/debug_button.py``).

``moddy:shades:debug:<id>`` (``DynamicItem``): anyone sees it, only the Moddy
team can use it. The click re-checks the clicker (any staff role, or a
developer), re-reads the turn from Redis / ``shade_turns`` and answers
**privately** with a ``.md`` (readable) and a ``.json`` (complete).

Two carriers:

* :func:`carrier` — a plain ``ui.View`` on the shade's own message. The
  shade speaks in **plain text** (CLAUDE.md rule 1 exception), and a plain
  message cannot carry the Components V2 flag, so the button rides on a
  classic view. The button itself is persistent (registered at startup): the
  carrier never needs to survive anything (docs/guides/PERSISTENT_VIEWS.md,
  "Deliberate exclusions").
* :func:`no_answer_card` — a small Components V2 card when the shade was
  called and nothing was sent (gate, cooldown, filter, crash…).
"""

from __future__ import annotations

import io
import logging
import re
from datetime import datetime, timezone
from typing import Optional

import discord
from discord import ui

from cogs.error_handler import BaseView
from utils.components_v2 import create_error_message
from utils.emojis import BUG
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.shades.debug_views")


def _guarded(callback):
    async def wrapper(self, interaction: discord.Interaction):
        try:
            await callback(self, interaction)
        except Exception as exc:  # noqa: BLE001
            from cogs.error_handler import report_component_error
            await report_component_error(interaction, exc, self.__class__.__name__)
    return wrapper


async def is_team(bot, user_id: int) -> bool:
    """Any Moddy staff role, a developer or the super-admin."""
    from utils import staff_permissions as sp

    try:
        if getattr(bot, "is_developer", None) and bot.is_developer(user_id):
            return True
        manager = sp.staff_permissions
        if manager is None:
            return False
        if user_id == manager.SUPER_ADMIN_ID:
            return True
        return bool(await manager.get_user_roles(user_id))
    except Exception as exc:  # noqa: BLE001 - fail closed
        logger.debug("team check failed: %s", exc)
        return False


class DebugButton(ui.DynamicItem[ui.Button],
                  template=r"moddy:shades:debug:(?P<id>[0-9a-zA-Z]{6,40})"):
    def __init__(self, debug_id: str, *, locale: str = "en-US"):
        super().__init__(ui.Button(
            label=t("shades.debug.button", locale=locale)[:80],
            emoji=discord.PartialEmoji.from_str(BUG),
            style=discord.ButtonStyle.secondary,
            custom_id=f"moddy:shades:debug:{debug_id}"))
        self.debug_id = debug_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["id"])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        locale = i18n.get_user_locale(interaction)
        # Acknowledge first: the team check reads the database, and Discord
        # drops an interaction not answered within 3 s (10062).
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not await is_team(interaction.client, interaction.user.id):
            await interaction.followup.send(view=create_error_message(
                t("shades.debug.title", locale=locale),
                t("shades.debug.not_team", locale=locale)), ephemeral=True)
            return
        from services import shades_debug
        from shades import debug_export

        report, problems = await shades_debug.collect_turn(
            interaction.client, self.debug_id, interaction.user.id)
        if report is None:
            await interaction.followup.send(view=create_error_message(
                t("shades.debug.title", locale=locale),
                t("shades.debug.expired", locale=locale)), ephemeral=True)
            return
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        base = f"shades-turn-{self.debug_id[:12]}-{stamp}"
        md_name, json_name = f"{base}.md", f"{base}.json"
        files = [
            discord.File(io.BytesIO(debug_export.single_to_markdown(report).encode("utf-8")),
                         filename=md_name),
            discord.File(io.BytesIO(debug_export.to_json(report).encode("utf-8")),
                         filename=json_name),
        ]
        await interaction.followup.send(
            view=DebugResultCard(report, problems, (md_name, json_name), locale=locale),
            files=files, ephemeral=True)
        logger.info("Shades debug %s opened by %s", self.debug_id, interaction.user.id)


class DebugResultCard(BaseView):
    """The private answer the two files hang on (nothing interactive)."""

    def __init__(self, report: dict, problems=(), names=(), *, locale: str = "en-US"):
        super().__init__(timeout=None)
        container = ui.Container(accent_colour=discord.Colour(0x9B59B6))
        container.add_item(ui.TextDisplay(
            f"### {BUG} {t('shades.debug.title', locale=locale)}"))
        container.add_item(ui.TextDisplay(t(
            "shades.debug.body", locale=locale, outcome=f"`{report.get('outcome')}`",
            why=report.get("why") or "-", id=f"`{report.get('debug_id')}`")))
        if problems:
            container.add_item(ui.TextDisplay(t(
                "shades.debug.problems", locale=locale,
                items=", ".join(f"`{p}`" for p in problems))))
        for name in names:
            container.add_item(ui.File(f"attachment://{name}"))
        container.add_item(ui.TextDisplay(f"-# {t('shades.debug.footer', locale=locale)}"))
        self.add_item(container)


def carrier(debug_id: str, *, locale: str = "en-US") -> ui.View:
    """The Debug button under a plain-text shade message."""
    view = ui.View(timeout=None)
    view.add_item(DebugButton(debug_id, locale=locale))
    return view


def no_answer_card(debug_id: str, outcome: str, *, name: str = "Moddy",
                   locale: str = "en-US", until: Optional[int] = None) -> BaseView:
    """The shade was called and said nothing: say so, with the button.
    ``until``: epoch seconds the cause lasts (a block), shown as a Discord
    timestamp (each reader sees their own time)."""
    view = BaseView(timeout=None)
    container = ui.Container()
    text = "-# " + t("shades.debug.no_answer", locale=locale, name=name,
                     outcome=f"`{outcome}`")
    if until:
        text += "\n-# " + t("shades.debug.until", locale=locale, when=f"<t:{int(until)}:t>",
                            relative=f"<t:{int(until)}:R>")
    container.add_item(ui.TextDisplay(text))
    row = ui.ActionRow()
    row.add_item(DebugButton(debug_id, locale=locale))
    container.add_item(row)
    view.add_item(container)
    return view


def _display_name(guild, fallback: str) -> str:
    """What the members see: the bot's nickname here (Noddy), else the shade's name."""
    me = getattr(guild, "me", None)
    name = getattr(me, "display_name", None)
    return name if isinstance(name, str) and name else fallback


async def post_no_answer(bot, channel, *, debug_id: str, outcome: str, reply_to: int,
                         name: str = "Moddy", locale: Optional[str] = None,
                         until: Optional[int] = None) -> bool:
    """Post :func:`no_answer_card` as a reply; never raises. ``locale``: the
    conversation's language when known, else the server's."""
    if channel is None:
        return False
    try:
        from utils.bot_permissions import channel_missing
        from utils.guild_language import guild_locale

        guild = getattr(channel, "guild", None)
        me = getattr(guild, "me", None)
        if channel_missing(channel, me, ["send_messages"]):
            return False
        if not locale:
            try:
                locale = await guild_locale(bot, guild)
            except Exception:  # noqa: BLE001
                locale = "en-US"
        kwargs = dict(view=no_answer_card(debug_id, outcome, name=_display_name(guild, name),
                                          locale=locale, until=until),
                      allowed_mentions=discord.AllowedMentions.none())
        if reply_to and not channel_missing(channel, me, ["read_message_history"]):
            kwargs.update(reference=discord.MessageReference(
                message_id=reply_to, channel_id=channel.id,
                guild_id=getattr(guild, "id", None), fail_if_not_exists=False),
                mention_author=False)
        await channel.send(**kwargs)
        return True
    except Exception as exc:  # noqa: BLE001 - debug only
        logger.debug("no-answer card not sent: %s", exc)
        return False


class ShadesDebugPersistence(BaseView):
    """Marker view: registers the Debug button at startup."""

    __persistent__ = True

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(DebugButton)
