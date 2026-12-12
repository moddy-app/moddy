"""P2-02 §7: the module actions inside a real shade turn.

"Moddy, rappelle-moi demain à 9 h d'appeler Paul", "traduis ça en anglais"
(a reply) and "ouvre-moi un ticket" run through the shade's tool loop and
the runner, and the shade answers after the result.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.actions.test_module_actions import (FakeReminderDB, category, ticket_member,
                                               translate_bot)
from tests.shades.shade_fakes import ALICE, GUILD, FakeLLM, call_shade, perceived, response
from tests.shades.test_brain_actions import bot_with, call, switches, tool_messages  # noqa: F401


def offered(llm):
    return {t.name for t in llm.by_role("turn")[0].tools}


def with_member(bot):
    member = ticket_member(ALICE)
    bot.guild.get_member = lambda uid: member if uid == ALICE else None
    bot.guild.get_role = lambda rid: None
    bot.guild.owner_id = 1
    return member


async def test_remind_me_tomorrow_at_nine(fake_redis):
    llm = FakeLLM(turn=[response("", tool_calls=[call(
        "reminders__create", message="appeler Paul", time="tomorrow 9:00")]),
        "c'est noté, je te le rappelle demain à 9 h"])
    bot = bot_with(fake_redis, llm)
    with_member(bot)
    reminders = FakeReminderDB(timezone_name="Europe/Paris")
    for name in ("get_user", "get_user_reminders", "create_reminder"):
        setattr(bot.db, name, getattr(reminders, name))

    decision = await call_shade(bot, perceived(
        100, "Moddy, rappelle-moi demain à 9 h d'appeler Paul"))

    assert "reminders__create" in offered(llm)
    assert tool_messages(llm)[0]["status"] == "ok"
    created = reminders.created[0]
    assert created["user_id"] == ALICE and created["message"] == "appeler Paul"
    paris = created["remind_at"].astimezone(__import__("zoneinfo").ZoneInfo("Europe/Paris"))
    assert (paris.hour, paris.minute) == (9, 0)
    assert paris.date() == (datetime.now(paris.tzinfo) + timedelta(days=1)).date()
    assert decision["text"] == "c'est noté, je te le rappelle demain à 9 h"
    run = bot.db.actions.runs[-1]
    assert run["action_id"] == "reminders.create" and run["via_shade"] == "moddy"
    assert run["params"]["message"] == "[12 chars]"           # never the text itself


async def test_translate_that_into_english(fake_redis):
    llm = FakeLLM(turn=[response("", tool_calls=[call("translate__message", to="EN-US")]),
                        "ça dit : good morning everyone"])
    bot = bot_with(fake_redis, llm)
    with_member(bot)
    source_bot, calls = translate_bot()
    bot.get_cog = source_bot.get_cog
    bot.gateway.deepl_available = lambda: True
    original = SimpleNamespace(id=90, content="bonjour tout le monde")
    bot.channel.fetch_message = AsyncMock(return_value=original)

    decision = await call_shade(bot, perceived(100, "Moddy, traduis ça en anglais",
                                               reply_to_id=90))

    assert "translate__message" in offered(llm)
    result = tool_messages(llm)[0]
    assert result["status"] == "ok" and result["data"]["target"] == "EN-US"
    bot.channel.fetch_message.assert_awaited_once_with(90)    # the reply, in this channel
    assert calls == [("bonjour tout le monde", "EN-US", ALICE)]
    assert decision["outcome"] == "reply"


async def test_open_me_a_ticket(fake_redis):
    from tests.actions.test_module_actions import ticket_bot

    llm = FakeLLM(turn=[response("", tool_calls=[call("tickets__open")]),
                        "voilà, ton ticket est ouvert : <#4242>"])
    bot = bot_with(fake_redis, llm)
    with_member(bot)
    source, service = ticket_bot([category("c1", "Help")])
    bot.tickets = service
    bot.module_manager.active_modules[GUILD]["tickets"] = SimpleNamespace(
        enabled=True, is_simulation=False)

    decision = await call_shade(bot, perceived(100, "Moddy, ouvre-moi un ticket"))

    assert "tickets__open" in offered(llm)
    result = tool_messages(llm)[0]
    assert result["status"] == "ok" and result["data"]["channel"] == "<#4242>"
    member = service.open_ticket.await_args.args[0]
    assert member.id == ALICE                                  # for the requester
    assert decision["outcome"] == "reply"
    assert bot.db.actions.runs[-1]["action_id"] == "tickets.open"


async def test_without_the_tickets_module_no_ticket_tool_is_offered(fake_redis):
    llm = FakeLLM(turn=["pas de tickets ici"])
    bot = bot_with(fake_redis, llm)
    with_member(bot)
    await call_shade(bot, perceived(100, "Moddy, ouvre-moi un ticket"))
    assert "tickets__open" not in offered(llm)
