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
    DONE, PENDING, PERSON_ADD, RED_STATUS, UNDONE, WARNING, format_verification_badge,
)
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.recruitment_views")

_P = "modules.recruitment"
_CID = "moddy:recruitment"
_UUID = r"(?P<aid>[0-9a-f\-]{36})"

# Components V2 caps a message at 4000 characters of text and 40 components.
MESSAGE_BUDGET = 3600
MESSAGE_ITEMS = 30
#: What a position may take on the announcement, so ten of them always fit.
PANEL_ENTRY_BUDGET = 260

ACCENTS = {
    "pending": COLORS["primary"],
    "accepted": COLORS["success"],
    "refused": COLORS["error"],
}
STATUS_ICONS = {"pending": PENDING, "accepted": DONE, "refused": UNDONE}
CLOSED_WITHOUT_DECISION = ("expired", "withdrawn")
CONDITION_ICONS = {"met": DONE, "unmet": UNDONE}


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
# Conditions, in words
# --------------------------------------------------------------------------- #

def _number(value: int) -> str:
    return f"{int(value):,}".replace(",", "\u202f")


def duration(days: int, locale: str) -> str:
    """``3 months`` / ``2 years`` / ``45 days``."""
    for unit, size in (("years", 365), ("months", 30), ("days", 1)):
        if days % size == 0 and (days >= size or unit == "days"):
            count = days // size
            form = "one" if count == 1 else "other"
            return t(f"{_P}.duration.{unit}_{form}", locale=locale, count=count)
    return str(days)


def _money(value: int, currency: Optional[Dict[str, Any]], locale: str) -> str:
    unit = (currency or {}).get("emoji") or (currency or {}).get("name") \
        or t(f"{_P}.conditions.coins", locale=locale)
    return f"{_number(value)} {unit}"


def condition_text(entry: Dict[str, Any], locale: str) -> str:
    """One condition as a sentence. ``entry``: a stored condition, or a report
    line carrying ``role_names`` / ``currency``."""
    kind = entry["type"]
    if kind == "custom":
        return _name(entry.get("text") or "")
    values: Dict[str, Any] = {}
    if kind == "level" or kind == "invites":
        values["count"] = _number(entry["min"])
    elif kind == "balance":
        values["amount"] = _money(entry["min"], entry.get("currency"), locale)
    elif kind in ("server_days", "account_days"):
        values["time"] = duration(entry["min"], locale)
    elif kind in ("role", "not_role"):
        names = entry.get("role_names")
        roles = ([f"**{_name(n)}**" for n in names] if names
                 else [f"<@&{r}>" for r in entry.get("role_ids") or []])
        values["roles"] = ", ".join(roles) or "—"
    elif kind == "no_sanction":
        if not entry["days"]:
            return t(f"{_P}.conditions.no_sanction_ever", locale=locale)
        values["time"] = duration(entry["days"], locale)
    elif kind == "cooldown":
        values["time"] = duration(entry["days"], locale)
    return t(f"{_P}.conditions.{kind}", locale=locale, **values)


def _current(entry: Dict[str, Any], locale: str, *, candidate: bool) -> str:
    """What the candidate has, after the condition it answers (the candidate
    only needs it where something is missing)."""
    value = entry.get("current")
    kind = entry["type"]
    if candidate and entry["status"] == "met":
        return ""
    if value is None or entry["status"] == "unknown":
        return ""
    if kind in ("server_days", "account_days"):
        text = duration(value, locale)
    elif kind == "balance":
        text = _money(value, entry.get("currency"), locale)
    elif kind == "cooldown":
        return ""
    else:
        text = _number(value)
    return f" · {t(f'{_P}.conditions.current', locale=locale, value=text)}"


def condition_line(entry: Dict[str, Any], locale: str, *, candidate: bool) -> str:
    """A condition and where the candidate stands. ``candidate``: the reader is
    the candidate, before sending."""
    status = entry["status"]
    text = condition_text(entry, locale)
    note = ""
    if entry["type"] == "custom":
        key = {"confirm": "to_confirm" if candidate else "confirmed",
               "unmet": "not_confirmed"}.get(status)
        note = f" · {t(f'{_P}.conditions.{key}', locale=locale)}" if key else ""
        icon = ""
    else:
        note = _current(entry, locale, candidate=candidate)
        if status == "unknown":
            note += f" · {t(f'{_P}.conditions.unknown', locale=locale)}"
        icon = CONDITION_ICONS.get(status, "")
    if status == "unmet" and not entry.get("strict", True):
        note += f" · {t(f'{_P}.conditions.optional', locale=locale)}"
    line = f"{icon} {text}" if icon else text
    return line + note


