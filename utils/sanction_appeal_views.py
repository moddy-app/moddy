"""Sanction Appeals — every card and button on Discord.

**The member's side:** the sanction DM carries a link to the appeal page of the
website (the form is filled there), and the decision and reminder DMs link back
to it. Link buttons only: nothing of theirs to register.

**The staff's side** (forum, in the server language): the post with the
sanction and the decision buttons, the answers below it. Every button is a
``DynamicItem`` carrying the appeal id: who may use it is re-read on each
click, so a post left for weeks behaves like a fresh one.

See docs/features/SANCTION_APPEALS.md.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence

import discord
from discord import ui

from cogs.error_handler import BaseModal, BaseView
from config import COLORS
from modules.sanction_appeals import MAX_ANSWER_LENGTH
from utils.emojis import (
    BALANCE, DONE, EDIT, UNDONE,
    format_verification_badge,
)
from utils.i18n import i18n, t
from utils.sanction_cards import case_link

logger = logging.getLogger("moddy.sanction_appeal_views")

_P = "modules.sanction_appeals"
_CID = "moddy:sanction_appeals"
_UUID = r"(?P<aid>[0-9a-f\-]{36})"

# Components V2 caps a message at 4000 characters of text.
MESSAGE_BUDGET = 3600

ACCENTS = {
    "pending": COLORS["primary"],
    "accepted": COLORS["success"],
    "refused": COLORS["error"],
}


def _guarded(callback):
    """Route a dynamic-item callback error to the central handler (no live view)."""
    async def wrapper(self, interaction: discord.Interaction):
        try:
            await callback(self, interaction)
        except Exception as e:  # noqa: BLE001
            from cogs.error_handler import report_component_error
            await report_component_error(interaction, e, self.__class__.__name__)
    return wrapper


def _service(bot):
    from services.sanction_appeal_service import get_service
    return get_service(bot)


def _locale(interaction: discord.Interaction) -> str:
    return i18n.get_user_locale(interaction)


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: max(0, limit - 1)].rstrip() + "…"


def _quote(text: str) -> str:
    """Someone's own words as a block quote that cannot ping anyone."""
    text = discord.utils.escape_mentions(text.strip())
    return "\n".join(f"> {line}" if line else ">" for line in text.splitlines())


def _field(label_key: str, value: str, locale: str) -> str:
    """``> **Label:** value``, like the sanction DM."""
    return t(f"{_P}.card.field", locale=locale,
             label=t(f"{_P}.card.fields.{label_key}", locale=locale), value=value)


def _date(value: Any, style: str = "f") -> Optional[str]:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return f"<t:{int(value.timestamp())}:{style}>"


def _container(*items, accent: int) -> ui.Container:
    return ui.Container(*items, accent_colour=discord.Colour(accent))


def error_card(code: str, locale: str, **values) -> ui.LayoutView:
    """An expected refusal, with the shared error look (staff buttons)."""
    from utils.components_v2 import create_error_message
    return create_error_message(
        t(f"{_P}.errors.title", locale=locale),
        t(code if "." in code else f"{_P}.errors.{code}", locale=locale, **values),
    )


async def reply_error(interaction: discord.Interaction, code: str, **values) -> None:
    view = error_card(code, _locale(interaction), **values)
    if interaction.response.is_done():
        await interaction.followup.send(view=view, ephemeral=True)
    else:
        await interaction.response.send_message(view=view, ephemeral=True)


async def reply_result(interaction: discord.Interaction, result, *, failed: str) -> None:
    """Why an action did nothing. ``failed``: Discord refused, say what stays true."""
    if result.status == "failed":
        await reply_error(interaction, failed)
    else:
        await reply_error(interaction, result.reason or "actions.reasons.internal",
                          **result.reason_vars)


# --------------------------------------------------------------------------- #
# The form: questions and answers
# --------------------------------------------------------------------------- #

def sections_of(appeal: Dict[str, Any]) -> List[Dict[str, Any]]:
    return (appeal.get("form") or {}).get("sections") or []


def answers_of(section: Dict[str, Any]) -> List[str]:
    answers = section.get("answers") or []
    return [str(answers[i]) if i < len(answers) and answers[i] else ""
            for i in range(len(section.get("questions") or []))]


