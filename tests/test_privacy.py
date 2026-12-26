"""/privacy: the registry, the export, the two actions, the retries and the screens.

    pip install -r requirements-dev.txt && pytest tests/test_privacy.py
"""

from __future__ import annotations

import asyncio
import hashlib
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
from core.privacy import report
from core.privacy.export import build_archive, jsonable, own_messages, removed
from services import altguard_reset, backend_privacy_client, privacy_actions
from services.altguard_client import AltGuardClient, AltGuardError
from utils import global_sanctions, privacy_staff_views, privacy_views
from utils.i18n import t

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime.now(timezone.utc)
ME, OTHER = 2 ** 60 + 7, 2 ** 60 + 8


@pytest.fixture(autouse=True)
def _loaded():
    actions_registry.load()
    privacy_actions._last_export.clear()
    privacy_actions._erasing.clear()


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


def test_every_erasable_table_is_erased():
    sql = " ".join(s for group in registry.ERASURES.values() for s in group)
    for source in registry.SOURCES:
        if source.fate == registry.ERASE and source.table not in (
                "support_request_messages", "answers", "notification_deliveries"):  # deleted in cascade
            assert re.search(rf"(DELETE FROM|UPDATE) {source.table}\b", sql), source.table


def test_every_statement_is_limited_to_the_requester():
    for statement in [s for group in registry.ERASURES.values() for s in group]:
        assert "WHERE" in statement and registry.ME in statement.split("WHERE", 1)[1]
    assert set(registry.ERASURES) == {c for c, s in registry.CATEGORIES.items() if "moddy" in s}
    assert set(registry.BACKEND_PARTS) == {
        c for c, s in registry.CATEGORIES.items() if "dashboard" in s}
    assert {s for c in registry.CATEGORIES.values() for s in c} == set(privacy_actions.ERASERS)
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
    raw = build_archive({"moddy": {"reminders": [{"id": 1, "message": "é"}]},
                         "altguard": {"email": "me"}}, user_id=ME, page="<p>read me</p>",
                        generated_at=datetime.now(timezone.utc), truncated=["errors"],
                        missing=["dashboard"])
    archive = zipfile.ZipFile(io.BytesIO(raw))
    assert archive.read("moddy-data.html") == b"<p>read me</p>"
    document = json.loads(archive.read("data.json"))
    assert document["user_id"] == str(ME)
    assert document["incomplete_lists"] == ["errors"]
    assert document["missing_services"] == ["dashboard"]
    assert document["moddy"]["reminders"][0]["message"] == "é"
    assert document["altguard"] == {"email": "me"}


# --------------------------------------------------------------------------- #
# The page to read (core/privacy/report.py)
# --------------------------------------------------------------------------- #

LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")


def _page(services, locale="fr", servers=None, **kwargs):
    return report.build_page(services, words=t("privacy.report", locale=locale),
                             servers=servers or {}, title="T", intro=[], notes=[], **kwargs)


@pytest.mark.parametrize("locale", LOCALES)
def test_every_list_and_column_has_a_name(locale):
    words = t("privacy.report", locale=locale)
    shown = {name for names in report.SECTIONS.values() for name in names}
    stored = {source.key for source in registry.SOURCES} | {"ticket_messages"}
    assert stored <= shown
    assert shown <= set(words["lists"]) and set(words["sections"]) == {*report.SECTIONS, "other"}
    columns = {c for source in registry.SOURCES for c in source.columns} - report.HIDDEN
    assert columns - {"content_hash"} <= set(words["fields"])
    assert len(words["months"].split()) == 12
    english = t("privacy.report", locale="en-US")
    for part in ("lists", "fields", "values", "sections"):
        assert set(words[part]) == set(english[part])


def test_the_page_reads_like_a_page():
    page = _page({"moddy": {
        "levels": [{"guild_id": 42, "xp": 10, "present": True, "last_activity_at": NOW},
                   {"guild_id": 43, "xp": 20, "present": False, "last_activity_at": NOW}],
        "reminders": [{"id": 77123, "message": "Acheter **du pain**", "remind_at":
                       datetime(2026, 3, 4, 8, 5, tzinfo=timezone.utc)}],
        "cases": [{"id": "c1", "reference": "AB12", "status": "open"}],
        "case_sanctions": [{"case_id": "c1", "action": "ban", "status": "active"}],
        "notifications": [{"title": "Rappel", "body": "Salut {name}",
                           "variables": {"name": "Jo"}}],
        "tickets": []}}, servers={"42": "Les Copains"})
    assert "Les Copains" in page and "Serveur 43" in page
    assert "Acheter <b>du pain</b>" in page and "4 mars 2026, 08:05" in page
    assert "Bannissement" in page and "Salut Jo" in page
    assert "77123" not in page  # ids stay in data.json
    assert "Tickets" not in page  # nothing in it: not shown
    assert page.count("Sanctions</div>") == 1  # under its case, not a second time


