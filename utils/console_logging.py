"""What the process writes on its console: one setup for every entry point.

On Railway (``RAILWAY_ENVIRONMENT`` is set) each record is **one line of JSON on
stdout**, the format Railway's log explorer reads
(https://docs.railway.com/observability/logs#structured-logs):

* ``level`` (``debug`` / ``info`` / ``warn`` / ``error``) gives the colour and the
  ``level=error`` filter. Everything goes to stdout: whatever is written on
  stderr is displayed as an error, warnings included;
* ``message`` keeps its line breaks, so a traceback is one entry, not fifty;
* every other key can be searched (``@logger=moddy.modules.levels``,
  ``@error_type=Forbidden``), including what a call passes in ``extra={...}``.

Anywhere else the same records are readable text, coloured in a terminal.
Stdlib only: this is imported before anything else, by both services.
See docs/infra/RAILWAY.md ("Journalisation").
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, Optional

#: Attributes every LogRecord has: whatever else is on one came from ``extra=``.
_STANDARD = frozenset(vars(logging.makeLogRecord({}))) | {"message", "asctime", "taskName"}
#: Keys of our own that an ``extra`` must not replace.
_RESERVED = frozenset({"message", "msg", "level", "severity", "timestamp", "logger"})

#: ``[WARN] …`` / ``[FAIL] …``: the level already says it.
_STATUS_PREFIX = re.compile(r"^\[(?:OK|WARN|WARNING|FAIL|ERROR|INFO)\]\s*")

#: Beyond this JavaScript (the log explorer) rounds integers, so a Discord id is
#: sent as text.
_MAX_SAFE_INT = 2 ** 53 - 1

#: A runaway message must not become a line the collector cuts (broken JSON).
MAX_MESSAGE = 16_000

TEXT_FORMAT = "%(asctime)s [%(levelname)-8s] %(name)-25s | %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def on_railway() -> bool:
    return bool(os.environ.get("RAILWAY_ENVIRONMENT"))


def railway_level(levelno: int) -> str:
    """The closest of the four levels Railway knows."""
    if levelno >= logging.ERROR:
        return "error"
    if levelno >= logging.WARNING:
        return "warn"
    return "info" if levelno >= logging.INFO else "debug"


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, float, str)):
        return value
    if isinstance(value, int):
        return value if abs(value) <= _MAX_SAFE_INT else str(value)
    if isinstance(value, dict):
        return {str(k): _json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_value(v) for v in value]
    return str(value)


def _shorten(text: str) -> str:
    """Cut the middle: a traceback says what failed in its last lines."""
    if len(text) <= MAX_MESSAGE:
        return text
    half = MAX_MESSAGE // 2
    return f"{text[:half]}\n… ({len(text) - 2 * half} characters cut) …\n{text[-half:]}"


class RailwayFormatter(logging.Formatter):
    """One record → one line of JSON."""

    def format(self, record: logging.LogRecord) -> str:
        message = _STATUS_PREFIX.sub("", record.getMessage(), count=1)
        entry: Dict[str, Any] = {
            "level": railway_level(record.levelno),
            "message": message,
            "logger": record.name,
        }
        for key, value in vars(record).items():
            if key not in _STANDARD and key not in _RESERVED and not key.startswith("_"):
                entry[key] = _json_value(value)
        # `color_message` is uvicorn's own ANSI copy of the message.
        entry.pop("color_message", None)
        if record.levelno >= logging.CRITICAL:
            entry["critical"] = True
        if record.exc_info and record.exc_info[0] is not None:
            entry["error_type"] = record.exc_info[0].__name__
            message = f"{message}\n{self.formatException(record.exc_info)}"
        if record.stack_info:
            message = f"{message}\n{self.formatStack(record.stack_info)}"
        entry["message"] = _shorten(message)
        return json.dumps(entry, ensure_ascii=False, separators=(",", ":"))


class TextFormatter(logging.Formatter):
    """Readable text, with the level coloured when a person is looking."""

    COLORS = {
        logging.DEBUG: "\033[36m",
        logging.INFO: "\033[32m",
        logging.WARNING: "\033[33m",
        logging.ERROR: "\033[31m",
        logging.CRITICAL: "\033[1;31m",
    }

    def __init__(self, *, color: bool = False):
        super().__init__(TEXT_FORMAT, DATE_FORMAT)
        self.color = color

    def formatMessage(self, record: logging.LogRecord) -> str:
        if not self.color:
            return super().formatMessage(record)
        plain = record.levelname
        record.levelname = f"{self.COLORS.get(record.levelno, '')}{plain:<8}\033[0m"
        try:
            return super().formatMessage(record)
        finally:
            record.levelname = plain


class HealthCheckFilter(logging.Filter):
    """Drop the access line of a successful health check (one every few seconds)."""

    _OK = re.compile(r'"(?:GET|HEAD) /(?:health|ping)(?:\?\S*)? HTTP/[\d.]+" 200')

    def filter(self, record: logging.LogRecord) -> bool:
        return not self._OK.search(record.getMessage())


def _log_uncaught(exc_type, exc, traceback) -> None:
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc, traceback)
        return
    logging.getLogger("moddy").critical("Uncaught exception: %s", exc,
                                        exc_info=(exc_type, exc, traceback))


def setup_console_logging(*, log_dir: Optional[Path] = None) -> logging.Logger:
    """Configure the root logger. Call it once, before importing ``config``.

    ``log_dir`` also keeps a capped, rotated ``moddy.log`` there, except on
    Railway: stdout is already collected and the disk is ephemeral.
    """
    debug = os.environ.get("DEBUG", "").strip().lower() in ("1", "true", "yes", "on")
    # DEBUG is opt-in: otherwise every library formats records nobody reads.
    level = logging.DEBUG if debug else logging.INFO

    root = logging.getLogger()
    root.setLevel(level)
    for handler in root.handlers[:]:
        root.removeHandler(handler)

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(RailwayFormatter() if on_railway()
                         else TextFormatter(color=sys.stdout.isatty()))
    root.addHandler(console)

    if log_dir is not None and not on_railway():
        from logging.handlers import RotatingFileHandler

        log_dir.mkdir(exist_ok=True)
        file_handler = RotatingFileHandler(log_dir / "moddy.log", maxBytes=5_000_000,
                                           backupCount=2, encoding="utf-8")
        file_handler.setFormatter(TextFormatter())
        root.addHandler(file_handler)

    for name in ("discord", "discord.http", "asyncio"):
        logging.getLogger(name).setLevel(logging.WARNING)
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, HealthCheckFilter) for f in access.filters):
        access.addFilter(HealthCheckFilter())

    # What would otherwise be raw text on stderr, one "error" per line.
    logging.captureWarnings(True)
    sys.excepthook = _log_uncaught

    return logging.getLogger("moddy")
