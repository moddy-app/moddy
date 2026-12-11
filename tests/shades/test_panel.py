"""The /config Shades panel: rendering and saving (state never written by it)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

import config
from minibots.ownership import MODDY_APP
from modules.configs.shades_config import ShadesConfigView
from modules.module_manager import ModuleManager
from modules.shades import ShadesModule

GUILD = 1


@pytest.fixture(autouse=True)
def switches(monkeypatch):
    monkeypatch.setattr(config, "SHADES_ENABLED", True)
    monkeypatch.setattr(config, "SHADES_GUILD_IDS", [GUILD])


class FakeDB:
    def __init__(self, modules):
        self.modules = modules

    async def get_guild(self, gid):
        return {"data": {"modules": self.modules}}

    async def update_guild_data(self, gid, path, value):
        self.modules[path.split(".", 1)[1]] = value


def _bot(modules):
    bot = SimpleNamespace(db=FakeDB(modules), module_slash_commands={},
                          resync_module_commands=AsyncMock(), get_guild=lambda gid: None,
                          get_channel=lambda cid: None)
    bot.module_manager = ModuleManager(bot, app=MODDY_APP)
    bot.module_manager.register_module(ShadesModule)
    return bot


def _interaction(bot, values=None):
    resp = MagicMock(is_done=MagicMock(side_effect=[False] + [True] * 10), defer=AsyncMock(),
                     edit_message=AsyncMock())
    inter = MagicMock(client=bot, response=resp, guild_id=GUILD, locale="fr",
                      data={"values": values or []},
                      user=SimpleNamespace(id=2, guild_permissions=SimpleNamespace(
                          manage_guild=True)))
    inter.edit_original_response = AsyncMock()
    inter.followup.send = AsyncMock()
    return inter


def _texts(view):
    out = []

    def walk(item):
        if isinstance(item, discord.ui.TextDisplay):
            out.append(item.content)
        for child in getattr(item, "children", []) or []:
            walk(child)
    for child in view.children:
        walk(child)
    return "\n".join(out)


def _custom_ids(view):
    return {item.custom_id for item in view.walk_children()
            if getattr(item, "custom_id", None)}


def test_first_visit_offers_save_and_explains_the_paused_start():
    view = ShadesConfigView(_bot({}), GUILD, 2, "fr", current_config=None)
    ids = _custom_ids(view)
    assert {"moddy:shades:config:ignored", "moddy:shades:config:blind",
            "moddy:shades:config:confidential", "moddy:shades:config:save"} <= ids
    text = _texts(view)
    assert "en test" in text and "en pause" in text
    assert "Valeur actuelle" not in text and "[" not in text  # rule 9, no missing key


def test_configured_panel_shows_manage_not_save():
    view = ShadesConfigView(_bot({}), GUILD, 2, "fr", current_config={"state": "active"})
    ids = _custom_ids(view)
    assert "moddy:shades:config:save" not in ids
    assert "moddy:config:manage:shades:open" in ids


async def test_first_save_stores_paused_and_keeps_unknown_keys():
    bot = _bot({})
    view = ShadesConfigView(bot, GUILD, 2, "fr", current_config=None)
    view.working_config["channels"]["blind"] = [5]
    await view.on_save(_interaction(bot))
    stored = bot.db.modules["shades"]
    assert stored["state"] == "paused" and stored["channels"]["blind"] == [5]


async def test_a_later_save_never_writes_the_state():
    # P2-11 validates ``triggers``: a valid entry, still kept untouched by this panel.
    trig = {"word": "quoi", "kind": "reply", "replies": ["feur"]}
    bot = _bot({"shades": {"state": "paused", "triggers": [trig]}})
    view = ShadesConfigView(bot, GUILD, 2, "fr",
                            current_config=dict(bot.db.modules["shades"]))
    # Meanwhile the state is changed from the Manage panel.
    ok, _ = await bot.module_manager.set_module_state(GUILD, "shades", "active")
    assert ok
    view.working_config["channels"]["ignored"] = [7]
    await view.on_save(_interaction(bot))
    stored = bot.db.modules["shades"]
    assert stored["state"] == "active"  # not reverted by the open panel
    assert stored["channels"]["ignored"] == [7]
    assert stored["triggers"] == [trig]  # key of another screen kept


async def test_channel_select_marks_changes():
    bot = _bot({"shades": {"state": "active"}})
    view = ShadesConfigView(bot, GUILD, 2, "fr", current_config={"state": "active"})
    inter = _interaction(bot, values=["9", "10"])
    await view.on_channels_select(inter, "confidential")
    new_view = inter.edit_original_response.await_args.kwargs["view"]
    assert new_view.has_changes
    assert new_view.working_config["channels"]["confidential"] == [9, 10]


# --------------------------------------------------------------------------- #
# P2-04: pins on its own (PLAN §6.4 bis)
# --------------------------------------------------------------------------- #

def test_the_pins_option_reads_and_writes_the_config():
    from modules.configs import shades_config as panel
    from shades.config import parse_config

    assert panel.option_value({}, "pins") == "3"                       # the default
    off = panel.apply_option({}, "pins", "off")
    assert off["pins"]["on_own"] is False and panel.option_value(off, "pins") == "off"
    five = panel.apply_option(off, "pins", "5")
    assert five["pins"] == {"on_own": True, "max_per_channel_day": 5}
    assert parse_config(five).pins.max_per_channel_day == 5
    assert panel.option_value(five, "pins") == "5"
