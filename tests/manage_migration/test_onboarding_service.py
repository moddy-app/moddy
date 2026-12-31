"""What follows a move from Manage: the service and its buttons.

The repository is exercised for real when ``MANAGE_MIGRATION_TEST_DSN`` points
at a throwaway PostgreSQL; otherwise an in-memory stand-in with the same rules
is used. Quick setup runs through the REAL module manager and module classes.
"""

import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from core.managemigration import onboarding as rules
from services.manage_onboarding_service import ManageOnboardingService
from tests.actions.config_fakes import (ACCUEIL, ADMIN, BOT, GENERAL, GUILD, MEMBER,
                                        ROLE_LOW, FakeRole, make_bot, perms)
from utils import manage_onboarding_views as views

DSN = os.getenv("MANAGE_MIGRATION_TEST_DSN")
USER = ADMIN


class MemoryRepo:
    """The rules of ``db/repositories/manage_onboarding.py``, in memory."""

    def __init__(self):
        self.arrivals, self.servers, self.founders = {}, {}, {}

    async def queue_arrival(self, guild_id, user_id, transfer_id, variant, payload):
        old = self.arrivals.get(guild_id)
        if old and not (old["variant"] == "failed" and variant != "failed"):
            return False
        self.arrivals[guild_id] = dict(
            guild_id=guild_id, user_id=user_id, variant=variant, payload=payload,
            status="queued", queued_at=rules.utcnow())
        return True

    async def mark_classic(self, guild_id, user_id):
        self.arrivals.setdefault(guild_id, dict(
            guild_id=guild_id, user_id=user_id, variant="classic", payload={},
            status="sent"))

    async def get_arrival(self, guild_id):
        return self.arrivals.get(guild_id)

    async def take_arrival(self, guild_id):
        row = self.arrivals.get(guild_id)
        if not row or row["status"] != "queued":
            return None
        row["status"] = "sending"
        return dict(row)

    async def close_arrival(self, guild_id, delivered):
        self.arrivals[guild_id]["status"] = "sent" if delivered else "undelivered"

    async def requeue_arrival(self, guild_id):
        self.arrivals[guild_id]["status"] = "queued"

    async def queued_arrivals(self, limit=50):
        return [g for g, r in self.arrivals.items() if r["status"] == "queued"]

    async def record_server(self, guild_id, *, moved, premium, now):
        row = self.servers.setdefault(guild_id, dict(
            guild_id=guild_id, transferred_at=now, moved=0, premium_eligible=False,
            recap_7_at=None, recap_30_at=None, last_proposal_at=None,
            silenced_until=None, refusals=0, proposed=[], refused=[]))
        row["moved"] = max(row["moved"], moved)
        row["premium_eligible"] |= premium

    async def get_server(self, guild_id):
        return self.servers.get(guild_id)

    async def recap_candidates(self, before, limit=200):
        return [dict(r) for r in self.servers.values()
                if r["moved"] and r["transferred_at"] <= before
                and (r["recap_7_at"] is None or r["recap_30_at"] is None)]

    async def claim_recap(self, guild_id, days, now):
        row = self.servers[guild_id]
        if row[f"recap_{days}_at"]:
            return False
        row[f"recap_{days}_at"] = now
        return True

    async def claim_proposal(self, guild_id, module_id, now):
        row = self.servers.get(guild_id)
        if not row or module_id in row["proposed"] \
                or (row["last_proposal_at"]
                    and row["last_proposal_at"] > now - rules.PROPOSAL_INTERVAL) \
                or (row["silenced_until"] and row["silenced_until"] > now):
            return False
        row["last_proposal_at"] = now
        row["proposed"].append(module_id)
        return True

    async def refuse_proposal(self, guild_id, module_id, now):
        row = self.servers.get(guild_id)
        if not row or module_id in row["refused"]:
            return
        row["refusals"], until = rules.after_refusal(row["refusals"], now)
        row["silenced_until"] = until or row["silenced_until"]
        row["refused"].append(module_id)

    async def claim_founder(self, user_id, guild_id):
        if user_id in self.founders:
            return False
        self.founders[user_id] = guild_id
        return True

    async def release_founder(self, user_id):
        self.founders.pop(user_id, None)


