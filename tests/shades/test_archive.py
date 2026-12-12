"""shades/archive.py — Discord archive of expired conversations (P2-20, PLAN §9.6)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from shades import archive, privacy, retention
from tests.shades.shade_fakes import ALICE, BOB, CAROL, FakeRepo
from utils.compression import compress, decompress

NOW = datetime.now(timezone.utc)
CHAN = {"reply": 9001, "initiative": 9002}


class ArchiveRepo(FakeRepo):
    """FakeRepo + the P2-20 turn / index methods, in memory."""

    def __init__(self, fail=False):
        super().__init__(fail=fail)
        self.index = []
        self._next = 0

    def add(self, *, conv="c1", requester=ALICE, participants=(), kind="reply",
            expired=True, flagged=False, age_days=1, text="hello", overdue=False):
        self._next += 1
        expires = NOW - (timedelta(hours=80) if overdue else timedelta(hours=1))
        self.turns.append(dict(
            id=self._next, guild_id=1, channel_id=10, conversation_id=conv, chapter=0,
            turn_index=self._next, shade_id="moddy", kind=kind, outcome="reply",
            requester_id=requester, participants=sorted({requester, *participants} - {None}),
            flagged=flagged, flag_reason=None, model="m",
            expires_at=expires if expired else NOW + timedelta(days=3),
            created_at=NOW - timedelta(days=age_days),
            input=json.dumps({"messages": [text]}).encode(), output=b"out",
            verdicts={"guard": {"input": {"effect": "none"}}}))
        return self._next

    def _due(self, t, flagged_age_days):
        if t.get("flagged"):
            return t["created_at"] < NOW - timedelta(days=flagged_age_days)
        return t["expires_at"] < NOW

    async def archivable_turns(self, *, flagged_age_days, conversations=200, limit=2000):
        due = [t for t in self.turns if self._due(t, flagged_age_days)]
        convs = list(dict.fromkeys(t["conversation_id"] for t in due))[:conversations]
        return [dict(t) for t in due if t["conversation_id"] in convs][:limit]

    async def delete_turns(self, ids):
        ids = set(ids)
        gone = [t["id"] for t in self.turns if t["id"] in ids]
        self.turns = [t for t in self.turns if t["id"] not in ids]
        return gone

    async def delete_overdue_turns(self, *, flagged_age_days, cap_hours, limit=1000):
        cap = timedelta(hours=cap_hours)
        gone = [t for t in self.turns if (not t.get("flagged") and t["expires_at"] < NOW - cap)
                or (t.get("flagged")
                    and t["created_at"] < NOW - timedelta(days=flagged_age_days) - cap)][:limit]
        self.turns = [t for t in self.turns if all(t is not g for g in gone)]
        return len(gone)

    async def add_archive_index(self, rows):
        rows = [dict(r) for r in rows]
        for r in rows:
            r["archived_at"] = r.get("archived_at") or NOW
        self.index += rows
        return len(rows)

    async def archive_messages_for_user(self, user_id):
        seen = {}
        for r in self.index:
            if r["user_id"] == user_id and user_id != 0:
                seen[r["message_id"]] = dict(message_id=r["message_id"],
                                             channel_id=r["channel_id"], kind=r["kind"])
        return list(seen.values())

    async def archive_index_for_message(self, message_id):
        return [dict(r) for r in self.index if r["message_id"] == message_id]

    async def replace_archive_message(self, old_message_id, rows=()):
        self.index = [r for r in self.index if r["message_id"] != old_message_id]
        await self.add_archive_index(rows)

    async def expired_archive_messages(self, max_age_days, limit=100):
        out = {}
        for r in self.index:
            if r["user_id"] == 0 and r["archived_at"] < NOW - timedelta(days=max_age_days):
                out[r["message_id"]] = dict(message_id=r["message_id"],
                                            channel_id=r["channel_id"], kind=r["kind"])
        return list(out.values())[:limit]


class FakeTransport:
    """Team archive channels: messages kept in memory, no network."""

    def __init__(self, kinds=("reply", "initiative", "wakeup", "event", "trigger")):
        self.kinds = set(kinds)
        self.messages = {}
        self.fail_send = False
        self.fail_delete = False
        self.on_send = None
        self._id = 5000

    def has(self, kind):
        return kind in self.kinds

    async def send(self, kind, name, payload):
        if self.fail_send:
            raise ConnectionError("webhook down")
        self._id += 1
        self.messages[self._id] = (kind, name, payload)
        if self.on_send:
            await self.on_send(self._id)
        return self._id, CHAN.get(kind, 9000)

    async def fetch(self, kind, message_id):
        if message_id not in self.messages:
            raise archive.GoneError(message_id)
        _, name, payload = self.messages[message_id]
        return name, payload

    async def delete(self, kind, message_id):
        if self.fail_delete:
            raise ConnectionError("webhook down")
        self.messages.pop(message_id, None)

    def doc(self, message_id):
        _, name, payload = self.messages[message_id]
        return json.loads(decompress(payload, archive.codec_of(name)))


def make_bot(repo):
    alerts = []

    async def log_shades_error(title, lines):
        alerts.append((title, lines))

    return SimpleNamespace(db=SimpleNamespace(shades=repo), redis=None, get_guild=lambda g: None,
                           guilds=[], tech_logger=SimpleNamespace(log_shades_error=log_shades_error),
                           alerts=alerts)


async def run(bot, repo, tr):
    return await archive.archive_due(bot, repo, flagged_age_days=30, transport=tr)


# ------------------------------------------------------------------ archiving

async def test_archive_then_delete_and_index():
    repo, tr = ArchiveRepo(), FakeTransport()
    repo.add(conv="c1", requester=ALICE, participants=[BOB])
    repo.add(conv="c1", requester=BOB)
    repo.add(conv="c2", requester=CAROL, kind="initiative")
    keep = repo.add(conv="c3", expired=False)
    result = await run(make_bot(repo), repo, tr)

    assert result.archived == 3 and result.files == 2 and result.failed == 0
    assert [t["id"] for t in repo.turns] == [keep]
    by_kind = {kind: mid for mid, (kind, _, _) in tr.messages.items()}
    doc = tr.doc(by_kind["reply"])
    assert doc["kind"] == "reply" and len(doc["conversations"]) == 1
    turn = doc["conversations"][0]["turns"][0]
    assert turn["input"] == {"messages": ["hello"]} and turn["output"] == "out"
    assert turn["verdicts"]["guard"]["input"]["effect"] == "none"
    assert set(turn) <= set(archive.entry(repo.turns[0] | {"id": 1}))  # nothing more than entry()
    rows = {(r["user_id"], r["message_id"], r["conversation_id"]) for r in repo.index}
    assert rows == {(0, by_kind["reply"], "c1"), (ALICE, by_kind["reply"], "c1"),
                    (BOB, by_kind["reply"], "c1"), (0, by_kind["initiative"], "c2"),
                    (CAROL, by_kind["initiative"], "c2")}
    assert {r["channel_id"] for r in repo.index if r["kind"] == "initiative"} == {9002}


async def test_send_failure_deletes_nothing_and_retries_next_pass():
    repo, tr = ArchiveRepo(), FakeTransport()
    repo.add(conv="c1")
    tr.fail_send = True
    result = await run(make_bot(repo), repo, tr)
    assert result.failed == 1 and result.archived == 0
    assert len(repo.turns) == 1 and repo.index == [] and tr.messages == {}
    tr.fail_send = False
    result = await run(make_bot(repo), repo, tr)
    assert result.archived == 1 and repo.turns == []


async def test_index_failure_removes_the_message_and_keeps_the_turns():
    repo, tr = ArchiveRepo(), FakeTransport()
    repo.add(conv="c1")

    async def boom(rows):
        raise RuntimeError("db down")

    repo.add_archive_index = boom
    result = await run(make_bot(repo), repo, tr)
    assert result.failed == 1 and len(repo.turns) == 1 and tr.messages == {}


async def test_flagged_turns_wait_for_the_flagged_retention():
    repo, tr = ArchiveRepo(), FakeTransport()
    young = repo.add(conv="c1", flagged=True, age_days=3)
    repo.add(conv="c2", flagged=True, age_days=31)
    result = await run(make_bot(repo), repo, tr)
    assert result.archived == 1 and [t["id"] for t in repo.turns] == [young]


async def test_cap_deletes_without_archive_and_alerts():
    repo, tr = ArchiveRepo(), FakeTransport()
    repo.add(conv="c1", overdue=True)
    tr.fail_send = True
    bot = make_bot(repo)
    result = await run(bot, repo, tr)
    assert result.overdue == 1 and repo.turns == [] and tr.messages == {}
    assert bot.alerts and "without archive" in bot.alerts[0][0]
    assert all(str(ALICE) not in line for line in bot.alerts[0][1])  # counts only


async def test_type_without_destination_is_deleted_as_in_part_one():
    repo, tr = ArchiveRepo(), FakeTransport(kinds=("reply",))
    repo.add(conv="c1")
    repo.add(conv="c2", kind="wakeup", requester=None)
    result = await run(make_bot(repo), repo, tr)
    assert result.archived == 1 and result.unarchived == 1 and repo.turns == []


async def test_erased_while_in_flight_is_taken_out_of_the_file():
    repo, tr = ArchiveRepo(), FakeTransport()
    repo.add(conv="c1", requester=ALICE)
    repo.add(conv="c1", requester=BOB)

    async def erasure_meanwhile(_message_id):
        await repo.delete_user_turns(ALICE)

    tr.on_send = erasure_meanwhile
    await run(make_bot(repo), repo, tr)
    tr.on_send = None
    assert len(tr.messages) == 1
    (mid,) = tr.messages
    turns = tr.doc(mid)["conversations"][0]["turns"]
    assert [t["requester_id"] for t in turns] == [BOB]
    assert {r["user_id"] for r in repo.index} == {0, BOB}
    assert {r["message_id"] for r in repo.index} == {mid}


# --------------------------------------------------------------------- sizes

def _conv(cid, size):
    import os

    blob = os.urandom(size).hex()  # incompressible
    return {"conversation_id": cid, "guild_id": 1, "channel_id": 10, "kind": "reply",
            "turns": [{"id": hash(cid) % 10000, "requester_id": ALICE, "participants": [],
                       "input": blob}]}


def test_files_are_bounded_and_never_cut_a_conversation():
    limit = 40_000
    convs = [_conv(f"c{i}", 6000) for i in range(10)]  # ~12 KB hex each, ~6-7 KB compressed
    files, oversize = archive.pack("reply", convs, max_bytes=limit)
    assert not oversize and len(files) >= 2
    assert all(len(payload) <= limit for payload, _, _ in files)
    seen = [c["conversation_id"] for _, _, chunk in files for c in chunk]
    assert sorted(seen) == sorted(c["conversation_id"] for c in convs)  # each exactly once
    for payload, codec, chunk in files:
        doc = json.loads(decompress(payload, codec))
        assert [c["conversation_id"] for c in doc["conversations"]] == \
               [c["conversation_id"] for c in chunk]


def test_a_conversation_too_large_alone_is_reported():
    files, oversize = archive.pack("reply", [_conv("big", 50_000), _conv("ok", 100)],
                                   max_bytes=20_000)
    assert [c["conversation_id"] for c in oversize] == ["big"]
    assert [c["conversation_id"] for _, _, ch in files for c in ch] == ["ok"]


async def test_oversize_conversation_deleted_with_alert(monkeypatch):
    monkeypatch.setattr(archive, "MAX_FILE_BYTES", 200)
    real_pack = archive.pack
    monkeypatch.setattr(archive, "pack", lambda kind, convs: real_pack(kind, convs, 200))
    repo, tr = ArchiveRepo(), FakeTransport()
    import os
    repo.add(conv="c1", text=os.urandom(2000).hex())
    bot = make_bot(repo)
    result = await run(bot, repo, tr)
    assert result.oversize == 1 and repo.turns == [] and tr.messages == {}
    assert bot.alerts and "too large" in bot.alerts[0][0]


# -------------------------------------------------------------------- erasure

async def _archived(repo, tr):
    repo.add(conv="c1", requester=ALICE, participants=[BOB])
    repo.add(conv="c1", requester=BOB)
    repo.add(conv="c2", requester=ALICE)
    repo.add(conv="c3", requester=CAROL)
    await run(make_bot(repo), repo, tr)
    assert repo.turns == [] and len(tr.messages) == 1


async def test_erasure_rewrites_the_archive_and_moves_every_index_row():
    repo, tr = ArchiveRepo(), FakeTransport()
    await _archived(repo, tr)
    (old,) = tr.messages
    out = await archive.erase_user(make_bot(repo), ALICE, transport=tr)
    assert out == {"archives_rewritten": 1, "archives_deleted": 0}
    assert old not in tr.messages and len(tr.messages) == 1
    (new,) = tr.messages
    doc = tr.doc(new)
    every = [t for c in doc["conversations"] for t in c["turns"]]
    assert all(ALICE not in archive.turn_users(t) for t in every)
    assert [c["conversation_id"] for c in doc["conversations"]] == ["c1", "c3"]
    assert {r["message_id"] for r in repo.index} == {new}
    assert {(r["user_id"], r["conversation_id"]) for r in repo.index} == {
        (0, "c1"), (BOB, "c1"), (0, "c3"), (CAROL, "c3")}
    assert await repo.archive_messages_for_user(ALICE) == []


async def test_erasure_deletes_a_file_left_empty():
    repo, tr = ArchiveRepo(), FakeTransport()
    repo.add(conv="c1", requester=ALICE)
    await run(make_bot(repo), repo, tr)
    out = await archive.erase_user(make_bot(repo), ALICE, transport=tr)
    assert out == {"archives_rewritten": 0, "archives_deleted": 1}
    assert tr.messages == {} and repo.index == []


async def test_erasure_failure_is_reported_and_stays_findable():
    repo, tr = ArchiveRepo(), FakeTransport()
    await _archived(repo, tr)
    tr.fail_delete = True
    with pytest.raises(RuntimeError):
        await archive.erase_user(make_bot(repo), ALICE, transport=tr)
    assert await repo.archive_messages_for_user(ALICE)  # a new request finishes it
    tr.fail_delete = False
    await archive.erase_user(make_bot(repo), ALICE, transport=tr)
    assert await repo.archive_messages_for_user(ALICE) == []
    for mid in tr.messages:
        assert all(ALICE not in archive.turn_users(t)
                   for c in tr.doc(mid)["conversations"] for t in c["turns"])


async def test_concurrent_erasures_on_one_file_keep_nobody():
    import asyncio

    repo, tr = ArchiveRepo(), FakeTransport()
    await _archived(repo, tr)
    await asyncio.gather(archive.erase_user(make_bot(repo), ALICE, transport=tr),
                         archive.erase_user(make_bot(repo), CAROL, transport=tr))
    for mid in tr.messages:
        users = {u for c in tr.doc(mid)["conversations"] for t in c["turns"]
                 for u in archive.turn_users(t)}
        assert users == {BOB}
    assert len(tr.messages) == 1 and archive._locks == {}


async def test_erase_my_data_reaches_the_archives(monkeypatch):
    repo, tr = ArchiveRepo(), FakeTransport()
    await _archived(repo, tr)
    real = archive.erase_user
    monkeypatch.setattr(archive, "erase_user",
                        lambda bot, uid: real(bot, uid, transport=tr))
    bot = make_bot(repo)
    result = await privacy.erase_my_data(bot, ALICE)
    assert result.ok and result.extra["archives"] == {"archives_rewritten": 1,
                                                      "archives_deleted": 0}
    assert await repo.archive_messages_for_user(ALICE) == []


async def test_eraser_without_archive_rows_is_a_no_op():
    out = await archive.erase_user(make_bot(ArchiveRepo()), ALICE, transport=None)
    assert out == {"archives_rewritten": 0, "archives_deleted": 0}
    assert await archive.erase_user(make_bot(FakeRepo()), ALICE) == {}


# ------------------------------------------------------------ retention wiring

async def test_archive_retention_deletes_old_messages(monkeypatch):
    repo, tr = ArchiveRepo(), FakeTransport()
    await _archived(repo, tr)
    for r in repo.index:
        r["archived_at"] = NOW - timedelta(days=200)
    result = await run(make_bot(repo), repo, tr)
    assert result.expired_messages == 1 and tr.messages == {} and repo.index == []


async def test_sweep_archives_only_when_a_webhook_is_set(monkeypatch):
    repo = ArchiveRepo()
    repo.add(conv="c1")
    monkeypatch.delenv("SHADES_ARCHIVE_WEBHOOK_DEFAULT", raising=False)
    for kind in archive.KINDS:
        monkeypatch.delenv("SHADES_ARCHIVE_WEBHOOK_" + kind.upper(), raising=False)
    assert not archive.enabled() and not retention.archive_configured()
    result = await retention.sweep(repo, make_bot(repo))
    assert result.turns == 1 and result.archive == {}       # part 1: plain deletion

    repo.add(conv="c2")
    monkeypatch.setenv("SHADES_ARCHIVE_WEBHOOK_REPLY", "https://example.invalid/api/webhooks/1/x")
    assert archive.webhook_urls() == {"reply": "https://example.invalid/api/webhooks/1/x"}
    tr = FakeTransport()
    real = archive.archive_due
    monkeypatch.setattr(archive, "archive_due",
                        lambda bot, repo, **kw: real(bot, repo, transport=tr, **kw))
    result = await retention.sweep(repo, make_bot(repo))
    assert result.turns == 1 and result.archive["archived"] == 1 and len(tr.messages) == 1


async def test_loop_robust_to_errors(monkeypatch):
    repo, tr = ArchiveRepo(), FakeTransport()
    repo.add(conv="c1")

    async def boom(**kw):
        raise RuntimeError("db down")

    repo.archivable_turns = boom
    result = await run(make_bot(repo), repo, tr)
    assert result.errors and len(repo.turns) == 1            # nothing lost, no raise

    monkeypatch.setenv("SHADES_ARCHIVE_WEBHOOK_DEFAULT", "https://example.invalid/x")

    async def crash(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(archive, "archive_due", crash)
    result = await retention.sweep(repo, make_bot(repo))
    assert result.errors == 1                                 # the sweep itself never raises


def test_archive_is_not_imported_by_the_light_modules():
    import subprocess
    import sys

    code = ("import sys, shades.retention, shades.privacy; "
            "print('shades.archive' in sys.modules)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env={**__import__("os").environ, "DISCORD_TOKEN": "x"})
    assert out.stdout.strip() == "False", out.stderr
