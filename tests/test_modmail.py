"""Modmail — the relay between a member's DM and the staff channel.

A small in-memory Discord (DM, channel, webhook, history) and an in-memory
links table: what is asserted is what each side ends up reading.

    pytest tests/test_modmail.py -q
"""

import asyncio
import re
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import discord
import pytest

import services.modmail_service as mm
from modules.tickets import (
    MODMAIL_PANEL_ID, SOURCE_MODMAIL, TicketsModule, all_panels, find_panel, normalize_config,
)
from services.modmail_service import ModmailService
from services.ticket_service import TicketError, TicketService
from utils.emojis import DELETE, MESSAGE, REPLY, STATUS_OK

LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")
ALICE, STAFF, BOT, HOOK = 1, 2, 99, 77
GUILD, CHANNEL = 500, 600


def run(coro):
    return asyncio.run(coro)


def refused(status, message="no", code=0):
    kind = {403: discord.Forbidden, 404: discord.NotFound}.get(status, discord.HTTPException)
    return kind(SimpleNamespace(status=status, reason="x"), {"message": message, "code": code})


class Ids:
    value = 10_000

    @classmethod
    def next(cls):
        cls.value += 1
        return cls.value


class User:
    def __init__(self, uid, name, bot=False):
        self.id, self.name, self.bot = uid, name, bot
        self.display_name = name.title()
        self.global_name = self.display_name
        self.mention = f"<@{uid}>"
        self.display_avatar = SimpleNamespace(url=f"https://cdn/{uid}.png")
        self.created_at = self.joined_at = datetime(2024, 1, 1, tzinfo=timezone.utc)
        self.dm_channel = None

    def __str__(self):
        return self.name


class Upload:
    def __init__(self, name, data=b"x", size=None):
        self.filename, self.data, self.size = name, data, size or len(data)
        self.url = f"https://cdn/{name}"

    def is_spoiler(self):
        return False

    async def read(self):
        return self.data


class Msg:
    def __init__(self, room, author, content="", *, attachments=(), reply_to=None, view=None,
                 webhook_id=None):
        self.id = Ids.next()
        self.room, self.channel, self.guild = room, room, room.guild
        self.author, self.content, self.view = author, content or "", view
        self.attachments, self.webhook_id = list(attachments), webhook_id
        self.stickers, self.message_snapshots, self.poll, self.components = [], [], None, []
        self.edited_at = None
        self.reference = SimpleNamespace(message_id=reply_to) if reply_to else None
        self.type = discord.MessageType.reply if reply_to else discord.MessageType.default
        self.reactions_seen = []
        self.jump_url = f"https://discord.com/channels/{GUILD}/{room.id}/{self.id}"
        room.messages[self.id] = self

    async def reply(self, *, view=None, mention_author=None, allowed_mentions=None):
        return Msg(self.room, BOT_USER, view=view, reply_to=self.id)

    async def add_reaction(self, emoji):
        self.reactions_seen.append(("+", emoji))

    async def remove_reaction(self, emoji, user):
        self.reactions_seen.append(("-", emoji))


class Partial:
    def __init__(self, room, mid):
        self.room, self.id = room, mid
        self.jump_url = f"https://discord.com/channels/{GUILD}/{room.id}/{mid}"

    def to_reference(self, *, fail_if_not_exists):
        assert fail_if_not_exists is False
        return SimpleNamespace(message_id=self.id)

    async def fetch(self):
        return await self.room.fetch_message(self.id)

    async def edit(self, *, content, allowed_mentions, **extra):
        message = await self.fetch()
        if message.webhook_id:
            raise refused(403)
        message.content = content or ""
        message.attachments = extra.get('attachments', message.attachments)

    async def delete(self):
        await self.fetch()
        del self.room.messages[self.id]


class Room:
    def __init__(self, rid, guild=None):
        self.id, self.guild, self.messages = rid, guild, {}
        self.closed = None          # exception raised by send()
        self.hooks, self.webhooks_allowed = [], True

    # -- writing
    async def send(self, content=None, *, files=(), allowed_mentions=None, reference=None,
                   view=None):
        if self.closed:
            raise self.closed
        assert view is None or content is None
        assert content is None or len(content) <= 2000
        return Msg(self, BOT_USER, content, view=view,
                   attachments=[Upload(f.filename, f.fp.read()) for f in files],
                   reply_to=reference.message_id if reference else None)

    def permissions_for(self, _member):
        return (discord.Permissions.all() if self.webhooks_allowed
                else discord.Permissions(view_channel=True, send_messages=True))

    async def webhooks(self):
        return list(self.hooks)

    async def create_webhook(self, *, name, reason):
        hook = Hook(self, name)
        self.hooks.append(hook)
        return hook

    # -- reading
    async def fetch_message(self, mid):
        if mid not in self.messages:
            raise refused(404)
        return self.messages[mid]

    def get_partial_message(self, mid):
        return Partial(self, mid)

    async def history(self, *, after, limit, oldest_first):
        for mid in sorted(self.messages):
            if mid > after.id:
                yield self.messages[mid]

    def texts(self):
        return [m.content for m in self.messages.values() if m.view is None]

    def views(self):
        return [m.view for m in self.messages.values() if m.view is not None]


