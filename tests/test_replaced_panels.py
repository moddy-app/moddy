"""A dashboard save never leaves an old panel message behind.

Real module manager and real modules, on a fake channel that keeps its messages.
"""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from modules.altguard import AltGuardModule
from modules.module_manager import ModuleManager
from modules.tickets import TicketsModule

GUILD = 1


class Channel(MagicMock):
    """A text channel holding the ids of its messages."""

    def __init__(self, cid=0, start=0, **kw):
        super().__init__(spec=discord.TextChannel, **kw)
        self.id, self.live, self.next = cid, set(), start

        async def send(**_):
            self.next += 1
            self.live.add(self.next)
            return SimpleNamespace(id=self.next)

        def partial(message_id):
            async def delete():
                if message_id not in self.live:
                    raise discord.NotFound(MagicMock(status=404, reason=""), "gone")
                self.live.discard(message_id)
            return SimpleNamespace(delete=delete)

        async def fetch(message_id):
            return partial(message_id)

        self.send, self.get_partial_message, self.fetch_message = send, partial, fetch

    def _get_child_mock(self, **kw):
        return MagicMock(**kw)


def _panel(pid="p_a", channel=100, **extra):
    return {"id": pid, "name": pid, "channel_id": channel, "enabled": True, "categories": [
        {"id": "c_" + pid[2:], "name": "General", "discord_category_id": 5}], **extra}


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setattr("modules.altguard.guild_locale", AsyncMock(return_value="en-US"))
    monkeypatch.setattr(TicketsModule, "_panel_message", AsyncMock(return_value=None))
    channels = {100: Channel(100, 1000), 200: Channel(200, 2000)}
    guild = SimpleNamespace(id=GUILD, get_channel=channels.get, channels=[], get_role=lambda i: None)
    store = {}

    async def write(_gid, path, value):
        node, keys = store, path.split(".")[1:]
        for key in keys[:-1]:
            node = node.setdefault(key, {})
        node[keys[-1]] = value

    bot = SimpleNamespace(get_guild=lambda i: guild, get_cog=lambda n: None, user=None,
                          db=SimpleNamespace(update_guild_data=write))
    manager = ModuleManager(bot)
    bot.module_manager = manager
    manager.registered_modules = {"tickets": TicketsModule, "altguard": AltGuardModule}
    manager.active_modules = {GUILD: {}}
    monkeypatch.setattr(manager, "get_module_config",
                        AsyncMock(side_effect=lambda g, m: store.get(m)))
    monkeypatch.setattr(manager, "_sync_module_commands", AsyncMock())

    def push(module_id, config):
        store[module_id] = config
        result = asyncio.run(manager.reload_module(GUILD, module_id))
        assert result["ok"], result
        return result

    return SimpleNamespace(push=push, store=store, channels=channels)


def _stored_id(world, index=0):
    return world.store["tickets"]["panels"][index]["message_id"]


def test_saving_again_replaces_the_panel(world):
    world.push("tickets", {"panels": [_panel()]})
    world.push("tickets", {"panels": [_panel(message_id=_stored_id(world), title="New")]})
    assert world.channels[100].live == {_stored_id(world)}


def test_a_removed_panel_loses_its_message(world):
    world.push("tickets", {"panels": [_panel("p_a"), _panel("p_b")]})
    assert len(world.channels[100].live) == 2
    world.push("tickets", {"panels": [_panel("p_b", message_id=_stored_id(world, 1))]})
    assert world.channels[100].live == {_stored_id(world)}


def test_a_moved_panel_leaves_nothing_in_the_old_channel(world):
    world.push("tickets", {"panels": [_panel()]})
    world.push("tickets", {"panels": [_panel(channel=200, message_id=_stored_id(world))]})
    assert world.channels[100].live == set()
    assert world.channels[200].live == {_stored_id(world)}


def test_a_moved_gate_leaves_nothing_in_the_old_channel(world, monkeypatch):
    monkeypatch.setattr("utils.altguard_views.build_verification_panel", lambda *a, **k: None)
    monkeypatch.setattr("utils.altguard_views.panel_accent", lambda bot: None)
    monkeypatch.setattr(AltGuardModule, "_schedule_invite_warm", lambda self: None)
    gate = {"channel_id": 100, "unverified_role_id": 10, "verified_role_id": 11}
    world.push("altguard", gate)
    assert len(world.channels[100].live) == 1
    world.push("altguard", {**gate, "channel_id": 200,
                            "message_id": world.store["altguard"]["message_id"]})
    assert world.channels[100].live == set()
    assert world.channels[200].live == {world.store["altguard"]["message_id"]}
