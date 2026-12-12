"""Pay-as-you-go credits, bot side (P2-19, PLAN §14.5): reserve / settle, order
free → credits, non-billed roles, caps + fallback, alerts once, rebuild from the
ledger, top-ups, quality → catalogue, fail-closed, panel."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from gateway.llm.catalog import CATALOG_PATH, Catalog
from gateway.llm.types import Usage
from shades import credits
from shades.eval.memredis import FakeRedis
from tests.shades.conftest import BrokenRedis
from tests.shades.shade_fakes import GUILD, FakeLLM, call_shade, make_bot, perceived

PAYER = 777
CATALOG = Catalog.from_dict(json.loads(CATALOG_PATH.read_text(encoding="utf-8")))


@pytest.fixture(autouse=True)
def switch_on(monkeypatch):
    monkeypatch.setenv(credits.ENABLED_ENV, "true")
    monkeypatch.setenv(credits.RATE_ENV, "1")


class CreditRedis(FakeRedis):
    """FakeRedis + the two credit scripts, each one atomic step (like Redis)."""

    async def eval(self, script, numkeys, *args):
        keys, argv = list(args[:numkeys]), [int(a) for a in args[numkeys:]]
        await asyncio.sleep(0)   # concurrent callers interleave between scripts
        if script == credits.RESERVE_LUA:
            return credits.apply_reserve(self.values, keys, argv[0], argv[1], argv[2])
        if script == credits.SETTLE_LUA:
            return credits.apply_settle(self.values, keys, argv[0], argv[1])
        raise AssertionError("unknown script")


class FakeCreditsRepo:
    def __init__(self, account=None):
        self.account = account
        self.ledger = []
        self.reference = None
        self.fail_debit = False

    async def get_account(self, guild_id):
        return dict(self.account) if self.account else None

    async def active_guilds(self):
        return [GUILD] if self.account and self.account["status"] == "active" else []

    async def set_reference_balance(self, guild_id, balance):
        self.reference = balance

    async def append_debit(self, **row):
        if self.fail_debit:
            raise ConnectionError("db down")
        self.ledger.append({"kind": "debit", **row, "credits_micros": -row["credits_micros"]})

    async def append_topup(self, *, guild_id, credits_micros, external_id, payer_user_id):
        if any(r.get("external_id") == external_id for r in self.ledger):
            return False
        self.ledger.append({"kind": "topup", "credits_micros": credits_micros,
                            "external_id": external_id})
        return True

    async def totals(self, guild_id, now=None):
        debits = -sum(r["credits_micros"] for r in self.ledger if r["kind"] == "debit")
        return {"balance": sum(r["credits_micros"] for r in self.ledger), "day": debits,
                "month": debits}

    async def per_day(self, guild_id, days=7):
        return []

    async def per_usage(self, guild_id, days=30):
        return {}

    async def average_debit(self, guild_id, days=30):
        return None


def account(**over):
    row = {"guild_id": GUILD, "payer_user_id": PAYER, "status": "active",
           "quality": "maximum", "daily_cap_micros": None, "monthly_cap_micros": None,
           "low_balance_micros": None}
    row.update(over)
    return row


class Notifier:
    def __init__(self):
        self.sent = []

    async def send_dm(self, user, *, content, source, variables, locale):
        self.sent.append((content.template_id, variables))
        return SimpleNamespace(delivered=True)


class CatalogLLM(FakeLLM):
    """FakeLLM with a catalogue, and the client's meter behaviour."""

    def __init__(self, *a, cost=1_000, **kw):
        super().__init__(*a, **kw)
        self.cost = cost
        self.tiers = []

    async def catalog(self):
        return CATALOG

    async def complete(self, req):
        from gateway.clients.llm import CREDIT_METER
        meter = CREDIT_METER.get()
        tier = (meter.tier_for(req.role, req.guild_id) if meter else None) or self.tier
        self.tiers.append((req.role, tier))
        resp = await super().complete(req)
        if meter is not None:
            meter.charge(req.role, req.guild_id, tier, "m", Usage(input_tokens=10,
                                                                   output_tokens=5), self.cost)
        return resp


async def funded(redis, repo, amount=10_000_000):
    repo.ledger.append({"kind": "topup", "credits_micros": amount, "external_id": "pi_1"})
    bot = SimpleNamespace(db=SimpleNamespace(credits=repo), redis=redis, spawn=_run,
                          get_guild=lambda gid: None)
    await credits.rebuild(bot, redis, GUILD)
    return bot


_pending = []


def _run(coro, name=None):
    _pending.append(coro)


