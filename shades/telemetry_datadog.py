"""Datadog LLM Observability exporter for Shades telemetry (P1-09, PLAN §15.1).

Optional. Only imported when ``SHADES_TELEMETRY=datadog``; ``ddtrace`` is
imported lazily here and nowhere else (``ddtrace`` 4.17.2 is in
``requirements.txt``). Without it, :func:`from_env` raises and
:func:`shades.telemetry.configure` falls back to no export.

It also sends ``moddy.shades.*`` metrics derived from every trace
(:mod:`shades.telemetry_metrics`; ``SHADES_TELEMETRY_METRICS=0`` = off): a
shared Datadog dashboard shows metrics, not LLM Observability spans.

Configuration (Datadog's own variables, read by ``LLMObs.enable``):

- ``DD_API_KEY``, ``DD_SITE`` (``us5.datadoghq.com`` for Moddy);
- agentless mode: ``DD_LLMOBS_AGENTLESS_ENABLED=1`` (no Datadog agent on
  Railway);
- ``DD_LLMOBS_ML_APP`` (default ``moddy-shades``);
- ``SHADES_TELEMETRY_SAMPLE_RATE`` (0..1, default 1.0): fraction of turns
  exported. Turns on servers listed in ``SHADES_TELEMETRY_CONTENT_GUILD_IDS``
  are always exported.

- ``DD_SERVICE`` (default ``moddy``), ``DD_ENV`` (default ``production``);
- ``DD_APM_TRACING_ENABLED=false``: **required** on Railway. Only LLM
  Observability is used; without it ``ddtrace`` also tries to send APM traces.

``LLMObs.enable`` is called with ``integrations_enabled=False``: nothing is
patched (Moddy's LLM calls go through ``aiohttp`` in the gateway, not a
provider SDK); every span comes from :mod:`shades.telemetry`.

Spans are replayed after the turn (the export runs in a worker thread, off the
critical path). Each Datadog span gets the real start (``start_ns``) and is
finished at the real end (``finish(finish_time=...)``), so durations are the
turn's, not the replay's. Checked against ``ddtrace`` 4.17.2 (spans captured
before sending, P1-09 follow-up); not yet seen in a real Datadog account.

Measured cost: about 24 MB of RSS for ``import ddtrace.llmobs`` +
``LLMObs.enable`` (macOS, Python 3.11, docs/infra/RAILWAY.md).
"""

from __future__ import annotations

import hashlib
import logging
import time
from typing import Any, Dict, List, Optional

from shades.telemetry import Span

logger = logging.getLogger("moddy.shades.telemetry.datadog")

DEFAULT_ML_APP = "moddy-shades"
DEFAULT_SERVICE = "moddy"
DEFAULT_ENV = "production"


def _sampled(trace_id: str, rate: float) -> bool:
    if rate >= 1.0:
        return True
    if rate <= 0.0:
        return False
    digest = hashlib.blake2b(trace_id.encode(), digest_size=4).digest()
    return int.from_bytes(digest, "big") / 0xFFFFFFFF < rate


