"""``python -m devtools.wash MODULE``: wash a module, report every fault once."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict
from pathlib import Path
from typing import Dict, List

from devtools.fakediscord import run


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m devtools.wash",
        description="Random people torture a module of the real bot, on a fake Discord and a "
                    "throwaway PostgreSQL. No token, no Internet.")
    add = parser.add_argument
    add("module", nargs="?", help="module id, as in /config (tickets, logs…)")
    add("--list", action="store_true", help="list the modules and which have a setup")
    add("--seed", type=int, help="replay this wash only")
    add("--washes", type=int, default=8, help="how many different washes (default: 8)")
    add("--first", type=int, default=1, help="seed of the first one (default: 1)")
    add("--steps", type=int, default=250, help="things that happen in one wash (default: 250)")
    add("--only", help="only this kind of step (press, command, settings…)")
    add("-v", "--verbose", action="store_true", help="print each step as it happens")
    add("--json", type=Path, help="also write the faults there")
    return parser


def _wash_one(args) -> Dict:
    """One seed, in this process."""
    run.prepare()
    logging.disable(logging.NOTSET)
    logging.getLogger().addHandler(logging.NullHandler())
    from devtools.fakediscord import network, world
    from devtools.fakediscord.clock import JumpingLoop
    from devtools.fakediscord.postgres import Postgres
    from .machine import Machine

    async def everything() -> Dict:
        postgres = Postgres().start()
        try:
            # The bot creates its own tables: once, in the template of the wash.
            discord = world.build(asyncio.get_running_loop())
            network.connect(discord)
            bot = await run.start(discord, await postgres.create("wash_template"))
            await run.stop(discord, bot)
            if args.module not in bot.module_manager.registered_modules:
                raise SystemExit(f"No module {args.module!r}. See --list.")
            begun = asyncio.get_running_loop().time()
            machine = await Machine(postgres, args.module, args.seed, args.steps, only=args.only,
                                    verbose=args.verbose).wash("wash_template")
            return {"faults": [asdict(f) for f in machine.faults.values()],
                    "signatures": list(machine.faults), "pressed": sorted(machine.pressed),
                    "screens": len(machine.seen),
                    "minutes": (asyncio.get_running_loop().time() - begun) / 60}
        finally:
            postgres.stop()

    loop = JumpingLoop()
    asyncio.set_event_loop(loop)
    return loop.run_until_complete(everything())


def _wash_all(args) -> List[Dict]:
    """Every seed in its own process: the bot keeps state in its modules."""
    seeds = list(range(args.first, args.first + args.washes))
    width = min(len(seeds), max(1, (os.cpu_count() or 2)))
    results, running = [], {}
    with tempfile.TemporaryDirectory() as folder:
        while seeds or running:
            while seeds and len(running) < width:
                seed = seeds.pop(0)
                command = [sys.executable, "-m", "devtools.wash", args.module, "--seed", str(seed),
                           "--steps", str(args.steps), "--json", f"{folder}/{seed}.json"]
                if args.only:
                    command += ["--only", args.only]
                log = open(f"{folder}/{seed}.log", "w+")
                running[seed] = (subprocess.Popen(command, cwd=run.ROOT, stdout=log, stderr=log), log)
            time.sleep(0.1)
            for seed, (process, log) in list(running.items()):
                if process.poll() is None:
                    continue
                del running[seed]
                written = Path(f"{folder}/{seed}.json")
                if not written.exists():
                    log.seek(0)
                    raise SystemExit(f"The wash {seed} stopped:\n{log.read()[-3000:]}")
                results.append(json.loads(written.read_text()))
                print(".", end="", flush=True)
    print()
    return results


def _merge(results: List[Dict]) -> List[Dict]:
    merged: Dict[str, Dict] = {}
    for result in results:
        for signature, fault in zip(result["signatures"], result["faults"]):
            known = merged.setdefault(signature, fault)
            if known is not fault:
                known["count"] += fault["count"]
                if fault["step"] < known["step"]:  # the shortest way to it
                    fault["count"] = known["count"]
                    merged[signature] = fault
    return sorted(merged.values(), key=lambda f: (f["kind"], -f["count"]))


def _show(args, results: List[Dict]) -> int:
    faults = _merge(results)
    for number, fault in enumerate(faults, 1):
        times = f" ({fault['count']} times)" if fault["count"] > 1 else ""
        print(f"\n{number}. {fault['kind']}{times}: {fault['title']}")
        if fault["detail"]:
            lines = fault["detail"].strip().splitlines()
            print("\n".join("     " + line[:200] for line in lines[-14:]))
        print("   what led to it:")
        print("\n".join("     " + line[:160] for line in fault["history"][-8:]))
        print(f"   again: python -m devtools.wash {args.module} --seed {fault['seed']} "
              f"--steps {max(fault['step'], 1)} -v")
    pressed = {p for r in results for p in r["pressed"]}
    minutes = sum(r["minutes"] for r in results)
    print(f"\n{len(faults)} fault(s) in {args.module}: {len(results)} washes, {args.steps} steps each, "
          f"{minutes:.0f} minutes lived, {len(pressed)} different controls pressed.")
    return 1 if faults else 0


def main() -> int:
    args = _parser().parse_args()
    if args.list or not args.module:
        run.prepare()
        from .setups import SETUPS
        from modules.module_manager import ModuleManager
        manager = ModuleManager(None)
        manager.discover_modules()
        for name in sorted(manager.registered_modules):
            print(name + ("  (starts configured)" if name in SETUPS and SETUPS[name].config() else ""))
        return 0
    if args.seed is None:
        results = _wash_all(args)
    else:
        results = [_wash_one(args)]
        if args.json:
            args.json.write_text(json.dumps(results[0], ensure_ascii=False))
            return 0
    if args.json:
        args.json.write_text(json.dumps(_merge(results), ensure_ascii=False, indent=2))
    return _show(args, results)


if __name__ == "__main__":
    sys.exit(main())
