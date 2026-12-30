"""Starting and stopping the real bot on the fake Discord."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

#: The bot reads its settings when it is imported. Every key of an outside
#: service is emptied: nothing leaves this machine.
_SETTINGS = {
    "DISCORD_TOKEN": "fake", "ENV_MODE": "production", "REDIS_URL": "", "DEVELOPER_IDS": "",
    "DATABASE_URL": "postgresql://replaced", "DEBUG": "false", "LOG_FORMAT": "text",
    "STATUS_UPDATE_INTERVAL": "100000",
}
_CUT = ("_API_KEY", "_TOKEN", "_SECRET", "SENTRY_DSN", "DD_", "LOG_WEBHOOK", "HM_", "BETTERSTACK",
        "MESSAGE_VAULT", "ALTGUARD", "BROCOLI", "GOOGLE", "MANAGE_")


def prepare() -> None:
    """To call before anything of the bot is imported."""
    for name in list(os.environ):
        if name.isupper() and any(part in name for part in _CUT) and name not in _SETTINGS:
            del os.environ[name]
    os.environ.update(_SETTINGS)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    os.chdir(ROOT)  # cogs are found from the working folder
    from .clock import watch_postgres
    watch_postgres()
    from utils import loop_monitor
    loop_monitor.start = lambda *a, **k: None  # measures real time, which jumps here


class Gateway:
    """The websocket: only what the bot asks through it."""
    latency, open = 0.04, True

    def __init__(self, discord) -> None:
        self.discord = discord

    async def request_chunks(self, guild_id, query=None, *, limit, user_ids=None, presences=False,
                             nonce=None):
        found = list(self.discord.members[str(guild_id)].values())
        if user_ids:
            found = [m for m in found if int(m["user"]["id"]) in map(int, user_ids)]
        elif query:
            found = [m for m in found if m["user"]["username"].startswith(query.lower())]
        self.discord.emit("GUILD_MEMBERS_CHUNK", {
            "guild_id": str(guild_id), "members": found[:limit or None], "chunk_index": 0,
            "chunk_count": 1, "nonce": nonce, "not_found": []})

    def is_ratelimited(self) -> bool:
        return False

    async def change_presence(self, **_) -> None:
        pass

    async def close(self, code: int = 1000) -> None:
        self.open = False


async def start(discord, database_url: str):
    """The bot, connected and ready."""
    import bot as bot_module
    from utils.guild_language import invalidate_guild_language
    invalidate_guild_language()  # kept by the process, not by the bot
    bot_module.DATABASE_URL = database_url
    bot = bot_module.ModdyBot()
    await bot.login("fake")
    bot.ws = Gateway(discord)
    from .server import APP
    present = [g for g in discord.guilds if APP in discord.members[g]]
    state = bot._connection
    state.guild_ready_timeout = 0.5
    discord.bot = bot
    state.parsers["READY"]({
        "user": discord.users[APP], "application": {"id": APP, "flags": 0}, "session_id": "fake",
        "guilds": [{"id": g, "unavailable": True} for g in present], "v": 10})
    for guild_id in present:
        state.parsers["GUILD_CREATE"](discord.guild_event(guild_id))
    await asyncio.wait_for(bot.wait_until_ready(), 60)
    async with bot._ready_lock:
        pass
    return bot


async def stop(discord, bot) -> None:
    discord.bot = None
    await bot.close()
    for task in asyncio.all_tasks():
        if task is not asyncio.current_task():
            task.cancel()
    await asyncio.sleep(0)
