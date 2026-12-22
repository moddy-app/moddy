"""``/lock`` and ``/unlock`` cards.

**Embeds, not Components V2** — a deliberate exception to the project rule,
asked by the owner on the review of PR #458: orange "locked" / green "unlocked"
cards, signed by the moderator in the footer.

* the **notice** posted in the channel — public, written in the SERVER
  language, moderator's avatar and name in the footer, with the date;
* the **answer** to the moderator — ephemeral, in their own language.

No card has an interactive component, so there is nothing to persist.
"""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional

import discord

from services.channel_lock_service import LockOutcome, UnlockOutcome
from utils.emojis import CHANNEL_UNLOCK, LOCK, WARNING
from utils.i18n import t

LOCKED_COLOUR = 0xFFAA00
UNLOCKED_COLOUR = 0x36CE36
NO_MENTIONS = discord.AllowedMentions.none()


def _stamp(moment: datetime) -> str:
    return f"<t:{int(moment.timestamp())}:R>"


def _plural(key: str, count: int, locale: str, **kwargs) -> str:
    suffix = "one" if count == 1 else "other"
    return t(f"commands.lock.{key}_{suffix}", locale=locale, count=count, **kwargs)


def _card(colour: int, icon: str, title: str, lines: List[str]) -> discord.Embed:
    # The heading is in the description: custom emojis do not render in a title.
    heading = f"### {icon} {title}" if icon else f"### {title}"
    return discord.Embed(description="\n".join([heading, *lines]), colour=colour)


def _sign(embed: discord.Embed, moderator) -> discord.Embed:
    embed.set_footer(text=f"@{moderator.name}", icon_url=moderator.display_avatar.url)
    embed.timestamp = discord.utils.utcnow()
    return embed


# ── in the channel (server language) ─────────────────────────────────────────


def build_lock_notice(*, locale: str, moderator, reason: Optional[str],
                      unlock_at: Optional[datetime]) -> discord.Embed:
    lines: List[str] = []
    if reason:
        lines.append(f"> **{t('commands.lock.notice_reason', locale=locale)}:** {reason}")
    if unlock_at is not None:
        lines.append(f"> **{t('commands.lock.notice_until', locale=locale)}:** {_stamp(unlock_at)}")
    return _sign(_card(LOCKED_COLOUR, LOCK, t('commands.lock.notice_title', locale=locale), lines),
                 moderator)


def build_unlock_notice(*, locale: str, moderator) -> discord.Embed:
    """``moderator`` is ``None`` when the duration ran out."""
    embed = _card(UNLOCKED_COLOUR, CHANNEL_UNLOCK,
                  t('commands.lock.unlock_notice_title', locale=locale), [])
    if moderator is not None:
        return _sign(embed, moderator)
    embed.set_footer(text=t('commands.lock.unlock_notice_auto', locale=locale))
    embed.timestamp = discord.utils.utcnow()
    return embed


# ── to the moderator (their language) ────────────────────────────────────────


def build_locked_answer(outcome: LockOutcome, *, locale: str) -> discord.Embed:
    channel = f"<#{outcome.channel_id}>"
    lines = [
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
    return _card(LOCKED_COLOUR, LOCK, t('commands.lock.answer_locked_title', locale=locale),
                 lines + notes)


def build_unlocked_answer(outcome: UnlockOutcome, *, locale: str) -> discord.Embed:
    channel = f"<#{outcome.channel_id}>"
    lines = [
        t("commands.lock.answer_unlocked", locale=locale, channel=channel),
    ]
    notes: List[str] = []
    if outcome.had_schedule:
        notes.append(f"-# {t('commands.lock.answer_schedule_cancelled', locale=locale)}")
    if outcome.skipped:
        notes.append(f"-# {_plural('answer_skipped', outcome.skipped, locale)}")
    return _card(UNLOCKED_COLOUR, CHANNEL_UNLOCK,
                 t('commands.lock.answer_unlocked_title', locale=locale), lines + notes)
