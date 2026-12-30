"""What people do: type a command, press a button, pick in a menu, send a form.

Every function starts an interaction or a message and returns at once; the bot
answers on its own time.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import discord as dpy

from . import rules
from .permissions import ALL, P
from .server import APP, THREADS, Discord, Exchange

#: Component types a person can act on.
BUTTON, MENU, STRING, INPUT, USER, ROLE, MENTION, CHANNEL = 2, 26, 3, 4, 5, 6, 7, 8
SELECTS = (STRING, USER, ROLE, MENTION, CHANNEL)


@dataclass
class Control:
    """One thing to press in a message."""
    message: Dict
    node: Dict
    label: str
    custom_id: str
    kind: int


def label_of(node: Dict) -> str:
    text = node.get("label") or node.get("placeholder")
    if not text and node.get("emoji"):
        text = f":{node['emoji'].get('name')}:"
    return text or node.get("custom_id", "?")


def controls(message: Dict) -> List[Control]:
    found = []
    for node in rules.walk(message.get("components") or []):
        kind = node.get("type")
        if node.get("disabled"):
            continue
        if kind == BUTTON and node.get("custom_id"):
            found.append(Control(message, node, label_of(node), node["custom_id"], kind))
        elif kind in SELECTS:
            found.append(Control(message, node, label_of(node), node["custom_id"], kind))
        elif kind == MENU:
            for action in _actions(node):
                if not action.get("disabled"):
                    found.append(Control(message, action, "… > " + label_of(action),
                                         action["custom_id"], kind))
    return found


def _actions(node: Dict) -> List[Dict]:
    """The actions of a "…" menu, whatever the groups they are in."""
    out: List[Dict] = []
    for value in node.values():
        for item in value if isinstance(value, list) else []:
            if isinstance(item, dict):
                out += [item] if item.get("custom_id") else _actions(item)
    return out


def sees(d: Discord, user_id: str, message: Dict) -> bool:
    if message.get("ephemeral_for"):
        return message["ephemeral_for"] == user_id
    channel = d.channels[message["channel_id"]]
    if channel["guild_id"] is None:
        return channel["recipients"][0]["id"] == user_id
    return bool(d.permissions(channel, user_id) & P["view_channel"])


# -- interactions ----------------------------------------------------------- #

def _start(d: Discord, kind: int, user_id: str, channel_id: str, data: Dict, label: str,
           message: Dict | None = None) -> Exchange:
    channel = d.channels[channel_id]
    guild_id = channel["guild_id"]
    ident = d.snowflake()
    exchange = Exchange(ident, f"token{ident}", kind, label, user_id, channel_id, guild_id,
                        d.loop.time(), message)
    d.exchanges[exchange.token] = exchange
    raw: Dict[str, Any] = {
        "id": ident, "application_id": APP, "type": kind, "token": exchange.token, "version": 1,
        "data": data, "channel_id": channel_id, "channel": {**channel, "permissions": str(ALL)},
        "locale": d.users[user_id].get("locale", "fr"), "entitlements": [], "entitlement_skus": [],
        "attachment_size_limit": 10_485_760, "context": 0 if guild_id else 1,
        "authorizing_integration_owners": {"0": guild_id or "0"},
        "app_permissions": str(d.me_in(channel))}
    if guild_id:
        guild = d.guilds[guild_id]
        raw.update(guild_id=guild_id, guild_locale=guild["preferred_locale"],
                   guild={"id": guild_id, "locale": guild["preferred_locale"],
                          "features": guild["features"]},
                   member={**d.members[guild_id][user_id],
                           "permissions": str(d.permissions(channel, user_id))})
    else:
        raw["user"] = d.users[user_id]
    if message is not None:
        raw["message"] = {k: v for k, v in message.items() if k != "ephemeral_for"}
    d.emit("INTERACTION_CREATE", raw)
    return exchange


def _resolved(d: Discord, guild_id: str | None, ids: List[str]) -> Dict:
    """The objects behind the ids of a select or an option."""
    out: Dict[str, Dict] = {}
    for ident in ids:
        if ident in d.users:
            out.setdefault("users", {})[ident] = d.users[ident]
            member = d.members.get(guild_id or "", {}).get(ident)
            if member:
                out.setdefault("members", {})[ident] = {
                    **{k: v for k, v in member.items() if k != "user"}, "permissions": "0"}
        elif ident in d.channels:
            out.setdefault("channels", {})[ident] = {**d.channels[ident], "permissions": str(ALL)}
        else:
            for role in d.guilds.get(guild_id or "", {}).get("roles", []):
                if role["id"] == ident:
                    out.setdefault("roles", {})[ident] = role
    return out


def attach(d: Discord, files: Dict[str, Dict], name: str) -> str:
    """A picture sent with an interaction; returns its id."""
    ident = d.snowflake()
    url = f"https://cdn.discordapp.com/ephemeral-attachments/{ident}/{name}"
    files[ident] = {"id": ident, "filename": name, "size": 67, "url": url, "proxy_url": url,
                    "content_type": "image/png", "width": 1, "height": 1}
    return ident


def press(d: Discord, user_id: str, control: Control, values: List[str] | None = None) -> Exchange:
    data: Dict[str, Any] = {"custom_id": control.custom_id, "component_type": control.kind,
                            "id": control.node.get("id", 1)}
    label = f"[{control.label}]"
    channel_id = control.message["channel_id"]
    if control.kind in SELECTS:
        data["values"] = values or []
        label += f" = {', '.join(values or []) or 'nothing'}"
        if control.kind != STRING:
            data["resolved"] = _resolved(d, d.channels[channel_id]["guild_id"], values or [])
    return _start(d, 3, user_id, channel_id, data, label, control.message)


def command(d: Discord, user_id: str, channel_id: str, path: str, **options: Any) -> Exchange:
    """``command(d, user, channel, "ticket add", member="123")``."""
    names = path.split()
    guild_id = d.channels[channel_id]["guild_id"]
    found = [c for c in d.commands.get(guild_id or "", []) + d.commands.get("", [])
             if c["name"] == names[0] and c["type"] == 1]
    if not found:
        raise LookupError(f"/{path} does not exist here")
    node, chain = found[0], []
    for name in names[1:]:
        node = next(o for o in node["options"] if o["name"] == name)
        chain.append(node)
    given, ids, files = [], [], {}
    for option in node.get("options") or []:
        if options.get(option["name"]) is not None:
            value = options[option["name"]]
            given.append({"name": option["name"], "type": option["type"], "value": value})
            if option["type"] in (6, 7, 8, 9):
                ids.append(value)
            elif option["type"] == 11:  # the value is the name of the file
                given[-1]["value"] = attach(d, files, value)
    for step in reversed(chain):
        given = [{"name": step["name"], "type": step["type"], "options": given}]
    data = {"id": found[0]["id"], "name": found[0]["name"], "type": 1, "options": given,
            "resolved": {**_resolved(d, guild_id, ids), "attachments": files}}
    if found[0].get("guild_id"):
        data["guild_id"] = guild_id
    shown = " ".join(f"{k}:{v}" for k, v in options.items() if v is not None)
    return _start(d, 2, user_id, channel_id, data, f"/{path} {shown}".strip())


def submit(d: Discord, exchange: Exchange, answers: Dict[str, Any]) -> Exchange:
    """Send the form that ``exchange`` opened. ``answers``: by ``custom_id``."""
    ids: List[str] = []
    files: Dict[str, Dict] = {}

    def fill(node: Dict) -> Dict:
        out = {"type": node["type"], "id": node.get("id", 1)}
        if node["type"] in (1,):
            return {**out, "components": [fill(c) for c in node["components"]]}
        if node["type"] == 18:
            return {**out, "component": fill(node["component"])}
        if "custom_id" not in node:
            return out
        value = answers.get(node["custom_id"])
        out["custom_id"] = node["custom_id"]
        if node["type"] in (*SELECTS, 19, 22):
            out["values"] = value or []
            if node["type"] == 19:  # names of files
                out["values"] = [attach(d, files, name) for name in out["values"]]
            elif node["type"] in SELECTS and node["type"] != STRING:
                ids.extend(out["values"])
        else:
            out["value"] = value if value is not None else (
                "" if node["type"] == INPUT else False if node["type"] == 23 else None)
        return out

    data = {"custom_id": exchange.modal["custom_id"],
            "components": [fill(c) for c in exchange.modal["components"]]}
    data["resolved"] = {**_resolved(d, exchange.guild_id, ids), "attachments": files}
    shown = ", ".join(repr(v)[:40] for v in answers.values())
    return _start(d, 5, exchange.user_id, exchange.channel_id, data,
                  f"form \"{exchange.modal['title']}\" ({shown})", exchange.message)


def fields(modal: Dict) -> List[Dict]:
    """What there is to fill in a form."""
    return [n for n in rules.walk(modal["components"]) if n.get("custom_id")]


def say(d: Discord, user_id: str, channel_id: str, text: str, **extra) -> Dict:
    channel = d.channels[channel_id]
    d.files = {}
    message = {
        "id": d.snowflake(), "channel_id": channel_id, "author": d.users[user_id], "content": text,
        "timestamp": dpy.utils.utcnow().isoformat(), "edited_timestamp": None, "tts": False,
        "mention_everyone": False, "mention_roles": [], "attachments": [], "embeds": [],
        "mentions": [d.users[i] for i in d.users if f"<@{i}>" in text],
        "components": [], "pinned": False, "type": 0, "flags": 0, "reactions": [], **extra}
    d.messages[channel_id][message["id"]] = message
    channel["last_message_id"] = message["id"]
    d.emit("MESSAGE_CREATE", d.outgoing(message))
    return message


# -- answers picked at random ------------------------------------------------ #

_WORDS = ("ok", "Bonjour, j'ai un souci avec mon rôle", "Remboursement ?", "12", "0", "-3", "😀",
          "@everyone", "https://moddy.app", "**gras** `code` ||spoiler||", "{user} {number}",
          "<@200000000000000004>", "a" * 90, "Équipe d'accueil", "  ", "3h", "1d", "#ff8800")


def text(rng: random.Random, low: int, high: int) -> str:
    words = rng.choice(_WORDS)
    if rng.random() < 0.15:
        words = "Très long texte. " * 300
    while len(words) < low:
        words += " mot"
    return words[:high]


def choose(d: Discord, rng: random.Random, guild_id: Optional[str], node: Dict) -> List[str]:
    """What somebody could really pick in this menu."""
    kind = node["type"]
    if kind == STRING:
        pool = [o["value"] for o in node["options"]]
    elif kind == CHANNEL:
        wanted = node.get("channel_types") or [0, 2, 4, 5, 13, 15]
        pool = [c["id"] for c in d.channels.values()
                if c["guild_id"] == guild_id and c["type"] in wanted and c["type"] not in THREADS]
    else:
        people = list(d.members.get(guild_id or "", {}))
        roles = [r["id"] for r in d.guilds[guild_id]["roles"]] if guild_id else []
        pool = {USER: people, ROLE: roles, MENTION: people + roles}[kind]
    low, high = node.get("min_values", 1), node.get("max_values", 1)
    high = min(high, len(pool))
    if high < low:
        return []
    return rng.sample(pool, rng.randint(low, max(low, min(high, 3))))


def answers(d: Discord, rng: random.Random, exchange: Exchange) -> Dict[str, Any]:
    """A form filled by somebody: mostly well, sometimes with nonsense."""
    out: Dict[str, Any] = {}
    for node in fields(exchange.modal):
        kind, required = node["type"], node.get("required", True)
        if not required and rng.random() < 0.35:
            continue
        if kind == INPUT:
            if node.get("value") and rng.random() < 0.4:
                out[node["custom_id"]] = node["value"]
            else:
                out[node["custom_id"]] = text(rng, node.get("min_length") or int(required),
                                              node.get("max_length") or 4000)
        elif kind in SELECTS:
            out[node["custom_id"]] = choose(d, rng, exchange.guild_id, node)
        elif kind == 19:
            out[node["custom_id"]] = ["picture.png"]
        elif kind == 21:
            out[node["custom_id"]] = rng.choice(node["options"])["value"]
        elif kind == 22:
            values = [o["value"] for o in node["options"]]
            out[node["custom_id"]] = rng.sample(values, rng.randint(1, len(values)))
        elif kind == 23:
            out[node["custom_id"]] = rng.random() < 0.5
        elif kind == 28:
            out[node["custom_id"]] = rng.randrange(0x1000000)
    return out
