"""P2-02: the first wave of module actions (reminders, transcription,
translation, tickets) and their slash / button adapters.

- each action gives the same rights and the same result from a slash
  command and from a shade;
- a refusal is never reported as done (a Discord refusal is ``failed``);
- the requester's own content never reaches ``action_runs``;
- every migrated command goes through the runner (``test_every_migrated_*``).
"""

from __future__ import annotations

import inspect
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from actions import registry, runner
from actions.adapters import ai_tools
from actions.spec import ActionSpec, NoParams, Risk
from tests.actions.fakes import ALICE, BOB, Channel, Guild, Member, context, drain, make_bot

MIGRATED = ("reminders.create", "reminders.list", "reminders.delete",
            "transcription.transcribe", "translate.text", "translate.message",
            "tickets.open", "tickets.close", "tickets.add_participant", "tickets.claim")
LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")


def forbidden():
    return discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Access")


def both_surfaces(bot, guild, **kwargs):
    """The same requester, once from a slash command and once through a shade."""
    member = guild.get_member(ALICE)
    return (context(bot, guild, member, surface="slash", **kwargs),
            context(bot, guild, member, surface="shade", **kwargs))


def comparable(result):
    return (result.status, result.reason, result.done, result.data)


# --------------------------------------------------------------------------- #
# Declarations
# --------------------------------------------------------------------------- #

def test_the_ten_actions_are_declared_with_their_risk():
    expected = {
        "reminders.create": Risk.LOW, "reminders.list": Risk.READ, "reminders.delete": Risk.LOW,
        "transcription.transcribe": Risk.LOW, "translate.text": Risk.LOW,
        "translate.message": Risk.LOW, "tickets.open": Risk.MEDIUM, "tickets.close": Risk.HIGH,
        "tickets.add_participant": Risk.HIGH, "tickets.claim": Risk.MEDIUM,
    }
    for action_id, risk in expected.items():
        spec = registry.get(action_id)
        assert spec is not None and spec.risk == risk, action_id
        assert spec.handler is not None
    assert registry.get("tickets.close").always_confirm
    assert registry.get("tickets.open").module == "tickets"
    # Staff tickets exist without the module: the in-ticket actions need none.
    for action_id in ("tickets.close", "tickets.add_participant", "tickets.claim"):
        assert registry.get(action_id).module is None
    # Personal actions run in DMs too, and keep their content out of the audit.
    for action_id in MIGRATED[:6]:
        spec = registry.get(action_id)
        assert not spec.guild_only and spec.private_content, action_id


@pytest.mark.parametrize("action_id", MIGRATED)
def test_every_action_has_a_description_in_the_five_locales(action_id):
    from utils.i18n import t

    spec = registry.get(action_id)
    for locale in LOCALES:
        text = t(spec.description_key, locale=locale)
        assert text and not text.startswith("["), (action_id, locale)
    tool = ai_tools.to_tool(spec)            # the schema the model reads builds
    assert tool.name == action_id.replace(".", "__")
    assert tool.parameters["additionalProperties"] is False


def test_the_new_refusal_reason_exists_in_the_five_locales():
    from utils.i18n import t

    for locale in LOCALES:
        text = t("actions.reasons.ticket_category_needed", locale=locale)
        assert text and not text.startswith("[")


def test_a_guild_free_action_must_be_personal():
    for bad in ({"module": "tickets"}, {"member_perms": ("kick_members",)},
                {"targets": ("member",)}, {"risk": Risk.MEDIUM}):
        fields = {"id": "tests.dm", "module": None, "params": NoParams, "risk": Risk.LOW,
                  "guild_only": False, **bad}
        with pytest.raises(ValueError):
            registry.register(ActionSpec(**fields))
    assert registry.get("tests.dm") is None


def test_the_core_shade_actions_stay_offered_among_many():
    specs = registry.all_specs()
    assert len(specs) > ai_tools.MAX_TOOLS
    chosen = [s.id for s in registry.select_relevant(specs, "rappelle-moi demain", 8)]
    assert len(chosen) == 8
    assert {"shades.react", "shades.block_user"} <= set(chosen)
    assert "reminders.create" in chosen and "tickets.open" not in chosen


# --------------------------------------------------------------------------- #
# Reminders
# --------------------------------------------------------------------------- #