def test_a_conversation_is_a_conversation():
    page = _page({"dashboard": {
        "ai_conversations": [{"id": 1, "title": "Aide"}],
        "ai_messages": [{"conversation_id": 1, "role": "user", "content": "Bonjour"},
                        {"conversation_id": 1, "role": "assistant",
                         "content": [{"type": "text", "text": "Salut"}]}]}})
    assert page.index("Bonjour") < page.index("Salut")
    assert 'class="say me"' in page and "Brocoli" in page


def test_what_is_stored_cannot_inject_anything():
    evil = '"><script>alert(1)</script><img src=x onerror=1>'
    page = _page({"moddy": {
        "reminders": [{"message": evil}, {"message": "`" + evil + "` **" + evil + "**"}],
        "saved_messages": [{"author_username": evil, "message_url": 'https://x/"onclick=1',
                            "attachments": [{evil: evil}]}],
        "ticket_messages": [{"messages": [{"content": evil, "attachments": [evil]}]}],
        "cases": [{"id": 1, "status": evil, "scope_id": 42}],
        evil: [{evil: evil}]}, "altguard": {"email": evil}}, servers={"42": evil})
    assert "<script" not in page and "<img" not in page and '"onclick' not in page
    assert "default-src 'none'" in page


def test_a_long_list_is_cut_and_says_so():
    rows = [{"error_code": f"E{i}"} for i in range(report.ROW_LIMIT + 7)]
    page = _page({"moddy": {"errors": rows}}, truncated=["errors"])
    words = t("privacy.report", locale="fr")
    assert words["more"].format(n=7) in page and words["cut"] in page


def test_an_empty_account_and_an_orphan_detail():
    assert t("privacy.report.empty", locale="fr") in _page({"moddy": {}, "altguard": {
        "discord_user_id": ME, "exists": False, "memberships": []}})
    assert "seul" in _page({"dashboard": {
        "ai_messages": [{"conversation_id": 9, "role": "user", "content": "seul"}]}})


# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #

ALL = list(registry.CATEGORIES)


class FakePrivacyRepo:
    def __init__(self):
        self.erased, self.broken, self.recent, self.pending = [], set(), False, {}
        self.rows = {"reminders": [{"id": 1, "message": "hello"}],
                     "sanctions": [{"id": 9, "reason": "kept"}]}

    def _check(self, name):
        if name in self.broken:
            raise RuntimeError("database down")

    async def collect(self, user_id):
        self._check("collect")
        return {k: list(v) for k, v in self.rows.items()}, []

    async def erase(self, user_id, categories):
        self._check("erase")
        self.erased.append(categories)
        if "reminders" in categories:
            self.rows["reminders"] = []

    async def support_cards(self, user_id):
        return [(1, 2)]

    async def erased_since(self, user_id, category, hours):
        assert category == "activity"
        return self.recent

    async def open_erasure(self, user_id, parts, locale, staff_id=None):
        self._check("open")
        self.pending[user_id] = {
            "user_id": user_id, "reference": "ref-1", "parts": list(parts), "locale": locale,
            "attempts": 0, "done": [], "copy": None, "staff_id": staff_id, "requested_at": NOW}
        return dict(self.pending[user_id])

    async def save_erasure(self, user_id, left, done, copy):
        self._check("save")
        row = self.pending[user_id]
        row.update(parts=list(left), done=list(done), copy=copy, attempts=row["attempts"] + 1)

    async def close_erasure(self, user_id):
        del self.pending[user_id]

    async def unfinished_erasures(self, idle_minutes, limit):
        return [dict(row) for row in self.pending.values()]


class FakeVault:
    enabled = True

    def __init__(self):
        self.calls = []

    async def erase(self, *, user_id, source, requested_by):
        self.calls.append(user_id)


