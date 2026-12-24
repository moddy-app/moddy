"""/team page: what may be written on a public page, and who may write it."""

import asyncio
import io
from types import SimpleNamespace

import pytest
from PIL import Image

from core.teampage import profile as rules
from core.tools.media_errors import MediaError
from staff.commands.team import page
from utils import staff_permissions
from utils.i18n import t
from utils.staff_permissions import StaffPermissionManager

ADMIN, MANAGER, TESTER, SUPPORT, NOBODY = 1, 2, 3, 4, 5


def run(coro):
    return asyncio.run(coro)


def _picture(size=(900, 900), mode="RGBA"):
    out = io.BytesIO()
    Image.new(mode, size, (10, 20, 30, 0) if mode == "RGBA" else (10, 20, 30)).save(out, "PNG")
    return out.getvalue()


@pytest.mark.parametrize("value, expected", [
    ("Lyven", "lyven"), ("juju_1-x", "juju_1-x"), ("a", None), ("-x", None), ("a b", None),
    ("member", None), ("index", None), ("a.b", None), ("é" * 3, None), ("x" * 33, None),
])
def test_slug(value, expected):
    assert rules.normalize_slug(value) == expected


def test_links_keep_only_https_addresses():
    parsed = rules.parse_links(
        "GitHub | https://github.com/x\n\nhttps://www.example.org/a\n"
        "bad | http://example.org\njs | javascript:alert(1)\nhttps://moddy.app@evil.test/")
    assert parsed.links == [
        {"label": "GitHub", "url": "https://github.com/x"},
        {"label": "example.org", "url": "https://www.example.org/a"},
    ]
    assert len(parsed.rejected) == 3 and not parsed.too_many
    assert rules.parse_links(rules.format_links(parsed.links)).links == parsed.links


def test_links_are_limited():
    parsed = rules.parse_links("\n".join(f"https://a{i}.example.org" for i in range(7)))
    assert len(parsed.links) == rules.MAX_LINKS and parsed.too_many


def test_banner_is_cropped_and_flattened():
    banner = rules.prepare_banner(_picture())
    image = Image.open(io.BytesIO(banner.data))
    assert image.format == "JPEG" and image.size == (rules.BANNER_WIDTH, rules.BANNER_HEIGHT)
    assert image.getpixel((5, 5)) == (255, 255, 255)  # transparency is not black
    assert len(banner.sha256) == 64


@pytest.mark.parametrize("raw", [b"", b"not a picture", b"x" * (rules.MAX_UPLOAD_BYTES + 1)])
def test_banner_refuses_what_is_not_a_picture(raw):
    with pytest.raises(MediaError):
        rules.prepare_banner(raw)


# --- who may edit, and what gets saved ------------------------------------

class _DB:
    def __init__(self, roles):
        self.roles, self.profiles, self.banner = roles, {}, None

    async def get_staff_permissions(self, user_id):
        return {"roles": self.roles.get(user_id, []), "role_permissions": {}, "denied_commands": []}

    async def get_all_staff_members(self):
        return [{"user_id": uid} for uid in self.roles]

    async def get_staff_profile(self, user_id):
        return self.profiles.get(user_id)

    async def get_staff_profile_slug_owner(self, slug):
        return next((uid for uid, p in self.profiles.items() if p["slug"] == slug), None)

    async def save_staff_profile(self, user_id, **fields):
        self.profiles[user_id] = fields

    async def set_staff_banner(self, user_id, **fields):
        self.banner = fields


@pytest.fixture
def bot(monkeypatch):
    roles = {ADMIN: ["Admin"], MANAGER: ["Manager"], TESTER: ["Tester"], SUPPORT: ["Support"]}
    users = {uid: SimpleNamespace(id=uid, name=f"user{uid}", display_name=f"User {uid}")
             for uid in (*roles, NOBODY)}
    fake = SimpleNamespace(db=_DB(roles), is_developer=lambda _: False, get_user=users.get)
    monkeypatch.setattr(staff_permissions, "staff_permissions", StaffPermissionManager(fake))
    return fake


@pytest.mark.parametrize("modifier, target, allowed", [
    (SUPPORT, SUPPORT, True),
    (SUPPORT, TESTER, False),     # only a Manager edits someone else
    (MANAGER, TESTER, True),      # a badge-only member gets a page that way
    (MANAGER, ADMIN, False),      # never above yourself
    (ADMIN, MANAGER, True),
    (MANAGER, NOBODY, False),     # not in the team: no page
    (NOBODY, NOBODY, False),
])
def test_who_may_edit(bot, modifier, target, allowed):
    assert run(page.can_edit(bot, modifier, target)) is allowed


def _save(bot, **values):
    fields = {"address": "", "name": "", "bio": "", "links": "", "files": [], **values}
    return [key for key, _ in run(page.save_page(bot, SUPPORT, SUPPORT, username="user4", **fields))]


def test_saving_a_page(bot):
    assert _save(bot, address="Lyven", name=" Lyven ", bio="Hello",
                 links="https://example.org") == []
    saved = bot.db.profiles[SUPPORT]
    assert (saved["slug"], saved["display_name"], saved["bio"]) == ("lyven", "Lyven", "Hello")
    # The username as address is the default: nothing to store.
    assert _save(bot, address="user4") == []
    assert bot.db.profiles[SUPPORT]["slug"] is None


def test_an_address_cannot_be_taken_from_someone(bot):
    bot.db.profiles[ADMIN] = {"slug": "boss"}
    assert _save(bot, address="boss") == ["slug_taken"]
    assert _save(bot, address="user1") == ["slug_taken"]  # their username
    assert _save(bot, address="a b") == ["slug_invalid"]
    assert bot.db.profiles[SUPPORT]["slug"] is None


def test_refused_links_do_not_erase_the_stored_ones(bot):
    _save(bot, links="https://example.org")
    assert _save(bot, links="http://example.org", bio="new") == ["link_invalid"]
    saved = bot.db.profiles[SUPPORT]
    assert saved["bio"] == "new" and saved["links"][0]["url"] == "https://example.org"


def test_banner_upload(bot):
    async def read():
        return _picture(mode="RGB")

    assert _save(bot, files=[SimpleNamespace(size=100, read=read)]) == []
    assert bot.db.banner["data"].startswith(b"\xff\xd8\xff")
    too_big = SimpleNamespace(size=rules.MAX_UPLOAD_BYTES + 1, read=read)
    assert _save(bot, files=[too_big]) == ["banner"]


@pytest.mark.parametrize("locale", ["fr", "en-US", "es-ES", "pt-BR", "de"])
def test_card_and_modal_are_translated(locale):
    user = SimpleNamespace(id=SUPPORT, name="user4", display_name="User 4")
    profile = {"slug": "lyven", "bio": "Hi @everyone", "banner_sha256": "a" * 64,
               "links": [{"label": "Site", "url": "https://example.org"}]}

    async def build():
        return (page.StaffPageCard(user, profile, modifier_id=SUPPORT, locale=locale),
                page.StaffPageModal(user, profile, modifier_id=SUPPORT, locale=locale))

    card, modal = run(build())
    text = "\n".join(c.content for c in card.walk_children() if hasattr(c, "content"))
    assert "/team/lyven" in text and "@everyone" not in text
    assert "staff.team.page" not in text
    assert len(modal.children) == 5
    for key in ("slug_invalid", "slug_taken", "link_invalid", "too_many_links", "banner"):
        assert "staff.team.page" not in t(f"staff.team.page.errors.{key}", locale=locale)