class Hook:
    def __init__(self, room, name):
        self.room, self.name, self.token, self.gone = room, name, "tok", False
        self.id = HOOK

    async def send(self, *, content, username, avatar_url, files, allowed_mentions, wait):
        if self.gone:
            raise refused(404)
        assert wait and allowed_mentions.to_dict() == {"parse": []}
        content = "" if content is discord.utils.MISSING else content
        assert content or files
        author = User(HOOK, username, bot=True)
        author.display_name = username
        return Msg(self.room, author, content, webhook_id=HOOK,
                   attachments=[Upload(f.filename, f.fp.read()) for f in files])

    async def edit_message(self, mid, *, content, allowed_mentions, **extra):
        message = await self.room.fetch_message(mid)
        message.content = content or ""
        message.attachments = extra.get('attachments', message.attachments)

    async def delete_message(self, mid):
        message = await self.room.fetch_message(mid)
        if not message.webhook_id:
            raise refused(404)
        del self.room.messages[mid]


BOT_USER = User(BOT, "moddy", bot=True)


class DB:
    def __init__(self, tickets):
        self.tickets, self.links = tickets, []

    async def list_user_modmails(self, uid):
        return [t for t in self.tickets.values()
                if uid in (t['owner_id'], *t.get('dm_participants', ())) and t['status'] == 'open'
                and t['source'] == SOURCE_MODMAIL]

    async def get_user(self, uid):
        return None

    async def add_modmail_links(self, channel_id, pairs, *, from_member, user_id):
        self.links += [dict(channel_id=channel_id, channel_message_id=c, dm_message_id=d,
                            from_member=from_member, user_id=user_id) for c, d in pairs]

    async def modmail_links_by_channel_message(self, mid):
        return sorted((x for x in self.links if x['channel_message_id'] == mid),
                      key=lambda x: x['dm_message_id'])

    async def modmail_links_by_dm_message(self, mid):
        return sorted((x for x in self.links if x['dm_message_id'] == mid),
                      key=lambda x: x['channel_message_id'])

    async def list_modmail_links(self, channel_id):
        return {x['channel_message_id']: x['user_id'] if x['from_member'] else False
                for x in sorted(self.links, key=lambda x: x['from_member'])}

    async def remove_modmail_links(self, pairs):
        pairs = set(pairs)
        self.links = [x for x in self.links
                      if (x['channel_message_id'], x['dm_message_id']) not in pairs]


def ticket(channel_id=CHANNEL, guild_id=GUILD, number=7, **over):
    return {'channel_id': channel_id, 'guild_id': guild_id, 'number': number, 'owner_id': ALICE,
            'status': 'open', 'source': SOURCE_MODMAIL, 'panel_id': MODMAIL_PANEL_ID,
            'category_id': 'c_a', **over}


class World:
    """Alice, a staffer, one server with one open modmail."""

    def __init__(self, tickets=None, categories=1):
        self.alice, self.staff = User(ALICE, "alice"), User(STAFF, "juthing_")
        self.dm = Room(ALICE)
        self.alice.dm_channel = self.dm
        self.guild = SimpleNamespace(
            id=GUILD, name="Moddy HQ", unavailable=False, filesize_limit=10 * 1024 * 1024,
            me=BOT_USER, get_role=lambda rid: SimpleNamespace(name="Mods") if rid == 5 else None,
            get_member=lambda uid: self.alice if uid == ALICE else None,
            get_channel=lambda cid: self.channel if cid == CHANNEL else None)
        self.channel = Room(CHANNEL, self.guild)
        rows = [ticket()] if tickets is None else tickets
        self.db = DB({t['channel_id']: t for t in rows})
        self.module = SimpleNamespace(
            modmail_active=True, modmail=normalize_config({'modmail': {
                'enabled': True, 'categories': [
                    {'id': f'c_{i}', 'name': f"Cat {i}", 'discord_category_id': 1}
                    for i in range(categories)]}})['modmail'],
            open_categories=lambda panel: panel['categories'])

        async def get_ticket(cid):
            return self.db.tickets.get(cid)

        async def locale(_guild):
            return "en-US"

        async def setting(_gid, _key):
            return False

        async def module(_gid):
            return self.module

        self.bot = SimpleNamespace(
            db=self.db, user=BOT_USER, get_guild=lambda gid: self.guild if gid == GUILD else None,
            get_user=lambda uid: self.alice, redis=None, ticket_closure=None,
            module_manager=SimpleNamespace(active_modules={GUILD: {'tickets': self.module}}),
            tickets=SimpleNamespace(
                get_ticket=get_ticket, ticket_locale=locale, setting=setting, get_module=module,
                is_open_ticket_channel=lambda cid: cid in self.db.tickets,
                ticket_channel=lambda row: TicketService.ticket_channel(
                    SimpleNamespace(bot=self.bot), row)))
        self.service = self.bot.modmail = ModmailService(self.bot)

    async def member_says(self, content="", **kw):
        message = Msg(self.dm, self.alice, content, **kw)
        await self.service.on_member_message(message)
        return message

    async def staff_says(self, content="", **kw):
        message = Msg(self.channel, self.staff, content, **kw)
        await self.service.on_staff_message(message)
        return message

    def copy_in_channel(self, message):
        return self.channel.messages[next(
            x['channel_message_id'] for x in self.db.links if x['dm_message_id'] == message.id)]

    def copy_in_dm(self, message):
        return self.dm.messages[next(
            x['dm_message_id'] for x in self.db.links if x['channel_message_id'] == message.id)]


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    async def never(*_a, **_k):
        return False
    monkeypatch.setattr(mm, "is_suspended", never)
    monkeypatch.setattr(mm, "CONFIRM_SECONDS", 0)


