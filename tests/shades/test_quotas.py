"""Server quotas per member and per role (P2-17, PLAN §5.4)."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from shades import quotas
from shades.config import parse_config
from shades.eval.memredis import FakeRedis

from tests.shades.conftest import BrokenRedis
from tests.shades.shade_fakes import (ALICE, BOB, GUILD, FakeLLM, call_shade, make_bot,
                                      perceived)

VIP, NEW, SPAM, MEMBERS, MODS = 501, 502, 503, 504, 505
PARIS = ZoneInfo("Europe/Paris")
NOW = datetime(2026, 12, 11, 15, 0, tzinfo=PARIS).timestamp()


class EvalRedis(FakeRedis):
    """FakeRedis + the two quota scripts, each run as one atomic step (like Redis)."""

    def __init__(self):
        super().__init__()
        self.peak = {}

    async def eval(self, script, numkeys, *args):
        keys, argv = list(args[:numkeys]), list(args[numkeys:])
        await asyncio.sleep(0)  # let concurrent callers interleave between scripts
        if script == quotas.RESERVE_LUA:
            out = quotas.apply_reserve(self.values, keys, [int(a) for a in argv[2:]],
                                       int(argv[0]))
            for k in keys:
                self.peak[k] = max(self.peak.get(k, 0), int(self.values.get(k, 0)))
            return out
        if script == quotas.RELEASE_LUA:
            return quotas.apply_release(self.values, keys, int(argv[0]))
        raise AssertionError("unknown script")


def settings(**kw):
    raw = {"default_per_member": 30, "per_member_by_role": {str(VIP): 100, str(NEW): 5},
           "role_caps": {str(SPAM): 0}, "role_pools": {str(MEMBERS): 500}}
    raw.update(kw)
    return quotas.parse(raw)


def member(uid=ALICE, roles=(), manage=False):
    return SimpleNamespace(id=uid, roles=[SimpleNamespace(id=r) for r in roles],
                           guild_permissions=SimpleNamespace(manage_guild=manage,
                                                             administrator=False))


GUILD_OBJ = SimpleNamespace(id=GUILD, owner_id=1)


@pytest.fixture(autouse=True)
def _clear_memory():
    quotas._MEMORY.clear()
    yield
    quotas._MEMORY.clear()


# --------------------------------------------------------------------------- rule

def test_default_limit_applies_without_role():
    assert quotas.combine(settings(), []) == quotas.Limits(individual=30)


def test_role_limit_replaces_default_even_when_lower():
    assert quotas.combine(settings(), [NEW]).individual == 5


def test_most_generous_role_limit_wins():
    assert quotas.combine(settings(), [NEW, VIP]).individual == 100


def test_cap_always_wins():
    limits = quotas.combine(settings(), [VIP, SPAM])
    assert limits.individual == 0 and limits.capped
    capped = quotas.combine(settings(role_caps={str(SPAM): 3}), [VIP, SPAM])
    assert capped.individual == 3 and capped.capped


def test_cap_above_limit_changes_nothing():
    limits = quotas.combine(settings(role_caps={str(SPAM): 50}), [SPAM])
    assert limits.individual == 30 and not limits.capped


def test_cap_applies_with_no_default():
    limits = quotas.combine(settings(default_per_member=None, role_caps={str(SPAM): 3}), [SPAM])
    assert limits.individual == 3


def test_every_pool_of_the_member_applies():
    s = settings(role_pools={str(MEMBERS): 500, str(VIP): 50})
    assert quotas.combine(s, [VIP, MEMBERS]).pools == ((VIP, 50), (MEMBERS, 500))
    assert quotas.combine(s, []).pools == ()


def test_exempt_has_no_limit():
    limits = quotas.combine(settings(), [SPAM], exempt=True)
    assert limits.exempt and limits.unlimited


def test_no_limit_at_all_is_unlimited():
    s = quotas.parse({"default_per_member": None})
    assert quotas.combine(s, []).unlimited


def test_exempt_owner_commanders_and_roles():
    s = settings()
    assert quotas.is_exempt(s, member(uid=1), GUILD_OBJ)                # owner
    assert quotas.is_exempt(s, member(manage=True), GUILD_OBJ)          # commanders (perms)
    assert not quotas.is_exempt(s, member(), GUILD_OBJ)
    assert not quotas.is_exempt(s, member(manage=True), GUILD_OBJ,
                                {"mode": "roles", "roles": [str(MODS)]})
    assert quotas.is_exempt(s, member(roles=[MODS], manage=True), GUILD_OBJ,
                            {"mode": "roles", "roles": [str(MODS)]})
    chosen = settings(exempt_roles=[str(MODS)])
    assert quotas.is_exempt(chosen, member(roles=[MODS]), GUILD_OBJ)
    assert not quotas.is_exempt(chosen, member(manage=True), GUILD_OBJ)   # chosen replace


# --------------------------------------------------------------------------- config

@pytest.mark.parametrize("raw", [
    {"period": "week"}, {"default_per_member": -1}, {"default_per_member": "30"},
    {"default_per_member": True}, {"role_caps": {"abc": 1}}, {"role_pools": {"1": 100001}},
    {"exempt_roles": ["x"]}, {"per_member_by_role": {str(i): 1 for i in range(26)}}, [],
])
def test_invalid_config_is_refused(raw):
    with pytest.raises(quotas.QuotaError):
        quotas.parse(raw)


def test_unknown_timezone_is_refused():
    with pytest.raises(quotas.QuotaError) as exc:
        quotas.parse({"timezone": "Mars/Olympus"})
    assert exc.value.code == "invalid_timezone"


def test_absent_key_is_the_plan_default_and_round_trips():
    assert quotas.parse(None).default_per_member == 30
    s = settings(timezone="Europe/Paris", period="hour")
    assert quotas.parse(quotas.to_storage(s)) == s
    cfg = parse_config({"state": "active", "member_quotas": quotas.to_storage(s)})
    assert quotas.from_config(cfg) == s
    assert quotas.from_config({"member_quotas": {"period": "bad"}}) == quotas.Settings()


# --------------------------------------------------------------------------- periods

def test_day_resets_at_server_midnight():
    late = datetime(2026, 12, 11, 23, 30, tzinfo=PARIS).timestamp()
    assert quotas.period_id("day", "Europe/Paris", late) == "20261211"
    assert quotas.period_id("day", "UTC", late) == "20261211"
    after = datetime(2026, 12, 12, 0, 30, tzinfo=PARIS).timestamp()   # 23:30 UTC
    assert quotas.period_id("day", "Europe/Paris", after) == "20261212"
    assert quotas.period_id("day", "UTC", after) == "20261211"
    assert quotas.seconds_left("day", "Europe/Paris", late) == 1800


def test_hour_period():
    t = datetime(2026, 12, 11, 14, 45, tzinfo=PARIS).timestamp()
    assert quotas.period_id("hour", "Europe/Paris", t) == "2026121114"
    assert quotas.seconds_left("hour", "Europe/Paris", t) == 900


async def test_counters_expire_at_reset():
    redis = EvalRedis()
    q = await quotas.reserve_turn(redis, settings(timezone="Europe/Paris"), GUILD_OBJ,
                                  member(), ALICE, now=NOW)
    assert q.reserved
    assert q.keys[0] == f"shades:q:{GUILD}:m:{ALICE}:20261211"
    assert q.keys[-1] == f"shades:q:{GUILD}:t:20261211"
    assert q.ttl == 9 * 3600 + quotas.TTL_MARGIN_S


# --------------------------------------------------------------------------- reservation

async def test_the_exact_scenario_of_the_brief():
    """30 / day per member, @VIP 100, @Spammeur IA 0, @Membres 500 shared."""
    redis = EvalRedis()
    s = settings()

    async def run(uid, roles, n):
        ok = 0
        for _ in range(n):
            q = await quotas.reserve_turn(redis, s, GUILD_OBJ, member(uid, roles), uid, now=NOW)
            ok += q.reserved
        return ok

    assert await run(ALICE, [MEMBERS], 40) == 30
    assert await run(BOB, [MEMBERS, VIP], 120) == 100
    assert await run(7, [MEMBERS, VIP, SPAM], 5) == 0
    q = await quotas.reserve_turn(redis, s, GUILD_OBJ, member(7, [SPAM]), 7, now=NOW)
    assert q.full == "cap" and not q.allowed
    # The shared pool: 130 used, 370 left for the other members.
    total = 0
    for uid in range(1000, 1020):
        total += await run(uid, [MEMBERS], 30)
    assert total == 370
    q = await quotas.reserve_turn(redis, s, GUILD_OBJ, member(2000, [MEMBERS]), 2000, now=NOW)
    assert q.full == f"pool:{MEMBERS}"
    usage = await quotas.usage(redis, GUILD, s, now=NOW)
    assert usage == {"total": 500, "pools": {MEMBERS: 500}}


async def test_concurrent_turns_never_pass_a_shared_pool():
    redis = EvalRedis()
    s = quotas.parse({"default_per_member": None, "role_pools": {str(MEMBERS): 10}})
    results = await asyncio.gather(*[
        quotas.reserve_turn(redis, s, GUILD_OBJ, member(uid, [MEMBERS]), uid, now=NOW)
        for uid in range(100, 160)])
    assert sum(q.reserved for q in results) == 10
    assert redis.peak[quotas.pool_key(GUILD, MEMBERS, "20261211")] == 10


async def test_refused_reservation_increments_nothing():
    redis = EvalRedis()
    s = quotas.parse({"default_per_member": 1, "role_pools": {str(MEMBERS): 5}})
    await quotas.reserve_turn(redis, s, GUILD_OBJ, member(roles=[MEMBERS]), ALICE, now=NOW)
    q = await quotas.reserve_turn(redis, s, GUILD_OBJ, member(roles=[MEMBERS]), ALICE, now=NOW)
    assert q.full == "member"
    assert redis.values[quotas.pool_key(GUILD, MEMBERS, "20261211")] == 1


async def test_settle_gives_back_a_turn_that_did_not_answer():
    redis = EvalRedis()
    s = quotas.parse({"default_per_member": 1})
    q = await quotas.reserve_turn(redis, s, GUILD_OBJ, member(), ALICE, now=NOW)
    await quotas.settle(redis, q, "silence")
    q = await quotas.reserve_turn(redis, s, GUILD_OBJ, member(), ALICE, now=NOW)
    assert q.reserved
    await quotas.settle(redis, q, "reply")
    q = await quotas.reserve_turn(redis, s, GUILD_OBJ, member(), ALICE, now=NOW)
    assert not q.allowed


async def test_redis_down_falls_back_to_a_bounded_memory_rule():
    s = quotas.parse({"default_per_member": 2})
    got = [await quotas.reserve_turn(BrokenRedis(), s, GUILD_OBJ, member(), ALICE, now=NOW)
           for _ in range(3)]
    assert [q.reserved for q in got] == [True, True, False]
    assert got[0].in_memory and got[2].record()["memory"]
    for i in range(quotas.MEMORY_SIZE + 10):
        quotas._MEMORY[f"k{i}"] = 1
    assert len(quotas._MEMORY) == quotas.MEMORY_SIZE


async def test_notice_is_sent_once_per_period():
    redis = EvalRedis()
    s = quotas.parse({"default_per_member": 0})
    q = await quotas.reserve_turn(redis, s, GUILD_OBJ, member(), ALICE, now=NOW)
    assert not q.allowed
    assert await quotas.notice_due(redis, q) is True
    assert await quotas.notice_due(redis, q) is False


def test_exceptions():
    assert quotas.is_exception("n'importe quoi", distress=True)
    assert quotas.is_exception("efface mes données stp")
    assert quotas.is_exception("je veux signaler quelque chose au staff")
    assert not quotas.is_exception("raconte-moi une histoire")


async def test_remaining():
    redis = EvalRedis()
    s = settings()
    for _ in range(4):
        await quotas.reserve_turn(redis, s, GUILD_OBJ, member(roles=[MEMBERS]), ALICE, now=NOW)
    left = await quotas.remaining(redis, s, GUILD_OBJ, member(roles=[MEMBERS]), ALICE, now=NOW)
    assert left["member"] == {"used": 4, "limit": 30, "left": 26}
    assert left["pools"][0]["left"] == 496 and left["left"] == 26
    owner = await quotas.remaining(redis, s, GUILD_OBJ, member(uid=1), 1, now=NOW)
    assert owner["unlimited"] and owner["exempt"]


async def test_left_action():
    from actions.spec import ActionContext, Actor

    redis = EvalRedis()
    bot = SimpleNamespace(redis=redis)
    ctx = ActionContext(bot=bot, guild=GUILD_OBJ, channel=None,
                        actor=Actor("shade", member=member(), user_id=ALICE))
    result = await quotas.left_action(ctx, None)
    assert result.status == "ok" and result.data["member"]["left"] == 30
    nobody = ActionContext(bot=bot, guild=GUILD_OBJ, channel=None, actor=Actor("shade"))
    assert (await quotas.left_action(nobody, None)).status == "refused"


def test_left_action_is_declared_read():
    from actions import registry
    from actions.spec import Risk

    registry.load()
    spec = registry.get("quota.left")
    assert spec is not None and spec.risk == Risk.READ and set(spec.surfaces) == {"shade"}


# --------------------------------------------------------------------------- the turn

@pytest.fixture
def shades_on():
    import config
    old = (getattr(config, "SHADES_GUILD_IDS", ()), getattr(config, "SHADES_ENABLED", False))
    config.SHADES_GUILD_IDS, config.SHADES_ENABLED = (GUILD,), True
    yield
    config.SHADES_GUILD_IDS, config.SHADES_ENABLED = old


def quota_bot(redis, llm, raw, *, roles=()):
    bot = make_bot(redis, llm)
    module = SimpleNamespace(enabled=True,
                             settings=parse_config({"state": "active", "member_quotas": raw}))
    bot.module_manager = SimpleNamespace(active_modules={GUILD: {"shades": module}})
    who = member(roles=roles)
    bot.guild.owner_id = 1
    bot.guild.get_member = lambda uid: who if uid == ALICE else None
    return bot


async def test_turn_limit_reached_says_it_once_then_silence(shades_on):
    redis = EvalRedis()
    llm = FakeLLM(turn=["Salut !", "Encore là."])
    bot = quota_bot(redis, llm, {"default_per_member": 1})
    d = await call_shade(bot, perceived(100, "Moddy, salut"))
    assert d["outcome"] == "reply"
    d = await call_shade(bot, perceived(101, "Moddy, tu fais quoi ?"))
    assert d["outcome"] == "quota_notice" and d["quota"]["full"] == "member"
    from utils.i18n import t
    phrases = {t("shades.voice.quota_day", locale=loc) for loc in ("fr", "en-US", "es-ES",
                                                                   "pt-BR", "de")}
    assert bot.channel.sent[-1]["content"] in phrases
    count = len(bot.channel.sent)
    d = await call_shade(bot, perceived(102, "Moddy, réponds-moi"))
    assert d["outcome"] == "quota" and len(bot.channel.sent) == count
    assert len(llm.by_role("turn")) == 1                       # no model call over the limit
    assert redis.values.get(f"shades:watch:count:{GUILD}:cost") == 1


async def test_turn_distress_and_privacy_pass_a_reached_limit(shades_on):
    redis = EvalRedis()
    llm = FakeLLM(turn=["Je suis là. Tu veux en parler ?", "Je t'explique."])
    llm.moderation = lambda text, feature: {"self-harm": 0.9} if "plus envie" in text else {}
    bot = quota_bot(redis, llm, {"default_per_member": 0})
    d = await call_shade(bot, perceived(100, "Moddy, j'ai plus envie de rien"))
    assert d["outcome"] == "reply" and d["quota"].get("exception")
    d = await call_shade(bot, perceived(101, "Moddy, efface mes données"))
    assert d["outcome"] == "reply" and d["quota"].get("exception")


async def test_turn_exempt_and_unconfigured_servers(shades_on):
    redis = EvalRedis()
    llm = FakeLLM(turn=["Oui chef."])
    bot = quota_bot(redis, llm, {"default_per_member": 0, "exempt_roles": [str(MODS)]},
                    roles=[MODS])
    d = await call_shade(bot, perceived(100, "Moddy, salut"))
    assert d["outcome"] == "reply" and d["quota"] == {"allowed": True, "exempt": True}
    # Without the module config (other servers, tests): no quota at all.
    plain = make_bot(EvalRedis(), FakeLLM(turn=["Salut."]))
    d = await call_shade(plain, perceived(100, "Moddy, salut"))
    assert d["outcome"] == "reply" and "quota" not in d


# --------------------------------------------------------------------------- panel

def test_panel_edits():
    from modules.configs import shades_quotas_config as panel

    c = panel.apply_default({}, "30", "Europe/Paris")
    c = panel.apply_role_rule(c, str(VIP), "individual", "100")
    c = panel.apply_role_rule(c, str(SPAM), "cap", "0")
    c = panel.apply_role_rule(c, str(MEMBERS), "pool", "500")
    c = panel.apply_period(c, "hour")
    c = panel.apply_exempt(c, [str(MODS), "x"])
    s = quotas.parse(c["member_quotas"])
    assert (s.default_per_member, s.per_member_by_role, s.role_caps, s.role_pools,
            s.exempt_roles, s.period, s.timezone) == (
        30, {VIP: 100}, {SPAM: 0}, {MEMBERS: 500}, (MODS,), "hour", "Europe/Paris")
    c = panel.apply_role_rule(c, str(VIP), "individual", "")
    assert c["member_quotas"]["per_member_by_role"] == {}
    assert panel.apply_default({}, "", "")["member_quotas"]["default_per_member"] is None
    for bad in ("-3", "abc", "100001"):
        with pytest.raises(ValueError):
            panel.apply_default({}, bad, "UTC")


@pytest.mark.parametrize("locale", ["fr", "en-US", "es-ES", "pt-BR", "de"])
def test_panel_builds_in_every_locale(locale):
    from modules.configs.shades_quotas_config import ShadesQuotasView, current_text

    cfg = {"member_quotas": {"role_pools": {str(MEMBERS): 500}}}
    text = current_text(cfg, locale, {"total": 12, "pools": {MEMBERS: 7}})
    assert "`12`" in text and f"<@&{MEMBERS}>" in text and "modules." not in text
    assert "modules." not in current_text(cfg, locale, None)
    view = ShadesQuotasView(None, locale, config=cfg, usage={"total": 0, "pools": {}})
    ids = {getattr(c, "custom_id", None) for c in view.walk_children()}
    assert {"moddy:shades:quotacfg:period", "moddy:shades:quotacfg:exempt",
            "moddy:shades:quotacfg:default", "moddy:shades:quotacfg:role"} <= ids


@pytest.mark.parametrize("locale", ["fr", "en-US", "es-ES", "pt-BR", "de"])
def test_i18n_keys(locale):
    data = json.loads((Path(__file__).parents[2] / "locales" / f"{locale}.json").read_text())
    assert data["shades"]["voice"]["quota_day"] and data["shades"]["voice"]["quota_hour"]
    assert data["actions"]["quota"]["left"]["description"]
    assert data["actions"]["reasons"]["quota_unavailable"]
    assert data["modules"]["shades"]["errors"]["invalid_member_quotas"]
    assert data["modules"]["shades"]["config"]["quotas"]["role"]["kinds"]["pool"]["label"]
