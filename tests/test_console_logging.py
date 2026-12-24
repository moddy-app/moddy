"""Console output: the JSON lines Railway reads, and what must not come back."""

import json
import logging
import sys

import pytest

from utils import console_logging as cl


@pytest.fixture
def root(monkeypatch):
    """The real root logger, given back exactly as it was."""
    logger = logging.getLogger()
    before, level, hook = logger.handlers[:], logger.level, sys.excepthook
    yield logger
    logger.handlers[:] = before
    logger.setLevel(level)
    sys.excepthook = hook
    logging.captureWarnings(False)


def line(*args, level=logging.INFO, exc_info=None, extra=None):
    record = logging.getLogger("moddy.x").makeRecord(
        "moddy.x", level, __file__, 1, args[0], args[1:], exc_info, extra=extra)
    out = cl.RailwayFormatter().format(record)
    assert "\n" not in out          # one line, or Railway does not parse it
    return json.loads(out)


@pytest.mark.parametrize("level,expected", [
    (logging.DEBUG, "debug"), (logging.INFO, "info"), (logging.WARNING, "warn"),
    (logging.ERROR, "error"), (logging.CRITICAL, "error")])
def test_levels_are_the_ones_railway_knows(level, expected):
    assert line("hello %s", "é", level=level)["level"] == expected


def test_a_traceback_is_one_entry():
    try:
        raise ValueError("boom")
    except ValueError:
        entry = line("[FAIL] it broke", level=logging.ERROR, exc_info=sys.exc_info())
    assert entry["error_type"] == "ValueError"
    assert entry["message"].startswith("it broke\nTraceback")     # status prefix dropped
    assert entry["message"].endswith("ValueError: boom")


def test_extra_is_searchable_and_ids_are_not_rounded():
    guild_id = 1394001780148535387
    entry = line("x", extra={"guild_id": guild_id, "count": 3, "level": "fake", "obj": object})
    assert entry["guild_id"] == str(guild_id) and entry["count"] == 3
    assert entry["level"] == "info" and isinstance(entry["obj"], str)


def test_feature_tags_stay_and_long_messages_keep_their_end():
    assert line("[Tickets] opened")["message"] == "[Tickets] opened"
    message = line("a" * 50_000 + "END")["message"]
    assert len(message) < cl.MAX_MESSAGE + 100 and message.endswith("END")


def test_on_railway_everything_goes_to_stdout(root, monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("RAILWAY_ENVIRONMENT", "production")
    monkeypatch.delenv("DEBUG", raising=False)
    cl.setup_console_logging(log_dir=tmp_path / "logs")
    logging.getLogger("moddy.y").warning("careful")
    out, err = capsys.readouterr()
    assert json.loads(out) == {"level": "warn", "message": "careful", "logger": "moddy.y"}
    assert err == "" and not (tmp_path / "logs").exists()


def test_elsewhere_it_is_text_plus_a_file(root, monkeypatch, capsys, tmp_path):
    monkeypatch.delenv("RAILWAY_ENVIRONMENT", raising=False)
    cl.setup_console_logging(log_dir=tmp_path / "logs")
    logging.getLogger("moddy.y").error("oops")
    out = capsys.readouterr().out
    assert "[ERROR   ] moddy.y" in out and "\033[" not in out
    assert "oops" in (tmp_path / "logs" / "moddy.log").read_text("utf-8")
    for handler in root.handlers:
        handler.close()


def test_successful_health_checks_are_dropped():
    def keep(path, status):
        record = logging.LogRecord("uvicorn.access", logging.INFO, "", 1,
                                   '%s - "%s %s HTTP/%s" %d',
                                   ("1.2.3.4:5", "GET", path, "1.1", status), None)
        return cl.HealthCheckFilter().filter(record)
    assert not keep("/health", 200)
    assert keep("/health", 503) and keep("/automod/rules_check", 200)


async def test_the_discord_copy_keeps_the_console_handlers(root, monkeypatch, capsys):
    """This cog used to replace them: warnings on stderr, colours, split tracebacks."""
    from types import SimpleNamespace
    from cogs.console_logger import ConsoleLogger
    monkeypatch.setenv("RAILWAY_ENVIRONMENT", "production")
    cl.setup_console_logging()
    console = root.handlers[0]
    monkeypatch.setattr(ConsoleLogger.send_logs_task, "start", lambda *a, **k: None)
    monkeypatch.setattr(ConsoleLogger.send_logs_task, "cancel", lambda *a, **k: None)
    cog = ConsoleLogger(SimpleNamespace())
    try:
        assert root.handlers[0] is console
        logging.getLogger("moddy.z").warning("seen")
        out, err = capsys.readouterr()
        assert [json.loads(x)["message"] for x in out.splitlines()] == ["seen"] and err == ""
        assert cog.log_queue.qsize() == 1
    finally:
        cog.cog_unload()