def _answer_blocks(section: Dict[str, Any]) -> List[str]:
    blocks = []
    for question, answer in zip(section.get("questions") or [], answers_of(section)):
        quoted = _quote(_truncate(answer, MESSAGE_BUDGET - 200)) if answer else "> —"
        blocks.append(f"**{question}**\n{_truncate(quoted, MESSAGE_BUDGET - 200)}")
    return blocks


# --------------------------------------------------------------------------- #
# The forum post
# --------------------------------------------------------------------------- #

def sanction_label(sanction: Dict[str, Any], locale: str) -> str:
    action = sanction.get("action") or "ban"
    if action == "ban" and sanction.get("expires_at"):
        action = "tempban"
    return t(f"{_P}.types.{action}", locale=locale)


def member_name(member: Dict[str, Any], user_id: int) -> str:
    """``**display name**badge``, per the verification-badge rule."""
    name = member.get("name") or str(user_id)
    badge = member.get("badge") or ""
    return f"**{discord.utils.escape_markdown(name)}**{format_verification_badge(badge)}"


def status_lines(appeal: Dict[str, Any], locale: str) -> List[str]:
    status = appeal.get("status") or "pending"
    lines = [_field("status", t(f"{_P}.card.status.{status}", locale=locale), locale)]
    if status not in ("accepted", "refused"):
        return lines
    if appeal.get("decided_by"):
        lines.append(_field("decided_by", f"<@{appeal['decided_by']}>", locale))
    decided_at = _date(appeal.get("decided_at"))
    if decided_at:
        lines.append(_field("decided_at", decided_at, locale))
    if status == "refused":
        reason = appeal.get("decision_reason")
        lines.append(_field(
            "decision_reason",
            f"`{discord.utils.escape_markdown(reason)}`" if reason
            else t(f"{_P}.card.no_reason", locale=locale), locale))
        again = _date(appeal.get("next_appeal_at"), "D")
        if again:
            lines.append(_field("next_appeal", again, locale))
    return lines


def build_post(appeal: Dict[str, Any], *, locale: str,
               mention_role_ids: Sequence[int] = ()) -> ui.LayoutView:
    """The first message of the forum post, in whatever state the appeal is.

    Role pings sit above the container (first post only), the decision buttons
    below it while the appeal is pending.
    """
    form = appeal.get("form") or {}
    member = form.get("member") or {}
    sanction = form.get("sanction") or {}
    user_id = int(appeal["user_id"])
    status = appeal.get("status") or "pending"

    who = [
        _field("member", f"<@{user_id}>", locale),
        _field("name", member_name(member, user_id), locale),
        _field("id", f"`{user_id}`", locale),
    ]
    what = [_field("type", sanction_label(sanction, locale), locale),
            _field("case", case_link(sanction.get("reference") or "N/A"), locale)]
    sanctioned_at = _date(sanction.get("created_at"))
    if sanctioned_at:
        what.append(_field("date", sanctioned_at, locale))
    if sanction.get("moderator_id"):
        what.append(_field("moderator", f"<@{sanction['moderator_id']}>", locale))
    reason = sanction.get("reason")
    what.append(_field(
        "reason", discord.utils.escape_mentions(_truncate(reason, 600)) if reason
        else t(f"{_P}.card.no_reason", locale=locale), locale))

    view = ui.LayoutView(timeout=None)
    if mention_role_ids:
        view.add_item(ui.TextDisplay(" ".join(f"<@&{rid}>" for rid in mention_role_ids)))
    view.add_item(_container(
        ui.TextDisplay(f"### {BALANCE} {t(f'{_P}.card.title', locale=locale)}"),
        ui.TextDisplay("\n".join(who)),
        ui.Separator(spacing=discord.SeparatorSpacing.small),
        ui.TextDisplay("\n".join(what)),
        ui.Separator(spacing=discord.SeparatorSpacing.small),
        ui.TextDisplay("\n".join(status_lines(appeal, locale))),
        ui.TextDisplay(f"-# {t(f'{_P}.card.footer', locale=locale)}"),
        accent=ACCENTS.get(status, COLORS["primary"]),
    ))
    if status == "pending":
        row = ui.ActionRow()
        row.add_item(AppealAcceptButton(str(appeal["id"]), locale=locale))
        row.add_item(AppealRefuseButton(str(appeal["id"]), locale=locale))
        row.add_item(AppealReasonButton(str(appeal["id"]), locale=locale))
        view.add_item(row)
    return view


