"""staff/framework/routing.py: the shared staff / shade routing (PLAN §4.1 bis)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import config
from staff.framework import routing
from staff.framework.routing import Route, claims_message
from utils import staff_permissions as sp
from utils.staff_permissions import CommandType, StaffPermissionManager

GUILD = 111
STAFF_ID, MEMBER_ID = 1, 2
PREFIX = StaffPermissionManager.STAFF_PREFIX


class DB:
    def __init__(self, fail=False):
        self.calls, self.fail = 0, fail

    async def get_user(self, uid):
        self.calls += 1
        if self.fail:
            raise ConnectionError("db down")
        return {"attributes": {"TEAM": uid == STAFF_ID}}


class Router:
    owned_types = {"t", "d"}

    def is_migrated(self, type_value, name):
        return (type_value, name) in {("t", "help"), ("d", "jsk")}


class LegacySupport:
    LEGACY_COMMAND_TYPE = CommandType.SUPPORT
    LEGACY_COMMANDS = frozenset({"help", "subscription"})


def make_bot(listening=True, db=None, app_id=None, user_id=1373916203814490194):
    router = Router()
    bot = SimpleNamespace(db=db or DB(), is_developer=lambda uid: False, app_id=app_id,
                          user=SimpleNamespace(id=user_id),
                          cogs={"StaffCommandsRouter": router, "SupportCommands": LegacySupport()})
    bot.get_cog = lambda name: bot.cogs.get(name)
    bot._listening = listening
    return bot


def msg(content, author=MEMBER_ID, guild=GUILD):
    return SimpleNamespace(content=content, author=SimpleNamespace(id=author),
                           guild=SimpleNamespace(id=guild) if guild else None)


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(sp, "staff_permissions", StaffPermissionManager(None))
    monkeypatch.setattr(routing, "shade_listening",
                        lambda bot, gid: bool(gid) and getattr(bot, "_listening", False))
    routing._staff_cache.clear()
    yield
    routing._staff_cache.clear()


class TestTable:
    async def test_staff_existing_command(self):
        assert await claims_message(make_bot(), msg(f"{PREFIX} t.help", STAFF_ID)) is Route.STAFF
        assert await claims_message(make_bot(), msg(f"{PREFIX} sup.help", STAFF_ID)) is Route.STAFF

    async def test_staff_unknown_command(self):
        assert await claims_message(make_bot(), msg(f"{PREFIX} t.nope", STAFF_ID)) is Route.STAFF_UNKNOWN
        assert await claims_message(make_bot(), msg(f"{PREFIX} sup.nope", STAFF_ID)) is Route.STAFF_UNKNOWN

    async def test_non_staff_with_staff_syntax_goes_to_the_shade(self):
        assert await claims_message(make_bot(), msg(f"{PREFIX} t.help")) is Route.SHADE

    async def test_anything_else_goes_to_the_shade(self):
        bot = make_bot()
        assert await claims_message(bot, msg("hello moddy", STAFF_ID)) is Route.SHADE
        assert await claims_message(bot, msg("")) is Route.SHADE
        assert bot.db.calls == 0  # no staff lookup for ordinary messages


class TestNonRegression:
    async def test_shade_not_listening_means_staff_as_before(self):
        bot = make_bot(listening=False)
        for author in (STAFF_ID, MEMBER_ID):
            for cmd in ("t.help", "t.nope", "sup.help", "com.help"):
                assert await claims_message(bot, msg(f"{PREFIX} {cmd}", author)) is Route.STAFF
        assert bot.db.calls == 0

    async def test_dm_is_staff(self):
        assert await claims_message(make_bot(), msg(f"{PREFIX} t.help", guild=None)) is Route.STAFF

    async def test_real_listening_check_is_false_without_shades(self, monkeypatch):
        monkeypatch.undo()  # real shade_listening, Shades off
        monkeypatch.setattr(sp, "staff_permissions", StaffPermissionManager(None))
        monkeypatch.setattr(config, "SHADES_ENABLED", False)
        bot = make_bot()
        bot.module_manager = SimpleNamespace(active_modules={})
        assert await claims_message(bot, msg(f"{PREFIX} t.help")) is Route.STAFF


class TestMiniBotAndStaffLookup:
    async def test_mini_bot_mention(self):
        bot = make_bot(app_id="bump_reminder", user_id=4242)
        assert await claims_message(bot, msg("<@4242> d.jsk", STAFF_ID)) is Route.STAFF
        # Moddy's historical mention is not a mini-bot's staff syntax
        assert await claims_message(bot, msg(f"{PREFIX} d.jsk", STAFF_ID)) is Route.SHADE

    async def test_lookup_is_cached(self):
        bot = make_bot()
        for _ in range(5):
            await claims_message(bot, msg(f"{PREFIX} t.help", STAFF_ID))
        assert bot.db.calls == 1

    async def test_failed_lookup_lets_staff_answer_and_is_not_cached(self):
        bot = make_bot(db=DB(fail=True))
        assert await claims_message(bot, msg(f"{PREFIX} t.help")) is Route.STAFF
        assert await claims_message(bot, msg(f"{PREFIX} t.help")) is Route.STAFF
        assert bot.db.calls == 2

    async def test_super_admin_without_db(self):
        bot = make_bot()
        bot.db = None
        admin = StaffPermissionManager.SUPER_ADMIN_ID
        assert await claims_message(bot, msg(f"{PREFIX} t.help", admin)) is Route.STAFF


class TestDispatchersDefer:
    """The three dispatchers stop before doing anything when the route is SHADE,
    and carry on exactly as before otherwise."""

    @pytest.mark.parametrize("route, reached", [(Route.SHADE, False), (Route.STAFF, True),
                                                (Route.STAFF_UNKNOWN, True)])
    async def test_each_dispatcher(self, monkeypatch, route, reached):
        import staff.communication_commands as com
        import staff.support_commands as sup
        from staff.framework import cog as fw

        async def fake_claims(bot, message):
            return route

        bot = make_bot()
        cases = []
        for module, cls, content in ((sup, sup.SupportCommands, f"{PREFIX} sup.help"),
                                     (com, com.CommunicationCommands, f"{PREFIX} com.help"),
                                     (fw, fw.StaffCommandsRouter, f"{PREFIX} t.help")):
            monkeypatch.setattr(module, "claims_message", fake_claims)
            if hasattr(module, "staff_permissions"):
                monkeypatch.setattr(module, "staff_permissions", StaffPermissionManager(None))
            if hasattr(module, "db"):
                monkeypatch.setattr(module, "db", object())
            cog = cls(bot)
            if cls is fw.StaffCommandsRouter:
                cog.owned_types = {"t"}
            began = []

            def begin(message, _began=began):
                _began.append(message)
                raise RuntimeError("reached")  # stop right after the routing check
            cog.begin_command = begin
            message = msg(content)
            message.author.bot = False
            try:
                await cog.on_message(message)
            except RuntimeError:
                pass
            cases.append(bool(began))
        assert cases == [reached] * 3


def test_a_test_bot_answers_its_own_mention_never_moddys():
    """The same code deployed under another application (a test bot)."""
    perms = StaffPermissionManager(SimpleNamespace(user=SimpleNamespace(id=4242)))
    assert perms.parse_staff_command("<@4242> d.jsk print(1)")[1] == "jsk"
    assert perms.parse_staff_command("<@!4242> d.jsk") is not None
    assert perms.parse_staff_command(f"{PREFIX} d.jsk") is None
    # Moddy itself: its mention, as before; no bot user yet: the historical one.
    moddy = StaffPermissionManager(SimpleNamespace(user=SimpleNamespace(id=1373916203814490194)))
    assert moddy.parse_staff_command(f"{PREFIX} d.jsk") is not None
    assert StaffPermissionManager(None).parse_staff_command(f"{PREFIX} d.jsk") is not None


def test_the_bots_own_role_mention_counts_as_its_mention():
    """Typing ``@Bot`` can pick the bot's managed role: ``<@&role id>``."""
    from staff.framework.routing import staff_content

    bot = SimpleNamespace(user=SimpleNamespace(id=4242))
    guild = SimpleNamespace(self_role=SimpleNamespace(id=777))
    msg = SimpleNamespace(content="<@&777> d.shades export <#1> 10", guild=guild)
    assert staff_content(bot, msg) == "<@4242> d.shades export <#1> 10"
    perms = StaffPermissionManager(bot)
    assert perms.parse_staff_command(staff_content(bot, msg))[1] == "shades"
    # Another role, no guild, no bot role: unchanged.
    for other in (SimpleNamespace(content="<@&778> d.jsk", guild=guild),
                  SimpleNamespace(content="<@&777> d.jsk", guild=None),
                  SimpleNamespace(content="<@&777> d.jsk", guild=SimpleNamespace(self_role=None))):
        assert staff_content(bot, other) == other.content
