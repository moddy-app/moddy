"""Appliers with fakes: tickets taken over one by one, transcripts copied,
AutoMod rules written, nothing done twice."""

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import discord
import pytest

from core.managemigration.base import Conversion, ConversionError, GuildView, ModuleReport
from core.managemigration.converters.tickets import CONVERTERS
from services.manage_migration_appliers import applier_for
from services.manage_migration_appliers import tickets as writer

from . import indev_exports as X


class Channel:
    def __init__(self, ident, fail=False):
        self.id, self.sent, self.fail, self.mention = ident, [], fail, f"<#{ident}>"

    async def send(self, **kwargs):
        if self.fail:
            raise discord.HTTPException(SimpleNamespace(status=403, reason=""), "no")
        self.sent.append(kwargs["view"])

        async def pin(**_):
            return None
        return SimpleNamespace(pin=pin)


class Db:
    def __init__(self):
        self.tickets, self.transcripts = {}, {}

    async def get_ticket_by_channel(self, channel_id):
        return self.tickets.get(channel_id)

    async def create_ticket(self, **kw):
        number = kw.pop("number") or len(self.tickets) + 1
        self.tickets[kw["channel_id"]] = {**kw, "number": number, "status": "open",
                                          "claimed_by": None, "escalated": False}
        return self.tickets[kw["channel_id"]]

    async def set_imported_ticket_date(self, channel_id, when):
        self.tickets[channel_id]["opened_at"] = when

    async def set_ticket_claim(self, channel_id, user):
        self.tickets[channel_id]["claimed_by"] = user

    async def set_ticket_status(self, channel_id, status, actor_id=None):
        self.tickets[channel_id]["status"] = status

    async def delete_ticket(self, channel_id):
        self.tickets.pop(channel_id, None)

    async def get_guild(self, guild_id):
        return {"data": {}}

    async def has_legacy_transcript(self, guild_id, kind, manage_id):
        return manage_id in self.transcripts

    async def save_legacy_transcript(self, **kw):
        self.transcripts[kw["manage_id"]] = kw


class Client:
    def __init__(self, refused=()):
        self.refused, self.released = set(refused), []

    async def grant_tickets(self, guild_id, moddy_id, ids):
        return {"granted": [str(i) for i in ids if i not in self.refused], "failed": []}

    async def release_tickets(self, guild_id, ids):
        self.released.append(list(ids))
        return {"released": [str(i) for i in ids], "failed": []}

    async def list_transcripts(self, guild_id):
        return [{"id": 1, "kind": "ticket", "number": 3, "userId": str(X.USER), "size": 10},
                {"id": 2, "kind": "ticket", "size": 10 ** 9},
                {"id": 3, "kind": "modmail"}]

    async def get_transcript(self, guild_id, ident):
        return "<html></html>"


def world(client, channels):
    db = Db()
    manager = SimpleNamespace(
        save_module_config=None, registered_modules={},
        stored_modules=lambda data, guild_id: {})
    saved = []

    async def save(guild_id, module_id, config):
        saved.append((module_id, config))
        return True, None

    async def instance(guild_id, module_id):
        return None
    manager.save_module_config, manager.get_module_instance = save, instance
    bot = SimpleNamespace(db=db, module_manager=manager,
                          manage_migration=SimpleNamespace(client=client))

    async def fetch_member(ident):
        raise discord.NotFound(SimpleNamespace(status=404, reason=""), "gone")
    guild = SimpleNamespace(id=X.GUILD, name="S", me=SimpleNamespace(id=1),
                            get_channel=channels.get, get_member=lambda i: None,
                            fetch_member=fetch_member)
    return bot, guild, saved


def converted():
    converter = {c.key: c for c in CONVERTERS}["tickets"]
    view = GuildView(guild_id=X.GUILD, channels=X.CHANNELS, roles=X.ROLES,
                     now=datetime.now(timezone.utc))
    return converter.convert(X.TICKETS, view, ModuleReport())


def lines(report, code):
    return [line for line in report.to_dict()["missing"] if line["code"] == code]


def test_open_tickets_are_taken_over_once():
    async def scenario():
        client = Client()
        channels = {X.TICKET1: Channel(X.TICKET1), X.TICKET2: Channel(X.TICKET2)}
        bot, guild, saved = world(client, channels)
        first = converted()
        await writer.apply(bot, guild, first)
        assert saved[0][0] == "tickets" and saved[0][1]["state"] == "active"
        assert bot.db.tickets[X.TICKET1]["claimed_by"] == X.OTHER
        assert bot.db.tickets[X.TICKET2]["status"] == "closed"
        assert client.released == [[X.TICKET1, X.TICKET2]]
        assert first.report.moved["tickets_open"] == 2 and first.report.moved["transcripts"] == 1
        assert lines(first.report, "transcripts_too_large")

        await writer.apply(bot, guild, converted())
        assert len(channels[X.TICKET1].sent) == 1 and len(bot.db.transcripts) == 1

    asyncio.run(scenario())


