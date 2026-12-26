"""Keeps the server's Discord AutoMod rules in line with the module config, and
turns repeated blocks into sanctions.

Moddy only ever edits or deletes a rule it created itself: its id is recorded
in ``guilds.data.discord_automod.rules`` and Discord must name Moddy as its
creator. Rules made by the server or by another bot are only counted, because
Discord caps the number of rules per kind.

See docs/features/DISCORD_AUTOMOD.md.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from datetime import timedelta
from typing import Any, Deque, Dict, List, Mapping, Optional, Tuple

import discord

from core.nativeautomod import filters
from core.nativeautomod import rules as core
from utils.i18n import t

logger = logging.getLogger("moddy.discord_automod")

# Outcome of a protection, as shown by /config.
ACTIVE = "active"
OFF = "off"
EMPTY = "empty"          # switched on, nothing to match yet
PAUSED = "paused"
LIMIT = "limit"          # every slot of that kind is taken by other rules
MISSING = "missing"      # should exist, does not
FORBIDDEN = "forbidden"
REJECTED = "rejected"    # Discord refused the rule

_DATA_PATH = "discord_automod.rules"
_TRACKED_MAX = 5000
#: A burst of blocked messages is one offence: within this many seconds a rule
#: only sanctions a member again if it asks for more than what they just got
#: (escalation steps are not held back).
_SANCTION_COOLDOWN = 10.0
_P = "modules.discord_automod"


# --------------------------------------------------------------------------- #
# Discord objects
# --------------------------------------------------------------------------- #

def rule_name(pid: str, locale: str) -> str:
    return f"Moddy · {t(f'{_P}.rules.{pid}.name', locale=locale)}"[:100]


def block_message(pid: str, spec: Mapping[str, Any], locale: str) -> str:
    text = spec.get("message") or t(f"{_P}.rules.{pid}.blocked", locale=locale)
    return text[:core.MAX_MESSAGE_LENGTH]


def _trigger(spec: Mapping[str, Any]) -> discord.AutoModTrigger:
    kind = discord.AutoModRuleTriggerType[spec["trigger"]]
    if spec["trigger"] in ("keyword", "member_profile"):
        return discord.AutoModTrigger(
            type=kind, keyword_filter=spec["keyword_filter"],
            regex_patterns=spec["regex_patterns"], allow_list=spec["allow_list"])
    if spec["trigger"] == "keyword_preset":
        presets = discord.AutoModPresets.none()
        for category in spec["presets"]:
            setattr(presets, category, True)
        return discord.AutoModTrigger(type=kind, presets=presets, allow_list=spec["allow_list"])
    if spec["trigger"] == "mention_spam":
        return discord.AutoModTrigger(
            type=kind, mention_limit=spec["mention_limit"],
            mention_raid_protection=spec["raid_protection"])
    return discord.AutoModTrigger(type=kind)


def _actions(pid: str, spec: Mapping[str, Any], locale: str) -> List[discord.AutoModRuleAction]:
    if pid == core.PROFILES:
        actions = [discord.AutoModRuleAction(
            type=discord.AutoModRuleActionType.block_member_interactions)]
    else:
        actions = [discord.AutoModRuleAction(custom_message=block_message(pid, spec, locale))]
    if spec.get("alert_channel_id"):
        actions.append(discord.AutoModRuleAction(channel_id=spec["alert_channel_id"]))
    return actions


def _payload(pid: str, spec: Mapping[str, Any], locale: str) -> Dict[str, Any]:
    return {
        "name": rule_name(pid, locale),
        "trigger": _trigger(spec),
        "actions": _actions(pid, spec, locale),
        "exempt_roles": [discord.Object(id=i) for i in spec["exempt_role_ids"]],
        "exempt_channels": [discord.Object(id=i) for i in spec["exempt_channel_ids"]],
    }


def _action_key(action: discord.AutoModRuleAction) -> Tuple[int, str, int, int]:
    return (action.type.value, action.custom_message or "", action.channel_id or 0,
            int(action.duration.total_seconds()) if action.duration else 0)


def _metadata_key(trigger: discord.AutoModTrigger) -> Dict[str, Any]:
    data = trigger.to_metadata_dict() or {}
    return {k: sorted(v) if isinstance(v, list) else v for k, v in data.items()}


def differs(rule: discord.AutoModRule, payload: Mapping[str, Any]) -> bool:
    """Whether the live rule no longer says what the config says."""
    return (
        rule.name != payload["name"]
        or not rule.enabled
        or _metadata_key(rule.trigger) != _metadata_key(payload["trigger"])
        or sorted(map(_action_key, rule.actions)) != sorted(map(_action_key, payload["actions"]))
        or set(rule.exempt_role_ids) != {o.id for o in payload["exempt_roles"]}
        or set(rule.exempt_channel_ids) != {o.id for o in payload["exempt_channels"]}
    )


def _slots_used(live: List[discord.AutoModRule], trigger: str) -> int:
    return sum(1 for r in live if r.trigger.type.name == trigger)


# --------------------------------------------------------------------------- #
# Service
# --------------------------------------------------------------------------- #

class DiscordAutomodService:
    def __init__(self, bot):
        self.bot = bot
        self._locks: Dict[int, asyncio.Lock] = {}
        #: guild -> {protection: REJECTED / FORBIDDEN} from the last write.
        self.failures: Dict[int, Dict[str, str]] = {}
        #: (guild, user) -> times of recent blocks, for the escalation.
        self._blocks: Dict[Tuple[int, int], Deque[float]] = {}
        #: (guild, user) -> when and how hard a rule last sanctioned them.
        self._sanctioned: Dict[Tuple[int, int], Tuple[float, Tuple[int, float]]] = {}

    # -- Recorded rule ids ------------------------------------------------- #

    async def owned(self, guild_id: int) -> Dict[str, int]:
        data = (await self.bot.db.get_guild(guild_id) or {}).get("data") or {}
        stored = ((data.get("discord_automod") or {}).get("rules")) or {}
        return {pid: int(rid) for pid, rid in stored.items()
                if pid in core.PROTECTIONS and str(rid).isdigit()}

    async def _remember(self, guild_id: int, owned: Mapping[str, int]) -> None:
        await self.bot.db.update_guild_data(guild_id, _DATA_PATH, dict(owned))

    @staticmethod
    def _mine(guild: discord.Guild, rule: Optional[discord.AutoModRule]) -> bool:
        return rule is not None and guild.me is not None and rule.creator_id == guild.me.id

    async def _live(self, guild: discord.Guild) -> Optional[List[discord.AutoModRule]]:
        try:
            return list(await guild.fetch_automod_rules())
        except discord.HTTPException as exc:
            logger.info("Cannot read AutoMod rules of guild %s: %s", guild.id, exc)
            return None

    # -- Read ---------------------------------------------------------------- #

    async def status(self, guild: discord.Guild, config: Mapping[str, Any], *,
                     paused: bool = False) -> Dict[str, str]:
        """Where each protection stands, without writing anything."""
        live = await self._live(guild)
        if live is None:
            return {pid: FORBIDDEN for pid in core.PROTECTIONS}
        owned = await self.owned(guild.id)
        by_id = {r.id: r for r in live}
        failures = self.failures.get(guild.id, {})
        result: Dict[str, str] = {}
        for pid in core.PROTECTIONS:
            protection = config["protections"][pid]
            current = by_id.get(owned.get(pid))
            current = current if self._mine(guild, current) else None
            if not protection["enabled"]:
                result[pid] = OFF
            elif core.is_empty(pid, protection):
                result[pid] = EMPTY
            elif paused:
                result[pid] = PAUSED
            elif pid in failures:
                result[pid] = failures[pid]
            elif current is not None:
                result[pid] = ACTIVE if current.enabled else MISSING
            elif _slots_used(live, core.TRIGGERS[pid]) >= core.TRIGGER_LIMITS[core.TRIGGERS[pid]]:
                result[pid] = LIMIT
            else:
                result[pid] = MISSING
        return result

    # -- Write --------------------------------------------------------------- #

    async def reconcile(self, guild: discord.Guild, config: Mapping[str, Any], *,
                        paused: bool = False) -> Dict[str, str]:
        """Create, update and delete Moddy's rules so they match ``config``.

        Never raises for a Discord refusal: one rule failing costs that rule.
        """
        lock = self._locks.setdefault(guild.id, asyncio.Lock())
        async with lock:
            return await self._reconcile(guild, core.normalize_config(config), paused)

    async def _reconcile(self, guild, config, paused: bool) -> Dict[str, str]:
        from utils.guild_language import guild_locale

        live = await self._live(guild)
        if live is None:
            return {pid: FORBIDDEN for pid in core.PROTECTIONS}
        locale = await guild_locale(self.bot, guild)
        owned = await self.owned(guild.id)
        by_id = {r.id: r for r in live}
        failures: Dict[str, str] = {}
        result: Dict[str, str] = {}

        # Deletions first: they free the slots the creations below may need.
        order = sorted(core.PROTECTIONS,
                       key=lambda pid: core.build_spec(pid, config) is not None)
        for pid in order:
            protection = config["protections"][pid]
            spec = core.build_spec(pid, config)
            current = by_id.get(owned.get(pid))
            current = current if self._mine(guild, current) else None
            if current is None:
                owned.pop(pid, None)
            try:
                if spec is None:
                    if current is not None:
                        await current.delete(reason="Moddy: protection switched off")
                        owned.pop(pid, None)
                        live.remove(current)
                    result[pid] = EMPTY if protection["enabled"] else OFF
                elif paused:
                    if current is not None and current.enabled:
                        await current.edit(enabled=False, reason="Moddy: module paused")
                    result[pid] = PAUSED
                elif current is not None:
                    payload = _payload(pid, spec, locale)
                    if differs(current, payload):
                        await current.edit(**payload, enabled=True, reason="Moddy: configuration")
                    result[pid] = ACTIVE
                elif _slots_used(live, spec["trigger"]) >= core.TRIGGER_LIMITS[spec["trigger"]]:
                    result[pid] = LIMIT
                else:
                    event = (discord.AutoModRuleEventType.member_update
                             if pid == core.PROFILES
                             else discord.AutoModRuleEventType.message_send)
                    created = await guild.create_automod_rule(
                        **_payload(pid, spec, locale), event_type=event, enabled=True,
                        reason="Moddy: protection switched on")
                    owned[pid] = created.id
                    live.append(created)
                    result[pid] = ACTIVE
            except discord.Forbidden as exc:
                logger.info("AutoMod rule %s refused in guild %s: %s", pid, guild.id, exc)
                result[pid] = failures[pid] = FORBIDDEN
            except discord.HTTPException as exc:
                logger.warning("AutoMod rule %s rejected in guild %s: %s", pid, guild.id, exc)
                result[pid] = failures[pid] = REJECTED

        self.failures[guild.id] = failures
        await self._remember(guild.id, owned)
        return result

    async def remove_all(self, guild: discord.Guild) -> int:
        """Delete every rule Moddy created (module configuration deleted)."""
        lock = self._locks.setdefault(guild.id, asyncio.Lock())
        async with lock:
            live = await self._live(guild)
            if live is None:
                return 0
            owned = await self.owned(guild.id)
            by_id = {r.id: r for r in live}
            removed = 0
            for pid, rule_id in list(owned.items()):
                rule = by_id.get(rule_id)
                if self._mine(guild, rule):
                    try:
                        await rule.delete(reason="Moddy: configuration deleted")
                        removed += 1
                    except discord.HTTPException as exc:
                        logger.warning("Could not delete AutoMod rule %s of guild %s: %s",
                                       rule_id, guild.id, exc)
                        continue
                owned.pop(pid)
            self.failures.pop(guild.id, None)
            await self._remember(guild.id, owned)
            return removed

    # -- Escalation ---------------------------------------------------------- #

    def record_block(self, guild_id: int, user_id: int, window_minutes: int,
                     now: Optional[float] = None) -> int:
        """Count one blocked message; returns the blocks within the window.

        Kept in memory: a restart starts the count again.
        """
        now = time.monotonic() if now is None else now
        if len(self._blocks) >= _TRACKED_MAX:
            self._blocks.pop(next(iter(self._blocks)))
        times = self._blocks.setdefault((guild_id, user_id), deque())
        times.append(now)
        while times and now - times[0] > window_minutes * 60:
            times.popleft()
        return len(times)

    def forget_blocks(self, guild_id: int, user_id: int) -> None:
        self._blocks.pop((guild_id, user_id), None)

    def decide(self, guild_id: int, user_id: int, rule: Mapping[str, Any],
               escalation: Mapping[str, Any], now: Optional[float] = None
               ) -> Tuple[Optional[str], int, int, bool]:
        """What one blocked message costs: ``(action, seconds, blocks, from_step)``.

        The rule's own sanction and the escalation step reached are never
        stacked: the stronger one applies. ``action`` is None for nothing more
        than the block.
        """
        now = time.monotonic() if now is None else now
        steps = escalation["steps"]
        step, count = None, 0
        if steps:
            count = self.record_block(guild_id, user_id, escalation["window_minutes"], now)
            step = core.step_for(steps, count)
            if count >= steps[-1]["count"]:
                self.forget_blocks(guild_id, user_id)

        action, seconds = None, 0
        key = (guild_id, user_id)
        last = self._sanctioned.get(key)
        if rule["action"] != filters.DELETE and (
                last is None or now - last[0] >= _SANCTION_COOLDOWN
                or filters.severity(rule["action"], rule["duration_seconds"]) > last[1]):
            action, seconds = rule["action"], rule["duration_seconds"]
        from_step = False
        if step is not None:
            length = step.get("duration_seconds") or 0
            if action is None or (filters.severity(step["action"], length)
                                  >= filters.severity(action, seconds)):
                action, seconds, from_step = step["action"], length, True
        if action is not None:
            if len(self._sanctioned) >= _TRACKED_MAX:
                self._sanctioned.pop(next(iter(self._sanctioned)))
            self._sanctioned[key] = (now, filters.severity(action, seconds))
        return action, seconds, count, from_step

    async def sanction(self, guild: discord.Guild, member: discord.Member, *, rule_name: str,
                       action: str, seconds: int, count: int, window: int, from_step: bool):
        """Case, Discord action and private message, with Moddy as moderator.
        None when this member cannot be sanctioned."""
        if (member.bot or member.id == guild.owner_id or guild.me is None
                or member.top_role >= guild.me.top_role):
            return None

        from services import sanction_service
        from utils.guild_language import guild_locale

        locale = await guild_locale(self.bot, guild)
        reason = (t(f"{_P}.reason", locale=locale, count=count, minutes=window, rule=rule_name)
                  if from_step else t(f"{_P}.reason_rule", locale=locale, rule=rule_name))
        outcome = await sanction_service.apply_sanction(
            self.bot, guild, guild.me, member, action, reason=reason,
            duration=timedelta(seconds=seconds) if seconds else None)
        if not outcome.discord_ok:
            logger.info("AutoMod %s on %s refused in guild %s", action, member.id, guild.id)
        return outcome

    async def handle_execution(self, execution: discord.AutoModAction, config: Mapping[str, Any]):
        """A rule fired. Apply its sanction, or the escalation step it reaches."""
        # Discord sends one event per action of the rule: count the block only.
        if execution.action.type not in (
                discord.AutoModRuleActionType.block_message,
                discord.AutoModRuleActionType.block_member_interactions):
            return None
        escalation = config["escalation"]
        sanctions = any(p["action"] != filters.DELETE for p in config["protections"].values())
        if not escalation["steps"] and not sanctions:
            return None
        guild = execution.guild
        owned = await self.owned(guild.id)
        pid = next((p for p, rid in owned.items() if rid == execution.rule_id), None)
        if pid is None:
            return None

        action, seconds, count, from_step = self.decide(
            guild.id, execution.user_id, config["protections"][pid], escalation)
        if action is None:
            return None

        member = execution.member
        if member is None:
            try:
                member = await guild.fetch_member(execution.user_id)
            except discord.HTTPException:
                return None

        from utils.guild_language import guild_locale

        locale = await guild_locale(self.bot, guild)
        return await self.sanction(
            guild, member, rule_name=t(f"{_P}.rules.{pid}.name", locale=locale),
            action=action, seconds=seconds, count=count,
            window=escalation["window_minutes"], from_step=from_step)


def get_service(bot) -> DiscordAutomodService:
    """One per bot: it holds the write locks and the escalation counts."""
    service = getattr(bot, "_discord_automod", None)
    if service is None:
        service = bot._discord_automod = DiscordAutomodService(bot)
    return service
