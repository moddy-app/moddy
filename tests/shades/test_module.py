"""modules/shades.py: where the module exists, its state, its config, mini-bots."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import config
import shades
from minibots.ownership import MODDY_APP
from modules.module_manager import STATE_ACTIVE, STATE_PAUSED, STATE_SIMULATION, ModuleManager
from modules.shades import ShadesModule, get_settings

TEST_GUILD = 111
OTHER_GUILD = 222


@pytest.fixture(autouse=True)
def switches(monkeypatch):
    monkeypatch.setattr(config, "SHADES_ENABLED", True)
    monkeypatch.setattr(config, "SHADES_GUILD_IDS", [TEST_GUILD])


class FakeDB:
    def __init__(self, modules=None):
        self.modules = modules if modules is not None else {}
        self.reads = 0

    async def get_guild(self, gid):
        self.reads += 1
        return {"data": {"modules": self.modules}}

    async def update_guild_data(self, gid, path, value):
        self.modules[path.split(".", 1)[1]] = value


def _manager(modules=None, app=MODDY_APP):
    bot = SimpleNamespace(db=FakeDB(modules), module_slash_commands={},
                          resync_module_commands=AsyncMock(),
                          get_guild=lambda gid: None)
    mgr = ModuleManager(bot, app=app)
    mgr.register_module(ShadesModule)
    bot.module_manager = mgr
    return mgr, bot


class TestAvailability:
    def test_both_switches_must_agree(self, monkeypatch):
        assert shades.is_available(TEST_GUILD)
        assert shades.is_available(str(TEST_GUILD))
        assert not shades.is_available(OTHER_GUILD)
        assert not shades.is_available(None)
        assert not shades.is_available("not-an-id")
        monkeypatch.setattr(config, "SHADES_ENABLED", False)
        assert not shades.is_available(TEST_GUILD)

    def test_off_by_default(self):
        import importlib
        import os
        saved = {k: os.environ.pop(k, None) for k in ("SHADES_ENABLED", "SHADES_GUILD_IDS")}
        try:
            fresh = importlib.reload(config)
            assert fresh.SHADES_ENABLED is False and fresh.SHADES_GUILD_IDS == []
        finally:
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v
            importlib.reload(config)

    def test_env_parsing(self, monkeypatch):
        import importlib
        monkeypatch.setenv("SHADES_ENABLED", "true")
        monkeypatch.setenv("SHADES_GUILD_IDS", " 1, 2,junk,,3 ")
        try:
            fresh = importlib.reload(config)
            assert fresh.SHADES_ENABLED is True and fresh.SHADES_GUILD_IDS == [1, 2, 3]
        finally:
            monkeypatch.delenv("SHADES_ENABLED")
            monkeypatch.delenv("SHADES_GUILD_IDS")
            importlib.reload(config)

    def test_listed_only_in_test_guilds(self, monkeypatch):
        mgr, _ = _manager()
        ids = lambda gid: [m["id"] for m in mgr.get_available_modules(gid)]  # noqa: E731
        assert "shades" in ids(TEST_GUILD)
        assert "shades" not in ids(OTHER_GUILD)
        assert "shades" in ids(None)  # no guild = the full registry (bot-wide counts)
        monkeypatch.setattr(config, "SHADES_ENABLED", False)
        assert "shades" not in ids(TEST_GUILD)

    def test_never_in_a_minibot(self):
        from minibots.spec import all_specs
        for spec in all_specs():
            assert "shades" not in spec.modules
            assert "modules.shades" not in spec.module_paths
        mgr, _ = _manager(app="bumpreminder")
        assert not mgr.is_available("shades", TEST_GUILD)
        assert not ShadesModule.available_in(TEST_GUILD, "bumpreminder")

    async def test_not_loaded_outside_test_guilds(self):
        stored = {"shades": {"state": "active"}}
        mgr, _ = _manager(stored)
        await mgr.load_guild_modules(OTHER_GUILD)
        assert "shades" not in mgr.active_modules[OTHER_GUILD]
        await mgr.load_guild_modules(TEST_GUILD)
        assert mgr.active_modules[TEST_GUILD]["shades"].enabled

    async def test_writes_refused_outside_test_guilds(self):
        mgr, bot = _manager({})
        ok, error = await mgr.save_module_config(OTHER_GUILD, "shades", {}, locale="fr")
        assert not ok and error == "Ce module n'est pas disponible sur ce serveur."
        assert await mgr.set_module_state(OTHER_GUILD, "shades", "active") == (
            False, "unknown_module")
        assert (await mgr.reload_module(OTHER_GUILD, "shades"))["error"] == "unavailable"
        assert bot.db.modules == {}


class TestModule:
    def test_declarations(self):
        assert ShadesModule.MODULE_ID == "shades"
        assert ShadesModule.REQUIRED_BOT_PERMISSIONS == []
        assert ShadesModule.SUPPORTS_SIMULATION is True
        assert ShadesModule.DEFAULT_ENABLED is False
        assert ShadesModule.supported_states() == [STATE_ACTIVE, STATE_SIMULATION, STATE_PAUSED]
        assert ShadesModule.MODULE_EMOJI.startswith("<:")  # a custom icon (rule 3)

    def test_discovered_by_the_manager(self):
        mgr = ModuleManager(SimpleNamespace(db=None))
        mgr.discover_modules()
        assert mgr.registered_modules.get("shades") is ShadesModule

    def test_missing_state_is_paused_not_active(self):
        assert ShadesModule.stored_state({"channels": {}}) == STATE_PAUSED
        assert ShadesModule.stored_state({"state": "active"}) == STATE_ACTIVE
        assert ShadesModule.stored_state({"state": "simulation"}) == STATE_SIMULATION
        # A typo never switches the shade on either.
        assert ShadesModule.stored_state({"state": "garbage"}) == STATE_PAUSED

    async def test_save_keeps_unknown_keys_and_first_state(self):
        mgr, bot = _manager({})
        submitted = {"state": "paused", "channels": {"ignored": ["5"]},
                     "initiative": {"enabled": True}}
        ok, error = await mgr.save_module_config(TEST_GUILD, "shades", submitted)
        assert ok, error
        stored = bot.db.modules["shades"]
        assert stored["state"] == "paused" and stored["initiative"] == {"enabled": True}
        ok, _ = await mgr.set_module_state(TEST_GUILD, "shades", "simulation")
        assert ok and bot.db.modules["shades"]["state"] == "simulation"
        assert bot.db.modules["shades"]["initiative"] == {"enabled": True}
        module = mgr.active_modules[TEST_GUILD]["shades"]
        assert module.is_simulation and module.enabled

    async def test_invalid_submission_is_refused_with_a_translated_message(self):
        mgr, bot = _manager({})
        ok, error = await mgr.save_module_config(
            TEST_GUILD, "shades", {"block_permission": "be_god"})
        assert not ok and "be_god" in error and "[" not in error
        assert bot.db.modules == {}

    async def test_channels_must_exist_in_the_guild(self):
        guild = SimpleNamespace(get_channel_or_thread=lambda cid: object() if cid == 5 else None,
                                get_role=lambda rid: None)
        module = ShadesModule(SimpleNamespace(get_guild=lambda gid: guild), TEST_GUILD)
        assert (await module.validate_config({"channels": {"blind": [5]}}))[0]
        ok, error = await module.validate_config({"channels": {"blind": [6]}})
        assert not ok and "<#6>" in error
        ok, _ = await module.validate_config({"commanders": {"roles": [9]}})
        assert not ok

    async def test_invalid_stored_config_does_not_load(self):
        module = ShadesModule(None, TEST_GUILD)
        assert await module.load_config({"state": "active", "voice": "always"}) is False
        assert not module.enabled


class TestGetSettings:
    async def test_cached_settings_without_a_database_read(self):
        mgr, bot = _manager({"shades": {"state": "active", "channels": {"blind": [7]}}})
        settings = await get_settings(bot, TEST_GUILD)
        assert settings is not None and settings.is_blind(7)
        reads = bot.db.reads
        for _ in range(5):
            await get_settings(bot, TEST_GUILD)
        assert bot.db.reads == reads  # hot path: module manager cache only

    async def test_none_when_paused_unavailable_or_unconfigured(self, monkeypatch):
        mgr, bot = _manager({"shades": {"state": "paused"}})
        assert await get_settings(bot, TEST_GUILD) is None
        mgr, bot = _manager({})
        assert await get_settings(bot, TEST_GUILD) is None
        mgr, bot = _manager({"shades": {"state": "active"}})
        assert await get_settings(bot, OTHER_GUILD) is None
        monkeypatch.setattr(config, "SHADES_ENABLED", False)
        assert await get_settings(bot, TEST_GUILD) is None

    async def test_simulation_still_yields_settings(self):
        _, bot = _manager({"shades": {"state": "simulation"}})
        assert await get_settings(bot, TEST_GUILD) is not None
