"""``/lock`` and ``/unlock`` cards.

Two families, both one container in Moddy's colour with the same anatomy as the
``/clean`` card (heading, one sentence, a quote block, dim notes):

* the **notice** posted in the channel itself — public, written in the SERVER
  language, attributed to the moderator (who is mentioned without pinging);
* the **answer** to the moderator — ephemeral, in their own language.

No card has an interactive component, so there is nothing to persist.
"""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional

import discord
from discord import ui

from config import COLORS
from services.channel_lock_service import LockOutcome, UnlockOutcome
from utils.emojis import CHANNEL_UNLOCK, LOCK, WARNING
from utils.i18n import t

ACCENT = COLORS["primary"]
NO_MENTIONS = discord.AllowedMentions.none()


def _stamp(moment: datetime) -> str:
    return f"<t:{int(moment.timestamp())}:R>"


def _plural(key: str, count: int, locale: str, **kwargs) -> str:
    suffix = "one" if count == 1 else "other"
    return t(f"commands.lock.{key}_{suffix}", locale=locale, count=count, **kwargs)


def _card(lines: List[str], notes: Optional[List[str]] = None) -> ui.LayoutView:
    view = ui.LayoutView(timeout=None)
    container = ui.Container(accent_colour=discord.Colour(ACCENT))
    container.add_item(ui.TextDisplay("\n".join(lines)))
    if notes:
        container.add_item(ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small))
        container.add_item(ui.TextDisplay("\n".join(notes)))
    view.add_item(container)
    return view


# ── in the channel (server language) ─────────────────────────────────────────


def build_lock_notice(*, locale: str, moderator_id: int, reason: Optional[str],
                      unlock_at: Optional[datetime]) -> ui.LayoutView:
    lines = [
        f"### {LOCK} {t('commands.lock.notice_title', locale=locale)}",
        t("commands.lock.notice_body", locale=locale),
        f"> **{t('commands.lock.notice_by', locale=locale)}:** <@{moderator_id}>",
    ]
    if reason:
        lines.append(f"> **{t('commands.lock.notice_reason', locale=locale)}:** {reason}")
    if unlock_at is not None:
        lines.append(f"> **{t('commands.lock.notice_until', locale=locale)}:** {_stamp(unlock_at)}")
    return _card(lines, [f"-# {t('commands.lock.notice_staff_hint', locale=locale)}"])


def build_unlock_notice(*, locale: str, moderator_id: Optional[int]) -> ui.LayoutView:
    lines = [
        f"### {CHANNEL_UNLOCK} {t('commands.lock.unlock_notice_title', locale=locale)}",
        t("commands.lock.unlock_notice_body", locale=locale),
    ]
    if moderator_id is not None:
        lines.append(f"> **{t('commands.lock.notice_by', locale=locale)}:** <@{moderator_id}>")
    else:
        lines.append(f"-# {t('commands.lock.unlock_notice_auto', locale=locale)}")
    return _card(lines)


# ── to the moderator (their language) ────────────────────────────────────────


def build_locked_answer(outcome: LockOutcome, *, locale: str) -> ui.LayoutView:
    channel = f"<#{outcome.channel_id}>"
    lines = [
        f"### {LOCK} {t('commands.lock.answer_locked_title', locale=locale)}",
        t("commands.lock.answer_locked", locale=locale, channel=channel),
    ]
    if outcome.unlock_at is not None:
        lines.append(f"> **{t('commands.lock.notice_until', locale=locale)}:** {_stamp(outcome.unlock_at)}")
    else:
        lines.append(f"> {t('commands.lock.answer_manual', locale=locale)}")
    if outcome.reason:
        lines.append(f"> **{t('commands.lock.notice_reason', locale=locale)}:** {outcome.reason}")

    notes: List[str] = []
    if not outcome.notice_posted:
        notes.append(f"{WARNING} {t('commands.lock.answer_no_notice', locale=locale)}")
    if outcome.staff_roles:
        notes.append(f"-# {_plural('answer_staff', outcome.staff_roles, locale)}")
    if outcome.staff_roles_total > outcome.staff_roles:
        notes.append(f"-# {t('commands.lock.answer_staff_capped', locale=locale, count=outcome.staff_roles, total=outcome.staff_roles_total)}")
    return _card(lines, notes)


def build_unlocked_answer(outcome: UnlockOutcome, *, locale: str) -> ui.LayoutView:
    channel = f"<#{outcome.channel_id}>"
    lines = [
        f"### {CHANNEL_UNLOCK} {t('commands.lock.answer_unlocked_title', locale=locale)}",
        t("commands.lock.answer_unlocked", locale=locale, channel=channel),
    ]
    notes: List[str] = []
    if outcome.had_schedule:
        notes.append(f"-# {t('commands.lock.answer_schedule_cancelled', locale=locale)}")
    if outcome.skipped:
        notes.append(f"-# {_plural('answer_skipped', outcome.skipped, locale)}")
    return _card(lines, notes)