def text_of(view):
    return "\n".join(i.content for i in view.walk_children()
                     if isinstance(i, discord.ui.TextDisplay))


# =========================================================================== #
# Relay
# =========================================================================== #
def test_a_dm_is_posted_as_the_member_with_its_files():
    async def go():
        w = World()
        m = await w.member_says("hello @everyone", attachments=[Upload("a.png", b"png")])
        copy = w.copy_in_channel(m)
        assert (copy.content, copy.author.name, copy.webhook_id) == ("hello @everyone", "Alice", HOOK)
        assert [(a.filename, a.data) for a in copy.attachments] == [("a.png", b"png")]
        assert w.dm.views() == []  # nothing added to the member's DM
    run(go())


def test_a_staff_message_is_plain_text_signed_with_the_username():
    async def go():
        w = World()
        m = await w.staff_says("hi, see <@&5>")
        assert w.copy_in_dm(m).content == f"{MESSAGE} [@**juthing_**](<https://discord.com/users/{STAFF}>): hi, see @Mods"
        long = await w.staff_says("# Title\ntext")
        assert w.copy_in_dm(long).content == f"{MESSAGE} [@**juthing_**](<https://discord.com/users/{STAFF}>):\n# Title\ntext"
    run(go())


def test_a_message_that_went_through_is_checked_then_cleared_on_both_sides():
    async def go():
        w = World()
        sent = [await w.member_says("a"), await w.staff_says("b")]
        await asyncio.sleep(0.02)
        for m in sent:
            assert m.reactions_seen == [("+", STATUS_OK), ("-", STATUS_OK)]
        w.dm.closed = refused(403)
        lost = await w.staff_says("c")
        await asyncio.sleep(0.02)
        assert lost.reactions_seen == []
        assert "did not get this message" in text_of(w.channel.views()[-1])
    run(go())


@pytest.mark.parametrize("note", ["// between us", "  //x"])
def test_notes_stay_in_the_channel(note):
    async def go():
        w = World()
        await w.staff_says(note)
        assert w.dm.messages == {} and w.db.links == []
    run(go())


def test_a_plain_ticket_is_never_relayed():
    async def go():
        w = World([ticket(source="panel", panel_id="p_a")])
        await w.staff_says("hello")
        assert w.dm.messages == {}
    run(go())


def test_native_replies_are_carried_both_ways():
    async def go():
        w = World()
        first = await w.member_says("my [question]")
        answer = await w.staff_says("the answer", reply_to=w.copy_in_channel(first).id)
        assert w.copy_in_dm(answer).reference.message_id == first.id

        back = await w.member_says("thanks", reply_to=w.copy_in_dm(answer).id)
        copy = w.copy_in_channel(back)
        assert copy.content == (f"-# {REPLY} [Juthing · the answer]({answer.jump_url})\nthanks")
        assert mm.QUOTE_LINE.match(copy.content)[1] == str(answer.id)

        # A reply to a note says nothing of the note.
        note = await w.staff_says("// secret")
        told = await w.staff_says("sure", reply_to=note.id)
        assert w.copy_in_dm(told).reference is None
    run(go())


def test_without_webhook_the_relay_posts_signed_messages():
    async def go():
        w = World()
        w.channel.webhooks_allowed = False
        first = await w.staff_says("hi")
        m = await w.member_says("hello", reply_to=w.copy_in_dm(first).id)
        copy = w.copy_in_channel(m)
        assert copy.content == f"{MESSAGE} [@**alice**](<https://discord.com/users/{ALICE}>): hello" and copy.webhook_id is None
        assert copy.reference.message_id == first.id
        # Edited with the signature it was posted with, webhook or not by then.
        w.channel.webhooks_allowed = True
        w.service._no_webhook.clear()
        m.content = "hello!"
        await w.service.on_member_edit(m)
        assert copy.content == f"{MESSAGE} [@**alice**](<https://discord.com/users/{ALICE}>): hello!"
    run(go())


def test_a_deleted_webhook_is_recreated():
    async def go():
        w = World()
        await w.member_says("a")
        w.channel.hooks.pop().gone = True
        m = await w.member_says("b")
        assert w.copy_in_channel(m).content == "b" and len(w.channel.hooks) == 1
    run(go())


def test_long_messages_are_split_and_files_go_last():
    async def go():
        w = World()
        m = await w.member_says("word " * 700, attachments=[Upload("a.txt")])
        copies = [w.channel.messages[x['channel_message_id']] for x in w.db.links]
        assert len(copies) == 2 and all(x['dm_message_id'] == m.id for x in w.db.links)
        assert [len(c.attachments) for c in copies] == [0, 1]
        assert "".join(c.content for c in copies).replace(" ", "") == "word" * 700
        # Shortened: one copy is left, the one with the file.
        m.content = "short"
        await w.service.on_member_edit(m)
        left = [c for c in w.channel.messages.values()]
        assert [(c.content, len(c.attachments)) for c in left] == [("short", 1)]
    run(go())


def test_a_file_too_big_becomes_a_link():
    async def go():
        w = World()
        m = await w.staff_says("look", attachments=[Upload("v.mp4", size=50_000_000)])
        copy = w.copy_in_dm(m)
        assert copy.attachments == [] and "[v.mp4](https://cdn/v.mp4)" in copy.content
        m.content = "look here"
        await w.service.on_staff_edit(m)
        assert "look here" in copy.content and "[v.mp4](https://cdn/v.mp4)" in copy.content
    run(go())


