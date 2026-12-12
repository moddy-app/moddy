"""Confirmation and approval cards of a shade's actions (PLAN §7.4, §7.7, P2-01).

Two cards, posted under the requester's message by ``shades/delegation.py``:

- **confirmation**: the requester confirms (or cancels) an action the server
  wants confirmed, one whose target came from someone else's words, or one
  the judge found ambiguous. Buttons
  ``moddy:shades:confirm:<run_id>:yes|no``; only the requester can click.
- **approval request**: the requester lacks the permissions; someone who has
  them approves (``moddy:shades:approve:<run_id>``) or refuses
  (``moddy:shades:deny:<run_id>``), or replies to the card in plain words
  (handled by ``shades/delegation.py``).

Every button is a persistent :class:`discord.ui.DynamicItem` carrying only
the run id: on **every** click the request is re-read from ``action_runs``
(``actions.runner.resume`` / ``decline``), the Guard runs again for whoever
clicked, and the card is rebuilt from the stored row. Nothing in the card
itself is trusted. Mentions are shown, never pinged
(``AllowedMentions.none()``).
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

import discord
from discord import ui

from cogs.error_handler import BaseView
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.utils.shades_views")

_CONFIRM_TEMPLATE = r"moddy:shades:confirm:(?P<run>\d{1,20}):(?P<choice>yes|no)"
_APPROVE_TEMPLATE = r"moddy:shades:approve:(?P<run>\d{1,20})"
_DENY_TEMPLATE = r"moddy:shades:deny:(?P<run>\d{1,20})"
_UNDO_TEMPLATE = r"moddy:shades:undo:(?P<run>\d{1,20})"

PARAM_LINES_MAX = 8
VALUE_MAX = 120


def _tv(key: str, locale: str, **kwargs) -> str:
    return t(f"shades.actions.{key}", locale=locale, **kwargs)


def _ts(when: Any) -> Optional[int]:
    if isinstance(when, datetime):
        return int(when.timestamp())
    if isinstance(when, str):
        try:
            return int(datetime.fromisoformat(when).timestamp())
        except ValueError:
            return None
    return None


def action_label(action_id: str, locale: str) -> str:
    """The action's description in ``locale`` (falls back to its id)."""
    from actions import registry

    spec = registry.get(action_id)
    if spec is None:
        return f"`{action_id}`"
    text = t(spec.description_key, locale=locale)
    return f"`{action_id}`" if not text or text.startswith("[") else text


def _value(guild, name: str, value: Any, targets: Iterable[str]) -> str:
    if name in targets:
        values = value if isinstance(value, (list, tuple)) else [value]
        shown = []
        for v in values:
            vid = str(v)
            if not vid.isdigit():
                shown.append(f"`{discord.utils.escape_markdown(vid)[:40]}`")
            elif guild is not None and getattr(guild, "get_role", None) and guild.get_role(int(vid)):
                shown.append(f"<@&{vid}>")
            else:
                shown.append(f"<@{vid}>")
        return ", ".join(shown) or "`—`"
    text = str(value)
    if len(text) > VALUE_MAX:
        text = text[: VALUE_MAX - 1] + "…"
    return f"`{text.replace('`', 'ˋ')}`"


def param_lines(guild, action_id: str, params: Dict[str, Any]) -> List[str]:
    """``-# name: value`` lines; targets as mentions (never pinged)."""
    from actions import registry

    spec = registry.get(action_id)
    targets = spec.targets if spec is not None else ()
    lines = []
    for name, value in list((params or {}).items())[:PARAM_LINES_MAX]:
        if value in (None, "", [], {}):
            continue
        lines.append(f"-# {name} : {_value(guild, name, value, targets)}")
    return lines


# --------------------------------------------------------------------------- #
# Buttons
# --------------------------------------------------------------------------- #

def _guarded(callback):
    async def wrapper(self, interaction: discord.Interaction):
        try:
            await callback(self, interaction)
        except Exception as e:  # noqa: BLE001 - funnel everything to the handler
            from cogs.error_handler import report_component_error
            await report_component_error(interaction, e, self.__class__.__name__)
    return wrapper