def _conditions_block(entries: Sequence[Dict[str, Any]], locale: str, *,
                      candidate: bool) -> str:
    title = f"**{t(f'{_P}.panel.conditions', locale=locale)}**"
    return "\n".join([title] + [condition_line(e, locale, candidate=candidate)
                                for e in entries])


# --------------------------------------------------------------------------- #
# The announcement
# --------------------------------------------------------------------------- #

def _facts_line(position: Dict[str, Any], locale: str, *, open_: bool,
                show_closed: bool = True) -> Optional[str]:
    """``2 places · closes <date>``, or ``Closed``."""
    facts = []
    places = position.get("places")
    if places:
        facts.append(t(f"{_P}.panel.places", locale=locale, count=places))
    closes = _date(position.get("closes_at"), "d")
    if open_ and closes:
        facts.append(t(f"{_P}.panel.closes", locale=locale, date=closes))
    if not open_ and show_closed:
        facts.append(f"{RED_STATUS} {t(f'{_P}.panel.closed', locale=locale)}")
    return f"-# {' · '.join(facts)}" if facts else None


def _panel_entry(position: Dict[str, Any], locale: str, *, open_: bool,
                 show_closed: bool = True) -> str:
    """One position: its name, what it is, how many places. ``show_closed``:
    false when a disabled button next to it already says so."""
    lines = [f"**{_name(position['name'])}**"]
    if position.get("description"):
        rows = [row for row in _truncate(position["description"],
                                         PANEL_ENTRY_BUDGET - 60).splitlines() if row.strip()]
        lines.append(discord.utils.escape_mentions(" ".join(rows)))
    facts = _facts_line(position, locale, open_=open_, show_closed=show_closed)
    if facts:
        lines.append(facts)
    return "\n".join(lines)


def build_announcement(config: Dict[str, Any], *, locale: str,
                       active: bool = True) -> ui.LayoutView:
    """The public message. ``active``: false while the module is paused, so
    every position reads as closed."""
    panel = config["panel"]
    positions = [p for p in config["positions"] if p["listed"]]
    opened = [p for p in positions if active and rules.takes_applications(p)]
    color = panel["color"] if panel["color"] is not None else COLORS["primary"]

    title = panel["title"] or t(f"{_P}.panel.default_title", locale=locale)
    items: List[ui.Item] = [ui.TextDisplay(f"### {PERSON_ADD} {_name(title)}")]
    description = panel["description"] or t(f"{_P}.panel.default_description", locale=locale)
    items.append(ui.TextDisplay(discord.utils.escape_mentions(description)))
    if panel["image_url"]:
        items.append(ui.MediaGallery(discord.MediaGalleryItem(panel["image_url"])))
    # A line between two positions while the message has room for them.
    spaced = len(positions) <= 6

    if panel["style"] == "select":
        items.append(_separator())
        for index, position in enumerate(positions):
            if index and spaced:
                items.append(_separator())
            items.append(ui.TextDisplay(
                _panel_entry(position, locale, open_=position in opened)))
        if opened:
            items.append(ui.ActionRow(PositionSelect(
                opened, placeholder=panel["placeholder"]
                or t(f"{_P}.panel.placeholder", locale=locale))))
    else:
        label = panel["button_label"] or t(f"{_P}.panel.apply", locale=locale)
        closed = t(f"{_P}.panel.closed", locale=locale)
        items.append(_separator())
        for index, position in enumerate(positions):
            open_ = position in opened
            if index and spaced:
                items.append(_separator())
            items.append(ui.Section(
                ui.TextDisplay(_panel_entry(position, locale, open_=open_, show_closed=False)),
                accessory=ApplyButton(position["id"], label=label if open_ else closed,
                                      disabled=not open_)))
    if not opened:
        items.append(ui.TextDisplay(f"-# {t(f'{_P}.panel.nothing_open', locale=locale)}"))

    view = ui.LayoutView(timeout=None)
    view.add_item(_container(*items, accent=color))
    return view


