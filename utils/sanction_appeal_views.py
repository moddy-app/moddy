"""Sanction Appeals — every card, button and modal.

**The member's side** (DM, in their own language): the *Appeal* button under
the sanction DM opens the server's form, one modal per step. Discord cannot
open a modal from a modal, so each step ends on a small card with *Next
step*; the last one ends on a summary to check, edit and send. The whole flow
lives in one card that is edited in place.

**The staff's side** (forum, in the server language): the post with the
sanction and the decision buttons, the answers below it.

Every button is a ``DynamicItem`` carrying an id: what it does and who may
use it is re-read on each click, so a card left for weeks behaves like a fresh
one. The modals are excluded from persistence like every other modal; a draft
is stored, so a restart costs nothing but one click.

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
    BACK, BALANCE, DONE, EDIT, NEXT, UNDONE,
    format_verification_badge,
)
from utils.i18n import i18n, t
from utils.sanction_cards import case_link

logger = logging.getLogger("moddy.sanction_appeal_views")

_P = "modules.sanction_appeals"
_CID = "moddy:sanction_appeals"
_UUID = r"(?P<aid>[0-9a-f\-]{36})"

# Components V2 caps a message at 4000 characters of text.
RECAP_BUDGET = 3000
MESSAGE_BUDGET = 3600
MIN_ANSWER_SHARE = 80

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


def _card(accent: int, title: str, body: str = "", *, emoji: str = BALANCE) -> ui.LayoutView:
    view = BaseView()
    text = f"### {emoji} {title}" + (f"\n{body}" if body else "")
    view.add_item(_container(ui.TextDisplay(text), accent=accent))
    return view


def error_card(code: str, locale: str, **values) -> ui.LayoutView:
    """An expected refusal, with the shared error look."""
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


def next_section(appeal: Dict[str, Any]) -> Optional[int]:
    """The first step still to be answered, or ``None`` when all are."""
    for index, section in enumerate(sections_of(appeal)):
        if not section.get("answers"):
            return index
    return None


def _answer_blocks(section: Dict[str, Any], share: Optional[int] = None) -> List[str]:
    blocks = []
    for question, answer in zip(section.get("questions") or [], answers_of(section)):
        if share:
            answer = _truncate(answer, share)
        quoted = _quote(_truncate(answer, MESSAGE_BUDGET - 200)) if answer else "> —"
        blocks.append(f"**{question}**\n{_truncate(quoted, MESSAGE_BUDGET - 200)}")
    return blocks


class SectionModal(BaseModal):
    """One step of the form: up to five questions.

    ``in_place`` says where the answer goes: ``True`` when the modal was opened
    from the flow card (edit it), ``False`` when it was opened from the sanction
    DM (send the card as a new message, never over the sanction itself).
    """

    def __init__(self, appeal: Dict[str, Any], index: int, *, locale: str, in_place: bool):
        section = sections_of(appeal)[index]
        super().__init__(title=section["title"][:45], timeout=None)
        self.appeal_id = str(appeal["id"])
        self.index = index
        self.in_place = in_place
        self.inputs: List[ui.TextInput] = []
        previous = answers_of(section)
        for number, question in enumerate(section["questions"][:5]):
            field = ui.TextInput(
                style=discord.TextStyle.paragraph,
                default=previous[number] or None,
                max_length=MAX_ANSWER_LENGTH,
                required=True,
                custom_id=f"{_CID}:answer:{number}",
            )
            self.inputs.append(field)
            short = len(question) <= 45
            self.add_item(ui.Label(
                text=question if short else t(f"{_P}.form.question_n", locale=locale,
                                              number=number + 1)[:45],
                description=None if short else question[:100],
                component=field,
            ))

    async def on_submit(self, interaction: discord.Interaction):
        if self.in_place:
            await interaction.response.defer()
        else:
            await interaction.response.defer(thinking=True)
        locale = _locale(interaction)
        service = _service(interaction.client)
        code, appeal = await service.save_answers(
            self.appeal_id, interaction.user.id, self.index,
            [field.value.strip() for field in self.inputs])
        if code:
            await reply_error(interaction, code)
            return
        following = next_section(appeal)
        view = (recap_card(appeal, locale) if following is None
                else step_card(appeal, following, locale))
        if self.in_place:
            await interaction.edit_original_response(view=view)
        else:
            await interaction.followup.send(view=view)


def step_card(appeal: Dict[str, Any], following: int, locale: str) -> ui.LayoutView:
    """Between two steps: what is done, what comes next."""
    sections = sections_of(appeal)
    view = BaseView()
    view.add_item(_container(
        ui.TextDisplay(
            f"### {BALANCE} "
            + t(f"{_P}.form.step_title", locale=locale,
                done=f"{following}/{len(sections)}")),
        ui.TextDisplay(t(f"{_P}.form.step_body", locale=locale,
                         section=f"**{sections[following]['title']}**")),
        accent=COLORS["primary"],
    ))
    row = ui.ActionRow()
    row.add_item(AppealNextButton(str(appeal["id"]), following, locale=locale))
    row.add_item(AppealCancelButton(str(appeal["id"]), locale=locale))
    view.add_item(row)
    return view


def recap_card(appeal: Dict[str, Any], locale: str) -> ui.LayoutView:
    """Every answer, to check before sending."""
    sections = sections_of(appeal)
    total = sum(len(a) for s in sections for a in answers_of(s))
    count = sum(len(s.get("questions") or []) for s in sections) or 1
    share = (max(MIN_ANSWER_SHARE, RECAP_BUDGET // count)
             if total > RECAP_BUDGET else None)

    container = _container(
        ui.TextDisplay(f"### {BALANCE} {t(f'{_P}.form.recap_title', locale=locale)}\n"
                       f"-# {t(f'{_P}.form.recap_body', locale=locale)}"),
        accent=COLORS["primary"],
    )
    for section in sections:
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        container.add_item(ui.TextDisplay(_truncate(
            f"**{section['title']}**\n" + "\n".join(_answer_blocks(section, share)),
            MESSAGE_BUDGET // len(sections) + 200)))
    container.add_item(ui.ActionRow(AppealEditSelect(
        str(appeal["id"]), [s["title"] for s in sections], locale=locale)))

    view = BaseView()
    view.add_item(container)
    row = ui.ActionRow()
    row.add_item(AppealConfirmButton(str(appeal["id"]), locale=locale))
    row.add_item(AppealCancelButton(str(appeal["id"]), locale=locale))
    view.add_item(row)
    return view


def sent_card(locale: str) -> ui.LayoutView:
    return _card(COLORS["success"], t(f"{_P}.form.sent_title", locale=locale),
                 t(f"{_P}.form.sent_body", locale=locale), emoji=DONE)


def cancelled_card(locale: str) -> ui.LayoutView:
    return _card(COLORS["neutral"], t(f"{_P}.form.cancelled_title", locale=locale),
                 t(f"{_P}.form.cancelled_body", locale=locale), emoji=UNDONE)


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
    if accepted and invite_url:
        # A link button: no custom_id, nothing to register.
        container.add_item(ui.ActionRow(ui.Button(
            style=discord.ButtonStyle.link, url=invite_url,
            label=t(f"{_P}.dm.rejoin", locale=locale)[:80])))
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
    view.add_item(ui.ActionRow(AppealStartButton(
        guild_id, reference, locale=locale, label_key="dm.appeal_again")))
    return view


def undelivered_card(invite_url: Optional[str], *, locale: str) -> ui.LayoutView:
    """Posted under an appeal when the member could not be DMed."""
    lines = [f"-# {t(f'{_P}.card.undelivered', locale=locale)}"]
    if invite_url:
        lines.append(t(f"{_P}.card.undelivered_invite", locale=locale, url=f"<{invite_url}>"))
    view = BaseView()
    view.add_item(_container(ui.TextDisplay("\n".join(lines)), accent=COLORS["neutral"]))
    return view


def start_row(guild_id: int, reference: str, locale: str) -> ui.ActionRow:
    """The *Appeal* row added under a sanction DM."""
    return ui.ActionRow(AppealStartButton(guild_id, reference, locale=locale))


# --------------------------------------------------------------------------- #
# Member buttons
# --------------------------------------------------------------------------- #

class AppealStartButton(
    ui.DynamicItem[ui.Button],
    template=rf"{_CID}:start:(?P<gid>\d{{1,20}}):(?P<ref>[A-Za-z0-9\-]{{1,32}})",
):
    """Opens the form (or resumes it). Keyed by server and case reference."""

    def __init__(self, guild_id: int, reference: str, *, locale: str = "en-US",
                 label_key: str = "dm.button"):
        super().__init__(ui.Button(
            label=t(f"{_P}.{label_key}", locale=locale)[:80],
            style=discord.ButtonStyle.secondary,
            emoji=discord.PartialEmoji.from_str(BALANCE),
            custom_id=f"{_CID}:start:{guild_id}:{reference}",
        ))
        self.guild_id = guild_id
        self.reference = reference

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(int(match["gid"]), match["ref"])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        # No defer: the first response has to be the modal.
        code, appeal, values = await _service(interaction.client).begin(
            self.guild_id, self.reference, interaction.user)
        locale = _locale(interaction)
        if code == "decided":
            await interaction.response.send_message(view=decision_dm(
                appeal, locale=locale, guild_name=values["guild_name"],
                invite_url=values.get("invite_url")))
            return
        if code:
            await reply_error(interaction, code, **values)
            return
        following = next_section(appeal)
        if following is None:
            await interaction.response.send_message(view=recap_card(appeal, locale))
            return
        await interaction.response.send_modal(
            SectionModal(appeal, following, locale=locale, in_place=False))


async def _open_section(interaction: discord.Interaction, appeal_id: str, index: int) -> None:
    code, appeal = await _service(interaction.client).draft(appeal_id, interaction.user.id)
    if code or not 0 <= index < len(sections_of(appeal)):
        await reply_error(interaction, code or "draft_gone")
        return
    await interaction.response.send_modal(
        SectionModal(appeal, index, locale=_locale(interaction), in_place=True))


class AppealNextButton(
    ui.DynamicItem[ui.Button],
    template=rf"{_CID}:next:{_UUID}:(?P<idx>\d)",
):
    def __init__(self, appeal_id: str, index: int, *, locale: str = "en-US"):
        super().__init__(ui.Button(
            label=t(f"{_P}.form.next", locale=locale)[:80],
            style=discord.ButtonStyle.primary,
            emoji=discord.PartialEmoji.from_str(NEXT),
            custom_id=f"{_CID}:next:{appeal_id}:{index}",
        ))
        self.appeal_id = appeal_id
        self.index = index

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["aid"], int(match["idx"]))

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        await _open_section(interaction, self.appeal_id, self.index)


class AppealEditSelect(ui.DynamicItem[ui.Select], template=rf"{_CID}:edit:{_UUID}"):
    """Reopens one step of the form from the summary."""

    def __init__(self, appeal_id: str, titles: Sequence[str] = ("—",), *,
                 locale: str = "en-US"):
        super().__init__(ui.Select(
            placeholder=t(f"{_P}.form.edit_placeholder", locale=locale)[:150],
            options=[discord.SelectOption(label=title[:100], value=str(i),
                                          emoji=discord.PartialEmoji.from_str(EDIT))
                     for i, title in enumerate(titles[:25])],
            custom_id=f"{_CID}:edit:{appeal_id}",
        ))
        self.appeal_id = appeal_id

    @classmethod
    async def from_custom_id(cls, interaction, item: ui.Select, match: re.Match):
        return cls(match["aid"])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        values = (interaction.data or {}).get("values") or ["0"]
        await _open_section(interaction, self.appeal_id, int(values[0]))


class AppealCancelButton(ui.DynamicItem[ui.Button], template=rf"{_CID}:cancel:{_UUID}"):
    def __init__(self, appeal_id: str, *, locale: str = "en-US"):
        super().__init__(ui.Button(
            label=t(f"{_P}.form.cancel", locale=locale)[:80],
            style=discord.ButtonStyle.secondary,
            emoji=discord.PartialEmoji.from_str(BACK),
            custom_id=f"{_CID}:cancel:{appeal_id}",
        ))
        self.appeal_id = appeal_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["aid"])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        code = await _service(interaction.client).cancel(self.appeal_id, interaction.user.id)
        if code:
            await reply_error(interaction, code)
            return
        await interaction.edit_original_response(view=cancelled_card(_locale(interaction)))


class AppealConfirmButton(ui.DynamicItem[ui.Button], template=rf"{_CID}:send:{_UUID}"):
    def __init__(self, appeal_id: str, *, locale: str = "en-US"):
        super().__init__(ui.Button(
            label=t(f"{_P}.form.send", locale=locale)[:80],
            style=discord.ButtonStyle.success,
            emoji=discord.PartialEmoji.from_str(DONE),
            custom_id=f"{_CID}:send:{appeal_id}",
        ))
        self.appeal_id = appeal_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["aid"])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        result = await _service(interaction.client).run_submit(interaction, self.appeal_id)
        if result.status != "ok":
            await reply_result(interaction, result, failed="post_failed")
            return
        await interaction.edit_original_response(view=sent_card(_locale(interaction)))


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


DYNAMIC_ITEMS = (
    AppealStartButton, AppealNextButton, AppealEditSelect, AppealCancelButton,
    AppealConfirmButton, AppealAcceptButton, AppealRefuseButton, AppealReasonButton,
)


class SanctionAppealPersistence(BaseView):
    """Marker view: registers the appeal's dynamic items at startup."""

    __persistent__ = True

    @classmethod
    def register_persistent(cls, bot) -> None:
        # Auth model: the ids are in the custom_id; a member button only works
        # on the clicker's own appeal, a staff button re-checks Ban Members or
        # the module's reviewer roles on every click.
        bot.add_dynamic_items(*DYNAMIC_ITEMS)
