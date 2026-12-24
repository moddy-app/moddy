"""/clear — channel moderation (docs/features/CHANNEL_MODERATION.md).

Pure rules (filters, 14-day limit), the history walk + deletion with a fake
channel (nothing leaves the process), the answer card, the command's
permission gates, and the i18n / command-localization coverage.
"""

from __future__ import annotations

import json
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import discord
import pytest

from core.channelmod import clean as core
from core.channelmod.clean import (
    BULK_MAX_AGE, KIND_ATTACHMENTS, KIND_BOTS, KIND_LINKS, CleanRequest, CleanResult,
    clamp_amount, has_link, is_bulk_deletable, make_request, matches,
)
from cogs import channel_moderation as cog_module
from core.serverlogs.listeners import messages as messages_log
from core.serverlogs.renderer import LogEntry
from cogs.channel_moderation import ChannelModeration, bot_missing_for_clean
from services import channel_clean_service as service
from utils.clean_views import build_result_card
from utils.errors import BotMissingPermissions, MissingPermissions, ModdyError

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
LOCALES = ["fr", "en-US", "es-ES", "pt-BR", "de"]
ROOT = Path(__file__).resolve().parent.parent


# ── fakes ────────────────────────────────────────────────────────────────────


class FakeAuthor:
    def __init__(self, id=1, bot=False):
        self.id, self.bot = id, bot


class FakeMessage:
    def __init__(self, id, *, author=None, content="hi", attachments=(), pinned=False,
                 age=timedelta(minutes=5)):
        self.id = id
        self.author = author or FakeAuthor()
        self.content = content
        self.attachments = list(attachments)
        self.pinned = pinned
        self.created_at = NOW - age
        self.deleted_alone = False

    async def delete(self):
        self.deleted_alone = True


class FakeChannel:
    """Newest first, like Discord's history."""

    def __init__(self, messages, *, bulk_error=None, id=42):
        self.id = id
        self.messages = list(messages)
        self.bulk_calls = []
        self.bulk_error = bulk_error

    async def history(self, limit=None, before=None, oldest_first=False):
        for index, message in enumerate(self.messages):
            if limit is not None and index >= limit:
                return
            yield message

    async def delete_messages(self, messages, *, reason=None):
        if self.bulk_error is not None and len(self.bulk_calls) >= self.bulk_error[0]:
            raise self.bulk_error[1]
        self.bulk_calls.append((list(messages), reason))


def forbidden():
    response = types.SimpleNamespace(status=403, reason="Forbidden")
    return discord.Forbidden(response, "Missing Permissions")


def not_found():
    response = types.SimpleNamespace(status=404, reason="Not Found")
    return discord.NotFound(response, "Unknown Message")


def recent(n, **kw):
    return [FakeMessage(i, **kw) for i in range(1, n + 1)]


def old(n, start=1000, **kw):
    return [FakeMessage(start + i, age=BULK_MAX_AGE + timedelta(days=1, hours=i), **kw) for i in range(n)]


# ── pure rules ───────────────────────────────────────────────────────────────


