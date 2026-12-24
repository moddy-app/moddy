"""
Configuration UI for the Recruitment module.

Screens: **home** (announcement channel and look, administrator roles,
retention, the positions) → **position** (details, forum, roles, open/closed,
order) → **form** (its steps) → **step** (its questions) → **question**.

Every change is saved at once and the announcement is redrawn. Every control is
a ``DynamicItem`` whose custom_id says what it edits, and each click re-reads
the configuration, so a panel left open (or a restart) behaves the same.

Reached by ``/config`` (Manage Server) and by ``/recruitment`` (the module's
administrator roles too). Only Manage Server chooses the administrator roles,
pauses or deletes the module.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Callable, Dict, List, Optional

import discord
from discord import ui

from cogs.error_handler import BaseModal, BaseView
from core.recruitment import rules
from moddy.ui import (
    ColorPicker,
    OverflowMenu,
    OverflowMenuActionItem,
    OverflowMenuActionItemStyle,
    OverflowMenuGroup,
)
from modules.configs._common import (
    ack,
    check_guild_perms,
    config_state,
    crumb,
    module_manage_button,
    open_main_config,
    quote,
    show,
    state_accent,
)
from modules.recruitment import FORUM_CHANNEL_TYPES, MODULE_ID, PANEL_CHANNEL_TYPES
from utils.emojis import (
    ADD, ASSIGNMENT, BACK, DELETE, EDIT, GREEN_STATUS, PERSON_ADD, RED_STATUS, VISIBILITY_OFF, WARNING,
)
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.modules.configs.recruitment")

_CID = "moddy:recruitment:cfg"
_P = "modules.recruitment.config"
_TARGET = r"(?P<pid>p_[0-9a-f]{8}|-):(?P<s>\d|-):(?P<q>\d|-)"
LISTED_QUESTION = 60


class Target:
    """What a control edits: a position, a step of its form, a question."""

    __slots__ = ("pid", "s", "q")

    def __init__(self, pid: Optional[str] = None, s: Optional[int] = None,
                 q: Optional[int] = None):
        self.pid, self.s, self.q = pid, s, q

    def __str__(self) -> str:
        return ":".join("-" if v is None else str(v) for v in (self.pid, self.s, self.q))

    @classmethod
    def parse(cls, match: re.Match) -> "Target":
        number = lambda v: None if v == "-" else int(v)  # noqa: E731
        return cls(None if match["pid"] == "-" else match["pid"],
                   number(match["s"]), number(match["q"]))


def _guarded(callback):
    async def wrapper(self, interaction: discord.Interaction):
        try:
            await callback(self, interaction)
        except Exception as e:  # noqa: BLE001
            from cogs.error_handler import report_component_error
            await report_component_error(interaction, e, self.__class__.__name__)
    return wrapper


def _md(text: str) -> str:
    return discord.utils.escape_mentions(discord.utils.escape_markdown(text or ""))


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _emoji(value: str) -> discord.PartialEmoji:
    return discord.PartialEmoji.from_str(value)


def _manage_guild(interaction: discord.Interaction) -> bool:
    perms = getattr(interaction.user, "guild_permissions", None)
    return bool(perms and perms.manage_guild)


# --------------------------------------------------------------------------- #
# Reading, authorizing, saving
# --------------------------------------------------------------------------- #

async def _load(client, guild_id: int) -> Dict[str, Any]:
    stored = await client.module_manager.get_module_config(guild_id, MODULE_ID,
                                                           raise_errors=True)
    return stored or {}


async def _authorize(interaction: discord.Interaction, stored: Dict[str, Any]) -> bool:
    """Manage Server or a module administrator role (re-read on every click)."""
    role_ids = [r.id for r in getattr(interaction.user, "roles", []) or []]
    if interaction.guild_id and rules.is_admin(
            rules.normalize_config(stored), manage_guild=_manage_guild(interaction),
            role_ids=role_ids):
        return True
    return await check_guild_perms(interaction)  # says why, and lets staff panels in


async def _render(interaction: discord.Interaction, config: Dict[str, Any],
                  stored: Dict[str, Any], screen: str, target: Target) -> None:
    locale = i18n.get_user_locale(interaction)
    view = build_screen(screen, target, config, stored=stored, locale=locale,
                        manage_guild=_manage_guild(interaction))
    await show(interaction, view)


async def open_screen(interaction: discord.Interaction, screen: str, target: Target) -> None:
    await ack(interaction)
    stored = await _load(interaction.client, interaction.guild_id)
    if not await _authorize(interaction, stored):
        return
    await _render(interaction, rules.normalize_config(stored), stored, screen, target)


async def save(interaction: discord.Interaction,
               change: Callable[[Dict[str, Any]], Optional[str]],
               screen: str, target: Target) -> None:
    """Apply ``change`` to the fresh config, save, redraw panel and screen.

    ``change`` may return the key of an error, in which case nothing is saved.
    """
    await ack(interaction)
    client = interaction.client
    stored = await _load(client, interaction.guild_id)
    if not await _authorize(interaction, stored):
        return
    locale = i18n.get_user_locale(interaction)
    config = rules.normalize_config(stored)
    problem = change(config)
    if problem:
        await interaction.followup.send(
            t(f"modules.recruitment.errors.{problem}", locale=locale), ephemeral=True)
        return
    ok, error = await client.module_manager.save_module_config(
        interaction.guild_id, MODULE_ID, rules.normalize_config(config),
        actor_id=interaction.user.id)
    if not ok:
        await interaction.followup.send(
            t("modules.config.save.error", locale=locale, error=error), ephemeral=True)
        return
    stored = await _load(client, interaction.guild_id)
    from services.recruitment_service import get_service
    client.spawn(get_service(client).publish_announcement(interaction.guild_id),
                 name="recruitment-announcement")
    await _render(interaction, rules.normalize_config(stored), stored, screen, target)


def _position(config: Dict[str, Any], target: Target) -> Optional[Dict[str, Any]]:
    return rules.position_by_id(config, target.pid or "")


def _section(config: Dict[str, Any], target: Target) -> Optional[Dict[str, Any]]:
    position = _position(config, target)
    if position is None or target.s is None or target.s >= len(position["sections"]):
        return None
    return position["sections"][target.s]


def _question(config: Dict[str, Any], target: Target) -> Optional[Dict[str, Any]]:
    section = _section(config, target)
    if section is None or target.q is None or target.q >= len(section["questions"]):
        return None
    return section["questions"][target.q]


def _move(items: List[Any], index: int, step: int) -> int:
    """Swap with the neighbour; the new index (unchanged at an end)."""
    other = index + step
    if not 0 <= other < len(items):
        return index
    items[index], items[other] = items[other], items[index]
    return other


# --------------------------------------------------------------------------- #
# Controls
# --------------------------------------------------------------------------- #

class CfgButton(ui.DynamicItem[ui.Button],
                template=rf"{_CID}:btn:(?P<action>[a-z_]+):{_TARGET}"):
    def __init__(self, action: str, target: Target, *, label: str = "",
                 emoji: Optional[str] = None,
                 style: discord.ButtonStyle = discord.ButtonStyle.secondary,
                 disabled: bool = False):
        super().__init__(ui.Button(
            label=label[:80] or None, emoji=_emoji(emoji) if emoji else None,
            style=style, disabled=disabled,
            custom_id=f"{_CID}:btn:{action}:{target}"))
        self.action, self.target = action, target

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["action"], Target.parse(match), label=item.label or "")

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        await BUTTONS[self.action](interaction, self.target)


class CfgMenuAction(ui.DynamicItem[OverflowMenuActionItem],
                    template=rf"{_CID}:menu:(?P<action>[a-z_]+):{_TARGET}"):
    """One action of a screen's "…" menu: the occasional and destructive ones."""

    def __init__(self, action: str, target: Target, *, label: str = "",
                 emoji: Optional[str] = None, danger: bool = False,
                 disabled: bool = False):
        super().__init__(OverflowMenuActionItem(
            label=label[:80] or "—", emoji=_emoji(emoji) if emoji else None,
            style=(OverflowMenuActionItemStyle.danger if danger
                   else OverflowMenuActionItemStyle.default),
            disabled=disabled, custom_id=f"{_CID}:menu:{action}:{target}"))
        self.action, self.target = action, target

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["action"], Target.parse(match), label=item.label or "")

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        await BUTTONS[self.action](interaction, self.target)


