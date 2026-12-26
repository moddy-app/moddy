"""What a restoration would do, computed before anything is touched.

``compute(backup, live, facts, elements, replace)`` compares the snapshot with
the server as it is now and lists every creation, change and deletion. The same
plan is shown to the owner, hashed (:attr:`Plan.digest`) and executed, so what
is applied is what was read.

Matching: same id first (same server), then same kind + name, in order, so two
channels with the same name are not merged. Two modes:

* **add** (default): creates what is missing and updates what differs. Nothing
  is ever deleted.
* **replace**: also deletes what the backup does not have.

Never touched, whatever the mode: roles above Moddy, roles owned by a bot or an
integration, channels Moddy cannot see, the community channels Discord requires.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Collection, Dict, FrozenSet, Iterable, List, Mapping, Optional, Tuple

from core.serverbackup import snapshot as snap
from core.serverbackup.elements import (
    CHANNELS, EMOJIS, MODULES, PERMISSIONS, ROLES, SETTINGS, STICKERS, clean_order,
)
from core.serverbackup.remap import remap

MAX_CHANNELS, MAX_ROLES = 500, 250
VIEW_CHANNEL, MANAGE_ROLES, ADMINISTRATOR = 1 << 10, 1 << 28, 1 << 3

CREATE, UPDATE, DELETE = "create", "update", "delete"
#: Placeholder prefix of something the restoration will create.
NEW = "new:"


@dataclass(frozen=True)
class Facts:
    """What the snapshots do not say about the destination and about Moddy."""

    guild_id: int
    bot_id: int
    bot_top: int = 0                               # position of Moddy's highest role
    bot_permissions: int = 0
    bot_admin: bool = False
    bot_roles: FrozenSet[str] = frozenset()
    features: FrozenSet[str] = frozenset()
    emoji_limit: int = 50                          # static, and as many animated
    sticker_limit: int = 5
    bitrate_limit: int = 96000
    hidden_channels: int = 0                       # exist, count, never touched
    protected_channels: FrozenSet[str] = frozenset()


@dataclass
class Op:
    kind: str                                      # CREATE / UPDATE / DELETE
    element: str
    name: str
    src: Optional[str] = None                      # id in the backup
    live: Optional[str] = None                     # id on the server
    data: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Plan:
    ops: List[Op] = field(default_factory=list)
    #: ``(reason, element, name)`` of what will NOT be done.
    skipped: List[Tuple[str, str, str]] = field(default_factory=list)
    #: Reasons that make the restoration impossible as asked.
    blockers: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    #: source id -> id here (or ``new:<source id>``).
    roles: Dict[str, str] = field(default_factory=dict)
    channels: Dict[str, str] = field(default_factory=dict)
    emojis: Dict[str, str] = field(default_factory=dict)
    order_roles: bool = False
    order_channels: bool = False
    #: Elements whose deletions must come first (Discord's limits).
    delete_first: List[str] = field(default_factory=list)
    replace: bool = False
    elements: List[str] = field(default_factory=list)

    def of(self, element: str, kind: Optional[str] = None) -> List[Op]:
        return [op for op in self.ops
                if op.element == element and (kind is None or op.kind == kind)]

    @property
    def empty(self) -> bool:
        return not (self.ops or self.order_roles or self.order_channels)

    @property
    def digest(self) -> str:
        body = [[op.kind, op.element, op.name, op.src, op.live, op.data] for op in self.ops]
        raw = json.dumps([body, sorted(self.skipped), self.blockers, self.order_roles,
                          self.order_channels, self.replace, self.elements],
                         sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def warn(self, code: str) -> None:
        if code not in self.warnings:
            self.warnings.append(code)


# --------------------------------------------------------------------------- #
# Channel permissions
# --------------------------------------------------------------------------- #

def grantable(facts: Facts) -> int:
    """The bits Moddy may write in a channel permission. Discord: only what the
    bot holds, and "Manage permissions" only for an administrator."""
    return -1 if facts.bot_admin else facts.bot_permissions & ~(MANAGE_ROLES | ADMINISTRATOR)


@dataclass
class Overwrites:
    items: List[Dict[str, Any]]
    dropped: bool = False                          # some permission Moddy cannot write
    missing: int = 0                               # roles / members that are not here


def overwrites(source: Iterable[Mapping[str, Any]], live: Iterable[Mapping[str, Any]],
               roles: Mapping[str, str], facts: Facts, *, same_guild: bool,
               keep: Collection[str] = ()) -> Overwrites:
    """The permissions to write on a channel.

    ``live``: what the channel has now. An entry the backup knows nothing about
    (a bot's role in ``keep``, Moddy, a member of another server) stays.
    """
    mask = grantable(facts)
    now = {(int(o["type"]), str(o["id"])): o for o in live}
    result: Dict[Tuple[int, str], Dict[str, Any]] = {}
    out = Overwrites([])
    known = set()
    for item in source:
        kind = int(item["type"])
        if kind == 0:
            target = roles.get(str(item["id"]))
        else:
            target = str(item["id"]) if same_guild else None
        if target is None:
            out.missing += 1
            continue
        known.add((kind, target))
        before = now.get((kind, target)) or {}
        bits = {}
        for side in ("allow", "deny"):
            wanted, had = int(item[side]), int(before.get(side) or 0)
            bits[side] = (wanted & mask) | (had & ~mask)
            out.dropped = out.dropped or bool((wanted ^ had) & ~mask)
        bits["deny"] &= ~bits["allow"]
        result[kind, target] = {"id": target, "type": kind,
                                "allow": str(bits["allow"]), "deny": str(bits["deny"])}
    mapped = set(roles.values())
    for key, item in now.items():
        kind, target = key
        if key in known:
            continue
        stays = (target in keep or target not in mapped) if kind == 0 else (
            not same_guild or target == str(facts.bot_id))
        if stays:
            result[key] = dict(snap.overwrite(item))
    _keep_moddy_in(result, facts)
    out.items = [v for v in result.values()
                 if v["type"] == 1 or v["allow"] != "0" or v["deny"] != "0"]
    return out


def _keep_moddy_in(result: Dict[Tuple[int, str], Dict[str, Any]], facts: Facts) -> None:
    """Moddy must still see what it restores (administrators always do)."""
    if facts.bot_admin:
        return
    me = result.get((1, str(facts.bot_id)))
    if me and int(me["allow"]) & VIEW_CHANNEL:
        return
    ids = {str(facts.guild_id), *facts.bot_roles}
    mine = [o for (kind, target), o in result.items() if kind == 0 and target in ids]
    denied = any(int(o["deny"]) & VIEW_CHANNEL for o in mine) or bool(
        me and int(me["deny"]) & VIEW_CHANNEL)
    if not denied:
        return
    me = me or {"id": str(facts.bot_id), "type": 1, "allow": "0", "deny": "0"}
    result[1, str(facts.bot_id)] = {**me, "allow": str(int(me["allow"]) | VIEW_CHANNEL),
                                    "deny": str(int(me["deny"]) & ~VIEW_CHANNEL)}


def _same(a: Iterable[Mapping[str, Any]], b: Iterable[Mapping[str, Any]]) -> bool:
    def norm(items):
        return {(int(o["type"]), str(o["id"]), str(o["allow"]), str(o["deny"])) for o in items
                if int(o["type"]) == 1 or int(o["allow"]) or int(o["deny"])}
    return norm(a) == norm(b)


# --------------------------------------------------------------------------- #
# The plan
# --------------------------------------------------------------------------- #

class _Pool:
    """Live items not matched yet, by id and by key; first come, first matched."""

    def __init__(self, items: Iterable[Mapping[str, Any]]):
        self.items = {item["id"]: item for item in items}

    def take(self, item_id: Optional[str]) -> Optional[Mapping[str, Any]]:
        return self.items.pop(item_id, None) if item_id else None

    def find(self, test) -> Optional[Mapping[str, Any]]:
        for item in self.items.values():
            if test(item):
                return self.items.pop(item["id"])
        return None


def compute(backup: Mapping[str, Any], live: Mapping[str, Any], facts: Facts,
            elements: Iterable[str], *, replace: bool = False) -> Plan:
    wanted = clean_order(elements)
    plan = Plan(replace=replace, elements=wanted)
    same = backup["guild"]["id"] == str(facts.guild_id)
    _roles(plan, backup, live, facts, same)
    channels = _match_channels(plan, backup, live, same)
    _match_emojis(plan, backup, live, facts, same)
    _channels(plan, backup, live, facts, channels)
    if PERMISSIONS in wanted:
        _permissions(plan, backup, live, facts, channels, same)
    if SETTINGS in wanted:
        _settings(plan, backup, live, facts)
    if STICKERS in wanted:
        _stickers(plan, backup, live, facts, same)
    if MODULES in wanted:
        _modules(plan, backup, live)
    return plan


def _roles(plan: Plan, backup, live, facts: Facts, same: bool) -> None:
    here_everyone = str(facts.guild_id)
    everyone = backup["guild"]["everyone_id"]
    now = {r["id"]: r for r in live["roles"]}
    pool = _Pool(sorted((r for r in now.values() if not r["managed"] and r["id"] != here_everyone),
                        key=lambda r: -r.get("position", 0)))
    managed = _Pool(r for r in now.values() if r["managed"])
    plan.roles[everyone] = here_everyone

    source = [r for r in backup["roles"] if r["id"] != everyone]
    pairs: Dict[str, Optional[Mapping[str, Any]]] = {}
    for role in source:                                          # same id first
        if same:
            pairs[role["id"]] = (managed if role["managed"] else pool).take(role["id"])
    for role in sorted(source, key=lambda r: -r.get("position", 0)):
        if pairs.get(role["id"]):
            continue
        if role["managed"]:
            found = managed.find(lambda r: r.get("ours") if role.get("ours")
                                 else (not r.get("ours") and r["name"] == role["name"]))
        else:
            found = pool.find(lambda r: r["name"] == role["name"])
        pairs[role["id"]] = found
    for src, match in pairs.items():
        if match:
            plan.roles[src] = match["id"]

    if ROLES not in plan.elements:
        return
    mask = -1 if facts.bot_admin else facts.bot_permissions
    base = next((r for r in backup["roles"] if r["id"] == everyone), None)
    if base and "permissions" in base:
        value = _permission_bits(plan, base, now[here_everyone], mask)
        if value != now[here_everyone]["permissions"]:
            plan.ops.append(Op(UPDATE, ROLES, "@everyone", everyone, here_everyone,
                               {"permissions": value}))
    created = 0
    for role in sorted((r for r in source if not r["managed"]), key=lambda r: -r["position"]):
        match = pairs[role["id"]]
        if match and match["position"] >= facts.bot_top:
            plan.skipped.append(("role_above", ROLES, role["name"]))
            continue
        data = {"name": role["name"], "color": role["color"], "hoist": role["hoist"],
                "mentionable": role["mentionable"],
                "permissions": _permission_bits(plan, role, match, mask)}
        if role["colors"] and "ENHANCED_ROLE_COLORS" in facts.features:
            data["colors"] = role["colors"]
        if role["unicode_emoji"] or role["icon"]:
            if "ROLE_ICONS" in facts.features:
                data["unicode_emoji"], data["icon"] = role["unicode_emoji"], role["icon"]
            else:
                plan.warn("role_icons")
        if match is None:
            created += 1
            plan.roles[role["id"]] = NEW + role["id"]
            plan.ops.append(Op(CREATE, ROLES, role["name"], role["id"], None, data))
            continue
        changes = {k: v for k, v in data.items() if match.get(k) != v}
        if changes:
            plan.ops.append(Op(UPDATE, ROLES, role["name"], role["id"], match["id"], changes))

    movable = [r["id"] for r in snap.by_rank(source)
               if not r["managed"] and not (pairs[r["id"]]
                                            and pairs[r["id"]]["position"] >= facts.bot_top)]
    current = [pairs[i] for i in movable if pairs[i]]
    plan.order_roles = len(movable) > 1 and (bool(created) or current != snap.by_rank(current))

    deleted = 0
    if plan.replace:
        for role in pool.items.values():
            if role["position"] >= facts.bot_top:
                plan.skipped.append(("role_above", ROLES, role["name"]))
            else:
                deleted += 1
                plan.ops.append(Op(DELETE, ROLES, role["name"], None, role["id"]))
    _room(plan, ROLES, len(now), created, deleted, MAX_ROLES, "too_many_roles")


def _permission_bits(plan: Plan, role, match, mask: int) -> str:
    """Moddy can only give (or take) the permissions it has."""
    had = int(match["permissions"]) if match else 0
    want = int(role["permissions"])
    if (want ^ had) & ~mask:
        plan.warn("role_permissions")
    return str((want & mask) | (had & ~mask))


def _room(plan: Plan, element: str, now: int, created: int, deleted: int, limit: int,
          code: str) -> None:
    if now + created - deleted > limit:
        plan.blockers.append(code)
    elif deleted and now + created > limit:
        plan.delete_first.append(element)


def _match_channels(plan: Plan, backup, live, same: bool) -> Dict[str, Mapping[str, Any]]:
    """source id -> the channel here. Categories first: a parent helps matching."""
    pool = _Pool(snap.by_position(live["channels"]))
    pairs: Dict[str, Mapping[str, Any]] = {}
    source = sorted(snap.by_position(backup["channels"]), key=lambda c: c["type"] != snap.CATEGORY)

    def family(c):
        return snap.FAMILY[c["type"]]

    if same:
        for item in source:
            found = pool.items.get(item["id"])
            if found and family(found) == family(item):
                pairs[item["id"]] = pool.take(item["id"])
    for strict in (True, False):
        for item in source:
            if item["id"] in pairs:
                continue
            parent = pairs.get(item["parent_id"] or "", {}).get("id")
            found = pool.find(lambda c: family(c) == family(item) and c["name"] == item["name"]
                              and (not strict or c["parent_id"] == parent))
            if found:
                pairs[item["id"]] = found
    plan.channels.update({src: item["id"] for src, item in pairs.items()})
    return pairs


def channel_type(kind: int, features: Collection[str]) -> int:
    """Announcement and stage channels only exist on community servers."""
    if "COMMUNITY" in features:
        return kind
    return {snap.NEWS: snap.TEXT, snap.STAGE: snap.VOICE}.get(kind, kind)


def _emoji_here(plan: Plan, emoji_id: Optional[str]) -> Optional[str]:
    found = plan.emojis.get(emoji_id or "")
    return found if found and not found.startswith(NEW) else None


def tags(plan: Plan, source: Iterable[Mapping[str, Any]], live: Iterable[Mapping[str, Any]]
         ) -> List[Dict[str, Any]]:
    """Forum tags: those already here keep their id (posts stay tagged), and the
    ones the backup does not know stay too."""
    here = {tag["name"]: tag for tag in live}
    out = []
    for tag in source:
        item = {"name": tag["name"], "moderated": tag["moderated"], "emoji_name": tag["emoji_name"],
                "emoji_id": _emoji_here(plan, tag["emoji_id"])}
        if tag["emoji_id"]:
            item["emoji_name"] = None
        old = here.pop(tag["name"], None)
        if old and old.get("id"):
            item["id"] = old["id"]
        out.append(item)
    return (out + [dict(tag) for tag in here.values()])[:20]


def _channel_data(plan: Plan, item, match, facts: Facts) -> Dict[str, Any]:
    data = {k: item[k] for k in snap.CHANNEL_FIELDS[snap.FAMILY[item["type"]]] if k in item}
    data["name"] = item["name"]
    if "bitrate" in data:
        data["bitrate"] = min(int(data["bitrate"]), facts.bitrate_limit)
    if "available_tags" in data:
        data["available_tags"] = tags(plan, data["available_tags"],
                                      (match or {}).get("available_tags") or ())
        reaction = data["default_reaction_emoji"]
        if reaction and reaction["emoji_id"]:
            here = _emoji_here(plan, reaction["emoji_id"])
            data["default_reaction_emoji"] = {"emoji_id": here, "emoji_name": None} if here else None
    return data


def _channels(plan: Plan, backup, live, facts: Facts, pairs) -> None:
    if CHANNELS not in plan.elements:
        return
    source = sorted(snap.by_position(backup["channels"]), key=lambda c: c["type"] != snap.CATEGORY)
    ids = {c["id"] for c in source}
    created, moved, used = 0, False, {c["id"] for c in pairs.values()}
    for item in source:
        match = pairs.get(item["id"])
        parent = item["parent_id"]
        # A category that was not saved (hidden from Moddy): leave the channel where it is.
        parent_known = parent is None or parent in ids
        data = _channel_data(plan, item, match, facts)
        if match is None:
            created += 1
            plan.channels[item["id"]] = NEW + item["id"]
            data["type"] = channel_type(item["type"], facts.features)
            if data["type"] != item["type"]:
                plan.warn("community_types")
            data["parent"] = parent if parent_known else None
            plan.ops.append(Op(CREATE, CHANNELS, item["name"], item["id"], None, data))
            if PERMISSIONS not in plan.elements or "overwrites" not in item:
                if any(int(o["deny"]) & VIEW_CHANNEL for o in item.get("overwrites") or ()) \
                        or "overwrites" not in item:
                    plan.warn("channels_public")
            continue
        changes = {k: v for k, v in data.items() if match.get(k) != v}
        kind = channel_type(item["type"], facts.features)
        if {kind, match["type"]} == {snap.TEXT, snap.NEWS} and "COMMUNITY" in facts.features:
            changes["type"] = kind
        here = plan.channels.get(parent) if parent else None
        if parent_known and here != match["parent_id"]:
            changes["parent"] = parent
            moved = True
        if changes:
            plan.ops.append(Op(UPDATE, CHANNELS, item["name"], item["id"], match["id"], changes))

    here_order = [c["id"] for c in snap.by_position(live["channels"]) if c["id"] in used]
    want_order = [pairs[c["id"]]["id"] for c in snap.by_position(source) if c["id"] in pairs]
    groups = {c["id"]: (c["parent_id"], snap.FAMILY[c["type"]] == "voice",
                        c["type"] == snap.CATEGORY) for c in live["channels"]}

    def grouped(order):
        out: Dict[Any, List[str]] = {}
        for channel_id in order:
            out.setdefault(groups[channel_id], []).append(channel_id)
        return out

    plan.order_channels = bool(source) and (
        bool(created) or moved or grouped(here_order) != grouped(want_order))

    deleted = 0
    if plan.replace:
        for item in live["channels"]:
            if item["id"] in used:
                continue
            if item["id"] in facts.protected_channels:
                plan.skipped.append(("community_channel", CHANNELS, item["name"]))
                continue
            deleted += 1
            plan.ops.append(Op(DELETE, CHANNELS, item["name"], None, item["id"]))
    if facts.hidden_channels:
        plan.warn("hidden_channels")
    _room(plan, CHANNELS, len(live["channels"]) + facts.hidden_channels, created, deleted,
          MAX_CHANNELS, "too_many_channels")


def managed_here(live: Mapping[str, Any]) -> List[str]:
    return [r["id"] for r in live["roles"] if r["managed"]]


def _permissions(plan: Plan, backup, live, facts: Facts, pairs, same: bool) -> None:
    keep = managed_here(live)
    for item in backup["channels"]:
        if "overwrites" not in item:
            continue
        match = pairs.get(item["id"])
        if match is None and CHANNELS not in plan.elements:
            plan.skipped.append(("channel_missing", PERMISSIONS, item["name"]))
            continue
        result = overwrites(item["overwrites"], (match or {}).get("overwrites") or (),
                            plan.roles, facts, same_guild=same, keep=keep)
        if result.dropped:
            plan.warn("channel_permissions")
        if result.missing:
            plan.warn("missing_targets")
        if match is not None and not _same(result.items, match.get("overwrites") or ()):
            plan.ops.append(Op(UPDATE, PERMISSIONS, item["name"], item["id"], match["id"],
                               {"overwrites": sorted(result.items,
                                                     key=lambda o: (o["type"], o["id"]))}))


def _settings(plan: Plan, backup, live, facts: Facts) -> None:
    source, now = backup["settings"], live["settings"]
    community = "COMMUNITY" in facts.features
    for key in snap.GUILD_FIELDS:
        if key not in source or source[key] == now.get(key):
            continue
        if key in ("description", "preferred_locale") and not community:
            continue                                  # only exist on community servers
        if source[key] is None and key != "description":
            continue
        plan.ops.append(Op(UPDATE, SETTINGS, key, data={"value": source[key]}))
    for key in snap.GUILD_CHANNELS:
        target = source.get(key)
        here = plan.channels.get(target) if target else None
        if target and here is None:
            plan.skipped.append(("channel_missing", SETTINGS, key))
        elif here != now.get(key):
            plan.ops.append(Op(UPDATE, SETTINGS, key, data={"channel": target}))
    for key, value in (source.get("images") or {}).items():
        feature = snap.GUILD_IMAGES[key]
        if value == (now.get("images") or {}).get(key):
            continue
        if feature and feature not in facts.features:
            plan.skipped.append(("feature", SETTINGS, key))
            continue
        plan.ops.append(Op(UPDATE, SETTINGS, key, data={"image": key}))


def _match_named(items, live_items, same: bool):
    """``[(source, match)]`` + what is left here, by id then by name."""
    pool = _Pool(live_items)
    pairs = {i["id"]: pool.take(i["id"]) for i in items} if same else {}
    for item in items:
        if not pairs.get(item["id"]):
            pairs[item["id"]] = pool.find(lambda e: e["name"] == item["name"])
    return [(i, pairs[i["id"]]) for i in items], list(pool.items.values())


def _match_emojis(plan: Plan, backup, live, facts: Facts, same: bool) -> None:
    pairs, extra = _match_named(backup["emojis"], live["emojis"], same)
    wanted = EMOJIS in plan.elements
    extra = extra if plan.replace and wanted else []
    room = {a: facts.emoji_limit - sum(1 for e in live["emojis"] if e["animated"] is a)
            for a in (False, True)}
    after = {a: room[a] + sum(1 for e in extra if e["animated"] is a) for a in room}
    created = {False: 0, True: 0}
    for item, match in pairs:
        if match:
            plan.emojis[item["id"]] = match["id"]
            if wanted and match["name"] != item["name"]:
                plan.ops.append(Op(UPDATE, EMOJIS, item["name"], item["id"], match["id"],
                                   {"name": item["name"]}))
        elif wanted and created[item["animated"]] < after[item["animated"]]:
            created[item["animated"]] += 1
            plan.emojis[item["id"]] = NEW + item["id"]
            plan.ops.append(Op(CREATE, EMOJIS, item["name"], item["id"], None,
                               {"roles": item["roles"]}))
        elif wanted:
            plan.skipped.append(("no_room", EMOJIS, item["name"]))
    if any(created[a] > max(room[a], 0) for a in created):
        plan.delete_first.append(EMOJIS)
    plan.ops += [Op(DELETE, EMOJIS, e["name"], None, e["id"]) for e in extra]


def _stickers(plan: Plan, backup, live, facts: Facts, same: bool) -> None:
    pairs, extra = _match_named(backup["stickers"], live["stickers"], same)
    extra = extra if plan.replace else []
    room = facts.sticker_limit - len(live["stickers"])
    created = 0
    for item, match in pairs:
        if match:
            continue
        if created < room + len(extra):
            created += 1
            plan.ops.append(Op(CREATE, STICKERS, item["name"], item["id"], None, {
                "description": item["description"], "tags": item["tags"],
                "format_type": item["format_type"]}))
        else:
            plan.skipped.append(("no_room", STICKERS, item["name"]))
    if created > max(room, 0):
        plan.delete_first.append(STICKERS)
    plan.ops += [Op(DELETE, STICKERS, s["name"], None, s["id"]) for s in extra]


def known_ids(backup: Mapping[str, Any]) -> set:
    return {i["id"] for key in ("roles", "channels", "emojis") for i in backup[key]}


def id_map(plan: Plan) -> Dict[str, str]:
    """Every id that already has an equivalent here."""
    return {src: here for group in (plan.roles, plan.channels, plan.emojis)
            for src, here in group.items() if not here.startswith(NEW)}


def _modules(plan: Plan, backup, live) -> None:
    ids, known = id_map(plan), known_ids(backup)
    pending = any(here.startswith(NEW) for group in (plan.roles, plan.channels, plan.emojis)
                  for here in group.values())
    for module_id, config in backup["modules"].items():
        if not pending and remap(config, ids, known) == live["modules"].get(module_id):
            continue
        plan.ops.append(Op(UPDATE, MODULES, module_id, module_id))
    if backup.get("language") and backup["language"] != live.get("language"):
        plan.ops.append(Op(UPDATE, MODULES, "language", data={"value": backup["language"]}))