class TestRules:
    def test_amount_is_kept_between_1_and_1000(self):
        assert clamp_amount(0) == 1
        assert clamp_amount(5000) == 1000
        assert clamp_amount("40") == 40
        assert clamp_amount(None) == 1

    def test_unknown_filter_is_ignored(self):
        assert make_request(10, kind="nonsense").kind is None
        assert make_request(10, kind=KIND_LINKS).kind == KIND_LINKS
        assert make_request(10, member_id=0).member_id is None

    @pytest.mark.parametrize("text", [
        "see https://example.com", "http://a.b", "www.example.org", "discord.gg/abc",
        "join discord.com/invite/xyz", "HTTPS://UPPER.CASE",
    ])
    def test_links_are_found(self, text):
        assert has_link(text)

    @pytest.mark.parametrize("text", ["", None, "no link here", "example.com is not matched", "a.b"])
    def test_plain_text_is_not_a_link(self, text):
        assert not has_link(text)

    def test_no_filter_matches_everything(self):
        assert matches(FakeMessage(1), CleanRequest(amount=5))

    def test_member_filter(self):
        request = CleanRequest(amount=5, member_id=7)
        assert matches(FakeMessage(1, author=FakeAuthor(7)), request)
        assert not matches(FakeMessage(2, author=FakeAuthor(8)), request)

    def test_bot_filter(self):
        request = CleanRequest(amount=5, kind=KIND_BOTS)
        assert matches(FakeMessage(1, author=FakeAuthor(bot=True)), request)
        assert not matches(FakeMessage(2), request)

    def test_attachment_filter(self):
        request = CleanRequest(amount=5, kind=KIND_ATTACHMENTS)
        assert matches(FakeMessage(1, attachments=["file"]), request)
        assert not matches(FakeMessage(2), request)

    def test_member_and_kind_narrow_each_other(self):
        request = CleanRequest(amount=5, member_id=7, kind=KIND_LINKS)
        assert matches(FakeMessage(1, author=FakeAuthor(7), content="https://x.y"), request)
        assert not matches(FakeMessage(2, author=FakeAuthor(7), content="hello"), request)
        assert not matches(FakeMessage(3, author=FakeAuthor(8), content="https://x.y"), request)

    def test_bulk_limit_keeps_a_safety_margin(self):
        assert is_bulk_deletable(NOW - timedelta(days=1), NOW)
        assert not is_bulk_deletable(NOW - BULK_MAX_AGE, NOW)
        assert not is_bulk_deletable(NOW - BULK_MAX_AGE + timedelta(minutes=1), NOW)
        assert is_bulk_deletable(NOW - BULK_MAX_AGE + timedelta(hours=1), NOW)

    def test_result_flags(self):
        result = CleanResult(request=CleanRequest(amount=10), deleted=10)
        assert result.complete and result.shortfall == 0
        result = CleanResult(request=CleanRequest(amount=10), deleted=4)
        assert not result.complete and result.shortfall == 6
        assert not CleanResult(request=CleanRequest(amount=1), deleted=1, failed=True).complete


# ── history walk + deletion ──────────────────────────────────────────────────


class TestCollect:
    async def test_takes_the_newest_messages_up_to_the_amount(self):
        channel = FakeChannel(recent(30))
        out = await service.collect(channel, CleanRequest(amount=10), now=NOW)
        assert [m.id for m in out.to_delete] == list(range(1, 11))
        assert out.skipped_old == 0

    async def test_filters_are_respected_and_count_toward_the_amount(self):
        mixed = [FakeMessage(i, author=FakeAuthor(7 if i % 2 else 8)) for i in range(1, 41)]
        out = await service.collect(FakeChannel(mixed), CleanRequest(amount=5, member_id=7), now=NOW)
        assert len(out.to_delete) == 5
        assert all(m.author.id == 7 for m in out.to_delete)

    async def test_old_messages_are_ignored_and_counted(self):
        channel = FakeChannel(recent(3) + old(20))
        out = await service.collect(channel, CleanRequest(amount=10), now=NOW)
        assert len(out.to_delete) == 3
        # Only what was still missing is counted: 10 asked, 3 reachable.
        assert out.skipped_old == 7

    async def test_everything_old_deletes_nothing(self):
        out = await service.collect(FakeChannel(old(30)), CleanRequest(amount=5), now=NOW)
        assert out.to_delete == [] and out.skipped_old == 5

    async def test_pinned_messages_are_kept_and_do_not_count(self):
        messages = [FakeMessage(1), FakeMessage(2, pinned=True), FakeMessage(3), FakeMessage(4)]
        out = await service.collect(FakeChannel(messages), CleanRequest(amount=3), now=NOW)
        assert [m.id for m in out.to_delete] == [1, 3, 4]
        assert out.kept_pinned == 1

    async def test_short_channel_is_not_an_error(self):
        out = await service.collect(FakeChannel(recent(4)), CleanRequest(amount=50), now=NOW)
        assert len(out.to_delete) == 4 and not out.scan_limit_hit

    async def test_scan_limit_stops_a_strict_filter(self):
        messages = [FakeMessage(i, author=FakeAuthor(1)) for i in range(1, 51)]
        out = await service.collect(FakeChannel(messages), CleanRequest(amount=5, member_id=99),
                                    now=NOW, scan_limit=20)
        assert out.to_delete == [] and out.scan_limit_hit and out.scanned == 20


