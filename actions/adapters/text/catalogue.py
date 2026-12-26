"""Every command of the bot, read from its own declaration.

The source is what is loaded right now (the cogs and the module commands), so
a new command shows up in the text dispatcher and in ``/help`` by existing.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Sequence, Set, Tuple

from discord import app_commands

from moddy.app_commands import CommandSurfaces, surfaces_of
from utils.command_translator import command_texts

#: Languages whose command names are understood in text, whoever types them.
TEXT_LOCALES = ("fr", "es-ES", "pt-BR", "de")

#: The visibility option of the slash commands: a typed answer is public, or
#: private for a ``private=True`` command, so it is never typed.
HIDDEN_PARAMETERS = frozenset({"incognito"})

OTHER = "other"


@dataclass(frozen=True)
class Entry:
    """One runnable command (a sub-command is an entry, its group is not)."""

    command: app_commands.Command
    #: Modules that publish it; empty = available without any module.
    modules: frozenset = frozenset()

    @property
    def root(self) -> Any:
        return self.command.root_parent or self.command

    @property
    def name(self) -> str:
        return self.command.qualified_name

    @property
    def surfaces(self) -> CommandSurfaces:
        own = surfaces_of(self.command)
        group = surfaces_of(self.root)
        if self.root is self.command or group.names == own.names:
            return own
        return CommandSurfaces(own.names & group.names, own.aliases,
                               own.private or group.private, own.category or group.category)

    @property
    def category(self) -> str:
        """``module:<id>`` for a module command, else the declared category."""
        if self.modules:
            return f"module:{sorted(self.modules)[0]}"
        if self.surfaces.category:
            return self.surfaces.category
        module = sys.modules.get(getattr(self.command.callback, "__module__", ""))
        return getattr(module, "HELP_CATEGORY", OTHER)

    @property
    def parameters(self) -> List[app_commands.transformers.CommandParameter]:
        """The parameters a member can type, in declaration order."""
        return [p for p in self.command._params.values() if p.name not in HIDDEN_PARAMETERS]

    def localized_name(self, locale: str) -> str:
        texts = command_texts()
        chain = [self.command]
        while chain[0].parent is not None:
            chain.insert(0, chain[0].parent)
        return " ".join(texts.command_text(c, "name", locale) for c in chain)

    def description(self, locale: str) -> str:
        return command_texts().command_text(self.command, "description", locale)

    def in_guild(self, guild_id: Optional[int]) -> bool:
        """Commands declared for some servers only (``@app_commands.guilds``)."""
        only = getattr(self.root, "_guild_ids", None)
        return not only or guild_id in only


@dataclass
class Match:
    """What a typed line points at."""

    entry: Optional[Entry]
    #: Set instead of ``entry`` when a group was typed without a sub-command.
    group: Optional[app_commands.Group] = None
    children: List[Entry] = field(default_factory=list)
    #: How many words of the line were the command's name.
    words: int = 0


def _roots(bot) -> Iterator[Tuple[Any, frozenset]]:
    """Top-level commands and groups with the modules publishing them."""
    owners: Dict[str, Set[str]] = {}
    module_commands: Dict[str, Any] = {}
    for module_id, listed in (getattr(bot, "module_slash_commands", None) or {}).items():
        for command in listed:
            owners.setdefault(command.name, set()).add(module_id)
            module_commands.setdefault(command.name, command)
    for name, command in module_commands.items():
        yield command, frozenset(owners[name])

    staff_only = getattr(bot, "staff_guild_commands", None) or ()
    for cog in list(getattr(bot, "cogs", {}).values()):
        if type(cog).__module__.startswith("staff."):
            continue  # the staff framework has its own message commands
        group = cog.app_command
        listed = [group] if group is not None else cog.get_app_commands()
        for command in listed:
            if (command.parent is None and command.name not in module_commands
                    and command not in staff_only):
                yield command, frozenset()


def entries(bot) -> List[Entry]:
    """Every command, slash-only and text-only ones included."""
    found: List[Entry] = []
    for root, modules in _roots(bot):
        if isinstance(root, app_commands.Group):
            found.extend(Entry(c, modules) for c in root.walk_commands()
                         if isinstance(c, app_commands.Command))
        elif isinstance(root, app_commands.Command):
            found.append(Entry(root, modules))
    return found


async def available(bot, entry: Entry, guild_id: Optional[int]) -> bool:
    """Whether the command exists here: right server, module active."""
    if not entry.in_guild(guild_id):
        return False
    if not entry.modules:
        return True
    if guild_id is None or getattr(bot, "module_manager", None) is None:
        return False
    for module_id in entry.modules:
        module = await bot.module_manager.get_module_instance(guild_id, module_id)
        if module is not None and module.enabled:
            return True
        # Another server's configuration publishes them here (modmail staff server).
        if guild_id in bot.module_manager.command_hosts(module_id):
            return True
    return False


def _pick(commands: Sequence[Any], word: str, locale: str) -> Optional[Any]:
    """The command called ``word``: its own name first, then its aliases, then
    its translated names (the server's language before the others)."""
    texts = command_texts()
    for command in commands:
        if command.name == word:
            return command
    for command in commands:
        if word in surfaces_of(command).aliases:
            return command
    for code in dict.fromkeys((locale, *TEXT_LOCALES)):
        for command in commands:
            if texts.command_text(command, "name", code) == word:
                return command
    return None


def resolve(bot, words: Sequence[str], locale: str) -> Optional[Match]:
    """The command the first ``words`` name, ``None`` when they name nothing.

    A slash-only command is not found: for text, it does not exist.
    """
    if not words:
        return None
    roots = [(c, m) for c, m in _roots(bot) if surfaces_of(c).text]
    node = _pick([c for c, _ in roots], words[0].lower(), locale)
    if node is None:
        return None
    modules = next(m for c, m in roots if c is node)
    used = 1
    while isinstance(node, app_commands.Group):
        children = [c for c in node.commands if surfaces_of(c).text]
        child = _pick(children, words[used].lower(), locale) if len(words) > used else None
        if child is None:
            return Match(None, group=node, words=used,
                         children=[Entry(c, modules) for c in children
                                   if isinstance(c, app_commands.Command)])
        node, used = child, used + 1
    return Match(Entry(node, modules), words=used)
