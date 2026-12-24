"""Backup codes, and everything a person may type where a code is expected.

A code is the only thing needed to read a backup from another server, so it
cannot be guessed: 16 characters of Crockford's alphabet (80 bits), without the
letters people mix up (I, L, O, U).
"""

from __future__ import annotations

import re
import secrets
from typing import NamedTuple, Optional

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
LENGTH = 16

BACKUP, TEMPLATE, BACKUP_ID = "backup", "template", "id"

_CONFUSED = str.maketrans({"O": "0", "I": "1", "L": "1"})
_TEMPLATE_URL = re.compile(
    r"^<?(?:https?://)?(?:www\.|ptb\.|canary\.)?"
    r"(?:discord\.new/|discord(?:app)?\.com/template/)([A-Za-z0-9_-]{2,40})/?(?:\?\S*)?>?$",
    re.IGNORECASE)
_TEMPLATE_CODE = re.compile(r"^[A-Za-z0-9]{12}$")
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"

#: What a button carries: ``b.<uuid of the backup>`` or ``t.<template code>``.
REF_PATTERN = rf"b\.{_UUID}|t\.[A-Za-z0-9_-]{{2,40}}"
_REF = re.compile(rf"^(?:{REF_PATTERN})$")


class Source(NamedTuple):
    kind: str       # BACKUP (a code), BACKUP_ID (a uuid) or TEMPLATE
    value: str


def new_code() -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(LENGTH))


def pretty(code: str) -> str:
    return "-".join(code[i:i + 4] for i in range(0, len(code), 4))


def parse(text: Optional[str]) -> Optional[Source]:
    """A backup code, a Discord template link / code, or a button reference."""
    value = (text or "").strip().strip("`")
    if _REF.match(value):
        return Source(BACKUP_ID if value[0] == "b" else TEMPLATE, value[2:])
    link = _TEMPLATE_URL.match(value)
    if link:
        return Source(TEMPLATE, link.group(1))
    bare = re.sub(r"[\s-]", "", value).upper().translate(_CONFUSED)
    if len(bare) == LENGTH and all(c in ALPHABET for c in bare):
        return Source(BACKUP, bare)
    if _TEMPLATE_CODE.match(value):
        return Source(TEMPLATE, value)
    return None
