"""``python -m devtools.preview TARGET`` — see docs/guides/MESSAGE_PREVIEW.md."""

from __future__ import annotations

import argparse
import re
import sys
from typing import List, Optional

from .context import Names
from .page import DEFAULT_THEMES, DEFAULT_WIDTH, THEMES, render
from .payload import icons_used
from .targets import ROOT, load

_NAME = re.compile(r"(user|role|channel|forum):(\d+)=(.+?)(?::#([0-9a-fA-F]{6}))?")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m devtools.preview",
        description="Draw a Moddy message (Components V2, embed, modal) as Discord would. "
                    "No token, no database.",
        epilog="Example: python -m devtools.preview "
               "\"utils.components_v2:create_error_message('Oops', 'Something is missing')\"")
    add = parser.add_argument
    add("target", help="module.path:EXPRESSION, file.py:EXPRESSION or payload.json")
    add("-o", "--output", help="output path without extension (default: previews/<target name>)")
    add("-t", "--theme", action="append", choices=sorted(THEMES),
        help=f"theme to draw, repeatable (default: {' and '.join(DEFAULT_THEMES)})")
    add("-l", "--locale", default="en-US", help="language of the message and of the client (default: en-US)")
    add("-w", "--width", type=int, default=DEFAULT_WIDTH,
        help=f"width of the chat in pixels (default: {DEFAULT_WIDTH}; 400 is close to a phone)")
    add("--command", help='show "<user> used /COMMAND" above the message')
    add("--ephemeral", action="store_true", help="draw an ephemeral answer")
    add("--expand", action="store_true", help="draw every Collapsible open")
    add("--open", type=int, metavar="N", dest="open_index",
        help='draw the Nth visible select or "…" menu open')
    add("--reveal", action="store_true", help="show the content of the spoilers")
    add("--icons", choices=("auto", "white", "dark"), default="auto",
        help="auto: _dark icons on the light theme, like the bot does for one user; "
             "white: a public message Moddy posts by itself")
    add("--name", action="append", default=[], metavar="KIND:ID=NAME",
        help="name behind a mention: user:1=Jules, role:2=Mods:#e67e22, channel:3=general, forum:4=help (repeatable)")
    add("--offline", action="store_true", help="only use what is already in the cache")
    return parser


def _default_output(target: str) -> str:
    where, _, expression = target.partition(":")
    head = re.match(r"[\w.]+", expression.strip())
    stem = head.group(0) if head else where.removesuffix(".json").removesuffix(".py").replace("/", ".")
    return stem.rsplit(".", 1)[-1] or "preview"


def main(argv: Optional[List[str]] = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    names = Names()
    for raw in args.name:
        match = _NAME.fullmatch(raw)
        if not match:
            parser.error(f"bad --name {raw!r}")
        kind, entity_id, name, colour = match.groups()
        if kind == "user":
            names.users[entity_id] = name
        elif kind == "role":
            names.roles[entity_id] = (name, int(colour or "0", 16))
        else:
            names.channels[entity_id] = (name, 15 if kind == "forum" else 0)
    value = load(args.target, names, args.locale)
    output = args.output.removesuffix(".png") if args.output \
        else ROOT / "previews" / _default_output(args.target)
    paths = render(
        value, output, themes=args.theme or DEFAULT_THEMES, locale=args.locale, width=args.width,
        icons=args.icons, names=names, command=args.command, ephemeral=args.ephemeral,
        reveal_spoilers=args.reveal, expand=args.expand, open_index=args.open_index, offline=args.offline)
    for path in paths:
        print(path)
    icons = icons_used(value)
    if icons:
        print(f"icons: {', '.join(icons)}\n"
              "  Does each one, seen alone, mean exactly what it shows? If not: remove it and "
              "propose\n  a Material icon by name to the user (CLAUDE.md, rule 3).", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