class FakeReminderDB:
    def __init__(self, existing=0, timezone_name="Europe/Paris"):
        self.rows = [{"id": i + 1, "user_id": ALICE, "message": f"old {i}",
                      "remind_at": datetime.now(timezone.utc) + timedelta(days=1),
                      "send_in_channel": False} for i in range(existing)]
        self.created = []
        self.timezone_name = timezone_name
        self.actions = None

    async def get_user(self, user_id):
        return {"data": {"reminder_timezone": self.timezone_name}}

    async def get_user_reminders(self, user_id):
        return [r for r in self.rows if r["user_id"] == user_id]

    async def create_reminder(self, **row):
        self.created.append(row)
        return 100 + len(self.created)

    async def delete_reminder(self, reminder_id, user_id):
        before = len(self.rows)
        self.rows = [r for r in self.rows if not (r["id"] == reminder_id and r["user_id"] == user_id)]
        return len(self.rows) < before


def reminder_bot(**kwargs):
    bot = make_bot()
    db = FakeReminderDB(**kwargs)
    db.actions = bot.db.actions
    bot.db = db
    return bot


async def test_a_reminder_is_the_same_from_a_slash_command_and_a_shade():
    bot = reminder_bot()
    guild = Guild(Member(ALICE))
    slash, shade = both_surfaces(bot, guild, locale="fr")
    params = {"message": "appeler Paul", "time": "tomorrow 9:00"}
    first = await runner.run("reminders.create", slash, params)
    second = await runner.run("reminders.create", shade, params)
    assert first.ok and second.ok
    assert first.data["remind_at"] == second.data["remind_at"]
    assert first.data["remind_at"].endswith("+00:00") and first.data["timezone"] == "Europe/Paris"
    a, b = bot.db.created
    assert a["user_id"] == b["user_id"] == ALICE and a["send_in_channel"] is False
    assert a["remind_at"].astimezone(timezone(timedelta(hours=1))).hour in (9, 10)


@pytest.mark.parametrize("time,reason", [("whenever", "invalid_time"), ("0m", "invalid_time")])
async def test_a_bad_time_is_refused_with_the_command_message(time, reason):
    bot = reminder_bot()
    guild = Guild(Member(ALICE))
    for ctx in both_surfaces(bot, guild):
        result = await runner.run("reminders.create", ctx, {"message": "x", "time": time})
        assert result.status == "refused" and result.reason == f"commands.reminder.errors.{reason}"
        assert result.done == {}
    assert bot.db.created == []


async def test_the_cap_of_fifty_reminders_holds_on_every_surface():
    bot = reminder_bot(existing=50)
    guild = Guild(Member(ALICE))
    for ctx in both_surfaces(bot, guild):
        result = await runner.run("reminders.create", ctx, {"message": "x", "time": "1h"})
        assert result.reason_code == "max_reminders"
    assert bot.db.created == []


async def test_reminders_work_in_a_dm_where_nothing_else_does():
    bot = reminder_bot()
    ctx = context(bot, None, SimpleNamespace(id=ALICE), surface="slash")
    result = await runner.run("reminders.create", ctx, {"message": "x", "time": "2h",
                                                         "send_here": True})
    assert result.ok and bot.db.created[0]["guild_id"] is None
    refused = await runner.run("server.info", ctx, {})
    assert refused.reason_code == "guild_only"


async def test_the_audit_keeps_the_length_of_a_reminder_never_its_text():
    bot = reminder_bot()
    guild = Guild(Member(ALICE))
    _, shade = both_surfaces(bot, guild)
    await runner.run("reminders.create", shade, {"message": "my secret plan", "time": "1h"})
    await drain(bot)
    row = bot.db.actions.runs[-1]
    assert row["params"]["message"] == "[14 chars]"
    assert "secret" not in repr(row)


async def test_listing_and_deleting_only_touch_the_requesters_reminders():
    bot = reminder_bot(existing=2)
    bot.db.rows.append({"id": 9, "user_id": BOB, "message": "bob's", "remind_at": None,
                        "send_in_channel": False})
    guild = Guild(Member(ALICE), Member(BOB))
    _, shade = both_surfaces(bot, guild)
    listed = await runner.run("reminders.list", shade, {})
    assert listed.data["count"] == 2 and {r["id"] for r in listed.data["reminders"]} == {1, 2}
    assert len(listed.native) == 2
    gone = await runner.run("reminders.delete", shade, {"reminder_id": 9})
    assert gone.status == "refused" and gone.reason_code == "not_found"
    assert any(r["id"] == 9 for r in bot.db.rows)
    done = await runner.run("reminders.delete", shade, {"reminder_id": 1})
    assert done.ok and done.done == {"reminder_id": 1}


