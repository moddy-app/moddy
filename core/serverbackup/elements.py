"""What a backup can contain. The order is the order a restoration applies."""

from __future__ import annotations

from typing import Dict, Iterable, List, Tuple

ROLES, CHANNELS, PERMISSIONS = "roles", "channels", "permissions"
SETTINGS, EMOJIS, STICKERS, MODULES = "settings", "emojis", "stickers", "modules"

ELEMENTS: Tuple[str, ...] = (ROLES, CHANNELS, PERMISSIONS, SETTINGS, EMOJIS, STICKERS, MODULES)

#: What a Discord server template holds (no emoji, sticker, picture or module).
TEMPLATE_ELEMENTS: Tuple[str, ...] = (ROLES, CHANNELS, PERMISSIONS, SETTINGS)

#: Guild permissions Moddy needs to RESTORE each element. ``view_channel``:
#: hiding a channel from @everyone means denying a permission Moddy holds.
RESTORE_PERMISSIONS: Dict[str, Tuple[str, ...]] = {
    ROLES: ("manage_roles",),
    CHANNELS: ("view_channel", "manage_channels"),
    PERMISSIONS: ("view_channel", "manage_channels", "manage_roles"),
    SETTINGS: ("manage_guild",),
    EMOJIS: ("create_expressions", "manage_expressions"),
    STICKERS: ("create_expressions", "manage_expressions"),
    MODULES: (),
}


def clean(values: Iterable[str]) -> List[str]:
    """Known elements only, once each, in the canonical order.

    Modules only travel with a full backup: their settings point at the roles,
    channels and emojis of the server.
    """
    wanted = set(values)
    if MODULES in wanted and not wanted >= set(ELEMENTS):
        wanted.discard(MODULES)
    return [e for e in ELEMENTS if e in wanted]


def for_capture(values: Iterable[str]) -> List[str]:
    """Permissions belong to a channel: saving them saves the channels too."""
    wanted = set(values)
    if PERMISSIONS in wanted:
        wanted.add(CHANNELS)
    return clean(wanted)


def to_mask(values: Iterable[str]) -> int:
    wanted = set(values)
    return sum(1 << i for i, e in enumerate(ELEMENTS) if e in wanted)


def from_mask(mask: int) -> List[str]:
    return [e for i, e in enumerate(ELEMENTS) if mask >> i & 1]


def required_permissions(values: Iterable[str]) -> List[str]:
    out: List[str] = []
    for element in clean_order(values):
        out += [p for p in RESTORE_PERMISSIONS[element] if p not in out]
    return out


def clean_order(values: Iterable[str]) -> List[str]:
    wanted = set(values)
    return [e for e in ELEMENTS if e in wanted]
