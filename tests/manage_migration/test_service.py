"""services/manage_migration_service.py with fakes."""

import asyncio

import pytest

from core.managemigration import guard
from services.manage_migration_service import MigrationError, public
from services.manage_onboarding_service import ManageOnboardingService

from .service_fakes import ADMIN, GUILD, MEMBER, build, modules_of


async def _start(service, bot, **kwargs):
    return await service.start(bot.guild, "moddy", ADMIN, **kwargs)


async def _settle():
    for _ in range(20):
        await asyncio.sleep(0)


def _code(info):
    return info.value.code


async def test_happy_path(monkeypatch):
    service, bot, client = build(monkeypatch)
    row = await _start(service, bot)
    await _settle()
    assert row["state"] == "done"
    assert row["modules"]["welcome"] == row["modules"]["logs"] == "done"
    assert row["modules"]["levels"] == "skipped"
    assert modules_of(bot)["logs"]["from"] == "logs"
    # A server that never chose a language speaks French, like Manage did.
    assert bot.db.guilds[GUILD]["data"]["settings"]["language"] == "fr"
    assert client.pushes[-1]["state"] == "done"
    assert client.pushes[-1]["modules"]["logs"] == "done"
    assert not guard.is_importing(GUILD)


async def test_one_module_failing_does_not_block_the_others(monkeypatch):
    service, bot, _ = build(monkeypatch, parts={
        "welcome": {"data": {"broken": True}}, "logs": {"data": {}},
        "levels": {"error": "unreadable"}})
    row = await _start(service, bot)
    assert row["state"] == "done"
    assert (row["modules"]["welcome"], row["modules"]["levels"],
            row["modules"]["logs"]) == ("failed", "failed", "done")
    assert row["report"]["modules"]["welcome"]["missing"][0]["code"] == "module_failed"


async def test_everything_failing_is_a_failed_transfer(monkeypatch):
    service, bot, _ = build(monkeypatch, parts={"logs": {"data": {"broken": True}}})
    row = await _start(service, bot)
    assert (row["state"], row["error"]) == ("failed", "modules_failed")


async def test_admin_config_is_kept_until_chosen(monkeypatch):
    service, bot, client = build(monkeypatch)
    await bot.db.update_guild_data(GUILD, "modules.logs", {"mine": True})
    row = await _start(service, bot)
    assert row["modules"]["logs"] == "kept"
    assert modules_of(bot)["logs"] == {"mine": True}
    row = await service.choose(bot.guild, "logs", "manage", ADMIN)
    assert row["modules"]["logs"] == "done"
    assert modules_of(bot)["logs"]["from"] == "logs"
    await service.cancel(bot.guild, ADMIN)
    assert modules_of(bot)["logs"] == {"mine": True}


async def test_keeping_moddy_counts_as_done_for_manage(monkeypatch):
    service, bot, client = build(monkeypatch)
    await bot.db.update_guild_data(GUILD, "modules.logs", {"mine": True})
    await _start(service, bot)
    row = await service.choose(bot.guild, "logs", "moddy", ADMIN)
    await _settle()
    assert public(row)["modules"]["logs"] == "done"
    assert client.pushes[-1]["modules"]["logs"] == "done"
    assert modules_of(bot)["logs"] == {"mine": True}
    with pytest.raises(MigrationError) as info:
        await service.choose(bot.guild, "welcome", "manage", ADMIN)
    assert _code(info) == "nothing_to_choose"


async def test_a_second_run_does_not_keep_its_own_writes(monkeypatch):
    service, bot, _ = build(monkeypatch)
    await _start(service, bot)
    row = await _start(service, bot)
    assert row["modules"]["logs"] == "done"
    assert len(bot.db.manage_migrations.rows) == 1


async def test_later_then_available(monkeypatch):
    service, bot, _ = build(monkeypatch, parts={"logs": {"data": {}}, "voice": {"data": {}}})
    row = await _start(service, bot)
    assert row["modules"]["voice"] == "later"
    await service.run_later()
    assert bot.db.manage_migrations.rows[0]["modules"]["voice"] == "later"
    bot.module_manager.available.add("temp_voice")
    await service.run_later()
    row = bot.db.manage_migrations.rows[0]
    assert (row["state"], row["modules"]["voice"]) == ("done", "done")


