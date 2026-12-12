"""A server's own API key, shade side (Shades P2-18, PLAN §14.3, §12 ``own_key``).

Imported on first use only (RAM budget): ``cogs/shades.py`` imports it at
start **only when** ``GUILD_AI_KEYS_MASTER_KEY`` is set, to hand the
:class:`GuildKeyStore` to ``bot.gateway.llm``. Without the master key the
feature does not exist (nothing saved, nothing used, panel says so).

- **Config** ``own_key = {"enabled": false, "on_failure": "fallback"}``
  (:func:`settings_of` never raises, :func:`validate_settings` for /config).
- **Who**: the server **owner** only (most restrictive reading of §14.3,
  PLAN §19 q39) enters, replaces or removes the key and changes ``own_key``.
- **Store** (:class:`GuildKeyStore`): what the LLM client asks on every
  non-safety call. Only for servers where the Shades module is on
  (``cached_settings``, no SQL when it is off) and ``own_key.enabled``.
  Process-memory cache of the **ciphertext** row (60 s) — never Redis, never
  the plaintext.
- **Failure** (auth / credit, classified by ``gateway/llm/keys.py``): the row
  goes ``valid → invalid`` once (atomic UPDATE), and only the call that made
  the switch notifies the owner (one DM per switch, notification system).
"""

from __future__ import annotations

import logging
import time
from collections import OrderedDict
from typing import Any, Optional, Tuple

logger = logging.getLogger("moddy.shades.own_key")

DEFAULTS = {"enabled": False, "on_failure": "fallback"}
CACHE_TTL_S = 60.0
CACHE_MAX = 1024
PROVIDER = "openai"  # the only provider a key can be entered for today

SAVE_OK = "saved"


class OwnKeyError(ValueError):
    def __init__(self, code: str = "invalid_own_key"):
        self.code = code
        super().__init__(code)


# --------------------------------------------------------------------- settings

def _raw(cfg) -> Any:
    if isinstance(cfg, dict):
        return cfg.get("own_key")
    return (getattr(cfg, "model_extra", None) or {}).get("own_key")


def validate_settings(raw: Any) -> dict:
    """The stored ``own_key`` value, checked; raises :class:`OwnKeyError`."""
    from gateway.llm.keys import ON_FAILURE_VALUES

    if not isinstance(raw, dict):
        raise OwnKeyError()
    enabled = raw.get("enabled", DEFAULTS["enabled"])
    on_failure = raw.get("on_failure", DEFAULTS["on_failure"])
    if not isinstance(enabled, bool) or on_failure not in ON_FAILURE_VALUES:
        raise OwnKeyError()
    return {**raw, "enabled": enabled, "on_failure": on_failure}


def settings_of(cfg) -> Tuple[bool, str]:
    """(enabled, on_failure) from a ShadesConfig or a dict. Never raises."""
    raw = _raw(cfg)
    if raw is None:
        return DEFAULTS["enabled"], DEFAULTS["on_failure"]
    try:
        value = validate_settings(raw)
    except OwnKeyError:
        return DEFAULTS["enabled"], DEFAULTS["on_failure"]
    return value["enabled"], value["on_failure"]


def is_owner(guild, user_id: Optional[int]) -> bool:
    owner_id = getattr(guild, "owner_id", None)
    return owner_id is not None and user_id is not None and int(owner_id) == int(user_id)


# --------------------------------------------------------------------- store

