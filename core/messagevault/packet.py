"""Packet format: many encrypted records in one Discord attachment.

A packet is posted by a webhook in the storage channel of its day. Its
**message text** is the only thing readable without keys::

    mv1 <first_locator_ms> <last_locator_ms>

That range is what lets a lookup pick the packet from a message id alone (the
id carries its time) without any index. It reveals when messages were sent,
which Discord already shows through the packet's own timestamp, and nothing
about who wrote them or where.

The **attachment** (``packet.bin``)::

    magic "MVP1" | log_n u8 | r u8 | p u8 | day ordinal u32 | count u32
    count x ( tag[16] | masked key id[16] | sealed length u32 | sealed )

Records are shuffled before writing, so their order says nothing either. The
scrypt parameters travel with the packet: changing the default never breaks
the packets written before.
"""

from __future__ import annotations

import random
import struct
from dataclasses import dataclass
from datetime import date
from typing import Dict, Iterable, List, Optional, Tuple

from core.messagevault.crypto import KEY_ID_BYTES, TAG_BYTES, ScryptParams

MAGIC = b"MVP1"
CONTENT_PREFIX = "mv1"
HEADER = struct.Struct(">4sBBBII")
RECORD_HEAD = struct.Struct(f">{TAG_BYTES}s{KEY_ID_BYTES}sI")
FILENAME = "packet.bin"

#: Discord's upload limit on a server without boosts is 10 MiB; stay clear of it.
MAX_PACKET_BYTES = 8 * 1024 * 1024


class PacketFormatError(ValueError):
    """Bytes that are not a packet this build understands."""


@dataclass(frozen=True)
class SealedRecord:
    tag: bytes
    masked_key_id: bytes
    sealed: bytes

    @property
    def size(self) -> int:
        return RECORD_HEAD.size + len(self.sealed)


@dataclass
class Packet:
    day: date
    params: ScryptParams
    records: List[SealedRecord]

    def by_tag(self) -> Dict[bytes, List[SealedRecord]]:
        index: Dict[bytes, List[SealedRecord]] = {}
        for record in self.records:
            index.setdefault(record.tag, []).append(record)
        return index


def encode(day: date, params: ScryptParams, records: Iterable[SealedRecord], *,
           shuffle: bool = True) -> bytes:
    items = list(records)
    if shuffle:
        random.SystemRandom().shuffle(items)
    parts = [HEADER.pack(MAGIC, params.log_n, params.r, params.p, day.toordinal(), len(items))]
    for record in items:
        parts.append(RECORD_HEAD.pack(record.tag, record.masked_key_id, len(record.sealed)))
        parts.append(record.sealed)
    return b"".join(parts)


def decode(data: bytes) -> Packet:
    if len(data) < HEADER.size:
        raise PacketFormatError("truncated header")
    magic, log_n, r, p, ordinal, count = HEADER.unpack_from(data, 0)
    if magic != MAGIC:
        raise PacketFormatError("bad magic")
    try:
        params = ScryptParams(log_n, r, p)
        day = date.fromordinal(ordinal)
    except (ValueError, Exception) as e:
        raise PacketFormatError(str(e)) from e
    offset = HEADER.size
    records: List[SealedRecord] = []
    for _ in range(count):
        if offset + RECORD_HEAD.size > len(data):
            raise PacketFormatError("truncated record header")
        tag, masked, length = RECORD_HEAD.unpack_from(data, offset)
        offset += RECORD_HEAD.size
        if offset + length > len(data):
            raise PacketFormatError("truncated record")
        records.append(SealedRecord(tag, masked, bytes(data[offset:offset + length])))
        offset += length
    return Packet(day=day, params=params, records=records)


def split(records: List[SealedRecord], max_bytes: int = MAX_PACKET_BYTES) -> List[List[SealedRecord]]:
    """Chunk records so each packet stays under the upload limit."""
    chunks: List[List[SealedRecord]] = []
    current: List[SealedRecord] = []
    size = HEADER.size
    for record in records:
        if current and size + record.size > max_bytes:
            chunks.append(current)
            current, size = [], HEADER.size
        current.append(record)
        size += record.size
    if current:
        chunks.append(current)
    return chunks


def content_for(first_ms: int, last_ms: int) -> str:
    return f"{CONTENT_PREFIX} {int(first_ms)} {int(last_ms)}"


def parse_content(content: Optional[str]) -> Optional[Tuple[int, int]]:
    """``(first_ms, last_ms)`` of a packet message, or ``None``."""
    parts = (content or "").split()
    if len(parts) != 3 or parts[0] != CONTENT_PREFIX:
        return None
    try:
        first, last = int(parts[1]), int(parts[2])
    except ValueError:
        return None
    return (first, last) if first <= last else None
