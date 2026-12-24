"""``/clear`` answer card — what was deleted, and why it may be less than asked.

One container in Moddy's colour (like the other tool cards): a heading, the
outcome in one sentence, the request as a quote block (only the parts that
matter), then the notes — each one tells the moderator something they could not
guess (messages too old for Discord, pins kept, search limit, a refusal from
Discord). The card has no interactive component, so there is nothing to
persist.
"""

from __future__ import annotations

from typing import List

import discord
from discord import ui

from core.channelmod.clean import KINDS, CleanResult
from config import COLORS
from utils.emojis import DELETE, WARNING
from utils.i18n import t

#: Moddy's own colour for every answer card; only an interrupted clean (Discord
#: refused part of it) switches to the warning colour.
ACCENT = COLORS["primary"]
ACCENT_PARTIAL = COLORS["warning"]

NO_MENTIONS = discord.AllowedMentions.none()


def _number(value: int) -> str:
    return f"{int(value):,}".replace(",", " ")


def _plural(key: str, count: int, locale: str, **kwargs) -> str:
    suffix = "one" if count == 1 else "other"
    return t(f"commands.clean.{key}_{suffix}", locale=locale, count=_number(count), **kwargs)


def build_result_card(result: CleanResult, *, channel_id: int, locale: str) -> ui.LayoutView:
    """The answer card for a finished (or interrupted) clean."""
    channel = f"<#{channel_id}>"
    request = result.request

    if result.failed:
        accent, title_key = ACCENT_PARTIAL, "title_partial"
    elif result.deleted == 0:
        accent, title_key = ACCENT, "title_empty"
    else:
        accent, title_key = ACCENT, "title_done"

    lines: List[str] = [f"### {DELETE} {t(f'commands.clean.{title_key}', locale=locale)}"]

    if result.deleted:
        lines.append(_plural("deleted", result.deleted, locale, channel=channel))
    elif not result.failed:
        empty = "empty_filtered" if request.filtered else "empty_all"
        lines.append(t(f"commands.clean.{empty}", locale=locale, channel=channel))

    # The request, as a quote block — only what the moderator may want to check.
    quote: List[str] = []
    if result.shortfall and (result.deleted or result.failed):
        quote.append(f"> **{t('commands.clean.requested', locale=locale)}:** `{_number(request.amount)}`")
    if request.member_id is not None:
        quote.append(f"> **{t('commands.clean.member', locale=locale)}:** <@{request.member_id}>")
    if request.kind in KINDS:
        quote.append(f"> **{t('commands.clean.filter', locale=locale)}:** "
                     f"{t(f'commands.clean.filter_{request.kind}', locale=locale)}")
    lines.extend(quote)

    notes: List[str] = []
    if result.skipped_old:
        notes.append(f"{WARNING} {_plural('skipped_old', result.skipped_old, locale)}")
    if result.failed:
        notes.append(f"{WARNING} {t('commands.clean.failed', locale=locale, channel=channel)}")
    if result.kept_pinned:
        notes.append(f"-# {_plural('kept_pinned', result.kept_pinned, locale)}")
    if result.scan_limit_hit:
        notes.append(f"-# {t('commands.clean.scan_limit', locale=locale, count=_number(result.scanned))}")

    view = ui.LayoutView(timeout=None)
    container = ui.Container(accent_colour=discord.Colour(accent))
    container.add_item(ui.TextDisplay("\n".join(lines)))
    if notes:
        container.add_item(ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small))
        container.add_item(ui.TextDisplay("\n".join(notes)))
    view.add_item(container)
    return view
