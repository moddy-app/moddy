"""`mod.altguard.link`: a verification link accepting a VPN, for one member.

    pytest tests/test_altguard_vpn_link.py -q
"""

from types import SimpleNamespace

import pytest

from services.altguard_client import AltGuardClient, AltGuardError
from staff.commands.mod.altguard import link as link_module
from staff.commands.mod.altguard._shared import PERMISSION
from staff.commands.mod.altguard.link import AltGuardLinkCommand

URL = "https://verify.example/start/abc"


class Client(AltGuardClient):
    def __init__(self, answer):
        super().__init__(bot=None)
        self.answer, self.sent = answer, []

    async def _post(self, path, payload):
        self.sent.append((path, payload))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def text_of(view) -> str:
    return "\n".join(getattr(c, "content", "") or "" for c in view.walk_children())


@pytest.fixture
def run(monkeypatch):
    async def go(*, answer=None, verified=False, db_fails=False):
        member = SimpleNamespace(id=42, name="refil")
        guild = SimpleNamespace(id=1, name="Serveur")
        module = SimpleNamespace(has_verified_role=lambda m: verified)

        async def target(ctx):
            return guild, member, None

        async def mod(ctx, guild_id):
            return module, None

        async def name(bot, m):
            return "**refil**"

        async def row(guild_id, user_id):
            if db_fails:
                raise RuntimeError("db down")
            return {"inviter_id": 777}

        monkeypatch.setattr(link_module, "resolve_target", target)
        monkeypatch.setattr(link_module, "resolve_module", mod)
        monkeypatch.setattr(link_module, "format_member_name", name)
        sent = []

        async def send(*, view):
            sent.append(view)

        client = Client(answer or {"url": URL, "expires_at": "2027-01-02T20:00:00Z"})
        bot = SimpleNamespace(db=SimpleNamespace(get_altguard_member=row), altguard=client)
        await AltGuardLinkCommand(bot).execute(
            SimpleNamespace(bot=bot, locale="fr", send=send))
        assert len(sent) == 1
        return client, text_of(sent[0])
    return go


async def test_gives_the_link(run):
    client, text = await run()
    assert client.sent == [("/altguard/vpn-link", {
        "discord_user_id": "42", "guild_id": "1", "bot": "moddy", "inviter_id": "777"})]
    assert URL in text and "`42`" in text


async def test_inviter_is_optional(run):
    client, text = await run(db_fails=True)
    assert "inviter_id" not in client.sent[0][1]
    assert URL in text


async def test_nothing_is_created_for_a_verified_member(run):
    client, text = await run(verified=True)
    assert client.sent == []
    assert "déjà vérifié" in text


@pytest.mark.parametrize("answer", [
    AltGuardError("unexpected_status", "HTTP 404"), {"url": URL}])
async def test_a_refusal_is_never_shown_as_a_link(run, answer):
    _client, text = await run(answer=answer)
    assert URL not in text and "unexpected_status" in text


def test_same_permission_as_the_other_altguard_commands():
    assert AltGuardLinkCommand.permission == PERMISSION
