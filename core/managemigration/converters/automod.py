"""Manage's AutoMod and anti-raid -> the ``discord_automod`` module (MDY-151).

The module does not exist in every version of Moddy: nothing of it is imported,
the stored shape is written as plain data (core/nativeautomod/rules.py).
Rule of the conversion: a server is never left less protected without a line in
the report.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Mapping, Optional

from core.managemigration.base import (Conversion, Converter, GuildView, ModuleReport,
                                       integer, snowflake, snowflakes, usable_channel)

MODULE_ID = "discord_automod"

_TEXT = ("text", "news")
_EXEMPTABLE = ("text", "news", "voice", "stage", "forum", "category", "thread")
_MAX_EXEMPT_ROLES, _MAX_EXEMPT_CHANNELS = 20, 50
_MAX_WORDS, _MAX_WORD = 1000, 58
_MAX_ALLOWED, _MAX_DOMAINS, _MAX_DOMAIN = 100, 25, 40
_MAX_TIMEOUT = 28 * 86400
#: Harshest wins when two Manage protections end up in one Moddy rule.
_RANK = {"delete": 0, "warn": 1, "mute": 2, "kick": 3, "ban": 4}
_ACTIONS = {"delete": "delete", "warn": "warn", "timeout": "mute", "kick": "kick", "ban": "ban"}


def _map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _on(rule: Mapping[str, Any]) -> bool:
    return rule.get("enabled") is True


def _bounded(value: Any, default: int, low: int, high: int, name: str,
             report: ModuleReport) -> int:
    """``value`` inside Moddy's limits, reported when it had to move."""
    wanted = integer(value, default, -10 ** 9, 10 ** 9)
    kept = min(max(wanted, low), high)
    if kept != wanted:
        report.miss("automod_value_limited", protection=name, value=wanted, kept=kept)
    return kept


