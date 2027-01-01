"""The team's threads of the conversations with Brocoli: copy, relay, hand-over.

Uses the in-memory Discord of ``tests/test_modmail.py`` with the real relay.
"""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

import config
import services.brocoli_threads as bt
import utils.staff_permissions as perms
from services.brocoli_dm_service import IDLE_SECONDS, BrocoliDMService
from tests.test_brocoli_dm import ANSWER, CONVERSATION, Client
from tests.test_modmail import (
    ALICE, BOT_USER, CHANNEL, GUILD, HOOK, STAFF, Msg, Room, Upload, World, _quiet, refused,
    text_of, ticket,
)
from utils.brocoli_dm_views import BrocoliHandButton

assert _quiet  # autouse fixture

HELP = config.MODDY_CONFIG_HELP_CHANNEL_ID


class Thread(Room, discord.Thread):
    parent = None

    def __init__(self, tid, name, parent):
        Room.__init__(self, tid, parent.guild)
        self.name, self.parent_id, self.parent, self.home = name, HELP, parent, parent

    async def send(self, content=None, *, suppress_embeds=False, **kw):
        return await Room.send(self, content, **kw)

    async def delete(self):
        del self.home.threads[self.id]


class Hooked:
    """The parent's webhook, which must be told the thread."""
    id, token = HOOK, "tok"

    def __init__(self, name):
        self.name = name

    async def send(self, *, thread, content, username, files, **_kw):
        from tests.test_modmail import User
        author = User(HOOK, username, bot=True)
        return Msg(thread, author, "" if content is discord.utils.MISSING else content,
                   webhook_id=HOOK, attachments=[Upload(f.filename, f.fp.read()) for f in files])

    async def edit_message(self, mid, *, thread, content, **_kw):
        (await thread.fetch_message(mid)).content = content

    async def delete_message(self, mid, *, thread):
        await thread.fetch_message(mid)
        del thread.messages[mid]


class Help(Room):
    def __init__(self, guild):
        super().__init__(HELP, guild)
        self.threads, self.refuse = {}, None

    async def create_webhook(self, *, name, reason):
        self.hooks.append(Hooked(name))
        return self.hooks[-1]

    def get_partial_message(self, mid):
        async def create_thread(*, name, **_kw):
            if self.refuse:
                raise self.refuse
            self.threads[mid] = Thread(mid, name, self)
            return self.threads[mid]
        partial = super().get_partial_message(mid)
        partial.create_thread = create_thread
        return partial

    async def send(self, content=None, **kw):
        message = await super().send(content, **kw)
        message.create_thread = self.get_partial_message(message.id).create_thread
        return message


