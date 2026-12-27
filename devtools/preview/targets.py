"""``module:expression`` -> the object to draw, with stand-ins for Discord."""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import inspect
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict

from .context import NOW, Names

ROOT = Path(__file__).resolve().parents[2]
_MODULE = re.compile(r"[A-Za-z_][\w.]*")


class Fake:
    """An object with the given attributes; any other one is ``None``."""

    def __init__(self, **attributes: Any) -> None:
        self.__dict__.update(attributes)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        return None

    def __str__(self) -> str:
        return str(self.__dict__.get("name", "fake"))


def namespace(names: Names, locale: str) -> Dict[str, Any]:
    """What an expression can use besides the names of its own module.

    ``bot``, ``guild``, ``user``, ``member``, ``channel``, ``role`` and
    ``interaction`` are inert stand-ins with plausible values.
    """
    import discord

    avatar = Fake(url="https://cdn.discordapp.com/embed/avatars/0.png", key="0")
    everything = discord.Permissions.all()
    user = Fake(id=200, name="jules", global_name="Jules", display_name="Jules", mention="<@200>", bot=False,
                discriminator="0", avatar=avatar, display_avatar=avatar, created_at=NOW, joined_at=NOW,
                roles=[], public_flags=discord.PublicUserFlags(), guild_permissions=everything,
                color=discord.Colour(0x5865F2), colour=discord.Colour(0x5865F2))
    app = Fake(**{**user.__dict__, "id": 100, "name": "Moddy", "global_name": None, "display_name": "Moddy",
                  "mention": "<@100>", "bot": True})
    channel = Fake(id=400, name="general", mention="<#400>", type=discord.ChannelType.text,
                   permissions_for=lambda _member: everything)
    role = Fake(id=500, name="Moderator", mention="<@&500>", colour=discord.Colour(0xE67E22),
                color=discord.Colour(0xE67E22), position=1)
    guild = Fake(id=300, name="Moddy's server", me=app, owner=user, owner_id=200, member_count=128,
                 roles=[role], channels=[channel], text_channels=[channel], members=[user, app],
                 icon=avatar, preferred_locale=locale, features=[], created_at=NOW,
                 get_member=lambda i: {200: user, 100: app}.get(i),
                 get_channel=lambda i: channel if i == 400 else None,
                 get_role=lambda i: role if i == 500 else None)
    user.guild = app.guild = channel.guild = role.guild = guild
    bot = Fake(user=app, guilds=[guild], latency=0.042,
               get_guild=lambda i: guild if i == 300 else None, get_user=guild.get_member,
               get_channel=guild.get_channel)
    interaction = Fake(id=600, user=user, guild=guild, guild_id=300, channel=channel, channel_id=400,
                       client=bot, locale=locale, guild_locale=locale, created_at=NOW)
    names.users.update({"200": "Jules", "100": "Moddy"})
    names.roles["500"] = ("Moderator", 0xE67E22)
    names.channels["400"] = ("general", 0)
    return {"discord": discord, "ui": discord.ui, "locale": locale, "now": NOW, "names": names,
            "Fake": Fake, "bot": bot, "guild": guild, "user": user, "member": user, "channel": channel,
            "role": role, "interaction": interaction}


def _import(where: str):
    if where.endswith(".py"):
        path = Path(where).resolve()
        spec = importlib.util.spec_from_file_location(f"_preview_{path.stem}", path)
        if spec is None or not path.exists():
            raise SystemExit(f"no such file: {where}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module
    return importlib.import_module(where)


async def _resolve(expression: str, scope: Dict[str, Any]) -> Any:
    # Inside a running loop: some discord.py views ask for one when created.
    value = eval(expression, scope)  # noqa: S307 - the developer's own command line
    if inspect.isclass(value) or inspect.isfunction(value) or inspect.ismethod(value):
        value = value()
    if inspect.isawaitable(value):
        value = await value
    return value


def _use_app_icons() -> None:
    """The icons Moddy uploads itself, as they are once uploaded."""
    import discord
    from utils import button_color_icons, connection_icons, sanction_icons, staff_icons, step_icons
    # Ids of their own: the light theme finds a dark twin by the id of the white icon.
    sanction_icons.use(lambda name: discord.PartialEmoji(name=name, id=10**17 + sum(name.encode())))
    staff_icons.use(lambda name: discord.PartialEmoji(name=name, id=10**17 + sum(name.encode())))
    for style, name in button_color_icons.NAMES.items():
        button_color_icons._markup[style] = f"<:{name}:{'1' * 18}>"
    for level, name in connection_icons.NAMES.items():
        connection_icons._markup[level] = f"<:{name}:{'1' * 18}>"
    for state, name in step_icons.NAMES.items():
        step_icons._markup[state] = f"<:{name}:{'1' * 18}>"


def load(target: str, names: Names, locale: str) -> Any:
    """Evaluate a command line target.

    ``package.module:EXPRESSION``, ``file.py:EXPRESSION`` or ``payload.json``.
    """
    # config.py refuses to load without a token; it is never used here.
    os.environ.setdefault("DISCORD_TOKEN", "preview")
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    if target.endswith(".json"):
        return json.loads(Path(target).read_text())
    where, separator, expression = target.partition(":")
    if not separator or not expression.strip() or not (where.endswith(".py") or _MODULE.fullmatch(where)):
        raise SystemExit(f"bad target {target!r}: expected module.path:EXPRESSION, file.py:EXPRESSION "
                         "or payload.json")
    module = _import(where)
    _use_app_icons()
    # The module's own names win over the stand-ins ("ui", "bot"…).
    scope = {**namespace(names, locale), **vars(module)}
    return asyncio.run(_resolve(expression.strip(), scope))
