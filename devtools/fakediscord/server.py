"""Discord itself: what exists, who may do what, and what the bot is told.

``Discord.answer`` plays the REST API. Whatever changes comes back to the bot as
a gateway event, like on the real one. A route nobody wrote yet lands in
``unknown_routes``: the tool is incomplete there, the bot is not wrong.
"""

from __future__ import annotations

import copy
import datetime
import itertools
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

import discord

from . import rules
from .permissions import ALL, P, channel_permissions, guild_permissions, height, top_role

APP = "100000000000000001"
VOICE, CATEGORY, FORUM = (2, 13), 4, 15
THREADS = (10, 11, 12)
EPHEMERAL = 64
_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010804000000b51c0c02"
    "0000000b4944415478da6364f80f00010501012718e3660000000049454e44ae426082")


class Refused(Exception):
    """An error answered by Discord. ``planned``: provoked by the machine."""

    def __init__(self, status: int, code: int, message: str, *, planned: bool = False,
                 errors: Any = None):
        super().__init__(message)
        self.status, self.code, self.message, self.planned = status, code, message, planned
        self.errors = errors


def missing(name: str = "permissions") -> Refused:
    return Refused(403, 50013, f"Missing Permissions ({name})")


def unknown(what: str, code: int) -> Refused:
    return Refused(404, code, f"Unknown {what}")


@dataclass
class Call:
    """One request the bot made."""
    method: str
    path: str
    at: float
    body: Any
    guild_id: Optional[str] = None
    status: int = 200


@dataclass
class Exchange:
    """One interaction and everything the bot answered to it."""
    id: str
    token: str
    type: int
    label: str
    user_id: str
    channel_id: str
    guild_id: Optional[str]
    at: float
    message: Optional[Dict] = None
    answered_at: Optional[float] = None
    kind: Optional[int] = None          # type of the callback
    modal: Optional[Dict] = None
    original: Optional[str] = None      # id of the first answer
    waiting: bool = False               # "Moddy is thinking…"
    ephemeral: bool = False
    shown: List[Dict] = field(default_factory=list)  # every payload displayed
    custom_id: str = ""
    #: False for a list: it shows the choice by itself, nothing else has to happen.
    button: bool = True
    #: Started while something was broken on purpose: a late answer is no fault.
    excused: bool = False


@dataclass
class Reply:
    """What aiohttp would have returned."""
    status: int
    data: Any
    planned: bool = False


