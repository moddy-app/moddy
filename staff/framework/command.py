"""
StaffCommand — the base class every staff command inherits from.

One file per command (see ``staff/commands/<type>/<name>.py``). A command
declares lightweight metadata (type, name, slash options, required permission)
and implements a single :meth:`execute` coroutine that runs identically for the
message and slash transports via :class:`StaffContext`.

Registration is decorator-based: ``@staff_command`` appends the class to the
module-level registry, which the dispatcher cog discovers at load time.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, List, Optional, Tuple

from utils.staff_permissions import CommandType


# --- Slash option declaration ---------------------------------------------

# Logical option type -> used by the registry to build the slash signature.
OPTION_TYPES = ("string", "integer", "boolean", "number", "user", "member", "channel", "role")


@dataclass
class SlashOption:
    """Declarative slash option. Drives both the slash signature and the
    default message-argument parsing."""
    name: str
    type: str = "string"
    description: str = "…"
    required: bool = False
    default: Any = None
    choices: Optional[List[str]] = None  # turns the option into a fixed choice list
    #: ``async (bot, typed_text, locale) -> [(label, value), …]``. Asked only for people
    #: allowed to run the command (see ``registry._build_app_command``).
    autocomplete: Optional[Callable[[Any, str, str], Awaitable[List[Tuple[str, str]]]]] = None


# --- Registry --------------------------------------------------------------

_REGISTRY: List[type] = []


def staff_command(cls: type) -> type:
    """Class decorator: register a :class:`StaffCommand` subclass."""
    _REGISTRY.append(cls)
    return cls


def get_registered_commands() -> List[type]:
    return list(_REGISTRY)


# --- Base class ------------------------------------------------------------

class StaffCommand:
    """Base class for all staff commands.

    Subclasses set the class attributes and implement :meth:`execute`.
    """

    #: ``STAFF`` and ``DEV`` commands are typed (``/team user``, ``/dev sql``,
    #: ``@Moddy t.user``, ``@Moddy d.sql``). Every other type is an **action**: it
    #: has no slash command, a button of a card runs it (``layout.py``).
    command_type: CommandType = CommandType.DEV
    #: Command name.
    name: str = ""
    #: Optional family of actions (e.g. "case" -> ``mod.case.create``).
    group: Optional[str] = None
    #: What the family is about (documentation only).
    group_description: str = "…"
    #: Short English description shown in the Discord command list.
    description: str = "…"
    #: Optional extra message aliases.
    aliases: tuple = ()
    #: Declarative slash options.
    options: List[SlashOption] = []
    #: Permission node (``utils/staff_role_permissions.py``). Set, it decides
    #: alone who may run the command; ``None``, the command type does. ``/dev``
    #: commands need none: theirs is ``dev_<name>``.
    permission: Optional[str] = None
    #: Redact arguments in the staff audit log (for ``sql`` / ``jsk``).
    sensitive: bool = False
    #: Defer the slash interaction before running, buying 15 minutes instead of
    #: 3 seconds to answer. Set it on any command that touches the database or
    #: Discord before its first ``ctx.send`` — the dispatcher itself writes a
    #: staff-log entry first, so the 3 s budget is already partly spent when
    #: ``execute`` starts, and the user sees *Unknown interaction*.
    #:
    #: **Never set it on a command that calls** ``ctx.open_modal``: Discord
    #: refuses ``send_modal`` on an interaction that has already been answered,
    #: so the modal would silently degrade to a button.
    defer: bool = False

    def __init__(self, bot):
        self.bot = bot

    @property
    def identity(self) -> str:
        """``type[.group].name``: how cards and the documentation name it."""
        return ".".join(filter(None, (self.command_type.value, self.group, self.name)))

    @property
    def exposed(self) -> bool:
        """Typed by people, or only run by a card button?"""
        return self.command_type in (CommandType.STAFF, CommandType.DEV)

    # --- message argument parsing -----------------------------------------

    def parse_message(self, raw: str) -> dict:
        """Parse raw message arguments into an options dict.

        Default behaviour: a single declared option receives the whole raw
        string. Commands with several positional options override this.
        """
        raw = (raw or "").strip()
        opts: dict = {}
        if self.options:
            first = self.options[0]
            opts[first.name] = raw if raw else first.default
        return opts

    # --- execution ---------------------------------------------------------

    async def execute(self, ctx) -> None:  # noqa: D401 - implemented by subclasses
        raise NotImplementedError

    # --- audit-log argument preview ---------------------------------------

    def log_args(self, ctx) -> str:
        """Return a short, log-safe preview of the command arguments."""
        if self.is_message_like(ctx):
            raw = ctx.raw_args or ""
        else:
            raw = " ".join(f"{k}={v}" for k, v in ctx.options.items() if v is not None)
        raw = raw.strip()
        if self.sensitive and raw:
            return "[REDACTED]"
        return raw[:100] + ("…" if len(raw) > 100 else "")

    @staticmethod
    def is_message_like(ctx) -> bool:
        return not ctx.is_slash