def _seconds(ms: Any) -> int:
    return min(max(integer(ms, 300000, 0, 10 ** 12) // 1000, 60), _MAX_TIMEOUT)


def _sanction(rule: Mapping[str, Any], name: str, report: ModuleReport) -> Dict[str, Any]:
    wanted = rule.get("action")
    action = _ACTIONS.get(str(wanted))
    if action is None:
        action = "delete"
        report.miss("automod_action_replaced", protection=name)
    return {"action": action,
            "duration_seconds": _seconds(rule.get("timeoutDurationMs")) if action == "mute" else 0}


def _exempts(rule: Mapping[str, Any], view: GuildView, report: ModuleReport,
             name: str) -> Dict[str, List[int]]:
    """The roles and channels a protection ignores, among those still there."""
    if _list(rule.get("ignoredUsers")):
        report.miss("automod_ignored_users", protection=name)
    roles = [r for r in snowflakes(rule.get("ignoredRoles")) if r in view.roles]
    channels = []
    for raw in (*_list(rule.get("ignoredChannels")), *_list(rule.get("ignoredCategories"))):
        channel = usable_channel(view, raw, report, *_EXEMPTABLE)
        if channel and channel not in channels:
            channels.append(channel)
    if len(roles) > _MAX_EXEMPT_ROLES or len(channels) > _MAX_EXEMPT_CHANNELS:
        report.miss("automod_exemptions_limited", protection=name)
    return {"exempt_role_ids": roles[:_MAX_EXEMPT_ROLES],
            "exempt_channel_ids": channels[:_MAX_EXEMPT_CHANNELS]}


def _words(source: Any, report: ModuleReport, *, cap: int, name: str) -> List[str]:
    words: List[str] = []
    cut = False
    for raw in _list(source):
        word = " ".join(str(raw).split()).strip("*").strip().lower()
        if len(word) > _MAX_WORD:
            word, cut = word[:_MAX_WORD], True
        if word and word not in words:
            words.append(word)
    if cut or len(words) > cap:
        report.miss("automod_words_limited", protection=name,
                    count=max(len(words) - cap, 0))
    return words[:cap]


def _domains(source: Any) -> List[str]:
    domains: List[str] = []
    for raw in _list(source):
        host = str(raw).strip().lower().split("://")[-1].split("/")[0].split("?")[0]
        host = host[4:] if host.startswith("www.") else host
        if "." in host and host not in domains:
            domains.append(host)
    return domains


def convert_automod(data: Mapping[str, Any], view: GuildView,
                    report: ModuleReport) -> Conversion:
    cfg = _map(_map(data).get("config"))
    master = cfg.get("enabled") is True
    glob = _map(cfg.get("global"))
    existing = dict(_map(view.modules.get(MODULE_ID)))

    common = _exempts(glob, view, report, "global")
    if glob.get("ignoreAdmins") is False:
        report.miss("automod_admins_exempt")
    protections: Dict[str, Dict[str, Any]] = {}
    filters: Dict[str, Dict[str, Any]] = {}

    def rule(key: str) -> Optional[Mapping[str, Any]]:
        found = _map(cfg.get(key))
        return found if master and _on(found) else None

    def put(target: Dict[str, Dict[str, Any]], key: str, source: Mapping[str, Any],
            name: str, **extra: Any) -> None:
        target[key] = {"enabled": True, **_sanction(source, name, report),
                       **_exempts(source, view, report, name), **extra}
        report.count("automod_protections")

    if (spam := rule("antiSpam")):
        # Manage acts above maxMessages, Moddy as soon as the count is reached.
        put(filters, "flood", spam, "antiSpam",
            messages=_bounded(integer(spam.get("maxMessages"), 5, 0, 10 ** 6) + 1, 6, 3, 30,
                              "antiSpam", report),
            seconds=_bounded(spam.get("perSeconds"), 5, 2, 60, "antiSpam", report))
    if (mentions := rule("antiMentions")):
        put(protections, "mentions", mentions, "antiMentions",
            limit=_bounded(mentions.get("maxMentions"), 5, 1, 50, "antiMentions", report),
            raid_protection=True)
        if mentions.get("includeEveryoneHere", True):
            report.miss("automod_everyone_mentions")
        if any(mentions.get(k) is not None for k in
               ("maxUserMentions", "maxRoleMentions", "maxRepeatedMentions")):
            report.miss("automod_mention_details")
    if (caps := rule("antiCaps")):
        put(filters, "caps", caps, "antiCaps",
            percent=_bounded(caps.get("maxPercent"), 70, 50, 100, "antiCaps", report),
            min_length=_bounded(caps.get("minLength"), 10, 5, 500, "antiCaps", report))
    if (emojis := rule("antiEmojis")):
        put(filters, "emojis", emojis, "antiEmojis",
            max=_bounded(emojis.get("maxEmojis"), 10, 1, 100, "antiEmojis", report))
    if (dup := rule("antiDuplicate")):
        put(filters, "duplicate", dup, "antiDuplicate",
            messages=_bounded(dup.get("maxRepeats"), 3, 2, 20, "antiDuplicate", report),
            seconds=_bounded(dup.get("perSeconds"), 30, 5, 600, "antiDuplicate", report))
    if (chars := rule("antiRepeatedCharacters")):
        # Manage acts at maxRepeats identical characters, Moddy above ``max``.
        put(filters, "repeated", chars, "antiRepeatedCharacters",
            max=_bounded(integer(chars.get("maxRepeats"), 10, 0, 10 ** 6) - 1, 9, 3, 100,
                         "antiRepeatedCharacters", report))
    if (token := rule("antiTokenGrab")):
        put(protections, "scams", token, "antiTokenGrab")
        put(filters, "files", token, "antiTokenGrab")
        report.miss("automod_scam_list")
    if rule("antiInvites"):
        put(protections, "invites", _map(cfg.get("antiInvites")), "antiInvites", allowed=[])

    blocked: List[str] = []
    blocked_source: Mapping[str, Any] = {}
    if (links := rule("antiLinks")):
        mode = links.get("mode") or "all"
        if mode == "invites":
            put(protections, "invites", links, "antiLinks", allowed=[])
        elif mode == "custom":
            blocked = _domains(links.get("blockedDomains"))
            blocked_source = links
            if blocked:
                report.miss("automod_blocklist_as_words")
        else:
            allowed = [d for d in _domains(links.get("allowedDomains")) if len(d) <= _MAX_DOMAIN]
            if len(allowed) > _MAX_DOMAINS or len(allowed) < len(_domains(links.get("allowedDomains"))):
                report.miss("automod_allowed_limited", protection="antiLinks")
            put(protections, "links", links, "antiLinks", allowed=allowed[:_MAX_DOMAINS])

    _words_protection(cfg, rule("antiBadWords"), blocked, blocked_source, protections,
                      view, report)

    for key in ("antiCompromisedAccount", "nicknameCleaner"):
        if rule(key):
            report.miss("automod_no_equivalent", protection=key)
    perms = _map(cfg.get("antiPermsAbuse"))
    if master and (_on(perms) or perms.get("action") not in (None, "none")):
        report.miss("automod_no_equivalent", protection="antiPermsAbuse")

    steps = []
    progressive = _map(glob.get("progressiveSanctions"))
    if master and _on(progressive):
        for position, step in enumerate(_list(progressive.get("steps")), start=1):
            action = _ACTIONS.get(str(_map(step).get("action")))
            if action in (None, "delete"):
                continue
            if len(steps) == 5:
                report.miss("automod_steps_limited")
                break
            steps.append({"id": f"manage{position}", "count": position, "action": action,
                          "duration_seconds": _seconds(_map(step).get("timeoutDurationMs"))
                          if action == "mute" else 0})
        report.miss("automod_escalation_window")

    config = {key: value for key, value in existing.items()
              if key in ("antiraid", "state", "app")}
    config.update({
        "alert_channel_id": usable_channel(view, glob.get("logChannelId"), report, *_TEXT),
        "exempt_role_ids": common["exempt_role_ids"],
        "exempt_channel_ids": common["exempt_channel_ids"],
        "protections": protections,
        "filters": filters,
        "escalation": {"window_minutes": 10080 if steps else 60, "steps": steps},
    })
    return Conversion(report, config=config, paused=not (protections or filters))


def _words_protection(cfg: Mapping[str, Any], bad: Optional[Mapping[str, Any]],
                      blocked: List[str], blocked_source: Mapping[str, Any],
                      protections: Dict[str, Dict[str, Any]], view: GuildView,
                      report: ModuleReport) -> None:
    """Bad words, Manage's own Discord rule and blocked domains: one Moddy rule."""
    native = _map(cfg.get("discordNative"))
    native_words = _list(native.get("words")) if _on(native) else []
    if _on(native) or native.get("ruleId"):
        report.miss("automod_native_rule_left")
    words = _words([*_list((bad or {}).get("words")), *native_words, *blocked], report,
                   cap=_MAX_WORDS, name="antiBadWords")
    if not words:
        return
    sanctions, exempts = [], []
    if bad is not None and _list(bad.get("words")):
        sanctions.append(_sanction(bad, "antiBadWords", report))
        exempts.append(_exempts(bad, view, report, "antiBadWords"))
    if blocked:
        sanctions.append(_sanction(blocked_source, "antiLinks", report))
        exempts.append(_exempts(blocked_source, view, report, "antiLinks"))
    if native_words:
        sanctions.append({"action": "delete", "duration_seconds": 0})
        exempts.append(_exempts({"ignoredRoles": native.get("exemptRoles"),
                                 "ignoredChannels": native.get("exemptChannels")},
                                view, report, "discordNative"))
    sanction = max(sanctions, key=lambda s: (_RANK[s["action"]], s["duration_seconds"]))
    # Only what every source ignored stays exempt: never widen an exemption.
    common = {key: [i for i in exempts[0][key] if all(i in e[key] for e in exempts)]
              for key in ("exempt_role_ids", "exempt_channel_ids")}
    if any(e != common for e in exempts):
        report.miss("automod_exemptions_merged")
    whitelist = _words((bad or {}).get("whitelist"), report, cap=_MAX_ALLOWED, name="antiBadWords")
    loose = bad is not None and bool(_list(bad.get("words")))
    protections["words"] = {
        "enabled": True, **sanction, **common, "words": words, "allowed": whitelist,
        "partial": loose or bool(blocked) or any("*" in str(w) for w in native_words),
        "anti_bypass": loose,
    }
    report.count("automod_protections")
    report.count("automod_words", len(words))


def convert_antiraid(data: Mapping[str, Any], view: GuildView,
                     report: ModuleReport) -> Conversion:
    # Manage merges its defaults shallowly over the stored object.
    cfg = _map(_map(data).get("config"))
    master = cfg.get("enabled", True) is True
    config = dict(_map(view.modules.get(MODULE_ID)))

    def action(rule: Mapping[str, Any], default: str, name: str) -> str:
        wanted = rule.get("action") or default
        if wanted == "ban":
            report.miss("antiraid_ban_is_kick", protection=name)
            return "kick"
        return wanted if wanted in ("alert", "kick", "lockdown") else "alert"

    out: Dict[str, Any] = {}
    mass = _map(cfg.get("massJoin"))
    young = _map(cfg.get("youngAccounts"))
    odd = _map(cfg.get("suspicious"))
    out["mass_join"] = {
        "enabled": master and mass.get("enabled", True) is True,
        "joins": _bounded(mass.get("threshold"), 15, 3, 100, "massJoin", report),
        "seconds": _bounded(mass.get("windowSeconds"), 8, 5, 600, "massJoin", report),
        "action": action(mass, "lockdown", "massJoin")}
    out["young_accounts"] = {
        "enabled": master and young.get("enabled", True) is True,
        "joins": _bounded(young.get("threshold"), 5, 1, 100, "youngAccounts", report),
        "seconds": _bounded(young.get("windowSeconds"), 30, 5, 600, "youngAccounts", report),
        "max_age_days": _bounded(young.get("minAccountAgeDays"), 7, 1, 365, "youngAccounts",
                                 report),
        "action": action(young, "kick", "youngAccounts")}
    alike = min(integer(odd.get("sameAvatarThreshold"), 4, 2, 100),
                integer(odd.get("sameNamePatternThreshold"), 5, 2, 100))
    out["suspicious"] = {
        "enabled": master and odd.get("enabled", True) is True,
        "joins": alike, "seconds": 60, "action": action(odd, "alert", "suspicious")}
    lock = _map(cfg.get("lockdown"))
    duration = integer(lock.get("durationSeconds"), 120, 0, 10 ** 9)
    minutes = 0 if lock.get("autoLift", True) is False else \
        _bounded(math.ceil(duration / 60), 2, 1, 1440, "lockdown", report)
    out["lockdown"] = {"minutes": minutes, "pause_invites": False, "lock_channels": True,
                       "kick_new_joins": lock.get("kickNewJoins") is True}
    if master and lock.get("notifyMembers", True):
        report.miss("antiraid_notify_members")
    ping = snowflake(cfg.get("pingRoleOnRaid"))
    if ping is not None and ping not in view.roles:
        report.miss("role_deleted", id=str(ping))
        ping = None
    out["ping_role_id"] = ping
    white = _map(cfg.get("whitelist"))
    if master and _on(white) and (_list(white.get("userIds")) or _list(white.get("roleIds"))):
        report.miss("antiraid_whitelist")
    if not config.get("alert_channel_id"):
        config["alert_channel_id"] = usable_channel(
            view, cfg.get("notificationChannelId") or cfg.get("logChannelId"), report, *_TEXT)
    config["antiraid"] = out
    active = any(out[k]["enabled"] for k in ("mass_join", "young_accounts", "suspicious"))
    report.count("antiraid_detections",
                 sum(out[k]["enabled"] for k in ("mass_join", "young_accounts", "suspicious")))
    return Conversion(report, config=config, paused=not active)


CONVERTERS = (
    Converter("automod", MODULE_ID, convert_automod),
    Converter("antiraid", MODULE_ID, convert_antiraid, merges=("automod",)),
)
