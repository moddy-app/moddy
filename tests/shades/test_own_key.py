"""Server API keys (Shades P2-18): encryption, masking, validation, switch-off,
safety always on Moddy, no Moddy tier with a key, /config screen.

Fake keys only, no network: the adapters run on fake HTTP sessions.
"""

from __future__ import annotations

import base64
import logging
import os
from types import SimpleNamespace

import pytest

from gateway.adapters.base import AdapterResult
from gateway.adapters.openai_compat import OpenAICompatAdapter
from gateway.clients.llm import LLMClient
from gateway.errors import GuildKeyPausedError, ProviderError
from gateway.llm import keys
from gateway.llm.catalog import CatalogStore
from gateway.llm.tiers import BudgetTracker, budget_key
from gateway.llm.types import LLMRequest, ProviderReply, Usage
from gateway.resilience import CircuitBreaker

from tests.gateway.llm.llm_fakes import FakeRedis, RecordingLog, make_executor
from tests.gateway.llm.test_llm_client import DAY, StubAdapter, _catalog

MASTER = bytes(range(32))
FAKE_KEY = "sk-test-FAKEKEY-0123456789abcdefghijWXYZ"
GUILD = 42


@pytest.fixture(autouse=True)
def _master_key(monkeypatch):
    monkeypatch.setenv(keys.MASTER_KEY_ENV, base64.b64encode(MASTER).decode())


def _grant(usable=True, on_failure="fallback", provider="primary"):
    return keys.GuildKeyGrant(guild_id=GUILD, provider=provider, usable=usable,
                              on_failure=on_failure, last4=FAKE_KEY[-4:],
                              blob=keys.encrypt_key(FAKE_KEY, guild_id=GUILD,
                                                    provider=provider))


class FakeKeys:
    """The provider the LLM client sees (stands for shades.own_key.GuildKeyStore)."""

    def __init__(self, grant):
        self.grant = grant
        self.failures = []

    async def lookup(self, guild_id):
        return self.grant if guild_id == GUILD else None

    async def report_failure(self, guild_id, provider, kind):
        self.failures.append((guild_id, provider, kind))
        self.grant = keys.GuildKeyGrant(**{**self.grant.__dict__, "usable": False})


class KeyAwareAdapter(StubAdapter):
    """Fails with ``own_error`` only for calls on a server key."""

    def __init__(self, provider, own_error=None):
        super().__init__(provider)
        self.own_error = own_error

    async def execute(self, spec):
        if spec.secret and self.own_error is not None:
            self.specs.append(spec)
            raise self.own_error
        return await super().execute(spec)


def _client(adapters, grant=None, *, log=None, cb=None, budget=1_000_000):
    redis = FakeRedis()
    tracker = BudgetTracker(redis, free_budget_micros=budget, premium_budget_micros=budget,
                            global_budget_micros=0, today=lambda: DAY)
    client = LLMClient(make_executor(adapters, log=log, cb=cb),
                       CatalogStore(None, _catalog()), tracker,
                       has_provider=lambda p: p in adapters, timeouts={"turn": 45.0})
    store = FakeKeys(grant) if grant else None
    client.set_guild_key_provider(store)
    return client, redis, store


def _req(role="turn", **over):
    return LLMRequest(**{"role": role, "messages": [{"role": "user", "content": "hi"}],
                         "guild_id": GUILD, "user_id": 7, "correlation_id": "turn-1",
                         **over})


# --------------------------------------------------------------------- crypto