class FakeService:
    def __init__(self):
        self.up, self.erased, self.data = True, [], {"email": "me@x"}

    async def export_person(self, user_id):
        if not self.up:
            raise AltGuardError("unreachable", "down")
        return dict(self.data)

    async def erase_person(self, user_id, parts=None):
        if not self.up:
            raise AltGuardError("unreachable", "down")
        self.erased.append(parts or user_id)
        self.data = {}


class FakeNotifications:
    def __init__(self):
        self.open, self.sent = True, []

    async def send_dm(self, user, **kwargs):
        self.sent.append((user.id, kwargs))
        return SimpleNamespace(delivered=self.open)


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


@pytest.fixture
def backend(monkeypatch):
    service = FakeService()
    monkeypatch.setattr(privacy_actions, "backend_privacy_client", service)

    async def _gates(bot, user_id):
        service.gates = getattr(service, "gates", []) + [user_id]
    monkeypatch.setattr(altguard_reset, "reset_everywhere", _gates)
    return service


def make_bot():
    channel = FakeChannel()
    return SimpleNamespace(
        db=SimpleNamespace(privacy=FakePrivacyRepo(), actions=Runs()), altguard=FakeService(),
        message_vault=FakeVault(), module_manager=None, channel=channel,
        notifications=FakeNotifications(), get_user=lambda uid: SimpleNamespace(id=uid),
        get_channel=lambda _id: channel)


def ctx(bot, surface="button", **extras):
    user = SimpleNamespace(id=ME, mention=f"<@{ME}>")
    return ActionContext(bot=bot, guild=None, channel=None,
                         actor=Actor(surface=surface, member=user, user_id=ME), locale="fr",
                         extras={"locale": "fr", **extras})


async def run(bot, action_id, categories=None, **extras):
    params = {} if action_id == "privacy.export" else {"categories": categories or ALL}
    return await runner.run(action_id, ctx(bot, **extras), params)


# --------------------------------------------------------------------------- #
# Actions
# --------------------------------------------------------------------------- #

def _document(result):
    return json.loads(zipfile.ZipFile(io.BytesIO(result.native)).read("data.json"))


async def test_export_covers_every_service(backend):
    result = await run(make_bot(), "privacy.export")
    assert result.ok and result.data == {"missing": []}
    document = _document(result)
    assert document["moddy"]["reminders"] == [{"id": 1, "message": "hello"}]
    assert document["altguard"] == document["dashboard"] == {"email": "me@x"}


async def test_a_silent_service_is_named_not_hidden(backend):
    bot = make_bot()
    bot.altguard.up = False
    result = await run(bot, "privacy.export")
    assert result.ok and result.data == {"missing": ["altguard"]}
    assert _document(result)["missing_services"] == ["altguard"]
    assert "altguard" not in _document(result)


async def test_export_limits(backend):
    bot = make_bot()
    assert (await run(bot, "privacy.export", file_limit=10)).reason == \
        "privacy.errors.export_too_large"
    assert (await run(bot, "privacy.export")).reason == "privacy.errors.export_cooldown"


async def test_a_failed_export_can_be_retried_at_once(backend):
    bot = make_bot()
    bot.db.privacy.broken = {"collect"}
    assert (await run(bot, "privacy.export")).status == "failed"
    bot.db.privacy.broken = set()
    assert (await run(bot, "privacy.export")).ok


def _copy(receipt):
    return json.loads(zipfile.ZipFile(io.BytesIO(receipt.copy)).read("data.json"))


async def test_erasing_everything_reaches_every_service(backend):
    bot = make_bot()
    result = await run(bot, "privacy.erase")
    assert result.ok and result.data == {"pending": []}
    assert set(result.done["erased"]) == set(ALL)
    assert set(bot.db.privacy.erased[0]) == set(registry.ERASURES)
    assert bot.message_vault.calls == bot.altguard.erased == backend.gates == [ME]
    assert sorted(backend.erased[0]) == ["ai", "lineup", "linked_roles", "sessions"]
    assert bot.channel.deleted == [2] and bot.db.privacy.pending == {}


async def test_only_what_was_chosen_is_erased(backend):
    bot = make_bot()
    assert (await run(bot, "privacy.erase", ["reminders", "brocoli"])).ok
    assert bot.db.privacy.erased == [["reminders"]] and backend.erased == [["ai"]]
    assert bot.altguard.erased == bot.message_vault.calls == bot.channel.deleted == []
    assert not hasattr(backend, "gates")
    assert (await run(bot, "privacy.erase", ["nonsense"])).status != "ok"


