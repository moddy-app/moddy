"""Every Shades string exists in the 5 locales, with the same placeholders."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LOCALES = ("fr", "en-US", "es-ES", "pt-BR", "de")
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")

#: Every error code shades/config.py and modules/shades.py can produce.
ERROR_CODES = (
    "invalid_shape", "invalid_state", "invalid_shade", "invalid_channel_id",
    "too_many_channels", "invalid_role_id", "too_many_roles", "invalid_commanders_mode",
    "invalid_permission", "invalid_voice", "channel_not_found", "role_not_found",
)


def _load(locale: str) -> dict:
    return json.loads((ROOT / "locales" / f"{locale}.json").read_text(encoding="utf-8"))


def _flatten(node, prefix=""):
    if isinstance(node, dict):
        for key, value in node.items():
            yield from _flatten(value, f"{prefix}.{key}" if prefix else key)
    else:
        yield prefix, node


def _shades_strings(locale: str) -> dict:
    data = _load(locale)
    out = {f"modules.shades.{k}": v for k, v in _flatten(data["modules"]["shades"])}
    out["modules.config.errors.module_unavailable"] = (
        data["modules"]["config"]["errors"].get("module_unavailable"))
    return out


REFERENCE = _shades_strings("fr")


def test_reference_has_every_error_code():
    for code in ERROR_CODES:
        assert f"modules.shades.errors.{code}" in REFERENCE


@pytest.mark.parametrize("locale", LOCALES)
def test_same_keys_and_placeholders(locale):
    strings = _shades_strings(locale)
    assert set(strings) == set(REFERENCE), set(REFERENCE) ^ set(strings)
    for key, text in strings.items():
        assert isinstance(text, str) and text.strip(), key
        assert sorted(_PLACEHOLDER.findall(text)) == sorted(
            _PLACEHOLDER.findall(REFERENCE[key])), key


@pytest.mark.parametrize("locale", LOCALES)
def test_select_texts_fit_discord_limits(locale):
    strings = _shades_strings(locale)
    assert len(strings["modules.shades.description"]) <= 100  # select option description
    for key, text in strings.items():
        if key.endswith(".placeholder"):
            assert len(text) <= 150, key  # select placeholder limit