class TestEncryption:
    def test_round_trip(self):
        blob = keys.encrypt_key(FAKE_KEY, guild_id=GUILD, provider="openai")
        assert FAKE_KEY.encode() not in blob
        assert keys.decrypt_key(blob, guild_id=GUILD, provider="openai") == FAKE_KEY

    def test_bound_to_guild_and_provider(self):
        blob = keys.encrypt_key(FAKE_KEY, guild_id=GUILD, provider="openai")
        with pytest.raises(Exception):
            keys.decrypt_key(blob, guild_id=GUILD + 1, provider="openai")
        with pytest.raises(Exception):
            keys.decrypt_key(blob, guild_id=GUILD, provider="other")

    def test_no_master_key_means_feature_off(self, monkeypatch):
        monkeypatch.delenv(keys.MASTER_KEY_ENV)
        assert not keys.enabled()
        with pytest.raises(keys.MasterKeyMissing):
            keys.encrypt_key(FAKE_KEY, guild_id=GUILD, provider="openai")
        monkeypatch.setenv(keys.MASTER_KEY_ENV, "c2hvcnQ=")  # 5 bytes
        assert keys.master_key() is None

    def test_grant_repr_hides_the_blob_and_key(self):
        grant = _grant()
        assert FAKE_KEY not in repr(grant) and "blob" not in repr(grant)

    def test_normalize_last4_redact(self):
        assert keys.normalize(f"  Bearer {FAKE_KEY} ") == FAKE_KEY
        for bad in ("", "short", "with space inside the key 1234567890", "é" * 30):
            with pytest.raises(keys.KeyFormatError):
                keys.normalize(bad)
        assert keys.last4(FAKE_KEY) == "WXYZ"
        text = keys.redact(f"Incorrect API key provided: {FAKE_KEY}. sk-other123456", FAKE_KEY)
        assert FAKE_KEY not in text and "sk-other" not in text

    def test_classify_failure(self):
        assert keys.classify_failure(ProviderError("p", 401)) == "auth"
        assert keys.classify_failure(ProviderError("p", 403)) == "auth"
        assert keys.classify_failure(ProviderError("p", 402)) == "credit"
        assert keys.classify_failure(ProviderError("p", 429, "insufficient_quota")) == "credit"
        assert keys.classify_failure(ProviderError("p", 500)) is None
        assert keys.classify_failure(ProviderError("p", 400, "bad request")) is None
        assert keys.classify_failure(TimeoutError()) is None


# --------------------------------------------------------------------- client

