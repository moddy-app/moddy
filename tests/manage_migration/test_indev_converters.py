"""Converters of the modules still in development (automod, recruitment,
temporary voice) and of tickets / ModMail: the stored shapes are frozen here."""

from datetime import datetime, timezone
from types import SimpleNamespace

from core.managemigration.base import GuildView, ModuleReport
from core.managemigration.converters import automod, recruitment, tickets, voice
from modules.tickets import TicketsConfig, normalize_config

from . import indev_exports as X


def run(module, key, data, modules=None, **view):
    converter = {c.key: c for c in module.CONVERTERS}[key]
    guild = GuildView(guild_id=X.GUILD, channels=X.CHANNELS, roles=X.ROLES,
                      assignable_roles=X.ROLES, now=datetime.now(timezone.utc),
                      modules=modules or {}, **view)
    return converter.convert(data, guild, ModuleReport())


def codes(conversion):
    return {line["code"] for line in conversion.report.to_dict()["missing"]}


def test_automod_maps_every_protection_and_reports_the_rest():
    result = run(automod, "automod", {"config": X.AUTOMOD})
    config = result.config
    assert config["alert_channel_id"] == X.LOGS
    assert config["exempt_role_ids"] == [X.STAFF] and config["exempt_channel_ids"] == [X.TEXT]
    assert config["filters"]["flood"]["messages"] == 6
    assert config["filters"]["repeated"]["max"] == 9
    assert config["filters"]["files"]["action"] == "ban"
    words = config["protections"]["words"]
    assert words["words"] == ["mauvais", "vilain", "interdit", "bad.example"]
    assert (words["action"], words["duration_seconds"]) == ("mute", 600)
    assert words["partial"] and words["anti_bypass"] and words["exempt_role_ids"] == []
    assert [s["action"] for s in config["escalation"]["steps"]] == ["warn", "mute"]
    assert {"automod_ignored_users", "automod_native_rule_left", "automod_no_equivalent",
            "automod_everyone_mentions", "automod_blocklist_as_words",
            "automod_exemptions_merged"} <= codes(result)
    assert not result.paused


def test_automod_off_keeps_only_the_independent_discord_rule():
    result = run(automod, "automod", {"config": {**X.AUTOMOD, "enabled": False}})
    assert list(result.config["protections"]) == ["words"]
    assert result.config["protections"]["words"]["words"] == ["interdit"]
    assert result.config["filters"] == {}


def test_antiraid_completes_the_automod_config():
    first = run(automod, "automod", {"config": X.AUTOMOD}).config
    result = run(automod, "antiraid", {"config": X.ANTIRAID}, {"discord_automod": first})
    raid = result.config["antiraid"]
    assert result.config["protections"] == first["protections"]
    assert raid["mass_join"]["action"] == "kick" and "antiraid_ban_is_kick" in codes(result)
    assert raid["suspicious"]["joins"] == 4
    assert raid["lockdown"]["minutes"] == 2 and raid["ping_role_id"] == X.STAFF


def test_recruitment_positions_forms_and_applications():
    result = run(recruitment, "recruitment", X.RECRUITMENT)
    config = result.config
    first, second = config["positions"]
    assert first["forum_channel_id"] == X.FORUM and first["open"]
    assert not second["open"] and second["slug"] == "moderateur-2"
    assert first["reviewer_role_ids"] == [X.STAFF] and config["admin_role_ids"] == [X.ADMIN]
    assert [s["title"] for s in first["sections"]] == ["Modération", "Suite"]
    assert config["retention_days"] == 0 and config["panel"]["color"] == 0x5865F2
    pending, old = result.rows["applications"]
    assert pending["status"] == "pending" and pending["decided_at"] is None
    assert [s["answers"] for s in pending["form"]["sections"]] == [["20"], [["Lundi"], "4"]]
    assert pending["form"]["manage"]["votes"] == {"up": [str(X.OTHER)], "down": []}
    assert old["status"] == "accepted" and old["decided_by"] == X.USER
    assert old["form"]["sections"][-1]["answers"] == ["x"]
    assert {"recruitment_file_question", "recruitment_position_closed",
            "recruitment_cooldown", "recruitment_member_rights",
            "recruitment_votes_notes"} <= codes(result)