async def test_double_start_is_refused(monkeypatch):
    service, bot, _ = build(monkeypatch)
    first = await service.start(bot.guild, "moddy", ADMIN, wait=False)
    with pytest.raises(MigrationError) as info:
        await _start(service, bot)
    assert (_code(info), info.value.status) == ("in_progress", 409)
    await _settle()
    assert bot.db.manage_migrations.rows[0]["id"] == first["id"]


async def test_manage_server_is_required(monkeypatch):
    service, bot, _ = build(monkeypatch)
    for actor in (MEMBER, 5, None):
        with pytest.raises(MigrationError) as info:
            await service.start(bot.guild, "manage", actor)
        assert _code(info) == "forbidden"
    assert bot.db.manage_migrations.rows == []


async def test_unknown_export_version_is_refused(monkeypatch):
    service, bot, client = build(monkeypatch)
    client.version = 2
    row = await _start(service, bot)
    assert (row["state"], row["error"]) == ("failed", "export_version")
    assert modules_of(bot) == {}


async def test_backup_used_when_manage_does_not_answer(monkeypatch):
    service, bot, client = build(monkeypatch)
    client.backup = client._export(["welcome", "logs"])
    client.down = True
    row = await _start(service, bot)
    assert (row["state"], row["export_origin"]) == ("done", "backup")
    assert row["modules"]["logs"] == "done"
    await _settle()
    assert bot.db.manage_migrations.rows[0]["synced"] is False
    client.down = False
    await service.push_unsynced()
    assert bot.db.manage_migrations.rows[0]["synced"] is True
    assert client.pushes[-1]["state"] == "done"


async def test_unreachable_without_backup_fails(monkeypatch):
    service, bot, client = build(monkeypatch)
    client.down = True
    row = await _start(service, bot)
    assert (row["state"], row["error"]) == ("failed", "manage_unreachable")


async def test_join_retries_when_manage_was_unreachable(monkeypatch):
    service, bot, client = build(monkeypatch)
    client.down = True
    assert await service.on_guild_join(bot.guild) is False
    assert bot.db.manage_migrations.rows[0]["error"] == "manage_unreachable"
    client.down = False
    await service.retry_unreachable()
    assert bot.db.manage_migrations.rows[0]["state"] == "done"


async def test_join_of_an_unknown_server_does_nothing(monkeypatch):
    service, bot, client = build(monkeypatch)
    client.unknown = True
    assert await service.on_guild_join(bot.guild) is False
    assert bot.db.manage_migrations.rows == []


async def test_a_server_not_open_on_manage_is_not_remembered(monkeypatch):
    """Manage's switch is off, or its test mode leaves this server out: nothing
    happens, and the answer is not kept since it can change at any time."""
    service, bot, client = build(monkeypatch)
    client.closed = True
    assert await service.on_guild_join(bot.guild) is False
    assert await service.lookup(GUILD) is None
    await service.refresh_presence(pause=0)
    assert bot.db.manage_migrations.rows == []
    assert await service.presence(GUILD) is None
    client.closed = False
    await service.lookup(GUILD)
    assert (await service.presence(GUILD))["configured"]


async def test_restart_resumes_then_gives_up(monkeypatch):
    service, bot, _ = build(monkeypatch)
    repo = bot.db.manage_migrations
    await repo.create(GUILD, "auto", None, "dead-process")
    repo.rows[0].update(state="importing", stale=True)
    await service.resume_stale()
    assert repo.rows[0]["state"] == "done"
    repo.rows[0].update(state="importing", stale=True, attempts=3)
    await service.resume_stale()
    assert (repo.rows[0]["state"], repo.rows[0]["error"]) == ("failed", "interrupted")


async def test_cancel_until_the_date_only(monkeypatch):
    service, bot, client = build(monkeypatch)
    await _start(service, bot)
    monkeypatch.setenv("MANAGE_MIGRATION_CANCEL_UNTIL", "2020-01-15T23:59:59+01:00")
    with pytest.raises(MigrationError) as info:
        await service.cancel(bot.guild, ADMIN)
    assert _code(info) == "cancel_closed"
    monkeypatch.setenv("MANAGE_MIGRATION_CANCEL_UNTIL", "2999-01-15T23:59:59+01:00")
    row = await service.cancel(bot.guild, ADMIN)
    await _settle()
    assert row["state"] == "cancelled"
    assert modules_of(bot) == {"logs": {}, "welcome_channel": {}}
    assert bot.db.guilds[GUILD]["data"]["settings"]["language"] == "auto"
    assert client.pushes[-1]["state"] == "cancelled"


