"""Internal staff roles: what each one grants, and its badge."""

import asyncio
from types import SimpleNamespace

import pytest

from db.repositories.staff import StaffRepository
from staff.commands.manage import staff as staff_panel
from staff.commands.manage.staff import ASSIGNABLE_ROLES
from utils import staff_badges, staff_permissions
from utils.app_emojis import ASSETS
from utils.staff_permissions import CommandType, StaffPermissionManager, StaffRole
from utils.staff_role_permissions import BADGE_ONLY_ROLES, get_role_display_name

ADMIN, MANAGER, BADGE_ONLY, NOBODY, DEVELOPER = 1, 2, 3, 4, 5


def run(coro):
    return asyncio.run(coro)


def _manager(roles_by_user):
    async def get_staff_permissions(user_id):
        return {"roles": roles_by_user.get(user_id, []), "denied_commands": [],
                "role_permissions": {}}

    bot = SimpleNamespace(
        db=SimpleNamespace(get_staff_permissions=get_staff_permissions),
        is_developer=lambda user_id: user_id == DEVELOPER,
    )
    return StaffPermissionManager(bot)


@pytest.fixture
def perms():
    return _manager({
        ADMIN: ["Docs", "Admin"],
        MANAGER: ["Manager"],
        BADGE_ONLY: sorted(BADGE_ONLY_ROLES),
    })


# Their pictures are still to be provided: no badge rather than a borrowed one.
AWAITING_PICTURE = {"Product_Manager", "Team_Manager", "Community_Manager"}


def test_every_role_has_a_name_and_a_badge_picture():
    for role in StaffRole:
        assert get_role_display_name(role.value)
        if role.value in AWAITING_PICTURE:
            continue
        name = staff_badges.ROLE_BADGE_NAMES[role.value]
        assert (ASSETS / "staff" / f"{name}.png").is_file(), name
    assert set(StaffRole) == set(ASSIGNABLE_ROLES)
    assert len(ASSIGNABLE_ROLES) <= 25  # one select


def test_badge_only_roles_grant_nothing(perms):
    assert run(perms.get_user_roles(BADGE_ONLY)) == []
    for command_type in CommandType:
        assert run(perms.can_use_command_type(BADGE_ONLY, command_type)) is False


def test_only_the_developer_team_gives_the_developer_role(perms):
    assert StaffRole.DEV in ASSIGNABLE_ROLES
    for modifier in (ADMIN, MANAGER, NOBODY):
        assert not run(perms.can_assign_role(modifier, StaffRole.DEV))
    assert run(perms.can_assign_role(DEVELOPER, StaffRole.DEV))


def test_a_developer_role_given_by_hand_works(monkeypatch):
    perms = _manager({NOBODY: ["Dev"]})
    assert run(perms.can_use_command_type(NOBODY, CommandType.DEV))
    assert not run(perms.can_use_command_type(NOBODY, CommandType.MANAGEMENT))
    assert not run(perms.can_assign_role(NOBODY, StaffRole.DEV))
    monkeypatch.setattr(staff_permissions, "staff_permissions", perms)
    assert run(staff_permissions.has_staff_node(perms.bot, NOBODY, "flex"))


@pytest.mark.parametrize("modifier, kept, refused", [
    (MANAGER, [], True),
    (MANAGER, [StaffRole.DEV], False),
    (DEVELOPER, [], False),
])
def test_removing_the_developer_role_is_restricted(monkeypatch, perms, modifier, kept, refused):
    sent = []

    async def send_message(text, **_):
        sent.append(text)

    monkeypatch.setattr(staff_panel, "staff_permissions", perms)
    interaction = SimpleNamespace(
        response=SimpleNamespace(send_message=send_message),
        user=SimpleNamespace(id=modifier), locale="en-US",
    )
    assert run(staff_panel._reject_if_cannot_remove(interaction, modifier, ["Dev"], kept)) is refused
    assert bool(sent) is refused


def test_an_admin_is_a_manager_and_more(perms):
    assert run(perms.get_user_roles(ADMIN)) == [StaffRole.ADMIN, StaffRole.MANAGER]
    assert run(perms.can_use_command_type(ADMIN, CommandType.MANAGEMENT))
    assert run(perms.can_modify_user(ADMIN, MANAGER))
    assert not run(perms.can_modify_user(MANAGER, ADMIN))