class CfgSelect(ui.DynamicItem[ui.Select],
                template=rf"{_CID}:sel:(?P<action>[a-z_]+):{_TARGET}"):
    def __init__(self, action: str, target: Target, *, options=None,
                 placeholder: str = "", item: Optional[ui.Select] = None):
        super().__init__(item or ui.Select(
            custom_id=f"{_CID}:sel:{action}:{target}", placeholder=placeholder[:150] or None,
            options=options or [discord.SelectOption(label="—", value="none")]))
        self.action, self.target = action, target

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["action"], Target.parse(match), item=item)

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        await SELECTS[self.action](interaction, self.target,
                                   list((interaction.data or {}).get("values") or []))


class CfgChannelSelect(ui.DynamicItem[ui.ChannelSelect],
                       template=rf"{_CID}:ch:(?P<action>[a-z_]+):{_TARGET}"):
    def __init__(self, action: str, target: Target, *, channel_types=None,
                 placeholder: str = "", default: Optional[int] = None,
                 item: Optional[ui.ChannelSelect] = None):
        if item is None:
            item = ui.ChannelSelect(
                custom_id=f"{_CID}:ch:{action}:{target}", min_values=0, max_values=1,
                channel_types=channel_types or PANEL_CHANNEL_TYPES,
                placeholder=placeholder[:150] or None)
            if default:
                item.default_values = [discord.Object(id=default)]
        super().__init__(item)
        self.action, self.target = action, target

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["action"], Target.parse(match), item=item)

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        await SELECTS[self.action](interaction, self.target,
                                   list((interaction.data or {}).get("values") or []))


class CfgRoleSelect(ui.DynamicItem[ui.RoleSelect],
                    template=rf"{_CID}:role:(?P<action>[a-z_]+):{_TARGET}"):
    def __init__(self, action: str, target: Target, *, max_values: int = 1,
                 placeholder: str = "", defaults: Optional[List[int]] = None,
                 item: Optional[ui.RoleSelect] = None):
        if item is None:
            item = ui.RoleSelect(
                custom_id=f"{_CID}:role:{action}:{target}", min_values=0,
                max_values=max_values, placeholder=placeholder[:150] or None)
            if defaults:
                item.default_values = [discord.Object(id=r) for r in defaults]
        super().__init__(item)
        self.action, self.target = action, target

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["action"], Target.parse(match), item=item)

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        await SELECTS[self.action](interaction, self.target,
                                   list((interaction.data or {}).get("values") or []))


