"""Cards of the giveaways, and the Enter button (persistent).

See docs/features/GIVEAWAYS.md.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Sequence, Tuple

import discord
from discord import ui

from cogs.error_handler import BaseView
from config import COLORS
from core.giveaways import rules as core
from utils.components_v2 import create_info_message, create_success_message
from utils.emojis import GIFT, TROPHY
from utils.i18n import i18n, t

_P = "modules.giveaways"


def _text(locale: str, key: str, **values) -> str:
    return t(f"{_P}.{key}", locale=locale, **values)


def _safe(prize: str) -> str:
    """The prize is typed by a member: it never formats or pings."""
    return discord.utils.escape_mentions(discord.utils.escape_markdown(prize))


def _roles(ids: Sequence[int]) -> str:
    return ", ".join(f"<@&{role_id}>" for role_id in ids)


def condition_lines(locale: str, conditions: Dict[str, Any]) -> List[str]:
    """What it takes to enter, one line each."""
    lines = []
    required = conditions.get("required_role_ids") or []
    if required:
        key = "any_role" if conditions.get("any_role") else (
            "roles" if len(required) > 1 else "role")
        lines.append(_text(locale, f"conditions.{key}", roles=_roles(required)))
    if conditions.get("forbidden_role_id"):
        lines.append(_text(locale, "conditions.forbidden_role",
                           roles=_roles([conditions["forbidden_role_id"]])))
    for key in ("messages", "counted", "account_days", "member_days"):
        if conditions.get(key):
            lines.append(_text(locale, f"conditions.{key}", count=conditions[key]))
    if conditions.get("bonus_role_id"):
        lines.append(_text(locale, "conditions.bonus",
                           roles=_roles([conditions["bonus_role_id"]]),
                           chances=conditions.get("bonus_chances", 2)))
    return lines


class GiveawayJoinButton(
    ui.DynamicItem[ui.Button],
    template=r"moddy:giveaway:join:(?P<id>[0-9]+)",
):
    """Enter the giveaway, or leave it. Anyone may click: the conditions are
    checked by the ``giveaways.enter`` action."""

    def __init__(self, giveaway_id: int, *, locale: str = "en-US", disabled: bool = False):
        super().__init__(ui.Button(
            label=_text(locale, "card.paused_button" if disabled else "card.button"),
            emoji=discord.PartialEmoji.from_str(GIFT),
            style=discord.ButtonStyle.secondary if disabled else discord.ButtonStyle.primary,
            disabled=disabled, custom_id=f"moddy:giveaway:join:{giveaway_id}"))
        self.giveaway_id = giveaway_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button,
                             match: "re.Match"):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction):
        from actions.adapters.slash import result_view, run_interaction

        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
            locale = i18n.get_user_locale(interaction)
            result = await run_interaction(interaction, "giveaways.enter",
                                           giveaway_id=self.giveaway_id)
            if result.ok:
                view = entry_view(locale, *result.native)
            elif result.reason_code == "conditions":
                view = refused_view(locale, result.reason_vars["missing"])
            else:
                view = result_view(result, locale)
            await interaction.followup.send(view=view, ephemeral=True,
                                            allowed_mentions=discord.AllowedMentions.none())
        except Exception as exc:  # noqa: BLE001 - a DynamicItem has no on_error
            from cogs.error_handler import report_component_error
            await report_component_error(interaction, exc, type(self).__name__)


class GiveawayCardView(BaseView):
    """The giveaway as posted: running, paused or ended.

    Persistent through its button, which carries the giveaway's number.
    """

    __persistent__ = True

    def __init__(self, locale: str = "en-US", row: Dict[str, Any] = None, entries: int = 0):
        super().__init__()  # timeout=None
        if row is None:
            return  # registration shell: the button is a dynamic item
        status = row["status"]
        ended = status in (core.ENDED, core.DRAWING)
        accent = "neutral" if ended else "warning" if status == core.PAUSED else "primary"
        stamp = int((row.get("ended_at") or row["ends_at"]).timestamp())

        container = ui.Container(accent_colour=discord.Colour(COLORS[accent]))
        container.add_item(ui.TextDisplay(f"### {GIFT} {_safe(row['prize'])}"))

        lines = []
        if status == core.PAUSED:
            lines.append(_text(locale, "card.paused"))
        elif ended:
            lines.append(_text(locale, "card.ended", time=f"<t:{stamp}:R>"))
        else:
            lines.append(_text(locale, "card.ends", time=f"<t:{stamp}:R>",
                               date=f"<t:{stamp}:f>"))
        lines.append(_text(locale, "card.winners_count", count=row["winners_count"]))
        limit = row["conditions"].get("max_entries")
        lines.append(_text(locale, "card.entries",
                           count=f"`{entries}`" + (f" / `{limit}`" if limit else "")))
        lines.append(_text(locale, "card.host", user=f"<@{row['host_id']}>"))
        container.add_item(ui.TextDisplay("\n".join(lines)))

        if ended:
            container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
            winners = row.get("winner_ids") or []
            container.add_item(ui.TextDisplay(
                f"{TROPHY} " + _text(locale, "card.won_by",
                                     users=", ".join(f"<@{w}>" for w in winners))
                if winners else _text(locale, "card.no_winner")))
        else:
            conditions = condition_lines(locale, row["conditions"])
            if conditions:
                container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
                container.add_item(ui.TextDisplay(
                    f"**{_text(locale, 'card.conditions')}**\n"
                    + "\n".join(f"> {line}" for line in conditions)))

        footer = _text(locale, "card.number", id=row["id"])
        if status == core.RUNNING:
            footer += " · " + _text(locale, "card.leave_hint")
        container.add_item(ui.TextDisplay(f"-# {footer}"))
        self.add_item(container)

        if not ended:
            self.add_item(ui.ActionRow(GiveawayJoinButton(
                row["id"], locale=locale, disabled=status == core.PAUSED)))

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: anyone; the conditions are checked on every click."""
        bot.add_dynamic_items(GiveawayJoinButton)