def test_only_the_developer_team_names_admins(perms):
    for modifier in (ADMIN, MANAGER, NOBODY):
        assert not run(perms.can_assign_role(modifier, StaffRole.ADMIN))
    assert run(perms.can_assign_role(DEVELOPER, StaffRole.ADMIN))
    assert run(perms.can_assign_role(MANAGER, StaffRole.TESTER))
    assert not run(perms.can_assign_role(NOBODY, StaffRole.TESTER))


@pytest.mark.parametrize("roles, team", [
    (["Moderator"], True),
    (["Docs", "Support"], True),
    (["Docs", "Team"], None),
    (["Recruit"], None),
])
def test_team_attribute_only_for_roles_that_grant_something(roles, team):
    written = []

    class Repository(StaffRepository):
        def __init__(self):
            async def execute(*args):
                pass

            class Acquire:
                async def __aenter__(self):
                    return SimpleNamespace(execute=execute)

                async def __aexit__(self, *exc):
                    return False

            self.pool = SimpleNamespace(acquire=Acquire)

        async def set_attribute(self, kind, user_id, attribute, value, *args):
            written.append((attribute, value))

    run(Repository().set_staff_roles(7, roles, 1))

    assert written == [("TEAM", team)]


def test_badges_come_from_the_application_emojis(monkeypatch):
    monkeypatch.setattr(staff_badges, "_loaded", {})
    assert staff_badges.role_badge("Admin") == ""

    async def fetch_application_emojis():
        return []

    async def create_application_emoji(*, name, image):
        assert image.startswith(b"\x89PNG")
        return f"<:{name}:1>"

    run(staff_badges.load(SimpleNamespace(
        fetch_application_emojis=fetch_application_emojis,
        create_application_emoji=create_application_emoji,
    )))

    assert staff_badges.role_badge("Admin") == "<:Admin:1>"
    # No picture yet: no badge rather than another role's.
    assert staff_badges.role_badge("Team_Manager") == ""
    assert staff_badges.role_badge("Unknown") == ""


def test_the_old_staff_badges_are_gone():
    from utils import emojis

    old = ("dev_badge", "manager_badge", "moddyteam_badge", "moderator_badge",
           "supportagent_badge", "comunication_badge", "supervisor_badge")
    source = open(emojis.__file__, encoding="utf-8").read()
    assert not [name for name in old if name in source]
    for role in staff_badges.ATTRIBUTE_ROLES.values():
        assert role in staff_badges.ROLE_BADGE_NAMES or role in AWAITING_PICTURE


def test_the_supervisor_roles_are_renamed_with_their_permissions():
    from db.repositories.staff import rename_roles

    roles, permissions = rename_roles(
        ["Supervisor_Mod", "Supervisor_Sup", "Docs"],
        {"common": ["flex"], "Supervisor_Mod": ["case_view"], "Supervisor_Sup": ["ticket_view"]},
    )

    assert roles == ["Team_Manager", "Docs"]
    assert permissions == {"common": ["flex"], "Team_Manager": ["case_view", "ticket_view"]}
    assert rename_roles(roles, permissions) == (roles, permissions)


def test_only_the_rows_holding_an_old_role_are_rewritten():
    from db.repositories.staff import StaffRepository

    written = []

    class Connection:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def execute(self, _query, *values):
            written.append(values)

    repository = StaffRepository()
    repository.pool = SimpleNamespace(acquire=Connection)

    async def members():
        return [
            {"user_id": 1, "roles": ["Supervisor_Com"], "role_permissions": {}},
            {"user_id": 2, "roles": ["Manager"], "role_permissions": {}},
        ]

    repository.get_all_staff_members = members
    run(repository.migrate_staff_roles())

    assert written == [(1, '["Community_Manager"]', "{}")]


def test_the_new_roles_fit_the_staff_panel():
    from utils.staff_role_permissions import ROLE_PERMISSIONS_MAP

    # A Discord select holds 25 options at most.
    assert all(len(nodes) <= 25 for nodes in ROLE_PERMISSIONS_MAP.values())
    assert "Product_Manager" in BADGE_ONLY_ROLES
    assert "Product_Manager" not in ROLE_PERMISSIONS_MAP
