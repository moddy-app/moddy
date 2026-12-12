"""Datadog metrics derived from Shades traces (2026-12-12).

Why: LLM Observability spans are not shown on a **shared** Datadog dashboard
(datadog.moddy.app is one; it stayed empty while the spans were there).
Metrics are shown everywhere, so the exporter also turns each finished trace
into a few counters and distributions and sends them with the spans.

Two parts:

- :func:`from_roots` (pure): trace trees → :class:`Batch` (counts summed per
  metric + tags, distribution values listed per metric + tags);
- :class:`MetricsSender`: one ``POST /api/v2/series`` and one
  ``POST /api/v1/distribution_points`` per export batch, with ``urllib``
  (no new dependency). It runs in the exporter's worker thread, off the
  critical path; a failure costs that batch's metrics only (rule 13). Like the
  ``ddtrace`` span export, it talks to Datadog directly, not through the
  gateway: it is observability, not a provider call.

**Every** trace counts, sampling included (``SHADES_TELEMETRY_SAMPLE_RATE``
only thins the spans). Metadata only: no guild id, no user id, no content.
Tag values are bounded vocabularies (outcome, role, model, action, status…).

Metrics (prefix :data:`PREFIX`; ``env`` / ``service`` on every point):

========================  ============  ======================================
metric                    type          tags
========================  ============  ======================================
turns                     count         outcome, tier, wake
turn.duration_s           distribution  outcome
llm.calls                 count         role, model, provider, tier, status,
                                        error, fallback
llm.tokens.input|output   count         role, model
llm.tokens.cached         count         role, model
llm.cost_usd              count         role, model, tier
llm.duration_s            distribution  role, model
actions                   count         action, status, reason
judge.decisions           count         decision, action
step.duration_s           distribution  step
========================  ============  ======================================

Switch: ``SHADES_TELEMETRY_METRICS=0`` turns it off (on by default with the
Datadog exporter).
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.request
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

from shades.telemetry import Span

logger = logging.getLogger("moddy.shades.telemetry.metrics")

PREFIX = "moddy.shades."
#: Datadog count type in the v2 series API.
COUNT = 1
#: Seconds a count point covers (the export loop runs every few seconds).
INTERVAL_S = 10
HTTP_TIMEOUT_S = 5.0
TAG_VALUE_MAX = 100

TagKey = Tuple[Tuple[str, str], ...]


def tag_value(value) -> str:
    """A Datadog-safe tag value: lowercase, ``[a-z0-9_.:/-]``, bounded."""
    if value is None or value == "":
        return "none"
    if isinstance(value, bool):
        return "true" if value else "false"
    text = re.sub(r"[^a-z0-9_.:/-]+", "_", str(value).strip().lower()).strip("_")
    return (text or "none")[:TAG_VALUE_MAX]


def _key(**tags) -> TagKey:
    return tuple(sorted((k, tag_value(v)) for k, v in tags.items()))


@dataclass
class Batch:
    counts: Dict[Tuple[str, TagKey], float] = field(default_factory=dict)
    dists: Dict[Tuple[str, TagKey], List[float]] = field(default_factory=dict)

    def count(self, metric: str, value: float = 1.0, **tags) -> None:
        if not value:
            return
        k = (PREFIX + metric, _key(**tags))
        self.counts[k] = self.counts.get(k, 0.0) + float(value)

    def dist(self, metric: str, value: float, **tags) -> None:
        self.dists.setdefault((PREFIX + metric, _key(**tags)), []).append(float(value))

    def __bool__(self) -> bool:
        return bool(self.counts or self.dists)


def _seconds(span: Span) -> float:
    return round(span.duration_ms / 1000.0, 4)


def _add(batch: Batch, span: Span) -> None:
    tags, metrics = span.tags, span.metrics
    if span.kind == "workflow" and span.name == "turn":
        outcome = tags.get("outcome") or ("crashed" if span.error else None)
        batch.count("turns", outcome=outcome, tier=tags.get("tier"), wake=tags.get("wake"))
        batch.dist("turn.duration_s", _seconds(span), outcome=outcome)
    elif span.kind == "llm":
        role, model = tags.get("role") or span.name, tags.get("model")
        failed = bool(span.error) or tags.get("success") is False
        batch.count("llm.calls", role=role, model=model, provider=tags.get("provider"),
                    tier=tags.get("tier"), status="error" if failed else "ok",
                    error=span.error, fallback=bool(tags.get("fallback_used")))
        for name in ("input", "output"):
            batch.count(f"llm.tokens.{name}", metrics.get(f"{name}_tokens", 0),
                        role=role, model=model)
        batch.count("llm.tokens.cached", metrics.get("cached_input_tokens", 0),
                    role=role, model=model)
        batch.count("llm.cost_usd", metrics.get("cost_micros", 0) / 1_000_000,
                    role=role, model=model, tier=tags.get("tier"))
        batch.dist("llm.duration_s", _seconds(span), role=role, model=model)
    elif span.kind == "tool":
        batch.count("actions", action=span.name, status=tags.get("status"),
                    reason=tags.get("reason"))
    elif span.kind == "task":
        if span.name == "judge":
            batch.count("judge.decisions", decision=tags.get("decision"),
                        action=tags.get("action"))
        batch.dist("step.duration_s", _seconds(span), step=span.name)


def from_roots(roots: Iterable[Span]) -> Batch:
    """Every span of every trace (orphan llm spans included) → one batch."""
    batch = Batch()
    for root in roots:
        for span in root.walk():
            try:
                _add(batch, span)
            except Exception as exc:  # noqa: BLE001 - one odd span costs itself
                logger.debug("metrics: span %s skipped: %s", span.name, exc)
    return batch


def payloads(batch: Batch, *, now: Optional[int] = None,
             common: Iterable[str] = ()) -> Tuple[dict, dict]:
    """(v2 series body, v1 distribution_points body) for one batch."""
    ts = int(now if now is not None else time.time())
    base = list(common)
    series = [{"metric": metric, "type": COUNT, "interval": INTERVAL_S,
               "points": [{"timestamp": ts, "value": value}],
               "tags": base + [f"{k}:{v}" for k, v in key]}
              for (metric, key), value in sorted(batch.counts.items())]
    dists = [{"metric": metric, "points": [[ts, values]],
              "tags": base + [f"{k}:{v}" for k, v in key]}
             for (metric, key), values in sorted(batch.dists.items())]
    return {"series": series}, {"series": dists}


def _urllib_post(url: str, body: bytes, headers: dict) -> int:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as resp:  # noqa: S310 - fixed https host
        return resp.status


class MetricsSender:
    """Sends a batch to Datadog. Never raises; counts what it lost."""

    def __init__(self, api_key: str, site: str, *, env: str, service: str, post=None):
        self._key = api_key
        self._api = f"https://api.{site}"
        self._common = [f"env:{tag_value(env)}", f"service:{tag_value(service)}"]
        self._post = post or _urllib_post
        self.sent = 0
        self.failed = 0
        self._warned = False

    def send(self, roots: List[Span], *, now: Optional[int] = None) -> bool:
        batch = from_roots(roots)
        if not batch:
            return True
        series, dists = payloads(batch, now=now, common=self._common)
        headers = {"DD-API-KEY": self._key, "Content-Type": "application/json"}
        ok = True
        for path, body in (("/api/v2/series", series), ("/api/v1/distribution_points", dists)):
            if not body["series"]:
                continue
            try:
                status = self._post(self._api + path, json.dumps(body).encode(), headers)
                ok = ok and 200 <= status < 300
                if not 200 <= status < 300:
                    self._fail(f"{path} HTTP {status}")
            except Exception as exc:  # noqa: BLE001 - a lost batch, never a crash
                ok = False
                self._fail(f"{path} {type(exc).__name__}")
        if ok:
            self.sent += 1
        return ok

    def _fail(self, what: str) -> None:
        self.failed += 1
        log = logger.debug if self._warned else logger.warning
        self._warned = True
        log("Shades metrics not sent to Datadog (%s); later failures are logged at debug", what)
