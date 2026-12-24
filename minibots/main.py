"""
Entry point of the mini-bots service: ``python -m minibots.main``.

A separate Railway service from Moddy (same repository, same database, same
Redis). Recommended env: ``MALLOC_ARENA_MAX=2`` — see docs/infra/RAILWAY.md.
"""

from __future__ import annotations

import asyncio
import os
import signal

from utils.console_logging import setup_console_logging


async def run() -> None:
    # Before anything imports config.py: this service has no DISCORD_TOKEN of
    # its own (each mini-bot reads its token from its spec's env var).
    os.environ.setdefault("MODDY_SERVICE", "minibots")
    from minibots.resources import SharedResources
    from minibots.runtime import MiniBotRuntime
    from minibots.spec import enabled_specs

    resources = await SharedResources.create()
    runtime = MiniBotRuntime(enabled_specs(), resources)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass

    await runtime.start()
    try:
        await stop.wait()
    finally:
        await runtime.stop()
        await resources.close()


def main() -> None:
    setup_console_logging()
    asyncio.run(run())


if __name__ == "__main__":
    main()
