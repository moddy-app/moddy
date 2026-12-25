"""/privacy: the registry, the export, the four actions and the screens.

    pip install -r requirements-dev.txt && pytest tests/test_privacy.py
"""

from __future__ import annotations

import asyncio
import io
import json
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import discord
import pytest

from actions import registry as actions_registry
from actions import runner
from actions.spec import ActionContext, Actor
from core.privacy import registry
from core.privacy.deadline import one_month_after
from core.privacy.export import build_archive, jsonable, own_messages
from services import privacy_actions
from utils import global_sanctions, privacy_views
from utils.i18n import t

ROOT = Path(__file__).resolve().parent.parent
LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")
ME, OTHER = 2 ** 60 + 7, 2 ** 60 + 8


@pytest.fixture(autouse=True)
def _loaded():
    actions_registry.load()
    privacy_actions._last_export.clear()


# --------------------------------------------------------------------------- #
# Registry
# --------------------------------------------------------------------------- #

def _tables() -> set:
    source = (ROOT / "db" / "base.py").read_text(encoding="utf-8")
    return set(re.findall(r"CREATE TABLE IF NOT EXISTS\s+([a-z_]+)", source))


def test_every_table_is_classified():
    """A new table must say whether it holds personal data (core/privacy/registry.py)."""
    known = ({s.table for s in registry.SOURCES} | set(registry.SPECIAL)
             | set(registry.NOT_ABOUT_A_USER))
    assert _tables() - known == set()


def test_no_table_is_both_about_a_user_and_not():
    assert not ({s.table for s in registry.SOURCES} | set(registry.SPECIAL)) & set(
        registry.NOT_ABOUT_A_USER)


def test_sources_and_erasures_agree():
    assert set(registry.ERASURES) == set(registry.CATEGORIES)
    assert len({s.key for s in registry.SOURCES}) == len(registry.SOURCES)
    for source in registry.SOURCES:
        assert (source.fate == registry.ERASE) == (source.category is not None), source.key
        if source.category:
            assert source.category in registry.CATEGORIES
    # Discord: ten options at most in a checkbox group.
    assert len(registry.CATEGORIES) <= 10


def test_every_statement_is_limited_to_the_requester():
    for statement in [s for group in registry.ERASURES.values() for s in group]:
        assert "WHERE" in statement and registry.ME in statement.split("WHERE", 1)[1]
    for source in registry.SOURCES:
        assert registry.ME in source.where, source.key


def test_withheld_columns_never_reach_the_export():
    columns = {c for s in registry.SOURCES for c in s.columns}
    for secret in ("score", "reasons", "signals"):
        assert not any(secret in s.columns for s in registry.SOURCES
                       if s.table.startswith("altguard"))
    assert not columns & {"decided_by", "claimed_by", "resolved_by", "issuer_id", "reviewed_by"}


# --------------------------------------------------------------------------- #
# Export file
# --------------------------------------------------------------------------- #

def test_ids_are_written_as_text():
    assert jsonable(ME) == str(ME)
    assert jsonable({"n": 12, "on": True, "b": b"\x00"}) == {"n": 12, "on": True, "b": "AA=="}


def test_only_own_messages_leave_a_transcript():
    body = {"messages": [{"a": ME, "c": "mine", "i": 1, "t": 1}, {"a": OTHER, "c": "theirs"}],
            "staff_thread": {"messages": [{"a": ME, "c": "staff side"}]}}
    assert [m["content"] for m in own_messages(body, ME)] == ["mine", "staff side"]


def test_archive_holds_the_data_and_its_explanation():
    raw = build_archive({"reminders": [{"id": 1, "message": "é"}]}, user_id=ME, readme="read me",
                        generated_at=datetime.now(timezone.utc), truncated=["errors"],
                        extra={"message_history_refused": True})
    archive = zipfile.ZipFile(io.BytesIO(raw))
    assert archive.read("README.txt") == b"read me"
    document = json.loads(archive.read("data.json"))
    assert document["user_id"] == str(ME)
    assert document["incomplete_lists"] == ["errors"]
    assert document["message_history_refused"] is True
    assert document["data"]["reminders"][0]["message"] == "é"


@pytest.mark.parametrize("start, end", [
    ((2026, 1, 31), (2026, 2, 28)), ((2026, 12, 25), (2027, 1, 25)), ((2026, 3, 1), (2026, 4, 1))])
def test_the_deadline_is_one_calendar_month(start, end):
    assert one_month_after(datetime(*start)).date() == datetime(*end).date()


