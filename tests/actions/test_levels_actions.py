"""Levels actions: rights, results, and refusals never reported as done."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from actions import guard, registry, runner
from modules.levels import normalize_config
from tests.actions.fakes import ALICE, BOB, Guild, Member, context, drain, make_bot

ACTIONS = ("levels.show", "levels.leaderboard", "levels.edit_xp")


class Repo:
    def __init__(self, xp=0):
        self.xp = xp

    async def get(self, guild_id, member_id):
        return {"xp": self.xp, "rank": 3 if self.xp else None, "last_activity_at": None}

    async def add_xp(self, guild_id, member_id, delta, *, cap):
        before, self.xp = self.xp, max(0, min(self.xp + delta, cap))
        return before, self.xp

    async def set_xp(self, guild_id, member_id, value):
        before, self.xp = self.xp, value
        return before, value

    async def count(self, guild_id):
        return 23

    async def top(self, guild_id, *, limit, offset):
        return [{"member_id": 100 + offset + i, "xp": 5000 - offset - i}
                for i in range(min(limit, 23 - offset))]


#: Level 1 at 100 XP, level 2 at 200... level 5 at 500.
LEVELS = [{"xp": n * 100, "name": f"L{n}", "role_ids": []} for n in range(1, 6)]


def setup(*, active=True, perms=("manage_guild",), xp=0, surface="slash", **config):
    alice, bob = Member(ALICE, perms=perms, position=5), Member(BOB)
    alice.bot = bob.bot = False
    guild = Guild(alice, bob)
    bot = make_bot(modules={"levels": "active"} if active else {})
    bot.db.levels = Repo(xp)
    module = SimpleNamespace(config=normalize_config(config), enabled=active,
                             apply_change=AsyncMock())
    bot.module_manager.get_module_instance = AsyncMock(return_value=module if active else None)
    return bot, context(bot, guild, alice, surface=surface), module


@pytest.mark.parametrize("action_id", ACTIONS)
async def test_permission_matrix(action_id):
    spec = registry.get(action_id)
    params = ({"member_id": BOB, "operation": "add", "amount": 5}
              if action_id == "levels.edit_xp" else {})
    for perms, active in ((("manage_guild",), True), ((), True), (("manage_guild",), False)):
        bot, ctx, _ = setup(perms=perms, active=active)
        refusal = guard.check(spec, ctx, spec.params(**params))
        allowed = active and (bool(perms) or action_id != "levels.edit_xp")
        assert (refusal is None) is allowed, (perms, active, refusal)


@pytest.mark.parametrize("operation,amount,unit,start,expected", [
    ("add", 50, "xp", 100, 150), ("remove", 500, "xp", 100, 0), ("set", 42, "xp", 100, 42),
    ("add", 2, "levels", 150, 300), ("remove", 5, "levels", 150, 0),
    ("set", 4, "levels", 150, 400), ("add", 900, "levels", 0, 500)])
async def test_edit(operation, amount, unit, start, expected):
    bot, ctx, module = setup(xp=start, levels=LEVELS)
    result = await runner.run("levels.edit_xp", ctx, {
        "member_id": BOB, "operation": operation, "amount": amount, "unit": unit})
    assert result.status == "ok" and bot.db.levels.xp == expected
    assert result.data["xp_after"] == expected
    assert module.apply_change.await_args.args[1:] == (start, expected)
    await drain(bot)
    assert bot.db.actions.runs[-1]["action_id"] == "levels.edit_xp"    # traced


async def test_edit_refusals():
    bot, ctx, module = setup()
    bot.db.levels.set_xp = AsyncMock()
    result = await runner.run("levels.edit_xp", ctx, {
        "member_id": BOB, "operation": "set", "amount": 1, "unit": "levels"})
    assert (result.status, result.reason) == ("refused", "actions.reasons.levels_none")
    module.config["levels"] = LEVELS
    result = await runner.run("levels.edit_xp", ctx, {
        "member_id": BOB, "operation": "set", "amount": 6, "unit": "levels"})
    assert (result.status, result.reason) == ("refused", "actions.reasons.levels_ceiling")
    ctx.guild.members[BOB].bot = True
    result = await runner.run("levels.edit_xp", ctx, {
        "member_id": BOB, "operation": "add", "amount": 5})
    assert (result.status, result.reason) == ("refused", "actions.reasons.levels_bot")
    result = await runner.run("levels.edit_xp", ctx, {
        "member_id": BOB, "operation": "add", "amount": -5})
    assert not result.ok
    bot.db.levels.set_xp.assert_not_awaited()


async def test_forbidden_is_failed_never_done():
    bot, ctx, module = setup()
    module.apply_change.side_effect = discord.Forbidden(
        SimpleNamespace(status=403, reason="Forbidden"), "Missing Permissions")
    result = await runner.run("levels.edit_xp", ctx, {
        "member_id": BOB, "operation": "add", "amount": 5})
    assert result.status == "failed"


async def test_show_and_leaderboard():
    bot, ctx, _ = setup(perms=(), xp=410, levels=LEVELS)
    result = await runner.run("levels.show", ctx, {})
    assert result.data["member_id"] == str(ALICE)
    assert (result.data["level"], result.data["rank"]) == (4, 3)
    assert result.data["level_name"] == "L4"
    result = await runner.run("levels.leaderboard", ctx, {"page": 99})
    assert (result.data["page"], result.data["pages"]) == (3, 3)       # back to the last page
    assert [m["rank"] for m in result.data["members"]] == [21, 22, 23]
