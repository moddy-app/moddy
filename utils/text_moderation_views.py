"""Cards answering the ``!`` moderation commands.

They are the slash commands' own cards (``/untempban`` answers with
:func:`untempban_card` too): the green confirmation of ``/ban``
(``utils/sanction_cards.py``), the refusals of ``/ban``, ``/lock``, ``/clean``
and ``/cases`` with their texts, and the ``/moddy`` layout for ``!help``. A
text command answers in the channel, so every card is in the SERVER language.

No card here has an interactive component, so there is nothing to persist.
"""

from __future__ import annotations

from typing import Iterable, Optional, Sequence, Tuple

import discord
from discord import ui

from actions import registry
from actions.spec import ActionResult
from config import COLORS
from moddy.ui import Collapsible, CollapsibleItem
from staff.framework import design
from utils import emojis, sanction_cards
from utils.bot_permissions import permission_name
from utils.errors import (
    BotMissingPermissions, MissingPermissions, ModdyError, build_error_card,
)
from utils.i18n import i18n, t

NO_MENTIONS = discord.AllowedMentions.none()
_NS = "commands.text"
_MOD_ERRORS = "commands.moderation.errors"

#: Refusal code -> the text ``/ban`` and friends already show for it.
_SANCTION_REFUSALS = {
    "target_owner": "cannot_target_owner",
    "target_self": "cannot_target_self",
    "hierarchy_member": "member_hierarchy",
    "hierarchy_bot": "bot_hierarchy",
    "target_administrator": "cannot_timeout_admin",
}
#: Actions that act on a member: their refusals read like the slash sanctions.
_SANCTIONS = frozenset({
    "moderation.warn", "moderation.ban", "moderation.kick", "moderation.timeout",
    "moderation.unban", "moderation.untempban", "moderation.untimeout",
    "moderation.unwarn",
})


def _card_slash(key: str, locale: str, **values) -> ui.LayoutView:
    """The error card of the slash sanctions (red)."""
    return build_error_card(t(f"{_MOD_ERRORS}.{key}_title", locale=locale),
                            t(f"{_MOD_ERRORS}.{key}", locale=locale, **values),
                            severity="error")


def _standard(error: ModdyError, keys: Iterable[str], locale: str) -> ui.LayoutView:
    """A permission card, with Discord's own permission names in ``locale``."""
    error.variables["permissions"] = ", ".join(
        f"`{permission_name(k, locale)}`" for k in keys)
    return error.render(locale)


def _has(key: str, locale: str) -> bool:
    return i18n.get(key, locale=locale) != f"[{key}]"


def refusal_card(result: ActionResult, action_id: str, locale: str) -> ui.LayoutView:
    """A refused or failed action, as the matching slash command words it."""
    code = result.reason_code
    key = result.reason or "actions.reasons.internal"
    cases = action_id.startswith("moderation.case")
    sanction = action_id in _SANCTIONS

    if code == "member_perms":
        if cases:   # /cases
            return design.error(
                t("commands.cases.browser.permission_denied_title", locale=locale),
                t("commands.cases.browser.permission_denied", locale=locale))
        keys = result.reason_vars.get("permissions", [])
        return _standard(MissingPermissions(keys), keys, locale)
    if code == "bot_perms" or (code == "discord_forbidden" and not sanction):
        spec = registry.get(action_id)
        keys = result.reason_vars.get("permissions") or list(spec.bot_perms if spec else ())
        if sanction and keys:   # /ban, /kick, /mute
            return _card_slash("bot_missing_permission", locale,
                               permission=permission_name(keys[0], locale))
        return _standard(BotMissingPermissions(keys), keys, locale)
    if result.status == "failed" and sanction:
        return _card_slash("all_failed", locale)
    if code in _SANCTION_REFUSALS:
        return _card_slash(_SANCTION_REFUSALS[code], locale)

    if code == "lock_duration":
        key = "commands.lock.errors.bad_duration"
    if code in ("target_bot", "target_unknown"):
        key = f"{_NS}.refusals.{code}"
    values = dict(result.reason_vars)
    values.setdefault("value", "?")
    failed = result.status == "failed"
    title_key = f"{key}_title"
    # /lock, /clean and /slowmode bring their own title with their text.
    if not (key.startswith("commands.") and not key.startswith(_NS)
            and _has(title_key, locale)):
        title_key = f"{_NS}.errors.{'failed' if failed else 'refused'}_title"
    return build_error_card(t(title_key, locale=locale), t(key, locale=locale, **values),
                            severity="error" if failed else "warning")


