"""Writers of a migration from Manage: one file per group of converters.

Each file exposes ``APPLIERS = {manage key: async apply(bot, guild, conversion)}``.
An applier may add lines to ``conversion.report`` (what Discord or another
service refused): read the report after it has run.
"""

from __future__ import annotations

import logging
from importlib import import_module

from core.managemigration.base import ConversionError

logger = logging.getLogger("moddy.managemigration")

_FILES = ("welcome", "roles", "logs", "social", "sanctions", "levels", "economy",
          "automod", "recruitment", "voice", "tickets")


def applier_for(key: str):
    """The writer of one Manage module, or None. A file that is absent or does
    not import costs only its own modules."""
    for name in _FILES:
        try:
            module = import_module(f"{__name__}.{name}")
        except ModuleNotFoundError as error:
            if error.name != f"{__name__}.{name}":
                logger.error("Migration writer %s does not import", name, exc_info=True)
            continue
        except Exception:  # noqa: BLE001
            logger.error("Migration writer %s does not import", name, exc_info=True)
            continue
        if key in module.APPLIERS:
            return module.APPLIERS[key]
    return None


async def apply_config(bot, guild, module_id: str, config: dict) -> None:
    """Save a module's config through ModuleManager (validated, live at once).

    ``config["state"]`` sets the generic state; without it the stored one stays.
    """
    ok, error = await bot.module_manager.save_module_config(guild.id, module_id, config)
    if not ok:
        raise ConversionError("config_refused", reason=error or "")


def with_state(conversion, config: dict | None = None) -> dict:
    """The converted config with the state Manage had: off there, paused here."""
    return {**(config if config is not None else conversion.config),
            "state": "paused" if conversion.paused else "active"}
