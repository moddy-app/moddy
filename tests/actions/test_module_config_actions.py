"""P2-03: module configuration by a shade (``<module>.get_config`` /
``configure`` / ``set_state``).

- each schema describes the stored JSON (round trip, every targeted module);
- a partial patch changes only what it names (merged by id, by key);
- validation errors and every missing bot permission reach the model at once;
- a module without a schema has no action (read-only for the shades);
- each write keeps a before / after snapshot in ``action_runs``;
- the result is the one ``/config`` gives for the same change.
"""

from __future__ import annotations

import copy
import importlib

import pytest

from actions import registry, runner
from actions.adapters import ai_tools
from actions.spec import Risk
from modules import config_schema as cs
from services import module_config_actions as mca
from tests.actions.config_fakes import (ACCUEIL, ADMIN, BOT, GENERAL, GUILD, HIDDEN, MEMBER,
                                        ROLE_HIGH, ROLE_LOW, ctx_for, drain, make_bot)
from tests.shades.shade_fakes import FakeLLM

LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")
TARGETED = ("welcome_channel", "welcome_dm", "auto_role", "starboard", "adaptive_slowmode",
            "music_links", "translate_button", "ai_detector")
VERBS = ("get_config", "configure", "set_state")


def module_class(module_id):
    item = next(i for i in mca.CONFIGURABLE if i.module_id == module_id)
    return getattr(importlib.import_module(item.import_path), item.class_name)


#: Configs exactly as /config (or the dashboard) stores them.
STORED = {
    "welcome_channel": {"version": 2, "messages": [
        {"id": "wm_aaaa1111", "channel_id": ACCUEIL, "message": "Hi {user}, welcome to {server}!",
         "accent_color": None, "enabled": True, "created_by": ADMIN,
         "created_at": "2026-12-01T10:00:00+00:00"}], "state": "active", "app": "moddy"},
    "welcome_dm": {"version": 2, "messages": [
        {"id": "wdm_bbbb2222", "message": "Welcome {display_name}", "accent_color": 0x57F287,
         "enabled": False, "created_by": ADMIN, "created_at": "2026-12-01T10:00:00+00:00"}]},
    "auto_role": {"member_roles": [ROLE_LOW], "bot_roles": [], "tag_roles": []},
    "starboard": {"channel_id": GENERAL, "reaction_count": 3, "emoji": "⭐"},
    "adaptive_slowmode": {"channels": {str(GENERAL): {"min_delay": 0, "max_delay": 60,
                                                      "sensitivity": "high"}}},
    "music_links": {"platforms": ["deezer", "apple_music"], "ignored_channel_ids": [GENERAL]},
    "translate_button": {"ignored_channel_ids": [], "extra_languages": ["de", "fr"],
                         "delete_after": 300},
    "ai_detector": {"categories": ["ai_full", "ai_partial"], "ignored_channel_ids": [],
                    "openai_check": True},
}


# --------------------------------------------------------------------------- #
# Declarations
# --------------------------------------------------------------------------- #

def test_three_actions_per_targeted_module_with_their_risk():
    assert mca.configurable_ids() == list(TARGETED)
    for module_id in TARGETED:
        for verb in VERBS:
            spec = registry.get(f"{module_id}.{verb}")
            assert spec is not None and spec.handler is not None, (module_id, verb)
            assert spec.member_perms == ("manage_guild",) and spec.module is None
            assert spec.bot_perms == ()                    # checked against the config itself
        assert registry.get(f"{module_id}.get_config").risk == Risk.READ
        assert registry.get(f"{module_id}.get_config").sensitivity == "manage_guild"
        expected = Risk.HIGH if module_id == "auto_role" else Risk.MEDIUM
        for verb in ("configure", "set_state"):
            spec = registry.get(f"{module_id}.{verb}")
            assert spec.risk == expected and spec.risk >= Risk.MEDIUM
            assert spec.always_confirm == (module_id == "auto_role")


