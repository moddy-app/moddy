"""Server-provided API keys (Shades P2-18, PLAN §14.3).

A server can enter its own key at a supported provider: its conversation
calls then go through the server's account (no Moddy tiers), while safety
(moderation, judge, guardrails) always stays on Moddy's account.

This module is the gateway side, imported on first use only (RAM budget):

- **Encryption at rest**: AES-GCM (same primitive as
  ``db/repositories/token_secrets.py``), 12-byte random nonce + ciphertext,
  with the guild and provider bound as associated data (a row copied to
  another server does not decrypt). Master key: ``GUILD_AI_KEYS_MASTER_KEY``
  (base64 of 32 bytes). **No master key = the feature is off** (nothing can be
  saved, nothing stored is used).
- **Masking**: :func:`redact` removes a secret (and anything shaped like an
  API key) from any text before it can reach a log, an error or a trace.
  Only :func:`last4` is ever shown back.
- **Failure classes** (:func:`classify_failure`): ``auth`` (401 / 403, key
  revoked or wrong) and ``credit`` (402 / ``insufficient_quota``) switch the
  server off its key; anything else (5xx, timeout) is a transient error that
  follows the gateway's normal retries.
- :class:`GuildKeyGrant`: what the LLM client gets for one server; the
  plaintext is only produced by :meth:`GuildKeyGrant.reveal`, at call time.
"""

from __future__ import annotations

import base64
import binascii
import os
import re
from dataclasses import dataclass, field
from typing import Optional

#: Environment variable holding the master key (base64, 32 bytes).
MASTER_KEY_ENV = "GUILD_AI_KEYS_MASTER_KEY"
#: Providers a server key can be entered for. Only adapters that speak the
#: OpenAI wire format and take a per-request ``Authorization`` header.
SUPPORTED_PROVIDERS = ("openai",)
ON_FAILURE_VALUES = ("fallback", "pause")
DEFAULT_ON_FAILURE = "fallback"

STATUS_VALID = "valid"
STATUS_INVALID = "invalid"

FAILURE_AUTH = "auth"
FAILURE_CREDIT = "credit"

MIN_KEY_LEN = 20
MAX_KEY_LEN = 300
_NONCE_LEN = 12
_REDACTED = "[redacted]"
# Anything that looks like an API key: provider prefixes, then long opaque runs.
_KEYISH = re.compile(r"(?:sk|rk|pk|key)[-_][A-Za-z0-9_\-]{6,}|[A-Za-z0-9_\-]{32,}")
_KEY_CHARS = re.compile(r"^[\x21-\x7e]+$")
_CREDIT_MARKERS = ("insufficient_quota", "billing_hard_limit", "insufficient_credit",
                   "credit balance", "exceeded your current quota")


class KeyFormatError(ValueError):
    """The text entered is not a plausible API key (code → i18n)."""

    def __init__(self, code: str = "invalid_format"):
        self.code = code
        super().__init__(code)


class MasterKeyMissing(RuntimeError):
    """``GUILD_AI_KEYS_MASTER_KEY`` is absent or unreadable: feature off."""


# --------------------------------------------------------------------- master key

def master_key() -> Optional[bytes]:
    """The 32-byte master key, or None when absent / malformed (never logged)."""
    raw = (os.environ.get(MASTER_KEY_ENV) or "").strip()
    if not raw:
        return None
    try:
        key = base64.b64decode(raw + "=" * (-len(raw) % 4), altchars=b"-_", validate=False)
    except (binascii.Error, ValueError):
        return None
    return key if len(key) == 32 else None


def enabled() -> bool:
    """Server keys can be used at all (a valid master key is set)."""
    return master_key() is not None


def _master(master: Optional[bytes]) -> bytes:
    key = master if master is not None else master_key()
    if key is None or len(key) != 32:
        raise MasterKeyMissing(MASTER_KEY_ENV)
    return key


def _aad(guild_id: int, provider: str) -> bytes:
    return f"guild_ai_keys:{int(guild_id)}:{provider}".encode()


# --------------------------------------------------------------------- crypto

def encrypt_key(plain: str, *, guild_id: int, provider: str,
                master: Optional[bytes] = None) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(_NONCE_LEN)
    return nonce + AESGCM(_master(master)).encrypt(nonce, plain.encode(),
                                                   _aad(guild_id, provider))


def decrypt_key(blob: bytes, *, guild_id: int, provider: str,
                master: Optional[bytes] = None) -> str:
    """Raises on a wrong master key / tampered row (``cryptography`` InvalidTag)."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    blob = bytes(blob)
    return AESGCM(_master(master)).decrypt(blob[:_NONCE_LEN], blob[_NONCE_LEN:],
                                           _aad(guild_id, provider)).decode()


# --------------------------------------------------------------------- text helpers

def normalize(text: str) -> str:
    """The key as it will be stored; raises :class:`KeyFormatError` if implausible."""
    key = (text or "").strip()
    if key.lower().startswith("bearer "):
        key = key[7:].strip()
    if not (MIN_KEY_LEN <= len(key) <= MAX_KEY_LEN) or not _KEY_CHARS.match(key):
        raise KeyFormatError()
    return key


def last4(plain: str) -> str:
    return plain[-4:] if len(plain) >= 8 else ""


def redact(text: object, *secrets: Optional[str]) -> str:
    """``text`` with every secret, and every key-shaped run, replaced."""
    out = "" if text is None else str(text)
    for secret in secrets:
        if secret:
            out = out.replace(secret, _REDACTED)
    return _KEYISH.sub(_REDACTED, out)


def classify_failure(exc: BaseException) -> Optional[str]:
    """``auth`` / ``credit`` for a failure that must switch the server off its
    key; None for a transient one (5xx, timeout, rate limit) or anything else."""
    from ..errors import ProviderError

    if not isinstance(exc, ProviderError):
        return None
    body = (exc.body or "").lower()
    if exc.status == 402 or (exc.status in (400, 403, 429)
                             and any(m in body for m in _CREDIT_MARKERS)):
        return FAILURE_CREDIT
    if exc.status in (401, 403):
        return FAILURE_AUTH
    return None


# --------------------------------------------------------------------- grant

@dataclass(frozen=True)
class GuildKeyGrant:
    """One server's key as the LLM client sees it. The ciphertext only; the
    plaintext exists for the duration of one call (:meth:`reveal`)."""

    guild_id: int
    provider: str
    usable: bool                          # status valid and own_key.enabled
    on_failure: str = DEFAULT_ON_FAILURE  # fallback | pause
    last4: str = ""
    blob: bytes = field(default=b"", repr=False)

    def reveal(self, master: Optional[bytes] = None) -> str:
        return decrypt_key(self.blob, guild_id=self.guild_id, provider=self.provider,
                           master=master)

    @property
    def paused(self) -> bool:
        return not self.usable and self.on_failure == "pause"