# =========================================================================== #
# Edits and deletions
# =========================================================================== #
def test_edits_follow_both_ways():
    async def go():
        w = World()
        a, b = await w.member_says("a"), await w.staff_says("b")
        a.content, b.content = "a2", "b2"
        await w.service.on_member_edit(a)
        await w.service.on_staff_edit(b)
        assert w.copy_in_channel(a).content == "a2"
        assert w.copy_in_dm(b).content.endswith(": b2")
    run(go())


def test_a_message_edited_into_a_note_is_withdrawn_and_a_note_is_never_sent_late():
    async def go():
        w = World()
        m = await w.staff_says("oops")
        m.content = "// oops"
        await w.service.on_staff_edit(m)
        assert w.dm.messages == {} and w.db.links == []
        m.content = "public after all"
        await w.service.on_staff_edit(m)
        assert w.dm.messages == {}
    run(go())


def test_a_member_deletion_leaves_a_trace_without_the_words():
    async def go():
        w = World()
        m = await w.member_says("my password is hunter2")
        await w.service.on_member_delete(m.id, ALICE)
        assert w.channel.texts() == []
        [trace] = w.channel.views()
        assert DELETE in text_of(trace) and "hunter2" not in text_of(trace)
        assert [x['from_member'] for x in w.db.links] == [True]
    run(go())


def test_a_staff_deletion_removes_the_dm():
    async def go():
        w = World()
        a, b = await w.staff_says("a"), await w.staff_says("b")
        await w.service.on_staff_delete(CHANNEL, [a.id, b.id])
        assert w.dm.messages == {} and w.channel.views() == []
        # A webhook copy deleted by a moderator does not touch the member's own message.
        m = await w.member_says("mine")
        await w.service.on_staff_delete(CHANNEL, [w.copy_in_channel(m).id])
        assert w.dm.texts() == ["mine"]
    run(go())


# =========================================================================== #
# Which conversation
# =========================================================================== #
def test_a_dm_without_modmail_offers_a_picker_once_and_stays_silent_elsewhere():
    async def go():
        w = World([])
        m = await w.member_says("hello?")
        [view] = w.dm.views()
        assert "Moddy HQ" in text_of(view)
        assert next(x for x in w.dm.messages.values() if x.view).reference.message_id == m.id
        await w.member_says("anyone?")
        assert len(w.dm.views()) == 1

        silent = World([])
        silent.module.modmail_active = False
        await silent.member_says("hello?")
        assert silent.dm.views() == []
    run(go())


def test_what_was_written_before_choosing_is_passed_on_and_nothing_older():
    async def go():
        w = World([])
        Msg(w.dm, w.alice, "for another server")
        Msg(w.dm, BOT_USER, view="an older card")
        first = await w.member_says("hello?")
        picker = next(x for x in w.dm.messages.values() if x.reference)
        await w.member_says("I need help")
        Msg(w.dm, BOT_USER, view="another card")
        Msg(w.dm, w.alice, "later")
        pending = await w.service._written_before(w.alice, picker)
        assert [p.content for p in pending] == ["hello?", "I need help"]
        w.db.tickets[CHANNEL] = ticket()
        await w.service._relay_pending(pending, CHANNEL)
        assert w.channel.texts() == ["hello?", "I need help"]
        await w.service.on_member_message(first)  # the same event, late: not sent twice
        assert len(w.channel.texts()) == 2
    run(go())


def test_several_open_modmails_need_a_choice_unless_the_reply_makes_it():
    async def go():
        w = World()
        answer = await w.staff_says("hi")
        other = Room(601, w.guild)
        w.db.tickets[601] = ticket(601, number=8)
        w.guild.get_channel = {CHANNEL: w.channel, 601: other}.get
        await w.member_says("lost")
        assert w.channel.texts() == ["hi"] and other.messages == {} and len(w.dm.views()) == 1
        await w.member_says("direct", reply_to=w.copy_in_dm(answer).id)
        assert "direct" in w.channel.texts()[-1]
        picker = next(x for x in w.dm.messages.values() if x.view)
        await w.service.select(w.alice, 601, picker)
        assert "lost" in other.texts()
        await w.member_says("next")
        assert other.texts()[-1] == "next"
        with pytest.raises(TicketError):
            await w.service.select(User(3, "mallory"), 601, picker)
    run(go())


def test_a_server_moddy_left_does_not_block_the_member():
    async def go():
        w = World([ticket(channel_id=1, guild_id=404)])
        assert await w.service.open_modmails(ALICE) == []
    run(go())


# =========================================================================== #
# Transcript
# =========================================================================== #
def test_the_transcript_separates_the_exchange_from_the_notes():
    from services.ticket_transcript_service import ModmailView

    async def go():
        w = World()
        w.channel.webhooks_allowed = True
        hello = await w.member_says("hello")
        note = await w.staff_says("// careful")
        answer = await w.staff_says("hi", reply_to=w.copy_in_channel(hello).id)
        blind = await w.staff_says("yes", reply_to=note.id)
        thanks = await w.member_says("thanks", reply_to=w.copy_in_dm(answer).id)
        entries, authors = [], {}
        for m in w.channel.messages.values():
            entries.append({'i': str(m.id), 'a': m.author.id, 'c': m.content,
                            **({'p': str(m.reference.message_id), 'pr': {'c': "?"}}
                               if m.reference else {})})
            authors[m.author.id] = {'author_id': m.author.id}
        body = {'messages': entries}
        (await ModmailView.load(w.bot, ticket())).apply(body, authors)

        shown = body['messages']
        assert [e['c'] for e in shown] == ["hello", "hi", "yes", "thanks"]
        assert [e['a'] for e in shown] == [ALICE, STAFF, STAFF, ALICE]
        assert shown[1]['pr'] == {'a': ALICE, 'c': "hello"}
        assert 'p' not in shown[2] and 'pr' not in shown[2]
        assert shown[3]['p'] == str(answer.id) and shown[3]['pr'] == {'a': STAFF, 'c': "hi"}
        assert "careful" not in str(shown)
        assert [e['c'] for e in body['internal']['messages']] == ["// careful"]
        assert set(authors) == {ALICE, STAFF}
        assert authors[ALICE]['username'] == "alice" and blind and thanks
    run(go())


