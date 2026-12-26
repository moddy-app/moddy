"""/someone: who can be picked, and what is sent."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from cogs import someone
from utils.errors import NotFound


def message(user_id, type=0, bot=False, webhook_id=None):
    return [{"type": type, "webhook_id": webhook_id, "author": {"id": str(user_id), "bot": bot}}]


def make(pages, members, hidden=(), history=(), old_history=()):
    """A bot whose search answers ``pages`` in turn (the last one repeats)."""
    pages = list(pages)

    async def request(route, params):
        page = pages.pop(0) if len(pages) > 1 else pages[0]
        if isinstance(page, Exception):
            raise page
        return page

    people = {i: SimpleNamespace(id=i, bot=False, mention=f"<@{i}>") for i in members}
    guild = MagicMock(id=1, created_at=discord.utils.utcnow() - timedelta(days=900))
    guild.get_member = people.get
    guild.fetch_member = AsyncMock(
        side_effect=discord.NotFound(MagicMock(status=404, reason=""), ""))

    async def past(limit, before=None):
        assert before is None or discord.utils.utcnow() - before < timedelta(days=7, minutes=1)
        for i in (history if before is None else old_history):
            yield SimpleNamespace(type=discord.MessageType.default, webhook_id=None,
                                  author=SimpleNamespace(id=i, bot=False))

    channel = SimpleNamespace(
        id=5,
        history=past,
        permissions_for=lambda m: SimpleNamespace(view_channel=m.id not in hidden))
    return SimpleNamespace(http=SimpleNamespace(request=AsyncMock(side_effect=request))), \
        guild, channel


def pick(*args, recent=(), **kwargs):
    bot, guild, channel = make(*args, **kwargs)
    return asyncio.run(someone.pick_someone(bot, guild, channel, recent)), bot


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    monkeypatch.setattr(someone.asyncio, "sleep", AsyncMock())


def test_only_people_who_wrote_are_picked():
    page = {"messages": [message(1, bot=True), message(2, type=7), message(3, webhook_id="9"),
                         message(4), message(5, type=19)]}
    assert {pick([page], range(1, 9))[0].id for _ in range(60)} == {4, 5}


def test_members_who_left_or_cannot_see_the_channel_are_skipped():
    page = {"messages": [message(1), message(2), message(3)]}
    assert pick([page], [2, 3], hidden={2})[0].id == 3


def test_an_empty_moment_draws_another_one():
    member, bot = pick([{"messages": []}, {"messages": [message(4)]}], [4])
    assert member.id == 4 and bot.http.request.await_count == someone.MIN_MOMENTS


def test_index_not_ready_is_retried_then_falls_back_to_the_channel():
    not_ready = {"code": 110000, "retry_after": 2}
    assert pick([not_ready, {"messages": [message(4)]}], [4])[0].id == 4
    assert pick([not_ready], [7], history=[7])[0].id == 7


def test_the_channel_fallback_covers_the_last_week():
    refused = discord.Forbidden(MagicMock(status=403, reason=""), "")
    drawn = {pick([refused], [7, 8], history=[7], old_history=[8])[0].id for _ in range(40)}
    assert drawn == {7, 8}


def test_search_refused_falls_back_to_the_channel():
    refused = discord.Forbidden(MagicMock(status=403, reason=""), "")
    assert pick([refused], [7], history=[7])[0].id == 7


def test_recent_picks_only_come_back_when_nobody_else_is_left():
    chatty = {"messages": [message(1), message(2)] * 12}
    pages = [chatty, chatty, chatty, {"messages": [message(3)]}]
    assert {pick(pages, [1, 2, 3], recent=(1, 2))[0].id for _ in range(30)} == {3}
    assert pick([chatty], [1, 2], recent=(1, 2))[0].id in {1, 2}


def test_talking_a_lot_does_not_raise_the_odds():
    page = {"messages": [message(1)] * 24 + [message(2)]}
    drawn = [pick([page], [1, 2])[0].id for _ in range(300)]
    assert 90 < drawn.count(2) < 210


def run_command(*args, **kwargs):
    bot, guild, channel = make(*args, **kwargs)
    interaction = MagicMock(guild=guild, channel=channel, locale="fr")
    interaction.response.defer = AsyncMock()
    interaction.followup.send = AsyncMock()
    asyncio.run(someone.Someone.someone_command.callback(someone.Someone(bot), interaction))
    return interaction


def test_the_answer_is_public_and_only_the_mention():
    interaction = run_command([{"messages": [message(4)]}], [4])
    interaction.response.defer.assert_awaited_once_with(thinking=True)
    call = interaction.followup.send.await_args
    assert call.args == ("<@4>",) and set(call.kwargs) == {"allowed_mentions"}
    assert call.kwargs["allowed_mentions"].to_dict()["users"] == [4]
    assert call.kwargs["allowed_mentions"].to_dict()["parse"] == []


def test_nobody_to_mention():
    with pytest.raises(NotFound):
        run_command([{"messages": []}], [])


def test_command_is_guild_only():
    assert someone.Someone.someone_command.guild_only