# --------------------------------------------------------------------------- #
# Actions
# --------------------------------------------------------------------------- #

class FakePrivacyRepo:
    def __init__(self):
        self.erased, self.broken, self.recent = [], set(), False
        self.cards = [(1, 2)]
        self.collected = []

    async def collect(self, user_id):
        if "collect" in self.broken:
            raise RuntimeError("database down")
        self.collected.append(user_id)
        return {"reminders": [{"id": 1, "message": "hello"}]}, []

    async def erase(self, user_id, category):
        if category in self.broken:
            raise RuntimeError("database down")
        self.erased.append((user_id, category))
        return 1

    async def support_cards(self, user_id):
        return self.cards

    async def erased_since(self, user_id, categories, hours):
        return self.recent


class FakeVault:
    enabled = True

    def __init__(self):
        self.calls, self.refused = [], set()

    def refuses(self, user_id):
        return user_id in self.refused

    async def erase(self, *, user_id, source, requested_by, block=False):
        self.calls.append((user_id, block))
        if block:
            self.refused.add(user_id)

    async def unblock(self, *, user_id):
        self.refused.discard(user_id)


class FakeSupport:
    def __init__(self, *, limited=False, works=True):
        self.limited, self.works, self.opened = limited, works, []

    async def is_rate_limited(self, user_id, kind):
        return self.limited

    async def open_request(self, **kwargs):
        self.opened.append(kwargs)
        return {"id": "ref-1"} if self.works else None


class FakeChannel:
    def __init__(self):
        self.deleted = []

    def get_partial_message(self, message_id):
        async def delete():
            self.deleted.append(message_id)
        return SimpleNamespace(delete=delete)


class Runs:
    """``bot.db.actions``: keeps what the audit receives."""

    def __init__(self):
        self.rows = []

    async def insert_run(self, **row):
        self.rows.append(row)
        return len(self.rows)


def make_bot(**overrides):
    channel = FakeChannel()
    values = dict(db=SimpleNamespace(privacy=FakePrivacyRepo(), actions=Runs()),
                  message_vault=FakeVault(), support_requests=FakeSupport(), module_manager=None,
                  channel=channel, get_channel=lambda _id: channel)
    values.update(overrides)
    return SimpleNamespace(**values)


def ctx(bot, surface="button", **extras):
    user = SimpleNamespace(id=ME, mention=f"<@{ME}>")
    return ActionContext(bot=bot, guild=None, channel=None,
                         actor=Actor(surface=surface, member=user, user_id=ME), locale="fr",
                         extras={"locale": "fr", **extras})


@pytest.mark.parametrize("action_id", ["privacy.export", "privacy.erase", "privacy.history",
                                       "privacy.request"])
def test_only_a_human_exercises_a_right(action_id):
    spec = actions_registry.get(action_id)
    assert spec.surfaces == {"human"} and not spec.guild_only
    assert "user_id" not in (spec.params.model_fields if hasattr(spec.params, "model_fields")
                             else {})


async def test_a_shade_cannot_erase_anything():
    bot = make_bot()
    result = await runner.run("privacy.erase", ctx(bot, surface="shade"),
                              {"categories": ["reminders"]})
    assert result.status == "refused" and bot.db.privacy.erased == []


async def test_export_gives_the_file_then_waits():
    bot = make_bot()
    result = await runner.run("privacy.export", ctx(bot), {})
    assert result.ok and bot.db.privacy.collected == [ME]
    readme = zipfile.ZipFile(io.BytesIO(result.native)).read("README.txt").decode()
    assert str(ME) in readme and "{" not in readme
    again = await runner.run("privacy.export", ctx(bot), {})
    assert again.reason == "privacy.errors.export_cooldown"


async def test_a_failed_export_can_be_asked_again_at_once():
    bot = make_bot()
    bot.db.privacy.broken.add("collect")
    assert (await runner.run("privacy.export", ctx(bot), {})).status == "failed"
    bot.db.privacy.broken.clear()
    assert (await runner.run("privacy.export", ctx(bot), {})).ok


async def test_an_export_too_large_is_said():
    result = await runner.run("privacy.export", ctx(make_bot(), file_limit=10), {})
    assert result.reason == "privacy.errors.export_too_large" and result.native is None


async def test_erase_only_what_was_picked():
    bot = make_bot()
    result = await runner.run("privacy.erase", ctx(bot),
                              {"categories": ["technical", "reminders"]})
    assert result.ok
    assert bot.db.privacy.erased == [(ME, "reminders"), (ME, "technical")]
    assert bot.message_vault.calls == [] and bot.channel.deleted == []


