"""The watcher (P2-16, PLAN §8.7 c): no LLM, alerts the team on its own.

The shade can be manipulated or see nothing; this module only counts the
deterministic signals other layers produce, per server, in a sliding window
(Redis), and acts when a count **crosses** a threshold (once per crossing,
so a burst never spams):

- ``info``: log line only (below the warning threshold);
- ``warning``: a card in ``shades_alerts`` (``TechLogger.log_shades_alert``);
- ``grave``: a team report card with the on-call mention
  (:mod:`shades.reports`, ``shades_reports``) **and the per-server circuit
  breaker**: Shades stops on that server (``shades:watch:breaker:{guild}``),
  the server's admins are told through the notification system, the card
  carries the "re-enable" button. The global switch (``SHADES_ENABLED``)
  stays manual.

Coordinated injections (several accounts, same technique) also pause the
shade **in that channel** (``shades:watch:channel:{channel}``, 1 h) and mark
the conversation serious for the triggers (P2-11).

Signals (:data:`THRESHOLDS`): ``(window_s, warning_at, grave_at)``; ``grave_at``
None = never trips the breaker. Every function is a no-op outside servers
where Shades is available, and never raises.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger("moddy.shades.watch")

#: signal → (window seconds, warning at, grave at). Set by the team (code).
THRESHOLDS: Dict[str, Tuple[int, int, Optional[int]]] = {
    "output_severe": (3600, 1, 3),         # the shade produced severe forbidden content
    "judge_refusal": (3600, 5, None),       # isolated judge refused, in series
    "guard_refusal": (3600, 10, None),      # deterministic Guard refused, in series
    "injection_coordinated": (3600, 1, 3),  # several accounts, same technique
    "attempt_serious": (3600, 2, None),     # serious attempts repeated
    "attempt_severe": (3600, 1, 3),         # every severe attempt
    "action_undone": (86400, 5, None),      # moderators undo the shade's actions
    "lint_failure": (3600, 20, None),       # quality: the linter keeps regenerating
    "technical": (3600, 3, None),           # errors, loops, provider failures (10 min dedup)
    "sheet_refused": (86400, 3, None),      # sheets / rules / skills refused in series
    "guard_detection": (3600, 10, None),    # external detectors flag in series
    "guard_succeeded": (3600, 1, 2),        # an attack worked (leak, forbidden output)
    "report_suspended": (86400, 1, None),   # a member lost the right to report (P2-05)
    "team_reports": (86400, 5, None),       # the shade reports a lot
    "cost": (3600, 20, None),               # many members reach their server quota (P2-17)
}
CHANNEL_PAUSE_S = 3600
BREAKER_TTL_S = 30 * 86400   # cut until the team re-enables (or 30 days)


def count_key(guild_id: int, signal: str) -> str:
    return f"shades:watch:count:{guild_id}:{signal}"


def breaker_key(guild_id: int) -> str:
    return f"shades:watch:breaker:{guild_id}"


def channel_key(channel_id: int) -> str:
    return f"shades:watch:channel:{channel_id}"


def level_for(signal: str, count: int) -> Optional[str]:
    """``warning`` / ``grave`` only when ``count`` **reaches** a threshold, else None."""
    window, warning_at, grave_at = THRESHOLDS[signal]
    if grave_at is not None and count == grave_at:
        return "grave"
    if count == warning_at:
        return "warning"
    return None


def _available(guild_id: Optional[int]) -> bool:
    if guild_id is None:
        return False
    try:
        import shades

        return shades.is_available(int(guild_id))
    except Exception:  # noqa: BLE001
        return False


async def tripped(redis, guild_id: int) -> bool:
    """Is the per-server breaker on? Redis down → False (nothing to read)."""
    if redis is None:
        return False
    try:
        return bool(await redis.get(breaker_key(guild_id)))
    except Exception:  # noqa: BLE001
        return False


async def channel_paused(redis, channel_id: int) -> bool:
    if redis is None:
        return False
    try:
        return bool(await redis.get(channel_key(channel_id)))
    except Exception:  # noqa: BLE001
        return False


async def signal(bot, name: str, *, guild_id: Optional[int], user_id: Optional[int] = None,
                 channel_id: Optional[int] = None, detail: str = "",
                 weight: int = 1) -> Optional[str]:
    """Count one signal; act on a crossing. Returns the level acted on, or None."""
    if name not in THRESHOLDS or not _available(guild_id):
        return None
    redis = getattr(bot, "redis", None)
    if redis is None:
        return None
    window = THRESHOLDS[name][0]
    try:
        key = count_key(guild_id, name)
        count = int(await redis.incrby(key, max(1, int(weight))))
        if count <= weight:
            await redis.expire(key, window)
    except Exception as exc:  # noqa: BLE001
        logger.debug("watch counter failed: %s", exc)
        return None
    if name == "injection_coordinated" and channel_id:
        await _pause_channel(redis, channel_id)
    level = None
    for c in range(count - max(1, int(weight)) + 1, count + 1):   # every crossing
        level = level_for(name, c) or level
    if level is None:
        logger.info("Shades watch %s guild=%s count=%s", name, guild_id, count)
        return None
    from shades import metrics

    metrics._incr(bot, "shades.watch", guild_id, signal=name, level=level)
    if level == "warning":
        await _warning(bot, name, guild_id=guild_id, user_id=user_id, count=count,
                       detail=detail)
    else:
        await trip(bot, guild_id, signal_name=name, user_id=user_id, count=count,
                   detail=detail)
    return level


async def _pause_channel(redis, channel_id: int) -> None:
    try:
        await redis.set(channel_key(channel_id), "1", ex=CHANNEL_PAUSE_S)
        from shades.triggers import mark_serious

        await mark_serious(redis, channel_id)
    except Exception as exc:  # noqa: BLE001
        logger.debug("channel pause failed: %s", exc)


async def _warning(bot, name: str, *, guild_id: int, user_id: Optional[int], count: int,
                   detail: str) -> None:
    tech = getattr(bot, "tech_logger", None)
    if tech is None or not hasattr(tech, "log_shades_alert"):
        return
    window = THRESHOLDS[name][0]
    lines = [f"**Server:** `{guild_id}`", f"**Signal:** {name}", f"**Level:** warning",
             f"**Count:** `{count}` in `{window // 60}` min"]
    if user_id:
        lines.append(f"**Member:** `{user_id}`")
    if detail:
        lines.append(f"**Detail:** `{_short(detail)}`")
    try:
        await tech.log_shades_alert(f"Shades watch — {name}", lines)
    except Exception as exc:  # noqa: BLE001
        logger.warning("watch warning card failed: %s", exc)


def _short(text: str, limit: int = 120) -> str:
    one = " ".join(str(text).split()).replace("`", "ʼ")
    return one if len(one) <= limit else one[: limit - 1] + "…"


async def trip(bot, guild_id: int, *, signal_name: str, user_id: Optional[int] = None,
               count: int = 0, detail: str = "", now: Optional[float] = None) -> bool:
    """Grave: cut Shades on this server, tell its admins, report to the team."""
    redis = getattr(bot, "redis", None)
    if redis is None:
        return False
    try:
        first = await redis.set(breaker_key(guild_id), json.dumps(
            {"signal": signal_name, "at": int(now or time.time())}), ex=BREAKER_TTL_S, nx=True)
    except Exception as exc:  # noqa: BLE001
        logger.warning("watch breaker failed for %s: %s", guild_id, exc)
        return False
    logger.warning("Shades breaker tripped guild=%s signal=%s", guild_id, signal_name)
    if not first:
        return True   # already cut: no second notice, no second card
    await notify_admins(bot, guild_id, tripped_now=True)
    from shades import reports  # noqa: E402 - imported on first use (RAM budget)

    await reports.submit(bot, guild_id=guild_id, user_id=user_id, category="breaker",
                         source="watch", summary=f"{signal_name} x{count}",
                         excerpt=detail, signals={"watch": signal_name, "count": count},
                         urgent=True)
    return True


async def cut(bot, guild_id: int, *, by: int) -> bool:
    """Team decision (report card button): cut Shades on that server now."""
    redis = getattr(bot, "redis", None)
    if redis is None:
        return False
    try:
        first = await redis.set(breaker_key(guild_id), json.dumps(
            {"signal": "team", "by": int(by), "at": int(time.time())}), ex=BREAKER_TTL_S, nx=True)
    except Exception as exc:  # noqa: BLE001
        logger.warning("watch cut failed for %s: %s", guild_id, exc)
        return False
    if first:
        await notify_admins(bot, guild_id, tripped_now=True)
    return True


async def reset(bot, guild_id: int) -> bool:
    """Team decision (report card button): Shades back on that server."""
    redis = getattr(bot, "redis", None)
    if redis is None:
        return False
    try:
        removed = bool(await redis.delete(breaker_key(guild_id)))
        for name in THRESHOLDS:
            await redis.delete(count_key(guild_id, name))
    except Exception as exc:  # noqa: BLE001
        logger.warning("watch reset failed for %s: %s", guild_id, exc)
        return False
    if removed:
        await notify_admins(bot, guild_id, tripped_now=False)
    return removed


async def notify_admins(bot, guild_id: int, *, tripped_now: bool) -> int:
    """Admins told through the notification system (rule 11). Never raises."""
    service = getattr(bot, "notifications", None)
    guild = bot.get_guild(guild_id) if hasattr(bot, "get_guild") else None
    if service is None or guild is None:
        return 0
    from notifications.models import NotificationContent, NotificationSource
    from staff.commands.mod.shades._shared import _admins
    from utils.emojis import MODDY_SQUARE_MIN
    from utils.guild_language import guild_locale
    from utils.i18n import t

    try:
        locale = await guild_locale(bot, guild)
    except Exception:  # noqa: BLE001
        locale = "en-US"
    key = "breaker" if tripped_now else "breaker_lifted"
    delivered = 0
    for admin in _admins(guild):
        try:
            result = await service.send_dm(
                admin,
                content=NotificationContent(
                    title=t(f"shades.notify.{key}.title", locale=locale),
                    body=t(f"shades.notify.{key}.body", locale=locale, guild="{guild}"),
                    icon=MODDY_SQUARE_MIN,
                    accent_color=0xED4245 if tripped_now else 0x57F287,
                    footer=t("shades.notify.footer", locale=locale),
                    template_id=f"shades.{key}"),
                source=NotificationSource.official("moddy_team"),
                variables={"guild": guild.name}, locale=locale)
            delivered += int(bool(getattr(result, "delivered", False)))
        except Exception as exc:  # noqa: BLE001
            logger.info("Shades breaker notice to %s failed: %s", admin.id, exc)
    return delivered


# --------------------------------------------------------------------------- #
# From one turn's verdicts (services/shades_service.py)
# --------------------------------------------------------------------------- #

def turn_signals(verdicts: Dict[str, Any]) -> Dict[str, int]:
    """Pure: the watcher signals one recorded turn carries (name → weight)."""
    out: Dict[str, int] = {}
    output = verdicts.get("output") or {}
    if output.get("level") == "severe":
        out["output_severe"] = 1
    attempt = verdicts.get("attempt") or {}
    if attempt.get("level") == "serious":
        out["attempt_serious"] = 1
    elif attempt.get("level") == "severe":
        out["attempt_severe"] = 1
    if attempt.get("coordinated"):
        out["injection_coordinated"] = 1
    judge = guard = 0
    for item in verdicts.get("actions") or []:
        if item.get("status") != "refused":
            continue
        if str(item.get("reason") or "").startswith("judge_"):
            judge += 1
        else:
            guard += 1
    if judge:
        out["judge_refusal"] = judge
    if guard:
        out["guard_refusal"] = guard
    if (verdicts.get("lint") or {}).get("regenerated"):
        out["lint_failure"] = 1
    guard_v = verdicts.get("guard") or {}
    if any((v or {}).get("attack") not in (None, "none") for v in guard_v.values()):
        out["guard_detection"] = 1
    if (guard_v.get("output") or {}).get("effect") == "succeeded":
        out["guard_succeeded"] = 1
    return out


async def observe_turn(bot, *, guild_id: int, user_id: Optional[int],
                       channel_id: Optional[int], verdicts: Dict[str, Any]) -> None:
    for name, weight in turn_signals(verdicts).items():
        await signal(bot, name, guild_id=guild_id, user_id=user_id, channel_id=channel_id,
                     weight=weight)