# =========================================================================== #
# Configuration
# =========================================================================== #
class TestConfig:
    def test_every_server_has_one_modmail_off_by_default(self):
        config = normalize_config(None)
        assert config['modmail']['id'] == MODMAIL_PANEL_ID
        assert config['modmail']['enabled'] is False and config['panels'] == []
        assert find_panel(config, MODMAIL_PANEL_ID) is config['modmail']
        assert [p['id'] for p in all_panels(config)] == [MODMAIL_PANEL_ID]

    def test_a_panel_cannot_take_its_id(self):
        config = normalize_config({'panels': [{'id': MODMAIL_PANEL_ID, 'name': "x"}]})
        assert all(p['id'] != MODMAIL_PANEL_ID for p in config['panels'])

    def test_the_module_is_enabled_by_the_modmail_alone(self):
        async def go():
            module = TicketsModule(SimpleNamespace(), GUILD)
            await module.load_config({'modmail': {'enabled': True, 'categories': [
                {'name': "A", 'discord_category_id': 1}]}})
            assert module.enabled and module.modmail_active
            await module.load_config({'modmail': {'enabled': True}})
            assert not module.modmail_active  # nothing a member could pick
        run(go())

    @pytest.mark.parametrize("enabled", [True, False])
    def test_the_screens(self, enabled):
        from modules.configs.tickets_category_config import (
            CategoryMessagesModal, CategoryOptionsModal, TicketCategoryConfigView)
        from modules.configs.tickets_config import PanelAppearanceModal, TicketsConfigView
        from modules.configs.tickets_panel_config import TicketPanelConfigView

        config = normalize_config({'modmail': {'enabled': enabled, 'categories': [
            {'id': 'c_a', 'name': "Help", 'discord_category_id': 1}]}})
        modmail = config['modmail']
        bot = SimpleNamespace(get_channel=lambda _cid: None)
        limits = {'premium': False, 'max_panels': 3, 'max_categories': 5}

        root = TicketsConfigView(bot, GUILD, 1, "en-US", [], limits, modmail=modmail)
        assert "Tickets by DM" in text_of(root)
        ids = {i.custom_id for i in TicketPanelConfigView(
            bot, GUILD, "en-US", modmail, limits).walk_children()
            if getattr(i, 'custom_id', None)}
        assert not any(":style:" in i or "pnlchan" in i for i in ids)
        assert f"moddy:tickets:pnlmenu:delete:{MODMAIL_PANEL_ID}" in ids
        # The contact message is one entry of the "..." menu, on or off.
        assert f"moddy:tickets:pnlmenu:edit:{MODMAIL_PANEL_ID}" in ids
        assert f"moddy:tickets:pnlbtn:edit:{MODMAIL_PANEL_ID}" not in ids
        assert (f"moddy:tickets:pnlbtn:toggle:{MODMAIL_PANEL_ID}" in ids) is not enabled
        TicketCategoryConfigView(bot, GUILD, "en-US", modmail, modmail['categories'][0])
        assert len(PanelAppearanceModal("en-US", modmail, None).children) == 4
        category = modmail['categories'][0]
        assert len(CategoryOptionsModal("en-US", category, None, modmail=True).children) \
            == len(CategoryOptionsModal("en-US", category, None).children) - 1
        CategoryMessagesModal("en-US", category, None, "en-US", modmail=True)


# =========================================================================== #
# Pure helpers, texts
# =========================================================================== #
def test_webhook_names_discord_accepts():
    for name in ("Discord Fan", "CLYDE", "x" * 200):
        clean = mm.webhook_name(SimpleNamespace(name="n", id=1, display_name=name))
        assert 0 < len(clean) <= 80 and not re.search("discord|clyde", clean, re.I)


def test_every_signature_is_recognised():
    user = SimpleNamespace(name="a_]b[c", id=12)
    new = mm.staff_prefix(user)
    assert new == f"{MESSAGE} [@**a_bc**](<https://discord.com/users/12>): "
    styled = mm.staff_prefix(SimpleNamespace(name="_ab_", id=12))  # would read in italic
    assert styled == f"{MESSAGE} **@\\_ab\\_**: "
    for prefix in (new, styled, f"{MESSAGE} @a_b: ", f"{MESSAGE} [@**a\\_b**](https://discord.com/users/12): "):  # and the ones posted before
        assert mm.SIGNATURE.sub("", f"{prefix}hi: there", count=1) == "hi: there"


def test_an_excerpt_cannot_break_out_of_its_link():
    out = mm.excerpt("a](https://evil) <@1> <:x:123>\n**b** " + "z" * 200)
    assert not re.search(r"[\[\]()<>\n*]", out) and len(out) <= 80


