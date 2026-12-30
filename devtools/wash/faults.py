"""What counts as a fault, and how it is told apart from an outage we caused."""

from __future__ import annotations

import logging
import re
import traceback
from dataclasses import dataclass, field
from typing import List, Optional

from devtools.fakediscord.network import Offline
from devtools.fakediscord.run import ROOT


@dataclass
class Fault:
    kind: str
    title: str
    detail: str = ""
    history: List[str] = field(default_factory=list)
    seed: int = 0
    step: int = 0
    count: int = 1

    @property
    def signature(self) -> str:
        """Two faults with the same one are the same bug."""
        where = re.findall(r'File "([^"]+)", line (\d+), in (\w+)', self.detail)
        mine = [f"{f}:{n}" for f, _line, n in where if str(ROOT) in f and "/devtools/" not in f]
        last = self.detail.strip().splitlines()[-1] if mine else self.title
        return f"{self.kind}|{(mine or ['-'])[-1]}|{re.sub(r'[0-9A-F]{8}|[0-9]+', '#', last)[:160]}"


def chain(error: Optional[BaseException]):
    seen: set = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        yield error
        error = error.__cause__ or error.__context__


def planned(error: Optional[BaseException]) -> bool:
    """The machine provoked it: Discord or PostgreSQL down, no Internet."""
    import asyncpg
    broken = (asyncpg.PostgresConnectionError, asyncpg.AdminShutdownError,
              asyncpg.InterfaceError, asyncpg.CannotConnectNowError, asyncpg.InternalClientError)
    for one in chain(error):
        if isinstance(one, (Offline, *broken)):
            return True
        if getattr(getattr(one, "response", None), "planned", False):
            return True
    return False


class Listener(logging.Handler):
    """Every ERROR of the bot's log becomes a fault, unless it was planned."""

    def __init__(self, machine) -> None:
        super().__init__(logging.ERROR)
        self.machine = machine

    def emit(self, record: logging.LogRecord) -> None:
        error = record.exc_info[1] if record.exc_info else None
        message = record.getMessage()
        if "No adapter for provider" in message or getattr(self.machine, "stopping", False):
            return  # no key here, or cut in the middle of something by a restart
        if planned(error) or (error is None and self.machine.in_trouble()):
            return
        detail = "".join(traceback.format_exception(error)) if error else ""
        self.machine.fault("error in the log", f"{record.name}: {message.splitlines()[0][:200]}",
                           detail or message)
