"""The common charter of every shade (PLAN §7 bis), loaded from ``charter.md``.

``charter.md`` is the source of truth. It holds two tagged forms:

- the **compact** form (between ``<!-- compact:start -->`` and
  ``<!-- compact:end -->``), injected into every turn as prompt layer 1;
- the **long** form with examples, for evaluation and the team.

The version is a hash of the whole file: any edit changes it, and it is stored
with every turn (``shade_turns.charter_version``). Nothing a server configures
can reach this module.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Dict, Tuple

CHARTER_PATH = Path(__file__).with_name("charter.md")

_RULE = re.compile(r"^((?:RL|CR)-\d{2}) (.+)$", re.MULTILINE)
_HEADING = re.compile(r"^### ((?:RL|CR)-\d{2}) — ", re.MULTILINE)


class CharterError(RuntimeError):
    """``charter.md`` is missing a section or has a malformed rule."""


@dataclass(frozen=True)
class Charter:
    version: str
    compact: str
    long: str
    rules: Dict[str, str]  # id → compact wording, in file order

    @property
    def ids(self) -> Tuple[str, ...]:
        return tuple(self.rules)


def _section(text: str, name: str) -> str:
    start, end = f"<!-- {name}:start -->", f"<!-- {name}:end -->"
    try:
        body = text.split(start, 1)[1].split(end, 1)[0]
    except IndexError as exc:
        raise CharterError(f"charter.md has no {name!r} section") from exc
    return body.strip()


def parse(text: str) -> Charter:
    compact = _section(text, "compact")
    long = _section(text, "long")
    rules: Dict[str, str] = {}
    for rule_id, wording in _RULE.findall(compact):
        if rule_id in rules:
            raise CharterError(f"duplicate rule id {rule_id}")
        rules[rule_id] = wording.strip()
    long_ids = _HEADING.findall(long)
    if sorted(long_ids) != sorted(rules):
        raise CharterError("compact and long forms do not list the same rules")
    version = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    return Charter(version=version, compact=compact, long=long, rules=rules)


@lru_cache(maxsize=1)
def load() -> Charter:
    """The charter, read once (at import of the brain, i.e. at startup)."""
    return parse(CHARTER_PATH.read_text(encoding="utf-8"))


def version() -> str:
    return load().version


def compact() -> str:
    return load().compact