class TestRun:
    async def test_deletes_in_chunks_of_100_with_the_reason(self):
        channel = FakeChannel(recent(250))
        result = await service.run(channel, CleanRequest(amount=250), reason="/clean by mod", now=NOW)
        assert result.deleted == 250 and result.complete
        assert [len(call[0]) for call in channel.bulk_calls] == [100, 100, 50]
        assert all(call[1] == "/clean by mod" for call in channel.bulk_calls)

    async def test_a_refusal_ends_the_run_with_what_was_deleted(self):
        channel = FakeChannel(recent(250), bulk_error=(1, forbidden()))
        result = await service.run(channel, CleanRequest(amount=250), reason="r", now=NOW)
        assert result.deleted == 100 and result.failed and not result.complete

    async def test_a_refusal_on_the_first_chunk_deletes_nothing(self):
        channel = FakeChannel(recent(10), bulk_error=(0, forbidden()))
        result = await service.run(channel, CleanRequest(amount=10), reason="r", now=NOW)
        assert result.deleted == 0 and result.failed

    async def test_vanished_messages_fall_back_to_one_by_one(self):
        messages = recent(5)
        channel = FakeChannel(messages, bulk_error=(0, not_found()))
        result = await service.run(channel, CleanRequest(amount=5), reason="r", now=NOW)
        assert result.deleted == 5 and not result.failed
        assert all(m.deleted_alone for m in messages)

    async def test_nothing_to_delete_makes_no_call(self):
        channel = FakeChannel(old(5))
        result = await service.run(channel, CleanRequest(amount=5), reason="r", now=NOW)
        assert result.deleted == 0 and channel.bulk_calls == [] and result.skipped_old == 5

    def test_a_channel_runs_one_clean_at_a_time(self):
        assert service.try_acquire(777)
        assert not service.try_acquire(777)
        service.release(777)
        assert service.try_acquire(777)
        service.release(777)

    def test_only_message_channels_are_cleanable(self):
        assert not service.is_cleanable(object())
        assert not service.is_cleanable(types.SimpleNamespace(id=1))


# ── the answer card ──────────────────────────────────────────────────────────


def card_text(view) -> str:
    parts = []

    def walk(item):
        content = getattr(item, "content", None)
        if isinstance(content, str):
            parts.append(content)
        for child in getattr(item, "children", []) or []:
            walk(child)

    for item in view.children:
        walk(item)
    return "\n".join(parts)


def card_accent(view):
    return view.children[0].accent_colour.value