class TestClient:
    async def test_turn_uses_the_server_key_without_moddy_tier_or_budget(self):
        primary = StubAdapter("primary")
        client, redis, _ = _client({"primary": primary}, _grant())
        redis.kv[budget_key(GUILD, DAY)] = "990000"  # 99 %: tier 3 without a key
        resp = await client.complete(_req())
        spec = primary.specs[0]
        assert spec.secret == FAKE_KEY and spec.model == "m-full" and resp.tier == 1
        assert spec.rate_cost == {} and spec.metadata["own_key"] is True
        assert spec.metadata["pricing"] == {"in": 0, "out": 0, "cached_in": 0}
        assert resp.cost_micros == 0 and redis.kv[budget_key(GUILD, DAY)] == "990000"
        # server quotas (gateway guild quota) are still on the call
        assert spec.quota and spec.quota[0].key == str(GUILD)
        state = await client.tier_state(GUILD)
        assert state.tier == 1 and state.degraded_reason == "own_key"
        assert FAKE_KEY not in repr(spec)

    async def test_safety_roles_never_use_the_server_key(self):
        primary = StubAdapter("primary")
        client, _, _ = _client({"primary": primary}, _grant())
        await client.complete(_req(role="judge"))
        await client.moderate("text", guild_id=GUILD)
        assert all(s.secret is None for s in primary.specs)
        assert primary.specs[0].metadata["pricing"]["in"] > 0

    async def test_other_guild_and_other_provider_keep_moddy(self):
        primary = StubAdapter("primary")
        client, _, _ = _client({"primary": primary}, _grant(provider="openai"))
        await client.complete(_req())                    # catalogue provider differs
        await client.complete(_req(guild_id=GUILD + 1))  # no key there
        assert all(s.secret is None for s in primary.specs)

    async def test_revoked_key_falls_back_once_and_reports_once(self):
        primary = KeyAwareAdapter("primary", own_error=ProviderError("primary", 401, "nope"))
        client, redis, store = _client({"primary": primary}, _grant())
        resp = await client.complete(_req())
        assert resp.text == "hello" and primary.specs[-1].secret is None
        assert store.failures == [(GUILD, "primary", "auth")]
        # Moddy's path, with its tiers and its budget
        assert int(redis.kv[budget_key(GUILD, DAY)]) > 0
        await client.complete(_req())
        assert len(store.failures) == 1 and primary.specs[-1].secret is None

    async def test_credit_exhausted_with_pause(self):
        primary = KeyAwareAdapter("primary", own_error=ProviderError("primary", 402, ""))
        client, _, store = _client({"primary": primary}, _grant(on_failure="pause"))
        with pytest.raises(GuildKeyPausedError):
            await client.complete(_req())
        assert store.failures == [(GUILD, "primary", "credit")]
        assert await client.guild_key_paused(GUILD)
        n = len(primary.specs)
        with pytest.raises(GuildKeyPausedError):
            await client.complete(_req())
        assert len(primary.specs) == n  # paused: no call at all

    async def test_transient_error_does_not_switch(self):
        primary = KeyAwareAdapter("primary", own_error=ProviderError("primary", 503, "down"))
        client, _, store = _client({"primary": primary}, _grant())
        with pytest.raises(ProviderError):
            await client.complete(_req())
        assert store.failures == [] and store.grant.usable

    async def test_a_bad_server_key_never_opens_moddys_breaker(self):
        primary = KeyAwareAdapter("primary", own_error=ProviderError("primary", 503, "x"))
        cb = CircuitBreaker(failure_threshold=2, cooldown=60)
        client, _, _ = _client({"primary": primary}, _grant(), cb=cb)
        for _ in range(3):
            with pytest.raises(Exception):
                await client.complete(_req())
        cb.check("primary", "llm_complete")  # Moddy's breaker still closed

    async def test_no_hard_limit_reservation_on_a_server_key(self):
        primary = StubAdapter("primary")
        redis = FakeRedis()
        tracker = BudgetTracker(redis, free_budget_micros=1, premium_budget_micros=1,
                                global_budget_micros=0, today=lambda: DAY)
        client = LLMClient(make_executor({"primary": primary}, hard_limit=None),
                           CatalogStore(None, _catalog()), tracker,
                           has_provider=lambda p: True)
        client.set_guild_key_provider(FakeKeys(_grant()))
        assert (await client.complete(_req())).text == "hello"  # Moddy would refuse

    async def test_broken_lookup_means_moddy(self):
        class Broken:
            async def lookup(self, gid):
                raise RuntimeError("db down")

        primary = StubAdapter("primary")
        client, _, _ = _client({"primary": primary})
        client.set_guild_key_provider(Broken())
        await client.complete(_req())
        assert primary.specs[0].secret is None


# --------------------------------------------------------------------- masking

class _Resp:
    def __init__(self, status, text):
        self.status, self._text, self.headers = status, text, {}

    async def text(self):
        return self._text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class KeySession:
    """Accepts only Moddy's key on POST; echoes the bad key back like OpenAI."""

    closed = False

    def __init__(self, get_status=200):
        self.headers = []
        self.get_status = get_status

    def post(self, url, json=None, headers=None, **_kw):
        self.headers.append(headers)
        if headers:
            token = headers["Authorization"].split()[-1]
            return _Resp(401, '{"error": {"message": "Incorrect API key provided: %s"}}'
                         % token)
        return _Resp(200, '{"choices": [{"message": {"content": "hi"}, '
                          '"finish_reason": "stop"}], "usage": {}}')

    def get(self, url, headers=None, **_kw):
        self.headers.append(headers)
        return _Resp(self.get_status, f"bad key {headers['Authorization']}")