class GuildKeyStore:
    """Given to ``bot.gateway.llm.set_guild_key_provider``. Never raises."""

    def __init__(self, bot):
        self.bot = bot
        self._cache: "OrderedDict[int, Tuple[float, Optional[dict]]]" = OrderedDict()

    def invalidate(self, guild_id: int) -> None:
        self._cache.pop(int(guild_id), None)

    async def _row(self, guild_id: int) -> Optional[dict]:
        hit = self._cache.get(guild_id)
        now = time.monotonic()
        if hit is not None and hit[0] > now:
            return hit[1]
        db = getattr(self.bot, "db", None)
        try:
            row = await db.ai_keys.get(guild_id) if db is not None else None
        except Exception as exc:  # noqa: BLE001 - DB down: Moddy's account, retry soon
            logger.warning("guild_ai_keys read failed for guild %s: %s", guild_id,
                           type(exc).__name__)
            self._cache[guild_id] = (now + 10.0, None)
            return None
        if row is not None:
            row = {k: row.get(k) for k in ("provider", "encrypted_key", "last4", "status")}
        self._cache[guild_id] = (now + CACHE_TTL_S, row)
        self._cache.move_to_end(guild_id)
        while len(self._cache) > CACHE_MAX:
            self._cache.popitem(last=False)
        return row

    async def lookup(self, guild_id: int):
        from gateway.llm import keys
        from modules.shades import cached_settings

        settings = cached_settings(self.bot, guild_id)
        if settings is None:
            return None  # Shades off here: nothing changes
        enabled, on_failure = settings_of(settings)
        if not enabled or not keys.enabled():
            return None
        row = await self._row(int(guild_id))
        if row is None or not row.get("encrypted_key"):
            return None
        return keys.GuildKeyGrant(
            guild_id=int(guild_id), provider=row["provider"],
            usable=row.get("status") == keys.STATUS_VALID, on_failure=on_failure,
            last4=row.get("last4") or "", blob=bytes(row["encrypted_key"]))

    async def report_failure(self, guild_id: int, provider: str, kind: str) -> None:
        guild_id = int(guild_id)
        changed = False
        try:
            changed = await self.bot.db.ai_keys.mark_invalid(guild_id, provider, kind)
        except Exception as exc:  # noqa: BLE001
            logger.warning("guild_ai_keys update failed for guild %s: %s", guild_id,
                           type(exc).__name__)
        # Stop using the key in this process at once, even if the DB is down.
        row = (self._cache.get(guild_id) or (0, None))[1]
        if row is not None:
            self._cache[guild_id] = (time.monotonic() + CACHE_TTL_S,
                                     {**row, "status": "invalid"})
        else:
            self.invalidate(guild_id)
        logger.info("Own API key of guild %s switched off (%s)", guild_id, kind)
        if changed:
            await notify_failure(self.bot, guild_id, kind)


def store_of(bot) -> Optional[GuildKeyStore]:
    llm = getattr(getattr(bot, "gateway", None), "llm", None)
    store = getattr(llm, "_guild_keys", None)
    return store if isinstance(store, GuildKeyStore) else None


def install(bot) -> None:
    """Hand the store to the LLM client (called by ``cogs/shades.py``)."""
    llm = getattr(getattr(bot, "gateway", None), "llm", None)
    if llm is not None and hasattr(llm, "set_guild_key_provider"):
        llm.set_guild_key_provider(GuildKeyStore(bot))


# --------------------------------------------------------------------- notify

async def notify_failure(bot, guild_id: int, kind: str) -> bool:
    """One DM to the owner: the key stopped working, what happens now."""
    try:
        from notifications.models import NotificationContent, NotificationSource
        from utils.guild_language import guild_locale
        from utils.i18n import t

        guild = bot.get_guild(guild_id) if hasattr(bot, "get_guild") else None
        notifications = getattr(bot, "notifications", None)
        if guild is None or notifications is None:
            return False
        owner = guild.owner or await bot.fetch_user(guild.owner_id)
        locale = await guild_locale(bot, guild)
        settings = None
        try:
            from modules.shades import cached_settings
            settings = cached_settings(bot, guild_id)
        except Exception:  # noqa: BLE001
            pass
        _, on_failure = settings_of(settings) if settings is not None else (False, "fallback")
        content = NotificationContent(
            title=t("shades.own_key.failed.title", locale=locale),
            body=t(f"shades.own_key.failed.{kind}", locale=locale) + "\n\n"
            + t(f"shades.own_key.failed.then_{on_failure}", locale=locale),
            footer=t("shades.own_key.failed.footer", locale=locale),
            template_id=f"shades.own_key_failed.{kind}.{on_failure}")
        sent = await notifications.send_dm(
            owner, content=content,
            source=NotificationSource.service_guild("shades", guild_id),
            variables={"guild": guild.name}, locale=locale)
        return bool(getattr(sent, "delivered", False))
    except Exception as exc:  # noqa: BLE001 - a lost notice never breaks a turn
        logger.warning("Own key failure notice for guild %s failed: %s", guild_id,
                       type(exc).__name__)
        return False


