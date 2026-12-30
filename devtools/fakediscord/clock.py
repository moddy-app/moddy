"""An event loop whose clock jumps: ``asyncio.sleep(30)`` costs nothing.

The clock moves only when nothing real is running. While PostgreSQL or a thread
works (``loop.busy``), it waits for them, so a slow query never looks like time
going by. ``datetime.now()`` and the clock of PostgreSQL stay real.
"""

from __future__ import annotations

import asyncio
import functools
import selectors
import time


_monotonic = time.monotonic


class _Selector(selectors.DefaultSelector):
    loop: "JumpingLoop"

    def select(self, timeout=None):
        events = super().select(0)
        if events or timeout == 0:
            return events
        if self.loop.busy or timeout is None:
            return super().select(0.05)
        self.loop.now += timeout
        return []


class JumpingLoop(asyncio.SelectorEventLoop):
    def __init__(self) -> None:
        self.now, self.busy = 1000.0, 0
        time.monotonic = self.time  # the cooldowns of the bot follow the same clock
        selector = _Selector()
        selector.loop = self
        super().__init__(selector)

    def time(self) -> float:
        return self.now

    def close(self) -> None:
        super().close()
        time.monotonic = _monotonic

    def run_in_executor(self, executor, func, *args):
        future = super().run_in_executor(executor, func, *args)
        self.busy += 1
        future.add_done_callback(self._free)
        return future

    def _free(self, _future) -> None:
        self.busy -= 1


def _counted(function):
    @functools.wraps(function)
    async def call(*args, **kwargs):
        loop = asyncio.get_running_loop()
        if not isinstance(loop, JumpingLoop):
            return await function(*args, **kwargs)
        loop.busy += 1
        try:
            return await function(*args, **kwargs)
        finally:
            loop.busy -= 1
    call.__fakediscord__ = True
    return call


def watch_postgres() -> None:
    """Tell the loop when a query is running. Idempotent."""
    from asyncpg import connect_utils, connection, prepared_stmt
    targets = [(connect_utils, "_connect")]
    targets += [(connection.Connection, name) for name in (
        "execute", "executemany", "_execute", "_executemany", "_prepare", "reset", "close",
        "copy_records_to_table")]
    targets += [(prepared_stmt.PreparedStatement, name) for name in ("fetch", "fetchrow", "fetchval")]
    for owner, name in targets:
        function = getattr(owner, name)
        if not hasattr(function, "__fakediscord__"):
            setattr(owner, name, _counted(function))
