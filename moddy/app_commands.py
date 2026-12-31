"""Application-command helpers with Discord-compatible defaults.

All discord.py command APIs remain available through this module.  The two
Moddy decorators only encode the project's global-vs-guild command contract;
they do not replace discord.py's command tree.

An ``app_commands`` command is also the declaration of its **text twin**
(``!ban`` next to ``/ban``): :func:`surfaces` is the one line that limits a
command to one of the two, or gives it text aliases. See
``docs/guides/TEXT_COMMANDS.md``.
"""

import re
from dataclasses import dataclass
from typing import Any, Callable, FrozenSet, Optional, Tuple

import discord
from discord import app_commands as _app_commands

SLASH = "slash"
TEXT = "text"

_META = "__moddy_surfaces__"


@dataclass(frozen=True)
class CommandSurfaces:
    """Where a command exists, and how its text twin behaves."""

    names: FrozenSet[str] = frozenset({SLASH, TEXT})
    #: Extra text names (the translated names always work, no need to list them).
    aliases: Tuple[str, ...] = ()
    #: The answer is for the member only: in text, Moddy posts an "Open" button
    #: and answers privately on the click, never in the channel.
    private: bool = False
    #: ``/help`` section; default: ``HELP_CATEGORY`` of the cog's file.
    category: Optional[str] = None

    @property
    def slash(self) -> bool:
        return SLASH in self.names

    @property
    def text(self) -> bool:
        return TEXT in self.names


_DEFAULT = CommandSurfaces()


def surfaces(*names: str, aliases: Tuple[str, ...] = (), private: bool = False,
             category: Optional[str] = None):
    """Say on which surfaces a command exists (default: text **and** slash)::

        @surfaces("slash")              # no text version
        @surfaces("text")               # never published to Discord
        @surfaces(aliases=("clean",))   # both, with an extra text name
        @surfaces(private=True)         # both, the text answer stays private

    Works above or below ``@app_commands.command`` and on a ``Group``.
    """
    chosen = frozenset(names) or _DEFAULT.names
    unknown = chosen - {SLASH, TEXT}
    if unknown:
        raise ValueError(f"unknown command surface: {', '.join(sorted(unknown))}")
    if isinstance(aliases, str):
        aliases = (aliases,)
    meta = CommandSurfaces(chosen, tuple(a.lower() for a in aliases), private, category)

    def decorator(target):
        if isinstance(target, _app_commands.Group):
            target.extras[_META] = meta
        else:
            # On the callback: it is what survives the copies discord.py makes
            # per cog instance, and a command rebuilt from another's callback.
            setattr(getattr(target, "callback", target), _META, meta)
        return target

    return decorator


def surfaces_of(command: Any) -> CommandSurfaces:
    """The :class:`CommandSurfaces` of a command or group (defaults if unset)."""
    if isinstance(command, _app_commands.Group):
        return command.extras.get(_META, _DEFAULT)
    return getattr(getattr(command, "callback", None), _META, _DEFAULT)


class CommandTree(_app_commands.CommandTree):
    """A command tree that keeps the text-only commands away from Discord."""

    def add_command(self, command, /, **kwargs):
        if isinstance(command, _app_commands.Group):
            for child in command.walk_commands():
                if not surfaces_of(child).slash and surfaces_of(command).slash:
                    raise TypeError(
                        f"/{child.qualified_name}: a sub-command of a slash group cannot be "
                        "text-only, declare it outside the group")
        if not surfaces_of(command).slash:
            return
        super().add_command(command, **kwargs)


# --------------------------------------------------------------------------- #
# Durations
# --------------------------------------------------------------------------- #

#: What people write -> the unit every parser of the bot reads.
_UNITS = {
    "s": ("s", 1), "sec": ("s", 1), "secs": ("s", 1), "second": ("s", 1), "seconds": ("s", 1),
    "seconde": ("s", 1), "secondes": ("s", 1), "segundo": ("s", 1), "segundos": ("s", 1),
    "sekunde": ("s", 1), "sekunden": ("s", 1),
    "m": ("m", 1), "min": ("m", 1), "mins": ("m", 1), "minute": ("m", 1), "minutes": ("m", 1),
    "minuto": ("m", 1), "minutos": ("m", 1), "minuten": ("m", 1),
    "h": ("h", 1), "hr": ("h", 1), "hrs": ("h", 1), "hour": ("h", 1), "hours": ("h", 1),
    "heure": ("h", 1), "heures": ("h", 1), "hora": ("h", 1), "horas": ("h", 1),
    "stunde": ("h", 1), "stunden": ("h", 1),
    "d": ("d", 1), "day": ("d", 1), "days": ("d", 1), "j": ("d", 1), "jour": ("d", 1),
    "jours": ("d", 1), "día": ("d", 1), "días": ("d", 1), "dia": ("d", 1), "dias": ("d", 1),
    "tag": ("d", 1), "tage": ("d", 1), "tagen": ("d", 1),
    "w": ("w", 1), "week": ("w", 1), "weeks": ("w", 1), "sem": ("w", 1), "semaine": ("w", 1),
    "semaines": ("w", 1), "semana": ("w", 1), "semanas": ("w", 1), "woche": ("w", 1),
    "wochen": ("w", 1),
    "mo": ("d", 30), "month": ("d", 30), "months": ("d", 30), "mois": ("d", 30),
    "mes": ("d", 30), "meses": ("d", 30), "mês": ("d", 30), "monat": ("d", 30),
    "monate": ("d", 30),
    "y": ("d", 365), "year": ("d", 365), "years": ("d", 365), "an": ("d", 365),
    "ans": ("d", 365), "año": ("d", 365), "años": ("d", 365), "ano": ("d", 365),
    "anos": ("d", 365), "jahr": ("d", 365), "jahre": ("d", 365),
}
_PIECE = re.compile(r"(\d+(?:[.,]\d+)?)\s*([^\W\d_]+)")
_FOREVER = frozenset({"permanent", "perm", "permanente", "définitif", "definitif", "∞"})