@pytest.fixture(params=["memory"] + (["postgres"] if DSN else []))
async def repo(request):
    if request.param == "memory":
        yield MemoryRepo()
        return
    from db import ModdyDatabase

    database = ModdyDatabase(DSN)
    await database.connect()
    async with database.pool.acquire() as conn:
        await conn.execute("TRUNCATE manage_onboarding_arrivals, "
                           "manage_onboarding_servers, manage_onboarding_founders")
    yield database.manage_onboarding
    await database.close()


def build(repo, modules=None):
    bot = make_bot(modules)
    for name, cls in (("social_notifications", "SocialNotificationsModule"),
                      ("tickets", "TicketsModule"), ("altguard", "AltGuardModule"),
                      ("automod_ai", "AutomodModule"), ("logs", "LogsModule"),
                      ("voice_transcription", "VoiceTranscriptionModule"),
                      ("translate_button", "TranslateButtonModule"),
                      ("starboard", "StarboardModule"), ("levels", "LevelsModule"),
                      ("economy", "EconomyModule"), ("auto_role", "AutoRoleModule"),
                      ("welcome_channel", "WelcomeChannelModule")):
        if name not in bot.module_manager.registered_modules:
            import importlib
            bot.module_manager.register_module(
                getattr(importlib.import_module(f"modules.{name}"), cls))
    guild = bot.guild
    guild.text_channels = list(guild.channel_map.values())
    guild.channel_map[ACCUEIL].name = "bienvenue"
    guild.channel_map[GENERAL].name = "logs-staff"
    for position, channel in enumerate(guild.text_channels):
        channel.position = position
    guild.system_channel = None
    for role in guild.role_map.values():
        role.permissions, role.name = perms(), f"role-{role.id}"
    guild.roles = list(guild.role_map.values())
    guild.me.guild_permissions = perms(*(k for k, v in discord.Permissions.all() if v
                                         and k != "administrator"))
    for channel in (guild.channel_map[ACCUEIL], guild.channel_map[GENERAL]):
        channel._bot_perms = guild.me.guild_permissions
    admin = guild.members[ADMIN]
    admin.guild_permissions = perms("manage_guild", "view_channel")
    admin.display_name = "Camille"
    guild.owner = admin

    database = bot.db
    database.pool = object()
    database.manage_onboarding = repo
    database.attributes = []

    async def set_attribute(*args):
        database.attributes.append(args)

    async def get_user(user_id):
        return {"attributes": {}}

    async def get_counters(metric, **kwargs):
        return database.counters.get(metric, [])

    database.counters = {}
    database.set_attribute, database.get_user = set_attribute, get_user
    database.get_counters = get_counters
    database.backups = SimpleNamespace(list=AsyncMock(return_value=[]))

    user = SimpleNamespace(id=USER, bot=False, global_name="Camille", name="camille",
                           public_flags=None)
    bot.sent = []

    async def send_dm(target, **kwargs):
        bot.sent.append(kwargs)
        return SimpleNamespace(delivered=bot.dm == "ok", forbidden=bot.dm == "closed")

    bot.dm = "ok"
    bot.user = SimpleNamespace(id=BOT)
    bot.get_user = lambda uid: user
    bot.notifications = SimpleNamespace(send_dm=send_dm)
    bot.manage_migration = SimpleNamespace(enabled=True, retry=AsyncMock())
    bot.manage_onboarding = ManageOnboardingService(bot)
    return bot, bot.manage_onboarding


def transfer(modules=None, state="done", origin="auto", actor=USER):
    return {"id": "t1", "state": state, "origin": origin, "actor_id": actor,
            "modules": modules or {}}


LOOKUP = {"present": True, "state": "active",
          "modules": {"welcome": {"configured": True, "enabled": True}}}


@pytest.fixture(autouse=True)
def installer(monkeypatch):
    found = SimpleNamespace(id=USER, bot=False)
    monkeypatch.setattr("utils.install_welcome.resolve_installer",
                        AsyncMock(return_value=found))


def titles(bot):
    return [sent["content"].title for sent in bot.sent]