def test_no_module_without_a_schema_is_writable_by_a_shade():
    from modules.module_manager import ModuleBase
    import pkgutil
    import inspect
    import modules

    configurable = set(TARGETED)
    for info in pkgutil.iter_modules(modules.__path__):
        if info.name.startswith("_") or info.name in ("module_manager", "config_schema"):
            continue
        mod = importlib.import_module(f"modules.{info.name}")
        for _, cls in inspect.getmembers(mod, inspect.isclass):
            if not (issubclass(cls, ModuleBase) and cls is not ModuleBase
                    and cls.__module__ == mod.__name__):
                continue
            has_actions = any(registry.get(f"{cls.MODULE_ID}.{verb}") for verb in
                              ("configure", "set_state"))
            assert has_actions == (cls.MODULE_ID in configurable), cls.MODULE_ID
            if cls.MODULE_ID in configurable:
                assert cls.CONFIG_SCHEMA is not None
    # Out of scope on purpose (their own sessions): no action at all.
    for module_id in ("automod_ai", "tickets", "logs", "shades"):
        assert registry.get(f"{module_id}.configure") is None


def test_declaring_a_module_without_a_schema_is_refused():
    item = mca.Configurable("tickets", "modules.tickets", "TicketsModule", ("ticket",))
    with pytest.raises(ValueError):
        mca._register(item)
    assert registry.get("tickets.configure") is None


async def test_a_module_whose_schema_is_gone_refuses_to_write():
    bot = make_bot()
    cls = bot.module_manager.registered_modules["starboard"]
    original = cls.CONFIG_SCHEMA
    try:
        cls.CONFIG_SCHEMA = None
        result = await runner.run("starboard.configure", ctx_for(bot), {"reaction_count": 4})
    finally:
        cls.CONFIG_SCHEMA = original
    assert result.status == "refused" and result.reason_code == "config_read_only"
    assert bot.db.writes == []


@pytest.mark.parametrize("module_id", TARGETED)
def test_descriptions_in_the_five_locales_and_a_flat_tool_schema(module_id):
    from utils.i18n import t

    for verb in VERBS:
        spec = registry.get(f"{module_id}.{verb}")
        for locale in LOCALES:
            text = t(spec.description_key, locale=locale)
            assert text and not text.startswith("["), (module_id, verb, locale)
        tool = ai_tools.to_tool(spec)
        assert tool.parameters["additionalProperties"] is False
        assert "$ref" not in str(tool.parameters) and "$defs" not in tool.parameters


def test_the_new_reasons_and_log_keys_exist_in_the_five_locales():
    from utils.i18n import t

    keys = [f"actions.reasons.{code}" for code in (
        "config_unavailable", "config_read_only", "config_foreign_app", "config_no_change",
        "config_invalid", "config_text_refused", "config_bot_perms", "config_rejected",
        "config_not_configured")]
    keys += ["modules.logs.events.shades.module_configured",
             "modules.logs.titles.shades.module_configured",
             "modules.logs.fields.module", "modules.logs.fields.changes",
             "actions.module_config.configure.human", "actions.module_config.set_state.human"]
    for key in keys:
        for locale in LOCALES:
            text = t(key, locale=locale)
            assert text and not text.startswith("["), (key, locale)


# --------------------------------------------------------------------------- #
# Schema <-> stored config
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("module_id", TARGETED)
def test_the_schema_describes_the_stored_config(module_id):
    cls = module_class(module_id)
    instance = cls(None, GUILD)
    stored = copy.deepcopy(STORED[module_id])
    as_schema = instance.config_for_schema(stored)
    assert "state" not in as_schema and "app" not in as_schema
    validated, errors = cs.validate(cls.CONFIG_SCHEMA, as_schema)
    assert errors == []
    assert instance.config_for_schema(validated) == as_schema          # same JSON back
    # The defaults (a module never configured) validate too.
    validated, errors = cs.validate(cls.CONFIG_SCHEMA, instance.config_for_schema(None))
    assert errors == [], errors