@pytest.mark.parametrize("locale", LOCALES)
def test_every_text_exists(locale):
    from utils.i18n import t
    root = Path(__file__).resolve().parent.parent
    views = (root / "utils/modmail_views.py").read_text(encoding="utf-8")
    keys = {f"modules.tickets.modmail.{k}"
            for k in re.findall(r"\{_K\}\.([a-z_.]+[a-z])[']", views)}
    service = (root / "services/modmail_service.py").read_text(encoding="utf-8")
    keys |= {f"modules.tickets.modmail.problems.{k}" for k in (
        "dm_closed", "opening_dm_closed", "not_sent", "not_sent_staff", "unsupported",
        "unsupported_staff")}
    keys |= {f"modules.tickets.modmail.{e}.{k}" for e in (
        "opened", "claim", "escalate", "move", "nudge", "close_offer") for k in ("dm_title", "dm_description")}
    keys |= {f"modules.tickets.modmail.picker.{k}_description" for k in ("confirm", "category")}
    keys |= {f"modules.tickets.modmail.conversations.{k}" for k in ("selected", "description")}
    keys |= {"modules.tickets.modmail.errors.already_open",
             "modules.tickets.modmail.errors.already_open_member",
             "actions.tickets.open_modmail.description"}
    keys |= set(re.findall(r"'(modules\.tickets\.modmail\.[a-z_.]+)'", service))
    assert len(keys) > 40
    missing = [k for k in keys if t(k, locale=locale).startswith("[")]
    assert not missing


# =========================================================================== #
# Opening and closing, through the real ticket service, action runner and views
# =========================================================================== #
class FullDB(DB):
    """The ticket rows the lifecycle writes, on top of the links."""

    async def next_ticket_number(self, _gid):
        return 12

    async def create_ticket(self, **row):
        self.tickets[row['channel_id']] = ticket(
            **{k: v for k, v in row.items() if k != 'owner_id'}, owner_id=row['owner_id'],
            claimed_by=None, escalated=False, participants=[], participant_roles=[],
            staff_thread_id=None, close_requested_by=None, close_reason=None,
            opened_at=datetime.now(timezone.utc))
        return dict(self.tickets[row['channel_id']])

    async def get_ticket_by_channel(self, cid):
        row = self.tickets.get(cid)
        return dict(row) if row else None

    async def set_ticket_status(self, cid, status, **_kw):
        self.tickets[cid]['status'] = status

    async def delete_ticket(self, cid):
        self.tickets.pop(cid, None)


def full_world(monkeypatch, *, dm_open=True):
    from unittest.mock import MagicMock
    import services.ticket_service as ts

    w = World([])
    w.alice.guild, w.alice.roles = w.guild, []
    w.alice.guild_permissions = discord.Permissions.none()
    parent = MagicMock(spec=discord.CategoryChannel)
    parent.id, parent.name = 1, "Tickets"
    w.channel.edits = []
    w.channel.deleted = False

    async def create_text_channel(**kw):
        w.created = kw
        return w.channel

    async def edit(**kw):
        w.channel.edits.append(kw)

    async def delete(**_kw):
        w.channel.deleted = True
    w.channel.edit, w.channel.delete = edit, delete
    w.guild.get_channel = {1: parent, CHANNEL: w.channel}.get
    w.guild.create_text_channel = create_text_channel
    monkeypatch.setattr(Msg, "pin", lambda self, **_k: asyncio.sleep(0), raising=False)

    w.db = w.bot.db = FullDB({})
    module = TicketsModule(w.bot, GUILD)
    run(module.load_config({'modmail': {'enabled': True, 'categories': [
        {'id': 'c_a', 'name': "Help", 'discord_category_id': 1}]}}))
    w.module = module
    w.notified = []

    async def send_dm(user, *, content, variables, source, view, locale):
        w.notified.append(content.template_id)
        if not dm_open:
            return SimpleNamespace(delivered=False, forbidden=True, message=None)
        return SimpleNamespace(delivered=True, forbidden=False,
                               message=Msg(w.dm, BOT_USER, view=view))

    async def get_module(_gid, _mid):
        return module
    w.bot.notifications = SimpleNamespace(send_dm=send_dm)
    w.bot.module_manager = SimpleNamespace(
        active_modules={GUILD: {'tickets': module}}, get_module_instance=get_module,
        is_available=lambda *_a: True)
    w.bot.tickets = service = ts.TicketService(w.bot)
    service._cache_ready = True

    async def english(_guild):
        return "en-US"

    async def fetched(_guild, uid):
        return w.alice if uid == ALICE else None

    async def quiet(*_a, **_k):
        return None
    service.ticket_locale = english
    service.ping = service.sync_permissions = service.sync_status_prefix = quiet
    service.post_ticket_log = quiet
    service.safe_overwrites = lambda *_a: {}
    monkeypatch.setattr(ts, "get_or_fetch_member", fetched)
    monkeypatch.setattr(mm, "get_or_fetch_member", fetched)
    return w


