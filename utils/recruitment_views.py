"""Recruitment — every card and button on Discord.

**The announcement** (public, server language): the listed positions, each with
an apply button, or one menu for all of them. A click answers privately with the
position's conditions and the member's own application link.

**The staff's side** (forum, server language): the post with the candidate and
the accept / refuse buttons, the answers below it.

Every button and menu is a ``DynamicItem``: what it may do is re-read on each
click, so a message posted weeks ago behaves like a fresh one.

See docs/features/RECRUITMENT.md.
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
from core.recruitment import rules
from utils.emojis import (
    ASSIGNMENT, DONE, PENDING, RED_STATUS, UNDONE, WARNING, format_verification_badge,
)
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.recruitment_views")

_P = "modules.recruitment"
_CID = "moddy:recruitment"
_UUID = r"(?P<aid>[0-9a-f\-]{36})"

# Components V2 caps a message at 4000 characters of text.
MESSAGE_BUDGET = 3600
#: What a position may take on the announcement, so ten of them always fit.
PANEL_ENTRY_BUDGET = 260

ACCENTS = {
    "pending": COLORS["primary"],
    "accepted": COLORS["success"],
    "refused": COLORS["error"],
}
STATUS_ICONS = {"pending": PENDING, "accepted": DONE, "refused": UNDONE}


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
    from services.recruitment_service import get_service
    return get_service(bot)


def _locale(interaction: discord.Interaction) -> str:
    return i18n.get_user_locale(interaction)


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: max(0, limit - 1)].rstrip() + "…"


def _quote(text: str) -> str:
    """Someone's own words as a block quote that cannot ping anyone."""
    text = discord.utils.escape_mentions(text.strip())
    # ">" without its space is not a quote: an empty line keeps both.
    return "\n".join(f"> {line}" for line in text.splitlines())


def _field(label_key: str, value: str, locale: str) -> str:
    """``> **Label:** value``."""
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


def _name(text: str) -> str:
    """A position or server name, as typed by the server: no markdown, no ping."""
    return discord.utils.escape_mentions(discord.utils.escape_markdown(text or ""))


def _container(*items, accent: int) -> ui.Container:
    return ui.Container(*items, accent_colour=discord.Colour(accent))


def _separator() -> ui.Separator:
    return ui.Separator(spacing=discord.SeparatorSpacing.small)


def _link(url: str, label: str) -> ui.Button:
    """A link button: no custom_id, nothing to register."""
    return ui.Button(style=discord.ButtonStyle.link, url=url, label=label[:80])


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


# --------------------------------------------------------------------------- #
# The announcement
# --------------------------------------------------------------------------- #

def _places_line(position: Dict[str, Any], locale: str) -> Optional[str]:
    places = position.get("places")
    return f"-# {t(f'{_P}.panel.places', locale=locale, count=places)}" if places else None


def _panel_entry(position: Dict[str, Any], locale: str, *, open_: bool) -> str:
    """One position as a quote block: its name, what it is, how many places."""
    lines = [f"**{_name(position['name'])}**"]
    if position.get("description"):
        rows = [row for row in _truncate(position["description"],
                                         PANEL_ENTRY_BUDGET - 60).splitlines() if row.strip()]
        # Three lines at most: every quoted line costs characters of the message.
        lines += rows[:2] + ([" ".join(rows[2:])] if rows[2:] else [])
    places = _places_line(position, locale)
    if places:
        lines.append(places)
    if not open_:
        lines.append(f"-# {RED_STATUS} {t(f'{_P}.panel.closed', locale=locale)}")
    return _quote("\n".join(lines))