def test_a_legacy_welcome_config_is_described_after_migration():
    cls = module_class("welcome_channel")
    legacy = {"channel_id": ACCUEIL, "message_template": "Yo {user}"}
    config = cls(None, GUILD).config_for_schema(legacy)
    assert config["messages"][0]["channel_id"] == ACCUEIL
    assert cs.validate(cls.CONFIG_SCHEMA, config)[1] == []


def test_privacy_opt_in_and_bookkeeping_fields_are_not_writable():
    assert "openai_check" not in cs.writable_fields(module_class("ai_detector").CONFIG_SCHEMA)
    patch = cs.patch_model(module_class("ai_detector").CONFIG_SCHEMA)
    with pytest.raises(Exception):
        patch.model_validate({"openai_check": True})
    entry = cs.patch_model(module_class("welcome_channel").CONFIG_SCHEMA)
    with pytest.raises(Exception):
        entry.model_validate({"messages": [{"message": "x", "created_by": 5}]})
    with pytest.raises(Exception):
        entry.model_validate({"version": 3})


# --------------------------------------------------------------------------- #
# Partial patch (pure)
# --------------------------------------------------------------------------- #

def _welcome_patch(data):
    return cs.patch_model(module_class("welcome_channel").CONFIG_SCHEMA).model_validate(data)


def test_a_patch_changes_only_the_fields_it_names():
    schema = module_class("starboard").CONFIG_SCHEMA
    current = dict(STORED["starboard"])
    patch = cs.patch_model(schema).model_validate({"reaction_count": 8, "emoji": None})
    out = cs.apply_patch(schema, current, patch)
    assert out == {**current, "reaction_count": 8}
    assert current["reaction_count"] == 3                  # input untouched


def test_list_entries_are_merged_by_id():
    schema = module_class("welcome_channel").CONFIG_SCHEMA
    current = module_class("welcome_channel")(None, GUILD).config_for_schema(
        STORED["welcome_channel"])
    out = cs.apply_patch(schema, current, _welcome_patch({"messages": [
        {"id": "wm_aaaa1111", "enabled": False},
        {"channel_id": GENERAL, "message": "Second {user}"}]}), actor_id=ADMIN, now="NOW")
    first, second = out["messages"]
    assert first["message"] == "Hi {user}, welcome to {server}!"     # kept as is
    assert first["enabled"] is False
    assert second == {"channel_id": GENERAL, "message": "Second {user}",
                      "created_by": ADMIN, "created_at": "NOW"}
    out = cs.apply_patch(schema, out, _welcome_patch({"messages": [
        {"id": "wm_aaaa1111", "remove": True}]}))
    assert [m.get("message") for m in out["messages"]] == ["Second {user}"]


def test_an_unknown_entry_id_is_an_error_not_a_new_entry():
    schema = module_class("welcome_channel").CONFIG_SCHEMA
    with pytest.raises(cs.PatchError):
        cs.apply_patch(schema, {"messages": []},
                       _welcome_patch({"messages": [{"id": "wm_nope", "enabled": True}]}))


def test_maps_are_merged_by_key():
    schema = module_class("adaptive_slowmode").CONFIG_SCHEMA
    current = copy.deepcopy(STORED["adaptive_slowmode"])
    patch = cs.patch_model(schema).model_validate({"channels": {
        str(ACCUEIL): {"max_delay": 30}, str(GENERAL): {"sensitivity": "low"}}})
    out = cs.apply_patch(schema, current, patch)
    assert out["channels"][str(GENERAL)] == {"min_delay": 0, "max_delay": 60,
                                             "sensitivity": "low"}
    assert out["channels"][str(ACCUEIL)] == {"max_delay": 30}
    validated, errors = cs.validate(schema, out)
    assert errors == [] and validated["channels"][str(ACCUEIL)] == {
        "min_delay": 0, "max_delay": 30, "sensitivity": "medium"}
    removed = cs.apply_patch(schema, out, cs.patch_model(schema).model_validate(
        {"channels": {str(ACCUEIL): None}}))
    assert list(removed["channels"]) == [str(GENERAL)]