# --------------------------------------------------------------------------- #
# Modals
# --------------------------------------------------------------------------- #

class _FieldsModal(BaseModal):
    """A modal of labelled fields; ``on_values`` gets them after submit."""

    def __init__(self, title: str, on_values: Callable):
        super().__init__(title=title[:45], timeout=None)
        self.on_values = on_values
        self.fields: Dict[str, Any] = {}

    def add_field(self, key: str, locale: str, component, *, described: bool = False):
        self.fields[key] = component
        self.add_item(ui.Label(
            text=t(f"{_P}.modals.{key}", locale=locale)[:45],
            description=(t(f"{_P}.modals.{key}_description", locale=locale)[:100]
                         if described else None),
            component=component))

    def add_text(self, key: str, locale: str, value: str, limit: int, *,
                 paragraph: bool = False, required: bool = False, described: bool = False):
        self.add_field(key, locale, ui.TextInput(
            style=discord.TextStyle.paragraph if paragraph else discord.TextStyle.short,
            default=value or None, max_length=limit, required=required,
            custom_id=f"{_CID}:field:{key}"), described=described)

    def add_radio(self, key: str, locale: str, choices, current: str):
        self.add_field(key, locale, ui.RadioGroup(required=True, options=[
            discord.RadioGroupOption(label=label[:100], value=value, default=value == current)
            for value, label in choices]))

    async def on_submit(self, interaction: discord.Interaction):
        values = {}
        for key, component in self.fields.items():
            value = component.value
            values[key] = value.strip() if isinstance(value, str) else value
        await self.on_values(interaction, values)


async def _open_modal(interaction: discord.Interaction, build: Callable) -> None:
    """Send the modal built from the fresh config (nothing is deferred first)."""
    stored = await _load(interaction.client, interaction.guild_id)
    if not await _authorize(interaction, stored):
        return
    modal = build(rules.normalize_config(stored), i18n.get_user_locale(interaction))
    if modal is None:
        await open_screen(interaction, "home", Target())
        return
    await interaction.response.send_modal(modal)


# --------------------------------------------------------------------------- #
# Home
# --------------------------------------------------------------------------- #

async def _set_channel(interaction, target, values):
    await save(interaction, lambda c: c.update(
        channel_id=int(values[0]) if values else None), "home", target)


async def _set_admin_roles(interaction, target, values):
    # Only Manage Server chooses who administers the module.
    if not await check_guild_perms(interaction):
        return
    await save(interaction, lambda c: c.update(
        admin_role_ids=[int(v) for v in values]), "home", target)


async def _set_retention(interaction, target, values):
    await save(interaction, lambda c: c.update(
        retention_days=int(values[0]) if values else rules.DEFAULT_RETENTION_DAYS),
        "home", target)


async def _announcement_modal(interaction, target):
    def build(config, locale):
        panel = config["panel"]

        async def done(modal_interaction, values):
            def change(c):
                url = values["image"]
                if url and not rules.valid_image_url(url):
                    return "image_url"
                color = values["color"]
                c["panel"].update(
                    title=values["title"], description=values["panel_description"],
                    color=color.value if color is not None else None, image_url=url or None,
                    style=values["style"] or "buttons")
            await save(modal_interaction, change, "home", target)

        modal = _FieldsModal(t(f"{_P}.modals.announcement", locale=locale), done)
        modal.add_text("title", locale, panel["title"], rules.MAX_PANEL_TITLE)
        modal.add_text("panel_description", locale, panel["description"],
                       rules.MAX_PANEL_DESCRIPTION, paragraph=True)
        modal.add_field("color", locale, ColorPicker(
            custom_id=f"{_CID}:field:color", required=False, default=panel["color"]))
        modal.add_text("image", locale, panel["image_url"] or "", rules.MAX_IMAGE_URL,
                       described=True)
        modal.add_radio("style", locale, [
            (s, t(f"{_P}.styles.{s}", locale=locale)) for s in rules.PANEL_STYLES],
            panel["style"])
        return modal

    await _open_modal(interaction, build)


async def _texts_modal(interaction, target):
    def build(config, locale):
        panel = config["panel"]

        async def done(modal_interaction, values):
            await save(modal_interaction, lambda c: c["panel"].update(
                button_label=values["button_label"],
                placeholder=values["placeholder"]), "home", target)

        modal = _FieldsModal(t(f"{_P}.modals.texts", locale=locale), done)
        modal.add_text("button_label", locale, panel["button_label"], rules.MAX_BUTTON_LABEL)
        modal.add_text("placeholder", locale, panel["placeholder"], rules.MAX_PLACEHOLDER)
        return modal

    await _open_modal(interaction, build)


async def _add_position(interaction, target):
    def build(config, locale):
        if len(config["positions"]) >= rules.MAX_POSITIONS:
            return None

        async def done(modal_interaction, values):
            position = rules.normalize_position(
                {"name": values["name"], "description": values["description"]})

            def change(c):
                if position is None:
                    return "name_required"
                if len(c["positions"]) >= rules.MAX_POSITIONS:
                    return None
                c["positions"].append(position)
            # The new position's screen; home if the name was refused.
            await save(modal_interaction, change,
                       "position" if position else "home",
                       Target(position["id"]) if position else Target())

        modal = _FieldsModal(t(f"{_P}.modals.new_position", locale=locale), done)
        modal.add_text("name", locale, "", rules.MAX_NAME, required=True)
        modal.add_text("description", locale, "", rules.MAX_DESCRIPTION, paragraph=True)
        return modal

    await _open_modal(interaction, build)