def case_not_found(reference: str, locale: str) -> ui.LayoutView:
    """The ``/cases case:`` card."""
    return design.error(
        t("commands.cases.browser.not_found_title", locale=locale),
        t("commands.cases.browser.not_found", locale=locale, id=f"`{reference}`"))


def error_card(code: str, locale: str, *, namespace: str = f"{_NS}.errors",
               **values) -> ui.LayoutView:
    """A mistake in what was typed (bad duration, bad link...)."""
    return build_error_card(t(f"{namespace}.{code}_title", locale=locale),
                            t(f"{namespace}.{code}", locale=locale, **values),
                            severity="warning")


def usage_line(name: str, prefix: str, locale: str) -> str:
    return f"{prefix}{name} {t(f'{_NS}.usage.{name}', locale=locale)}".strip()


def usage_card(name: str, aliases: Sequence[str], prefix: str, locale: str) -> ui.LayoutView:
    hint = None
    if aliases:
        hint = t(f"{_NS}.errors.aliases", locale=locale,
                 aliases=", ".join(f"`{prefix}{alias}`" for alias in aliases))
    return build_error_card(
        t(f"{_NS}.errors.usage_title", locale=locale),
        f"`{usage_line(name, prefix, locale)}`\n{t(f'{_NS}.help.{name}', locale=locale)}",
        severity="warning", hint=hint)


def done_card(kind: str, *, user_id: Optional[int] = None, locale: str,
              reason: Optional[str] = None, reference: Optional[str] = None,
              count: Optional[int] = None, note: Optional[str] = None) -> ui.LayoutView:
    """A lift or a change to a case, on the sanction confirmation card."""
    if user_id:
        label = t(f"commands.moderation.confirm.action_{kind}", locale=locale)
        title = f"<@{user_id}> **{label}**"
    else:
        title = t(f"{_NS}.done.{kind}", locale=locale, count=count or 0)
    lines = [sanction_cards.heading(title)]
    if reason:
        lines.append(sanction_cards.field("reason", reason, locale))
    if reference:
        lines.append(sanction_cards.field(
            "case_id", sanction_cards.case_link(reference), locale))
    if note:
        lines.append(f"-# {note}")
    return sanction_cards.confirmation_card(lines)


def untempban_card(lifted: dict, reason: Optional[str], locale: str) -> ui.LayoutView:
    """The answer of ``/untempban`` and ``!untempban`` (the action's ``native``)."""
    note = None
    if not lifted["delivered"]:
        note = t(f"{_NS}.done.untempban_no_dm", locale=locale)
    return done_card("unban", user_id=lifted["user"].id, locale=locale, reason=reason,
                     reference=lifted["reference"], note=note)


def help_card(groups: Sequence[Tuple[str, Sequence[str]]], prefix: str,
              locale: str) -> ui.LayoutView:
    """The ``/moddy`` layout: heading, intro, collapsible sections, footer.

    ``groups``: ``(group key, command names)``, only what the member may use.
    """
    view = ui.LayoutView(timeout=None)
    container = ui.Container(accent_colour=COLORS["primary"])
    container.add_item(ui.TextDisplay(
        f"### {emojis.LEGAL} {t(f'{_NS}.help_title', locale=locale)}"))
    container.add_item(ui.TextDisplay(
        t(f"{_NS}.help_intro", locale=locale, prefix=f"`{prefix}`")))
    container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
    shown = discord.utils.escape_markdown(prefix)
    items = []
    for index, (group, names) in enumerate(groups):
        lines = "\n".join(
            f"> **{shown}{name}:** {t(f'{_NS}.help.{name}', locale=locale)}\n"
            f"> `{usage_line(name, prefix, locale)}`"
            for name in names)
        items.append(CollapsibleItem(
            ui.TextDisplay(lines),
            label=t(f"{_NS}.groups.{group}", locale=locale),
            expanded=index == 0))
    container.add_item(Collapsible(*items))
    container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
    container.add_item(ui.TextDisplay(f"-# {t(f'{_NS}.help_footer', locale=locale)}"))
    view.add_item(container)
    return view