async def test_erasing_messages_also_erases_the_vault_and_support_its_cards():
    bot = make_bot()
    assert (await runner.run("privacy.erase", ctx(bot),
                             {"categories": ["messages", "support"]})).ok
    assert bot.message_vault.calls == [(ME, False)]
    assert bot.channel.deleted == [2]


async def test_a_partial_failure_is_reported_not_hidden():
    bot = make_bot()
    bot.db.privacy.broken.add("reminders")
    result = await runner.run("privacy.erase", ctx(bot),
                              {"categories": ["reminders", "technical"]})
    assert result.data == {"erased": ["technical"], "failed": ["reminders"]}
    assert result.done == {"erased": ["technical"]}


async def test_nothing_erased_is_a_failure():
    bot = make_bot()
    bot.db.privacy.broken.add("reminders")
    result = await runner.run("privacy.erase", ctx(bot), {"categories": ["reminders"]})
    assert result.status == "failed" and result.reason == "privacy.errors.erase_failed"


async def test_the_daily_gift_cannot_be_farmed():
    bot = make_bot()
    bot.db.privacy.recent = True
    result = await runner.run("privacy.erase", ctx(bot),
                              {"categories": ["activity", "reminders"]})
    assert result.reason == "privacy.errors.activity_cooldown" and bot.db.privacy.erased == []


@pytest.mark.parametrize("params", [{"categories": []}, {"categories": ["cases"]}, {},
                                    {"categories": ["reminders"], "user_id": OTHER}])
async def test_bad_parameters_erase_nothing(params):
    bot = make_bot()
    assert not (await runner.run("privacy.erase", ctx(bot), params)).ok
    assert bot.db.privacy.erased == []


async def test_erased_preferences_leave_the_cache():
    from utils import user_preferences

    user_preferences._cache[ME] = {"theme": "light"}
    assert (await runner.run("privacy.erase", ctx(make_bot()),
                             {"categories": ["preferences"]})).ok
    assert ME not in user_preferences._cache


async def test_history_refused_then_allowed():
    bot = make_bot()
    assert (await runner.run("privacy.history", ctx(bot), {"keep": False})).ok
    assert bot.message_vault.calls == [(ME, True)]
    assert privacy_views.history_state(bot, ME) is False
    assert (await runner.run("privacy.history", ctx(bot), {"keep": True})).ok
    assert privacy_views.history_state(bot, ME) is True


async def test_history_without_a_vault():
    bot = make_bot(message_vault=None)
    assert privacy_views.history_state(bot, ME) is None
    result = await runner.run("privacy.history", ctx(bot), {"keep": False})
    assert result.reason == "privacy.errors.history_unavailable"


async def test_a_request_reaches_the_team_with_its_deadline():
    bot = make_bot()
    result = await runner.run("privacy.request", ctx(bot),
                              {"right": "automated", "message": "very private words"})
    assert result.ok and result.native == {"id": "ref-1"}
    sent = bot.support_requests.opened[0]
    assert sent["kind"] == "privacy" and sent["user"].id == ME
    assert sent["body"] == "very private words"
    assert sent["details"]["deadline"] == one_month_after(
        datetime.now(timezone.utc)).date().isoformat()
    # The audit keeps the proof, never the words (it is written just after).
    await asyncio.sleep(0)
    assert bot.db.actions.rows and "very private words" not in repr(bot.db.actions.rows)


@pytest.mark.parametrize("support, reason", [
    (FakeSupport(limited=True), "request_cooldown"), (FakeSupport(works=False), "request_failed"),
    (None, "request_failed")])
async def test_a_request_that_did_not_go_says_so(support, reason):
    result = await runner.run("privacy.request", ctx(make_bot(support_requests=support)),
                              {"right": "other", "message": "hello"})
    assert result.reason == f"privacy.errors.{reason}"


# --------------------------------------------------------------------------- #
# Screens
# --------------------------------------------------------------------------- #

def _ids(view):
    return {c.custom_id for c in view.walk_children() if getattr(c, "custom_id", None)}


def _text(payload) -> int:
    """Characters of every text display: Discord refuses more than 4000 in a message."""
    if isinstance(payload, dict):
        own = len(payload.get("content") or "") if payload.get("type") == 10 else 0
        return own + sum(_text(v) for v in payload.values())
    if isinstance(payload, list):
        return sum(_text(v) for v in payload)
    return 0


def _count(payload) -> int:
    if isinstance(payload, dict):
        return ("type" in payload) + sum(_count(v) for v in payload.values())
    return sum(_count(v) for v in payload) if isinstance(payload, list) else 0


