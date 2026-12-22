"""The forced pause (FORCED_PAUSE_BY_APP), with AltGuard paused on Moddy only.

No module is force-paused today: the fixture below sets the pause so the
mechanism stays covered.

Under Moddy the module stays registered and visible in /config, but every
instance is paused whatever the guild stored, the panel shows a notice with
every control disabled, and a verification panel Moddy posted before calls
nothing. The AltGuard mini-bot keeps running it.
See docs/sessions/2026-12-15_disable-altguard-module.md.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import modules.module_manager as mm
from minibots.ownership import MODDY_APP
from modules.altguard import AltGuardModule
from modules.module_manager import STATE_ACTIVE, is_force_paused

ALTGUARD_APP = "altguard_bot"
GATE = {"channel_id": 100, "unverified_role_id": 10, "verified_role_id": 11,
        "log_channel_id": None, "message_id": 999}


def _client(app):
    return SimpleNamespace(module_manager=SimpleNamespace(app=app),
                           get_channel=lambda cid: None, get_guild=lambda gid: None,
                           db=None)


@pytest.fixture(autouse=True)
def _paused_on_moddy(monkeypatch):
    monkeypatch.setattr(mm, "FORCED_PAUSE_BY_APP", {MODDY_APP: {"altguard"}})


def test_lifting_the_pause_resumes_the_gate_as_stored(monkeypatch):
    monkeypatch.setattr(mm, "FORCED_PAUSE_BY_APP", {})
    assert _loaded(MODDY_APP, GATE).enabled is True
    assert _loaded(MODDY_APP, {**GATE, "state": "paused"}).enabled is False


def test_force_paused_on_moddy_only():
    assert is_force_paused("altguard", MODDY_APP)
    assert not is_force_paused("altguard", ALTGUARD_APP)


def test_still_registered_on_moddy():
    manager = mm.ModuleManager.__new__(mm.ModuleManager)
    manager.registered_modules = {}
    manager.app = MODDY_APP
    manager.register_module(AltGuardModule)
    assert "altguard" in manager.registered_modules


def _loaded(app, config):
    module = AltGuardModule(_client(app), 1)
    asyncio.run(module.load_config(dict(config)))
    return module


def test_an_active_gate_runs_paused_on_moddy_without_touching_the_stored_state():
    module = _loaded(MODDY_APP, GATE)
    assert module.enabled is False
    assert module.is_force_paused
    assert module.state == STATE_ACTIVE  # what the guild stored, kept as is


def test_the_minibot_still_runs_it():
    module = _loaded(ALTGUARD_APP, GATE)
    assert module.enabled is True
    assert not module.is_force_paused


def test_a_dashboard_push_leaves_discord_alone_on_moddy():
    class Recording(AltGuardModule):
        calls = []

        async def delete_panel(self, *, persist=True):
            self.calls.append("delete_panel")

        async def refresh_panel(self):
            self.calls.append("refresh_panel")

    module = Recording(_client(MODDY_APP), 1)
    asyncio.run(module.load_config(dict(GATE)))
    recap = asyncio.run(module.on_external_config_change("updated"))
    assert module.calls == [] and recap["force_paused"] is True


def test_set_state_is_refused_on_moddy():
    manager = mm.ModuleManager.__new__(mm.ModuleManager)
    manager.registered_modules = {"altguard": AltGuardModule}
    manager.app = MODDY_APP
    manager.is_available = lambda module_id, guild_id: True
    ok, error = asyncio.run(manager.set_module_state(1, "altguard", "active"))
    assert (ok, error) == (False, "force_paused")


def test_transfer_to_moddy_is_refused():
    from services.module_transfer import ModuleTransferService
    manager = SimpleNamespace(registered_modules={"altguard": AltGuardModule}, app=MODDY_APP)
    transfer = ModuleTransferService(SimpleNamespace(db=object(), module_manager=manager))
    result = asyncio.run(transfer.transfer(1, "altguard"))
    assert (result.ok, result.error) == (False, "force_paused")


# ------------------------------------------------------------- /config panel

def _items(view):
    found = []

    def walk(item):
        found.append(item)
        for child in getattr(item, "children", []) or []:
            walk(child)
        inner = getattr(item, "item", None)
        if inner is not None:
            walk(inner)
    for child in view.children:
        walk(child)
    return found


def _config_view(app, config=GATE):
    from modules.configs.altguard_config import AltGuardConfigView
    return AltGuardConfigView(_client(app), 1, 5, "en-US", current_config=config)


def test_panel_on_moddy_shows_the_notice_and_disables_every_control():
    import discord
    view = _config_view(MODDY_APP)
    items = _items(view)
    texts = [i.content for i in items if isinstance(i, discord.ui.TextDisplay)]
    assert any("temporarily paused" in text and "moddy.app/support" in text
               for text in texts)
    selects = [i for i in items if isinstance(i, (discord.ui.ChannelSelect,
                                                  discord.ui.RoleSelect))]
    assert selects and all(s.disabled for s in selects)
    ids = [getattr(i, "custom_id", None) for i in items]
    assert "moddy:altguard:config:back" in ids
    assert not any(cid and cid.startswith("moddy:config:manage") for cid in ids)
    assert "moddy:altguard:config:save" not in ids


def test_panel_on_the_minibot_is_unchanged():
    import discord
    view = _config_view(ALTGUARD_APP)
    selects = [i for i in _items(view) if isinstance(i, (discord.ui.ChannelSelect,
                                                         discord.ui.RoleSelect))]
    assert selects and not any(s.disabled for s in selects)


def _config_interaction(custom_id, app=MODDY_APP):
    sent = {}

    class Resp:
        async def send_message(self, *a, **kw):
            sent["message"] = a[0] if a else kw

    perms = SimpleNamespace(manage_guild=True, administrator=False)
    user = SimpleNamespace(id=5, guild_permissions=perms)
    inter = SimpleNamespace(client=_client(app), guild_id=1, guild=SimpleNamespace(id=1),
                            user=user, locale="en-US", data={"custom_id": custom_id},
                            response=Resp())
    return inter, sent


def test_an_old_panel_refuses_every_change_but_back(monkeypatch):
    import modules.configs.altguard_config as cfg
    monkeypatch.setattr(cfg, "check_guild_perms", AsyncMock(return_value=True))
    view = cfg.AltGuardConfigView()  # restarted shell: no bot, controls enabled
    for cid in ("moddy:altguard:config:channel", "moddy:altguard:config:save"):
        inter, sent = _config_interaction(cid)
        assert asyncio.run(view.interaction_check(inter)) is False
        assert "temporarily paused" in sent["message"]
    inter, _ = _config_interaction("moddy:altguard:config:back")
    assert asyncio.run(view.interaction_check(inter)) is True


# ------------------------------------------------- verification panel posted

def _panel_interaction(app=MODDY_APP):
    sent = {}

    class Resp:
        async def send_message(self, *a, **kw):
            sent["response"] = kw

        async def send_modal(self, modal):
            sent["modal"] = modal

        async def defer(self, **kw):
            pass

    class Follow:
        async def send(self, *a, **kw):
            sent["followup"] = kw

    service = SimpleNamespace(create_verification_token=AsyncMock(), configured=True)
    bot = SimpleNamespace(altguard=service, db=None,
                          module_manager=SimpleNamespace(app=app))
    inter = SimpleNamespace(client=bot, guild_id=1, user=SimpleNamespace(id=2),
                            locale="en-US", response=Resp(), followup=Follow())
    return inter, sent, service


def test_verify_button_refuses_without_modal():
    from utils.altguard_views import AltGuardPanelView
    inter, sent, service = _panel_interaction()
    asyncio.run(AltGuardPanelView().on_verify(inter))
    assert "modal" not in sent and "response" in sent
    service.create_verification_token.assert_not_called()


def test_consent_submit_sends_nothing(monkeypatch):
    from utils.altguard_views import AltGuardConsentModal
    inter, sent, service = _panel_interaction()
    modal = AltGuardConsentModal(locale="en-US")
    monkeypatch.setattr(type(modal.agreement.component), "values",
                        property(lambda self: ["terms", "processing"]), raising=False)
    asyncio.run(modal.on_submit(inter))
    service.create_verification_token.assert_not_called()
    assert "followup" in sent


def test_minibot_panel_still_opens_the_modal(monkeypatch):
    import utils.altguard_views as views
    monkeypatch.setattr(views, "_already_verified", AsyncMock(return_value=False))
    inter, sent, _ = _panel_interaction(app=ALTGUARD_APP)
    asyncio.run(views.AltGuardPanelView().on_verify(inter))
    assert "modal" in sent


def test_texts_in_every_locale():
    import json
    from pathlib import Path
    root = Path(__file__).parent.parent / "locales"
    for name in ("fr", "en-US", "es-ES", "pt-BR", "de"):
        data = json.loads((root / f"{name}.json").read_text(encoding="utf-8"))
        altguard = data["modules"]["altguard"]
        assert all(altguard["config"]["force_paused"][k]
                   for k in ("title", "description", "support"))
        assert all(altguard["errors"]["suspended"][k]
                   for k in ("title", "description", "manual"))
        assert data["minibots"]["transfer"]["reasons"]["force_paused"]


# ----------------------------------------- dashboard changes refused (bot side)

class _GuildDB:
    """A guild row the dashboard writes to directly, like the real backend."""

    def __init__(self, altguard):
        self.modules = {} if altguard is None else {"altguard": altguard}
        self.writes = []

    async def get_guild(self, guild_id):
        import copy
        return {"data": {"modules": copy.deepcopy(self.modules)}}

    async def update_guild_data(self, guild_id, path, value):
        self.writes.append((path, value))
        self.modules[path.split(".", 1)[1]] = value


def _manager(db, app=MODDY_APP):
    bot = SimpleNamespace(db=db, guilds=[])
    manager = mm.ModuleManager(bot, app=app)
    bot.module_manager = manager
    manager.registered_modules = {"altguard": AltGuardModule}
    manager._sync_module_commands = AsyncMock()
    return manager


def _boot_then_dashboard_writes(stored, written, app=MODDY_APP):
    db = _GuildDB(stored)
    manager = _manager(db, app)
    asyncio.run(manager.load_guild_modules(1))   # startup load: snapshot
    if written is None:
        db.modules.pop("altguard", None)
    else:
        db.modules["altguard"] = written          # the dashboard's direct write
    result = asyncio.run(manager.reload_module(1, "altguard"))
    return db, result


def test_a_dashboard_edit_is_put_back_and_refused():
    db, result = _boot_then_dashboard_writes(GATE, {**GATE, "channel_id": 222})
    assert result == {"ok": False, "error": "force_paused", "reverted": True}
    assert db.modules["altguard"] == GATE


def test_a_dashboard_first_setup_is_refused():
    db, result = _boot_then_dashboard_writes(None, dict(GATE))
    assert result["error"] == "force_paused"
    assert db.modules["altguard"] == {}


def test_a_dashboard_deletion_is_put_back():
    db, result = _boot_then_dashboard_writes(GATE, {})
    assert result["error"] == "force_paused"
    assert db.modules["altguard"] == GATE


def test_the_minibot_config_moves_freely():
    minibot_gate = {**GATE, "app": ALTGUARD_APP}
    db, result = _boot_then_dashboard_writes(
        minibot_gate, {**minibot_gate, "channel_id": 222})
    assert db.writes == []
    assert result.get("error") != "force_paused"


def test_nothing_is_held_on_the_minibot():
    db, result = _boot_then_dashboard_writes(
        {**GATE, "app": ALTGUARD_APP}, {**GATE, "app": ALTGUARD_APP, "channel_id": 222},
        app=ALTGUARD_APP)
    assert db.writes == []


def test_a_whole_guild_reload_also_puts_it_back():
    db = _GuildDB(GATE)
    manager = _manager(db)
    asyncio.run(manager.load_guild_modules(1))
    db.modules["altguard"] = {**GATE, "channel_id": 222}
    asyncio.run(manager.unload_guild_modules(1))
    asyncio.run(manager.load_guild_modules(1))
    assert db.modules["altguard"] == GATE