async def _pick_position(interaction, target, values):
    await open_screen(interaction, "position", Target(values[0] if values else None))


async def _back_main(interaction, target):
    if not await check_guild_perms(interaction):
        return
    await open_main_config(interaction)


async def _go_home(interaction, target):
    await open_screen(interaction, "home", Target())


# --------------------------------------------------------------------------- #
# Position
# --------------------------------------------------------------------------- #

async def _edit_position(interaction, target):
    def build(config, locale):
        position = _position(config, target)
        if position is None:
            return None

        async def done(modal_interaction, values):
            def change(c):
                current = _position(c, target)
                if current is None:
                    return None
                if not values["name"]:
                    return "name_required"
                places = values["places"]
                if places and not places.isdigit():
                    return "places_number"
                current.update(name=values["name"], description=values["description"],
                               conditions=values["conditions"],
                               places=int(places) if places else None)
            await save(modal_interaction, change, "position", target)

        modal = _FieldsModal(t(f"{_P}.modals.edit_position", locale=locale), done)
        modal.add_text("name", locale, position["name"], rules.MAX_NAME, required=True)
        modal.add_text("description", locale, position["description"],
                       rules.MAX_DESCRIPTION, paragraph=True)
        modal.add_text("conditions", locale, position["conditions"],
                       rules.MAX_CONDITIONS, paragraph=True)
        modal.add_text("places", locale, str(position["places"] or ""), 3, described=True)
        return modal

    await _open_modal(interaction, build)


def _position_flag(key: str):
    async def toggle(interaction, target):
        def change(config):
            position = _position(config, target)
            if position is None:
                return None
            position[key] = not position[key]
            if key == "open" and position["open"]:
                return rules.position_problem(position) and f"open_{rules.position_problem(position)}"
        await save(interaction, change, "position", target)
    return toggle


def _position_field(key: str, *, many: bool):
    async def set_value(interaction, target, values):
        def change(config):
            position = _position(config, target)
            if position is not None:
                ids = [int(v) for v in values]
                position[key] = ids if many else (ids[0] if ids else None)
        await save(interaction, change, "position", target)
    return set_value


def _move_position(step: int):
    async def move(interaction, target):
        def change(config):
            position = _position(config, target)
            if position is not None:
                _move(config["positions"], config["positions"].index(position), step)
        await save(interaction, change, "position", target)
    return move


async def _ask_delete_position(interaction, target):
    await open_screen(interaction, "delete_position", target)


async def _delete_position(interaction, target):
    def change(config):
        config["positions"] = [p for p in config["positions"] if p["id"] != target.pid]
    await save(interaction, change, "home", Target())


async def _go_position(interaction, target):
    await open_screen(interaction, "position", Target(target.pid))


async def _go_form(interaction, target):
    await open_screen(interaction, "form", Target(target.pid))


# --------------------------------------------------------------------------- #
# Steps and questions
# --------------------------------------------------------------------------- #

def _section_modal(locale: str, title: str, section: Dict[str, Any], done) -> _FieldsModal:
    modal = _FieldsModal(title, done)
    modal.add_text("section_title", locale, section.get("title", ""),
                   rules.MAX_SECTION_TITLE, required=True)
    modal.add_text("section_description", locale, section.get("description", ""),
                   rules.MAX_SECTION_DESCRIPTION, paragraph=True)
    return modal


async def _add_section(interaction, target):
    def build(config, locale):
        position = _position(config, target)
        if position is None or len(position["sections"]) >= rules.MAX_SECTIONS:
            return None
        index = len(position["sections"])

        async def done(modal_interaction, values):
            def change(c):
                current = _position(c, target)
                if current is None or not values["section_title"]:
                    return None
                current["sections"].append(
                    {"title": values["section_title"],
                     "description": values["section_description"], "questions": []})
            await save(modal_interaction, change, "section", Target(target.pid, index))

        return _section_modal(locale, t(f"{_P}.modals.new_section", locale=locale), {}, done)

    await _open_modal(interaction, build)


async def _edit_section(interaction, target):
    def build(config, locale):
        section = _section(config, target)
        if section is None:
            return None

        async def done(modal_interaction, values):
            def change(c):
                current = _section(c, target)
                if current is not None and values["section_title"]:
                    current.update(title=values["section_title"],
                                   description=values["section_description"])
            await save(modal_interaction, change, "section", target)

        return _section_modal(locale, t(f"{_P}.modals.edit_section", locale=locale),
                              section, done)

    await _open_modal(interaction, build)


async def _pick_section(interaction, target, values):
    await open_screen(interaction, "section",
                      Target(target.pid, int(values[0]) if values else 0))


def _move_section(step: int):
    async def move(interaction, target):
        await ack(interaction)
        config = rules.normalize_config(await _load(interaction.client, interaction.guild_id))
        position = _position(config, target)
        count = len(position["sections"]) if position else 0
        moved = target.s + step if 0 <= target.s + step < count else target.s

        def change(c):
            current = _position(c, target)
            if current is not None and target.s < len(current["sections"]):
                _move(current["sections"], target.s, step)
        await save(interaction, change, "section", Target(target.pid, moved))
    return move


