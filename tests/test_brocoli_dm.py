"""Brocoli in DMs: opening, routing with the modmail, confirmations, buttons."""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

os.environ.setdefault("DISCORD_TOKEN", "test")

import config  # noqa: E402
from services.brocoli_client import BrocoliError  # noqa: E402
from services.brocoli_dm_service import IDLE_SECONDS, BrocoliDMService  # noqa: E402
from utils import brocoli_dm_views as views  # noqa: E402
from utils.brocoli_views import DecisionButton, confirmation_card  # noqa: E402

GUILD, USER = 42, 7
CONVERSATION, ACTION = str(uuid.uuid4()), str(uuid.uuid4())


def custom_ids(view) -> list:
    return [c.custom_id for c in view.walk_children() if getattr(c, "custom_id", None)]


def texts(view) -> str:
    return "\n".join(c.content for c in view.walk_children()
                     if isinstance(c, discord.ui.TextDisplay))


class Db:
    def __init__(self, session=None):
        self.data = {"brocoli_dm": session} if session else {}
        self.links, self.requests = {}, []

    async def find_user(self, _uid):
        return {"data": json.loads(json.dumps(self.data))}

    async def update_user_data(self, _uid, path, value):
        self.data[path] = json.loads(json.dumps(value))

    async def list_support_requests(self, **_kw):
        return self.requests

    async def modmail_links_by_dm_message(self, mid):
        return self.links.get(mid, [])


class Client:
    """The backend: opens conversations, streams what it is told to."""

    def __init__(self, events=(), fail=None):
        self.events, self.fail = list(events), list(fail or [])
        self.sent, self.opened, self.decided = [], [], []

    async def open_conversation(self, user_id, guild_id):
        self.opened.append((user_id, guild_id))
        return {"id": CONVERSATION}

    async def _stream(self):
        if self.fail:
            raise BrocoliError(self.fail.pop(0))
        for event in self.events:
            yield event

    def send_message(self, conversation_id, user_id, guild_id, text):
        self.sent.append((conversation_id, user_id, guild_id, text))
        return self._stream()

    def decide(self, conversation_id, action_id, user_id, guild_id, approve):
        self.decided.append((conversation_id, action_id, user_id, guild_id, approve))
        return self._stream()


class Card:
    def __init__(self, view, content=None):
        self.id, self.view, self.content = 1, view, content

    async def edit(self, view=None):
        self.view = view


class Channel:
    def __init__(self):
        self.cards = []

    async def send(self, content=None, *, view=None, **_):
        self.cards.append(Card(view, content))
        return self.cards[-1]

    def typing(self):
        class Typing:
            async def __aenter__(self): ...
            async def __aexit__(self, *_): ...
        return Typing()


ANSWER = [{"event": "text_delta", "data": {"delta": "Done."}},
          {"event": "run_end", "data": {"status": "completed"}}]


def session(**changes):
    return {"guild_id": str(GUILD), "conversation_id": None, "locale": "en-US",
            "last_at": int(time.time()), **changes}


def make(stored=None, client=None, admin=True):
    member = SimpleNamespace(guild_permissions=discord.Permissions(administrator=admin))
    guild = SimpleNamespace(id=GUILD, name="My *server*", get_member=lambda _uid: member)
    bot = SimpleNamespace(db=Db(stored), get_guild=lambda gid: guild if gid == GUILD else None,
                          get_channel=lambda _cid: None)
    service = BrocoliDMService(bot, client or Client(ANSWER))
    service.enabled = True
    bot.brocoli_dm = service
    return service, bot


def dm(text="set up tickets", reply_to=None):
    return SimpleNamespace(
        content=text, author=SimpleNamespace(id=USER, display_name="Ana"), channel=Channel(),
        type=discord.MessageType.default, reply=AsyncMock(),
        reference=SimpleNamespace(message_id=reply_to) if reply_to else None)


def click(bot, guild_id=None):
    return SimpleNamespace(
        client=bot, user=SimpleNamespace(id=USER, display_name="Ana"), guild_id=guild_id, locale="en-US",
        response=AsyncMock(), followup=AsyncMock(), channel=Channel(), message=Card(None))


def run(coro):
    return asyncio.run(coro)