class DatadogExporter:
    accepts_content = True

    def __init__(self, llmobs: Any, *, sample_rate: float = 1.0,
                 always_guild_ids: frozenset = frozenset(), metrics: Any = None):
        self.llmobs = llmobs
        self.sample_rate = sample_rate
        self.always_guild_ids = always_guild_ids
        #: shades.telemetry_metrics.MetricsSender, or None (SHADES_TELEMETRY_METRICS=0).
        self.metrics = metrics
        self.skipped = 0

    @classmethod
    def from_env(cls, env: Dict[str, str], *, llmobs: Any = None) -> "DatadogExporter":
        if llmobs is None:
            from ddtrace.llmobs import LLMObs  # lazy: only with SHADES_TELEMETRY=datadog

            llmobs = LLMObs
        llmobs.enable(
            # ``agent_service`` is ddtrace 4's name for the former ``ml_app``.
            agent_service=env.get("DD_LLMOBS_ML_APP") or DEFAULT_ML_APP,
            agentless_enabled=(env.get("DD_LLMOBS_AGENTLESS_ENABLED", "1").lower()
                               in ("1", "true", "yes")),
            api_key=env.get("DD_API_KEY") or None,
            site=env.get("DD_SITE") or None,
            integrations_enabled=False,
            service=env.get("DD_SERVICE") or DEFAULT_SERVICE,
            env=env.get("DD_ENV") or DEFAULT_ENV,
        )
        try:
            rate = float(env.get("SHADES_TELEMETRY_SAMPLE_RATE", "1") or 1)
        except ValueError:
            rate = 1.0
        from shades.telemetry import _guild_ids

        metrics = None
        if env.get("DD_API_KEY") and (env.get("SHADES_TELEMETRY_METRICS", "1").strip().lower()
                                      not in ("0", "false", "no", "off")):
            from shades.telemetry_metrics import MetricsSender

            metrics = MetricsSender(env["DD_API_KEY"], env.get("DD_SITE") or "datadoghq.com",
                                    env=env.get("DD_ENV") or DEFAULT_ENV,
                                    service=env.get("DD_SERVICE") or DEFAULT_SERVICE)
        return cls(llmobs, sample_rate=max(0.0, min(1.0, rate)), always_guild_ids=frozenset(
            _guild_ids(env.get("SHADES_TELEMETRY_CONTENT_GUILD_IDS", ""))), metrics=metrics)

    # -------------------------------------------------------------- export

    def export(self, roots: List[Span]) -> None:
        if self.metrics is not None:
            # Every trace counts (before sampling); metrics are what a shared
            # dashboard shows (shades/telemetry_metrics.py).
            try:
                self.metrics.send(roots)
            except Exception as exc:  # noqa: BLE001 - metrics never cost the spans
                logger.debug("Shades metrics failed: %s", exc)
        now_wall, now_mono = time.time_ns(), time.monotonic_ns()
        for root in roots:
            guild = root.tags.get("guild_id")
            always = guild is not None and int(guild) in self.always_guild_ids
            if not always and not _sampled(root.trace_id, self.sample_rate):
                self.skipped += 1
                continue
            self._emit(root, now_wall - now_mono)

    def _open(self, span: Span):
        kind = span.kind
        if kind == "llm":
            return self.llmobs.llm(model_name=span.tags.get("model") or "unknown",
                                   model_provider=span.tags.get("provider") or "unknown",
                                   name=span.name)
        if kind == "embedding":
            return self.llmobs.embedding(model_name=span.tags.get("model") or "unknown",
                                         model_provider=span.tags.get("provider") or "unknown",
                                         name=span.name)
        return getattr(self.llmobs, kind)(name=span.name)

    def _emit(self, span: Span, wall_offset_ns: int) -> None:
        """One span and its children, opened at the real start, finished at the real end."""
        dd = self._open(span)
        try:
            try:
                dd.start_ns = span.start_ns + wall_offset_ns
            except Exception:  # noqa: BLE001 - the timing is best effort
                pass
            metrics: Dict[str, float] = dict(span.metrics)
            metrics["duration_ms"] = span.duration_ms
            if span.kind == "llm" and ("input_tokens" in metrics or "output_tokens" in metrics):
                metrics["total_tokens"] = (metrics.get("input_tokens", 0)
                                           + metrics.get("output_tokens", 0))
            tags = {k: str(v) for k, v in span.tags.items() if v is not None}
            tags["trace_id"] = span.trace_id
            if span.error:
                tags["error"] = span.error
            annotation: Dict[str, Any] = {"span": dd, "metrics": metrics, "tags": tags,
                                          "metadata": {"kind": span.kind}}
            if span.content_ok:
                if span.input is not None:
                    annotation["input_data"] = span.input
                if span.output is not None:
                    annotation["output_data"] = span.output
            self.llmobs.annotate(**annotation)
            for child in span.children:
                self._emit(child, wall_offset_ns)
            if span.error:
                try:
                    dd.error = 1
                except Exception:  # noqa: BLE001
                    pass
        finally:
            end_ns = (span.end_ns or span.start_ns) + wall_offset_ns
            finish = getattr(dd, "finish", None)
            if callable(finish):
                try:
                    finish(finish_time=end_ns / 1e9)
                except TypeError:
                    finish()
            else:  # a context manager without finish() (fakes)
                exit_ = getattr(dd, "__exit__", None)
                if callable(exit_):
                    exit_(None, None, None)


def flush(llmobs: Optional[Any] = None) -> None:
    """Ask the SDK to send what it buffered (shutdown)."""
    try:
        if llmobs is None:
            from ddtrace.llmobs import LLMObs

            llmobs = LLMObs
        llmobs.flush()
    except Exception as exc:  # noqa: BLE001
        logger.debug("LLMObs flush failed: %s", exc)