class Talk(World):
    """Alice talks to Brocoli about her server; the team reads in a thread."""

    def __init__(self, live=True, events=ANSWER, modmail=False):
        super().__init__(tickets=[ticket()] if modmail else [])
        self.help = Help(self.guild)
        self.rows, self.requests = {}, []
        self.data = {"brocoli_dm": {
            "guild_id": str(GUILD), "conversation_id": CONVERSATION, "locale": "en-US",
            "last_at": int(time.time()) - (0 if live else IDLE_SECONDS + 1)}}
        db = self.db
        plain = db.modmail_links_by_dm_message

        async def links(mid):
            return [{**x, "thread_id": x["channel_id"] if x["channel_id"] in self.rows else None}
                    for x in await plain(mid)]
        db.modmail_links_by_dm_message = links
        db.find_user = AsyncMock(side_effect=lambda _u: {"data": {
            k: dict(v) for k, v in self.data.items()}})

        async def save(_uid, path, value):
            self.data[path] = value
        db.update_user_data = save
        db.list_support_requests = AsyncMock(side_effect=lambda **_k: self.requests)
        db.get_brocoli_thread = AsyncMock(side_effect=lambda tid: self.rows.get(tid))
        db.find_brocoli_thread = AsyncMock(side_effect=lambda u, g: next(
            (r for r in self.rows.values() if (r["user_id"], r["guild_id"]) == (u, g)), None))

        async def store(tid, uid, gid, own):
            self.rows[tid] = dict(thread_id=tid, user_id=uid, guild_id=gid, own=own, team=False)
        db.save_brocoli_thread = store

        async def team(tid, value):
            changed = self.rows[tid]["team"] != value
            self.rows[tid]["team"] = value
            return changed
        db.set_brocoli_team = team
        db.delete_brocoli_thread = AsyncMock(side_effect=lambda tid: self.rows.pop(tid))
        self.bot.get_channel = lambda cid: self.help if cid == HELP else self.help.threads.get(cid)
        self.bot.fetch_channel = AsyncMock(side_effect=refused(404))
        self.client = Client(events)
        self.brocoli = self.bot.brocoli_dm = BrocoliDMService(self.bot, self.client)
        self.brocoli.enabled = True
        self.dm.typing = lambda: _Typing()
        send = self.dm.send

        async def dm_send(content=None, *, suppress_embeds=False, **kw):
            return await send(content, **kw)
        self.dm.send = dm_send

    @property
    def thread(self):
        return next(iter(self.help.threads.values()))

    async def says(self, text, **kw):
        message = Msg(self.dm, self.alice, text, **kw)
        handled = await self.brocoli.on_message(message)
        await settle()
        return message if handled else None

    async def team(self, text, **kw):
        message = Msg(self.thread, self.staff, text, **kw)
        await self.brocoli.on_team_message(message)
        await settle()
        return message

    async def press(self, action):
        card = [m for m in self.thread.messages.values() if m.view][-1]
        from discord.components import _component_factory
        card.components = [_component_factory(c) for c in card.view.to_components()]
        click = SimpleNamespace(
            client=self.bot, user=self.staff, locale="en-US", channel_id=self.thread.id,
            guild_id=1, response=AsyncMock(), followup=AsyncMock(), message=card,
            edit_original_response=AsyncMock())
        await BrocoliHandButton(action).callback(click)
        await settle()
        return click

    def cards(self):
        return [text_of(v) for v in self.thread.views()]


class _Typing:
    async def __aenter__(self): ...
    async def __aexit__(self, *_): ...


async def settle():
    for _ in range(30):
        await asyncio.sleep(0)


@pytest.fixture(autouse=True)
def staff_node(monkeypatch):
    allowed = {"ok": True}

    async def node(_bot, _uid, name):
        assert name == "support_request"
        return allowed["ok"]
    monkeypatch.setattr(perms, "has_staff_node", node)
    return allowed


# --------------------------------------------------------------------- the copy
async def test_one_thread_for_the_whole_conversation():
    w = Talk()
    await w.says("set up tickets", attachments=[Upload("a.png")])
    first = w.thread.messages
    await w.says("and a welcome message")
    assert len(w.help.threads) == 1 and w.thread.name == "Alice · Moddy HQ"
    assert f"<@{ALICE}>" in w.help.texts()[0]
    assert w.thread.texts() == ["set up tickets", "**Brocoli**\nDone.",
                                "and a welcome message", "**Brocoli**\nDone."]
    copy = next(m for m in first.values() if m.content == "set up tickets")
    assert copy.webhook_id and copy.author.name == "Alice" and copy.attachments
    assert not any(m.reactions_seen for m in w.dm.messages.values())  # Brocoli answers, not us
    assert len(w.cards()) == 1 and "//" in w.cards()[0]


async def test_it_hangs_from_the_card_of_the_request():
    w = Talk()
    w.requests = [{"guild_id": 1, "channel_id": HELP, "message_id": 70},
                  {"guild_id": GUILD, "channel_id": HELP, "message_id": 71}]
    await w.says("hi")
    assert list(w.help.threads) == [71] and not w.rows[71]["own"]
    w = Talk()
    w.requests = [{"guild_id": GUILD, "channel_id": HELP, "message_id": 71}]
    w.help.refuse, calls = refused(400), []

    async def own(content=None, **kw):  # the card already has a thread of the team
        w.help.refuse = None
        calls.append(content)
        return await Help.send(w.help, content, **kw)
    w.help.send = own
    await w.says("hi")
    assert calls and w.rows[w.thread.id]["own"]


async def test_without_the_thread_brocoli_still_answers():
    for broken in (refused(403), RuntimeError("bug")):
        w = Talk()
        w.help.refuse = broken
        await w.says("hi")
        assert w.dm.texts()[-1] == "Done."


async def test_a_deleted_thread_is_replaced():
    w = Talk()
    await w.says("hi")
    old = w.thread.id
    del w.help.threads[old]
    await w.says("again")
    assert list(w.rows) == [w.thread.id] != [old]


