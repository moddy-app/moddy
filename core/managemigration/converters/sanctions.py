"""Manage ``sanctions`` -> Moddy cases: history, written silently.

One case per Manage sanction: a case has a single reason and its sanction notes
are not shown, so grouping a member's history under one case would hide most of
it. Ids are derived from Manage's sanction id, so a second run adds nothing.

A warn removed in Manage is deleted there, so an ``unwarn`` never revokes a warn
that is still in the export: it is kept as an entry of its own.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

from utils.i18n import t

from ..base import Conversion, Converter, integer, moment, snowflake, text
from ._common import items, mapping, part

ACTIONS = {"warn": "warn", "mute": "mute", "ban": "ban", "tempban": "ban"}
RECORDS = ("kick", "softban", "note")
REVERSALS = {"unwarn": "warn", "unmute": "mute", "unban": "ban", "untempban": "ban"}
#: A tempban over for less than this and never lifted is left to the expiry
#: loop, which unbans. Older ones are only history.
STILL_DUE = timedelta(days=7)
_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "moddy:manage-migration:sanction")


def _id(key: str, what: str) -> uuid.UUID:
    return uuid.uuid5(_NAMESPACE, f"{key}:{what}")


def _read(data, report):
    entries, invalid = [], 0
    for index, item in enumerate(items(data.get("items"))):
        user = snowflake(item.get("userId"))
        kind = item.get("type")
        source_id = text(str(item.get("id") or ""), 64)
        if user is None or not source_id or not (
                kind in ACTIONS or kind in RECORDS or kind in REVERSALS):
            invalid += 1
            continue
        entries.append((moment(item.get("createdAt")), index, user, kind, source_id, item))
    if invalid:
        report.miss("sanctions_invalid", count=invalid)
    return entries


def convert(source, view, report) -> Conversion:
    data, _ = part(source)
    result = Conversion(report=report)
    entries = _read(data, report)
    entries.sort(key=lambda e: (e[0] or view.now, e[1]))

    def say(key: str, **values) -> str:
        return t(f"manage_migration.sanctions.{key}", locale=view.locale, **values)

    cases, standing, long_mutes = [], {}, 0
    for created, _, user, kind, source_id, item in entries:
        created = created or view.now
        key = f"manage:{view.guild_id}:{source_id}"
        moderator = snowflake(item.get("moderatorId"))
        issuer = "discord_user" if moderator else "external"
        author = "discord_user" if moderator else "system"
        moderator = str(moderator) if moderator else None
        reason = text(item.get("reason"), 1500) or text(
            mapping(item.get("extra")).get("detail") or item.get("detail"), 1500)
        reason = reason or say("no_reason")
        if kind not in ("warn", "mute", "ban"):
            reason = f"{say('kind.' + kind)}: {reason}"

        case = {"id": _id(key, "case"), "user_id": str(user), "issuer_type": issuer,
                "issuer_id": moderator, "reason": reason, "status": "closed",
                "created_at": created, "updated_at": created, "sanction": None, "events": []}

        def event(what, type_, at, who=moderator, who_type=author, content=None, payload=None):
            case["events"].append({
                "id": _id(key, what), "type": type_, "author_type": who_type,
                "author_id": who, "content": content,
                "payload": {**(payload or {}), "source": "manage"}, "created_at": at})

        event("origin", "comment", created, None, "system",
              content=say("imported", id=source_id))
        proof = str(item.get("proofUrl") or "").strip()
        if proof.startswith(("http://", "https://")):
            event("proof", "evidence", created, payload={"url": proof[:2000]})

        if kind in ACTIONS:
            expires = moment(item.get("expiresAt"))
            lifted = moment(item.get("liftedAt"))
            if kind == "mute" and expires is None:
                duration = integer(mapping(item.get("extra")).get("durationMs")
                                   or item.get("durationMs"), 0, 0, 10 ** 12)
                status = "expired"   # a native timeout: history only
                expires = created + timedelta(milliseconds=duration) if duration else None
            elif lifted is not None:
                status = "expired" if expires and expires <= lifted else "revoked"
            elif expires is not None and expires <= view.now:
                status = "active" if kind == "tempban" and view.now - expires < STILL_DUE \
                    else "expired"
            else:
                status = "active"
            sanction = {"id": _id(key, "sanction"), "action": ACTIONS[kind],
                        "status": status, "expires_at": expires, "created_at": created,
                        "issuer_type": issuer, "issuer_id": moderator,
                        "revoked_at": lifted if status == "revoked" else None,
                        "revoked_by_type": "external" if status == "revoked" else None,
                        "revoked_by_id": None}
            case["sanction"] = sanction
            event("added", "sanction_added", created,
                  payload={"sanction_id": str(sanction["id"]), "action": sanction["action"]})
            standing.setdefault((user, sanction["action"]), []).append(case)
        elif kind in REVERSALS:
            action = REVERSALS[kind]
            previous = standing.get((user, action), [])
            # A later ban replaces the earlier one: the unban closes them all.
            matched = [c for c in previous if action != "warn"
                       or c["sanction"]["status"] == "revoked"]
            if action != "warn":
                previous.clear()
            elif matched:
                matched = matched[-1:]
                previous.remove(matched[0])
            if matched:
                for earlier in matched:
                    sanction = earlier["sanction"]
                    if sanction["status"] == "expired" and sanction["expires_at"] \
                            and sanction["expires_at"] <= created:
                        continue
                    sanction.update(status="revoked", revoked_at=sanction["revoked_at"] or created,
                                    revoked_by_type=issuer, revoked_by_id=moderator)
                    earlier["updated_at"] = max(earlier["updated_at"], created)
                    earlier["events"].append({
                        "id": _id(key, f"revoke:{sanction['id']}"), "type": "sanction_revoked",
                        "author_type": author, "author_id": moderator, "content": None,
                        "payload": {"sanction_id": str(sanction["id"]), "source": "manage"},
                        "created_at": created})
                continue
        cases.append(case)

    newest_ban = {}
    for case in cases:
        sanction = case["sanction"]
        if sanction and sanction["action"] == "ban" and sanction["status"] == "active":
            older = newest_ban.get(case["user_id"])
            # A member has one ban: an older one must not expire and lift it.
            if older is not None:
                older["sanction"]["status"] = "expired"
                older["status"] = "closed"
            newest_ban[case["user_id"]] = case
        if sanction and sanction["status"] == "active":
            case["status"] = "open"
            if sanction["action"] == "mute" and sanction["expires_at"] \
                    and sanction["expires_at"] - view.now > timedelta(days=28):
                long_mutes += 1

    if long_mutes:
        report.miss("sanctions_mute_over_28", count=long_mutes)
    if cases:
        result.rows["cases"] = cases
        report.count("sanctions", sum(1 for c in cases if c["sanction"]))
        report.count("notes", sum(1 for c in cases if not c["sanction"]))
    return result


CONVERTERS = (Converter("sanctions", None, convert),)