async def _delete_section(interaction, target):
    def change(config):
        position = _position(config, target)
        if position is not None and target.s < len(position["sections"]):
            position["sections"].pop(target.s)
            # An open position left without a question stops taking applications.
            if rules.position_problem(position):
                position["open"] = False
    await save(interaction, change, "form", Target(target.pid))


async def _go_section(interaction, target):
    await open_screen(interaction, "section", Target(target.pid, target.s))


def _question_modal(locale: str, title: str, question: Dict[str, Any], done) -> _FieldsModal:
    modal = _FieldsModal(title, done)
    modal.add_text("question", locale, question.get("label", ""), rules.MAX_QUESTION,
                   required=True)
    modal.add_radio("type", locale, [
        (kind, t(f"{_P}.types.{kind}", locale=locale)) for kind in rules.QUESTION_TYPES],
        question.get("type", rules.DEFAULT_QUESTION_TYPE))
    modal.add_field("required", locale,
                    ui.Checkbox(default=question.get("required", True)))
    modal.add_text("choices", locale, "\n".join(question.get("choices") or []),
                   rules.MAX_CHOICES * (rules.MAX_CHOICE + 1), paragraph=True, described=True)
    return modal


def _read_question(values: Dict[str, Any]):
    """``(question, error key)`` from the modal's values."""
    kind = values["type"] or rules.DEFAULT_QUESTION_TYPE
    if kind in rules.CHOICE_TYPES and len(rules.normalize_choices(values["choices"])) < 2:
        return None, "choices_required"
    question = rules.normalize_question(
        {"label": values["question"], "type": kind, "required": bool(values["required"]),
         "choices": values["choices"]})
    return question, None if question else "question_required"


async def _add_question(interaction, target):
    def build(config, locale):
        section = _section(config, target)
        if section is None or len(section["questions"]) >= rules.MAX_QUESTIONS:
            return None

        async def done(modal_interaction, values):
            question, problem = _read_question(values)

            def change(c):
                current = _section(c, target)
                if problem:
                    return problem
                if current is not None:
                    current["questions"].append(question)
            await save(modal_interaction, change, "section", target)

        return _question_modal(locale, t(f"{_P}.modals.new_question", locale=locale), {}, done)

    await _open_modal(interaction, build)


async def _edit_question(interaction, target):
    def build(config, locale):
        question = _question(config, target)
        if question is None:
            return None

        async def done(modal_interaction, values):
            updated, problem = _read_question(values)

            def change(c):
                section = _section(c, target)
                if problem:
                    return problem
                if section is not None and target.q < len(section["questions"]):
                    section["questions"][target.q] = updated
            await save(modal_interaction, change, "question", target)

        return _question_modal(locale, t(f"{_P}.modals.edit_question", locale=locale),
                               question, done)

    await _open_modal(interaction, build)


async def _pick_question(interaction, target, values):
    await open_screen(interaction, "question",
                      Target(target.pid, target.s, int(values[0]) if values else 0))


def _move_question(step: int):
    async def move(interaction, target):
        await ack(interaction)
        config = rules.normalize_config(await _load(interaction.client, interaction.guild_id))
        section = _section(config, target)
        count = len(section["questions"]) if section else 0
        moved = target.q + step if 0 <= target.q + step < count else target.q

        def change(c):
            current = _section(c, target)
            if current is not None and target.q < len(current["questions"]):
                _move(current["questions"], target.q, step)
        await save(interaction, change, "question", Target(target.pid, target.s, moved))
    return move


async def _delete_question(interaction, target):
    def change(config):
        section = _section(config, target)
        position = _position(config, target)
        if section is not None and target.q < len(section["questions"]):
            section["questions"].pop(target.q)
            if rules.position_problem(position):
                position["open"] = False
    await save(interaction, change, "section", Target(target.pid, target.s))


BUTTONS = {
    "announcement": _announcement_modal, "texts": _texts_modal, "add_position": _add_position,
    "back_main": _back_main, "home": _go_home,
    "edit_position": _edit_position, "toggle_open": _position_flag("open"),
    "toggle_listed": _position_flag("listed"), "form": _go_form,
    "position_up": _move_position(-1), "position_down": _move_position(1),
    "ask_delete_position": _ask_delete_position, "delete_position": _delete_position,
    "position": _go_position,
    "add_section": _add_section, "edit_section": _edit_section,
    "section_up": _move_section(-1), "section_down": _move_section(1),
    "delete_section": _delete_section, "section": _go_section,
    "add_question": _add_question, "edit_question": _edit_question,
    "question_up": _move_question(-1), "question_down": _move_question(1),
    "delete_question": _delete_question,
}

SELECTS = {
    "channel": _set_channel, "admin_roles": _set_admin_roles, "retention": _set_retention,
    "pick_position": _pick_position,
    "forum": _position_field("forum_channel_id", many=False),
    "ping_roles": _position_field("ping_role_ids", many=True),
    "reviewer_roles": _position_field("reviewer_role_ids", many=True),
    "accepted_role": _position_field("accepted_role_id", many=False),
    "pick_section": _pick_section, "pick_question": _pick_question,
}


# --------------------------------------------------------------------------- #
# Screens
# --------------------------------------------------------------------------- #

def _fields(rows, locale: str) -> str:
    """``(label, value)`` rows quoted, with the language's own punctuation."""
    return "\n".join(t("modules.recruitment.card.field", locale=locale, label=label,
                       value=value.replace("\n", "\n> ")) for label, value in rows)