def build_announcement(config: Dict[str, Any], *, locale: str,
                       active: bool = True) -> ui.LayoutView:
    """The public message. ``active``: false while the module is paused, so
    every position reads as closed."""
    panel = config["panel"]
    positions = [p for p in config["positions"] if p["listed"]]
    opened = [p for p in positions if active and rules.takes_applications(p)]
    color = panel["color"] if panel["color"] is not None else COLORS["primary"]

    title = panel["title"] or t(f"{_P}.panel.default_title", locale=locale)
    items: List[ui.Item] = [ui.TextDisplay(f"### {_name(title)}")]
    description = panel["description"] or t(f"{_P}.panel.default_description", locale=locale)
    items.append(ui.TextDisplay(discord.utils.escape_mentions(description)))
    if panel["image_url"]:
        items.append(ui.MediaGallery(discord.MediaGalleryItem(panel["image_url"])))
    items.append(_separator())

    if panel["style"] == "select":
        for position in positions:
            items.append(ui.TextDisplay(
                _panel_entry(position, locale, open_=position in opened)))
        if opened:
            items.append(ui.ActionRow(PositionSelect(
                opened, placeholder=panel["placeholder"]
                or t(f"{_P}.panel.placeholder", locale=locale))))
    else:
        label = panel["button_label"] or t(f"{_P}.panel.apply", locale=locale)
        closed = t(f"{_P}.panel.closed", locale=locale)
        for position in positions:
            open_ = position in opened
            items.append(ui.Section(
                ui.TextDisplay(_panel_entry(position, locale, open_=True)),
                accessory=ApplyButton(position["id"], label=label if open_ else closed,
                                      disabled=not open_)))
    if not opened:
        items.append(ui.TextDisplay(f"-# {t(f'{_P}.panel.nothing_open', locale=locale)}"))

    view = ui.LayoutView(timeout=None)
    view.add_item(_container(*items, accent=color))
    return view


def apply_card(position: Dict[str, Any], url: str, *, locale: str,
               icon_url: Optional[str] = None) -> ui.LayoutView:
    """Private answer to a click: the position, what applying takes, the
    member's own link. ``icon_url``: the server's icon."""
    header = [f"### {ASSIGNMENT} {_name(position['name'])}"]
    if position.get("description"):
        header.append(discord.utils.escape_mentions(position["description"]))
    head = ui.TextDisplay("\n".join(header))
    items: List[ui.Item] = [
        ui.Section(head, accessory=ui.Thumbnail(icon_url)) if icon_url else head,
        _separator(),
    ]

    sections = rules.form_sections(position)
    facts = [_field("steps", str(len(sections)), locale),
             _field("questions", str(sum(len(s["questions"]) for s in sections)), locale)]
    if position.get("places"):
        facts.append(_field("places", str(position["places"]), locale))
    items.append(ui.TextDisplay("\n".join(facts)))
    if position.get("conditions"):
        items.append(ui.TextDisplay(
            f"**{t(f'{_P}.panel.conditions', locale=locale)}**\n"
            + _quote(position["conditions"])))

    items += [
        _separator(),
        ui.TextDisplay(f"-# {t(f'{_P}.panel.link_hint', locale=locale)}"),
        ui.ActionRow(_link(url, t(f"{_P}.panel.open_form", locale=locale))),
    ]
    view = BaseView()
    view.add_item(_container(*items, accent=COLORS["primary"]))
    return view


async def _answer_apply(interaction: discord.Interaction, position_id: str) -> None:
    await interaction.response.defer(ephemeral=True, thinking=True)
    code, position, url = await _service(interaction.client).prepare_application(
        interaction.guild, interaction.user, position_id)
    icon = interaction.guild.icon if interaction.guild else None
    view = (error_card(code, _locale(interaction)) if code
            else apply_card(position, url, locale=_locale(interaction),
                            icon_url=icon.replace(size=128).url if icon else None))
    await interaction.followup.send(view=view, ephemeral=True)


class ApplyButton(ui.DynamicItem[ui.Button],
                  template=rf"{_CID}:apply:(?P<pid>p_[0-9a-f]{{8}})"):
    def __init__(self, position_id: str, *, label: str = "Apply", disabled: bool = False):
        super().__init__(ui.Button(
            label=label[:80], disabled=disabled,
            style=discord.ButtonStyle.secondary if disabled else discord.ButtonStyle.primary,
            custom_id=f"{_CID}:apply:{position_id}"))
        self.position_id = position_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["pid"])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        await _answer_apply(interaction, self.position_id)