def answer_views(appeal: Dict[str, Any], *, locale: str) -> List[ui.LayoutView]:
    """The answers, posted under the first message: one card per step, split
    when a step does not fit in a single message."""
    views: List[ui.LayoutView] = []
    for section in sections_of(appeal):
        heading = f"**{section['title']}**"
        chunk: List[str] = [heading]
        size = len(heading)
        chunks: List[List[str]] = []
        for block in _answer_blocks(section):
            if size + len(block) > MESSAGE_BUDGET and chunk != [heading] and chunk:
                chunks.append(chunk)
                chunk, size = [], 0
            chunk.append(block)
            size += len(block) + 1
        chunks.append(chunk)
        for parts in chunks:
            view = ui.LayoutView(timeout=None)
            view.add_item(_container(ui.TextDisplay("\n".join(parts)),
                                     accent=COLORS["primary"]))
            views.append(view)
    return views


# --------------------------------------------------------------------------- #
# DMs: decision and reminder (server language, like the sanction DM)
# --------------------------------------------------------------------------- #

def _link(url: str, label: str, *, emoji: Optional[str] = None) -> ui.Button:
    """A link button: no custom_id, nothing to register."""
    return ui.Button(style=discord.ButtonStyle.link, url=url, label=label[:80],
                     emoji=discord.PartialEmoji.from_str(emoji) if emoji else None)


def _page(appeal: Dict[str, Any]) -> str:
    from services.sanction_appeal_service import appeal_url

    return appeal_url(appeal["guild_id"], appeal["user_id"])


def _sent_by(locale: str, guild_name: str, guild_id: int) -> str:
    return "-# " + t("commands.moderation.dm.sent_by", locale=locale, guild=guild_name,
                     guild_id=guild_id,
                     guild_url=f"https://discord.com/channels/{guild_id}")


def decision_dm(appeal: Dict[str, Any], *, locale: str, guild_name: str,
                invite_url: Optional[str] = None) -> ui.LayoutView:
    accepted = appeal.get("status") == "accepted"
    sanction = (appeal.get("form") or {}).get("sanction") or {}
    key = "accepted" if accepted else "refused"
    lines = [f"### {DONE if accepted else UNDONE} {t(f'{_P}.dm.{key}_title', locale=locale)}",
             t(f"{_P}.dm.{key}_body", locale=locale)]
    if not accepted:
        reason = appeal.get("decision_reason")
        if reason:
            lines.append(_field("decision_reason",
                                discord.utils.escape_mentions(reason), locale))
        again = _date(appeal.get("next_appeal_at"), "D")
        if again:
            lines.append(_field("next_appeal", again, locale))
    lines.append(_field("case", case_link(sanction.get("reference") or "N/A"), locale))
    lines.append(_sent_by(locale, guild_name, int(appeal["guild_id"])))

    view = BaseView()
    container = _container(ui.TextDisplay("\n".join(lines)),
                           accent=ACCENTS["accepted" if accepted else "refused"])
    buttons = []
    if accepted and invite_url:
        buttons.append(_link(invite_url, t(f"{_P}.dm.rejoin", locale=locale)))
    buttons.append(_link(_page(appeal), t(f"{_P}.dm.open_page", locale=locale)))
    container.add_item(ui.ActionRow(*buttons))
    view.add_item(container)
    return view


def reminder_dm(appeal: Dict[str, Any], *, locale: str, guild_name: str) -> ui.LayoutView:
    sanction = (appeal.get("form") or {}).get("sanction") or {}
    reference = sanction.get("reference") or "N/A"
    guild_id = int(appeal["guild_id"])
    view = BaseView()
    view.add_item(_container(ui.TextDisplay("\n".join([
        f"### {BALANCE} {t(f'{_P}.dm.reminder_title', locale=locale)}",
        t(f"{_P}.dm.reminder_body", locale=locale),
        _field("case", case_link(reference), locale),
        _sent_by(locale, guild_name, guild_id),
    ])), accent=COLORS["primary"]))
    view.add_item(ui.ActionRow(_link(
        _page(appeal), t(f"{_P}.dm.appeal_again", locale=locale), emoji=BALANCE)))
    return view


def undelivered_card(invite_url: Optional[str], *, locale: str) -> ui.LayoutView:
    """Posted under an appeal when the member could not be DMed."""
    lines = [f"-# {t(f'{_P}.card.undelivered', locale=locale)}"]
    if invite_url:
        lines.append(t(f"{_P}.card.undelivered_invite", locale=locale, url=f"<{invite_url}>"))
    view = BaseView()
    view.add_item(_container(ui.TextDisplay("\n".join(lines)), accent=COLORS["neutral"]))
    return view


