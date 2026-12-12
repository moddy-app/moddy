"""shades/telemetry_metrics.py: Datadog metrics derived from Shades traces
(2026-12-12: the shared dashboard behind datadog.moddy.app cannot show LLM
Observability spans, metrics it can)."""

from __future__ import annotations

import json
import logging

import pytest

from gateway.llm.types import LLMCallRecord, Usage
from shades import telemetry_metrics as tm
from shades.telemetry import Span, Telemetry
from shades.telemetry_datadog import DatadogExporter

GUILD = 1421493239579676682
SECRET = "le mot de passe est hunter2"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    calls = []

    def post(url, body, headers):
        calls.append((url, json.loads(body), headers))
        return 202
    monkeypatch.setattr(tm, "_urllib_post", post)
    return calls


def turn_tree(*, outcome="reply", error=None) -> Span:
    """A turn: gate task, a judged action, two LLM calls (one failed)."""
    tel = Telemetry(exporter=object())
    with tel.span("workflow", "turn", trace_id="t-1", guild_id=GUILD, wake="mention") as root:
        with tel.span("task", "gate"):
            pass
        with tel.span("tool", "messages.purge") as tool:
            with tel.span("task", "judge") as judge:
                judge.set(decision="allow", action="messages.purge")
            tool.set(status="done", reason=None, risk=3)
        tel.record_llm(LLMCallRecord(
            operation="complete", role="turn", provider="bedrock",
            model="global.anthropic.claude-haiku-5-5", tier=1, correlation_id="t-1",
            latency_ms=1200, cost_micros=2500,
            usage=Usage(input_tokens=1000, output_tokens=50, cached_input_tokens=800)))
        tel.record_llm(LLMCallRecord(
            operation="complete", role="turn", provider="bedrock",
            model="global.anthropic.claude-haiku-5-5", tier=1, correlation_id="t-1",
            latency_ms=300, success=False, error_type="ProviderError"))
        root.set(outcome=outcome, tier=1)
        root.content(input=SECRET)
    if error:
        root.error = error
    return root


def test_a_turn_becomes_counts_and_distributions():
    batch = tm.from_roots([turn_tree()])
    c = {(m, k): v for (m, k), v in batch.counts.items()}
    turns = [(dict(k), v) for (m, k), v in c.items() if m == "moddy.shades.turns"]
    assert turns == [({"outcome": "reply", "tier": "1", "wake": "mention"}, 1.0)]
    llm = {dict(k)["status"]: (dict(k), v) for (m, k), v in c.items()
           if m == "moddy.shades.llm.calls"}
    assert llm["ok"][1] == 1 and llm["error"][1] == 1
    assert llm["ok"][0]["model"] == "global.anthropic.claude-haiku-5-5"
    assert llm["ok"][0]["fallback"] == "false" and llm["error"][0]["error"] == "providererror"
    by_metric = {}
    for (m, _k), v in c.items():
        by_metric[m] = by_metric.get(m, 0) + v
    assert by_metric["moddy.shades.llm.tokens.input"] == 1000
    assert by_metric["moddy.shades.llm.tokens.output"] == 50
    assert by_metric["moddy.shades.llm.tokens.cached"] == 800
    assert by_metric["moddy.shades.llm.cost_usd"] == pytest.approx(0.0025)
    assert by_metric["moddy.shades.actions"] == 1
    assert by_metric["moddy.shades.judge.decisions"] == 1
    assert any(m == "moddy.shades.turn.duration_s" for (m, _k) in batch.dists)
    llm_s = [x for (m, _k), v in batch.dists.items() if m == "moddy.shades.llm.duration_s"
             for x in v]
    assert sorted(llm_s) == [0.3, 1.2]
    steps = {dict(k)["step"] for (m, k) in batch.dists if m == "moddy.shades.step.duration_s"}
    assert steps == {"gate", "judge"}


def test_metadata_only_no_guild_no_content():
    series, dists = tm.payloads(tm.from_roots([turn_tree()]), now=100,
                                common=["env:test", "service:moddy"])
    text = json.dumps([series, dists])
    assert str(GUILD) not in text and "hunter2" not in text and "t-1" not in text
    assert all(s["tags"][:2] == ["env:test", "service:moddy"] for s in series["series"])


def test_a_crashed_turn_counts_as_crashed():
    batch = tm.from_roots([turn_tree(outcome=None, error="RuntimeError")])
    outcomes = [dict(k)["outcome"] for (m, k) in batch.counts if m == "moddy.shades.turns"]
    assert outcomes == ["crashed"]


