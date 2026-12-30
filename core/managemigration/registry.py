"""Every Manage module, in the order they are moved."""

from __future__ import annotations

from importlib import import_module
from typing import Any, Dict, Mapping, Optional

from .base import EXPORT_VERSION, Converter

#: Manage module -> file in ``converters/`` exposing ``CONVERTERS``.
_FILES = ("welcome", "roles", "logs", "social", "sanctions", "levels", "economy",
          "automod", "recruitment", "voice", "tickets")

#: Order of a transfer: what protects a server or lets members in comes first.
ORDER = ("sanctions", "autorole", "tagrole", "welcome", "logs", "automod", "antiraid",
         "tickets", "modmail", "youtube", "twitch", "levels", "economy",
         "recruitment", "voice")

#: Manage modules Moddy does not take over.
#: The ones of SET_UP_AGAIN exist on Moddy: only their settings are not copied.
NOT_TAKEN = ("suggestions", "giveaways", "counting", "bingo", "images", "workflows",
             "surveillance", "appeals")
#: Add "giveaways" and "counting" once their modules are released.
SET_UP_AGAIN = ("surveillance", "appeals")

_converters: Optional[Dict[str, Converter]] = None


def converters() -> Dict[str, Converter]:
    """``{manage key: converter}``, in transfer order."""
    global _converters
    if _converters is None:
        found: Dict[str, Converter] = {}
        for name in _FILES:
            for converter in import_module(f"{__package__}.converters.{name}").CONVERTERS:
                found[converter.key] = converter
        _converters = {key: found[key] for key in ORDER if key in found}
    return _converters


def check_export(export: Any) -> Optional[str]:
    """None when this export can be read, otherwise an error code."""
    if not isinstance(export, Mapping) or not isinstance(export.get("modules"), Mapping):
        return "export_invalid"
    if export.get("v") != EXPORT_VERSION:
        return "export_version"
    return None
