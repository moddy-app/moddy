"""Raid alert and lockdown-lifted cards, posted in the module's alert channel.

The alert carries a persistent "Lift lockdown" button while a lockdown is on.
Its custom_id is static: the guild comes from the interaction, and the
permission is checked by the action it calls.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

import discord
from discord import ui

from cogs.error_handler import BaseView
from config import COLORS
from core.nativeautomod import antiraid as core
from utils.emojis import CHANNEL_UNLOCK, LOCK, SHIELD, TIME, WARNING
from utils.i18n import t

_P = "modules.discord_automod.antiraid"
LIFT_CID = "moddy:discord_automod:raid:lift"
_MENTIONS_SHOWN = 15


def _members(locale: str, user_ids) -> str:
    shown = " ".join(f"<@{uid}>" for uid in user_ids[:_MENTIONS_SHOWN])
    more = len(user_ids) - _MENTIONS_SHOWN
    return f"{shown} +{more}" if more > 0 else shown


def deadline_line(locale: str, state: Mapping[str, Any]) -> str:
    """When the lockdown ends, as a Discord timestamp."""
    from services.antiraid_service import _parse

    until = _parse(state.get("until"))
    if until is None:
        return t(f"{_P}.card.until_lifted", locale=locale)
    return t(f"{_P}.card.until", locale=locale, time=f"<t:{int(until.timestamp())}:R>")


class AntiraidAlertView(BaseView):
    __persistent__ = True

    def __init__(self, bot=None, locale: str = "en-US", *, outcome=None,
                 report=None, state: Optional[Mapping[str, Any]] = None,
                 ping_role_id: Optional[int] = None, by: Optional[int] = None):
        super().__init__()  # timeout=None
        hits = list(outcome.hits) if outcome is not None else []
        report = report or (outcome.lockdown if outcome is not None else None)
        kicked = len(outcome.kicked) if outcome is not None else 0
        refused = outcome.refused if outcome is not None else 0
        # Built with nothing to show, this is the view registered at boot: it
        # needs the button for its custom_id to be listened to.
        locked = bool(state) or (outcome is None and report is None)

        container = ui.Container(accent_colour=discord.Colour(COLORS["error"]))
        title = f"{_P}.card.raid_title" if hits else f"{_P}.card.lockdown_title"
        container.add_item(ui.TextDisplay(f"### {SHIELD if hits else LOCK} {t(title, locale=locale)}"))
        if ping_role_id:
            container.add_item(ui.TextDisplay(f"<@&{ping_role_id}>"))
        if by:
            container.add_item(ui.TextDisplay(t(f"{_P}.card.started_by", locale=locale,
                                                user=f"<@{by}>")))
        for hit in hits:
            container.add_item(ui.TextDisplay(
                f"**{t(f'{_P}.detections.{hit.detection}.name', locale=locale)}** · "
                + t(f"{_P}.card.count", locale=locale, count=len(hit.members),
                    seconds=hit.seconds)
                + f"\n-# {_members(locale, hit.members)}"))

        done = []
        if kicked:
            done.append(t(f"{_P}.card.kicked", locale=locale, count=kicked))
        if refused:
            done.append(f"{WARNING} " + t(f"{_P}.card.refused", locale=locale, count=refused))
        if report is not None:
            if report.invites_paused:
                done.append(t(f"{_P}.card.invites_paused", locale=locale))
            if report.locked:
                done.append(t(f"{_P}.card.locked", locale=locale, count=report.locked))
            if report.failed:
                done.append(f"{WARNING} " + t(f"{_P}.card.lock_failed", locale=locale,
                                              count=report.failed))
        if state:
            done.append(f"{TIME} {deadline_line(locale, state)}")
        if hits and not done:
            done.append(t(f"{_P}.card.alert_only", locale=locale))
        if done:
            container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
            container.add_item(ui.TextDisplay("\n".join(done)))

        if locked:
            button = ui.Button(
                label=t(f"{_P}.buttons.lift", locale=locale)[:80], custom_id=LIFT_CID,
                style=discord.ButtonStyle.secondary,
                emoji=discord.PartialEmoji.from_str(CHANNEL_UNLOCK))
            button.callback = self.on_lift
            container.add_item(ui.ActionRow(button))
        self.add_item(container)

    async def on_lift(self, interaction: discord.Interaction):
        from actions.adapters.slash import run_from_interaction

        await run_from_interaction(interaction, "discord_automod.lockdown_lift")

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_view(cls())


def build_alert_card(locale: str, outcome=None, *, report=None, state=None,
                     ping_role_id: Optional[int] = None,
                     by: Optional[int] = None) -> AntiraidAlertView:
    return AntiraidAlertView(
        None, locale, outcome=outcome, report=report, state=state,
        ping_role_id=ping_role_id, by=by)


def build_lifted_card(locale: str, report, *, by: Optional[int] = None) -> BaseView:
    view = BaseView()
    container = ui.Container(accent_colour=discord.Colour(COLORS["success"]))
    container.add_item(ui.TextDisplay(
        f"### {CHANNEL_UNLOCK} {t(f'{_P}.card.lifted_title', locale=locale)}"))
    lines = [t(f"{_P}.card.lifted_by", locale=locale, user=f"<@{by}>") if by
             else t(f"{_P}.card.lifted_auto", locale=locale)]
    if report.reopened:
        lines.append(t(f"{_P}.card.reopened", locale=locale, count=report.reopened))
    if report.invites_restored:
        lines.append(t(f"{_P}.card.invites_restored", locale=locale))
    if report.invites_failed:
        lines.append(f"{WARNING} " + t(f"{_P}.card.invites_failed", locale=locale))
    if report.failed:
        lines.append(f"{WARNING} " + t(f"{_P}.card.reopen_failed", locale=locale,
                                       count=report.failed))
    container.add_item(ui.TextDisplay("\n".join(lines)))
    view.add_item(container)
    return view
