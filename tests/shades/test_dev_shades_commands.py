"""/dev shades inspect|tier|catalog (P1-09 §5.6): dev-only, rendering, no content."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from gateway.llm import catalog as catalog_mod
from gateway.llm.tiers import BudgetTracker
from staff.commands.dev.shades.catalog import ShadesCatalogCommand
from staff.commands.dev.shades.inspect import ShadesInspectCommand
from staff.commands.dev.shades.tier import ShadesTierCommand
from tests.shades.shade_fakes import GUILD, FakeRepo
from utils.staff_permissions import CommandType

SECRET = "le mot de passe du serveur est hunter2"


class Ctx:
    def __init__(self, bot, **opts):
        self.bot, self.opts, self.sent = bot, opts, []
        self.locale = "en-US"
        self.author = SimpleNamespace(id=9)

    def opt(self, name):
        return self.opts.get(name)

    async def send(self, **kw):
        self.sent.append(kw)


def texts(view):
    out = []
    for item in view.walk_children():
        content = getattr(item, "content", None)
        if content:
            out.append(content)
    return "\n".join(out)


class LLM:
    def __init__(self, redis):
        self.budget = BudgetTracker(redis, free_budget_micros=1_000_000,
                                    premium_budget_micros=5_000_000,
                                    global_budget_micros=100_000_000)

    async def tier_state(self, guild_id):
        return await self.budget.current(guild_id)

    async def force_tier(self, guild_id, tier, ttl):
        return await self.budget.force(guild_id, tier, ttl)

    async def forced_tier_ttl(self, guild_id):
        return await self.budget.forced_ttl(guild_id)

    async def catalog(self):
        return catalog_mod.load_file()


def make_bot(fake_redis):
    repo = FakeRepo()
    now = datetime.now(timezone.utc)
    repo.turns.append({"guild_id": GUILD, "outcome": "reply", "model": "m-1", "tier": 2,
                       "cost_micros": 1234, "latency_ms": 900, "flagged": False,
                       "input_data": {"messages": [SECRET]},
                       "output_data": {"final": SECRET}, "created_at": now})
    repo.turns.append({"guild_id": GUILD, "outcome": "refused", "model": None,
                       "created_at": now, "input_data": {"messages": [SECRET]}})
    repo.blocks.append({"id": 1, "user_id": 42, "guild_id": GUILD, "source": "automatic",
                        "level": "serious", "expires_at": now + timedelta(hours=1),
                        "lifted_at": None, "created_at": now})
    guild = SimpleNamespace(id=GUILD, name="Srv", text_channels=[SimpleNamespace(id=10)])
    return SimpleNamespace(redis=fake_redis, db=SimpleNamespace(shades=repo),
                           gateway=SimpleNamespace(llm=LLM(fake_redis)),
                           get_guild=lambda gid: guild if gid == GUILD else None,
                           module_manager=None)


def test_commands_are_dev_only_and_grouped():
    for cls in (ShadesInspectCommand, ShadesTierCommand, ShadesCatalogCommand):
        assert cls.command_type == CommandType.DEV and cls.group == "shades"
        assert cls.permission is None          # the DEV role itself gates them
        assert cls.defer


async def test_inspect_shows_metadata_never_content(fake_redis):
    bot = make_bot(fake_redis)
    ctx = Ctx(bot, guild=str(GUILD))
    await ShadesInspectCommand(bot).execute(ctx)
    body = texts(ctx.sent[0]["view"])
    assert "m-1" in body and "$0.0012" in body and "1 refused" in body
    assert "<@42>" in body and "serious" in body
    assert "hunter2" not in body
    assert "Current tier" in body


async def test_inspect_rejects_a_bad_guild(fake_redis):
    bot = make_bot(fake_redis)
    ctx = Ctx(bot, guild="nope")
    await ShadesInspectCommand(bot).execute(ctx)
    assert "inspect" in texts(ctx.sent[0]["view"])


async def test_tier_force_expires_and_auto_clears(fake_redis):
    bot = make_bot(fake_redis)
    ctx = Ctx(bot, guild=str(GUILD), tier="5", hours=2)
    await ShadesTierCommand(bot).execute(ctx)
    state = await bot.gateway.llm.tier_state(GUILD)
    assert state.tier == 5 and state.forced
    assert fake_redis.ttls["shades:tier_force:%d" % GUILD] == 7200
    assert "tier `5`" in texts(ctx.sent[0]["view"])
    await ShadesTierCommand(bot).execute(Ctx(bot, guild=str(GUILD), tier="auto"))
    assert not (await bot.gateway.llm.tier_state(GUILD)).forced


async def test_tier_is_always_bounded(fake_redis):
    bot = make_bot(fake_redis)
    await ShadesTierCommand(bot).execute(Ctx(bot, guild=str(GUILD), tier="3", hours=10_000))
    assert fake_redis.ttls["shades:tier_force:%d" % GUILD] == 7 * 86400
    ctx = Ctx(bot, guild=str(GUILD), tier="9")
    await ShadesTierCommand(bot).execute(ctx)
    assert (await bot.gateway.llm.tier_state(GUILD)).tier == 3   # unchanged


async def test_catalog_lists_roles_tiers_and_unverified(fake_redis):
    bot = make_bot(fake_redis)
    ctx = Ctx(bot)
    await ShadesCatalogCommand(bot).execute(ctx)
    body = texts(ctx.sent[0]["view"])
    catalog = catalog_mod.load_file()
    assert catalog.version in body
    for entry in catalog.entries():
        assert f"`{entry.provider}:{entry.model}`" in body
    if any(e.unverified for e in catalog.entries()):
        assert "unverified" in body


@pytest.mark.parametrize("locale", ["fr", "en-US", "es-ES", "pt-BR", "de"])
def test_i18n_keys_exist(locale):
    import json
    from pathlib import Path

    data = json.loads((Path(__file__).resolve().parents[2] / "locales" / f"{locale}.json")
                      .read_text("utf-8"))
    shades = data["staff"]["dev"]["shades"]
    assert {"inspect", "tier", "catalog"} <= set(shades)