def test_an_orphan_llm_call_still_counts():
    tel = Telemetry(exporter=object())
    tel.record_llm(LLMCallRecord(operation="complete", role="summary", provider="bedrock",
                                 model="m", correlation_id="gone", latency_ms=5,
                                 usage=Usage(input_tokens=7)))
    orphan = tel._orphans["gone"][1]
    batch = tm.from_roots([orphan])
    roles = {dict(k).get("role") for (m, k) in batch.counts if m == "moddy.shades.llm.calls"}
    assert roles == {"summary"}


def test_payload_shapes_match_the_datadog_apis():
    series, dists = tm.payloads(tm.from_roots([turn_tree()]), now=1797070000)
    point = series["series"][0]
    assert point["type"] == tm.COUNT and point["interval"] == tm.INTERVAL_S
    assert point["points"] == [{"timestamp": 1797070000, "value": point["points"][0]["value"]}]
    d = dists["series"][0]
    assert d["points"][0][0] == 1797070000 and isinstance(d["points"][0][1], list)


@pytest.mark.parametrize("raw,clean", [
    ("Messages.Purge", "messages.purge"), ("global.anthropic.claude-haiku-5-5",
                                           "global.anthropic.claude-haiku-5-5"),
    (None, "none"), ("", "none"), (True, "true"), ("a b!c", "a_b_c"), ("x" * 300, "x" * 100),
])
def test_tag_values_are_datadog_safe(raw, clean):
    assert tm.tag_value(raw) == clean


def test_sender_posts_both_bodies_with_the_key(no_network):
    sender = tm.MetricsSender("k", "us5.datadoghq.com", env="test", service="moddy")
    assert sender.send([turn_tree()], now=5)
    urls = [u for u, _b, _h in no_network]
    assert urls == ["https://api.us5.datadoghq.com/api/v2/series",
                    "https://api.us5.datadoghq.com/api/v1/distribution_points"]
    assert all(h["DD-API-KEY"] == "k" for _u, _b, h in no_network)
    assert sender.sent == 1 and sender.failed == 0


def test_nothing_to_send_makes_no_call(no_network):
    tel = Telemetry(exporter=object())
    with tel.span("retrieval", "x") as span:
        pass
    assert tm.MetricsSender("k", "s", env="e", service="s").send([span])
    assert no_network == []


def test_a_failing_send_never_raises_and_warns_once(caplog):
    def broken(url, body, headers):
        raise OSError("down")
    sender = tm.MetricsSender("k", "s", env="e", service="s", post=broken)
    with caplog.at_level(logging.DEBUG, logger="moddy.shades.telemetry.metrics"):
        assert sender.send([turn_tree()]) is False
        assert sender.send([turn_tree()]) is False
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "k" not in warnings[0].getMessage().split()
    assert sender.failed == 4


def test_a_refused_key_counts_as_a_failure():
    sender = tm.MetricsSender("k", "s", env="e", service="s", post=lambda *a: 403)
    assert sender.send([turn_tree()]) is False and sender.failed == 2


# ----------------------------------------------------------- the exporter

class Obs:
    def __init__(self):
        self.opened = 0

    def enable(self, **kw):
        pass

    def annotate(self, **kw):
        pass

    def _span(self, **kw):
        self.opened += 1
        return type("S", (), {"finish": lambda self, finish_time=None: None})()

    workflow = task = tool = llm = _span


def test_exporter_builds_the_sender_from_the_environment():
    on = DatadogExporter.from_env({"DD_API_KEY": "k", "DD_SITE": "us5.datadoghq.com",
                                   "DD_ENV": "test"}, llmobs=Obs())
    assert isinstance(on.metrics, tm.MetricsSender)
    off = DatadogExporter.from_env({"DD_API_KEY": "k", "SHADES_TELEMETRY_METRICS": "0"},
                                   llmobs=Obs())
    assert off.metrics is None
    assert DatadogExporter.from_env({}, llmobs=Obs()).metrics is None


def test_metrics_count_every_turn_even_when_spans_are_sampled_out(no_network):
    obs = Obs()
    exporter = DatadogExporter.from_env({"DD_API_KEY": "k", "SHADES_TELEMETRY_SAMPLE_RATE": "0"},
                                        llmobs=obs)
    exporter.export([turn_tree()])
    assert obs.opened == 0 and exporter.skipped == 1
    series = no_network[0][1]["series"]
    assert any(s["metric"] == "moddy.shades.turns" for s in series)


def test_broken_metrics_never_cost_the_spans():
    class Boom:
        def send(self, roots):
            raise RuntimeError("bug")
    obs = Obs()
    exporter = DatadogExporter(obs, metrics=Boom())
    exporter.export([turn_tree()])
    assert obs.opened > 0