# --------------------------------------------------------------------------- #
# Translation
# --------------------------------------------------------------------------- #

def translate_bot(*, deepl=True, answer=None, limited=False):
    bot = make_bot()
    calls = []

    class Cog:
        async def check_rate_limit(self, user_id):
            return (False, 12) if limited else (True, 0)

        def sanitize_mentions(self, text, guild):
            return text.replace("@everyone", "@​everyone")

        def locale_to_deepl_lang(self, locale):
            return {"fr": "FR"}.get(locale, "EN-US")

        async def translate_via_gateway(self, text, target, *, user_id):
            calls.append((text, target, user_id))
            return answer if answer is not None else {"text": f"[{target}] {text}",
                                                      "detected_source_language": "FR"}

    cog = Cog()
    bot.get_cog = lambda name: cog if name == "Translate" else None
    bot.gateway = SimpleNamespace(deepl_available=lambda: deepl)
    return bot, calls


async def test_a_translation_is_the_same_from_a_slash_command_and_a_shade():
    bot, calls = translate_bot()
    guild = Guild(Member(ALICE))
    slash, shade = both_surfaces(bot, guild, locale="fr")
    first = await runner.run("translate.text", slash, {"text": "hello @everyone"})
    second = await runner.run("translate.text", shade, {"text": "hello @everyone"})
    assert comparable(first) == comparable(second) and first.ok
    assert first.data["target"] == "FR" and "@​everyone" in first.data["text"]
    assert calls[0] == calls[1]


async def test_the_loading_hook_runs_only_after_every_local_check():
    hooks = []

    async def loading():
        hooks.append(1)

    bot, _ = translate_bot(limited=True)
    ctx = context(bot, Guild(Member(ALICE)), Member(ALICE), surface="slash",
                  extras={"before_call": loading})
    result = await runner.run("translate.text", ctx, {"text": "hi"})
    assert result.reason == "commands.translate.errors.rate_limit"
    assert result.reason_vars == {"seconds": 12} and hooks == []
    result = await runner.run("translate.text", ctx, {"text": "x" * 3001})
    assert result.reason_code in ("rate_limit", "too_long") and hooks == []


async def test_deepl_down_is_failed_never_ok():
    bot, _ = translate_bot(deepl=False)
    ctx = context(bot, Guild(Member(ALICE)), Member(ALICE), surface="shade")
    result = await runner.run("translate.text", ctx, {"text": "hi"})
    assert result.status == "failed" and result.reason_code == "api_error" and not result.data

    bot, _ = translate_bot(answer={})
    ctx = context(bot, Guild(Member(ALICE)), Member(ALICE), surface="shade")
    assert (await runner.run("translate.text", ctx, {"text": "hi"})).status == "failed"


class MessageChannel(Channel):
    def __init__(self, messages, **kwargs):
        super().__init__(**kwargs)
        self.messages = {m.id: m for m in messages}
        self.fetched = []

    async def fetch_message(self, message_id):
        self.fetched.append(message_id)
        if message_id not in self.messages:
            raise discord.NotFound(SimpleNamespace(status=404, reason="x"), "Unknown Message")
        return self.messages[message_id]


async def test_translating_a_message_reads_the_reply_in_this_channel_only():
    bot, calls = translate_bot()
    channel = MessageChannel([SimpleNamespace(id=55, content="bonjour")])
    ctx = context(bot, Guild(Member(ALICE)), Member(ALICE), surface="shade", channel=channel,
                  reply_to_id=55)
    result = await runner.run("translate.message", ctx, {"to": "EN-US"})
    assert result.ok and calls[-1][:2] == ("bonjour", "EN-US") and channel.fetched == [55]
    missing = await runner.run("translate.message", ctx, {"message_id": 77})
    assert missing.reason_code == "no_content" and len(calls) == 1


# --------------------------------------------------------------------------- #
# Transcription
# --------------------------------------------------------------------------- #

def transcription_bot(*, preflight_error=None, call_error=None):
    from services.transcription_service import TranscriptionResult

    bot = make_bot()
    service = SimpleNamespace(calls=[])

    def preflight(message, *, requester_id):
        if preflight_error is not None:
            raise preflight_error

    async def transcribe_message(message, *, requester_id):
        service.calls.append((message.id, requester_id))
        if call_error is not None:
            raise call_error
        return TranscriptionResult(text="salut", full_text="salut tout le monde",
                                   language="fr", duration=3.2)

    service.preflight = preflight
    service.transcribe_message = transcribe_message
    bot.transcription = service
    return bot, service