async def test_the_receipt_proves_what_was_erased(backend):
    bot = make_bot()
    receipt = (await run(bot, "privacy.erase")).native
    (user_id, sent), = bot.notifications.sent
    assert user_id == ME and receipt.delivered
    assert [f.filename for f in sent["files"]] == [
        privacy_views.CERTIFICATE_NAME, privacy_views.COPY_NAME]
    copy = _copy(receipt)
    assert copy["moddy"] == {"reminders": [{"id": 1, "message": "hello"}]}  # no sanction
    assert copy["altguard"] == {"email": "me@x"}
    text = receipt.certificate.decode("utf-8-sig")
    for expected in ("ref-1", str(ME), NOW.strftime("%Y-%m-%d"), "Rappels (1)", "CNIL", "17.3.e",
                     hashlib.sha256(receipt.copy).hexdigest(), "clés de déchiffrement"):
        assert expected in text, expected
    assert "{" not in text and "privacy." not in text
    # The stored notification holds the reference, never the data.
    stored = str(sent["variables"]) + str(sent["content"])
    assert "ref-1" in stored and "hello" not in stored


async def test_one_message_once_everything_is_erased(backend):
    bot = make_bot()
    bot.altguard.up = backend.up = False
    result = await run(bot, "privacy.erase")
    assert set(result.data["pending"]) == {"altguard", "brocoli", "lineup", "dashboard"}
    assert result.native.waiting and bot.notifications.sent == []

    bot.altguard.up = True
    await privacy_actions.retry_erasures(bot)
    assert "altguard" not in bot.db.privacy.pending[ME]["parts"]
    assert bot.notifications.sent == []
    backend.up = True
    await privacy_actions.retry_erasures(bot)

    # What was erased at each attempt is in the one certificate and the one copy.
    (user_id, sent), = bot.notifications.sent
    certificate, copy = (f.fp.read() for f in sent["files"])
    text = certificate.decode("utf-8-sig")
    for category in ALL:
        assert "- " + t(f"privacy.categories.{category}.label", locale="fr") in text
    assert "PAS ENCORE" not in text
    document = json.loads(zipfile.ZipFile(io.BytesIO(copy)).read("data.json"))
    assert document["moddy"]["reminders"] and document["altguard"] and document["dashboard"]
    assert bot.db.privacy.pending == {}  # Moddy's copy is gone
    # What was already erased is not erased again: they may have new data since.
    assert bot.message_vault.calls == [ME] and len(backend.erased) == 1


async def test_closed_dms_at_the_end_do_not_lose_the_copy(backend):
    bot = make_bot()
    backend.up = False
    await run(bot, "privacy.erase", ["reminders", "brocoli"])
    backend.up, bot.notifications.open = True, False
    await privacy_actions.retry_erasures(bot)
    row = bot.db.privacy.pending[ME]
    assert row["parts"] == [] and row["copy"]
    bot.notifications.open = True
    await privacy_actions.retry_erasures(bot)
    assert len(bot.notifications.sent[-1][1]["files"]) == 2 and bot.db.privacy.pending == {}

    # Kept for a week, not for ever.
    backend.up, backend.data = False, {"email": "me@x"}
    await run(bot, "privacy.erase", ["brocoli"])
    bot.db.privacy.pending[ME]["requested_at"] = datetime(2020, 1, 1, tzinfo=timezone.utc)
    backend.up, bot.notifications.open = True, False
    await privacy_actions.retry_erasures(bot)
    assert bot.db.privacy.pending == {}


async def test_a_copy_that_cannot_be_kept_goes_out_at_once(backend):
    bot = make_bot()
    backend.up, bot.db.privacy.broken = False, {"save"}
    receipt = (await run(bot, "privacy.erase", ["reminders", "brocoli"])).native
    assert not receipt.waiting and _copy(receipt)["moddy"]["reminders"]
    assert "PAS ENCORE SUPPRIMÉ" in receipt.certificate.decode("utf-8-sig")
    assert ME in bot.db.privacy.pending  # still finished later


async def test_a_broken_database_does_not_stop_the_other_services(backend):
    bot = make_bot()
    bot.db.privacy.broken = {"erase"}
    result = await run(bot, "privacy.erase")
    assert "reminders" in result.data["pending"] and "brocoli" in result.done["erased"]
    assert bot.altguard.erased == [ME]