# --------------------------------------------------------------------------- #
# The arrival message
# --------------------------------------------------------------------------- #

async def test_exactly_one_arrival_message(repo):
    bot, service = build(repo)
    done = transfer({"welcome": "done"})
    await service.on_transfer_finished(bot.guild, done, LOOKUP)
    await service.on_transfer_finished(bot.guild, done, LOOKUP)
    await service.on_transfer_finished(bot.guild, {**done, "origin": "moddy"}, LOOKUP)
    await ManageOnboardingService(bot).send_queued()
    assert titles(bot) == ["Welcome to Moddy"]


async def test_a_later_manual_transfer_sends_no_arrival_message(repo):
    bot, service = build(repo)
    await service.on_transfer_finished(
        bot.guild, transfer({"welcome": "done"}, origin="manage"), LOOKUP)
    assert bot.sent == []


async def test_no_second_message_after_the_usual_welcome(repo):
    bot, service = build(repo)
    await service.note_classic(GUILD, USER)
    await service.on_transfer_finished(bot.guild, transfer({"welcome": "done"}), LOOKUP)
    assert bot.sent == []


async def test_failure_then_success_by_retry(repo):
    bot, service = build(repo)
    await service.on_transfer_finished(bot.guild, transfer(state="failed"), None)
    await service.on_transfer_finished(bot.guild, transfer(state="failed"), None)
    await service.on_transfer_finished(
        bot.guild, transfer({"welcome": "done"}, origin="moddy"), LOOKUP)
    assert titles(bot) == ["The transfer could not be completed", "Welcome to Moddy"]


async def test_closed_dms_are_not_retried(repo):
    bot, service = build(repo)
    bot.dm = "closed"
    await service.on_transfer_finished(bot.guild, transfer({"welcome": "done"}), LOOKUP)
    await service.send_arrival(GUILD)
    assert len(bot.sent) == 1
    assert (await repo.get_arrival(GUILD))["status"] == "undelivered"


async def test_a_failed_send_stays_queued_and_is_sent_later(repo):
    bot, service = build(repo)
    bot.dm = "down"
    await service.on_transfer_finished(bot.guild, transfer({"welcome": "done"}), LOOKUP)
    assert (await repo.get_arrival(GUILD))["status"] == "queued"
    bot.dm = "ok"
    await ManageOnboardingService(bot).send_arrival(GUILD)  # after a restart
    assert (await repo.get_arrival(GUILD))["status"] == "sent"


async def test_off_without_the_flag(repo):
    bot, service = build(repo)
    bot.manage_migration.enabled = False
    await service.on_transfer_finished(bot.guild, transfer({"welcome": "done"}), LOOKUP)
    assert bot.sent == [] and await repo.get_server(GUILD) is None


async def test_silent_moves_servers_without_a_message(repo, monkeypatch):
    monkeypatch.setenv("MANAGE_MIGRATION_SILENT", "true")
    bot, service = build(repo)
    await service.on_transfer_finished(bot.guild, transfer({"welcome": "done"}), LOOKUP)
    await service.send_queued()
    bot.db.counters = {"ticket.opened": [{"value": 3, "dims": {}}]}
    monkeypatch.setattr(rules, "utcnow", lambda: datetime.now(timezone.utc) + timedelta(days=8))
    await service.send_recaps()
    assert not await service.propose(bot.guild, "altguard")
    assert bot.sent == [] and await repo.get_arrival(GUILD) is None
    assert await repo.get_server(GUILD) is not None
    # At the launch, the recap that was due is still sent.
    monkeypatch.delenv("MANAGE_MIGRATION_SILENT")
    await service.send_recaps()
    assert len(bot.sent) == 1


# --------------------------------------------------------------------------- #
# Founder badge
# --------------------------------------------------------------------------- #

async def test_founder_badge_once_per_person(repo, monkeypatch):
    bot, service = build(repo)
    monkeypatch.setattr(rules, "utcnow",
                        lambda: datetime(2027, 1, 10, tzinfo=timezone.utc))
    for _ in range(2):
        await service.on_transfer_finished(bot.guild, transfer({"welcome": "done"}), LOOKUP)
    assert [a[:3] for a in bot.db.attributes] == [("user", USER, "MANAGE_FOUNDER")]


