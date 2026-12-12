"""The shade talks with Moddy's account: no module reacts to Moddy's own
messages (P1-03 brief §5.5). Server logs of edits / deletions of Moddy's
messages are kept on purpose (moderator audit) and are not covered here."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

ROOT = Path(__file__).resolve().parents[2]
BOT_ID = 1373916203814490194


def moddy_message(guild_id=1):
    return SimpleNamespace(
        id=1, content="Moddy here, https://open.spotify.com/track/x", guild=SimpleNamespace(id=guild_id),
        author=SimpleNamespace(id=BOT_ID, bot=True), channel=SimpleNamespace(id=10),
        webhook_id=None, attachments=[], reactions=[],
    )


async def test_module_events_dispatch_nothing_for_moddy():
    from cogs.module_events import ModuleEvents

    manager = SimpleNamespace(get_module_instance=AsyncMock())
    cog = ModuleEvents(SimpleNamespace(module_manager=manager, user=SimpleNamespace(id=BOT_ID)))
    await cog.on_message(moddy_message())
    manager.get_module_instance.assert_not_called()  # translate, music, AI detector, automod…


def test_moddy_is_not_a_bump_directory():
    from bumpreminder.registry import bot_by_app_id
    assert bot_by_app_id(BOT_ID) is None


async def test_starboard_never_stars_moddy():
    from modules.starboard import StarboardModule

    channel = MagicMock(spec=discord.TextChannel)
    channel.fetch_message = AsyncMock(return_value=moddy_message())
    guild = SimpleNamespace(get_channel=lambda cid: channel, me=None)
    bot = SimpleNamespace(get_guild=lambda gid: guild, user=SimpleNamespace(id=BOT_ID))
    module = StarboardModule(bot, 1)
    module.enabled, module.channel_id, module.emoji, module.reaction_count = True, 99, "⭐", 1
    module._count_reactions = MagicMock(return_value=5)
    module._update_starboard = AsyncMock()
    payload = SimpleNamespace(emoji=discord.PartialEmoji(name="⭐"), channel_id=10, message_id=1)
    await module.on_reaction_add(payload)
    channel.fetch_message.assert_awaited_once()
    module._count_reactions.assert_not_called()
    module._update_starboard.assert_not_called()


# Every on_message listener must drop bot authors (or Moddy itself). The two
# listeners that do something else instead say why below.
_EXEMPT = {
    "cogs/bump_reminder.py": "handles only the 7 directory bots (bot_by_app_id)",
    "cogs/announcement_verification.py": "skips self.bot.user explicitly further down",
    "cogs/shades.py": "the shade's own listener: drops bots as filter 3",
}


def _listeners():
    for path in sorted(list((ROOT / "cogs").glob("*.py")) + list((ROOT / "staff").glob("*.py"))):
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"async def on_message\(self, message[^)]*\):", text):
            yield path.relative_to(ROOT).as_posix(), text[match.end():match.end() + 900]


@pytest.mark.parametrize("path, body", list(_listeners()))
def test_message_listeners_drop_moddy(path, body):
    if path in _EXEMPT:
        text = (ROOT / path).read_text(encoding="utf-8")
        assert "bot_by_app_id" in text or "self.bot.user" in text or "author" in text
        return
    head = body.split("\n    async def ", 1)[0]
    assert ("author.bot" in head or "self.bot.user.id" in head), path
