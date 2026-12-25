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


def build_archive(data: Dict[str, List[Dict[str, Any]]], *, user_id: int, readme: str,
                  generated_at: datetime, truncated: List[str], extra: Dict[str, Any]) -> bytes:
    """The ZIP. Blocking: call it in a thread."""
    document = {"format_version": FORMAT_VERSION, "generated_at": generated_at.isoformat(),
                "user_id": str(user_id), "incomplete_lists": truncated, **extra, "data": data}
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("README.txt", readme)
        archive.writestr("data.json",
                         json.dumps(jsonable(document), ensure_ascii=False, indent=2))
    return out.getvalue()