def _heading(container: ui.Container, locale: str, key: str, **values) -> None:
    container.add_item(ui.TextDisplay(
        f"**{t(f'{_P}.{key}.title', locale=locale)}**\n"
        f"-# {t(f'{_P}.{key}.description', locale=locale, **values)}"))


def _button(action: str, target: Target, key: str, locale: str, **kwargs) -> CfgButton:
    return CfgButton(action, target, label=t(f"{_P}.buttons.{key}", locale=locale), **kwargs)


def _back(action: str, target: Target, locale: str) -> CfgButton:
    return CfgButton(action, target, label=t("modules.config.buttons.back", locale=locale),
                     emoji=BACK)


def _separator() -> ui.Separator:
    return ui.Separator(spacing=discord.SeparatorSpacing.small)


def _status(position: Dict[str, Any], locale: str) -> str:
    """``Open`` / ``Closed``, plus ``Hidden`` when the announcement leaves it out."""
    text = t(f"{_P}.status.{'open' if position['open'] else 'closed'}", locale=locale)
    if not position["listed"]:
        text += f" · {t(f'{_P}.status.hidden', locale=locale)}"
    return text


def _dot(position: Dict[str, Any]) -> str:
    return GREEN_STATUS if position["open"] else RED_STATUS


def _add_entries(container: ui.Container, rows) -> None:
    """``(title, details)`` rows of a list, each its own block quote."""
    for title, details in rows:
        container.add_item(ui.TextDisplay(quote(f"**{title}**\n-# {details}")))


def _action(action: str, target: Target, key: str, locale: str, **kwargs) -> CfgMenuAction:
    return CfgMenuAction(action, target, label=t(f"{_P}.buttons.{key}", locale=locale),
                         **kwargs)


def _menu(moves, delete: CfgMenuAction) -> OverflowMenu:
    """The "…" menu of an entry: what rearranges it, then what removes it."""
    return OverflowMenu(OverflowMenuGroup(*moves), OverflowMenuGroup(delete))


def _position_entry(position: Dict[str, Any], locale: str):
    details = [f"{_dot(position)} {_status(position, locale)}"]
    if position["places"]:
        details.append(t("modules.recruitment.panel.places", locale=locale,
                         count=position["places"]))
    details.append(t(f"{_P}.form.count", locale=locale,
                     count=sum(len(s["questions"]) for s in position["sections"])))
    return _md(position["name"]), " · ".join(details)


def _home(config, *, stored, locale, manage_guild, target) -> ui.LayoutView:
    home = Target()
    state = config_state(stored) if stored else None
    container = ui.Container(accent_colour=state_accent(state))
    container.add_item(crumb(locale, MODULE_ID))
    container.add_item(ui.TextDisplay(f"### {PERSON_ADD} {t(f'{_P}.title', locale=locale)}"))
    container.add_item(ui.TextDisplay(t(f"{_P}.description", locale=locale)))
    container.add_item(_separator())

    _heading(container, locale, "channel")
    container.add_item(ui.ActionRow(CfgChannelSelect(
        "channel", home, channel_types=PANEL_CHANNEL_TYPES, default=config["channel_id"],
        placeholder=t(f"{_P}.channel.placeholder", locale=locale))))
    container.add_item(ui.ActionRow(
        _button("announcement", home, "announcement", locale, emoji=EDIT),
        _button("texts", home, "texts", locale, emoji=EDIT)))

    container.add_item(_separator())
    _heading(container, locale, "positions", max=rules.MAX_POSITIONS)
    positions = config["positions"]
    if positions:
        _add_entries(container, (_position_entry(p, locale) for p in positions))
        container.add_item(ui.ActionRow(CfgSelect(
            "pick_position", home,
            placeholder=t(f"{_P}.positions.placeholder", locale=locale),
            options=[discord.SelectOption(label=p["name"][:100], value=p["id"],
                                          description=_status(p, locale)[:100],
                                          emoji=_emoji(_dot(p)))
                     for p in positions])))
    container.add_item(ui.ActionRow(_button(
        "add_position", home, "add_position", locale, emoji=ADD,
        disabled=len(positions) >= rules.MAX_POSITIONS)))

    container.add_item(_separator())
    if manage_guild:
        _heading(container, locale, "admin_roles", max=rules.MAX_ADMIN_ROLES)
        container.add_item(ui.ActionRow(CfgRoleSelect(
            "admin_roles", home, max_values=rules.MAX_ADMIN_ROLES,
            defaults=config["admin_role_ids"],
            placeholder=t(f"{_P}.admin_roles.placeholder", locale=locale))))
    _heading(container, locale, "retention")
    container.add_item(ui.ActionRow(CfgSelect("retention", home, options=[
        discord.SelectOption(
            label=(t(f"{_P}.retention.days", locale=locale, count=days) if days
                   else t(f"{_P}.retention.forever", locale=locale)),
            value=str(days), default=days == config["retention_days"])
        for days in rules.RETENTION_CHOICES])))

    view = ui.LayoutView(timeout=None)
    view.add_item(container)
    if manage_guild:
        row = ui.ActionRow(_back("back_main", home, locale))
        if stored:
            row.add_item(module_manage_button(MODULE_ID, locale, state=state))
        view.add_item(row)
    return view