class Click:
    """The part of an interaction the modmail items use."""

    def __init__(self, w, message, locale="en-US"):
        self.client, self.user, self.message, self.locale = w.bot, w.alice, message, locale
        self.shown, self.told, self.dropped = [], [], False
        self.data, self.guild, self.guild_id = {}, None, None
        done = {'v': False}

        async def acknowledge(*_a, view=None, **_k):
            done['v'] = True
            if view is not None:
                self.shown.append(view)

        async def follow(*, view, ephemeral):
            assert ephemeral
            self.told.append(text_of(view))
        self.response = SimpleNamespace(
            is_done=lambda: done['v'], defer=acknowledge, edit_message=acknowledge)
        self.followup = SimpleNamespace(send=follow)

    async def edit_original_response(self, *, view):
        self.shown.append(view)

    async def delete_original_response(self):
        self.dropped = True


def test_from_the_first_dm_to_the_closure(monkeypatch):
    from utils.modmail_views import _on_ticket, _open
    w = full_world(monkeypatch)

    async def go():
        await w.member_says("hello, I need help")
        picker = next(x for x in w.dm.messages.values() if x.view)
        click = Click(w, picker)
        await _open(click, GUILD, "c_a")
        assert click.dropped and click.told == []
        assert w.notified == ["tickets.dm.modmail.opened"]
        card = text_of(w.dm.views()[-1])
        assert "Moddy HQ" in card and "`#12`" in card
        staff_card = text_of(w.channel.views()[0])
        assert "Modmail #12" in staff_card and "`1`" in staff_card and "`//`" in staff_card
        assert w.channel.texts() == ["hello, I need help"]
        assert w.db.tickets[CHANNEL]['source'] == SOURCE_MODMAIL

        # A second one is refused, by name, and the picker comes back.
        again = Click(w, picker)
        await _open(again, GUILD, "c_a")
        assert "Moddy HQ" in again.told[0] and not again.dropped

        # Somebody else's card does nothing.
        stranger = Click(w, picker)
        stranger.user = User(3, "mallory")
        monkeypatch.setattr("utils.modmail_views._drop_buttons", lambda _i: asyncio.sleep(0))
        await _on_ticket(stranger, 'close', CHANNEL)
        assert len(stranger.told) == 1 and w.db.tickets[CHANNEL]['status'] == 'open'

        close = Click(w, picker)
        await _on_ticket(close, 'close', CHANNEL)
        assert close.told == [] and w.channel.deleted
        assert w.notified[-1] == "tickets.dm.close"
        assert await w.service.open_modmails(ALICE) == []
    run(go())


def test_the_server_button_explains_closed_dms(monkeypatch):
    from utils.modmail_views import _start

    async def go(w):
        click = Click(w, None)
        await _start(click)
        return click
    blocked = run(go(full_world(monkeypatch, dm_open=False)))
    assert "Moddy cannot message you" in blocked.told[0]


# =========================================================================== #
# Several people in one conversation, from their DMs
# =========================================================================== #
BOB = 4


def shared_world(**over):
    """Alice's conversation, which Bob follows from his own DMs."""
    w = World([ticket(dm_participants=[BOB], **over)])
    w.bob = User(BOB, "bob")
    w.bob_dm = w.bob.dm_channel = Room(BOB)
    w.bot.get_user = {ALICE: w.alice, BOB: w.bob}.get
    return w


async def bob_says(w, content, **kw):
    message = Msg(w.bob_dm, w.bob, content, **kw)
    await w.service.on_member_message(message)
    return message


def test_everyone_in_the_conversation_reads_everyone():
    async def go():
        w = shared_world()
        await w.member_says("hello", attachments=[Upload("a.png", b"png")])
        await bob_says(w, "me too")
        await w.staff_says("hi both")
        await w.staff_says("// between us")
        assert w.channel.texts() == ["hello", "me too", "hi both", "// between us"]
        assert [m.author.display_name for m in w.channel.messages.values()][:2] == ["Alice", "Bob"]
        assert w.bob_dm.texts() == [f"{MESSAGE} [@**alice**](<https://discord.com/users/{ALICE}>): hello", "me too",
                                    f"{MESSAGE} [@**juthing_**](<https://discord.com/users/{STAFF}>): hi both"]
        assert w.dm.texts() == ["hello", f"{MESSAGE} [@**bob**](<https://discord.com/users/{BOB}>): me too",
                                f"{MESSAGE} [@**juthing_**](<https://discord.com/users/{STAFF}>): hi both"]
        assert [a.data for a in next(iter(w.bob_dm.messages.values())).attachments] == [b"png"]
    run(go())


def test_replies_edits_and_deletions_reach_every_dm():
    async def go():
        w = shared_world()
        hello = await w.member_says("hello")
        in_bob = next(iter(w.bob_dm.messages.values()))
        # Bob answers the copy he has: Alice sees a reply to her own message.
        await bob_says(w, "agreed", reply_to=in_bob.id)
        assert list(w.dm.messages.values())[-1].reference.message_id == hello.id

        hello.content = "hello!"
        await w.service.on_member_edit(hello)
        assert in_bob.content == f"{MESSAGE} [@**alice**](<https://discord.com/users/{ALICE}>): hello!"
        assert w.copy_in_channel(hello).content == "hello!"

        staff = await w.staff_says("hi")
        staff.content = "hi there"
        await w.service.on_staff_edit(staff)
        assert w.dm.texts()[-1] == w.bob_dm.texts()[-1] == f"{MESSAGE} [@**juthing_**](<https://discord.com/users/{STAFF}>): hi there"
        await w.service.on_staff_delete(CHANNEL, [staff.id])
        assert not any("hi there" in x for x in w.dm.texts() + w.bob_dm.texts())

        await w.service.on_member_delete(hello.id, ALICE)
        assert in_bob.id not in w.bob_dm.messages
        assert "hello!" not in w.channel.texts()
    run(go())


