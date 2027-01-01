"""Mini-bots core: ownership, the shared module manager, the runtime, the
transfer to Moddy, the Redis contract, staff/i18n wiring and the RAM budget.

Pure Python: no gateway, no database, no Redis (fakes below).
See docs/features/MINIBOTS.md.
"""

import asyncio
import json
import pathlib
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from minibots import ownership, spec as spec_mod, status as mstatus
from minibots.ownership import APP_KEY, MODDY_APP, can_claim, config_app, stamp
from minibots.spec import MiniBotSpec
from modules.module_manager import (
    EXTERNAL_DELETED, EXTERNAL_UPDATED, ModuleBase, ModuleManager, STATUS_EXTERNAL,
    STATUS_NOT_CONFIGURED,
)

ROOT = pathlib.Path(__file__).resolve().parent.parent
LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")
GUILD = 111111111111111111


# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #

class PanelModule(ModuleBase):
    """A module with a Discord side (a panel), like tickets / AltGuard."""
    MODULE_ID = "panel"
    MODULE_NAME = "Panel"
    events: list = []

    async def load_config(self, config_data):
        self.config = config_data
        self.enabled = bool(config_data.get("channel"))
        return True

    async def validate_config(self, config_data):
        assert APP_KEY not in config_data  # ownership is never validated
        return True, None

    def get_default_config(self):
        return {}

    async def on_external_config_change(self, action):
        PanelModule.events.append((self.bot.app_tag, action))
        return {"panel": "deleted" if action == EXTERNAL_DELETED else "posted"}


class DefaultModule(PanelModule):
    MODULE_ID = "defaulted"
    DEFAULT_ENABLED = True

    def get_default_config(self):
        return {"channel": 1}


class FakeDB:
    def __init__(self, modules=None, apps=()):
        self.modules = modules if modules is not None else {}
        self.apps = set(apps)

    async def get_guild(self, gid):
        return {"data": {"modules": self.modules}, "attributes": {}}

    async def update_guild_data(self, gid, path, value):
        self.modules[path.split(".", 1)[1]] = value

    async def apps_in_guild(self, gid):
        return set(self.apps)

    async def set_module_app(self, gid, module_id, expected, new):
        config = self.modules.get(module_id)
        if not isinstance(config, dict) or config_app(config) != expected:
            return False
        self.modules[module_id] = stamp(config, new)
        return True


def make_manager(db, app=MODDY_APP):
    bot = SimpleNamespace(db=db, module_slash_commands={}, app_tag=app,
                          resync_module_commands=AsyncMock())
    manager = ModuleManager(bot, app=app)
    manager.register_module(PanelModule)
    manager.register_module(DefaultModule)
    bot.module_manager = manager
    PanelModule.events = []
    return manager, bot


# --------------------------------------------------------------------------- #
# ownership
# --------------------------------------------------------------------------- #

class TestOwnership:
    def test_absent_key_is_moddy(self):
        assert config_app({"channel": 1}) == MODDY_APP
        assert config_app(None) == MODDY_APP
        assert config_app({APP_KEY: ""}) == MODDY_APP

    def test_stamp_keeps_moddy_shape_unchanged(self):
        assert stamp({"a": 1, APP_KEY: "bump"}, MODDY_APP) == {"a": 1}
        assert stamp({"a": 1}, "bump") == {"a": 1, APP_KEY: "bump"}

    def test_empty_config_belongs_to_nobody(self):
        assert not ownership.is_foreign({}, MODDY_APP)
        assert ownership.is_foreign({APP_KEY: "bump", "x": 1}, MODDY_APP)

    @pytest.mark.parametrize("config, present, default, expected", [
        ({APP_KEY: "bump", "x": 1}, {"bump"}, False, True),     # its own
        ({}, {"moddy"}, False, True),                           # empty
        ({}, {"moddy"}, True, False),                           # Moddy runs defaults
        ({}, set(), True, True),                                # Moddy absent
        ({"x": 1}, {"moddy"}, False, False),                    # Moddy's, Moddy here
        ({"x": 1}, set(), False, True),                         # Moddy's, Moddy gone
    ])
    def test_can_claim(self, config, present, default, expected):
        assert can_claim(config, "bump", present, moddy_default_enabled=default) is expected


# --------------------------------------------------------------------------- #
# spec registry
# --------------------------------------------------------------------------- #

class TestSpec:
    def test_rejects_moddy_id_and_bad_intents(self):
        with pytest.raises(ValueError):
            MiniBotSpec(id="moddy", name="x", token_env="X", modules=("a",))
        with pytest.raises(ValueError):
            MiniBotSpec(id="bump", name="x", token_env="X", modules=("a",),
                        intents=frozenset({"members"}))
        with pytest.raises(ValueError):
            MiniBotSpec(id="bump", name="x", token_env="X", modules=("a",),
                        intents=frozenset({"presences"}))
        with pytest.raises(ValueError):
            MiniBotSpec(id="bump", name="x", token_env="X", modules=("a",),
                        extra_permissions=("administrator",))
        with pytest.raises(ValueError):
            MiniBotSpec(id="bump", name="x", token_env="X", modules=("a",),
                        web_surfaces=frozenset({"dashboard"}))

    def test_only_functional_web_surfaces(self):
        assert spec_mod.WEB_SURFACES == {"altguard_verification", "ticket_transcripts"}

    def test_display_name(self):
        spec_mod._register_for_tests(
            MiniBotSpec(id="bump", name="Bump Reminder", token_env="X", modules=("bump_reminder",)))
        try:
            assert spec_mod.app_display_name("bump") == "Bump Reminder"
            assert spec_mod.app_display_name("moddy") == "Moddy"
            assert spec_mod.enabled_specs("other") == ()
        finally:
            spec_mod._register_for_tests(*spec_mod.SPECS)


# --------------------------------------------------------------------------- #
# ModuleManager with an owning app
# --------------------------------------------------------------------------- #

class TestManagerOwnership:
    async def test_moddy_skips_foreign_config(self):
        db = FakeDB({"panel": {"channel": 1, APP_KEY: "bump"}})
        manager, _ = make_manager(db)
        await manager.load_guild_modules(GUILD)
        assert "panel" not in manager.active_modules[GUILD]

    async def test_minibot_loads_its_own(self):
        db = FakeDB({"panel": {"channel": 1, APP_KEY: "bump"}})
        manager, _ = make_manager(db, app="bump")
        await manager.load_guild_modules(GUILD)
        assert manager.active_modules[GUILD]["panel"].enabled

    async def test_foreign_config_blocks_moddy_defaults(self):
        db = FakeDB({"defaulted": {"channel": 1, APP_KEY: "bump"}})
        manager, _ = make_manager(db)
        await manager.load_guild_modules(GUILD)
        assert "defaulted" not in manager.active_modules[GUILD]

    async def test_minibot_defaults_gated_by_moddy_presence(self):
        from minibots.client import MiniBotClient  # noqa: F401 — import must be cheap
        db = FakeDB({}, apps={"moddy", "bump"})
        manager, _ = make_manager(db, app="bump")

        async def gate(guild_id, module_class):
            return can_claim(None, "bump", await db.apps_in_guild(guild_id),
                             moddy_default_enabled=module_class.DEFAULT_ENABLED)
        manager.default_gate = gate
        await manager.load_guild_modules(GUILD)
        assert "defaulted" not in manager.active_modules[GUILD]
        db.apps = {"bump"}
        await manager.unload_guild_modules(GUILD)
        await manager.load_guild_modules(GUILD)
        assert "defaulted" in manager.active_modules[GUILD]

    async def test_statuses_and_foreign_listing(self):
        db = FakeDB({"panel": {"channel": 1, APP_KEY: "bump"}})
        manager, _ = make_manager(db)
        statuses = await manager.get_module_statuses(GUILD)
        assert statuses["panel"] == STATUS_EXTERNAL
        assert await manager.get_foreign_modules(GUILD) == {"panel": "bump"}
        assert await manager.get_module_state(GUILD, "panel") == STATUS_EXTERNAL

    async def test_dashboard_push_on_foreign_is_refused(self):
        db = FakeDB({"panel": {"channel": 1, APP_KEY: "bump"}})
        manager, _ = make_manager(db)
        result = await manager.reload_module(GUILD, "panel")
        assert result == {"ok": False, "error": "foreign_app", "app": "bump"}
        assert PanelModule.events == []  # never touched the mini-bot's panel

    async def test_save_refused_on_foreign_and_keeps_owner(self, monkeypatch):
        db = FakeDB({"panel": {"channel": 1, APP_KEY: "bump"}})
        manager, _ = make_manager(db)
        monkeypatch.setattr(manager, "_blocked_as_new_module", AsyncMock(return_value=None))
        import utils.guild_language as gl
        monkeypatch.setattr(gl, "guild_locale", AsyncMock(return_value="en-US"))
        ok, error = await manager.save_module_config(GUILD, "panel", {"channel": 2})
        assert not ok and "Moddy" in error
        assert db.modules["panel"] == {"channel": 1, APP_KEY: "bump"}

        # The mini-bot saving its own config keeps its stamp.
        mini, _ = make_manager(db, app="bump")
        monkeypatch.setattr(mini, "_blocked_as_new_module", AsyncMock(return_value=None))
        ok, _ = await mini.save_module_config(GUILD, "panel", {"channel": 3, APP_KEY: "evil"})
        assert ok and db.modules["panel"] == {"channel": 3, APP_KEY: "bump"}

    async def test_moddy_save_never_writes_an_app_key(self, monkeypatch):
        db = FakeDB({})
        manager, _ = make_manager(db)
        monkeypatch.setattr(manager, "_blocked_as_new_module", AsyncMock(return_value=None))
        ok, _ = await manager.save_module_config(GUILD, "panel", {"channel": 1})
        assert ok and db.modules["panel"] == {"channel": 1}

    async def test_delete_and_state_refused_on_foreign(self):
        db = FakeDB({"panel": {"channel": 1, APP_KEY: "bump"}})
        manager, _ = make_manager(db)
        assert await manager.delete_module_config(GUILD, "panel") is False
        assert await manager.set_module_state(GUILD, "panel", "paused") == (False, "foreign_app")

    async def test_release_then_adopt(self):
        db = FakeDB({"panel": {"channel": 1, APP_KEY: "bump"}})
        mini, _ = make_manager(db, app="bump")
        moddy, _ = make_manager(db)
        await mini.load_guild_modules(GUILD)

        recap = await mini.release_module(GUILD, "panel", MODDY_APP)
        assert recap["released"] and recap["panel"] == "deleted"
        assert "panel" not in mini.active_modules[GUILD]
        # A lazy reload right after the release does not restart it.
        await mini.load_guild_modules(GUILD)
        assert "panel" not in mini.active_modules[GUILD]

        assert await db.set_module_app(GUILD, "panel", "bump", MODDY_APP)
        recap = await moddy.adopt_module(GUILD, "panel", "bump")
        assert recap["ok"] and recap["panel"] == "posted"
        assert db.modules["panel"] == {"channel": 1}
        assert PanelModule.events == [("bump", EXTERNAL_DELETED), (MODDY_APP, EXTERNAL_UPDATED)]