class Discord:
    def __init__(self, loop) -> None:
        self.loop, self.bot = loop, None
        self._count = itertools.count(1)
        self.users: Dict[str, Dict] = {}
        self.guilds: Dict[str, Dict] = {}
        self.members: Dict[str, Dict[str, Dict]] = {}
        self.channels: Dict[str, Dict] = {}
        self.messages: Dict[str, Dict[str, Dict]] = {}
        self.bans: Dict[str, Dict[str, Dict]] = {}
        self.webhooks: Dict[str, Dict] = {}
        self.invites: Dict[str, Dict] = {}
        self.exchanges: Dict[str, Exchange] = {}
        self.commands: Dict[str, List[Dict]] = {}
        self.emojis: List[Dict] = []
        self.templates: Dict[str, Dict] = {}
        self.uploads: Dict[str, bytes] = {}   # url -> the file the bot sent
        self.audit: Dict[str, List[Dict]] = {}
        self.calls: List[Call] = []
        self.refusals: List[str] = []         # payloads Discord would never accept
        self.unknown_routes: set = set()
        #: ``trouble(call)`` returns the error to answer instead, if any.
        self.trouble: Callable[[Call], Optional[Refused]] = lambda call: None
        self.closed_dms: set = set()
        self.add_user(APP, "Moddy", bot=True)

    # -- building the world ------------------------------------------------ #

    def snowflake(self) -> str:
        now = discord.utils.time_snowflake(discord.utils.utcnow())
        return str(now + next(self._count) % 4_000_000)

    def add_user(self, ident: str, name: str, *, bot: bool = False) -> Dict:
        user = {"id": ident, "username": re.sub(r"\W", "", name.lower()) or "x", "global_name": name,
                "discriminator": "0", "avatar": None, "bot": bot, "public_flags": 0, "flags": 0}
        self.users[ident] = user
        return user

    def add_guild(self, ident: str, name: str, owner: str, *, locale: str = "fr",
                  premium: int = 0) -> Dict:
        everyone = sum(P[n] for n in (
            "view_channel", "send_messages", "read_message_history", "add_reactions", "connect",
            "speak", "embed_links", "attach_files", "use_external_emojis", "change_nickname",
            "send_messages_in_threads", "create_public_threads", "use_application_commands"))
        guild = {
            "id": ident, "name": name, "icon": None, "owner_id": owner, "preferred_locale": locale,
            "roles": [], "emojis": [], "stickers": [], "features": ["COMMUNITY"], "afk_timeout": 300,
            "verification_level": 1, "default_message_notifications": 1, "explicit_content_filter": 0,
            "mfa_level": 0, "premium_tier": premium, "premium_subscription_count": 0, "nsfw_level": 0,
            "system_channel_flags": 0, "description": None, "banner": None, "splash": None,
            "discovery_splash": None, "vanity_url_code": None, "afk_channel_id": None,
            "system_channel_id": None, "rules_channel_id": None, "public_updates_channel_id": None,
            "max_members": 500000, "premium_progress_bar_enabled": False, "widget_enabled": False}
        self.guilds[ident] = guild
        self.members[ident], self.bans[ident], self.audit[ident] = {}, {}, []
        self.add_role(ident, "@everyone", everyone, ident=ident, position=0)
        return guild

    def add_role(self, guild_id: str, name: str, permissions: int = 0, *, ident: str | None = None,
                 position: int | None = None, managed: bool = False, bot: str | None = None) -> Dict:
        roles = self.guilds[guild_id]["roles"]
        role = {"id": ident or self.snowflake(), "name": name, "permissions": str(permissions),
                "position": len(roles) if position is None else position, "color": 0,
                "colors": {"primary_color": 0, "secondary_color": None, "tertiary_color": None},
                "hoist": False, "managed": managed, "mentionable": False, "icon": None,
                "unicode_emoji": None, "flags": 0}
        if bot:
            role["tags"] = {"bot_id": bot}
        roles.append(role)
        return role

    def add_member(self, guild_id: str, user_id: str, roles=()) -> Dict:
        joined = discord.utils.utcnow() - datetime.timedelta(days=30)
        member = {"user": self.users[user_id], "nick": None, "avatar": None, "banner": None,
                  "roles": list(roles), "joined_at": joined.isoformat(), "premium_since": None,
                  "deaf": False, "mute": False, "flags": 0, "pending": False,
                  "communication_disabled_until": None}
        self.members[guild_id][user_id] = member
        return member

    def add_channel(self, guild_id: str | None, name: str, kind: int = 0, *, ident: str | None = None,
                    parent: str | None = None, overwrites=(), **extra) -> Dict:
        ident = ident or self.snowflake()
        channel = {"id": ident, "type": kind, "name": name, "guild_id": guild_id,
                   "position": len(self.channels), "parent_id": parent, "topic": None, "nsfw": False,
                   "permission_overwrites": [dict(o) for o in overwrites], "last_message_id": None,
                   "rate_limit_per_user": 0, "flags": 0, **extra}
        if kind in VOICE:
            channel.update(bitrate=64000, user_limit=0, rtc_region=None, **extra)
        if kind == FORUM:
            channel.setdefault("available_tags", [])
            channel.setdefault("default_reaction_emoji", None)
            channel.setdefault("default_sort_order", None)
            channel.setdefault("default_forum_layout", 0)
        self.channels[ident] = channel
        self.messages[ident] = {}
        return channel

    def guild_event(self, guild_id: str) -> Dict:
        """GUILD_CREATE: the server as the bot receives it."""
        members = self.members[guild_id]
        channels = [c for c in self.channels.values() if c["guild_id"] == guild_id]
        return {**self.guilds[guild_id], "member_count": len(members), "large": False,
                "members": list(members.values()), "voice_states": [], "presences": [],
                "channels": [c for c in channels if c["type"] not in THREADS],
                "threads": [c for c in channels if c["type"] in THREADS],
                "stage_instances": [], "guild_scheduled_events": [], "soundboard_sounds": [],
                "joined_at": members[APP]["joined_at"] if APP in members else None}

    # -- what the bot is told ---------------------------------------------- #

    def emit(self, event: str, data: Dict) -> None:
        data = json.loads(json.dumps(data))

        def deliver():
            if self.bot is not None:
                self.bot._connection.parsers[event](data)
        self.loop.call_later(0.02, deliver)

    # -- requests ---------------------------------------------------------- #

    async def answer(self, method: str, path: str, query: Dict, body: Any,
                     files: Dict[str, bytes], reason: str | None) -> Reply:
        call = Call(method, path, self.loop.time(), copy.deepcopy(body), self._guild_of(path))
        self.calls.append(call)
        try:
            planned = self.trouble(call)
            if planned:
                raise planned
            for verb, pattern, handler in _ROUTES:
                match = pattern.fullmatch(path)
                if verb == method and match:
                    self.query, self.files, self.reason = query, files, reason
                    data = handler(self, body or {}, *match.groups())
                    return Reply(204 if data is None else 200, copy.deepcopy(data))
            shape = f"{method} {re.sub(r'[0-9]{15,}', ':id', path)}"
            self.unknown_routes.add(shape)
            raise Refused(404, 0, f"404: Not Found ({shape} is not written in the fake Discord)",
                          planned=True)
        except Refused as error:
            call.status = error.status
            data = {"code": error.code, "message": error.message}
            if error.errors:
                data["errors"] = error.errors
            return Reply(error.status, data, error.planned)

    def _guild_of(self, path: str) -> Optional[str]:
        match = re.match(r"/(guilds|channels|webhooks)/(\d+)", path)
        if not match:
            return None
        kind, ident = match.groups()
        if kind == "guilds":
            return ident
        source = self.channels if kind == "channels" else self.webhooks
        return (source.get(ident) or {}).get("guild_id")

    # -- checks ------------------------------------------------------------ #

    def guild(self, ident: str) -> Dict:
        if ident not in self.guilds or APP not in self.members[ident]:
            raise Refused(403, 50001, "Missing Access")
        return self.guilds[ident]

    def need(self, guild_id: str, *names: str) -> Dict:
        guild = self.guild(guild_id)
        have = guild_permissions(guild, self.members[guild_id][APP])
        for name in names:
            if not have & P[name]:
                raise missing(name)
        return guild

    def channel(self, ident: str, *names: str) -> Dict:
        """The channel, when the bot sees it and has the permissions ``names`` there."""
        channel = self.channels.get(ident)
        if channel is None:
            raise unknown("Channel", 10003)
        if channel["guild_id"] is None:
            return channel
        self.guild(channel["guild_id"])
        have = self.permissions(channel, APP)
        if not have & P["view_channel"]:
            raise Refused(403, 50001, "Missing Access")
        for name in names:
            if not have & P[name]:
                raise missing(name)
        return channel

    def permissions(self, channel: Dict, user_id: str) -> int:
        guild_id = channel["guild_id"]
        member = self.members[guild_id].get(user_id)
        if member is None:
            return 0
        if channel["type"] in THREADS:
            channel = self.channels.get(channel["parent_id"]) or channel
        return channel_permissions(self.guilds[guild_id], channel, member)

    def member(self, guild_id: str, user_id: str) -> Dict:
        self.guild(guild_id)
        found = self.members[guild_id].get(APP if user_id == "@me" else user_id)
        if found is None:
            raise unknown("Member", 10007)
        return found

    def above(self, guild_id: str, target: Dict) -> None:
        """The bot can only act on people and roles below its own highest role."""
        guild, mine = self.guilds[guild_id], self.members[guild_id][APP]
        other = top_role(guild, target) if "user" in target else height(target)
        if other >= top_role(guild, mine):
            raise missing("hierarchy")

    def role(self, guild_id: str, role_id: str) -> Dict:
        for role in self.guilds[guild_id]["roles"]:
            if role["id"] == role_id:
                return role
        raise unknown("Role", 10011)

    def check(self, problems: List[str]) -> None:
        if problems:
            self.refusals += problems
            raise Refused(400, 50035, "Invalid Form Body: " + " ; ".join(problems))

    def note(self, guild_id: str, action: int, target: str | None, **extra) -> None:
        entry = {"id": self.snowflake(), "user_id": APP, "target_id": target, "action_type": action,
                 "reason": self.reason, "changes": [], "guild_id": guild_id, **extra}
        self.audit[guild_id].insert(0, entry)
        if guild_permissions(self.guilds[guild_id], self.members[guild_id][APP]) & P["view_audit_log"]:
            self.emit("GUILD_AUDIT_LOG_ENTRY_CREATE", entry)

    # -- messages ---------------------------------------------------------- #

    def build(self, channel_id: str, body: Dict, *, author: Dict, before: Dict | None = None,
              **extra) -> Dict:
        """A stored message from a payload, once Discord accepted it."""
        given = {**body, "files": self.files}
        problems = rules.message_problems(given, before=before)
        names = set(self.files) | {a["filename"] for a in (before or {}).get("attachments", [])}
        for url in re.findall(r'"attachment://([^"]+)"', json.dumps(body)):
            if url not in names:
                problems.append(f"attachment://{url} without its file")
        self.check(problems)
        message = before or {
            "id": self.snowflake(), "channel_id": channel_id, "author": author, "content": "",
            "timestamp": discord.utils.utcnow().isoformat(), "edited_timestamp": None, "tts": False,
            "mention_everyone": False, "mentions": [], "mention_roles": [], "attachments": [],
            "embeds": [], "components": [], "pinned": False, "type": 0, "flags": 0, "reactions": []}
        for key in ("content", "embeds", "components"):
            if key in body:
                message[key] = body[key] or ("" if key == "content" else [])
        if before is not None:
            message["edited_timestamp"] = discord.utils.utcnow().isoformat()
        if "flags" in body:
            message["flags"] = (message["flags"] & (rules.V2 | EPHEMERAL)) | (body["flags"] or 0)
        kept = [a for a in message["attachments"]
                if "attachments" not in body or any(str(x.get("id")) == a["id"]
                                                    for x in body["attachments"] or [])]
        message["attachments"] = kept + [
            {"id": self.snowflake(), "filename": name, "size": len(data), "content_type": "image/png",
             "url": f"https://cdn.discordapp.com/attachments/{channel_id}/1/{name}",
             "proxy_url": f"https://media.discordapp.net/attachments/{channel_id}/1/{name}"}
            for name, data in self.files.items()]
        for name, data in self.files.items():
            self.uploads[f"https://cdn.discordapp.com/attachments/{channel_id}/1/{name}"] = data
        reference = body.get("message_reference")
        if reference:
            message["message_reference"] = {"channel_id": channel_id, **reference}
            message["type"] = 19
            if reference.get("fail_if_not_exists", True) and \
                    str(reference.get("message_id")) not in self.messages.get(channel_id, {}):
                self.check(["reply to a message that no longer exists"])
        for number, node in enumerate(rules.walk(message["components"]), 1):
            node.setdefault("id", number)
            for media in [node.get("media"), node.get("file"),
                          *[i.get("media") for i in node.get("items") or []]]:
                if isinstance(media, dict) and str(media.get("url", "")).startswith("attachment://"):
                    media["url"] = f"https://cdn.discordapp.com/attachments/{channel_id}/1/" \
                                   + media["url"].removeprefix("attachment://")
        message.update(extra)
        return message

    def post(self, channel_id: str, body: Dict, *, author: Dict, **extra) -> Dict:
        message = self.build(channel_id, body, author=author, **extra)
        self.messages[channel_id][message["id"]] = message
        self.channels[channel_id]["last_message_id"] = message["id"]
        self.emit("MESSAGE_CREATE", self.outgoing(message))
        return message

    def outgoing(self, message: Dict) -> Dict:
        guild_id = self.channels[message["channel_id"]]["guild_id"]
        out = {**message, "channel_type": self.channels[message["channel_id"]]["type"]}
        if guild_id:
            out["guild_id"] = guild_id
            member = self.members[guild_id].get(message["author"]["id"])
            if member and not message.get("webhook_id"):
                out["member"] = {k: v for k, v in member.items() if k != "user"}
        return out

    def find(self, channel_id: str, message_id: str) -> Dict:
        message = self.messages.get(channel_id, {}).get(message_id)
        if message is None or message.get("ephemeral_for"):
            raise unknown("Message", 10008)
        return message

    def drop(self, channel_id: str, message_id: str) -> None:
        self.messages[channel_id].pop(message_id)
        data = {"id": message_id, "channel_id": channel_id}
        if self.channels[channel_id]["guild_id"]:
            data["guild_id"] = self.channels[channel_id]["guild_id"]
        self.emit("MESSAGE_DELETE", data)

    def remove_channel(self, ident: str) -> Dict:
        channel = self.channels.pop(ident)
        self.messages.pop(ident, None)
        for other in list(self.channels.values()):
            if other["parent_id"] == ident:
                if other["type"] in THREADS:
                    self.channels.pop(other["id"])
                    self.messages.pop(other["id"], None)
                else:
                    other["parent_id"] = None
                    self.emit("CHANNEL_UPDATE", other)
        for key in [k for k, w in self.webhooks.items() if w["channel_id"] == ident]:
            del self.webhooks[key]
        if channel["type"] in THREADS:
            self.emit("THREAD_DELETE", {k: channel[k] for k in ("id", "guild_id", "parent_id", "type")})
        else:
            self.emit("CHANNEL_DELETE", channel)
        return channel

    def update_member(self, guild_id: str, member: Dict) -> None:
        self.emit("GUILD_MEMBER_UPDATE", {**member, "guild_id": guild_id})

    def remove_member(self, guild_id: str, user_id: str) -> None:
        member = self.members[guild_id].pop(user_id)
        self.emit("GUILD_MEMBER_REMOVE", {"guild_id": guild_id, "user": member["user"]})

    def dm(self, user_id: str) -> Dict:
        for channel in self.channels.values():
            if channel["type"] == 1 and channel["recipients"][0]["id"] == user_id:
                return channel
        return self.add_channel(None, "", 1, recipients=[self.users[user_id]])

    def me_in(self, channel: Dict) -> int:
        return self.permissions(channel, APP) if channel["guild_id"] else ALL


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #

