"""
Configuration UI for the staff team (``/config`` -> Staff team).

One entry for the ``staff`` and ``recruitment`` modules (``CONFIG_PARENT``):

  Home (four functions and their state)
   ├── Hierarchy ──► one ladder ──► one grade
   ├── Ranks
   ├── Absences
   └── Recruitment (its own screens, modules/configs/recruitment_config.py)

Every change is saved at once. Persistent (dynamic items: the custom_id says
which screen and which ladder / grade); auth: Manage Server, on every click.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Callable, Dict, List, Optional

import discord
from discord import ui

from cogs.error_handler import BaseModal, BaseView
from config import DASHBOARD_URL
from core.staff import rules
from modules.configs._common import (
    ack, check_bot_perms, check_guild_perms, config_state, crumb, load_before_modal,
    merged_state, module_manage_button, open_main_config, say, show, state_accent,
)
from utils.emojis import (ACCOUNT_TREE, BACK, EVENT_BUSY, GROUPS, MILITARY_TECH,
                          PERSON_ADD, WARNING)
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.modules.staff_config")

MODULE_ID = "staff"
_P = "modules.staff.config"
_CID = "moddy:staffcfg"
#: Ladders listed per page of the hierarchy (a select takes 25 options).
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


def _ladder_label(guild, ladder) -> str:
    grades = ladder["grades"]
    text = _role_name(guild, grades[0]["role_id"])
    if len(grades) > 1:
        text += f" → {_role_name(guild, grades[-1]['role_id'])}"
    return text[:100]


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


def _ladder_tree(config, ladder, locale: str) -> str:
    """The grades, highest first, indented; then who manages the ladder."""
    lines = [f"{'  ' * min(i, 4)}- <@&{g['role_id']}>" for i, g in enumerate(ladder["grades"])]
    found = rules.find_grade(config, ladder["manager_grade_id"])
    if found:
        role = f"<@&{found[1]['role_id']}>"
        lines.append(f"-# {_t('hierarchy.managed_by', locale, role=role)}")
    return "\n".join(lines)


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
        f"### {GROUPS} {t('modules.staff.name', locale=locale)}\n{_t('home.description', locale)}"))
    grades = sum(len(l["grades"]) for l in config["ladders"])
    ranks, absences = config["ranks"], config["absences"]
    positions = (recruitment or {}).get("positions") or []
    on, off = _t("on", locale), _t("off", locale)
    needs = _t("home.needs_hierarchy", locale)
    sections = (
        ("hierarchy", ACCOUNT_TREE,
         _t("home.hierarchy_state", locale, ladders=len(config["ladders"]), grades=grades)
         if config["ladders"] else _t("home.hierarchy_empty", locale)),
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


def hierarchy_screen(guild, config, *, start: int, locale: str) -> ui.LayoutView:
    view, container = _page(locale, _t("hierarchy.title", locale))
    container.add_item(ui.TextDisplay(
        f"### {ACCOUNT_TREE} {_t('hierarchy.title', locale)}\n{_t('hierarchy.help', locale)}"))
    budget = 3000
    for pole in [None, *config["poles"]]:
        pole_id = pole["id"] if pole else None
        trees = [_ladder_tree(config, l, locale) for l in config["ladders"]
                 if l["pole_id"] == pole_id]
        if not trees:
            continue
        head = f"**{discord.utils.escape_markdown(pole['name'])}**\n" if pole else ""
        block = head + "\n\n".join(trees)
        if len(block) > budget:
            container.add_item(ui.TextDisplay(f"-# {_t('hierarchy.more', locale)}"))
            break
        budget -= len(block)
        container.add_item(ui.Separator())
        container.add_item(ui.TextDisplay(block))
    if not config["ladders"]:
        container.add_item(ui.TextDisplay(_t("hierarchy.empty", locale)))
    warning = _role_warning(guild, rules.grade_role_ids(config), locale)
    if warning:
        container.add_item(ui.TextDisplay(warning))
    container.add_item(ui.Separator())
    ladders = config["ladders"]
    if ladders:
        start = start if 0 <= start < len(ladders) else 0
        options = [discord.SelectOption(label=_ladder_label(guild, l), value=l["id"])
                   for l in ladders[start:start + PAGE]]
        if len(ladders) > PAGE:
            options.append(discord.SelectOption(
                label=_t("hierarchy.next_page", locale),
                value=f"more.{start + PAGE if start + PAGE < len(ladders) else 0}"))
        container.add_item(ui.ActionRow(CfgSelect(
            "pick_ladder", "-", options=options,
            placeholder=_t("hierarchy.pick_ladder", locale))))
    if len(ladders) < rules.MAX_LADDERS:
        container.add_item(ui.ActionRow(CfgRoleSelect(
            "new_ladder", "-", placeholder=_t("hierarchy.new_ladder", locale))))
    view.add_item(ui.ActionRow(
        _back("home", "-", locale),
        ui.Button(label=_t("hierarchy.dashboard", locale), style=discord.ButtonStyle.link,
                  url=f"{DASHBOARD_URL}/servers/{guild.id if guild else 0}"
                      "/modules/staff?view=hierarchy")))
    return view


def manager_options(config, ladder) -> List[str]:
    """Grades of the other ladders that would not create a loop."""
    result = []
    for other in config["ladders"]:
        if other["id"] == ladder["id"]:
            continue
        current, seen = other, set()
        while current and current["id"] != ladder["id"] and current["id"] not in seen:
            seen.add(current["id"])
            found = rules.find_grade(config, current["manager_grade_id"])
            current = found[0] if found else None
        if current is None or current["id"] != ladder["id"]:
            result += [g["id"] for g in other["grades"]]
    return result


def ladder_screen(guild, config, ladder, *, locale: str) -> ui.LayoutView:
    view, container = _page(locale, _t("hierarchy.title", locale))
    pole = rules.pole_by_id(config, ladder["pole_id"])
    head = f"  ·  {discord.utils.escape_markdown(pole['name'])}" if pole else ""
    container.add_item(ui.TextDisplay(
        f"### {_t('ladder.title', locale)}{head}\n{_ladder_tree(config, ladder, locale)}"))
    warning = _role_warning(guild, [g["role_id"] for g in ladder["grades"]], locale)
    if warning:
        container.add_item(ui.TextDisplay(warning))
    lid = ladder["id"]
    container.add_item(ui.Separator())
    container.add_item(ui.ActionRow(CfgSelect("pick_grade", lid, options=[
        discord.SelectOption(label=_role_name(guild, g["role_id"])[:100], value=g["id"])
        for g in ladder["grades"][:25]], placeholder=_t("ladder.pick_grade", locale))))
    if sum(len(l["grades"]) for l in config["ladders"]) < rules.MAX_GRADES:
        container.add_item(ui.ActionRow(CfgRoleSelect(
            "add_grade", lid, placeholder=_t("ladder.add_grade", locale))))
    managers = manager_options(config, ladder)
    current = ladder["manager_grade_id"]
    if current and current not in managers[:24]:
        managers.insert(0, current)
    if managers:
        options = [discord.SelectOption(label=_t("ladder.no_manager", locale), value="none",
                                        default=not current)]
        for grade_id in managers[:24]:
            role_id = rules.find_grade(config, grade_id)[1]["role_id"]
            options.append(discord.SelectOption(
                label=_t("ladder.managed_by", locale, role=_role_name(guild, role_id))[:100],
                value=grade_id, default=grade_id == current))
        container.add_item(ui.ActionRow(CfgSelect("manager", lid, options=options)))
    if config["poles"]:
        options = [discord.SelectOption(label=_t("ladder.no_pole", locale), value="none",
                                        default=pole is None)]
        options += [discord.SelectOption(label=p["name"][:100] or "—", value=p["id"],
                                         default=pole is not None and p["id"] == pole["id"])
                    for p in config["poles"]]
        container.add_item(ui.ActionRow(CfgSelect("pole", lid, options=options)))
    pole_row = ui.ActionRow()
    if len(config["poles"]) < rules.MAX_POLES:
        pole_row.add_item(CfgButton("new_pole", "ladder", lid, label=_t("ladder.new_pole", locale)))
    if pole is not None:
        pole_row.add_item(CfgButton("rename_pole", "ladder", lid,
                                    label=_t("ladder.rename_pole", locale)))
    if pole_row.children:
        container.add_item(pole_row)
    index = config["ladders"].index(ladder)
    view.add_item(ui.ActionRow(
        _back("hierarchy", "-", locale),
        CfgButton("ladder_up", "ladder", lid, label=_t("up", locale), disabled=index == 0),
        CfgButton("ladder_down", "ladder", lid, label=_t("down", locale),
                  disabled=index == len(config["ladders"]) - 1),
        CfgButton("delete_ladder", "ladder", lid, label=_t("ladder.delete", locale),
                  style=discord.ButtonStyle.danger)))
    return view


def grade_screen(guild, config, grade_id: str, *, locale: str) -> ui.LayoutView:
    ladder, grade, index = rules.find_grade(config, grade_id)
    view, container = _page(locale, _t("hierarchy.title", locale))
    container.add_item(ui.TextDisplay(
        f"### {_t('grade.title', locale)}\n<@&{grade['role_id']}>\n-# "
        + _t("grade.rank", locale, rank=index + 1, total=len(ladder["grades"]))))
    container.add_item(ui.ActionRow(CfgRoleSelect(
        "change_role", grade_id, placeholder=_t("grade.change_role", locale),
        defaults=[grade["role_id"]])))
    view.add_item(ui.ActionRow(
        _back("ladder", ladder["id"], locale),
        CfgButton("grade_up", "grade", grade_id, label=_t("up", locale), disabled=index == 0),
        CfgButton("grade_down", "grade", grade_id, label=_t("down", locale),
                  disabled=index == len(ladder["grades"]) - 1),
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
    staff_role = config["staff_role_id"]
    _picker(container, locale, "ranks.staff_role", CfgRoleSelect(
        "staff_role", "-", defaults=[staff_role] if staff_role else None))
    warning = _role_warning(guild, [staff_role] if staff_role else [], locale)
    if warning:
        container.add_item(ui.TextDisplay(warning))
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
    if screen == "grade":
        if rules.find_grade(config, arg):
            return grade_screen(guild, config, arg, locale=locale)
        screen, arg = "hierarchy", "-"
    if screen == "ladder":
        ladder = rules.ladder_by_id(config, arg)
        if ladder:
            return ladder_screen(guild, config, ladder, locale=locale)
        screen, arg = "hierarchy", "-"
    if screen == "hierarchy":
        return hierarchy_screen(guild, config, start=int(arg) if arg.isdigit() else 0,
                                locale=locale)
    if screen == "ranks":
        return ranks_screen(guild, config, locale=locale)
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
    await show(interaction, await build(interaction.client, interaction.guild_id, screen, arg,
                                        i18n.get_user_locale(interaction)))


async def save(interaction: discord.Interaction,
               change: Callable[[Dict[str, Any]], Optional[str]], screen: str, arg: str) -> None:
    """Apply ``change`` to the fresh config and redraw ``screen``.

    ``change`` may return the key of an error, in which case nothing is saved.
    """
    await ack(interaction)
    client = interaction.client
    locale = i18n.get_user_locale(interaction)
    config = rules.normalize_config(await _load(client, interaction.guild_id))
    problem = change(config)
    if problem:
        await say(interaction, t(f"modules.staff.errors.{problem}", locale=locale))
    else:
        # A pole is only a label of ladders: an empty one disappears.
        used = {l["pole_id"] for l in config["ladders"]}
        config["poles"] = [p for p in config["poles"] if p["id"] in used]
        ok, error = await client.module_manager.save_module_config(
            interaction.guild_id, MODULE_ID, config, actor_id=interaction.user.id,
            locale=locale)
        if not ok:
            await say(interaction, t("modules.config.save.error", locale=locale, error=error or ""))
    await _render(interaction, screen, arg)


def _move(items: List[Any], index: int, step: int) -> None:
    other = index + step
    if 0 <= other < len(items):
        items[index], items[other] = items[other], items[index]


def _clean_managers(config) -> None:
    """A grade that disappeared manages nothing any more."""
    for ladder in config["ladders"]:
        if ladder["manager_grade_id"] and not rules.find_grade(config, ladder["manager_grade_id"]):
            ladder["manager_grade_id"] = None


def _on_grade(grade_id: str, apply: Callable) -> Callable:
    def change(config):
        found = rules.find_grade(config, grade_id)
        if found is None:
            return "grade_not_found"
        apply(config, *found)
        config["ladders"] = [l for l in config["ladders"] if l["grades"]]
        _clean_managers(config)
    return change


def _on_ladder(ladder_id: str, apply: Callable) -> Callable:
    def change(config):
        ladder = rules.ladder_by_id(config, ladder_id)
        if ladder is None:
            return "grade_not_found"
        return apply(config, ladder)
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
    elif action == "new_pole":
        async def create(inner, name):
            def apply(config, ladder):
                if not name:
                    return "name_required"
                if len(config["poles"]) >= rules.MAX_POLES:
                    return "limits"
                pole = {"id": rules.new_id("pl"), "name": name, "color": None}
                config["poles"].append(pole)
                ladder["pole_id"] = pole["id"]
            await save(inner, _on_ladder(arg, apply), "ladder", arg)
        await interaction.response.send_modal(_TextModal(
            _t("ladder.pole_name", locale), "", create, max_length=rules.MAX_NAME))
    elif action == "rename_pole":
        ok, stored = await load_before_modal(interaction, _load(interaction.client,
                                                                interaction.guild_id))
        if not ok:
            return
        config = rules.normalize_config(stored)
        ladder = rules.ladder_by_id(config, arg)
        pole = rules.pole_by_id(config, ladder["pole_id"]) if ladder else None

        async def rename(inner, name):
            def apply(config, ladder):
                current = rules.pole_by_id(config, ladder["pole_id"])
                if current and name:
                    current["name"] = name
            await save(inner, _on_ladder(arg, apply), "ladder", arg)
        await interaction.response.send_modal(_TextModal(
            _t("ladder.pole_name", locale), pole["name"] if pole else "", rename,
            max_length=rules.MAX_NAME))
    elif action == "max_days":
        async def set_days(inner, value):
            def apply(config):
                if not value.isdigit() or int(value) > rules.MAX_ABSENCE_DAYS:
                    return "max_days"
                config["absences"]["max_days"] = int(value)
            await save(inner, apply, "absences", "-")
        await interaction.response.send_modal(_TextModal(
            _t("absences.max_modal", locale), "", set_days, max_length=3))
    elif action in ("ladder_up", "ladder_down"):
        step = -1 if action == "ladder_up" else 1
        await save(interaction, _on_ladder(
            arg, lambda c, l: _move(c["ladders"], c["ladders"].index(l), step)), "ladder", arg)
    elif action == "delete_ladder":
        def delete(config, ladder):
            config["ladders"].remove(ladder)
            _clean_managers(config)
        await save(interaction, _on_ladder(arg, delete), "hierarchy", "-")
    elif action in ("grade_up", "grade_down"):
        step = -1 if action == "grade_up" else 1
        await save(interaction, _on_grade(
            arg, lambda c, l, g, i: _move(l["grades"], i, step)), "grade", arg)
    elif action == "remove_grade":
        await ack(interaction)
        found = rules.find_grade(rules.normalize_config(
            await _load(interaction.client, interaction.guild_id)), arg)

        def remove(config, ladder, grade, index):
            del ladder["grades"][index]
        await save(interaction, _on_grade(arg, remove), "ladder", found[0]["id"] if found else "-")
    elif action in _SWITCHES:
        section, key = _SWITCHES[action]

        def flip(config):
            config[section][key] = not config[section][key]
        await save(interaction, flip, screen, "-")


async def _select(interaction, action: str, arg: str, values: List[str]) -> None:
    value = values[0] if values else None
    if action == "pick_ladder":
        await ack(interaction)
        if value and value.startswith("more."):
            await _render(interaction, "hierarchy", value[5:])
        else:
            await _render(interaction, "ladder", value or "-")
    elif action == "pick_grade":
        await ack(interaction)
        await _render(interaction, "grade", value or "-")
    elif action in ("manager", "pole"):
        key = "manager_grade_id" if action == "manager" else "pole_id"

        def apply(config, ladder):
            ladder[key] = None if value in (None, "none") else value
        await save(interaction, _on_ladder(arg, apply), "ladder", arg)


async def _role(interaction, action: str, arg: str, values: List[str]) -> None:
    role_id = int(values[0]) if values else None

    def new_grade():
        return {"id": rules.new_id("g"), "role_id": role_id}

    if action == "new_ladder" and role_id:
        ladder_id = rules.new_id("l")

        def create(config):
            config["ladders"].append({"id": ladder_id, "pole_id": None,
                                      "manager_grade_id": None, "grades": [new_grade()]})
        await save(interaction, create, "ladder", ladder_id)
    elif action == "add_grade" and role_id:
        await save(interaction, _on_ladder(
            arg, lambda c, l: l["grades"].append(new_grade())), "ladder", arg)
    elif action == "change_role" and role_id:
        await save(interaction, _on_grade(
            arg, lambda c, l, g, i: g.update(role_id=role_id)), "grade", arg)
    elif action == "staff_role":
        await save(interaction, lambda c: c.update(staff_role_id=role_id), "ranks", "-")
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
                 defaults: Optional[List[int]] = None, item: Optional[ui.RoleSelect] = None):
        if item is None:
            # Settings can be emptied; adding or changing a grade needs a role.
            item = ui.RoleSelect(
                custom_id=f"{_CID}:role:{action}:{arg}",
                min_values=0 if action in ("staff_role", "absent_role") else 1,
                placeholder=placeholder[:150] or None)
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
