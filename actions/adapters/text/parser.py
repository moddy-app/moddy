"""``@someone 7d spam`` -> the parameters the command declared.

The rules, the same for every command (a new one has nothing to add):

- a typed parameter (member, channel, number, choice, duration…) takes one
  word, in any order that is not ambiguous;
- the first free text takes everything that is left;
- an option declared after a **required** free text would be ambiguous
  (``!translate it works``: Italian?), so it is only read when it is named:
  ``!translate to:it Good morning``. Any option can be named;
- quotes keep several words together.

What Discord validates for a slash command (bounds, lengths, choices, channel
types) is validated here, since nobody else does it for a message.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import discord
from discord import AppCommandOptionType as Kind
from discord import ui

from actions.adapters.text.catalogue import TEXT_LOCALES, Entry
from moddy.app_commands import (
    DurationTransformer, UserRefTransformer, is_duration, is_duration_unit,
)
from utils.command_translator import command_texts
from utils.errors import ModdyError, Severity, build_error_card
from utils.i18n import t

_TOKEN = re.compile(r'[^\s:"“”]+:"[^"]*"|"[^"]*"|“[^”]*”|\S+')
_NAMED = re.compile(r"([^\s:\"]{1,32}):(.*)", re.DOTALL)
_USER = re.compile(r"<@!?(\d{15,20})>|(\d{15,20})")
_ROLE = re.compile(r"<@&(\d{15,20})>|(\d{15,20})")
_CHANNEL = re.compile(r"<#(\d{15,20})>|(\d{15,20})")
_INTEGER = re.compile(r"[+-]?\d{1,16}")
_NUMBER = re.compile(r"[+-]?\d{1,16}(?:[.,]\d+)?")

_TRUE = frozenset({"yes", "y", "true", "on", "1", "oui", "o", "vrai", "sí", "si", "sim", "ja"})
_FALSE = frozenset({"no", "n", "false", "off", "0", "non", "faux", "não", "nao", "nein"})

#: Longest choice list written out in a syntax line.
MAX_LISTED_CHOICES = 4

_NO_MATCH = object()


class UsageError(ModdyError):
    """What was typed does not fit the command: says why and shows the syntax."""

    key = "text_usage"
    severity = Severity.WARNING

    def __init__(self, entry: Optional[Entry], code: str, *, prefix: str = "!",
                 parameter: Any = None, group: Any = None, children: Tuple[Entry, ...] = (),
                 **variables: Any):
        super().__init__(code)
        self.entry, self.code, self.prefix = entry, code, prefix
        self.parameter, self.group, self.children = parameter, group, tuple(children)
        self.variables = variables

    def render(self, locale: Optional[str] = None) -> ui.LayoutView:
        locale = locale or "en-US"
        values = {k: f"`{str(v).replace('`', chr(39))}`" for k, v in self.variables.items()}
        if self.parameter is not None:
            name = command_texts().parameter_text(self.entry.command, self.parameter, "name", locale)
            values["parameter"] = f"`{name}`"
            if self.parameter.choices:
                values["choices"] = ", ".join(
                    f"`{command_texts().choice_text(c, locale)}`" for c in self.parameter.choices)
        lines = [t(f"text_commands.usage.{self.code}", locale=locale, **values)]
        entries = self.children or ((self.entry,) if self.entry else ())
        lines.append("\n".join(f"- `{syntax(e, self.prefix, locale)}`" if len(entries) > 1
                               else f"> `{syntax(e, self.prefix, locale)}`" for e in entries))
        about = self.entry.name if self.entry else self.group.qualified_name
        return build_error_card(
            t("text_commands.usage.title", locale=locale), "\n".join(filter(None, lines)),
            severity=self.severity,
            hint=t("text_commands.usage.hint", locale=locale, command=f"`{self.prefix}help {about}`"))


# --------------------------------------------------------------------------- #
# What goes where
# --------------------------------------------------------------------------- #

def _is_duration(param) -> bool:
    return isinstance(param._annotation, DurationTransformer)


def _is_text(param) -> bool:
    return (param.type is Kind.string and not param.choices and not _is_duration(param)
            and not isinstance(param._annotation, UserRefTransformer))


@dataclass
class Plan:
    """How the parameters of a command are read from a line."""

    typed: List[Any] = field(default_factory=list)       # one word each
    rest: Any = None                                     # everything left
    named: List[Any] = field(default_factory=list)       # only as name:value
    files: List[Any] = field(default_factory=list)       # the attachments

    @classmethod
    def of(cls, entry: Entry) -> "Plan":
        plan = cls()
        required_texts = [p for p in entry.parameters if _is_text(p) and p.required]
        for param in entry.parameters:
            if param.type is Kind.attachment:
                plan.files.append(param)
            elif _is_text(param):
                if param in required_texts[:-1]:
                    plan.typed.append(param)
                elif plan.rest is None and (param.required or not required_texts):
                    plan.rest = param
                else:
                    plan.named.append(param)
            elif (not param.required and plan.rest is not None and plan.rest.required
                  and not _is_duration(param)):
                plan.named.append(param)
            else:
                plan.typed.append(param)
        return plan


def syntax(entry: Entry, prefix: str, locale: str) -> str:
    """``!ban <user> [duration] [reason…]``: the text syntax of a command."""
    texts, plan = command_texts(), Plan.of(entry)

    def name(param) -> str:
        return texts.parameter_text(entry.command, param, "name", locale)

    def listed(param) -> str:
        if param.choices and len(param.choices) <= MAX_LISTED_CHOICES:
            return "|".join(texts.choice_text(c, locale).lower() for c in param.choices)
        return ""

    def wrap(param, label: str) -> str:
        return f"<{label}>" if param.required else f"[{label}]"

    parts = [wrap(p, f"{name(p)}:{listed(p) or '…'}") for p in plan.named]
    parts += [wrap(p, listed(p) or name(p)) for p in plan.typed]
    if plan.rest is not None:
        parts.append(wrap(plan.rest, f"{name(plan.rest)}…"))
    parts += [wrap(p, f"{name(p)}: {t('text_commands.usage.attachment', locale=locale)}")
              for p in plan.files]
    return " ".join([f"{prefix}{entry.name}", *parts])


# --------------------------------------------------------------------------- #
# One word -> one value
# --------------------------------------------------------------------------- #

class _Reader:
    """Turns words into values for one invocation."""

    def __init__(self, interaction, entry: Entry, prefix: str, locale: str):
        self.interaction = interaction
        self.bot, self.guild = interaction.client, interaction.guild
        self.entry, self.prefix, self.locale = entry, prefix, locale

    def error(self, code: str, param=None, **variables) -> UsageError:
        return UsageError(self.entry, code, prefix=self.prefix, parameter=param, **variables)

    def names(self, param) -> set:
        texts = command_texts()
        return {param.name.lower(), param.display_name.lower()} | {
            texts.parameter_text(self.entry.command, param, "name", code).lower()
            for code in (self.locale, *TEXT_LOCALES)}

    async def read(self, param, word: str, *, strict: bool = True) -> Any:
        """The value of ``word`` for ``param``, ``_NO_MATCH`` when it does not
        look like one. ``strict=False``: this word IS for this parameter, a
        mismatch is the member's mistake and raises."""
        if param.choices:
            wanted = word.strip().lower()
            texts = command_texts()
            for choice in param.choices:
                names = {str(choice.value).lower(), choice.name.lower()} | {
                    texts.choice_text(choice, code).lower()
                    for code in (self.locale, *TEXT_LOCALES)}
                if wanted in names:
                    return await param.transform(self.interaction, choice.value)
            return self._miss("invalid_choice", param, word, strict)
        if param.type is Kind.string:
            if _is_duration(param) and strict and not is_duration(word):
                return _NO_MATCH
            return await self.text(param, word)
        if param.type is Kind.integer:
            if not _INTEGER.fullmatch(word):
                return self._miss("invalid_integer", param, word, strict)
            return await self._bounded(param, int(word))
        if param.type is Kind.number:
            if not _NUMBER.fullmatch(word):
                return self._miss("invalid_number", param, word, strict)
            return await self._bounded(param, float(word.replace(",", ".")))
        if param.type is Kind.boolean:
            if word.lower() in _TRUE | _FALSE:
                return word.lower() in _TRUE
            return self._miss("invalid_boolean", param, word, strict)
        reader = {Kind.user: self._user, Kind.role: self._role, Kind.channel: self._channel,
                  Kind.mentionable: self._mentionable}[param.type]
        return await reader(param, word, strict)

    def _miss(self, code: str, param, word: str, strict: bool):
        if strict:
            return _NO_MATCH
        raise self.error(code, param, value=word[:80])

    async def text(self, param, value: str) -> Any:
        if param.max_value is not None and len(value) > param.max_value:
            raise self.error("too_long", param, max=param.max_value)
        if param.min_value is not None and len(value) < param.min_value:
            raise self.error("too_short", param, min=param.min_value)
        return await param.transform(self.interaction, value)

    async def _bounded(self, param, value):
        low, high = param.min_value, param.max_value
        if (low is not None and value < low) or (high is not None and value > high):
            if low is not None and high is not None:
                raise self.error("out_of_range", param, min=low, max=high)
            raise self.error("too_small" if high is None else "too_big", param,
                             min=low, max=high)
        return await param.transform(self.interaction, value)

    async def _find_user(self, user_id: int):
        """The member, else the user: what Discord resolves for a slash option."""
        if self.guild is not None:
            from utils.members import get_or_fetch_member
            member = await get_or_fetch_member(self.guild, user_id)
            if member is not None:
                return member
        user = self.bot.get_user(user_id)
        if user is not None:
            return user
        try:
            return await self.bot.fetch_user(user_id)
        except discord.HTTPException:
            return None

    async def _user(self, param, word: str, strict: bool):
        match = _USER.fullmatch(word)
        if match is None:
            return self._miss("invalid_user", param, word, strict)
        user = await self._find_user(int(match.group(1) or match.group(2)))
        if user is None:
            raise self.error("unknown_user", param, value=word)
        try:
            return await param.transform(self.interaction, user)
        except discord.app_commands.TransformerError:
            raise self.error("not_a_member", param, value=word) from None

    async def _role(self, param, word: str, strict: bool):
        match = _ROLE.fullmatch(word)
        if match is None:
            return self._miss("invalid_role", param, word, strict)
        role = self.guild and self.guild.get_role(int(match.group(1) or match.group(2)))
        if role is None:
            raise self.error("unknown_role", param, value=word)
        return await param.transform(self.interaction, role)

    async def _mentionable(self, param, word: str, strict: bool):
        role = _ROLE.fullmatch(word)
        if role is not None and self.guild is not None:
            found = self.guild.get_role(int(role.group(1) or role.group(2)))
            if found is not None:
                return await param.transform(self.interaction, found)
            if role.group(1):
                raise self.error("unknown_role", param, value=word)
        user = _USER.fullmatch(word)
        if user is None:
            return self._miss("invalid_mentionable", param, word, strict)
        found = await self._find_user(int(user.group(1) or user.group(2)))
        if found is None:
            raise self.error("unknown_user", param, value=word)
        return await param.transform(self.interaction, found)

    async def _channel(self, param, word: str, strict: bool):
        match = _CHANNEL.fullmatch(word)
        if match is None:
            return self._miss("invalid_channel", param, word, strict)
        channel = self.guild and self.guild.get_channel_or_thread(
            int(match.group(1) or match.group(2)))
        # A channel the member cannot see does not exist for them, exactly as
        # in Discord's own picker.
        if channel is None or not channel.permissions_for(self.interaction.user).view_channel:
            raise self.error("unknown_channel", param, value=word)
        if param.channel_types and channel.type not in param.channel_types:
            raise self.error("wrong_channel_type", param, value=word)
        return channel


