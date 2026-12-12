"""Server actions: channels, roles, overwrites, pins, announcements (P2-04).

Declared once (``actions/``), run through the runner like every action: the
Guard checks the requester's and the bot's permissions **where Discord
checks them** (``channel_param`` = the channel the action is about,
``docs/guides/DISCORD_PERMISSIONS.md`` §3) and the hierarchy of every
``targets`` parameter; a shade's request also goes through the policy, the
isolated judge (``HIGH``+) and the server's confirmation mode (P2-01).

| Action | Risk | Undo |
|---|---|---|
| ``channels.create`` | MEDIUM | ``channels.undo_create`` (only if nothing was posted) |
| ``channels.edit`` | MEDIUM | ``channels.revert_edit`` |
| ``channels.delete`` | CRITICAL, always confirmed | ``channels.restore`` (messages lost) |
| ``channels.set_permissions`` | HIGH (CRITICAL, always confirmed, for @everyone = the server id) | ``channels.revert_permissions`` |
| ``roles.create`` | MEDIUM (no permission) | ``roles.undo_create`` (only if nobody has it) |
| ``roles.edit`` | HIGH (CRITICAL with a dangerous permission) | ``roles.revert_edit`` |
| ``roles.delete`` | CRITICAL, always confirmed | ``roles.restore`` (permissions, members, overwrites) |
| ``roles.assign`` / ``roles.remove`` | HIGH (CRITICAL for a dangerous role) | each other |
| ``roles.find`` | READ (shade only: a role named in words → its id) | — |
| ``members.find`` | READ (shade only: a member named in words → their id) | — |
| ``messages.pin`` / ``messages.unpin`` | LOW | each other |
| ``messages.announce`` | MEDIUM (HIGH with a mass mention) | — (a ping cannot be taken back) |

Rules held by the code, never by the model:

- **RL-02**: a requester never grants or removes a permission they do not
  hold themselves (roles, overwrites); ``administrator`` is never granted;
  ``manage_roles`` is never put in a channel overwrite (Discord: guild
  administrators only).
- **Deletions** keep a snapshot good enough to recreate (name, position,
  overwrites, permissions, members); what cannot be recreated (the messages
  of a deleted channel, the old ids) is said in ``data.note`` and makes the
  action ``CRITICAL`` + always confirmed.
- **Pins** (PLAN §6.4 bis): no link / invite unless its author is staff, the
  message must pass the output moderation, no pin in a staff / confidential
  / private channel for a non-staff requester, a shade pins on its own only
  when ``pins.on_own`` is on and under ``pins.max_per_channel_day``, and
  unpins on its own only what it pinned (``action_runs``). A full channel
  is never tidied by the shade: it tells the staff (Discord error 30003, no
  hard-coded number).
- **Mass mentions** (PLAN §10.2 bis): only in ``messages.announce``, an
  explicit parameter, written by the requester in their own words
  (``ctx.origin``), checked **in the target channel**: ``@everyone`` /
  ``@here`` need ``mention_everyone``; a role needs it too unless the role
  is mentionable; the bot needs the same; ``allowed_mentions`` is opened for
  that one message only; at most :data:`MASS_MENTIONS_PER_CHANNEL_DAY` per
  channel and day.
- A run raised to ``CRITICAL`` by ``risk_for`` is always confirmed too
  (``runner.effective_spec``).
- Every Discord call carries ``reason=runner.audit_reason(ctx)``.
"""

from __future__ import annotations

from actions.registry import action
from actions.spec import ActionContext, LazyParams, Risk
from actions.undo import UNDO_SURFACES, UndoParams


SNAPSHOT_VERSION = 1

#: PLAN §10.2 bis "plafond de mentions de masse par salon et par jour".
MASS_MENTIONS_PER_CHANNEL_DAY = 3
#: Discord's "maximum number of pins reached" (the limit itself is not coded).
PINS_FULL_CODE = 30003

#: Members re-given a recreated role, overwrites put back (bounded snapshots).
SNAPSHOT_MAX_MEMBERS = 250
SNAPSHOT_MAX_OVERWRITES = 100

#: Never granted by a shade, whoever asks (rule 12 spirit, RL-02).
NEVER_GRANTED = frozenset({"administrator"})
#: Discord: "Setting MANAGE_ROLES permission in channels is only possible
#: for guild administrators".
NEVER_IN_OVERWRITE = frozenset({"administrator", "manage_roles"})
#: A role holding one of these is a staff role: giving it, or granting one
#: of these, is ``CRITICAL`` (PLAN §6.2: "permissions").
DANGEROUS_PERMISSIONS = frozenset({
    "administrator", "manage_guild", "manage_roles", "manage_channels", "ban_members",
    "kick_members", "moderate_members", "manage_webhooks", "manage_messages",
    "mention_everyone", "manage_nicknames", "manage_guild_expressions", "manage_events",
    "manage_threads", "view_audit_log",
})