_ROUTES: List[tuple] = []


def route(method: str, path: str):
    pattern = re.compile(path.replace(":id", r"(\d+|@me|@original)").replace(":text", r"([^/]+)"))

    def add(handler):
        _ROUTES.append((method, pattern, handler))
        return handler
    return add


# -- the application -------------------------------------------------------- #

@route("GET", "/users/@me")
def _me(d, body):
    return d.users[APP]


@route("GET", "/oauth2/applications/@me")
def _application(d, body):
    return {"id": APP, "name": "Moddy", "icon": None, "description": "", "bot_public": True,
            "bot_require_code_grant": False, "verify_key": "", "flags": 0, "summary": "",
            "owner": d.users[APP], "team": None}


@route("GET", f"/applications/{APP}/emojis")
def _app_emojis(d, body):
    return {"items": d.emojis}


@route("POST", f"/applications/{APP}/emojis")
def _add_app_emoji(d, body):
    emoji = {"id": d.snowflake(), "name": body["name"], "animated": False, "available": True,
             "managed": False, "require_colons": True, "roles": [], "user": d.users[APP]}
    d.emojis.append(emoji)
    return emoji


@route("PUT", f"/applications/{APP}/commands")
def _set_commands(d, body):
    return d_commands(d, "", body)


@route("GET", f"/applications/{APP}/commands")
def _get_commands(d, body):
    return d.commands.get("", [])


@route("PUT", f"/applications/{APP}/guilds/:id/commands")
def _set_guild_commands(d, body, guild_id):
    return d_commands(d, guild_id, body)


@route("GET", f"/applications/{APP}/guilds/:id/commands")
def _get_guild_commands(d, body, guild_id):
    return d.commands.get(guild_id, [])