class PositionSelect(ui.DynamicItem[ui.Select], template=rf"{_CID}:pick"):
    def __init__(self, positions: Sequence[Dict[str, Any]] = (), *, placeholder: str = "",
                 item: Optional[ui.Select] = None):
        super().__init__(item or ui.Select(
            custom_id=f"{_CID}:pick", placeholder=placeholder[:150] or None,
            options=[discord.SelectOption(
                label=p["name"][:100], value=p["id"],
                description=_truncate(" ".join(p["description"].split()), 100) or None)
                for p in positions] or [discord.SelectOption(label="—", value="none")]))

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(item=item)

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        values = self.item.values or (interaction.data or {}).get("values") or []
        await _answer_apply(interaction, values[0] if values else "")


# --------------------------------------------------------------------------- #
# The forum post
# --------------------------------------------------------------------------- #

def position_of(application: Dict[str, Any]) -> Dict[str, Any]:
    return (application.get("form") or {}).get("position") or {}


def sections_of(application: Dict[str, Any]) -> List[Dict[str, Any]]:
    return (application.get("form") or {}).get("sections") or []


def answer_text(question: Dict[str, Any], answer: Any, locale: str) -> str:
    """One stored answer as shown to the staff ("" when left blank)."""
    if isinstance(answer, list):
        return ", ".join(str(a) for a in answer)
    text = str(answer or "")
    if question.get("type") == "yes_no" and text in rules.YES_NO:
        return t(f"{_P}.answers.{text}", locale=locale)
    return text


def _answer_blocks(section: Dict[str, Any], locale: str) -> List[str]:
    blocks = []
    answers = section.get("answers") or []
    for index, question in enumerate(section.get("questions") or []):
        answer = answer_text(question, answers[index] if index < len(answers) else "", locale)
        quoted = _quote(_truncate(answer, MESSAGE_BUDGET - 300)) if answer else "> —"
        blocks.append(f"**{_name(question.get('label') or '')}**\n"
                      f"{_truncate(quoted, MESSAGE_BUDGET - 300)}")
    return blocks


def member_name(member: Dict[str, Any], user_id: int) -> str:
    """``**display name**badge``, per the verification-badge rule."""
    name = member.get("name") or str(user_id)
    badge = member.get("badge") or ""
    return f"**{discord.utils.escape_markdown(name)}**{format_verification_badge(badge)}"


def _reason_lines(reason: str, locale: str) -> List[str]:
    """The recruiter's own words, quoted under their label."""
    return [_field("decision_reason", "", locale).rstrip(), _quote(_truncate(reason, 1000))]


def status_lines(application: Dict[str, Any], locale: str) -> List[str]:
    status = application.get("status") or "pending"
    label = t(f"{_P}.card.status.{status}", locale=locale)
    lines = [_field("status", f"{STATUS_ICONS.get(status, PENDING)} {label}", locale)]
    if status not in ("accepted", "refused"):
        return lines
    if application.get("decided_by"):
        lines.append(_field("decided_by", f"<@{application['decided_by']}>", locale))
    decided_at = _date(application.get("decided_at"))
    if decided_at:
        lines.append(_field("decided_at", decided_at, locale))
    reason = application.get("decision_reason")
    if reason:
        lines += _reason_lines(reason, locale)
    return lines