CHANNEL_KEYWORDS = ("salon", "channel", "canal", "kanal", "catégorie", "categorie",
                    "category", "categoría", "kategorie", "vocal", "voice")
#: A channel's own slowmode is a channel edit (channels.edit, slowmode_seconds).
SLOWMODE_KEYWORDS = ("slowmode", "slow mode", "slow-mode", "mode lent", "modo lento",
                     "langsam", "cooldown", "délai entre", "delai entre")
ROLE_KEYWORDS = ("rôle", "role", "rol ", "rolle", "função", "cargo")
#: Giving / taking a role: the verbs alone ("attribue-le à moi") say it.
ASSIGN_KEYWORDS = ("attribu", "assign", "asigna", "atribu", "zuweis", "vergib", "vergeb")
UNASSIGN_KEYWORDS = ("retire", "unassign", "quita", "entzieh")
PERM_KEYWORDS = ("permission", "permiso", "permissão", "berechtigung", "privé", "private",
                 "accès", "access", "acceso", "acesso", "zugriff")
#: A member named in words: whatever is done to them needs their id first.
MEMBER_KEYWORDS = ("pseudo", "nickname", "apodo", "apelido", "spitzname", "qui est",
                   "who is", "quién es", "quem é", "wer ist")
PIN_KEYWORDS = ("épingl", "epingl", "pin", "anclar", "fijar", "fixar", "anheft")
ANNOUNCE_KEYWORDS = ("annonce", "announce", "anuncia", "anúncio", "ankündig", "everyone",
                     "@here", "ping", "mention", "préviens", "notify")


# --------------------------------------------------------------------------- #
# Parameters (services/server_action_params.py, imported on first use)
# --------------------------------------------------------------------------- #

def _params(name: str) -> LazyParams:
    return LazyParams("services.server_action_params", name)


CreateChannelParams = _params("CreateChannelParams")
EditChannelParams = _params("EditChannelParams")
ChannelParams = _params("ChannelParams")
SetPermissionsParams = _params("SetPermissionsParams")
CreateRoleParams = _params("CreateRoleParams")
EditRoleParams = _params("EditRoleParams")
RoleParams = _params("RoleParams")
MemberRoleParams = _params("MemberRoleParams")
FindRoleParams = _params("FindRoleParams")
FindMemberParams = _params("FindMemberParams")
PinParams = _params("PinParams")
AnnounceParams = _params("AnnounceParams")


#: Words that make a mass mention explicit in the requester's own message.
#: The literal mention, or the plain word in the five languages.
EVERYONE_WORDS = ("@everyone", "everyone", "tout le monde", "todo el mundo", "todo mundo")
HERE_WORDS = ("@here",)


# --------------------------------------------------------------------------- #
# Declarations (the handlers live in services/server_actions_impl.py)
# --------------------------------------------------------------------------- #

def _lazy(name: str):
    """A handler that imports the implementation on its first call."""

    async def handler(ctx: ActionContext, params):
        from services import server_actions_impl as impl

        return await getattr(impl, name)(ctx, params)

    handler.__name__ = handler.__qualname__ = name
    return handler


def _lazy_risk(name: str):
    def risk_for(ctx: ActionContext, params) -> Risk:
        from services import server_actions_impl as impl

        return getattr(impl, name)(ctx, params)

    risk_for.__name__ = name
    return risk_for


_CHANNEL = dict(module=None, keywords=CHANNEL_KEYWORDS)
_ROLE = dict(module=None, keywords=ROLE_KEYWORDS)
_PIN = dict(module=None, member_perms=("pin_messages",),
            bot_perms=("pin_messages", "read_message_history"), scope="channel",
            channel_param="channel_id", initiative=True, undo_params="same",
            keywords=PIN_KEYWORDS)

action("channels.create", params=CreateChannelParams, risk=Risk.MEDIUM,
        member_perms=("manage_channels",), bot_perms=("manage_channels",), scope="guild",
        channel_param="category_id", undo="channels.undo_create", **_CHANNEL)(_lazy("create_channel"))
action("channels.undo_create", params=UndoParams, risk=Risk.MEDIUM,
        surfaces=UNDO_SURFACES, **_CHANNEL)(_lazy("undo_create_channel"))
action("channels.edit", params=EditChannelParams, risk=Risk.MEDIUM,
        member_perms=("manage_channels",), bot_perms=("manage_channels",), scope="channel",
        channel_param="channel_id", undo="channels.revert_edit", module=None,
        keywords=CHANNEL_KEYWORDS + SLOWMODE_KEYWORDS)(_lazy("edit_channel"))
action("channels.revert_edit", params=UndoParams, risk=Risk.MEDIUM,
        surfaces=UNDO_SURFACES, **_CHANNEL)(_lazy("revert_channel_edit"))
action("channels.delete", params=ChannelParams, risk=Risk.CRITICAL, always_confirm=True,
        member_perms=("manage_channels",), bot_perms=("manage_channels",), scope="channel",
        channel_param="channel_id", undo="channels.restore", **_CHANNEL)(_lazy("delete_channel"))