# --- the team's copy ------------------------------------------------------ #
class TeamChannel(Channel):
    """The configuration-help channel; its threads have the id of their message."""

    def __init__(self, bot):
        super().__init__()
        self.id, self.threads, self.deleted, self.refuse = 900, {}, [], None
        bot.get_channel = lambda cid: self if cid in (
            self.id, config.MODDY_CONFIG_HELP_CHANNEL_ID) else self.threads.get(cid)

        async def gone(_cid):
            raise discord.NotFound(SimpleNamespace(status=404, reason=""), "")
        bot.fetch_channel = gone

    async def send(self, content=None, **kw):
        await super().send(content, **kw)
        return self.get_partial_message(500 + len(self.cards))

    def get_partial_message(self, mid):
        async def create_thread(*, name, **_kw):
            if self.refuse:
                raise self.refuse
            thread = self.threads[mid] = Channel()
            thread.id, thread.name, thread.parent_id = mid, name, self.id

            async def delete():
                del self.threads[mid]
            thread.delete = delete
            return thread

        async def delete():
            self.deleted.append(mid)
        return SimpleNamespace(id=mid, create_thread=create_thread, delete=delete)

    def copied(self, mid):
        return [c.content for c in self.threads[mid].cards]


def test_the_conversation_is_copied_in_one_thread():
    service, bot = make(session())
    team = TeamChannel(bot)
    run(service.on_message(dm()))
    run(service.on_message(dm("and a welcome message")))
    assert len(team.cards) == 1 and f"<@{USER}>" in team.cards[0].content
    assert team.threads[501].name == "Ana · My *server*"
    assert team.copied(501) == ["**Ana**\nset up tickets", "**Brocoli**\nDone.",
                                "**Ana**\nand a welcome message", "**Brocoli**\nDone."]
    assert bot.db.data["brocoli_threads"] == {str(GUILD): {"id": 501, "own": True}}


def test_the_thread_hangs_from_the_card_of_the_request():
    service, bot = make(session())
    team = TeamChannel(bot)
    bot.db.requests = [{"guild_id": 1, "channel_id": 900, "message_id": 70},
                       {"guild_id": GUILD, "channel_id": 900, "message_id": 71}]
    run(service.on_message(dm()))
    assert list(team.threads) == [71] and not team.cards
    from services import brocoli_copy
    run(brocoli_copy.delete(bot, run(brocoli_copy.threads_of(bot, USER))))
    assert not team.threads and not team.deleted  # the card of the request stays


def test_a_failure_and_a_decision_are_copied_too():
    service, bot = make(session(conversation_id=CONVERSATION), Client(ANSWER, fail=["quota"]))
    team = TeamChannel(bot)
    run(service.on_message(dm()))
    assert len(team.copied(501)) == 2 and "set up" in team.copied(501)[0]
    run(service.handle_decision(click(bot), conversation_id=CONVERSATION,
                                action_id=ACTION, approve=True))
    assert team.copied(501)[-1] == "**Brocoli**\nDone." and "Applied" in team.copied(501)[-2]


def test_without_the_thread_the_person_still_gets_the_answer():
    service, bot = make(session())
    team = TeamChannel(bot)
    team.refuse = discord.Forbidden(SimpleNamespace(status=403, reason=""), "")
    message = dm()
    assert run(service.on_message(message))
    assert message.channel.cards[-1].content == "Done."


def test_erasing_deletes_the_thread_and_its_message():
    from services import brocoli_copy
    service, bot = make(session())
    team = TeamChannel(bot)
    run(service.on_message(dm()))
    run(brocoli_copy.delete(bot, run(brocoli_copy.threads_of(bot, USER))))
    assert not team.threads and team.deleted == [501]


# --- opening -------------------------------------------------------------- #

def test_the_button_opens_a_conversation_about_its_server():
    service, bot = make()
    interaction = click(bot)
    assert run(service.start(interaction, GUILD)) is True
    assert bot.db.data["brocoli_dm"]["guild_id"] == str(GUILD)
    card = interaction.followup.send.await_args.kwargs["view"]
    assert "My \\*server\\*" in texts(card)
    assert custom_ids(card) == [f"moddy:brocoli:dm:team:{GUILD}", "moddy:brocoli:dm:end"]