def test_one_failing_ticket_stays_on_manage():
    async def scenario():
        client = Client()
        channels = {X.TICKET1: Channel(X.TICKET1, fail=True), X.TICKET2: Channel(X.TICKET2)}
        bot, guild, _ = world(client, channels)
        result = converted()
        await writer.apply(bot, guild, result)
        assert X.TICKET1 not in bot.db.tickets
        assert client.released == [[X.TICKET2]]
        assert lines(result.report, "ticket_left")

    asyncio.run(scenario())


def test_a_ticket_manage_does_not_grant_is_not_touched():
    async def scenario():
        client = Client(refused={X.TICKET1})
        channels = {X.TICKET1: Channel(X.TICKET1), X.TICKET2: Channel(X.TICKET2)}
        bot, guild, _ = world(client, channels)
        await writer.apply(bot, guild, converted())
        assert not channels[X.TICKET1].sent and X.TICKET1 not in bot.db.tickets

    asyncio.run(scenario())


def test_modmail_fails_rather_than_being_dropped():
    async def scenario():
        bot, guild, saved = world(Client(), {})
        with pytest.raises(ConversionError):
            await writer.apply_modmail(bot, guild, Conversion(ModuleReport(), config={}))
        assert not saved

    asyncio.run(scenario())


def test_automod_rules_are_written_and_refusals_reported():
    async def scenario():
        bot, guild, saved = world(Client(), {})

        async def apply_rules():
            return {"words": "limit", "spam": "off"}

        async def instance(guild_id, module_id):
            return SimpleNamespace(apply_rules=apply_rules)
        bot.module_manager.get_module_instance = instance
        config = {"protections": {}, "filters": {}, "antiraid": {"mass_join": {"enabled": True}}}
        result = Conversion(ModuleReport(), config=config, paused=True)
        await applier_for("antiraid")(bot, guild, result)
        assert saved[0][1]["state"] == "active"
        assert [l["params"]["protection"] for l in lines(result.report, "automod_rule_refused")] \
            == ["words"]

    asyncio.run(scenario())


def test_every_key_has_a_writer():
    for key in ("automod", "antiraid", "recruitment", "voice", "tickets", "modmail"):
        assert applier_for(key) is not None


def test_the_real_tickets_module_accepts_the_config_and_posts_the_panels_once():
    from unittest.mock import AsyncMock, MagicMock

    from modules.tickets import TicketsModule

    async def scenario():
        result = converted()
        result.rows = {}
        channels = {X.TEXT: MagicMock(spec=discord.TextChannel),
                    X.LOGS: MagicMock(spec=discord.TextChannel),
                    X.CATEGORY: MagicMock(spec=discord.CategoryChannel)}
        channels[X.TEXT].send = AsyncMock(return_value=SimpleNamespace(id=99))
        bot, guild, _ = world(Client(), channels)
        bot.get_guild = lambda ident: guild
        bot.db.update_guild_data = AsyncMock()
        module = TicketsModule(bot, X.GUILD)
        ok, error = await module.validate_config(result.config)
        assert ok, error
        await module.load_config(result.config)

        async def instance(guild_id, module_id):
            return module
        bot.module_manager.get_module_instance = instance
        bot.manage_migration.client.list_transcripts = AsyncMock(return_value=[])
        await writer.apply(bot, guild, result)
        await writer.apply(bot, guild, result)
        assert channels[X.TEXT].send.await_count == 2
        assert [p["message_id"] for p in module.panels] == [99, 99]

    asyncio.run(scenario())


def converted_by(module_name, key, data):
    from importlib import import_module

    module = import_module(f"core.managemigration.converters.{module_name}")
    view = GuildView(guild_id=X.GUILD, channels=X.CHANNELS, roles=X.ROLES,
                     assignable_roles=X.ROLES, now=datetime.now(timezone.utc))
    converter = {c.key: c for c in module.CONVERTERS}[key]
    return converter.convert(data, view, ModuleReport())


def test_live_voice_channels_are_taken_once():
    """The temporary voice service and repository are on their branch: faked."""
    from unittest.mock import AsyncMock, MagicMock

    async def scenario():
        channel = MagicMock(id=X.WAITING, members=[])
        bot, guild, saved = world(Client(), {X.WAITING: channel})
        stored = {}

        async def create(**kw):
            if kw["channel_id"] in stored:
                return None
            stored[kw["channel_id"]] = kw
            return kw
        bot.db.tv_create_channel = create
        for name in ("tv_set_access", "tv_update_channel", "tv_mark_empty", "tv_get_channel"):
            setattr(bot.db, name, AsyncMock())
        bot.temp_voice = MagicMock(settings=AsyncMock(return_value=object()),
                                   post_panel=AsyncMock(), hydrate=AsyncMock())
        result = converted_by("voice", "voice", X.VOICE)
        await applier_for("voice")(bot, guild, result)
        assert saved[0][0] == "temp_voice" and result.report.moved["voice_channels"] == 1
        bot.db.tv_set_access.assert_awaited_once_with(X.WAITING, X.OTHER, "allow")
        bot.db.tv_mark_empty.assert_awaited_once_with(X.WAITING)

        again = converted_by("voice", "voice", X.VOICE)
        await applier_for("voice")(bot, guild, again)
        assert "voice_channels" not in again.report.moved
        assert bot.temp_voice.post_panel.await_count == 1

    asyncio.run(scenario())