def is_duration_unit(word: str) -> bool:
    return word.lower() in _UNITS


def is_duration(text: str) -> bool:
    """Whether the whole text is a duration (``7d``, ``2 jours``, ``1h30m``, ``perm``)."""
    raw = text.strip().lower()
    if raw in _FOREVER:
        return True
    pieces = list(_PIECE.finditer(raw))
    return bool(pieces) and not _PIECE.sub("", raw).strip() \
        and all(p.group(2) in _UNITS for p in pieces)


def normalize_duration(text: str) -> str:
    """``"7j"`` -> ``"7d"``, ``"2 semaines"`` -> ``"2w"``. Anything else is untouched."""
    raw = text.strip().lower()
    if raw in _FOREVER:
        return "permanent"
    if not is_duration(raw):
        return text

    def piece(match: "re.Match[str]") -> str:
        unit, factor = _UNITS[match.group(2)]
        amount = match.group(1).replace(",", ".")
        if factor != 1:
            amount = f"{float(amount) * factor:g}"
        return amount + unit

    return "".join(piece(p) for p in _PIECE.finditer(raw))


class DurationTransformer(_app_commands.Transformer):
    """A duration typed as text. The command keeps its own limits and parsing."""

    @property
    def type(self) -> discord.AppCommandOptionType:
        return discord.AppCommandOptionType.string

    async def transform(self, interaction, value: str, /) -> str:
        return normalize_duration(value)


#: Annotate a duration parameter with it: ``duration: Optional[Duration] = None``.
#: The callback receives the text, with the French / Spanish… units normalised.
Duration = _app_commands.Transform[str, DurationTransformer]


class UserRefTransformer(_app_commands.Transformer):
    """Someone typed as text (a mention or an ID), for a slash autocomplete."""

    @property
    def type(self) -> discord.AppCommandOptionType:
        return discord.AppCommandOptionType.string

    async def transform(self, interaction, value: str, /) -> str:
        return value


#: Annotate a ``user`` parameter that needs autocomplete with it: in text it is
#: one word, like a user option, instead of free text.
UserRef = _app_commands.Transform[str, UserRefTransformer]


async def answer_on_click(interaction: Any) -> bool:
    """``True`` when the command must stop here and run again from a click.

    A typed command cannot open a form or answer privately: Moddy posts an
    "Open" button instead, and the same callback runs again on the click with
    a real interaction. Call it before slow work whose only use is a modal.
    Always ``False`` for a slash command.
    """
    if getattr(type(interaction), "is_text_interaction", False) is not True:
        return False
    await interaction.hand_off()
    return True


def invocation_message(interaction: Any):
    """The message that typed the command, ``None`` for a slash command."""
    if getattr(type(interaction), "is_text_interaction", False) is not True:
        return None
    return interaction.source


def global_command(*, name: str | None = None, description: str | None = None):
    """Create a command available to user-installed and guild-installed apps.

    The decorator applies Moddy's required installation and interaction
    contexts before creating the regular discord.py command.
    """

    def decorator(callback: Callable[..., Any]):
        callback = _app_commands.allowed_contexts(
            guilds=True, dms=True, private_channels=True
        )(callback)
        callback = _app_commands.allowed_installs(guilds=True, users=True)(callback)
        return _app_commands.command(name=name, description=description)(callback)

    return decorator


def guild_command(*, name: str | None = None, description: str | None = None):
    """Create a command scoped to guilds where Moddy is installed."""

    def decorator(callback: Callable[..., Any]):
        callback = _app_commands.guild_only()(callback)
        return _app_commands.command(name=name, description=description)(callback)

    return decorator


def __getattr__(name: str):
    """Expose the complete upstream ``discord.app_commands`` surface."""

    return getattr(_app_commands, name)


__all__ = (
    "CommandSurfaces", "CommandTree", "Duration", "UserRef", "answer_on_click", "global_command",
    "guild_command", "invocation_message", "is_duration", "is_duration_unit",
    "normalize_duration", "surfaces", "surfaces_of",
)