# --------------------------------------------------------------------- writes

async def _set_enabled(bot, guild_id: int, user_id: int, enabled: bool,
                       on_failure: Optional[str] = None) -> bool:
    manager = bot.module_manager
    saved = await manager.get_module_config(guild_id, "shades")
    if not saved:
        return False
    config = dict(saved)
    current = config.get("own_key") if isinstance(config.get("own_key"), dict) else {}
    config["own_key"] = {**DEFAULTS, **current, "enabled": bool(enabled),
                         **({"on_failure": on_failure} if on_failure else {})}
    config.pop("state", None)  # the Manage panel owns the state
    ok, _ = await manager.save_module_config(guild_id, "shades", config, actor_id=user_id)
    return bool(ok)


async def save_key(bot, guild, user_id: int, text: str) -> str:
    """Validate (gateway, free call), encrypt, store, turn ``own_key`` on.

    Returns ``saved`` or an error code (``modules.shades.config.own_key.errors.*``):
    ``owner_only``, ``disabled``, ``invalid_format``, ``invalid``,
    ``unavailable``, ``save_first``. The text is never logged nor echoed."""
    from gateway.llm import keys

    if not is_owner(guild, user_id):
        return "owner_only"
    if not keys.enabled():
        return "disabled"
    try:
        plain = keys.normalize(text)
    except keys.KeyFormatError:
        return "invalid_format"
    finally:
        text = ""
    llm = getattr(getattr(bot, "gateway", None), "llm", None)
    if llm is None or not hasattr(llm, "check_key"):
        return "unavailable"
    verdict = await llm.check_key(PROVIDER, plain, guild_id=guild.id)
    if verdict != "ok":
        return verdict if verdict in ("invalid", "unavailable") else "unavailable"
    try:
        blob = keys.encrypt_key(plain, guild_id=guild.id, provider=PROVIDER)
        await bot.db.ai_keys.upsert(guild_id=guild.id, provider=PROVIDER, encrypted_key=blob,
                                    last4=keys.last4(plain), author_id=user_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Own key save failed for guild %s: %s", guild.id, type(exc).__name__)
        return "unavailable"
    finally:
        plain = ""
    store = store_of(bot)
    if store is not None:
        store.invalidate(guild.id)
    if not await _set_enabled(bot, guild.id, user_id, True):
        return "save_first"
    return SAVE_OK


async def remove_key(bot, guild, user_id: int) -> str:
    if not is_owner(guild, user_id):
        return "owner_only"
    try:
        await bot.db.ai_keys.delete(guild.id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Own key delete failed for guild %s: %s", guild.id, type(exc).__name__)
        return "unavailable"
    store = store_of(bot)
    if store is not None:
        store.invalidate(guild.id)
    await _set_enabled(bot, guild.id, user_id, False)
    return "removed"


async def set_options(bot, guild, user_id: int, *, enabled: Optional[bool] = None,
                      on_failure: Optional[str] = None) -> str:
    from gateway.llm.keys import ON_FAILURE_VALUES

    if not is_owner(guild, user_id):
        return "owner_only"
    if on_failure is not None and on_failure not in ON_FAILURE_VALUES:
        return "invalid_own_key"
    saved = await bot.module_manager.get_module_config(guild.id, "shades") or {}
    current_enabled, _ = settings_of(saved)
    ok = await _set_enabled(bot, guild.id, user_id,
                            current_enabled if enabled is None else enabled, on_failure)
    store = store_of(bot)
    if store is not None:
        store.invalidate(guild.id)
    return "options_saved" if ok else "save_first"


async def status(bot, guild_id: int) -> dict:
    """What the panel shows: never the key, only its last 4 characters."""
    from gateway.llm import keys

    out = {"available": keys.enabled(), "row": None}
    if not out["available"]:
        return out
    try:
        row = await bot.db.ai_keys.get(guild_id)
    except Exception:  # noqa: BLE001
        out["error"] = True
        return out
    if row:
        out["row"] = {"provider": row.get("provider"), "last4": row.get("last4") or "",
                      "status": row.get("status"), "failure_kind": row.get("failure_kind"),
                      "last_validated_at": row.get("last_validated_at")}
    return out
