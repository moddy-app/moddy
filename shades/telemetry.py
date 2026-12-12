"""Shades telemetry: one trace per turn, our own interface (PLAN §15.1, P1-09).

Shades code calls::

    with telemetry.span("task", "gate", trace_id=turn_id, guild_id=...) as s:
        ...
        s.set(decision="speak", tokens=12)

and never knows where spans go. ``kind`` is one of :data:`KINDS` (the
vocabulary of Datadog LLM Observability). Nested ``span()`` calls are linked
through a context variable: a span opened inside another is its child and
inherits its trace id (the turn's ``correlation_id``).

**Default: no-op.** Without an exporter, :func:`Telemetry.span` hands back
one shared inert span: no allocation, no clock read, nothing kept.

**Never on the critical path.** With an exporter (``SHADES_TELEMETRY=datadog``,
``shades/telemetry_datadog.py``), finished root spans go to a bounded queue
(:data:`QUEUE_MAX` trees; the oldest is dropped when full and counted in
:attr:`Telemetry.dropped`) and a background loop exports them in batches.
An exporter that raises or hangs costs its batch only (rule 13).

**Metadata only by default** (PLAN §15.1, §9.7): ids, durations, tokens,
costs, models, decisions. Never a name, never content. ``content`` is kept on
a span only when :meth:`Telemetry.content_allowed` said so for that turn
(test servers listed in ``SHADES_TELEMETRY_CONTENT_GUILD_IDS``, nobody in the
turn opted out); otherwise :meth:`Span.content` drops it.

LLM spans come from the gateway's ``on_llm_call`` hook (``LLMCallRecord``,
metadata only): :meth:`Telemetry.record_llm` attaches them to the trace of
their ``correlation_id``. The gateway never imports this module.
"""

from __future__ import annotations

import asyncio
import contextvars
import itertools
import logging
import os
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, Iterator, List, Optional, Protocol

logger = logging.getLogger("moddy.shades.telemetry")

KINDS = ("workflow", "task", "llm", "tool", "retrieval", "embedding")
QUEUE_MAX = 500
BATCH_MAX = 50
FLUSH_INTERVAL_S = 5.0
EXPORT_TIMEOUT_S = 10.0
#: Tag values are short scalars: anything else is turned into a short string.
TAG_MAX_CHARS = 100
#: An LLM call whose trace is not open any more waits this long for nothing.
ORPHAN_TTL_S = 120.0

_ids = itertools.count(1)


def _scalar(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    text = str(value)
    return text if len(text) <= TAG_MAX_CHARS else text[: TAG_MAX_CHARS - 1] + "…"


@dataclass
class Span:
    kind: str
    name: str
    trace_id: str
    span_id: int
    parent_id: Optional[int] = None
    start_ns: int = 0
    end_ns: int = 0
    tags: Dict[str, Any] = field(default_factory=dict)
    metrics: Dict[str, float] = field(default_factory=dict)
    error: Optional[str] = None
    children: List["Span"] = field(default_factory=list)
    #: Input / output text, only when content was allowed for this trace.
    input: Optional[str] = None
    output: Optional[str] = None
    content_ok: bool = False

    def set(self, **values: Any) -> "Span":
        """Numbers go to ``metrics``, anything else to ``tags`` (short scalars).
        Ids (``*_id``) and versions are tags even when they are numbers."""
        for key, value in values.items():
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or key.endswith(("_id", "_version")) or key in ("tier",)):
                self.tags[key] = _scalar(value)
            else:
                self.metrics[key] = value
        return self

    def content(self, *, input: Optional[str] = None, output: Optional[str] = None) -> None:
        if not self.content_ok:
            return
        if input is not None:
            self.input = input[:4000]
        if output is not None:
            self.output = output[:4000]

    @property
    def duration_ms(self) -> float:
        return max(0, self.end_ns - self.start_ns) / 1e6

    def walk(self) -> Iterator["Span"]:
        yield self
        for child in self.children:
            yield from child.walk()


class _NullSpan:
    """The span handed out when telemetry is off: every method does nothing."""

    trace_id = ""
    kind = name = ""

    def set(self, **values: Any) -> "_NullSpan":
        return self

    def content(self, **values: Any) -> None:
        return None


