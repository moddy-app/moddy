"""
Configuration UI for the staff team (``/config`` -> Staff team).

One entry for the ``staff`` and ``recruitment`` modules (``CONFIG_PARENT``):

  Home (four functions and their state)
   ├── Hierarchy (the chart of the dashboard, as a picture) ──► one grade
   ├── Ranks
   ├── Absences
   └── Recruitment (its own screens, modules/configs/recruitment_config.py)

Every change is saved at once. Persistent (dynamic items: the custom_id says
which screen and which ladder / grade); auth: Manage Server, on every click.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
import time
from typing import Any, Callable, Dict, List, Optional

import discord
from discord import ui

from cogs.error_handler import BaseModal, BaseView
from config import DASHBOARD_URL
from core.staff import chart, rules
from modules.configs._common import (
    ack, check_bot_perms, check_guild_perms, config_state, crumb, load_before_modal,
    merged_state, module_manage_button, open_main_config, say, show, state_accent,
)
from utils.emojis import (ACCOUNT_TREE, BACK, EVENT_BUSY, MILITARY_TECH,
                          PERSON_ADD, ROLE, WARNING)
from utils.i18n import i18n, t
from utils.staff_icons import icon as staff_icon

logger = logging.getLogger("moddy.modules.staff_config")

MODULE_ID = "staff"
_P = "modules.staff.config"
_CID = "moddy:staffcfg"
#: Grades listed per page of a select (25 options at most, one for "more").
PAGE = 24
TEXT_TYPES = [discord.ChannelType.text, discord.ChannelType.news]


def _t(key: str, locale: str, **values) -> str:
    return t(f"{_P}.{key}", locale=locale, **values)


def _guarded(callback):
    async def wrapper(self, interaction: discord.Interaction):
        try:
            await callback(self, interaction)
        except Exception as e:  # noqa: BLE001
            from cogs.error_handler import report_component_error
            await report_component_error(interaction, e, self.__class__.__name__)
    return wrapper


async def _load(bot, guild_id: int) -> Dict[str, Any]:
    return await bot.module_manager.get_module_config(guild_id, MODULE_ID, raise_errors=True) or {}


def _role_name(guild, role_id: int) -> str:
    role = guild.get_role(role_id) if guild else None
    return role.name if role else str(role_id)


def _grade_ids(config) -> List[str]:
    return [g["id"] for l in config["ladders"] for g in l["grades"]]


# --------------------------------------------------------------------------- #
# Screens
# --------------------------------------------------------------------------- #

def _page(locale: str, *segments: str, state: Optional[str] = None):
    view = ui.LayoutView(timeout=None)
    container = ui.Container(accent_colour=state_accent(state))
    container.add_item(crumb(locale, MODULE_ID, *segments))
    view.add_item(container)
    return view, container


def _back(screen: str, arg: str, locale: str) -> "CfgButton":
    return CfgButton("open", screen, arg, label=t("modules.config.buttons.back", locale=locale),
                     emoji=BACK)


_PICTURE = "hierarchy.png"
_COUNTS_TTL = 60
_counts: Dict[int, Any] = {}


async def _member_counts(guild) -> Dict[int, int]:
    """Members per role. The member cache is partial, so Discord is asked."""
    now = time.monotonic()
    for old in [g for g, (at, _) in _counts.items() if now - at > _COUNTS_TTL]:
        del _counts[old]
    if guild.id not in _counts:
        try:
            found = await guild.role_member_counts()
        except (discord.HTTPException, asyncio.TimeoutError):
            return {}
        _counts[guild.id] = (now, {role.id: count for role, count in found.items()})
    return _counts[guild.id][1]


async def _picture(guild, config, selected: Optional[str], locale: str) -> Optional[discord.File]:
    """The chart of the dashboard; None when it cannot be drawn (the menus still work)."""
    if guild is None or not (config["ladders"] or config["poles"]):
        return None
    try:
        counts = await _member_counts(guild)
        grades = {}
        for ladder in config["ladders"]:
            for grade in ladder["grades"]:
                role = guild.get_role(grade["role_id"])
                if role is None:
                    info = chart.GradeInfo(_t("hierarchy.missing_role", locale),
                                           warning=_t("hierarchy.pick_again", locale))
                else:
                    info = chart.GradeInfo(
                        role.name, role.colour.value, counts.get(role.id),
                        "" if role.is_assignable() else _t("hierarchy.too_high", locale))
                grades[grade["id"]] = info
        data = await asyncio.to_thread(chart.render, config, grades, selected=selected,
                                       empty_pole=_t("hierarchy.empty_pole", locale))
    except Exception:  # noqa: BLE001 - a picture never blocks the panel
        logger.warning("Staff chart not drawn", exc_info=True, extra={"guild_id": guild.id})
        return None
    return discord.File(io.BytesIO(data), filename=_PICTURE)


def _add_picture(view, container, picture: Optional[discord.File], locale: str) -> None:
    if picture is not None:
        view.picture = picture
        container.add_item(ui.MediaGallery(discord.MediaGalleryItem(
            f"attachment://{_PICTURE}", description=_t("hierarchy.title", locale))))


def _role_warning(guild, role_ids, locale: str) -> str:
    """Roles Moddy cannot hand out: said here, refused by the action."""
    blocked = [r for r in role_ids
               if guild and guild.get_role(r) and not guild.get_role(r).is_assignable()]
    if not blocked:
        return ""
    roles = ", ".join(f"<@&{r}>" for r in blocked[:10])
    return f"{WARNING} " + _t("hierarchy.role_too_high", locale, roles=roles)


def home_screen(config, *, state, mixed, recruitment, locale: str) -> ui.LayoutView:
    view, container = _page(locale, state=state)
    container.add_item(ui.TextDisplay(
        f"### {staff_icon('tools')} {t('modules.staff.name', locale=locale)}\n{_t('home.description', locale)}"))
    grades = sum(len(l["grades"]) for l in config["ladders"])
    ranks, absences = config["ranks"], config["absences"]
    positions = (recruitment or {}).get("positions") or []
    on, off = _t("on", locale), _t("off", locale)
    needs = _t("home.needs_hierarchy", locale)
    sections = (
        ("hierarchy", ACCOUNT_TREE,
         _t("home.hierarchy_state", locale, ladders=len(config["ladders"]), grades=grades)
         if config["ladders"] else _t("home.hierarchy_empty", locale)),
        ("common", ROLE, _t("home.common_state", locale, count=len({
            r for r in (*config["staff_role_ids"],
                        *(r for p in config["poles"] for r in p["role_ids"]))}))
         if config["ladders"] else needs),
        ("ranks", MILITARY_TECH, (on if ranks["enabled"] else off) if config["ladders"] else needs),
        ("absences", EVENT_BUSY, off if not absences["enabled"]
         else on if config["ladders"] else needs),
        ("recruitment", PERSON_ADD,
         _t("home.recruitment_state", locale, total=len(positions),
            open=sum(1 for p in positions if p.get("open")))
         if positions else _t("home.recruitment_empty", locale)),
    )
    container.add_item(ui.Separator())
    for key, icon, status in sections:
        title = f"**{_t(f'{key}.title', locale)}**"
        if icon:
            title = f"{icon} {title}"
        container.add_item(ui.Section(
            ui.TextDisplay(f"{title}\n{_t(f'{key}.description', locale)}\n-# {status}"),
            accessory=CfgButton("open", key, "-", label=_t("open", locale))))
    row = ui.ActionRow(CfgButton("back", "home", "-",
                                 label=t("modules.config.buttons.back", locale=locale),
                                 emoji=BACK))
    if state is not None:
        row.add_item(module_manage_button(MODULE_ID, locale,
                                          state="mixed" if mixed else state))
    view.add_item(row)
    return view


def _setting(container, title: str, control, note: str = "") -> None:
    container.add_item(ui.TextDisplay(f"**{title}**" + (f"\n-# {note}" if note else "")))
    container.add_item(ui.ActionRow(control))


def hierarchy_screen(guild, config, *, start: int, locale: str,
                     picture: Optional[discord.File] = None) -> ui.LayoutView:
    view, container = _page(locale, _t("hierarchy.title", locale))
    grades = _grade_ids(config)
    container.add_item(ui.TextDisplay(
        f"### {ACCOUNT_TREE} {_t('hierarchy.title', locale)}\n"
        + _t("hierarchy.help" if grades else "hierarchy.empty", locale)))
    _add_picture(view, container, picture, locale)
    # The chart already says it under the name of the grade.
    warning = "" if picture else _role_warning(guild, rules.grade_role_ids(config), locale)
    if warning:
        container.add_item(ui.TextDisplay(warning))
    if grades:
        start = start if 0 <= start < len(grades) else 0
        options = [_grade_option(guild, config, g) for g in grades[start:start + PAGE]]
        if len(grades) > PAGE:
            options.append(discord.SelectOption(
                label=_t("hierarchy.next_page", locale),
                value=f"more.{start + PAGE if start + PAGE < len(grades) else 0}"))
        _setting(container, _t("hierarchy.edit", locale), CfgSelect(
            "pick_grade", "-", options=options,
            placeholder=_t("hierarchy.pick_grade", locale)))
    free = rules.MAX_GRADES - len(grades)
    if free > 0 and len(config["ladders"]) < rules.MAX_LADDERS:
        _setting(container, _t("hierarchy.add", locale), CfgRoleSelect(
            "add_grades", "-", placeholder=_t("hierarchy.pick_roles", locale),
            max_values=min(free, 25)))
    view.add_item(ui.ActionRow(
        _back("home", "-", locale),
        ui.Button(label=_t("hierarchy.dashboard", locale), style=discord.ButtonStyle.link,
                  url=f"{DASHBOARD_URL}/servers/{guild.id if guild else 0}"
                      "/modules/staff?view=hierarchy")))
    return view


def _grade_option(guild, config, grade_id: str, *, default: bool = False) -> discord.SelectOption:
    ladder, grade, _ = rules.find_grade(config, grade_id)
    pole = rules.pole_by_id(config, ladder["pole_id"])
    return discord.SelectOption(label=_role_name(guild, grade["role_id"])[:100], value=grade_id,
                                description=pole["name"][:100] or None if pole else None,
                                default=default)


def _grade_choices(guild, config, grade_ids: List[str], current: Optional[str],
                   nobody: str) -> List[discord.SelectOption]:
    """"Nobody" then the grades, the current one always among the 25."""
    shown = grade_ids[:PAGE]
    if current and current not in shown:
        shown = [current, *shown[:PAGE - 1]]
    return [discord.SelectOption(label=nobody[:100], value="none", default=not current),
            *(_grade_option(guild, config, g, default=g == current) for g in shown)]


def grade_screen(guild, config, grade_id: str, *, locale: str,
                 picture: Optional[discord.File] = None) -> ui.LayoutView:
    """Three questions: what is above it, who manages it, which pole."""
    ladder, grade, index = rules.find_grade(config, grade_id)
    view, container = _page(locale, _t("hierarchy.title", locale))
    container.add_item(ui.TextDisplay(f"### <@&{grade['role_id']}>"))
    _add_picture(view, container, picture, locale)
    warning = _role_warning(guild, [grade["role_id"]], locale)
    if warning:
        container.add_item(ui.TextDisplay(warning))
    if guild and guild.get_role(grade["role_id"]) is None:
        _setting(container, _t("hierarchy.pick_again", locale), CfgRoleSelect(
            "change_role", grade_id, placeholder=_t("grade.change_role", locale)))
    options = rules.next_options(config, grade_id)
    if options:
        _setting(container, _t("grade.next", locale), CfgSelect(
            "next", grade_id, options=_grade_choices(
                guild, config, options, ladder["grades"][index - 1]["id"] if index else None,
                _t("grade.no_next", locale))))
    managers = rules.manager_options(config, ladder)
    if managers:
        _setting(container, _t("grade.manager", locale), CfgSelect(
            "manager", grade_id, options=_grade_choices(
                guild, config, managers, ladder["manager_grade_id"],
                _t("grade.no_manager", locale))),
            _t("grade.whole_card", locale) if len(ladder["grades"]) > 1 else "")
    pole = rules.pole_by_id(config, ladder["pole_id"])
    choices = [discord.SelectOption(label=_t("ladder.no_pole", locale), value="none",
                                    default=pole is None)]
    choices += [discord.SelectOption(label=p["name"][:100] or "—", value=p["id"],
                                     default=p is pole) for p in config["poles"]]
    if len(config["poles"]) < rules.MAX_POLES:
        choices.append(discord.SelectOption(label=f"{_t('ladder.new_pole', locale)}…",
                                            value="new"))
    if pole:
        choices.append(discord.SelectOption(label=f"{_t('ladder.rename_pole', locale)}…",
                                            value="rename"))
    _setting(container, _t("grade.pole", locale), CfgSelect("pole", grade_id, options=choices))
    if pole:
        _setting(container, _t("grade.pole_roles", locale), CfgRoleSelect(
            "pole_roles", grade_id, defaults=pole["role_ids"],
            max_values=rules.MAX_COMMON_ROLES), _t("grade.pole_roles_note", locale))
        blocked = _role_warning(guild, pole["role_ids"], locale)
        if blocked:
            container.add_item(ui.TextDisplay(blocked))
    view.add_item(ui.ActionRow(
        _back("hierarchy", "-", locale),
        CfgButton("remove_grade", "grade", grade_id, label=_t("grade.remove", locale),
                  style=discord.ButtonStyle.danger)))
    return view


def _switch(action: str, screen: str, label: str, value: bool, locale: str) -> "CfgButton":
    state = _t("yes" if value else "no", locale)
    return CfgButton(action, screen, "-", label=f"{label} : {state}",
                     style=discord.ButtonStyle.success if value else discord.ButtonStyle.secondary)


def _picker(container, locale: str, key: str, select) -> None:
    container.add_item(ui.TextDisplay(f"**{_t(key, locale)}**"))
    container.add_item(ui.ActionRow(select))


def ranks_screen(guild, config, *, locale: str) -> ui.LayoutView:
    ranks = config["ranks"]
    view, container = _page(locale, _t("ranks.title", locale))
    container.add_item(ui.TextDisplay(
        f"### {MILITARY_TECH} {_t('ranks.title', locale)}\n{_t('ranks.description', locale)}"))
    container.add_item(ui.ActionRow(
        _switch("ranks_enabled", "ranks", _t("ranks.enabled", locale), ranks["enabled"], locale),
        _switch("notify_member", "ranks", _t("ranks.notify", locale), ranks["notify_member"],
                locale),
        _switch("reason_required", "ranks", _t("ranks.reason", locale), ranks["reason_required"],
                locale)))
    _picker(container, locale, "ranks.announce", CfgChannelSelect(
        "announce", "-", default=ranks["announce_channel_id"]))
    _picker(container, locale, "ranks.log", CfgChannelSelect(
        "log", "-", default=ranks["log_channel_id"]))
    view.add_item(ui.ActionRow(_back("home", "-", locale)))
    return view


def common_screen(guild, config, *, locale: str) -> ui.LayoutView:
    """The roles shared by everyone in the team, then by everyone in one pole."""
    view, container = _page(locale, _t("common.title", locale))
    container.add_item(ui.TextDisplay(
        f"### {ROLE} {_t('common.title', locale)}\n{_t('common.description', locale)}"))
    pickers = [("staff_roles", "-", _t("common.team", locale), config["staff_role_ids"])]
    pickers += [("pole_common", pole["id"], discord.utils.escape_markdown(pole["name"]),
                 pole["role_ids"]) for pole in config["poles"]]
    for action, arg, title, role_ids in pickers:
        warning = _role_warning(guild, role_ids, locale)
        container.add_item(ui.TextDisplay(f"**{title}**" + (f"\n{warning}" if warning else "")))
        container.add_item(ui.ActionRow(CfgRoleSelect(
            action, arg, defaults=role_ids, max_values=rules.MAX_COMMON_ROLES)))
    if not config["poles"]:
        container.add_item(ui.TextDisplay(f"-# {_t('common.no_pole', locale)}"))
    view.add_item(ui.ActionRow(_back("home", "-", locale)))
    return view


def absences_screen(guild, config, *, locale: str) -> ui.LayoutView:
    absences = config["absences"]
    view, container = _page(locale, _t("absences.title", locale))
    limit = (_t("absences.days", locale, count=absences["max_days"]) if absences["max_days"]
             else _t("absences.no_limit", locale))
    container.add_item(ui.TextDisplay(
        f"### {EVENT_BUSY} {_t('absences.title', locale)}\n{_t('absences.description', locale)}"))
    container.add_item(ui.ActionRow(
        _switch("abs_enabled", "absences", _t("absences.enabled", locale), absences["enabled"],
                locale),
        _switch("approval", "absences", _t("absences.approval", locale),
                absences["approval_required"], locale),
        _switch("notify_managers", "absences", _t("absences.managers", locale),
                absences["notify_managers"], locale)))
    _picker(container, locale, "absences.channel", CfgChannelSelect(
        "absence_channel", "-", default=absences["channel_id"]))
    role = absences["absent_role_id"]
    _picker(container, locale, "absences.role", CfgRoleSelect(
        "absent_role", "-", defaults=[role] if role else None))
    container.add_item(ui.Section(
        ui.TextDisplay(f"**{_t('absences.max', locale)}**\n{limit}"),
        accessory=CfgButton("max_days", "absences", "-", label=_t("edit", locale))))
    warning = _role_warning(guild, [role] if role else [], locale)
    if warning:
        container.add_item(ui.TextDisplay(warning))
    view.add_item(ui.ActionRow(_back("home", "-", locale)))
    return view


async def build(bot, guild_id: int, screen: str, arg: str, locale: str) -> ui.LayoutView:
    """One screen from what is stored now; what no longer exists falls back a level."""
    stored = await _load(bot, guild_id)
    config = rules.normalize_config(stored)
    guild = bot.get_guild(guild_id)
    if screen == "grade" and not rules.find_grade(config, arg):
        screen, arg = "hierarchy", "-"
    if screen == "grade":
        return grade_screen(guild, config, arg, locale=locale,
                            picture=await _picture(guild, config, arg, locale))
    if screen == "hierarchy":
        return hierarchy_screen(guild, config, start=int(arg) if arg.isdigit() else 0,
                                locale=locale,
                                picture=await _picture(guild, config, None, locale))
    if screen == "ranks":
        return ranks_screen(guild, config, locale=locale)
    if screen == "common":
        return common_screen(guild, config, locale=locale)
    if screen == "absences":
        return absences_screen(guild, config, locale=locale)
    recruitment = await bot.module_manager.get_module_config(guild_id, "recruitment")
    states = [config_state(stored), config_state(recruitment)]
    return home_screen(config, state=merged_state(states),
                       mixed=len({s for s in states if s}) > 1, recruitment=recruitment,
                       locale=locale)


# --------------------------------------------------------------------------- #
# Saving
# --------------------------------------------------------------------------- #

async def _render(interaction, screen: str, arg: str) -> None:
    """Always after ``ack``. The attachments follow the screen: chart or none."""
    view = await build(interaction.client, interaction.guild_id, screen, arg,
                       i18n.get_user_locale(interaction))
    picture = getattr(view, "picture", None)
    await interaction.edit_original_response(view=view, attachments=[picture] if picture else [])


async def save(interaction: discord.Interaction,
               change: Callable[[Dict[str, Any]], Optional[str]], screen: str, arg: str) -> None:
    """Apply ``change`` to the fresh config and redraw ``screen``.

    ``change`` may return the key of an error, in which case nothing is saved.
    """
    await ack(interaction)
    client = interaction.client
    locale = i18n.get_user_locale(interaction)
    config = rules.normalize_config(await _load(client, interaction.guild_id))
    used_before = {l["pole_id"] for l in config["ladders"]}
    problem = change(config)
    if problem:
        await say(interaction, t(f"modules.staff.errors.{problem}", locale=locale))
    else:
        # A pole that just lost its last grade disappears; the empty ones made
        # on the dashboard stay.
        used = {l["pole_id"] for l in config["ladders"]}
        config["poles"] = [p for p in config["poles"] 
                           if p["id"] in used or p["id"] not in used_before]
        ok, error = await client.module_manager.save_module_config(
            interaction.guild_id, MODULE_ID, config, actor_id=interaction.user.id,
            locale=locale)
        if not ok:
            await say(interaction, t("modules.config.save.error", locale=locale, error=error or ""))
    await _render(interaction, screen, arg)


def _on_grade(grade_id: str, apply: Callable) -> Callable:
    def change(config):
        found = rules.find_grade(config, grade_id)
        if found is None:
            return "grade_not_found"
        return apply(config, *found)
    return change


class _TextModal(BaseModal):
    def __init__(self, title: str, value: str, on_value: Callable, *, max_length: int):
        super().__init__(title=title[:45], timeout=None)
        self.on_value = on_value
        self.field = ui.TextInput(default=value or None, max_length=max_length)
        self.add_item(ui.Label(text=title[:45], component=self.field))

    async def on_submit(self, interaction: discord.Interaction):
        if await check_guild_perms(interaction):
            await self.on_value(interaction, self.field.value.strip())


_SWITCHES = {"ranks_enabled": ("ranks", "enabled"), "notify_member": ("ranks", "notify_member"),
             "reason_required": ("ranks", "reason_required"),
             "abs_enabled": ("absences", "enabled"),
             "approval": ("absences", "approval_required"),
             "notify_managers": ("absences", "notify_managers")}


async def _button(interaction, action: str, screen: str, arg: str) -> None:
    locale = i18n.get_user_locale(interaction)
    if action == "open":
        if screen == "recruitment":
            await _open_recruitment(interaction)
        else:
            await ack(interaction)
            await _render(interaction, screen, arg)
    elif action == "back":
        await open_main_config(interaction)
    elif action == "max_days":
        async def set_days(inner, value):
            def apply(config):
                if not value.isdigit() or int(value) > rules.MAX_ABSENCE_DAYS:
                    return "max_days"
                config["absences"]["max_days"] = int(value)
            await save(inner, apply, "absences", "-")
        await interaction.response.send_modal(_TextModal(
            _t("absences.max_modal", locale), "", set_days, max_length=3))
    elif action == "remove_grade":
        await save(interaction, _on_grade(
            arg, lambda c, l, g, i: rules.remove_grade(c, arg)), "hierarchy", "-")
    elif action in _SWITCHES:
        section, key = _SWITCHES[action]

        def flip(config):
            config[section][key] = not config[section][key]
        await save(interaction, flip, screen, "-")


async def _select(interaction, action: str, arg: str, values: List[str]) -> None:
    value = values[0] if values else None
    if action == "pick_grade":
        await ack(interaction)
        if value and value.startswith("more."):
            await _render(interaction, "hierarchy", value[5:])
        else:
            await _render(interaction, "grade", value or "-")
    elif action == "pole" and value in ("new", "rename"):
        await _name_pole(interaction, arg, new=value == "new")
    elif action in ("next", "manager", "pole"):
        choice = None if value in (None, "none") else value

        def apply(config, ladder, grade, index):
            if action == "next":
                rules.set_next(config, arg, choice)
            elif action == "manager":
                rules.set_manager(config, ladder, choice)
            else:
                def position(role_id):
                    role = interaction.guild.get_role(role_id)
                    return role.position if role else 0
                rules.join_pole(config, ladder, choice, position)
        await save(interaction, _on_grade(arg, apply), "grade", arg)


async def _name_pole(interaction, grade_id: str, *, new: bool) -> None:
    """Name of a new pole for the grade, or of the one it is in."""
    locale = i18n.get_user_locale(interaction)
    current = ""
    if not new:
        ok, stored = await load_before_modal(
            interaction, _load(interaction.client, interaction.guild_id))
        if not ok:
            return
        config = rules.normalize_config(stored)
        found = rules.find_grade(config, grade_id)
        pole = rules.pole_by_id(config, found[0]["pole_id"]) if found else None
        current = pole["name"] if pole else ""

    async def submit(inner, name):
        def apply(config, ladder, grade, index):
            if not name:
                return "name_required"
            pole = rules.pole_by_id(config, ladder["pole_id"])
            if new:
                if len(config["poles"]) >= rules.MAX_POLES:
                    return "limits"
                pole = {"id": rules.new_id("pl"), "color": None, "role_ids": []}
                config["poles"].append(pole)
                rules.set_pole(config, ladder, pole["id"])
            if pole:
                pole["name"] = name
        await save(inner, _on_grade(grade_id, apply), "grade", grade_id)
    await interaction.response.send_modal(_TextModal(
        _t("ladder.pole_name", locale), current, submit, max_length=rules.MAX_NAME))


async def _role(interaction, action: str, arg: str, values: List[str]) -> None:
    role_id = int(values[0]) if values else None

    if action == "add_grades":
        # The order of the server is the best first guess: highest role on top.
        roles = {int(v): interaction.guild.get_role(int(v)) for v in values}
        ordered = sorted(roles, key=lambda r: -(roles[r].position if roles[r] else 0))

        def add(config):
            return None if rules.add_grades(config, ordered) else "staff_duplicate_role"
        await save(interaction, add, "hierarchy", "-")
    elif action == "change_role" and role_id:
        await save(interaction, _on_grade(
            arg, lambda c, l, g, i: g.update(role_id=role_id)), "grade", arg)
    elif action == "staff_roles":
        await save(interaction, lambda c: c.update(staff_role_ids=[int(v) for v in values]),
                   "common", "-")
    elif action == "pole_common":
        def share_with(config):
            pole = rules.pole_by_id(config, arg)
            if pole is None:
                return "staff_unknown_pole"
            pole["role_ids"] = [int(v) for v in values]
        await save(interaction, share_with, "common", "-")
    elif action == "pole_roles":
        def share(config, ladder, grade, index):
            pole = rules.pole_by_id(config, ladder["pole_id"])
            if pole:
                pole["role_ids"] = [int(v) for v in values]
        await save(interaction, _on_grade(arg, share), "grade", arg)
    elif action == "absent_role":
        await save(interaction, lambda c: c["absences"].update(absent_role_id=role_id),
                   "absences", "-")


_CHANNELS = {"announce": ("ranks", "announce_channel_id", "ranks"),
             "log": ("ranks", "log_channel_id", "ranks"),
             "absence_channel": ("absences", "channel_id", "absences")}


async def _channel(interaction, action: str, values: List[str]) -> None:
    section, key, screen = _CHANNELS[action]
    channel_id = int(values[0]) if values else None
    await save(interaction, lambda c: c[section].update({key: channel_id}), screen, "-")


async def _open_recruitment(interaction) -> None:
    from modules.configs.recruitment_config import RecruitmentConfigView
    from modules.recruitment import RecruitmentModule

    await ack(interaction)
    bot, guild_id = interaction.client, interaction.guild_id
    locale = i18n.get_user_locale(interaction)
    stored = await bot.module_manager.get_module_config(guild_id, "recruitment") or {}
    if not await check_bot_perms(
            interaction, RecruitmentModule.required_permissions(), followup=True,
            module_name=t("modules.recruitment.name", locale=locale),
            channel_requirements=RecruitmentModule.channel_requirements(stored) if stored else {}):
        return
    await show(interaction, RecruitmentConfigView(
        bot, guild_id, interaction.user.id, locale, stored, manage_guild=True))


# --------------------------------------------------------------------------- #
# Controls
# --------------------------------------------------------------------------- #

_ARG = r"(?P<arg>[a-z0-9_.\-]+)"


class CfgButton(ui.DynamicItem[ui.Button],
                template=rf"{_CID}:btn:(?P<action>[a-z_]+):(?P<screen>[a-z]+):{_ARG}"):
    def __init__(self, action: str, screen: str, arg: str, *, label: str = "",
                 emoji: Optional[str] = None,
                 style: discord.ButtonStyle = discord.ButtonStyle.secondary,
                 disabled: bool = False):
        super().__init__(ui.Button(
            label=label[:80] or "—", style=style, disabled=disabled,
            emoji=discord.PartialEmoji.from_str(emoji) if emoji else None,
            custom_id=f"{_CID}:btn:{action}:{screen}:{arg}"))
        self.action, self.screen, self.arg = action, screen, arg

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["action"], match["screen"], match["arg"], label=item.label or "")

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        if await check_guild_perms(interaction):
            await _button(interaction, self.action, self.screen, self.arg)


class CfgSelect(ui.DynamicItem[ui.Select],
                template=rf"{_CID}:sel:(?P<action>[a-z_]+):{_ARG}"):
    def __init__(self, action: str, arg: str, *, options=None, placeholder: str = "",
                 item: Optional[ui.Select] = None):
        super().__init__(item or ui.Select(
            custom_id=f"{_CID}:sel:{action}:{arg}", placeholder=placeholder[:150] or None,
            options=options or [discord.SelectOption(label="—", value="none")]))
        self.action, self.arg = action, arg

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["action"], match["arg"], item=item)

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        if await check_guild_perms(interaction):
            await _select(interaction, self.action, self.arg,
                          list((interaction.data or {}).get("values") or []))


class CfgRoleSelect(ui.DynamicItem[ui.RoleSelect],
                    template=rf"{_CID}:role:(?P<action>[a-z_]+):{_ARG}"):
    def __init__(self, action: str, arg: str, *, placeholder: str = "",
                 defaults: Optional[List[int]] = None, max_values: int = 1,
                 item: Optional[ui.RoleSelect] = None):
        if item is None:
            # Settings can be emptied; adding or changing a grade needs a role.
            item = ui.RoleSelect(
                custom_id=f"{_CID}:role:{action}:{arg}",
                min_values=0 if action in (
                    "staff_roles", "pole_roles", "pole_common", "absent_role") else 1,
                max_values=max_values, placeholder=placeholder[:150] or None)
            if defaults:
                item.default_values = [discord.Object(id=r) for r in defaults]
        super().__init__(item)
        self.action, self.arg = action, arg

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["action"], match["arg"], item=item)

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        if await check_guild_perms(interaction):
            await _role(interaction, self.action, self.arg,
                        list((interaction.data or {}).get("values") or []))


class CfgChannelSelect(ui.DynamicItem[ui.ChannelSelect],
                       template=rf"{_CID}:ch:(?P<action>[a-z_]+):{_ARG}"):
    def __init__(self, action: str, arg: str, *, default: Optional[int] = None,
                 item: Optional[ui.ChannelSelect] = None):
        if item is None:
            item = ui.ChannelSelect(custom_id=f"{_CID}:ch:{action}:{arg}", min_values=0,
                                    channel_types=TEXT_TYPES)
            if default:
                item.default_values = [discord.Object(id=default)]
        super().__init__(item)
        self.action, self.arg = action, arg

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["action"], match["arg"], item=item)

    @_guarded
    async def callback(self, interaction: discord.Interaction):
        if await check_guild_perms(interaction):
            await _channel(interaction, self.action,
                           list((interaction.data or {}).get("values") or []))


DYNAMIC_ITEMS = (CfgButton, CfgSelect, CfgRoleSelect, CfgChannelSelect)


class StaffConfigPersistence(BaseView):
    """Registers the panel's dynamic items (Manage Server, checked on each click)."""

    __persistent__ = True

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_dynamic_items(*DYNAMIC_ITEMS)