async def _drain():
    while _pending:
        await _pending.pop(0)


# --------------------------------------------------------------------------- core

def test_switch_and_rate(monkeypatch):
    assert credits.enabled()
    monkeypatch.setenv(credits.RATE_ENV, "")
    assert not credits.enabled() and credits.rate() is None
    for bad in ("0", "-1", "abc", "nan"):
        monkeypatch.setenv(credits.RATE_ENV, bad)
        assert not credits.enabled()
    monkeypatch.setenv(credits.RATE_ENV, "1.5")
    monkeypatch.setenv(credits.ENABLED_ENV, "false")
    assert not credits.enabled()
    assert credits.to_credits(3, credits.Fraction(3, 2)) == 5   # rounded up


def test_quality_levels_map_to_catalogue_models():
    assert credits.quality_tier("maximum") == 1
    assert credits.quality_tier("balanced") == 2
    assert credits.quality_tier("economy") == 3
    assert credits.quality_tier("nonsense") == 2
    models = {q: CATALOG.resolve("turn", credits.quality_tier(q)).model
              for q in credits.QUALITY_TIERS}
    assert models["maximum"] == CATALOG.resolve("turn", 1).model
    assert models["economy"] == CATALOG.resolve("turn", 3).model


async def test_concurrent_reservations_never_exceed_the_balance():
    redis, repo = CreditRedis(), FakeCreditsRepo(account())
    bot = await funded(redis, repo, amount=0)
    bound = await credits.turn_bound(CatalogLLM(), 1)
    redis.values[credits.balance_key(GUILD)] = bound * 3 + bound // 2   # room for 3 turns
    llm = CatalogLLM()
    results = await asyncio.gather(*[credits.reserve_turn(bot, redis, llm, GUILD, 4)
                                     for _ in range(20)])
    granted = [r for r in results if r is not None]
    assert len(granted) == 3
    assert int(redis.values[credits.reserved_key(GUILD)]) == bound * 3
    for res in granted:
        res.meter.provider_cost = bound * 10           # far above: capped at the reservation
        await credits.settle(bot, redis, res)
    assert int(redis.values[credits.balance_key(GUILD)]) == bound // 2
    assert int(redis.values[credits.reserved_key(GUILD)]) == 0
    assert sum(-r["credits_micros"] for r in repo.ledger if r["kind"] == "debit") == bound * 3


async def test_free_first_then_credits():
    redis, repo = CreditRedis(), FakeCreditsRepo(account(quality="balanced"))
    bot = await funded(redis, repo)
    llm = CatalogLLM()
    assert await credits.reserve_turn(bot, redis, llm, GUILD, 1) is None   # free covers it
    assert await credits.reserve_turn(bot, redis, llm, GUILD, 2) is None   # same quality
    res = await credits.reserve_turn(bot, redis, llm, GUILD, 3)
    assert res is not None and res.tier == 2
    assert await credits.paid_tier(redis, GUILD, 5) == 2
    assert await credits.paid_tier(redis, GUILD, 2) is None


def test_meter_bills_only_billable_roles_of_its_server():
    meter = credits.Meter(GUILD, 1, max_calls=2)
    for role in ("judge", "moderation", "gate", "gate_initiative"):
        assert meter.tier_for(role, GUILD) is None
        assert not meter.charge(role, GUILD, 1, "m", Usage(), 500)
    assert meter.tier_for("turn", GUILD + 1) is None
    assert meter.tier_for("turn", GUILD) == 1 and meter.tier_for("memory_extract", GUILD) == 1
    assert meter.tier_for("turn", GUILD) is None              # reservation used up
    assert not meter.charge("turn", GUILD, 3, "m", Usage(), 500)   # free tier call
    assert meter.charge("turn", GUILD, 1, "m", Usage(input_tokens=4), 500)
    assert meter.provider_cost == 500 and meter.by_role == {"turn": 500}
    meter.closed = True
    assert not meter.charge("turn", GUILD, 1, "m", Usage(), 500)


async def test_client_runs_paid_calls_at_the_meter_tier_off_the_free_budget():
    from gateway.clients.llm import CREDIT_METER
    from gateway.llm.tiers import budget_key
    from tests.gateway.llm.test_llm_client import DAY, StubAdapter, _client, _req

    primary = StubAdapter("primary")
    client, redis = _client({"primary": primary})
    redis.kv[budget_key(42, DAY)] = "900000"                   # free tier 3
    meter = credits.Meter(42, 1)
    token = CREDIT_METER.set(meter)
    try:
        resp = await client.complete(_req())
        judge = await client.complete(_req(role="judge"))
        await client.moderate("hello", guild_id=42)
    finally:
        CREDIT_METER.reset(token)
    assert resp.tier == 1 and primary.specs[0].model == "m-full"
    assert meter.provider_cost == resp.cost_micros and meter.by_role == {"turn": resp.cost_micros}
    # Only the judge (not billed, Moddy pays) reached the free budget.
    assert int(redis.kv[budget_key(42, DAY)]) == 900000 + judge.cost_micros
    # Outside a paid turn: unchanged behaviour.
    assert (await client.complete(_req())).tier == 3


