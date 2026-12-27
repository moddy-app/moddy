"""Conditions of a position: their shape and how one member stands against them.

Pure: no Discord, no database, no translation. What is known about a member is a
``facts`` dictionary collected by ``services/recruitment_requirements.py``; a
fact that could not be read is **absent**, and its condition is ``unknown``,
which never blocks an application.

Facts: ``level``, ``balance``, ``server_days``, ``account_days``, ``invites``
(numbers), ``boosting``, ``server_tag``, ``altguard`` (booleans), ``roles``
(set of role ids), ``sanction_days`` / ``refused_days`` (days since the latest
one, ``None`` when there never was one).
"""

from __future__ import annotations

import hashlib
import re
import secrets
from typing import Any, Collection, Dict, List, Mapping, Optional, Sequence

MAX_REQUIREMENTS = 10
MAX_TEXT = 200
MAX_ROLES = 5

#: type -> ``(parameter, lowest, highest)`` of the types defined by one number.
NUMERIC: Dict[str, tuple] = {
    "level": ("min", 1, 1000),
    "balance": ("min", 1, 10**12),
    "server_days": ("min", 1, 3650),
    "account_days": ("min", 1, 3650),
    "no_sanction": ("days", 0, 3650),
    "invites": ("min", 1, 1000),
    "cooldown": ("days", 1, 365),
}
ROLE_TYPES = ("role", "not_role")
FLAG_TYPES = ("boosting", "server_tag", "altguard")
TYPES = ("custom", "level", "balance", "server_days", "account_days", "role", "not_role",
         "no_sanction", "invites", "boosting", "server_tag", "altguard", "cooldown")
#: The types a position may hold more than once.
REPEATABLE = ("custom", "role", "not_role")

_ID = re.compile(r"^r_[0-9a-f]{8}$")


def new_requirement_id() -> str:
    return f"r_{secrets.token_hex(4)}"


def _whole(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    text = str(value if value is not None else "").strip()
    return int(text) if text.isdigit() else None


def normalize_requirement(raw: Any) -> Optional[Dict[str, Any]]:
    """One condition, or ``None`` when its type or parameter is unusable."""
    if not isinstance(raw, dict) or raw.get("type") not in TYPES:
        return None
    kind = raw["type"]
    rid = str(raw.get("id") or "")
    out: Dict[str, Any] = {"id": rid if _ID.match(rid) else new_requirement_id(),
                           "type": kind, "strict": raw.get("strict") is not False}
    if kind == "custom":
        text = " ".join(str(raw.get("text") or "").split())[:MAX_TEXT]
        if not text:
            return None
        out["text"] = text
    elif kind in NUMERIC:
        key, low, high = NUMERIC[kind]
        value = _whole(raw.get(key))
        if value is None or value < low:
            return None
        out[key] = min(value, high)
    elif kind in ROLE_TYPES:
        ids: List[int] = []
        for item in raw.get("role_ids") if isinstance(raw.get("role_ids"), list) else []:
            number = _whole(item)
            if number and number not in ids:
                ids.append(number)
        if not ids:
            return None
        out["role_ids"] = ids[:MAX_ROLES]
    return out


def normalize_requirements(raw: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for item in raw if isinstance(raw, list) else []:
        requirement = normalize_requirement(item)
        if requirement is None:
            continue
        kind = requirement["type"]
        if kind not in REPEATABLE and any(r["type"] == kind for r in out):
            continue
        while any(r["id"] == requirement["id"] for r in out):
            requirement["id"] = new_requirement_id()
        out.append(requirement)
    return out[:MAX_REQUIREMENTS]


def from_conditions(position_id: str, text: Any) -> List[Dict[str, Any]]:
    """The old free ``conditions`` text: one custom condition per line, bullets
    removed. The ids are the backend's (``_legacy_requirements``), so both read
    the same conditions until the config is saved again."""
    if not isinstance(text, str):
        return []
    lines = [line.strip().lstrip("-*•").strip() for line in text.splitlines()]
    return normalize_requirements([
        {"id": "r_" + hashlib.sha256(f"{position_id}:{n}:{line}".encode()).hexdigest()[:8],
         "type": "custom", "text": line[:MAX_TEXT]}
        for n, line in enumerate([line for line in lines if line][:MAX_REQUIREMENTS])])


def evaluate(requirement: Mapping[str, Any], facts: Mapping[str, Any],
             confirmed: Optional[Collection[str]] = None):
    """``(status, current)``. ``confirmed``: the custom conditions the candidate
    ticked, ``None`` before the form is sent."""
    kind = requirement["type"]
    if kind == "custom":
        if confirmed is None or requirement["id"] in confirmed:
            return "confirm", None
        return "unmet", None

    fact = {"role": "roles", "not_role": "roles", "no_sanction": "sanction_days",
            "cooldown": "refused_days"}.get(kind, kind)
    if fact not in facts:
        return "unknown", None
    value = facts[fact]
    current = None
    if kind in ("level", "balance", "server_days", "account_days", "invites"):
        met, current = value >= requirement["min"], value
    elif kind in ROLE_TYPES:
        has = bool(set(value) & set(requirement["role_ids"]))
        met = has if kind == "role" else not has
    elif kind == "no_sanction":
        met = value is None or (requirement["days"] > 0 and value >= requirement["days"])
    elif kind == "cooldown":
        met, current = value is None or value >= requirement["days"], value
    else:
        met = bool(value)
    return ("met" if met else "unmet"), current


def report(requirements: Sequence[Mapping[str, Any]], facts: Mapping[str, Any],
           confirmed: Optional[Collection[str]] = None) -> List[Dict[str, Any]]:
    """Every condition with where the member stands."""
    out = []
    for requirement in requirements:
        status, current = evaluate(requirement, facts, confirmed)
        out.append({**requirement, "status": status, "current": current})
    return out


def blocking(entries: Sequence[Mapping[str, Any]]) -> Optional[str]:
    """Why these results forbid sending: ``requirements_unmet``,
    ``confirmation_missing`` or ``None``."""
    unmet = [e for e in entries if e["strict"] and e["status"] == "unmet"]
    if not unmet:
        return None
    return ("requirements_unmet" if any(e["type"] != "custom" for e in unmet)
            else "confirmation_missing")
