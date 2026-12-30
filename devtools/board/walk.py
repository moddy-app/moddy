"""Walking through the real bot, and keeping what it shows.

A board file describes a path: open the settings, press this, fill that. Each
step runs in the real bot on the fake Discord, so the board always shows what
the code does today. ``draw`` adds a screen that has no code behind it yet.
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from devtools.fakediscord import people, rules, world
from devtools.fakediscord.server import Discord, Exchange

SETTLE = 40  # quarters of a second to wait for a screen, at most


class Lost(Exception):
    """The path no longer exists: a button was renamed or removed."""


@dataclass
class Screen:
    title: str
    group: str
    data: Dict[str, Any]
    note: str = ""
    #: custom_id (or "submit") -> titles of the screens it opens.
    links: Dict[str, List[str]] = field(default_factory=dict)
    #: "live": from the real bot. "drawn": a proposal, no code behind.
    kind: str = "live"
    variant: str = ""
    problems: List[str] = field(default_factory=list)
    files: Dict[str, bytes] = field(default_factory=dict)
    # To go on from there:
    message: Optional[Dict] = None
    exchange: Optional[Exchange] = None

    @property
    def key(self) -> str:
        return f"{self.title} · {self.variant}" if self.variant else self.title


class Walk:
    def __init__(self, d: Discord, bot, module: str, locale: str) -> None:
        self.d, self.bot, self.module, self.locale = d, bot, module, locale
        self.screens: Dict[str, Screen] = {}
        self._group = ""

    # -- what a board file calls --------------------------------------------- #

    def group(self, title: str) -> None:
        """A new column of the board."""
        self._group = title

    async def settings(self, title: str, note: str = "") -> Screen:
        """/config, then the module."""
        first = await self._wait(people.command(self.d, world.OWNER, world.STAFF, "config"))
        for control in people.controls(first.shown[-1]):
            if control.custom_id == "moddy:config:main:module_select":
                done = await self._wait(people.press(self.d, world.OWNER, control, [self.module]))
                return self._keep(title, done, note)
        raise Lost("/config has no list of modules")

    async def command(self, title: str, path: str, note: str = "", *, who: str = world.OWNER,
                      channel: str = world.GENERAL, **options: Any) -> Screen:
        done = await self._wait(people.command(self.d, who, channel, path, **options))
        return self._keep(title, done, note)

    async def press(self, title: str, control: str, note: str = "", *, on: str,
                    values: Sequence[str] | None = None, who: str = world.OWNER) -> Screen:
        """Press ``control`` (its custom_id, or a pattern of it) on the screen ``on``."""
        source = self.screens[on]
        found = self._control(source, control)
        done = await self._wait(people.press(self.d, who, found, list(values or [])))
        source.links.setdefault(found.custom_id, []).append(title)
        return self._keep(title, done, note)

    async def submit(self, title: str, answers: Sequence[Any] = (), note: str = "", *,
                     on: str) -> Screen:
        """Send the form shown by ``on``. ``answers``: in the order of its fields;
        ``None`` keeps what is already written."""
        source = self.screens[on]
        given = {}
        for node, value in zip(people.fields(source.exchange.modal), answers):
            given[node["custom_id"]] = value if value is not None else node.get("value")
        done = await self._wait(people.submit(self.d, source.exchange, given))
        source.links.setdefault("submit", []).append(title)
        return self._keep(title, done, note)

    def posted(self, title: str, channel: str, note: str = "", *, after: str = "", control: str = "",
               has: str = "") -> Screen:
        """The last message of a channel (or of someone's private messages, with
        their id), with this control or this text in it.
        ``after``: the screen that made it appear."""
        if channel in self.d.users:
            channel = self.d.dm(channel)["id"]
        for message in reversed(list(self.d.messages[channel].values())):
            text = json.dumps(message, ensure_ascii=False)
            if not message.get("ephemeral_for") and re.search(control or ".", text) and has in text:
                if after:
                    self._then(after, title)
                return self._add(Screen(title, self._group, {}, note, message=message))
        raise Lost(f"no such message in #{self.d.channels[channel]['name']}")

    def draw(self, title: str, value: Any, note: str = "", *, links: Dict[str, List[str]] | None = None,
             variant: str = "") -> Screen:
        """A screen that is only an idea: a view, a modal, or their JSON.
        ``variant`` names one of several proposals for the same screen."""
        from devtools.preview.payload import to_messages
        rendered = to_messages(value)[0]
        return self._add(Screen(title, self._group, rendered.data, note, dict(links or {}), "drawn",
                                variant, files=rendered.files))

    def new_channel(self) -> str:
        """The channel the bot created last."""
        return list(self.d.channels)[-1]

    async def pause(self, seconds: float = 2) -> None:
        await asyncio.sleep(seconds)

    # -- behind ---------------------------------------------------------------- #

    def _then(self, source: str, title: str) -> None:
        self.screens[source].links.setdefault("then", []).append(title)

    def _control(self, screen: Screen, pattern: str) -> people.Control:
        have = people.controls(screen.message or {})
        for control in have:
            if control.custom_id == pattern or re.fullmatch(pattern, control.custom_id):
                return control
        raise Lost(f"no control {pattern!r} on {screen.title!r}. There: "
                   + ", ".join(c.custom_id for c in have))

    async def _wait(self, exchange: Exchange) -> Exchange:
        quiet, last = 0, -1
        for _ in range(SETTLE):
            await asyncio.sleep(0.25)
            quiet = quiet + 1 if exchange.answered_at is not None and not exchange.waiting \
                and len(self.d.calls) == last else 0
            last = len(self.d.calls)
            if quiet >= 4:
                break
        return exchange

    def _keep(self, title: str, exchange: Exchange, note: str) -> Screen:
        if exchange.modal:
            return self._add(Screen(title, self._group, exchange.modal, note, exchange=exchange))
        if not exchange.shown:
            raise Lost(f"{title!r}: {exchange.label} shows nothing")
        return self._add(Screen(title, self._group, {}, note, message=exchange.shown[-1]))

    def _add(self, screen: Screen) -> Screen:
        if screen.message is not None:
            # A photograph: the message goes on changing in Discord.
            screen.message = copy.deepcopy(screen.message)
            text = json.dumps(screen.message)
            for url, data in self.d.uploads.items():
                name = url.rsplit("/", 1)[-1]
                if json.dumps(url) in text:
                    text = text.replace(json.dumps(url), json.dumps(f"attachment://{name}"))
                    screen.files[name] = data
            shown = json.loads(text)
            screen.data = {k: shown[k] for k in ("content", "embeds", "components", "flags", "attachments")
                           if shown.get(k)}
        if screen.exchange is not None or "title" in screen.data:
            screen.problems = rules.modal_problems(screen.data)
        else:
            screen.problems = rules.message_problems({**screen.data, "files": screen.files})
        screen.problems += rules.text_problems(screen.data)
        if screen.key in self.screens:
            raise ValueError(f"two screens named {screen.key!r}")
        self.screens[screen.key] = screen
        return screen
