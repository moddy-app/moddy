"""internal_api/routes/manage_migration.py."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import internal_api.server as server
from internal_api.routes.manage_migration import router

from .service_fakes import ADMIN, GUILD, MEMBER, build

SECRET = "s3cret"
AUTH = {"Authorization": f"Bearer {SECRET}"}


@pytest.fixture
def api(monkeypatch):
    service, bot, client = build(monkeypatch)
    bot.is_ready = lambda: True
    monkeypatch.setenv("MANAGE_MIGRATION_SECRET", SECRET)
    monkeypatch.setattr(server, "get_bot", lambda: bot)
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as http:
        yield http, service, bot


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer nope"},
                                     {"Authorization": SECRET}])
def test_bad_secret(api, headers):
    http, _, _ = api
    assert http.get(f"/manage-migration/{GUILD}", headers=headers).status_code == 401


def test_flag_off_or_no_secret_is_404(api, monkeypatch):
    http, service, _ = api
    service.enabled = False
    assert http.get(f"/manage-migration/{GUILD}", headers=AUTH).status_code == 404
    service.enabled = True
    monkeypatch.delenv("MANAGE_MIGRATION_SECRET")
    assert http.get(f"/manage-migration/{GUILD}", headers=AUTH).status_code == 404


def test_start_read_cancel(api):
    http, _, _ = api
    url = f"/manage-migration/{GUILD}"
    assert http.get(url, headers=AUTH).json() == {"ok": True, "present": True, "transfer": None}
    started = http.post(url, headers=AUTH, json={"actorId": str(ADMIN)})
    assert started.status_code == 202 and started.json()["transfer"]["origin"] == "manage"
    assert http.get(url, headers=AUTH).json()["transfer"]["state"] == "done"
    lookup = http.get(url + "/lookup", headers=AUTH).json()
    assert lookup["configuredModules"] == ["welcome", "logs"]
    bulk = http.post("/manage-migration/lookup", headers=AUTH,
                     json={"guildIds": [str(GUILD), "5"]}).json()
    assert bulk["guilds"]["5"] == {"present": False, "transfer": None}
    cancelled = http.post(url + "/cancel", headers=AUTH, json={"actorId": str(ADMIN)})
    assert cancelled.json()["transfer"]["state"] == "cancelled"


def test_refusals(api):
    http, _, _ = api
    url = f"/manage-migration/{GUILD}"
    forbidden = http.post(url, headers=AUTH, json={"actorId": str(MEMBER)})
    assert (forbidden.status_code, forbidden.json()) == (403, {"ok": False, "error": "forbidden"})
    absent = http.post("/manage-migration/5", headers=AUTH, json={"actorId": str(ADMIN)})
    assert (absent.status_code, absent.json()["error"]) == (404, "moddy_absent")
    many = http.post("/manage-migration/lookup", headers=AUTH, json={"guildIds": ["1"] * 201})
    assert many.status_code == 400