def build_post(application: Dict[str, Any], *, locale: str, dashboard_url: str,
               mention_role_ids: Sequence[int] = ()) -> ui.LayoutView:
    """The first message of the forum post, in whatever state it is."""
    form = application.get("form") or {}
    member = form.get("member") or {}
    user_id = int(application["user_id"])
    status = application.get("status") or "pending"

    who = "\n".join([
        _field("member", f"<@{user_id}>", locale),
        _field("name", member_name(member, user_id), locale),
        _field("id", f"`{user_id}`", locale),
    ])
    what = [_field("position", _name(position_of(application).get("name") or "—"), locale)]
    received = _date(application.get("submitted_at"))
    if received:
        what.append(_field("received", received, locale))

    avatar = member.get("avatar_url")
    identity = (ui.Section(ui.TextDisplay(who), accessory=ui.Thumbnail(avatar)) if avatar
                else ui.TextDisplay(who))

    view = ui.LayoutView(timeout=None)
    if mention_role_ids:
        view.add_item(ui.TextDisplay(" ".join(f"<@&{rid}>" for rid in mention_role_ids)))
    view.add_item(_container(
        ui.TextDisplay(f"### {ASSIGNMENT} {t(f'{_P}.card.title', locale=locale)}"),
        identity,
        _separator(),
        ui.TextDisplay("\n".join(what)),
        _separator(),
        ui.TextDisplay("\n".join(status_lines(application, locale))),
        ui.TextDisplay(f"-# {t(f'{_P}.card.footer', locale=locale)}"),
        accent=ACCENTS.get(status, COLORS["primary"]),
    ))
    row = ui.ActionRow()
    if status == "pending":
        row.add_item(AcceptButton(str(application["id"]), locale=locale))
        row.add_item(RefuseButton(str(application["id"]), locale=locale))
    row.add_item(_link(dashboard_url, t(f"{_P}.card.dashboard", locale=locale)))
    view.add_item(row)
    return view


def answer_views(application: Dict[str, Any], *, locale: str) -> List[ui.LayoutView]:
    """The answers, posted under the first message: one card per step, split
    when a step does not fit in a single message."""
    views: List[ui.LayoutView] = []
    sections = sections_of(application)
    for number, section in enumerate(sections, start=1):
        head = [f"-# {t(f'{_P}.card.step', locale=locale, index=number, total=len(sections))}",
                f"### {_name(section.get('title') or '')}"]
        if section.get("description"):
            head.append("-# " + discord.utils.escape_mentions(
                " ".join(section["description"].split())))
        heading = "\n".join(head)

        chunk: List[str] = []
        size = len(heading)
        chunks: List[List[str]] = []
        for block in _answer_blocks(section, locale):
            if chunk and size + len(block) > MESSAGE_BUDGET:
                chunks.append(chunk)
                chunk, size = [], 0
            chunk.append(block)
            size += len(block) + 1
        chunks.append(chunk)

        for index, parts in enumerate(chunks):
            items: List[ui.Item] = []
            if index == 0:
                items += [ui.TextDisplay(heading), _separator()]
            items.append(ui.TextDisplay("\n".join(parts) or "> —"))
            view = ui.LayoutView(timeout=None)
            view.add_item(_container(*items, accent=COLORS["primary"]))
            views.append(view)
    return views


# --------------------------------------------------------------------------- #
# The candidate's DM (server language)
# --------------------------------------------------------------------------- #

def decision_dm(application: Dict[str, Any], *, locale: str, guild_name: str,
                url: Optional[str] = None) -> ui.LayoutView:
    """``url``: the candidate's application page."""
    accepted = application.get("status") == "accepted"
    key = "accepted" if accepted else "refused"
    guild_id = int(application["guild_id"])
    fields = [_field("server", _name(guild_name), locale),
              _field("position", _name(position_of(application).get("name") or "—"), locale)]
    reason = application.get("decision_reason")
    if reason:
        fields += _reason_lines(reason, locale)
    items: List[ui.Item] = [
        ui.TextDisplay(f"### {DONE if accepted else UNDONE} "
                       f"{t(f'{_P}.dm.{key}_title', locale=locale)}\n"
                       f"{t(f'{_P}.dm.{key}_body', locale=locale)}"),
        _separator(),
        ui.TextDisplay("\n".join(fields)),
        _separator(),
        ui.TextDisplay("-# " + t("commands.moderation.dm.sent_by", locale=locale,
                                 guild=guild_name, guild_id=guild_id,
                                 guild_url=f"https://discord.com/channels/{guild_id}")),
    ]
    if url:
        items.append(ui.ActionRow(_link(url, t(f"{_P}.dm.open_page", locale=locale))))
    view = BaseView()
    view.add_item(_container(*items, accent=ACCENTS[key]))
    return view


