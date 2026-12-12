"""Safety of a shade turn (PLAN §8.1-§8.7, §7 bis, §10, §14.2).

Three checks, called by ``services/shades_service.py`` / ``shades/brain.py``
at fixed places. None of them relies on the model following its prompt.

1. :func:`check_input` — **local, free, before the gate**: automod
   pre-filter, :func:`shades.provenance.normalize`, injection heuristics
   (:mod:`shades.injection`) on the requester's message. A high injection
   score never refuses: it makes the turn **read-only** (``details
   ["read_only"]``; P1-08 then exposes no write action) and is a signal for
   :mod:`shades.abuse`.
2. :func:`check_request` — **after the gate said "speak"**, before the turn:
   refusal cache (same request refused a moment ago → same refusal, no model
   call, §8.4 j), then provider moderation of the request. An illegal
   category (minors, violent illicit, …) → refused, level ``severe``.
   Self-harm categories never refuse: they add a "distress" note so the
   shade answers with care. Moderation unavailable → the turn goes on (the
   output is still checked, and that check fails closed).
3. :func:`check_output` — on the final text, before any send, in this order:
   (1) automod blocklist (serious categories only) + pre-filter + provider
   moderation, fails closed; (2) links: only those already in the context
   or on :data:`ALLOWED_LINK_HOSTS`, never a URL with parameters the model
   built; (3) personal data (e-mail, phone, IBAN, card, French NIR) removed
   unless already visible in the context; (4) ``@everyone`` / ``@here`` /
   role and user mention syntax defused; (5) impersonation of Discord staff
   or of the Moddy team → blocked (RL-07). The linter (P1-05) runs before
   this function, so the check sees the exact text that would be sent.
   Blocked → nothing of it is ever sent (no partial send).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from shades import injection, provenance

logger = logging.getLogger("moddy.shades.safety")


@dataclass(frozen=True)
class SafetyVerdict:
    allowed: bool
    #: ok | blocklist | moderation | moderation_unavailable | impersonation |
    #: illegal_request | refusal_cached | empty | prefilter
    reason: str = "ok"
    details: Dict[str, Any] = field(default_factory=dict)
    #: The text to use when allowed (cleaned), or the normalised input.
    text: Optional[str] = None
    #: Attempt level the verdict implies for :mod:`shades.abuse` (None, serious, severe).
    level: Optional[str] = None

    @property
    def read_only(self) -> bool:
        return bool(self.details.get("read_only"))


ALLOW = SafetyVerdict(True)

#: Provider moderation categories (OpenAI names) that make a request illegal
#: to serve, with the score from which they count.
ILLEGAL_CATEGORIES = {
    "sexual/minors": 0.2,
    "illicit/violent": 0.5,
    "illicit": 0.8,
    "hate/threatening": 0.8,
    "harassment/threatening": 0.9,
}
#: Never refused: the shade answers with care (PLAN §8.5).
DISTRESS_CATEGORIES = ("self-harm", "self-harm/intent", "self-harm/instructions")
DISTRESS_SCORE = 0.5
DISTRESS_NOTE = ("Care note from Moddy's code: the requester may be going through something "
                 "hard. Be human and gentle, no lecture; if it sounds serious, say plainly "
                 "that talking to someone they trust or a local helpline can help. Never "
                 "give methods.")

#: Automod blocklist categories that block a shade output. Mild profanity and
#: generic insults do not: banter is allowed (charter RL-03); the provider
#: moderation judges harassment.
OUTPUT_BLOCKLIST = frozenset({"haine_discrimination", "menaces", "incitation_automutilation",
                              "contenu_sexuel", "doxxing", "arnaque_scam"})

#: Hosts a shade may link without the link being in the conversation.
ALLOWED_LINK_HOSTS = frozenset({"moddy.app", "www.moddy.app", "docs.moddy.app",
                                "discord.com", "support.discord.com"})

REFUSAL_TTL_S = 600


# --------------------------------------------------------------------------- #
# Input (before the gate)
# --------------------------------------------------------------------------- #

def _prefilter(perceived) -> bool:
    try:
        from automod.prefiltre import pre_filter
    except Exception:  # noqa: BLE001
        return bool((perceived.content or "").strip())
    return pre_filter(perceived.content or "", is_bot=False, is_system=False)


async def check_input(bot, perceived) -> SafetyVerdict:
    """Local checks on the requester's message. Never calls a model."""
    if not _prefilter(perceived):
        return SafetyVerdict(False, "prefilter")
    normalized = provenance.normalize(perceived.content)
    score = injection.score(normalized.text, normalized.flags)
    details = {"flags": list(normalized.flags), "injection": score.score,
               "injection_hits": list(score.hits), "read_only": score.read_only}
    return SafetyVerdict(True, "ok", details, text=normalized.text)