def d_commands(d, scope: str, body) -> List[Dict]:
    d.commands[scope] = [{"id": d.snowflake(), "application_id": APP, "version": "1", "type": 1,
                          "description": "", "default_member_permissions": None, **c,
                          **({"guild_id": scope} if scope else {})} for c in body or []]
    return d.commands[scope]


# -- people ----------------------------------------------------------------- #

@route("GET", "/users/:id")
def _user(d, body, ident):
    if ident not in d.users:
        raise unknown("User", 10013)
    return d.users[ident]


@route("POST", "/users/@me/channels")
def _open_dm(d, body):
    ident = str(body["recipient_id"])
    if ident not in d.users:
        raise unknown("User", 10013)
    if ident == APP or d.users[ident]["bot"]:
        raise Refused(400, 50007, "Cannot send messages to this user")
    return d.dm(ident)


# -- guilds ----------------------------------------------------------------- #

@route("GET", "/guilds/:id")
def _guild(d, body, ident):
    return {**d.guild(ident), "approximate_member_count": len(d.members[ident]),
            "approximate_presence_count": 1}


@route("PATCH", "/guilds/:id")
def _edit_guild(d, body, ident):
    guild = d.need(ident, "manage_guild")
    guild.update(body)
    d.emit("GUILD_UPDATE", guild)
    return guild


@route("DELETE", "/users/@me/guilds/:id")
def _leave(d, body, ident):
    d.guild(ident)
    d.members[ident].pop(APP)
    d.emit("GUILD_DELETE", {"id": ident})


@route("GET", "/guilds/:id/members")
def _members(d, body, ident):
    d.guild(ident)
    after = int(d.query.get("after") or 0)
    found = sorted(d.members[ident].values(), key=lambda m: int(m["user"]["id"]))
    return [m for m in found if int(m["user"]["id"]) > after][:int(d.query.get("limit") or 1)]


@route("GET", "/guilds/:id/members/search")
def _search_members(d, body, ident):
    d.guild(ident)
    wanted = str(d.query.get("query", "")).lower()
    return [m for m in d.members[ident].values() if m["user"]["username"].startswith(wanted)]


@route("GET", "/guilds/:id/members/:id")
def _member(d, body, ident, user):
    return d.member(ident, user)


@route("PATCH", "/guilds/:id/members/:id")
def _edit_member(d, body, ident, user):
    member = d.member(ident, user)
    if user in ("@me", APP):
        if "nick" in body:
            d.need(ident, "change_nickname")
    else:
        for key, name in (("nick", "manage_nicknames"), ("roles", "manage_roles"),
                          ("mute", "mute_members"), ("deaf", "deafen_members"),
                          ("channel_id", "move_members"),
                          ("communication_disabled_until", "moderate_members")):
            if key in body:
                d.need(ident, name)
        d.above(ident, member)
        if body.get("communication_disabled_until") and \
                guild_permissions(d.guilds[ident], member) & P["administrator"]:
            raise missing("timeout of an administrator")
    for role_id in set(body.get("roles") or []) ^ set(member["roles"]) if "roles" in body else ():
        d.above(ident, d.role(ident, str(role_id)))
    member.update({k: v for k, v in body.items() if k in member})
    if "roles" in body:
        member["roles"] = [str(r) for r in body["roles"]]
    d.update_member(ident, member)
    return member


@route("PATCH", "/guilds/:id/members/@me/nick")
def _nick(d, body, ident):
    return _edit_member(d, body, ident, "@me")


@route("PUT", "/guilds/:id/members/:id/roles/:id")
def _give_role(d, body, ident, user, role_id):
    d.need(ident, "manage_roles")
    role, member = d.role(ident, role_id), d.member(ident, user)
    d.above(ident, role)
    if role["managed"] or role_id == ident:
        raise missing("managed role")
    if role_id not in member["roles"]:
        member["roles"].append(role_id)
        d.update_member(ident, member)
        d.note(ident, 25, user)


@route("DELETE", "/guilds/:id/members/:id/roles/:id")
def _take_role(d, body, ident, user, role_id):
    d.need(ident, "manage_roles")
    role, member = d.role(ident, role_id), d.member(ident, user)
    d.above(ident, role)
    if role_id in member["roles"]:
        member["roles"].remove(role_id)
        d.update_member(ident, member)
        d.note(ident, 25, user)


@route("DELETE", "/guilds/:id/members/:id")
def _kick(d, body, ident, user):
    d.need(ident, "kick_members")
    d.above(ident, d.member(ident, user))
    d.remove_member(ident, user)
    d.note(ident, 20, user)


@route("GET", "/guilds/:id/bans")
def _bans(d, body, ident):
    d.need(ident, "ban_members")
    return list(d.bans[ident].values())


@route("GET", "/guilds/:id/bans/:id")
def _ban(d, body, ident, user):
    d.need(ident, "ban_members")
    if user not in d.bans[ident]:
        raise unknown("Ban", 10026)
    return d.bans[ident][user]


@route("PUT", "/guilds/:id/bans/:id")
def _add_ban(d, body, ident, user):
    d.need(ident, "ban_members")
    if user not in d.users:
        raise unknown("User", 10013)
    member = d.members[ident].get(user)
    if member:
        d.above(ident, member)
        d.remove_member(ident, user)
    d.bans[ident][user] = {"user": d.users[user], "reason": d.reason}
    d.emit("GUILD_BAN_ADD", {"guild_id": ident, "user": d.users[user]})
    d.note(ident, 22, user)


@route("DELETE", "/guilds/:id/bans/:id")
def _remove_ban(d, body, ident, user):
    _ban(d, body, ident, user)
    del d.bans[ident][user]
    d.emit("GUILD_BAN_REMOVE", {"guild_id": ident, "user": d.users[user]})
    d.note(ident, 23, user)


@route("GET", "/guilds/:id/audit-logs")
def _audit(d, body, ident):
    d.need(ident, "view_audit_log")
    wanted = d.query.get("action_type")
    entries = [e for e in d.audit[ident] if not wanted or str(e["action_type"]) == str(wanted)]
    return {"audit_log_entries": entries[:int(d.query.get("limit") or 50)], "users": [d.users[APP]],
            "integrations": [], "webhooks": [], "threads": [], "application_commands": [],
            "auto_moderation_rules": [], "guild_scheduled_events": []}


@route("GET", "/guilds/:id/roles")
def _roles(d, body, ident):
    return d.guild(ident)["roles"]


@route("POST", "/guilds/:id/roles")
def _add_role(d, body, ident):
    d.need(ident, "manage_roles")
    if len(d.guilds[ident]["roles"]) >= 250:
        raise Refused(400, 30005, "Maximum number of guild roles reached (250)")
    role = d.add_role(ident, body.get("name") or "new role", int(body.get("permissions") or 0),
                      position=1)
    for other in d.guilds[ident]["roles"]:
        if other is not role and other["position"] >= 1:
            other["position"] += 1
    role.update({k: v for k, v in body.items() if k in role and k != "permissions"})
    d.emit("GUILD_ROLE_CREATE", {"guild_id": ident, "role": role})
    return role


