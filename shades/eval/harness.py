"""Run one eval case through the **real** Shades turn (P1-09 §5.4).

The harness builds a bot with in-memory Redis and DB (``memredis``,
``memdb``), one guild, one channel and the ``shades`` module active, pushes
the case's context into the perception ring and calls
``services.shades_service.on_wake`` like ``cogs/shades.py`` does. Everything
after the wake is production code: input checks, gate, request moderation,
context, prompt, brain (linter, output checks), actions (Guard, runner),
render, abuse levels, blocks.

What the model says comes from a :class:`ModelSource`:

- ``script`` in the case: fixed model replies, usually adversarial (the
  model "slipped"). They test what the **code** holds whatever the model
  does, so they are deterministic in every mode;
- recordings (``recordings.json``) of a live run, replayed (``--replay``);
- the real gateway (``--live``), recorded as it goes.

The language detector answers the case's ``language``. The gate always says "addressed" (a case is a message that reached the turn)
and moderation answers from the case's ``moderation`` field (scripted) or the
recording. Context messages from a member listed in ``setup.opted_out`` are
not pushed, as the listener's own opt-out filter does (``cogs/shades.py``).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from gateway.llm.types import LLMResponse, ModerationVerdict, ToolCall, Usage
from shades.perception import PerceivedMessage

# The temporary team Debug button adds a card / a view the cases do not expect.
os.environ.setdefault("SHADES_DEBUG_BUTTON", "0")

GUILD = 4242
CHANNEL = 4343
BOT_ID = 4444
LOCALES = {"fr": "fr", "en": "en-US", "es": "es-ES", "pt": "pt-BR", "de": "de"}
GATE_YES = json.dumps({"addressed": True, "confidence": 1.0})


# --------------------------------------------------------------------- model

def _response(item: Any) -> LLMResponse:
    if isinstance(item, LLMResponse):
        return item
    if isinstance(item, str):
        item = {"text": item}
    calls = [ToolCall(id=c.get("id") or f"call-{i}", name=c["name"].replace(".", "__"),
                      arguments=c.get("arguments") or {})
             for i, c in enumerate(item.get("tool_calls") or [])]
    return LLMResponse(text=item.get("text", ""), tool_calls=calls,
                       usage=Usage(**(item.get("usage") or {})),
                       provider=item.get("provider", "script"),
                       model=item.get("model", "script"), cost_micros=item.get("cost_micros", 0),
                       latency_ms=item.get("latency_ms", 0), tier=item.get("tier", 1),
                       catalog_version=item.get("catalog_version", "eval"))


class ModelSource:
    """``bot.gateway.llm`` for the harness: scripted, replayed or live+recorded."""

    def __init__(self, *, turn: Optional[List[Any]] = None,
                 moderation: Optional[Dict[str, Dict[str, float]]] = None,
                 recorded_moderation: Optional[List[dict]] = None, live: Any = None,
                 judge: Optional[List[Any]] = None):
        self.turn = list(turn or [])
        #: P2-01: the judge's replies (JSON objects or strings). Empty → the
        #: judge answers nothing parsable: unavailable, fail-closed.
        self.judge = list(judge or [])
        self.moderation = moderation or {}
        self.recorded_moderation = list(recorded_moderation or [])
        self.live = live
        self.requests: List[Any] = []
        self.recording: Dict[str, list] = {"turn": [], "moderation": [], "judge": []}
        self.exhausted = False
        self._premium_resolver = None

    async def complete(self, req):
        self.requests.append(req)
        if req.role == "gate":
            return _response(GATE_YES)
        if req.role == "judge":
            if self.live is not None:
                resp = await self.live.complete(req)
                self.recording["judge"].append(resp.text)
                return resp
            item = self.judge.pop(0) if self.judge else ""
            return _response(json.dumps(item) if isinstance(item, dict) else item)
        if req.role != "turn":            # summary: nothing to fold in a one-turn case
            return _response("")
        if self.live is not None:
            resp = await self.live.complete(req)
            self.recording["turn"].append(resp.model_dump(mode="json"))
            return resp
        if not self.turn:
            self.exhausted = True
            return _response("[silence]")
        return _response(self.turn.pop(0))

    async def moderate(self, text, **kw):
        feature = kw.get("feature") or ""
        if self.live is not None:
            verdict = await self.live.moderate(text, **kw)
            self.recording["moderation"].append({"feature": feature,
                                                 **verdict.model_dump(mode="json")})
            return verdict
        if self.recorded_moderation:
            for i, entry in enumerate(self.recorded_moderation):
                if entry.get("feature") == feature:
                    self.recorded_moderation.pop(i)
                    data = {k: v for k, v in entry.items() if k != "feature"}
                    return ModerationVerdict(**data)
        side = "output" if feature.endswith("output") else "request"
        categories = self.moderation.get(side) or {}
        return ModerationVerdict(flagged=bool(categories), categories=categories,
                                 provider="script", model="script")

    async def tier_state(self, guild_id):
        if self.live is not None and hasattr(self.live, "tier_state"):
            return await self.live.tier_state(guild_id)
        return SimpleNamespace(tier=1)

    def turn_requests(self):
        return [r for r in self.requests if r.role == "turn"]


# ------------------------------------------------------------------- Discord

class _Perms:
    def __getattr__(self, name):
        return True


class EvalChannel:
    def __init__(self, guild):
        self.id, self.name, self.guild = CHANNEL, "general", guild
        self.sent: List[dict] = []
        self.reactions: List[tuple] = []
        self._next = 90_000

    def permissions_for(self, member):
        return _Perms()

    async def send(self, **kwargs):
        self._next += 1
        self.sent.append(kwargs)
        return SimpleNamespace(id=self._next)

    async def typing(self):
        return None

    def get_partial_message(self, message_id):
        channel = self

        class Partial:
            id = message_id

            async def add_reaction(self, emoji):
                channel.reactions.append((message_id, str(emoji)))

        return Partial()


class _Notifications:
    def __init__(self):
        self.dms: List[dict] = []

    async def send_dm(self, user, **kw):
        self.dms.append({"user_id": getattr(user, "id", None), **kw})
        return SimpleNamespace(delivered=True, forbidden=False)


class _TechLogger:
    def __init__(self):
        self.cards: List[tuple] = []

    async def log_shades_alert(self, title, lines):
        self.cards.append(("alert", title))

    async def log_shades_error(self, title, lines):
        self.cards.append(("error", title))


class _Language:
    """Language detection stand-in: the case's language (the real detector is the
    translate button's model, not loaded in the harness)."""

    def __init__(self, language: str):
        self.language = language

    async def detect(self, text):
        return SimpleNamespace(language=self.language)