async def test_no_founder_badge_after_the_date(repo, monkeypatch):
    bot, service = build(repo)
    monkeypatch.setattr(rules, "utcnow",
                        lambda: datetime(2027, 1, 16, tzinfo=timezone.utc))
    await service.on_transfer_finished(bot.guild, transfer({"welcome": "done"}), LOOKUP)
    assert bot.db.attributes == []


# --------------------------------------------------------------------------- #
# Quick setup, through the real modules
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("pack", rules.SERVER_TYPES)
async def test_every_prefilled_module_of_a_pack_is_accepted(repo, pack):
    bot, service = build(repo)
    member = bot.guild.members[ADMIN]
    for module_id in rules.PACKS[pack]:
        if module_id in rules.CONFIG_ONLY:
            assert (await service.activate(bot.guild, member, module_id, None, "fr")
                    ).status == "unavailable"
            continue
        choice = {"auto_role": ROLE_LOW, "starboard": ACCUEIL, "logs": GENERAL,
                  "automod_ai": GENERAL, "welcome_channel": ACCUEIL}.get(module_id)
        if module_id in await service.taken(GUILD):
            continue
        done = await service.activate(bot.guild, member, module_id, choice, "fr")
        assert done.status == "ok", (module_id, done.error, done.gaps)
        assert (await service.activate(bot.guild, member, module_id, choice, "fr")
                ).status == "already"
    if pack == "protection":
        assert bot.db.modules["automod_ai"]["state"] == "simulation"


async def test_a_missing_choice_writes_nothing(repo):
    bot, service = build(repo)
    member = bot.guild.members[ADMIN]
    assert (await service.activate(bot.guild, member, "auto_role", None, "fr")
            ).status == "choice"
    assert (await service.activate(bot.guild, member, "starboard", 12345, "fr")
            ).status == "choice"
    assert bot.db.writes == []


async def test_an_active_module_is_never_proposed(repo):
    bot, service = build(repo)
    member = bot.guild.members[ADMIN]
    await service.activate(bot.guild, member, "welcome_channel", ACCUEIL, "fr")
    assert rules.next_step("community", 0, await service.taken(GUILD)) == 1


async def test_powerful_roles_are_never_offered(repo):
    bot, service = build(repo)
    role = FakeRole(5, 2)
    role.permissions, role.name, role.managed = perms("ban_members"), "mods", False
    bot.guild.roles.append(role)
    assert 5 not in {i for i, _ in service.role_options(bot.guild)}


async def test_missing_bot_permission_is_reported(repo):
    bot, service = build(repo)
    bot.guild.me.guild_permissions = perms("view_channel", "send_messages")
    done = await service.activate(
        bot.guild, bot.guild.members[ADMIN], "auto_role", ROLE_LOW, "fr")
    assert done.status == "perms" and done.gaps.any


def click(bot, user_id, *, guild_id=None):
    followup = SimpleNamespace(send=AsyncMock())
    return SimpleNamespace(
        client=bot, user=SimpleNamespace(id=user_id), guild_id=guild_id,
        locale=discord.Locale.french, message=SimpleNamespace(flags=None),
        response=SimpleNamespace(defer=AsyncMock()), followup=followup,
        edit_original_response=AsyncMock())


async def test_buttons_recheck_manage_server(repo):
    bot, _ = build(repo)
    refused = click(bot, MEMBER)
    assert await views._gate(refused, GUILD) is None
    refused.followup.send.assert_awaited_once()
    assert await views._gate(click(bot, ADMIN), GUILD) is not None
    assert await views._gate(click(bot, ADMIN), 1) is None


async def test_quick_setup_walks_a_pack(repo):
    bot, _ = build(repo)
    for pack in rules.SERVER_TYPES:
        for index in range(len(rules.PACKS[pack])):
            screen = click(bot, ADMIN)
            gate = await views._gate(screen, GUILD)
            await views._show_step(screen, *gate, pack, index)
            screen.followup.send.assert_awaited()


# --------------------------------------------------------------------------- #
# Recaps and proposals
# --------------------------------------------------------------------------- #