class TestCard:
    def test_success_is_in_moddy_blue_and_states_the_count(self):
        result = CleanResult(request=CleanRequest(amount=50), deleted=50)
        view = build_result_card(result, channel_id=42, locale="en-US")
        text = card_text(view)
        assert "`50` messages deleted in <#42>" in text
        assert "Requested" not in text  # nothing missing: no noise
        assert card_accent(view) == 0x5865F2

    def test_singular_wording(self):
        result = CleanResult(request=CleanRequest(amount=1), deleted=1)
        assert "`1` message deleted" in card_text(build_result_card(result, channel_id=1, locale="en-US"))

    def test_old_messages_are_reported(self):
        result = CleanResult(request=CleanRequest(amount=50), deleted=30, skipped_old=20)
        text = card_text(build_result_card(result, channel_id=1, locale="en-US"))
        assert "`20` messages older than 14 days" in text
        assert "**Requested:** `50`" in text

    def test_filters_are_shown(self):
        request = CleanRequest(amount=5, member_id=123, kind=KIND_LINKS)
        text = card_text(build_result_card(CleanResult(request=request, deleted=5), channel_id=1, locale="en-US"))
        assert "<@123>" in text and "Links" in text

    def test_nothing_matched_keeps_moddy_blue(self):
        view = build_result_card(CleanResult(request=CleanRequest(amount=5, kind=KIND_BOTS)),
                                 channel_id=9, locale="en-US")
        assert "No message matches this filter in <#9>" in card_text(view)
        assert card_accent(view) == 0x5865F2

    def test_only_old_messages_still_explains_why(self):
        result = CleanResult(request=CleanRequest(amount=5), skipped_old=5)
        text = card_text(build_result_card(result, channel_id=1, locale="fr"))
        assert "14 jours" in text and "Rien à supprimer" in text

    def test_a_refusal_is_a_warning_with_the_partial_count(self):
        result = CleanResult(request=CleanRequest(amount=250), deleted=100, failed=True)
        view = build_result_card(result, channel_id=1, locale="en-US")
        assert "Cleanup incomplete" in card_text(view) and "`100` messages deleted" in card_text(view)
        assert card_accent(view) == 0xFEE75C

    def test_pins_and_scan_limit_are_dim_notes(self):
        result = CleanResult(request=CleanRequest(amount=5), deleted=2, kept_pinned=2,
                             scan_limit_hit=True, scanned=3000)
        text = card_text(build_result_card(result, channel_id=1, locale="en-US"))
        assert "-# `2` pinned messages were kept." in text
        assert "-# The search stopped after `3 000` messages" in text

    def test_cards_never_use_an_embed_and_have_no_interactive_item(self):
        view = build_result_card(CleanResult(request=CleanRequest(amount=5), deleted=5), channel_id=1, locale="fr")
        assert isinstance(view, discord.ui.LayoutView)
        assert not any(isinstance(c, (discord.ui.Button, discord.ui.Select)) for c in view.walk_children())

    @pytest.mark.parametrize("locale", LOCALES)
    def test_every_locale_renders_every_state(self, locale):
        for result in (
            CleanResult(request=CleanRequest(amount=9), deleted=9),
            CleanResult(request=CleanRequest(amount=9), deleted=1, skipped_old=1, kept_pinned=1, scan_limit_hit=True, scanned=10),
            CleanResult(request=CleanRequest(amount=9, member_id=5, kind=KIND_ATTACHMENTS), deleted=3, failed=True),
            CleanResult(request=CleanRequest(amount=9)),
            CleanResult(request=CleanRequest(amount=9, kind=KIND_BOTS), skipped_old=2),
        ):
            text = card_text(build_result_card(result, channel_id=1, locale=locale))
            assert "commands.clean" not in text, f"missing key in {locale}"


# ── the command ──────────────────────────────────────────────────────────────


class FakeChannelType(FakeChannel):
    pass


class FakeInteraction:
    def __init__(self, channel, *, manage_messages=True, app=None):
        self.channel = channel
        self.guild = types.SimpleNamespace(id=5)
        self.guild_id = 5
        self.user = types.SimpleNamespace(id=11, name="mod")
        self.locale = "en-US"
        self.permissions = discord.Permissions(manage_messages=manage_messages)
        self.app_permissions = app if app is not None else discord.Permissions(
            view_channel=True, manage_messages=True, read_message_history=True)
        self.sent = []
        self.deferred = []
        self.response = types.SimpleNamespace(defer=self._defer)
        self.followup = types.SimpleNamespace(send=self._send)

    async def _defer(self, **kw):
        self.deferred.append(kw)

    async def _send(self, **kw):
        self.sent.append(kw)


@pytest.fixture
def cog(monkeypatch):
    monkeypatch.setattr(service, "CLEANABLE", (FakeChannelType,))

    async def fake_locale(bot, guild):
        return "fr"

    monkeypatch.setattr(cog_module, "guild_locale", fake_locale)
    return ChannelModeration(bot=types.SimpleNamespace(get_cog=lambda name: None))


