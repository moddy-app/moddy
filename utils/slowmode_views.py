"""``/slowmode`` answer card: one container in Moddy's blue, ephemeral.

No interactive component, so nothing to persist.
"""

from __future__ import annotations

from typing import List

import discord
from discord import ui

from core.channelmod.slowmode import format_delay
from config import COLORS
from services.channel_slowmode_service import (
    ADAPTIVE_PAUSED, ADAPTIVE_RESUMED, SlowmodeOutcome,
)
from utils.emojis import INFO, TIMER
from utils.i18n import t

NO_MENTIONS = discord.AllowedMentions.none()


def build_slowmode_card(outcome: SlowmodeOutcome, *, locale: str) -> ui.LayoutView:
    channel = f"<#{outcome.channel_id}>"
    if outcome.delay == 0:
        key = "removed" if outcome.changed else "already_off"
        title = t("commands.slowmode.title_removed", locale=locale)
        line = t(f"commands.slowmode.{key}", locale=locale, channel=channel)
    else:
        key = "set" if outcome.changed else "already_set"
        title = t("commands.slowmode.title_set", locale=locale)
        line = t(f"commands.slowmode.{key}", locale=locale, channel=channel,
                 delay=format_delay(outcome.delay))

    lines: List[str] = [f"### {TIMER} {title}", line]
    if outcome.changed and outcome.previous:
        lines.append(f"> **{t('commands.slowmode.previous', locale=locale)}:** `{format_delay(outcome.previous)}`")

    notes: List[str] = []
    if outcome.adaptive == ADAPTIVE_PAUSED:
        notes.append(f"{INFO} {t('commands.slowmode.adaptive_paused', locale=locale)}")
    elif outcome.adaptive == ADAPTIVE_RESUMED:
        notes.append(f"{INFO} {t('commands.slowmode.adaptive_resumed', locale=locale)}")

    view = ui.LayoutView(timeout=None)
    container = ui.Container(accent_colour=discord.Colour(COLORS["primary"]))
    container.add_item(ui.TextDisplay("\n".join(lines)))
    if notes:
        container.add_item(ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small))
        container.add_item(ui.TextDisplay("\n".join(notes)))
    view.add_item(container)
    return view
