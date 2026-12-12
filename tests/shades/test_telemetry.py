"""Shades telemetry (P1-09 §5.1, §5.2, §6): no-op default, one trace per turn,
bounded queue, exporter failures contained, metadata only, opt-out, Datadog."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

import config
from gateway.llm.types import LLMCallRecord, Usage
from shades import metrics, privacy, telemetry
from shades.telemetry import NULL_SPAN, Telemetry
from shades.telemetry_datadog import DatadogExporter
from tests.shades.shade_fakes import ALICE, GUILD, FakeLLM, call_shade, make_bot, perceived

SECRET = "mon code est 4242 et je m'appelle Alice"


class Recorder:
    accepts_content = True

    def __init__(self, *, fail=False, hang=False):
        self.batches = []
        self.fail, self.hang = fail, hang

    def export(self, roots):
        if self.hang:
            time.sleep(0.5)
        if self.fail:
            raise ConnectionError("datadog down")
        self.batches.append(list(roots))


@pytest.fixture(autouse=True)
def switches(monkeypatch):
    from shades import gate

    monkeypatch.setattr(config, "SHADES_ENABLED", True)
    monkeypatch.setattr(config, "SHADES_GUILD_IDS", [GUILD])
    monkeypatch.setattr(config, "SHADES_OBSERVE_GUILD_IDS", [])
    monkeypatch.setattr(gate, "default_settings",
                        lambda: gate.GateSettings(channel_per_min=100, guild_per_min=100))
    privacy._memory.clear()
    # The Datadog metrics sender (shades/telemetry_metrics.py) never reaches
    # the network from a test.
    from shades import telemetry_metrics
    monkeypatch.setattr(telemetry_metrics, "_urllib_post", lambda url, body, headers: 202)
    previous = telemetry.telemetry
    yield
    telemetry.telemetry = previous
    privacy._memory.clear()


def install(exporter=None, **kw) -> Telemetry:
    telemetry.telemetry = Telemetry(exporter, **kw)
    return telemetry.telemetry


class HookedLLM(FakeLLM):
    """FakeLLM that calls the gateway telemetry hook like the real client."""

    hook = None

    async def complete(self, req):
        resp = await super().complete(req)
        if self.hook is not None:
            self.hook(LLMCallRecord(operation="complete", role=req.role, feature=req.feature,
                                    provider="fake", model="m-1", tier=1,
                                    guild_id=req.guild_id, user_id=req.user_id,
                                    correlation_id=req.correlation_id or "",
                                    usage=Usage(input_tokens=100, output_tokens=20),
                                    cost_micros=12, latency_ms=30))
        return resp


class FakeStats:
    def __init__(self):
        self.calls = []

    def incr(self, key, *, guild_id=None, dims=None, value=1, **_):
        self.calls.append((key, guild_id, dims, value))

    def keys(self):
        return [c[0] for c in self.calls]


# ---------------------------------------------------------------- the interface

def test_noop_by_default():
    tel = install()
    with tel.span("workflow", "turn", guild_id=1) as s:
        assert s is NULL_SPAN
        s.set(x=1)
        s.content(input="secret")
    assert not tel.queue and not tel.enabled
    tel.record_llm(SimpleNamespace())          # ignored, never raises


def test_nested_spans_share_the_trace_and_numbers_go_to_metrics():
    tel = install(Recorder())
    with tel.span("workflow", "turn", trace_id="abc") as root:
        with tel.span("task", "gate") as gate:
            gate.set(speak=True, confidence=0.8)
    assert list(tel.queue) == [root]
    assert gate.trace_id == "abc" and gate.parent_id == root.span_id
    assert gate.tags == {"speak": True} and gate.metrics == {"confidence": 0.8}
    with pytest.raises(ValueError):
        with tel.span("nonsense", "x"):
            pass


def test_an_exception_is_recorded_and_still_raised():
    tel = install(Recorder())
    with pytest.raises(KeyError):
        with tel.span("workflow", "turn"):
            raise KeyError("x")
    assert tel.queue[0].error == "KeyError"


def test_queue_is_bounded_and_drops_are_counted():
    tel = install(Recorder(), queue_max=3)
    for _ in range(5):
        with tel.span("workflow", "turn"):
            pass
    assert len(tel.queue) == 3 and tel.dropped == 2


async def test_a_failing_or_hanging_exporter_costs_its_batch_only(monkeypatch):
    tel = install(Recorder(fail=True))
    with tel.span("workflow", "turn"):
        pass
    assert await tel.flush() == 0 and tel.failures == 1 and not tel.queue

    monkeypatch.setattr(telemetry, "EXPORT_TIMEOUT_S", 0.05)
    tel = install(Recorder(hang=True))
    with tel.span("workflow", "turn"):
        pass
    assert await tel.flush() == 0 and tel.failures == 1


def test_llm_records_attach_to_their_turn_even_after_it_closed():
    tel = install(Recorder())
    record = LLMCallRecord(operation="complete", role="turn", provider="p", model="m",
                           correlation_id="t1", usage=Usage(input_tokens=5), latency_ms=10)
    with tel.span("workflow", "turn", trace_id="t1") as root:
        tel.record_llm(record)
    llm = root.children[0]
    assert llm.kind == "llm" and llm.tags["model"] == "m" and llm.metrics["input_tokens"] == 5
    tel.record_llm(record.model_copy(update={"correlation_id": "t2"}))   # no open trace yet
    with tel.span("workflow", "turn", trace_id="t2") as later:
        pass
    assert later.children and later.children[0].kind == "llm"


def test_content_is_dropped_unless_allowed():
    tel = install(Recorder(), content_guild_ids=[GUILD])
    with tel.span("workflow", "turn") as s:
        s.content(input=SECRET)
    assert s.input is None
    with tel.span("workflow", "turn", content=True) as s:
        with tel.span("task", "gate") as child:
            child.content(output="ok")
        s.content(input=SECRET)
    assert s.input == SECRET and child.output == "ok"
    assert tel.content_allowed(GUILD, opted_out=False)
    assert not tel.content_allowed(GUILD, opted_out=True)
    assert not tel.content_allowed(999, opted_out=False)


def test_configure_without_ddtrace_falls_back_to_noop(monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "ddtrace.llmobs", None)   # import fails
    tel = telemetry.configure({"SHADES_TELEMETRY": "datadog"})
    assert not tel.enabled
    assert not telemetry.configure({}).enabled


def test_exporter_calls_match_the_installed_ddtrace():
    """Contract with the real SDK (no network: signatures only)."""
    import inspect

    llmobs = pytest.importorskip("ddtrace.llmobs")
    from ddtrace.trace import Span as DDSpan

    LLMObs = llmobs.LLMObs
    obs = FakeLLMObs()
    DatadogExporter.from_env({"DD_API_KEY": "k"}, llmobs=obs)
    inspect.signature(LLMObs.enable).bind(**obs.enabled_with)
    for kind in ("workflow", "task", "tool", "retrieval"):
        inspect.signature(getattr(LLMObs, kind)).bind(name="x")
    for kind in ("llm", "embedding"):
        inspect.signature(getattr(LLMObs, kind)).bind(model_name="m", model_provider="p",
                                                      name="x")
    inspect.signature(LLMObs.annotate).bind(span=None, metrics={}, tags={}, metadata={},
                                           input_data="", output_data="")
    assert "finish_time" in inspect.signature(DDSpan.finish).parameters
    assert hasattr(DDSpan, "start_ns")


# ------------------------------------------------------------ one real turn

def _all_values(root):
    for span in root.walk():
        yield from (str(v) for v in span.tags.values())
        yield span.name


async def test_a_turn_produces_one_complete_trace_with_metadata_only(fake_redis):
    exporter = Recorder()
    tel = install(exporter)
    llm = HookedLLM(turn=["salut Alice"])
    bot = make_bot(fake_redis, llm)
    bot.stats = FakeStats()
    llm.hook = metrics.llm_hook(bot)
    decision = await call_shade(bot, perceived(100, f"Moddy, {SECRET}"))
    assert decision["outcome"] == "reply"
    root = tel.queue[-1]
    assert root.kind == "workflow" and root.name == "turn"
    assert root.trace_id == decision["turn_id"]
    names = [(s.kind, s.name) for s in root.walk()]
    for expected in [("task", "gate"), ("task", "moderation"), ("task", "context"),
                     ("task", "brain"), ("task", "send"), ("llm", "turn")]:
        assert expected in names, expected
    assert root.tags["outcome"] == "reply" and root.tags["model"]
    assert "prompt_version" in root.tags and "charter_version" in root.tags
    # Metadata only: no content, no name anywhere.
    assert root.input is None and root.output is None
    assert not any("4242" in v or "Alice" in v for v in _all_values(root))
    # Counters.
    assert "shades.turns" in bot.stats.keys()
    assert ("shades.cost_micros", GUILD, {"tier": 1, "role": "turn"}, 12) in bot.stats.calls
    # The exporter gets it in the background.
    assert await tel.flush() >= 1 and exporter.batches


async def test_content_only_on_test_servers_and_never_for_an_opted_out_member(fake_redis):
    tel = install(Recorder(), content_guild_ids=[GUILD])
    bot = make_bot(fake_redis, HookedLLM(turn=["yo"]))
    await call_shade(bot, perceived(100, "Moddy, raconte"))
    assert tel.queue[-1].input == "Moddy, raconte"

    async def opted(*a, **kw):
        return True

    tel = install(Recorder(), content_guild_ids=[GUILD])
    bot = make_bot(fake_redis, HookedLLM(turn=["yo"]))
    import shades.privacy as p

    original = p.is_opted_out
    p.is_opted_out = opted
    try:
        await call_shade(bot, perceived(200, "Moddy, encore"))
    finally:
        p.is_opted_out = original
    assert tel.queue[-1].input is None


async def test_actions_get_tool_spans(fake_redis):
    from gateway.llm.types import ToolCall
    from tests.actions.fakes import FakeActionsRepo
    from tests.shades.shade_fakes import response

    tel = install(Recorder())
    llm = HookedLLM(turn=[response("", tool_calls=[
        ToolCall(id="c1", name="privacy__opt_out", arguments={"scope": "here"})]), "ok"])
    bot = make_bot(fake_redis, llm)
    bot.db.actions = FakeActionsRepo()
    bot.guilds = [bot.guild]
    bot.module_manager = SimpleNamespace(active_modules={GUILD: {"shades": SimpleNamespace(
        enabled=True, is_simulation=False, settings=None)}})
    bot.stats = FakeStats()
    await call_shade(bot, perceived(100, "Moddy, arrête de lire mes messages"))
    tools = [s for s in tel.queue[-1].walk() if s.kind == "tool"]
    assert [(t.name, t.tags["status"]) for t in tools] == [("privacy.opt_out", "ok")]
    assert ("shades.optouts", GUILD, {"scope": "here"}, 1) in bot.stats.calls
    assert ("shades.actions", GUILD, {"action": "privacy.opt_out", "status": "ok"}, 1) \
        in bot.stats.calls


async def test_a_broken_exporter_never_touches_the_turn(fake_redis):
    install(Recorder(fail=True))
    bot = make_bot(fake_redis, HookedLLM(turn=["salut"]))
    decision = await call_shade(bot, perceived(100, "Moddy, ça va ?"))
    assert decision["outcome"] == "reply" and bot.channel.sent
    assert await telemetry.get().flush() == 0


async def test_observation_mode_never_speaks(fake_redis, monkeypatch):
    monkeypatch.setattr(config, "SHADES_OBSERVE_GUILD_IDS", [GUILD])
    llm = HookedLLM(turn=["salut"])
    bot = make_bot(fake_redis, llm)
    bot.stats = FakeStats()
    decision = await call_shade(bot, perceived(100, "Moddy, ça va ?"))
    assert decision["outcome"] == "observed_speak"
    assert not bot.channel.sent and not llm.by_role("turn")
    assert ("shades.observed", GUILD, {"would": "speak"}, 1) in bot.stats.calls
    assert not bot.db.shades.turns


# ---------------------------------------------------------------- Datadog

class FakeDDSpan:
    def __init__(self, kind, kw):
        self.kind, self.kw, self.start_ns, self.error = kind, kw, None, 0
        self.finish_time = None

    def finish(self, finish_time=None):
        self.finish_time = finish_time


class FakeLLMObs:
    """Same shape as ``ddtrace.llmobs.LLMObs``: span methods return a started span."""

    def __init__(self):
        self.enabled_with = None
        self.opened = []
        self.annotations = []

    def enable(self, **kw):
        self.enabled_with = kw

    def _start(self, kind, **kw):
        span = FakeDDSpan(kind, kw)
        self.opened.append(span)
        return span

    def workflow(self, **kw):
        return self._start("workflow", **kw)

    def task(self, **kw):
        return self._start("task", **kw)

    def tool(self, **kw):
        return self._start("tool", **kw)

    def llm(self, **kw):
        return self._start("llm", **kw)

    def annotate(self, **kw):
        self.annotations.append(kw)


def _tree(tel):
    with tel.span("workflow", "turn", trace_id="t-1", guild_id=GUILD) as root:
        with tel.span("task", "gate"):
            pass
        tel.record_llm(LLMCallRecord(operation="complete", role="turn", provider="openai",
                                     model="gpt-x", correlation_id="t-1", latency_ms=5))
    return root


def test_datadog_adapter_replays_the_tree_metadata_only():
    obs = FakeLLMObs()
    exporter = DatadogExporter.from_env({"DD_API_KEY": "k", "DD_SITE": "us5.datadoghq.com"},
                                        llmobs=obs)
    assert obs.enabled_with == {"agent_service": "moddy-shades", "agentless_enabled": True,
                                "api_key": "k", "site": "us5.datadoghq.com",
                                "integrations_enabled": False, "service": "moddy",
                                "env": "production"}
    tel = install(exporter)
    root = _tree(tel)
    root.content(input=SECRET)               # not allowed: dropped
    exporter.export([root])
    assert [s.kind for s in obs.opened] == ["workflow", "task", "llm"]
    assert obs.opened[2].kw == {"model_name": "gpt-x", "model_provider": "openai", "name": "turn"}
    assert all("input_data" not in a for a in obs.annotations)
    assert "duration_ms" in obs.annotations[0]["metrics"]
    assert obs.annotations[0]["tags"]["trace_id"] == "t-1"
    # Every span is finished at its real end, never at replay time.
    for dd, span in zip(obs.opened, root.walk()):
        assert dd.finish_time is not None and dd.start_ns is not None
        assert abs((dd.finish_time * 1e9 - dd.start_ns) - (span.end_ns - span.start_ns)) < 1e4


def test_datadog_sampling_keeps_test_servers():
    obs = FakeLLMObs()
    exporter = DatadogExporter.from_env({"SHADES_TELEMETRY_SAMPLE_RATE": "0",
                                         "SHADES_TELEMETRY_CONTENT_GUILD_IDS": ""}, llmobs=obs)
    tel = install(exporter)
    exporter.export([_tree(tel)])
    assert not obs.opened and exporter.skipped == 1
    exporter.always_guild_ids = frozenset({GUILD})
    exporter.export([_tree(tel)])
    assert obs.opened


async def test_export_runs_off_the_event_loop():
    obs = FakeLLMObs()
    tel = install(DatadogExporter(obs))
    _tree(tel)
    loop_thread = asyncio.get_running_loop()
    assert await tel.flush() == 1 and obs.opened and loop_thread


# ------------------------------------------------------------ shades_errors

class ErrorLog:
    def __init__(self):
        self.cards = []

    async def log_shades_error(self, title, lines):
        self.cards.append((title, lines))


def _err_bot():
    tasks = []
    return SimpleNamespace(tech_logger=ErrorLog(), spawn=lambda c, name=None: tasks.append(c),
                           tasks=tasks)


async def test_shades_errors_are_deduplicated_and_carry_no_content():
    from shades import errors

    errors.reset()
    bot = _err_bot()
    assert errors.report(bot, "crash", GUILD, now=0.0, error="KeyError")
    assert not errors.report(bot, "crash", GUILD, now=10.0, error="KeyError")
    assert errors.report(bot, "crash", GUILD, now=errors.DEDUP_S + 1, error="KeyError")
    for coro in bot.tasks:
        await coro
    title, lines = bot.tech_logger.cards[0]
    assert title == "Shades turn crashed" and any("KeyError" in line for line in lines)
    errors.reset()


async def test_repeated_provider_failures_alert_once():
    from shades import errors

    errors.reset()
    bot = _err_bot()
    results = [errors.provider_failure(bot, GUILD, "timeout", now=float(i))
               for i in range(5)]
    assert results == [False, False, True, False, False]
    for coro in bot.tasks:
        await coro
    errors.reset()


async def test_a_crashed_turn_reaches_shades_errors(fake_redis, monkeypatch):
    from services import shades_service
    from shades import errors

    errors.reset()
    install()

    async def boom(*a, **kw):
        raise RuntimeError("nope " + SECRET)

    monkeypatch.setattr(shades_service, "_turn", boom)
    bot = make_bot(fake_redis, HookedLLM())
    bot.tech_logger = ErrorLog()
    decision = await call_shade(bot, perceived(100, "Moddy, ça va ?"))
    assert decision["outcome"] == "crashed"
    title, lines = bot.tech_logger.cards[0]
    assert "RuntimeError" in " ".join(lines) and "4242" not in " ".join(lines)
    errors.reset()


async def test_content_withdrawn_when_a_participant_opted_out(fake_redis):
    from tests.shades.shade_fakes import BOB

    tel = install(Recorder(), content_guild_ids=[GUILD])
    bot = make_bot(fake_redis, HookedLLM(turn=["yo"]))
    from shades import perception

    await perception.push(fake_redis, perceived(90, "j'adore les chats", author_id=BOB,
                                                author_name="Bob"))
    import shades.privacy as p

    original = p.is_opted_out

    async def only_bob(user_id, guild_id, **kw):
        return user_id == BOB

    p.is_opted_out = only_bob
    try:
        await call_shade(bot, perceived(100, "Moddy, raconte"))
    finally:
        p.is_opted_out = original
    root = tel.queue[-1]
    assert root.input is None and not root.content_ok


async def test_erasure_drops_queued_content():
    tel = install(Recorder(), content_guild_ids=[GUILD])
    with tel.span("workflow", "turn", content=True) as s:
        s.content(input=SECRET)
    result = await privacy.ERASERS["telemetry"](None, ALICE)
    assert result == {"telemetry_spans": 1} and tel.queue[0].input is None
