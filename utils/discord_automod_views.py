"""Cards of Moddy's own AutoMod rules: the alert in the module's alert channel
and the short note left where a message was removed.

Neither has anything to click, so there is no view to register.
"""

from __future__ import annotations

from typing import Optional

import discord
from discord import ui

from core.automod.actions import format_duration
from cogs.error_handler import BaseView
from config import COLORS
from core.nativeautomod import filters
from utils.emojis import SHIELD, WARNING
from utils.i18n import t

_P = "modules.discord_automod"
_EXCERPT = 300


def sanction_label(locale: str, action: Optional[str], seconds: int) -> str:
    """"Mute · 1 hour", "Ban · permanent", "No sanction"..."""
    if action is None or action == filters.DELETE:
        return t(f"{_P}.sanction.none", locale=locale)
    label = t(f"{_P}.sanction.{action}", locale=locale)
    if action in filters.TIMED_ACTIONS:
        length = (format_duration(seconds, locale) if seconds
                  else t(f"{_P}.sanction.permanent", locale=locale))
        label = f"{label} · {length}"
    return label


def _excerpt(content: str) -> str:
    text = " ".join(content.split())
    if len(text) > _EXCERPT:
        text = text[:_EXCERPT - 1] + "…"
    return discord.utils.escape_markdown(discord.utils.escape_mentions(text))


def build_alert(locale: str, *, rule_name: str, user_id: int, channel_id: int,
                action: Optional[str], seconds: int, content: Optional[str],
                removed: bool = True, refused: bool = False) -> BaseView:
    def line(key: str, value: str) -> str:
        return f"**{t(f'{_P}.alert.{key}', locale=locale)}** {value}"

    view = BaseView()
    container = ui.Container(accent_colour=discord.Colour(COLORS["warning"]))
    container.add_item(ui.TextDisplay(
        f"### {SHIELD} {t(f'{_P}.alert.title', locale=locale)}"))
    container.add_item(ui.TextDisplay("\n".join((
        line("rule", f"`{rule_name}`"),
        line("member", f"<@{user_id}> `{user_id}`"),
        line("channel", f"<#{channel_id}>"),
        line("sanction", f"`{sanction_label(locale, action, seconds)}`"),
    ))))
    warnings = []
    if not removed:
        warnings.append(t(f"{_P}.alert.not_removed", locale=locale))
    if refused:
        warnings.append(t(f"{_P}.alert.refused", locale=locale))
    if warnings:
        container.add_item(ui.TextDisplay("\n".join(f"{WARNING} {w}" for w in warnings)))
    if content:
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        container.add_item(ui.TextDisplay(f"> {_excerpt(content)}"))
    view.add_item(container)
    return view


def build_notice(locale: str, *, rule: str, user_id: int) -> BaseView:
    view = BaseView()
    container = ui.Container(accent_colour=discord.Colour(COLORS["warning"]))
    container.add_item(ui.TextDisplay(
        f"{SHIELD} <@{user_id}> {t(f'{_P}.filters.{rule}.notice', locale=locale)}"))
    view.add_item(container)
    return view
