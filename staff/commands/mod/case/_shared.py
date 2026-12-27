"""Shared helpers for the ``mod.case`` sub-group."""

from __future__ import annotations

from datetime import datetime
from typing import Optional, Tuple

import discord
from discord import ui

from staff.framework import cards, design, parse_user_id, parse_guild_id
from utils import emojis
from utils.case_appeals import appeals_text, event_text, is_appeal_event, load_case_appeals
from utils.cases_views import DETAIL_BUDGET, quoted, sanction_state, scope_name
from utils.components_v2 import last_that_fit, picture_url, text_with_picture
from utils.i18n import t
from utils.sanction_icons import case_status_icon
from utils.moderation_cases import (
    Case,
    SubjectType,
    SanctionAction,
    EventType,
    get_action_label_key,
    REFERENCE_ALPHABET,
    REFERENCE_LENGTH,
)


# --------------------------------------------------------------- resolution

async def resolve_subject(ctx) -> Tuple[Optional[SubjectType], Optional[int], Optional[str], object]:
    """Resolve the case subject from a context.

    Returns ``(subject_type, subject_id, subject_name, error_view)``.
    ``error_view`` is a panel when the target couldn't be resolved.
    """
    bot = ctx.bot
    guild_id = None
    user_id = None

    if ctx.is_slash:
        if ctx.opt("guild_id"):
            guild_id = parse_guild_id(ctx.opt("guild_id"))
        elif ctx.opt("user"):
            user_id = ctx.opt("user").id
    else:
        parts = (ctx.raw_args or "").split()
        if parts and parts[0].lower() == "guild":
            guild_id = parse_guild_id(parts[1]) if len(parts) > 1 else None
        elif parts:
            user_id = parse_user_id(parts[0])

    if guild_id:
        guild = bot.get_guild(guild_id)
        return SubjectType.DISCORD_GUILD, guild_id, (guild.name if guild else f"{t('staff.common.unknown_server', locale=ctx.locale)} ({guild_id})"), None
    if user_id:
        try:
            user = await bot.fetch_user(user_id)
            name = f"{user} ({user.id})"
        except Exception:
            name = str(user_id)
        return SubjectType.DISCORD_USER, user_id, name, None

    return None, None, None, design.error(
        t("staff.common.invalid_usage.title", locale=ctx.locale),
        t("staff.mod.case.usage_target", locale=ctx.locale),
    )


async def load_case(bot, reference: str) -> Optional[Case]:
    """Load a full :class:`Case` (with sanctions + timeline) by public reference."""
    data = await bot.db.get_case_by_reference(reference)
    if not data:
        return None
    case = Case.from_db(data["case"], data["sanctions"], data["events"])
    case.appeals = await load_case_appeals(bot, case.id)
    return case


def validate_reference(raw: str, locale: str):
    """Return ``(reference, error_view)`` after validating a public case id."""
    ref = (raw or "").strip().upper()
    if len(ref) != REFERENCE_LENGTH or any(c not in REFERENCE_ALPHABET for c in ref):
        return None, design.error(
            t("staff.mod.case.invalid_id_title", locale=locale),
            t("staff.mod.case.invalid_id", locale=locale, length=REFERENCE_LENGTH),
        )
    return ref, None


# --------------------------------------------------------------- formatting

def _subject_line(bot, case: Case) -> str:
    """Who the case is about: mention or server name, then the id."""
    if case.subject_type == SubjectType.DISCORD_USER:
        return f"<@{case.subject_id}> `{case.subject_id}`"
    guild = _subject_entity(bot, case)
    name = f"**{discord.utils.escape_markdown(guild.name)}** " if guild else ""
    return f"{name}`{case.subject_id}`"


def _subject_entity(bot, case: Case):
    """The cached user or server the case is about, for its picture."""
    if not str(case.subject_id).isdigit():
        return None
    if case.subject_type == SubjectType.DISCORD_USER:
        return bot.get_user(int(case.subject_id))
    if case.subject_type == SubjectType.DISCORD_GUILD:
        return bot.get_guild(int(case.subject_id))
    return None


def _issuer_display(case: Case) -> str:
    if case.issuer_id and case.issuer_type.value in ("discord_user", "moddy_staff"):
        return f"<@{case.issuer_id}>"
    return f"`{case.issuer_type.value}`"


def _ts(dt: Optional[datetime], style: str = "R") -> str:
    return f"<t:{int(dt.timestamp())}:{style}>" if dt else "—"


def _action_label(action, locale: str, case_type=None) -> str:
    """Label of a sanction action in the vocabulary of its case type.

    Global (Moddy-team) cases speak in levels — warn / limited / suspended —
    so a global ``ban`` reads "Suspended", not "Ban".
    """
    key = get_action_label_key(action, case_type)
    return t(key or f"staff.mod.case.action.{action.value}", locale=locale)


def _status_label(value: Optional[str], locale: str) -> str:
    return t(f"staff.mod.case.status_value.{value}", locale=locale) if value in ("open", "closed") else "?"


def _sanction_line(s, locale: str, case_type=None) -> str:
    line = f"{s.emoji()} **{_action_label(s.action, locale, case_type)}** • {sanction_state(s, locale)}\n-# "
    if s.issued_by_id:
        line += f"{t('staff.mod.case.by', locale=locale)} <@{s.issued_by_id}> • "
    line += f"{_ts(s.created_at)} • `{str(s.id)[:8]}`"
    if s.note:
        line += f"\n{quoted(s.note, 150)}"
    return line


