"""Manage lets Moddy write in the channels of the modules it takes over."""

from types import SimpleNamespace

import discord
import pytest

from core.managemigration.base import Conversion, ModuleReport
from modules.logs import LogsModule
from services import manage_migration_service as service_module
from services.manage_client import ManageUnreachable

from .service_fakes import GUILD, build

LOGS, OPEN = 11, 12


class Channel:
    def __init__(self, channel_id, allowed):
        self.id, self.allowed = channel_id, allowed

    def permissions_for(self, _member):
        return discord.Permissions.all() if self.allowed else discord.Permissions.none()


@pytest.fixture
def setup(monkeypatch):
    service, bot, client = build(monkeypatch)
    monkeypatch.setattr(service_module, "GRANT_PAUSE", 0)
    channels = {LOGS: Channel(LOGS, False), OPEN: Channel(OPEN, True)}
    bot.guild.me = SimpleNamespace(id=99)
    bot.guild.get_channel = channels.get
    bot.module_manager.registered_modules["logs"] = LogsModule
    calls = []

    async def grant(guild_id, moddy_id, ids):
        calls.append((guild_id, moddy_id, list(ids)))
        channels[LOGS].allowed = True
        return {"granted": [str(i) for i in ids], "failed": []}

    client.grant_channels = grant
    conversion = Conversion(report=ModuleReport(), config={"categories": {
        "members": {"channel_ids": [LOGS]}, "messages": {"channel_ids": [OPEN]}}})
    return service, bot, client, channels, calls, conversion


async def test_only_closed_channels_are_asked(setup):
    service, bot, _, channels, calls, conversion = setup
    await service._open_channels(bot.guild, "logs", conversion)
    assert calls == [(GUILD, 99, [LOGS])]
    assert channels[LOGS].allowed
    await service._open_channels(bot.guild, "logs", conversion)
    assert len(calls) == 1  # nothing left to open


async def test_social_channels_are_asked_too(setup):
    service, bot, _, _, calls, _ = setup
    conversion = Conversion(report=ModuleReport(),
                            rows={"subscriptions": [{"channel_id": LOGS}]})
    await service._open_channels(bot.guild, "social_notifications", conversion)
    assert calls == [(GUILD, 99, [LOGS])]


async def test_manage_not_answering_never_stops_the_module(setup):
    service, bot, client, _, _, conversion = setup

    async def down(*_):
        raise ManageUnreachable("timeout")

    client.grant_channels = down
    await service._open_channels(bot.guild, "logs", conversion)
