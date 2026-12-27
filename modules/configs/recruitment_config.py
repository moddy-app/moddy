"""
Configuration UI for the Recruitment module.

Screens: **home** (announcement, positions) → **settings** (administrator roles,
retention, unanswered applications), or a **position** (open/closed, order),
split in four: **presentation** (name, places, closing), **conditions** →
**condition**, **form** → **step** → **question**, **applications** (forum,
roles, grade given).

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
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

import discord
from discord import ui

from cogs.error_handler import BaseModal, BaseView
from core.recruitment import requirements as conditions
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
    open_parent_config,
    show,
    state_accent,
)
from modules.recruitment import (
    FORUM_CHANNEL_TYPES, MODULE_ID, PANEL_CHANNEL_TYPES, may_hand_out,
)
from services import recruitment_requirements as facts_service
from utils.emojis import (
    ADD, ASSIGNMENT, BACK, DELETE, EDIT, PERSON_ADD, SETTINGS, VISIBILITY_OFF, WARNING,
)
from utils.i18n import i18n, t
from utils.recruitment_views import condition_text, duration
from utils.staff_icons import icon as staff_icon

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


def _grades(guild, staff: Optional[Dict[str, Any]]) -> List[tuple]:
    """``(grade id, role name, pole name)`` of the staff hierarchy, if any."""
    staff = staff or {}
    poles = {p.get("id"): p.get("name") for p in staff.get("poles") or []}
    out = []
    for ladder in staff.get("ladders") or []:
        for grade in ladder.get("grades") or []:
            role = guild.get_role(int(grade.get("role_id") or 0))
            if role is not None and grade.get("id"):
                out.append((grade["id"], role.name, poles.get(ladder.get("pole_id")) or ""))
    return out[:50]


async def _context(interaction: discord.Interaction, screen: str) -> Dict[str, Any]:
    """What a screen needs to know about the server beyond the config."""
    guild = interaction.guild
    ctx: Dict[str, Any] = {}
    if guild is None:
        return ctx
    client = interaction.client
    if screen in ("conditions", "condition"):
        ctx["unavailable"] = await facts_service.unavailable_types(client, guild)
        ctx["currency"] = await facts_service.currency_info(
            client, guild.id, i18n.get_user_locale(interaction))
    if screen == "applications":
        ctx["grades"] = _grades(guild, await client.module_manager.get_module_config(
            guild.id, "staff"))
    return ctx


async def _render(interaction: discord.Interaction, config: Dict[str, Any],
                  stored: Dict[str, Any], screen: str, target: Target) -> None:
    locale = i18n.get_user_locale(interaction)
    view = build_screen(screen, target, config, stored=stored, locale=locale,
                        manage_guild=_manage_guild(interaction),
                        ctx=await _context(interaction, screen))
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


async def _refuse_above(interaction: discord.Interaction) -> None:
    await interaction.response.send_message(
        t("modules.recruitment.errors.staff_role_above_you",
          locale=i18n.get_user_locale(interaction)), ephemeral=True)


async def _set_accepted_role(interaction, target, values):
    role_id = int(values[0]) if values else None
    stored = await _load(interaction.client, interaction.guild_id)
    position = _position(rules.normalize_config(stored), target) or {}
    if role_id and role_id != position.get("accepted_role_id") \
            and not may_hand_out(interaction.guild, interaction.user, role_id):
        await _refuse_above(interaction)
        return
    await _position_field("accepted_role_id", many=False)(interaction, target, values)


async def _set_grade(interaction, target, values):
    grade_id = values[0] if values and values[0] != "none" else None
    if grade_id:
        staff = await interaction.client.module_manager.get_module_config(
            interaction.guild_id, "staff") or {}
        role_id = next((int(g.get("role_id") or 0)
                        for ladder in staff.get("ladders") or []
                        for g in ladder.get("grades") or [] if g.get("id") == grade_id), 0)
        if not may_hand_out(interaction.guild, interaction.user, role_id):
            await _refuse_above(interaction)
            return

    def change(config):
        position = _position(config, target)
        if position is not None:
            position["grade_id"] = grade_id
    await save(interaction, change, "applications", target)


# --------------------------------------------------------------------------- #
# Conditions
# --------------------------------------------------------------------------- #

_UNITS = (("days", 1), ("months", 30), ("years", 365))


def _condition(config: Dict[str, Any], target: Target) -> Optional[Dict[str, Any]]:
    position = _position(config, target)
    if position is None or target.q is None or target.q >= len(position["requirements"]):
        return None
    return position["requirements"][target.q]


def _condition_modal(locale: str, kind: str, current: Dict[str, Any], done) -> _FieldsModal:
    """The fields of one type of condition, then whether it blocks."""
    modal = _FieldsModal(t(f"{_P}.condition_types.{kind}", locale=locale), done)
    if kind == "custom":
        modal.add_text("condition_text", locale, current.get("text", ""), conditions.MAX_TEXT,
                       paragraph=True, required=True, described=True)
    elif kind in ("server_days", "account_days"):
        days = current.get("min") or 0
        unit, size = next(((u, n) for u, n in reversed(_UNITS)
                           if days and days % n == 0), ("months", 30))
        modal.add_text("amount", locale, str(days // size) if days else "", 4, required=True)
        modal.add_radio("unit", locale, [
            (u, t(f"{_P}.units.{u}", locale=locale)) for u, _ in _UNITS], unit)
    elif kind in conditions.NUMERIC:
        key = conditions.NUMERIC[kind][0]
        value = current.get(key)
        modal.add_text(f"value_{kind}", locale, "" if value is None else str(value), 13,
                       required=True)
    elif kind in conditions.ROLE_TYPES:
        select = ui.RoleSelect(min_values=1, max_values=conditions.MAX_ROLES,
                               custom_id=f"{_CID}:field:roles")
        if current.get("role_ids"):
            select.default_values = [discord.Object(id=r) for r in current["role_ids"]]
        modal.add_field("roles", locale, select)
    modal.add_check("strict", locale, current.get("strict", True))
    return modal


def _read_condition(kind: str, values: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    raw: Dict[str, Any] = {"type": kind, "strict": bool(values["strict"])}
    if kind == "custom":
        raw["text"] = values["condition_text"]
    elif kind in ("server_days", "account_days"):
        amount = values["amount"]
        size = dict(_UNITS).get(values["unit"], 1)
        raw["min"] = int(amount) * size if amount.isdigit() else None
    elif kind in conditions.NUMERIC:
        raw[conditions.NUMERIC[kind][0]] = values[f"value_{kind}"].replace(" ", "")
    elif kind in conditions.ROLE_TYPES:
        raw["role_ids"] = [role.id for role in values["roles"]]
    return conditions.normalize_requirement(raw)


async def _put_condition(interaction, target, requirement, index: Optional[int]) -> None:
    def change(config):
        position = _position(config, target)
        if position is None:
            return None
        if requirement is None:
            return "condition_value"
        entries = position["requirements"]
        if index is None:
            entries.append(requirement)
        elif index < len(entries):
            entries[index] = {**requirement, "id": entries[index]["id"]}
    await save(interaction, change, "conditions" if index is None else "condition",
               Target(target.pid) if index is None else target)


async def _add_condition(interaction, target, values):
    kind = values[0] if values else ""
    if kind not in conditions.TYPES:
        return
    if kind in conditions.FLAG_TYPES:
        await _put_condition(interaction, target,
                             conditions.normalize_requirement({"type": kind}), None)
        return

    def build(config, locale):
        position = _position(config, target)
        if position is None or len(position["requirements"]) >= conditions.MAX_REQUIREMENTS:
            return None

        async def done(modal_interaction, fields):
            await _put_condition(modal_interaction, target,
                                 _read_condition(kind, fields), None)

        return _condition_modal(locale, kind, {}, done)

    await _open_modal(interaction, build)


async def _add_custom_condition(interaction, target):
    await _add_condition(interaction, target, ["custom"])


async def _edit_condition(interaction, target):
    def build(config, locale):
        requirement = _condition(config, target)
        if requirement is None:
            return None

        async def done(modal_interaction, fields):
            await _put_condition(modal_interaction, target,
                                 _read_condition(requirement["type"], fields), target.q)

        return _condition_modal(locale, requirement["type"], requirement, done)

    await _open_modal(interaction, build)


async def _toggle_strict(interaction, target):
    def change(config):
        requirement = _condition(config, target)
        if requirement is not None:
            requirement["strict"] = not requirement["strict"]
    await save(interaction, change, "condition", target)


async def _delete_condition(interaction, target):
    def change(config):
        position = _position(config, target)
        if position is not None and target.q < len(position["requirements"]):
            position["requirements"].pop(target.q)
    await save(interaction, change, "conditions", Target(target.pid))


async def _pick_condition(interaction, target, values):
    await open_screen(interaction, "condition",
                      Target(target.pid, None, int(values[0]) if values else 0))


def _go(screen: str):
    async def go(interaction, target):
        await open_screen(interaction, screen, target)
    return go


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

    def add_check(self, key: str, locale: str, checked: bool):
        self.add_field(key, locale, ui.Checkbox(default=checked), described=True)

    def add_radio(self, key: str, locale: str, choices, current: str):
        self.add_field(key, locale, ui.RadioGroup(required=True, options=[
            discord.RadioGroupOption(label=label[:100], value=value, default=value == current)
            for value, label in choices]))

    async def on_submit(self, interaction: discord.Interaction):
        values = {}
        for key, component in self.fields.items():
            value = (list(component.values) if isinstance(component, ui.RoleSelect)
                     else component.value)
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
        admin_role_ids=[int(v) for v in values]), "settings", target)


async def _set_retention(interaction, target, values):
    await save(interaction, lambda c: c.update(
        retention_days=int(values[0]) if values else rules.DEFAULT_RETENTION_DAYS),
        "settings", target)


async def _set_pending(interaction, target, values):
    await save(interaction, lambda c: c.update(
        pending_days=int(values[0]) if values else rules.DEFAULT_PENDING_DAYS),
        "settings", target)


async def _go_settings(interaction, target):
    await open_screen(interaction, "settings", Target())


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
    await open_parent_config(interaction, MODULE_ID)


async def _go_home(interaction, target):
    await open_screen(interaction, "home", Target())


# --------------------------------------------------------------------------- #
# Position
# --------------------------------------------------------------------------- #

_DATE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})(?:\s+(\d{1,2})[:h](\d{2}))?$")


def _read_closing(text: str) -> Optional[str]:
    """``31/01/2027`` or ``31/01/2027 18:00`` (UTC) -> ISO; a day alone closes
    at its end. Raises ``ValueError`` when unreadable or already past."""
    if not text:
        return None
    match = _DATE.match(text)
    if not match:
        raise ValueError(text)
    day, month, year, hour, minute = match.groups()
    date = datetime(int(year), int(month), int(day),
                    int(hour) if hour else 23, int(minute) if minute else 59,
                    tzinfo=timezone.utc)
    if date <= datetime.now(timezone.utc):
        raise ValueError(text)
    return date.isoformat()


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
                try:
                    closes = _read_closing(values["closes_at"])
                except ValueError:
                    return "closing_date"
                current.update(name=values["name"], description=values["description"],
                               places=int(places) if places else None, closes_at=closes,
                               auto_close=bool(values["auto_close"]))
            await save(modal_interaction, change, "presentation", target)

        closes = rules.parse_date(position["closes_at"])
        modal = _FieldsModal(t(f"{_P}.modals.edit_position", locale=locale), done)
        modal.add_text("name", locale, position["name"], rules.MAX_NAME, required=True)
        modal.add_text("description", locale, position["description"],
                       rules.MAX_DESCRIPTION, paragraph=True)
        modal.add_text("places", locale, str(position["places"] or ""), 3, described=True)
        modal.add_text("closes_at", locale,
                       closes.strftime("%d/%m/%Y %H:%M") if closes else "", 16,
                       described=True)
        modal.add_check("auto_close", locale, position["auto_close"])
        return modal

    await _open_modal(interaction, build)


def _position_flag(key: str):
    async def toggle(interaction, target):
        def change(config):
            position = _position(config, target)
            if position is None:
                return None
            position[key] = not position[key]
            if key == "open" and position[key]:
                position["opened_at"] = datetime.now(timezone.utc).isoformat()
                if rules.expired(position):
                    position["closes_at"] = None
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
        await save(interaction, change, "applications", target)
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


def _question_modal(locale: str, kind: str, question: Dict[str, Any], done) -> _FieldsModal:
    """The question, then only what its type can be set to (five fields at most)."""
    modal = _FieldsModal(t(f"{_P}.types.{kind}", locale=locale), done)
    modal.add_text("question", locale, question.get("label", ""), rules.MAX_QUESTION,
                   required=True)
    if kind == "choice":
        modal.add_text("choices", locale, "\n".join(question.get("choices") or []),
                       rules.MAX_CHOICES * (rules.MAX_CHOICE + 1), paragraph=True,
                       required=True, described=True)
    formats = rules.FORMATS.get(kind)
    if formats:
        modal.add_radio(f"format_{kind}", locale, [
            (f, t(f"{_P}.formats.{f}", locale=locale)) for f in formats],
            question.get("format") or formats[0])
    if kind == "number":
        modal.add_text("bounds", locale, _bounds(question), 30, described=True)
    if kind == "scale":
        modal.add_text("steps", locale, str(question.get("max") or rules.DEFAULT_SCALE), 2,
                       required=True, described=True)
    modal.add_text("help", locale, question.get("help", ""), rules.MAX_HELP)
    if kind == "text":
        modal.add_text("min_length", locale, str(question.get("min") or ""), 3, described=True)
    modal.add_field("required", locale,
                    ui.Checkbox(default=question.get("required", True)))
    return modal


def _bounds(question: Dict[str, Any]) -> str:
    """``1 - 10``, ``13 -``, or nothing: the lowest and highest number."""
    low, high = question.get("min"), question.get("max")
    if low is None and high is None:
        return ""
    return f"{'' if low is None else low} - {'' if high is None else high}".strip()


_BOUNDS = re.compile(r"^(-?\d+)?\s*(?:-|–|/|à|to)?\s*(-?\d+)?$")


def _read_question(kind: str, values: Dict[str, Any], current: Dict[str, Any]):
    """``(question, error key)`` from the modal's values. What the modal does not
    show (set on the dashboard) is kept from ``current``."""
    raw = {**current, "label": values["question"], "type": kind, "help": values["help"],
           "required": bool(values["required"]), "format": values.get(f"format_{kind}")}
    if kind == "choice":
        raw["choices"] = values["choices"]
        if len(rules.normalize_choices(values["choices"])) < 2:
            return None, "choices_required"
    elif kind == "number":
        match = _BOUNDS.match(values["bounds"])
        if values["bounds"] and not match:
            return None, "number_bounds"
        raw["min"], raw["max"] = match.groups() if match else (None, None)
        if None not in (raw["min"], raw["max"]) and int(raw["min"]) > int(raw["max"]):
            return None, "number_bounds"
    elif kind == "scale":
        low, high = rules.SCALE_BOUNDS
        if not values["steps"].isdecimal() or not low <= int(values["steps"]) <= high:
            return None, "scale_steps"
        raw["max"] = values["steps"]
    elif kind == "text":
        if values["min_length"] and not values["min_length"].isdecimal():
            return None, "min_length"
        raw["min"] = values["min_length"]
    question = rules.normalize_question(raw)
    return question, None if question else "question_required"


async def _add_question(interaction, target, values):
    """The type is picked first; its own modal follows. On a form without steps,
    the first question creates one."""
    kind = values[0] if values else ""
    if kind not in rules.QUESTION_TYPES:
        return

    def build(config, locale):
        position = _position(config, target)
        if position is None:
            return None
        sections = position["sections"]
        index = target.s if target.s is not None else max(len(sections) - 1, 0)
        if index < len(sections) and len(sections[index]["questions"]) >= rules.MAX_QUESTIONS:
            return None

        async def done(modal_interaction, fields):
            question, problem = _read_question(kind, fields, {})

            def change(c):
                current = _position(c, target)
                if problem:
                    return problem
                if current is None:
                    return None
                if not current["sections"]:
                    current["sections"].append({
                        "title": t(f"{_P}.first_step", locale=locale), "description": "",
                        "questions": []})
                if index < len(current["sections"]):
                    current["sections"][index]["questions"].append(question)
            await save(modal_interaction, change, "form" if target.s is None else "section",
                       target)

        return _question_modal(locale, kind, {}, done)

    await _open_modal(interaction, build)


async def _edit_question(interaction, target):
    def build(config, locale):
        question = _question(config, target)
        if question is None:
            return None
        kind = question["type"]

        async def done(modal_interaction, fields):
            updated, problem = _read_question(kind, fields, question)

            def change(c):
                section = _section(c, target)
                if problem:
                    return problem
                if section is not None and target.q < len(section["questions"]):
                    section["questions"][target.q] = updated
            await save(modal_interaction, change, "question", target)

        return _question_modal(locale, kind, question, done)

    await _open_modal(interaction, build)


async def _change_type(interaction, target, values):
    """Another type for the same question: its text, help and choices stay."""
    kind = values[0] if values else ""
    if kind == "choice":  # it needs its choices: ask for them
        def build(config, locale):
            question = _question(config, target)
            if question is None:
                return None

            async def done(modal_interaction, fields):
                updated, problem = _read_question(kind, fields, question)

                def change(c):
                    if problem:
                        return problem
                    section = _section(c, target)
                    if section is not None and target.q < len(section["questions"]):
                        section["questions"][target.q] = updated
                await save(modal_interaction, change, "question", target)

            return _question_modal(locale, kind, question, done)

        await _open_modal(interaction, build)
        return

    def change(config):
        question = _question(config, target)
        if question is not None and kind in rules.QUESTION_TYPES:
            question.update(type=kind, format=None, min=None, max=None)
    await save(interaction, change, "question", target)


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
    "back_main": _back_main, "home": _go_home, "settings": _go_settings,
    "presentation": _go("presentation"), "conditions": _go("conditions"),
    "applications": _go("applications"), "edit_condition": _edit_condition,
    "add_custom": _add_custom_condition, "toggle_strict": _toggle_strict, "delete_condition": _delete_condition,
    "edit_position": _edit_position, "toggle_open": _position_flag("open"),
    "toggle_listed": _position_flag("listed"), "form": _go_form,
    "position_up": _move_position(-1), "position_down": _move_position(1),
    "ask_delete_position": _ask_delete_position, "delete_position": _delete_position,
    "position": _go_position,
    "add_section": _add_section, "edit_section": _edit_section,
    "section_up": _move_section(-1), "section_down": _move_section(1),
    "delete_section": _delete_section, "section": _go_section,
    "edit_question": _edit_question,
    "question_up": _move_question(-1), "question_down": _move_question(1),
    "delete_question": _delete_question,
}

SELECTS = {
    "channel": _set_channel, "admin_roles": _set_admin_roles, "retention": _set_retention,
    "pick_position": _pick_position,
    "forum": _position_field("forum_channel_id", many=False),
    "ping_roles": _position_field("ping_role_ids", many=True),
    "reviewer_roles": _position_field("reviewer_role_ids", many=True),
    "accepted_role": _set_accepted_role, "grade": _set_grade, "grade_more": _set_grade,
    "pending": _set_pending, "add_condition": _add_condition,
    "pick_condition": _pick_condition,
    "pick_section": _pick_section, "pick_question": _pick_question,
    "add_question": _add_question, "question_type": _change_type,
}


# --------------------------------------------------------------------------- #
# Screens
# --------------------------------------------------------------------------- #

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
    open_ = position["open"] and not rules.expired(position)
    text = t(f"{_P}.status.{'open' if open_ else 'closed'}", locale=locale)
    if not position["listed"]:
        text += f" · {t(f'{_P}.status.hidden', locale=locale)}"
    return text


def _dot(position: Dict[str, Any]) -> str:
    """Open, closed, or dashed while something is missing to open it."""
    if position["open"] and not rules.expired(position):
        return staff_icon("open")
    return staff_icon("draft" if rules.position_problem(position) else "closed")


def _action(action: str, target: Target, key: str, locale: str, **kwargs) -> CfgMenuAction:
    return CfgMenuAction(action, target, label=t(f"{_P}.buttons.{key}", locale=locale),
                         **kwargs)


def _menu(moves, delete: CfgMenuAction) -> OverflowMenu:
    """The "…" menu of an entry: what rearranges it, then what removes it."""
    groups = [OverflowMenuGroup(*moves)] if moves else []
    return OverflowMenu(*groups, OverflowMenuGroup(delete))


def _count(key: str, count: int, locale: str) -> str:
    return t(f"modules.recruitment.panel.{key}{'_one' if count == 1 else ''}",
             locale=locale, count=count)


def _questions(position: Dict[str, Any]) -> int:
    return sum(len(s["questions"]) for s in position["sections"])


def _position_line(position: Dict[str, Any], locale: str) -> str:
    details = [_status(position, locale)]
    if position["places"]:
        details.append(t("modules.recruitment.panel.places", locale=locale,
                         count=position["places"]))
    details.append(_count("questions", _questions(position), locale))
    return f"{_dot(position)} **{_md(position['name'])}**\n-# {' · '.join(details)}"


def _page(stored, locale, *crumbs: str) -> ui.Container:
    container = ui.Container(accent_colour=state_accent(config_state(stored) if stored else None))
    container.add_item(crumb(locale, MODULE_ID, *crumbs))
    return container


def _view(container: ui.Container, *row) -> ui.LayoutView:
    view = ui.LayoutView(timeout=None)
    view.add_item(container)
    if row:
        view.add_item(ui.ActionRow(*row))
    return view


def _home(config, *, stored, locale, manage_guild, target, ctx) -> ui.LayoutView:
    home = Target()
    state = config_state(stored) if stored else None
    container = _page(stored, locale)
    container.add_item(ui.TextDisplay(
        f"### {PERSON_ADD} {t(f'{_P}.title', locale=locale)}\n"
        f"{t(f'{_P}.description', locale=locale)}"))
    container.add_item(_separator())

    _heading(container, locale, "channel")
    container.add_item(ui.ActionRow(CfgChannelSelect(
        "channel", home, channel_types=PANEL_CHANNEL_TYPES, default=config["channel_id"],
        placeholder=t(f"{_P}.channel.placeholder", locale=locale))))
    container.add_item(ui.ActionRow(
        _button("announcement", home, "announcement", locale, emoji=EDIT),
        _button("texts", home, "texts", locale, emoji=EDIT)))

    container.add_item(_separator())
    positions = config["positions"]
    title = f"**{t(f'{_P}.positions.title', locale=locale)}**"
    if positions:
        container.add_item(ui.TextDisplay("\n".join(
            [title] + [_position_line(p, locale) for p in positions])))
        container.add_item(ui.ActionRow(CfgSelect(
            "pick_position", home,
            placeholder=t(f"{_P}.positions.placeholder", locale=locale),
            options=[discord.SelectOption(label=p["name"][:100], value=p["id"],
                                          description=_status(p, locale)[:100],
                                          emoji=_emoji(_dot(p)))
                     for p in positions])))
    else:
        container.add_item(ui.TextDisplay(
            f"{title}\n-# {t(f'{_P}.positions.empty', locale=locale)}"))
    container.add_item(ui.ActionRow(
        _button("add_position", home, "add_position", locale, emoji=ADD,
                disabled=len(positions) >= rules.MAX_POSITIONS),
        _button("settings", home, "settings", locale, emoji=SETTINGS)))

    view = _view(container)
    if manage_guild:
        row = ui.ActionRow(_back("back_main", home, locale))
        if stored:
            row.add_item(module_manage_button(MODULE_ID, locale, state=state))
        view.add_item(row)
    return view


def _days_options(choices, current: int, locale: str, never: str):
    return [discord.SelectOption(
        label=(duration(days, locale) if days else t(f"{_P}.{never}", locale=locale)),
        value=str(days), default=days == current) for days in choices]


def _settings_screen(config, *, stored, locale, manage_guild, target, ctx) -> ui.LayoutView:
    home = Target()
    title = t(f"{_P}.settings.title", locale=locale)
    container = _page(stored, locale, title)
    container.add_item(ui.TextDisplay(f"### {SETTINGS} {title}"))
    if manage_guild:
        _heading(container, locale, "admin_roles", max=rules.MAX_ADMIN_ROLES)
        container.add_item(ui.ActionRow(CfgRoleSelect(
            "admin_roles", home, max_values=rules.MAX_ADMIN_ROLES,
            defaults=config["admin_role_ids"],
            placeholder=t(f"{_P}.admin_roles.placeholder", locale=locale))))
    _heading(container, locale, "pending")
    container.add_item(ui.ActionRow(CfgSelect("pending", home, options=_days_options(
        rules.PENDING_CHOICES, config["pending_days"], locale, "pending.never"))))
    _heading(container, locale, "retention")
    container.add_item(ui.ActionRow(CfgSelect("retention", home, options=_days_options(
        rules.RETENTION_CHOICES, config["retention_days"], locale, "retention.forever"))))
    return _view(container, _back("home", home, locale))


def _closing(position, locale: str) -> Optional[str]:
    date = rules.parse_date(position["closes_at"])
    return f"<t:{int(date.timestamp())}:f>" if date else None


def _position_screen(config, *, stored, locale, manage_guild, target, ctx) -> ui.LayoutView:
    position = _position(config, target)
    here = Target(position["id"])
    index = config["positions"].index(position)
    container = _page(stored, locale, _short(position["name"], 40))
    head = [f"### {_md(position['name'])}", f"{_dot(position)} {_status(position, locale)}"]
    problem = rules.position_problem(position)
    if problem:
        head.append(f"-# {WARNING} {t(f'{_P}.problems.{problem}', locale=locale)}")
    container.add_item(ui.TextDisplay("\n".join(head)))
    container.add_item(_separator())

    none = t(f"{_P}.none", locale=locale)
    places = (t("modules.recruitment.panel.places", locale=locale, count=position["places"])
              if position["places"] else t(f"{_P}.no_limit", locale=locale))
    if position["closes_at"]:
        places += " · " + t("modules.recruitment.panel.closes", locale=locale,
                            date=_closing(position, locale))
    required = len(position["requirements"])
    forum = (f"<#{position['forum_channel_id']}>" if position["forum_channel_id"]
             else t(f"{_P}.no_forum", locale=locale))
    summaries = (
        ("presentation", places),
        ("conditions", _count("requirements", required, locale) if required else none),
        ("form", f"{_count('steps', len(position['sections']), locale)} · "
                 f"{_count('questions', _questions(position), locale)}"),
        ("applications", forum),
    )
    for key, summary in summaries:
        container.add_item(ui.Section(
            ui.TextDisplay(f"**{t(f'{_P}.parts.{key}', locale=locale)}**\n-# {summary}"),
            accessory=_button(key, here, "edit", locale)))
    container.add_item(_separator())
    container.add_item(ui.ActionRow(_button(
        "toggle_open", here, "close" if position["open"] else "open", locale,
        style=(discord.ButtonStyle.secondary if position["open"]
               else discord.ButtonStyle.success))))

    return _view(container, _back("home", here, locale), _menu(
        (_action("position_up", here, "up", locale, disabled=index == 0),
         _action("position_down", here, "down", locale,
                 disabled=index == len(config["positions"]) - 1),
         _action("toggle_listed", here, "hide" if position["listed"] else "show", locale,
                 emoji=VISIBILITY_OFF if position["listed"] else None)),
        _action("ask_delete_position", here, "delete", locale, emoji=DELETE, danger=True)))


def _part(stored, locale, position, key: str) -> ui.Container:
    title = t(f"{_P}.parts.{key}", locale=locale)
    return _page(stored, locale, _short(position["name"], 30), title)


def _presentation_screen(config, *, stored, locale, manage_guild, target, ctx) -> ui.LayoutView:
    position = _position(config, target)
    here = Target(position["id"])
    container = _part(stored, locale, position, "presentation")
    container.add_item(ui.TextDisplay(
        f"### {_md(position['name'])}\n"
        f"{_md(position['description']) or '-# ' + t(f'{_P}.no_description', locale=locale)}"))
    container.add_item(_separator())
    rows = (
        ("places", str(position["places"]) if position["places"]
         else t(f"{_P}.no_limit", locale=locale)),
        ("closes_at", _closing(position, locale) or t(f"{_P}.no_closing", locale=locale)),
        ("auto_close", t(f"{_P}.{'yes' if position['auto_close'] else 'no'}", locale=locale)),
    )
    container.add_item(ui.TextDisplay("\n".join(
        f"-# {t(f'{_P}.fields.{key}', locale=locale)}\n{value}" for key, value in rows)))
    container.add_item(ui.ActionRow(_button("edit_position", here, "edit", locale, emoji=EDIT)))
    return _view(container, _back("position", here, locale))


def _condition_label(requirement, locale: str, ctx) -> str:
    return condition_text({**requirement, "currency": ctx.get("currency")}, locale)


def _strictness(requirement, locale: str) -> str:
    return t(f"{_P}.{'blocking' if requirement['strict'] else 'indicative'}", locale=locale)


def _conditions_screen(config, *, stored, locale, manage_guild, target, ctx) -> ui.LayoutView:
    position = _position(config, target)
    here = Target(position["id"])
    entries = position["requirements"]
    off = ctx.get("unavailable") or {}
    container = _part(stored, locale, position, "conditions")
    container.add_item(ui.TextDisplay(
        f"### {staff_icon('conditions')} {t(f'{_P}.parts.conditions', locale=locale)}\n"
        f"{t(f'{_P}.conditions_intro', locale=locale)}"))
    container.add_item(_separator())
    # Two kinds, never mixed: what Moddy checks alone, what the candidate ticks.
    for part, ticked in (("checked", False), ("ticked", True)):
        lines = []
        for i, requirement in enumerate(entries):
            if (requirement["type"] == "custom") != ticked:
                continue
            line = f"**{i + 1}.** {_condition_label(requirement, locale, ctx)}"
            if not requirement["strict"]:
                line += f" · {_strictness(requirement, locale)}"
            if requirement["type"] in off:
                reason = off[requirement["type"]]
                line += f"\n-# {WARNING} " + t(f"{_P}.unavailable.{reason}", locale=locale)
            lines.append(line)
        container.add_item(ui.TextDisplay("\n".join(
            [f"**{t(f'{_P}.conditions_{part}.title', locale=locale)}**"]
            + (lines or [f"-# {t(f'{_P}.conditions_{part}.empty', locale=locale)}"]))))
    if entries:
        container.add_item(ui.ActionRow(CfgSelect(
            "pick_condition", here,
            placeholder=t(f"{_P}.pick_condition", locale=locale),
            options=[discord.SelectOption(
                label=_short(f"{i + 1}. " + (r.get("text") or t(
                    f"{_P}.condition_types.{r['type']}", locale=locale)), 100),
                value=str(i), description=_strictness(r, locale))
                for i, r in enumerate(entries)])))
    used = {r["type"] for r in entries}
    types = [k for k in conditions.TYPES if k != "custom"
             and k not in off and (k in conditions.REPEATABLE or k not in used)]
    if len(entries) < conditions.MAX_REQUIREMENTS:
        if types:
            container.add_item(ui.ActionRow(CfgSelect(
                "add_condition", here, placeholder=t(f"{_P}.add_condition", locale=locale),
                options=[discord.SelectOption(
                    label=t(f"{_P}.condition_types.{kind}", locale=locale)[:100], value=kind)
                    for kind in types])))
        container.add_item(ui.ActionRow(_button(
            "add_custom", here, "add_custom", locale, emoji=ADD,
            style=discord.ButtonStyle.primary)))
    return _view(container, _back("position", here, locale))


def _condition_screen(config, *, stored, locale, manage_guild, target, ctx) -> ui.LayoutView:
    position, requirement = _position(config, target), _condition(config, target)
    here = Target(position["id"], None, target.q)
    kind = requirement["type"]
    container = _part(stored, locale, position, "conditions")
    container.add_item(ui.TextDisplay(
        f"### {t(f'{_P}.condition_types.{kind}', locale=locale)}\n"
        f"{_condition_label(requirement, locale, ctx)}"))
    off = (ctx.get("unavailable") or {}).get(kind)
    if off:
        container.add_item(ui.TextDisplay(
            f"-# {WARNING} {t(f'{_P}.unavailable.{off}', locale=locale)}"))
    container.add_item(_separator())
    container.add_item(ui.TextDisplay(
        f"**{_strictness(requirement, locale)}**\n-# "
        + t(f"{_P}.{'blocking' if requirement['strict'] else 'indicative'}_help",
            locale=locale)))
    row = ui.ActionRow(_button(
        "toggle_strict", here,
        "make_indicative" if requirement["strict"] else "make_blocking", locale))
    if kind not in conditions.FLAG_TYPES:
        row.add_item(_button("edit_condition", here, "edit", locale, emoji=EDIT))
    container.add_item(row)
    return _view(container, _back("conditions", Target(position["id"]), locale), _menu(
        (), _action("delete_condition", here, "delete", locale, emoji=DELETE, danger=True)))


def _applications_screen(config, *, stored, locale, manage_guild, target, ctx) -> ui.LayoutView:
    position = _position(config, target)
    here = Target(position["id"])
    container = _part(stored, locale, position, "applications")
    _heading(container, locale, "forum")
    container.add_item(ui.ActionRow(CfgChannelSelect(
        "forum", here, channel_types=FORUM_CHANNEL_TYPES,
        default=position["forum_channel_id"],
        placeholder=t(f"{_P}.forum.placeholder", locale=locale))))
    for key, field, many in (("reviewer_roles", "reviewer_role_ids", True),
                             ("ping_roles", "ping_role_ids", True),
                             ("accepted_role", "accepted_role_id", False)):
        _heading(container, locale, key, max=rules.MAX_ROLES)
        value = position[field]
        container.add_item(ui.ActionRow(CfgRoleSelect(
            key, here, max_values=rules.MAX_ROLES if many else 1,
            defaults=value if many else ([value] if value else []),
            placeholder=t(f"{_P}.{key}.placeholder", locale=locale))))
    grades = ctx.get("grades") or []
    if grades or position["grade_id"]:
        _heading(container, locale, "grade")
        none = discord.SelectOption(label=t(f"{_P}.grade.none", locale=locale), value="none",
                                    default=not position["grade_id"])
        # 25 options a menu: a second one when the hierarchy is large.
        for action, chunk in (("grade", [none]), ("grade_more", [])):
            start = 0 if action == "grade" else 24
            end = 24 if action == "grade" else 49
            options = chunk + [discord.SelectOption(
                label=name[:100], value=gid, description=pole[:100] or None,
                default=gid == position["grade_id"]) for gid, name, pole in grades[start:end]]
            if options:
                container.add_item(ui.ActionRow(CfgSelect(action, here, options=options)))
    return _view(container, _back("position", here, locale))


def _delete_screen(config, *, stored, locale, manage_guild, target, ctx) -> ui.LayoutView:
    position = _position(config, target)
    here = Target(position["id"])
    container = _page(stored, locale, _short(position["name"], 40))
    container.add_item(ui.TextDisplay(
        f"### {DELETE} {t(f'{_P}.delete.title', locale=locale)}\n"
        + t(f"{_P}.delete.description", locale=locale, position=_md(position["name"]))))
    return _view(container, _back("position", here, locale),
                 _button("delete_position", here, "delete", locale, emoji=DELETE,
                         style=discord.ButtonStyle.danger))


def _type_icon(question: Dict[str, Any]) -> str:
    return staff_icon(f"question_{question['type']}")


def _type_text(question: Dict[str, Any], locale: str) -> str:
    """``Text``, ``Several choices``... with the detail of its settings."""
    kind, shape = question["type"], question["format"]
    if shape:
        return t(f"{_P}.formats.{shape}", locale=locale)
    text = t(f"{_P}.types.{kind}", locale=locale)
    if kind == "scale":
        text += f" 1 – {question['max']}"
    elif kind == "number" and _bounds(question):
        text += f" ({_bounds(question)})"
    return text


def _question_line(number: int, question: Dict[str, Any], locale: str) -> str:
    line = f"{_type_icon(question)} **{number}.** {_md(_short(question['label'], LISTED_QUESTION))}"
    return line if question["required"] else f"{line} · {t(f'{_P}.optional', locale=locale)}"


def _add_question_row(target: Target, locale: str) -> ui.ActionRow:
    """Adding a question starts by picking what kind of answer it takes."""
    return ui.ActionRow(CfgSelect(
        "add_question", target, placeholder=t(f"{_P}.section.add", locale=locale),
        options=[discord.SelectOption(
            label=t(f"{_P}.types.{kind}", locale=locale)[:100], value=kind,
            description=t(f"{_P}.type_help.{kind}", locale=locale)[:100],
            emoji=_emoji(staff_icon(f"question_{kind}"))) for kind in rules.QUESTION_TYPES]))


def _form_screen(config, *, stored, locale, manage_guild, target, ctx) -> ui.LayoutView:
    """The whole form at a glance, the way the candidate goes through it."""
    position = _position(config, target)
    here = Target(position["id"])
    sections = position["sections"]
    container = _part(stored, locale, position, "form")
    container.add_item(ui.TextDisplay(
        f"### {ASSIGNMENT} {t(f'{_P}.parts.form', locale=locale)}\n"
        + t(f"{_P}.form.description", locale=locale)))
    container.add_item(_separator())
    detailed = _questions(position) <= 25
    for i, section in enumerate(sections):
        lines = [f"**{t(f'{_P}.form.step', locale=locale, index=i + 1)} · {_md(section['title'])}**"]
        if detailed and section["questions"]:
            lines += [_question_line(n + 1, q, locale)
                      for n, q in enumerate(section["questions"])]
        else:
            lines.append(f"-# {_count('questions', len(section['questions']), locale)}")
        container.add_item(ui.TextDisplay("\n".join(lines)))
    if not sections:
        container.add_item(ui.TextDisplay(f"-# {t(f'{_P}.form.empty', locale=locale)}"))
    else:
        container.add_item(ui.ActionRow(CfgSelect(
            "pick_section", here, placeholder=t(f"{_P}.form.placeholder", locale=locale),
            options=[discord.SelectOption(
                label=f"{i + 1}. {s['title']}"[:100], value=str(i),
                description=_count("questions", len(s["questions"]), locale))
                for i, s in enumerate(sections)])))
    if not sections or len(sections[-1]["questions"]) < rules.MAX_QUESTIONS:
        container.add_item(_add_question_row(here, locale))
    container.add_item(ui.ActionRow(_button(
        "add_section", here, "add_section", locale, emoji=ADD,
        disabled=len(sections) >= rules.MAX_SECTIONS)))
    return _view(container, _back("position", here, locale))


def _section_screen(config, *, stored, locale, manage_guild, target, ctx) -> ui.LayoutView:
    position, section = _position(config, target), _section(config, target)
    here = Target(position["id"], target.s)
    questions = section["questions"]
    container = _page(stored, locale, _short(position["name"], 30), _short(section["title"], 30))
    head = (f"### {ASSIGNMENT} {t(f'{_P}.form.step', locale=locale, index=target.s + 1)}"
            f" · {_md(section['title'])}")
    if section["description"]:
        head += f"\n{_md(section['description'])}"
    container.add_item(ui.TextDisplay(head))
    container.add_item(_separator())
    if questions:
        # One text per question: Discord spaces them, each keeps its own type.
        for i, q in enumerate(questions):
            container.add_item(ui.TextDisplay(
                f"{_question_line(i + 1, q, locale)}\n-# {_type_text(q, locale)}"))
        container.add_item(ui.ActionRow(CfgSelect(
            "pick_question", here,
            placeholder=t(f"{_P}.section.placeholder", locale=locale),
            options=[discord.SelectOption(
                label=_short(f"{i + 1}. {q['label']}", 100), value=str(i),
                description=_type_text(q, locale)[:100], emoji=_emoji(_type_icon(q)))
                for i, q in enumerate(questions)])))
    else:
        container.add_item(ui.TextDisplay(f"-# {t(f'{_P}.section.empty', locale=locale)}"))
    if len(questions) < rules.MAX_QUESTIONS:
        container.add_item(_add_question_row(here, locale))
    container.add_item(ui.ActionRow(
        _button("edit_section", here, "edit_section", locale, emoji=EDIT)))
    return _view(container, _back("form", here, locale), _menu(
        (_action("section_up", here, "up", locale, disabled=target.s == 0),
         _action("section_down", here, "down", locale,
                 disabled=target.s == len(position["sections"]) - 1)),
        _action("delete_section", here, "delete", locale, emoji=DELETE, danger=True)))


def _question_screen(config, *, stored, locale, manage_guild, target, ctx) -> ui.LayoutView:
    position, section = _position(config, target), _section(config, target)
    question = _question(config, target)
    here = Target(position["id"], target.s, target.q)
    container = _page(stored, locale, _short(position["name"], 30),
                      _short(section["title"], 30), str(target.q + 1))
    head = f"### {_type_icon(question)} {_md(question['label'])}"
    if question["help"]:
        head += f"\n{_md(question['help'])}"
    container.add_item(ui.TextDisplay(head))
    rows = [("type", _type_text(question, locale))]
    if question["choices"]:
        rows.append(("choices", ", ".join(_md(c) for c in question["choices"])))
    if question["type"] == "text" and question["min"]:
        rows.append(("min_length", str(question["min"])))
    if question["format"] == "multiple" and _bounds(question):
        rows.append(("picks", _bounds(question)))
    if question["low"] or question["high"]:
        rows.append(("scale_labels", f"{_md(question['low']) or '—'} → "
                                     f"{_md(question['high']) or '—'}"))
    rows.append(("required", t(f"{_P}.{'yes' if question['required'] else 'no'}", locale=locale)))
    container.add_item(ui.TextDisplay("\n".join(
        t("modules.staff.fields.line", locale=locale,
          label=t(f"{_P}.fields.{key}", locale=locale), value=value) for key, value in rows)))
    container.add_item(ui.ActionRow(
        _button("edit_question", here, "edit", locale, emoji=EDIT,
                style=discord.ButtonStyle.primary)))
    container.add_item(ui.ActionRow(CfgSelect(
        "question_type", here, options=[discord.SelectOption(
            label=t(f"{_P}.types.{kind}", locale=locale)[:100], value=kind,
            description=t(f"{_P}.type_help.{kind}", locale=locale)[:100],
            emoji=_emoji(staff_icon(f"question_{kind}")), default=kind == question["type"])
            for kind in rules.QUESTION_TYPES])))
    return _view(container, _back("section", here, locale), _menu(
        (_action("question_up", here, "up", locale, disabled=target.q == 0),
         _action("question_down", here, "down", locale,
                 disabled=target.q == len(section["questions"]) - 1)),
        _action("delete_question", here, "delete", locale, emoji=DELETE, danger=True)))


#: screen -> (builder, what has to exist for it)
_SCREENS = {
    "home": (_home, None),
    "settings": (_settings_screen, None),
    "presentation": (_presentation_screen, _position),
    "conditions": (_conditions_screen, _position),
    "condition": (_condition_screen, _condition),
    "applications": (_applications_screen, _position),
    "position": (_position_screen, _position),
    "delete_position": (_delete_screen, _position),
    "form": (_form_screen, _position),
    "section": (_section_screen, _section),
    "question": (_question_screen, _question),
}


def build_screen(screen: str, target: Target, config: Dict[str, Any], *,
                 stored: Dict[str, Any], locale: str,
                 manage_guild: bool = True,
                 ctx: Optional[Dict[str, Any]] = None) -> ui.LayoutView:
    """One screen. What it edited may be gone (deleted elsewhere): back home."""
    builder, needs = _SCREENS[screen]
    if needs is not None and needs(config, target) is None:
        builder, target = _home, Target()
    return builder(config, stored=stored, locale=locale, manage_guild=manage_guild,
                   target=target, ctx=ctx or {})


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