def giveaway_view(locale: str, row: Dict[str, Any], entries: int) -> ui.LayoutView:
    return GiveawayCardView(locale, row, entries)


def _plain(accent: str, *blocks: str) -> ui.LayoutView:
    """A card with nothing to click."""
    container = ui.Container(accent_colour=discord.Colour(COLORS[accent]))
    for block in blocks:
        container.add_item(ui.TextDisplay(block))
    view = ui.LayoutView(timeout=1)
    view.add_item(container)
    return view


def winners_view(locale: str, row: Dict[str, Any], winners: Sequence[int], *,
                 reroll: bool) -> ui.LayoutView:
    prize = _safe(row["prize"])
    if not winners:
        return _plain("error", _text(locale, "winners.none", prize=prize))
    title = _text(locale, "winners.reroll_title" if reroll else "winners.title")
    return _plain("success", f"### {TROPHY} {title}", _text(
        locale, "winners.body", users=", ".join(f"<@{w}>" for w in winners), prize=prize))


def list_view(locale: str, rows: Sequence[Dict[str, Any]]) -> ui.LayoutView:
    blocks = []
    for row in rows:
        state = (_text(locale, "list.paused") if row["status"] == core.PAUSED else
                 _text(locale, "list.ends", time=f"<t:{int(row['ends_at'].timestamp())}:R>"))
        blocks.append(f"`#{row['id']}` **{_safe(row['prize'])[:80]}** · <#{row['channel_id']}>\n"
                      f"-# {state} · " + _text(locale, "list.entries", count=row["entries"]))
    body = "\n".join(blocks) or _text(locale, "list.empty")
    if len(body) > 3800:   # whole entries only
        body = body[:3800].rsplit("\n`#", 1)[0]
    return _plain("primary", f"### {GIFT} {_text(locale, 'list.title')}", body)


def entry_view(locale: str, entered: bool, chances: int) -> ui.LayoutView:
    if not entered:
        return create_info_message(_text(locale, "entry.left_title"),
                                   _text(locale, "entry.left"))
    body = _text(locale, "entry.entered")
    if chances > 1:
        body += "\n" + _text(locale, "entry.bonus", chances=chances)
    return create_success_message(_text(locale, "entry.entered_title"), body)


def refused_view(locale: str, missing: Sequence[Tuple[str, Dict[str, Any]]]) -> ui.LayoutView:
    """Every condition not met, at once."""
    from utils.errors import build_error_card

    lines = []
    for reason, values in missing:
        values = dict(values)
        if "roles" in values:
            values["roles"] = _roles(values["roles"])
        lines.append("- " + _text(locale, f"unmet.{reason}", **values))
    return build_error_card(_text(locale, "entry.refused_title"), "\n".join(lines))