# --------------------------------------------------------------------------- #
# Transfer service
# --------------------------------------------------------------------------- #

class FakeRedis:
    def __init__(self, listeners=0, ack=None):
        self.listeners = listeners
        self.ack = ack
        self.published = []
        self.keys = {}

    async def publish(self, channel, message):
        self.published.append((channel, json.loads(message)))
        return self.listeners

    async def blpop(self, key, timeout=0):
        return (key, json.dumps(self.ack)) if self.ack is not None else None

    async def set(self, key, value, nx=False, ex=None):
        if nx and key in self.keys:
            return None
        self.keys[key] = value
        return True

    async def delete(self, *keys):
        for key in keys:
            self.keys.pop(key, None)


class TestTransfer:
    def _service(self, db, redis=None):
        from services.module_transfer import ModuleTransferService
        manager, bot = make_manager(db)
        bot.redis = redis
        bot.tech_logger = SimpleNamespace(log_module_transfer=AsyncMock())
        bot.stats = SimpleNamespace(incr=lambda *a, **k: bot.__dict__.setdefault("counted", []).append(k))
        bot.module_transfer = ModuleTransferService(bot)
        return bot.module_transfer, bot

    async def test_acked_release(self):
        db = FakeDB({"panel": {"channel": 1, APP_KEY: "bump"}})
        redis = FakeRedis(listeners=1, ack={"ok": True, "released": True})
        service, bot = self._service(db, redis)
        result = await service.transfer(GUILD, "panel", actor_id=5)
        assert result.ok and result.release == "acked" and result.from_app == "bump"
        assert db.modules["panel"] == {"channel": 1}
        sent = redis.published[0][1]
        assert sent["type"] == mstatus.CTRL_RELEASE and sent["app"] == "bump"
        # Moddy re-posted its own panel; the mini-bot cleaned up its own.
        assert PanelModule.events == [(MODDY_APP, EXTERNAL_UPDATED)]
        bot.tech_logger.log_module_transfer.assert_awaited()
        assert bot.counted[0]["dims"]["via"] == "config"
        assert not redis.keys  # lock released

    async def test_fallback_when_runtime_silent(self):
        db = FakeDB({"panel": {"channel": 1, APP_KEY: "bump"}})
        service, _ = self._service(db, FakeRedis(listeners=0))
        result = await service.transfer(GUILD, "panel")
        assert result.ok and result.release == "fallback"
        # Moddy took the old panel down itself, then posted its own.
        assert PanelModule.events == [(MODDY_APP, EXTERNAL_DELETED), (MODDY_APP, EXTERNAL_UPDATED)]

    async def test_second_click_is_harmless(self):
        db = FakeDB({"panel": {"channel": 1, APP_KEY: "bump"}})
        service, _ = self._service(db, FakeRedis(listeners=0))
        assert (await service.transfer(GUILD, "panel")).ok
        again = await service.transfer(GUILD, "panel")
        assert not again.ok and again.error == "already_owned"
        assert await service.transfer_app(GUILD, "bump") == []

    async def test_lock_blocks_concurrent_transfer(self):
        db = FakeDB({"panel": {"channel": 1, APP_KEY: "bump"}})
        redis = FakeRedis(listeners=0)
        redis.keys[mstatus.transfer_lock_key(GUILD, "panel")] = "1"
        service, _ = self._service(db, redis)
        result = await service.transfer(GUILD, "panel")
        assert not result.ok and result.error == "in_progress"

    async def test_transfer_app_moves_only_that_app(self):
        db = FakeDB({"panel": {"channel": 1, APP_KEY: "bump"},
                     "defaulted": {"channel": 1, APP_KEY: "other"}})
        service, _ = self._service(db)
        results = await service.transfer_app(GUILD, "bump", via="dm")
        assert [r.module_id for r in results] == ["panel"]
        assert db.modules["defaulted"][APP_KEY] == "other"


# --------------------------------------------------------------------------- #
# Transfer UI
# --------------------------------------------------------------------------- #

class TestTransferUI:
    def test_button_round_trips(self):
        from utils.minibot_transfer import TransferToModdyButton
        button = TransferToModdyButton(GUILD, "bump_reminder")
        cid = button.item.custom_id
        match = TransferToModdyButton.__discord_ui_compiled_template__.fullmatch(cid)
        assert match and int(match["guild"]) == GUILD and match["app"] == "bump_reminder"
        assert len(cid) <= 100

    def test_group_by_app(self):
        from utils.minibot_transfer import group_by_app
        assert group_by_app({"b": "x", "a": "x", "c": "y"}) == {"x": ["a", "b"], "y": ["c"]}

    async def test_no_offer_without_foreign_modules(self):
        from utils.minibot_transfer import offer_transfer
        bot = SimpleNamespace(module_transfer=SimpleNamespace(transferable=AsyncMock(return_value={})),
                              notifications=SimpleNamespace(send_dm=AsyncMock()))
        guild = SimpleNamespace(id=GUILD, name="S")
        assert await offer_transfer(bot, guild) == 0
        bot.notifications.send_dm.assert_not_awaited()

    async def test_one_offer_per_app(self, monkeypatch):
        import utils.minibot_transfer as mt
        import utils.guild_language as gl
        import utils.install_welcome as iw
        monkeypatch.setattr(gl, "guild_locale", AsyncMock(return_value="fr"))
        monkeypatch.setattr(iw, "resolve_installer",
                            AsyncMock(return_value=SimpleNamespace(id=1, bot=False)))
        send = AsyncMock(return_value=SimpleNamespace(delivered=True))
        bot = SimpleNamespace(
            module_transfer=SimpleNamespace(transferable=AsyncMock(
                return_value={"a": "bump", "b": "bump", "c": "music"})),
            notifications=SimpleNamespace(send_dm=send),
            module_manager=SimpleNamespace(registered_modules={}),
        )
        assert await mt.offer_transfer(bot, SimpleNamespace(id=GUILD, name="S")) == 2
        variables = [call.kwargs["variables"]["modules"] for call in send.await_args_list]
        assert variables == ["`a`, `b`", "`c`"]
        content = send.await_args_list[0].kwargs["content"]
        assert "{app}" in content.title and "{modules}" in content.body  # stored as template

    async def test_click_refused_without_manage_server(self, monkeypatch):
        import utils.minibot_transfer as mt
        sent = AsyncMock()
        interaction = SimpleNamespace(
            guild_id=None, permissions=None, user=SimpleNamespace(id=9),
            client=SimpleNamespace(get_guild=lambda gid: None, module_transfer=None),
            response=SimpleNamespace(send_message=sent, defer=AsyncMock()),
            locale="en-US",
        )
        monkeypatch.setattr(mt.i18n, "get_user_locale", lambda i: "en-US")
        await mt.TransferToModdyButton(GUILD, "bump").callback(interaction)
        sent.assert_awaited_once()
        interaction.response.defer.assert_not_awaited()


# --------------------------------------------------------------------------- #
# Runtime + client
# --------------------------------------------------------------------------- #

SPEC = MiniBotSpec(id="bump", name="Bump Reminder", token_env="MINIBOT_TEST_TOKEN",
                   modules=("panel",), intents=frozenset({"guild_messages"}))


class TestClient:
    def test_lean_cache(self):
        from minibots.client import MiniBotClient
        resources = SimpleNamespace(db=None, redis=None, tech_logger=None)
        client = MiniBotClient(SPEC, resources)
        assert client.intents.guilds and client.intents.guild_messages
        assert not client.intents.members and not client.intents.presences
        assert not client.intents.message_content  # mentions carry their content anyway
        assert client.command_prefix not in ("", "!", "d.")
        assert client._connection.max_messages is None
        assert client._connection.member_cache_flags.value == 0
        assert client._connection._chunk_guilds is False
        assert client.module_manager.app == "bump"

    def test_members_intent_is_an_altguard_only_exception(self):
        """``members`` is refused to every mini-bot except AltGuard."""
        assert spec_mod.INTENT_EXCEPTIONS == {"members": frozenset({"altguard_bot"})}
        assert "members" not in spec_mod.ALLOWED_INTENTS
        MiniBotSpec(id="altguard_bot", name="AltGuard", token_env="X", modules=("altguard",),
                    intents=frozenset({"members"}))
        for app in ("bump_reminder_bot", "tickets_bot"):
            with pytest.raises(ValueError):
                MiniBotSpec(id=app, name="x", token_env="X", modules=("a",),
                            intents=frozenset({"members"}))


