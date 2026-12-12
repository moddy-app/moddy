"""Shades metrics are declared once with bounded dimensions (P1-09 §5.3)."""

from stats import registry

EXPECTED = {"shades.turns", "shades.gate_calls", "shades.gate_yes", "shades.cost_micros",
            "shades.conversations_started", "shades.conversations_resumed", "shades.blocks",
            "shades.optouts", "shades.actions", "shades.lint_regenerations", "shades.observed"}


def test_every_shades_metric_is_declared_per_server():
    declared = {m.key: m for m in registry._ALL if m.key.startswith("shades.")}
    assert EXPECTED <= set(declared)
    for metric in declared.values():
        assert metric.scope == registry.SCOPE_GUILD
        assert not any(d.endswith("_id") or d in ("user", "channel", "message", "text")
                       for d in metric.dimensions), metric.key
    assert declared["shades.cost_micros"].unit == registry.UNIT_MICRO_USD


def test_turn_metrics_from_verdicts():
    from types import SimpleNamespace

    from shades import metrics

    calls = []
    bot = SimpleNamespace(stats=SimpleNamespace(
        incr=lambda key, **kw: calls.append((key, kw.get("dims")))))
    metrics.turn(bot, 1, "reply", {"conversation": "resumed", "lint": {"regenerated": True},
                                   "attempt": {"level": "serious", "blocked_s": 3600},
                                   "actions": [{"action": "shades.react", "status": "failed"}]})
    keys = [k for k, _ in calls]
    assert keys == ["shades.turns", "shades.conversations_resumed", "shades.blocks",
                    "shades.lint_regenerations", "shades.actions"]
    metrics.turn(SimpleNamespace(), 1, "reply", {})        # no stats service: nothing, no error