def test_diff_and_summary_name_every_change():
    schema = module_class("welcome_channel").CONFIG_SCHEMA
    before = {"version": 2, "messages": [{"id": "a", "message": "x", "enabled": True}]}
    after = {"version": 2, "messages": [{"id": "a", "message": "y", "enabled": True},
                                        {"id": "b", "message": "z"}]}
    changes = cs.diff(schema, before, after)
    assert changes == [{"field": "messages", "kind": "keyed_list", "added": ["b"],
                        "removed": [], "changed": {"a": ["message"]}}]
    assert cs.summary("welcome_channel", changes) == (
        "Changed welcome_channel: messages: 1 added; 1 changed: a (message).")


def test_compact_shortens_long_texts_for_the_model():
    schema = module_class("welcome_channel").CONFIG_SCHEMA
    config = {"version": 2, "messages": [{"id": f"m{i}", "channel_id": ACCUEIL,
                                          "message": "x" * 1500} for i in range(5)]}
    view = cs.compact(schema, config, budget=1000)
    import json
    assert len(json.dumps(view)) <= 1000
    assert [m["id"] for m in view["messages"]] == [f"m{i}" for i in range(5)]
    assert config["messages"][0]["message"] == "x" * 1500           # input untouched


# --------------------------------------------------------------------------- #
# The actions, with the real module manager
# --------------------------------------------------------------------------- #

async def test_get_config_reads_the_stored_config_for_the_model():
    bot = make_bot({"welcome_channel": copy.deepcopy(STORED["welcome_channel"])})
    result = await runner.run("welcome_channel.get_config", ctx_for(bot))
    assert result.ok
    assert result.data["state"] == "active" and result.data["writable"] == ["messages"]
    assert result.data["config"]["messages"][0]["id"] == "wm_aaaa1111"
    assert "app" not in result.data["config"]


async def test_get_config_of_a_never_configured_module():
    bot = make_bot()
    result = await runner.run("starboard.get_config", ctx_for(bot))
    assert result.ok and result.data["state"] == "not_configured"
    default_on = await runner.run("music_links.get_config", ctx_for(bot))
    assert default_on.data["state"] == "active"            # DEFAULT_ENABLED module


async def test_a_member_without_manage_server_cannot_configure():
    bot = make_bot()
    ctx = ctx_for(bot, MEMBER, surface="slash")
    for verb, params in (("get_config", {}), ("configure", {"reaction_count": 2}),
                         ("set_state", {"state": "paused"})):
        result = await runner.run(f"starboard.{verb}", ctx, params)
        assert result.status == "refused" and result.reason_code == "member_perms", verb
    assert bot.db.writes == []


async def test_configure_saves_through_the_module_and_keeps_a_snapshot():
    stored = copy.deepcopy(STORED["starboard"])
    bot = make_bot({"starboard": stored})
    result = await runner.run("starboard.configure", ctx_for(bot), {"reaction_count": 7})
    await drain(bot)
    assert result.ok, result
    assert bot.db.modules["starboard"]["reaction_count"] == 7
    assert bot.module_manager.active_modules[GUILD]["starboard"].reaction_count == 7  # reloaded
    assert result.data["summary"] == "Changed starboard: reaction_count: 3 -> 7."
    run = bot.db.actions.runs[-1]
    assert run["action_id"] == "starboard.configure" and run["status"] == "ok"
    assert run["snapshot"] == {"version": 1, "kind": "module_config", "module": "starboard",
                               "before": STORED["starboard"],
                               "after": bot.db.modules["starboard"]}


async def test_validation_errors_are_returned_to_the_model():
    bot = make_bot({"starboard": copy.deepcopy(STORED["starboard"])})
    pydantic_refusal = await runner.run("starboard.configure", ctx_for(bot),
                                        {"reaction_count": 500})
    assert pydantic_refusal.reason_code == "invalid_params"
    assert pydantic_refusal.data["errors"][0]["field"] == "reaction_count"
    module_refusal = await runner.run("starboard.configure", ctx_for(bot), {"emoji": "<:x:1>"})
    assert module_refusal.reason_code == "config_rejected"     # validate_config's own message
    assert module_refusal.reason_vars["error"]
    whole = await runner.run("welcome_channel.configure", ctx_for(bot), {"messages": [
        {"channel_id": ACCUEIL, "message": f"m{i}"} for i in range(6)]})
    assert whole.reason_code == "config_invalid"               # 6 > 5 messages
    assert whole.data["errors"][0]["field"] == "messages"
    payload = ai_tools.result_payload(whole)
    assert payload["data"]["errors"] and "not valid" in payload["explanation"]
    assert bot.db.writes == []


