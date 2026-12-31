"""``/config`` → *Transfer from Manage*.

What was moved, what is left for later, what is not taken over, what the admin
has to choose, and what is missing module by module. Every control is a
persistent dynamic item (``moddy:manage_migration:*``); each click re-checks
Manage Server and redraws from the stored transfer, so the screen is the same
before and after a restart. See docs/features/MANAGE_MIGRATION.md.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import discord
from discord import ui

from cogs.error_handler import BaseView
from config import COLORS
from core.managemigration import guard
from core.managemigration.base import DONE, FAILED, KEPT, LATER, PENDING
from core.managemigration.registry import NOT_TAKEN, ORDER, SET_UP_AGAIN, converters
from modules.configs._common import (
    ack, breadcrumb, check_guild_perms, open_main_config, quote, say, show,
)
from moddy.ui import Collapsible, CollapsibleItem
from services.manage_migration_service import MigrationError
from utils.emojis import BACK, DONE as DONE_ICON, ERROR, PENDING as PENDING_ICON, SYNC, WARNING
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.modules.manage_migration_config")

PREFIX = "moddy:manage_migration"
RUNNING = ("pending", "exporting", "importing")
#: Lines of missing details shown for one module.
MAX_DETAILS = 8
#: Modules that get their own foldable list (a Collapsible holds 10 items).
MAX_FOLDS = 10


def _t(key: str, locale: str, **values) -> str:
    return t(f"manage_migration.{key}", locale=locale, **values)


def module_name(key: str, locale: str) -> str:
    return _t(f"modules.{key}", locale)


def error_text(code: str, locale: str) -> str:
    text = _t(f"errors.{code}", locale)
    return _t("errors.internal", locale) if text.startswith("[") else text


def detail_line(entry: Dict[str, Any], locale: str) -> str:
    """One "not moved" line of the report, from its code and numbers."""
    text = _t(f"report.codes.{entry.get('code')}", locale, **(entry.get("params") or {}))
    return _t("report.other", locale) if text.startswith("[") else text


def _groups(row: Dict[str, Any]) -> Dict[str, List[str]]:
    modules, choices = row.get("modules") or {}, row.get("choices") or {}
    groups: Dict[str, List[str]] = {
        "done": [], "choose": [], "kept": [], "later": [], "failed": [], "pending": []}
    for key in ORDER:
        status = modules.get(key)
        if status == KEPT:
            groups["kept" if choices.get(key) == "moddy" else "choose"].append(key)
        elif status in (DONE, LATER, FAILED, PENDING):
            groups[status].append(key)
    return groups


_GROUP_ICONS = {"done": DONE_ICON, "choose": WARNING, "kept": DONE_ICON, "later": PENDING_ICON,
                "failed": ERROR, "pending": PENDING_ICON}


def _group_block(group: str, keys: List[str], locale: str) -> str:
    names = ", ".join(module_name(k, locale) for k in keys)
    return f"{_GROUP_ICONS[group]} **{_t(f'screen.groups.{group}', locale)}**\n-# {names}"


def _details(row: Dict[str, Any], locale: str) -> Optional[Collapsible]:
    """What is missing, one foldable item per module."""
    report = row.get("report") or {}
    items = []
    for key in ORDER:
        missing = ((report.get("modules") or {}).get(key) or {}).get("missing") or []
        if not missing:
            continue
        lines = [f"- {detail_line(entry, locale)}" for entry in missing[:MAX_DETAILS]]
        if len(missing) > MAX_DETAILS:
            lines.append(_t("report.more", locale, count=len(missing) - MAX_DETAILS))
        items.append(CollapsibleItem(
            ui.TextDisplay("\n".join(lines)[:700]),
            label=_t("screen.missing", locale, module=module_name(key, locale))[:100]))
    return Collapsible(*items[:MAX_FOLDS]) if items else None


# --------------------------------------------------------------------------- #
# Controls
# --------------------------------------------------------------------------- #

async def _authorised(interaction: discord.Interaction):
    """The service when the feature is on and the clicker manages the server."""
    service = getattr(interaction.client, "manage_migration", None)
    if service is None or not service.enabled or interaction.guild is None:
        await say(interaction, error_text("disabled", i18n.get_user_locale(interaction)))
        return None
    if not await check_guild_perms(interaction):
        return None
    return service


async def _redraw(interaction: discord.Interaction, service) -> None:
    locale = i18n.get_user_locale(interaction)
    await show(interaction, await ManageMigrationView.create(
        interaction.client, interaction.guild_id, locale))


async def _perform(interaction: discord.Interaction, service, call) -> None:
    """Run a transfer action with the "in progress" screen, then the result."""
    locale = i18n.get_user_locale(interaction)
    await ack(interaction)
    await show(interaction, ManageMigrationView(
        interaction.guild_id, locale, {"transfer": {"state": "importing"}, "configured": []}))
    try:
        await call()
    except MigrationError as exc:
        await _redraw(interaction, service)
        await say(interaction, f"{ERROR} {error_text(exc.code, locale)}")
        return
    await _redraw(interaction, service)


class ManageMigrationButton(
    ui.DynamicItem[ui.Button],
    template=r"moddy:manage_migration:screen:(?P<action>open|start|refresh|finish|cancel|confirm|home|back)",
):
    """Auth: Manage Server, re-checked on every click (and again by the service)."""

    LABELS = {"open": "open", "start": "start", "refresh": "refresh", "finish": "finish",
              "cancel": "cancel", "confirm": "confirm", "home": "back", "back": "back"}
    STYLES = {"start": discord.ButtonStyle.primary, "finish": discord.ButtonStyle.primary,
              "cancel": discord.ButtonStyle.secondary, "confirm": discord.ButtonStyle.danger}

    def __init__(self, action: str, locale: str = "en-US", label: Optional[str] = None):
        super().__init__(ui.Button(
            label=_t(f"screen.buttons.{label or self.LABELS[action]}", locale),
            style=self.STYLES.get(action, discord.ButtonStyle.secondary),
            emoji=discord.PartialEmoji.from_str(BACK) if action in ("home", "back") else None,
            custom_id=f"{PREFIX}:screen:{action}"))
        self.action = action

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button, match):
        return cls(match["action"])

    async def callback(self, interaction: discord.Interaction):
        service = await _authorised(interaction)
        if service is None:
            return
        if self.action == "back":          # to the /config home
            await open_main_config(interaction)
            return
        await ack(interaction)
        guild, user_id = interaction.guild, interaction.user.id
        locale = i18n.get_user_locale(interaction)
        if self.action in ("open", "refresh", "home"):
            await _redraw(interaction, service)
        elif self.action == "start":
            await _perform(interaction, service, lambda: service.start(guild, "moddy", user_id))
        elif self.action == "finish":
            await _perform(interaction, service, lambda: service.finish(guild, user_id))
        elif self.action == "cancel":
            await show(interaction, build_confirm(locale))
        else:
            try:
                await service.cancel(guild, user_id)
            except MigrationError as exc:
                await say(interaction, f"{ERROR} {error_text(exc.code, locale)}")
            await _redraw(interaction, service)


class ManageMigrationPick(ui.DynamicItem[ui.Select], template=r"moddy:manage_migration:screen:pick:module"):
    """Which of the modules already set up in Moddy to decide about."""

    def __init__(self, keys: Optional[List[str]] = None, locale: str = "en-US"):
        options = [discord.SelectOption(label=module_name(key, locale)[:100], value=key)
                   for key in keys or []] or [discord.SelectOption(label="-", value="-")]
        super().__init__(ui.Select(
            placeholder=_t("screen.pick", locale), options=options[:25],
            min_values=1, max_values=1, custom_id=f"{PREFIX}:screen:pick:module"))

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Select, match):
        return cls()

    async def callback(self, interaction: discord.Interaction):
        if await _authorised(interaction) is None:
            return
        key = (interaction.data.get("values") or [""])[0]
        if key not in ORDER:
            return
        await show(interaction, build_choice(key, i18n.get_user_locale(interaction)))


class ManageMigrationKeep(
    ui.DynamicItem[ui.Button],
    template=r"moddy:manage_migration:keep:(?P<choice>manage|moddy):(?P<key>[a-z]{1,20})",
):
    def __init__(self, choice: str, key: str, locale: str = "en-US"):
        super().__init__(ui.Button(
            label=_t(f"screen.buttons.keep_{choice}", locale),
            style=discord.ButtonStyle.primary if choice == "moddy"
            else discord.ButtonStyle.secondary,
            custom_id=f"{PREFIX}:keep:{choice}:{key}"))
        self.choice, self.key = choice, key

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button, match):
        return cls(match["choice"], match["key"])

    async def callback(self, interaction: discord.Interaction):
        service = await _authorised(interaction)
        if service is None or self.key not in ORDER:
            return
        await _perform(interaction, service, lambda: service.choose(
            interaction.guild, self.key, self.choice, interaction.user.id))


# --------------------------------------------------------------------------- #
# Screens
# --------------------------------------------------------------------------- #

def _frame(locale: str, color: str = "primary", *crumbs: str) -> ui.Container:
    title = _t("title", locale)
    box = ui.Container(accent_colour=discord.Colour(COLORS[color]))
    box.add_item(breadcrumb(locale, None, title, *crumbs))
    box.add_item(ui.TextDisplay(f"### {SYNC} {title}"))
    return box


def _view(box: ui.Container, *buttons: ui.Item) -> BaseView:
    view = BaseView()
    view.add_item(box)
    view.add_item(ui.ActionRow(*buttons))
    return view


def build_confirm(locale: str) -> BaseView:
    box = _frame(locale, "warning", _t("screen.buttons.cancel", locale))
    box.add_item(ui.TextDisplay(f"**{_t('confirm.question', locale)}**\n"
                                f"{_t('confirm.body', locale)}"))
    box.add_item(ui.TextDisplay(f"-# {_t('confirm.kept', locale)}"))
    return _view(box, ManageMigrationButton("home", locale),
                 ManageMigrationButton("confirm", locale))


def build_choice(key: str, locale: str) -> BaseView:
    name = module_name(key, locale)
    box = _frame(locale, "primary", name)
    box.add_item(ui.TextDisplay(f"**{_t('choice.question', locale, module=name)}**\n"
                                f"{_t('choice.body', locale)}"))
    return _view(box, ManageMigrationButton("home", locale),
                 ManageMigrationKeep("moddy", key, locale),
                 ManageMigrationKeep("manage", key, locale))


def _not_moved(keys: List[str]):
    """What stays behind: to set up again on Moddy, then what Moddy does not have."""
    return (("set_up", [k for k in keys if k in SET_UP_AGAIN]),
            ("not_taken", [k for k in keys if k not in SET_UP_AGAIN]))


class ManageMigrationView(BaseView):
    """The home of the screen, drawn from the stored transfer.

    Persistent: yes, through its dynamic items. Auth: Manage Server, re-checked
    on every click.
    """

    __persistent__ = True

    def __init__(self, guild_id: Optional[int] = None, locale: str = "en-US",
                 data: Optional[Dict[str, Any]] = None):
        super().__init__()  # timeout=None
        data = data or {}
        row = data.get("transfer")
        state = (row or {}).get("state")
        color = {"failed": "error", "done": "primary"}.get(state, "primary")
        box = _frame(locale, color)
        buttons: List[ui.Item] = [ManageMigrationButton("back", locale)]
        configured = data.get("configured") or []

        if row is None:
            box.add_item(ui.TextDisplay(_t("screen.never", locale)))
            self._manage_list(box, configured, locale)
            buttons.append(ManageMigrationButton("start", locale))
        elif state in RUNNING:
            box.add_item(ui.TextDisplay(f"{PENDING_ICON} {_t('screen.running', locale)}"))
            buttons.append(ManageMigrationButton("refresh", locale))
        elif state == "cancelled":
            box.add_item(ui.TextDisplay(_t("screen.cancelled", locale)))
            notes = [f"- {detail_line_cancel(entry, locale)}"
                     for entry in (row.get("report") or {}).get("cancel") or []]
            if notes:
                box.add_item(ui.TextDisplay("\n".join(notes)[:1000]))
            buttons.append(ManageMigrationButton("start", locale, "restart"))
        else:
            self._result(box, buttons, row, locale)

        self.add_item(box)
        self.add_item(ui.ActionRow(*buttons))

    @staticmethod
    def _manage_list(box: ui.Container, configured: List[str], locale: str) -> None:
        moved = [k for k in ORDER if k in configured]
        left = [k for k in NOT_TAKEN if k in configured]
        for heading, keys in (("on_manage", moved), *_not_moved(left)):
            if keys:
                names = "\n".join(module_name(k, locale) for k in keys)
                box.add_item(ui.TextDisplay(
                    f"**{_t(f'screen.groups.{heading}', locale)}**\n{quote(names)}"))

    @staticmethod
    def _result(box: ui.Container, buttons: List[ui.Item], row: Dict[str, Any],
                locale: str) -> None:
        state = row["state"]
        finished = row.get("finished_at")
        when = f"<t:{int(finished.timestamp())}:f>" if finished else ""
        intro = _t("screen.done" if state == "done" else "screen.failed", locale)
        if state == "failed" and row.get("error") not in (None, "modules_failed"):
            intro += f"\n{error_text(row['error'], locale)}"
        box.add_item(ui.TextDisplay(intro + (f"\n-# {when}" if when else "")))
        box.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        groups = _groups(row)
        not_taken = (row.get("report") or {}).get("not_taken") or []
        for group in ("done", "choose", "kept", "later", "failed", "pending"):
            keys = groups[group]
            if keys:
                box.add_item(ui.TextDisplay(_group_block(group, keys, locale)))
        for heading, keys in _not_moved(not_taken):
            if keys:
                names = ", ".join(module_name(k, locale) for k in keys)
                box.add_item(ui.TextDisplay(
                    f"**{_t(f'screen.groups.{heading}', locale)}**\n-# {names}"))
        # Removing Manage stops what still runs there: say so, by name.
        if groups["later"]:
            names = ", ".join(module_name(k, locale) for k in groups["later"])
            box.add_item(ui.TextDisplay(
                f"{WARNING} {_t('screen.keep_manage', locale, modules=names)}"))
        elif state == "done" and groups["done"] and not not_taken and not any(
                groups[g] for g in ("choose", "failed", "pending")):
            box.add_item(ui.TextDisplay(_t("screen.remove_manage", locale)))
        if not any(groups.values()) and not not_taken and state == "done":
            box.add_item(ui.TextDisplay(_t("screen.nothing", locale)))

        folds = _details(row, locale)
        if folds is not None:
            box.add_item(folds)
        if groups["choose"]:
            box.add_item(ui.ActionRow(ManageMigrationPick(groups["choose"], locale)))

        if state == "failed":
            buttons.append(ManageMigrationButton("start", locale, "retry"))
        elif groups["later"] or groups["failed"] or groups["pending"]:
            buttons.append(ManageMigrationButton("finish", locale))
        if guard.cancel_open():
            box.add_item(ui.TextDisplay("-# " + _t(
                "screen.cancel_until", locale,
                date=f"<t:{int(guard.cancel_deadline().timestamp())}:D>")))
            buttons.append(ManageMigrationButton("cancel", locale))

    @classmethod
    async def create(cls, bot, guild_id: int, locale: str) -> "ManageMigrationView":
        data = await bot.manage_migration.screen_data(guild_id)
        return cls(guild_id, locale, data)

    @classmethod
    def register_persistent(cls, bot) -> None:
        """Auth model: Manage Server in the guild (checked on every click)."""
        bot.add_dynamic_items(ManageMigrationButton, ManageMigrationPick, ManageMigrationKeep)


def detail_line_cancel(entry: Dict[str, Any], locale: str) -> str:
    """One thing a cancel could not put back, naming the module as Manage did."""
    params = dict(entry.get("params") or {})
    module_id = params.get("module")
    key = next((k for k, c in converters().items() if c.moddy_module == module_id), None)
    if key:
        params["module"] = module_name(key, locale)
    return _t(f"cancel_codes.{entry.get('code')}", locale, **params)


def config_banner_items(data: Dict[str, Any], locale: str) -> List[ui.Item]:
    """The entry on the /config home: one line and a button."""
    row = data.get("transfer")
    if row is None:
        line = "banner.never"
    elif row["state"] in RUNNING:
        line = "banner.running"
    elif row["state"] == "cancelled":
        line = "banner.cancelled"
    elif row["state"] == "failed":
        line = "banner.failed"
    elif _groups(row)["choose"]:
        line = "banner.choose"
    else:
        line = "banner.done"
    return [
        ui.TextDisplay(f"{SYNC} **{_t('title', locale)}**\n-# {_t(line, locale)}"),
        ui.ActionRow(ManageMigrationButton("open", locale)),
    ]