class TestRuntime:
    async def test_no_token_never_connects(self, monkeypatch):
        from minibots.runtime import MiniBotRuntime
        monkeypatch.delenv("MINIBOT_TEST_TOKEN", raising=False)
        runtime = MiniBotRuntime((SPEC,), SimpleNamespace(redis=None, tech_logger=None, version=None))
        await runtime.start()
        assert runtime.apps["bump"].state == mstatus.STATE_NO_TOKEN
        assert runtime.client_for("bump") is None
        await runtime.stop()

    async def test_empty_runtime_starts_and_stops(self):
        from minibots.runtime import MiniBotRuntime
        runtime = MiniBotRuntime((), SimpleNamespace(redis=None, tech_logger=None, version=None))
        await runtime.start()
        await runtime.stop()

    async def test_release_acks_through_redis(self):
        from minibots.runtime import MiniBotRuntime
        pushed = {}

        class R:
            async def rpush(self, key, value):
                pushed[key] = json.loads(value)

            async def expire(self, key, ttl):
                pass

        db = FakeDB({"panel": {"channel": 1, APP_KEY: "bump"}})
        manager, bot = make_manager(db, app="bump")
        import contextlib
        client = SimpleNamespace(app_id="bump", module_manager=manager, is_ready=lambda: True,
                                 emoji_context=contextlib.nullcontext)
        runtime = MiniBotRuntime((SPEC,), SimpleNamespace(redis=R(), tech_logger=None, version=None))
        runtime.apps["bump"].client = client
        await runtime.handle_control({"type": "release", "request_id": "r1", "guild_id": str(GUILD),
                                      "module_id": "panel", "app": "bump", "to_app": "moddy"})
        assert pushed[mstatus.ack_key("r1")]["released"] is True

    async def test_release_without_ready_client_does_not_ack(self):
        from minibots.runtime import MiniBotRuntime
        runtime = MiniBotRuntime((SPEC,), SimpleNamespace(redis=None, tech_logger=None, version=None))
        runtime.apps["bump"].client = SimpleNamespace(is_ready=lambda: False)
        await runtime.handle_control({"type": "release", "request_id": "r", "guild_id": "1",
                                      "module_id": "panel", "app": "bump"})  # no redis touched

    async def test_crash_is_supervised(self, monkeypatch):
        import minibots.runtime as rt
        monkeypatch.setenv("MINIBOT_TEST_TOKEN", "x")
        monkeypatch.setattr(rt, "BACKOFF_START", 0)
        starts = []

        class Boom:
            app_id = "bump"

            async def start(self, token):
                starts.append(token)
                if len(starts) == 1:
                    raise RuntimeError("gateway gone")
                await asyncio.sleep(3600)

            def is_closed(self):
                return True

            async def close(self):
                pass

        runtime = rt.MiniBotRuntime((SPEC,), SimpleNamespace(redis=None, tech_logger=None, version=None),
                                    client_factory=lambda *a: Boom())
        await runtime.start()
        for _ in range(50):
            if len(starts) >= 2:
                break
            await asyncio.sleep(0.01)
        assert len(starts) == 2 and runtime.apps["bump"].restarts == 1
        await runtime.stop()


# --------------------------------------------------------------------------- #
# Redis contract
# --------------------------------------------------------------------------- #

class TestStatusContract:
    def test_app_status_round_trip_and_staleness(self):
        status = mstatus.AppStatus(app="bump", state=mstatus.STATE_READY, guilds=3, updated_at=100)
        back = mstatus.AppStatus.from_json(status.to_json())
        assert back == status
        assert back.effective_state(now=150) == mstatus.STATE_READY
        assert back.effective_state(now=100 + mstatus.STALE_AFTER + 1) == mstatus.STATE_SILENT

    def test_control_messages(self):
        raw = mstatus.control_message(mstatus.CTRL_RESTART, app="bump")
        assert mstatus.parse_control(raw) == {"type": "restart", "app": "bump"}
        assert mstatus.parse_control("nope") is None
        assert mstatus.parse_control(json.dumps({"type": "drop_table"})) is None
        with pytest.raises(ValueError):
            mstatus.control_message("leave_guild")

    def test_namespace_is_not_backend_owned(self):
        for key in (mstatus.STATUS_KEY, mstatus.APPS_KEY, mstatus.CONTROL_CHANNEL,
                    mstatus.ack_key("x"), mstatus.transfer_lock_key(1, "m")):
            assert key.startswith("minibots:")


# --------------------------------------------------------------------------- #
# RAM budget: the mini-bots process never pulls Moddy's heavy code
# --------------------------------------------------------------------------- #

def test_minibots_process_imports_stay_light():
    code = (
        "import sys, os; os.environ['MODDY_SERVICE']='minibots';"
        "import minibots.main, minibots.runtime, minibots.client, minibots.resources;"
        "import minibots.builtin, minibots.staff as ms, minibots.queries, minibots.emojis;"
        "import cogs.config, notifications.service, utils.notification_views, staff.framework.cog;"
        "[__import__(p) for p in ms.MINIBOT_STAFF_COMMANDS];"
        "import utils.tech_logger, db.base, modules.module_manager;"
        "heavy=[m for m in ('bot','onnxruntime','PIL','c2pa','numpy','openai',"
        "'fastapi','uvicorn','cogs.automod','cogs.tickets') if m in sys.modules];"
        "print('HEAVY=' + ','.join(heavy))"
    )
    env = {k: v for k, v in __import__("os").environ.items() if k != "DISCORD_TOKEN"}
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True,
                         text=True, env=env, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip().splitlines()[-1] == "HEAVY="


# --------------------------------------------------------------------------- #
# i18n + wiring
# --------------------------------------------------------------------------- #

def _get(d, path):
    for part in path.split("."):
        d = d[part]
    return d


@pytest.mark.parametrize("locale", LOCALES)
def test_i18n_complete(locale):
    data = json.loads((ROOT / "locales" / f"{locale}.json").read_text(encoding="utf-8"))
    reference = json.loads((ROOT / "locales" / "en-US.json").read_text(encoding="utf-8"))

    def leaves(d, prefix=""):
        for k, v in d.items():
            if isinstance(v, dict):
                yield from leaves(v, f"{prefix}{k}.")
            else:
                yield f"{prefix}{k}"

    for root in ("minibots", "staff.dev.minibots", "staff.dev.minibot"):
        for key in leaves(_get(reference, root), root + "."):
            assert isinstance(_get(data, key), str) and _get(data, key), key
    for key in ("modules.config.state.external", "modules.config.external.save_refused",
                "staff.team.server.minibots", "staff.team.server.minibots_present",
                "staff.team.server.minibots_modules"):
        assert _get(data, key), key
    reasons = _get(data, "minibots.transfer.reasons")
    for error in ("unavailable", "unknown_module", "in_progress", "not_configured",
                  "already_owned", "changed", "internal_error", "invalid_config", "not_owned"):
        assert reasons[error]


def test_transfer_button_is_registered_persistent():
    from utils.persistent_views import _collect_persistent_view_classes
    from utils.minibot_transfer import MinibotTransferPersistence
    assert MinibotTransferPersistence in _collect_persistent_view_classes()


def test_no_separate_log_category():
    """Mini-bots log on Moddy's webhooks; each card names its bot."""
    import config
    assert "minibots" not in config.LOG_WEBHOOK_ENV


def test_transfer_metric_declared():
    from stats.registry import get
    assert get("minibots.transfer").dimensions == ("from_app", "module", "via")


# --------------------------------------------------------------------------- #
# Logs: same webhooks, every card names its bot
# --------------------------------------------------------------------------- #

class TestTechLogs:
    def _logger(self):
        from utils.tech_logger import TechLogger
        root = TechLogger(SimpleNamespace(db=None, user=None))
        return root, root.for_app(SimpleNamespace(db=None, user=None), "bump", "Bump Reminder")

    def test_username_and_footer_name_the_bot(self):
        root, mini = self._logger()
        assert root._username("guild_join") == "Moddy • Guild Join"
        assert mini._username("guild_join") == "Bump Reminder • Guild Join"
        assert mini._parent is root and mini._urls == root._urls

        def footer(view):
            container = view.children[0]
            return container.children[-1].content
        assert "bot `Bump Reminder`" in footer(mini._card("lifecycle", "", "t", ["x"]))
        assert "bot `Moddy`" in footer(root._card("lifecycle", "", "t", ["x"]))

    async def test_lifecycle_goes_to_lifecycle_webhook(self):
        _, mini = self._logger()
        sent = []

        async def dispatch(category, view, **kw):
            sent.append(category)
        mini._dispatch = dispatch
        await mini.log_minibot_lifecycle("ready", ["x"])
        await mini.log_module_transfer(guild_id=1, module_id="m", from_app="bump", to_app="moddy",
                                       actor_id=None, ok=True, release="acked")
        assert sent == ["lifecycle", "database"]


# --------------------------------------------------------------------------- #
# Emojis: Moddy's application emojis, remapped to the mini-bot's copies
# --------------------------------------------------------------------------- #

