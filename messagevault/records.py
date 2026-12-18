"""What one stored message revision holds, and its byte encoding.

Everything here ends up **inside** the encrypted part of a record: the author,
the channel, the text, the attachment names. Nothing in this payload is ever
written in clear.

The message id itself is not stored: whoever reads a record already has it
(it is needed to derive the key).
"""

from __future__ import annotations

import json
import zlib
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

PAYLOAD_VERSION = 1
CODEC_RAW = 0
CODEC_ZLIB = 1

#: Below this size compression costs more than it saves.
COMPRESS_FROM = 256

KIND_CREATE = "create"
KIND_EDIT = "edit"

MAX_CONTENT_CHARS = 4000
MAX_ATTACHMENTS = 10
MAX_STICKERS = 3


class RecordFormatError(ValueError):
    """A decrypted payload is not a record this build understands."""


@dataclass
class MessageRecord:
    """One revision of one message.

    ``locator_ms`` is the time the revision belongs to: the creation time for
    the original, the edit time for an edit. It decides the day (key + storage
    channel) and the packet the revision lands in. ``prev_ms`` points to the
    revision this one replaced, so an edit chain can be walked backwards.
    """

    message_id: int
    guild_id: int
    channel_id: int
    author_id: int
    author_name: str = ""
    author_bot: bool = False
    content: str = ""
    attachments: List[Tuple[str, int, str]] = field(default_factory=list)
    stickers: List[str] = field(default_factory=list)
    reply_to: Optional[int] = None
    kind: str = KIND_CREATE
    locator_ms: int = 0
    prev_ms: Optional[int] = None

    def to_payload(self) -> bytes:
        body = {
            "v": PAYLOAD_VERSION,
            "c": self.channel_id,
            "a": self.author_id,
            "n": self.author_name[:100],
            "b": 1 if self.author_bot else 0,
            "t": (self.content or "")[:MAX_CONTENT_CHARS],
            "f": [[str(n)[:200], int(s or 0), str(ct or "")[:100]]
                  for n, s, ct in self.attachments[:MAX_ATTACHMENTS]],
            "s": [str(s)[:100] for s in self.stickers[:MAX_STICKERS]],
            "r": self.reply_to,
            "k": self.kind,
            "l": self.locator_ms,
            "p": self.prev_ms,
        }
        raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(raw) >= COMPRESS_FROM:
            packed = zlib.compress(raw, 6)
            if len(packed) < len(raw):
                return bytes([CODEC_ZLIB]) + packed
        return bytes([CODEC_RAW]) + raw

    @classmethod
    def from_payload(cls, data: bytes, *, message_id: int, guild_id: int) -> "MessageRecord":
        if not data:
            raise RecordFormatError("empty payload")
        codec, body = data[0], data[1:]
        try:
            if codec == CODEC_ZLIB:
                body = zlib.decompress(body)
            elif codec != CODEC_RAW:
                raise RecordFormatError(f"unknown codec {codec}")
            obj = json.loads(body.decode("utf-8"))
        except (zlib.error, UnicodeDecodeError, json.JSONDecodeError) as e:
            raise RecordFormatError(str(e)) from e
        if not isinstance(obj, dict) or obj.get("v") != PAYLOAD_VERSION:
            raise RecordFormatError("unsupported payload version")
        return cls(
            message_id=int(message_id),
            guild_id=int(guild_id),
            channel_id=int(obj.get("c") or 0),
            author_id=int(obj.get("a") or 0),
            author_name=str(obj.get("n") or ""),
            author_bot=bool(obj.get("b")),
            content=str(obj.get("t") or ""),
            attachments=[(str(n), int(s), str(ct)) for n, s, ct in obj.get("f") or []],
            stickers=[str(s) for s in obj.get("s") or []],
            reply_to=obj.get("r"),
            kind=str(obj.get("k") or KIND_CREATE),
            locator_ms=int(obj.get("l") or 0),
            prev_ms=obj.get("p"),
        )