def _position_screen(config, *, stored, locale, manage_guild, target) -> ui.LayoutView:
    position = _position(config, target)
    here = Target(position["id"])
    index = config["positions"].index(position)
    container = ui.Container(accent_colour=state_accent(config_state(stored)))
    container.add_item(crumb(locale, MODULE_ID, _short(position["name"], 40)))
    container.add_item(ui.TextDisplay(f"### {_md(position['name'])}"))

    none = t(f"{_P}.none", locale=locale)
    details = [
        (t(f"{_P}.fields.status", locale=locale),
         f"{_dot(position)} {_status(position, locale)}"),
        (t(f"{_P}.fields.description", locale=locale),
         _md(position["description"]) or none),
        (t(f"{_P}.fields.conditions", locale=locale),
         _md(_short(position["conditions"], 300)) or none),
        (t(f"{_P}.fields.places", locale=locale), str(position["places"] or none)),
        (t(f"{_P}.fields.questions", locale=locale),
         str(sum(len(s["questions"]) for s in position["sections"]))),
    ]
    container.add_item(ui.TextDisplay(_fields(details, locale)))
    problem = rules.position_problem(position)
    if problem:
        container.add_item(ui.TextDisplay(
            f"-# {WARNING} {t(f'{_P}.problems.{problem}', locale=locale)}"))

    container.add_item(ui.ActionRow(
        _button("edit_position", here, "edit", locale, emoji=EDIT),
        _button("form", here, "form", locale, emoji=ASSIGNMENT),
        _button("toggle_open", here, "close" if position["open"] else "open", locale,
                style=(discord.ButtonStyle.secondary if position["open"]
                       else discord.ButtonStyle.success))))

    container.add_item(_separator())
    _heading(container, locale, "forum")
    container.add_item(ui.ActionRow(CfgChannelSelect(
        "forum", here, channel_types=FORUM_CHANNEL_TYPES,
        default=position["forum_channel_id"],
        placeholder=t(f"{_P}.forum.placeholder", locale=locale))))
    for action, key, field, many in (
            ("reviewer_roles", "reviewer_roles", "reviewer_role_ids", True),
            ("ping_roles", "ping_roles", "ping_role_ids", True),
            ("accepted_role", "accepted_role", "accepted_role_id", False)):
        _heading(container, locale, key, max=rules.MAX_ROLES)
        value = position[field]
        container.add_item(ui.ActionRow(CfgRoleSelect(
            action, here, max_values=rules.MAX_ROLES if many else 1,
            defaults=value if many else ([value] if value else []),
            placeholder=t(f"{_P}.{key}.placeholder", locale=locale))))

    view = ui.LayoutView(timeout=None)
    view.add_item(container)
    view.add_item(ui.ActionRow(_back("home", here, locale), _menu(
        (_action("position_up", here, "up", locale, disabled=index == 0),
         _action("position_down", here, "down", locale,
                 disabled=index == len(config["positions"]) - 1),
         _action("toggle_listed", here, "hide" if position["listed"] else "show", locale,
                 emoji=VISIBILITY_OFF if position["listed"] else None)),
        _action("ask_delete_position", here, "delete", locale, emoji=DELETE, danger=True))))
    return view


def _delete_screen(config, *, stored, locale, manage_guild, target) -> ui.LayoutView:
    position = _position(config, target)
    here = Target(position["id"])
    container = ui.Container(accent_colour=state_accent(config_state(stored)))
    container.add_item(crumb(locale, MODULE_ID, _short(position["name"], 40)))
    container.add_item(ui.TextDisplay(
        f"### {DELETE} {t(f'{_P}.delete.title', locale=locale)}"))
    container.add_item(ui.TextDisplay(
        t(f"{_P}.delete.description", locale=locale, position=_md(position["name"]))))
    view = ui.LayoutView(timeout=None)
    view.add_item(container)
    view.add_item(ui.ActionRow(
        _back("position", here, locale),
        _button("delete_position", here, "delete", locale, emoji=DELETE,
                style=discord.ButtonStyle.danger)))
    return view


def _form_screen(config, *, stored, locale, manage_guild, target) -> ui.LayoutView:
    position = _position(config, target)
    here = Target(position["id"])
    sections = position["sections"]
    container = ui.Container(accent_colour=state_accent(config_state(stored)))
    container.add_item(crumb(locale, MODULE_ID, _short(position["name"], 40),
                             t(f"{_P}.form.title", locale=locale)))
    container.add_item(ui.TextDisplay(
        f"### {ASSIGNMENT} {t(f'{_P}.form.title', locale=locale)}"))
    container.add_item(ui.TextDisplay(t(
        f"{_P}.form.description", locale=locale, sections=rules.MAX_SECTIONS,
        questions=rules.MAX_QUESTIONS)))
    container.add_item(_separator())
    if sections:
        _add_entries(container, (
            (f"{i + 1}. {_md(s['title'])}",
             t(f"{_P}.form.count", locale=locale, count=len(s["questions"])))
            for i, s in enumerate(sections)))
        container.add_item(ui.ActionRow(CfgSelect(
            "pick_section", here, placeholder=t(f"{_P}.form.placeholder", locale=locale),
            options=[discord.SelectOption(label=f"{i + 1}. {s['title']}"[:100], value=str(i))
                     for i, s in enumerate(sections)])))
    container.add_item(ui.ActionRow(_button(
        "add_section", here, "add_section", locale, emoji=ADD,
        disabled=len(sections) >= rules.MAX_SECTIONS)))
    view = ui.LayoutView(timeout=None)
    view.add_item(container)
    view.add_item(ui.ActionRow(_back("position", here, locale)))
    return view


