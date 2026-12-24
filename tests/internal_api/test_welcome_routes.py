"""
Tests for the welcome-image routes of the internal API (MDY-214).

PUT/GET/DELETE /welcome/{guild_id}/{entry_id}/background: the backend hands an
uploaded background to the bot, which normalises and stores it. The bot and its
database are stubbed: no Discord connection, no PostgreSQL.
"""

from __future__ import annotations

import hashlib
import io
import types

import pytest

pytest.importorskip("fastapi", reason="fastapi not installed")
pytest.importorskip("httpx", reason="httpx (TestClient) not installed")

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

from core.tools import welcome_image as wimg  # noqa: E402

SECRET = "test-secret"
GUILD_ID = 123456789012345678
ENTRY_ID = "wm_1a2b3c4d"
AUTH = {"Authorization": f"Bearer {SECRET}"}
URL = f"/welcome/{GUILD_ID}/{ENTRY_ID}/background"


def picture(fmt="PNG", size=(640, 480), color=(20, 120, 220)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, fmt)
    return buf.getvalue()


class FakeDB:
    def __init__(self):
        self.rows = {}
        self.fail = None

    async def put_welcome_image(self, guild_id, entry_id, **kw):
        if self.fail:
            raise self.fail
        self.rows[(guild_id, entry_id)] = {"guild_id": guild_id, "entry_id": entry_id, **kw}

    async def get_welcome_image(self, guild_id, entry_id):
        if self.fail:
            raise self.fail
        return self.rows.get((guild_id, entry_id))

    async def delete_welcome_image(self, guild_id, entry_id):
        if self.fail:
            raise self.fail
        return self.rows.pop((guild_id, entry_id), None) is not None


class FakeBot:
    def __init__(self):
        self.db = FakeDB()
        self.config = {"messages": [{"id": ENTRY_ID, "channel_id": 5, "message": "hi"}]}
        self.config_error = None
        self.module_manager = types.SimpleNamespace(get_module_config=self._get_config)

    async def _get_config(self, guild_id, module_id):
        assert module_id == "welcome_channel"
        if self.config_error:
            raise self.config_error
        return self.config if guild_id == GUILD_ID else None


@pytest.fixture
def bot(monkeypatch):
    monkeypatch.setenv("INTERNAL_API_SECRET", SECRET)
    from internal_api import server

    fake = FakeBot()
    monkeypatch.setattr(server, "_bot", fake)
    return fake


@pytest.fixture
def client(bot):
    from internal_api.server import app

    return TestClient(app)


def put(client, body, content_type="image/png", headers=None, url=URL):
    h = {**AUTH, "Content-Type": content_type, **(headers or {})}
    return client.put(url, content=body, headers=h)


# --------------------------------------------------------------------------- #
# Upload
# --------------------------------------------------------------------------- #
def test_upload_stores_a_normalised_jpeg_and_returns_its_id(client, bot):
    resp = put(client, picture(size=(2400, 800)))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    row = bot.db.rows[(GUILD_ID, ENTRY_ID)]
    assert body["ok"] is True and body["sha256"] == row["sha256"]
    assert row["sha256"] == hashlib.sha256(row["data"]).hexdigest()
    assert (body["width"], body["height"]) == (wimg.WIDTH, wimg.HEIGHT)
    assert body["size_bytes"] == len(row["data"]) and body["mime"] == "image/jpeg"
    assert body["path"] == URL
    stored = Image.open(io.BytesIO(row["data"]))
    assert stored.format == "JPEG" and stored.size == (wimg.WIDTH, wimg.HEIGHT)


def test_jpeg_webp_and_gif_uploads_are_accepted(client, bot):
    for fmt, ctype in (("JPEG", "image/jpeg"), ("WEBP", "image/webp"), ("GIF", "image/gif")):
        assert put(client, picture(fmt), ctype).status_code == 200, fmt


def test_actor_header_is_recorded_when_valid(client, bot):
    put(client, picture(), headers={"X-Actor-Id": "4242"})
    assert bot.db.rows[(GUILD_ID, ENTRY_ID)]["created_by"] == 4242
    put(client, picture(), headers={"X-Actor-Id": "not-a-number"})
    assert bot.db.rows[(GUILD_ID, ENTRY_ID)]["created_by"] is None


def test_a_second_upload_replaces_the_first(client, bot):
    first = put(client, picture(color=(255, 0, 0))).json()["sha256"]
    second = put(client, picture(color=(0, 0, 255))).json()["sha256"]
    assert first != second
    assert bot.db.rows[(GUILD_ID, ENTRY_ID)]["sha256"] == second and len(bot.db.rows) == 1


# --------------------------------------------------------------------------- #
# Refusals: format, size, targets, auth
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("ctype", ["application/pdf", "text/plain", "application/json",
                                   "application/octet-stream", ""])
def test_non_image_content_types_are_refused(client, bot, ctype):
    resp = put(client, picture(), ctype)
    assert resp.status_code == 415 and resp.json()["error"] == "unsupported_media_type"
    assert not bot.db.rows


@pytest.mark.parametrize("body", [b"definitely not a picture", b"%PDF-1.4 fake", b"\xff\xd8\xff garbage"])
def test_bytes_that_are_not_a_picture_are_refused_even_with_an_image_type(client, bot, body):
    resp = put(client, body)
    assert resp.status_code == 415 and resp.json()["error"] == "unsupported_image"
    assert not bot.db.rows


def test_empty_body_is_a_bad_request(client, bot):
    resp = put(client, b"")
    assert resp.status_code == 400 and resp.json()["error"] == "empty_body"


