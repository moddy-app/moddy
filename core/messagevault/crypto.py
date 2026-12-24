"""The vault's key hierarchy (pure: bytes in, bytes out).

Every stored message revision is encrypted with a key that needs **all** of:

* ``K_day``   — one random key per UTC day (retention: delete it, the day is gone);
* ``K_guild`` — one random key per server (erase a server);
* ``K_user``  — one random key per user, all servers (erase a user everywhere);
* ``K_pair``  — one random key per (user, server) (erase a user on one server);
* the **message id** itself, stretched through scrypt.

Deleting any one of the four stored keys makes every record that depends on it
unreadable for good (crypto-shredding): nothing has to be found or deleted on
the storage side.

Derivation (all HKDF are HKDF-SHA256)::

    slow_salt = HKDF(K_day ‖ K_guild, salt=VERSION_SALT, info="slow-salt" ‖ guild_id ‖ day)
    k_slow    = scrypt(message_id, slow_salt, n=2**log_n, r, p)
    tag       = HKDF(k_slow, info="tag")[:16]          locates the record in a packet
    kid_mask  = HKDF(k_slow, info="kid-mask")[:16]     hides which key row the record uses
    edit_tok  = HKDF(k_slow, info="edit-index")[:16]   Redis key of the latest revision
    base      = HKDF(k_slow, info="base")
    k_record  = HKDF(base ‖ K_user ‖ K_pair, info="record-key")
    record    = AES-256-GCM(k_record, nonce, payload, aad="mv1" ‖ tag ‖ key_id ‖ day)

Why scrypt on the message id: a message id is *not* a secret with much
entropy (a timestamp plus ~22 low bits), so someone holding every stored key
and a packet could otherwise test candidate ids in microseconds. scrypt makes
each guess cost milliseconds and a megabyte of memory. That turns a mass
decryption without the ids into an unrealistic job; it does **not** make one
targeted message impossible. Every derived value that could confirm a guessed
id (tag, kid mask, edit token) comes out of the slow step, so there is no
cheap shortcut. See docs/features/MESSAGE_VAULT.md → "Without the message id".
"""

from __future__ import annotations

import hashlib
import hmac
import os
import struct
from dataclasses import dataclass
from datetime import date
from typing import Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

KEY_BYTES = 32
TAG_BYTES = 16
KEY_ID_BYTES = 16
NONCE_BYTES = 12

VERSION_SALT = b"moddy-message-vault/v1"
RECORD_AAD_PREFIX = b"mv1"

#: Default scrypt cost. 2**10 x r=8 = 1 MiB of memory and ~1.5 ms per call on
#: a modern core. Stored in every packet header, so changing it never breaks
#: packets written before.
DEFAULT_LOG_N = 10
DEFAULT_R = 8
DEFAULT_P = 1


class VaultCryptoError(Exception):
    """A key or a record could not be used (wrong key, tampered data...)."""


def random_key() -> bytes:
    return os.urandom(KEY_BYTES)


def random_key_id() -> bytes:
    return os.urandom(KEY_ID_BYTES)


def hkdf(ikm: bytes, info: bytes, length: int = KEY_BYTES,
         salt: Optional[bytes] = VERSION_SALT) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt,
                info=info).derive(ikm)


# --------------------------------------------------------------------------- #
# Master key: wrapping the stored keys + user pseudonyms
# --------------------------------------------------------------------------- #

class MasterKey:
    """The one secret that lives outside the database (an env variable).

    It never encrypts messages. It *wraps* the keys stored in PostgreSQL, so a
    stolen database alone yields no usable key, and it derives the pepper of
    the user pseudonyms, so the key tables never hold a user id in clear.
    """

    def __init__(self, master: bytes):
        if len(master) != KEY_BYTES:
            raise VaultCryptoError("the master key must be 32 bytes")
        self._wrap = AESGCM(hkdf(master, b"wrap"))
        self._pepper = hkdf(master, b"pseudonym")

    @classmethod
    def from_env_value(cls, value: str) -> "MasterKey":
        """Parse the base64 (url-safe or standard) or hex env value."""
        import base64
        import binascii

        text = (value or "").strip()
        raw = None
        if len(text) == 64:
            try:
                raw = bytes.fromhex(text)
            except ValueError:
                raw = None
        if raw is None:
            padded = text + "=" * (-len(text) % 4)
            for decoder in (base64.urlsafe_b64decode, base64.b64decode):
                try:
                    raw = decoder(padded)
                    break
                except (binascii.Error, ValueError):
                    continue
        if raw is None or len(raw) != KEY_BYTES:
            raise VaultCryptoError("the master key must decode to 32 bytes")
        return cls(raw)

    def wrap(self, key: bytes, label: bytes) -> bytes:
        """Encrypt a stored key; ``label`` (the row identity) is authenticated,
        so a wrapped key copied onto another row does not unwrap."""
        nonce = os.urandom(NONCE_BYTES)
        return nonce + self._wrap.encrypt(nonce, key, b"wrap|" + label)

    def unwrap(self, wrapped: bytes, label: bytes) -> bytes:
        try:
            return self._wrap.decrypt(bytes(wrapped[:NONCE_BYTES]),
                                      bytes(wrapped[NONCE_BYTES:]), b"wrap|" + label)
        except InvalidTag as e:
            raise VaultCryptoError("stored key does not unwrap") from e

    def pseudonym(self, user_id: int) -> bytes:
        """Stable, non-reversible stand-in for a user id in the key tables."""
        return hmac.new(self._pepper, b"user|" + str(int(user_id)).encode(),
                        hashlib.sha256).digest()