@pytest.mark.parametrize("case", ["off", "not_admin", "in_a_server", "no_server", "moddy_left"])
def test_otherwise_the_team_is_asked(case):
    service, bot = make(admin=case != "not_admin")
    service.enabled = case != "off"
    guild_id = {"no_server": None, "moddy_left": 99}.get(case, GUILD)
    interaction = click(bot, guild_id=GUILD if case == "in_a_server" else None)
    assert run(service.start(interaction, guild_id)) is False
    interaction.response.defer.assert_not_awaited()  # the form can still be shown
    assert bot.db.data == {}


def test_config_help_button_falls_back_to_the_form():
    from utils.support_request_views import ConfigHelpButton, ConfigHelpModal
    service, bot = make()
    service.enabled = False
    interaction = click(bot)
    run(ConfigHelpButton(guild_id=GUILD).callback(interaction))
    assert isinstance(interaction.response.send_modal.await_args.args[0], ConfigHelpModal)


def test_same_server_keeps_the_conversation_another_one_starts_fresh():
    service, bot = make(session(conversation_id=CONVERSATION))
    run(service.start(click(bot), GUILD))
    assert bot.db.data["brocoli_dm"]["conversation_id"] == CONVERSATION
    service, bot = make(session(guild_id="99", conversation_id=CONVERSATION))
    run(service.start(click(bot), GUILD))
    assert bot.db.data["brocoli_dm"]["conversation_id"] is None


# --- messages ------------------------------------------------------------- #

def test_a_message_is_answered_and_the_conversation_remembered():
    service, bot = make(session())
    message = dm()
    assert run(service.on_message(message)) is True
    assert service.client.sent == [(CONVERSATION, USER, GUILD, "set up tickets")]
    assert bot.db.data["brocoli_dm"]["conversation_id"] == CONVERSATION
    [answer] = message.channel.cards
    assert (answer.content, answer.view) == ("Done.", None)  # an ordinary message


def test_only_a_confirmation_is_a_card():
    events = [{"event": "text_delta", "data": {"delta": "word " * 700}},
              {"event": "tool_call", "data": {"name": "list_channels"}},
              {"event": "text_delta", "data": {"delta": "Shall I?"}},
              {"event": "permission_request", "data": {"action_id": ACTION}},
              {"event": "run_end", "data": {"status": "awaiting_confirmation"}}]
    service, _ = make(session(), Client(events))
    message = dm()
    run(service.on_message(message))
    *answers, card = message.channel.cards
    assert len(answers) == 3 and answers[-1].content == "Shall I?"
    assert all(a.view is None and len(a.content) <= 2000 for a in answers)
    assert len(custom_ids(card.view)) == 2

    for view in (views.opening_message("S", GUILD), views.ended_message(),
                 views.problem("quota", "en-US", GUILD)):
        assert not any(isinstance(c, discord.ui.Container) for c in view.walk_children())


def test_an_error_in_the_stream_is_said_after_what_was_written():
    service, _ = make(session(), Client([ANSWER[0], {"event": "error", "data": {"code": "x"}}]))
    message = dm()
    run(service.on_message(message))
    answer, line = message.channel.cards
    assert answer.content == "Done." and custom_ids(line.view)


@pytest.mark.parametrize("stored", [None, session(last_at=int(time.time()) - IDLE_SECONDS - 5)])
def test_without_a_live_conversation_the_dm_is_left_to_the_modmail(stored):
    service, _ = make(stored)
    message = dm()
    assert run(service.on_message(message)) is False
    assert message.channel.cards == [] and service.client.sent == []


def test_answering_a_team_message_goes_to_that_team():
    service, bot = make(session())
    bot.db.links[5] = [{"channel_id": 1}]
    assert run(service.on_message(dm(reply_to=5))) is False
    assert run(service.on_message(dm(reply_to=6))) is True


def test_a_broken_database_does_not_cost_the_modmail():
    service, bot = make(session())
    bot.db.find_user = AsyncMock(side_effect=RuntimeError)
    assert run(service.on_message(dm())) is False


