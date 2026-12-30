"""The server everything happens on: people of every rank, and a neighbour."""

from __future__ import annotations

from .permissions import P
from .server import APP, CATEGORY, FORUM, Discord

GUILD, NEIGHBOUR = "300000000000000001", "300000000000000002"
#: Everybody, from the most powerful to a stranger.
OWNER, ADMIN, MODERATOR, SUPPORT = (f"20000000000000000{i}" for i in range(1, 5))
LUCAS, MIA, NOAH, OTHER_BOT = (f"20000000000000000{i}" for i in range(5, 9))
PEOPLE = {OWNER: "Olivia", ADMIN: "Adam", MODERATOR: "Mona", SUPPORT: "Sacha", LUCAS: "Lucas",
          MIA: "Mia", NOAH: "Noah"}

ROLE_ADMIN, ROLE_BOT, ROLE_MOD, ROLE_SUPPORT, ROLE_VIP, ROLE_GONE = (
    f"40000000000000000{i}" for i in range(1, 7))
GENERAL, STAFF, WELCOME, LOGS, FORUM_ID, VOICE_ID, OPEN_CAT, ARCHIVE_CAT, NEXT_DOOR = (
    f"50000000000000000{i}" for i in range(1, 10))

#: What Moddy's invite asks for, Administrator excepted (rule 12).
BOT_PERMISSIONS = (
    "view_channel", "send_messages", "send_messages_in_threads", "read_message_history", "embed_links",
    "attach_files", "add_reactions", "use_external_emojis", "manage_messages", "manage_channels",
    "manage_roles", "manage_webhooks", "manage_nicknames", "change_nickname", "manage_threads",
    "create_public_threads", "create_private_threads", "kick_members", "ban_members",
    "moderate_members", "view_audit_log", "manage_guild", "create_instant_invite", "connect", "speak",
    "move_members", "mute_members", "deafen_members", "pin_messages", "mention_everyone",
    "manage_expressions", "use_application_commands")


def bits(*names: str) -> int:
    return sum(P[n] for n in names if n in P)


def build(loop) -> Discord:
    d = Discord(loop)
    for ident, name in PEOPLE.items():
        d.add_user(ident, name)["locale"] = "en-US" if ident in (ADMIN, NOAH) else "fr"
    d.add_user(OTHER_BOT, "Other Bot", bot=True)

    d.add_guild(GUILD, "Le Repaire", OWNER)
    d.add_role(GUILD, "Ancien", ident=ROLE_GONE)
    d.add_role(GUILD, "VIP", ident=ROLE_VIP)
    d.add_role(GUILD, "Support", ident=ROLE_SUPPORT)
    d.add_role(GUILD, "Modération", bits(
        "manage_messages", "kick_members", "ban_members", "moderate_members", "manage_roles",
        "view_audit_log"), ident=ROLE_MOD)
    d.add_role(GUILD, "Moddy", bits(*BOT_PERMISSIONS), ident=ROLE_BOT, managed=True, bot=APP)
    d.add_role(GUILD, "Admin", bits("administrator"), ident=ROLE_ADMIN)
    for ident, roles in ((APP, [ROLE_BOT]), (OWNER, []), (ADMIN, [ROLE_ADMIN]), (MODERATOR, [ROLE_MOD]),
                         (SUPPORT, [ROLE_SUPPORT]), (LUCAS, [ROLE_VIP]), (MIA, []), (NOAH, []),
                         (OTHER_BOT, [])):
        d.add_member(GUILD, ident, roles)
    hidden = [{"id": GUILD, "type": 0, "allow": "0", "deny": str(P["view_channel"])},
              *({"id": r, "type": 0, "allow": str(P["view_channel"]), "deny": "0"}
                for r in (ROLE_MOD, ROLE_SUPPORT, ROLE_BOT))]
    d.add_channel(GUILD, "general", ident=GENERAL)
    d.add_channel(GUILD, "equipe", ident=STAFF, overwrites=hidden)
    d.add_channel(GUILD, "accueil", ident=WELCOME)
    d.add_channel(GUILD, "journal", ident=LOGS, overwrites=hidden)
    d.add_channel(GUILD, "dossiers", FORUM, ident=FORUM_ID, overwrites=hidden)
    d.add_channel(GUILD, "Salon vocal", 2, ident=VOICE_ID)
    d.add_channel(GUILD, "Tickets", CATEGORY, ident=OPEN_CAT)
    d.add_channel(GUILD, "Archives", CATEGORY, ident=ARCHIVE_CAT)

    # Moddy is there too, and nobody does anything there: any change is a leak.
    d.add_guild(NEIGHBOUR, "Chez le voisin", MIA, locale="de")
    d.add_role(NEIGHBOUR, "Moddy", bits(*BOT_PERMISSIONS), managed=True, bot=APP)
    d.add_member(NEIGHBOUR, APP, [d.guilds[NEIGHBOUR]["roles"][-1]["id"]])
    for ident in (MIA, LUCAS):
        d.add_member(NEIGHBOUR, ident)
    d.add_channel(NEIGHBOUR, "allgemein", ident=NEXT_DOOR)
    return d