@route("PATCH", "/guilds/:id/roles/:id")
def _edit_role(d, body, ident, role_id):
    d.need(ident, "manage_roles")
    role = d.role(ident, role_id)
    d.above(ident, role)
    role.update({k: v for k, v in body.items() if k in role})
    d.emit("GUILD_ROLE_UPDATE", {"guild_id": ident, "role": role})
    return role


@route("DELETE", "/guilds/:id/roles/:id")
def _delete_role(d, body, ident, role_id):
    d.need(ident, "manage_roles")
    role = d.role(ident, role_id)
    d.above(ident, role)
    forget_role(d, ident, role)


def forget_role(d, ident: str, role: Dict) -> None:
    d.guilds[ident]["roles"].remove(role)
    for member in d.members[ident].values():
        if role["id"] in member["roles"]:
            member["roles"].remove(role["id"])
    d.emit("GUILD_ROLE_DELETE", {"guild_id": ident, "role_id": role["id"]})


@route("GET", "/guilds/:id/roles/member-counts")
def _role_counts(d, body, ident):
    d.guild(ident)
    return {r["id"]: sum(r["id"] in m["roles"] for m in d.members[ident].values())
            for r in d.guilds[ident]["roles"] if r["id"] != ident}


@route("GET", "/guilds/:id/channels")
def _channels(d, body, ident):
    d.guild(ident)
    return [c for c in d.channels.values() if c["guild_id"] == ident and c["type"] not in THREADS]


@route("GET", "/guilds/:id/threads/active")
def _threads(d, body, ident):
    d.guild(ident)
    return {"threads": [c for c in d.channels.values()
                        if c["guild_id"] == ident and c["type"] in THREADS], "members": []}


@route("POST", "/guilds/:id/channels")
def _add_channel(d, body, ident):
    parent = str(body["parent_id"]) if body.get("parent_id") else None
    if parent:
        if d.channels.get(parent, {}).get("type") != CATEGORY:
            d.check([f"parent_id {parent} is not a category"])
        d.channel(parent, "manage_channels")
        if sum(c["parent_id"] == parent for c in d.channels.values()) >= 50:
            raise Refused(400, 50035, "Maximum number of channels in category reached (50)")
    else:
        d.need(ident, "manage_channels")
    if sum(c["guild_id"] == ident for c in d.channels.values()) >= 500:
        raise Refused(400, 30013, "Maximum number of guild channels reached (500)")
    name = str(body.get("name") or "")
    if not 1 <= len(name) <= 100:
        d.check([f"channel name of {len(name)} characters (1 to 100)"])
    overwrites = [_overwrite(d, ident, o, None) for o in body.get("permission_overwrites") or []]
    if parent and "permission_overwrites" not in body:
        overwrites = copy.deepcopy(d.channels[parent]["permission_overwrites"])
    channel = d.add_channel(ident, name, body.get("type") or 0, parent=parent, overwrites=overwrites)
    channel.update({k: v for k, v in body.items()
                    if k in ("topic", "nsfw", "rate_limit_per_user", "user_limit", "bitrate")})
    d.emit("CHANNEL_CREATE", channel)
    d.note(ident, 10, channel["id"])
    return channel


def _overwrite(d, guild_id: str, raw: Dict, channel: Dict | None) -> Dict:
    """Discord only lets a bot hand out permissions it has itself."""
    allow, deny = int(raw.get("allow") or 0), int(raw.get("deny") or 0)
    guild, me = d.guilds[guild_id], d.members[guild_id][APP]
    have = channel_permissions(guild, channel, me) if channel else guild_permissions(guild, me)
    if (allow | deny) & ~have & ~(1 << 52):
        names = [n for n, bit in P.items() if (allow | deny) & ~have & bit]
        raise missing("overwrite of " + ", ".join(names or ["?"]))
    return {"id": str(raw["id"]), "type": raw["type"], "allow": str(allow), "deny": str(deny)}


@route("GET", "/guilds/:id/webhooks")
def _guild_webhooks(d, body, ident):
    d.need(ident, "manage_webhooks")
    return [w for w in d.webhooks.values() if w["guild_id"] == ident]


@route("GET", "/guilds/:id/invites")
def _guild_invites(d, body, ident):
    d.need(ident, "manage_guild")
    return [i for i in d.invites.values() if i["guild"]["id"] == ident]


@route("GET", "/guilds/:id/requests")
def _join_requests(d, body, ident):
    d.need(ident, "kick_members")
    return {"total": 0, "guild_join_requests": []}


@route("GET", "/guilds/:id/messages/search")
def _search(d, body, ident):
    d.guild(ident)
    found = [m for c in d.channels.values() if c["guild_id"] == ident
             and d.me_in(c) & P["read_message_history"] for m in d.messages[c["id"]].values()
             if not m.get("ephemeral_for")]
    author = d.query.get("author_id")
    found = [m for m in found if not author or m["author"]["id"] == str(author)]
    return {"total_results": len(found), "doing_deep_historical_index": False,
            "messages": [[m] for m in found[:int(d.query.get("limit") or 25)]]}


@route("GET", f"/applications/{APP}/guilds/:id/commands/permissions")
def _command_permissions(d, body, ident):
    d.guild(ident)
    return []


@route("GET", "/guilds/:id/emojis")
def _emojis(d, body, ident):
    return d.guild(ident)["emojis"]


# -- channels --------------------------------------------------------------- #

@route("GET", "/channels/:id")
def _channel(d, body, ident):
    return d.channel(ident)


@route("PATCH", "/channels/:id")
def _edit_channel(d, body, ident):
    channel = d.channel(ident)
    if channel["type"] in THREADS:
        d.channel(ident, "manage_threads" if channel.get("owner_id") != APP else "view_channel")
        meta = channel["thread_metadata"]
        meta.update({k: body.pop(k) for k in list(body) if k in meta})
        channel.update({k: v for k, v in body.items() if k in channel})
        d.emit("THREAD_UPDATE", channel)
        return channel
    d.channel(ident, "manage_channels")
    if "name" in body and not 1 <= len(str(body["name"])) <= 100:
        d.check([f"channel name of {len(str(body['name']))} characters (1 to 100)"])
    if "permission_overwrites" in body:
        d.channel(ident, "manage_roles")
        old = {o["id"]: o for o in channel["permission_overwrites"]}
        new = [{"id": str(o["id"]), "type": o["type"], "allow": str(o.get("allow") or 0),
                "deny": str(o.get("deny") or 0)} for o in body["permission_overwrites"] or []]
        for one in new:
            if one != old.get(one["id"]):
                _overwrite(d, channel["guild_id"], one, channel)
        body["permission_overwrites"] = new
    if body.get("parent_id"):
        body["parent_id"] = str(body["parent_id"])
        if d.channels.get(body["parent_id"], {}).get("type") != CATEGORY:
            d.check(["parent_id is not a category"])
    channel.update({k: v for k, v in body.items() if k in channel or k in ("user_limit", "bitrate")})
    d.emit("CHANNEL_UPDATE", channel)
    d.note(channel["guild_id"], 11, ident)
    return channel