async def test_the_key_appears_in_no_log_trace_or_error(caplog):
    caplog.set_level(logging.DEBUG)
    adapter = OpenAICompatAdapter("primary", "moddy-key", "https://llm.example/v1")
    adapter._session = KeySession()
    log = RecordingLog()
    records, errors = [], []
    client, _, store = _client({"primary": adapter}, _grant(), log=log)
    client.set_telemetry_hook(records.append)
    resp = await client.complete(_req())           # 401 on the key -> fallback
    assert resp.text == "hi" and store.failures
    assert adapter._session.headers[0] == {"Authorization": f"Bearer {FAKE_KEY}"}
    assert adapter._session.headers[-1] is None    # Moddy's own session header
    # pause variant: the error that reaches the caller
    store.grant = _grant(on_failure="pause")
    try:
        await client.complete(_req())
    except Exception as exc:  # noqa: BLE001
        errors.append(f"{exc!r} {exc}")
    # transient 5xx body echoing the key
    adapter2 = OpenAICompatAdapter("primary", None, "https://llm.example/v1")

    class Echo5xx(KeySession):
        def post(self, url, json=None, headers=None, **_kw):
            return _Resp(500, f"upstream saw {FAKE_KEY}")

    adapter2._session = Echo5xx()
    client2, _, _ = _client({"primary": adapter2}, _grant(), log=log)
    try:
        await client2.complete(_req())
    except Exception as exc:  # noqa: BLE001
        errors.append(f"{exc!r} {exc}")
    assert errors
    dump = " ".join([caplog.text, repr(log.calls), repr(records), *errors])
    assert FAKE_KEY not in dump and FAKE_KEY[3:20] not in dump


async def test_check_key_through_the_gateway():
    adapter = OpenAICompatAdapter("openai", None, "https://llm.example/v1")
    adapter._session = KeySession(get_status=200)
    log = RecordingLog()
    client, _, _ = _client({"openai": adapter}, log=log)
    assert await client.check_key("openai", FAKE_KEY, guild_id=GUILD) == "ok"
    adapter._session = KeySession(get_status=401)
    assert await client.check_key("openai", FAKE_KEY, guild_id=GUILD) == "invalid"
    adapter._session = KeySession(get_status=503)
    assert await client.check_key("openai", FAKE_KEY, guild_id=GUILD) == "unavailable"
    assert await client.check_key("absent", FAKE_KEY, guild_id=GUILD) == "unavailable"
    assert log.calls and FAKE_KEY not in repr(log.calls)


# --------------------------------------------------------------------- shade side

class FakeAIKeys:
    def __init__(self):
        self.row = None
        self.marks = 0

    async def get(self, guild_id):
        return dict(self.row) if self.row else None

    async def upsert(self, *, guild_id, provider, encrypted_key, last4, author_id):
        self.row = {"guild_id": guild_id, "provider": provider, "encrypted_key": encrypted_key,
                    "last4": last4, "status": "valid", "failure_kind": None,
                    "last_validated_at": None, "author_id": author_id}

    async def mark_invalid(self, guild_id, provider, kind):
        if self.row and self.row["status"] == "valid":
            self.row.update(status="invalid", failure_kind=kind)
            self.marks += 1
            return True
        return False

    async def delete(self, guild_id):
        had, self.row = bool(self.row), None
        return had


class FakeManager:
    def __init__(self):
        self.config = {"state": "active"}
        self.saves = []

    async def get_module_config(self, guild_id, module_id):
        return dict(self.config)

    async def save_module_config(self, guild_id, module_id, config, actor_id=None, locale=None):
        self.saves.append(config)
        self.config = {**config, "state": "active"}
        return True, None


def _bot(check="ok"):
    async def check_key(provider, secret, *, guild_id, correlation_id=None):
        assert secret == FAKE_KEY
        return check

    sent = []

    class Notifs:
        async def send_dm(self, user, **kw):
            sent.append(kw)
            return SimpleNamespace(delivered=True)

    guild = SimpleNamespace(id=GUILD, owner_id=1, owner=SimpleNamespace(id=1), name="G")
    bot = SimpleNamespace(db=SimpleNamespace(ai_keys=FakeAIKeys()),
                          module_manager=FakeManager(), notifications=Notifs(),
                          gateway=SimpleNamespace(llm=SimpleNamespace(check_key=check_key)),
                          get_guild=lambda gid: guild if gid == GUILD else None)
    return bot, guild, sent