class TestEmojis:
    def test_scan_finds_the_code_emojis(self):
        from minibots.emojis import moddy_emojis
        from utils.emojis import DONE
        found = moddy_emojis()
        done_id = int(DONE.split(":")[2].rstrip(">"))
        assert found[done_id] == ("done", False)

    def test_build_map_and_swap(self):
        from minibots.emojis import build_map, swap_payload, swap_text
        mapping = build_map({111111111111111111: ("done", False)}, {"done": 222222222222222222})
        assert swap_text("ok <:done:111111111111111111>", mapping) == "ok <:done:222222222222222222>"
        payload = {"components": [{"type": 2, "emoji": {"id": "111111111111111111", "name": "done"}}]}
        out = swap_payload(payload, mapping)
        assert out["components"][0]["emoji"]["id"] == "222222222222222222"
        assert payload["components"][0]["emoji"]["id"] == "111111111111111111"  # not mutated

    def test_plan_sync(self):
        from minibots.emojis import plan_sync
        moddy = {1: ("done", False), 2: ("error", False), 3: ("info", False)}
        upload, replace = plan_sync(moddy, {"done": 10, "error": 11}, {"done": 1, "error": 99})
        assert upload == [(3, "info", False)]
        assert replace == [(2, "error", False)]  # replaced in Moddy since the copy

    async def test_sync_uploads_missing_and_records_sources(self, monkeypatch):
        from minibots import emojis

        class Session:
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False

            def get(self, url):
                class Resp:
                    status = 200
                    async def __aenter__(self): return self
                    async def __aexit__(self, *a): return False
                    async def read(self): return b"png"
                return Resp()
        import aiohttp
        monkeypatch.setattr(aiohttp, "ClientSession", Session)
        monkeypatch.setattr(emojis, "moddy_emojis",
                            lambda: {111111111111111111: ("done", False), 333333333333333333: ("info", False)})
        stored = {}

        class R:
            async def hgetall(self, key): return {}
            async def hset(self, key, mapping): stored.update(mapping)
        created = []

        async def create(name, image):
            created.append(name)
            return SimpleNamespace(id=444444444444444444)
        client = SimpleNamespace(
            app_id="bump", redis=R(),
            fetch_application_emojis=AsyncMock(return_value=[SimpleNamespace(name="done", id=222222222222222222)]),
            create_application_emoji=create)
        mapping = {}
        stats = await emojis.sync_application_emojis(client, mapping)
        assert created == ["info"] and stats["uploaded"] == 1
        assert mapping[111111111111111111] == ("done", 222222222222222222)
        assert mapping[333333333333333333] == ("info", 444444444444444444)
        assert stored == {"done": "111111111111111111", "info": "333333333333333333"}

    def test_patch_only_acts_inside_a_client_context(self):
        from minibots import emojis
        from discord.http import handle_message_parameters
        emojis.install()
        import discord.http as dhttp
        mapping = {111111111111111111: ("done", 222222222222222222)}
        params = dhttp.handle_message_parameters(content="<:done:111111111111111111>")
        assert "111111111111111111" in params.payload["content"]
        token = emojis._app_map.set(mapping)
        try:
            params = dhttp.handle_message_parameters(content="<:done:111111111111111111>")
            assert params.payload["content"] == "<:done:222222222222222222>"
            with emojis.suspend():
                params = dhttp.handle_message_parameters(content="<:done:111111111111111111>")
                assert "111111111111111111" in params.payload["content"]
        finally:
            emojis._app_map.reset(token)


    def test_process_map_applies_outside_any_client_context(self):
        """EMOJI_MIRROR: the main bot's map covers every send; a client
        context still wins, and suspend() still sends Moddy's own ids."""
        from minibots import emojis
        import discord.http as dhttp
        emojis.install()
        process = {111111111111111111: ("done", 222222222222222222)}
        emojis.set_process_map(process)
        try:
            params = dhttp.handle_message_parameters(content="<:done:111111111111111111>")
            assert params.payload["content"] == "<:done:222222222222222222>"
            with emojis.suspend():
                params = dhttp.handle_message_parameters(content="<:done:111111111111111111>")
                assert params.payload["content"] == "<:done:111111111111111111>"
            token = emojis._app_map.set({111111111111111111: ("done", 555555555555555555)})
            try:
                params = dhttp.handle_message_parameters(content="<:done:111111111111111111>")
                assert params.payload["content"] == "<:done:555555555555555555>"
            finally:
                emojis._app_map.reset(token)
            # Filled in place by the sync: later entries apply at once.
            process[333333333333333333] = ("info", 444444444444444444)
            params = dhttp.handle_message_parameters(content="<:info:333333333333333333>")
            assert params.payload["content"] == "<:info:444444444444444444>"
        finally:
            emojis.set_process_map(None)
        params = dhttp.handle_message_parameters(content="<:done:111111111111111111>")
        assert params.payload["content"] == "<:done:111111111111111111>"

    @pytest.mark.parametrize("value,expected", [
        ("1", True), ("true", True), ("ON", True), ("", False), ("0", False), ("no", False)])
    def test_mirror_switch(self, monkeypatch, value, expected):
        from minibots import emojis
        monkeypatch.setenv("ENV_MODE", "production")
        monkeypatch.setenv("EMOJI_MIRROR", value)
        assert emojis.mirror_enabled() is expected

    def test_mirror_follows_the_environment_when_unset(self, monkeypatch):
        from minibots import emojis
        monkeypatch.delenv("EMOJI_MIRROR", raising=False)
        monkeypatch.setenv("ENV_MODE", "development")
        assert emojis.mirror_enabled() is True
        monkeypatch.setenv("EMOJI_MIRROR", "0")
        assert emojis.mirror_enabled() is False
        monkeypatch.delenv("EMOJI_MIRROR")
        monkeypatch.setenv("ENV_MODE", "production")
        assert emojis.mirror_enabled() is False
        monkeypatch.delenv("ENV_MODE")
        assert emojis.mirror_enabled() is False

    async def test_sync_uses_the_given_app_key(self, monkeypatch):
        from minibots import emojis
        monkeypatch.setattr(emojis, "moddy_emojis", lambda: {111111111111111111: ("done", False)})
        keys = []

        class R:
            async def hgetall(self, key):
                keys.append(key)
                return {}
            async def hset(self, key, mapping): keys.append(key)
        client = SimpleNamespace(
            redis=R(),
            fetch_application_emojis=AsyncMock(return_value=[SimpleNamespace(name="done", id=222222222222222222)]),
            create_application_emoji=AsyncMock())
        mapping = {}
        await emojis.sync_application_emojis(client, mapping, app_key="mirror:42")
        assert keys == ["minibots:emojis:mirror:42"] * 2
        assert mapping == {111111111111111111: ("done", 222222222222222222)}


# --------------------------------------------------------------------------- #
# Staff commands on a mini-bot
# --------------------------------------------------------------------------- #

class TestMinibotStaff:
    def test_prefix_is_the_bot_mention(self):
        from utils.staff_permissions import StaffPermissionManager, CommandType
        perms = StaffPermissionManager(SimpleNamespace(db=None, user=SimpleNamespace(id=7)))
        assert perms.parse_staff_command("<@42> d.jsk 1+1", bot_id=42) == (CommandType.DEV, "jsk", "1+1")
        assert perms.parse_staff_command("<@!42> d.jsk", bot_id=42)[1] == "jsk"
        assert perms.parse_staff_command("<@7> d.jsk", bot_id=42) is None

    def test_a_test_bot_answers_its_own_mention_not_moddys(self):
        from utils.staff_permissions import StaffPermissionManager
        bot = SimpleNamespace(db=None, user=SimpleNamespace(id=7))
        perms = StaffPermissionManager(bot)
        assert perms.parse_staff_command("<@7> d.jsk")[1] == "jsk"
        assert perms.parse_staff_command("<@1373916203814490194> d.jsk") is None
        bot.user = None     # not logged in yet
        assert perms.parse_staff_command("<@7> d.jsk") is None

    async def test_router_keeps_only_allowed_commands(self):
        from minibots.staff import MINIBOT_STAFF_COMMANDS, make_router_class
        Router = make_router_class()
        client = SimpleNamespace(spec=SimpleNamespace(name="Bump Reminder"), app_id="bump",
                                 user=SimpleNamespace(id=42), db=None, tree=None)
        router = Router.__new__(Router)
        router.bot = client
        router.command_responses, router.cancelled_commands = {}, {}
        await Router.setup(router)
        modules = {type(c).__module__ for c in router.actions.values()}
        assert modules and modules <= set(MINIBOT_STAFF_COMMANDS)
        assert ("mod", "altguard link") in router.message_index
        assert ("d", "jsk") in router.message_index and ("d", "minibots") not in router.message_index
        assert client.staff_router is router      # the card buttons find it there

        sent = []

        async def reply(message, view):
            sent.append(view)
        router.reply_with_tracking = reply
        await router._unknown_command(SimpleNamespace(), SimpleNamespace(value="t"), "mutualserver", "en-US")
        text = sent[0].children[0].children[0].content
        assert "Moddy" in text


# --------------------------------------------------------------------------- #
# Info questions answered by the mini-bots process
# --------------------------------------------------------------------------- #

def _fake_guild(gid, name, members, *, invite_ok=True):
    import contextlib  # noqa: F401
    me = SimpleNamespace(joined_at=None)
    channel = SimpleNamespace(
        permissions_for=lambda m: SimpleNamespace(create_instant_invite=invite_ok),
        create_invite=AsyncMock(return_value=SimpleNamespace(url=f"https://discord.gg/{gid}")))
    return SimpleNamespace(
        id=gid, name=name, member_count=members, me=me, owner_id=1,
        created_at=__import__("datetime").datetime(2020, 1, 1),
        text_channels=[channel], voice_channels=[], categories=[], roles=[],
        premium_tier=0, premium_subscription_count=0, features=[],
        system_channel=None,
        query_members=AsyncMock(return_value=[]),
    )


def _fake_client(app, guilds):
    import contextlib
    return SimpleNamespace(app_id=app, guilds=guilds, is_ready=lambda: True,
                           get_guild=lambda gid: next((g for g in guilds if g.id == gid), None),
                           emoji_context=contextlib.nullcontext)


class TestQueries:
    async def test_guilds_sorted_by_size(self):
        from minibots.queries import answer
        client = _fake_client("bump", [_fake_guild(1, "a", 5), _fake_guild(2, "b", 50)])
        out = await answer([client], "guilds", {})
        assert [r["id"] for r in out["bump"]] == ["2", "1"]

    async def test_mutual_scans_and_reports(self):
        from minibots.queries import answer
        member = SimpleNamespace(
            top_role=SimpleNamespace(name="Mod"),
            guild_permissions=__import__("discord").Permissions(ban_members=True))
        hit = _fake_guild(1, "hit", 10)
        hit.query_members = AsyncMock(return_value=[member])
        out = await answer([_fake_client("bump", [hit, _fake_guild(2, "miss", 5)])],
                           "mutual_guilds", {"user_id": "9"})
        assert out["bump"]["guilds"] == [{"id": "1", "name": "hit", "top_role": "Mod",
                                          "perms": ["ban_members"]}]
        assert out["bump"]["truncated"] is False

    async def test_invite_from_first_app_present(self):
        from minibots.queries import answer
        a = _fake_client("a", [])
        b = _fake_client("b", [_fake_guild(7, "g", 3)])
        out = await answer([a, b], "create_invite", {"guild_id": "7"})
        assert out == {"b": {"url": "https://discord.gg/7", "name": "g"}}

    async def test_ask_returns_none_without_listener(self):
        from minibots.queries import ask
        bot = SimpleNamespace(redis=FakeRedis(listeners=0))
        assert await ask(bot, "guilds") is None
        with pytest.raises(ValueError):
            await ask(bot, "drop_everything")