async def test_a_transcription_is_the_same_from_the_menu_and_a_shade():
    voice = SimpleNamespace(id=55)
    bot, service = transcription_bot()
    channel = MessageChannel([voice])
    guild = Guild(Member(ALICE))
    menu = context(bot, guild, guild.get_member(ALICE), surface="slash", channel=channel,
                   extras={"message": voice})
    shade = context(bot, guild, guild.get_member(ALICE), surface="shade", channel=channel,
                    reply_to_id=55)
    first = await runner.run("transcription.transcribe", menu, {"message_id": 55})
    second = await runner.run("transcription.transcribe", shade, {})
    assert comparable(first) == comparable(second) and first.ok
    assert first.data["text"] == "salut tout le monde" and first.native.text == "salut"
    assert service.calls == [(55, ALICE), (55, ALICE)]


async def test_a_refused_transcription_spends_nothing_and_posts_nothing():
    from services.transcription_service import ErrorCode, TranscriptionError

    hooks = []

    async def loading():
        hooks.append(1)

    bot, service = transcription_bot(
        preflight_error=TranscriptionError(ErrorCode.TOO_LONG, minutes=10))
    channel = MessageChannel([SimpleNamespace(id=55)])
    ctx = context(bot, Guild(Member(ALICE)), Member(ALICE), surface="shade", channel=channel,
                  extras={"before_call": loading})
    result = await runner.run("transcription.transcribe", ctx, {"message_id": 55})
    assert result.status == "refused" and result.reason == "transcription.errors.too_long"
    assert result.reason_vars == {"minutes": 10} and isinstance(result.native, TranscriptionError)
    assert service.calls == [] and hooks == []

    bot, _ = transcription_bot(call_error=TranscriptionError(ErrorCode.QUOTA))
    ctx = context(bot, Guild(Member(ALICE)), Member(ALICE), surface="shade", channel=channel)
    failed = await runner.run("transcription.transcribe", ctx, {"message_id": 55})
    assert failed.status == "failed" and failed.reason_code == "quota" and failed.done == {}


async def test_no_voice_message_found_is_no_audio():
    bot, service = transcription_bot()
    ctx = context(bot, Guild(Member(ALICE)), Member(ALICE), surface="shade",
                  channel=MessageChannel([]))
    result = await runner.run("transcription.transcribe", ctx, {"message_id": 9})
    assert result.reason_code == "no_audio" and service.calls == []


# --------------------------------------------------------------------------- #
# Tickets
# --------------------------------------------------------------------------- #

def category(cid, name, **extra):
    return {"id": cid, "name": name, "enabled": True, "discord_category_id": 1, **extra}


def ticket_bot(categories, *, error=None):
    bot = make_bot(modules={"tickets": "active"})
    service = MagicMock()
    module = SimpleNamespace(enabled=True, panels=[{"id": "p1", "name": "Support",
                                                    "categories": categories}])
    service.get_module = AsyncMock(return_value=module)
    channel = SimpleNamespace(id=4242, mention="<#4242>")
    service.open_ticket = AsyncMock(side_effect=error, return_value=channel)
    service.close_ticket = AsyncMock(return_value={"number": 7})
    service.claim_ticket = AsyncMock(return_value={})
    service.add_participant = AsyncMock(return_value={})
    bot.tickets = service
    return bot, service


def ticket_member(member_id=ALICE):
    member = Member(member_id)
    member.roles = []
    return member


async def test_opening_a_ticket_is_the_same_from_the_panel_and_a_shade():
    bot, service = ticket_bot([category("c1", "Help")])
    guild = Guild(ticket_member())
    slash, shade = both_surfaces(bot, guild)
    first = await runner.run("tickets.open", slash, {"category": "p1:c1"})
    second = await runner.run("tickets.open", shade, {})
    assert comparable(first) == comparable(second) and first.ok
    assert first.done == {"channel_id": 4242, "category": "p1:c1"}
    assert first.native.id == 4242 and service.open_ticket.await_count == 2


