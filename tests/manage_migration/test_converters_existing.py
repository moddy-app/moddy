"""Converters of the modules Moddy already has: shapes exported by Manage,
checked by the REAL modules (``validate_config`` through ``ModuleManager``)."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.levels.scale import Scale
from core.managemigration.base import ConversionError, GuildView, ModuleReport
from core.managemigration.converters import economy, levels, logs, roles, sanctions, social, welcome
from modules.auto_role import AutoRoleModule
from modules.economy import EconomyModule
from modules.levels import LevelsModule
from modules.logs import LogsModule
from modules.social_notifications import SocialNotificationsModule
from modules.welcome_channel import WelcomeChannelModule
from services.manage_migration_appliers import applier_for
from tests.actions.config_fakes import (ACCUEIL, BOT_PERMS, GENERAL, GUILD, HIDDEN, ROLE_HIGH,
                                        ROLE_LOW, FakeRole, make_bot, perms)

NOW = datetime(2026, 12, 26, 12, tzinfo=timezone.utc)
GONE = 555555555555555555
USER, USER2, MOD = 100000000000000001, 100000000000000002, 100000000000000003
ALL = (welcome, roles, logs, social, sanctions, levels, economy)
CONVERTERS = {c.key: c for module in ALL for c in module.CONVERTERS}


def ms(moment):
    return int(moment.timestamp() * 1000)


def view(**kwargs):
    base = dict(guild_id=GUILD, name="Test server",
                channels={ACCUEIL: "text", GENERAL: "text", HIDDEN: "text"},
                roles=frozenset({GUILD, ROLE_LOW, ROLE_HIGH}),
                assignable_roles=frozenset({ROLE_LOW}), locale="fr", now=NOW)
    base.update(kwargs)
    return GuildView(**base)


def run(key, data, **kwargs):
    return CONVERTERS[key].convert(data, view(**kwargs), ModuleReport())


def codes(conversion):
    return [m["code"] for m in conversion.report.missing]


def bot_with_modules(modules=None):
    bot = make_bot(modules)
    for cls in (WelcomeChannelModule, AutoRoleModule, LogsModule, LevelsModule, EconomyModule,
                SocialNotificationsModule):
        bot.module_manager.register_module(cls)
    guild = bot.guild
    guild.me.guild_permissions = perms(*[k for k, v in BOT_PERMS if v], "manage_webhooks",
                                       "attach_files")
    for role in guild.role_map.values():
        role.is_default = lambda: False
        role.is_bot_managed = lambda: False
        role.name = str(role.id)
    guild.roles = list(guild.role_map.values())
    guild.emojis = []
    guild.chunked = True
    allowed = perms(*[k for k, v in BOT_PERMS if v], "attach_files")
    for cid in (ACCUEIL, GENERAL):
        guild.channel_map[cid]._bot_perms = allowed
    return bot


async def apply(bot, key, conversion):
    await applier_for(key)(bot, bot.guild, conversion)
    return bot.db.modules


# --------------------------------------------------------------------------- welcome

def welcome_data(**kwargs):
    return {"channelId": str(ACCUEIL), "title": "Bienvenue sur {server} !",
            "description": "Salut {user}, {username}. Tu es le {memberCount}ème.",
            "backgroundType": "color", "backgroundColor": "purple",
            "backgroundCustomColor": None, "backgroundImageUrl": None,
            "backgroundImageBase64": None, **kwargs}


async def test_welcome_is_accepted_by_the_module():
    conversion = run("welcome", welcome_data())
    entry = conversion.config["messages"][0]
    assert "{member_count}" in entry["message"] and "{memberCount}" not in entry["message"]
    assert entry["message"].endswith("-# Membre n° {member_count}")
    assert entry["image"]["background_color"] == 0x9B59B6
    assert conversion.report.moved == {"messages": 1}
    modules = await apply(bot_with_modules(), "welcome", conversion)
    assert modules["welcome_channel"]["messages"][0]["channel_id"] == ACCUEIL
    assert modules["welcome_channel"]["state"] == "active"
    # Same input, same entry: a second run replaces, never adds.
    assert run("welcome", welcome_data()).config["messages"][0]["id"] == entry["id"]


async def test_welcome_picture_is_stored_and_paused():
    import base64
    import io
    from PIL import Image
    raw = io.BytesIO()
    Image.new("RGB", (900, 300), (10, 20, 30)).save(raw, "PNG")
    conversion = run("welcome", {"configured": True, "enabled": False, "data": welcome_data(
        backgroundType="image", backgroundImageBase64=base64.b64encode(raw.getvalue()).decode())})
    assert conversion.paused
    bot = bot_with_modules()
    rows = {}

    async def put(guild_id, entry_id, **kwargs):
        rows[entry_id] = {"sha256": kwargs["sha256"], "data": kwargs["data"]}

    async def get(guild_id, entry_id):
        return rows.get(entry_id)

    bot.db.put_welcome_image, bot.db.get_welcome_image_meta = put, get
    stored = (await apply(bot, "welcome", conversion))["welcome_channel"]
    assert stored["state"] == "paused"
    assert stored["messages"][0]["image"]["background_type"] == "image"
    assert rows and not conversion.report.missing


async def test_welcome_bad_picture_keeps_the_message():
    conversion = run("welcome", welcome_data(backgroundType="image",
                                             backgroundImageBase64="bm90IGFuIGltYWdl"))
    stored = (await apply(bot_with_modules(), "welcome", conversion))["welcome_channel"]
    assert stored["messages"][0]["image"]["background_type"] == "color"
    assert "welcome_background" in codes(conversion)


def test_welcome_deleted_channel():
    conversion = run("welcome", welcome_data(channelId=str(GONE)))
    assert conversion.config is None and codes(conversion) == ["channel_deleted"]


async def test_refused_config_raises():
    conversion = run("welcome", welcome_data(channelId=str(HIDDEN)))
    with pytest.raises(ConversionError) as error:
        await apply(bot_with_modules(), "welcome", conversion)
    assert error.value.code == "config_refused" and error.value.params["reason"]


# --------------------------------------------------------------------------- roles

async def test_auto_and_tag_roles_merge():
    first = run("autorole", {"members": str(ROLE_LOW), "bots": str(ROLE_HIGH),
                             "boost": str(ROLE_LOW)})
    assert first.config == {"member_roles": [ROLE_LOW], "bot_roles": [], "tag_roles": []}
    assert codes(first) == ["role_not_given", "autorole_boost"]
    bot = bot_with_modules()
    await apply(bot, "autorole", first)
    second = run("tagrole", {"roleId": str(ROLE_LOW)}, modules=bot.db.modules)
    stored = (await apply(bot, "tagrole", second))["auto_role"]
    assert stored["member_roles"] == [ROLE_LOW] and stored["tag_roles"] == [ROLE_LOW]


async def test_disabled_tag_role_does_not_pause_the_join_roles():
    bot = bot_with_modules()
    await apply(bot, "autorole", run("autorole", {"members": str(ROLE_LOW)}))
    second = run("tagrole", {"roleId": str(ROLE_LOW)}, modules=bot.db.modules)
    second.paused = True   # what the service does for ``enabled: false``
    stored = (await apply(bot, "tagrole", second))["auto_role"]
    assert stored["state"] == "active" and stored["tag_roles"] == []
    assert codes(second) == ["autorole_part_off"] and "roles" not in second.report.moved


def test_nothing_assignable_is_nothing_to_move():
    assert run("autorole", {"members": str(ROLE_HIGH)}).config is None


# --------------------------------------------------------------------------- logs

def logs_data():
    off = {"enabled": True, "channelId": None, "threadId": None, "events": {}}
    return {"categories": {
        "messages": {**off, "channelId": str(ACCUEIL),
                     "events": {"messageUpdate": {"enabled": False, "channelId": None}}},
        "members": {**off, "channelId": str(ACCUEIL)},
        "roles": {**off, "channelId": str(GENERAL)},
        "moderation": {**off, "channelId": str(HIDDEN)},
        "voice": {**off, "channelId": str(GENERAL)},
        "server": {**off, "enabled": False, "channelId": str(GENERAL)},
        "emojis": {**off, "channelId": str(GONE)},
    }}


async def test_logs_events_are_mapped():
    conversion = run("logs", logs_data())
    categories = conversion.config["categories"]
    assert categories["messages"]["channel_ids"] == [ACCUEIL]
    assert "message_edit" in categories["messages"]["disabled_events"]
    assert "message_delete" not in categories["messages"]["disabled_events"]
    # users gets the nickname from "members" and the roles from "roles".
    assert categories["users"]["channel_ids"] == [GENERAL]
    assert "user_join" not in categories["server"]["disabled_events"]
    assert "server_name_update" in categories["server"]["disabled_events"]
    assert "emojis" not in categories
    assert {"logs_channel_merged", "logs_voice_mute_not_logged", "channel_deleted"} \
        <= set(codes(conversion))
    stored = (await apply(bot_with_modules(), "logs", conversion))["logs"]
    assert "moderation" not in stored["categories"]        # Moddy cannot write there
    assert "channel_no_perms" in codes(conversion)
    assert conversion.report.moved["log_categories"] == len(stored["categories"])


async def test_logs_without_any_writable_channel_fails():
    data = {"categories": {"messages": {"enabled": True, "channelId": str(HIDDEN)}}}
    with pytest.raises(ConversionError):
        await apply(bot_with_modules(), "logs", run("logs", data))


def test_every_mapped_event_exists():
    from core.serverlogs import registry
    for targets in logs.EVENTS.values():
        for category, event in targets:
            assert event in registry.CATEGORIES[category].events


# --------------------------------------------------------------------------- social

def social_data(*channels):
    return {"defaultMessage": {"messageType": "classic",
                               "classic": {"content": "**{channel}** : {title}\n{url}"}},
            "channels": list(channels)}


def channel(n, **kwargs):
    return {"channelId": f"UC{n}", "login": f"login{n}", "name": f"Chaîne {n}",
            "lastVideoId": "abc", "notifChannelId": str(ACCUEIL),
            "pingRoleIds": ["@everyone", str(ROLE_LOW)], "contentTypes": ["video"],
            "useCustomMessage": False, **kwargs}


def test_social_limit_message_and_pings():
    conversion = run("youtube", social_data(channel(1), channel(2)))
    (row,) = conversion.rows["subscriptions"]
    assert row["identifier"] == "UC1" and row["role_ids"] == [ROLE_LOW]
    assert row["message"] == "**{author}** : {title}\n{url}"
    assert {"name": "Chaîne 2", "platform": "youtube"} in [
        m["params"] for m in conversion.report.missing if m["code"] == "social_over_limit"]
    assert len(run("youtube", social_data(channel(1), channel(2)),
                   premium=True).rows["subscriptions"]) == 2


def test_social_embed_message():
    embed = {"messageType": "embed", "embed": {"color": 0x9146FF, "title": "{title}",
             "footer": "{game}", "content": "", "description": "", "imageEnabled": False}}
    conversion = run("twitch", social_data(channel(1, useCustomMessage=True, **embed)))
    (row,) = conversion.rows["subscriptions"]
    assert row["identifier"] == "login1" and row["message"] == "## {title}\n-# {game}\n{url}"
    assert row["embed_color"] == 0x9146FF and row["show_media"] is False


def test_social_keeps_the_youtube_filter():
    def kinds(chosen):
        data = social_data(channel(1, contentTypes=chosen))
        return run("youtube", data).rows["subscriptions"][0]["content_types"]

    assert kinds(["live", "short"]) == ["live", "short"]
    assert kinds(None) == kinds([]) == ["video"]  # Manage's own default
    twitch = run("twitch", social_data(channel(1))).rows["subscriptions"][0]
    assert twitch["content_types"] == []


def social_bot(replies):
    bot = bot_with_modules()
    bot.db.list_social_subscriptions = AsyncMock(return_value=[])
    bot.db.update_social_subscription = AsyncMock()
    cog = SimpleNamespace(add_subscription=AsyncMock(side_effect=replies))
    bot.get_cog = lambda name: cog
    return bot, cog


async def test_social_one_unknown_channel_does_not_fail_the_rest():
    conversion = run("youtube", social_data(channel(1), channel(2)), premium=True)
    bot, _ = social_bot([(False, {"error": "not_found"}), (True, {"target_id": "UC2"})])
    conversion.paused = True
    modules = await apply(bot, "youtube", conversion)
    assert conversion.report.moved == {"subscriptions": 1}
    assert "social_unresolved" in codes(conversion)
    bot.db.update_social_subscription.assert_awaited_once_with(
        GUILD, "youtube", "UC2", enabled=False)
    assert "social_notifications" in modules


async def test_social_a_closed_channel_leaves_its_place():
    conversion = run("youtube", social_data(channel(1), channel(2), channel(3)))
    bot, cog = social_bot([(False, {"error": "channel_not_found"}),
                           (True, {"target_id": "UC2"})])
    await apply(bot, "youtube", conversion)
    assert [c.kwargs["identifier"] for c in cog.add_subscription.await_args_list] == ["UC1", "UC2"]
    assert conversion.report.moved == {"subscriptions": 1}
    missing = [(m["code"], m["params"]["name"]) for m in conversion.report.missing
               if m["code"] in ("social_unresolved", "social_over_limit")]
    assert sorted(missing) == [("social_over_limit", "Chaîne 3"),
                               ("social_unresolved", "Chaîne 1")]


@pytest.mark.parametrize("error, code", [("timeout", "social_service_unavailable"),
                                         ("not_found", "social_none_moved")])
async def test_social_nothing_moved_is_a_failure(error, code):
    bot, _ = social_bot([(False, {"error": error})])
    with pytest.raises(ConversionError) as raised:
        await apply(bot, "youtube", run("youtube", social_data(channel(1))))
    assert raised.value.code == code


# --------------------------------------------------------------------------- sanctions

def sanction(n, kind, days_ago, user=USER, **kwargs):
    return {"id": f"s{n}", "userId": str(user), "type": kind, "moderatorId": str(MOD),
            "reason": f"raison {n}", "createdAt": ms(NOW - timedelta(days=days_ago)),
            "expiresAt": None, "liftedAt": None, "caseId": None, "proofUrl": None,
            "extra": {}, **kwargs}


def cases_of(*items):
    conversion = run("sanctions", {"config": {}, "items": list(items)})
    return conversion, {c["events"][0]["content"].split("#")[1].rstrip(")"): c
                        for c in conversion.rows.get("cases", [])}


def test_sanction_types_statuses_and_reversals():
    conversion, cases = cases_of(
        sanction(1, "warn", 100, proofUrl="https://cdn.example/p.png"),
        sanction(2, "unwarn", 99),
        sanction(3, "ban", 90), sanction(4, "unban", 80),
        sanction(5, "tempban", 3, expiresAt=ms(NOW + timedelta(days=4))),
        sanction(6, "tempban", 9, user=USER2, expiresAt=ms(NOW - timedelta(days=1))),
        sanction(7, "tempban", 90, user=MOD, expiresAt=ms(NOW - timedelta(days=80))),
        sanction(8, "mute", 10, extra={"durationMs": 3_600_000}),
        sanction(9, "mute", 10, expiresAt=ms(NOW + timedelta(days=60))),
        sanction(10, "kick", 5), sanction(11, "note", 5), sanction(12, "softban", 5),
        {"id": "bad", "type": "warn", "userId": "x"},
    )
    status = {k: (c["sanction"] or {}).get("status") for k, c in cases.items()}
    # A warn removed in Manage is deleted there: the one still exported stays.
    assert status["s1"] == "active" and status["s2"] is None
    assert status["s3"] == "revoked" and "s4" not in cases
    assert cases["s3"]["status"] == "closed"
    assert cases["s3"]["sanction"]["revoked_by_id"] == str(MOD)
    assert status["s5"] == "active" and status["s6"] == "active" and status["s7"] == "expired"
    assert status["s8"] == "expired" and status["s9"] == "active"
    assert cases["s10"]["sanction"] is None and cases["s10"]["reason"] == "Expulsion: raison 10"
    assert any(e["type"] == "evidence" for e in cases["s1"]["events"])
    assert {"sanctions_invalid", "sanctions_mute_over_28"} <= set(codes(conversion))
    assert conversion.report.moved == {"sanctions": 7, "notes": 4}


def test_sanction_ids_are_stable():
    first, _ = cases_of(sanction(1, "warn", 2))
    second, _ = cases_of(sanction(1, "warn", 2))
    assert first.rows["cases"][0]["id"] == second.rows["cases"][0]["id"]


# --------------------------------------------------------------------------- levels

def manage_sum(level):
    return sum(5 * i * i + 50 * i + 100 for i in range(1, level + 1))


def test_level_curve_matches_manage_from_0_to_100():
    for level in range(101):
        assert levels.manage_xp(level) == manage_sum(level)
    scale = Scale(levels.manage_xp(n) for n in range(1, 101))
    for level in range(101):
        assert scale.level_for(manage_sum(level)) == level
        assert levels.manage_level(manage_sum(level)) == level
        if level:
            assert scale.level_for(manage_sum(level) - 1) == level - 1


def levels_data(**config):
    return {"config": {"xp_msg_min": 15, "xp_msg_max": 25, "xp_msg_cooldown": 60,
                       "xp_vocal_min": 10, "xp_vocal_max": 20, "levelup_channel": str(ACCUEIL),
                       "levelup_message": "Bravo {user}, niveau {niveau}",
                       "reward_message": "{user} a débloqué la récompense : **{role}** !",
                       "reward_type": "replace", "max_level": 0, "lose_xp_on_leave": True,
                       "xp_boosts": [{"roleId": str(ROLE_LOW), "multiplier": 2}], **config},
            "rewards": [{"level": 5, "type": "role", "roleId": str(ROLE_LOW), "title": None},
                        {"level": 10, "type": "title", "roleId": None, "title": "Ancien"},
                        {"level": 150, "type": "role", "roleId": str(ROLE_LOW)}],
            "members": [{"userId": str(USER), "xp": manage_sum(7) + 3, "level": 7,
                         "lastMessageAt": ms(NOW)},
                        {"userId": str(USER2), "xp": manage_sum(120), "level": 120,
                         "lastMessageAt": None}]}


async def test_levels_are_accepted_by_the_module():
    conversion = run("levels", levels_data())
    config = conversion.config
    assert len(config["levels"]) == 100
    assert config["levels"][4]["role_ids"] == [ROLE_LOW]
    assert config["levels"][9]["name"] == "Ancien"
    assert config["rewards_stack"] is False and config["reset_on_leave"] is True
    assert config["announce"] == ["channel"] and config["announce_message"].endswith("{level}")
    assert config["sources"]["boost"] == {"amount": 0}
    assert {"levels_above_cap", "levels_reward_above_cap"} <= set(codes(conversion))
    assert conversion.rows["members"][1]["xp"] == manage_sum(120)
    bot = bot_with_modules()
    conversion.rows = {}
    stored = (await apply(bot, "levels", conversion))["levels"]
    assert len(stored["levels"]) == 100


def test_levels_with_a_maximum_and_no_channel():
    data = levels_data(max_level=30, levelup_channel=None)
    data["members"], data["rewards"] = data["members"][:1], data["rewards"][:1]
    config = run("levels", data).config
    assert len(config["levels"]) == 30
    assert config["announce"] == []        # Manage says nothing without a channel


# --------------------------------------------------------------------------- economy

def economy_data(**config):
    return {"config": {"name": "Pièces", "symbol": "<:money:1524204321149812786>", "daily": 100,
                       "msgEarn": {"enabled": True, "min": 2, "max": 10, "cooldownSeconds": 30},
                       "vocalEarn": {"enabled": False, "perMinute": 20}, **config},
            "shop": [{"id": f"item{n}", "name": f"Rôle {n}", "price": 100 + n,
                      "roleId": str(ROLE_LOW), "description": ""} for n in range(27)]
                    + [{"id": "x", "name": "Sans rôle", "price": 5, "roleId": None}],
            "members": [{"userId": str(USER), "balance": 250, "lastDailyAt": ms(NOW)},
                        {"userId": str(USER2), "balance": -5, "lastDailyAt": None}]}


async def test_economy_is_accepted_by_the_module():
    conversion = run("economy", economy_data())
    config = conversion.config
    assert config["currency"] == "server" and config["currency_emoji"] is None
    assert len(config["items"]) == 25 and config["sources"]["voice"] == {"min": 0, "max": 0}
    assert [m["params"]["name"] for m in conversion.report.missing
            if m["code"] == "economy_items_over_limit"] == ["Rôle 25", "Rôle 26"]
    assert conversion.rows["balances"][0]["daily_day"] == NOW.date()
    assert conversion.rows["balances"][1]["balance"] == 0
    conversion.rows = {}
    stored = (await apply(bot_with_modules(), "economy", conversion))["economy"]
    assert len(stored["items"]) == 25


# --------------------------------------------------------------------------- report

def test_every_code_and_count_is_translated_in_5_locales():
    import json
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    mine = [root / "core/managemigration/converters" / f"{m.__name__.rsplit('.', 1)[1]}.py"
            for m in ALL]
    mine += [root / "services/manage_migration_appliers" / p.name for p in mine]
    mine.append(root / "services/manage_migration_appliers/__init__.py")
    source = "\n".join(p.read_text() for p in mine) \
        + (root / "core/managemigration/base.py").read_text()
    used = set(re.findall(r'(?:report\.miss|ConversionError)\(\s*"([a-z_0-9]+)"', source))
    used |= set(re.findall(r'"(logs_\w+_not_logged)"', source)) | {"social_unresolved"}
    moved = set(re.findall(r'count\("(\w+)"', source))
    for locale in ("fr", "en-US", "es-ES", "pt-BR", "de"):
        report = json.loads((root / f"locales/{locale}.json").read_text())[
            "manage_migration"]["report"]
        assert used <= set(report["codes"]), used - set(report["codes"])
        assert moved <= set(report["moved"]), moved - set(report["moved"])