async def test_every_missing_bot_permission_is_listed_at_once():
    bot = make_bot()
    result = await runner.run("welcome_channel.configure", ctx_for(bot, surface="slash"), {
        "messages": [{"channel_id": HIDDEN, "message": "Hello {user}"}]})
    assert result.reason_code == "config_bot_perms"
    assert result.reason_vars["permissions"] == [f"send_messages (<#{HIDDEN}>)"]
    assert result.data["missing"]["channels"] == {str(HIDDEN): ["send_messages"]}
    slowmode = await runner.run("adaptive_slowmode.configure", ctx_for(bot, surface="slash"), {
        "channels": {str(HIDDEN): {"max_delay": 30}}})
    assert slowmode.reason_vars["permissions"] == [f"manage_channels (<#{HIDDEN}>)"]
    bot.guild.me.guild_permissions = __import__("discord").Permissions.none()
    roles = await runner.run("auto_role.configure", ctx_for(bot, surface="slash"),
                             {"member_roles": [ROLE_LOW]})
    assert roles.reason_code == "config_bot_perms"
    assert "manage_roles" in roles.reason_vars["permissions"]
    assert bot.db.writes == []


async def test_set_state_pauses_and_resumes_like_the_manage_menu():
    bot = make_bot({"starboard": copy.deepcopy(STORED["starboard"])})
    await bot.module_manager.load_guild_modules(GUILD)
    result = await runner.run("starboard.set_state", ctx_for(bot), {"state": "paused"})
    assert result.ok and bot.db.modules["starboard"]["state"] == "paused"
    assert not bot.module_manager.active_modules[GUILD]["starboard"].enabled
    await drain(bot)
    run = bot.db.actions.runs[-1]
    assert run["snapshot"]["kind"] == "module_state"
    assert (run["snapshot"]["before"], run["snapshot"]["after"]) == ("active", "paused")
    again = await runner.run("starboard.set_state", ctx_for(bot), {"state": "paused"})
    assert again.reason_code == "config_no_change"
    unsupported = await runner.run("starboard.set_state", ctx_for(bot), {"state": "simulation"})
    assert unsupported.reason_code == "config_invalid"
    never = await runner.run("welcome_dm.set_state", ctx_for(bot), {"state": "paused"})
    assert never.reason_code == "config_not_configured"


async def test_an_empty_or_identical_patch_changes_nothing():
    bot = make_bot({"starboard": copy.deepcopy(STORED["starboard"])})
    empty = await runner.run("starboard.configure", ctx_for(bot), {})
    same = await runner.run("starboard.configure", ctx_for(bot), {"reaction_count": 3})
    assert empty.reason_code == same.reason_code == "config_no_change"
    assert bot.db.writes == []


async def test_auto_role_from_a_shade_is_always_confirmed(monkeypatch):
    from actions import judge

    async def allow(spec, ctx, params):
        return judge.JudgeVerdict(judge.ALLOW, "explicit request", False, False)

    monkeypatch.setattr(judge, "judge_action", allow)
    bot = make_bot()
    posted = []

    async def on_pending(request):
        posted.append(request)
        return True

    ctx = ctx_for(bot, on_pending=on_pending)
    result = await runner.run("auto_role.configure", ctx, {"member_roles": [ROLE_LOW]})
    assert result.status == "pending" and posted[0].reasons == ["always"]
    assert bot.db.writes == []                                 # nothing saved before a yes
    # The requester confirms: it runs from the stored request, snapshot included.
    from actions.spec import ActionContext, Actor

    click = ActionContext(bot=bot, guild=bot.guild, channel=ctx.channel,
                          actor=Actor(surface="button", member=bot.guild.get_member(ADMIN),
                                      user_id=ADMIN))
    resolution = await runner.resume(result.run_id, click, kind=runner.CONFIRMATION)
    assert resolution.result.ok, resolution.result
    assert bot.db.modules["auto_role"]["member_roles"] == [ROLE_LOW]
    row = bot.db.actions.runs[-1]
    assert row["status"] == "ok" and row["snapshot"]["before"] is None
    assert row["snapshot"]["after"]["member_roles"] == [ROLE_LOW]