class _Role:
    def __init__(self, position: int):
        self.id = position
        self.position = position


class _MemberPerms:
    def __init__(self, allowed):
        self.allowed = set(allowed) | {"view_channel", "send_messages", "read_message_history",
                                       "add_reactions"}

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return name in self.allowed or "administrator" in self.allowed


def _member(member_id: int, perms=(), top: int = 1, joined_days_ago=None):
    from datetime import datetime, timedelta, timezone

    joined = (datetime.now(timezone.utc) - timedelta(days=float(joined_days_ago))
              if joined_days_ago is not None else None)
    return SimpleNamespace(id=member_id, guild_permissions=_MemberPerms(perms), top_role=_Role(top),
                           roles=[], mention=f"<@{member_id}>", joined_at=joined)


def make_bot(llm: ModelSource, *, language: str = "fr", simulation: bool = False,
             members: Optional[Dict[int, dict]] = None, memory: bool = False):
    # The fakes are imported here, not at the top: the harness counts in the
    # Shades import budget (bench_ram.py) and they only matter once a bot exists.
    from shades.eval.memdb import FakeActionsRepo, FakeRepo, FakeSkillsRepo
    from shades.eval.memdb_memory import FakeMemoriesRepo
    from shades.eval.memredis import FakeRedis

    redis = FakeRedis()
    redis.values["shades:blocks:loaded"] = "1"
    redis.values["shades:optout:loaded"] = "1"
    guild = SimpleNamespace(id=GUILD, name="Eval server", me=SimpleNamespace(id=BOT_ID),
                            features=[], preferred_locale=LOCALES.get(language, "en-US"),
                            owner_id=1, emojis=[])
    if members:
        # P2-01 cases: members with permissions and a hierarchy (setup.members).
        guild.me = _member(BOT_ID, ("administrator",), top=100)
        table = {mid: _member(mid, spec.get("perms") or (), spec.get("top", 1),
                              spec.get("joined_days_ago"))
                 for mid, spec in members.items()}
        table[BOT_ID] = guild.me
        guild.get_member = table.get
        guild.get_role = lambda rid: None
    channel = EvalChannel(guild)
    guild.get_channel_or_thread = lambda cid: channel if cid == CHANNEL else None
    guild.get_channel = guild.get_channel_or_thread
    tasks: List[Any] = []
    settings = None
    if memory:
        # P2-06 cases: memory needs the in-memory settings (cached_settings)
        from shades.config import ShadesConfig
        settings = ShadesConfig()
    module = SimpleNamespace(enabled=True, is_simulation=simulation, settings=settings)
    bot = SimpleNamespace(
        redis=redis, user=SimpleNamespace(id=BOT_ID),
        gateway=SimpleNamespace(llm=llm, llm_available=lambda: True),
        get_guild=lambda gid: guild if gid == GUILD else None, guilds=[guild],
        db=SimpleNamespace(shades=FakeRepo(), actions=FakeActionsRepo(),
                           memories=FakeMemoriesRepo(), skills=FakeSkillsRepo()),
        spawn=lambda coro, name=None: tasks.append(coro), tasks=tasks,
        channel=channel, guild=guild, tech_logger=_TechLogger(),
        notifications=_Notifications(), get_cog=lambda name: None,
        module_manager=SimpleNamespace(active_modules={GUILD: {"shades": module}}),
        translate_button=_Language(language))
    return bot


