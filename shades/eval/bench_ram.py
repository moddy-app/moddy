"""Shades RAM bench (P1-09 §5.5, PLAN §15): ``python -m shades.eval.bench_ram``.

Measures, with ``tracemalloc`` (Python allocations only, not the interpreter
itself nor C libraries that allocate outside Python):

1. **import**: what importing Shades + actions + the LLM layer allocates on
   top of what the bot loads anyway (discord.py, pydantic, config, i18n);
2. **per active server**: memory the bot process *keeps* after N servers each
   ran M channels × K turns (scripted model, real turn code). Per-server state
   lives in Redis by design, so the in-memory Redis of the harness is
   subtracted: what remains is the process-side cost (module caches: opt-out
   memory, audience cache, error dedup, telemetry);
3. **peak** of one turn.

The numbers are a lower bound of the real process (no discord.py cache, no
real Redis client buffers). Results are recorded in ``docs/infra/RAILWAY.md``.
"""

from __future__ import annotations

import argparse
import asyncio
import gc
import json
import sys
import tracemalloc
from typing import Any, Dict


def _deep_size(obj: Any, seen=None) -> int:
    seen = set() if seen is None else seen
    if id(obj) in seen:
        return 0
    seen.add(id(obj))
    size = sys.getsizeof(obj)
    if isinstance(obj, dict):
        size += sum(_deep_size(k, seen) + _deep_size(v, seen) for k, v in obj.items())
    elif isinstance(obj, (list, tuple, set, frozenset)):
        size += sum(_deep_size(v, seen) for v in obj)
    return size


def _redis_size(redis) -> int:
    return sum(_deep_size(getattr(redis, name, None)) for name in
               ("lists", "values", "ttls", "sets", "hashes", "zsets", "calls"))


async def _simulate(guilds: int, channels: int, turns: int) -> Dict[str, int]:
    import config
    from gateway.llm.types import LLMResponse
    from services import shades_service
    from shades import gate, perception, wake
    from shades.builtin import MODDY
    from shades.eval import harness
    from shades.perception import PerceivedMessage

    gate.default_settings = lambda: gate.GateSettings(channel_per_min=10_000,
                                                      guild_per_min=10_000)
    config.SHADES_ENABLED = True
    redis_bytes = 0
    peak = 0

    async def _nosleep(_):
        return None

    for g in range(guilds):
        guild_id = 900_000 + g
        config.SHADES_GUILD_IDS = [guild_id]
        harness.GUILD = guild_id
        source = harness.ModelSource(turn=["ok, vu"] * (channels * turns))
        bot = harness.make_bot(source)
        for c in range(channels):
            channel_id = harness.CHANNEL + c
            bot.channel.id = channel_id
            bot.guild.get_channel_or_thread = (lambda cid, ch=bot.channel: ch)
            for t in range(turns):
                mid = (g * 1000 + c) * 100 + t
                for n in range(5):  # background chatter in the ring
                    await perception.push(bot.redis, PerceivedMessage(
                        message_id=mid * 10 + n, channel_id=channel_id, guild_id=guild_id,
                        author_id=20_000 + n, author_name=f"m{n}",
                        content=f"message {n} sur le salon", created_at=mid * 10 + n,
                        channel_kind="text"))
                msg = PerceivedMessage(message_id=mid * 10 + 9, channel_id=channel_id,
                                       guild_id=guild_id, author_id=10_000 + t,
                                       author_name="alice", content="Moddy, ça va ?",
                                       created_at=mid * 10 + 9, channel_kind="text")
                await perception.push(bot.redis, msg)
                signal = wake.detect(msg, MODDY.wake_names(), harness.BOT_ID)
                await shades_service.on_wake(bot, msg, signal, sleep=_nosleep)
                await harness.drain(bot)
                peak = max(peak, tracemalloc.get_traced_memory()[1])
        redis_bytes += _redis_size(bot.redis)
        del bot, source
    assert LLMResponse  # imported for its own cost in the baseline
    return {"redis_bytes": redis_bytes, "peak": peak}


def bench(guilds: int = 50, channels: int = 3, turns: int = 4) -> Dict[str, Any]:
    # What the bot loads anyway, before Shades: not counted as Shades' import cost.
    import discord  # noqa: F401
    import pydantic  # noqa: F401

    import config  # noqa: F401
    from utils import i18n  # noqa: F401
    gc.collect()
    tracemalloc.start()
    start = tracemalloc.get_traced_memory()[0]
    import actions  # noqa: F401
    import gateway.llm  # noqa: F401
    import services.shades_service  # noqa: F401
    import shades  # noqa: F401
    from shades.eval import harness  # noqa: F401
    from shades import charter

    charter.load()
    actions.registry.load()
    gc.collect()
    after_import = tracemalloc.get_traced_memory()[0]

    async def warm():
        return await _simulate(1, 1, 1)      # first-turn caches (i18n, tics, charter)
    asyncio.run(warm())
    gc.collect()
    tracemalloc.reset_peak()
    base = tracemalloc.get_traced_memory()[0]
    sim = asyncio.run(_simulate(guilds, channels, turns))
    gc.collect()
    end = tracemalloc.get_traced_memory()[0]
    tracemalloc.stop()
    retained = max(0, end - base)  # each guild's in-memory Redis was dropped with its bot
    return {
        "guilds": guilds, "channels_per_guild": channels, "turns_per_channel": turns,
        "import_kib": round((after_import - start) / 1024),
        "retained_total_kib": round(retained / 1024),
        "retained_per_guild_kib": round(retained / guilds / 1024, 2),
        "redis_side_kib_per_guild": round(sim["redis_bytes"] / guilds / 1024, 1),
        "peak_during_turns_kib": round((sim["peak"] - base) / 1024),
        "python": sys.version.split()[0],
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Shades RAM bench (tracemalloc)")
    parser.add_argument("--guilds", type=int, default=50)
    parser.add_argument("--channels", type=int, default=3)
    parser.add_argument("--turns", type=int, default=4)
    args = parser.parse_args(argv)
    print(json.dumps(bench(args.guilds, args.channels, args.turns), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
