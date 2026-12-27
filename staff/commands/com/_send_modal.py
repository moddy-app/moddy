"""Modal V2 for composing a Moddy notification sent by the team.

One screen writes the message; the command that opened it decides who receives
it. The fields map one-to-one onto
:class:`~notifications.models.NotificationContent`, so the same text renders as
a Discord panel, a mail subject + body, and a dashboard card without anyone
rewriting it per platform.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Tuple

import discord
from discord import ui

from cogs.error_handler import BaseModal
from staff.framework import design
from utils import emojis
from utils.i18n import t

#: Who the notification says it is from: service ids of the notification system.
SIGNATURES = ("moddy", "moddy_team")

#: A message holds one row of five link buttons.
MAX_LINKS = 5


def parse_links(text: str, default_label: str) -> Tuple[List[Dict[str, str]], Optional[str]]:
    """One button per line, ``Label | https://…`` (or the address alone).

    Returns ``(links, None)``, or ``([], line)`` for the first line that cannot
    become a button.
    """
    links: List[Dict[str, str]] = []
    for line in filter(None, (raw.strip() for raw in text.splitlines())):
        label, _, url = line.rpartition("|")
        url = url.strip()
        if not url.startswith("https://") or " " in url or len(url) > 512 \
                or len(links) == MAX_LINKS:
            return [], line
        links.append({"label": (label.strip() or default_label)[:80], "url": url})
    return links, None


class NotificationComposeModal(BaseModal):
    """Compose a notification. ``on_submit_content`` receives the payload."""

    def __init__(self, *, locale: str,
                 on_content: Callable[[discord.Interaction, Dict[str, Any]], Any]):
        super().__init__(title=t("staff.com.send.modal.title", locale=locale)[:45])
        self.locale = locale
        self.on_content = on_content

        self.title_input = ui.TextInput(
            style=discord.TextStyle.short, max_length=200, required=True,
            placeholder=t("staff.com.send.modal.title_field.placeholder", locale=locale)[:100],
        )
        self.body_input = ui.TextInput(
            style=discord.TextStyle.paragraph, max_length=3000, required=True,
            placeholder=t("staff.com.send.modal.body.placeholder", locale=locale)[:100],
        )
        self.links_input = ui.TextInput(
            style=discord.TextStyle.paragraph, max_length=1500, required=False,
            placeholder=t("staff.com.send.modal.links.placeholder", locale=locale)[:100],
        )
        self.signature_select = ui.Select(options=[
            discord.SelectOption(
                label=t(f"staff.com.send.modal.signature.{value}", locale=locale)[:100],
                value=value, default=value == SIGNATURES[0],
                emoji=discord.PartialEmoji.from_str(emojis.MODDY_SQUARE_MIN))
            for value in SIGNATURES
        ])

        self.add_item(ui.Label(
            text=t("staff.com.send.modal.title_field.label", locale=locale)[:45],
            component=self.title_input))
        self.add_item(ui.Label(
            text=t("staff.com.send.modal.body.label", locale=locale)[:45],
            description=t("staff.com.send.modal.body.description", locale=locale)[:100],
            component=self.body_input))
        self.add_item(ui.Label(
            text=t("staff.com.send.modal.links.label", locale=locale)[:45],
            description=t("staff.com.send.modal.links.description", locale=locale)[:100],
            component=self.links_input))
        self.add_item(ui.Label(
            text=t("staff.com.send.modal.signature.label", locale=locale)[:45],
            component=self.signature_select))

    async def on_submit(self, interaction: discord.Interaction):
        links, bad = parse_links(self.links_input.value or "",
                                 t("staff.com.send.default_link_label", locale=self.locale))
        if bad is not None:
            # Nothing is sent with a button missing.
            await interaction.response.send_message(view=design.error(
                t("staff.com.send.errors.bad_link.title", locale=self.locale),
                t("staff.com.send.errors.bad_link.description", locale=self.locale,
                  line=bad.replace("`", "'")[:200], max=MAX_LINKS),
            ), ephemeral=True)
            return
        await self.on_content(interaction, {
            "title": (self.title_input.value or "").strip(),
            "body": (self.body_input.value or "").strip(),
            "links": links,
            "signature": next(iter(self.signature_select.values), SIGNATURES[0]),
        })