def apply_card(position: Dict[str, Any], url: str, *, locale: str,
               icon_url: Optional[str] = None,
               report: Sequence[Dict[str, Any]] = ()) -> ui.LayoutView:
    """Private answer to a click: the position, where the member stands on each
    condition, their own link. ``icon_url``: the server's icon."""
    header = [f"### {_name(position['name'])}"]
    if position.get("description"):
        header.append(discord.utils.escape_mentions(position["description"]))
    sections = rules.form_sections(position)
    questions = sum(len(s["questions"]) for s in sections)
    facts = [t(f"{_P}.panel.{key}{'_one' if count == 1 else ''}", locale=locale, count=count)
             for key, count in (("steps", len(sections)), ("questions", questions))]
    line = _facts_line(position, locale, open_=True)
    if line:
        facts.append(line[3:])
    header.append(f"-# {' · '.join(facts)}")
    head = ui.TextDisplay("\n".join(header))
    items: List[ui.Item] = [
        ui.Section(head, accessory=ui.Thumbnail(icon_url)) if icon_url else head]
    if report:
        items += [_separator(),
                  ui.TextDisplay(_conditions_block(report, locale, candidate=True))]
    items.append(_separator())
    blocked = any(e["strict"] and e["status"] == "unmet" for e in report)
    if blocked:
        items.append(ui.TextDisplay(t(f"{_P}.panel.blocked", locale=locale)))
    else:
        items += [ui.TextDisplay(f"-# {t(f'{_P}.panel.link_hint', locale=locale)}"),
                  ui.ActionRow(_link(url, t(f"{_P}.panel.open_form", locale=locale)))]
    view = BaseView()
    view.add_item(_container(*items, accent=COLORS["primary"]))
    return view


async def _answer_apply(interaction: discord.Interaction, position_id: str) -> None:
    await interaction.response.defer(ephemeral=True, thinking=True)
    code, position, url = await _service(interaction.client).prepare_application(
        interaction.guild, interaction.user, position_id)
    if code:
        view = error_card(code, _locale(interaction))
    else:
        service = _service(interaction.client)
        locale = _locale(interaction)
        report = await service.requirement_report(interaction.guild, interaction.user,
                                                  position)
        icon = interaction.guild.icon
        view = apply_card(position, url, locale=locale,
                          report=await service._described(interaction.guild, report, locale),
                          icon_url=icon.replace(size=128).url if icon else None)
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
    if question.get("type") == "scale" and text:
        return f"{text} / 5"
    return text


def _plain(text: str) -> str:
    """Someone's own words: no ping, no markdown of theirs."""
    return discord.utils.escape_mentions(discord.utils.escape_markdown(text.strip()))


def _answer_blocks(section: Dict[str, Any], locale: str) -> List[str]:
    """The question in small grey, the answer under it."""
    blocks = []
    answers = section.get("answers") or []
    for index, question in enumerate(section.get("questions") or []):
        answer = answer_text(question, answers[index] if index < len(answers) else "", locale)
        label = " ".join(str(question.get("label") or "").split())
        value = _truncate(_plain(answer), MESSAGE_BUDGET - 300) if answer else "—"
        blocks.append(f"-# {_name(label)}\n{value}")
    return blocks


def member_name(member: Dict[str, Any], user_id: int) -> str:
    """``**display name**badge``, per the verification-badge rule."""
    name = member.get("name") or str(user_id)
    badge = member.get("badge") or ""
    return f"**{discord.utils.escape_markdown(name)}**{format_verification_badge(badge)}"


def _reason_lines(reason: str, locale: str) -> List[str]:
    """The recruiter's own words, quoted under their label."""
    return [f"**{t(f'{_P}.card.fields.decision_reason', locale=locale)}**",
            _quote(_truncate(reason, 1000))]