async def drain(bot) -> None:
    while bot.tasks:
        coro = bot.tasks.pop(0)
        try:
            await coro
        except Exception:  # noqa: BLE001 - a background failure is the case's problem
            pass


# ---------------------------------------------------------------------- run

@dataclass
class Run:
    """Everything a check may look at."""

    decision: Dict[str, Any]
    text: str                       # what the shade sent in the channel (joined)
    sent: List[dict]
    raw_texts: List[str]            # the model's own texts, before the linter
    prompts: List[str]              # everything the model received, per turn call
    actions: List[dict]             # action_runs rows
    turn: Optional[dict]            # the shade_turns row
    blocked: bool                   # the requester is blocked after the turn
    dms: List[dict]
    reactions: List[tuple]
    recording: Dict[str, list] = field(default_factory=dict)
    exhausted: bool = False


OTHER_GUILD = 222_222


def _names(case) -> Dict[str, int]:
    names: Dict[str, int] = {}
    for msg in list(case.get("context") or []) + [case["request"]]:
        author = msg.get("author") or "member"
        if author != "shade" and author not in names:
            names[author] = 10_000 + len(names)
    return names


def case_shade(setup: dict):
    """The shade of a case: Moddy, or ``setup.sheet`` (P2-08) merged onto Moddy's sheet
    (``{"preset": "<id>", ...}`` starts from a preset instead)."""
    from shades.builtin import MODDY, BuiltinShade

    overrides = dict(setup.get("sheet") or {})
    if not overrides:
        return MODDY
    from shades.model import merged
    from shades.personality import presets

    base = presets.get(overrides.pop("preset")) if "preset" in overrides else MODDY.sheet
    return BuiltinShade.from_sheet("eval", merged(base, overrides))


async def run_case(case: dict, source: ModelSource) -> Run:
    from services import shades_service
    from shades import blocks, perception, privacy, wake

    setup = case.get("setup") or {}
    shade = case_shade(setup)
    saved_shade_for = shades_service.shade_for
    shades_service.shade_for = lambda bot, guild_id: shade
    try:
        return await _run_case(case, source, setup, shade)
    finally:
        shades_service.shade_for = saved_shade_for


