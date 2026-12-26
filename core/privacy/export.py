"""The file a user downloads: a ZIP with ``data.json`` and a readable note.

JSON because the right to portability asks for a structured, commonly used,
machine-readable format. Discord ids are written as text: past 2^53 a number
is silently rounded by JavaScript and by spreadsheets.
"""

from __future__ import annotations

import base64
import io
import json
import zipfile
from datetime import date, datetime
from typing import Any, Dict, List

FORMAT_VERSION = 1
_SAFE_INTEGER = 2 ** 53 - 1


PAGE_NAME = "moddy-data.html"


def jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (bool, float, str)):
        return value
    if isinstance(value, int):
        return value if abs(value) <= _SAFE_INTEGER else str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [jsonable(v) for v in value]
    if isinstance(value, (bytes, bytearray, memoryview)):
        return base64.b64encode(bytes(value)).decode("ascii")
    return str(value)


def own_messages(body: Dict[str, Any], user_id: int) -> List[Dict[str, Any]]:
    """The user's own messages in a ticket transcript, never the others'.

    ``body`` is the stored transcript (docs/integration/TICKETS_INTEGRATION.md).
    The staff thread is private to the staff, but someone who wrote in it
    still gets their own words back.
    """
    messages = list(body.get("messages") or [])
    messages += list((body.get("staff_thread") or {}).get("messages") or [])
    return [{"message_id": m.get("i"),
             "sent_at": m.get("t"),
             "content": m.get("c") or "",
             "attachments": [f.get("n") for f in m.get("f") or ()]}
            for m in messages if m.get("a") == user_id]


def removed(before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Any]:
    """What was in ``before`` and is no longer in ``after``, list by list.

    Comparing with a second reading, rather than trusting the statements, is
    what makes it a proof. A row that was only changed (made anonymous, emptied
    of its preferences) appears as it was before.
    """
    def _key(row: Any) -> str:
        return json.dumps(jsonable(row), sort_keys=True)

    out: Dict[str, Any] = {}
    for name, value in before.items():
        if isinstance(value, list):
            left = {_key(row) for row in after.get(name) or ()}
            value = [row for row in value if _key(row) not in left]
        elif value == after.get(name):
            continue
        if value:
            out[name] = value
    return out


def build_archive(services: Dict[str, Any], *, user_id: int, page: str,
                  generated_at: datetime, truncated: List[str], missing: List[str]) -> bytes:
    """The ZIP: ``page`` (core/privacy/report.py) to read, ``data.json`` to reuse
    elsewhere (article 20). ``services``: service name -> its data. Blocking."""
    document = {"format_version": FORMAT_VERSION, "generated_at": generated_at.isoformat(),
                "user_id": str(user_id), "missing_services": missing,
                "incomplete_lists": truncated, **services}
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(PAGE_NAME, page)
        archive.writestr("data.json",
                         json.dumps(jsonable(document), ensure_ascii=False, indent=2))
    return out.getvalue()
