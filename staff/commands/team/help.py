"""`@Moddy t.help` / `/team help` — everything I can do, by role.

The typed commands first, written as they are typed by message, then, per role,
its icon and a fold with every button its permissions open and the card it sits on.
Nothing to click: the buttons are on the cards themselves.
"""

from typing import Dict, List

from discord import ui

from cogs.error_handler import BaseView
from moddy.ui import Collapsible, CollapsibleItem
from staff.framework import StaffCommand, staff_command, design, CommandType
from staff.framework import badges
from staff.framework.layout import CARDS
from staff.framework.typed import TYPED, typed_words
from utils import emojis
from utils.i18n import t
from utils.staff_permissions import StaffRole, COMMAND_TYPE_ROLES, dev_node
from utils.staff_role_permissions import (
    ROLE_PERMISSIONS_MAP, get_permission_label, get_role_display_name, get_role_summary,
)

#: Order of the typed commands: what is used most comes first.
HUB_ORDER = ("user", "server", "find", "send", "site", "automod", "members", "flex", "help")

#: The folds, in order. ``everyone`` = no permission needed.
EVERYONE = "everyone"
ROLE_FOLDS = (EVERYONE, "Dev", "Moderator", "Support", "Communication", "Manager")

#: Cards typed directly: their buttons are found by typing that command.
_TYPED_CARDS = {"user": "user", "server": "server", "find": "find", "site": "site",
                "automod": "automod", "team": "members"}


def allowed_commands(ctx, command_type: CommandType) -> list:
    """The typed commands of this kind the author may run."""
    return [command for command in ctx.cog.actions.values()
            if command.command_type is command_type and not ctx.access.refusal(
                command.command_type, command.name, command.permission)]


def folds_of(command) -> List[str]:
    """The roles whose permissions open this command."""
    node = command.permission
    if command.command_type is CommandType.DEV:
        node = dev_node(command.name)
    if node:
        return [role for role in ROLE_FOLDS if node in ROLE_PERMISSIONS_MAP.get(role, ())
                ] or ["Manager"]
    everyone = StaffRole.SUPPORT in COMMAND_TYPE_ROLES[command.command_type] and \
        StaffRole.COMMUNICATION in COMMAND_TYPE_ROLES[command.command_type]
    return [EVERYONE] if everyone else ["Manager"]


def buttons_by_fold(ctx) -> Dict[str, Dict[str, List[str]]]:
    """``{fold: {where: [button labels]}}``, keeping what the author may press."""
    locale = ctx.locale
    found: Dict[str, Dict[str, List[str]]] = {}
    for name, card in CARDS.items():
        groups = [(section.key, section.actions) for section in card.sections]
        groups.append((None, card.actions))
        for section, actions in groups:
            if not actions:
                continue
            if name in _TYPED_CARDS:
                where = f"`t.{_TYPED_CARDS[name]}`"
            else:
                where = f"**{t(f'staff.team.help.cards.{name}', locale=locale)}**"
            if section:
                where += f" › {t(f'staff.hub.sections.{section}.label', locale=locale)}"
            for action in actions:
                command = ctx.cog.actions.get(action.command)
                # A typed command is already listed: once is enough.
                if command is None or action.command in TYPED or ctx.access.refusal(
                        command.command_type, command.name, command.permission):
                    continue
                label = t(f"staff.hub.actions.{action.key}.label", locale=locale)
                for fold in folds_of(command):
                    labels = found.setdefault(fold, {}).setdefault(where, [])
                    if label not in labels:
                        labels.append(label)
    return found


@staff_command
class HelpCommand(StaffCommand):
    command_type = CommandType.STAFF
    name = "help"
    description = "What you can do here."

    async def execute(self, ctx):
        locale = ctx.locale
        mention = f"@{getattr(ctx.bot.user, 'display_name', 'Moddy')}"

        view = BaseView()
        container = design.make_container("primary")
        container.add_item(ui.TextDisplay(design.title_line(
            emojis.COMMANDS, t("staff.team.help.title", locale=locale))))

        roles = [role.value for role in StaffRole if role.value in ctx.access.roles]
        held = " · ".join(
            f"{badges.role_badge(role)} **{get_role_display_name(role, locale)}**".strip()
            for role in roles) or f"-# {t('staff.manage.staff.no_role', locale=locale)}"
        container.add_item(ui.TextDisplay(held))

        hub = sorted(allowed_commands(ctx, CommandType.STAFF),
                     key=lambda c: HUB_ORDER.index(c.name) if c.name in HUB_ORDER else 99)
        container.add_item(ui.TextDisplay(
            f"**{t('staff.team.help.commands', locale=locale)}**\n" + "\n".join(
                f"`{mention} t.{c.name}` — {t(f'staff.team.help.lines.{c.name}', locale=locale)}"
                for c in hub)))

        buttons = buttons_by_fold(ctx)
        dev = sorted(allowed_commands(ctx, CommandType.DEV), key=lambda c: c.name)
        quick: Dict[str, List[str]] = {}
        for identity, usage in TYPED.items():
            command = ctx.cog.actions.get(identity)
            if command is None or ctx.access.refusal(
                    command.command_type, command.name, command.permission):
                continue
            for fold in folds_of(command):
                quick.setdefault(fold, []).append(
                    f"`{f'{typed_words(command)} {usage}'.strip()}`")

        for fold in ROLE_FOLDS:
            lines = [f"{where}\n-# {' · '.join(labels)}"
                     for where, labels in buttons.get(fold, {}).items()]
            count = len(quick.get(fold, ())) + sum(
                len(labels) for labels in buttons.get(fold, {}).values())
            if fold == "Dev" and dev:
                by_node: Dict[str, List[str]] = {}
                for command in dev:
                    by_node.setdefault(dev_node(command.name), []).append(
                        f"`d.{command.name}`")
                lines = [f"**{get_permission_label(node, locale)}**\n{' '.join(names)}"
                         for node, names in by_node.items()]
                count = len(dev)
            if not count:
                continue
            if quick.get(fold):
                lines = ["\n".join(quick[fold])] + lines
            # A fold title is plain text: the icon and the name sit above it.
            if fold == EVERYONE:
                head = (f"{badges.role_badge('Team')} "
                        f"**{t('staff.team.help.everyone', locale=locale)}**")
            else:
                head = (f"{badges.role_badge(fold)} **{get_role_display_name(fold, locale)}** — "
                        f"{get_role_summary(fold, locale)}")
            container.add_item(ui.TextDisplay(head.strip()))
            container.add_item(Collapsible(CollapsibleItem(
                ui.TextDisplay("\n".join(lines)),
                label=t("staff.team.help.count", locale=locale, count=count)[:100])))

        container.add_item(ui.TextDisplay(
            f"-# {t('staff.team.help.mention', locale=locale, bot=mention)}"))
        view.add_item(container)
        await ctx.send(view=view)
