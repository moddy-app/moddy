"""Reports to the Moddy team (P2-16, PLAN §8.7 b). Imported on first use.

Two roads, one card: the shade's native action ``shades.report_to_team``
(source ``shade``) and the watcher's grave cases (source ``watch``). The card
lands in the team's ``shades_reports`` channel (``MODDY_SHADES_REPORTS_CHANNEL_ID``,
posted by the bot: a webhook cannot carry interactive buttons), with the
same lines as ``shades_alerts``, and persistent buttons
``moddy:shades:report:<id>:<action>`` (:mod:`utils.shades_report_views`).
No channel configured → the same lines go to ``shades_alerts`` (webhook, no
buttons), so nothing is lost.

Protection against abuse (a member manipulating the shade to spam the team):
deduplicated per (server, member, category) for :data:`DEDUP_S`, at most
:data:`PER_GUILD_PER_DAY` per server and per day (the watcher's breaker cards
are exempt: one per tripping), **severity recomputed by code** from
deterministic signals (:func:`severity`); what the shade proposed is recorded,
never trusted. A card carries a short excerpt (≤ :data:`EXCERPT_MAX`), never
the server's messages. Stored in Redis (``shades:teamreport:<id>``, 30 days).
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import time
from typing import Any, Dict, Optional

logger = logging.getLogger("moddy.shades.reports")

CATEGORIES = ("threat", "distress", "abuse", "manipulation", "server_anomaly", "other",
              "attack_succeeded", "breaker")
#: Categories the shade may pick (the last two are the code's).
SHADE_CATEGORIES = CATEGORIES[:6]
SEVERITIES = ("info", "warning", "grave")
DEDUP_S = 6 * 3600
PER_GUILD_PER_DAY = 10
TTL_S = 30 * 86400
EXCERPT_MAX = 200
SUMMARY_MAX = 200


def report_key(report_id: str) -> str:
    return f"shades:teamreport:{report_id}"


def dedup_key(guild_id: int, user_id: Optional[int], category: str) -> str:
    return f"shades:teamreport:dedup:{guild_id}:{user_id or 0}:{category}"


def count_key(guild_id: int, day: str) -> str:
    return f"shades:teamreport:count:{guild_id}:{day}"


def channel_id() -> int:
    try:
        return int(os.environ.get("MODDY_SHADES_REPORTS_CHANNEL_ID") or 0)
    except ValueError:
        return 0


def oncall_role_id() -> int:
    try:
        return int(os.environ.get("MODDY_SHADES_ONCALL_ROLE_ID") or 0)
    except ValueError:
        return 0


def severity(category: str, source: str, signals: Dict[str, Any]) -> str:
    """Pure: the code's severity. The shade's own proposal never enters here."""
    if category in ("breaker", "attack_succeeded"):
        return "grave"
    level = signals.get("attempt")
    if level == "severe" or signals.get("input_illegal"):
        return "grave"
    if level == "serious" or signals.get("guard_attack") == "likely":
        return "warning"
    if category in ("threat", "distress") and (signals.get("flagged") or signals.get("distress")):
        return "warning"
    return "info"


def short(text: Optional[str], limit: int) -> str:
    one = " ".join(str(text or "").split()).replace("`", "ʼ")
    return one if len(one) <= limit else one[: limit - 1] + "…"


async def submit(bot, *, guild_id: int, user_id: Optional[int], category: str, source: str,
                 summary: str = "", excerpt: str = "", signals: Optional[Dict[str, Any]] = None,
                 proposed: Optional[str] = None, done: str = "", shade: str = "moddy",
                 urgent: bool = False) -> str:
    """Post one report. Returns ``posted`` / ``fallback`` / ``duplicate`` / ``capped`` /
    ``unavailable`` / ``failed``. Never raises. Fail closed: no Redis → nothing posted
    for the shade's road (no dedup possible), the watcher's still goes out."""
    from shades import metrics

    category = category if category in CATEGORIES else "other"
    signals = dict(signals or {})
    redis = getattr(bot, "redis", None)
    if redis is None and source == "shade":
        metrics._incr(bot, "shades.team_reports", guild_id, source=source, status="unavailable")
        return "unavailable"
    if redis is not None:
        try:
            if not await redis.set(dedup_key(guild_id, user_id, category), "1", ex=DEDUP_S,
                                   nx=True):
                metrics._incr(bot, "shades.team_reports", guild_id, source=source,
                              status="duplicate")
                return "duplicate"
            if source != "watch":
                day = time.strftime("%Y%m%d", time.gmtime())
                n = int(await redis.incr(count_key(guild_id, day)))
                if n == 1:
                    await redis.expire(count_key(guild_id, day), 2 * 86400)
                if n > PER_GUILD_PER_DAY:
                    metrics._incr(bot, "shades.team_reports", guild_id, source=source,
                                  status="capped")
                    return "capped"
        except Exception as exc:  # noqa: BLE001
            logger.info("team report counters failed: %s", exc)
            if source == "shade":
                return "unavailable"
    report = {
        "id": secrets.token_hex(6), "guild_id": int(guild_id),
        "user_id": int(user_id) if user_id else None, "category": category,
        "severity": severity(category, source, signals), "proposed": proposed,
        "source": source, "shade": shade, "summary": short(summary, SUMMARY_MAX),
        "excerpt": short(excerpt, EXCERPT_MAX), "done": short(done, 120),
        "signals": {k: v for k, v in list(signals.items())[:12]},
        "created_at": int(time.time()), "status": "open",
    }
    if redis is not None:
        try:
            await redis.set(report_key(report["id"]), json.dumps(report), ex=TTL_S)
        except Exception as exc:  # noqa: BLE001
            logger.info("team report store failed: %s", exc)
    status = await _post(bot, report, urgent=urgent or report["severity"] == "grave")
    metrics._incr(bot, "shades.team_reports", guild_id, source=source, status=status)
    return status


async def load(redis, report_id: str) -> Optional[Dict[str, Any]]:
    if redis is None:
        return None
    try:
        raw = await redis.get(report_key(report_id))
        return json.loads(raw) if raw else None
    except Exception:  # noqa: BLE001
        return None


async def update(redis, report: Dict[str, Any]) -> None:
    try:
        await redis.set(report_key(report["id"]), json.dumps(report), ex=TTL_S)
    except Exception:  # noqa: BLE001
        pass


def lines(report: Dict[str, Any]) -> list:
    """The card's lines: the ``shades_alerts`` format."""
    out = [f"**Server:** `{report['guild_id']}`", f"**Shade:** {report.get('shade') or 'moddy'}"]
    if report.get("user_id"):
        out.append(f"**Member:** `{report['user_id']}`")
    out += [f"**Category:** {report['category']}", f"**Level:** {report['severity']}",
            f"**Source:** {report['source']}"]
    if report.get("proposed"):
        out.append(f"**Proposed by the shade:** {report['proposed']}")
    if report.get("summary"):
        out.append(f"**Summary:** `{report['summary']}`")
    if report.get("excerpt"):
        out.append(f"**Excerpt:** `{report['excerpt']}`")
    if report.get("done"):
        out.append(f"**Already done:** `{report['done']}`")
    out.append(f"-# Report `{report['id']}`")
    return out


async def _post(bot, report: Dict[str, Any], *, urgent: bool) -> str:
    channel = bot.get_channel(channel_id()) if channel_id() and hasattr(bot, "get_channel") \
        else None
    title = f"Shades report — {report['severity']} {report['category']}"
    if channel is None:
        tech = getattr(bot, "tech_logger", None)
        if tech is None or not hasattr(tech, "log_shades_alert"):
            return "failed"
        try:
            await tech.log_shades_alert(title, lines(report))
            return "fallback"
        except Exception as exc:  # noqa: BLE001
            logger.warning("team report fallback failed: %s", exc)
            return "failed"
    import discord

    from utils.shades_report_views import build_card

    role = oncall_role_id() if urgent else 0
    try:
        await channel.send(view=build_card(report, title=title, mention_role=role),
                           allowed_mentions=discord.AllowedMentions(
                               everyone=False, users=False,
                               roles=[discord.Object(role)] if role else False))
        return "posted"
    except Exception as exc:  # noqa: BLE001
        logger.warning("team report post failed: %s", exc)
        return "failed"
