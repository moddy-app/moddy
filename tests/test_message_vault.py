"""Message vault: crypto, packets, capture -> flush -> lookup, erasure, retention.

The service runs against in-memory fakes of the key repository, the packet
store (what Discord would hold) and Redis, with a cheap scrypt cost so the
suite stays fast. See docs/features/MESSAGE_VAULT.md.

    pytest tests/test_message_vault.py -q
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from core.messagevault import crypto
from core.messagevault import packet as packets
from core.messagevault.records import KIND_EDIT, MessageRecord
from core.messagevault.snowflake import (
    DISCORD_EPOCH_MS, ms_to_snowflake, snowflake_ms,
)
from services.message_vault_service import (
    MessageVaultService, StoredPacket, VaultUnavailable,
)

ROOT = Path(__file__).resolve().parent.parent
LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")
FAST = crypto.ScryptParams(log_n=4, r=1, p=1)
GUILD = 111_111_111_111_111_111
OTHER_GUILD = 222_222_222_222_222_222
ALICE = 333_333_333_333_333_333
BOB = 444_444_444_444_444_444


def run(coro):
    return asyncio.run(coro)


def now_ms() -> int:
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def msg_id(ms: int, seq: int = 0) -> int:
    return ms_to_snowflake(ms) | (seq & 0xFFF)


# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #

class FakeRepo:
    def __init__(self):
        self.days, self.guilds, self.users = {}, {}, {}
        self.pairs = {}  # key_id -> (guild_id, pseudo, wrapped)
        self.blocks = set()
        self.erasures = []

    async def get_day_key(self, day):
        return self.days.get(day)

    async def create_day_key(self, day, wrapped):
        return self.days.setdefault(day, wrapped)

    async def delete_day_keys_before(self, day):
        gone = [d for d in self.days if d < day]
        for d in gone:
            del self.days[d]
        return gone

    async def get_guild_key(self, guild_id):
        return self.guilds.get(guild_id)

    async def create_guild_key(self, guild_id, wrapped):
        return self.guilds.setdefault(guild_id, wrapped)

    async def get_user_key(self, pseudo):
        return self.users.get(pseudo)

    async def create_user_key(self, pseudo, wrapped):
        return self.users.setdefault(pseudo, wrapped)

    async def get_pair_key(self, guild_id, pseudo):
        for key_id, (g, p, w) in self.pairs.items():
            if g == guild_id and p == pseudo:
                return key_id, w
        return None

    async def create_pair_key(self, guild_id, pseudo, key_id, wrapped):
        existing = await self.get_pair_key(guild_id, pseudo)
        if existing:
            return existing
        self.pairs[key_id] = (guild_id, pseudo, wrapped)
        return key_id, wrapped

    async def get_pair_by_key_id(self, key_id):
        return self.pairs.get(key_id)

    async def erase_keys(self, *, guild_id, pseudonym, source, requested_by=None):
        counts = {"guild": 0, "user": 0, "pairs": 0}
        before = len(self.pairs)
        if guild_id is not None and pseudonym is not None:
            self.pairs = {k: v for k, v in self.pairs.items()
                          if not (v[0] == guild_id and v[1] == pseudonym)}
        elif guild_id is not None:
            counts["guild"] = int(self.guilds.pop(guild_id, None) is not None)
            self.pairs = {k: v for k, v in self.pairs.items() if v[0] != guild_id}
        else:
            counts["user"] = int(self.users.pop(pseudonym, None) is not None)
            self.pairs = {k: v for k, v in self.pairs.items() if v[1] != pseudonym}
        counts["pairs"] = before - len(self.pairs)
        self.erasures.append((guild_id, pseudonym, source, requested_by))
        return counts

    async def add_vault_block(self, guild_id, pseudo):
        self.blocks.add((guild_id, pseudo))

    async def remove_vault_block(self, guild_id, pseudo):
        present = (guild_id, pseudo) in self.blocks
        self.blocks.discard((guild_id, pseudo))
        return present

    async def list_vault_blocks(self):
        return list(self.blocks)

    async def vault_counts(self):
        return {"days": len(self.days), "guilds": len(self.guilds), "users": len(self.users),
                "pairs": len(self.pairs), "blocks": len(self.blocks),
                "erasures": len(self.erasures)}


class FakeStore:
    """What the storage server would hold: (day, shard) -> [(ref, content, bytes)]."""

    def __init__(self):
        self.channels = {}
        self.posted_at_ms = None  # simulate the webhook message time
        self.fail = False
        self.puts = 0

    async def put(self, day, shard, content, data):
        if self.fail:
            raise RuntimeError("discord down")
        self.puts += 1
        first, last = packets.parse_content(content)
        posted = self.posted_at_ms or max(last, now_ms())
        ref = msg_id(posted, self.puts)
        self.channels.setdefault((day, shard), []).append((ref, content, bytes(data)))

    async def scan(self, day, shard, after_ms, limit):
        after = ms_to_snowflake(after_ms)
        out = []
        for ref, content, data in sorted(self.channels.get((day, shard), [])):
            if ref <= after:
                continue
            first, last = packets.parse_content(content)

            async def load(data=data):
                return data
            out.append(StoredPacket(ref, first, last, load))
            if len(out) >= limit:
                break
        return out

    async def drop_days_before(self, cutoff):
        gone = [k for k in self.channels if k[0] < cutoff]
        for k in gone:
            del self.channels[k]
        return len(gone)

    def all_bytes(self) -> bytes:
        return b"".join(data for chan in self.channels.values() for _, _, data in chan)


class FakeRedis:
    def __init__(self):
        self.data = {}
        self.published = []

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value, ex=None):
        self.data[key] = value

    async def publish(self, channel, payload):
        self.published.append((channel, json.loads(payload)))


class FakeBot:
    def __init__(self):
        self.redis = FakeRedis()


MASTER = crypto.MasterKey(b"\x07" * 32)


def make_service(**kw):
    bot = FakeBot()
    repo, store = FakeRepo(), FakeStore()
    service = MessageVaultService(bot, repo=repo, store=store, master=MASTER, params=FAST,
                                  redis_getter=lambda: bot.redis, **kw)
    return service, repo, store, bot


def record(mid, *, guild=GUILD, author=ALICE, content="hello", channel=999):
    return MessageRecord(message_id=mid, guild_id=guild, channel_id=channel, author_id=author,
                         author_name="alice", content=content,
                         attachments=[("cat.png", 2048, "image/png")], stickers=["wave"],
                         reply_to=None, locator_ms=snowflake_ms(mid))


# --------------------------------------------------------------------------- #
# Pure core
# --------------------------------------------------------------------------- #

def test_snowflake_round_trip():
    ms = 1_765_000_000_123
    assert snowflake_ms(ms_to_snowflake(ms)) == ms
    assert snowflake_ms(msg_id(ms, 4095)) == ms
    assert snowflake_ms(0) == DISCORD_EPOCH_MS


def test_master_key_parsing_and_wrapping():
    import base64
    raw = bytes(range(32))
    for text in (raw.hex(), base64.urlsafe_b64encode(raw).decode().rstrip("="),
                 base64.b64encode(raw).decode()):
        master = crypto.MasterKey.from_env_value(text)
        assert master.pseudonym(1) == crypto.MasterKey(raw).pseudonym(1)
    with pytest.raises(crypto.VaultCryptoError):
        crypto.MasterKey.from_env_value("short")
    key = crypto.random_key()
    wrapped = MASTER.wrap(key, crypto.label_guild(1))
    assert MASTER.unwrap(wrapped, crypto.label_guild(1)) == key
    # A wrapped key moved onto another row does not unwrap.
    with pytest.raises(crypto.VaultCryptoError):
        MASTER.unwrap(wrapped, crypto.label_guild(2))
    # Another master key cannot unwrap it either.
    with pytest.raises(crypto.VaultCryptoError):
        crypto.MasterKey(b"\x08" * 32).unwrap(wrapped, crypto.label_guild(1))


def test_pseudonym_is_stable_and_not_the_id():
    assert MASTER.pseudonym(ALICE) == MASTER.pseudonym(ALICE)
    assert MASTER.pseudonym(ALICE) != MASTER.pseudonym(BOB)
    assert str(ALICE).encode() not in MASTER.pseudonym(ALICE)


def _keys():
    return {name: crypto.random_key() for name in ("day", "guild", "user", "pair")}


def _seal(mid, keys, day, key_id, payload=b"secret"):
    salt = crypto.slow_salt(keys["day"], keys["guild"], GUILD, day)
    slow = crypto.derive_slow(mid, salt, FAST)
    sealed = crypto.seal(crypto.record_key(slow, keys["user"], keys["pair"]), slow, key_id,
                         day, payload)
    return slow, sealed


def test_every_key_and_the_message_id_are_required():
    day = date(2026, 12, 17)
    keys, key_id = _keys(), crypto.random_key_id()
    mid = msg_id(now_ms())
    slow, sealed = _seal(mid, keys, day, key_id)

    def attempt(mid=mid, **override):
        k = dict(keys, **override)
        salt = crypto.slow_salt(k["day"], k["guild"], GUILD, day)
        s = crypto.derive_slow(mid, salt, FAST)
        return crypto.open_sealed(crypto.record_key(s, k["user"], k["pair"]), s, key_id, day,
                                  sealed)

    assert attempt() == b"secret"
    for name in ("day", "guild", "user", "pair"):
        with pytest.raises(crypto.VaultCryptoError):
            attempt(**{name: crypto.random_key()})
    # All four keys but the wrong message id: unreadable too.
    with pytest.raises(crypto.VaultCryptoError):
        attempt(mid=mid + 1)


def test_derived_values_all_come_from_the_slow_step():
    day = date(2026, 12, 17)
    keys = _keys()
    salt = crypto.slow_salt(keys["day"], keys["guild"], GUILD, day)
    a = crypto.derive_slow(msg_id(now_ms()), salt, FAST)
    b = crypto.derive_slow(msg_id(now_ms()) + 1, salt, FAST)
    assert len({a.tag, a.kid_mask, a.edit_token, a.base[:16]}) == 4
    assert a.tag != b.tag and a.edit_token != b.edit_token
    key_id = crypto.random_key_id()
    assert crypto.mask_key_id(crypto.mask_key_id(key_id, a), a) == key_id
    assert crypto.mask_key_id(key_id, a) != key_id


def test_scrypt_parameters_are_bounded():
    with pytest.raises(crypto.VaultCryptoError):
        crypto.ScryptParams(log_n=30)
    assert crypto.ScryptParams().memory_bytes == 1024 * 1024


def test_record_payload_round_trip_and_compression():
    rec = record(msg_id(now_ms()), content="x" * 3000)
    payload = rec.to_payload()
    assert payload[0] == 1  # compressed
    back = MessageRecord.from_payload(payload, message_id=rec.message_id, guild_id=GUILD)
    assert back.content == rec.content and back.attachments == rec.attachments
    small = record(msg_id(now_ms()), content="hi").to_payload()
    assert small[0] == 0


def test_packet_round_trip_shuffle_and_split():
    day = date(2026, 12, 17)
    records = [packets.SealedRecord(bytes([i]) * 16, bytes([i]) * 16, bytes([i]) * (50 + i))
               for i in range(40)]
    data = packets.encode(day, FAST, records)
    back = packets.decode(data)
    assert back.day == day and back.params == FAST
    assert sorted(r.sealed for r in back.records) == sorted(r.sealed for r in records)
    chunks = packets.split(records, max_bytes=500)
    assert len(chunks) > 1 and sum(len(c) for c in chunks) == 40
    assert all(len(packets.encode(day, FAST, c)) <= 500 for c in chunks)
    with pytest.raises(packets.PacketFormatError):
        packets.decode(b"nope" + data[4:])
    assert packets.parse_content(packets.content_for(5, 9)) == (5, 9)
    assert packets.parse_content("hello") is None


# --------------------------------------------------------------------------- #
# Service
# --------------------------------------------------------------------------- #

def test_capture_flush_and_recover():
    async def scenario():
        service, repo, store, _ = make_service()
        mid = msg_id(now_ms())
        assert service.capture(record(mid, content="secret plan"))
        # Before the flush, the buffer answers.
        assert (await service.recover(GUILD, mid)).content == "secret plan"
        assert await service.flush() == 1
        assert store.puts == 1
        found = await service.recover(GUILD, mid)
        assert found.content == "secret plan" and found.author_id == ALICE
        assert found.attachments == [("cat.png", 2048, "image/png")]
        # Nothing readable lands on Discord.
        blob = store.all_bytes()
        assert b"secret plan" not in blob and str(ALICE).encode() not in blob
        assert str(mid).encode() not in blob
        # Unknown message, or the right message on another server: nothing.
        assert await service.recover(GUILD, mid + 1) is None
        assert await service.recover(OTHER_GUILD, mid) is None
    run(scenario())


def test_many_messages_one_packet_and_bulk_recovery():
    async def scenario():
        service, _, store, _ = make_service()
        base = now_ms()
        ids = [msg_id(base + i, i) for i in range(30)]
        for i, mid in enumerate(ids):
            service.capture(record(mid, content=f"m{i}", author=ALICE if i % 2 else BOB))
        await service.flush()
        assert store.puts == 1
        found = await service.recover_many(GUILD, ids)
        assert {found[mid].content for mid in ids} == {f"m{i}" for i in range(30)}
    run(scenario())


def test_edits_are_chained_and_before_is_the_previous_revision():
    async def scenario():
        service, _, _, _ = make_service()
        created = now_ms() - 10_000
        mid = msg_id(created)
        service.capture(record(mid, content="v1"))
        await service.flush()
        edit1 = record(mid, content="v2")
        edit1.locator_ms = created + 2_000
        assert await service.capture_edit(edit1)
        await service.flush()
        edit2 = record(mid, content="v3")
        edit2.locator_ms = created + 4_000
        assert await service.capture_edit(edit2)
        # A repeated update event for the same edit is not stored twice.
        dup = record(mid, content="v3")
        dup.locator_ms = created + 4_000
        assert not await service.capture_edit(dup)
        await service.flush()

        assert (await service.recover(GUILD, mid)).content == "v3"
        assert (await service.recover(GUILD, mid, before_ms=created + 4_000)).content == "v2"
        assert (await service.recover(GUILD, mid, before_ms=created + 2_000)).content == "v1"
        latest = await service.recover(GUILD, mid)
        assert latest.kind == KIND_EDIT and latest.prev_ms == created + 2_000
    run(scenario())


def test_edit_index_lost_falls_back_to_the_original():
    async def scenario():
        service, _, _, bot = make_service()
        mid = msg_id(now_ms() - 5_000)
        service.capture(record(mid, content="original"))
        await service.flush()
        bot.redis = None
        assert (await service.recover(GUILD, mid)).content == "original"
    run(scenario())


def _stored_service():
    async def build():
        service, repo, store, bot = make_service()
        base = now_ms()
        ids = {
            ("a", GUILD): msg_id(base, 1), ("b", GUILD): msg_id(base, 2),
            ("a", OTHER_GUILD): msg_id(base, 3), ("b", OTHER_GUILD): msg_id(base, 4),
        }
        for (who, guild), mid in ids.items():
            service.capture(record(mid, guild=guild, author=ALICE if who == "a" else BOB,
                                   content=f"{who}@{guild}"))
        await service.flush()
        return service, repo, store, ids
    return build


def _readable(service, ids):
    async def check():
        out = {}
        for (who, guild), mid in ids.items():
            out[(who, guild)] = (await service.recover(guild, mid)) is not None
        return out
    return check()


def test_erase_a_server():
    async def scenario():
        service, repo, _, ids = await _stored_service()()
        await service.erase(guild_id=GUILD, source="test")
        state = await _readable(service, ids)
        assert state == {("a", GUILD): False, ("b", GUILD): False,
                         ("a", OTHER_GUILD): True, ("b", OTHER_GUILD): True}
        assert repo.erasures[-1][2] == "test"
    run(scenario())


def test_erase_a_user_everywhere():
    async def scenario():
        service, _, _, ids = await _stored_service()()
        await service.erase(user_id=ALICE, source="test")
        state = await _readable(service, ids)
        assert state == {("a", GUILD): False, ("b", GUILD): True,
                         ("a", OTHER_GUILD): False, ("b", OTHER_GUILD): True}
    run(scenario())


def test_erase_a_user_on_one_server():
    async def scenario():
        service, _, _, ids = await _stored_service()()
        await service.erase(guild_id=GUILD, user_id=ALICE, source="test")
        state = await _readable(service, ids)
        assert state == {("a", GUILD): False, ("b", GUILD): True,
                         ("a", OTHER_GUILD): True, ("b", OTHER_GUILD): True}
    run(scenario())


def test_new_messages_after_an_erasure_use_new_keys():
    async def scenario():
        service, _, _, ids = await _stored_service()()
        await service.erase(user_id=ALICE, source="test")
        mid = msg_id(now_ms(), 77)
        service.capture(record(mid, content="after"))
        await service.flush()
        assert (await service.recover(GUILD, mid)).content == "after"
        assert await service.recover(GUILD, ids[("a", GUILD)]) is None
    run(scenario())


def test_erasure_drops_buffered_messages_and_is_broadcast():
    async def scenario():
        service, _, store, bot = make_service()
        mid = msg_id(now_ms())
        service.capture(record(mid))
        counts = await service.erase(user_id=ALICE, source="test")
        assert counts["buffered"] == 1
        assert await service.recover(GUILD, mid) is None
        assert await service.flush() == 0 and store.puts == 0
        assert bot.redis.published[-1][0] == "moddy:vault"
        assert bot.redis.published[-1][1]["type"] == "invalidate"
    run(scenario())


def test_an_erasure_during_a_flush_is_honoured():
    async def scenario():
        service, repo, store, _ = make_service()
        mid = msg_id(now_ms())
        service.capture(record(mid))
        original = repo.get_user_key

        async def slow_user_key(pseudo):
            # The erasure lands while the flush is fetching keys.
            await service.erase(user_id=ALICE, source="test")
            repo.get_user_key = original
            return await original(pseudo)
        repo.get_user_key = slow_user_key
        await service.flush()
        assert store.puts == 0
        assert await service.recover(GUILD, mid) is None
    run(scenario())


def test_block_stops_collection_and_unblock_resumes():
    async def scenario():
        service, _, _, _ = make_service()
        await service.erase(user_id=ALICE, source="test", block=True)
        assert not service.capture(record(msg_id(now_ms(), 1)))
        assert service.capture(record(msg_id(now_ms(), 2), author=BOB))
        await service.erase(guild_id=OTHER_GUILD, source="test", block=True)
        assert not service.capture(record(msg_id(now_ms(), 3), guild=OTHER_GUILD, author=BOB))
        assert await service.unblock(user_id=ALICE)
        assert service.capture(record(msg_id(now_ms(), 4)))
        assert not await service.unblock(user_id=BOB)
    run(scenario())


def test_backend_erase_event():
    async def scenario():
        service, repo, _, _ = make_service()
        mid = msg_id(now_ms())
        service.capture(record(mid))
        await service.flush()
        await service.handle_event({"type": "erase", "user_id": str(ALICE),
                                    "source": "dashboard", "requested_by": "5"})
        assert await service.recover(GUILD, mid) is None
        assert repo.erasures[-1][2:] == ("dashboard", 5)
        # Its own broadcast is ignored; a scope-less erase is refused.
        await service.handle_event({"type": "erase"})
        assert len(repo.erasures) == 1
    run(scenario())


def test_retention_deletes_the_day_key_and_the_channel():
    async def scenario():
        today = {"value": date.today()}
        service, repo, store, _ = make_service(retention_days=3,
                                               today=lambda: today["value"])
        mid = msg_id(now_ms())
        service.capture(record(mid))
        await service.flush()
        assert await service.purge_expired() == {"days": 0, "channels": 0}
        today["value"] += timedelta(days=3)
        result = await service.purge_expired()
        assert result == {"days": 1, "channels": 1}
        assert await service.recover(GUILD, mid) is None
    run(scenario())


def test_failed_upload_is_retried_then_dropped():
    async def scenario():
        service, _, store, _ = make_service()
        mid = msg_id(now_ms())
        service.capture(record(mid))
        store.fail = True
        for _ in range(3):
            await service.flush()
        assert service.status()["dropped"] == 1
        store.fail = False
        assert await service.flush() == 0
    run(scenario())


def test_failed_upload_kept_then_stored():
    async def scenario():
        service, _, store, _ = make_service()
        mid = msg_id(now_ms())
        service.capture(record(mid, content="late"))
        store.fail = True
        await service.flush()
        # Still answerable from memory while waiting for the retry.
        assert (await service.recover(GUILD, mid)).content == "late"
        store.fail = False
        assert await service.flush() == 1
        service._clear_caches()
        assert (await service.recover(GUILD, mid)).content == "late"
    run(scenario())


def test_disabled_service_is_inert():
    async def scenario():
        service = MessageVaultService(FakeBot())
        assert not service.enabled
        assert not service.capture(record(msg_id(now_ms())))
        assert await service.recover(GUILD, 1) is None
        assert await service.flush() == 0
        with pytest.raises(VaultUnavailable):
            await service.erase(guild_id=GUILD, source="test")
    run(scenario())


def test_lookup_failure_is_contained():
    async def scenario():
        service, repo, _, _ = make_service()
        mid = msg_id(now_ms())
        service.capture(record(mid))
        await service.flush()
        service._clear_caches()

        async def broken(*_):
            raise RuntimeError("postgres down")
        repo.get_day_key = broken
        assert await service.recover(GUILD, mid) is None
    run(scenario())


def test_shards_route_by_server():
    async def scenario():
        service, _, store, _ = make_service(shards=2)
        a, b = msg_id(now_ms(), 1), msg_id(now_ms(), 2)
        service.capture(record(a, guild=2))
        service.capture(record(b, guild=3))
        await service.flush()
        assert {k[1] for k in store.channels} == {0, 1}
        assert (await service.recover(2, a)) and (await service.recover(3, b))
    run(scenario())


def test_retention_is_capped_by_the_channel_budget():
    service, *_ = make_service(retention_days=400, shards=4)
    assert service.retention_days * service.shards <= 450


# --------------------------------------------------------------------------- #
# Logs integration
# --------------------------------------------------------------------------- #

def test_raw_delete_log_uses_the_vault():
    import discord
    from core.serverlogs.listeners import messages as listener

    async def scenario():
        vault, _, _, _ = make_service()
        mid = msg_id(now_ms())
        vault.capture(record(mid, content="deleted words"))
        await vault.flush()

        class Entry:
            locale = "en-US"

            def __init__(self):
                self.lines, self.blocks, self.raw = [], [], []

            def line(self, label, value):
                self.lines.append((label, value))

            def block(self, label, value, **_):
                self.blocks.append((label, value))

            def raw_line(self, value):
                self.raw.append(value)

            def thumbnail(self, _):
                pass

            def actor(self, *_):
                pass

            def involves(self, *_):
                pass

        entry = Entry()

        class Service:
            bot = type("B", (), {"message_vault": vault})()
            submitted = []

            def is_muted(self, _):
                return False

            async def open(self, *a, **k):
                return entry

            async def module(self, guild):
                return None

            async def executor(self, *a, **k):
                return None, None

            async def submit(self, guild, e):
                self.submitted.append(e)

        class Guild:
            id = GUILD

            def get_channel_or_thread(self, _):
                return None

            def get_member(self, _):
                return None

        payload = discord.RawMessageDeleteEvent(
            {"id": str(mid), "channel_id": "999", "guild_id": str(GUILD)})
        service = Service()
        await listener.on_raw_message_delete(service, Guild(), payload)
        assert service.submitted
        assert ("message", "deleted words") in entry.blocks
        assert any("encrypted" in r for r in entry.raw)
    run(scenario())


@pytest.mark.parametrize("locale", LOCALES)
def test_vault_strings_exist_in_every_locale(locale):
    data = json.loads((ROOT / "locales" / f"{locale}.json").read_text(encoding="utf-8"))
    values = data["modules"]["logs"]["values"]
    assert "recovered_from_vault" in values and "{total}" in values["recovered_partial"]
    vault = data["staff"]["dev"]["vault"]
    for key in ("disabled", "erased", "blocked", "unblocked", "not_blocked", "purged",
                "status", "scope", "usage"):
        assert key in vault, key
    for scope in ("guild", "user", "member"):
        assert scope in vault["scope"]


def test_staff_command_argument_parsing():
    from staff.commands.dev.vault import parse_vault_args, scope_ids

    assert parse_vault_args("")["action"] == "status"
    opts = parse_vault_args("erase member 12 34")
    assert scope_ids(opts["scope"], opts["guild"], opts["user"]) == (12, 34)
    opts = parse_vault_args("erase user <@56>")
    assert scope_ids(opts["scope"], opts["guild"], opts["user"]) == (None, 56)
    opts = parse_vault_args("erase guild")
    assert scope_ids(opts["scope"], opts["guild"], opts["user"]) is None