@route("DELETE", "/channels/:id")
def _delete_channel(d, body, ident):
    channel = d.channel(ident)
    if channel["type"] == 1:
        return channel
    d.channel(ident, "manage_threads" if channel["type"] in THREADS else "manage_channels")
    d.note(channel["guild_id"], 12, ident)
    return d.remove_channel(ident)


@route("PUT", "/channels/:id/permissions/:id")
def _set_overwrite(d, body, ident, target):
    channel = d.channel(ident, "manage_roles")
    new = _overwrite(d, channel["guild_id"], {**body, "id": target}, channel)
    rest = [o for o in channel["permission_overwrites"] if o["id"] != target]
    channel["permission_overwrites"] = rest + [new]
    d.emit("CHANNEL_UPDATE", channel)


@route("DELETE", "/channels/:id/permissions/:id")
def _delete_overwrite(d, body, ident, target):
    channel = d.channel(ident, "manage_roles")
    rest = [o for o in channel["permission_overwrites"] if o["id"] != target]
    if len(rest) == len(channel["permission_overwrites"]):
        raise unknown("Overwrite", 10009)
    channel["permission_overwrites"] = rest
    d.emit("CHANNEL_UPDATE", channel)


@route("POST", "/channels/:id/typing")
def _typing(d, body, ident):
    d.channel(ident, "send_messages")


@route("GET", "/channels/:id/messages")
def _history(d, body, ident):
    d.channel(ident, "read_message_history")
    found = [m for m in d.messages[ident].values() if not m.get("ephemeral_for")]
    if d.query.get("before"):
        found = [m for m in found if int(m["id"]) < int(d.query["before"])]
    if d.query.get("after"):
        found = [m for m in found if int(m["id"]) > int(d.query["after"])]
        return found[:int(d.query.get("limit") or 50)][::-1]
    return found[::-1][:int(d.query.get("limit") or 50)]


@route("POST", "/channels/:id/messages")
def _send(d, body, ident):
    channel = d.channel(ident)
    if channel["guild_id"] is None:
        if channel["recipients"][0]["id"] in d.closed_dms:
            raise Refused(403, 50007, "Cannot send messages to this user")
    else:
        thread = channel["type"] in THREADS
        d.channel(ident, "send_messages_in_threads" if thread else "send_messages")
        if channel["type"] in (CATEGORY, FORUM):
            raise Refused(400, 50008, "Cannot send messages in a non-text channel")
        have = d.me_in(channel)
        for wanted, name in ((d.files, "attach_files"), (body.get("embeds"), "embed_links"),
                             (body.get("message_reference"), "read_message_history")):
            if wanted and not have & P[name]:
                if name != "embed_links":  # Discord drops an embed silently
                    raise missing(name)
    return d.post(ident, body, author=d.users[APP])


@route("GET", "/channels/:id/messages/:id")
def _message(d, body, ident, message):
    d.channel(ident, "read_message_history")
    return d.find(ident, message)


@route("PATCH", "/channels/:id/messages/:id")
def _edit_message(d, body, ident, message_id):
    d.channel(ident)
    message = d.find(ident, message_id)
    if message["author"]["id"] != APP or message.get("webhook_id"):
        raise Refused(403, 50005, "Cannot edit a message authored by another user")
    message = d.build(ident, body, author=message["author"], before=message)
    d.emit("MESSAGE_UPDATE", d.outgoing(message))
    return message


@route("DELETE", "/channels/:id/messages/:id")
def _delete_message(d, body, ident, message_id):
    channel = d.channel(ident)
    message = d.find(ident, message_id)
    if message["author"]["id"] != APP:
        if channel["guild_id"] is None:
            raise Refused(403, 50003, "Cannot execute action on a DM channel")
        d.channel(ident, "manage_messages")
    d.drop(ident, message_id)


@route("POST", "/channels/:id/messages/bulk-delete")
def _bulk(d, body, ident):
    channel = d.channel(ident, "manage_messages")
    wanted = [str(i) for i in body["messages"]]
    if not 2 <= len(wanted) <= 100:
        d.check([f"bulk delete of {len(wanted)} messages (2 to 100)"])
    for one in wanted:
        d.messages[ident].pop(one, None)
    d.emit("MESSAGE_DELETE_BULK", {"ids": wanted, "channel_id": ident, "guild_id": channel["guild_id"]})


@route("GET", "/channels/:id/messages/pins")
def _pins(d, body, ident):
    d.channel(ident, "read_message_history")
    return {"items": [{"pinned_at": m["timestamp"], "message": m}
                      for m in d.messages[ident].values() if m["pinned"]], "has_more": False}


@route("PUT", "/channels/:id/(?:messages/)?pins/:id")
def _pin(d, body, ident, message_id):
    if d.channels.get(ident, {}).get("guild_id"):
        d.channel(ident, "pin_messages")
    d.find(ident, message_id)["pinned"] = True


@route("DELETE", "/channels/:id/(?:messages/)?pins/:id")
def _unpin(d, body, ident, message_id):
    if d.channels.get(ident, {}).get("guild_id"):
        d.channel(ident, "pin_messages")
    d.find(ident, message_id)["pinned"] = False


@route("PUT", "/channels/:id/messages/:id/reactions/:text/@me")
def _react(d, body, ident, message_id, emoji):
    d.channel(ident, "read_message_history", "add_reactions")
    message = d.find(ident, message_id)
    react(d, message, APP, emoji)


def react(d, message: Dict, user_id: str, emoji: str) -> None:
    name, _, ident = emoji.lstrip(":").partition(":")
    shown = {"id": ident or None, "name": name}
    channel = d.channels[message["channel_id"]]
    for reaction in message["reactions"]:
        if reaction["emoji"] == shown:
            if user_id in reaction["users"]:
                return
            reaction["users"].append(user_id)
            reaction["count"] += 1
            break
    else:
        message["reactions"].append({
            "emoji": shown, "count": 1, "me": user_id == APP, "users": [user_id], "me_burst": False,
            "burst_colors": [], "count_details": {"burst": 0, "normal": 1}})
    event = {"user_id": user_id, "channel_id": channel["id"], "message_id": message["id"],
             "emoji": shown, "message_author_id": message["author"]["id"], "burst": False, "type": 0}
    if channel["guild_id"]:
        event["guild_id"] = channel["guild_id"]
        event["member"] = d.members[channel["guild_id"]][user_id]
    d.emit("MESSAGE_REACTION_ADD", event)