def _event_line(e, locale: str, case_type=None) -> str:
    author = f"<@{e.author_id}>" if e.author_id else t("staff.mod.case.system", locale=locale)
    when = _ts(e.created_at)
    payload = e.payload or {}

    def sanction() -> str:
        act = payload.get("action")
        return _action_label(SanctionAction(act), locale, case_type) if act else "?"

    if is_appeal_event(e):
        return f"{emojis.BALANCE} **{event_text(e, locale)}** • {author} • {when}"
    if e.type in (EventType.COMMENT, EventType.NOTE):
        icon = emojis.MESSAGE if e.type == EventType.COMMENT else emojis.NOTE
        kind = t(f"staff.mod.case.evt.{e.type.value}", locale=locale)
        return f"{icon} **{kind}** • {author} • {when}\n{quoted(e.content or '—', 300)}"
    if e.type == EventType.EVIDENCE:
        label = t("staff.mod.case.evt.evidence", locale=locale)
        words = payload.get("content") or payload.get("extrait") or ""
        link = payload.get("jump_url") or payload.get("url")
        return "\n".join(filter(None, (
            f"{emojis.IMAGE} **{f'[{label}]({link})' if link else label}** • {author} • {when}",
            quoted(words, 200) if words.strip() else "")))
    if e.type == EventType.SANCTION_ADDED:
        text = f"{emojis.ADD} {t('staff.mod.case.evt.sanction_added', locale=locale, action=sanction())}"
        return f"{text} • {author} • {when}"
    if e.type == EventType.SANCTION_REVOKED:
        return f"{emojis.UNDONE} {t('staff.mod.case.evt.sanction_revoked', locale=locale)} • {author} • {when}"
    if e.type == EventType.SANCTION_EXPIRED:
        return f"{emojis.TIME} {t('staff.mod.case.evt.sanction_expired', locale=locale, action=sanction())} • {when}"
    if e.type == EventType.STATUS_CHANGE:
        text = t("staff.mod.case.evt.status_change", locale=locale,
                 frm=_status_label(payload.get("from"), locale), to=_status_label(payload.get("to"), locale))
        return f"{emojis.SYNC} {text} • {author} • {when}"
    return f"{emojis.INFO} {e.type.value} • {when}"


def build_case_panel(ctx, case: Case, *, show_internal: bool = True) -> design.BaseView:
    """Build a case detail panel: who, why, the sanctions, then the timeline.

    ``show_internal=False`` hides staff-only notes (used for the user view).
    """
    bot, locale = ctx.bot, ctx.locale
    view = design.BaseView()
    container = design.make_container("info" if case.is_open else "neutral")
    view.add_item(container)

    def section(text: str) -> None:
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        container.add_item(ui.TextDisplay(text))

    state = f"{case_status_icon(case.status.value)} {_status_label(case.status.value, locale)}"
    if case.status_locked:
        state += f" • {t('staff.mod.case.locked', locale=locale)}"
    where = discord.utils.escape_markdown(
        scope_name(bot, case.scope_type.value, case.scope_id, locale))
    small = [t(f"staff.mod.case.type_value.{case.type.value}", locale=locale), where]
    if case.scope_id:
        small.append(f"`{case.scope_id}`")
    container.add_item(text_with_picture("\n".join((
        design.title_line(emojis.FOLDER, t("staff.mod.case.case_title", locale=locale, id=case.reference)),
        _subject_line(bot, case),
        state,
        f"-# {' • '.join(small)}",
        f"-# {_ts(case.created_at)} • {t('staff.mod.case.by', locale=locale)} {_issuer_display(case)}",
    )), picture_url(_subject_entity(bot, case))))
    container.add_item(ui.TextDisplay(
        f"**{t('staff.mod.case.reason', locale=locale)}**\n{case.reason[:800]}"))

    if case.sanctions:
        lines = last_that_fit([_sanction_line(s, locale, case.type) for s in case.sanctions], 1200)[::-1]
        hidden = len(case.sanctions) - len(lines)
        if hidden:
            lines.append(f"-# {t('commands.cases.browser.more_items', locale=locale, count=hidden)}")
        section("\n".join((f"**{t('staff.mod.case.sanctions', locale=locale)}**", *lines)))
    else:
        section(f"-# {t('staff.mod.case.no_sanctions', locale=locale)}")

    appeals = appeals_text(case.appeals, locale, staff=True)
    if appeals:
        section(appeals)

    # Timeline, most recent last. One text: a message holds 40 components.
    events = [e for e in case.events if show_internal or e.type != EventType.NOTE]
    if events:
        lines = last_that_fit([_event_line(e, locale, case.type) for e in events[-12:]],
                              DETAIL_BUDGET - view.content_length() - 100)
        hidden = len(events) - len(lines)
        if hidden:
            lines.insert(0, f"-# {t('staff.mod.case.timeline_more', locale=locale, count=hidden)}")
        section("\n".join((f"**{t('staff.mod.case.timeline', locale=locale)}**", *lines)))
    has_active = any(s.is_active for s in case.sanctions)
    return cards.attach(ctx, view, "case", case.reference, hidden=(
        "case_reopen" if case.is_open else "case_close",
        *(() if has_active else ("case_revoke",)),
    ))