async def _handle(interaction: discord.Interaction, run_id: int, kind: str, accept: bool):
    """Resume or decline ``run_id`` for whoever clicked, then refresh the card."""
    from actions import runner
    from actions.spec import ActionContext, Actor
    from utils.components_v2 import create_error_message

    bot = interaction.client
    locale = i18n.get_user_locale(interaction)
    guild = interaction.guild
    if guild is None:
        return
    await interaction.response.defer()  # ack first: DB read, Guard, maybe the action itself
    member = guild.get_member(interaction.user.id) or interaction.user
    ctx = ActionContext(bot=bot, guild=guild, channel=interaction.channel,
                        actor=Actor(surface="shade", member=member, user_id=interaction.user.id))
    resolution = await (runner.resume(run_id, ctx, kind=kind) if accept
                        else runner.decline(run_id, ctx, kind=kind))
    result = resolution.result
    if resolution.closed and resolution.row is not None:
        row = dict(resolution.row)
        row["status"] = _final_status(resolution)
        try:
            await interaction.edit_original_response(view=resolved_view(
                guild, row, _card_locale(bot, guild), by=interaction.user.id, result=result))
        except discord.HTTPException:
            logger.debug("could not refresh the card of run %s", run_id)
    if result.status in ("refused", "failed") and result.reason_code not in (
            "request_cancelled", "request_denied"):
        text = t(result.reason or "actions.reasons.internal", locale=locale,
                 **_flat(result.reason_vars))
        await interaction.followup.send(
            view=create_error_message(_tv("error_title", locale), text), ephemeral=True)


def _flat(values: Dict[str, Any]) -> Dict[str, Any]:
    return {k: (", ".join(map(str, v)) if isinstance(v, (list, tuple)) else v)
            for k, v in (values or {}).items()}


def _final_status(resolution) -> str:
    result = resolution.result
    code = result.reason_code
    if result.status in ("ok", "failed", "simulated"):
        return result.status
    if code == "request_cancelled":
        return "cancelled"
    if code == "request_denied":
        return "denied"
    if code == "request_expired":
        return "expired"
    if code == "already_handled":
        return (resolution.row or {}).get("status") or "refused"
    return "failed"


def _card_locale(bot, guild) -> str:
    try:
        from utils.guild_language import guild_locale_cached

        return guild_locale_cached(bot, guild)
    except Exception:  # noqa: BLE001
        return "en-US"


class ConfirmButton(ui.DynamicItem[ui.Button], template=_CONFIRM_TEMPLATE):
    """Confirm (``yes``) / cancel (``no``) a pending action. Auth: the requester (re-read)."""

    def __init__(self, run_id: int, choice: str = "yes", *, locale: str = "en-US"):
        from utils.emojis import DONE, UNDONE

        yes = choice == "yes"
        super().__init__(ui.Button(
            label=_tv(f"buttons.{'confirm' if yes else 'cancel'}", locale)[:80],
            style=discord.ButtonStyle.success if yes else discord.ButtonStyle.secondary,
            emoji=discord.PartialEmoji.from_str(DONE if yes else UNDONE),
            custom_id=f"moddy:shades:confirm:{run_id}:{choice}"))
        self.run_id = int(run_id)
        self.choice = choice

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(int(match["run"]), match["choice"])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        from actions.runner import CONFIRMATION

        await _handle(interaction, self.run_id, CONFIRMATION, self.choice == "yes")


class ApproveButton(ui.DynamicItem[ui.Button], template=_APPROVE_TEMPLATE):
    """Approve someone else's request. Auth: full Guard as if the clicker asked."""

    def __init__(self, run_id: int, *, locale: str = "en-US"):
        from utils.emojis import DONE

        super().__init__(ui.Button(
            label=_tv("buttons.approve", locale)[:80], style=discord.ButtonStyle.success,
            emoji=discord.PartialEmoji.from_str(DONE),
            custom_id=f"moddy:shades:approve:{run_id}"))
        self.run_id = int(run_id)

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(int(match["run"]))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        from actions.runner import APPROVAL

        await _handle(interaction, self.run_id, APPROVAL, True)


