"""POST /hotpatch: only a signed, fresh, never-seen request for this bot runs."""

import base64
import json
import time
import types
import uuid

import pytest

pytest.importorskip("fastapi", reason="fastapi not installed")
pytest.importorskip("httpx", reason="httpx (TestClient) not installed")

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from internal_api import server  # noqa: E402
from internal_api.routes import hotpatch  # noqa: E402

KEY = Ed25519PrivateKey.generate()


@pytest.fixture
def http(monkeypatch):
    public = base64.b64encode(KEY.public_key().public_bytes_raw()).decode()
    monkeypatch.setenv("HOTPATCH_PUBLIC_KEY", public)
    monkeypatch.setattr(hotpatch, "_STARTED", time.time() - 300)
    monkeypatch.setattr(server, "_bot", types.SimpleNamespace(is_ready=lambda: True, value=41))
    return TestClient(server.app)


def send(http, code="return bot.value + 1", key=KEY, raw=None, **fields):
    body = raw or json.dumps({"target": "moddy", "ts": time.time(), "nonce": uuid.uuid4().hex,
                              "name": "test", "code": code, **fields}).encode()
    signature = base64.b64encode(key.sign(body)).decode()
    return body, http.post("/hotpatch", content=body, headers={"X-Signature": signature})


def test_runs_a_signed_patch(http):
    _, answer = send(http, "import asyncio\nawait asyncio.sleep(0)\nprint('''a\nb''')\nreturn bot.value + 1")
    assert answer.json() == {"ok": True, "result": "42", "output": "a\nb\n", "error": None}


def test_an_error_is_returned_not_raised(http):
    for code in ("1 / 0", "not python ("):
        _, answer = send(http, code)
        assert answer.status_code == 200 and answer.json()["ok"] is False


def test_everything_else_looks_like_a_missing_route(http, monkeypatch):
    refused = [
        send(http, key=Ed25519PrivateKey.generate()),
        send(http, target="manage"),
        send(http, ts=time.time() - 90),
        send(http, ts=time.time() + 90),
        send(http, nonce="short"),
        send(http, raw=b"[]"),
        send(http, raw=b"nope"),
    ]
    body, first = send(http)
    assert first.status_code == 200
    refused.append(send(http, raw=body))  # replayed
    monkeypatch.setattr(hotpatch, "_STARTED", time.time() + 5)
    refused.append(send(http))  # signed before this process started
    monkeypatch.setattr(hotpatch, "_STARTED", 0)
    assert http.post("/hotpatch", content=b"{}").status_code == 404
    monkeypatch.delenv("HOTPATCH_PUBLIC_KEY")
    refused.append(send(http))
    assert {answer.status_code for _, answer in refused} == {404}


OLD = '''
LIMIT = 1
TABLE = {"a": 1}
def helper(): return "old" + str(LIMIT)
class Base:
    def hello(self): return "base"
class Thing(Base):
    def run(self): return helper()
    def hello(self): return super().hello() + " old"
    @staticmethod
    def fixed(): return 1
'''
NEW = '''
LIMIT = 2
TABLE = {"a": 2}
def helper(): return "new" + str(LIMIT) + extra()
def extra(): return "!" + str(LIMIT)
class Base:
    def hello(self): return "base"
class Thing(Base):
    def run(self, times=2): return helper() * times
    def hello(self): return super().hello() + " new"
    @staticmethod
    def fixed(): return 2
    def more(self): return extra()
'''


def test_apply_source_updates_what_is_already_in_use():
    module = types.ModuleType("patched_module")
    exec(OLD, module.__dict__)
    thing, helper = module.Thing(), module.helper  # taken before the patch
    report = hotpatch.apply_source(module, NEW)
    assert helper() == "new2!2"
    assert (thing.run(), thing.hello(), thing.fixed(), thing.more()) == (
        "new2!2new2!2", "base new", 2, "!2")
    assert report["left"] == ["TABLE"]  # reported: a restart brings it
    assert "Thing.more" in report["added"]