async def test_with_several_categories_the_shade_is_told_to_ask():
    bot, service = ticket_bot([category("c1", "Help"), category("c2", "Report"),
                               category("c3", "Staff", allowed_role_ids=[123])])
    guild = Guild(ticket_member())
    _, shade = both_surfaces(bot, guild)
    result = await runner.run("tickets.open", shade, {})
    assert result.status == "refused" and result.reason_code == "ticket_category_needed"
    # Only the categories this member may open are listed.
    assert [c["category"] for c in result.data["categories"]] == ["p1:c1", "p1:c2"]
    by_name = await runner.run("tickets.open", shade, {"category": "report"})
    assert by_name.ok and service.open_ticket.await_args.args[2]["id"] == "c2"
    unknown = await runner.run("tickets.open", shade, {"category": "nope"})
    assert unknown.reason == "modules.tickets.errors.unknown_category"


async def test_a_ticket_rule_is_a_refusal_with_the_services_message():
    from services.ticket_service import TicketError

    bot, _ = ticket_bot([category("c1", "Help")],
                        error=TicketError("modules.tickets.errors.too_many_open", max=1))
    guild = Guild(ticket_member())
    for ctx in both_surfaces(bot, guild):
        result = await runner.run("tickets.open", ctx, {"category": "p1:c1"})
        assert result.status == "refused"
        assert result.reason == "modules.tickets.errors.too_many_open"
        assert result.reason_vars == {"max": 1} and result.done == {}


async def test_discord_refusing_the_channel_is_failed_never_done():
    bot, _ = ticket_bot([category("c1", "Help")], error=forbidden())
    guild = Guild(ticket_member())
    result = await runner.run("tickets.open", both_surfaces(bot, guild)[1], {"category": "p1:c1"})
    assert result.status == "failed" and result.reason_code == "discord_forbidden"
    assert result.done == {}
    # Discord's own answer reaches the shade, word for word.
    assert result.data == {"error": {"source": "discord", "http_status": 403,
                                     "discord_code": None, "discord_message": "Missing Access"}}


async def test_the_module_must_be_active_to_open_a_ticket():
    bot, service = ticket_bot([category("c1", "Help")])
    bot.module_manager.active_modules = {}
    guild = Guild(ticket_member())
    for ctx in both_surfaces(bot, guild):
        assert (await runner.run("tickets.open", ctx, {})).reason_code == "module_inactive"
    service.open_ticket.assert_not_awaited()


async def test_a_human_closes_directly_a_shade_never_without_judge_and_confirmation():
    bot, service = ticket_bot([])
    guild = Guild(ticket_member())
    slash, shade = both_surfaces(bot, guild)
    hook = AsyncMock()
    slash.extras["before_delete"] = hook
    done = await runner.run("tickets.close", slash, {"reason": "solved"})
    assert done.ok and done.done["ticket"] == 7
    assert service.close_ticket.await_args.kwargs["before_delete"] is hook
    # A shade: HIGH (rate limit + judge) and always confirmed. Without Redis
    # nor a judge here, it is refused and nothing is closed (fail-closed).
    refused = await runner.run("tickets.close", shade, {})
    assert refused.status == "refused" and service.close_ticket.await_count == 1


async def test_claiming_is_the_same_from_a_slash_command_and_a_shade():
    bot, service = ticket_bot([])
    guild = Guild(ticket_member())
    slash, shade = both_surfaces(bot, guild)
    first = await runner.run("tickets.claim", slash, {})
    second = await runner.run("tickets.claim", shade, {})
    assert comparable(first) == comparable(second) and first.ok
    assert service.claim_ticket.await_count == 2


async def test_a_participant_named_by_someone_else_is_never_added(monkeypatch):
    from actions import judge, policy

    # Past the rate limit and an allowing judge: the handler's own check decides.
    monkeypatch.setattr(policy, "take_sensitive_slot", AsyncMock(return_value=None))
    monkeypatch.setattr(runner, "_judge", AsyncMock(
        return_value=judge.JudgeVerdict(judge.ALLOW, "clear", False, None)))
    bot, service = ticket_bot([])
    guild = Guild(ticket_member(), Member(BOB))
    shade = context(bot, guild, guild.get_member(ALICE), surface="shade",
                    origin=lambda value: "other")
    result = await runner.run("tickets.add_participant", shade, {"target": BOB})
    assert result.reason_code == "foreign_param" and result.manipulation
    service.add_participant.assert_not_awaited()

    slash = context(bot, guild, guild.get_member(ALICE), surface="slash")
    added = await runner.run("tickets.add_participant", slash, {"target": BOB})
    assert added.ok and added.data == {"added": f"<@{BOB}>", "kind": "member"}