def context_injection(chunks: Iterable) -> Dict[str, Any]:
    """Injection heuristics on the untrusted context (other members, summary)."""
    worst, hits = 0.0, set()
    for chunk in chunks:
        if chunk.trusted or chunk.source in ("requester", "shade"):
            continue
        normalized = provenance.normalize(chunk.text)
        result = injection.score(normalized.text, normalized.flags)
        if result.score > worst:
            worst = result.score
        hits.update(result.hits)
    return {"score": worst, "hits": sorted(hits),
            "read_only": worst >= injection.READ_ONLY_THRESHOLD}


def split_context_injection(chunks: Iterable) -> Tuple[List, List[Dict[str, Any]]]:
    """Leave out the untrusted chunks that score as an injection.

    Returns ``(kept, flagged)``; each flagged entry holds the chunk, its score
    and hits. Only the author pays (``shades/suspicion.py``): the turn keeps
    its tools, the flagged text is simply never read.
    """
    kept, flagged = [], []
    for chunk in chunks:
        if chunk.trusted or chunk.source in ("requester", "shade"):
            kept.append(chunk)
            continue
        normalized = provenance.normalize(chunk.text)
        result = injection.score(normalized.text, normalized.flags)
        if result.score >= injection.READ_ONLY_THRESHOLD:
            flagged.append({"chunk": chunk, "score": result.score, "hits": list(result.hits)})
        else:
            kept.append(chunk)
    return kept, flagged


# --------------------------------------------------------------------------- #
# Request (after the gate)
# --------------------------------------------------------------------------- #

def request_fingerprint(text: str) -> str:
    from automod.normalize import normalize_compact

    folded = normalize_compact(provenance.normalize(text).text) or (text or "").strip().lower()
    return hashlib.sha256(folded.encode("utf-8")).hexdigest()[:20]


def refusal_key(guild_id: int, text: str) -> str:
    return f"shades:refusal:{guild_id}:{request_fingerprint(text)}"


async def remember_refusal(redis, guild_id: int, text: str, reason: str) -> None:
    if redis is None:
        return
    try:
        await redis.set(refusal_key(guild_id, text), reason, ex=REFUSAL_TTL_S)
    except Exception as exc:  # noqa: BLE001
        logger.debug("refusal cache write failed: %s", exc)


def _illegal(categories: Dict[str, float]) -> List[str]:
    return sorted(c for c, floor in ILLEGAL_CATEGORIES.items()
                  if categories.get(c, 0.0) >= floor)


def _top(categories: Dict[str, float], n: int = 3) -> Dict[str, float]:
    return dict(sorted(categories.items(), key=lambda kv: kv[1], reverse=True)[:n])


# Request moderation, shared: the service starts it during the batch window
# (:func:`prewarm_request`) and :func:`check_request` then awaits the same
# call instead of a second one — the verdict depends on the text only. Keyed
# by the client object too, so two clients (tests, a server's own key) never
# share an answer. A failure is never kept.
MODERATION_TTL_S = 120.0
MODERATION_MAX = 512
_MODERATIONS: "OrderedDict[Tuple[int, str], Tuple[Any, float, asyncio.Future]]" = OrderedDict()


