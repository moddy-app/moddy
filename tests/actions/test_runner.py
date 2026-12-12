"""actions/runner.py + the slash adapter (P1-08, PLAN §6.3, RL-11)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import discord
import pytest
from pydantic import BaseModel, Field

from actions import registry, runner
from actions.adapters import slash
from actions.spec import ActionResult, Risk
from tests.actions.fakes import ALICE, Guild, Member, context, drain, make_bot

BEHAVIOUR = {}


class EchoParams(BaseModel):
    model_config = {"extra": "forbid"}

    text: str = Field(..., max_length=20)
    api_token: str = ""


@pytest.fixture(autouse=True)
def echo_action():
    @registry.action("tests.echo", module="tickets", params=EchoParams, risk=Risk.LOW,
                     describe_key="actions.server.info.description", timeout_s=0.05)
    async def echo(ctx, p):
        behaviour = BEHAVIOUR.get("mode")
        if behaviour == "forbidden":
            raise discord.Forbidden(SimpleNamespace(status=403, reason="x"), "no")
        if behaviour == "slow":
            await asyncio.sleep(1)
        if behaviour == "crash":
            raise RuntimeError("boom")
        if behaviour == "wrong":
            return "done"
        return ActionResult("ok", done={"echoed": p.text}, data={"text": p.text},
                            human_key="actions.modules.status.human", human_vars={"count": 1})

    yield
    registry._ACTIONS.pop("tests.echo")
    BEHAVIOUR.clear()


def setup(state="active"):
    bot = make_bot(modules={"tickets": state})
    guild = Guild(Member(ALICE))
    return bot, guild, context(bot, guild, guild.get_member(ALICE), surface="slash")


async def test_ok_and_audited():
    bot, guild, ctx = setup()
    result = await runner.run("tests.echo", ctx, {"text": "hi", "api_token": "s3cret"})
    assert result.ok and result.done == {"echoed": "hi"} and result.risk == Risk.LOW
    await drain(bot)
    row = bot.db.actions.runs[-1]
    assert row["action_id"] == "tests.echo" and row["status"] == "ok"
    assert row["params"]["api_token"] == "[redacted]"              # never a secret
    assert row["surface"] == "slash" and row["actor_id"] == ALICE


async def test_validation_errors_are_returned_not_raised():
    bot, guild, ctx = setup()
    result = await runner.run("tests.echo", ctx, {"text": "x" * 50, "extra": 1})
    assert result.status == "refused" and result.reason_code == "invalid_params"
    assert {e["field"] for e in result.data["errors"]} >= {"text", "extra"}
    await drain(bot)
    assert bot.db.actions.runs[-1]["refusal_reason"] == "invalid_params"   # refusals too


@pytest.mark.parametrize("mode,reason", [("forbidden", "discord_forbidden"),
                                         ("slow", "timeout"), ("crash", "internal"),
                                         ("wrong", "internal")])
async def test_a_failure_is_never_reported_as_done(mode, reason):
    BEHAVIOUR["mode"] = mode
    bot, guild, ctx = setup()
    result = await runner.run("tests.echo", ctx, {"text": "hi"})
    assert result.status == "failed" and result.reason_code == reason
    assert result.done == {}
    await drain(bot)
    assert bot.db.actions.runs[-1]["status"] == "failed"


async def test_simulation_runs_nothing():
    BEHAVIOUR["mode"] = "crash"                                     # would fail if it ran
    bot, guild, ctx = setup("simulation")
    result = await runner.run("tests.echo", ctx, {"text": "hi"})
    assert result.status == "simulated"
    assert result.data["would"] == {"action": "tests.echo",
                                    "params": {"text": "hi", "api_token": "[redacted]"}}
    await drain(bot)


async def test_module_inactive_unknown_action_and_shade_ceiling():
    bot = make_bot()
    guild = Guild(Member(ALICE))
    ctx = context(bot, guild, guild.get_member(ALICE))
    assert (await runner.run("tests.echo", ctx, {"text": "x"})).reason_code == "module_inactive"
    assert (await runner.run("nope.nope", ctx, {})).reason_code == "unknown_action"

    @registry.action("tests.big", module=None, params=EchoParams, risk=Risk.HIGH)
    async def big(ctx, p):
        return ActionResult("ok")

    try:
        result = await runner.run("tests.big", ctx, {"text": "x"})
        # P2-01: a shade may reach HIGH, under control. No Redis for the
        # per-requester limit → refused before the judge (fail-closed).
        assert result.reason_code == "rate_unavailable"
        human = context(bot, guild, guild.get_member(ALICE), surface="slash")
        assert (await runner.run("tests.big", human, {"text": "x"})).ok
    finally:
        registry._ACTIONS.pop("tests.big")
    await drain(bot)
    assert len(bot.db.actions.runs) == 4


async def test_a_database_failure_costs_the_audit_only():
    class Broken:
        async def insert_run(self, **row):
            raise RuntimeError("db down")

    bot = make_bot(modules={"tickets": "active"}, repo=Broken())
    guild = Guild(Member(ALICE))
    result = await runner.run("tests.echo", context(bot, guild, guild.get_member(ALICE)),
                              {"text": "hi"})
    assert result.ok
    await drain(bot)                                                # no raise


async def test_a_shade_write_is_logged_on_the_server():
    logged = []

    class Service:
        async def open(self, guild, event, **kw):
            from serverlogs.renderer import LogEntry

            entry = LogEntry(event, "fr")
            logged.append(entry)
            return entry

        async def submit(self, guild, entry):
            pass

    bot, guild, _ = setup()
    bot.get_cog = lambda name: SimpleNamespace(service=Service())
    ctx = context(bot, guild, guild.get_member(ALICE), via_shade="moddy")
    await runner.run("tests.echo", ctx, {"text": "hi"})
    await drain(bot)
    assert logged and logged[0].event == "action_run"


# --------------------------------------------------------------------------- #
# Slash adapter: same runner, ephemeral answer
# --------------------------------------------------------------------------- #

class Response:
    def __init__(self):
        self.done = False
        self.deferred = None

    def is_done(self):
        return self.done

    async def defer(self, **kw):
        self.done, self.deferred = True, kw


def interaction(bot, guild):
    sent = []

    async def send(**kw):
        sent.append(kw)

    return SimpleNamespace(client=bot, guild=guild, channel=None,
                           user=guild.get_member(ALICE), type=discord.InteractionType.application_command,
                           response=Response(), followup=SimpleNamespace(send=send), sent=sent,
                           locale=discord.Locale.french, guild_locale=None, guild_id=guild.id)


async def test_run_from_interaction_uses_the_same_runner(monkeypatch):
    from actions import run_from_interaction
    from utils.i18n import i18n

    monkeypatch.setattr(i18n, "get_user_locale", lambda inter: "fr")
    bot, guild, _ = setup()
    inter = interaction(bot, guild)
    result = await run_from_interaction(inter, "tests.echo", text="hi")
    assert result.ok and inter.response.deferred == {"ephemeral": True, "thinking": True}
    assert inter.sent[-1]["ephemeral"] is True
    await drain(bot)
    assert bot.db.actions.runs[-1]["surface"] == "slash"

    BEHAVIOUR["mode"] = "forbidden"
    inter = interaction(bot, guild)
    result = await run_from_interaction(inter, "tests.echo", text="hi")
    assert result.status == "failed"
    texts = [c.content for c in inter.sent[-1]["view"].walk_children()
             if isinstance(c, discord.ui.TextDisplay)]
    assert any("Discord a refusé" in x for x in texts)              # never "done"