async def test_a_role_above_moddy_is_refused_by_the_module():
    bot = make_bot()
    result = await runner.run("auto_role.configure", ctx_for(bot, surface="slash"),
                              {"member_roles": [ROLE_HIGH]})
    assert result.reason_code == "config_rejected"
    assert bot.db.writes == []


async def test_a_module_run_by_another_application_is_not_touched():
    bot = make_bot({"starboard": {**STORED["starboard"], "app": "bumpreminder"}})
    result = await runner.run("starboard.configure", ctx_for(bot), {"reaction_count": 2})
    assert result.reason_code == "config_foreign_app" and bot.db.writes == []


async def test_a_database_outage_is_failed_never_an_empty_config():
    bot = make_bot()

    async def down(guild_id):
        raise ConnectionError("db down")

    bot.db.get_guild = down
    result = await runner.run("starboard.configure", ctx_for(bot), {"reaction_count": 2})
    assert result.status == "failed" and result.reason_code == "config_unavailable"


# --------------------------------------------------------------------------- #
# Text a shade writes: output moderation (P1-06)
# --------------------------------------------------------------------------- #

async def test_a_welcome_text_from_a_shade_goes_through_the_moderation():
    llm = FakeLLM(moderation=lambda text, feature: {"harassment": 0.9} if "idiot" in text
                  else {})
    bot = make_bot(llm=llm)
    refused = await runner.run("welcome_channel.configure", ctx_for(bot), {
        "messages": [{"channel_id": ACCUEIL, "message": "Welcome {user}, you idiot"}]})
    assert refused.reason_code == "config_text_refused" and bot.db.writes == []
    ok = await runner.run("welcome_channel.configure", ctx_for(bot), {
        "messages": [{"channel_id": ACCUEIL, "message": "Welcome {user} to {server}!"}]})
    assert ok.ok
    assert bot.db.modules["welcome_channel"]["messages"][0]["message"] == (
        "Welcome {user} to {server}!")                           # placeholders kept
    assert llm.moderated == ["Welcome {user}, you idiot", "Welcome {user} to {server}!"]


async def test_moderation_down_refuses_a_shade_text_but_not_a_human():
    bot = make_bot(llm=None)
    shade = await runner.run("welcome_dm.configure", ctx_for(bot), {
        "messages": [{"message": "Hello {user}"}]})
    assert shade.reason_code == "config_text_refused"
    human = await runner.run("welcome_dm.configure", ctx_for(bot, surface="slash"), {
        "messages": [{"message": "Hello {user}"}]})
    assert human.ok


async def test_a_text_already_in_the_config_is_not_moderated_again():
    llm = FakeLLM()
    bot = make_bot({"welcome_channel": copy.deepcopy(STORED["welcome_channel"])}, llm=llm)
    result = await runner.run("welcome_channel.configure", ctx_for(bot), {
        "messages": [{"id": "wm_aaaa1111", "enabled": False}]})
    assert result.ok and llm.moderated == []


async def test_mass_mentions_are_defused_in_a_shade_text():
    bot = make_bot(llm=FakeLLM())
    result = await runner.run("welcome_channel.configure", ctx_for(bot), {
        "messages": [{"channel_id": ACCUEIL, "message": "@everyone say hi to {user}"}]})
    assert result.ok and result.data.get("note")
    assert "@everyone" not in bot.db.modules["welcome_channel"]["messages"][0]["message"]