async def test_nothing_is_erased_unless_it_is_written_down_first(backend):
    for broken in ("open", "collect"):
        bot = make_bot()
        bot.db.privacy.broken = {broken}
        assert (await run(bot, "privacy.erase")).status == "failed"
        assert bot.altguard.erased == backend.erased == bot.message_vault.calls == []


async def test_a_copy_too_large_erases_nothing(backend, monkeypatch):
    monkeypatch.setattr(privacy_actions, "DM_FILE_LIMIT", 200_010)
    bot = make_bot()
    assert (await run(bot, "privacy.erase")).reason == "privacy.errors.export_too_large"
    assert bot.db.privacy.erased == []


async def test_activity_once_a_day_and_one_erasure_at_a_time(backend):
    # Otherwise erasing the balance would give the daily gift again and again.
    bot = make_bot()
    first, second = await asyncio.gather(run(bot, "privacy.erase"), run(bot, "privacy.erase"))
    assert {first.status, second.status} == {"ok", "refused"}
    bot.db.privacy.recent = True
    assert (await run(bot, "privacy.erase")).reason == "privacy.errors.activity_cooldown"
    assert (await run(bot, "privacy.erase", ["reminders"])).ok


def test_removed_compares_two_readings():
    before = {"a": [{"id": 1}, {"id": 2}], "b": [{"id": 3}], "email": "x", "id": 5}
    assert removed(before, {"a": [{"id": 2}], "b": [{"id": 3}], "email": None, "id": 5}) == {
        "a": [{"id": 1}], "email": "x"}


async def test_a_shade_can_never_touch_someones_data(backend):
    bot = make_bot()
    for action_id in ("privacy.export", "privacy.erase"):
        params = {"categories": ALL} if action_id == "privacy.erase" else {}
        result = await runner.run(action_id, ctx(bot, surface="shade"), params)
        assert result.status == "refused"
    assert bot.db.privacy.erased == []


async def test_the_audit_never_holds_the_data(backend):
    bot = make_bot()
    await run(bot, "privacy.export")
    await asyncio.sleep(0)
    assert bot.db.actions.rows and "hello" not in str(bot.db.actions.rows)


# --------------------------------------------------------------------------- #
# Clients
# --------------------------------------------------------------------------- #

async def test_altguard_routes(monkeypatch):
    client, calls, answer = AltGuardClient(SimpleNamespace()), [], {"erased": True}

    async def post(path, payload):
        calls.append((path, payload))
        return {"data": {"a": 1}} if path.endswith("export") else answer
    monkeypatch.setattr(client, "_post", post)
    assert await client.export_person(ME) == {"a": 1}
    await client.erase_person(ME)
    assert calls == [(f"/altguard/privacy/{op}", {"discord_user_id": str(ME)})
                     for op in ("export", "erase")]
    answer["erased"] = False
    with pytest.raises(AltGuardError):
        await client.erase_person(ME)