async def test_caps_fall_back_to_free_and_alert_once():
    # Caps derived from the catalogue's worst case (rate 1: credits = micro-dollars),
    # so the test does not depend on which models the catalogue names.
    bound = await credits.turn_bound(CatalogLLM(), credits.quality_tier(account()["quality"]))
    day_cap = bound * 10 // 7                      # one turn fits, at 70 % of the cap
    redis, repo = CreditRedis(), FakeCreditsRepo(account(daily_cap_micros=day_cap,
                                                         monthly_cap_micros=day_cap * 100))
    bot = await funded(redis, repo)
    notifier = Notifier()
    bot.notifications = notifier
    bot.get_guild = lambda gid: SimpleNamespace(id=GUILD, name="Test server")
    bot.get_user = lambda uid: SimpleNamespace(id=uid)

    async def locale(bot, guild):
        return "fr"

    import utils.guild_language as gl
    old, gl.guild_locale = gl.guild_locale, locale
    try:
        llm = CatalogLLM()
        res = await credits.reserve_turn(bot, redis, llm, GUILD, 4)
        assert res is not None
        res.meter.provider_cost = day_cap * 58 // 100           # 58 % of the day cap
        await credits.settle(bot, redis, res)
        await _drain()
        assert [s[0] for s in notifier.sent] == ["shades.credits.cap_day"]
        # Worst case no longer fits under the day cap: free behaviour + 100 % alert.
        assert await credits.reserve_turn(bot, redis, llm, GUILD, 4) is None
        await _drain()
        assert await credits.reserve_turn(bot, redis, llm, GUILD, 4) is None
        await _drain()
        assert [s[1]["pct"] for s in notifier.sent] == ["50", "100"]   # once each
    finally:
        gl.guild_locale = old


def test_thresholds_crossed():
    assert credits.crossed(49, 100) == []
    assert credits.crossed(80, 100) == [50, 80]
    assert credits.crossed(150, 100) == [50, 80, 100]
    assert credits.crossed(10, None) == []


async def test_rebuild_from_the_ledger_and_drift():
    redis, repo = CreditRedis(), FakeCreditsRepo(account(quality="economy"))
    bot = await funded(redis, repo, amount=5_000_000)
    repo.ledger.append({"kind": "debit", "credits_micros": -1_000_000})
    redis.values[credits.balance_key(GUILD)] = 9_999_999       # a stale / wrong cache
    report = await credits.verify(bot, redis, GUILD)
    assert report == {"ok": True, "balance": 4_000_000, "drift": 5_999_999}
    assert int(redis.values[credits.balance_key(GUILD)]) == 4_000_000
    assert repo.reference == 4_000_000
    assert credits.Account.loads(GUILD, redis.values[credits.account_key(GUILD)]).quality \
        == "economy"
    repo.account["status"] = "suspended"
    assert await credits.rebuild(bot, redis, GUILD) is None
    assert credits.account_key(GUILD) not in redis.values      # closed


async def test_topup_event_is_recorded_once_and_rebuilds():
    redis, repo = CreditRedis(), FakeCreditsRepo(account())
    bot = SimpleNamespace(db=SimpleNamespace(credits=repo), redis=redis)
    redis.values[credits.low_alert_key(GUILD)] = "1"
    event = {"type": "shades_credits_topup", "user_id": str(PAYER), "guild_id": str(GUILD),
             "external_id": "pi_42", "credits_micros": 3_000_000}
    assert await credits.handle_event(bot, event) == "ok"
    assert await credits.handle_event(bot, event) == "ok"      # replayed: idempotent
    assert int(redis.values[credits.balance_key(GUILD)]) == 3_000_000
    assert credits.low_alert_key(GUILD) not in redis.values
    assert await credits.handle_event(bot, {**event, "credits_micros": -5}) == "invalid"
    assert await credits.handle_event(bot, {"type": "shades_credits_account",
                                            "guild_id": "x"}) == "invalid"