class DenyButton(ui.DynamicItem[ui.Button], template=_DENY_TEMPLATE):
    """Refuse a request (someone who could approve it), or withdraw it (the requester)."""

    def __init__(self, run_id: int, *, locale: str = "en-US"):
        from utils.emojis import UNDONE

        super().__init__(ui.Button(
            label=_tv("buttons.deny", locale)[:80], style=discord.ButtonStyle.danger,
            emoji=discord.PartialEmoji.from_str(UNDONE),
            custom_id=f"moddy:shades:deny:{run_id}"))
        self.run_id = int(run_id)

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(int(match["run"]))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        from actions.runner import APPROVAL

        await _handle(interaction, self.run_id, APPROVAL, False)


class UndoButton(ui.DynamicItem[ui.Button], template=_UNDO_TEMPLATE):
    """Undo a shade's action from its server log (P2-04, PLAN §7.5).

    Auth: whoever clicks must pass the Guard of the **inverse** action
    (``actions.undo`` runs it through the runner): a member without the rights
    gets the refusal and the button stays. Nothing is trusted from the log:
    the run is re-read from ``action_runs`` on every click.
    """

    def __init__(self, run_id: int, *, locale: str = "en-US"):
        from utils.emojis import UNDONE

        super().__init__(ui.Button(
            label=_tv("buttons.undo", locale)[:80], style=discord.ButtonStyle.secondary,
            emoji=discord.PartialEmoji.from_str(UNDONE),
            custom_id=f"moddy:shades:undo:{run_id}"))
        self.run_id = int(run_id)

    @classmethod
    async def from_custom_id(cls, interaction, item, match: "re.Match"):
        return cls(int(match["run"]))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        await handle_undo(interaction, self.run_id)


async def handle_undo(interaction: discord.Interaction, run_id: int) -> None:
    from actions import runner
    from actions.spec import ActionContext, Actor
    from utils.components_v2 import create_error_message, create_success_message

    guild = interaction.guild
    if guild is None:
        return
    locale = i18n.get_user_locale(interaction)
    await interaction.response.defer()  # update ack: the run may take a few seconds
    member = guild.get_member(interaction.user.id) or interaction.user
    ctx = ActionContext(bot=interaction.client, guild=guild, channel=interaction.channel,
                        actor=Actor(surface="button", member=member,
                                    user_id=interaction.user.id), locale=locale)
    result = await runner.run("actions.undo", ctx, {"run_id": int(run_id)})
    if result.ok:
        try:
            await interaction.edit_original_response(view=None)  # the log loses its button
        except discord.HTTPException:
            logger.debug("could not remove the undo button of run %s", run_id)
        text = _tv("undo.done", locale)
        note = (result.data or {}).get("note_key")
        if note:
            text += "\n-# " + t(note, locale=locale)
        await interaction.followup.send(
            view=create_success_message(_tv("undo.title", locale), text), ephemeral=True)
        return
    text = t(result.reason or "actions.reasons.internal", locale=locale,
             **_flat(result.reason_vars))
    await interaction.followup.send(
        view=create_error_message(_tv("error_title", locale), text), ephemeral=True)


def undo_carrier(run_id: int, *, locale: str = "en-US") -> ui.View:
    """The undo button under a server log.

    Server logs are embeds sent by Moddy's own webhook (``serverlogs/``), and an
    embed cannot share a message with a Components V2 layout: the button rides
    on a plain ``ui.View``. The button itself is the persistent
    :class:`UndoButton` (registered at startup), so the carrier never needs to
    survive anything (docs/guides/PERSISTENT_VIEWS.md, "Deliberate exclusions").
    """
    view = ui.View(timeout=None)
    view.add_item(UndoButton(run_id, locale=locale))
    return view


# --------------------------------------------------------------------------- #
# Cards
# --------------------------------------------------------------------------- #

REASON_KEYS = ("mode", "always", "foreign_param", "judge_unsure")


class _Card(BaseView):
    def __init__(self):
        super().__init__(timeout=None)


