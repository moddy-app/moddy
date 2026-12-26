"""/ping: the level shown, a latency still unknown, the time of the answer."""

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from cogs import ping
from utils import connection_icons
from utils.app_emojis import ASSETS

LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")


def _bot(latency=0.045):
    return SimpleNamespace(latency=latency, launch_time=datetime(2026, 1, 1, tzinfo=timezone.utc),
                           guilds=[SimpleNamespace(member_count=n) for n in (10, 5, None)],
                           shard_count=None, version=None)


def _text(view):
    return "\n".join(c.content for c in view.walk_children() if hasattr(c, "content"))


@pytest.mark.parametrize("gateway, response, level", [
    (45, None, "good"), (150, 500, "good"), (151, 200, "fair"), (45, 800, "fair"),
    (301, 200, "poor"), (45, 1501, "poor"), (None, None, "good")])
def test_the_worse_delay_decides(gateway, response, level):
    assert ping.connection_level(gateway, response) == level


@pytest.mark.parametrize("latency", [float("nan"), float("inf")])
def test_no_heartbeat_yet(latency):
    gateway = ping.gateway_delay(_bot(latency))
    assert gateway is None
    assert "unknown" in _text(ping.build_ping_view(_bot(latency), "en-US", gateway=gateway))


@pytest.mark.parametrize("locale", LOCALES)
def test_every_language(locale):
    for response in (None, 142):
        text = _text(ping.build_ping_view(_bot(), locale, gateway=45, response=response))
        assert "`45 ms`" in text and "`15`" in text and "`1/1`" in text
        assert "{" not in text and "commands.ping" not in text
    node = json.loads((Path("locales") / f"{locale}.json").read_text("utf-8"))["commands"]["ping"]
    assert set(node["level"]) == set(connection_icons.NAMES)


async def test_the_answer_is_timed_then_completed():
    interaction = SimpleNamespace(
        user=SimpleNamespace(id=1), guild=None, locale="en-US",
        response=SimpleNamespace(send_message=AsyncMock()), edit_original_response=AsyncMock())
    cog = ping.PublicPing(_bot())
    await cog.ping_slash.callback(cog, interaction, incognito=True)
    sent = interaction.response.send_message.await_args.kwargs
    assert sent["ephemeral"] is True and "measuring" in _text(sent["view"])
    assert "measuring" not in _text(interaction.edit_original_response.await_args.kwargs["view"])


def test_icons():
    for name in connection_icons.NAMES.values():
        with Image.open(ASSETS / "connection" / f"{name}.png") as image:
            assert image.size == (128, 128) and image.mode == "RGBA"
    assert connection_icons.icon("good")  # before the upload: the usual ping icon


def test_it_also_works_typed():
    """``!ping``: the reply is sent, then edited with the measured time."""
    from tests.text_fakes import FakeBot, load, make_channel, make_guild, make_member, make_message, run

    bot = run(load(FakeBot(), "cogs.ping"))
    bot.launch_time, bot.version = datetime(2026, 1, 1, tzinfo=timezone.utc), "abc1234"
    guild = make_guild(bot)
    guild.shard_id = 0
    channel = make_channel(guild)
    author = make_member(guild)
    assert run(bot.text_commands.handle(make_message(author, channel, "!ping")))
    (sent,) = channel.sent
    assert "abc1234" in _text(sent.kwargs["view"])
    sent.edit.assert_awaited_once()
