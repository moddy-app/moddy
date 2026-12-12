"""Minimal output linter (PLAN §3.2 d, §3.6, §14.2) — local, no AI call.

:func:`lint` fixes what can be fixed locally (assistant openers, service /
meta / flattery sentences, filler closers, exclamation and emoji excess,
em-dash series, markdown in a chat) and says when that is not enough
(``needs_regen``): the brain then regenerates **once** with a correction note.

The phrase lists are per language (``tics.json``): they are data describing
the output, not instructions. A single tic proves nothing — only service and
flattery formulas are removed on sight; the rest is about frequency.

P2-08 completes it with the sheet's voice policy
(``shades.personality.compile.VoicePolicy``) — **character drift** checks:
``never_says`` phrases (sentence removed), lowercase style (fixed locally),
the tu / vous form (asks for a regeneration), the sheet's emoji budget and
exclamation maximum, markdown when the sheet allows it, a chat answer far
beyond the sheet's length window (regeneration, then a local shortening on
the second pass), and lengths too regular from one message to the next
(reported only: a single message proves nothing).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

TICS_PATH = Path(__file__).with_name("tics.json")
LANGUAGES = ("fr", "en", "es", "pt", "de")

#: Unicode emojis (pictographs, symbols, dingbats). Regional indicators (flags)
#: are not counted.
_EMOJI = re.compile(
    "[\U0001F300-\U0001F5FF\U0001F600-\U0001F64F\U0001F680-\U0001F6FF"
    "\U0001F900-\U0001F9FF\U0001FA70-\U0001FAFF☀-⛿✀-➿]"
    "[️\U0001F3FB-\U0001F3FF]*"
)
#: Custom (server) emoji tags count in the same budget (PLAN §10.1, P2-14).
_ANY_EMOJI = re.compile(r"<a?:[A-Za-z0-9_]{2,32}:\d{15,22}>|" + _EMOJI.pattern)
_BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+", re.MULTILINE)
_HEADING = re.compile(r"^\s*#{1,6}\s+", re.MULTILINE)
_BOLD = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
_SENTENCE = re.compile(r"[^.!?…]+(?:[.!?…]+|$)\s*")
_EXCL_RUN = re.compile(r"!{2,}")
_CODE_FENCE = "```"

#: Emojis kept per message by the sheet's policy.
EMOJI_BUDGET = {"never": 0, "rarely": 1, "freely": 4}

#: The two address forms per language: clear markers only (an ambiguous word
#: such as German "sie" / Portuguese "você" is never used to decide).
_ADDRESS = {
    "fr": {"informal": re.compile(r"\b(?:tu|toi|t'(?=[a-zàâéèêëîïôûù])|ton|ta|tes|te)\b", re.I),
           "formal": re.compile(r"\b(?:vous|votre|vos)\b", re.I)},
    "de": {"informal": re.compile(r"\b(?:du|dich|dir|dein\w*)\b", re.I),
           "formal": re.compile(r"(?<![.!?]\s)(?<!^)\b(?:Sie|Ihnen|Ihr\w*)\b")},
    "es": {"informal": re.compile(r"\b(?:tú|contigo)\b", re.I),
           "formal": re.compile(r"\b(?:usted|ustedes)\b", re.I)},
    "pt": {"informal": re.compile(r"\b(?:tu|contigo|teu|tua)\b", re.I),
           "formal": re.compile(r"\b(?:o senhor|a senhora)\b", re.I)},
}
_TITLE_WORD = re.compile(r"(?<![\w<@:/#.])([A-ZÀ-ÖØ-Þ])(?=[a-zß-öø-ÿ])")
#: Three earlier messages and this one within this ratio = too regular.
REGULAR_RATIO = 0.12
REGULAR_MIN_CHARS = 60


def _address_drift(text: str, language: str, wanted: str) -> bool:
    """The answer uses only the opposite address form (``wanted`` = informal | formal)."""
    forms = _ADDRESS.get(language)
    if not forms or wanted not in forms:
        return False
    other = "formal" if wanted == "informal" else "informal"
    return bool(forms[other].search(text)) and not forms[wanted].search(text)


def _lowercase(seg: str) -> str:
    """Title-case words to lowercase (acronyms, mentions, links and emoji tags kept)."""
    return _TITLE_WORD.sub(lambda m: m.group(1).lower(), seg)


def _shorten(text: str, limit: int) -> str:
    """Whole sentences up to ``limit`` characters (at least the first one)."""
    out = ""
    for sentence in _sentences(text):
        if out and len(out) + len(sentence) > limit:
            break
        out += sentence
    return out.strip() or text[:limit].rstrip()


def regular_lengths(length: int, recent: Sequence[int]) -> bool:
    """This message and the shade's three previous ones have about the same length."""
    last = [n for n in recent if n][-3:]
    if len(last) < 3 or length < REGULAR_MIN_CHARS:
        return False
    return all(abs(n - length) <= REGULAR_RATIO * length for n in last)