def _section_screen(config, *, stored, locale, manage_guild, target) -> ui.LayoutView:
    position, section = _position(config, target), _section(config, target)
    here = Target(position["id"], target.s)
    questions = section["questions"]
    container = ui.Container(accent_colour=state_accent(config_state(stored)))
    container.add_item(crumb(locale, MODULE_ID, _short(position["name"], 30),
                             _short(section["title"], 30)))
    container.add_item(ui.TextDisplay(f"### {target.s + 1}. {_md(section['title'])}"))
    if section["description"]:
        container.add_item(ui.TextDisplay(_md(section["description"])))
    container.add_item(_separator())
    if questions:
        _add_entries(container, (
            (f"{i + 1}. {_md(_short(q['label'], LISTED_QUESTION))}",
             t(f"{_P}.types.{q['type']}", locale=locale)
             + ("" if q["required"] else f" · {t(f'{_P}.optional', locale=locale)}"))
            for i, q in enumerate(questions)))
        container.add_item(ui.ActionRow(CfgSelect(
            "pick_question", here,
            placeholder=t(f"{_P}.section.placeholder", locale=locale),
            options=[discord.SelectOption(
                label=_short(f"{i + 1}. {q['label']}", 100), value=str(i))
                for i, q in enumerate(questions)])))
    else:
        container.add_item(ui.TextDisplay(f"-# {t(f'{_P}.section.empty', locale=locale)}"))
    container.add_item(ui.ActionRow(
        _button("add_question", here, "add_question", locale, emoji=ADD,
                disabled=len(questions) >= rules.MAX_QUESTIONS),
        _button("edit_section", here, "edit_section", locale, emoji=EDIT)))
    view = ui.LayoutView(timeout=None)
    view.add_item(container)
    view.add_item(ui.ActionRow(_back("form", here, locale), _menu(
        (_action("section_up", here, "up", locale, disabled=target.s == 0),
         _action("section_down", here, "down", locale,
                 disabled=target.s == len(position["sections"]) - 1)),
        _action("delete_section", here, "delete", locale, emoji=DELETE, danger=True))))
    return view


def _question_screen(config, *, stored, locale, manage_guild, target) -> ui.LayoutView:
    position, section = _position(config, target), _section(config, target)
    question = _question(config, target)
    here = Target(position["id"], target.s, target.q)
    container = ui.Container(accent_colour=state_accent(config_state(stored)))
    container.add_item(crumb(locale, MODULE_ID, _short(position["name"], 30),
                             _short(section["title"], 30), str(target.q + 1)))
    container.add_item(ui.TextDisplay(f"### {_md(question['label'])}"))
    lines = [
        (t(f"{_P}.fields.type", locale=locale),
         t(f"{_P}.types.{question['type']}", locale=locale)),
        (t(f"{_P}.fields.required", locale=locale),
         t(f"{_P}.{'yes' if question['required'] else 'no'}", locale=locale)),
    ]
    if question["choices"]:
        lines.append((t(f"{_P}.fields.choices", locale=locale),
                      ", ".join(_md(c) for c in question["choices"])))
    container.add_item(ui.TextDisplay(_fields(lines, locale)))
    container.add_item(ui.ActionRow(
        _button("edit_question", here, "edit", locale, emoji=EDIT)))
    view = ui.LayoutView(timeout=None)
    view.add_item(container)
    view.add_item(ui.ActionRow(_back("section", here, locale), _menu(
        (_action("question_up", here, "up", locale, disabled=target.q == 0),
         _action("question_down", here, "down", locale,
                 disabled=target.q == len(section["questions"]) - 1)),
        _action("delete_question", here, "delete", locale, emoji=DELETE, danger=True))))
    return view


#: screen -> (builder, what has to exist for it)
_SCREENS = {
    "home": (_home, None),
    "position": (_position_screen, _position),
    "delete_position": (_delete_screen, _position),
    "form": (_form_screen, _position),
    "section": (_section_screen, _section),
    "question": (_question_screen, _question),
}


def build_screen(screen: str, target: Target, config: Dict[str, Any], *,
                 stored: Dict[str, Any], locale: str,
                 manage_guild: bool = True) -> ui.LayoutView:
    """One screen. What it edited may be gone (deleted elsewhere): back home."""
    builder, needs = _SCREENS[screen]
    if needs is not None and needs(config, target) is None:
        builder, target = _home, Target()
    return builder(config, stored=stored, locale=locale, manage_guild=manage_guild,
                   target=target)


def RecruitmentConfigView(bot, guild_id: int, user_id: int, locale: str = "en-US",
                          current_config: Optional[Dict[str, Any]] = None,
                          *, manage_guild: bool = True) -> ui.LayoutView:
    """The home screen, built the way ``/config`` builds every module panel."""
    stored = current_config or {}
    return build_screen("home", Target(), rules.normalize_config(stored), stored=stored,
                        locale=locale, manage_guild=manage_guild)


DYNAMIC_ITEMS = (CfgButton, CfgMenuAction, CfgSelect, CfgChannelSelect, CfgRoleSelect)


class RecruitmentConfigPersistence(BaseView):
    """Marker view: registers the panel's dynamic items at startup."""

    __persistent__ = True

    @classmethod
    def register_persistent(cls, bot) -> None:
        # Auth model: Manage Server or a module administrator role, re-read on
        # every click (the administrator roles themselves: Manage Server only).
        bot.add_dynamic_items(*DYNAMIC_ITEMS)