def undelivered_card(*, locale: str) -> ui.LayoutView:
    """Posted under an application when the candidate could not be DMed."""
    view = BaseView()
    view.add_item(_container(
        ui.TextDisplay(f"-# {WARNING} {t(f'{_P}.card.undelivered', locale=locale)}"),
        accent=COLORS["neutral"]))
    return view


# --------------------------------------------------------------------------- #
# Staff buttons
# --------------------------------------------------------------------------- #

async def _decide(interaction: discord.Interaction, application_id: str, *,
                  accept: bool, reason: Optional[str]) -> None:
    """Run the decision; the service redraws the post on success."""
    result = await _service(interaction.client).run_decide(
        interaction, application_id, accept=accept, reason=reason)
    if result.status == "failed":
        await reply_error(interaction, "role_refused")
    elif result.status != "ok":
        await reply_error(interaction, result.reason or "actions.reasons.internal",
                          **result.reason_vars)


class DecisionModal(BaseModal):
    """An optional reason, told to the candidate."""

    def __init__(self, application_id: str, *, accept: bool, locale: str):
        verb = "accept" if accept else "refuse"
        super().__init__(title=t(f"{_P}.decision_modal.{verb}_title", locale=locale)[:45],
                         timeout=None)
        self.application_id = application_id
        self.accept = accept
        self.reason = ui.TextInput(
            style=discord.TextStyle.paragraph, max_length=rules.MAX_REASON,
            required=False, custom_id=f"{_CID}:reason")
        self.add_item(ui.Label(
            text=t(f"{_P}.decision_modal.label", locale=locale)[:45],
            description=t(f"{_P}.decision_modal.description", locale=locale)[:100],
            component=self.reason))

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await _decide(interaction, self.application_id, accept=self.accept,
                      reason=self.reason.value.strip() or None)


async def _open_decision(interaction: discord.Interaction, application_id: str,
                         *, accept: bool) -> None:
    # Checked before the modal so nobody types a reason for nothing.
    code = await _service(interaction.client).decision_problem(
        interaction.guild, interaction.user, application_id)
    if code:
        await reply_error(interaction, code)
        return
    await interaction.response.send_modal(
        DecisionModal(application_id, accept=accept, locale=_locale(interaction)))


class AcceptButton(ui.DynamicItem[ui.Button], template=rf"{_CID}:accept:{_UUID}"):
    def __init__(self, application_id: str, *, locale: str = "en-US"):
        super().__init__(ui.Button(
            label=t(f"{_P}.card.accept", locale=locale)[:80],
            style=discord.ButtonStyle.success, emoji=discord.PartialEmoji.from_str(DONE),
            custom_id=f"{_CID}:accept:{application_id}"))
        self.application_id = application_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["aid"])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        await _open_decision(interaction, self.application_id, accept=True)


class RefuseButton(ui.DynamicItem[ui.Button], template=rf"{_CID}:refuse:{_UUID}"):
    def __init__(self, application_id: str, *, locale: str = "en-US"):
        super().__init__(ui.Button(
            label=t(f"{_P}.card.refuse", locale=locale)[:80],
            style=discord.ButtonStyle.danger, emoji=discord.PartialEmoji.from_str(UNDONE),
            custom_id=f"{_CID}:refuse:{application_id}"))
        self.application_id = application_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["aid"])

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        await _open_decision(interaction, self.application_id, accept=False)


DYNAMIC_ITEMS = (ApplyButton, PositionSelect, AcceptButton, RefuseButton)


class RecruitmentPersistence(BaseView):
    """Marker view: registers the recruitment's dynamic items at startup."""

    __persistent__ = True

    @classmethod
    def register_persistent(cls, bot) -> None:
        # Auth model: the position or application id is in the custom_id. Anyone
        # may ask for their own application link; every decision re-checks the
        # module's administrator and recruiter roles.
        bot.add_dynamic_items(*DYNAMIC_ITEMS)
