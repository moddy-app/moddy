"""Small helpers of the converters for the modules Moddy already has."""

from __future__ import annotations

from typing import Any, Mapping, Tuple


def part(mapping: Any) -> Tuple[Mapping[str, Any], bool]:
    """``(data, paused)`` of one Manage module.

    Accepts the whole part of the export (``{configured, enabled, data}``) or
    its ``data`` alone.
    """
    if not isinstance(mapping, Mapping):
        return {}, False
    data = mapping
    if isinstance(mapping.get("data"), Mapping) and ("enabled" in mapping or "configured" in mapping):
        data = mapping["data"]
    return data, mapping.get("enabled") is False or data.get("enabled") is False


def mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def items(value: Any) -> list:
    """The objects of a list, ignoring anything else."""
    return [v for v in value if isinstance(v, Mapping)] if isinstance(value, list) else []