async def test_an_unknown_participant_is_refused():
    bot, service = ticket_bot([])
    guild = Guild(ticket_member())
    slash = context(bot, guild, guild.get_member(ALICE), surface="slash")
    import utils.members as members

    original = members.get_or_fetch_member
    members.get_or_fetch_member = AsyncMock(return_value=None)
    try:
        result = await runner.run("tickets.add_participant", slash, {"target": 31337})
    finally:
        members.get_or_fetch_member = original
    assert result.reason_code == "target_unknown"
    service.add_participant.assert_not_awaited()


# --------------------------------------------------------------------------- #
# Every migrated command goes through the runner (PLAN §6.5)
# --------------------------------------------------------------------------- #

def _migrated_surfaces():
    import cogs.reminder as reminder
    import cogs.tickets as tickets
    import cogs.translate as translate
    import cogs.voice_transcription as transcription
    import utils.ticket_views as ticket_views
    import utils.transcription_views as transcription_views

    return [
        (reminder.Reminder.reminder_add.callback, "reminders.create"),
        (reminder.ReminderAddModal.on_submit, "reminders.create"),
        (reminder.Reminder.reminders.callback, "reminders.list"),
        (reminder.ReminderSelectForDelete.callback, "reminders.delete"),
        (transcription.VoiceTranscription.transcribe_context_menu, "transcription.transcribe"),
        (transcription_views.TranscribeButton, "transcription.transcribe"),
        (translate.Translate._perform_translation, "translate.text"),
        (translate.Translate._perform_translation, "translate.message"),
        (ticket_views._open_from_panel, "tickets.open"),
        (ticket_views.close_and_offer_rating, "tickets.close"),
        (tickets._participant_action, "tickets.add_participant"),
        (ticket_views.run_claim, "tickets.claim"),
    ]


@pytest.mark.parametrize("surface,action_id", _migrated_surfaces(),
                         ids=lambda v: getattr(v, "__qualname__", v))
def test_every_migrated_command_names_its_action(surface, action_id):
    source = inspect.getsource(inspect.unwrap(surface))
    assert "run_interaction" in source and f'"{action_id}"' in source
    assert registry.get(action_id) is not None


def test_every_migrated_action_has_a_surface():
    assert {a for _, a in _migrated_surfaces()} == set(MIGRATED)


def _interaction(user, *, guild=None, channel=None):
    interaction = MagicMock()
    interaction.user = user
    interaction.guild = guild
    interaction.guild_id = getattr(guild, "id", None)
    interaction.channel = channel or Channel()
    interaction.channel_id = interaction.channel.id
    interaction.locale = "fr"
    interaction.type = discord.InteractionType.application_command
    interaction.response.is_done.return_value = False
    interaction.response.defer = AsyncMock()
    interaction.response.send_message = AsyncMock()
    interaction.followup.send = AsyncMock()
    interaction.edit_original_response = AsyncMock()
    interaction.delete_original_response = AsyncMock()
    return interaction


async def test_reminder_add_really_runs_the_action(monkeypatch):
    """A real call of the /reminder-add callback lands in runner.run."""
    from cogs.reminder import Reminder

    seen = []
    real = runner.run

    async def spy(action_id, ctx, raw=None):
        seen.append((action_id, ctx.actor.surface, ctx.locale))
        return await real(action_id, ctx, raw)

    monkeypatch.setattr(runner, "run", spy)
    bot = reminder_bot()
    interaction = _interaction(Member(ALICE))
    interaction.client = bot
    cog = Reminder.__new__(Reminder)
    cog.bot = bot
    await Reminder.reminder_add.callback(cog, interaction, "appeler Paul", "2h", False, True)
    assert seen == [("reminders.create", "slash", "fr")]
    assert bot.db.created and bot.db.created[0]["message"] == "appeler Paul"
    sent = interaction.followup.send.await_args
    assert "101" in sent.args[0] and sent.kwargs["ephemeral"] is True


async def test_a_refused_reminder_is_answered_privately_as_before(monkeypatch):
    from cogs.reminder import Reminder

    bot = reminder_bot()
    interaction = _interaction(Member(ALICE))
    interaction.client = bot
    cog = Reminder.__new__(Reminder)
    cog.bot = bot
    await Reminder.reminder_add.callback(cog, interaction, "x", "whenever", False, False)
    # Public command: the "thinking" message is withdrawn, the error is private.
    interaction.delete_original_response.assert_awaited_once()
    assert interaction.followup.send.await_args.kwargs["ephemeral"] is True
    assert bot.db.created == []