action("channels.restore", params=UndoParams, risk=Risk.MEDIUM, surfaces=UNDO_SURFACES,
        timeout_s=30.0, **_CHANNEL)(_lazy("restore_channel"))
action("channels.set_permissions", params=SetPermissionsParams, risk=Risk.HIGH,
       risk_for=_lazy_risk("_everyone_risk"),
        member_perms=("manage_roles",), bot_perms=("manage_roles",), scope="channel",
        channel_param="channel_id", targets=("target_id",),
        undo="channels.revert_permissions", module=None,
        keywords=CHANNEL_KEYWORDS + PERM_KEYWORDS)(_lazy("set_channel_permissions"))
action("channels.revert_permissions", params=UndoParams, risk=Risk.HIGH,
        surfaces=UNDO_SURFACES, **_CHANNEL)(_lazy("revert_channel_permissions"))
action("roles.create", params=CreateRoleParams, risk=Risk.MEDIUM,
        member_perms=("manage_roles",), bot_perms=("manage_roles",), scope="guild",
        undo="roles.undo_create", **_ROLE)(_lazy("create_role"))
action("roles.undo_create", params=UndoParams, risk=Risk.HIGH, surfaces=UNDO_SURFACES, **_ROLE)(_lazy("undo_create_role"))
action("roles.edit", params=EditRoleParams, risk=Risk.HIGH, risk_for=_lazy_risk("_dangerous_grant"),
        member_perms=("manage_roles",), bot_perms=("manage_roles",), scope="guild",
        targets=("role_id",), undo="roles.revert_edit",
        module=None, keywords=ROLE_KEYWORDS + PERM_KEYWORDS)(_lazy("edit_role"))
action("roles.revert_edit", params=UndoParams, risk=Risk.HIGH, surfaces=UNDO_SURFACES, **_ROLE)(_lazy("revert_role_edit"))
action("roles.delete", params=RoleParams, risk=Risk.CRITICAL, always_confirm=True,
        member_perms=("manage_roles",), bot_perms=("manage_roles",), scope="guild",
        targets=("role_id",), undo="roles.restore", **_ROLE)(_lazy("delete_role"))
action("roles.restore", params=UndoParams, risk=Risk.HIGH, surfaces=UNDO_SURFACES,
        timeout_s=150.0, **_ROLE)(_lazy("restore_role"))
# READ: role names and ids are what every member sees in the member list. The
# shade needs an id to give / edit / remove a role the member named in words.
action("roles.find", params=FindRoleParams, risk=Risk.READ, surfaces=("shade",),
        module=None, keywords=ROLE_KEYWORDS + ASSIGN_KEYWORDS + UNASSIGN_KEYWORDS
        )(_lazy("find_roles"))
# READ: names and ids are what every member sees in the member list. The
# shade needs an id to act on a member the requester named in words.
action("members.find", params=FindMemberParams, risk=Risk.READ, surfaces=("shade",),
        module=None, keywords=(MEMBER_KEYWORDS + ROLE_KEYWORDS + ASSIGN_KEYWORDS
                               + UNASSIGN_KEYWORDS))(_lazy("find_members"))
action("roles.assign", params=MemberRoleParams, risk=Risk.HIGH, risk_for=_lazy_risk("_dangerous_role"),
        member_perms=("manage_roles",), bot_perms=("manage_roles",), scope="guild",
        targets=("member_id", "role_id"), unranked_targets=("member_id",), undo="roles.remove", undo_params="same",
        module=None, keywords=ROLE_KEYWORDS + ASSIGN_KEYWORDS)(_lazy("assign_role"))
action("roles.remove", params=MemberRoleParams, risk=Risk.HIGH, risk_for=_lazy_risk("_dangerous_role"),
        member_perms=("manage_roles",), bot_perms=("manage_roles",), scope="guild",
        targets=("member_id", "role_id"), unranked_targets=("member_id",), undo="roles.assign", undo_params="same",
        module=None, keywords=ROLE_KEYWORDS + UNASSIGN_KEYWORDS)(_lazy("remove_role"))
action("messages.pin", params=PinParams, risk=Risk.LOW, undo="messages.unpin", **_PIN)(_lazy("pin_message"))
action("messages.unpin", params=PinParams, risk=Risk.LOW, undo="messages.pin", **_PIN)(_lazy("unpin_message"))
action("messages.announce", params=AnnounceParams, risk=Risk.MEDIUM, risk_for=_lazy_risk("_mass_risk"),
        module=None, member_perms=("send_messages",), bot_perms=("send_messages",),
        scope="channel", channel_param="channel_id", keywords=ANNOUNCE_KEYWORDS)(_lazy("announce"))


__all__ = ["DANGEROUS_PERMISSIONS", "NEVER_GRANTED", "NEVER_IN_OVERWRITE",
           "MASS_MENTIONS_PER_CHANNEL_DAY", "PINS_FULL_CODE", "EVERYONE_WORDS", "HERE_WORDS"]