async def test_fails_closed(monkeypatch):
    llm = CatalogLLM()
    repo = FakeCreditsRepo(account())
    bot = SimpleNamespace(db=SimpleNamespace(credits=repo), spawn=_run)
    # Redis down: no paid turn, no exception.
    assert await credits.reserve_turn(bot, BrokenRedis(), llm, GUILD, 4) is None
    assert await credits.paid_tier(BrokenRedis(), GUILD, 4) is None
    # No cached account: closed, and a rebuild is scheduled.
    redis = CreditRedis()
    assert await credits.reserve_turn(bot, redis, llm, GUILD, 4) is None
    await _drain()
    assert credits.account_key(GUILD) in redis.values
    # A ledger write that fails: hold, no more paid turns.
    bot = await funded(redis, repo)
    repo.fail_debit = True
    res = await credits.reserve_turn(bot, redis, llm, GUILD, 4)
    res.meter.provider_cost = 1_000
    await credits.settle(bot, redis, res)
    await _drain()
    assert credits.hold_key(GUILD) in redis.values
    assert await credits.reserve_turn(bot, redis, llm, GUILD, 4) is None
    # Switch off: nothing at all.
    monkeypatch.setenv(credits.ENABLED_ENV, "false")
    del redis.values[credits.hold_key(GUILD)]
    assert await credits.reserve_turn(bot, redis, llm, GUILD, 4) is None
    assert await credits.handle_event(bot, {"type": "shades_credits_topup"}) == "disabled"


# --------------------------------------------------------------------------- the turn

@pytest.fixture
def shades_on():
    import config
    old = (getattr(config, "SHADES_GUILD_IDS", ()), getattr(config, "SHADES_ENABLED", False))
    config.SHADES_GUILD_IDS, config.SHADES_ENABLED = [GUILD], True
    yield
    config.SHADES_GUILD_IDS, config.SHADES_ENABLED = old


async def test_a_degraded_server_with_credits_gets_a_paid_turn(shades_on):
    redis, repo = CreditRedis(), FakeCreditsRepo(account(quality="maximum"))
    llm = CatalogLLM(turn=["Salut !", "Re."], tier=5, cost=2_000)
    bot = make_bot(redis, llm)
    bot.db.credits = repo
    repo.ledger.append({"kind": "topup", "credits_micros": 10_000_000, "external_id": "pi"})
    await credits.rebuild(bot, redis, GUILD)
    d = await call_shade(bot, perceived(100, "Moddy, salut"))
    assert d["outcome"] == "reply" and d["credits"]["tier"] == 1
    assert d["credits"]["charged"] == 2_000
    assert ("turn", 1) in llm.tiers
    assert int(redis.values[credits.balance_key(GUILD)]) == 10_000_000 - 2_000
    assert repo.ledger[-1]["usage"] == {"conversation": 2_000}
    # Balance gone: back to the free behaviour (tier 5 = the pause), never a crash.
    redis.values[credits.balance_key(GUILD)] = 0
    d = await call_shade(bot, perceived(101, "Moddy, encore"))
    assert "credits" not in d and d["outcome"] == "notice_pause"


async def test_switch_off_changes_nothing_in_a_turn(shades_on, monkeypatch):
    monkeypatch.setenv(credits.ENABLED_ENV, "")
    redis = CreditRedis()
    llm = CatalogLLM(turn=["Salut !"], tier=3)
    bot = make_bot(redis, llm)
    d = await call_shade(bot, perceived(100, "Moddy, salut"))
    assert d["outcome"] == "reply" and "credits" not in d
    assert not any(k.startswith("shades:credits:") for k in redis.values)


# --------------------------------------------------------------------------- panel

@pytest.mark.parametrize("locale", ["fr", "en-US", "es-ES", "pt-BR", "de"])
def test_panel_text_in_every_locale(locale):
    from modules.configs.shades_credits_config import ShadesCreditsView, amount, overview_text

    assert amount(12_345_678) == "12.34" and amount(None) == "0.00"
    data = {"account": account(daily_cap_micros=2_000_000), "balance": 1_500_000,
            "day": 500_000, "month": 700_000, "average": 3_000,
            "per_day": [{"day": "2026-12-11", "credits": 500_000, "turns": 12}],
            "per_usage": {"conversation": 400_000, "memory": 100_000}}
    text = overview_text(data, locale)
    assert "`1.50`" in text and "`0.50` / `2.00`" in text and f"<@{PAYER}>" in text
    assert "{" not in text
    for empty in (None, {"account": None}):
        assert "{" not in overview_text(empty, locale)
    ShadesCreditsView(None, locale, data=data)
    ShadesCreditsView()   # the persistent shell