def test_an_erased_conversation_is_reopened():
    client = Client(ANSWER, fail=["not_found"])
    service, _ = make(session(conversation_id="old"), client)
    message = dm()
    run(service.on_message(message))
    assert [s[0] for s in client.sent] == ["old", CONVERSATION]
    assert [c.content for c in message.channel.cards] == ["Done."]


def test_a_failure_leaves_a_way_to_the_team():
    service, _ = make(session(), Client(fail=["unavailable"]))
    message = dm()
    run(service.on_message(message))
    assert f"moddy:brocoli:dm:team:{GUILD}" in custom_ids(message.channel.cards[0].view)


def test_a_picture_alone_is_not_sent():
    service, _ = make(session())
    message = dm(text="")
    assert run(service.on_message(message)) is True
    message.reply.assert_awaited_once()
    assert service.client.sent == []


def test_the_dispatcher_never_gives_one_dm_to_both():
    from cogs.modmail import Modmail
    message = dm()
    message.guild, message.webhook_id = None, None
    message.author.bot = False
    message.channel = MagicMock(spec=discord.DMChannel)
    for taken in (True, False):
        bot = MagicMock(maintenance_mode=False)
        bot.brocoli_dm.on_message = AsyncMock(return_value=taken)
        bot.modmail.on_member_message = AsyncMock()
        bot.text_commands.is_command = AsyncMock(return_value=False)
        cog = Modmail(bot)
        cog._ignored = lambda _m: False
        run(cog.on_message(message))
        assert bot.modmail.on_member_message.await_count == (0 if taken else 1)


# --- buttons -------------------------------------------------------------- #

def test_end_stops_the_reading_and_only_then_says_so():
    service, bot = make(session())
    interaction = click(bot)
    run(views.BrocoliEndButton().callback(interaction))
    assert run(service.on_message(dm())) is False
    assert "no longer reads" in texts(interaction.followup.send.await_args.kwargs["view"])

    service, bot = make(session())
    bot.db.update_user_data = AsyncMock(side_effect=RuntimeError)
    interaction = click(bot)
    run(views.BrocoliEndButton().callback(interaction))
    assert "no longer reads" not in texts(interaction.followup.send.await_args.kwargs["view"])


def test_confirmation_custom_ids_fit_discord_and_survive_the_round_trip():
    card = confirmation_card({"action_id": ACTION}, CONVERSATION)
    ids = custom_ids(card)
    assert len(ids) == 2 and all(len(i) <= 100 for i in ids)
    match = DecisionButton.__discord_ui_compiled_template__.fullmatch(ids[0])
    button = run(DecisionButton.from_custom_id(None, None, match))
    assert (button.conversation_id, button.action_id) == (CONVERSATION, ACTION)


def test_a_confirmation_in_dm_applies_to_the_conversation_s_server():
    service, bot = make(session(conversation_id=CONVERSATION))
    interaction = click(bot)
    run(DecisionButton("approve", CONVERSATION, ACTION).callback(interaction))
    assert service.client.decided == [(CONVERSATION, ACTION, USER, GUILD, True)]
    assert "Applied" in texts(interaction.message.view)
    assert interaction.channel.cards[0].content == "Done."


def test_a_refused_confirmation_is_never_shown_as_applied():
    service, bot = make(session(conversation_id=CONVERSATION), Client(fail=["expired"]))
    interaction = click(bot)
    run(DecisionButton("approve", CONVERSATION, ACTION).callback(interaction))
    assert interaction.message.view is None  # the question was not touched
    assert "Too much time" in texts(interaction.channel.cards[0].view)


def test_a_confirmation_from_another_conversation_changes_nothing():
    service, bot = make(session(guild_id="99", conversation_id=str(uuid.uuid4())))
    run(DecisionButton("approve", CONVERSATION, ACTION).callback(click(bot)))
    assert service.client.decided == []


# --- texts ---------------------------------------------------------------- #

@pytest.mark.parametrize("locale", ["fr", "en-US", "es-ES", "pt-BR", "de"])
def test_texts_exist_everywhere(locale):
    texts_ = json.loads((Path("locales") / f"{locale}.json").read_text())["brocoli"]
    assert set(texts_["dm"]) == {"buttons", "opening", "ended", "copy", "text_only"}
    assert "{server}" in texts_["dm"]["opening"]["body"]
