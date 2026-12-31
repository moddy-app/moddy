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
    assert http.get(url, headers=AUTH).json() == {"ok": True, "present": True, "transfer": None,
                                                    "details": {}}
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


def test_manage_staff_acts_without_being_on_the_server(api):
    http, _, _ = api
    url = f"/manage-migration/{GUILD}"
    who = {"actorId": str(MEMBER)}
    assert http.post(url, headers=AUTH, json={**who, "staff": "yes"}).status_code == 403
    started = http.post(url, headers=AUTH, json={**who, "staff": True})
    assert started.json()["transfer"]["actorId"] == str(MEMBER)
    assert http.post(url + "/finish", headers=AUTH, json={**who, "staff": True}).status_code == 202
    assert http.post(url + "/cancel", headers=AUTH, json=who).status_code == 403
    assert http.post(url + "/cancel", headers=AUTH, json={**who, "staff": True}).status_code == 200


def test_details_say_what_did_not_move(api):
    http, service, bot = api
    http.post(f"/manage-migration/{GUILD}", headers=AUTH, json={"actorId": str(ADMIN)})
    bot.db.manage_migrations.rows[0]["report"]["modules"]["logs"] = {
        "moved": {}, "missing": [{"code": "module_failed", "params": {}}]}
    details = http.get(f"/manage-migration/{GUILD}", headers=AUTH).json()["details"]
    assert details["logs"] == ["Une erreur a interrompu ce module."]


def test_refusals(api):
    http, _, _ = api
    url = f"/manage-migration/{GUILD}"
    forbidden = http.post(url, headers=AUTH, json={"actorId": str(MEMBER)})
    assert (forbidden.status_code, forbidden.json()) == (403, {"ok": False, "error": "forbidden"})
    absent = http.post("/manage-migration/5", headers=AUTH, json={"actorId": str(ADMIN)})
    assert (absent.status_code, absent.json()["error"]) == (404, "moddy_absent")
    many = http.post("/manage-migration/lookup", headers=AUTH, json={"guildIds": ["1"] * 201})
    assert many.status_code == 400


def test_the_note_of_the_team_is_checked(api):
    http, _, _ = api
    url, who = f"/manage-migration/{GUILD}", {"actorId": str(ADMIN)}
    for note in (3, "x" * 601):
        answer = http.post(url, headers=AUTH, json={**who, "note": note})
        assert (answer.status_code, answer.json()["error"]) == (400, "invalid_note")
    assert http.post(url, headers=AUTH, json={**who, "note": "Hello"}).status_code == 202