def test_the_default_deadline_is_15_january_paris(monkeypatch):
    monkeypatch.delenv("MANAGE_MIGRATION_CANCEL_UNTIL", raising=False)
    assert guard.cancel_deadline().isoformat() == "2027-01-15T23:59:59+01:00"


async def test_a_stale_push_is_dropped(monkeypatch):
    service, bot, client = build(monkeypatch)
    await _start(service, bot)
    await _settle()
    row = await service.get(GUILD)
    client.pushes.clear()
    service.push_backoff = (0.0, 0.01)
    client.down = True
    old = asyncio.create_task(service.push_status(row))
    await asyncio.sleep(0)
    await bot.db.manage_migrations.stamp(row["id"], 0)  # a newer push took over
    client.down = False
    assert await old is False
    assert client.pushes == []
    await service.push_status(row)
    await service.push_status(row)
    assert client.pushes[0]["updatedAt"] < client.pushes[1]["updatedAt"]


async def test_dry_run_writes_nothing(monkeypatch):
    service, bot, client = build(monkeypatch)
    result = await _start(service, bot, dry_run=True)
    await _settle()
    assert result["modules"]["logs"] == "done"
    assert (bot.db.manage_migrations.rows, bot.db.writes, client.pushes) == ([], 0, [])


async def test_flag_off_is_invisible(monkeypatch):
    service, bot, client = build(monkeypatch)
    service.enabled = False
    assert await service.screen_data(GUILD) is None
    assert await service.on_guild_join(bot.guild) is False
    with pytest.raises(MigrationError) as info:
        await _start(service, bot)
    assert _code(info) == "disabled"
    assert bot.db.manage_migrations.rows == [] and client.exports == 0


class _Arrivals:
    """``bot.db.manage_onboarding``, as far as the join looks at it."""

    def __init__(self):
        self.rows = {}

    async def get_arrival(self, guild_id):
        return self.rows.get(guild_id)


def _onboarding(bot, monkeypatch):
    """The real arrival service, its sending replaced by a note."""
    async def no_installer(bot, guild):
        return None

    monkeypatch.setattr("utils.install_welcome.resolve_installer", no_installer)
    bot.db.manage_onboarding = _Arrivals()
    bot.manage_onboarding = ManageOnboardingService(bot)
    finished = []

    async def on_transfer_finished(guild, transfer, lookup):
        finished.append(transfer["state"])
        bot.db.manage_onboarding.rows[guild.id] = {"variant": "with"}

    bot.manage_onboarding.on_transfer_finished = on_transfer_finished
    return finished


@pytest.mark.parametrize("manage_down", [False, True])
async def test_added_again_gets_the_usual_welcome(monkeypatch, manage_down):
    service, bot, client = build(monkeypatch, parts={"logs": {"data": {}}, "voice": {"data": {}}})
    finished = _onboarding(bot, monkeypatch)
    assert await service.on_guild_join(bot.guild) is True
    await _settle()
    assert finished == ["done"]

    client.down = manage_down
    bot.module_manager.available.add("temp_voice")
    assert await service.on_guild_join(bot.guild) is False
    await _settle()
    rows = bot.db.manage_migrations.rows
    assert len(rows) == 1 and finished == ["done"]
    assert rows[0]["modules"]["voice"] == ("later" if manage_down else "done")


async def test_already_welcomed_the_usual_way_is_not_left_without_one(monkeypatch):
    service, bot, client = build(monkeypatch)
    finished = _onboarding(bot, monkeypatch)
    client.down = True
    assert await service.on_guild_join(bot.guild) is False  # Manage not answering
    bot.db.manage_onboarding.rows[GUILD] = {"variant": "classic"}
    client.down = False
    assert await service.on_guild_join(bot.guild) is False
    await _settle()
    assert finished == ["done"]  # recorded; the real service sends no second message