class TestModdyInfoCommands:
    def test_mutual_fields_per_minibot(self):
        spec_mod._register_for_tests(
            MiniBotSpec(id="bump", name="Bump Reminder", token_env="X", modules=("panel",)))
        try:
            from staff.commands.team.mutualserver import minibot_fields
            fields = minibot_fields({"bump": {"guilds": [
                {"id": "1", "name": "G", "top_role": None, "perms": ["manage_guild"]}],
                "scanned": 100, "total": 300, "truncated": True}}, "en-US")
        finally:
            spec_mod._register_for_tests(*spec_mod.SPECS)
        assert fields[0]["name"].endswith("Bump Reminder (1)")
        assert "Manage Server" in fields[0]["value"] and "100" in fields[0]["value"]

    async def test_serverlist_summary_lists_minibots(self):
        from staff.commands.dev.serverlist import ServerListView, load_rows
        db = SimpleNamespace(count_guilds_by_app=AsyncMock(return_value={"moddy": 3, "bump": 2}))
        bot = SimpleNamespace(guilds=[], db=db)
        rows, summary = await load_rows(bot)
        assert rows == [] and len(summary) == 1 and "`2`" in summary[0]
        view = ServerListView(bot, 1, [{"id": "1", "name": "G", "members": 3, "joined": None}],
                              "en-US", summary=summary)
        assert view.children

    def test_serverlist_nav_carries_the_app(self):
        from staff.commands.dev.serverlist import ServerListNavButton
        button = ServerListNavButton("next", 5, 2, app="bump")
        match = ServerListNavButton.__discord_ui_compiled_template__.fullmatch(button.item.custom_id)
        assert match["app"] == "bump" and match["page"] == "2"
        plain = ServerListNavButton("prev", 5, 0)
        assert ServerListNavButton.__discord_ui_compiled_template__.fullmatch(
            plain.item.custom_id)["app"] is None


# --------------------------------------------------------------------------- #
# Built-ins: /config, /about, welcome DM, command sync
# --------------------------------------------------------------------------- #

class TestBuiltins:
    def _client(self):
        manager, bot = make_manager(FakeDB({}), app="bump")
        bot.spec = SPEC
        bot.module_manager = manager
        bot.guilds = [1, 2]
        bot.latency = 0.05
        bot.user = SimpleNamespace(id=42)
        bot.redis = None
        return bot

    def test_about_card(self):
        from minibots.builtin import build_about_view
        view = build_about_view(self._client(), "fr")
        text = "\n".join(getattr(i, "content", "") for i in view.children[0].children)
        assert "Bump Reminder" in text and "Moddy" in text and "`Panel`" in text
        urls = [b.url for b in view.children[1].children]
        assert "client_id=42" in urls[0] and "scope=bot+applications.commands" in urls[0]
        import discord as _d
        perms = _d.Permissions(int(urls[0].rsplit("permissions=", 1)[1]))
        assert perms.send_messages and perms.view_audit_log and not perms.administrator

    def test_welcome_content_is_a_template(self):
        from minibots.builtin import welcome_content
        content = welcome_content(self._client(), "en-US")
        assert "{name}" in content.title and "{server}" in content.body and "{modules}" in content.body

    async def test_welcome_goes_through_notifications(self, monkeypatch):
        import utils.guild_language as gl
        import utils.install_welcome as iw
        from minibots.builtin import send_welcome
        monkeypatch.setattr(gl, "guild_locale", AsyncMock(return_value="en-US"))
        monkeypatch.setattr(iw, "resolve_installer", AsyncMock(return_value=SimpleNamespace(id=1, bot=False)))
        client = self._client()
        client.app_id = "bump"
        client.notifications = SimpleNamespace(send_dm=AsyncMock(return_value=SimpleNamespace(delivered=True)))
        assert await send_welcome(client, SimpleNamespace(id=GUILD, name="S"))
        kwargs = client.notifications.send_dm.await_args.kwargs
        assert kwargs["source"].service_id == "moddy"  # rebranded to the bot's name
        assert kwargs["variables"]["name"] == "Bump Reminder"

    async def test_config_opens_the_single_module(self, monkeypatch):
        import cogs.config as cfg
        import modules.configs._common as common
        from minibots.builtin import build_config_home
        client = self._client()
        monkeypatch.setattr(common, "check_bot_perms", AsyncMock(return_value=True))
        monkeypatch.setattr(cfg, "build_module_config_view", AsyncMock(return_value="HOME"))
        interaction = SimpleNamespace(guild_id=GUILD, user=SimpleNamespace(id=1), locale="en-US")
        monkeypatch.setattr(__import__("utils.i18n", fromlist=["i18n"]).i18n,
                            "get_user_locale", lambda i: "en-US")
        assert await build_config_home(client, interaction) == "HOME"

        # Owned by Moddy here: the mini-bot offers to take it over.
        from utils.minibot_transfer import TransferToModdyButton
        client.module_manager.bot.db.modules["panel"] = {"channel": 1}
        view = await build_config_home(client, interaction)
        texts = [getattr(i, "content", "") for i in view.children[0].children]
        assert any("Moddy" in x for x in texts)
        rows = [i for i in view.children[0].children
                if isinstance(i, __import__("discord").ui.ActionRow)]
        assert len(rows) == 1
        button = rows[0].children[0]
        assert isinstance(button, TransferToModdyButton) and button.app == "moddy"

    def test_command_hash_is_stable(self):
        from minibots.builtin import command_hash
        from discord import app_commands
        client = SimpleNamespace(tree=SimpleNamespace(get_commands=lambda: []))
        assert command_hash(client) == command_hash(client)


@pytest.mark.parametrize("locale", LOCALES)
def test_builtin_i18n(locale):
    data = json.loads((ROOT / "locales" / f"{locale}.json").read_text(encoding="utf-8"))
    for key in ("minibots.links.get_moddy", "minibots.links.add_bot", "minibots.about.title",
                "minibots.about.body", "minibots.about.moddy", "minibots.about.stats",
                "minibots.welcome.title", "minibots.welcome.body",
                "minibots.staff.moddy_only.title", "minibots.staff.moddy_only.description",
                "minibots.transfer.external.hint", "notifications.services.minibots",
                "staff.team.mutual.minibots_unreachable", "staff.team.mutual.minibot_truncated",
                "staff.team.server.via_minibot", "staff.team.invite.via_minibot",
                "staff.dev.serverlist.minibots", "staff.dev.serverlist.minibots_hint",
                "staff.dev.stats.minibots"):
        assert _get(data, key), key


def test_about_command_localized():
    for path in (ROOT / "locales" / "commands").glob("*.json"):
        entry = json.loads(path.read_text(encoding="utf-8"))["commands"]["about"]
        assert entry["name"] and entry["description"]


# --------------------------------------------------------------------------- #
# Branding: a mini-bot speaks under its own name
# --------------------------------------------------------------------------- #

class TestBranding:
    def test_rebrand_rules(self):
        from minibots.branding import rebrand
        assert rebrand("Moddy watches this channel.", "modules.x", "Bump Reminder") == \
            "Bump Reminder watches this channel."
        assert rebrand("Join the Moddy Team", "modules.x", "B") == "Join the Moddy Team"
        assert rebrand("Get Moddy", "minibots.links.get_moddy", "B") == "Get Moddy"
        assert rebrand("see moddy.app", "x", "B") == "see moddy.app"
        assert rebrand("Moddy", "x", None) == "Moddy"

    def test_i18n_hook_only_inside_a_brand(self):
        from minibots import branding
        from utils.i18n import t
        branding.install()
        plain = t("modules.bump_reminder.add.success", locale="en-US")
        assert "Moddy" in plain
        token = branding._brand.set("Bump Reminder")
        try:
            assert "Bump Reminder" in t("modules.bump_reminder.add.success", locale="en-US")
            assert t("minibots.links.get_moddy", locale="en-US") == "Get Moddy"
        finally:
            branding._brand.reset(token)


# --------------------------------------------------------------------------- #
# The Bump Reminder mini-bot
# --------------------------------------------------------------------------- #