def appeal_row(guild_id: int, user_id: int, locale: str) -> ui.ActionRow:
    """The *Appeal* link added under a sanction DM."""
    from services.sanction_appeal_service import appeal_url

    return ui.ActionRow(_link(appeal_url(guild_id, user_id),
                              t(f"{_P}.dm.button", locale=locale), emoji=BALANCE))


# --------------------------------------------------------------------------- #
# Staff buttons
# --------------------------------------------------------------------------- #

async def _decide(interaction: discord.Interaction, appeal_id: str, *,
                  accept: bool, reason: Optional[str] = None) -> None:
    """Run the decision; the service redraws the post on success."""
    result = await _service(interaction.client).run_decide(
        interaction, appeal_id, accept=accept, reason=reason)
    if result.status != "ok":
        await reply_result(interaction, result, failed="lift_failed")


def _staff_button(appeal_id: str, verb: str, label_key: str, style: discord.ButtonStyle,
                  emoji: str, locale: str) -> ui.Button:
    return ui.Button(
        label=t(f"{_P}.card.{label_key}", locale=locale)[:80], style=style,
        emoji=discord.PartialEmoji.from_str(emoji),
        custom_id=f"{_CID}:{verb}:{appeal_id}")


class AppealAcceptButton(ui.DynamicItem[ui.Button], template=rf"{_CID}:accept:{_UUID}"):
    def __init__(self, appeal_id: str, *, locale: str = "en-US"):
        super().__init__(_staff_button(
            appeal_id, "accept", "accept", discord.ButtonStyle.success, DONE, locale))
        self.appeal_id = appeal_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["aid"])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await _decide(interaction, self.appeal_id, accept=True)


class AppealRefuseButton(ui.DynamicItem[ui.Button], template=rf"{_CID}:refuse:{_UUID}"):
    def __init__(self, appeal_id: str, *, locale: str = "en-US"):
        super().__init__(_staff_button(
            appeal_id, "refuse", "refuse", discord.ButtonStyle.secondary, UNDONE, locale))
        self.appeal_id = appeal_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["aid"])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await _decide(interaction, self.appeal_id, accept=False)


class AppealReasonButton(ui.DynamicItem[ui.Button], template=rf"{_CID}:refuse_reason:{_UUID}"):
    def __init__(self, appeal_id: str, *, locale: str = "en-US"):
        super().__init__(_staff_button(
            appeal_id, "refuse_reason", "refuse_reason", discord.ButtonStyle.danger,
            EDIT, locale))
        self.appeal_id = appeal_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["aid"])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        # Checked before the modal so nobody types a reason for nothing.
        code = await _service(interaction.client).can_open_refusal(
            interaction.guild, interaction.user, self.appeal_id)
        if code:
            await reply_error(interaction, code)
            return
        await interaction.response.send_modal(
            RefuseModal(self.appeal_id, locale=_locale(interaction)))


class RefuseModal(BaseModal):
    """Why the appeal is refused. The member reads it."""

    def __init__(self, appeal_id: str, *, locale: str):
        super().__init__(title=t(f"{_P}.refuse_modal.title", locale=locale)[:45],
                         timeout=None)
        self.appeal_id = appeal_id
        self.reason = ui.TextInput(
            style=discord.TextStyle.paragraph, max_length=MAX_ANSWER_LENGTH,
            required=True, custom_id=f"{_CID}:refuse_input")
        self.add_item(ui.Label(
            text=t(f"{_P}.refuse_modal.label", locale=locale)[:45],
            description=t(f"{_P}.refuse_modal.description", locale=locale)[:100],
            component=self.reason))

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await _decide(interaction, self.appeal_id, accept=False,
                      reason=self.reason.value.strip())


DYNAMIC_ITEMS = (AppealAcceptButton, AppealRefuseButton, AppealReasonButton)


class SanctionAppealPersistence(BaseView):
    """Marker view: registers the appeal's dynamic items at startup."""

    __persistent__ = True

    @classmethod
    def register_persistent(cls, bot) -> None:
        # Auth model: the appeal id is in the custom_id; every click re-checks
        # Ban Members or the module's reviewer roles.
        bot.add_dynamic_items(*DYNAMIC_ITEMS)