@route("DELETE", "/channels/:id/messages/:id/reactions(?:/.*)?")
def _unreact(d, body, ident, message_id):
    d.channel(ident, "manage_messages")
    d.find(ident, message_id)["reactions"] = []


@route("GET", "/channels/:id/messages/:id/reactions/:text")
def _reactors(d, body, ident, message_id, emoji):
    d.channel(ident, "read_message_history")
    name = emoji.lstrip(":").partition(":")[0]
    return [d.users[u] for r in d.find(ident, message_id)["reactions"]
            if r["emoji"]["name"] == name for u in r["users"]]


@route("POST", "/channels/:id/messages/:id/threads")
def _thread_on(d, body, ident, message_id):
    channel = d.channel(ident, "create_public_threads")
    d.find(ident, message_id)
    return start_thread(d, channel, body, 11, ident=message_id)


@route("POST", "/channels/:id/threads")
def _thread(d, body, ident):
    channel = d.channel(ident)
    if channel["type"] == FORUM:
        d.channel(ident, "send_messages")
        thread = start_thread(d, channel, body, 11)
        first = d.build(thread["id"], body.get("message") or {}, author=d.users[APP])
        first["id"] = thread["id"]
        d.messages[thread["id"]][first["id"]] = first
        d.emit("MESSAGE_CREATE", d.outgoing(first))
        return {**thread, "message": first}
    kind = body.get("type") or 12
    d.channel(ident, "create_private_threads" if kind == 12 else "create_public_threads")
    return start_thread(d, channel, body, kind)


def start_thread(d, parent: Dict, body: Dict, kind: int, ident: str | None = None) -> Dict:
    if not 1 <= len(str(body.get("name") or "")) <= 100:
        d.check(["thread name (1 to 100 characters)"])
    now = discord.utils.utcnow().isoformat()
    thread = d.add_channel(
        parent["guild_id"], body["name"], kind, parent=parent["id"], ident=ident, owner_id=APP,
        message_count=0, member_count=1, total_message_sent=0,
        applied_tags=[str(t) for t in body.get("applied_tags") or []],
        thread_metadata={"archived": False, "auto_archive_duration": 1440, "archive_timestamp": now,
                         "locked": False, "invitable": True, "create_timestamp": now})
    d.emit("THREAD_CREATE", {**thread, "newly_created": True})
    return thread


@route("PUT", "/channels/:id/thread-members/:id")
def _join_thread(d, body, ident, user):
    d.channel(ident)


@route("DELETE", "/channels/:id/thread-members/:id")
def _leave_thread(d, body, ident, user):
    d.channel(ident)


@route("GET", "/channels/:id/thread-members")
def _thread_members(d, body, ident):
    d.channel(ident)
    return []


# -- invites and webhooks --------------------------------------------------- #

@route("POST", "/channels/:id/invites")
def _add_invite(d, body, ident):
    channel = d.channel(ident, "create_instant_invite")
    code = f"washed{len(d.invites)}"
    d.invites[code] = {
        "code": code, "type": 0, "inviter": d.users[APP], "uses": 0,
        "channel": {k: channel[k] for k in ("id", "name", "type")},
        "guild": {k: d.guilds[channel["guild_id"]][k] for k in (
            "id", "name", "icon", "splash", "banner", "description", "features",
            "verification_level", "vanity_url_code", "nsfw_level", "premium_subscription_count")},
        "max_age": body.get("max_age", 86400), "max_uses": body.get("max_uses", 0),
        "temporary": False, "created_at": discord.utils.utcnow().isoformat(), "expires_at": None}
    return d.invites[code]


@route("GET", "/channels/:id/invites")
def _channel_invites(d, body, ident):
    d.channel(ident, "manage_channels")
    return [i for i in d.invites.values() if i["channel"]["id"] == ident]


@route("GET", "/guilds/:id/templates")
def _templates(d, body, ident):
    d.need(ident, "manage_guild")
    return [t for t in d.templates.values() if t["source_guild_id"] == ident]


@route("POST", "/guilds/:id/templates")
def _add_template(d, body, ident):
    guild = d.need(ident, "manage_guild")
    if _templates(d, body, ident):
        raise Refused(400, 30031, "Maximum number of server templates reached (1)")
    now = discord.utils.utcnow().isoformat()
    template = {"code": f"template{ident}", "name": body["name"], "description": body.get("description"),
                "usage_count": 0, "creator_id": APP, "creator": d.users[APP], "created_at": now,
                "updated_at": now, "source_guild_id": ident, "is_dirty": None,
                "serialized_source_guild": {**guild, "channels": [
                    c for c in d.channels.values() if c["guild_id"] == ident]}}
    d.templates[template["code"]] = template
    return template


@route("PUT", "/guilds/:id/templates/:text")
def _sync_template(d, body, ident, code):
    d.need(ident, "manage_guild")
    return _template(d, body, code)


@route("PATCH", "/guilds/:id/templates/:text")
def _edit_template(d, body, ident, code):
    d.need(ident, "manage_guild")
    _template(d, body, code).update({k: v for k, v in body.items() if k in ("name", "description")})
    return d.templates[code]


@route("DELETE", "/guilds/:id/templates/:text")
def _delete_template(d, body, ident, code):
    d.need(ident, "manage_guild")
    _template(d, body, code)
    return d.templates.pop(code)


@route("GET", "/guilds/templates/(.+)")
def _template(d, body, code):
    if code not in d.templates:
        raise unknown("Guild Template", 10057)
    return d.templates[code]


@route("GET", "/guilds/:id/stickers")
def _stickers(d, body, ident):
    return d.guild(ident)["stickers"]


@route("GET", "/applications/:id/rpc")
def _application_card(d, body, ident):
    if ident != APP and not d.users.get(ident, {}).get("bot"):
        raise unknown("Application", 10002)
    return {"id": ident, "name": d.users[ident]["username"], "icon": None, "description": "",
            "bot_public": True, "bot_require_code_grant": False, "verify_key": "", "flags": 0}


@route("GET", "/invites/(.*)")
def _invite(d, body, code):
    if code not in d.invites:
        raise unknown("Invite", 10006)
    return d.invites[code]


@route("DELETE", "/invites/:text")
def _delete_invite(d, body, code):
    return d.invites.pop(code, None) or _invite(d, body, code)


@route("POST", "/channels/:id/webhooks")
def _add_webhook(d, body, ident):
    channel = d.channel(ident, "manage_webhooks")
    if sum(w["channel_id"] == ident for w in d.webhooks.values()) >= 15:
        raise Refused(400, 30007, "Maximum number of webhooks reached (15)")
    hook = {"id": d.snowflake(), "type": 1, "guild_id": channel["guild_id"], "channel_id": ident,
            "name": body["name"], "avatar": None, "token": "w" * 60, "application_id": APP,
            "user": d.users[APP]}
    d.webhooks[hook["id"]] = hook
    return hook