async def test_backend_requests_are_signed_and_checked(monkeypatch):
    from aiohttp import web
    from services.stripe_admin_client import sign_event

    seen, answer = [], {"status": 200, "body": {"erased": True, "failed": []}}

    async def handle(request):
        seen.append((request.path, await request.json()))
        return web.json_response(answer["body"], status=answer["status"])
    app = web.Application()
    app.router.add_post("/internal/privacy/{op}", handle)
    server = web.AppRunner(app)
    await server.setup()
    site = web.TCPSite(server, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    monkeypatch.setattr(backend_privacy_client.config, "BROCOLI_API_URL",
                        f"http://127.0.0.1:{port}/")
    monkeypatch.setattr(backend_privacy_client.config, "TASK_STREAM_SECRET", "s3cret")
    try:
        await backend_privacy_client.erase_person(ME, ["ai"])
        path, body = seen[0]
        assert path == "/internal/privacy/erase"
        assert body["type"] == "privacy_request" and body["action"] == "erase"
        assert body["discord_id"] == str(ME) and body["signature"] and body["request_id"]
        assert body["parts"] == ["ai"]
        for status, reply in ((200, {"erased": False, "failed": ["sessions"]}), (503, {})):
            answer.update(status=status, body=reply)
            with pytest.raises(backend_privacy_client.BackendPrivacyError):
                await backend_privacy_client.erase_person(ME, ["ai"])
        assert len({b["request_id"] for _, b in seen}) == 3
        monkeypatch.setattr(backend_privacy_client.config, "TASK_STREAM_SECRET", "")
        with pytest.raises(backend_privacy_client.BackendPrivacyError):
            await backend_privacy_client.erase_person(ME, ["ai"])
        assert len(seen) == 3
    finally:
        await server.cleanup()


# --------------------------------------------------------------------------- #
# Screens and texts
# --------------------------------------------------------------------------- #

def _ids(view):
    return {c.custom_id for c in view.walk_children() if getattr(c, "custom_id", None)}


@pytest.mark.parametrize("locale", LOCALES)
@pytest.mark.parametrize("screen", [
    privacy_views.PrivacyView, privacy_views.EraseChoiceView, privacy_views.EraseConfirmView,
    privacy_views.ReceiptView])
def test_screens_survive_a_restart_and_a_suspension(screen, locale):
    view = screen(locale)
    assert view.timeout is None and _ids(view)
    for custom_id in _ids(view):
        assert custom_id.startswith(global_sanctions.SUSPENDED_ALLOWED_CUSTOM_IDS)
    assert "privacy" in global_sanctions.SUSPENDED_ALLOWED_COMMANDS
    assert "privacy." not in str(view.to_components())  # no missing translation


def _leaves(node, prefix):
    for key, value in node.items():
        if isinstance(value, dict):
            yield from _leaves(value, f"{prefix}.{key}")
        elif isinstance(value, list):
            yield from ((f"{prefix}.{key}.{i}", text) for i, text in enumerate(value))
        else:
            yield f"{prefix}.{key}", value


@pytest.mark.parametrize("locale", LOCALES)
def test_texts_exist_with_the_same_variables(locale):
    data = json.loads((ROOT / "locales" / f"{locale}.json").read_text(encoding="utf-8"))
    reference = json.loads((ROOT / "locales" / "en-US.json").read_text(encoding="utf-8"))
    texts, expected = (dict(_leaves(d["privacy"], "privacy")) for d in (data, reference))
    assert set(texts) == set(expected)
    for key, value in texts.items():
        assert value.strip(), key
        assert set(re.findall(r"{\w+}", value)) == set(re.findall(r"{\w+}", expected[key])), key
    for verb in ("export", "erase"):
        assert data["actions"]["privacy"][verb]["description"]


def _interaction(bot):
    sent, edits = [], []

    async def send(**kwargs):
        sent.append(kwargs)

    async def edit(**kwargs):
        edits.append(kwargs["view"])

    async def defer(**kwargs):
        pass
    return SimpleNamespace(
        client=bot, user=SimpleNamespace(id=ME, mention=f"<@{ME}>"), guild=None, channel=None,
        locale=discord.Locale.french, filesize_limit=10 ** 7,
        type=discord.InteractionType.component, followup=SimpleNamespace(send=send),
        response=SimpleNamespace(defer=defer, edit_message=edit), edit_original_response=edit,
        sent=sent, edits=edits)


async def test_the_file_is_only_sent_privately(backend):
    interaction = _interaction(make_bot())
    await privacy_views.PrivacyView().on_export(interaction)
    answer = interaction.sent[0]
    assert answer["ephemeral"] is True and answer["file"].filename == privacy_views.FILE_NAME


async def test_choice_then_confirmation(backend):
    bot = make_bot()
    interaction = _interaction(bot)
    await privacy_views.PrivacyView().on_erase(interaction)
    assert isinstance(interaction.edits[-1], privacy_views.EraseChoiceView)
    interaction.data = {"values": ["lineup", "reminders"]}
    await privacy_views.EraseChoiceView().on_select(interaction)
    text = str(interaction.edits[-1].to_components())
    assert "Rappels" in text and "Lineup" in text and "Brocoli" not in text
    await privacy_views.EraseConfirmView().on_cancel(interaction)
    assert isinstance(interaction.edits[-1], privacy_views.PrivacyView)
    assert bot.db.privacy.erased == []


@pytest.mark.parametrize("chosen", [ALL, ALL[:-1], ["reminders"], ["technical", "altguard"]])
async def test_the_button_remembers_the_choice_after_a_restart(chosen):
    item = privacy_views.EraseButton(chosen)
    assert len(item.custom_id) <= 100
    match = privacy_views.EraseButton.__discord_ui_compiled_template__.fullmatch(item.custom_id)
    again = await privacy_views.EraseButton.from_custom_id(None, None, match)
    assert set(again.categories) == set(chosen)


async def test_confirming_shows_the_loading_then_the_truth(backend):
    bot = make_bot()
    backend.up = False
    interaction = _interaction(bot)
    await privacy_views.EraseButton(["reminders", "lineup"]).callback(interaction)
    loading, result = interaction.edits
    assert not _ids(loading) and interaction.sent == []
    text = str(result.to_components())
    assert "Lineup" in text and t("privacy.erased.title", locale="fr") not in text


async def test_with_closed_dms_the_files_come_in_the_answer(backend):
    bot = make_bot()
    bot.notifications.open = False
    interaction = _interaction(bot)
    await privacy_views.EraseButton(["reminders"]).callback(interaction)
    (sent,) = interaction.sent
    assert sent["ephemeral"] is True and len(sent["files"]) == 2


# --------------------------------------------------------------------------- #
# AltGuard: erasing one's data means verifying again everywhere
# --------------------------------------------------------------------------- #

class Gates:
    """Database, module manager and Redis around ``services/altguard_reset.py``."""

    def __init__(self, gates, *, minibot=None):
        self.gates, self.reset, self.published = dict(gates), [], []
        self.db = self.module_manager = self.redis = self
        self.app = "moddy"
        self.minibot = minibot

    async def altguard_gates_to_reset(self, user_id):
        return list(self.gates.items())

    async def set_altguard_member_status(self, guild_id, user_id, status):
        assert status == "pending"
        del self.gates[guild_id]

    def get_guild(self, guild_id):
        return SimpleNamespace(id=guild_id, unavailable=False) if guild_id < 10 else None

    async def get_module_instance(self, guild_id, module_id):
        async def reset_member(user_id):
            self.reset.append(guild_id)
            del self.gates[guild_id]
        return SimpleNamespace(enabled=True, reset_member=reset_member)

    async def publish(self, channel, message):
        self.published.append(json.loads(message))
        if self.minibot:
            self.gates.clear()


@pytest.fixture
def quick(monkeypatch):
    async def _sleep(_):
        pass
    monkeypatch.setattr(altguard_reset.asyncio, "sleep", _sleep)


async def test_every_gate_is_closed_even_the_mini_bots(quick):
    bot = Gates({1: "moddy", 2: "altguard", 50: "moddy"}, minibot=True)
    await altguard_reset.reset_everywhere(bot, ME)
    assert bot.reset == [1] and bot.gates == {}
    assert bot.published == [{"type": "altguard_reset", "user_id": str(ME)}]


async def test_a_silent_mini_bot_is_not_taken_for_done(quick):
    bot = Gates({1: "moddy", 2: "altguard"})
    with pytest.raises(RuntimeError):
        await altguard_reset.reset_everywhere(bot, ME)
    assert bot.gates == {2: "altguard"}


# --------------------------------------------------------------------------- #
# /manage privacy: the team, at the person's request
# --------------------------------------------------------------------------- #

STAFF = 777777777


@pytest.fixture
def staff(monkeypatch, backend):
    """A bot, an interaction by a staff member, and what was logged."""
    from utils import staff_logger, staff_permissions, user_preferences

    state = SimpleNamespace(allowed=True, logged=[], bot=make_bot(), languages={ME: "de"})

    async def _node(bot, user_id, node):
        assert (user_id, node) == (STAFF, "privacy_manage")
        return state.allowed

    async def _log(action, executor, description, **kwargs):
        state.logged.append((action, executor.id, kwargs))

    monkeypatch.setattr(staff_permissions, "has_staff_node", _node)
    monkeypatch.setattr(staff_logger, "staff_logger", SimpleNamespace(log_action=_log))
    monkeypatch.setattr(user_preferences, "get_language_override", state.languages.get)
    state.interaction = _interaction(state.bot)
    state.interaction.user = SimpleNamespace(id=STAFF, mention="", name="staff")
    return state


def _press(action, *categories):
    return privacy_staff_views.StaffPrivacyButton(
        action, ME, privacy_staff_views._mask(categories))


async def test_staff_erasure_is_the_same_for_the_person(staff, backend):
    await _press("erase", "reminders", "brocoli", "altguard").callback(staff.interaction)
    # Their data, their language, their private message: never the staff's.
    assert staff.bot.altguard.erased == backend.gates == [ME] and backend.erased == [["ai"]]
    (user_id, sent), = staff.bot.notifications.sent
    assert user_id == ME and sent["locale"] == "de"
    certificate = sent["files"][0].fp.read().decode("utf-8-sig")
    assert "Moddy-Team" in certificate and "/privacy" not in certificate
    assert str(STAFF) not in certificate
    assert staff.interaction.sent == []  # the staff saw no file
    (action, executor, info), = staff.logged
    assert executor == STAFF and str(ME) in info["target"]
    assert info["additional_info"]["reference"] == "ref-1" and "hello" not in str(info)


async def test_staff_gets_the_files_only_when_the_person_cannot(staff):
    staff.bot.notifications.open = False
    await _press("erase", "reminders").callback(staff.interaction)
    await _press("export").callback(staff.interaction)
    erased, exported = staff.interaction.sent
    assert len(erased["files"]) == 2 and erased["ephemeral"] is exported["ephemeral"] is True
    assert exported["file"].filename == privacy_views.FILE_NAME


async def test_staff_export_goes_to_the_person(staff):
    await _press("export").callback(staff.interaction)
    (user_id, sent), = staff.bot.notifications.sent
    assert user_id == ME and sent["files"][0].filename == privacy_views.FILE_NAME
    assert staff.interaction.sent == [] and staff.logged[0][0] == "Personal data export"


async def test_someone_whose_language_is_unknown_is_written_to_in_english(staff):
    staff.languages.clear()  # the staff's own language (French here) says nothing about them
    await _press("export").callback(staff.interaction)
    await _press("erase", "reminders").callback(staff.interaction)
    assert [sent["locale"] for _, sent in staff.bot.notifications.sent] == ["en-US", "en-US"]


async def test_losing_the_permission_stops_every_button(staff, backend):
    staff.allowed = False
    responses = []

    async def _send(**kwargs):
        responses.append(kwargs)
    staff.interaction.response.send_message = _send
    staff.interaction.data = {"values": ["reminders"]}
    for action in privacy_staff_views.StaffPrivacyButton.LOOKS:
        await _press(action, *ALL).callback(staff.interaction)
    await privacy_staff_views.StaffPrivacySelect(ME).callback(staff.interaction)
    assert len(responses) == 6 and all(r["ephemeral"] for r in responses)
    assert staff.bot.db.privacy.erased == staff.bot.notifications.sent == []
    assert staff.interaction.edits == []


async def test_a_failure_never_stays_on_the_loading_card(staff):
    staff.bot.db.privacy.broken = {"collect"}
    await _press("erase", "reminders").callback(staff.interaction)
    assert t("privacy.errors.failed_title", locale="fr") in str(
        staff.interaction.edits[-1].to_components())
    assert staff.logged == []


async def test_a_retry_remembers_the_team_handled_it(staff, backend):
    backend.up = False
    await _press("erase", "brocoli").callback(staff.interaction)
    backend.up = True
    await privacy_actions.retry_erasures(staff.bot)
    last = staff.bot.notifications.sent[-1][1]["files"][0].fp.read().decode("utf-8-sig")
    assert "Moddy-Team" in last and staff.bot.db.privacy.pending == {}


def test_nothing_but_the_staff_panel_can_name_someone_else():
    from actions import registry as actions_registry
    from utils.staff_role_permissions import MANAGER_PERMISSIONS, get_permission_label
    actions_registry.load()
    for action_id in ("privacy.export", "privacy.erase"):
        fields = actions_registry.get(action_id).params.model_fields
        assert not any("user" in name for name in fields)
    assert "privacy_manage" in MANAGER_PERMISSIONS
    assert get_permission_label("privacy_manage") != "privacy_manage"


@pytest.mark.parametrize("target, expected", [(True, "StaffPrivacyView"), (False, "BaseView")])
async def test_the_command_opens_the_panel_except_for_a_bot(target, expected):
    from staff.commands.manage.privacy import PrivacyCommand
    sent = []

    async def _send(view=None, content=None):
        sent.append(view)
    bot = make_bot()
    user = SimpleNamespace(id=ME, bot=not target)
    await PrivacyCommand(bot).execute(SimpleNamespace(
        bot=bot, locale="fr", send=_send, opt=lambda name, default=None: {"user": user}.get(name)))
    assert type(sent[0]).__name__ == expected
