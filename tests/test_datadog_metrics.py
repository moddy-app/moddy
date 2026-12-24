"""Datadog bot metrics: buffer, error counter, collector, switch."""

import json
import logging
import math
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from cogs import datadog_metrics as cog_module
from utils.datadog_metrics import COUNT, GAUGE, PREFIX, DatadogSender, ErrorCounter, MetricsBuffer

ROOT = Path(__file__).resolve().parent.parent


def _by_name(series):
    return {s["metric"].removeprefix(PREFIX): s for s in series}


def _fake_bot(ready=True, latency=0.042):
    return SimpleNamespace(
        is_ready=lambda: ready, latency=latency,
        guilds=[SimpleNamespace(member_count=10), SimpleNamespace(member_count=None)],
        launch_time=datetime.now(timezone.utc), db=object(), redis=None,
    )


def test_counts_are_summed_and_the_buffer_empties():
    buffer = MetricsBuffer()
    buffer.count("commands", command="ping", status="ok")
    buffer.count("commands", command="ping", status="ok")
    buffer.gauge("guilds", 3)
    buffer.gauge("guilds", 4)

    series = _by_name(buffer.drain(interval=30, common=["env:test"], now=100))

    assert series["commands"]["type"] == COUNT
    assert series["commands"]["interval"] == 30
    assert series["commands"]["points"] == [{"timestamp": 100, "value": 2}]
    assert series["commands"]["tags"] == ["env:test", "command:ping", "status:ok"]
    assert series["guilds"]["type"] == GAUGE
    assert series["guilds"]["points"][0]["value"] == 4
    assert buffer.drain(interval=30) == []


def test_errors_are_counted_without_their_message():
    buffer = MetricsBuffer()
    handler = ErrorCounter(buffer)
    log = logging.getLogger("moddy.test_dd.deep.child")
    log.addHandler(handler)
    try:
        log.warning("not counted")
        log.error("user 123 said something private")
    finally:
        log.removeHandler(handler)

    [series] = buffer.drain(interval=30)
    assert series["tags"] == ["level:error", "source:moddy.test_dd"]
    assert "private" not in json.dumps(series)


def test_collect_reads_the_bot_state():
    cog = cog_module.DatadogMetrics(_fake_bot(), sender=None)
    cog.collect()
    series = _by_name(cog.buffer.drain(interval=30))

    value = lambda name: series[name]["points"][0]["value"]
    assert value("up") == 1
    assert value("guilds") == 2
    assert value("members") == 10
    assert value("latency_ms") == 42
    assert value("database.up") == 1
    assert value("redis.up") == 0


def test_collect_when_the_gateway_is_down():
    cog = cog_module.DatadogMetrics(_fake_bot(ready=False, latency=math.nan), sender=None)
    cog.collect()
    series = _by_name(cog.buffer.drain(interval=30))

    assert series["up"]["points"][0]["value"] == 0
    assert "latency_ms" not in series
    assert "guilds" not in series


def test_subcommands_count_under_their_root():
    cog = cog_module.DatadogMetrics(_fake_bot(), sender=None)
    sub = SimpleNamespace(name="add", root_parent=SimpleNamespace(name="levels"))
    cog._count_command(sub, "ok")
    cog._count_command(None, "error")

    tags = [s["tags"] for s in cog.buffer.drain(interval=30, common=[])]
    assert ["command:levels", "status:ok"] in tags
    assert ["command:none", "status:error"] in tags


async def test_without_an_api_key_nothing_is_loaded(monkeypatch):
    monkeypatch.delenv("DD_API_KEY", raising=False)
    added = []

    async def add_cog(cog):
        added.append(cog)

    await cog_module.setup(SimpleNamespace(add_cog=add_cog))
    assert added == []


async def test_a_failed_send_returns_false_and_does_not_raise():
    # Nothing listens on this port: the connection is refused.
    sender = DatadogSender("test-key", "invalid.localhost:1")
    assert await sender.send([{"metric": "x"}]) is False


def test_the_dashboard_only_queries_metrics_the_bot_sends():
    cog = cog_module.DatadogMetrics(_fake_bot(), sender=None)
    cog.collect()
    sent = {s["metric"] for s in cog.buffer.drain(interval=30)}
    sent |= {PREFIX + n for n in ("commands", "errors", "gateway.events", "guilds.joined", "guilds.left")}

    dashboard = (ROOT / "docs/infra/datadog/bot-dashboard.json").read_text(encoding="utf-8")
    widgets = json.loads(dashboard)["widgets"]
    queried = set()
    for widget in widgets:
        for request in widget["definition"]["requests"]:
            for query in request["queries"]:
                queried.add(query["query"].split(":", 1)[1].split("{", 1)[0])

    assert queried and queried <= sent