def test_voice_config_and_live_channels():
    result = run(voice, "voice", X.VOICE)
    config = result.config
    assert config["creator_channel_ids"] == [X.CREATOR] and config["category_id"] == X.CATEGORY
    assert config["name_template"] == "🔊・{display_name}"
    assert "block" not in config["actions"] and "waiting_room" not in config["actions"]
    assert (config["max_per_user"], config["empty_delay"], config["owner_left"]) == (5, 30, "claim")
    row = result.rows["channels"][0]
    assert row["owner_id"] == X.USER and row["members"] == [{"user_id": X.OTHER, "kind": "allow"}]
    assert {"voice_owner_leave", "voice_per_user", "voice_channel_manager"} <= codes(result)


def test_tickets_config_is_what_the_module_stores():
    result = run(tickets, "tickets", X.TICKETS)
    config = result.config
    normal = normalize_config(config)
    TicketsConfig.model_validate(normal)
    # Free server: five categories per panel, so two panels in the same channel.
    assert [len(p["categories"]) for p in normal["panels"]] == [5, 1]
    for panel, kept in zip(config["panels"], normal["panels"]):
        for key, value in panel.items():
            if key != "categories":
                assert kept[key] == value, key
        for category, stored in zip(panel["categories"], kept["categories"]):
            for key, value in category.items():
                assert stored[key] == value, key
    category = normal["panels"][0]["categories"][0]
    assert category["name_format"] == "aide-{username}" and category["max_open_per_user"] == 2
    assert category["permissions"] == {str(X.STAFF): ["view"], str(X.ADMIN): ["admin"]}
    assert normal["settings"]["keep_channel_on_close"] and not normal["settings"]["rating_enabled"]
    assert [(r["panel_id"], r["status"]) for r in result.rows["tickets"]] == \
        [("p_manage", "open"), ("p_manage2", "closed")]
    assert "ticket_auto_close" in codes(result)


def test_tickets_second_run_keeps_the_panel_message():
    first = run(tickets, "tickets", X.TICKETS).config
    first["panels"][0]["message_id"] = 42
    again = run(tickets, "tickets", X.TICKETS, {"tickets": first}).config
    assert [p["id"] for p in again["panels"]] == ["p_manage", "p_manage2"]
    assert again["panels"][0]["message_id"] == 42


def test_drafts_stay_on_manage():
    data = {**X.TICKETS, "open": [{**X.TICKETS["open"][0], "isDraft": True}]}
    result = run(tickets, "tickets", data)
    assert result.rows["tickets"] == [] and "ticket_draft_left" in codes(result)


def test_modmail_completes_the_tickets_config():
    first = run(tickets, "tickets", X.TICKETS).config
    result = run(tickets, "modmail", X.MODMAIL, {"tickets": first})
    modmail = result.config["modmail"]
    assert result.config["panels"] == first["panels"] and modmail["enabled"]
    category = modmail["categories"][0]
    assert category["open_message"] == "Décrivez votre demande sur {server}."
    assert category["permissions"][str(X.ADMIN)] == ["admin"]
    row = result.rows["tickets"][0]
    assert (row["number"], row["source"], row["category_id"]) == (7, "modmail", category["id"])
    assert row["notes"] == [{"author_id": X.OTHER, "content": "Déjà vu"}]


def test_modmail_waits_for_a_tickets_module_that_knows_it():
    def manager(*fields):
        schema = SimpleNamespace(model_fields=dict.fromkeys(fields))
        return SimpleNamespace(registered_modules={"tickets": SimpleNamespace(CONFIG_SCHEMA=schema)})

    assert not tickets.available(manager("panels", "settings"))
    assert tickets.available(manager("panels", "modmail"))
    assert not tickets.available(SimpleNamespace(registered_modules={}))
