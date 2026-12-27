"""
Registry — discovers staff command modules and wires them to both transports.

- :func:`discover_commands` imports every module under ``staff/commands`` so the
  ``@staff_command`` decorators populate the registry.
- :func:`build` instantiates each command, indexes them all by identity (what
  the card buttons run) and exposes the typed ones: the message routing index
  plus the two slash groups, ``/team`` and ``/dev``, with a slash callback
  generated for each command (the shared ``incognito`` option is appended
  automatically).
"""

from __future__ import annotations

import importlib
import inspect
import logging
import pkgutil
from typing import Any, Callable, Dict, List, Optional, Tuple

import discord
from discord import app_commands

from utils.i18n import get_locale
from utils.staff_permissions import CommandType
from staff.framework.command import StaffCommand, SlashOption, get_registered_commands
from staff.framework.typed import TYPED

logger = logging.getLogger("moddy.staff.registry")


# Exposed command type -> slash group name + English group description.
SLASH_GROUPS: Dict[CommandType, Tuple[str, str]] = {
    CommandType.STAFF: ("team", "Moddy team tools"),
    CommandType.DEV: ("dev", "Developer commands"),
}

_ANNOTATIONS = {
    "string": str,
    "integer": int,
    "boolean": bool,
    "number": float,
    "user": discord.User,
    "member": discord.Member,
    "channel": discord.abc.GuildChannel,
    "role": discord.Role,
    "attachment": discord.Attachment,
}


def discover_commands() -> None:
    """Import all modules under ``staff.commands`` to populate the registry."""
    import staff.commands as commands_pkg

    for mod in pkgutil.walk_packages(commands_pkg.__path__, commands_pkg.__name__ + "."):
        if mod.ispkg:
            continue
        try:
            importlib.import_module(mod.name)
        except Exception as exc:  # pragma: no cover - defensive
            logger.error("Failed to import staff command module %s: %s", mod.name, exc, exc_info=True)


def _option_annotation(opt: SlashOption):
    if opt.choices:
        from typing import Literal
        ann = Literal[tuple(opt.choices)]  # type: ignore[valid-type]
    else:
        ann = _ANNOTATIONS.get(opt.type, str)
    if not opt.required:
        ann = Optional[ann]
    return ann


def _autocomplete(bot, command: StaffCommand, opt: SlashOption, may_run: Callable):
    async def complete(interaction: discord.Interaction, current: str):
        # Suggestions can name servers: only for people who may run the command.
        try:
            if not await may_run(command, interaction.user.id):
                return []
            pairs = await opt.autocomplete(bot, current, get_locale(interaction))
        except Exception as exc:  # noqa: BLE001 - no suggestion is a fine answer
            logger.debug("Autocomplete of %s.%s failed: %s", command.name, opt.name, exc)
            return []
        return [app_commands.Choice(name=label[:100], value=value) for label, value in pairs[:25]]
    return complete


def _build_app_command(bot, command: StaffCommand, runner: Callable, may_run: Callable) -> app_commands.Command:
    """Dynamically build an ``app_commands.Command`` for a staff command.

    The generated callback has a synthetic signature (``interaction`` + the
    declared options + a trailing ``incognito`` boolean) so discord.py can
    extract the slash options, while the body simply forwards to ``runner``.
    """

    async def _callback(interaction: discord.Interaction, **kwargs):
        incognito = kwargs.pop("incognito", True)
        await runner(command, interaction, kwargs, incognito)

    params = [inspect.Parameter("interaction", inspect.Parameter.POSITIONAL_OR_KEYWORD,
                                annotation=discord.Interaction)]
    descriptions: Dict[str, str] = {}

    for opt in command.options:
        annotation = _option_annotation(opt)
        default = inspect.Parameter.empty if opt.required else opt.default
        params.append(inspect.Parameter(
            opt.name, inspect.Parameter.KEYWORD_ONLY,
            annotation=annotation, default=default,
        ))
        descriptions[opt.name] = (opt.description or "…")[:100]

    # Shared incognito option (default True => ephemeral by default).
    params.append(inspect.Parameter(
        "incognito", inspect.Parameter.KEYWORD_ONLY, annotation=bool, default=True,
    ))
    descriptions["incognito"] = "Keep the response private (ephemeral). Default: true."

    _callback.__signature__ = inspect.Signature(params)
    _callback.__annotations__ = {
        p.name: p.annotation for p in params if p.annotation is not inspect.Parameter.empty
    }
    app_commands.describe(**descriptions)(_callback)

    completers = {opt.name: _autocomplete(bot, command, opt, may_run)
                  for opt in command.options if opt.autocomplete}
    if completers:
        app_commands.autocomplete(**completers)(_callback)

    return app_commands.Command(
        name=command.name,
        description=(command.description or "…")[:100],
        callback=_callback,
    )


def build(bot, runner: Callable, may_run: Callable, only: Optional[set] = None):
    """Instantiate commands and build the indexes + slash groups.

    Returns ``(index, actions, groups)``:
    - ``index``   what can be typed, keyed by ``(type_value, name_or_alias)``
    - ``actions`` every command, keyed by its identity (``mod.case.close``)
    - ``groups``  ``/team`` and ``/dev``

    ``only`` keeps the commands of these modules (mini-bots).
    """
    instances: List[StaffCommand] = []
    for cls in get_registered_commands():
        if only is not None and cls.__module__ not in only:
            continue
        try:
            instances.append(cls(bot))
        except Exception as exc:  # pragma: no cover - defensive
            logger.error("Failed to instantiate staff command %s: %s", cls, exc, exc_info=True)

    index: Dict[Tuple[str, str], StaffCommand] = {}
    actions: Dict[str, StaffCommand] = {cmd.identity: cmd for cmd in instances}
    groups: List[app_commands.Group] = []

    for ctype, members in _group_by_type(instances).items():
        name, desc = SLASH_GROUPS[ctype]
        group = app_commands.Group(name=name, description=desc, guild_only=True)
        for cmd in members:
            try:
                group.add_command(_build_app_command(bot, cmd, runner, may_run))
            except Exception as exc:  # pragma: no cover - defensive
                logger.error("Failed to build slash command /%s %s: %s", name, cmd.name, exc, exc_info=True)
                continue
            for word in (cmd.name, *cmd.aliases):
                index[(ctype.value, word)] = cmd
        groups.append(group)

    # Card actions quick enough to type keep a message form (typed.py).
    for identity, cmd in actions.items():
        if identity in TYPED:
            index[(cmd.command_type.value,
                   f"{cmd.group} {cmd.name}" if cmd.group else cmd.name)] = cmd

    return index, actions, groups


def _group_by_type(instances: List[StaffCommand]) -> Dict[CommandType, List[StaffCommand]]:
    grouped: Dict[CommandType, List[StaffCommand]] = {}
    for cmd in instances:
        if cmd.exposed:
            grouped.setdefault(cmd.command_type, []).append(cmd)
    # Stable ordering by name within each group.
    for members in grouped.values():
        members.sort(key=lambda c: c.name)
    return grouped