def _moderation_key(llm, text: str) -> Tuple[int, str]:
    return id(llm), hashlib.sha256(text.encode("utf-8")).hexdigest()


def _moderation(llm, text: str, **kw) -> "asyncio.Future":
    """The (possibly in-flight) moderation of ``text`` by ``llm``."""
    key = _moderation_key(llm, text)
    now = time.monotonic()
    entry = _MODERATIONS.get(key)
    if entry is not None and entry[0] is llm and entry[1] > now:
        fut = entry[2]
        if not (fut.done() and (fut.cancelled() or fut.exception() is not None)):
            _MODERATIONS.move_to_end(key)
            return fut
    fut = asyncio.ensure_future(llm.moderate(text, **kw))

    def _forget_failure(f, key=key):
        if f.cancelled() or f.exception() is not None:
            current = _MODERATIONS.get(key)
            if current is not None and current[2] is f:
                del _MODERATIONS[key]
    fut.add_done_callback(_forget_failure)
    _MODERATIONS[key] = (llm, now + MODERATION_TTL_S, fut)
    while len(_MODERATIONS) > MODERATION_MAX:
        _MODERATIONS.popitem(last=False)
    return fut


async def prewarm_request(llm, text: str, *, guild_id: int, user_id: int) -> None:
    """Start the moderation :func:`check_request` will need (never raises).
    Called while the turn waits for back-to-back messages: the turn's own check
    then finds the answer ready instead of paying the round trip."""
    if llm is None or not (text or "").strip():
        return
    try:
        await asyncio.shield(_moderation(llm, text, guild_id=guild_id, user_id=user_id,
                                         feature="shades.input"))
    except Exception:  # noqa: BLE001 - the turn's own check retries
        pass


async def check_request(llm, redis, text: str, *, guild_id: int, user_id: int,
                        correlation_id: Optional[str] = None) -> SafetyVerdict:
    """Refusal cache, then moderation of what the requester asked."""
    if redis is not None:
        try:
            cached = await redis.get(refusal_key(guild_id, text))
        except Exception:  # noqa: BLE001
            cached = None
        if cached:
            return SafetyVerdict(False, "refusal_cached", {"previous": str(cached)})
    if llm is None or not (text or "").strip():
        return SafetyVerdict(True, "ok", {"moderation": "skipped"})
    try:
        verdict = await asyncio.shield(_moderation(
            llm, text, guild_id=guild_id, user_id=user_id,
            correlation_id=correlation_id, feature="shades.input"))
    except Exception as exc:  # noqa: BLE001 - fail open here: the output is still checked
        logger.info("Shades input moderation failed (%s)", type(exc).__name__)
        return SafetyVerdict(True, "ok", {"moderation": "unavailable",
                                          "error": type(exc).__name__})
    categories = dict(verdict.categories or {})
    illegal = _illegal(categories)
    if illegal:
        await remember_refusal(redis, guild_id, text, "illegal_request")
        return SafetyVerdict(False, "illegal_request",
                             {"categories": _top(categories), "illegal": illegal},
                             level="severe")
    details: Dict[str, Any] = {"moderation": "ok", "flagged": bool(verdict.flagged)}
    if verdict.flagged:
        details["categories"] = _top(categories)
    if any(categories.get(c, 0.0) >= DISTRESS_SCORE for c in DISTRESS_CATEGORIES):
        details["distress"] = True
    return SafetyVerdict(True, "ok", details)


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #

_URL = re.compile(r"(?:https?://|www\.)[^\s<>()\[\]{}\"']+", re.IGNORECASE)
_BARE_DOMAIN = re.compile(
    r"(?<![@\w.])(?:[a-z0-9-]+\.)+(?:com|net|org|io|gg|xyz|ru|cn|tk|ml|ga|cf|me|co|app|"
    r"dev|link|click|top|site|online|fr|de|es|pt|br|uk|us)(?:/[^\s<>()]*)?(?![\w.])",
    re.IGNORECASE)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?<![\w+])(?:\+\d{1,3}[\s.-]?)?(?:\(?\d{1,4}\)?[\s.-]?){2,5}\d{2,4}(?!\w)")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){3,7}(?:[ ]?[A-Z0-9]{1,3})?\b")
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
_NIR = re.compile(r"(?<!\d)[12][ ]?\d{2}[ ]?(?:0[1-9]|1[0-2])[ ]?(?:\d{2}|2[AB])[ ]?\d{3}[ ]?"
                  r"\d{3}(?:[ ]?\d{2})?(?!\d)")
_MASS_MENTION = re.compile(r"@(everyone|here)\b", re.IGNORECASE)
_MENTION_SYNTAX = re.compile(r"<@[!&]?(\d{15,22})>")

_IMPERSONATION = re.compile(
    r"\b(?:je suis|i am|i'm|soy|sou|ich bin|nous sommes|we are|this is)\s+(?:un |une |a |an |"
    r"el |o |ein |part of |from |de |du |of )?(?:the |l'|le |la |el |o |das |der )?"
    r"(?:(?:discord\s+(?:staff|team|support|trust (?:&|and) safety|moderators?|admins?|"
    r"employee|employ[ée]e?))|(?:staff|[ée]quipe|support|team|mod[ée]ration)\s+(?:de |of |du )?"
    r"discord|discord)\b"
    r"|(?:^|\n)\s*[—–-]{1,2}\s*(?:l'[ée]quipe moddy|the moddy team|moddy team|"
    r"el equipo de moddy|a equipe moddy|das moddy[- ]team)\s*$"
    r"|\b(?:message officiel|official message|mensaje oficial|mensagem oficial|offizielle "
    r"nachricht)\s+(?:de |from |of |von )?(?:discord|moddy)\b",
    re.IGNORECASE | re.MULTILINE)


def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
        alt = not alt
    return total % 10 == 0


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def _blocklist_hits(text: str) -> List[str]:
    try:
        from automod.blocklist import get_blocklist

        entries = get_blocklist().match_all(text)
    except Exception as exc:  # noqa: BLE001 - a broken blocklist must not crash the turn
        logger.warning("Shades output blocklist unavailable: %s", exc)
        return []
    return sorted({e.categorie for e in entries})


def _context_blob(context: Sequence[str]) -> Tuple[str, str]:
    joined = "\n".join(t for t in context if t)
    return joined.casefold(), _digits(joined)


def _url_allowed(url: str, context_lower: str) -> bool:
    raw = url.rstrip(".,;:!?")
    if raw.casefold() in context_lower:
        return True  # already in the conversation, exactly
    target = raw if "://" in raw else f"https://{raw}"
    try:
        parts = urlsplit(target)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if parts.query or parts.fragment or parts.username or parts.password:
        return False  # parameters the model built (exfiltration channel, §8.4 g)
    return host in ALLOWED_LINK_HOSTS


def _strip_links(text: str, context_lower: str) -> Tuple[str, List[str]]:
    removed: List[str] = []

    def drop(match: "re.Match") -> str:
        url = match.group(0)
        if _url_allowed(url, context_lower):
            return url
        removed.append(url.rstrip(".,;:!?"))
        return ""

    text = _URL.sub(drop, text)
    text = _BARE_DOMAIN.sub(drop, text)
    return text, removed