async def test_save_key_owner_only_checked_and_encrypted():
    from shades import own_key

    bot, guild, _ = _bot()
    assert await own_key.save_key(bot, guild, 2, FAKE_KEY) == "owner_only"
    assert await own_key.save_key(bot, guild, 1, "nope") == "invalid_format"
    assert bot.db.ai_keys.row is None
    assert await own_key.save_key(bot, guild, 1, FAKE_KEY) == "saved"
    row = bot.db.ai_keys.row
    assert FAKE_KEY.encode() not in row["encrypted_key"] and row["last4"] == "WXYZ"
    assert bot.module_manager.config["own_key"]["enabled"] is True
    assert "state" not in bot.module_manager.saves[-1]
    bad, guild2, _ = _bot(check="invalid")
    assert await own_key.save_key(bad, guild2, 1, FAKE_KEY) == "invalid"
    assert bad.db.ai_keys.row is None


async def test_save_key_disabled_without_master(monkeypatch):
    from shades import own_key

    monkeypatch.delenv(keys.MASTER_KEY_ENV)
    bot, guild, _ = _bot()
    assert await own_key.save_key(bot, guild, 1, FAKE_KEY) == "disabled"


async def test_store_lookup_and_one_notification_per_switch(monkeypatch):
    from shades import own_key
    import modules.shades as shades_module

    bot, guild, sent = _bot()
    await own_key.save_key(bot, guild, 1, FAKE_KEY)
    settings = {"own_key": {"enabled": True, "on_failure": "pause"}}
    monkeypatch.setattr(shades_module, "cached_settings",
                        lambda b, gid: settings if gid == GUILD else None)
    store = own_key.GuildKeyStore(bot)
    grant = await store.lookup(GUILD)
    assert grant.usable and grant.reveal() == FAKE_KEY and grant.on_failure == "pause"
    assert await store.lookup(GUILD + 1) is None  # Shades off there
    await store.report_failure(GUILD, "openai", "auth")
    await store.report_failure(GUILD, "openai", "auth")
    assert len(sent) == 1 and bot.db.ai_keys.marks == 1
    body = sent[0]["content"].body
    assert FAKE_KEY not in body and FAKE_KEY not in repr(sent)
    assert (await store.lookup(GUILD)).paused
    settings["own_key"]["enabled"] = False
    assert await store.lookup(GUILD) is None


def test_settings_validation():
    from shades import own_key

    assert own_key.settings_of({}) == (False, "fallback")
    assert own_key.settings_of({"own_key": {"enabled": True, "on_failure": "pause"}}) == (
        True, "pause")
    assert own_key.settings_of({"own_key": {"on_failure": "explode"}}) == (False, "fallback")
    for bad in ([], {"enabled": "yes"}, {"on_failure": "x"}):
        with pytest.raises(own_key.OwnKeyError):
            own_key.validate_settings(bad)


# --------------------------------------------------------------------- panel

def test_panel_shows_last4_only_and_shell_is_persistent():
    from modules.configs.shades_own_key_config import (OwnKeyModal, ShadesOwnKeyView,
                                                       status_text)

    shell = ShadesOwnKeyView()
    assert shell.timeout is None and shell.is_persistent()
    state = {"available": True, "row": {"provider": "openai", "last4": "WXYZ",
                                        "status": "invalid", "failure_kind": "credit"}}
    text = status_text(state, {"own_key": {"enabled": True}}, "en-US")
    assert "WXYZ" in text and FAKE_KEY not in text
    view = ShadesOwnKeyView(SimpleNamespace(), "fr", config={}, state={"available": False})
    assert all(getattr(c, "disabled", False) for c in view.walk_children()
               if getattr(c, "custom_id", "").startswith("moddy:shades:ownkey:")
               and not c.custom_id.endswith(":back"))
    modal = OwnKeyModal("en-US")
    assert modal.key.default in (None, "")
