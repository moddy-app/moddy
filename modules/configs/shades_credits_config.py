"""``/config`` → Shades → Member quotas → Credits (PLAN §14.5, P2-19).

Read-only: balance, quality level, day / month caps with what was spent, the
payer, the consumption of the last 7 days, by usage over 30 days and the
average cost per exchange. Everything here is set by the payer on the
dashboard (backend side, ``docs/integration/SHADES_CREDITS.md``): Moddy shows
it, it never edits money settings from Discord. Shown only when
``SHADES_CREDITS_ENABLED`` is on.

Persistent (rule 8): one ``moddy:shades:creditcfg:back`` button on a
``timeout=None`` view registered in ``utils/persistent_views.py``; Manage
Server re-checked on every click.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

import discord
from discord import ui

from cogs.error_handler import BaseView
from modules.configs._common import ack, check_guild_perms, crumb, show
from utils.emojis import BACK, INFO, MODDY_SQUARE_MIN
from utils.i18n import i18n, t

_MODULE_ID = "shades"
CID = {"back": "moddy:shades:creditcfg:back"}
_UNIT = 1_000_000


def _tc(key: str, locale: str, **kwargs) -> str:
    return t(f"modules.shades.config.credits.{key}", locale=locale, **kwargs)


def amount(micros: Optional[int]) -> str:
    """Credit micro-units → ``12.34`` (two decimals, rounded down)."""
    micros = max(0, int(micros or 0))
    return f"{micros // _UNIT}.{(micros % _UNIT) * 100 // _UNIT:02d}"


def overview_text(data: Optional[Dict[str, Any]], locale: str) -> str:
    """The screen's text (pure, tested)."""
    if data is None:
        return _tc("unavailable", locale)
    account = data.get("account")
    if not account:
        return _tc("none", locale)
    lines = []
    if account.get("status") != "active":
        lines.append(f"-# {INFO} {_tc('suspended', locale)}")
    lines.append(_tc("balance", locale, value=amount(data.get("balance"))))
    quality = str(account.get("quality") or "balanced")
    lines.append(_tc("quality", locale, value=_tc(f"quality_values.{quality}", locale)))
    for scope, col in (("day", "daily_cap_micros"), ("month", "monthly_cap_micros")):
        cap = account.get(col)
        lines.append(_tc(f"cap_{scope}", locale, spent=amount(data.get(scope)),
                         cap=_tc("no_cap", locale) if cap is None else amount(cap)))
    lines.append(_tc("payer", locale, user=f"<@{int(account['payer_user_id'])}>"))
    average = data.get("average")
    lines.append(_tc("average", locale,
                     value=_tc("empty", locale) if average is None else amount(average)))
    lines.append("")
    lines.append(f"**{_tc('per_day_title', locale)}**")
    per_day = data.get("per_day") or []
    if not per_day:
        lines.append(_tc("empty", locale))
    for row in per_day:
        lines.append(_tc("per_day_line", locale, day=row["day"], value=amount(row["credits"]),
                         turns=str(row["turns"])))
    lines.append("")
    lines.append(f"**{_tc('per_usage_title', locale)}**")
    per_usage = data.get("per_usage") or {}
    if not per_usage:
        lines.append(_tc("empty", locale))
    from shades.credits import USAGES
    for usage in USAGES:
        if usage in per_usage:
            lines.append(_tc("per_usage_line", locale, usage=_tc(f"usages.{usage}", locale),
                             value=amount(per_usage[usage])))
    return "\n".join(lines)


class ShadesCreditsView(BaseView):
    """Credits overview. Persistent; auth: Manage Server on every click."""

    __persistent__ = True

    def __init__(self, bot=None, locale: str = "en-US", *,
                 data: Optional[Dict[str, Any]] = None):
        super().__init__()  # timeout=None
        self.bot = bot
        container = ui.Container()
        container.add_item(crumb(locale, _MODULE_ID))
        container.add_item(ui.TextDisplay(f"### {MODDY_SQUARE_MIN} {_tc('title', locale)}"))
        container.add_item(ui.TextDisplay(_tc("description", locale)))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        container.add_item(ui.TextDisplay(overview_text(data, locale)))
        self.add_item(container)
        back = ui.Button(emoji=discord.PartialEmoji.from_str(BACK),
                         label=t("modules.config.buttons.back", locale=locale),
                         style=discord.ButtonStyle.secondary, custom_id=CID["back"])
        back.callback = self.on_back
        self.add_item(ui.ActionRow(back))

    @classmethod
    async def build(cls, bot, guild_id: int, locale: str) -> "ShadesCreditsView":
        from shades import credits
        return cls(bot, locale, data=await credits.overview(bot, guild_id))

    async def on_back(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        from modules.configs.shades_quotas_config import ShadesQuotasView
        await show(interaction, await ShadesQuotasView.build(
            interaction.client, interaction.guild_id, i18n.get_user_locale(interaction)))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_guild_perms(interaction)

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_view(cls())