# --------------------------------------------------------------------------- #
# Same result as /config, server log
# --------------------------------------------------------------------------- #

async def test_the_same_change_gives_the_same_stored_config_as_config_panel():
    from modules.configs import welcome_channel_config as panel

    via_panel = make_bot()
    entry = {"id": "wm_cccc3333", "channel_id": ACCUEIL, "message": "Hey {user}",
             "accent_color": None, "enabled": True, "created_by": ADMIN,
             "created_at": "2026-12-10T00:00:00+00:00"}
    ok, error = await panel._save_messages(via_panel, GUILD, [entry], actor_id=ADMIN)
    assert ok, error

    via_action = make_bot()
    result = await runner.run("welcome_channel.configure", ctx_for(via_action, surface="slash"),
                              {"messages": [{"channel_id": ACCUEIL, "message": "Hey {user}"}]})
    assert result.ok

    def comparable(config):
        out = copy.deepcopy(config)
        for message in out["messages"]:
            message.pop("id"), message.pop("created_at")
        return out

    assert comparable(via_action.db.modules["welcome_channel"]) == comparable(
        via_panel.db.modules["welcome_channel"])
    a = via_action.module_manager.active_modules[GUILD]["welcome_channel"]
    b = via_panel.module_manager.active_modules[GUILD]["welcome_channel"]
    assert a.enabled and b.enabled


async def test_the_same_refusal_as_config_panel():
    from modules.configs import welcome_channel_config as panel

    via_panel = make_bot()
    entry = {"id": "wm_dddd4444", "channel_id": GENERAL, "message": "   ", "enabled": True}
    ok, panel_error = await panel._save_messages(via_panel, GUILD, [entry], actor_id=ADMIN)
    via_action = make_bot()
    result = await runner.run("welcome_channel.configure", ctx_for(via_action, surface="slash"),
                              {"messages": [{"channel_id": GENERAL, "message": "   "}]})
    assert not ok and result.reason_code == "config_rejected"
    assert result.reason_vars["error"] == panel_error


async def test_a_shade_change_is_detailed_in_the_server_logs(monkeypatch):
    from serverlogs.listeners import shades as logs

    seen = []

    async def fake_log(bot, guild, **kwargs):
        seen.append(kwargs)

    monkeypatch.setattr(logs, "log_module_configured", fake_log)
    bot = make_bot({"starboard": copy.deepcopy(STORED["starboard"])})
    await runner.run("starboard.configure", ctx_for(bot), {"reaction_count": 9})
    await drain(bot)
    assert seen == [{"module_id": "starboard", "shade": "moddy", "requester_id": ADMIN,
                     "channel_id": GENERAL, "changes": ["reaction_count: 3 -> 9"]}]
    seen.clear()
    await runner.run("starboard.configure", ctx_for(bot, surface="slash"), {"reaction_count": 4})
    await drain(bot)
    assert seen == []                                          # a human change: no shade log


async def test_log_module_configured_writes_the_entry():
    from serverlogs.listeners.shades import log_module_configured

    lines, blocks = [], []

    class Entry:
        subject_id = None

        def line(self, label, value):
            lines.append((label, value))

        def block(self, label, value, **kw):
            blocks.append((label, value))

    class Service:
        async def open(self, guild, event, **kw):
            assert event == "module_configured"
            return Entry()

        async def submit(self, guild, entry):
            self.submitted = entry

    service = Service()
    bot = type("B", (), {"get_cog": lambda self, name: type("C", (), {"service": service})()})()
    await log_module_configured(bot, object(), module_id="starboard", shade="moddy",
                                requester_id=ADMIN, channel_id=GENERAL,
                                changes=["reaction_count: 3 -> 9"])
    assert ("module", "`starboard`") in lines and blocks[0][0] == "changes"
    assert getattr(service, "submitted", None) is not None


def test_the_module_configured_event_is_in_the_shades_log_category():
    from serverlogs import registry as logs_registry

    assert "shades.module_configured" in str(logs_registry.__dict__)