def test_recruitment_applications_are_imported_once():
    async def scenario():
        bot, guild, saved = world(Client(), {})
        stored = {}

        async def importer(guild_id, row):
            if row["manage_id"] in stored:
                return None
            stored[row["manage_id"]] = row
            return {**row, "id": row["manage_id"]}
        bot.db.import_recruitment_application = importer
        for _ in range(2):
            result = converted_by("recruitment", "recruitment", X.RECRUITMENT)
            result.paused = True  # nothing is posted while paused
            await applier_for("recruitment")(bot, guild, result)
            assert result.report.moved["recruitment_applications"] == 2
        assert len(stored) == 2 and saved[0][1]["state"] == "paused"

    asyncio.run(scenario())


def test_tickets_without_a_discord_category_get_one():
    from types import SimpleNamespace as NS

    def conversion():
        report = ModuleReport()
        report.miss("ticket_category_no_destination", category="Aide")
        return Conversion(report, config={"panels": [{
            "id": "p_manage", "enabled": True,
            "categories": [{"id": "c_mg0", "enabled": True, "discord_category_id": None}]}]})

    async def scenario():
        made = []

        async def create(name, overwrites, reason):
            assert overwrites["everyone"].view_channel is False
            made.append(NS(id=77, name=name))
            return made[-1]
        guild = NS(categories=made, create_category=create, default_role="everyone", me="me")
        for _ in range(2):  # a second run finds the same one
            result = conversion()
            await writer._ensure_destination(guild, result)
            category = result.config["panels"][0]["categories"][0]
            assert category["discord_category_id"] == 77 and len(made) == 1
            assert [m["code"] for m in result.report.missing] == ["ticket_category_created"]

        async def refused(*args, **kwargs):
            raise discord.Forbidden(NS(status=403, reason=""), "no")
        with pytest.raises(ConversionError):
            await writer._ensure_destination(
                NS(categories=[], create_category=refused, default_role="e", me="m"), conversion())
        # Refused before any ticket moved: none is reported as taken over.
        failed = conversion()
        failed.report.count("tickets_open", 2)
        with pytest.raises(ConversionError):
            await writer.apply(None, NS(categories=[], create_category=refused,
                                        default_role="e", me="m"), failed)
        assert "tickets_open" not in failed.report.moved
    asyncio.run(scenario())


def test_tickets_without_any_panel_left_are_paused():
    data = {**X.TICKETS, "panels": {}}
    converter = {c.key: c for c in CONVERTERS}["tickets"]
    view = GuildView(guild_id=X.GUILD, channels=X.CHANNELS, roles=X.ROLES)
    assert converter.convert(data, view, ModuleReport()).paused


def test_open_modmail_conversations_are_taken_over():
    """Its category is read from ``modmail``, not from the panels."""
    from modules.tickets import TicketsModule
    category = 100000000000000777

    async def scenario():
        client = Client()
        channels = {X.TICKET1: Channel(X.TICKET1), X.TICKET2: Channel(X.TICKET2)}
        bot, guild, saved = world(client, channels)
        bot.module_manager.registered_modules = {"tickets": TicketsModule}
        view = GuildView(guild_id=X.GUILD, channels={**X.CHANNELS, category: "category"},
                         roles=X.ROLES)
        data = {"config": {"enabled": True, "categoryId": str(category)}, "open": [
            {"id": "a", "number": 4, "channelId": str(X.TICKET1), "userId": str(X.USER),
             "status": "open", "notes": [{"text": "n"}]},
            {"id": "b", "number": 5, "channelId": str(X.TICKET2), "userId": str(X.OTHER),
             "status": "closed"}]}
        result = {c.key: c for c in CONVERTERS}["modmail"].convert(data, view, ModuleReport())
        await writer.apply_modmail(bot, guild, result)
        assert not lines(result.report, "ticket_left")
        assert result.report.moved["modmail_open"] == 2
        assert bot.db.tickets[X.TICKET1]["source"] == "modmail"
        assert bot.db.tickets[X.TICKET1]["owner_id"] == X.USER
        assert len(channels[X.TICKET1].sent) == 2  # the control message, then the notes
        assert client.released == [[X.TICKET1, X.TICKET2]]
        assert saved[0][1]["modmail"]["enabled"] is True

    asyncio.run(scenario())
