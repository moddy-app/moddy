"""A server with the REAL module manager and the REAL module classes (P2-03).

``save_module_config`` / ``set_module_state`` / ``validate_config`` all run
for real; only Discord objects and the database are stand-ins.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Dict, Iterable, Optional
from unittest.mock import AsyncMock

import discord

from actions.spec import ActionContext, Actor
from modules.module_manager import ModuleManager
from tests.actions.fakes import FakeActionsRepo

GUILD = 900
OWNER = 1
ADMIN = 10           # Manage Server
MEMBER = 20          # nothing
BOT = 99
ACCUEIL = 111111111111111111
GENERAL = 222222222222222222
HIDDEN = 333333333333333333
ROLE_LOW = 444444444444444441
ROLE_HIGH = 444444444444444449


def perms(*keys: str) -> discord.Permissions:
    p = discord.Permissions.none()
    for key in keys:
        setattr(p, key, True)
    return p


BOT_PERMS = perms("view_channel", "send_messages", "read_message_history",
                  "use_external_emojis", "embed_links", "manage_roles", "manage_channels",
                  "add_reactions")


class Text(discord.TextChannel):
    """A ``discord.TextChannel`` (modules check ``isinstance``) without a state."""

    def __init__(self, channel_id: int, bot_perms: discord.Permissions, guild=None):
        self.id = channel_id
        self.name = f"chan-{channel_id}"
        self.guild = guild
        self._flags = 0
        self._overwrites = []
        self._bot_perms = bot_perms

    def permissions_for(self, member):
        if getattr(member, "id", None) == BOT:
            return self._bot_perms
        return getattr(member, "guild_permissions", perms())

    @property
    def overwrites(self):
        return {}


class FakeRole:
    def __init__(self, role_id: int, position: int, *, managed: bool = False):
        self.id, self.position, self.managed = role_id, position, managed
        self.mention = f"<@&{role_id}>"
        self.mentionable = True

    def is_default(self):
        return False

    def __ge__(self, other):
        return self.position >= other.position

    def __lt__(self, other):
        return self.position < other.position


class FakeMember:
    def __init__(self, member_id: int, *, keys: Iterable[str] = (), position: int = 1):
        self.id = member_id
        self.guild_permissions = perms(*keys)
        self.top_role = FakeRole(member_id * 7, position)
        self.roles = []
        self.mention = f"<@{member_id}>"

    def is_timed_out(self):
        return False


class FakeGuild:
    def __init__(self):
        self.id = GUILD
        self.name = "Test server"
        self.owner_id = OWNER
        self.member_count = 42
        self.preferred_locale = "fr"
        self.me = FakeMember(BOT, position=50)
        self.me.guild_permissions = BOT_PERMS
        self.members = {m.id: m for m in (FakeMember(ADMIN, keys=("manage_guild",), position=10),
                                          FakeMember(MEMBER), self.me)}
        self.channel_map = {
            ACCUEIL: Text(ACCUEIL, BOT_PERMS, self),
            GENERAL: Text(GENERAL, BOT_PERMS, self),
            # Moddy cannot post here (an overwrite).
            HIDDEN: Text(HIDDEN, perms("view_channel"), self),
        }
        self.channels = list(self.channel_map.values())
        self.role_map = {ROLE_LOW: FakeRole(ROLE_LOW, 3), ROLE_HIGH: FakeRole(ROLE_HIGH, 80)}
        self.default_role = FakeRole(GUILD, 0)

    def get_channel(self, cid):
        return self.channel_map.get(cid)

    get_channel_or_thread = get_channel

    def get_member(self, mid):
        return self.members.get(mid)

    def get_role(self, rid):
        return self.role_map.get(rid)


class FakeDB:
    """``guilds.data.modules`` in memory, plus ``bot.db.actions``."""

    def __init__(self, modules: Optional[Dict] = None):
        self.modules: Dict = dict(modules or {})
        self.actions = FakeActionsRepo()
        self.writes = []

    async def get_guild(self, guild_id):
        return {"data": {"modules": self.modules, "settings": {"language": "en-US"}}}

    async def update_guild_data(self, guild_id, path, value):
        self.writes.append((path, value))
        self.modules[path.split(".", 1)[1]] = value


def make_bot(modules: Optional[Dict] = None):
    from services import module_config_actions as mca

    guild = FakeGuild()
    db = FakeDB(modules)
    tasks = []

    def spawn(coro, name=None):
        tasks.append(coro)

    logged = []

    async def log_entry(*args, **kwargs):
        logged.append(kwargs)

    from tests.actions.memredis import FakeRedis

    bot = SimpleNamespace(db=db, guild=guild, tasks=tasks, spawn=spawn, logged=logged,
                          redis=FakeRedis(),
                          get_guild=lambda gid: guild if gid == GUILD else None,
                          get_cog=lambda name: None, module_slash_commands={},
                          resync_module_commands=AsyncMock(),
                          gateway=SimpleNamespace())
    manager = ModuleManager(bot)
    import importlib
    for item in mca.CONFIGURABLE:
        manager.register_module(getattr(importlib.import_module(item.import_path),
                                        item.class_name))
    # Global sanctions are not under test here (same stub as tests/test_module_state.py).
    manager._blocked_as_new_module = AsyncMock(return_value=None)
    bot.module_manager = manager
    return bot


async def drain(bot):
    while bot.tasks:
        await bot.tasks.pop(0)


def ctx_for(bot, member_id: int = ADMIN, *, surface: str = "slash", via_shade="moddy",
            request_text: str = "", **kwargs) -> ActionContext:
    member = bot.guild.get_member(member_id)
    return ActionContext(bot=bot, guild=bot.guild, channel=bot.guild.get_channel(GENERAL),
                         actor=Actor(surface=surface, member=member, user_id=member_id),
                         via_shade=via_shade if surface == "shade" else None,
                         request_text=request_text, locale="en-US", **kwargs)


async def run_confirmed(action_id: str, ctx: ActionContext, params=None):
    """``runner.run`` then, when a shade's change waits for the requester's
    confirmation (every module change a shade asks for does), the requester
    clicks Confirm. A human's change runs at once.

    Returns the final result, as the requester would see it.
    """
    from actions import runner

    posted = []
    if ctx.on_pending is None:
        async def on_pending(request):
            posted.append(request)
            return True

        ctx.on_pending = on_pending
    result = await runner.run(action_id, ctx, params if params is not None else {})
    if result.status != "pending":
        return result
    click = ActionContext(bot=ctx.bot, guild=ctx.guild, channel=ctx.channel,
                          actor=Actor(surface="button", member=ctx.actor.member,
                                      user_id=ctx.actor.id))
    resolution = await runner.resume(result.run_id, click, kind=runner.CONFIRMATION)
    return resolution.result
