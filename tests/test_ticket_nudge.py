"""Tickets: the button that pings the opener."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from actions import runner
from modules.tickets import PERM_VIEW, SOURCE_MODMAIL
from services.ticket_service import NUDGE_COOLDOWN, TicketError, TicketService
from tests.test_hardening_modules2 import forbidden
from tests.test_tickets import FakeGuild, FakeMember, FakeRole, make_category

OWNER = FakeMember(7, name="opener")
AGENT = FakeMember(8, roles=[FakeRole(10, "Support")], name="agent")


def world(**row):
    service = TicketService(SimpleNamespace())
    ticket = {"guild_id": 1, "owner_id": 7, "status": "open", "escalated": False,
              "number": 1, "participants": [9], "participant_roles": [], **row}
    category = make_category(permissions={"10": [PERM_VIEW]})
    guild = FakeGuild(members=[OWNER, AGENT])
    guild.id, guild.fetch_member = 1, AsyncMock(return_value=None)
    service.resolve = AsyncMock(return_value=(ticket, {}, category))
    service.ticket_locale = AsyncMock(return_value="en-US")
    return service, SimpleNamespace(id=555, guild=guild, send=AsyncMock())


async def refusal(service, channel, actor=AGENT):
    with pytest.raises(TicketError) as exc:
        await service.nudge_owner(channel, actor)
    return exc.value.key.rsplit(".", 1)[-1]


async def test_it_pings_the_opener_and_nobody_else():
    service, channel = world()
    await service.nudge_owner(channel, AGENT)
    sent = channel.send.await_args.kwargs
    assert OWNER.mention in str(sent["view"].to_components())
    assert sent["allowed_mentions"].to_dict() == {
        "parse": [], "users": [7]}


async def test_one_ping_per_cooldown(monkeypatch):
    service, channel = world()
    await service.nudge_owner(channel, AGENT)
    assert await refusal(service, channel) == "nudged_recently"
    service._nudged[555] -= NUDGE_COOLDOWN
    await service.nudge_owner(channel, AGENT)
    assert channel.send.await_count == 2


@pytest.mark.parametrize("actor", [OWNER, FakeMember(9), FakeMember(10)])
async def test_only_the_staff_of_the_category(actor):
    service, channel = world()
    assert await refusal(service, channel, actor) == "missing_permission"
    channel.send.assert_not_awaited()


async def test_closed_ticket_and_opener_gone():
    assert await refusal(*world(status="closed")) == "already_closed"
    assert await refusal(*world(owner_id=77)) == "owner_gone"


async def test_a_modmail_is_nudged_by_dm():
    service, channel = world(source=SOURCE_MODMAIL)
    service._tell_modmail_member = AsyncMock(side_effect=[False, True])
    assert await refusal(service, channel) == "dm_closed"
    await service.nudge_owner(channel, AGENT)  # a failed ping takes no cooldown
    assert service._tell_modmail_member.await_args.args[3] == "nudge"
    channel.send.assert_not_awaited()


async def test_discord_refusing_is_failed_never_done():
    from tests.actions.fakes import ALICE, Guild, Member, context, make_bot

    service, channel = world()
    channel.send.side_effect = forbidden()
    guild = Guild(Member(ALICE))
    bot = make_bot()
    bot.tickets = service
    service.require = lambda *_a: None
    ctx = context(bot, guild, guild.get_member(ALICE), surface="slash", channel=channel)
    result = await runner.run("tickets.nudge", ctx, {})
    assert result.status == "failed" and service._nudged == {}