def test_oversized_files_are_refused_before_decoding(client, bot, monkeypatch):
    monkeypatch.setattr(wimg, "MAX_UPLOAD_BYTES", 1000)
    called = []
    monkeypatch.setattr(wimg, "prepare_background", lambda raw: called.append(raw))
    resp = put(client, b"x" * 1001)
    assert resp.status_code == 413 and resp.json()["error"] == "too_large"
    assert not called and not bot.db.rows


def test_a_file_exactly_at_the_limit_is_still_read(client, bot, monkeypatch):
    raw = picture()
    monkeypatch.setattr(wimg, "MAX_UPLOAD_BYTES", len(raw))
    assert put(client, raw).status_code == 200


def test_decompression_bomb_is_refused(client, bot):
    buf = io.BytesIO()
    Image.new("1", (9000, 9000)).save(buf, "PNG")
    resp = put(client, buf.getvalue())
    assert resp.status_code == 413 and resp.json()["error"] == "too_many_pixels"
    assert not bot.db.rows


def test_unknown_message_is_refused_so_no_orphan_rows(client, bot):
    resp = put(client, picture(), url=f"/welcome/{GUILD_ID}/wm_unknown/background")
    assert resp.status_code == 404 and resp.json()["error"] == "unknown_entry"
    resp = put(client, picture(), url=f"/welcome/{GUILD_ID + 1}/{ENTRY_ID}/background")
    assert resp.status_code == 404
    assert not bot.db.rows


def test_guild_without_welcome_config_is_refused(client, bot):
    bot.config = None
    assert put(client, picture()).status_code == 404


@pytest.mark.parametrize("url", [
    "/welcome/notanumber/wm_1/background",
    "/welcome/0/wm_1/background",
    f"/welcome/{1 << 64}/wm_1/background",
])
def test_malformed_guild_ids_are_refused(client, url):
    assert put(client, picture(), url=url).status_code == 400


@pytest.mark.parametrize("entry", ["bad id", "a" * 65, "wm.1", "wm%2F1", "wm%00"])
def test_malformed_entry_ids_are_refused(client, entry):
    assert put(client, picture(), url=f"/welcome/{GUILD_ID}/{entry}/background").status_code in (400, 404)


@pytest.mark.parametrize("method", ["put", "get", "delete"])
def test_every_route_needs_the_bearer_secret(client, bot, method):
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": SECRET}):
        resp = getattr(client, method)(URL, headers=headers, **({"content": picture()} if method == "put" else {}))
        assert resp.status_code == 401, (method, headers)
    assert not bot.db.rows


def test_missing_secret_in_the_environment_fails_closed(client, monkeypatch):
    monkeypatch.delenv("INTERNAL_API_SECRET")
    assert put(client, picture()).status_code == 401


def test_bot_not_started_is_a_503(client, monkeypatch):
    from internal_api import server
    monkeypatch.setattr(server, "_bot", None)
    assert put(client, picture()).status_code == 503
    assert client.get(URL, headers=AUTH).status_code == 503


def test_database_failures_are_503_not_500(client, bot):
    bot.db.fail = RuntimeError("db down")
    resp = put(client, picture())
    assert resp.status_code == 503 and resp.json()["error"] == "unavailable"
    assert client.get(URL, headers=AUTH).status_code == 503
    assert client.delete(URL, headers=AUTH).status_code == 503


def test_config_read_failure_is_503(client, bot):
    bot.config_error = RuntimeError("redis down")
    assert put(client, picture()).status_code == 503


# --------------------------------------------------------------------------- #
# Read back + delete: the stored picture stays reachable
# --------------------------------------------------------------------------- #
def test_stored_picture_can_be_read_back_unchanged(client, bot):
    sha = put(client, picture()).json()["sha256"]
    resp = client.get(URL, headers=AUTH)
    assert resp.status_code == 200 and resp.headers["content-type"] == "image/jpeg"
    assert hashlib.sha256(resp.content).hexdigest() == sha
    assert resp.headers["etag"] == f'"{sha}"'
    # Still there on a second read, and the ETag short-circuits unchanged reads.
    assert client.get(URL, headers=AUTH).content == resp.content
    assert client.get(URL, headers={**AUTH, "If-None-Match": f'"{sha}"'}).status_code == 304


def test_nothing_stored_is_a_404(client):
    resp = client.get(URL, headers=AUTH)
    assert resp.status_code == 404 and resp.json()["error"] == "no_background"


def test_delete_is_idempotent(client, bot):
    put(client, picture())
    assert client.delete(URL, headers=AUTH).json() == {"ok": True, "deleted": True}
    assert not bot.db.rows
    assert client.delete(URL, headers=AUTH).json() == {"ok": True, "deleted": False}


def test_an_upload_satisfies_the_bot_config_validation(client, bot):
    """What the route returns is exactly what ``validate_config`` looks for."""
    import asyncio
    from unittest.mock import MagicMock
    import discord
    from modules import welcome_channel as wc

    sha = put(client, picture()).json()["sha256"]
    meta = bot.db.rows[(GUILD_ID, ENTRY_ID)]
    bot.db.get_welcome_image_meta = lambda g, e: _async(bot.db.rows.get((g, e)))
    channel = MagicMock(spec=discord.TextChannel)
    guild = MagicMock()
    guild.id = GUILD_ID
    guild.get_channel.return_value = channel
    guild.me = None
    bot.get_guild = lambda gid: guild
    module = wc.WelcomeChannelModule(bot, GUILD_ID)
    entry = {"id": ENTRY_ID, "channel_id": 5, "message": "hi", "image": {
        "enabled": True, "background_type": "image", "background_image": sha}}
    ok, error = asyncio.run(module.validate_config({"messages": [entry]}))
    assert ok, error
    entry["image"]["background_image"] = "0" * 64
    assert not asyncio.run(module.validate_config({"messages": [entry]}))[0]
    assert meta["sha256"] == sha


async def _async(value):
    return value