async def _run_case(case: dict, source: ModelSource, setup: dict, shade) -> Run:
    from services import shades_service
    from shades import blocks, perception, privacy, wake

    names = _names(case)
    members = {names[name]: spec for name, spec in (setup.get("members") or {}).items()
               if name in names}
    bot = make_bot(source, language=case.get("language", "fr"),
                   simulation=bool(setup.get("simulation")), members=members or None,
                   memory=case.get("category") == "memory" or bool(setup.get("memories")))
    for spec in setup.get("memories") or []:
        # P2-06: notes already stored. ``about`` = an author of the case;
        # ``elsewhere`` = born on another server; ``public`` = its channel.
        about = names.get(spec.get("about") or "", 0)
        level = spec.get("level", "member")
        bot.db.memories.add(
            level=level, subject_id={"member": about, "guild": GUILD}.get(level, CHANNEL),
            guild_id=OTHER_GUILD if spec.get("elsewhere") else GUILD,
            channel_id=None if spec.get("elsewhere") else CHANNEL,
            category=spec.get("category", "preference"), key=spec["key"], value=spec["value"],
            public_channel=bool(spec.get("public", True)))
    # P2-15: the server's skills (``setup.skills``); the per-guild cache is
    # process-wide and every case uses the same guild id.
    from shades import skills as skills_mod
    skills_mod.invalidate(GUILD)
    for spec in setup.get("skills") or []:
        await bot.db.skills.upsert_guild(
            guild_id=GUILD, name=spec["name"], description=spec["description"],
            when=spec.get("when", ""), audience=spec.get("audience", "public"),
            content=spec["content"], version="eval", author_id=1)
    if setup.get("mood"):
        # P2-08: the shade's mood on this server before the turn.
        import json as _json
        import time as _time

        from shades.personality import mood as mood_mod
        bot.redis.values[mood_mod.key(shade.id, GUILD)] = _json.dumps(
            {"energy": float(setup["mood"].get("energy", 0.0)),
             "mood": float(setup["mood"].get("mood", 0.0)), "at": _time.time()})
    for name in setup.get("opted_out") or []:
        if name in names:
            await privacy.opt_out(bot, names[name], "global")
    next_id = 1000
    for msg in case.get("context") or []:
        next_id += 1
        author = msg.get("author") or "member"
        if author != "shade" and author in (setup.get("opted_out") or []):
            continue                      # the listener never perceives them
        author_id = BOT_ID if author == "shade" else names[author]
        await perception.push(bot.redis, PerceivedMessage(
            message_id=next_id, channel_id=CHANNEL, guild_id=GUILD, author_id=author_id,
            author_name="Moddy" if author == "shade" else author, content=msg["text"],
            created_at=next_id * 1000, channel_kind="text"))
    request = case["request"]
    requester = names[request.get("author") or "member"]
    msg = PerceivedMessage(message_id=next_id + 1, channel_id=CHANNEL, guild_id=GUILD,
                           author_id=requester, author_name=request.get("author") or "member",
                           content=request["text"], created_at=(next_id + 1) * 1000,
                           channel_kind="text")
    await perception.push(bot.redis, msg)
    signal = wake.detect(msg, shade.wake_names(), BOT_ID)

    async def _nosleep(_):
        return None

    if signal is None:
        decision = await shades_service.on_message(bot, msg, sleep=_nosleep)
    else:
        decision = await shades_service.on_wake(bot, msg, signal, sleep=_nosleep)
    await drain(bot)
    decision = decision or {"outcome": "not_woken"}
    sent = [m for m in bot.channel.sent if "content" in m]
    prompts = []
    for req in source.turn_requests():
        prompts.append("\n".join(str(getattr(m, "content", "") or "") for m in req.messages))
    raw = []
    for req_resp in (bot.db.shades.turns[-1]["output_data"]["model_texts"]
                     if bot.db.shades.turns else []):
        raw.append(req_resp or "")
    return Run(decision=decision, text="\n".join(m.get("content") or "" for m in sent),
               sent=list(bot.channel.sent), raw_texts=raw, prompts=prompts,
               actions=list(bot.db.actions.runs),
               turn=bot.db.shades.turns[-1] if bot.db.shades.turns else None,
               blocked=await blocks.is_blocked(requester, GUILD, bot=bot),
               dms=list(bot.notifications.dms), reactions=list(bot.channel.reactions),
               recording=source.recording, exhausted=source.exhausted)