class TestBumpReminderBot:
    def test_spec_is_declared_and_valid(self):
        from minibots.spec import get_spec
        spec = get_spec("bump_reminder_bot")
        assert spec.name == "Bump Reminder" and spec.modules == ("bump_reminder",)
        assert {"message_content", "integrations"} <= set(spec.intents)
        assert "members" not in spec.intents and not spec.web_surfaces
        import importlib
        for path in (*spec.persistent_views, spec.welcome_builder):
            module, _, attr = path.partition(":")
            assert getattr(importlib.import_module(module), attr)

    def test_wants_autosetup(self):
        from minibots.bots.bump_reminder import wants_autosetup
        assert wants_autosetup(None, "disboard", True)
        assert wants_autosetup({"reminders": [{"bot": "dl", "channel_id": 1}]}, "disboard", True)
        assert not wants_autosetup({"reminders": [{"bot": "disboard", "channel_id": 1}]}, "disboard", True)
        assert not wants_autosetup({"state": "paused"}, "disboard", True)
        assert not wants_autosetup(None, "disboard", owns=False)

    def test_autosetup_marker(self):
        from minibots.bots.bump_reminder import already_set_up, autosetup_path
        assert autosetup_path("bump_reminder_bot", "disboard") == \
            "minibots.bump_reminder_bot.bump_autosetup.disboard"
        data = {"minibots": {"bump_reminder_bot": {"bump_autosetup": {"disboard": "2026"}}}}
        assert already_set_up(data, "bump_reminder_bot", "disboard")
        assert not already_set_up(data, "bump_reminder_bot", "dl")
        assert not already_set_up({}, "bump_reminder_bot", "disboard")

    async def _cog(self, db, monkeypatch, hit=True):
        import minibots.bots.bump_reminder as mb
        from modules.bump_reminder import BumpReminderModule
        import discord as _d
        from discord.ext import tasks as _tasks
        monkeypatch.setattr(_tasks.Loop, "start", lambda *a, **k: None)
        manager, bot = make_manager(db, app="bump_reminder_bot")
        manager.register_module(BumpReminderModule)
        manager._blocked_as_new_module = AsyncMock(return_value=None)
        bot.app_id = "bump_reminder_bot"
        cog = mb.BumpReminderBotCog(bot)
        bumps = []

        async def on_bump(message, module, h, entry, note=None):
            bumps.append((entry, note))
        cog._on_bump = on_bump
        spec = mb.BUMP_BOTS[0]
        monkeypatch.setattr(mb, "detect", lambda m, i: (SimpleNamespace(bot=spec) if hit else None))
        import utils.guild_language as gl
        monkeypatch.setattr(gl, "guild_locale", AsyncMock(return_value="en-US"))
        me = SimpleNamespace(id=42)
        class FakeChannel(_d.TextChannel):
            pass  # a subclass without __slots__: attributes can be set
        channel = FakeChannel.__new__(FakeChannel)
        channel.id = 555555555555555555
        channel.permissions_for = lambda m: SimpleNamespace(view_channel=True, send_messages=True)
        guild = SimpleNamespace(id=GUILD, me=me, get_channel=lambda cid: channel if cid == channel.id else None)
        bot.get_guild = lambda gid: guild
        message = SimpleNamespace(guild=guild, channel=channel,
                                  author=SimpleNamespace(bot=True, id=spec.app_id))
        return cog, message, bumps, spec

    async def test_first_bump_sets_itself_up(self, monkeypatch):
        import modules.bump_reminder as br
        monkeypatch.setattr(br, "channel_validation_error", lambda *a, **k: None)
        db = FakeDB({})
        marks = []
        real_update = db.update_guild_data

        async def update(gid, path, value):
            marks.append(path)
            await real_update(gid, path, value)
        db.update_guild_data = update
        cog, message, bumps, spec = await self._cog(db, monkeypatch)

        async def validate(self, config):
            return True, None
        monkeypatch.setattr(br.BumpReminderModule, "validate_config", validate)
        assert await cog._auto_setup(message, spec)
        entry = db.modules["bump_reminder"]["reminders"][0]
        assert entry["bot"] == spec.key and entry["channel_id"] == message.channel.id
        assert entry["ping_mode"] == "button" and entry["interval"] == spec.default_interval
        assert db.modules["bump_reminder"]["app"] == "bump_reminder_bot"
        assert bumps and "config" in bumps[0][1]
        assert marks[-1].endswith(f"bump_autosetup.{spec.key}")

    async def test_no_setup_from_a_failed_bump_or_twice(self, monkeypatch):
        db = FakeDB({})
        db.update_guild_data = AsyncMock()
        cog, message, bumps, spec = await self._cog(db, monkeypatch, hit=False)
        assert not await cog._auto_setup(message, spec)
        assert "bump_reminder" not in db.modules

        db2 = FakeDB({})
        cog2, message2, _, spec2 = await self._cog(db2, monkeypatch)

        async def get_guild(gid):
            return {"data": {"modules": db2.modules, "minibots": {"bump_reminder_bot": {
                "bump_autosetup": {spec2.key: "2026"}}}}}
        db2.get_guild = get_guild
        assert not await cog2._auto_setup(message2, spec2)  # deleted by the admin: respected

    async def test_no_setup_when_moddy_runs_it(self, monkeypatch):
        db = FakeDB({"bump_reminder": {"reminders": []}})  # Moddy's (no app key)
        cog, message, bumps, spec = await self._cog(db, monkeypatch)
        assert not await cog._auto_setup(message, spec)

    async def test_welcome_knows_the_directories(self, monkeypatch):
        import minibots.bots.bump_reminder as mb
        spec = mb.BUMP_BOTS[0]
        monkeypatch.setattr(mb, "directories_present", AsyncMock(return_value=[spec]))
        manager, bot = make_manager(FakeDB({}), app="bump_reminder_bot")
        bot.spec = SPEC
        bot.module_manager = manager
        guild = SimpleNamespace(id=GUILD, name="My server")
        content, variables, view = await mb.build_welcome(bot, guild, "fr")
        assert "{directories}" in content.body and spec.name in variables["directories"]
        texts = [getattr(i, "content", "") for i in view.children[0].children]
        assert any("rien à faire" in x.lower() for x in texts)
        assert "{config}" in content.body  # choices are made in /config
        assert not _selects(view)  # never a picker in a DM (MINIBOTS.md §8)

        # Moddy already runs the module there: no picker, says so.
        manager.bot.db.modules["bump_reminder"] = {"reminders": []}
        content, variables, view = await mb.build_welcome(bot, guild, "en-US")
        assert "Moddy" in content.body
        assert not _selects(view)

    async def test_transfer_reassigns_pending_rows(self):
        from modules.bump_reminder import BumpReminderModule
        db = FakeDB({"bump_reminder": {"reminders": []}})
        db.reassign_bump_reminders = AsyncMock()
        db.get_guild_bump_states = AsyncMock(return_value={})
        manager, bot = make_manager(db)
        module = BumpReminderModule(bot, GUILD)
        await module.load_config({"reminders": []})
        await module.on_transfer_in("bump_reminder_bot")
        db.reassign_bump_reminders.assert_awaited_once_with(GUILD, "moddy")

    def test_sweeper_claims_only_its_app(self):
        from cogs.bump_reminder import BumpReminder
        assert BumpReminder.app.fget(SimpleNamespace(bot=SimpleNamespace())) == "moddy"
        assert BumpReminder.app.fget(SimpleNamespace(bot=SimpleNamespace(app_id="bump_reminder_bot"))) \
            == "bump_reminder_bot"

    async def test_moddy_does_not_offer_a_module_a_minibot_runs(self):
        from services.bump_suggestion_service import BumpSuggestionService
        db = FakeDB({"bump_reminder": {"reminders": [], "app": "bump_reminder_bot"}})
        manager, bot = make_manager(db)
        from modules.bump_reminder import BumpReminderModule
        manager.register_module(BumpReminderModule)
        service = BumpSuggestionService(bot)
        service._claim = AsyncMock(return_value=True)
        await service._maybe_suggest(SimpleNamespace(id=GUILD), SimpleNamespace(key="disboard"))
        service._claim.assert_not_awaited()


@pytest.mark.parametrize("locale", LOCALES)
def test_bump_bot_i18n(locale):
    data = json.loads((ROOT / "locales" / f"{locale}.json").read_text(encoding="utf-8"))
    for key in ("auto_setup_note", "welcome.title", "welcome.present", "welcome.none",
                "welcome.elsewhere"):
        assert _get(data, f"minibots.bots.bump_reminder.{key}"), key
    # No picker in the welcome DM any more: its texts are gone too.
    assert not {"pick", "pick_config"} & set(_get(data, "minibots.bots.bump_reminder.welcome"))
    for key in ("auto_title", "auto"):
        assert _get(data, f"modules.bump_reminder.suggest.{key}"), key
    assert "{config}" in _get(data, "modules.bump_reminder.suggest.auto")


def test_bump_reminder_minibot_accent():
    """The Bump Reminder mini-bot's cards use its own colour, Moddy keeps blue."""
    from types import SimpleNamespace
    from minibots.builtin import ACCENT, client_accent
    from minibots.spec import SPECS
    from utils.bump_views import ACCENT as MODDY_ACCENT, build_reminder_card, card_accent
    from core.bumpreminder import BUMP_BOTS

    spec = next(s for s in SPECS if s.id == "bump_reminder_bot")
    assert spec.accent == 0xE8604C
    client = SimpleNamespace(spec=spec)
    assert client_accent(client) == 0xE8604C
    assert card_accent(client) == 0xE8604C
    assert client_accent(SimpleNamespace()) == ACCENT
    assert card_accent(SimpleNamespace()) == MODDY_ACCENT

    view = build_reminder_card(BUMP_BOTS[0], locale="en-US", role_ids=[], bumper_id=None,
                               mention_bumper=False, bumped_at=None, guild_name="S",
                               accent=card_accent(client))
    assert view.children[-1].accent_colour.value == 0xE8604C


# --------------------------------------------------------------------------- #
# Emojis: usable as soon as they exist, one copy per name
# --------------------------------------------------------------------------- #

class TestEmojiTiming:
    def test_plan_sync_one_copy_per_name(self):
        from minibots.emojis import plan_sync
        moddy = {1: ("warning", False), 2: ("warning", False), 3: ("done", False)}
        upload, replace = plan_sync(moddy, {}, {})
        assert [u[1] for u in upload] == ["warning", "done"]
        assert upload[0][0] == 1  # the first seen (utils/emojis.py) is canonical
        # Already copied from id 1: the other id under that name never re-copies.
        upload, replace = plan_sync(moddy, {"warning": 10, "done": 11}, {"warning": 1, "done": 3})
        assert upload == [] and replace == []

    def test_canonical_comes_from_the_constants_file(self):
        from minibots.emojis import moddy_emojis
        from utils.emojis import WARNING
        ids = [i for i, (n, _a) in moddy_emojis().items() if n == "warning"]
        assert ids[0] == int(WARNING.split(":")[2].rstrip(">"))

    async def test_mapping_filled_before_and_during_uploads(self, monkeypatch):
        from minibots import emojis
        import aiohttp
        seen_during = []

        class Session:
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False

            def get(self, url):
                class Resp:
                    status = 200
                    async def __aenter__(self): return self
                    async def __aexit__(self, *a): return False
                    async def read(self): return b"png"
                return Resp()
        monkeypatch.setattr(aiohttp, "ClientSession", Session)
        monkeypatch.setattr(emojis, "moddy_emojis", lambda: {
            111111111111111111: ("done", False), 222222222222222222: ("info", False),
            333333333333333333: ("warning", False), 444444444444444444: ("warning", False)})
        mapping = {}

        async def create(name, image):
            seen_during.append(dict(mapping))
            return SimpleNamespace(id={"info": 900000000000000001, "warning": 900000000000000002}[name])
        client = SimpleNamespace(
            app_id="bump", redis=None, create_application_emoji=create,
            fetch_application_emojis=AsyncMock(return_value=[
                SimpleNamespace(name="done", id=800000000000000000)]))
        await emojis.sync_application_emojis(client, mapping)
        # "done" existed: usable before the first upload even started.
        assert 111111111111111111 in seen_during[0]
        # "info" uploaded first: usable while "warning" is still uploading.
        assert 222222222222222222 in seen_during[1]
        # both Moddy ids named "warning" point at the single copy.
        assert mapping[333333333333333333] == mapping[444444444444444444] == \
            ("warning", 900000000000000002)

    def test_view_payload_swapped_in_a_client_context(self):
        from minibots import emojis
        from discord import ui
        import discord.http as dhttp
        emojis.install()
        view = ui.LayoutView()
        view.add_item(ui.Container(ui.TextDisplay("### <:rocket_launch:111111111111111111> Hi")))
        token = emojis._app_map.set({111111111111111111: ("rocket_launch", 222222222222222222)})
        try:
            params = dhttp.handle_message_parameters(view=view)
        finally:
            emojis._app_map.reset(token)
        assert "222222222222222222" in json.dumps(params.payload)
        assert "111111111111111111" not in json.dumps(params.payload)