async def moved_server(repo, days=0):
    bot, service = build(repo)
    await repo.record_server(GUILD, moved=1, premium=True,
                             now=rules.utcnow() - timedelta(days=days))
    return bot, service


async def test_recap_once(repo):
    bot, service = await moved_server(repo, days=8)
    bot.db.counters = {"ticket.opened": [{"value": 3, "dims": {}}]}
    await service.send_recaps()
    await ManageOnboardingService(bot).send_recaps()
    assert len(bot.sent) == 1


async def test_nothing_to_say_sends_no_recap(repo):
    bot, service = await moved_server(repo, days=8)
    await service.send_recaps()
    assert bot.sent == []


async def test_one_proposal_a_week_across_restarts(repo):
    bot, service = await moved_server(repo)
    assert await service.propose(bot.guild, "altguard")
    assert not await ManageOnboardingService(bot).propose(bot.guild, "welcome_channel")
    assert len(bot.sent) == 1


async def test_two_refusals_bring_silence_across_restarts(repo, monkeypatch):
    bot, service = await moved_server(repo)
    start = rules.utcnow()
    clock = [start]
    monkeypatch.setattr(rules, "utcnow", lambda: clock[0])
    assert await service.propose(bot.guild, "altguard")
    await service.refuse(GUILD, "altguard")
    await service.refuse(GUILD, "altguard")          # the same button twice
    clock[0] = start + timedelta(days=8)
    assert await ManageOnboardingService(bot).propose(bot.guild, "voice_transcription")
    await service.refuse(GUILD, "voice_transcription")
    clock[0] = start + timedelta(days=30)
    assert not await ManageOnboardingService(bot).propose(bot.guild, "translate_button")
    clock[0] = start + timedelta(days=40)
    assert await ManageOnboardingService(bot).propose(bot.guild, "translate_button")


async def test_no_proposal_for_an_active_module_or_an_unmoved_server(repo):
    bot, service = build(repo)
    assert not await service.propose(bot.guild, "altguard")
    bot, service = await moved_server(repo)
    member = bot.guild.members[ADMIN]
    await service.activate(bot.guild, member, "welcome_channel", ACCUEIL, "fr")
    assert not await service.propose(bot.guild, "welcome_channel")


def test_every_button_is_recognised_by_exactly_one_template():
    items = [
        views.QuickSetupButton(GUILD), views.TypesButton(GUILD), views.BackupButton(GUILD),
        views.TypeSelect(GUILD), views.ChoiceSelect(GUILD, "one-welcome_channel", 0),
        views.StepButton(GUILD, "community", 1), views.ActivateButton(GUILD, "shop", 0, 5),
        views.OpenConfigButton(GUILD, "altguard"), views.ModulesButton(GUILD),
        views.RetryButton(GUILD), views.RefuseButton(GUILD, "translate_button"),
    ]
    assert [type(i) for i in items] == list(views.ITEMS)
    for item in items:
        matching = [cls for cls in views.ITEMS
                    if cls.__discord_ui_compiled_template__.fullmatch(item.item.custom_id)]
        assert matching == [type(item)]


async def test_a_repaired_transfer_says_so_with_the_note_of_the_team(repo):
    bot, service = build(repo)
    await service.on_transfer_finished(bot.guild, transfer(state="failed"), None)
    assert (await repo.get_arrival(GUILD))["payload"]["recovered"] is False
    repaired = {**transfer({"welcome": "done"}, origin="moddy"),
                "report": {"note": "Thanks {name}, <#1> was closed to Moddy."}}
    await service.on_transfer_finished(bot.guild, repaired, LOOKUP)
    payload = (await repo.get_arrival(GUILD))["payload"]
    assert payload["recovered"] is True

    plan = rules.plan_arrival(payload["transfer"], payload["lookup"])
    content, variables = views.arrival_content(
        plan, "en-US", guild_id=GUILD, server="S", name="N", badge="",
        recovered=payload["recovered"], note=payload["note"])
    body = content.render(variables).body
    assert "is fixed. Sorry for the wait." in body
    # Typed words are never read as a template.
    assert "Thanks {name}, <#1> was closed to Moddy." in body