def test_one_closed_dm_does_not_cost_the_others():
    async def go():
        w = shared_world()
        w.bob_dm.closed = refused(403)
        await w.staff_says("hi")
        assert len(w.dm.texts()) == 1
        assert f"<@{BOB}>" in text_of(w.channel.views()[0])
    run(go())


def test_somebody_removed_gets_and_sends_nothing_more():
    async def go():
        w = shared_world()
        staff = await w.staff_says("hi")
        mine = await bob_says(w, "one")
        w.db.tickets[CHANNEL]['dm_participants'] = []
        staff.content = "secret"
        await w.service.on_staff_edit(staff)
        mine.content = "two"
        await w.service.on_member_edit(mine)
        await w.staff_says("more")
        assert not any(x in y for x in ("secret", "more") for y in w.bob_dm.texts())
        assert "two" not in w.channel.texts()
    run(go())


def test_an_escalation_can_leave_them_reading_only():
    async def go():
        w = shared_world(escalated=True, escalation_mute=True)
        await bob_says(w, "hey")
        await w.member_says("still me")
        assert w.channel.texts() == ["still me"]
        assert "no longer write" in text_of(w.bob_dm.views()[0])
        assert w.bob_dm.texts()[-1] == f"{MESSAGE} [@**alice**](<https://discord.com/users/{ALICE}>): still me"
    run(go())


def test_the_transcript_names_the_right_author():
    from services.ticket_transcript_service import ModmailView

    async def go():
        w = shared_world()
        await w.member_says("hello")
        await bob_says(w, "me too")
        await w.staff_says("hi")
        body = {'messages': [{'i': str(m.id), 'c': m.content, 'a': m.author.id}
                             for m in w.channel.messages.values()]}
        authors = {HOOK: {}, STAFF: {}}
        (await ModmailView.load(w.bot, ticket())).apply(body, authors)
        assert [e['a'] for e in body['messages']] == [ALICE, BOB, STAFF]
        assert set(authors) == {ALICE, BOB, STAFF}
    run(go())


def test_joining_and_leaving_by_dm(monkeypatch):
    from unittest.mock import MagicMock

    from services.ticket_service import VIA_DM
    from utils.modmail_views import _leave

    w = full_world(monkeypatch)
    row = w.db.tickets[CHANNEL] = ticket(
        claimed_by=None, escalated=False, participants=[], participant_roles=[],
        dm_participants=[], participant_info={})

    async def set_participants(_cid, *, users=None, roles=None, dm=None, info=None):
        for key, value in (('participants', users), ('participant_roles', roles),
                           ('dm_participants', dm), ('participant_info', info)):
            if value is not None:
                row[key] = value
    w.db.set_participants = set_participants
    monkeypatch.setattr("utils.modmail_views._staff_name",
                        lambda _b, user: asyncio.sleep(0, user.name))

    def person(uid, name, admin=False):
        member = MagicMock(spec=discord.Member)
        member.id, member.name, member.display_name, member.bot = uid, name, name, False
        member.mention, member.roles = f"<@{uid}>", []
        member.guild_permissions = discord.Permissions(administrator=admin)
        return member
    bob, boss = person(BOB, "bob"), person(STAFF, "boss", admin=True)
    w.guild.get_member = {ALICE: w.alice, BOB: bob}.get

    async def go():
        change = await w.bot.tickets.add_participant(w.channel, boss, bob, via=VIA_DM)
        assert row['dm_participants'] == [BOB] and change.added == [bob]
        assert row['participant_info'][str(BOB)]['by'] == STAFF
        assert row['participants'] == []  # never in the channel
        assert w.notified == ["tickets.dm.modmail.invited", "tickets.dm.modmail.joined"]
        with pytest.raises(TicketError) as again:
            await w.bot.tickets.add_participant(w.channel, boss, bob, via=VIA_DM)
        assert again.value.key.endswith("already.dm")

        click = Click(w, w.dm.messages[max(w.dm.messages)])
        click.user = bob
        monkeypatch.setattr("utils.modmail_views._drop_buttons", lambda _i: asyncio.sleep(0))

        async def send(*, view, **_k):
            click.told.append(text_of(view))
        click.followup.send = send
        await _leave(click, CHANNEL)
        assert row['dm_participants'] == [] and row['participant_info'] == {}
        assert w.notified[-1] == "tickets.dm.modmail.left" and len(click.told) == 1
        await _leave(click, CHANNEL)
        assert "no longer part" in click.told[-1]
    run(go())


def test_nobody_is_added_by_dm_when_their_dms_are_closed(monkeypatch):
    from unittest.mock import MagicMock

    w = full_world(monkeypatch, dm_open=False)
    w.db.tickets[CHANNEL] = ticket(participants=[], participant_roles=[], escalated=False)
    monkeypatch.setattr("utils.modmail_views._staff_name",
                        lambda _b, user: asyncio.sleep(0, user.name))
    bob = MagicMock(spec=discord.Member, id=BOB, mention="<@4>", bot=False, roles=[],
                    guild_permissions=discord.Permissions.none())
    boss = MagicMock(spec=discord.Member, id=STAFF, roles=[],
                     guild_permissions=discord.Permissions.all())
    with pytest.raises(TicketError) as closed:  # and set_participants is never called
        run(w.bot.tickets.add_participant(w.channel, boss, bob, via="dm"))
    assert closed.value.key.endswith("dm.closed")