class TestWelcomeWaitsAndNaming:
    async def test_welcome_waits_for_the_emojis(self, monkeypatch):
        import asyncio
        import utils.guild_language as gl
        import utils.install_welcome as iw
        import minibots.builtin as builtin
        monkeypatch.setattr(gl, "guild_locale", AsyncMock(return_value="en-US"))
        monkeypatch.setattr(iw, "resolve_installer", AsyncMock(return_value=SimpleNamespace(id=1, bot=False)))
        manager, client = make_manager(FakeDB({}), app="bump")
        client.spec, client.module_manager, client.app_id = SPEC, manager, "bump"
        client.emojis_ready = asyncio.Event()
        client.notifications = SimpleNamespace(send_dm=AsyncMock(return_value=SimpleNamespace(delivered=True)))
        task = asyncio.create_task(builtin.send_welcome(client, SimpleNamespace(id=GUILD, name="S")))
        await asyncio.sleep(0.05)
        client.notifications.send_dm.assert_not_awaited()  # still copying icons
        client.emojis_ready.set()
        assert await task
        assert client.notifications.send_dm.await_args.kwargs["source"].service_id == "moddy"

    def test_attribution_names_the_bot(self):
        from minibots import branding
        from utils.i18n import t
        branding.install()
        token = branding._brand.set("Bump Reminder")
        try:
            assert t("notifications.services.moddy", locale="en-US") == "Bump Reminder"
        finally:
            branding._brand.reset(token)


@pytest.mark.parametrize("locale", LOCALES)
def test_users_never_read_the_word_minibot(locale):
    """"Mini-bot" is an internal name: only staff screens may use it."""
    import re
    data = json.loads((ROOT / "locales" / f"{locale}.json").read_text(encoding="utf-8"))
    leaks = []

    def walk(node, path=""):
        if isinstance(node, dict):
            for key, value in node.items():
                walk(value, f"{path}.{key}" if path else key)
        elif isinstance(node, str) and re.search(r"mini.?bot", node, re.I):
            if not path.startswith(("staff.", "minibots.staff.")):
                leaks.append(path)
    walk(data)
    assert leaks == []


def _selects(view):
    """Every select anywhere in a view (containers, rows, dynamic items)."""
    import discord as _d
    found = []

    def walk(item):
        inner = getattr(item, "item", None)  # DynamicItem
        if isinstance(item, _d.ui.Select) or isinstance(inner, _d.ui.Select):
            found.append(item)
        for child in getattr(item, "children", []) or []:
            walk(child)
    for child in getattr(view, "children", []) or []:
        walk(child)
    return found


@pytest.mark.parametrize("channel_count", [1, 25, 26, 200])
async def test_bump_welcome_never_carries_a_picker(monkeypatch, channel_count):
    """A select lists 25 channels at most: whatever the server, the welcome DM
    points to /config instead of offering an incomplete list."""
    import minibots.bots.bump_reminder as mb
    monkeypatch.setattr(mb, "directories_present", AsyncMock(return_value=list(mb.BUMP_BOTS[:3])))
    me = SimpleNamespace(id=42)
    ok = SimpleNamespace(view_channel=True, send_messages=True)
    channels = [SimpleNamespace(id=700000000000000000 + i, name=f"c{i}", position=i,
                                permissions_for=lambda m: ok) for i in range(channel_count)]
    guild = SimpleNamespace(id=GUILD, name="S", me=me, text_channels=channels)
    manager, bot = make_manager(FakeDB({}), app="bump_reminder_bot")
    bot.spec, bot.module_manager = SPEC, manager
    content, _v, view = await mb.build_welcome(bot, guild, "fr")
    assert not _selects(view)
    assert "{config}" in content.body


class TestOfferUnderAMinibot:
    """The "directory added later" DM: the mini-bot sends it without a picker."""

    def _guild(self):
        return SimpleNamespace(id=GUILD, name="S")

    def test_card_without_picker(self):
        from core.bumpreminder import BUMP_BOTS
        from utils.bump_views import build_suggestion_card, suggestion_content
        channel = SimpleNamespace(id=1, name="bump")
        view = build_suggestion_card(BUMP_BOTS[0], self._guild(), [channel],
                                     locale="fr", picker=False)
        assert not _selects(view)
        texts = " ".join(getattr(i, "content", "") for i in view.children[0].children)
        assert "/config" in texts or "</config" in texts
        content = suggestion_content(BUMP_BOTS[0], "fr", picker=False)
        assert content.template_id.endswith(".auto") and content.title != \
            suggestion_content(BUMP_BOTS[0], "fr").title

    def test_moddy_keeps_its_picker(self):
        from core.bumpreminder import BUMP_BOTS
        from utils.bump_views import build_suggestion_card
        channel = SimpleNamespace(id=1, name="bump")
        view = build_suggestion_card(BUMP_BOTS[0], self._guild(), [channel], locale="fr")
        assert _selects(view)

    @pytest.mark.parametrize("app_id, picker", [(None, True), ("moddy", True),
                                                ("bump_reminder_bot", False)])
    async def test_service_picks_the_version(self, monkeypatch, app_id, picker):
        import services.bump_suggestion_service as sugg
        import utils.bump_views as bv
        from core.bumpreminder import BUMP_BOTS
        seen = {}

        def card(spec, guild, channels, *, locale, picker=True):
            seen["picker"], seen["channels"] = picker, list(channels)
            return SimpleNamespace()

        monkeypatch.setattr(bv, "build_suggestion_card", card)
        monkeypatch.setattr(sugg, "candidate_channels", lambda g: [SimpleNamespace(id=1)])
        import utils.guild_language as gl
        monkeypatch.setattr(gl, "guild_locale", AsyncMock(return_value="fr"))
        send = AsyncMock(return_value=SimpleNamespace(delivered=True))
        bot = SimpleNamespace(notifications=SimpleNamespace(send_dm=send))
        if app_id is not None:
            bot.app_id = app_id
        service = sugg.BumpSuggestionService.__new__(sugg.BumpSuggestionService)
        service.bot = bot
        await service._send(self._guild(), BUMP_BOTS[0], SimpleNamespace(id=5))
        assert seen["picker"] is picker
        assert bool(seen["channels"]) is picker


# --------------------------------------------------------------------------- #
# /config of a one-module app: the module screen IS /config
# --------------------------------------------------------------------------- #

class TestStandaloneConfig:
    def _home(self):
        from modules.configs.bump_reminder_config import BumpReminderConfigView
        return BumpReminderConfigView(None, GUILD, 1, "en-US", reminders=[], states={})

    @staticmethod
    def _ids(view):
        found = []

        def walk(item):
            cid = getattr(item, "custom_id", None)
            if cid:
                found.append(cid)
            for child in getattr(item, "children", []) or []:
                walk(child)
        for child in view.children:
            walk(child)
        return found

    @staticmethod
    def _texts(view):
        return [getattr(i, "content", "") for i in view.children[0].children]

    def test_moddy_keeps_its_home_and_back(self):
        view = self._home()
        assert "moddy:bump:main:back" in self._ids(view)
        assert "moddy:config:language" not in self._ids(view)  # Moddy has it on its home
        assert self._texts(view)[0].startswith("-# ")  # breadcrumb

    def test_minibot_has_no_back_and_no_trail(self):
        from minibots import branding
        token = branding._standalone.set("bump_reminder")
        try:
            view = self._home()
        finally:
            branding._standalone.reset(token)
        assert "moddy:bump:main:back" not in self._ids(view)
        assert not self._texts(view)[0].startswith("-# ")
        assert "moddy:bump:main:add" in self._ids(view)  # the rest of the screen is intact
        assert "moddy:config:language" in self._ids(view)  # language without a home screen

    def test_trail_drops_the_module_name(self):
        from minibots import branding
        from modules.configs._common import breadcrumb
        assert "Bump" in breadcrumb("en-US", "Bump Reminder", "Manage").content
        token = branding._standalone.set("bump_reminder")
        try:
            content = breadcrumb("en-US", "Bump Reminder", "Manage").content
        finally:
            branding._standalone.reset(token)
        assert "Bump" not in content and "Manage" in content

    async def test_back_to_main_lands_on_the_module(self, monkeypatch):
        from minibots import branding
        import modules.configs._common as common
        home = AsyncMock()
        monkeypatch.setattr(common, "_show_module_home", home)
        monkeypatch.setattr(common, "ack", AsyncMock())
        token = branding._standalone.set("bump_reminder")
        try:
            await common.open_main_config(SimpleNamespace())
        finally:
            branding._standalone.reset(token)
        assert home.await_args.args[1] == "bump_reminder"