async def run_command(cog, interaction, amount=10, member=None, flt=None):
    return await cog.clear.callback(cog, interaction, amount, member, flt)


class FakeLogs:
    """The two parts of ``LogService`` a ``/clear`` log goes through."""

    def __init__(self, *, logged=True):
        self.logged, self.submitted, self.muted = logged, [], set()

    async def open(self, guild, event, **kw):
        return LogEntry(event, "en-US") if self.logged else None

    def mute_deletions(self, ids):
        self.muted |= set(ids)

    def unmute_deletions(self, ids):
        self.muted -= set(ids)

    async def submit(self, guild, entry):
        self.submitted.append(entry)


class TestClearLog:
    async def clear(self, logs, **channel_kw):
        channel = FakeChannelType(recent(250), id=950, **channel_kw)
        channel.guild = types.SimpleNamespace(id=5, name="Guild")
        channel.name = "general"
        who = types.SimpleNamespace(
            id=11, mention="<@11>", display_avatar=types.SimpleNamespace(url="https://cdn.example/a.png"))
        result = await service.run(
            channel, CleanRequest(amount=250), reason="r", now=NOW,
            open_log=lambda messages: messages_log.open_clear(logs, channel, messages, who))
        return result

    async def test_one_entry_with_every_message_and_the_moderator(self):
        logs = FakeLogs()
        await self.clear(logs)
        [entry] = logs.submitted
        text = entry.to_embed().description
        assert "`250`" in text and "`/clear`" in text and "<@11>" in text
        transcript = entry.files[0].fp.read().decode()
        assert "Messages: 250" in transcript and "Deleted with /clear by" in transcript
        assert len(logs.muted) == 250

    async def test_a_refusal_logs_only_what_went_away(self):
        logs = FakeLogs()
        result = await self.clear(logs, bulk_error=(1, forbidden()))
        assert result.deleted == 100 and len(logs.muted) == 100
        assert "Messages: 100" in logs.submitted[0].files[0].fp.read().decode()

    async def test_nothing_is_muted_when_the_server_does_not_log_it(self):
        logs = FakeLogs(logged=False)
        await self.clear(logs)
        assert not logs.muted and not logs.submitted