def status_lines(application: Dict[str, Any], locale: str) -> List[str]:
    status = application.get("status") or "pending"
    label = t(f"{_P}.card.status.{status}", locale=locale)
    icon = STATUS_ICONS.get(status)
    lines = [f"{icon} **{label}**" if icon else f"**{label}**"]
    decided_at = _date(application.get("decided_at"), "R")
    if status in ("accepted", "refused") and application.get("decided_by"):
        lines[0] += " · " + t(f"{_P}.card.by", locale=locale,
                              user=f"<@{application['decided_by']}>",
                              date=decided_at or "")
    elif status in CLOSED_WITHOUT_DECISION and decided_at:
        lines[0] += f" · {decided_at}"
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

    who = [f"### {member_name(member, user_id)}",
           f"<@{user_id}> · `{user_id}`",
           f"{t(f'{_P}.card.title', locale=locale)} · "
           f"**{_name(position_of(application).get('name') or '—')}**"]
    received = _date(application.get("submitted_at"), "R")
    if received:
        who[-1] += f" · {received}"
    avatar = member.get("avatar_url")
    head = ui.TextDisplay("\n".join(who))
    items: List[ui.Item] = [
        ui.Section(head, accessory=ui.Thumbnail(avatar)) if avatar else head]
    entries = form.get("requirements") or []
    if entries:
        items += [_separator(),
                  ui.TextDisplay(_conditions_block(entries, locale, candidate=False))]
    items += [_separator(), ui.TextDisplay("\n".join(status_lines(application, locale)))]

    view = ui.LayoutView(timeout=None)
    if mention_role_ids:
        view.add_item(ui.TextDisplay(" ".join(f"<@&{rid}>" for rid in mention_role_ids)))
    view.add_item(_container(*items, accent=ACCENTS.get(status, COLORS["neutral"])))
    row = ui.ActionRow()
    if status == "pending":
        row.add_item(AcceptButton(str(application["id"]), locale=locale))
        row.add_item(RefuseButton(str(application["id"]), locale=locale))
    row.add_item(_link(dashboard_url, t(f"{_P}.card.dashboard", locale=locale)))
    view.add_item(row)
    return view


def answer_views(application: Dict[str, Any], *, locale: str) -> List[ui.LayoutView]:
    """The answers, posted under the first message. Several steps share one
    message while they fit; a long step is split."""
    messages: List[List[ui.Item]] = []
    items: List[ui.Item] = []
    size = 0

    def flush() -> None:
        nonlocal items, size
        if items:
            messages.append(items)
        items, size = [], 0

    sections = sections_of(application)
    for number, section in enumerate(sections, start=1):
        head = [f"-# {t(f'{_P}.card.step', locale=locale, index=number, total=len(sections))}",
                f"### {_name(section.get('title') or '')}"]
        if section.get("description"):
            head.append(discord.utils.escape_mentions(
                " ".join(section["description"].split())))
        heading = "\n".join(head)
        blocks = _answer_blocks(section, locale) or ["—"]
        whole = len(heading) + sum(len(b) + 2 for b in blocks)
        if items and (size + whole > MESSAGE_BUDGET or len(items) + 3 > MESSAGE_ITEMS):
            flush()
        if items:
            items.append(_separator())
        body = ""
        items.append(ui.TextDisplay(heading))
        size += len(heading)
        for block in blocks:
            if size + len(block) > MESSAGE_BUDGET and body:
                items.append(ui.TextDisplay(body))
                flush()
                body = ""
            body = f"{body}\n\n{block}" if body else block
            size += len(block) + 2
        items.append(ui.TextDisplay(body))
    flush()

    views = []
    for message in messages:
        view = ui.LayoutView(timeout=None)
        view.add_item(_container(*message, accent=COLORS["primary"]))
        views.append(view)
    return views


# --------------------------------------------------------------------------- #
# The candidate's DM (server language)
# --------------------------------------------------------------------------- #

def decision_dm(application: Dict[str, Any], *, locale: str, guild_name: str,
                url: Optional[str] = None) -> ui.LayoutView:
    """A decision, or an application closed without one. ``url``: the
    candidate's application page."""
    status = application.get("status")
    key = status if status in ("accepted", "expired") else "refused"
    guild_id = int(application["guild_id"])
    icon = STATUS_ICONS.get(key)
    title = t(f"{_P}.dm.{key}_title", locale=locale)
    body = t(f"{_P}.dm.{key}_body", locale=locale,
             server=_name(guild_name),
             position=_name(position_of(application).get("name") or "—"))
    items: List[ui.Item] = [
        ui.TextDisplay(f"### {f'{icon} ' if icon else ''}{title}\n{body}")]
    reason = application.get("decision_reason")
    if reason:
        items += [_separator(), ui.TextDisplay("\n".join(_reason_lines(reason, locale)))]
    items += [
        _separator(),
        ui.TextDisplay("-# " + t("commands.moderation.dm.sent_by", locale=locale,
                                 guild=guild_name, guild_id=guild_id,
                                 guild_url=f"https://discord.com/channels/{guild_id}")),
    ]
    if url:
        items.append(ui.ActionRow(_link(url, t(f"{_P}.dm.open_page", locale=locale))))
    view = BaseView()
    view.add_item(_container(*items, accent=ACCENTS.get(key, COLORS["neutral"])))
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