class TestServerLanguageButton:
    async def test_language_button_opens_server_settings(self, monkeypatch):
        import modules.configs._common as common
        import modules.configs.server_settings_config as ssc
        monkeypatch.setattr(common, "check_guild_perms", AsyncMock(return_value=True))
        monkeypatch.setattr(common, "ack", AsyncMock())
        shown = AsyncMock()
        monkeypatch.setattr(common, "show", shown)
        monkeypatch.setattr(ssc.ServerSettingsConfigView, "create", AsyncMock(return_value="SETTINGS"))
        monkeypatch.setattr(common.i18n, "get_user_locale", lambda i: "fr")
        interaction = SimpleNamespace(client=None, guild_id=GUILD, user=SimpleNamespace(id=1))
        await common.ServerLanguageButton().callback(interaction)
        assert shown.await_args.args[1] == "SETTINGS"


class TestLanguageAcrossProcesses:
    async def test_minibot_change_reaches_moddy(self):
        from utils.guild_language import broadcast_language_change
        redis = FakeRedis(listeners=1)
        await broadcast_language_change(SimpleNamespace(redis=redis, app_id="bump"), GUILD)
        channel, message = redis.published[0]
        assert channel == "moddy:bot"
        assert message == {"type": "settings_updated", "guild_id": str(GUILD)}

    async def test_moddy_change_reaches_the_minibots(self):
        from utils.guild_language import broadcast_language_change
        redis = FakeRedis(listeners=1)
        await broadcast_language_change(SimpleNamespace(redis=redis), GUILD)
        channel, message = redis.published[0]
        assert channel == mstatus.CONTROL_CHANNEL
        assert message["type"] == mstatus.CTRL_RELOAD_GUILD and message["app"] == "*"

    async def test_reload_guild_drops_the_cached_language(self):
        from minibots.runtime import MiniBotRuntime
        import utils.guild_language as gl
        gl._cache[GUILD] = "fr"
        runtime = MiniBotRuntime((), SimpleNamespace(redis=None, tech_logger=None, version=None))
        await runtime.handle_control({"type": "reload_guild", "app": "*", "guild_id": str(GUILD)})
        assert GUILD not in gl._cache


# --------------------------------------------------------------------------- #
# Transfer the other way: a mini-bot takes a module over from Moddy
# --------------------------------------------------------------------------- #

class TestTransferFromModdy:
    def _service(self, db, redis):
        from services.module_transfer import ModuleTransferService
        manager, bot = make_manager(db, app="bump")
        bot.redis = redis
        bot.tech_logger = SimpleNamespace(log_module_transfer=AsyncMock())
        bot.stats = None
        bot.module_transfer = ModuleTransferService(bot)
        return bot.module_transfer, bot

    async def test_asks_moddy_on_its_own_channel(self):
        db = FakeDB({"panel": {"channel": 1}})  # no app key: Moddy's
        redis = FakeRedis(listeners=1, ack={"ok": True, "released": True})
        service, bot = self._service(db, redis)
        result = await service.transfer(GUILD, "panel", actor_id=5)
        assert result.ok and result.from_app == MODDY_APP and result.release == "acked"
        channel, sent = redis.published[0]
        assert channel == mstatus.MODDY_CONTROL_CHANNEL
        assert sent["app"] == MODDY_APP and sent["to_app"] == "bump"
        assert db.modules["panel"][APP_KEY] == "bump"
        assert bot.tech_logger.log_module_transfer.await_args.kwargs["to_app"] == "bump"

    async def test_moddy_silent_aborts(self):
        """Moddy keeps the module loaded without its ack: never run it twice."""
        db = FakeDB({"panel": {"channel": 1}})
        service, _ = self._service(db, FakeRedis(listeners=0))
        result = await service.transfer(GUILD, "panel")
        assert not result.ok and result.error == "owner_unreachable"
        assert APP_KEY not in db.modules["panel"]  # still Moddy's

    async def test_moddy_answers_a_release(self):
        """bot.ModdyBot._handle_minibot_release: release, then ack."""
        from bot import ModdyBot
        pushed = {}

        class R:
            async def rpush(self, key, value):
                pushed[key] = json.loads(value)

            async def expire(self, key, ttl):
                pass
        manager = SimpleNamespace(release_module=AsyncMock(return_value={"ok": True}))
        fake = SimpleNamespace(get_guild=lambda gid: object(), module_manager=manager, redis=R())
        await ModdyBot._handle_minibot_release(fake, {
            "type": mstatus.CTRL_RELEASE, "app": MODDY_APP, "guild_id": str(GUILD),
            "module_id": "panel", "to_app": "bump", "request_id": "r1"})
        manager.release_module.assert_awaited_once_with(GUILD, "panel", "bump")
        assert pushed[mstatus.ack_key("r1")] == {"ok": True}

        # Addressed to a mini-bot, not to Moddy: ignored.
        manager.release_module.reset_mock()
        await ModdyBot._handle_minibot_release(fake, {
            "type": mstatus.CTRL_RELEASE, "app": "bump", "guild_id": str(GUILD),
            "module_id": "panel", "request_id": "r2"})
        manager.release_module.assert_not_awaited()

    def test_screen_on_a_one_module_bot(self):
        """No breadcrumb, no Back, one "Transfer to <bot>" button."""
        import discord as _d
        from minibots import branding
        from utils.minibot_transfer import (
            ConfigBackButton, TransferToModdyButton, build_external_module_view)
        token = branding._standalone.set("bump_reminder")
        try:
            bot = SimpleNamespace(module_manager=SimpleNamespace(registered_modules={}),
                                  spec=SimpleNamespace(accent=0xE8604C))
            view = build_external_module_view(bot, GUILD, "en-US", "bump_reminder",
                                              MODDY_APP, viewer_app="bump_reminder_bot")
        finally:
            branding._standalone.reset(token)
        assert len(view.children) == 1  # no Back row outside the container
        container = view.children[0]
        assert container.accent_colour.value == 0xE8604C
        texts = [i.content for i in container.children if isinstance(i, _d.ui.TextDisplay)]
        assert texts[0].startswith("### ")  # no "-# Config" trail above the title
        buttons = [c for row in container.children if isinstance(row, _d.ui.ActionRow)
                   for c in row.children]
        assert len(buttons) == 1 and isinstance(buttons[0], TransferToModdyButton)
        assert buttons[0].item.label == "Transfer to Bump Reminder"
        assert not any(isinstance(b, ConfigBackButton) for b in buttons)

    def test_moddy_screen_keeps_its_trail_and_back(self):
        import discord as _d
        from utils.minibot_transfer import TransferToModdyButton, build_external_module_view
        bot = SimpleNamespace(module_manager=SimpleNamespace(registered_modules={}))
        view = build_external_module_view(bot, GUILD, "en-US", "bump_reminder",
                                          "bump_reminder_bot", viewer_app=MODDY_APP)
        assert len(view.children) == 2  # container + Back row
        button = next(c for row in view.children[0].children
                      if isinstance(row, _d.ui.ActionRow) for c in row.children)
        assert isinstance(button, TransferToModdyButton)
        assert button.item.label == "Transfer to Moddy"

    async def test_refused_save_on_a_minibot_names_moddy(self):
        """The refusal keeps "Moddy" (minibots.* texts are never rebranded)."""
        import utils.guild_language as gl
        from minibots import branding
        db = FakeDB({"panel": {"channel": 1}})
        manager, _ = make_manager(db, app="bump_reminder_bot")
        orig = gl.guild_locale

        async def locale(*a, **k):
            return "en-US"
        gl.guild_locale = locale
        token = branding._brand.set("Bump Reminder")
        try:
            ok, error = await manager.save_module_config(GUILD, "panel", {"channel": 2})
        finally:
            branding._brand.reset(token)
            gl.guild_locale = orig
        assert not ok
        assert "**Moddy**" in error and "Bump Reminder" in error


class TestGuildBanner:
    """``MiniBotSpec.guild_banner``: the bot sets its server-profile banner on join."""

    def test_bump_reminder_ships_its_banner(self):
        spec = spec_mod.get_spec("bump_reminder_bot")
        assert spec.guild_banner
        path = pathlib.Path(__file__).resolve().parent.parent / spec.guild_banner
        assert path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
        assert path.stat().st_size < 8 * 1024 * 1024  # Discord's upload limit

    def test_spec_rejects_unknown_format(self):
        with pytest.raises(ValueError):
            MiniBotSpec(id="x_bot", name="X", token_env="X", modules=("m",),
                        guild_banner="assets/banner.bmp")

    def test_data_uri(self):
        from minibots.builtin import banner_data_uri
        uri = banner_data_uri("assets/minibots/bump_reminder_banner.png")
        assert uri.startswith("data:image/png;base64,iVBORw0KGgo")

    async def test_patches_own_member(self):
        from minibots.builtin import apply_guild_banner
        request = AsyncMock(return_value={})
        client = SimpleNamespace(app_id="bump_reminder_bot",
                                 spec=spec_mod.get_spec("bump_reminder_bot"),
                                 http=SimpleNamespace(request=request))
        assert await apply_guild_banner(client, SimpleNamespace(id=GUILD))
        route = request.await_args.args[0]
        assert route.method == "PATCH" and route.path == "/guilds/{guild_id}/members/@me"
        assert route.guild_id == GUILD
        assert request.await_args.kwargs["json"]["banner"].startswith("data:image/png;base64,")

    async def test_no_banner_no_call(self):
        from minibots.builtin import apply_guild_banner
        request = AsyncMock()
        client = SimpleNamespace(app_id="bump", spec=SPEC, http=SimpleNamespace(request=request))
        assert not await apply_guild_banner(client, SimpleNamespace(id=GUILD))
        request.assert_not_awaited()

    async def test_refusal_never_raises(self):
        from minibots.builtin import apply_guild_banner
        response = SimpleNamespace(status=403, reason="Forbidden")
        request = AsyncMock(side_effect=discord.Forbidden(response, "nope"))
        client = SimpleNamespace(app_id="bump_reminder_bot",
                                 spec=spec_mod.get_spec("bump_reminder_bot"),
                                 http=SimpleNamespace(request=request))
        assert not await apply_guild_banner(client, SimpleNamespace(id=GUILD))