@pytest.mark.parametrize("locale", LOCALES)
@pytest.mark.parametrize("history", [True, False, None])
def test_the_panel_fits_and_stays_usable(locale, history):
    view = privacy_views.PrivacyView(locale, history=history)
    payload = view.to_components()
    assert _text(payload) <= 4000 and _count(payload) <= 40
    assert view.timeout is None
    ids = _ids(view)
    assert ("moddy:privacy:panel:history_stop" in ids) == (history is True)
    assert ("moddy:privacy:panel:history_resume" in ids) == (history is False)
    for custom_id in ids:
        # Suspended or not, a person keeps their rights.
        assert custom_id.startswith(global_sanctions.SUSPENDED_ALLOWED_CUSTOM_IDS)
    assert "privacy" in global_sanctions.SUSPENDED_ALLOWED_COMMANDS


@pytest.mark.parametrize("modal", [privacy_views.EraseModal, privacy_views.RequestModal])
@pytest.mark.parametrize("locale", LOCALES)
def test_forms_are_valid_and_never_shared(modal, locale):
    first, second = modal(locale), modal(locale)
    assert first.custom_id != second.custom_id
    assert first.custom_id.startswith("moddy:privacy:") and len(first.custom_id) <= 100
    assert first.to_dict()["components"]


def _leaves(node, prefix):
    for key, value in node.items():
        if isinstance(value, dict):
            yield from _leaves(value, f"{prefix}.{key}")
        else:
            yield f"{prefix}.{key}", value


@pytest.mark.parametrize("locale", LOCALES)
def test_texts_exist_and_are_never_cut(locale):
    data = json.loads((ROOT / "locales" / f"{locale}.json").read_text(encoding="utf-8"))
    reference = json.loads((ROOT / "locales" / "en-US.json").read_text(encoding="utf-8"))
    texts, expected = (dict(_leaves(d["privacy"], "privacy")) for d in (data, reference))
    assert set(texts) == set(expected)
    for key, value in texts.items():
        assert value.strip(), key
        assert set(re.findall(r"{\w+}", value)) == set(re.findall(r"{\w+}", expected[key])), key
    for category in registry.CATEGORIES:
        assert len(texts[f"privacy.categories.{category}.label"]) <= 100
        assert len(texts[f"privacy.categories.{category}.description"]) <= 100
    for right in registry.REQUEST_RIGHTS:
        assert len(texts[f"privacy.request.rights.{right}"]) <= 100
        assert len(texts[f"privacy.request.hints.{right}"]) <= 100
    for key in ("erase.title", "request.title", "erase.categories_label", "erase.confirm_label",
                "request.right_label", "request.message_label"):
        assert len(texts[f"privacy.{key}"]) <= 45, key
    assert len(texts["privacy.request.message_description"]) <= 100
    for verb in ("export", "erase", "history", "request"):
        assert t(f"actions.privacy.{verb}.description", locale=locale) in str(data)


def _interaction(bot):
    sent, edits = [], []

    async def send(**kwargs):
        sent.append(kwargs)

    async def edit(**kwargs):
        edits.append(kwargs)

    async def defer(**kwargs):
        pass
    return SimpleNamespace(
        client=bot, user=SimpleNamespace(id=ME, mention=f"<@{ME}>"), guild=None, channel=None,
        locale=discord.Locale.french, filesize_limit=10 ** 7,
        type=discord.InteractionType.component, followup=SimpleNamespace(send=send),
        response=SimpleNamespace(defer=defer), edit_original_response=edit, sent=sent, edits=edits)


async def test_the_file_is_only_sent_privately():
    interaction = _interaction(make_bot())
    await privacy_views.PrivacyView().on_export(interaction)
    answer = interaction.sent[0]
    assert answer["ephemeral"] is True and answer["file"].filename == privacy_views.FILE_NAME


async def test_history_button_refreshes_the_panel():
    interaction = _interaction(make_bot())
    await privacy_views.PrivacyView().on_history_stop(interaction)
    assert "moddy:privacy:panel:history_resume" in _ids(interaction.edits[0]["view"])


async def test_without_the_confirmation_nothing_is_erased():
    bot = make_bot()
    interaction = _interaction(bot)
    modal = privacy_views.EraseModal("fr")
    modal.categories.component._values = ["reminders"]
    await modal.on_submit(interaction)
    assert bot.db.privacy.erased == []
    modal.confirm.component._values = ["yes"]
    await modal.on_submit(interaction)
    assert bot.db.privacy.erased == [(ME, "reminders")]