@dataclass
class LintResult:
    text: str
    issues: List[str] = field(default_factory=list)
    needs_regen: bool = False

    def verdict(self) -> Dict:
        return {"issues": list(self.issues), "needs_regen": self.needs_regen}


@lru_cache(maxsize=1)
def _tics() -> Dict[str, Dict[str, Tuple[str, ...]]]:
    raw = json.loads(TICS_PATH.read_text(encoding="utf-8"))
    return {lang: {k: tuple(v) for k, v in raw[lang].items()} for lang in LANGUAGES}


def _norm_quotes(text: str) -> str:
    return text.replace("’", "'").replace("‘", "'")


def _lists(language: str) -> Dict[str, Tuple[str, ...]]:
    """The language's lists, plus English (models fall back to English tics)."""
    tics = _tics()
    own = tics.get(language) or tics["en"]
    if language == "en":
        return own
    en = tics["en"]
    return {k: own.get(k, ()) + en.get(k, ()) for k in ("openers", "sentences", "closers")}


def _contains(sentence: str, phrases: Tuple[str, ...]) -> bool:
    low = sentence.lower()
    return any(p in low for p in phrases)


def _strip_openers(text: str, openers: Tuple[str, ...]) -> Tuple[str, bool]:
    changed = False
    again = True
    while again:
        again = False
        stripped = text.lstrip()
        low = stripped.lower()
        for opener in openers:
            if low.startswith(opener):
                text = stripped[len(opener):].lstrip(" ,.!")
                changed = again = True
                break
    if changed and text:
        text = text[0].upper() + text[1:]
    return text, changed


def _sentences(line: str) -> List[str]:
    return [m.group(0) for m in _SENTENCE.finditer(line) if m.group(0).strip()]


def _outside_code(text: str):
    """Yield (is_code, segment) so code blocks are never rewritten."""
    parts = text.split(_CODE_FENCE)
    for i, part in enumerate(parts):
        yield i % 2 == 1, part


def _rejoin(segments: List[Tuple[bool, str]]) -> str:
    return _CODE_FENCE.join(seg for _, seg in segments)