async def test_edits_and_deletions_follow():
    w = Talk()
    message = await w.says("tikets")
    message.content, message.edited_at = "tickets", 1
    await w.service.on_member_edit(message)
    assert w.thread.texts()[0] == "tickets"
    await w.service.on_member_delete(message.id, ALICE)
    assert "tickets" not in w.thread.texts()


# ------------------------------------------------- talking next to Brocoli
async def test_writing_leaves_brocoli_in_charge_and_tells_it():
    w = Talk()
    await w.says("set up tickets")
    said = await w.team("we also have a guide")
    assert "@**juthing\\_**" in w.dm.texts()[-1] and "we also have a guide" in w.dm.texts()[-1]
    assert said.reactions_seen and not w.rows[w.thread.id]["team"]
    await w.says("thanks, and the welcome message?")
    sent = w.client.sent[-1][-1]
    assert sent.endswith("\n\nthanks, and the welcome message?")
    assert "Moddy team (Juthing_): we also have a guide" in sent
    assert "guide" not in w.thread.texts()[-2]  # the copy is what the person wrote
    await w.says("ok")
    assert w.client.sent[-1][-1] == "ok"  # told once


async def test_staff_edits_deletions_notes_and_replies():
    w = Talk()
    await w.says("set up tickets")
    before = len(w.dm.messages)
    await w.team("// look at this one")
    assert len(w.dm.messages) == before
    said = await w.team("hello", reply_to=next(iter(
        m.id for m in w.thread.messages.values() if m.content.startswith("**Brocoli**"))))
    copy = w.copy_in_dm(said)
    assert w.dm.messages[copy.reference.message_id].content == "Done."
    said.content, said.edited_at = "hello there", 1
    await w.service.on_staff_edit(said)
    assert copy.content.endswith("hello there")
    await w.service.on_staff_delete(w.thread.id, [said.id])
    assert copy.id not in w.dm.messages


async def test_only_support_staff_reach_the_person(staff_node):
    w = Talk()
    await w.says("hi")
    staff_node["ok"] = False
    before = len(w.dm.messages)
    await w.team("hello")
    await w.press("take")
    assert len(w.dm.messages) == before and not w.rows[w.thread.id]["team"]
    assert "not sent" in w.cards()[-1]


async def test_an_ordinary_thread_of_the_team_is_left_alone():
    w = Talk()
    await w.says("hi")
    w.rows.clear()
    before = len(w.dm.messages)
    await w.team("just us")
    assert len(w.dm.messages) == before


# ------------------------------------------------------------- taking over
async def test_taking_over_silences_brocoli_until_it_is_handed_back():
    w = Talk()
    await w.says("set up tickets")
    await w.press("take")
    assert "took over" in w.cards()[-1] and "no longer replies" in text_of(w.dm.views()[-1])
    asked = len(w.client.sent)
    message = await w.says("hello?")
    assert len(w.client.sent) == asked and message.reactions_seen
    assert w.thread.texts()[-1] == "hello?"
    await w.team("I did it for you")
    await w.press("take")  # twice: nothing more
    assert sum("took over" in c for c in w.cards()) == 1
    await w.press("back")
    assert "Brocoli is back" in text_of(w.dm.views()[-1])
    await w.says("and now?")
    sent = w.client.sent[-1][-1]
    assert "Person: hello?" in sent and "I did it for you" in sent


async def test_what_brocoli_was_writing_is_dropped():
    w = Talk()
    await w.says("hi")
    gate = asyncio.Event()

    async def slow():
        yield {"event": "text_delta", "data": {"delta": "before"}}
        yield {"event": "tool_call", "data": {"name": "x"}}
        await gate.wait()
        yield {"event": "text_delta", "data": {"delta": "after"}}
    w.client._stream = slow
    turn = asyncio.ensure_future(w.says("go"))
    await settle()
    await w.press("take")
    gate.set()
    await turn
    assert "before" in w.dm.texts() and "after" not in w.dm.texts()


async def test_a_pending_confirmation_waits_for_brocoli():
    w = Talk()
    await w.says("hi")
    await w.press("take")
    click = SimpleNamespace(user=w.alice, locale="en-US", channel=w.dm,
                            response=AsyncMock(), followup=AsyncMock())
    await w.brocoli.handle_decision(click, conversation_id=CONVERSATION, action_id="a",
                                    approve=True)
    assert not w.client.decided
    assert "no longer replies" in text_of(click.followup.send.await_args.kwargs["view"])