# --------------------------------------------------------------------------- #
# The whole line
# --------------------------------------------------------------------------- #

def _unquote(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and (text[0], text[-1]) in (('"', '"'), ("“", "”")) \
            and not set(text[1:-1]) & {'"', "“", "”"}:
        return text[1:-1].strip()
    return text


async def parse(interaction, entry: Entry, line: str, *, prefix: str,
                locale: str) -> Dict[str, Any]:
    """The parameters of ``entry`` read from ``line`` (what follows its name).

    Raises :class:`UsageError`. Parameters that are not typed get the default
    of the declaration, like :meth:`Command._transform_arguments` does.
    """
    reader = _Reader(interaction, entry, prefix, locale)
    plan = Plan.of(entry)
    tokens = [(m.start(), m.end(), m.group()) for m in _TOKEN.finditer(line)]
    values: Dict[str, Any] = {}
    names = {name: p for p in (*plan.named, *plan.typed, plan.rest) if p is not None
             for name in reader.names(p)}

    rest_start: Optional[int] = None
    rest_label: Tuple[int, int] = (0, 0)
    cuts: List[Tuple[int, int]] = []
    index = 0

    def with_unit(at: int, word: str) -> Tuple[str, int]:
        """``2`` followed by ``hours`` is one duration."""
        if re.fullmatch(r"\d+(?:[.,]\d+)?", word) and at + 1 < len(tokens) \
                and is_duration_unit(tokens[at + 1][2]):
            return f"{word} {tokens[at + 1][2]}", at + 1
        return word, at

    while index < len(tokens):
        start, end, raw = tokens[index]

        # name:value, before or inside the free text.
        named = _NAMED.fullmatch(raw)
        param = names.get(named.group(1).lower()) if named else None
        if param is not None and param.name not in values:
            if param is plan.rest:
                if rest_start is None:
                    rest_start, rest_label = start, (start, start + len(named.group(1)) + 1)
                index += 1
                continue
            value, last = _unquote(named.group(2)), index
            if not value and index + 1 < len(tokens):
                last = index + 1
                value = _unquote(tokens[last][2])
            if value:
                if _is_duration(param):
                    value, last = with_unit(last, value)
                values[param.name] = await reader.read(param, value, strict=False)
                cuts.append((start, tokens[last][1]))
                index = last + 1
                continue

        if rest_start is None:
            word = _unquote(raw)
            open_params = [p for p in plan.typed if p.name not in values]
            for param in open_params:
                candidate, last = with_unit(index, word) if _is_duration(param) else (word, index)
                found = await reader.read(param, candidate) if not _is_text(param) else _NO_MATCH
                if found is not _NO_MATCH:
                    values[param.name], index = found, last
                    break
            else:
                needed = next((p for p in open_params if p.required), None)
                if needed is not None:
                    # This word had to be that parameter: say what is wrong.
                    values[needed.name] = await reader.read(needed, word, strict=False)
                elif plan.rest is not None:
                    rest_start = start
                else:
                    raise reader.error("too_many", value=word[:80])
        index += 1

    if rest_start is not None:
        pieces, cursor = [], rest_start
        for cut_start, cut_end in sorted([*cuts, rest_label]):
            if cut_end > cursor:
                pieces.append(line[cursor:max(cursor, cut_start)])
                cursor = cut_end
        text = _unquote("".join([*pieces, line[cursor:]]))
        if text:
            values[plan.rest.name] = await reader.text(plan.rest, text)

    if plan.files:
        for param, attachment in zip(plan.files, await _attachments(interaction)):
            values[param.name] = await param.transform(interaction, attachment)

    for param in entry.command._params.values():
        if param.name in values:
            continue
        if param.required:
            raise reader.error("missing_file" if param.type is Kind.attachment else "missing", param)
        values[param.name] = param.default
    return values


async def _attachments(interaction) -> List[discord.Attachment]:
    """The files of the message, else those of the message it replies to."""
    message = interaction.source
    if message.attachments:
        return list(message.attachments)
    replied = await replied_message(message)
    return list(replied.attachments) if replied is not None else []


async def replied_message(message) -> Optional[discord.Message]:
    reference = message.reference
    if reference is None or reference.message_id is None:
        return None
    resolved = reference.resolved or reference.cached_message
    if isinstance(resolved, discord.DeletedReferencedMessage):
        return None
    if resolved is not None:
        return resolved
    if reference.channel_id != message.channel.id:
        return None  # a forward
    try:
        return await message.channel.fetch_message(reference.message_id)
    except discord.HTTPException:
        return None