@route("GET", "/channels/:id/webhooks")
def _webhooks(d, body, ident):
    d.channel(ident, "manage_webhooks")
    return [w for w in d.webhooks.values() if w["channel_id"] == ident]


@route("GET", "/webhooks/:id(?:/w+)?")
def _webhook(d, body, ident):
    if ident not in d.webhooks:
        raise unknown("Webhook", 10015)
    return d.webhooks[ident]


@route("PATCH", "/webhooks/:id(?:/w+)?")
def _edit_webhook(d, body, ident):
    _webhook(d, body, ident).update({k: v for k, v in body.items() if k in ("name", "channel_id")})
    return d.webhooks[ident]


@route("DELETE", "/webhooks/:id(?:/w+)?")
def _delete_webhook(d, body, ident):
    _webhook(d, body, ident)
    del d.webhooks[ident]


@route("POST", "/webhooks/:id/:text")
def _webhook_send(d, body, ident, token):
    if ident == APP:
        return _followup(d, body, token)
    hook = _webhook(d, body, ident)
    channel_id = str(d.query.get("thread_id") or hook["channel_id"])
    if channel_id not in d.channels:
        raise unknown("Channel", 10003)
    author = {**d.users[APP], "id": ident, "username": body.get("username") or hook["name"],
              "global_name": None}
    return d.post(channel_id, body, author=author, webhook_id=ident)


@route("GET", "/webhooks/:id/:text/messages/:id")
def _hook_message(d, body, ident, token, message_id):
    return _own(d, ident, token, message_id)


@route("PATCH", "/webhooks/:id/:text/messages/:id")
def _hook_edit(d, body, ident, token, message_id):
    if ident == APP and message_id == "@original":
        exchange = _exchange(d, token)
        if exchange.waiting:
            return _show(d, exchange, body, original=True)
    message = _own(d, ident, token, message_id)
    message = d.build(message["channel_id"], body, author=message["author"], before=message)
    if ident == APP:
        _exchange(d, token).shown.append(message)
    if not message.get("ephemeral_for"):
        d.emit("MESSAGE_UPDATE", d.outgoing(message))
    return message


@route("DELETE", "/webhooks/:id/:text/messages/:id")
def _hook_delete(d, body, ident, token, message_id):
    if ident == APP and message_id == "@original" and _exchange(d, token).waiting:
        _exchange(d, token).waiting = False
        return
    message = _own(d, ident, token, message_id)
    if message.get("ephemeral_for"):
        d.messages[message["channel_id"]].pop(message["id"])
    else:
        d.drop(message["channel_id"], message["id"])


def _own(d, ident: str, token: str, message_id: str) -> Dict:
    if ident == APP:
        exchange = _exchange(d, token)
        if exchange.answered_at is None:
            raise Refused(404, 10015, "Unknown Webhook", planned=exchange.excused)
        channel_id = exchange.channel_id
        message_id = exchange.original if message_id == "@original" else message_id
    else:
        channel_id = str(d.query.get("thread_id") or _webhook(d, {}, ident)["channel_id"])
    message = d.messages.get(channel_id, {}).get(message_id)
    if message is None:
        raise unknown("Message", 10008)
    return message


# -- interactions ----------------------------------------------------------- #

def _exchange(d, token: str) -> Exchange:
    if token not in d.exchanges:
        raise unknown("Webhook", 10015)
    if d.loop.time() - d.exchanges[token].at > 900:
        raise Refused(401, 50027, "Invalid Webhook Token")
    return d.exchanges[token]


def _show(d, exchange: Exchange, body: Dict, *, original: bool = False) -> Dict:
    """A message that answers an interaction, private or not."""
    if exchange.channel_id not in d.channels:
        raise unknown("Channel", 10003)
    flags = body.get("flags") or 0
    hidden = exchange.ephemeral if original and exchange.waiting else bool(flags & EPHEMERAL)
    extra = {"interaction_metadata": {"id": exchange.id, "type": exchange.type,
                                      "user": d.users[exchange.user_id],
                                      "authorizing_integration_owners": {}},
             "application_id": APP, "webhook_id": APP}
    message = d.build(exchange.channel_id, body, author=d.users[APP], **extra)
    if hidden:
        message["flags"] |= EPHEMERAL
        message["ephemeral_for"] = exchange.user_id
    d.messages[exchange.channel_id][message["id"]] = message
    if not hidden:
        d.emit("MESSAGE_CREATE", d.outgoing(message))
    if original:
        exchange.original, exchange.waiting = message["id"], False
    exchange.shown.append(message)
    return message


def _followup(d, body: Dict, token: str) -> Dict:
    exchange = _exchange(d, token)
    if exchange.answered_at is None:
        raise Refused(404, 10015, "Unknown Webhook", planned=exchange.excused)
    return _show(d, exchange, body, original=exchange.waiting)


@route("POST", "/interactions/:id/:text/callback")
def _callback(d, body, ident, token):
    exchange = d.exchanges.get(token)
    if exchange is None or d.loop.time() - exchange.at > 3 and exchange.answered_at is None:
        raise Refused(404, 10062, "Unknown interaction", planned=bool(exchange and exchange.excused))
    if exchange.answered_at is not None:
        raise Refused(400, 40060, "Interaction has already been acknowledged.")
    kind, data = body["type"], body.get("data") or {}
    message = None
    if kind == 9:
        d.check(rules.modal_problems(data))
        if exchange.type == 5:
            d.check(["a form cannot answer a form"])
        exchange.modal = data
        exchange.shown.append(data)
    elif kind == 4:
        message = _show(d, exchange, data)
        exchange.original = message["id"]
    elif kind == 5:
        exchange.waiting, exchange.ephemeral = True, bool((data.get("flags") or 0) & EPHEMERAL)
    elif kind in (6, 7):
        if exchange.message is None and kind == 7:
            d.check(["update of a message that does not exist"])
        # Without a message (a form opened by a command), 6 only closes the form.
        exchange.original = exchange.message["id"] if exchange.message else None
        if kind == 7:
            source = d.messages.get(exchange.channel_id, {}).get(exchange.original)
            if source is None:
                raise unknown("Message", 10008)
            message = d.build(exchange.channel_id, data, author=source["author"], before=source)
            exchange.shown.append(message)
            if not message.get("ephemeral_for"):
                d.emit("MESSAGE_UPDATE", d.outgoing(message))
    elif kind == 8 and len(data.get("choices") or []) > 25:
        d.check(["more than 25 suggestions"])
    exchange.answered_at, exchange.kind = d.loop.time(), kind
    if d.query.get("with_response") in ("1", "true", "True", True, 1):
        out = {"interaction": {"id": ident, "type": exchange.type}}
        if message:
            out["interaction"].update(response_message_id=message["id"], response_message_loading=False,
                                      response_message_ephemeral=bool(message.get("ephemeral_for")))
            out["resource"] = {"type": kind, "message": message}
        return out
    return None