def confirmation_view(guild, *, run_id: int, action_id: str, params: Dict[str, Any],
                      requester_id: int, expires_at: Any, reasons: Iterable[str],
                      locale: str) -> BaseView:
    from utils.emojis import PENDING, TIME, WARNING

    view = _Card()
    container = ui.Container()
    container.add_item(ui.TextDisplay(f"### {PENDING} {_tv('confirm.title', locale)}"))
    container.add_item(ui.TextDisplay(_tv("confirm.body", locale, user=f"<@{requester_id}>",
                                          action=action_label(action_id, locale))))
    lines = param_lines(guild, action_id, params)
    if lines:
        container.add_item(ui.TextDisplay("\n".join(lines)))
    for reason in reasons:
        if reason in ("foreign_param", "judge_unsure"):
            container.add_item(ui.TextDisplay(f"-# {WARNING} {_tv(f'reasons.{reason}', locale)}"))
    ts = _ts(expires_at)
    if ts:
        container.add_item(ui.TextDisplay(f"-# {TIME} {_tv('expires', locale, when=f'<t:{ts}:R>')}"))
    container.add_item(ui.ActionRow(ConfirmButton(run_id, "yes", locale=locale),
                                    ConfirmButton(run_id, "no", locale=locale)))
    view.add_item(container)
    return view


def approval_view(guild, *, run_id: int, action_id: str, params: Dict[str, Any],
                  requester_id: int, missing: Iterable[str], expires_at: Any,
                  locale: str) -> BaseView:
    from utils.emojis import PENDING, TIME

    view = _Card()
    container = ui.Container()
    container.add_item(ui.TextDisplay(f"### {PENDING} {_tv('approval.title', locale)}"))
    perms = ", ".join(f"`{p}`" for p in missing) or "`—`"
    container.add_item(ui.TextDisplay(_tv("approval.body", locale, user=f"<@{requester_id}>",
                                          action=action_label(action_id, locale),
                                          permissions=perms)))
    lines = param_lines(guild, action_id, params)
    if lines:
        container.add_item(ui.TextDisplay("\n".join(lines)))
    container.add_item(ui.TextDisplay(f"-# {_tv('approval.how', locale)}"))
    ts = _ts(expires_at)
    if ts:
        container.add_item(ui.TextDisplay(f"-# {TIME} {_tv('expires', locale, when=f'<t:{ts}:R>')}"))
    container.add_item(ui.ActionRow(ApproveButton(run_id, locale=locale),
                                    DenyButton(run_id, locale=locale)))
    view.add_item(container)
    return view


STATUS_ICONS = {"ok": "DONE", "simulated": "INFO", "cancelled": "UNDONE", "denied": "UNDONE",
                "expired": "TIME", "failed": "WARNING", "refused": "WARNING"}


def resolved_view(guild, row: Dict[str, Any], locale: str, *, by: Optional[int] = None,
                  result: Any = None) -> BaseView:
    """The card once the request is closed: no buttons left."""
    from utils import emojis

    status = row.get("status") or "failed"
    icon = getattr(emojis, STATUS_ICONS.get(status, "INFO"))
    view = _Card()
    container = ui.Container()
    container.add_item(ui.TextDisplay(f"### {icon} {_tv(f'resolved.{status}', locale)}"
                                      if status in STATUS_ICONS else
                                      f"### {icon} {_tv('resolved.failed', locale)}"))
    container.add_item(ui.TextDisplay(f"**{action_label(row.get('action_id', ''), locale)}**"))
    lines = param_lines(guild, row.get("action_id", ""), row.get("params") or {})
    if lines:
        container.add_item(ui.TextDisplay("\n".join(lines)))
    requester = row.get("requested_by") or row.get("actor_id")
    approver = by if row.get("status") in ("ok", "denied", "failed", "simulated") and \
        by and by != requester else None
    footer = _tv("resolved.requested_by", locale, user=f"<@{requester}>") if requester else ""
    if approver:
        key = "resolved.denied_by" if status == "denied" else "resolved.approved_by"
        footer += " · " + _tv(key, locale, user=f"<@{approver}>")
    if status == "failed" and result is not None and result.reason:
        footer += "\n" + t(result.reason, locale=locale, **_flat(result.reason_vars))
    if footer:
        container.add_item(ui.TextDisplay(f"-# {footer}"))
    view.add_item(container)
    return view


class ShadesActionsPersistence(BaseView):
    """Marker view: registers the confirmation / approval buttons at startup."""

    __persistent__ = True

    def __init__(self):
        super().__init__(timeout=None)

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(*DYNAMIC_ITEMS)


DYNAMIC_ITEMS = (ConfirmButton, ApproveButton, DenyButton, UndoButton)