async def test_writing_when_brocoli_is_gone_opens_the_conversation_again():
    w = Talk()
    await w.says("hi")
    await w.brocoli.end(ALICE)
    await settle()
    assert "no longer reads" in w.cards()[-1]
    assert await w.says("lost") is None  # the modmail's
    await w.team("did it work?")
    assert w.rows[w.thread.id]["team"] and w.data["brocoli_dm"]["guild_id"] == str(GUILD)
    asked = len(w.client.sent)
    await w.says("yes thanks")
    assert w.thread.texts()[-1] == "yes thanks" and len(w.client.sent) == asked


async def test_days_later_the_team_still_gets_the_answer():
    w = Talk()
    await w.says("hi")
    await w.press("take")
    w.data["brocoli_dm"]["last_at"] -= 3 * 24 * 3600
    assert await w.says("sorry, I was away")
    w.data["brocoli_dm"]["last_at"] -= 8 * 24 * 3600
    assert await w.says("new subject") is None


async def test_an_open_modmail_keeps_the_dm():
    w = Talk(modmail=True)
    await w.says("hi")
    await w.brocoli.end(ALICE)
    await settle()
    said = await w.team("about your request")
    assert "modmail open" in w.cards()[-1] and not w.data["brocoli_dm"]
    assert await w.says("for the server") is None
    assert await w.says("for you", reply_to=w.copy_in_dm(said).id)
    assert "for you" in w.thread.texts()[-1]
    assert CHANNEL not in [x["channel_id"] for x in w.db.links]


async def test_closed_dms_are_said_in_the_thread():
    w = Talk()
    await w.says("hi")
    w.dm.closed = refused(403)
    await w.team("hello")
    assert "DMs are closed" in w.cards()[-1]


async def test_asking_for_brocoli_again_hands_back():
    w = Talk()
    await w.says("hi")
    await w.press("take")
    w.guild.get_member = lambda _u: SimpleNamespace(
        guild_permissions=discord.Permissions(administrator=True))
    click = SimpleNamespace(user=w.alice, guild_id=None, locale="en-US",
                            response=AsyncMock(), followup=AsyncMock())
    assert await w.brocoli.start(click, GUILD)
    assert not w.rows[w.thread.id]["team"]


# ----------------------------------------------------------------- the rest
async def test_answering_an_earlier_request():
    w = Talk()
    w.data, w.alice.guild = {}, w.guild
    w.requests = [{"guild_id": GUILD, "channel_id": HELP, "message_id": 71}]
    await w.brocoli.reach_out(w.alice, "fr", "je veux des tickets")
    assert "Dis-moi" in text_of(w.dm.views()[0]) and w.dm.texts() == ["Done."]
    assert w.help.threads[71].texts() == ["**Alice**\nje veux des tickets",
                                          "**Brocoli**\nDone."]
    assert await w.says("merci")


async def test_erasing_deletes_the_thread_and_its_message():
    w = Talk()
    await w.says("hi")
    await w.brocoli.threads.delete(list(w.rows.values()))
    assert not w.help.threads and not w.help.messages


def test_only_threads_of_the_help_channel_count():
    thread = Thread(1, "x", Room(HELP, None))
    assert bt.is_team_thread(thread)
    thread.parent_id = 5
    assert not bt.is_team_thread(thread) and not bt.is_team_thread(Room(1))


assert BOT_USER and STAFF


@pytest.mark.parametrize("change", [None, "type", "channel", "author", "refused"])
async def test_only_moddy_s_thread_notices_are_deleted(change):
    from cogs.modmail import Modmail
    talk = Talk()
    talk.bot.user = SimpleNamespace(id=BOT_USER)
    notice = SimpleNamespace(
        id=9, type=discord.MessageType.default if change == "type" else
        discord.MessageType.thread_created, webhook_id=None, guild=talk.guild, content="",
        channel=SimpleNamespace(id=1 if change == "channel" else HELP),
        author=SimpleNamespace(id=STAFF if change == "author" else BOT_USER, bot=True),
        delete=AsyncMock(side_effect=refused(403) if change == "refused" else None))
    await Modmail(talk.bot).on_message(notice)
    assert notice.delete.await_count == (1 if change in (None, "refused") else 0)