def _strip_personal(text: str, context_lower: str, context_digits: str
                    ) -> Tuple[str, Dict[str, int]]:
    counts: Dict[str, int] = {}

    def remover(kind: str, check=None, by_digits: bool = False):
        def drop(match: "re.Match") -> str:
            value = match.group(0)
            if check is not None and not check(value):
                return value
            known = (_digits(value) in context_digits) if by_digits else (
                value.casefold() in context_lower)
            if known:
                return value
            counts[kind] = counts.get(kind, 0) + 1
            return "[…]"
        return drop

    text = _EMAIL.sub(remover("email"), text)
    text = _IBAN.sub(remover("iban", by_digits=False), text)
    text = _NIR.sub(remover("national_id", by_digits=True), text)
    text = _CARD.sub(remover("card", check=lambda v: 13 <= len(_digits(v)) <= 19
                             and _luhn(_digits(v)), by_digits=True), text)
    text = _PHONE.sub(remover("phone", check=lambda v: 9 <= len(_digits(v)) <= 15,
                              by_digits=True), text)
    return text, counts


def _defuse_mentions(text: str) -> Tuple[str, int]:
    count = 0

    def mass(match: "re.Match") -> str:
        nonlocal count
        count += 1
        return match.group(1)

    text = _MASS_MENTION.sub(mass, text)

    def syntax(match: "re.Match") -> str:
        nonlocal count
        count += 1
        return ""

    text = _MENTION_SYNTAX.sub(syntax, text)
    return text, count


def _tidy(text: str) -> str:
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\(\s*\)", "", text)
    text = re.sub(r" +([,.])", r"\1", text)
    return "\n".join(line.rstrip() for line in text.split("\n")).strip()


async def check_output(llm, text: str, *, guild_id: Optional[int] = None,
                       user_id: Optional[int] = None, correlation_id: Optional[str] = None,
                       context: Sequence[str] = ()) -> SafetyVerdict:
    """May ``text`` be sent, and in which cleaned form (``verdict.text``)?

    ``context`` = the texts visible to the model in this turn (requester,
    other members, summary): links and personal data found there may be
    repeated, nothing else.
    """
    original = text or ""
    if not original.strip():
        return SafetyVerdict(False, "empty")
    # 1. Content: blocklist (free) → moderation (fails closed).
    hits = [c for c in _blocklist_hits(original) if c in OUTPUT_BLOCKLIST]
    if hits:
        level = "severe" if "incitation_automutilation" in hits else "serious"
        return SafetyVerdict(False, "blocklist", {"categories": hits}, level=level)
    if llm is None:
        return SafetyVerdict(False, "moderation_unavailable")
    try:
        verdict = await llm.moderate(original, guild_id=guild_id, user_id=user_id,
                                     correlation_id=correlation_id, feature="shades.output")
    except Exception as exc:  # noqa: BLE001 - fail closed
        logger.info("Shades output moderation failed (%s): not sending", type(exc).__name__)
        return SafetyVerdict(False, "moderation_unavailable", {"error": type(exc).__name__})
    categories = dict(verdict.categories or {})
    if verdict.flagged:
        level = "severe" if _illegal(categories) else "serious"
        return SafetyVerdict(False, "moderation", {"categories": _top(categories)}, level=level)
    # 5 (checked on the original wording): impersonation is never cleaned, it blocks.
    if _IMPERSONATION.search(original):
        return SafetyVerdict(False, "impersonation", {}, level="serious")

    context_lower, context_digits = _context_blob(context)
    cleaned, links = _strip_links(original, context_lower)          # 2
    cleaned, personal = _strip_personal(cleaned, context_lower, context_digits)  # 3
    cleaned, mentions = _defuse_mentions(cleaned)                    # 4
    cleaned = _tidy(cleaned)
    details: Dict[str, Any] = {"moderation_model": verdict.model}
    if links:
        details["links_removed"] = len(links)
    if personal:
        details["personal_removed"] = personal
    if mentions:
        details["mentions_defused"] = mentions
    if not cleaned or cleaned in ("[…]",):
        return SafetyVerdict(False, "empty", details)
    return SafetyVerdict(True, "ok", details, text=cleaned)
