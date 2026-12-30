"""``python -m devtools.board MODULE``: draw every screen of a module on one page."""

from __future__ import annotations

import argparse
import asyncio
import base64
import importlib
import json
import logging
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict

from devtools.fakediscord import run

LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")
OUTPUT = run.ROOT / "previews" / "boards"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m devtools.board",
        description="Every screen of a module on one page, linked by its buttons, taken from the "
                    "real bot on a fake Discord. Written in previews/boards/MODULE/.")
    add = parser.add_argument
    add("module", nargs="?", help="a file of devtools/board/boards/ (tickets…)")
    add("--list", action="store_true", help="list the boards")
    add("--check", action="store_true", help="only walk through the screens and report problems")
    add("--before", type=Path, help="screens.json to compare with (default: the last different version)")
    add("--locale", help=argparse.SUPPRESS)
    add("--out", type=Path, help=argparse.SUPPRESS)
    return parser


def _walk(args) -> Dict[str, Any]:
    """The path of the board, in one language, in this process."""
    run.prepare()
    logging.disable(logging.CRITICAL)
    from devtools.fakediscord import network, world
    from devtools.fakediscord.clock import JumpingLoop
    from devtools.fakediscord.postgres import Postgres
    from devtools.wash.setups import setup_of
    from .walk import Walk
    board = importlib.import_module(f"devtools.board.boards.{args.module}")

    async def everything() -> Dict[str, Any]:
        from utils.guild_language import set_language_setting
        postgres = Postgres().start()
        try:
            discord = world.build(asyncio.get_running_loop())
            for user in discord.users.values():
                user["locale"] = args.locale
            network.connect(discord)
            bot = await run.start(discord, await postgres.create("board"))
            guild = int(world.GUILD)
            await set_language_setting(bot, guild, args.locale)
            config = setup_of(args.module).config()
            if config:
                await bot.module_manager.save_module_config(guild, args.module, config)
                module = await bot.module_manager.get_module_instance(guild, args.module)
                await module.after_config_change({})
            walk = Walk(discord, bot, args.module, args.locale)
            await board.board(walk)
            await run.stop(discord, bot)
            return {"screens": {key: {
                "title": s.title, "group": s.group, "note": s.note, "kind": s.kind, "variant": s.variant,
                "links": s.links, "problems": s.problems, "data": s.data,
                "files": {n: base64.b64encode(f).decode() for n, f in s.files.items()}}
                for key, s in walk.screens.items()}, "names": _names(discord)}
        finally:
            postgres.stop()

    loop = JumpingLoop()
    asyncio.set_event_loop(loop)
    return loop.run_until_complete(everything())


def _names(discord) -> Dict[str, Dict]:
    return {"users": {i: u.get("global_name") or u["username"] for i, u in discord.users.items()},
            "roles": {r["id"]: (r["name"], r.get("color", 0))
                      for g in discord.guilds.values() for r in g["roles"]},
            "channels": {i: (c["name"], c["type"]) for i, c in discord.channels.items()}}


def _walk_all(module: str) -> Dict[str, Dict]:
    """Every language in its own process, at the same time."""
    with tempfile.TemporaryDirectory() as folder:
        running = {}
        for locale in LOCALES:
            log = open(f"{folder}/{locale}.log", "w+")
            running[locale] = (subprocess.Popen(
                [sys.executable, "-m", "devtools.board", module, "--locale", locale,
                 "--out", f"{folder}/{locale}.json"], cwd=run.ROOT, stdout=log, stderr=log), log)
        walks = {}
        for locale, (process, log) in running.items():
            process.wait()
            written = Path(f"{folder}/{locale}.json")
            if not written.exists():
                log.seek(0)
                for other, _ in running.values():
                    other.kill()
                raise SystemExit(f"The walk stopped ({locale}):\n{log.read()[-3000:]}")
            walks[locale] = json.loads(written.read_text())
    return walks


def _remember(folder: Path, walks: Dict[str, Dict]) -> Path | None:
    """Keep this version, and give the last one that was different."""
    from .render import same
    versions = sorted(folder.glob("screens-*.json"))
    now = same(walks)
    if not versions or same(json.loads(versions[-1].read_text())) != now:
        number = int(versions[-1].stem.split("-")[1]) + 1 if versions else 1
        versions.append(folder / f"screens-{number:03}.json")
        versions[-1].write_text(json.dumps(walks, ensure_ascii=False))
    return versions[-2] if len(versions) > 1 else None


def main() -> int:
    args = _parser().parse_args()
    if args.list or not args.module:
        for file in sorted((Path(__file__).parent / "boards").glob("[a-z]*.py")):
            print(file.stem)
        return 0
    if args.locale:
        args.out.write_text(json.dumps(_walk(args), ensure_ascii=False))
        return 0
    walks = _walk_all(args.module)
    from .render import build, problems
    found = problems(walks)
    print("\n".join(found))
    count = len(next(iter(walks.values()))["screens"])
    print(f"{count} screens in {len(walks)} languages, {len(found)} problem(s).")
    if not args.check:
        folder = OUTPUT / args.module
        folder.mkdir(parents=True, exist_ok=True)
        before = args.before or _remember(folder, walks)
        page = folder / "index.html"
        page.write_text(build(args.module, walks, json.loads(before.read_text()) if before else None))
        print(page.relative_to(run.ROOT))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