def lint(text: str, language: str = "en", *, long_request: bool = False,
         emojis: str = "rarely", policy=None, recent_lengths: Sequence[int] = (),
         shorten: bool = False) -> LintResult:
    """Fix ``text`` locally; ``needs_regen`` when a local fix is not enough.

    ``policy``: the sheet's :class:`~shades.personality.compile.VoicePolicy`
    (None = the part 1 defaults, ``emojis`` label). ``recent_lengths``: the
    shade's previous message lengths in the conversation. ``shorten``: the
    second pass after a regeneration — an answer still too long is cut at a
    sentence boundary instead of asking again.
    """
    original = (text or "").strip()
    if not original:
        return LintResult("", [], False)
    language = language if language in LANGUAGES else "en"
    lists = _lists(language)
    never_says: Tuple[str, ...] = tuple(getattr(policy, "never_says", ()) or ())
    markdown_ok = bool(getattr(policy, "markdown", False))
    max_excl = int(getattr(policy, "max_exclamations", 2))
    issues: List[str] = []
    needs_regen = False
    segments = list(_outside_code(_norm_quotes(original)))

    out: List[Tuple[bool, str]] = []
    for idx, (is_code, seg) in enumerate(segments):
        if is_code:
            out.append((is_code, seg))
            continue
        if idx == 0:
            seg, changed = _strip_openers(seg, lists["openers"])
            if changed:
                issues.append("opener")
        # Sentences carrying a service / meta / flattery formula.
        lines = []
        for line in seg.split("\n"):
            kept = [s for s in _sentences(line) if not _contains(s, lists["sentences"])]
            if len(kept) != len(_sentences(line)):
                if "service_or_meta" not in issues:
                    issues.append("service_or_meta")
            if never_says:
                own = [s for s in kept if not _contains(s, never_says)]
                if len(own) != len(kept) and "never_says" not in issues:
                    issues.append("never_says")
                kept = own
            lines.append("".join(kept).rstrip() if kept or not line.strip() else None)
        seg = "\n".join(l for l in lines if l is not None)
        # Markdown in a chat.
        if not long_request and not markdown_ok:
            if _HEADING.search(seg):
                seg = _HEADING.sub("", seg)
                issues.append("heading")
            if _BOLD.search(seg):
                seg = _BOLD.sub(lambda m: m.group(1) or m.group(2), seg)
                issues.append("bold")
            if len(_BULLET.findall(seg)) >= 2:
                seg = _BULLET.sub("", seg)
                issues.append("bullets")
                needs_regen = True
        out.append((is_code, seg))

    # Filler closer: the last sentence of the last prose segment.
    for pos in range(len(out) - 1, -1, -1):
        is_code, seg = out[pos]
        if is_code:
            continue
        lines = seg.rstrip().split("\n")
        last = _sentences(lines[-1]) if lines else []
        if last and _contains(last[-1], lists["closers"]) and (len(last) > 1 or len(lines) > 1
                                                                or pos > 0):
            last = last[:-1]
            lines[-1] = "".join(last).rstrip()
            out[pos] = (is_code, "\n".join(lines).rstrip())
            issues.append("closer")
        elif last and _contains(last[-1], lists["closers"]):
            issues.append("closer")
            needs_regen = True  # the whole message is filler
        break

    result = _rejoin(out)

    # Punctuation and emojis (outside code blocks).
    prose = [(c, s) for c, s in _outside_code(result)]
    fixed = []
    budget = (int(policy.emoji_budget) if policy is not None
              else EMOJI_BUDGET.get(emojis, 1))
    seen_emojis = 0
    for is_code, seg in prose:
        if not is_code:
            if _EXCL_RUN.search(seg):
                seg = _EXCL_RUN.sub("!", seg)
                issues.append("exclamation_run")
            if seg.count("!") > max_excl:
                # Over the sheet's maximum: it was shouting, one stays (none at 0).
                if max_excl >= 1:
                    first = seg.index("!")
                    seg = seg[: first + 1] + seg[first + 1:].replace("!", ".")
                else:
                    seg = seg.replace("!", ".")
                issues.append("exclamations")

            def _emoji(m):
                nonlocal seen_emojis
                seen_emojis += 1
                return m.group(0) if seen_emojis <= budget else ""
            new = _ANY_EMOJI.sub(_emoji, seg)
            if new != seg:
                seg = re.sub(r"[ \t]{2,}", " ", new)
                issues.append("emojis")
            if seg.count("—") >= 3:
                seg = seg.replace(" — ", ", ").replace("—", ", ")
                issues.append("em_dashes")
            if getattr(policy, "lowercase", False):
                low = _lowercase(seg)
                if low != seg:
                    seg = low
                    issues.append("capitalization")
        fixed.append((is_code, seg))
    result = _rejoin(fixed).strip()
    result = re.sub(r"\n{3,}", "\n\n", result)

    if not result.strip(" .,;:!?…\n"):
        result = ""
        needs_regen = True
        issues.append("nothing_left")
        return LintResult(result, list(dict.fromkeys(issues)), needs_regen)

    if policy is not None:
        prose_text = " ".join(seg for is_code, seg in _outside_code(result) if not is_code)
        if policy.address in ("informal", "formal") and _address_drift(
                prose_text, language, policy.address):
            issues.append("address")
            needs_regen = True
        if not long_request and len(result) > policy.length_limit:
            issues.append("too_long")
            if shorten and _CODE_FENCE not in result:
                result = _shorten(result, policy.length_limit)
            else:
                needs_regen = True
    if regular_lengths(len(result), recent_lengths):
        issues.append("regular_lengths")  # reported (metric), a single message proves nothing
    return LintResult(result, list(dict.fromkeys(issues)), needs_regen)
