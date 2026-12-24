"""Bot health metrics sent to Datadog, without an agent.

Pure part of ``cogs/datadog_metrics.py``: it buffers counts and gauges and
posts them to ``POST /api/v2/series`` with aiohttp (no new dependency).

Metadata only: no guild id, no user id, no content. Tag values are bounded
(command name, shard id, logger name, level).

A failed send drops that batch and never raises: monitoring must not be able
to affect the bot.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Dict, Optional, Tuple

import aiohttp

logger = logging.getLogger("moddy.datadog")

PREFIX = "moddy.bot."
COUNT = 1
GAUGE = 3
HTTP_TIMEOUT_S = 5.0
TAG_VALUE_MAX = 100

TagKey = Tuple[Tuple[str, str], ...]


def tag_value(value) -> str:
    """A Datadog-safe tag value: lowercase, ``[a-z0-9_.:/-]``, bounded."""
    text = re.sub(r"[^a-z0-9_.:/-]+", "_", str(value or "").strip().lower()).strip("_")
    return (text or "none")[:TAG_VALUE_MAX]


def _key(tags: dict) -> TagKey:
    return tuple(sorted((k, tag_value(v)) for k, v in tags.items()))


class MetricsBuffer:
    """Counts are summed until the next flush; a gauge keeps its last value."""

    def __init__(self):
        self._counts: Dict[Tuple[str, TagKey], float] = {}
        self._gauges: Dict[Tuple[str, TagKey], float] = {}

    def count(self, metric: str, value: float = 1, **tags) -> None:
        key = (PREFIX + metric, _key(tags))
        self._counts[key] = self._counts.get(key, 0) + value

    def gauge(self, metric: str, value: float, **tags) -> None:
        self._gauges[(PREFIX + metric, _key(tags))] = value

    def drain(self, *, interval: int, common=(), now: Optional[int] = None) -> list:
        """Empty the buffer into a list of v2 series."""
        ts = int(now if now is not None else time.time())
        series = []
        for kind, values in ((COUNT, self._counts), (GAUGE, self._gauges)):
            for (metric, key), value in sorted(values.items()):
                entry = {
                    "metric": metric,
                    "type": kind,
                    "points": [{"timestamp": ts, "value": value}],
                    "tags": list(common) + [f"{k}:{v}" for k, v in key],
                }
                if kind == COUNT:
                    entry["interval"] = interval
                series.append(entry)
        self._counts, self._gauges = {}, {}
        return series


class ErrorCounter(logging.Handler):
    """Counts every ERROR / CRITICAL log record, by logger name (never the message)."""

    def __init__(self, buffer: MetricsBuffer):
        super().__init__(level=logging.ERROR)
        self._buffer = buffer

    def emit(self, record: logging.LogRecord) -> None:
        source = ".".join(record.name.split(".")[:2])
        self._buffer.count("errors", source=source, level=record.levelname)


class DatadogSender:
    def __init__(self, api_key: str, site: str):
        self._url = f"https://api.{site}/api/v2/series"
        self._headers = {"DD-API-KEY": api_key, "Content-Type": "application/json"}
        self._warned = False

    async def send(self, series: list) -> bool:
        if not series:
            return True
        try:
            timeout = aiohttp.ClientTimeout(total=HTTP_TIMEOUT_S)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    self._url, data=json.dumps({"series": series}), headers=self._headers
                ) as response:
                    if 200 <= response.status < 300:
                        self._warned = False
                        return True
                    reason = f"HTTP {response.status}"
        except Exception as exc:  # noqa: BLE001 - a lost batch, never a crash
            reason = type(exc).__name__
        # Warning, not error: ErrorCounter must not count our own failures.
        log = logger.debug if self._warned else logger.warning
        self._warned = True
        log("Bot metrics not sent to Datadog (%s); later failures are logged at debug", reason)
        return False
