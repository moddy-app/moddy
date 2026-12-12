"""Who handles a message: the staff command system or the shade (PLAN §4.1 bis).

One function, :func:`claims_message`, shared by the staff dispatcher
(``staff/framework/cog.py``), the legacy ``sup.`` / ``com.`` cogs and the
Shades listener (``cogs/shades.py``):

| The message…                              | Its author…   | Route          |
|-------------------------------------------|---------------|----------------|
| has staff syntax, the command exists      | is staff      | STAFF          |
| has staff syntax, the command is unknown  | is staff      | STAFF_UNKNOWN  |
| has staff syntax                          | is NOT staff  | SHADE          |
| anything else                             | anyone        | SHADE          |

**Shades not listening in the guild** (unavailable, not configured, paused, a
DM, a mini-bot): a message with staff syntax is always STAFF, whoever wrote
it — the staff system then behaves exactly as before (including its
"not a staff member" reply), and no staff lookup is made.

"Is staff" = super admin, developer, or the ``TEAM`` attribute — the same
criterion ``StaffPermissionManager.check_command_permission`` uses. It only
runs for messages that already have staff syntax (rare), is cached briefly,
and a failed lookup counts as staff (the staff system answers, as today).
"""

from __future__ import annotations

import logging
import time
from collections import OrderedDict
from enum import Enum
from typing import Optional

logger = logging.getLogger("moddy.staff.routing")


class Route(Enum):
    STAFF = "staff"                  # existing staff command, staff author
    STAFF_UNKNOWN = "staff_unknown"  # staff syntax, unknown command, staff author
    SHADE = "shade"                  # everything else (the shade, if listening)


#: Seconds a "is staff" verdict is reused, and how many are kept.
STAFF_CACHE_TTL = 60.0
STAFF_CACHE_SIZE = 1024
_staff_cache: "OrderedDict[int, tuple]" = OrderedDict()


def _permissions():
    from utils import staff_permissions as sp  # read at call time (set up after import)
    return sp.staff_permissions


def parse(bot, content: str) -> Optional[tuple]:
    """Staff syntax of ``content`` as this application reads it, or None.

    Moddy answers its historical mention; a mini-bot answers its own
    (same rule as ``StaffCommandsRouter._parse``).
    """
    perms = _permissions()
    if perms is None or not content:
        return None
    user = getattr(bot, "user", None)
    if getattr(bot, "app_id", None) and user is not None:
        return perms.parse_staff_command(content, bot_id=user.id)
    return perms.parse_staff_command(content)


def staff_content(bot, message) -> str:
    """``message.content`` with the bot's own role mention read as its mention.

    Discord gives every bot a managed role named after it, and typing
    ``@Bot`` offers both: picking the role sends ``<@&role id>``. A staff
    command written that way is the bot's own mention, not a call to the shade.
    """
    content = getattr(message, "content", "") or ""
    if not content.startswith("<@&"):
        return content
    guild = getattr(message, "guild", None)
    role = getattr(guild, "self_role", None) if guild is not None else None
    user = getattr(bot, "user", None)
    if role is None or user is None:
        return content
    prefix = f"<@&{role.id}>"
    if not content.startswith(prefix):
        return content
    return f"<@{user.id}>" + content[len(prefix):]


def shade_listening(bot, guild_id: Optional[int]) -> bool:
    """True when the shade may take messages in this guild (cache only, no SQL)."""
    if guild_id is None:
        return False
    try:
        from modules.shades import cached_settings
        return cached_settings(bot, guild_id) is not None
    except Exception as exc:  # noqa: BLE001 - routing must never break staff commands
        logger.debug("shade_listening failed for guild %s: %s", guild_id, exc)
        return False


async def is_staff(bot, user_id: int) -> bool:
    """Super admin, developer or ``TEAM`` attribute. Cached ``STAFF_CACHE_TTL`` s."""
    now = time.monotonic()
    cached = _staff_cache.get(user_id)
    if cached and cached[0] > now:
        return cached[1]
    perms = _permissions()
    try:
        if perms is not None and user_id == perms.SUPER_ADMIN_ID:
            verdict = True
        elif getattr(bot, "is_developer", None) and bot.is_developer(user_id):
            verdict = True
        elif not getattr(bot, "db", None):
            return True  # cannot tell: let the staff system answer, as today
        else:
            user = await bot.db.get_user(user_id)
            verdict = bool((user or {}).get("attributes", {}).get("TEAM"))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Staff lookup failed for %s: %s", user_id, exc)
        return True  # never cached: retried on the next message
    _staff_cache[user_id] = (now + STAFF_CACHE_TTL, verdict)
    _staff_cache.move_to_end(user_id)
    while len(_staff_cache) > STAFF_CACHE_SIZE:
        _staff_cache.popitem(last=False)
    return verdict


def command_exists(bot, command_type, command_name: str) -> bool:
    """Whether some staff cog handles ``<type>.<name>``."""
    router = bot.get_cog("StaffCommandsRouter") if hasattr(bot, "get_cog") else None
    if router is not None and command_type.value in getattr(router, "owned_types", ()):
        return router.is_migrated(command_type.value, command_name)
    for cog in list(getattr(bot, "cogs", {}).values()):
        if getattr(cog, "LEGACY_COMMAND_TYPE", None) == command_type:
            return command_name in getattr(cog, "LEGACY_COMMANDS", ())
    return False


async def claims_message(bot, message) -> Route:
    """Route ``message`` (see the module docstring for the table)."""
    parsed = parse(bot, staff_content(bot, message))
    if not parsed:
        return Route.SHADE
    guild = getattr(message, "guild", None)
    if not shade_listening(bot, getattr(guild, "id", None)):
        return Route.STAFF
    if not await is_staff(bot, message.author.id):
        return Route.SHADE
    command_type, command_name, _ = parsed
    return Route.STAFF if command_exists(bot, command_type, command_name) else Route.STAFF_UNKNOWN