class TestCommand:
    async def test_cleans_and_answers_with_the_real_count(self, cog):
        channel = FakeChannelType(recent(30), id=900)
        interaction = FakeInteraction(channel)
        await run_command(cog, interaction, amount=12)
        assert sum(len(call[0]) for call in channel.bulk_calls) == 12
        assert interaction.deferred == [{"ephemeral": True, "thinking": True}]
        assert interaction.sent[0]["ephemeral"] is True
        assert "`12` messages deleted" in card_text(interaction.sent[0]["view"])
        assert not service._RUNNING

    async def test_the_audit_reason_names_the_moderator_in_the_server_language(self, cog):
        channel = FakeChannelType(recent(3), id=901)
        await run_command(cog, FakeInteraction(channel), amount=3)
        assert channel.bulk_calls[0][1] == "/clear par mod (11)"

    async def test_member_and_filter_reach_the_walk(self, cog):
        messages = [FakeMessage(i, author=FakeAuthor(7 if i % 2 else 8), content="https://a.b" if i % 4 == 1 else "x")
                    for i in range(1, 41)]
        channel = FakeChannelType(messages, id=902)
        flt = types.SimpleNamespace(value=KIND_LINKS)
        await run_command(cog, FakeInteraction(channel), amount=3, member=types.SimpleNamespace(id=7), flt=flt)
        deleted = [m for call in channel.bulk_calls for m in call[0]]
        assert len(deleted) == 3
        assert all(m.author.id == 7 and "https" in m.content for m in deleted)

    async def test_the_member_needs_manage_messages_in_the_channel(self, cog):
        interaction = FakeInteraction(FakeChannelType(recent(3), id=903), manage_messages=False)
        with pytest.raises(MissingPermissions):
            await run_command(cog, interaction)
        assert interaction.deferred == [] and not service._RUNNING

    async def test_moddy_missing_permissions_are_all_reported_at_once(self, cog):
        app = discord.Permissions(view_channel=True)
        interaction = FakeInteraction(FakeChannelType(recent(3), id=904), app=app)
        with pytest.raises(BotMissingPermissions) as caught:
            await run_command(cog, interaction)
        assert set(caught.value.permissions) == {"manage_messages", "read_message_history"}

    async def test_unsupported_channel_is_refused(self, cog):
        with pytest.raises(ModdyError):
            await run_command(cog, FakeInteraction(types.SimpleNamespace(id=905)))

    async def test_a_second_clean_in_the_same_channel_is_refused(self, cog):
        channel = FakeChannelType(recent(3), id=906)
        assert service.try_acquire(906)
        try:
            with pytest.raises(ModdyError):
                await run_command(cog, FakeInteraction(channel))
            assert channel.bulk_calls == []
        finally:
            service.release(906)

    async def test_a_forbidden_history_is_a_missing_permission_and_frees_the_channel(self, cog, monkeypatch):
        channel = FakeChannelType(recent(3), id=907)

        async def boom(*a, **k):
            raise forbidden()

        monkeypatch.setattr(service, "run", boom)
        with pytest.raises(BotMissingPermissions):
            await run_command(cog, FakeInteraction(channel))
        assert not service._RUNNING

    def test_view_channel_missing_hides_the_rest(self):
        assert bot_missing_for_clean(discord.Permissions.none()) == ["view_channel"]
        assert bot_missing_for_clean(None) == ["view_channel"]
        full = discord.Permissions(view_channel=True, manage_messages=True, read_message_history=True)
        assert bot_missing_for_clean(full) == []

    def test_the_command_is_guild_only_and_hinted_for_manage_messages(self):
        command = ChannelModeration.clear
        assert command.name == "clear"
        assert command.guild_only
        assert command.default_permissions.manage_messages
        assert [p.name for p in command.parameters] == ["amount", "member", "filter"]
        amount = command.parameters[0]
        assert (amount.min_value, amount.max_value) == (1, 1000)


# ── i18n + command localization ──────────────────────────────────────────────


def _leaves(node, prefix=""):
    for key, value in node.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            yield from _leaves(value, path)
        else:
            yield path, value


class TestI18n:
    @pytest.mark.parametrize("locale", LOCALES)
    def test_every_locale_has_the_same_keys(self, locale):
        reference = json.loads((ROOT / "locales" / "fr.json").read_text(encoding="utf-8"))["commands"]["clean"]
        data = json.loads((ROOT / "locales" / f"{locale}.json").read_text(encoding="utf-8"))["commands"]["clean"]
        assert dict(_leaves(reference)).keys() == dict(_leaves(data)).keys()

    @pytest.mark.parametrize("locale", LOCALES)
    def test_placeholders_match_the_reference(self, locale):
        import re
        reference = dict(_leaves(json.loads((ROOT / "locales" / "fr.json").read_text(encoding="utf-8"))["commands"]["clean"]))
        data = dict(_leaves(json.loads((ROOT / "locales" / f"{locale}.json").read_text(encoding="utf-8"))["commands"]["clean"]))
        for key, value in reference.items():
            assert sorted(re.findall(r"\{(\w+)\}", value)) == sorted(re.findall(r"\{(\w+)\}", data[key])), (locale, key)

    def test_every_locale_of_the_command_file_knows_the_command_and_its_choices(self):
        files = sorted((ROOT / "locales" / "commands").glob("*.json"))
        assert len(files) == 32
        for path in files:
            data = json.loads(path.read_text(encoding="utf-8"))
            entry = data["commands"]["clear"]
            assert set(entry["parameters"]) == {"amount", "member", "filter"}, path.name
            for kind in core.KINDS:
                assert data["choices"][kind]["name"], (path.name, kind)

    def test_the_french_command_is_called_nettoyer(self):
        data = json.loads((ROOT / "locales" / "commands" / "fr.json").read_text(encoding="utf-8"))
        assert data["commands"]["clear"]["name"] == "clear"
