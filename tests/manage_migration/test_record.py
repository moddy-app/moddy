"""The team's record of a transfer: card on the webhook + settings before / after."""

import json

from core.managemigration import record
from utils.tech_logger import TechLogger

from .service_fakes import ADMIN, GUILD, build

SECRET = "900000000000000001"


class Tech:
    def __init__(self):
        self.calls = []

    async def log_manage_migration(self, state, lines, **kwargs):
        self.calls.append((state, "\n".join(lines), kwargs))


def _with_tech(monkeypatch, **kwargs):
    service, bot, client = build(monkeypatch, **kwargs)
    bot.tech_logger = Tech()
    return service, bot, bot.tech_logger


async def test_done_then_cancelled(monkeypatch):
    service, bot, tech = _with_tech(monkeypatch)
    await service.start(bot.guild, "moddy", ADMIN)
    state, card, extra = tech.calls[0]
    content = extra["content"]
    assert state == "done" and str(GUILD) in card and "welcome" in card
    assert extra["filename"] == f"transfer-{GUILD}.txt"
    manage, moddy, after = (content.index(f"{title}") for title in (
        "BEFORE: SETTINGS ON MANAGE", "BEFORE: SETTINGS ON MODDY", "AFTER: SETTINGS ON MODDY"))
    assert manage < moddy < after
    assert "--- logs ---" in content[after:] and "--- logs ---" not in content[moddy:after]

    await service.cancel(bot.guild, ADMIN)
    state, _, extra = tech.calls[1]
    before, after = extra["content"].split("AFTER: SETTINGS ON MODDY")
    assert state == "cancelled"
    assert "--- logs ---" in before and "(nothing)" in after


async def test_a_failure_is_reported_too(monkeypatch):
    service, bot, tech = _with_tech(monkeypatch, parts={"logs": {"data": {"broken": True}}})
    await service.start(bot.guild, "moddy", ADMIN)
    state, card, extra = tech.calls[0]
    assert state == "failed" and "modules_failed" in card and extra["content"]


async def test_an_unreadable_record_never_breaks_a_transfer(monkeypatch):
    service, bot, tech = _with_tech(monkeypatch)
    monkeypatch.setattr(record, "build", lambda **_: 1 / 0)
    row = await service.start(bot.guild, "moddy", ADMIN)
    assert row["state"] == "done" and tech.calls[0][2]["content"] is None


def test_members_data_is_counted_not_copied():
    export = {key: {"data": {"config": {"a": 1}, **{
        name: [{"userId": SECRET}] for name in names}}} for key, names in record.MEMBER_DATA.items()}
    text = record.build(header=["x"], results={}, export=export, before={}, after={},
                        name_of=lambda _: None)
    assert SECRET not in text and text.count("(1 not copied") == len(export)


def test_names_pictures_and_unchanged():
    text = record.build(
        header=["x"], results={"Welcome [done]": ["one"]},
        export={"welcome": {"data": {"channelId": 123456789012345678, "image": "A" * 9000}},
                "logs": {"error": "unreadable"}},
        before={"starboard": {"on": 1}}, after={"starboard": {"on": 1}, "logs": {"é": 1}},
        name_of=lambda value: "#accueil" if value == 123456789012345678 else None)
    assert "123456789012345678  #accueil" in text and "A" * 100 not in text
    assert "(unreadable)" in text and "Unchanged: starboard" in text
    assert json.dumps({"é": 1}, ensure_ascii=False, indent=2) in text


async def test_webhook_and_its_fallback(monkeypatch):
    tech = TechLogger(None)
    sent = []

    async def dispatch(category, view, *, files=None, **_):
        sent.append((category, files and files[0].filename, view.total_children_count))

    monkeypatch.setattr(tech, "_dispatch", dispatch)
    for urls in ({}, {"manage_migration": "https://discord.com/api/webhooks/1/x"}):
        tech._urls = urls
        await tech.log_manage_migration("done", ["a"], content="b", filename="t.txt")
    await tech.log_manage_migration("cancelled", ["a"])
    assert [s[:2] for s in sent] == [("database", "t.txt"), ("manage_migration", "t.txt"),
                                     ("manage_migration", None)]


async def test_settings_of_a_server_moddy_just_joined():
    """Nothing stored yet: the server's own settings are still in the record."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from services.manage_migration_service import ManageMigrationService

    row = {"guild_id": 1, "data": {"settings": {"language": "fr"}}}
    bot = SimpleNamespace(
        db=SimpleNamespace(get_guild=AsyncMock(return_value=row),
                           list_social_subscriptions=AsyncMock(return_value=[])),
        module_manager=SimpleNamespace(stored_modules=lambda row, guild_id: {}))
    service = ManageMigrationService(bot, client=object(), enabled=True)
    assert await service._settings(1) == {"(server settings)": {"language": "fr"}}
