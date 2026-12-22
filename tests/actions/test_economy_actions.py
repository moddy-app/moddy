"""Economy actions: rights, refusals, and money never taken for nothing."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from actions import guard, registry, runner
from modules.economy import normalize_config
from tests.actions.fakes import ALICE, BOB, Guild, Member, Role, context, drain, make_bot

ITEM = {"id": "r1", "kind": "role", "name": "VIP", "price": 100, "role_id": 7000}
PARAMS = {
    "economy.show": {}, "economy.leaderboard": {}, "economy.shop": {}, "economy.purchases": {},
    "economy.daily": {}, "economy.buy": {"item_id": "r1", "price": 100},
    "economy.handle_order": {"purchase_id": 3},
    "economy.edit_balance": {"member_id": BOB, "operation": "add", "amount": 5},
}
NEEDED = {"economy.handle_order": "manage_messages", "economy.edit_balance": "manage_guild"}


def setup(*, active=True, perms=(), surface="slash", **config):
    alice, bob = Member(ALICE, perms=perms, position=5), Member(BOB)
    alice.bot = bob.bot = False
    alice.roles, alice.add_roles = [], AsyncMock()
    vip = Role(7000, 1)
    vip.managed = False
    guild = Guild(alice, bob, roles=[vip])
    bot = make_bot(modules={"economy": "active"} if active else {})
    db = bot.db.economy = AsyncMock()
    db.get.return_value = {"balance": 500, "rank": 1, "daily_day": None, "daily_streak": 0}
    db.count.return_value, db.top.return_value = 1, [{"member_id": BOB, "balance": 5}]
    db.sold.return_value, db.secrets_left.return_value = {}, {}
    db.edit.return_value = (10, 15)
    db.buy.return_value = ("ok", {"id": 3, "kind": "role", "role_id": 7000, "price": 100,
                                  "balance": 400})
    config = normalize_config({"currency": "server", "items": [ITEM], **config})
    module = SimpleNamespace(config=config, enabled=active, seen=AsyncMock(),
                             scope=0 if config["currency"] == "oddies" else guild.id)
    bot.module_manager.get_module_instance = AsyncMock(return_value=module if active else None)
    return bot, context(bot, guild, alice, surface=surface), db


@pytest.fixture(autouse=True)
def assignable(monkeypatch):
    monkeypatch.setattr("services.economy_service.role_assignment_problem", lambda *a: None)


@pytest.mark.parametrize("action_id", PARAMS)
async def test_permission_matrix(action_id):
    spec, needed = registry.get(action_id), NEEDED.get(action_id)
    for perms, active in (((needed,) if needed else (), True), ((), True),
                          (("manage_guild", "manage_messages"), False)):
        bot, ctx, _ = setup(perms=perms, active=active)
        params = spec.params.model_validate(PARAMS[action_id])
        refusal = guard.check(spec, ctx, params)
        if not active:
            assert refusal.reason_code == "module_inactive"
        elif needed and not perms:
            assert refusal.reason_code == "member_perms"
        else:
            assert refusal is None
        await drain(bot)


def test_nobody_spends_money_for_someone_else():
    for action_id in ("economy.buy", "economy.daily", "economy.purchases"):
        assert registry.get(action_id).surfaces == {"human", "dashboard"}


async def test_buying_gives_the_role():
    bot, ctx, db = setup()
    result = await runner.run("economy.buy", ctx, PARAMS["economy.buy"])
    assert result.ok and result.data["balance"] == 400
    ctx.actor.member.add_roles.assert_awaited_once()
    await drain(bot)


@pytest.mark.parametrize("params, code", [
    ({"item_id": "gone", "price": 100}, "economy_unknown_item"),
    ({"item_id": "r1", "price": 90}, "economy_price_changed"),
])
async def test_a_stale_shop_buys_nothing(params, code):
    bot, ctx, db = setup()
    result = await runner.run("economy.buy", ctx, params)
    assert (result.status, result.reason_code) == ("refused", code)
    db.buy.assert_not_awaited()
    await drain(bot)


async def test_not_enough_money():
    bot, ctx, db = setup()
    db.buy.return_value = ("funds", {"missing": 60})
    result = await runner.run("economy.buy", ctx, PARAMS["economy.buy"])
    assert result.reason_code == "economy_funds" and result.reason_vars == {"missing": 60}
    ctx.actor.member.add_roles.assert_not_awaited()
    await drain(bot)


async def test_a_role_discord_refuses_is_refunded_and_not_done():
    bot, ctx, db = setup()
    ctx.actor.member.add_roles.side_effect = discord.Forbidden(
        SimpleNamespace(status=403, reason="no"), "no")
    result = await runner.run("economy.buy", ctx, PARAMS["economy.buy"])
    assert result.status == "failed"
    db.settle.assert_awaited_once_with(ctx.guild.id, 3, refund=True)
    await drain(bot)


async def test_the_daily_gift_once():
    bot, ctx, db = setup()
    db.daily.return_value = {"amount": 100, "streak": 1, "balance": 600}
    assert (await runner.run("economy.daily", ctx, {})).ok
    db.daily.return_value = None
    assert (await runner.run("economy.daily", ctx, {})).reason_code == "economy_daily_taken"
    bot2, ctx2, _ = setup(daily_amount=0)
    assert (await runner.run("economy.daily", ctx2, {})).reason_code == "economy_no_daily"
    await drain(bot)
    await drain(bot2)


async def test_staff_edits_are_traced_and_never_touch_oddies():
    bot, ctx, db = setup(perms=("manage_guild",))
    result = await runner.run("economy.edit_balance", ctx, PARAMS["economy.edit_balance"])
    assert result.ok and result.data == {"member_id": str(BOB), "before": 10, "after": 15}
    await drain(bot)
    assert bot.db.actions.runs[-1]["action_id"] == "economy.edit_balance"
    bot, ctx, db = setup(perms=("manage_guild",), currency="oddies")
    result = await runner.run("economy.edit_balance", ctx, PARAMS["economy.edit_balance"])
    assert result.reason_code == "economy_oddies_fixed"
    db.edit.assert_not_awaited()
    await drain(bot)


async def test_an_order_is_closed_once(monkeypatch):
    close = AsyncMock()
    monkeypatch.setattr("services.economy_service.close_order", close)
    bot, ctx, db = setup(perms=("manage_messages",))
    db.purchase.return_value = {"id": 3, "kind": "custom"}
    db.settle.return_value = {"id": 3, "status": "refunded"}
    result = await runner.run("economy.handle_order", ctx, {"purchase_id": 3, "refund": True})
    assert result.ok and result.human_key.endswith("refunded")
    db.settle.return_value = None
    result = await runner.run("economy.handle_order", ctx, {"purchase_id": 3})
    assert result.reason_code == "economy_order_closed" and close.await_count == 1
    db.purchase.return_value = {"id": 3, "kind": "role"}
    assert (await runner.run("economy.handle_order", ctx, {"purchase_id": 3})
            ).reason_code == "economy_unknown_order"
    await drain(bot)


async def test_the_shop_hides_deleted_roles_and_counts_what_is_left():
    secret = {"id": "s1", "kind": "secret", "name": "Code", "price": 5}
    bot, ctx, db = setup(items=[{**ITEM, "stock": 3}, {**ITEM, "id": "r2", "role_id": 1}, secret])
    db.sold.return_value = {"r1": 1}
    items = (await runner.run("economy.shop", ctx, {})).data["items"]
    assert [(i["id"], i["left"]) for i in items] == [("r1", 2), ("s1", 0)]
    db.secrets_left.return_value = {"s1": None}
    items = (await runner.run("economy.shop", ctx, {})).data["items"]
    assert items[1]["left"] is None
    await drain(bot)