def label_day(day: date) -> bytes:
    return b"day|" + day.isoformat().encode()


def label_guild(guild_id: int) -> bytes:
    return b"guild|" + str(int(guild_id)).encode()


def label_user(pseudonym: bytes) -> bytes:
    return b"user|" + bytes(pseudonym)


def label_pair(key_id: bytes) -> bytes:
    return b"pair|" + bytes(key_id)


def label_webhook(day: date, shard: int) -> bytes:
    return b"webhook|" + day.isoformat().encode() + b"|" + str(int(shard)).encode()


# --------------------------------------------------------------------------- #
# Per-message derivation
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class ScryptParams:
    log_n: int = DEFAULT_LOG_N
    r: int = DEFAULT_R
    p: int = DEFAULT_P

    def __post_init__(self):
        if not (1 <= self.log_n <= 20 and 1 <= self.r <= 32 and 1 <= self.p <= 4):
            raise VaultCryptoError("scrypt parameters out of range")

    @property
    def memory_bytes(self) -> int:
        return 128 * (2 ** self.log_n) * self.r


@dataclass(frozen=True)
class SlowKey:
    """What one (message id, day, server) stretches to. Expensive to compute."""
    tag: bytes
    kid_mask: bytes
    edit_token: bytes
    base: bytes


def slow_salt(day_key: bytes, guild_key: bytes, guild_id: int, day: date) -> bytes:
    return hkdf(bytes(day_key) + bytes(guild_key),
                b"slow-salt|" + str(int(guild_id)).encode() + b"|" + day.isoformat().encode())


def derive_slow(message_id: int, salt: bytes, params: ScryptParams) -> SlowKey:
    """scrypt(message id) then the four sub-keys. CPU-bound: run in a thread."""
    secret = hashlib.scrypt(struct.pack(">Q", int(message_id)), salt=salt,
                            n=2 ** params.log_n, r=params.r, p=params.p,
                            maxmem=params.memory_bytes * 2 + 1024 * 1024,
                            dklen=KEY_BYTES)
    return SlowKey(
        tag=hkdf(secret, b"tag", TAG_BYTES),
        kid_mask=hkdf(secret, b"kid-mask", KEY_ID_BYTES),
        edit_token=hkdf(secret, b"edit-index", 16),
        base=hkdf(secret, b"base"),
    )


def record_key(slow: SlowKey, user_key: bytes, pair_key: bytes) -> bytes:
    return hkdf(slow.base + bytes(user_key) + bytes(pair_key), b"record-key")


def mask_key_id(key_id: bytes, slow: SlowKey) -> bytes:
    """XOR the pair key id with a slow-derived mask (self-inverse)."""
    return bytes(a ^ b for a, b in zip(bytes(key_id), slow.kid_mask))


def _aad(tag: bytes, key_id: bytes, day: date) -> bytes:
    return RECORD_AAD_PREFIX + tag + bytes(key_id) + day.isoformat().encode()


def seal(key: bytes, slow: SlowKey, key_id: bytes, day: date,
         payload: bytes) -> bytes:
    """``nonce ‖ ciphertext`` of one record payload."""
    nonce = os.urandom(NONCE_BYTES)
    return nonce + AESGCM(key).encrypt(nonce, payload, _aad(slow.tag, key_id, day))


def open_sealed(key: bytes, slow: SlowKey, key_id: bytes, day: date,
                sealed: bytes) -> bytes:
    try:
        return AESGCM(key).decrypt(bytes(sealed[:NONCE_BYTES]), bytes(sealed[NONCE_BYTES:]),
                                   _aad(slow.tag, key_id, day))
    except InvalidTag as e:
        raise VaultCryptoError("record does not decrypt") from e