NULL_SPAN = _NullSpan()

_current: contextvars.ContextVar[Optional[Span]] = contextvars.ContextVar(
    "shades_span", default=None)


class Exporter(Protocol):
    #: The exporter may receive content (it still only gets it when allowed).
    accepts_content: bool

    def export(self, roots: List[Span]) -> None:  # pragma: no cover - protocol
        """Send finished root spans (with their children). May block: it runs
        in a worker thread. May raise: the batch is dropped."""


class Telemetry:
    def __init__(self, exporter: Optional[Exporter] = None, *, queue_max: int = QUEUE_MAX,
                 content_guild_ids: Iterable[int] = ()):
        self.exporter = exporter
        self.queue: deque = deque(maxlen=queue_max)
        self.dropped = 0
        self.exported = 0
        self.failures = 0
        self.content_guild_ids = frozenset(int(g) for g in content_guild_ids)
        self._open: Dict[str, Span] = {}          # trace_id -> open root
        self._orphans: Dict[str, tuple] = {}      # llm spans waiting for their root
        self._task: Optional[asyncio.Task] = None

    @property
    def enabled(self) -> bool:
        return self.exporter is not None

    # ------------------------------------------------------------- spans

    @contextmanager
    def span(self, kind: str, name: str, *, trace_id: Optional[str] = None,
             content: bool = False, **tags: Any):
        if self.exporter is None:
            yield NULL_SPAN
            return
        if kind not in KINDS:
            raise ValueError(f"unknown span kind {kind!r}")
        parent = _current.get()
        trace = trace_id or (parent.trace_id if parent is not None else f"t{next(_ids)}")
        span = Span(kind=kind, name=name, trace_id=trace, span_id=next(_ids),
                    parent_id=parent.span_id if parent is not None else None,
                    start_ns=time.monotonic_ns(),
                    content_ok=bool(content or (parent is not None and parent.content_ok)
                                    ) and getattr(self.exporter, "accepts_content", False))
        span.set(**tags)
        if parent is not None:
            parent.children.append(span)
        else:
            self._open[trace] = span
        token = _current.set(span)
        try:
            yield span
        except BaseException as exc:
            span.error = type(exc).__name__
            raise
        finally:
            _current.reset(token)
            span.end_ns = time.monotonic_ns()
            if parent is None:
                self._open.pop(trace, None)
                self._adopt_orphans(span)
                self._enqueue(span)

    def current(self):
        span = _current.get()
        return span if span is not None else NULL_SPAN

    def _enqueue(self, root: Span) -> None:
        if len(self.queue) == self.queue.maxlen:
            self.dropped += 1  # the deque drops the oldest
        self.queue.append(root)

    # ------------------------------------------------------- llm (gateway)

    def record_llm(self, record) -> None:
        """Gateway hook (``LLMCallRecord``): an ``llm`` span under its turn."""
        if self.exporter is None:
            return
        try:
            end = time.monotonic_ns()
            span = Span(kind="llm", name=record.role, trace_id=record.correlation_id or "",
                        span_id=next(_ids), start_ns=end - int(record.latency_ms) * 1_000_000,
                        end_ns=end)
            span.set(role=record.role, feature=record.feature, provider=record.provider,
                     model=record.model, tier=record.tier, catalog_version=record.catalog_version,
                     finish_reason=record.finish_reason, fallback_used=record.fallback_used,
                     operation=record.operation, success=record.success,
                     input_tokens=record.usage.input_tokens,
                     output_tokens=record.usage.output_tokens,
                     cached_input_tokens=record.usage.cached_input_tokens,
                     cost_micros=record.cost_micros, latency_ms=record.latency_ms)
            if record.error_type:
                span.error = record.error_type
            root = self._open.get(span.trace_id)
            parent = _current.get()
            if parent is not None and parent.trace_id == span.trace_id:
                span.parent_id = parent.span_id
                parent.children.append(span)
            elif root is not None:
                span.parent_id = root.span_id
                root.children.append(span)
            else:
                self._orphans[span.trace_id] = (time.monotonic(), span)
                self._expire_orphans()
        except Exception as exc:  # noqa: BLE001 - telemetry never breaks a call
            logger.debug("record_llm failed: %s", exc)

    def _adopt_orphans(self, root: Span) -> None:
        entry = self._orphans.pop(root.trace_id, None)
        if entry is not None:
            entry[1].parent_id = root.span_id
            root.children.append(entry[1])

    def _expire_orphans(self) -> None:
        now = time.monotonic()
        for trace, (seen, span) in list(self._orphans.items()):
            if now - seen > ORPHAN_TTL_S or len(self._orphans) > QUEUE_MAX:
                self._orphans.pop(trace, None)
                self._enqueue(span)  # exported alone rather than lost

    # ---------------------------------------------------------- content

    def content_allowed(self, guild_id: Optional[int], *, opted_out: bool) -> bool:
        """Content may be exported for this turn: test server, nobody opted out."""
        return (self.exporter is not None and getattr(self.exporter, "accepts_content", False)
                and guild_id in self.content_guild_ids and not opted_out)

    def drop_content(self) -> int:
        """Remove every input / output still waiting in the queue (erasure).

        Spans carry no member id, so an erasure request cannot pick one
        member's traces: it drops the content of all queued traces (rare,
        cheap; metadata is kept). Returns the number of spans cleared.
        """
        cleared = 0
        for root in list(self.queue):
            for span in root.walk():
                if span.input is not None or span.output is not None:
                    span.input = span.output = None
                    cleared += 1
                span.content_ok = False
        return cleared

    # ----------------------------------------------------------- export

    async def flush(self) -> int:
        """Export one batch. Never raises; returns the number of roots sent."""
        if self.exporter is None or not self.queue:
            return 0
        batch = [self.queue.popleft() for _ in range(min(BATCH_MAX, len(self.queue)))]
        try:
            await asyncio.wait_for(asyncio.to_thread(self.exporter.export, batch),
                                   timeout=EXPORT_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 - the exporter costs its batch only
            self.failures += 1
            logger.warning("Shades telemetry export failed (%d spans dropped): %s",
                           len(batch), type(exc).__name__)
            return 0
        self.exported += len(batch)
        return len(batch)

    async def _loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(FLUSH_INTERVAL_S)
                while await self.flush():
                    pass
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - a loop never dies
                logger.exception("Shades telemetry loop iteration failed")

    def start(self, spawn=None) -> None:
        if self.exporter is None or self._task is not None:
            return
        coro = self._loop()
        if spawn is not None:
            self._task = spawn(coro, name="shades-telemetry")
        else:
            self._task = asyncio.get_event_loop().create_task(coro)

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None and hasattr(task, "cancel"):
            task.cancel()
        while await self.flush():
            pass


#: The process-wide instance (no-op until :func:`configure`).
telemetry = Telemetry()


def _guild_ids(raw: str) -> List[int]:
    return [int(p) for p in raw.replace(";", ",").split(",") if p.strip().isdigit()]


def configure(env: Optional[Dict[str, str]] = None) -> Telemetry:
    """Build :data:`telemetry` from the environment (``SHADES_TELEMETRY``)."""
    global telemetry
    env = os.environ if env is None else env
    choice = (env.get("SHADES_TELEMETRY") or "").strip().lower()
    exporter = None
    if choice == "datadog":
        try:
            from shades.telemetry_datadog import DatadogExporter

            exporter = DatadogExporter.from_env(env)
        except Exception as exc:  # noqa: BLE001 - no export is a safe answer
            logger.warning("SHADES_TELEMETRY=datadog but the exporter is unavailable: %s", exc)
    elif choice and choice != "none":
        logger.warning("Unknown SHADES_TELEMETRY=%r (expected none | datadog)", choice)
    telemetry = Telemetry(exporter, content_guild_ids=_guild_ids(
        env.get("SHADES_TELEMETRY_CONTENT_GUILD_IDS", "")))
    return telemetry


def get() -> Telemetry:
    return telemetry


async def _erase(bot, user_id: int) -> Dict[str, int]:
    """``shades.privacy`` eraser: no queued trace keeps any content after it."""
    return {"telemetry_spans": telemetry.drop_content()}


def _register_eraser() -> None:
    from shades import privacy

    privacy.register_eraser("telemetry", _erase)


_register_eraser()
